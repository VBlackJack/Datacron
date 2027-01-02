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
"""The locked copy for the panel: the places, the words, one job with its progress.

The words are a secret: they are in no log, no job answer, no state and no file. The one
answer that holds new words is that of ``/api/locked/words``; a typed word that is not in
the list is given back by the check of the words. A request body is never logged.

Contract. Every route takes the session token; none is exclusive.

``POST /api/locked/look`` ``{}``, asks no place for more than a few seconds::

    {"blocked": "" | "read_only" | "profile_damaged" | "no_vault" | "folders_missing",
     "message": str, "detail": str,
     "places": [{"path": str, "kind": "last" | "onedrive_personal" | "onedrive_company"
                 | "onedrive" | "disk" | "computer", "label": str,
                 "same": str}],     # "last" only
     "refused": {"count": int, "roots": str} | null,   # places the organization refuses
     "example": str,
     "not_copied": [str],           # folders opened for reading only, never copied
     "looking": bool,               # a place has not answered yet: ask again
     "job": job | null}

``same`` is the label the last folder would have if it was proposed as its own kind, a
OneDrive or a disk, and ``""`` when it is none of the proposed folders. The label of the
"last" place says it instead of the path. A last folder that is Downloads has the kind
``computer``. A place that does not answer in time is left out and sets ``looking``.

``POST /api/locked/folder`` ``{"folder": str}``::

    {"folder": str,                 # normal form; as typed when refused
     "state": "ready" | "missing" | "refused",
     "code": str, "message": str,   # "" unless refused
     "online": "yes" | "maybe" | "no", "fat32": bool,
     "readable": [{"path": str, "what": "notes" | "backups"}]}

``readable`` is what can be read without words in the same online account or on the same
removable disk. ``code`` is ``destination_empty``, ``relative_path``, ``folder_silent``,
``not_folder``, ``folder_absent``, ``parent_missing``, ``not_mounted``, ``inside_vault``,
``outside_allowed_roots``, or a value of ``blocked``.

``POST /api/locked/measure`` ``{"folder": str}``, may be long; 400 or 409 as ``start``::

    {"measured": bool, "files": int, "bytes": int,
     "computer": {"needed": int, "free": int, "short": bool},
     "place": null | {"needed": int, "free": int, "short": bool}}

``place`` is null when the folder is on the volume of the temporary folder, which then
needs three times the size, or when its free room cannot be told.

``POST /api/locked/words`` ``{}`` -> ``{"words": [8 str], "sheet": int}``, never the sheet
number of the last copy.

``POST /api/locked/check`` ``{"words": str}``::

    {"ok": true, "sheet": int}
    | {"ok": false, "problem": "empty" | "unknown" | "missing" | "extra" | "order",
       "position": int, "count": int, "word": str, "near": str}

``POST /api/locked/start`` ``{"folder": str, "words": str}`` -> job. 400 with ``code``
``words`` (and the fields of the check) or a code of the folder; 409 ``full`` (only when
the place has less than the room every copy leaves free; the exact size is judged by the
job, which says ``full`` or ``fat32``), ``no_vault``, ``folders_missing``,
``profile_damaged``, ``job_running`` (its own job: follow it), ``copy_running``,
``restore_running``; 403 in read-only mode.

``GET /api/locked/progress`` -> job, or ``{"status": "none"}``.
``POST /api/locked/cancel`` ``{}`` -> job; ignored once ``can_stop`` is false.
``POST /api/locked/close`` ``{}`` -> ``{"status": "none"}``; a running job is kept.
``GET /api/state`` carries ``"locked": {"job": job | null,
"last": {"date": iso str, "folder": str, "sheet": int} | null}``.

job::

    {"kind": "locked", "status": "running" | "done" | "failed" | "stopped",
     "step": "preparing" | "packing" | "writing" | "checking" | "finishing",
     "done": int, "total": int, "files": int, "seconds_left": int | null,
     # done/total: bytes, in "packing" (of the notes), "writing" and "checking" (of the copy)
     "stalled_seconds": int, "can_stop": bool, "stopping": bool,
     "folder": str,                 # full path
     "online": "yes" | "maybe" | "no"}

A ``done`` job adds ``current`` (whether the notes folder of the profile, where the last
copy is kept, is still that of the job), ``not_copied`` (as in ``look``), ``name``,
``date`` (when the copy was made, the ``locked.last.date`` of ``/api/state`` for that
copy), ``sheet``, ``size``, ``copied_files``, ``missing`` (first ones,
``{"name", "folder"}``), ``missing_total``, ``checked``, ``in_use``, ``text`` and
``outside``. A ``failed`` job adds ``reason`` (``protected``, ``denied``, ``full``,
``fat32``, ``gone``, ``differs``, ``disk``, ``no_folder``, ``refused``, ``other``),
``message``, ``detail``, ``needed``, ``free``, ``where`` (``computer``, ``place`` or
empty) and ``left`` (``nothing`` or ``partial``). A ``stopped`` job adds ``left``.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import Any, Final, cast

from datacron.backup import BackupError, destinations, printable
from datacron.backup import emergency as copying
from datacron.backup.counted_copy import count_copy
from datacron.backup.emergency import ARCHIVE_NAME, PLAIN_NAME, CopyFailedError, measure
from datacron.backup.locked_copy import (
    LastCopy,
    LockedResult,
    last_copy,
    make_locked_copy,
    remember,
)
from datacron.backup.phrase import Phrase
from datacron.backup.runner import is_backup_name
from datacron.backup.settings import read_profiles
from datacron.backup.words import WordsError, new_words, read_words, sheet_number

# The modules of the panel import each other: taken as modules.
from datacron.companion import api, destination, emergency
from datacron.companion.folders import CompanionRefusalError, clean_folder_text
from datacron.core.config import Settings
from datacron.core.durability import ReadOnlyModeError
from datacron.core.logger import get_logger
from datacron.core.paths import is_within, openable_path, strip_prefix_from_error
from datacron.core.policy import load_system_policy
from datacron.i18n import t

__all__ = [
    "SUBFOLDER",
    "cancel_locked_copy",
    "check_locked_words",
    "close_locked_copy",
    "current_job",
    "draw_locked_words",
    "get_locked_progress",
    "judge_locked_folder",
    "look_for_places",
    "measure_locked_copy",
    "start_locked_copy",
    "state",
    "word_fields",
]

_LOGGER = get_logger(__name__)

# The folder proposed on a OneDrive and on a disk; the restore looks in "Datacron ...".
SUBFOLDER: Final[str] = "Datacron Locked Copies"
_PLACES_SECONDS: Final[float] = 3.0
# The hint about readable neighbours; the folder is accepted without it.
_READABLE_SECONDS: Final[float] = 5.0
# The start of the folders Datacron makes at the top of a disk, matched folded.
_COPY_FOLDER_PREFIX: Final[str] = "datacron "
_MISSING_SHOWN: Final[int] = 20
# What the temporary folder and the place need, in times the size of the files.
_ROOM_TOGETHER: Final[int] = 3
_ROOM_APART: Final[int] = 2
_ROOM_PLACE: Final[int] = 1
# The check after writing reads the content, its code, then the file itself.
_CHECK_READINGS: Final[int] = 3
_NONE: Final[dict[str, str]] = {"status": "none"}
_REFUSED_BY_POLICY: Final[str] = "backup.error.outside_allowed_roots"


@dataclass(frozen=True, slots=True)
class _Asked:
    """What one locked copy is made of. The words are not part of it."""

    vault: Path
    memory: Path | None
    settings: Settings
    folder: Path
    online: str
    system: str
    locale: str
    created: datetime
    not_copied: tuple[str, ...]


class _Job(emergency.PanelJob):
    """One locked copy."""

    _LEFT_UNKNOWN = "partial"
    _LOGGED = "Locked copy failed unexpectedly"

    def __init__(self, asked: _Asked, phrase: Phrase) -> None:
        super().__init__()
        self.asked = asked
        # Until the run ends, and no longer.
        self.phrase: Phrase | None = phrase
        self.where = ""

    def _make(self) -> dict[str, Any]:
        asked = self.asked
        result = make_locked_copy(
            asked.folder,
            asked.vault,
            asked.memory,
            asked.settings,
            phrase=cast("Phrase", self.phrase),
            system=asked.system,
            locale=asked.locale,
            progress=self,
            created=asked.created,
        )
        try:
            remember(asked.memory or asked.vault, result)
        except Exception as exc:  # the copy is made, whatever remembering it does
            _LOGGER.warning(
                "The last copy could not be remembered: %s", strip_prefix_from_error(exc)
            )
        try:
            count_copy(
                asked.memory or asked.vault,
                asked.vault,
                "locked",
                result.created,
                missing=result.missing,
                damaged_journal=result.damaged_journal,
                folders=result.folders,
            )
        except Exception as exc:  # the copy is made, whatever recording it does
            _LOGGER.warning(
                "The copy could not be recorded for the reminder: %s",
                strip_prefix_from_error(exc),
            )
        return {**_done(result), "not_copied": [printable(path) for path in asked.not_copied]}

    def _failed(self, failure: CopyFailedError) -> dict[str, Any]:
        self.where = failure.where
        return {**super()._failed(failure), "where": failure.where}

    def _forget(self) -> None:
        self.phrase = None

    def _still_to_come(self) -> int:
        return _CHECK_READINGS * self.total

    def answer(self, locale: str, folder_now: Callable[[], Path | None]) -> dict[str, Any]:
        """Say the job; ``folder_now`` gives the notes folder of now, asked of a done job."""
        payload: dict[str, Any] = {
            "kind": "locked",
            **self.progress(),
            "folder": printable(str(self.asked.folder)),
            "online": self.asked.online,
        }
        if payload["status"] != "running":
            payload.update(self.outcome)
        if payload["status"] == "done":
            payload["current"] = _same_folder(folder_now(), self.asked.memory or self.asked.vault)
        if payload["status"] == "failed":
            payload["message"] = _reason_sentence(self.reason, self.where, locale)
        return payload


def _same_folder(one: Path | None, other: Path) -> bool:
    return one is not None and os.path.normcase(str(one)) == os.path.normcase(str(other))


def _when(created: datetime) -> str:
    """Return the moment a copy was made, as every answer says it."""
    return created.isoformat(timespec="seconds")


def _done(result: LockedResult) -> dict[str, Any]:
    return {
        "name": printable(result.path.name),
        "date": _when(result.created),
        "sheet": result.sheet,
        "size": result.size,
        "copied_files": result.files,
        "missing": [
            {"name": printable(name), "folder": folder}
            for name, folder in result.missing[:_MISSING_SHOWN]
        ],
        "missing_total": len(result.missing),
        "checked": result.checked,
        "in_use": result.in_use,
        "text": result.text,
        "outside": [printable(str(path)) for path in result.outside],
    }


def _reason_sentence(reason: str, where: str, locale: str) -> str:
    name = f"full_{where or 'place'}" if reason == "full" else reason
    return t(f"companion.errors.locked_fail_{name}", locale=locale)


def _refusal(
    code: str,
    message: str,
    *,
    status: HTTPStatus = HTTPStatus.CONFLICT,
    extra: Mapping[str, Any] | None = None,
) -> CompanionRefusalError:
    return CompanionRefusalError(message, code=code, http_status=status, extra=extra)


# The words


def word_fields(error: WordsError) -> dict[str, Any]:
    """Return what is wrong with typed words, for the sentences of the page."""
    return {
        "problem": error.problem,
        "position": error.position,
        "count": error.count,
        "word": error.word,
        "near": error.near,
    }


def _typed_words(payload: Mapping[str, Any]) -> str:
    value = payload.get("words")
    return value if isinstance(value, str) else ""


# The folder


@dataclass(frozen=True, slots=True)
class _Judged:
    """What a look at a folder that can receive found."""

    folder: Path
    exists: bool
    online: str
    fat32: bool
    system: str


def _example() -> str:
    return destination._example().removesuffix(destinations.BACKUPS_SUBFOLDER) + SUBFOLDER


def _shared_place(folder: Path) -> Path | None:
    """Return the online account or removable disk that holds ``folder``, if any does."""
    account = destinations.account_root(folder)
    if account is not None:
        return account
    disks, _looking = destinations.disks_in_reach((), seconds=_PLACES_SECONDS)
    return next(
        (disk.root for disk in disks if disk.removable and is_within(folder, disk.root)), None
    )


def _holds_archives(folder: Path) -> bool:
    try:
        with os.scandir(openable_path(folder)) as scan:
            return any(
                entry.name in {ARCHIVE_NAME, PLAIN_NAME} or is_backup_name(entry.name)
                for entry in scan
            )
    except OSError:
        return False


def _held_at(held: Path, place: Path) -> bool:
    """Whether ``held`` is in ``place``; a share is compared by spelling, never resolved."""
    if destinations.is_network_path(held) or destinations.is_network_path(place):
        spelled = [Path(os.path.normcase(os.path.normpath(path))) for path in (held, place)]
        return spelled[0].is_relative_to(spelled[1])
    return is_within(held, place)


def _readable(folder: Path, notes: tuple[Path, ...]) -> list[dict[str, str]]:
    """Return what is at the same place as ``folder`` and needs no words."""
    place = _shared_place(folder)
    if place is None:
        return []
    found: dict[str, str] = {}
    for held in notes:
        if _held_at(held, place):
            found[str(held)] = "notes"
    backups: list[Path] = []
    with suppress(BackupError, OSError):
        backups = [Path(profile.destination) for profile in read_profiles()[0].values()]
    with suppress(OSError), os.scandir(openable_path(place)) as scan:
        backups += [
            place / entry.name
            for entry in scan
            if entry.name.casefold().startswith(_COPY_FOLDER_PREFIX)
        ]
    for held in backups:
        if _held_at(held, place) and _holds_archives(held):
            found.setdefault(str(held), "backups")
    return [{"path": printable(path), "what": what} for path, what in found.items()]


def _roots(context: emergency._Context) -> list[Path]:
    """Every folder of notes: nothing is ever written inside one."""
    return [*context.folders, *map(Path, context.not_copied)]


def _look_at(text: str, roots: list[Path], locale: str) -> _Judged:
    folder, exists = destination.judged_folder(text, roots, locale)
    system = destinations.file_system_of(folder)
    return _Judged(
        folder=folder,
        exists=exists,
        online=destinations.sent_online(folder),
        fat32=destinations.limits_file_size(folder, system),
        system=system,
    )


def _judged(context: emergency._Context, raw: str) -> _Judged:
    """Judge the folder for a set time; raise the refusal with its sentence."""
    locale = context.locale
    roots = _roots(context)
    try:
        return destination.looked_at_folder(
            raw,
            locale,
            subject=("locked_folder", *map(str, roots)),
            probe=partial(_look_at, roots=roots, locale=locale),
            example=_example(),
        )
    except BackupError as exc:
        code = exc.key.rsplit(".", 1)[-1]
        shown = {name: printable(str(value)) for name, value in exc.params.items()}
        if code == "inside_vault":
            sentence = t("companion.errors.locked_folder_inside", locale=locale, **shown)
        elif code == "outside_allowed_roots":
            sentence = t("companion.errors.locked_folder_policy", locale=locale, **shown)
        elif code == "read_only":
            sentence = t("companion.errors.read_only_policy", locale=locale)
        else:
            sentence = t(exc.key, locale=locale, **exc.params)
        raise _refusal(code, sentence, status=HTTPStatus.BAD_REQUEST) from exc
    except CompanionRefusalError as exc:
        message = str(exc)
        if exc.code == "folder_absent":
            message = t(
                "companion.errors.locked_folder_absent",
                locale=locale,
                path=printable(exc.path or ""),
            )
        raise _refusal(exc.code, message, status=HTTPStatus.BAD_REQUEST) from exc


def _text(payload: Mapping[str, Any]) -> str:
    value = payload.get("folder")
    return value if isinstance(value, str) else ""


def _blocked_refusal(context: emergency._Context) -> CompanionRefusalError:
    return _refusal(context.blocked, context.message())


# The room


def _free(path: Path) -> int:
    existing = next((part for part in (path, *path.parents) if part.exists()), path)
    return shutil.disk_usage(existing).free


def _room(path: Path, needed: int, measured: bool) -> dict[str, Any]:
    free = _free(path)
    return {"needed": needed, "free": free, "short": measured and free < needed}


def _sizes(context: emergency._Context, folder: Path) -> dict[str, Any]:
    try:
        count, size = measure(cast("Path", context.vault), context.memory)
        measured = True
    except OSError:
        count = size = 0
        measured = False
    temporary = Path(tempfile.gettempdir())
    together = destinations.same_volume(folder, temporary)
    computer = _room(temporary, (_ROOM_TOGETHER if together else _ROOM_APART) * size, measured)
    place = None
    if not together:
        with suppress(OSError):
            place = _room(folder, _ROOM_PLACE * size, measured)
    return {
        "measured": measured,
        "files": count,
        "bytes": size,
        "computer": computer,
        "place": place,
    }


def _refuse_full_place(folder: Path, locale: str) -> None:
    """Refuse before the job only what is certain.

    The size of the copy is not known before it is packed: the job judges it.
    """
    try:
        free = _free(folder)
    except OSError:
        return
    if free < copying._SPARE_BYTES:
        raise _refusal(
            "full",
            _reason_sentence("full", "place", locale),
            extra={"needed": copying._SPARE_BYTES, "free": free, "where": "place"},
        )


# The routes


def _job() -> _Job | None:
    job = emergency._SLOT.locked
    return job if isinstance(job, _Job) else None


def current_job(locale: str, folder_now: Callable[[], Path | None]) -> dict[str, Any] | None:
    """Return the locked copy of this panel, running or ended and not yet closed."""
    job = _job()
    return None if job is None else job.answer(locale, folder_now)


def _last(memory_base: Path | None) -> LastCopy | None:
    if memory_base is None:
        return None
    try:
        return last_copy(memory_base)
    except OSError:
        # The memory is found by its resolved folder, which a locked disk cannot give.
        return None


def _base(context: emergency._Context) -> Path | None:
    return context.memory or context.vault


def state(locale: str, memory_base: Path | None) -> dict[str, Any]:
    """Return what ``/api/state`` says of the locked copy; no disk is looked at."""
    last = _last(memory_base)
    return {
        "job": current_job(locale, lambda: memory_base),
        "last": None
        if last is None
        else {
            "date": _when(last.created),
            "folder": printable(str(last.folder)),
            "sheet": last.sheet,
        },
    }


def _place_refusal(folder: Path, roots: list[Path]) -> str:
    """Return the key of what refuses ``folder``, ``""`` when it can receive."""
    try:
        destinations.check_destination(folder, roots)
    except BackupError as exc:
        return exc.key
    except (OSError, ValueError, RuntimeError):
        return "unreadable"
    return ""


def _places(context: emergency._Context) -> dict[str, Any]:
    locale = context.locale
    roots = _roots(context)
    online = destinations.begin_onedrive_look()
    online_until = time.monotonic() + _PLACES_SECONDS
    disks, looking = destinations.disks_in_reach(context.folders, seconds=_PLACES_SECONDS)
    candidates: list[tuple[str, Path, str]] = []
    last = _last(_base(context))
    if last is not None:
        there = destinations.bounded_look(
            ("locked_last", str(last.folder)),
            partial(os.path.isdir, openable_path(last.folder)),
            seconds=_PLACES_SECONDS,
        )
        looking = looking or there is None
        if there:
            candidates.append(("last", last.folder, ""))
    accounts, silent = online(max(0.0, online_until - time.monotonic()))
    looking = looking or silent
    for account in accounts:
        label = t(f"companion.locked.place_{account.kind}", locale=locale, folder=SUBFOLDER)
        candidates.append((account.kind, account.path / SUBFOLDER, label))
    refused: set[str] = set()  # by folder, so that one is never counted twice
    for disk in disks:
        if disk.refused:
            if disk.refused == "policy":
                refused.add(os.path.normcase(str(disk.root / SUBFOLDER)))
            continue
        name = destinations.disk_label(
            disk.name, disk.letter, removable=disk.removable, locale=locale
        )
        label = t("companion.locked.place_disk", locale=locale, disk=name, folder=SUBFOLDER)
        candidates.append(("disk", disk.root / SUBFOLDER, label))
    label = t("companion.locked.place_computer", locale=locale)
    downloads = destinations.downloads_folder()
    # The page knows Downloads by its kind: the last folder keeps it when it is that one.
    candidates = [
        ("computer", folder, label)
        if os.path.normcase(str(folder)) == os.path.normcase(str(downloads))
        else (kind, folder, shown)
        for kind, folder, shown in candidates
    ]
    candidates.append(("computer", downloads, label))
    # A folder is judged by resolving it, which may never end on a share that is off.
    checks = [
        destinations.begin_look(
            ("locked_place", str(folder), *map(str, roots)),
            partial(_place_refusal, folder, roots),
        )
        for _kind, folder, _label in candidates
    ]
    deadline = time.monotonic() + _PLACES_SECONDS
    proposed = {
        os.path.normcase(str(folder)): shown for kind, folder, shown in candidates if kind != "last"
    }
    places: dict[str, dict[str, str]] = {}
    for (kind, folder, shown), check in zip(candidates, checks, strict=True):
        key = os.path.normcase(str(folder))
        if key in places:
            continue
        verdict = check(max(0.0, deadline - time.monotonic()))
        if verdict is None:
            looking = True
            continue
        if verdict:
            if verdict == _REFUSED_BY_POLICY:
                refused.add(key)
            continue
        place = {"path": str(folder), "kind": kind}
        label = shown
        if kind == "last":
            same = proposed.get(key, "")
            place["same"] = printable(same)
            label = t("companion.locked.place_last", locale=locale, path=same or str(folder))
        places[key] = {**place, "label": printable(label)}
    return {
        "places": list(places.values()),
        "refused": _refusals(len(refused - places.keys())),
        "looking": looking,
    }


def _refusals(count: int) -> dict[str, Any] | None:
    """Say how many places the organization refuses, and which folders it allows."""
    if not count:
        return None
    _, policy = load_system_policy()
    allowed = () if policy is None else policy.allowed_write_roots
    return {"count": count, "roots": printable(", ".join(map(str, allowed)))}


async def look_for_places(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Say where a copy can be put; nothing of the notes is read."""
    context = emergency._context(profile_path)
    found: dict[str, Any] = {"places": [], "refused": None, "looking": False}
    if not context.blocked:
        found = await asyncio.to_thread(_places, context)
    return {
        "blocked": context.blocked,
        "message": context.message(),
        "detail": printable(context.damage),
        "example": _example(),
        "not_copied": [printable(path) for path in context.not_copied],
        "job": current_job(context.locale, partial(_base, context)),
        **found,
    }


async def judge_locked_folder(
    payload: Mapping[str, Any], *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Say whether the folder can receive a copy, and what the person must know of it."""
    context = emergency._context(profile_path)
    try:
        if context.blocked:
            raise _blocked_refusal(context)
        judged = await asyncio.to_thread(_judged, context, _text(payload))
    except CompanionRefusalError as exc:
        return {
            "folder": printable(clean_folder_text(_text(payload))),
            "state": "refused",
            "code": exc.code,
            "message": str(exc),
            "online": "no",
            "fat32": False,
            "readable": [],
        }
    roots = tuple(_roots(context))
    readable = await asyncio.to_thread(
        destinations.bounded_look,
        ("locked_readable", str(judged.folder), *map(str, roots)),
        partial(_readable, judged.folder, roots),
        seconds=_READABLE_SECONDS,
    )
    return {
        "folder": str(judged.folder),
        "state": "ready" if judged.exists else "missing",
        "code": "",
        "message": "",
        "online": judged.online,
        "fat32": judged.fat32,
        "readable": readable or [],
    }


def _measured(context: emergency._Context, raw: str) -> dict[str, Any]:
    return _sizes(context, _judged(context, raw).folder)


async def measure_locked_copy(
    payload: Mapping[str, Any], *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Count and size what will be copied, and the room it needs."""
    context = emergency._context(profile_path)
    if context.blocked:
        raise _blocked_refusal(context)
    return await asyncio.to_thread(_measured, context, _text(payload))


async def draw_locked_words(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Draw 8 new words, of another sheet than that of the last copy. Nothing is kept."""
    context = emergency._context(profile_path)
    last = _last(_base(context))
    while True:
        phrase = new_words(context.locale)
        sheet = sheet_number(phrase)
        if last is None or sheet != last.sheet:
            return {"words": phrase.text.split(), "sheet": sheet}


async def check_locked_words(
    payload: Mapping[str, Any], *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Say whether typed words can be those of a copy, and the number of their sheet."""
    try:
        phrase = read_words(_typed_words(payload))
    except WordsError as exc:
        return {"ok": False, **word_fields(exc)}
    return {"ok": True, "sheet": sheet_number(phrase)}


def _refuse_if_busy(locale: str) -> None:
    running = emergency.busy()
    if not running:
        return
    code, key = {
        "locked": ("job_running", "locked_job_running"),
        "copy": ("copy_running", "locked_copy_running"),
        "restore": ("restore_running", "emergency_restore_running"),
    }[running]
    raise _refusal(code, t(f"companion.errors.{key}", locale=locale))


def _start(
    context: emergency._Context,
    vault: Path,
    settings: Settings,
    raw: str,
    phrase: Phrase,
    folder_now: Callable[[], Path | None],
) -> dict[str, Any]:
    locale = context.locale
    # Before the looks, which may be long; asked again under the lock.
    _refuse_if_busy(locale)
    judged = _judged(context, raw)
    _refuse_full_place(judged.folder, locale)
    with emergency._SLOT.lock:
        _refuse_if_busy(locale)
        job = _Job(
            _Asked(
                vault=vault,
                memory=context.memory,
                settings=settings,
                folder=judged.folder,
                online=judged.online,
                system=judged.system,
                locale=locale,
                created=datetime.now().astimezone(),
                not_copied=context.not_copied,
            ),
            phrase,
        )
        job.start()
        emergency._SLOT.locked = job
    return job.answer(locale, folder_now)


async def start_locked_copy(
    payload: Mapping[str, Any], *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Judge the words and the folder again, then copy in a thread."""
    context = emergency._context(profile_path)
    if context.blocked == "read_only":
        raise ReadOnlyModeError(context.message())
    if context.blocked:
        raise _blocked_refusal(context)
    try:
        phrase = read_words(_typed_words(payload))
    except WordsError as exc:
        raise _refusal(
            "words",
            t("companion.errors.locked_words", locale=context.locale),
            status=HTTPStatus.BAD_REQUEST,
            extra=word_fields(exc),
        ) from None
    vault, settings = context.vault, context.settings
    if vault is None or settings is None:
        raise _refusal("no_vault", t("companion.errors.emergency_no_vault", locale=context.locale))
    folder_now = partial(_folder_now, profile_path)
    return await asyncio.to_thread(
        _start, context, vault, settings, _text(payload), phrase, folder_now
    )


def _folder_now(profile_path: Path | None) -> Path | None:
    return _base(emergency._context(profile_path))


async def get_locked_progress(
    _query: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Say where the job is."""
    folder_now = partial(_folder_now, profile_path)
    return current_job(api.companion_locale(profile_path), folder_now) or dict(_NONE)


async def cancel_locked_copy(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Ask a running copy to stop. No question is asked."""
    job = _job()
    if job is not None:
        job.cancel()
    return await get_locked_progress(profile_path=profile_path)


async def close_locked_copy(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Forget an ended job; a running one stays."""
    with emergency._SLOT.lock:
        job = _job()
        if job is not None and job.status != "running":
            emergency._SLOT.locked = None
    return await get_locked_progress(profile_path=profile_path)
