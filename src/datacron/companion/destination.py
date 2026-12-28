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
"""Choosing from the panel where the backups go: proposals, check, save.

A choice is decided and stored by :mod:`datacron.backup.configure`, as for the command
line. The check writes nothing. The save computes everything again from the request and
never trusts the facts a page sends back. A folder is looked at for a set time, and
nothing is ever written inside a bounded call. Choosing deletes no archive.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import Any, Final, TypeVar

from datacron.backup import BackupError, printable
from datacron.backup.configure import (
    Choice,
    carried_names,
    count_secrets,
    former_look,
    histories_accepted,
    holds_git_history,
    holds_its_archives,
    kept_options,
    left_behind,
    left_out,
    local_copy_refused,
    measure_run,
    migrated_backups,
    settings_for_choice,
    store_choice,
    written_there,
)
from datacron.backup.destinations import (
    ASKED_LOOK_SECONDS,
    BACKUPS_SUBFOLDER,
    KIND_DRIVE,
    KIND_REMOVABLE,
    ONEDRIVE_KINDS,
    bounded_look,
    check_destination,
    counts_as_synced,
    disk_label,
    is_network_path,
    is_synced_by_system,
    is_synced_for_panel,
    mark_destination,
    marker_of,
    off_system_disk,
    on_other_disk,
    panel_suggestions,
    reaches_onedrive,
    resolve_destination,
    same_volume,
    volume_name,
)
from datacron.backup.layout import VaultSources, discover_sources
from datacron.backup.rotation import DAILY_KEPT, WEEKLY_KEPT
from datacron.backup.runner import KIND_DESTINATION, KIND_LOCAL
from datacron.backup.settings import (
    DEFAULT_REMINDER_DAYS,
    REMINDER_DAYS,
    BackupProfile,
    backup_config_path,
    hold_run_lock,
    local_backups_dir,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.backup.status import DAILY_LATE_DAYS
from datacron.backup_health import find_profile

# The two modules import each other, as with the archives: taken as a module.
from datacron.companion import api, backups
from datacron.companion.folders import CompanionRefusalError, clean_folder_text
from datacron.config_contract import read_companion_profile
from datacron.core.config import Settings
from datacron.core.durability import VaultLockBusyError
from datacron.core.paths import strip_prefix_from_error, strip_prefix_from_text
from datacron.i18n import t

__all__ = [
    "check_backup_destination",
    "judged_folder",
    "list_backup_destinations",
    "looked_at_folder",
    "save_backup_destination",
    "save_backup_reminder",
]

_Seen = TypeVar("_Seen")
# An example of a full path, for the field where a folder is typed.
_EXAMPLE_PARENTS: Final[Mapping[str, str]] = {"win32": "E:\\", "darwin": "/Volumes/Backup/"}
_EXAMPLE_PARENT_OTHER: Final[str] = "/media/backup/"
_DESTINATION_FIELD: Final[str] = "destination"
_UPLOADS_FIELD: Final[str] = "uploads"
_ACCEPT_FIELD: Final[str] = "accept"
_DAYS_FIELD: Final[str] = "days"
_SHOWN_FIELD: Final[str] = "vault"
# The lines of the list of the card: never, or one of the offered numbers of days.
_REMINDER_CHOICES: Final[frozenset[int]] = frozenset({0, DAILY_LATE_DAYS, *REMINDER_DAYS})
# Refusals of the backup package: their code, their status and the field to correct.
_BACKUP_REFUSALS: Final[Mapping[str, tuple[str, HTTPStatus, str | None]]] = {
    "backup.error.inside_vault": ("inside_vault", HTTPStatus.BAD_REQUEST, _DESTINATION_FIELD),
    "backup.error.outside_allowed_roots": (
        "outside_allowed_roots",
        HTTPStatus.BAD_REQUEST,
        _DESTINATION_FIELD,
    ),
    "backup.error.settings_changed": ("backup_settings_changed", HTTPStatus.CONFLICT, None),
    "backup.error.settings_busy": ("backup_settings_busy", HTTPStatus.SERVICE_UNAVAILABLE, None),
    "backup.error.settings_invalid": ("backup_settings_unreadable", HTTPStatus.CONFLICT, None),
}


def _platform() -> str:
    return sys.platform


def _refusal(
    code: str,
    locale: str,
    *,
    field: str | None = None,
    path: str | None = None,
    status: HTTPStatus = HTTPStatus.BAD_REQUEST,
    sentence: str | None = None,
    **params: object,
) -> CompanionRefusalError:
    """Refuse with the panel's sentence ``companion.errors.<sentence or code>``."""
    shown = {name: printable(str(value)) for name, value in params.items()}
    if path is not None:
        shown["path"] = printable(path)
    message = t(f"companion.errors.{sentence or f'backup_{code}'}", locale=locale, **shown)
    return CompanionRefusalError(message, code=code, field=field, path=path, http_status=status)


def _backup_refusal(exc: BackupError, locale: str) -> CompanionRefusalError:
    code, status, field = _BACKUP_REFUSALS.get(
        exc.key, (exc.key.rsplit(".", 1)[-1], HTTPStatus.BAD_REQUEST, None)
    )
    message = api._panel_backup_sentence(exc.key, exc.params, locale) or t(
        exc.key, locale=locale, **exc.params
    )
    if exc.key == "backup.error.settings_changed":
        message = t("companion.errors.backup_settings_changed", locale=locale)
    path = exc.params.get("path")
    return CompanionRefusalError(
        message,
        code=code,
        field=field,
        path=None if path is None else str(path),
        http_status=status,
    )


@dataclass(frozen=True, slots=True)
class _Request:
    """What a page asks: a folder, and the answers given for one folder."""

    destination: str
    # The folder the answers below are for; they count for no other.
    answered_for: str | None
    uploads: bool | None
    documents: bool | None
    accept: bool
    settings_hash: str
    review: str


def _read_request(payload: Mapping[str, Any], locale: str) -> _Request:
    def answer(name: str) -> bool | None:
        value = payload.get(name)
        if value is None or isinstance(value, bool):
            return value
        raise ValueError(t("companion.errors.boolean_required", locale=locale, field=name))

    def text(name: str) -> str:
        value = payload.get(name)
        return value if isinstance(value, str) else ""

    return _Request(
        destination=text("destination"),
        answered_for=text("answered_for") or None,
        uploads=answer(_UPLOADS_FIELD),
        documents=answer("documents"),
        accept=answer(_ACCEPT_FIELD) is True,
        settings_hash=text("settings_hash"),
        review=text("review"),
    )


@dataclass(frozen=True, slots=True)
class _Spot:
    """What a look at the chosen folder found."""

    folder: Path
    exists: bool
    marker: str | None
    same_disk: bool
    other_disk: bool
    # The size of each file of the folder that bears the name of a recorded archive.
    found: dict[str, int]
    # The former folders that still answer with the mark of this one: it is a copy.
    copied: frozenset[str] = frozenset()
    # The archives without a mark that the folder they are recorded in does not hold.
    unheld: frozenset[str] = frozenset()
    # OneDrive holds the folder, also when its variable names a link to it.
    onedrive: bool = False


def _first_missing(folder: Path) -> Path:
    for parent in reversed(folder.parents):
        if not parent.is_dir():
            return parent
    return folder


def judged_folder(text: str, roots: list[Path], locale: str) -> tuple[Path, bool]:
    """Return the typed folder and whether it is there; refuse one that cannot receive."""
    folder = resolve_destination(text)
    check_destination(folder, roots)
    try:
        mode: int | None = os.stat(folder).st_mode
    except (FileNotFoundError, NotADirectoryError):
        mode = None
    if mode is not None and not stat.S_ISDIR(mode):
        raise _refusal(
            "not_folder",
            locale,
            field=_DESTINATION_FIELD,
            path=str(folder),
            sentence="not_folder",
        )
    if mode is None:
        _require_creatable(folder, locale)
    return folder, mode is not None


def _examine(text: str, roots: list[Path], names: tuple[str, ...], locale: str) -> _Spot:
    """Read what the typed folder is, refusing one that cannot receive backups."""
    folder, exists = judged_folder(text, roots, locale)
    return _Spot(
        folder=folder,
        exists=exists,
        marker=marker_of(folder) if exists else None,
        same_disk=any(same_volume(folder, root) for root in roots),
        other_disk=on_other_disk(folder, roots),
        onedrive=reaches_onedrive(folder),
        found={name: (folder / name).stat().st_size for name in names if (folder / name).is_file()}
        if exists
        else {},
    )


def _require_creatable(folder: Path, locale: str) -> None:
    """Only the last level of a path is ever created."""
    if not folder.parent.is_dir():
        missing = _first_missing(folder)
        # The drive or the share itself is not there: no folder of the path is at fault.
        code = "folder_absent" if str(missing) == folder.anchor else "parent_missing"
        sentence = "backup_unavailable" if code == "folder_absent" else None
        raise _refusal(
            code,
            locale,
            field=_DESTINATION_FIELD,
            path=str(folder if code == "folder_absent" else missing),
            sentence=sentence,
        )
    if not off_system_disk(folder):
        raise _refusal("not_mounted", locale, field=_DESTINATION_FIELD, path=str(folder))


def _seen_or_refusal(
    probe: Callable[[str], _Seen], text: str, locale: str
) -> _Seen | BackupError | CompanionRefusalError:
    try:
        return probe(text)
    except (BackupError, CompanionRefusalError) as exc:
        return exc
    except (OSError, ValueError, RuntimeError):  # a locked volume raises on any read
        return _refusal(
            "folder_absent",
            locale,
            field=_DESTINATION_FIELD,
            path=text,
            sentence="backup_unavailable",
        )


def looked_at_folder(
    raw: str,
    locale: str,
    *,
    subject: tuple[str, ...],
    probe: Callable[[str], _Seen],
    example: str,
) -> _Seen:
    """Give ``probe`` the typed folder, for a set time; raise what refuses it.

    ``probe`` receives the text to judge with :func:`judged_folder`. It only reads, since
    it may go on after the wait.
    """
    # A typed extended-length prefix is dropped, so no refusal shows it back.
    text = strip_prefix_from_text(clean_folder_text(raw))
    if not text:
        raise _refusal("destination_empty", locale, field=_DESTINATION_FIELD)
    if not is_network_path(text) and not os.path.isabs(os.path.expanduser(text)):
        raise _refusal(
            "relative_path",
            locale,
            field=_DESTINATION_FIELD,
            sentence="backup_relative",
            example=example,
        )
    found = bounded_look(
        (*subject, locale, text),
        partial(_seen_or_refusal, probe, text, locale),
        seconds=ASKED_LOOK_SECONDS,
    )
    if found is None:
        raise _refusal(
            "folder_silent", locale, field=_DESTINATION_FIELD, path=text, sentence="backup_silent"
        )
    if isinstance(found, BackupError | CompanionRefusalError):
        raise found
    return found


def _spot(raw: str, roots: list[Path], names: tuple[str, ...], locale: str) -> _Spot:
    """Look at the typed folder, for a set time."""
    return looked_at_folder(
        raw,
        locale,
        subject=("choice", *(str(root) for root in roots), "|", *names),
        probe=lambda text: _examine(text, roots, names, locale),
        example=_example(),
    )


def _example() -> str:
    return _EXAMPLE_PARENTS.get(_platform(), _EXAMPLE_PARENT_OTHER) + BACKUPS_SUBFOLDER


def _with_copies(held: BackupProfile | None, spot: _Spot) -> _Spot:
    """Add what a look at the former folders of the chosen one finds."""
    if held is None:
        return spot
    copied, unheld = former_look(held, spot.folder, spot.marker, spot.found)
    return replace(spot, copied=copied, unheld=unheld)


def _is_other_disk(held: BackupProfile, spot: _Spot) -> bool:
    """Whether the stored path now leads elsewhere than to the folder prepared."""
    return (
        held.destination == str(spot.folder)
        and bool(held.destination_id)
        and spot.marker != held.destination_id
        and not holds_its_archives(held, spot.found)
    )


@dataclass(frozen=True, slots=True)
class _Chosen:
    """A choice as it would be stored, computed from the request and this computer."""

    spot: _Spot
    key: str
    sources: VaultSources
    settings: Settings
    previous: BackupProfile | None
    replaced: list[tuple[str, BackupProfile]]
    held: BackupProfile | None
    read_hash: str
    # Whether a program could send the folder away, as far as its path tells.
    question: bool
    answered: bool
    uploads: bool | None
    synced: bool
    with_history: bool
    interval_hours: int
    local_refused: bool
    # Read only for a synced folder, and then always said.
    git: bool | None
    # The name says the folder is sent online, and the person said that it is not.
    declared_local: bool

    @property
    def other_disk(self) -> bool:
        """Whether the stored path now leads elsewhere than to the folder prepared."""
        return self.held is not None and _is_other_disk(self.held, self.spot)

    @property
    def known(self) -> bool:
        """Whether the chosen folder is the one the held answers are about."""
        held = self.held
        return (
            held is not None and held.destination == str(self.spot.folder) and not self.other_disk
        )

    @property
    def light(self) -> bool:
        return self.synced and not self.with_history and not self.local_refused

    @property
    def review(self) -> str:
        """A digest of what the person reads before the yes; a change asks again."""
        sources = self.sources
        facts = [
            # Whose backup it is: the window may have been left on another vault.
            self.key,
            str(sources.vault_root),
            str(sources.memory_base),
            sorted(str(folder) for folder in sources.write_folders),
            str(sources.runbook_vault),
            str(self.spot.folder),
            self.other_disk,
            self.synced,
            sources.include_documents,
            self.with_history,
            self.git,
            # A former folder that stops answering changes what a save would do.
            _moved(self),
            _left_in_former(self),
        ]
        return hashlib.sha256(json.dumps(facts).encode("utf-8")).hexdigest()


def _gather(vault_root: Path, memory_root: Path | None, request: _Request, locale: str) -> _Chosen:
    """Compute what saving ``request`` would store; nothing is written."""
    settings = api._settings_bound_to(vault_root, memory_root)
    sources, _notices = discover_sources(vault_root, settings.memory_root, settings)
    profiles, read_hash, unreadable = settings_for_choice()
    if unreadable:
        raise BackupError("backup.error.settings_invalid", path=str(backup_config_path()))
    key = profile_key(sources.memory_base)
    previous = profiles.get(key)
    replaced = migrated_backups(profiles, sources)
    held = previous or (replaced[-1][1] if replaced else None)
    roots = [sources.vault_root, sources.memory_base]
    names = (
        () if held is None else tuple(r.name for r in held.archives if r.kind == KIND_DESTINATION)
    )
    spot = _with_copies(held, _spot(request.destination, roots, names, locale))
    folder = str(spot.folder)
    answered = request.answered_for == folder
    uploads = request.uploads if answered else None
    known = held is not None and held.destination == folder and not _is_other_disk(held, spot)
    by_system = spot.onedrive or is_synced_by_system(spot.folder)
    declared_local = held is not None and known and held.declared_local and not by_system
    if declared_local and uploads is None:
        uploads = False  # the stored answer, shown with its question
    recognised = spot.onedrive or counts_as_synced(spot.folder, declared_local=declared_local)
    # A folder declared synced stays so until an answer given for it says otherwise.
    declared = held is not None and known and held.synced
    synced = recognised or (declared if uploads is None else uploads)
    documents = request.documents if answered else None
    if documents is None:
        documents = held.include_documents if held else left_out(sources) is not None
    kept = kept_options(held, known, synced, None, None, documents)
    sources = replace(sources, include_documents=documents)
    local_refused = synced and not kept.with_history and local_copy_refused(key, roots)
    return _Chosen(
        spot=spot,
        key=key,
        sources=sources,
        settings=settings,
        previous=previous,
        replaced=replaced,
        held=held,
        read_hash=read_hash,
        question=not recognised,
        answered=answered,
        uploads=uploads,
        synced=synced,
        with_history=kept.with_history,
        interval_hours=kept.interval_hours,
        local_refused=local_refused,
        git=holds_git_history(sources) if synced else None,
        declared_local=declared_local and not synced,
    )


def _kind(chosen: _Chosen) -> str:
    if chosen.synced:
        return "synced"
    if is_network_path(chosen.spot.folder):
        return "network"
    if chosen.spot.same_disk:
        return "same_disk"
    # A letter that is no volume of a disk is never called one.
    return "disk" if chosen.spot.other_disk else "other"


def _moved(chosen: _Chosen) -> bool:
    """Whether the folder is the held one under another path, by the marker it carries."""
    held = chosen.held
    return (
        held is not None
        and str(chosen.spot.folder) != held.destination
        and chosen.spot.marker is not None
        and chosen.spot.marker == held.destination_id
        and held.destination not in chosen.spot.copied
    )


def _carried(chosen: _Chosen) -> frozenset[str]:
    """Name the archives of the disk of the chosen folder that are found in it."""
    held, spot = chosen.held, chosen.spot
    if held is None:
        return frozenset()
    return carried_names(held, spot.marker, spot.found, spot.copied, spot.unheld)


def _left_in_former(chosen: _Chosen) -> dict[str, Any] | None:
    """Count the archives that stay in each former folder, the newest folder first."""
    held = chosen.held
    if held is None:
        return None
    carried = _carried(chosen)  # those came with the disk
    records = [
        record for record in left_behind(held, chosen.spot.folder) if record.name not in carried
    ]
    folders: dict[str, int] = {}
    for record in sorted(records, key=lambda record: record.sequence, reverse=True):
        folders[record.directory] = folders.get(record.directory, 0) + 1
    if not folders:
        return None
    first, *others = [
        {"count": count, "folder": printable(folder)} for folder, count in folders.items()
    ]
    return {**first, "others": others} if others else first


def _not_in_this_disk(chosen: _Chosen) -> dict[str, int] | None:
    """Count the recorded archives that another disk under the stored path does not hold."""
    if chosen.held is None or not chosen.other_disk:
        return None
    count = len(written_there(chosen.held))
    return {"count": count} if count else None


def _documents(chosen: _Chosen) -> dict[str, Any] | None:
    """Return what the box for the other files of the vault says, when it has a choice.

    A scope kept from before is said even when nothing is left out today: a file added
    later goes too.
    """
    sources = chosen.sources
    if replace(sources, include_documents=False).takes_everything:
        return None
    found = left_out(sources)
    held = chosen.held
    if found is None and not (sources.include_documents or (held and held.include_documents)):
        return None
    count, total = found or (0, 0)
    return {"count": count, "bytes": total, "chosen": sources.include_documents}


def _local_stay(chosen: _Chosen) -> str | None:
    """Return the folder whose complete copies stay, when none will be added to it."""
    held = chosen.held
    if chosen.light or held is None:
        return None
    local = [record for record in held.archives if record.kind == KIND_LOCAL]
    if not local:
        return None
    # Where they are: those of a replaced backup are under its own key.
    return printable(max(local, key=lambda record: record.sequence).directory)


def _replaced_names(chosen: _Chosen) -> list[str]:
    return [
        printable(profile.memory_root or profile.vault_root) for _key, profile in chosen.replaced
    ]


def _review(chosen: _Chosen) -> dict[str, Any]:
    """Return the facts to read before a yes; no sentence, the page words them."""
    sources = chosen.sources
    # What goes to the folder: a synced one without the history sends no former version.
    count, total, _problems = measure_run(
        sources, history=not (chosen.synced and not chosen.with_history)
    )
    return {
        "folder": str(chosen.spot.folder),
        "exists": chosen.spot.exists,
        "kind": _kind(chosen),
        "question": chosen.question,
        "uploads": chosen.uploads,
        "synced": chosen.synced,
        "moved": _moved(chosen),
        "files": count,
        "bytes": total,
        "kept": DAILY_KEPT + WEEKLY_KEPT,
        "documents": _documents(chosen),
        "git": chosen.git,
        "secrets": count_secrets(sources, chosen.settings) if chosen.synced else None,
        "with_history": chosen.with_history,
        "light": chosen.light,
        "local_folder": str(local_backups_dir(chosen.key)) if chosen.light else None,
        "local_refused": chosen.local_refused,
        "needs_yes": chosen.synced,
        "left_behind": _left_in_former(chosen),
        "other_disk": _not_in_this_disk(chosen),
        "local_stay": _local_stay(chosen),
        # Only a vault that had no backup takes a reminder with its first folder.
        "reminder": DEFAULT_REMINDER_DAYS if chosen.held is None else None,
        "replaced": _replaced_names(chosen),
        "settings_hash": chosen.read_hash,
        "review": chosen.review,
    }


def _prepare(folder: Path, locale: str) -> str:
    """Create the last level of ``folder`` if needed and return the id it carries."""
    try:
        folder.mkdir(exist_ok=True)
        return mark_destination(folder)
    except (OSError, BackupError) as exc:
        raise _refusal(
            "folder_refused", locale, field=_DESTINATION_FIELD, path=str(folder)
        ) from exc


def _store(chosen: _Chosen, locale: str) -> None:
    """Prepare the folder and store the choice, while no backup of the vault runs."""
    held = chosen.held
    # A yes stands for what was shown: cleartext, and the git histories with it.
    acknowledged = chosen.synced or (
        held is not None and chosen.known and held.cleartext_acknowledged
    )
    histories = chosen.synced or histories_accepted(held, known=chosen.known)
    archives = [] if held is None else held.archives
    with backups.backing_up(chosen.key, archives) as free:
        if not free:
            raise _refusal(
                "busy",
                locale,
                status=HTTPStatus.CONFLICT,
                sentence="backup_checking_choose",
            )
        try:
            with hold_run_lock(chosen.key):
                if read_profiles()[1] != chosen.read_hash:
                    raise BackupError(
                        "backup.error.settings_changed", path=str(backup_config_path())
                    )
                marker = _prepare(chosen.spot.folder, locale)
                choice = Choice(
                    folder=chosen.spot.folder,
                    with_history=chosen.with_history,
                    synced=chosen.synced,
                    acknowledged=acknowledged,
                    interval_hours=chosen.interval_hours,
                    destination_id=marker,
                    include_documents=chosen.sources.include_documents,
                    git_acknowledged=histories,
                    reminder_days=DEFAULT_REMINDER_DAYS if held is None else held.reminder_days,
                    declared_local=chosen.declared_local,
                )
                store_choice(
                    chosen.key,
                    chosen.sources,
                    choice,
                    now=datetime.now(UTC),
                    expected_hash=chosen.read_hash,
                    replacing=[old for old, _profile in chosen.replaced],
                    same_folder=chosen.known or _moved(chosen),
                    another_disk=chosen.other_disk,
                    carried=_carried(chosen),
                )
        except VaultLockBusyError as exc:
            raise _refusal(
                "busy",
                locale,
                status=HTTPStatus.CONFLICT,
                sentence="backup_running_choose",
            ) from exc


def _save(
    vault_root: Path, memory_root: Path | None, request: _Request, locale: str
) -> dict[str, Any]:
    chosen = _gather(vault_root, memory_root, request, locale)
    if request.settings_hash != chosen.read_hash:
        raise BackupError("backup.error.settings_changed", path=str(backup_config_path()))
    if chosen.question and chosen.uploads is None:
        raise _refusal("answer_required", locale, field=_UPLOADS_FIELD)
    if request.review != chosen.review:
        raise _refusal("choice_changed", locale, status=HTTPStatus.CONFLICT)
    if chosen.synced and not (request.accept and chosen.answered):
        raise _refusal("yes_required", locale, field=_ACCEPT_FIELD, status=HTTPStatus.CONFLICT)
    # Read before the save: the folder carries the held marker only until then.
    moved, former = _moved(chosen), _left_in_former(chosen)
    _store(chosen, locale)
    return {
        "status": "saved",
        "folder": str(chosen.spot.folder),
        "synced": chosen.synced,
        "moved": moved,
        "left_behind": former,
        "replaced": _replaced_names(chosen),
    }


def _for_change(profile_path: Path | None) -> tuple[Path, Path | None, str]:
    """Return the vault, its memory vault and the language of a request that may write."""
    snapshot = read_companion_profile(profile_path)
    locale = api.companion_locale(profile_path)
    vault_root, settings = api._build_runtime_settings(snapshot.profile)
    api._require_valid_profile(snapshot, locale)
    api._require_writable_companion(settings, locale)
    api._require_folders_present(settings, vault_root, locale)
    return api._require_vault(vault_root, locale), settings.memory_root, locale


async def check_backup_destination(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Say what would be saved in the folder of the request; nothing is written."""
    vault_root, memory_root, locale = _for_change(profile_path)
    request = _read_request(payload, locale)

    def work() -> dict[str, Any]:
        return _review(_gather(vault_root, memory_root, request, locale))

    try:
        return await asyncio.to_thread(work)
    except BackupError as exc:
        raise _backup_refusal(exc, locale) from exc
    except OSError as exc:
        strip_prefix_from_error(exc)  # its files are named as the person knows them
        raise


async def save_backup_destination(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Store the folder of the request as where the backups go."""
    vault_root, memory_root, locale = _for_change(profile_path)
    request = _read_request(payload, locale)
    try:
        return await asyncio.to_thread(_save, vault_root, memory_root, request, locale)
    except BackupError as exc:
        raise _backup_refusal(exc, locale) from exc
    except OSError as exc:
        strip_prefix_from_error(exc)  # its files are named as the person knows them
        raise


def _store_reminder(memory_base: Path, days: int | None, locale: str) -> None:
    """Change this one field of the stored backup, under the lock of the settings."""
    gone = _refusal("reminder_gone", locale, status=HTTPStatus.CONFLICT)
    found = find_profile(memory_base)
    if found is None:
        raise gone

    def change(current: BackupProfile | None) -> BackupProfile:
        if current is None:
            raise gone
        current.reminder_days = days
        return current

    update_profile(found[0], change)


async def save_backup_reminder(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Store after how long without a complete backup the person is reminded.

    The request names the vault its card shows: a window left on another one changes
    nothing.
    """
    vault_root, memory_root, locale = _for_change(profile_path)
    days = payload.get(_DAYS_FIELD)
    offered = days is None or (type(days) is int and days in _REMINDER_CHOICES)
    if _DAYS_FIELD not in payload or not offered:
        raise _refusal("reminder_invalid", locale)
    memory_base = memory_root or vault_root
    if payload.get(_SHOWN_FIELD) != api.shown_vault(memory_base):
        raise _refusal("reminder_other_vault", locale, status=HTTPStatus.CONFLICT)
    try:
        await asyncio.to_thread(_store_reminder, memory_base, days, locale)
    except BackupError as exc:
        raise _backup_refusal(exc, locale) from exc
    return {"status": "saved"}


def _label_of(kind: str, folder: Path, locale: str) -> str:
    """Return the name of the disk of a proposal, or nothing for a OneDrive folder."""
    if kind not in (KIND_DRIVE, KIND_REMOVABLE):
        return ""
    facts = volume_name(folder)
    name = "" if facts is None else facts[0]
    return disk_label(name, folder.drive, removable=kind == KIND_REMOVABLE, locale=locale)


def _rows(
    roots: Sequence[Path], current: str | None, locale: str
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Return the proposals that a check would accept, and what the policy refuses."""
    rows: list[dict[str, Any]] = []
    count, allowed = 0, ""
    for item in panel_suggestions(roots, seconds=ASKED_LOOK_SECONDS):
        try:
            check_destination(item.path, roots)
        except BackupError as exc:
            if exc.key == "backup.error.outside_allowed_roots":
                count, allowed = count + 1, printable(str(exc.params["roots"]))
            continue
        except OSError:
            continue
        path = str(item.path)
        rows.append(
            {
                "kind": item.kind,
                "path": path,
                "label": _label_of(item.kind, item.path, locale),
                "synced": item.kind in ONEDRIVE_KINDS or is_synced_for_panel(item.path),
                "current": path == current,
            }
        )
    return rows, {"count": count, "roots": allowed} if count else None


async def list_backup_destinations(
    _query: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Propose folders for the backups; only Windows has disks to propose."""
    snapshot = read_companion_profile(profile_path)
    locale = api.companion_locale(profile_path)
    vault_root, settings = api._build_runtime_settings(snapshot.profile)
    if vault_root is None:
        raise ValueError(t("companion.errors.vault_required", locale=locale))
    base = settings.memory_root or vault_root
    found = api._found_backup(base)
    current = None if found is None else found[1].destination
    windows = _platform() == "win32"
    rows, refused = (
        await asyncio.to_thread(_rows, [vault_root, base], current, locale)
        if windows
        else ([], None)
    )
    return {
        "current": None
        if found is None
        else {
            "path": found[1].destination,
            "synced": found[1].synced
            or counts_as_synced(Path(found[1].destination), declared_local=found[1].declared_local),
        },
        "rows": rows,
        "refused": refused,
        "look_again": windows,
        "example": _example(),
    }
