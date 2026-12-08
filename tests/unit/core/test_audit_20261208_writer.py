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
"""Writer core regressions: sidecar lock file, post-commit sweep, failed note write."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType
from typing import IO

import pytest

from datacron.core import vault_writer
from datacron.core.config import Settings, VaultConfig
from datacron.core.hashing import sha256_bytes
from datacron.core.operation_log import OperationContext, OperationLogError
from datacron.core.vault_writer import (
    FilesystemVaultWriter,
    VaultLockBusyError,
    hold_sidecar_lock,
)
from datacron.organization.manifest import (
    CreateExactOperation,
    NoteIdentity,
    OrganizationManifest,
    OrganizationPayload,
    ResolvedOrganizationOperation,
    ValidatedOrganizationBundle,
)

_LOCK_KEY = "audit-20261208"
_LOCK_TIMEOUT_SECONDS = 0.2
_NOTE_ID = "01HQXR7K9YZ8M2N3PQRSTV4WX5"
_CONFIRMATION_TOKEN = "c" * 64
_PROJECTED_REPORT_SHA256 = "d" * 64
_ACTIVE_CONFIG = """organization:
  scope: notes
  rules:
    - tag: memory/fact
      folder: notes
      naming: '{slug}.md'
"""


@contextmanager
def _foreign_hold(lock_path: Path) -> Iterator[None]:
    """Hold the lock the way another process would, on its own file handle."""
    with lock_path.open("a+b") as handle:
        _lock_first_byte(handle)
        try:
            yield
        finally:
            _unlock_first_byte(handle)


def _lock_first_byte(handle: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_first_byte(handle: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def test_empty_lock_file_is_locked_without_being_written(tmp_path: Path) -> None:
    sidecar = tmp_path / ".datacron"
    lock_dir = sidecar / "locks"
    lock_dir.mkdir(parents=True)
    lock_path = lock_dir / f"{sha256_bytes(_LOCK_KEY.encode('utf-8'))}.lock"
    lock_path.write_bytes(b"")

    with (
        _foreign_hold(lock_path),
        pytest.raises(VaultLockBusyError),
        hold_sidecar_lock(
            sidecar,
            anchor=tmp_path,
            key=_LOCK_KEY,
            timeout_seconds=_LOCK_TIMEOUT_SECONDS,
        ),
    ):
        pass

    with hold_sidecar_lock(
        sidecar,
        anchor=tmp_path,
        key=_LOCK_KEY,
        timeout_seconds=_LOCK_TIMEOUT_SECONDS,
    ):
        pass

    assert lock_path.stat().st_size == 0


def _note(note_id: str, title: str) -> bytes:
    return f"---\nid: {note_id}\ntitle: {title}\naliases: []\n---\n# {title}\n".encode()


def _create_bundle(root: Path, raw_bytes: bytes) -> ValidatedOrganizationBundle:
    payload_hash = sha256_bytes(raw_bytes)
    payload = OrganizationPayload(
        sha256=payload_hash,
        path=root / "bundle" / "payloads" / f"{payload_hash}.md",
        raw_bytes=raw_bytes,
        text=raw_bytes.decode("utf-8-sig"),
        suffix=".md",
    )
    operation = CreateExactOperation(
        kind="create_exact",
        target="notes/new.md",
        payload_sha256=payload.sha256,
        result=NoteIdentity(id=_NOTE_ID),
    )
    config_path = root / ".datacron" / "VAULT.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(_ACTIVE_CONFIG, encoding="utf-8", newline="\n")
    (root / "notes").mkdir(exist_ok=True)
    manifest = OrganizationManifest(
        schema="organization-apply-v1",
        operations=(operation,),
        config=None,
    )
    manifest_bytes = manifest.model_dump_json().encode("utf-8")
    identity_sidecar_path = root / ".datacron" / "ulids.json"
    return ValidatedOrganizationBundle(
        manifest_path=root / "bundle" / "manifest.json",
        bundle_root=root / "bundle",
        manifest_bytes=manifest_bytes,
        manifest_sha256=sha256_bytes(manifest_bytes),
        payload_set_sha256="e" * 64,
        manifest=manifest,
        payloads=MappingProxyType({(payload.sha256, payload.suffix): payload}),
        total_payload_bytes=len(raw_bytes),
        operations=(
            ResolvedOrganizationOperation(
                operation=operation,
                source_path=None,
                target_path=root / operation.target,
                payload=payload,
            ),
        ),
        config_path=None,
        config_payload=None,
        config_before_sha256=sha256_bytes(config_path.read_bytes()),
        target_config=VaultConfig.model_validate(
            {
                "organization": {
                    "scope": "notes",
                    "rules": [{"tag": "memory/fact", "folder": "notes", "naming": "{slug}.md"}],
                }
            }
        ),
        projected_notes=(),
        identity_sidecar_path=identity_sidecar_path,
        identity_sidecar_before_sha256=None,
        identity_sidecar_after_bytes=None,
        identity_sidecar_after_sha256=None,
        migrated_identity_sidecar_path=root / ".datacron" / "ulids.json.migrated",
        migrated_identity_sidecar_before_sha256=None,
        scope_note_preconditions=(),
        scope_note_count=0,
        scope_digest="f" * 64,
        identity_sidecar_case_canonicalizations=(),
    )


async def test_batch_apply_survives_a_failed_retention_sweep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    exact = _note(_NOTE_ID, "Exact")
    bundle = _create_bundle(vault, exact)
    writer = FilesystemVaultWriter(vault, Settings(write_paths=[vault / "notes"]))

    def failing_sweep(*_args: object, **_kwargs: object) -> list[str]:
        raise OperationLogError("sweep failed")

    monkeypatch.setattr(writer._operation_journal, "purge_history", failing_sweep)
    operation = OperationContext(
        op="apply_organization_manifest",
        tool="apply_organization_manifest",
        actor="writer-test",
        parameters={
            "manifest_sha256": bundle.manifest_sha256,
            "payload_set_sha256": bundle.payload_set_sha256,
            "scope_digest": bundle.scope_digest,
            "projected_report_sha256": _PROJECTED_REPORT_SHA256,
            "operation_count": 1,
            "total_payload_bytes": bundle.total_payload_bytes,
            "config_replaced": False,
        },
    )

    with caplog.at_level(logging.WARNING):
        result = await writer.apply_organization_manifest(
            bundle,
            confirmation_token=_CONFIRMATION_TOKEN,
            projected_report_sha256=_PROJECTED_REPORT_SHA256,
            precommit_validator=lambda: None,
            operation=operation,
            fault_injector=None,
        )

    assert result.manifest_sha256 == bundle.manifest_sha256
    assert (vault / "notes" / "new.md").read_bytes() == exact
    assert "History retention sweep failed" in caplog.text


def _single_write_context() -> OperationContext:
    return OperationContext(
        op="create",
        tool="create_note_ai",
        actor="writer-test",
        parameters={},
    )


def _pending_files(vault: Path) -> list[Path]:
    pending_dir = vault / ".datacron" / "oplog" / "pending"
    return sorted(pending_dir.glob("*.json")) if pending_dir.is_dir() else []


async def test_note_write_that_never_landed_leaves_no_pending_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = tmp_path / "vault"
    (vault / "notes").mkdir(parents=True)
    writer = FilesystemVaultWriter(vault, Settings(write_paths=[vault / "notes"]))
    target = (vault / "notes" / "a.md").resolve()
    real_write = vault_writer.atomic_durable_write
    failures = {"remaining": 1}

    def failing_write(path: Path, data: bytes) -> str:
        if Path(path).resolve() == target and failures["remaining"]:
            failures["remaining"] -= 1
            raise OSError("disk refused the write")
        return real_write(path, data)

    monkeypatch.setattr(vault_writer, "atomic_durable_write", failing_write)
    content = _note(_NOTE_ID, "A").decode()

    with pytest.raises(OSError, match="refused"):
        await writer.write_note_atomic(
            "notes/a.md",
            content,
            overwrite=False,
            operation=_single_write_context(),
        )

    assert _pending_files(vault) == []
    assert not target.exists()

    written = await writer.write_note_atomic(
        "notes/a.md",
        content,
        overwrite=False,
        operation=_single_write_context(),
    )
    assert written == sha256_bytes(content.encode())


async def test_note_write_that_landed_before_the_error_keeps_its_pending_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = tmp_path / "vault"
    (vault / "notes").mkdir(parents=True)
    writer = FilesystemVaultWriter(vault, Settings(write_paths=[vault / "notes"]))
    target = (vault / "notes" / "a.md").resolve()
    real_write = vault_writer.atomic_durable_write

    def write_then_fail(path: Path, data: bytes) -> str:
        written = real_write(path, data)
        if Path(path).resolve() == target:
            raise OSError("flush failed after the replacement")
        return written

    monkeypatch.setattr(vault_writer, "atomic_durable_write", write_then_fail)
    content = _note(_NOTE_ID, "A").decode()

    with pytest.raises(OSError, match="replacement"):
        await writer.write_note_atomic(
            "notes/a.md",
            content,
            overwrite=False,
            operation=_single_write_context(),
        )

    assert target.read_bytes() == content.encode()
    assert len(_pending_files(vault)) == 1
