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
"""Write path against real Windows handles, junctions and leftover receipts."""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.cli import app
from datacron.core import batch_transaction, durability
from datacron.core.bounded_io import BOUNDED_READ_CHUNK_BYTES, read_at_most
from datacron.core.durability import RecoveryRequiredError
from datacron.core.vault_writer import EXPECTED_ABSENT, WriteConflictError

from .test_batch_transaction import (
    _CONFIRMATION_TOKEN,
    _FIRST_ID,
    _PROJECTED_REPORT_SHA256,
    _SECOND_ID,
    _apply,
    _context,
    _create_bundle,
    _leave_pending,
    _move_bundle_with_sidecar,
    _note,
    _pending_path,
    _transaction,
)
from .test_vault_writer import _operation_context, _pending_record, _writer

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing")

_RELEASE_AFTER_SECONDS = 0.2
_SHARE_NOTHING = 0
_SHARE_READ_WRITE = 0x1 | 0x2


def _open_handle(path: Path, share: int) -> Callable[[], object]:
    """Open ``path`` with a real Win32 sharing mode and return what closes it."""
    closers: list[Callable[[], object]] = []
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create_file.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        generic_read, open_existing, normal = 0x80000000, 3, 0x80
        handle = create_file(str(path), generic_read, share, None, open_existing, normal, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())

        closers.append(partial(close_handle, handle))
    if not closers:
        raise AssertionError("real sharing modes exist on Windows only")
    return closers[0]


@contextmanager
def _held(
    path: Path, *, share: int = _SHARE_NOTHING, release_after: float | None = None
) -> Iterator[None]:
    """Hold ``path`` open through a real Win32 handle, as another program would."""
    close_handle = _open_handle(path, share)
    lock = threading.Lock()
    closers = [close_handle]

    def release() -> None:
        with lock:
            while closers:
                closers.pop()()

    timer = None if release_after is None else threading.Timer(release_after, release)
    if timer is not None:
        timer.start()
    try:
        yield
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()
        release()


@windows_only
@pytest.mark.parametrize(
    "operation",
    [
        durability.read_bytes_with_windows_retry,
        lambda path: batch_transaction._read_bounded_file(path, limit=100, label="note"),
        batch_transaction._stream_sha256,
        durability.unlink_with_windows_retry,
        lambda path: durability.atomic_durable_write(path, b"new"),
    ],
    ids=["read", "batch-read", "batch-hash", "unlink", "replace"],
)
def test_a_handle_released_after_a_moment_is_waited_out(
    tmp_path: Path, operation: Callable[[Path], object]
) -> None:
    target = tmp_path / "note.md"
    target.write_bytes(b"exact")

    with _held(target, release_after=_RELEASE_AFTER_SECONDS):
        operation(target)


@windows_only
@pytest.mark.parametrize("boundary", ["apply", "preview"])
async def test_a_briefly_unreadable_note_is_named_instead_of_an_internal_error(
    tmp_path: Path, boundary: str
) -> None:
    vault = tmp_path / "vault"
    other = vault / "notes" / "other.md"
    other.parent.mkdir(parents=True)
    other.write_bytes(_note(_SECOND_ID, "Other"))
    bundle = _move_bundle_with_sidecar(vault)
    writer = _writer(vault)
    # The preview reads the live configuration; apply also scans every note.
    held = vault / "notes" / "other.md" if boundary == "apply" else vault / ".datacron"
    held = held if boundary == "apply" else held / "VAULT.yaml"

    async def attempt() -> None:
        if boundary == "apply":
            await _apply(writer, bundle)
        else:
            _transaction(writer).validate_capacity(
                bundle,
                confirmation_token=_CONFIRMATION_TOKEN,
                projected_report_sha256=_PROJECTED_REPORT_SHA256,
                operation=_context(bundle),
            )

    with _held(held), pytest.raises(batch_transaction.BatchConflictError, match=held.name):
        await attempt()


@windows_only
async def test_a_recovery_interrupted_halfway_is_finished_by_the_next_write(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    bundle = _move_bundle_with_sidecar(vault)
    await _leave_pending(_writer(vault), bundle)
    writer = _writer(vault)

    with (
        _held(vault / "notes" / "old.md", share=_SHARE_READ_WRITE),
        pytest.raises(PermissionError),
    ):
        await writer.recover_operations()
    await writer.write_note_atomic("after.md", "later\n", overwrite=False)

    assert sorted(path.name for path in (vault / "notes").glob("*.md")) == ["new.md"]
    assert not _pending_path(vault, bundle).exists()


async def test_a_marked_receipt_without_journal_records_is_not_erased(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    bundle = _create_bundle(vault, _note(_FIRST_ID, "After"))
    await _leave_pending(_writer(vault), bundle)
    writer = _writer(vault)
    transaction = _transaction(writer)
    pending = transaction._read_pending_stable(_pending_path(vault, bundle))
    transaction._write_result(pending.to_result(already_committed=False))
    writer._operation_journal.mark_committed_debris(bundle.manifest_sha256)

    with pytest.raises(RecoveryRequiredError):
        await writer.write_note_atomic("other.md", "later\n", overwrite=False)

    assert _pending_path(vault, bundle).is_file()


@pytest.mark.parametrize("kind", ["note", "batch"])
async def test_a_receipt_already_marked_is_tried_once_per_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    writer = _writer(vault)
    refused: list[str] = []
    real_unlink = Path.unlink

    def held(self: Path, missing_ok: bool = False) -> None:
        if self.parent.name == "pending" and self.suffix == ".json":
            refused.append(self.name)
            error = PermissionError(13, "held")
            error.winerror = 32  # type: ignore[attr-defined, unused-ignore]
            raise error
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(durability, "_READ_RETRY_INITIAL_SLEEP_SECONDS", 0.0)
    monkeypatch.setattr(durability, "_READ_RETRY_MAX_SLEEP_SECONDS", 0.0)
    monkeypatch.setattr(Path, "unlink", held)
    if kind == "note":
        await writer.write_note_atomic(
            "first.md", "first\n", overwrite=False, operation=_operation_context()
        )
    else:
        await _apply(writer, _create_bundle(vault, _note(_FIRST_ID, "After")))
    leftover = refused[0]
    refused.clear()

    await writer.write_note_atomic("second.md", "second\n", overwrite=False)

    assert refused.count(leftover) == 1


def _junction(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


@pytest.mark.parametrize("fault", ["missing-config", pytest.param("junction", marks=windows_only)])
async def test_a_refusal_is_not_reported_as_an_unreadable_file(tmp_path: Path, fault: str) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    bundle = _move_bundle_with_sidecar(vault)
    await _leave_pending(_writer(vault), bundle)
    if fault == "missing-config":
        (vault / ".datacron" / "VAULT.yaml").unlink()
    else:
        (vault / "notes").rename(tmp_path / "moved")
        _junction(vault / "notes", tmp_path / "moved")
    writer = _writer(vault)

    with contextlib.suppress(OSError):
        await writer.recover_operations()

    assert "pending_batch_read_unavailable" not in {item.reason for item in writer.recovery_blocked}
    assert writer._batch_transaction.recovery_deferred_by_read is False


class _SizeRecorder(io.FileIO):
    sizes: list[int]

    def read(self, size: int | None = -1) -> bytes:
        self.sizes.append(-1 if size is None else size)
        return super().read(size) or b""


def test_the_first_read_asks_for_the_whole_file_at_once(tmp_path: Path) -> None:
    target = tmp_path / "note.md"
    content = b"x" * (BOUNDED_READ_CHUNK_BYTES * 8)
    target.write_bytes(content)

    with _SizeRecorder(os.fspath(target)) as stream:
        stream.sizes = []
        assert read_at_most(stream, len(content) * 4) == content

    assert stream.sizes == [len(content) + 1]


def test_a_file_that_grew_after_it_was_measured_is_read_to_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "note.md"
    target.write_bytes(b"x" * 10)
    real_fstat = os.fstat

    def stale(descriptor: int) -> os.stat_result:
        values = list(real_fstat(descriptor))
        values[6] = 3
        return os.stat_result(values)

    monkeypatch.setattr(os, "fstat", stale)

    with target.open("rb") as stream:
        assert read_at_most(stream, 100) == b"x" * 10


async def _blocked_by_a_missing_note(vault: Path, content: bytes = b"before\n") -> str:
    writer = _writer(vault)
    journal = writer._operation_journal
    journal.store_history(content)
    record = _pending_record(
        operation_id="renamed-note", rel_path="gone/note.md", before=content, after=b"after\n"
    )
    journal.write_pending(record)
    assert await writer.inspect_recovery()
    return record.operation_id


async def test_the_absent_repair_never_replaces_a_file_created_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    operation_id = await _blocked_by_a_missing_note(vault)
    target = vault / "gone" / "note.md"
    real_fsync = os.fsync

    def created_meanwhile(descriptor: int) -> None:
        real_fsync(descriptor)
        if not target.exists() and list(target.parent.glob(".note.md.*.tmp")):
            target.write_bytes(b"someone else's\n")

    monkeypatch.setattr(os, "fsync", created_meanwhile)

    with pytest.raises(WriteConflictError):
        await _writer(vault).repair_recovery(
            operation_id, "restore-before", expected_disk_hash=EXPECTED_ABSENT, actor="test"
        )

    assert target.read_bytes() == b"someone else's\n"


def test_restoring_a_renamed_note_warns_about_the_shared_id(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    content = _note(_FIRST_ID, "Renamed")
    operation_id = asyncio.run(_blocked_by_a_missing_note(vault, content))
    (vault / "renamed.md").write_bytes(content)

    result = CliRunner().invoke(
        app,
        [
            "ops",
            "repair",
            "--vault",
            str(vault),
            "--operation-id",
            operation_id,
            "--action",
            "restore-before",
            "--expected-disk-hash",
            EXPECTED_ABSENT,
            "--confirm",
            operation_id,
        ],
    )

    assert result.exit_code == 0, result.stdout
    assert "renamed.md" in result.stdout


@windows_only
async def test_a_linked_cleanup_folder_does_not_fail_a_committed_write(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    writer = _writer(vault)
    await writer.write_note_atomic(
        "first.md", "first\n", overwrite=False, operation=_operation_context()
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _junction(vault / ".datacron" / "oplog" / "cleanup", elsewhere)
    journal = writer._operation_journal
    record = _pending_record(operation_id="held", rel_path="first.md", before=None, after=b"x")
    journal.write_pending(record)

    with _held(journal.pending_path("held"), share=_SHARE_READ_WRITE):
        writer._drop_committed_pending("held")

    assert journal.is_committed_debris("held") is False
    assert not list(elsewhere.iterdir())


async def test_marks_without_a_receipt_are_swept(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    writer = _writer(vault)
    journal = writer._operation_journal
    journal.mark_committed_debris("long-gone")
    marker = vault / ".datacron" / "oplog" / "cleanup" / "long-gone"
    assert marker.is_file()

    await writer.recover_operations()

    assert not marker.exists()


async def test_a_leftover_batch_receipt_does_not_block_the_next_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    bundle = _create_bundle(vault, _note(_FIRST_ID, "After"))
    writer = _writer(vault)

    def refuse(_batch_id: str, *, retry: bool = True) -> None:
        raise PermissionError(13, "held")

    monkeypatch.setattr(_transaction(writer), "_remove_pending", refuse)
    await _apply(writer, bundle)
    (vault / "notes" / "new.md").unlink()

    _transaction(writer).validate_capacity(
        bundle,
        confirmation_token=_CONFIRMATION_TOKEN,
        projected_report_sha256=_PROJECTED_REPORT_SHA256,
        operation=_context(bundle),
    )
