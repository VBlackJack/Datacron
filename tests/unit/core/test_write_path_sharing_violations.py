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
"""Write path under files another program holds open, and its bounded reads."""

from __future__ import annotations

import asyncio
import errno
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from datacron.cli import app
from datacron.core import batch_transaction, durability
from datacron.core.bounded_io import BOUNDED_READ_CHUNK_BYTES
from datacron.core.hashing import sha256_bytes
from datacron.core.manifest_types import MAX_INVENTORY_NOTE_BYTES
from datacron.core.operation_log import OperationLogError
from datacron.core.vault_writer import EXPECTED_ABSENT, WriteConflictError
from datacron.organization import manifest

from .test_batch_transaction import (
    _FIRST_ID,
    _SECOND_ID,
    _apply,
    _create_bundle,
    _leave_pending,
    _note,
)
from .test_vault_writer import _operation_context, _pending_record, _writer


class _HeldOpenError(PermissionError):
    def __init__(self, winerror: int) -> None:
        super().__init__(errno.EACCES, f"simulated Windows error {winerror}")
        self.winerror = winerror


class _SizeRecorder:
    def __init__(self, stream: Any, sizes: list[int]) -> None:
        self._stream = stream
        self._sizes = sizes

    def __enter__(self) -> _SizeRecorder:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stream.close()

    def fileno(self) -> int:
        descriptor: int = self._stream.fileno()
        return descriptor

    def read(self, size: int = -1) -> bytes:
        self._sizes.append(size)
        data: bytes = self._stream.read(size)
        return data


def _fail_open(
    monkeypatch: pytest.MonkeyPatch, target: Path, *, times: int, winerror: int = 32
) -> list[int]:
    """Make opening ``target`` fail ``times`` times, as a sync client holding it would."""
    real_open = Path.open
    attempts: list[int] = []

    def held(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == target and len(attempts) < times:
            attempts.append(winerror)
            raise _HeldOpenError(winerror)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", held)
    return attempts


def _hold_against_delete(
    monkeypatch: pytest.MonkeyPatch, matches: Callable[[Path], bool], *, times: int = 10**6
) -> list[Path]:
    real_unlink = Path.unlink
    refused: list[Path] = []

    def held(self: Path, missing_ok: bool = False) -> None:
        if matches(self) and len(refused) < times:
            refused.append(self)
            raise _HeldOpenError(32)
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)
    return refused


@pytest.fixture(autouse=True)
def _windows_retry_without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(durability, "_READ_RETRY_INITIAL_SLEEP_SECONDS", 0.0)
    monkeypatch.setattr(durability, "_READ_RETRY_MAX_SLEEP_SECONDS", 0.0)


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing violations")


@pytest.mark.parametrize(
    "reader", [manifest._read_bounded_bytes, batch_transaction._read_bounded_file]
)
def test_a_bounded_read_never_asks_for_its_whole_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reader: Callable[..., bytes],
) -> None:
    target = tmp_path / "note.md"
    content = b"x" * (BOUNDED_READ_CHUNK_BYTES * 2 + 7)
    target.write_bytes(content)
    sizes: list[int] = []
    real_open = Path.open
    monkeypatch.setattr(
        Path, "open", lambda self, *a, **k: _SizeRecorder(real_open(self, *a, **k), sizes)
    )

    assert reader(target, limit=MAX_INVENTORY_NOTE_BYTES, label="note") == content
    assert sizes
    assert max(sizes) <= len(content) + 1


@pytest.mark.parametrize(
    ("reader", "error"),
    [
        (manifest._read_bounded_bytes, manifest.OrganizationManifestError),
        (batch_transaction._read_bounded_file, OperationLogError),
    ],
)
def test_a_bounded_read_still_refuses_one_byte_over_its_limit(
    tmp_path: Path, reader: Callable[..., bytes], error: type[Exception]
) -> None:
    target = tmp_path / "note.md"
    target.write_bytes(b"x" * 11)

    with pytest.raises(error, match="10"):
        reader(target, limit=10, label="note")


@windows_only
@pytest.mark.parametrize(
    "read",
    [
        lambda path: batch_transaction._read_bounded_file(path, limit=100, label="note"),
        batch_transaction._stream_sha256,
    ],
)
def test_a_batch_read_waits_out_a_sharing_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: Callable[[Path], object]
) -> None:
    target = tmp_path / "note.md"
    target.write_bytes(b"exact")
    expected = read(target)
    attempts = _fail_open(monkeypatch, target, times=2)

    assert read(target) == expected
    assert len(attempts) == 2


async def test_an_unreadable_note_is_not_a_mismatch_and_a_later_write_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    unrelated = vault / "notes" / "unrelated.md"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(_note(_SECOND_ID, "Unrelated"))
    bundle = _create_bundle(vault, _note(_FIRST_ID, "After"))
    await _leave_pending(_writer(vault), bundle)
    restarted = _writer(vault)
    with monkeypatch.context() as held:
        _fail_open(held, unrelated, times=10**6)
        assert await restarted.recover_operations() == 0

    assert {item.reason for item in restarted.recovery_blocked} == {
        "pending_batch_read_unavailable"
    }
    await restarted.write_note_atomic("other.md", "later\n", overwrite=False)

    assert (vault / "notes" / "new.md").is_file()
    assert restarted.recovery_blocked == ()


@windows_only
@pytest.mark.parametrize("folder", ["pending", "stage"])
async def test_a_batch_delete_waits_out_a_sharing_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    bundle = _create_bundle(vault, _note(_FIRST_ID, "After"))
    refused = _hold_against_delete(
        monkeypatch,
        lambda path: folder in path.parts and path.suffix in {".json", ".after"},
        times=2,
    )

    await _apply(_writer(vault), bundle)

    assert len(refused) == 2
    assert not list((vault / ".datacron" / "oplog" / "batches" / folder).rglob("*.*"))


@windows_only
def test_a_pending_receipt_delete_waits_out_a_sharing_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    journal = _writer(vault)._operation_journal
    record = _pending_record(operation_id="held", rel_path="note.md", before=None, after=b"a")
    journal.write_pending(record)
    refused = _hold_against_delete(monkeypatch, lambda path: path.name == "held.json", times=2)

    journal.remove_pending("held")

    assert len(refused) == 2
    assert not journal.pending_path("held").exists()


def _in_pending(path: Path) -> bool:
    return path.parent.name == "pending" and path.suffix == ".json"


@pytest.mark.parametrize("external_edit", [False, True])
async def test_a_committed_write_succeeds_while_its_receipt_cannot_be_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, external_edit: bool
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    target = vault / "note.md"
    writer = _writer(vault)
    pending = vault / ".datacron" / "oplog" / "pending"
    with monkeypatch.context() as held:
        _hold_against_delete(held, _in_pending)
        written = await writer.write_note_atomic(
            "note.md", "first\n", overwrite=False, operation=_operation_context()
        )
        assert written == sha256_bytes(target.read_bytes())
        assert len(list(pending.glob("*.json"))) == 1
        if external_edit:
            target.write_bytes(b"edited elsewhere\n")
        # Still held: the leftover is debris, not a reason to refuse.
        await writer.write_note_atomic("other.md", "second\n", overwrite=False)
        assert writer.recovery_blocked == ()
        assert await writer.inspect_recovery() == ()

    await writer.write_note_atomic("third.md", "third\n", overwrite=False)

    assert list(pending.glob("*.json")) == []


@pytest.mark.parametrize("external_edit", [False, True])
async def test_a_committed_batch_succeeds_while_its_receipt_cannot_be_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, external_edit: bool
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    bundle = _create_bundle(vault, _note(_FIRST_ID, "After"))
    writer = _writer(vault)
    pending = vault / ".datacron" / "oplog" / "batches" / "pending"
    with monkeypatch.context() as held:
        _hold_against_delete(held, _in_pending)
        result = await _apply(writer, bundle)
        assert result.members
        assert len(list(pending.glob("*.json"))) == 1
        if external_edit:
            (vault / "notes" / "new.md").write_bytes(b"edited elsewhere\n")
        await writer.write_note_atomic("other.md", "second\n", overwrite=False)
        assert await writer.recover_operations() == 0
        assert writer.recovery_blocked == ()

    await _writer(vault).write_note_atomic("third.md", "third\n", overwrite=False)

    assert list(pending.glob("*.json")) == []


async def _blocked_by_a_missing_note(vault: Path) -> str:
    writer = _writer(vault)
    journal = writer._operation_journal
    journal.store_history(b"before\n")
    record = _pending_record(
        operation_id="renamed-note", rel_path="gone/note.md", before=b"before\n", after=b"after\n"
    )
    journal.write_pending(record)
    blocked = await writer.inspect_recovery()
    assert [(item.disk_hash, item.restore_before_available) for item in blocked] == [(None, True)]
    return record.operation_id


async def test_restore_before_recreates_a_note_confirmed_absent(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    operation_id = await _blocked_by_a_missing_note(vault)
    writer = _writer(vault)

    result = await writer.repair_recovery(
        operation_id, "restore-before", expected_disk_hash=EXPECTED_ABSENT, actor="test"
    )

    assert result.before_hash is None
    assert (vault / "gone" / "note.md").read_bytes() == b"before\n"
    assert await writer.inspect_recovery() == ()
    await writer.write_note_atomic("other.md", "later\n", overwrite=False)


async def test_restore_before_refuses_a_note_that_appeared_since_inspection(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    operation_id = await _blocked_by_a_missing_note(vault)
    target = vault / "gone" / "note.md"
    target.parent.mkdir()
    target.write_bytes(b"someone else's\n")

    with pytest.raises(WriteConflictError, match="changed since inspection"):
        await _writer(vault).repair_recovery(
            operation_id, "restore-before", expected_disk_hash=EXPECTED_ABSENT, actor="test"
        )

    assert target.read_bytes() == b"someone else's\n"


async def test_adopt_disk_refuses_an_absent_expected_state(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    operation_id = await _blocked_by_a_missing_note(vault)

    with pytest.raises(ValueError, match="only restore-before"):
        await _writer(vault).repair_recovery(
            operation_id, "adopt-disk", expected_disk_hash=EXPECTED_ABSENT, actor="test"
        )


class _CountingId(str):
    calls = 0

    def casefold(self) -> str:
        type(self).calls += 1
        return super().casefold()


def test_the_projected_sidecar_check_reads_each_mapping_once() -> None:
    projected = tuple(
        batch_transaction._RecoveryIdentity(
            rel_path=f"notes/{index}.md",
            note_id=f"id-{index}",
            frontmatter_id=None,
            title="t",
            aliases=(),
        )
        for index in range(20)
    )
    mappings: dict[str, str] = {f"notes/{i}.md": _CountingId(f"id-{i}") for i in range(20)}
    mappings["elsewhere.md"] = _CountingId("ID-7")
    _CountingId.calls = 0

    error = batch_transaction._projected_sidecar_identity_error(projected, mappings)

    assert error == "projected note id 'id-7' is reserved by sidecar path 'elsewhere.md'"
    assert _CountingId.calls == len(mappings)


@windows_only
async def test_recovery_waits_out_a_sharing_violation_on_the_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    target = vault / "note.md"
    target.write_bytes(b"after\n")
    writer = _writer(vault)
    writer._operation_journal.write_pending(
        _pending_record(operation_id="held-note", rel_path="note.md", before=None, after=b"after\n")
    )
    real_read_bytes = Path.read_bytes
    attempts: list[Path] = []

    def held(self: Path) -> bytes:
        if self == target.resolve() and len(attempts) < 2:
            attempts.append(self)
            raise _HeldOpenError(32)
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", held)

    assert await writer.recover_operations() == 1
    assert len(attempts) == 2


def test_inspect_offers_the_absent_state_for_a_missing_note(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    asyncio.run(_blocked_by_a_missing_note(vault))

    result = CliRunner().invoke(app, ["ops", "inspect", "--vault", str(vault)])

    assert result.exit_code == 0, result.stdout
    assert f"--action restore-before --expected-disk-hash {EXPECTED_ABSENT}" in result.stdout
    assert "--action adopt-disk" not in result.stdout
