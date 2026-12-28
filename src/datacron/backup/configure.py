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
"""What choosing where the backups of a vault go decides and stores.

Nothing here prints or asks: the command and the panel each say it in their own words.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Final

from datacron.backup import BackupError
from datacron.backup.archive import Problem, holds_git
from datacron.backup.destinations import (
    ASKED_LOOK_SECONDS,
    bounded_look,
    check_destination,
    is_network_path,
    mark_destination,
    marker_of,
    require_marked,
)
from datacron.backup.layout import (
    VaultSources,
    iter_history,
    iter_left_out,
    iter_taken_files,
    measure_files,
)
from datacron.backup.settings import (
    DEFAULT_INTERVAL_HOURS,
    MAX_INTERVAL_HOURS,
    ArchiveRecord,
    BackupProfile,
    local_backups_dir,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.backup_health import former_backups
from datacron.config_contract import HASH_ABSENT
from datacron.core.config import SIDECAR_DIR_NAME, Settings
from datacron.core.paths import is_within, openable_path
from datacron.core.security import SecretRedactor
from datacron.secret_scan import read_bounded_note_bytes, scan_note_bytes_for_secrets

__all__ = [
    "Choice",
    "KeptOptions",
    "carried_names",
    "checked_folder",
    "count_secrets",
    "dropped_folders",
    "former_look",
    "histories_accepted",
    "holds_git_history",
    "holds_its_archives",
    "kept_options",
    "left_behind",
    "left_out",
    "local_copy_refused",
    "mark_chosen",
    "marked_destination",
    "measure_run",
    "migrated_backups",
    "of_marked_disk",
    "settings_for_choice",
    "store_choice",
    "written_there",
    "yes_needed",
]

_NOTE_SUFFIX: Final[str] = ".md"
# Markdown found in these folders is the tooling's, not a note.
_NOT_NOTE_FOLDERS: Final[frozenset[str]] = frozenset({SIDECAR_DIR_NAME, ".git"})


@dataclass(frozen=True, slots=True)
class Choice:
    """What the owner chose for the backup of one vault."""

    folder: Path
    with_history: bool
    synced: bool
    acknowledged: bool
    interval_hours: int
    destination_id: str
    include_documents: bool
    git_acknowledged: bool
    # Taken only by a vault that had no backup; a stored one is changed from the card.
    reminder_days: int | None = None
    # The person said that no program sends this folder, though its name says so.
    declared_local: bool = False


@dataclass(frozen=True, slots=True)
class KeptOptions:
    """The options of a choice, and the names of those kept from before."""

    synced: bool
    with_history: bool
    interval_hours: int
    include_documents: bool
    names: tuple[str, ...]


def settings_for_choice() -> tuple[dict[str, BackupProfile], str, bool]:
    """Read the settings; a damaged file counts as none, and is reported as unreadable.

    The caller moves it aside after its last question, so that a stopped run has
    changed nothing.
    """
    try:
        profiles, read_hash = read_profiles()
    except BackupError as exc:
        if exc.key != "backup.error.settings_invalid":
            raise
        return {}, HASH_ABSENT, True
    return profiles, read_hash, False


def migrated_backups(
    profiles: dict[str, BackupProfile], sources: VaultSources
) -> list[tuple[str, BackupProfile]]:
    """Return the backups this one replaces: those of a single vault since split in two.

    A former dedicated memory vault is kept: a client Datacron cannot see may use it.
    """
    if sources.memory_root is None:
        return []
    return [
        (key, profile)
        for key, profile in former_backups(profiles, sources.vault_root, sources.memory_base)
        if profile_key(Path(profile.memory_root or profile.vault_root))
        == profile_key(Path(profile.vault_root))
    ]


def marked_destination(held: BackupProfile | None) -> str | None:
    """Return the stored destination only while it carries the marker written for it.

    With a disk unplugged, or another one under the same letter, a new choice would
    otherwise prepare the wrong disk without a question.
    """
    if held is None:
        return None
    try:
        require_marked(Path(held.destination), held.destination_id)
    except (BackupError, OSError):
        return None
    return held.destination


def checked_folder(folder: Path, roots: list[Path]) -> Path:
    """Return ``folder``, refusing one that cannot receive backups."""
    check_destination(folder, roots)
    if not is_network_path(folder) and folder.exists() and not folder.is_dir():
        raise BackupError("backup.error.destination_unavailable", path=str(folder))
    return folder


def kept_options(
    previous: BackupProfile | None,
    same_destination: bool,
    synced: bool | None,
    with_history: bool | None,
    interval_hours: int | None,
    include_documents: bool | None,
) -> KeptOptions:
    """Fill what was not given.

    The interval and the documents follow the vault, the rest its destination.
    """
    held = previous if same_destination else None
    names: list[str] = []
    if synced is None:
        synced = held is not None and held.synced
        if synced:
            names.append("--synced")
    if with_history is None:
        with_history = held is not None and held.with_history
        if with_history:
            names.append("--with-history")
    if interval_hours is None:
        interval_hours = previous.interval_hours if previous else DEFAULT_INTERVAL_HOURS
        interval_hours = min(interval_hours, MAX_INTERVAL_HOURS)
        if interval_hours != DEFAULT_INTERVAL_HOURS:
            names.append(f"--interval-hours {interval_hours}")
    if include_documents is None:
        include_documents = previous is not None and previous.include_documents
        if include_documents:
            names.append("--include-docs")
    return KeptOptions(synced, with_history, interval_hours, include_documents, tuple(names))


def local_copy_refused(key: str, roots: list[Path]) -> bool:
    """Return whether the enterprise policy leaves no folder for the local copy."""
    try:
        check_destination(local_backups_dir(key), roots)
    except BackupError as exc:
        if exc.key != "backup.error.outside_allowed_roots":
            raise
        return True
    return False


def _unreported(_role: str, _path: str, _reason: str) -> None:
    """The listing that only scans: the run itself reports what it cannot take."""


def count_secrets(sources: VaultSources, settings: Settings) -> int:
    """Count the possible secrets in the Markdown notes an archive of these folders takes."""
    redactor = SecretRedactor.from_settings(settings)
    total = 0
    for _role, relative, path, _status in iter_taken_files(sources, _unreported):
        parts = relative.split("/")
        if not parts[-1].casefold().endswith(_NOTE_SUFFIX) or _NOT_NOTE_FOLDERS & set(parts):
            continue
        try:
            raw = read_bounded_note_bytes(openable_path(path))
        except OSError:
            continue
        if raw is not None:
            found = scan_note_bytes_for_secrets(raw, emitted_rel=relative, redactor=redactor)
            total += len(found)
    return total


def holds_git_history(sources: VaultSources) -> bool:
    """Whether an archive of these folders would take a git history."""
    # Like the gate of a run, what cannot be taken counts too: a linked or closed ".git".
    refused: list[tuple[str, str]] = []

    def report(role: str, relative: str, _reason: str) -> None:
        refused.append((role, relative))

    listed = [(role, path) for role, path, *_rest in iter_taken_files(sources, report)]
    return holds_git([*listed, *refused])


def left_out(sources: VaultSources) -> tuple[int, int] | None:
    """Count and size what an archive without the documents would not hold."""
    restricted = replace(sources, include_documents=False)
    if restricted.takes_everything:
        return None
    count, total = measure_files(iter_left_out(restricted))
    return (count, total) if count else None


def measure_run(sources: VaultSources, *, history: bool) -> tuple[int, int, list[Problem]]:
    """Return the files and bytes one run takes, and what it could not list."""
    # Keyed by entry: nested folders are listed once each, and see the same link.
    problems: dict[tuple[str, str], Problem] = {}

    def report(role: str, relative: str, reason: str) -> None:
        problems[(role, relative)] = Problem(role, relative, reason)

    count, total = measure_files(iter_taken_files(sources, report))
    if history:
        for _role, _relative, blob in iter_history(sources):
            count += 1
            total += openable_path(blob).stat().st_size
    return count, total, list(problems.values())


def histories_accepted(held: BackupProfile | None, *, known: bool) -> bool:
    """Whether git histories were accepted for this very folder."""
    return held is not None and known and held.git_acknowledged


def yes_needed(
    sources: VaultSources,
    held: BackupProfile | None,
    *,
    known: bool,
    given: bool = False,
) -> bool:
    """Whether a synced folder has not accepted yet what it would now receive.

    It has not when it was never accepted, when documents are added, and when git
    histories go there without having been accepted. ``known`` says that ``held`` is
    about this folder, and ``given`` that a yes comes with the choice.
    """
    accepted = held is not None and known and held.cleartext_acknowledged
    histories = histories_accepted(held, known=known)
    added = sources.include_documents and not (held is not None and held.include_documents)
    unaccepted = not histories and (sources.takes_everything or holds_git_history(sources))
    # A yes that comes with the choice always counts: a run may see what this listing does not.
    return not (accepted and not added and not unaccepted and (histories or not given))


def _listed_folders(profile: BackupProfile) -> list[Path]:
    """Return the write and runbook folders a profile was configured with."""
    folders = [*profile.write_folders, profile.runbook_vault]
    return [Path(folder) for folder in dict.fromkeys(folders) if folder is not None]


def dropped_folders(previous: BackupProfile | None, sources: VaultSources) -> list[Path]:
    """Return the folders the former configuration listed and nothing covers any more."""
    if previous is None:
        return []
    listed = [*sources.write_folders, sources.runbook_vault]
    kept = [folder for folder in listed if folder is not None]
    return [
        folder
        for folder in _listed_folders(previous)
        if not any(is_within(folder, other) for other in kept)
    ]


def left_behind(profile: BackupProfile, folder: Path) -> list[ArchiveRecord]:
    """Return the archives a change of destination leaves in the former folder."""
    return [
        record
        for record in profile.archives
        if record.kind == "destination" and record.directory != str(folder)
    ]


def written_there(held: BackupProfile) -> list[ArchiveRecord]:
    """Return the archives recorded in the folder prepared for the held backup."""
    return [
        record
        for record in held.archives
        if record.kind == "destination"
        and record.directory == held.destination
        and record.destination_id in ("", held.destination_id)
    ]


def holds_its_archives(held: BackupProfile, found: Mapping[str, int]) -> bool:
    """Whether a folder where ``found`` sizes were read holds an archive written in it.

    A folder that only lost its mark still holds its archives: it is the same folder.
    """
    return any(found.get(record.name) == record.size for record in written_there(held))


def mark_chosen(
    held: BackupProfile | None, folder: Path
) -> tuple[str, bool | None, frozenset[str]]:
    """Mark ``folder`` and return its id, whether it is known to be the held one, and
    the archives recorded elsewhere that came with its disk.

    Read before the mark is written: a folder that only lost it is still the same, and
    a new mark would tell nothing of a moved disk.
    """
    same = True if _only_lost_its_mark(held, folder) else None
    carried, moved = _moved_with_the_folder(held, folder)
    return mark_destination(folder), True if moved else same, carried


def _only_lost_its_mark(held: BackupProfile | None, folder: Path) -> bool:
    """Whether ``folder`` is the held one without its mark, its archives still in it."""
    if held is None or held.destination != str(folder) or marker_of(folder) is not None:
        return False
    found: dict[str, int] = {}
    for record in written_there(held):
        try:
            found[record.name] = (folder / record.name).stat().st_size
        except OSError:  # not there, or a locked volume
            continue
    return holds_its_archives(held, found)


def of_marked_disk(held: BackupProfile, marker: str | None) -> list[ArchiveRecord]:
    """Return the archives written in the folder that carries ``marker``, wherever recorded.

    One without a mark is of the folder in use, when it is recorded there.
    """
    if marker is None:
        return []
    return [
        record
        for record in held.archives
        if record.kind == "destination"
        and (
            record.destination_id == marker
            or (
                record.destination_id == ""
                and record.directory == held.destination
                and marker == held.destination_id
            )
        )
    ]


def _look_back(
    folder: Path,
    directories: tuple[str, ...],
    marker: str | None,
    unmarked: tuple[tuple[str, str], ...],
) -> tuple[frozenset[str], frozenset[str]]:
    """Look at the folders where archives of ``folder`` are recorded.

    Return those of ``directories`` that carry ``marker`` while ``folder`` carries it
    too, and the names of ``unmarked``, directory and name, that are not where recorded.
    """
    answering: set[str] = set()
    for directory in directories:
        try:
            # The same folder by another spelling is no copy.
            if marker_of(Path(directory)) == marker and not os.path.samefile(directory, folder):
                answering.add(directory)
        except (OSError, ValueError):  # not there, or a locked volume
            continue
    unheld: set[str] = set()
    for directory, name in unmarked:
        try:
            held = (Path(directory) / name).is_file()
        except (OSError, ValueError):
            held = False
        if not held:
            unheld.add(name)
    return frozenset(answering), frozenset(unheld)


def former_look(
    held: BackupProfile, folder: Path, marker: str | None, found: Mapping[str, int]
) -> tuple[frozenset[str], frozenset[str]]:
    """Look, for a set time, at the former folders of the archives found in ``folder``.

    ``found`` gives the size of each recorded name read in ``folder``. Return the former
    folders that ``folder`` is only a copy of, and the archives without a mark that
    their recorded folder does not hold: those came with the disk. A look without an
    answer in time returns neither.
    """
    chosen = str(folder)
    former = {record.directory for record in of_marked_disk(held, marker)}
    if marker is not None and marker == held.destination_id:
        former.add(held.destination)
    former.discard(chosen)
    unmarked = tuple(
        sorted(
            (record.directory, record.name)
            for record in held.archives
            if record.kind == "destination"
            and record.destination_id == ""
            and record.directory != chosen
            and found.get(record.name) == record.size
        )
    )
    nothing: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset())
    if not former and not unmarked:
        return nothing
    directories = tuple(sorted(former))
    looked = bounded_look(
        ("former", chosen, marker or "", *directories, *(x for row in unmarked for x in row)),
        partial(_look_back, folder, directories, marker, unmarked),
        seconds=ASKED_LOOK_SECONDS,
    )
    return nothing if looked is None else looked


def carried_names(
    held: BackupProfile,
    marker: str | None,
    found: Mapping[str, int],
    copied: Collection[str],
    unheld: Collection[str],
) -> frozenset[str]:
    """Name the archives of the disk of the chosen folder that are found in it."""
    unmarked = [record for record in held.archives if record.name in unheld]
    return frozenset(
        record.name
        for record in (*of_marked_disk(held, marker), *unmarked)
        if record.directory not in copied and found.get(record.name) == record.size
    )


def _moved_with_the_folder(held: BackupProfile | None, folder: Path) -> tuple[frozenset[str], bool]:
    """Name the archives recorded elsewhere that came with the disk of ``folder``, and
    tell whether it is the held folder under another path.

    It is when it carries the held mark and is no copy of a former folder that still
    answers with it.
    """
    nothing: frozenset[str] = frozenset()
    if held is None:
        return nothing, False
    marker = marker_of(folder)
    elsewhere = (
        marker is not None and marker == held.destination_id and held.destination != str(folder)
    )
    found: dict[str, int] = {}
    for record in held.archives:
        if record.kind != "destination":
            continue
        try:
            found[record.name] = (folder / record.name).stat().st_size
        except (OSError, ValueError):  # not there, or a locked volume
            continue
    if not found and not elsewhere:  # no former folder is looked at for nothing
        return nothing, False
    copied, unheld = former_look(held, folder, marker, found)
    carried = carried_names(held, marker, found, copied, unheld)
    return carried, elsewhere and held.destination not in copied


def _still_expected(profile: BackupProfile, sources: VaultSources) -> list[str]:
    """Keep what is known to hold files, for the same vault and the folders still listed."""
    memory = None if sources.memory_root is None else str(sources.memory_root)
    if (profile.vault_root, profile.memory_root) != (str(sources.vault_root), memory):
        return []
    tracked = set(sources.tracked)
    taken_out = {folder for folder in _listed_folders(profile) if folder not in tracked}
    return [folder for folder in profile.held_folders if Path(folder) not in taken_out]


def _document_scope(profile: BackupProfile) -> tuple[object, ...]:
    """Return the settings that decide which documents a run takes."""
    return (
        profile.vault_root,
        profile.include_documents,
        sorted(profile.write_folders),
        profile.runbook_vault,
    )


def _configured(
    current: BackupProfile | None,
    sources: VaultSources,
    chosen: Choice,
    now: datetime,
    same_folder: bool | None,
    another_disk: bool,
    carried: Collection[str],
) -> BackupProfile:
    profile = current or BackupProfile(vault_root="", memory_root=None, destination="")
    if current is None:
        profile.reminder_days = chosen.reminder_days
    profile.held_folders = _still_expected(profile, sources)
    profile.emptied = [row for row in profile.emptied if row.folder in profile.held_folders]
    # Before the path or the mark changes: an earlier version recorded no mark, and
    # nothing else would tell later which disk holds these archives.
    there = [
        record
        for record in profile.archives
        if record.kind == "destination" and record.directory == profile.destination
    ]
    for record in there:
        record.destination_id = record.destination_id or profile.destination_id
    # The same folder under a new mark, having lost its own: its archives take it.
    if same_folder and not another_disk and profile.destination == str(chosen.folder):
        for record in there:
            if record.destination_id == profile.destination_id:
                record.destination_id = chosen.destination_id
    for record in profile.archives:  # found in the chosen folder, recorded elsewhere
        if record.kind == "destination" and record.name in carried:
            record.directory = str(chosen.folder)
            record.destination_id = chosen.destination_id
    if same_folder is None:
        same_folder = profile.destination == str(chosen.folder)
    if not same_folder:
        profile.last_success = None
        profile.last_complete = None
        profile.documents_left_out = None
    scope = _document_scope(profile)
    profile.vault_root = str(sources.vault_root)
    profile.memory_root = None if sources.memory_root is None else str(sources.memory_root)
    profile.destination = str(chosen.folder)
    profile.with_history = chosen.with_history
    profile.synced = chosen.synced
    profile.cleartext_acknowledged = chosen.acknowledged
    profile.interval_hours = chosen.interval_hours
    profile.destination_id = chosen.destination_id
    profile.include_documents = chosen.include_documents
    profile.git_acknowledged = chosen.git_acknowledged
    profile.declared_local = chosen.declared_local
    profile.configured_at = now.isoformat(timespec="seconds")
    profile.write_folders = [str(path) for path in sources.write_folders]
    profile.runbook_vault = None if sources.runbook_vault is None else str(sources.runbook_vault)
    if _document_scope(profile) != scope:
        profile.documents_left_out = None  # what the last run took no longer tells
    profile.last_error = None
    profile.last_error_params = {}
    profile.last_error_at = None
    return profile


def store_choice(
    key: str,
    sources: VaultSources,
    choice: Choice,
    *,
    now: datetime,
    expected_hash: str,
    replacing: Collection[str],
    same_folder: bool | None = None,
    another_disk: bool = False,
    carried: Collection[str] = (),
) -> BackupProfile:
    """Store ``choice`` as the backup of ``key``, unless the settings changed since read.

    ``now`` is an aware UTC time, and ``replacing`` names the backups this one replaces.
    ``same_folder`` says whether what the last run recorded is still about the folder
    chosen, by default when its path did not change. ``another_disk`` says that the
    stored path now leads to another disk. ``carried`` names the archives of the former
    path that were found in the folder chosen: they are recorded there from now on.
    """
    return update_profile(
        key,
        lambda current: _configured(
            current, sources, choice, now, same_folder, another_disk, carried
        ),
        expected_hash=expected_hash,
        replacing=replacing,
    )
