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
from collections.abc import Callable, Collection
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from datacron.backup import BackupError, Notice, make_private
from datacron.backup.archive import (
    ArchiveEntry,
    Manifest,
    PhaseHook,
    Problem,
    Snapshot,
    Watch,
    git_repositories,
    holds_git,
    publish_file,
    remove_partial_copies,
    snapshot_vault,
    verify_archive,
    write_archive,
)
from datacron.backup.destinations import (
    check_destination,
    is_synced_for_panel,
    leads_to_onedrive,
    reaches_onedrive,
    require_marked,
    typed_folder,
)
from datacron.backup.layout import VaultSources, discover_sources, ensure_writable
from datacron.backup.leftovers import temporary_folder
from datacron.backup.rotation import expired
from datacron.backup.settings import (
    DEFAULT_INTERVAL_HOURS,
    MAX_INTERVAL_HOURS,
    ArchiveRecord,
    BackupProfile,
    EmptiedRecord,
    hold_run_lock,
    key_digest,
    local_backups_dir,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.backup.status import failure_of, note_error
from datacron.core.config import Settings
from datacron.core.paths import openable_path, strip_prefix_from_error
from datacron.core.vault_writer import VaultLockBusyError

__all__ = [
    "RunOutcome",
    "export_archive",
    "is_backup_name",
    "is_due",
    "record_failure",
    "run_backup",
    "verify_named_archive",
    "write_archive",
]

KIND_DESTINATION: Final[str] = "destination"
KIND_LOCAL: Final[str] = "local"
_PRIVATE_FOLDER_MODE: Final[int] = 0o700
# Shown when a folder is given where the archive file is expected.
_EXAMPLE_ARCHIVE_NAME: Final[str] = "datacron.zip"
STATUS_DONE: Final[str] = "done"
STATUS_NOT_DUE: Final[str] = "not_due"
STATUS_BUSY: Final[str] = "busy"
# A periodic task finishes a little less than one interval before its next start.
DUE_SLACK: Final[timedelta] = timedelta(hours=1)
DUE_SLACK_DIVISOR: Final[int] = 12
_STAMP: Final[str] = "%Y%m%dT%H%M%SZ"
_SET_ID_CHARS: Final[int] = 8
# Any archive this program names, to recognise what an interrupted copy left.
_ANY_ARCHIVE: Final[str] = r"datacron-[0-9a-f]{8}-\d{8}T\d{6}Z-[0-9a-f]{8}-(?:full|light)\.zip"
_ARCHIVE_NAME: Final[re.Pattern[str]] = re.compile(
    r"^datacron-[0-9a-f]{8}-\d{8}T\d{6}Z-[0-9a-f]{8}-(full|light)\.zip$"
)


def is_backup_name(name: str) -> bool:
    """Return whether ``name`` is one this program gives to a regular backup."""
    return _ARCHIVE_NAME.match(name) is not None


@dataclass(slots=True)
class RunOutcome:
    """What one run of the regular backup did."""

    status: str
    archives: list[ArchiveRecord] = field(default_factory=list)
    notices: list[Notice] = field(default_factory=list)
    documents_left_out: int = 0
    # The same count for the settings file, or None when it could not be made.
    left_out_to_record: int | None = None
    problems: tuple[Problem, ...] = ()
    held_folders: tuple[Path, ...] = ()
    held_mounts: tuple[Path, ...] = ()
    held_files: dict[str, int] = field(default_factory=dict)
    held_since: dict[str, str] = field(default_factory=dict)
    emptied: list[EmptiedRecord] = field(default_factory=list)


def export_target(output: Path, sources: VaultSources) -> Path:
    """Return the file an export may write, so a refusal can come before any question."""
    target = output.expanduser().resolve()
    check_destination(target, [sources.vault_root, sources.memory_base])
    if target.is_dir():
        example = str(target / _EXAMPLE_ARCHIVE_NAME)
        raise BackupError("backup.error.output_is_folder", path=str(target), example=example)
    if os.path.lexists(target):
        raise BackupError("backup.error.output_exists", path=str(target))
    return target


def export_archive(
    output: Path,
    sources: VaultSources,
    settings: Settings,
    *,
    include_history: bool = True,
    include_documents: bool = False,
    on_phase: PhaseHook | None = None,
    watch: Watch | None = None,
    publish: Callable[[Path, Path], None] | None = None,
) -> tuple[Manifest, list[Notice], int]:
    """Write one verified archive at ``output``; return it, the notices, the notes left out.

    Raises :class:`VaultLockBusyError` when a run or another export of this vault is going:
    one after the other, they would leave a waiting writer no room.

    With ``watch``, someone is waiting to leave with the archive: the run lock, which
    only spaces two runs, is not taken, and :class:`~datacron.backup.archive.Watch` says
    what else changes. ``publish`` is given the verified archive and the target, and
    writes what goes there in place of a copy of the archive.
    """
    ensure_writable(settings)
    target = export_target(output, sources)
    # Only ``publish`` writes by the long form: a plain export must refuse here, at once.
    folder = target.parent if publish is None else openable_path(target.parent)
    folder.mkdir(parents=True, exist_ok=True)
    sources = replace(sources, include_documents=include_documents)
    spaced = hold_run_lock(profile_key(sources.memory_base)) if watch is None else nullcontext()
    with (
        spaced,
        snapshot_vault(
            sources,
            include_history=include_history,
            lock_timeout_seconds=settings.vault_lock_timeout_seconds,
            on_phase=on_phase,
            watch=watch,
        ) as snapshot,
    ):
        with temporary_folder() as work:
            built = work / "archive.zip"
            manifest = write_archive(
                snapshot, built, include_history=include_history, on_phase=on_phase, watch=watch
            )
            if publish is not None:
                publish(built, target)
            elif watch is None:
                publish_file(built, target)
            else:
                publish_file(built, target, watch=watch)
        notices = list(snapshot.notices)
        if not include_history:
            notices.extend(_git_history_notices(manifest.files))
        # A link can lead from the name of a drive to a folder with a plain one.
        if include_history and (
            is_synced_for_panel(target)
            or is_synced_for_panel(typed_folder(output))
            or reaches_onedrive(target)
        ):
            notices.append(Notice("backup.notice.export_synced", {"path": str(target)}))
        return manifest, notices, snapshot.documents_left_out


def _git_history_notices(entries: tuple[ArchiveEntry, ...]) -> list[Notice]:
    """Say that an archive without stored note versions still carries git histories."""
    count = len(git_repositories(entries))
    return [Notice("backup.notice.git_history_in", {"count": count})] if count else []


def _existing(profile: BackupProfile | None) -> BackupProfile:
    if profile is None:
        raise BackupError("backup.error.not_configured")
    return profile


def is_due(profile: BackupProfile, now: datetime) -> bool:
    """Return whether a run is due; the daily interval follows the local calendar."""
    if profile.last_success is None:
        return True
    last = datetime.fromisoformat(profile.last_success)
    if last > now:
        return True  # the clock moved back: better one run too many
    if profile.interval_hours == DEFAULT_INTERVAL_HOURS:
        return last.astimezone().date() < now.astimezone().date()
    interval = timedelta(hours=min(profile.interval_hours, MAX_INTERVAL_HOURS))
    return now - last >= interval - min(DUE_SLACK, interval / DUE_SLACK_DIVISOR)


def _publish(
    key: str,
    snapshot: Snapshot,
    directory: Path,
    kind: str,
    *,
    history: bool,
    on_phase: PhaseHook | None,
    destination_id: str = "",
) -> ArchiveRecord:
    name = (
        f"datacron-{key_digest(key)}-{snapshot.created.strftime(_STAMP)}-"
        f"{snapshot.set_id[:_SET_ID_CHARS]}-{'full' if history else 'light'}.zip"
    )
    remove_partial_copies(directory, _ANY_ARCHIVE)
    with temporary_folder() as work:
        built = work / name
        manifest = write_archive(snapshot, built, include_history=history, on_phase=on_phase)
        size = publish_file(built, directory / name)
    # A folder the person chose keeps the rights of this computer.
    if kind == KIND_LOCAL:
        make_private(directory / name)
    record = ArchiveRecord(
        name=name,
        directory=str(directory),
        size=size,
        created=manifest.created,
        set_id=manifest.set_id,
        kind=kind,
        history=history,
        pending=manifest.pending_operation,
        complete=not manifest.incomplete,
        problems=len(manifest.problems),
        # Of the folder written in: the settings may name another one by now.
        destination_id=destination_id,
    )

    def add(current: BackupProfile | None) -> BackupProfile:
        profile = _existing(current)
        record.sequence = 1 + max((held.sequence for held in profile.archives), default=0)
        profile.archives.append(record)
        return profile

    # Recorded at once: an archive the catalog misses would never be rotated.
    update_profile(key, add)
    return record


def _rotate(
    key: str, directory: Path, kind: str, written: set[str], lacking: Collection[str] = ()
) -> list[Notice]:
    """Delete the aged-out archives this catalog wrote into ``directory``.

    Those of a ``lacking`` date stay: they last held a folder now empty or missing.

    A destination that lost its marker since the publication is a failure.
    """
    profile = read_profiles()[0][key]
    if kind == KIND_DESTINATION:
        try:
            require_marked(directory, profile.destination_id)
        except BackupError as exc:
            raise BackupError("backup.error.destination_lost", path=str(directory)) from exc
    elif not directory.is_dir():
        return []  # an absent folder says nothing about what it holds
    held = [r for r in profile.archives if r.kind == kind and r.directory == str(directory)]
    notices: list[Notice] = []
    forgotten: set[str] = set()
    present: list[ArchiveRecord] = []
    for record in held:
        try:
            size = record.path.stat().st_size
        except FileNotFoundError:
            # One written on another disk under this path is not here to be missed.
            if record.destination_id in ("", profile.destination_id):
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
    protected = written | {record.name for record in present if record.created in lacking}
    for record in expired(present, local=kind == KIND_LOCAL, protected=protected):
        try:
            record.path.unlink()
        except OSError as exc:
            notices.append(
                Notice(
                    "backup.notice.rotation_failed",
                    {"path": str(record.path), "detail": strip_prefix_from_error(exc)},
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


def _local_folder(key: str, sources: VaultSources) -> tuple[Path | None, list[Notice]]:
    """Return the folder of the complete local copies, or why there will be none."""
    local = local_backups_dir(key)
    try:
        check_destination(local, [sources.vault_root, sources.memory_base])
    except BackupError as exc:
        if exc.key != "backup.error.outside_allowed_roots":
            raise
        return None, [Notice("backup.notice.local_copy_refused", {"path": str(local)})]
    # It holds the notes and their history: a new one is for this account only.
    local.mkdir(mode=_PRIVATE_FOLDER_MODE, parents=True, exist_ok=True)
    return local, []


def _remember_folders(profile: BackupProfile, outcome: RunOutcome) -> None:
    """Refresh the folders an incomplete run found files in, forgetting none.

    An emptied folder comes with the date and count already known of it.
    """
    known = set(profile.held_folders)
    for folder in outcome.held_folders:
        name = str(folder)
        if name not in known:
            profile.held_folders.append(name)
        if folder in outcome.held_mounts and name not in profile.held_mounts:
            profile.held_mounts.append(name)
        profile.held_files[name] = outcome.held_files[name]
        profile.held_since[name] = outcome.held_since[name]


def record_failure(key: str, moment: datetime, exc: Exception) -> None:
    """Keep what stopped a backup of ``key``, for whoever looks later."""
    error, params = failure_of(exc)

    def failed(held: BackupProfile | None) -> BackupProfile:
        current = _existing(held)
        note_error(current, error, params, moment.isoformat(timespec="seconds"))
        return current

    # Failing to note a failure must not replace it, nor stop the other vaults.
    with suppress(BackupError, OSError):
        update_profile(key, failed)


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
            except Exception as exc:  # whatever stopped it, the owner must see it
                record_failure(key, moment, exc)
                raise

            def succeeded(held: BackupProfile | None) -> BackupProfile:
                current = _existing(held)
                current.last_success = moment.isoformat(timespec="seconds")
                current.documents_left_out = outcome.left_out_to_record
                current.last_error = None
                current.last_error_params = {}
                current.last_error_at = None
                current.emptied = outcome.emptied
                if not outcome.problems:
                    current.last_complete = current.last_success
                    current.held_folders = [str(folder) for folder in outcome.held_folders]
                    current.held_mounts = [str(folder) for folder in outcome.held_mounts]
                    current.held_files = outcome.held_files
                    current.held_since = outcome.held_since
                else:
                    _remember_folders(current, outcome)
                return current

            update_profile(key, succeeded)
            return outcome
    except VaultLockBusyError:
        return RunOutcome(STATUS_BUSY)


def _keep_synced(key: str) -> None:
    """Store that the folder is synced: the card of the panel reads no disk to know it."""

    def keep(held: BackupProfile | None) -> BackupProfile:
        current = _existing(held)
        current.synced = True
        return current

    update_profile(key, keep)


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
        stored_runbook_vault=(
            None if profile.runbook_vault is None else Path(profile.runbook_vault)
        ),
    )
    sources = replace(
        sources,
        include_documents=profile.include_documents,
        held=tuple(Path(folder) for folder in profile.held_folders),
        held_mounts=tuple(Path(folder) for folder in profile.held_mounts),
        held_files=profile.held_files,
        held_since=profile.held_since,
    )
    destination = Path(profile.destination)
    check_destination(destination, [sources.vault_root, sources.memory_base])
    synced = profile.synced or leads_to_onedrive(destination)
    if synced and not profile.synced:
        _keep_synced(key)
    # A synced folder that nobody accepted receives nothing, but the notes are still
    # copied on this computer.
    refused_yes = synced and not profile.cleartext_acknowledged
    # A synced folder accepted before backups took git histories receives nothing.
    unaccepted = synced and not profile.git_acknowledged
    light = synced and not profile.with_history
    local: Path | None = None
    if light or refused_yes:
        local, refused = _local_folder(key, sources)
        notices.extend(refused)
    if local is None:
        if refused_yes:
            raise BackupError("backup.error.acknowledge_required", path=str(destination))
        if unaccepted and sources.takes_everything:
            raise BackupError("backup.error.scope_not_acknowledged")
        # Nothing to publish elsewhere: fail before the work of a snapshot.
        require_marked(destination, profile.destination_id)
    outcome = RunOutcome(STATUS_DONE, notices=notices)
    with snapshot_vault(
        sources,
        lock_timeout_seconds=settings.vault_lock_timeout_seconds,
        now=moment,
        on_phase=on_phase,
    ) as snapshot:
        kept: ArchiveRecord | None = None
        if local is not None:
            # The complete copy first: a failing destination neither prevents it
            # nor lets the local folder grow.
            kept = _publish(key, snapshot, local, KIND_LOCAL, history=True, on_phase=on_phase)
            outcome.archives.append(kept)
            outcome.notices.extend(_rotate(key, local, KIND_LOCAL, {kept.name}, snapshot.lacking))
        try:
            taken = tuple(item.entry for item in snapshot.files.values())
            if refused_yes:
                raise BackupError("backup.error.acknowledge_required", path=str(destination))
            # What could not be read counts too: it may be all that names a repository.
            if unaccepted and (
                sources.takes_everything or holds_git((*snapshot.files, *snapshot.problems))
            ):
                raise BackupError("backup.error.scope_not_acknowledged")
            require_marked(destination, profile.destination_id)
            sent = _publish(
                key,
                snapshot,
                destination,
                KIND_DESTINATION,
                history=not light,
                on_phase=on_phase,
                destination_id=profile.destination_id,
            )
            if light:
                outcome.notices.extend(_git_history_notices(taken))
        except (BackupError, OSError) as exc:
            failure = (
                exc
                if isinstance(exc, BackupError)
                else BackupError("backup.error.io", detail=strip_prefix_from_error(exc))
            )
            if kept is not None:
                failure.notices = (Notice("backup.notice.local_kept", {"path": str(kept.path)}),)
            raise failure from exc
        outcome.archives.append(sent)
        outcome.notices.extend(snapshot.notices)
        _take_findings(outcome, snapshot)
    if synced:
        outcome.notices.append(
            Notice("backup.notice.upload_unconfirmed", {"path": str(destination)})
        )
    outcome.notices.extend(
        _rotate(key, destination, KIND_DESTINATION, {sent.name}, snapshot.lacking)
    )
    return outcome


def _take_findings(outcome: RunOutcome, snapshot: Snapshot) -> None:
    """Copy to ``outcome`` what the snapshot found, for the report and the settings."""
    outcome.documents_left_out = snapshot.documents_left_out
    if snapshot.documents_counted:
        outcome.left_out_to_record = snapshot.documents_left_out
    outcome.problems = snapshot.listed_problems()
    outcome.held_folders = snapshot.held_folders
    outcome.held_mounts = snapshot.held_mounts
    outcome.held_files = snapshot.held_files
    outcome.held_since = snapshot.held_since
    outcome.emptied = [
        EmptiedRecord(str(folder), item.label, item.since, item.files)
        for folder, item in zip(snapshot.emptied_folders, snapshot.emptied, strict=True)
    ]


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
        # An archive of a newer format is not damaged: this release cannot read it.
        if exc.key not in {
            "backup.error.archive_missing",
            "backup.error.newer_format",
            "backup.error.locked_copy",
        }:
            mark(False)
        raise
    mark(True)
    return path, manifest
