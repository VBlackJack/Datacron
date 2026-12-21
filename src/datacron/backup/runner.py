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
"""Export, the regular backup run, rotation and verification of archives."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from datacron.backup import BackupError, Notice
from datacron.backup.archive import (
    Manifest,
    PhaseHook,
    Snapshot,
    publish_file,
    snapshot_vault,
    verify_archive,
    write_archive,
)
from datacron.backup.destinations import check_destination, is_synced
from datacron.backup.layout import VaultSources, discover_sources, ensure_writable
from datacron.backup.rotation import expired
from datacron.backup.settings import (
    ArchiveRecord,
    BackupProfile,
    hold_run_lock,
    key_digest,
    local_backups_dir,
    read_profiles,
    update_profile,
)
from datacron.core.config import Settings
from datacron.core.vault_writer import VaultLockBusyError

__all__ = [
    "RunOutcome",
    "export_archive",
    "is_due",
    "run_backup",
    "verify_named_archive",
]

KIND_DESTINATION: Final[str] = "destination"
KIND_LOCAL: Final[str] = "local"
STATUS_DONE: Final[str] = "done"
STATUS_NOT_DUE: Final[str] = "not_due"
STATUS_BUSY: Final[str] = "busy"
# A daily task finishes a little less than 24 hours before its next start.
DUE_SLACK: Final[timedelta] = timedelta(hours=1)
_STAMP: Final[str] = "%Y%m%dT%H%M%SZ"
_ARCHIVE_NAME: Final[re.Pattern[str]] = re.compile(
    r"^datacron-[0-9a-f]{8}-\d{8}T\d{6}Z-[0-9a-f]{8}-(full|light)\.zip$"
)


@dataclass(slots=True)
class RunOutcome:
    """What one run of the regular backup did."""

    status: str
    archives: list[ArchiveRecord] = field(default_factory=list)
    notices: list[Notice] = field(default_factory=list)
    documents_left_out: int = 0


def export_archive(
    output: Path,
    sources: VaultSources,
    settings: Settings,
    *,
    include_history: bool = True,
    on_phase: PhaseHook | None = None,
) -> tuple[Manifest, list[Notice], int]:
    """Write one verified archive at ``output``; return it, the notices, the notes left out."""
    ensure_writable(settings)
    target = output.expanduser().resolve()
    check_destination(target, [sources.vault_root, sources.memory_base])
    if os.path.lexists(target):
        raise BackupError("backup.error.output_exists", path=str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    with snapshot_vault(
        sources,
        include_history=include_history,
        lock_timeout_seconds=settings.vault_lock_timeout_seconds,
        on_phase=on_phase,
    ) as snapshot:
        with tempfile.TemporaryDirectory(prefix="datacron-backup-") as work:
            built = Path(work) / "archive.zip"
            manifest = write_archive(snapshot, built, include_history=include_history)
            publish_file(built, target)
        notices = list(snapshot.notices)
        if include_history and is_synced(target):
            notices.append(Notice("backup.notice.export_synced", {"path": str(target)}))
        return manifest, notices, snapshot.documents_left_out


def _existing(profile: BackupProfile | None) -> BackupProfile:
    if profile is None:
        raise BackupError("backup.error.not_configured")
    return profile


def is_due(profile: BackupProfile, now: datetime) -> bool:
    if profile.last_success is None:
        return True
    elapsed = now - datetime.fromisoformat(profile.last_success)
    return elapsed >= timedelta(hours=profile.interval_hours) - DUE_SLACK


def _publish(
    key: str,
    snapshot: Snapshot,
    directory: Path,
    kind: str,
    *,
    history: bool,
) -> ArchiveRecord:
    name = (
        f"datacron-{key_digest(key)}-{snapshot.created.strftime(_STAMP)}-"
        f"{snapshot.set_id[:8]}-{'full' if history else 'light'}.zip"
    )
    with tempfile.TemporaryDirectory(prefix="datacron-backup-") as work:
        built = Path(work) / name
        manifest = write_archive(snapshot, built, include_history=history)
        size = publish_file(built, directory / name)
    record = ArchiveRecord(
        name=name,
        directory=str(directory),
        size=size,
        created=manifest.created,
        set_id=manifest.set_id,
        kind=kind,
        history=history,
        pending=manifest.pending_operation,
    )

    def add(current: BackupProfile | None) -> BackupProfile:
        profile = _existing(current)
        profile.archives.append(record)
        return profile

    # Recorded at once: an archive the catalog misses would never be rotated.
    update_profile(key, add)
    return record


def _rotate(key: str, directory: Path, kind: str) -> list[Notice]:
    """Delete the aged-out archives this catalog wrote into ``directory``."""
    profile = read_profiles()[0][key]
    held = [r for r in profile.archives if r.kind == kind and r.directory == str(directory)]
    notices: list[Notice] = []
    forgotten: set[str] = set()
    present: list[ArchiveRecord] = []
    for record in held:
        try:
            size = record.path.stat().st_size
        except FileNotFoundError:
            forgotten.add(record.name)
            continue
        except OSError:
            continue
        if size != record.size or not _ARCHIVE_NAME.fullmatch(record.name):
            # Not the file this catalog wrote: keep it, and stop counting it.
            notices.append(Notice("backup.notice.not_ours", {"path": str(record.path)}))
            forgotten.add(record.name)
            continue
        present.append(record)
    for record in expired(present, local=kind == KIND_LOCAL):
        try:
            record.path.unlink()
        except OSError as exc:
            notices.append(
                Notice(
                    "backup.notice.rotation_failed",
                    {"path": str(record.path), "detail": str(exc)},
                )
            )
            continue
        forgotten.add(record.name)

    def drop(held_profile: BackupProfile | None) -> BackupProfile:
        current = _existing(held_profile)
        current.archives = [
            r
            for r in current.archives
            if not (r.kind == kind and r.directory == str(directory) and r.name in forgotten)
        ]
        return current

    if forgotten:
        update_profile(key, drop)
    return notices


def _destination_folder(profile: BackupProfile, sources: VaultSources) -> Path:
    destination = Path(profile.destination)
    check_destination(destination, [sources.vault_root, sources.memory_base])
    if not destination.is_dir():
        # Never rebuild a whole path: an unplugged drive or share must be reported.
        if not destination.parent.is_dir():
            raise BackupError("backup.error.destination_unavailable", path=str(destination))
        destination.mkdir()
    return destination


def run_backup(
    key: str,
    settings: Settings,
    *,
    if_due: bool = False,
    now: datetime | None = None,
    on_phase: PhaseHook | None = None,
) -> RunOutcome:
    """Run the configured backup of one vault. ``settings`` must be bound to that vault."""
    moment = now or datetime.now(UTC)
    try:
        with hold_run_lock(key):
            profile = read_profiles()[0].get(key)
            if profile is None:
                raise BackupError("backup.error.not_configured")
            if if_due and not is_due(profile, moment):
                return RunOutcome(STATUS_NOT_DUE)
            try:
                outcome = _run_locked(key, profile, settings, moment, on_phase)
            except (BackupError, OSError) as exc:
                detail = str(exc)

                def failed(held: BackupProfile | None) -> BackupProfile:
                    current = _existing(held)
                    current.last_error = detail
                    return current

                update_profile(key, failed)
                raise

            def succeeded(held: BackupProfile | None) -> BackupProfile:
                current = _existing(held)
                current.last_success = moment.isoformat(timespec="seconds")
                current.last_error = None
                return current

            update_profile(key, succeeded)
            return outcome
    except VaultLockBusyError:
        return RunOutcome(STATUS_BUSY)


def _run_locked(
    key: str,
    profile: BackupProfile,
    settings: Settings,
    moment: datetime,
    on_phase: PhaseHook | None,
) -> RunOutcome:
    ensure_writable(settings)
    sources, notices = discover_sources(
        Path(profile.vault_root),
        None if profile.memory_root is None else Path(profile.memory_root),
        settings,
        extra_write_folders=tuple(Path(folder) for folder in profile.write_folders),
        runbook_vault=None if profile.runbook_vault is None else Path(profile.runbook_vault),
    )
    destination = _destination_folder(profile, sources)
    synced = profile.synced or is_synced(destination)
    if synced and not profile.cleartext_acknowledged:
        raise BackupError("backup.error.acknowledge_required", path=str(destination))
    light = synced and not profile.with_history
    local: Path | None = None
    if light:
        local = local_backups_dir(key)
        check_destination(local, [sources.vault_root, sources.memory_base])
        local.mkdir(parents=True, exist_ok=True)
    outcome = RunOutcome(STATUS_DONE, notices=notices)
    with snapshot_vault(
        sources,
        lock_timeout_seconds=settings.vault_lock_timeout_seconds,
        now=moment,
        on_phase=on_phase,
    ) as snapshot:
        # The complete copy first: it survives a destination that fails.
        if local is not None:
            outcome.archives.append(_publish(key, snapshot, local, KIND_LOCAL, history=True))
        outcome.archives.append(
            _publish(key, snapshot, destination, KIND_DESTINATION, history=not light)
        )
        outcome.notices.extend(snapshot.notices)
        outcome.documents_left_out = snapshot.documents_left_out
    if synced:
        outcome.notices.append(
            Notice("backup.notice.upload_unconfirmed", {"path": str(destination)})
        )
    for folder, kind in ((destination, KIND_DESTINATION), (local, KIND_LOCAL)):
        if folder is not None:
            outcome.notices.extend(_rotate(key, folder, kind))
    return outcome


def verify_named_archive(target: str) -> tuple[Path, Manifest]:
    """Verify an archive given by path, or by the name the catalog knows it by."""
    profiles = read_profiles()[0]
    path = Path(target).expanduser()
    if not path.is_file():
        known = [r.path for p in profiles.values() for r in p.archives if r.name == target]
        if known:
            path = known[0]
    path = path.resolve()

    def mark(verified: bool) -> None:
        for key, profile in profiles.items():
            names = {r.name for r in profile.archives if r.path.resolve() == path}
            if not names:
                continue

            def change(stored: BackupProfile | None, held: set[str] = names) -> BackupProfile:
                current = _existing(stored)
                for record in current.archives:
                    if record.name in held:
                        record.verified = verified
                return current

            update_profile(key, change)

    try:
        manifest = verify_archive(path)
    except BackupError as exc:
        if exc.key != "backup.error.archive_missing":
            mark(False)
        raise
    mark(True)
    return path, manifest
