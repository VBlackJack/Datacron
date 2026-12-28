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
"""An identical retry finishes the interrupted write it repeats."""

from __future__ import annotations

import errno
import sys
from collections.abc import AsyncIterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from datacron.core.config import Settings
from datacron.core.durability import RecoveryRequiredError
from datacron.core.hashing import hash_text
from datacron.core.paths import sidecar_dir
from datacron.core.scope import SingleTenantVaultScope
from datacron.core.vault_writer import FilesystemVaultWriter, hold_sidecar_lock
from datacron.indexing.chunker import MarkdownChunker
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.essential import _remember_impl
from datacron.mcp.tools.search import _search_text_impl

from .core.test_vault_writer import _operation_context, _pending_record
from .mcp.test_runbook_capture import _TROUBLESHOOTING, _capture, _open

_FIELDS = {"symptom": "Queue stalls", "cause": "Allow list", "fix": "Add the relay"}
_ESSENTIAL_TODAY = "datacron.mcp.tools.essential._today"


@pytest.fixture
async def app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    async for opened in _open(tmp_vault, vault_lock_timeout_seconds=0.3):
        yield opened


def _runbook_writer(app: DatacronApp) -> Any:
    writer: Any = app.runbook_writer
    return writer._delegate


def _memory_writer(app: DatacronApp) -> Any:
    writer: Any = app.vault_writer
    return writer._delegate


def _fail_append_once(writer: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the journal refuse the next record, after the note has been replaced."""
    real = writer._operation_journal.append_record
    failed: list[bool] = []

    def once(record: Any) -> Any:
        if not failed:
            failed.append(True)
            raise PermissionError("journal held")
        return real(record)

    monkeypatch.setattr(writer._operation_journal, "append_record", once)


def _pending(app: DatacronApp) -> list[Path]:
    return sorted((app.vault_root / ".datacron" / "oplog" / "pending").glob("*.json"))


def _text(app: DatacronApp, rel_path: str) -> str:
    return (app.vault_root / rel_path).read_bytes().decode("utf-8")


async def _interrupted_capture(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch, **kwargs: Any
) -> None:
    _fail_append_once(_runbook_writer(app), monkeypatch)
    failed = await _capture(app, "error_fix", fields=_FIELDS, **kwargs)
    assert "error" in failed
    assert len(_pending(app)) == 1


async def _records(app: DatacronApp) -> list[Any]:
    return list(await app.vault_writer.list_operations())


async def test_identical_runbook_retry_replays_and_settles(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-1")

    retry = await _capture(app, "error_fix", fields=_FIELDS, request_id="rb-1")

    assert retry["replayed"] is True, retry
    assert retry["indexed"] is False
    assert retry["action"] != "duplicate_skipped"
    assert _pending(app) == []
    (record,) = await _records(app)
    assert retry["operation_id"] == record.operation_id
    assert _text(app, _TROUBLESHOOTING).count("Queue stalls") == 1

    found = await _search_text_impl(app, query="Queue stalls", limit=5)
    assert any("50-troubleshooting" in str(hit) for hit in found["results"]), found


async def test_retry_after_an_outside_edit_names_the_blocked_operation(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-2")
    (operation,) = [path.stem for path in _pending(app)]
    (app.vault_root / _TROUBLESHOOTING).write_bytes(b"# Edited outside\n")

    retry = await _capture(app, "error_fix", fields=_FIELDS, request_id="rb-2")

    assert retry["error"]["code"] == "recovery_required", retry
    assert operation in retry["error"]["message"]


@pytest.mark.parametrize("retry_id", [None, "rb-other"])
async def test_retry_under_another_key_does_not_leave_the_file_frozen(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch, retry_id: str | None
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-3")

    retry = await _capture(app, "error_fix", fields=_FIELDS, request_id=retry_id)

    assert retry["action"] == "duplicate_skipped", retry
    assert retry["written"] is False
    assert _pending(app) == []
    assert len(await _records(app)) == 1


async def test_a_dry_run_settles_nothing(app: DatacronApp, monkeypatch: pytest.MonkeyPatch) -> None:
    await _interrupted_capture(app, monkeypatch)

    preview = await _capture(app, "error_fix", fields=_FIELDS, dry_run=True)

    assert preview["action"] == "duplicate_skipped"
    assert len(_pending(app)) == 1


async def test_a_note_never_written_is_written_once_by_the_retry(app: DatacronApp) -> None:
    writer = _runbook_writer(app)

    def stop(point: str) -> None:
        if point == "after_pending_write":
            raise RuntimeError("stopped")

    writer._operation_fault_injector = stop
    assert "error" in await _capture(app, "error_fix", fields=_FIELDS, request_id="rb-4")
    writer._operation_fault_injector = None

    retry = await _capture(app, "error_fix", fields=_FIELDS, request_id="rb-4")

    assert retry["written"] is True, retry
    assert not retry.get("replayed")
    assert _pending(app) == []
    assert _text(app, _TROUBLESHOOTING).count("Queue stalls") == 1


async def test_an_unrelated_blocked_operation_does_not_stop_the_replay(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-5")
    (app.vault_root / "other.md").write_bytes(b"external\n")
    _runbook_writer(app)._operation_journal.write_pending(
        _pending_record(
            operation_id="operation-unrelated",
            rel_path="other.md",
            before=b"before\n",
            after=b"after\n",
        )
    )

    retry = await _capture(app, "error_fix", fields=_FIELDS, request_id="rb-5")

    assert retry["replayed"] is True, retry
    assert [path.stem for path in _pending(app)] == ["operation-unrelated"]


def _record_locks(writer: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    taken: list[str] = []
    real = writer._advisory_lock

    @contextmanager
    def recording(key: str) -> Any:
        taken.append(key)
        with real(key):
            yield

    monkeypatch.setattr(writer, "_advisory_lock", recording)
    return taken


async def test_a_manifest_of_another_request_takes_no_mutation_lock(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-6")
    taken = _record_locks(_memory_writer(app), monkeypatch)

    assert await app.vault_writer.settle_pending_request(hash_text("someone-else")) is False

    assert taken == ["oplog"]
    assert len(_pending(app)) == 1


async def test_same_key_with_other_arguments_while_pending_is_refused(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-7")

    other = await _capture(
        app, "error_fix", fields={**_FIELDS, "fix": "Something else"}, request_id="rb-7"
    )

    assert "request_id was already used with different arguments" in other["error"]["message"]


async def test_busy_vault_is_typed_and_retryable_for_runbook_capture(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-8")
    sidecar = sidecar_dir(app.vault_root, settings=app.settings)

    with hold_sidecar_lock(sidecar, anchor=app.vault_root, key="mutation", timeout_seconds=1):
        busy = await _capture(app, "error_fix", fields=_FIELDS, request_id="rb-8")

    assert busy["error"]["code"] == "vault_lock_busy", busy
    assert busy["error"]["retryable"] is True


async def test_busy_vault_is_typed_and_retryable_for_remember(app: DatacronApp) -> None:
    sidecar = sidecar_dir(app.vault_root, settings=app.settings)

    with hold_sidecar_lock(sidecar, anchor=app.vault_root, key="oplog", timeout_seconds=1):
        busy = await _remember_impl(app, content="Rotate the certificate", request_id="rem-busy")

    assert busy["error"]["code"] == "vault_lock_busy", busy
    assert busy["error"]["retryable"] is True


async def test_remember_waiting_to_settle_reports_a_busy_vault(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_append_once(_memory_writer(app), monkeypatch)
    text = "Rotate the certificate"
    assert "error" in await _remember_impl(app, content=text, request_id="rem-wait")
    sidecar = sidecar_dir(app.vault_root, settings=app.settings)

    with hold_sidecar_lock(sidecar, anchor=app.vault_root, key="mutation", timeout_seconds=1):
        busy = await _remember_impl(app, content=text, request_id="rem-wait")

    assert busy["error"]["code"] == "vault_lock_busy", busy
    assert busy["error"]["retryable"] is True


def _hold_manifests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse every read of a pending manifest, as a scanner or a sync client does."""
    real_open = Path.open

    def open_held(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.parent.name == "pending" and self.suffix == ".json":
            raise PermissionError(errno.EACCES, "held")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_held)


@pytest.mark.parametrize("request_id", ["rb-new", None], ids=["new key", "entry already there"])
async def test_a_held_manifest_is_a_retryable_answer_for_runbook_capture(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch, request_id: str | None
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-10")
    _hold_manifests(monkeypatch)

    answer = await _capture(app, "error_fix", fields=_FIELDS, request_id=request_id)

    assert answer["error"]["code"] == "recovery_required", answer
    assert answer["error"]["retryable"] is True


async def test_a_held_manifest_is_a_retryable_answer_for_remember(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-11")
    _hold_manifests(monkeypatch)

    answer = await _remember_impl(app, content="Rotate the certificate", request_id="rem-held")

    assert answer["error"]["code"] == "recovery_required", answer
    assert answer["error"]["retryable"] is True


async def test_remember_retry_replays_under_a_numbered_name_and_across_midnight(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = build_app(
        settings=app.settings.model_copy(update={"write_paths": [app.vault_root]}),
        vault_root=app.vault_root,
        chunker=MarkdownChunker(),
        store=app.store,
    )
    object.__setattr__(app, "organization", None)
    monkeypatch.setattr(_ESSENTIAL_TODAY, lambda: "2026-10-20")
    first = await _remember_impl(app, content="Rotate the certificate")
    assert first["created"] is True, first
    _fail_append_once(_memory_writer(app), monkeypatch)
    text = "Rotate the certificate\nDetail"
    assert "error" in await _remember_impl(app, content=text, request_id="rem-1")
    monkeypatch.setattr(_ESSENTIAL_TODAY, lambda: "2026-10-21")

    retry = await _remember_impl(app, content=text, request_id="rem-1")

    assert retry["replayed"] is True, retry
    assert retry["created"] is True
    assert retry["rel_path"].endswith("-2.md")
    assert _pending(app) == []
    folder = (app.vault_root / retry["rel_path"]).parent
    assert not list(folder.glob("*certificate-3.md"))
    assert len(list(folder.glob("*certificate*.md"))) == 2


async def test_read_only_server_settles_nothing(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _interrupted_capture(app, monkeypatch, request_id="rb-9")
    oplog = app.vault_root / ".datacron" / "oplog"
    before = {path: path.read_bytes() for path in oplog.rglob("*") if path.is_file()}
    writer = FilesystemVaultWriter(
        app.vault_root,
        app.settings.model_copy(update={"read_only": True}),
    )

    assert await writer.settle_pending_request(hash_text("rb-9")) is False
    assert await writer.settle_pending_path(_TROUBLESHOOTING) is False

    assert {path: path.read_bytes() for path in oplog.rglob("*") if path.is_file()} == before


async def test_injected_scope_never_recovers_a_pending_batch_to_settle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    settings = Settings(read_paths=[vault], write_paths=[vault], vault_root=vault)
    scoped = build_app(
        settings=settings, vault_root=vault, scope=SingleTenantVaultScope(vault, settings)
    )
    delegate = _memory_writer(scoped)
    called: list[str] = []

    async def pending() -> bool:
        return True

    async def settle(key: str) -> bool:
        called.append(key)
        return True

    monkeypatch.setattr(delegate, "has_pending_organization_batches", pending)
    monkeypatch.setattr(delegate, "settle_pending_request", settle)
    monkeypatch.setattr(delegate, "settle_pending_path", settle)

    with pytest.raises(RecoveryRequiredError, match="canonical single-tenant vault scope"):
        await scoped.vault_writer.settle_pending_request(hash_text("key"))
    with pytest.raises(RecoveryRequiredError, match="canonical single-tenant vault scope"):
        await scoped.vault_writer.settle_pending_path("note.md")
    assert called == []


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows reports a sharing violation")
@pytest.mark.parametrize("mode", ["ab", "rb"])
async def test_a_journal_held_for_a_moment_does_not_fail_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    writer = FilesystemVaultWriter(tmp_path, Settings(write_paths=[tmp_path]))
    await writer.write_note_atomic("a.md", "a\n", overwrite=False, operation=_operation_context())
    journal = tmp_path / ".datacron" / "oplog" / "operations.jsonl"
    real_open = Path.open
    held: list[str] = []

    def open_held(self: Path, *args: Any, **kwargs: Any) -> Any:
        opened_mode = args[0] if args else kwargs.get("mode", "r")
        if self.name == journal.name and opened_mode == mode and not held:
            held.append(opened_mode)
            raise PermissionError(errno.EACCES, "held")
        return real_open(self, *args, **kwargs)

    # A new writer reads the journal tail from disk before it appends.
    fresh = FilesystemVaultWriter(tmp_path, Settings(write_paths=[tmp_path]))
    monkeypatch.setattr(Path, "open", open_held)

    await fresh.write_note_atomic("b.md", "b\n", overwrite=False, operation=_operation_context())

    assert held == [mode]
    assert len(await fresh.list_operations()) == 2
