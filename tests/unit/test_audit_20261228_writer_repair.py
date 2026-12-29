# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""A repair that stops half way leaves nothing behind, and closes its request."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import datacron.core.vault_writer as vault_writer_module
from datacron.core.hashing import hash_text, sha256_bytes
from datacron.core.recovery import RecoveryRepairAction
from datacron.core.vault_writer import FilesystemVaultWriter, WriteConflictError
from datacron.mcp.server import DatacronApp
from datacron.mcp.tools import _append_journal_impl
from datacron.mcp.tools.essential import _remember_impl

from .core.test_vault_writer import _pending_record, _writer
from .mcp.test_runbook_capture import _TROUBLESHOOTING, _capture, _open

_BEFORE = b"before\n"
_EXTERNAL = b"external\n"
_OPERATION = "operation-a"
_FIELDS = {"symptom": "Queue stalls", "cause": "Allow list", "fix": "Add the relay"}
_CLOSED = "closed by a recovery repair"


def _blocked(vault: Path, rel_path: str = "note.md") -> FilesystemVaultWriter:
    """Return a writer over a vault where one unfinished write was edited outside."""
    target = vault / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_EXTERNAL)
    writer = _writer(vault)
    writer._operation_journal.store_history(_BEFORE)
    writer._operation_journal.write_pending(
        _pending_record(
            operation_id=_OPERATION, rel_path=rel_path, before=_BEFORE, after=b"after\n"
        )
    )
    return writer


async def _repair(
    writer: FilesystemVaultWriter, action: RecoveryRepairAction, disk: bytes = _EXTERNAL
) -> Any:
    return await writer.repair_recovery(
        _OPERATION, action, expected_disk_hash=sha256_bytes(disk), actor="repair-test"
    )


def _manifests(writer: FilesystemVaultWriter) -> list[str]:
    return [path.stem for path in writer._operation_journal.pending_paths()]


def _ops(writer: FilesystemVaultWriter) -> list[str]:
    return [record.op for record in writer._operation_journal.read_records()]


def _fail_replace_once(monkeypatch: pytest.MonkeyPatch) -> None:
    real = vault_writer_module.atomic_durable_write
    failed: list[bool] = []

    def once(path: Path, payload: bytes, *args: Any, **kwargs: Any) -> str:
        if not failed:
            failed.append(True)
            raise PermissionError("sharing violation")
        return real(path, payload, *args, **kwargs)

    monkeypatch.setattr(vault_writer_module, "atomic_durable_write", once)


def _fail_append_once(writer: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    real = writer._operation_journal.append_record
    failed: list[bool] = []

    def once(record: Any) -> Any:
        if not failed:
            failed.append(True)
            raise PermissionError("journal held")
        return real(record)

    monkeypatch.setattr(writer._operation_journal, "append_record", once)


async def test_a_held_note_leaves_no_repair_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _blocked(tmp_path)
    _fail_replace_once(monkeypatch)
    with pytest.raises(PermissionError):
        await _repair(writer, "restore-before")

    assert _manifests(writer) == [_OPERATION]
    assert [item.operation_id for item in await writer.inspect_recovery()] == [_OPERATION]

    await _repair(writer, "restore-before")
    await writer.recover_operations()

    assert _ops(writer) == ["recovery_restore"]
    assert _manifests(writer) == []


async def test_adopt_repeated_after_a_journal_failure_gives_one_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _blocked(tmp_path)
    _fail_append_once(writer, monkeypatch)
    with pytest.raises(PermissionError):
        await _repair(writer, "adopt-disk")

    await _repair(writer, "adopt-disk")
    await writer.recover_operations()

    assert _ops(writer) == ["recovery_adopt"]
    assert _manifests(writer) == []


async def test_restore_after_a_failed_adopt_leaves_no_blocker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _blocked(tmp_path)
    _fail_append_once(writer, monkeypatch)
    with pytest.raises(PermissionError):
        await _repair(writer, "adopt-disk")

    await _repair(writer, "restore-before")

    assert await writer.inspect_recovery() == ()
    await writer.write_note_atomic("fresh.md", "x\n", overwrite=False)
    assert _manifests(writer) == []


def _plant_repair(writer: FilesystemVaultWriter, before: bytes, after: bytes) -> None:
    """Write the manifest a killed repair would have left."""
    record = _pending_record(
        operation_id="repair-left", rel_path="note.md", before=before, after=after
    )
    writer._operation_journal.write_pending(
        replace(
            record,
            op="recovery_restore",
            tool="datacron_ops_repair",
            parameters={"action": "restore-before", "resolves_operation_id": _OPERATION},
        )
    )


async def test_the_next_repair_removes_one_that_wrote_nothing(tmp_path: Path) -> None:
    writer = _blocked(tmp_path)
    _plant_repair(writer, _EXTERNAL, _BEFORE)

    await _repair(writer, "adopt-disk")

    assert _manifests(writer) == []
    assert _ops(writer) == ["recovery_adopt"]


async def test_a_repair_matching_neither_hash_is_kept(tmp_path: Path) -> None:
    writer = _blocked(tmp_path)
    _plant_repair(writer, b"their edit\n", _BEFORE)

    await _repair(writer, "adopt-disk")

    assert _manifests(writer) == ["repair-left"]
    assert [item.operation_id for item in await writer.inspect_recovery()] == ["repair-left"]


async def test_a_parent_that_cannot_be_created_leaves_no_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _blocked(tmp_path, "folder/note.md")
    (tmp_path / "folder" / "note.md").unlink()
    real_mkdir = Path.mkdir

    def refused(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == "folder":
            raise FileExistsError("a file sits where the folder should be")
        real_mkdir(self, *args, **kwargs)

    (tmp_path / "folder").rmdir()
    monkeypatch.setattr(Path, "mkdir", refused)

    with pytest.raises(FileExistsError, match="where the folder should be"):
        await writer.repair_recovery(
            _OPERATION, "restore-before", expected_disk_hash="absent", actor="repair-test"
        )

    assert _manifests(writer) == [_OPERATION]


async def test_restore_whose_record_failed_is_finished_by_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _blocked(tmp_path)
    _fail_append_once(writer, monkeypatch)
    with pytest.raises(PermissionError):
        await _repair(writer, "restore-before")

    await writer.recover_operations()

    assert writer.recovery_blocked == ()
    assert _ops(writer) == ["recovery_restore"]
    assert _manifests(writer) == []


async def test_a_held_manifest_of_another_operation_does_not_refuse_a_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _blocked(tmp_path)
    (tmp_path / "other.md").write_bytes(_EXTERNAL)
    writer._operation_journal.write_pending(
        _pending_record(
            operation_id="operation-b", rel_path="other.md", before=_BEFORE, after=b"after\n"
        )
    )
    real_open = Path.open

    def open_held(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "operation-b.json":
            raise PermissionError("held")
        return real_open(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", open_held)
        await _repair(writer, "adopt-disk")

    assert _ops(writer) == ["recovery_adopt"]
    assert _manifests(writer) == ["operation-b"]


# --- the request an adopt-disk repair closed ------------------------------------


@pytest.fixture
async def app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    async for opened in _open(tmp_vault):
        yield opened


def _delegate(scoped: Any) -> Any:
    """Return the filesystem writer behind the scoped one."""
    return scoped._delegate


async def _interrupt_and_repair(
    app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
    writer: Any,
    call: Any,
    action: RecoveryRepairAction,
) -> str:
    """Stop ``call`` before its journal record, edit its note, and repair."""
    with monkeypatch.context() as patch:
        _fail_append_once(writer, patch)
        assert "error" in await call()
    (manifest,) = writer._operation_journal.pending_paths()
    pending = writer._operation_journal.read_pending(manifest)
    note = app.vault_root / pending.rel_path
    edited = note.read_bytes() + b"\nEdited outside.\n"
    note.write_bytes(edited)
    await writer.repair_recovery(
        pending.operation_id,
        action,
        expected_disk_hash=sha256_bytes(edited),
        actor="repair-test",
    )
    return str(pending.rel_path)


async def _journal_note(app: DatacronApp) -> str:
    rel_path = "_memory/facts/log.md"
    note = app.vault_root / rel_path
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_bytes(b"# Log\n\n## Entries\n\nFirst.\n")
    return rel_path


async def _adopted_append(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch, action: RecoveryRepairAction
) -> tuple[str, Any]:
    rel_path = await _journal_note(app)
    writer: Any = _delegate(app.vault_writer)

    async def call(request_id: str = "append-1") -> Any:
        return await _append_journal_impl(
            app, rel_path=rel_path, heading="Entries", entry="Only once.", request_id=request_id
        )

    await _interrupt_and_repair(app, monkeypatch, writer, call, action)
    return rel_path, call


def _count(app: DatacronApp, rel_path: str, text: str) -> int:
    return (app.vault_root / rel_path).read_bytes().decode("utf-8").count(text)


async def test_the_same_request_does_not_write_twice_after_adopt_disk(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel_path, call = await _adopted_append(app, monkeypatch, "adopt-disk")

    retry = await call()

    assert retry["error"]["type"] == "WriteConflictError", retry
    assert _CLOSED in retry["error"]["message"]
    assert not retry["error"].get("replayed")
    assert _count(app, rel_path, "Only once.") == 1
    assert "error" not in await call("append-2")


async def test_a_retry_after_restore_before_is_a_first_write(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel_path, call = await _adopted_append(app, monkeypatch, "restore-before")

    retry = await call()

    assert "error" not in retry, retry
    assert not retry.get("replayed")
    assert _count(app, rel_path, "Only once.") == 1


async def test_runbook_capture_refuses_a_closed_request(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer: Any = _delegate(app.runbook_writer)

    async def call() -> Any:
        return await _capture(app, "error_fix", fields=_FIELDS, request_id="rb-closed")

    await _interrupt_and_repair(app, monkeypatch, writer, call, "adopt-disk")

    retry = await call()

    assert retry["error"]["type"] == "WriteConflictError", retry
    assert _CLOSED in retry["error"]["message"]
    assert _count(app, _TROUBLESHOOTING, "Queue stalls") == 1


async def test_remember_refuses_a_closed_request(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer: Any = _delegate(app.vault_writer)

    async def call() -> Any:
        return await _remember_impl(app, content="Keep this once.", request_id="rem-closed")

    rel_path = await _interrupt_and_repair(app, monkeypatch, writer, call, "adopt-disk")

    note = (app.vault_root / rel_path).read_bytes()

    retry = await call()

    assert retry["error"]["type"] == "WriteConflictError", retry
    assert _CLOSED in retry["error"]["message"]
    assert (app.vault_root / rel_path).read_bytes() == note
    assert len(list((app.vault_root / rel_path).parent.glob("*keep-this-once*"))) == 1


async def test_a_new_process_still_refuses_the_closed_request(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _adopted_append(app, monkeypatch, "adopt-disk")
    fresh = FilesystemVaultWriter(app.vault_root, app.settings)

    with pytest.raises(WriteConflictError, match=_CLOSED):
        await fresh.settle_pending_request(hash_text("append-1"))
    assert await fresh.settle_pending_request(hash_text("never-used")) is False
