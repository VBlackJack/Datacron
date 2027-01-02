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
"""The emergency copy for the panel: the disks, one job with its progress, a cancel.

Contract. Every route takes the session token; none is exclusive, so none waits for, nor
holds back, another action of the panel.

``POST /api/emergency/disks`` ``{}``, asks no disk for more than a few seconds::

    {"blocked": "" | "read_only" | "profile_damaged" | "no_vault" | "folders_missing",
     "message": str,            # the sentence of "blocked", else ""
     "detail": str,             # for a damaged profile: its path and error, else ""
     "folders": [{"path": str, "missing": bool}],   # one, or two when there are two
     "not_copied": [str],       # folders opened for reading only, never copied
     "disks": [{"id": str,      # given back to "start"
                "label": str,   # "BACKUP (H:)", "USB stick (E:)"; the folder name outside Windows
                "name": str, "letter": str, "system": str, "free": int,
                "removable": bool,   # false: "perhaps inside this computer"
                "refused": "" | "vault" | "read_only" | "policy" | "synced"}],
     "chosen": str | null,      # the only removable disk that can receive
     "looking": bool,           # a disk has not answered yet: ask again at once
     "job": job | null}

``POST /api/emergency/measure`` ``{}``, may be long; nothing waits for it::

    {"measured": bool, "files": int, "bytes": int,
     "minutes": [low, high] | null,          # null: under a minute, say no duration
     "temp": {"folder": str, "free": int, "needed": int, "short": bool},
     "installer": bool,                      # this computer has it to put on the disk
     "disks": [{"id": str, "may_not_fit": "" | "space" | "fat32",
                "usual": null | {"date": iso, "age_days": int, "name": str,
                                 "folder": str, "opens_in_explorer": bool}}]}

``POST /api/emergency/start`` ``{"disk": id}`` -> job. 409 with ``code`` ``job_running``
(follow that job), ``restore_running``,
``locked_running`` (a locked copy is being made), ``disk_left``, ``profile_damaged``,
``no_vault``, ``folders_missing``,
or a reason of a failed job when the folder cannot be made on the disk; 403 in read-only
mode. Every refusal carries ``error``, the sentence.

``GET /api/emergency/progress`` -> job, or ``{"status": "none"}``. Looks at no disk.
``POST /api/emergency/cancel`` ``{}`` -> job; ignored once ``can_stop`` is false. In the
step ``aside`` the copy is finished, and a cancel stops only the files put beside it.
``POST /api/emergency/close`` ``{}`` -> ``{"status": "none"}``; a running job is kept.
``GET /api/state`` carries ``"emergency": {"job": job | null}``.

job::

    {"kind": "copy", "status": "running" | "done" | "failed" | "stopped",
     "step": "preparing" | "packing" | "writing" | "checking" | "finishing" | "aside",
     "done": int, "total": int,    # bytes, in "packing", "writing", "checking" and
                                   # "aside"; else 0
     "files": int,                 # files gathered, in "preparing" and "packing"
     "seconds_left": int | null,
     "stalled_seconds": int,       # only while the disk is written or read; 0 under 30 s
     "can_stop": bool, "stopping": bool,
     "disk": id, "disk_label": str, "folder": str,
     "removable": bool,            # false: the disk is perhaps inside this computer
     "can_check": bool}            # this system can read the copy from the disk itself

A ``done`` job adds ``archive`` (the file name), ``plain`` (Datacron refused the vault: a
plain ZIP of every readable file), ``checked`` (compared after being read from the disk
itself; never outside Windows), ``not_copied`` (folders opened for reading only),
``aside`` (files whose name the copy cannot take, put in ``aside_file`` beside it),
``aside_stopped`` (the person cancelled that: they are among ``missing``),
``unlocked`` (an assistant was writing: the very last changes may be missing),
``installer``, ``text`` (the text was written), ``size``, ``copied_files``, ``missing``
(first ones, ``{"name", "folder"}``), ``missing_total``
(above 0: on the disk but NOT complete), ``outside`` (write folders not copied) and
``detail`` (why the copy is plain).

A ``failed`` job adds ``reason`` (``protected``, ``denied``, ``full``, ``fat32``,
``gone``, ``differs``, ``disk``, ``no_folder``, ``other``), ``message`` (the sentence),
``detail``, ``needed``, ``free`` and ``left`` (``nothing``, or ``folder``: an incomplete
folder named ``folder`` may be on the disk). A ``stopped`` job adds ``left``.
"""

from __future__ import annotations

import asyncio
import ctypes
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any, Final, Protocol

from datacron.backup import printable
from datacron.backup.counted_copy import count_copy
from datacron.backup.destinations import (
    ASKED_LOOK_SECONDS,
    FAT_SYSTEMS,
    DiskInReach,
    disk_label,
    disks_in_reach,
)
from datacron.backup.emergency import (
    ASIDE_STEP,
    PLAIN_NAME,
    CopyFailedError,
    CopyResult,
    CopyStoppedError,
    as_row,
    failure_reason,
    installer_here,
    make_copy,
    measure,
    minutes,
    new_folder,
    temporary_room,
    usual_backup_on,
)

# The two modules import each other, as with the archives: taken as a module.
from datacron.companion import api, backups
from datacron.companion.folders import CompanionRefusalError
from datacron.config_contract import read_companion_profile
from datacron.core.config import Settings
from datacron.core.durability import ReadOnlyModeError
from datacron.core.logger import get_logger
from datacron.core.paths import openable_path, strip_prefix_from_error
from datacron.i18n import t

__all__ = [
    "PanelJob",
    "busy",
    "cancel_emergency_copy",
    "close_emergency_copy",
    "current_job",
    "get_emergency_progress",
    "list_emergency_disks",
    "measure_emergency_copy",
    "start_emergency_copy",
]

_LOGGER = get_logger(__name__)

# How long the list waits for the disks: a slow one is added at the next request.
_DISKS_SECONDS: Final[float] = 3.0
_STALLED_AFTER_SECONDS: Final[float] = 30.0
# Before this, the speed of a disk says nothing of the time left.
_SPEED_AFTER_SECONDS: Final[float] = 2.0
_DISK_STEPS: Final[frozenset[str]] = frozenset({"writing", "checking", "finishing", ASIDE_STEP})
_MISSING_SHOWN: Final[int] = 20
_FAT_LIMIT: Final[int] = 4 * 1024**3 - 1
# Windows: stay awake until told otherwise.
_ES_CONTINUOUS: Final[int] = 0x80000000
_ES_SYSTEM_REQUIRED: Final[int] = 0x00000001
_NONE: Final[dict[str, str]] = {"status": "none"}


def _keep_awake(awake: bool) -> None:
    """Keep the computer from sleeping while the copy runs; nothing outside Windows."""
    if sys.platform == "win32":
        state = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if awake else 0)
        ctypes.WinDLL("kernel32").SetThreadExecutionState(ctypes.c_uint32(state))


@dataclass(frozen=True, slots=True)
class _Asked:
    """What one copy is made of."""

    vault: Path
    memory: Path | None
    settings: Settings
    disk: DiskInReach
    disk_label: str
    folder: Path
    locale: str
    created: datetime
    not_copied: tuple[str, ...]


class PanelJob(threading.Thread):
    """One long job of the panel that writes a copy, with its progress and its cancel.

    It follows a copy as :class:`datacron.backup.emergency.Progress` asks. Closing or
    reloading the page does not stop it. A subclass says what is made (``_make``), what
    a failure adds (``_failed``) and what may stay after an unforeseen one.
    """

    # What may stay at the place when the failure is one nobody foresaw.
    _LEFT_UNKNOWN = "folder"
    _LOGGED = "Emergency copy failed unexpectedly"

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.status = "running"
        self.current = "preparing"
        self.done = self.total = self.count = 0
        self.stop = threading.Event()
        self.final = False
        # Guards ``final`` and ``stop`` together: a cancel decides on one, sets the other.
        self._gate = threading.Lock()
        self.moved = self.step_started = time.monotonic()
        self.outcome: dict[str, Any] = {}
        self.reason = ""

    @property
    def stoppable(self) -> bool:
        """Before the copy has its final name."""
        return not self.final

    def check(self) -> None:
        if self.stop.is_set() and self.stoppable:
            raise CopyStoppedError

    def step(self, name: str) -> None:
        if name != self.current:
            self.current = name
            self.done = self.total = 0
            self.moved = self.step_started = time.monotonic()

    def amount(self, done: int, total: int) -> None:
        self.moved = time.monotonic()
        self.done, self.total = done, total

    def files(self, count: int) -> None:
        self.count = count

    def sealed(self) -> None:
        """The copy has its name: a cancel that came too late for it stops nothing."""
        with self._gate:
            self.final = True
            self.stop.clear()

    def cancel(self) -> None:
        """Ask the copy to stop, while there is something left that may be stopped."""
        with self._gate:
            if self.status == "running" and self.stoppable:
                self.stop.set()

    def _make(self) -> dict[str, Any]:
        """Make the copy; return what a ``done`` job adds."""
        raise NotImplementedError

    def _failed(self, failure: CopyFailedError) -> dict[str, Any]:
        """Return what a ``failed`` job adds."""
        return {
            "reason": failure.reason,
            "detail": printable(failure.detail),
            "needed": failure.needed,
            "free": failure.free,
            "left": failure.left,
        }

    def _forget(self) -> None:
        """Drop what must not outlive the run, before the job says that it has ended."""

    def run(self) -> None:
        status = "failed"
        try:
            _keep_awake(True)
            self.outcome = self._make()
            status = "done"
        except CopyStoppedError as exc:
            self.outcome = {"left": exc.left}
            status = "stopped"
        except CopyFailedError as exc:
            self.reason = exc.reason
            self.outcome = self._failed(exc)
        except Exception as exc:  # an unforeseen failure is never read as a copy made
            _LOGGER.exception(self._LOGGED)
            self.reason = "other"
            self.outcome = self._failed(
                CopyFailedError(
                    "other", left=self._LEFT_UNKNOWN, detail=strip_prefix_from_error(exc)
                )
            )
        finally:
            self._forget()
            _keep_awake(False)
            self.status = status

    def _still_to_come(self) -> int:
        """Bytes of the later steps, to be counted while the copy is written."""
        return self.total  # it is read back afterwards

    def _seconds_left(self) -> int | None:
        spent = time.monotonic() - self.step_started
        if self.current not in {"writing", "checking"} or spent < _SPEED_AFTER_SECONDS:
            return None
        if not self.done:
            return None
        left = self.total - self.done
        if self.current == "writing":
            left += self._still_to_come()
        return int(left * spent / self.done)

    def progress(self) -> dict[str, Any]:
        """Return what every such job says of itself while and after it runs."""
        status = self.status
        silent = time.monotonic() - self.moved
        running = status == "running"
        stalled = running and self.current in _DISK_STEPS and silent >= _STALLED_AFTER_SECONDS
        return {
            "status": status,
            "step": self.current,
            "done": self.done,
            "total": self.total,
            "files": self.count,
            "seconds_left": self._seconds_left() if running else None,
            "stalled_seconds": int(silent) if stalled else 0,
            "can_stop": running and self.stoppable,
            "stopping": running and self.stop.is_set() and self.stoppable,
        }


class _Job(PanelJob):
    """One emergency copy."""

    def __init__(self, asked: _Asked) -> None:
        super().__init__()
        self.asked = asked

    @property
    def stoppable(self) -> bool:
        """Before the copy has its final name, and while files are put beside it."""
        return not self.final or self.current == ASIDE_STEP

    def _make(self) -> dict[str, Any]:
        asked = self.asked
        result = make_copy(
            asked.folder,
            asked.vault,
            asked.memory,
            asked.settings,
            system=asked.disk.system,
            locale=asked.locale,
            progress=self,
            created=asked.created,
            not_copied=asked.not_copied,
        )
        try:
            count_copy(
                asked.memory or asked.vault,
                asked.vault,
                "emergency",
                asked.created,
                missing=result.missing,
                damaged_journal=result.damaged_journal,
                folders=result.folders,
                plain=result.plain,
            )
        except Exception as exc:  # the copy is made, whatever recording it does
            _LOGGER.warning(
                "The copy could not be recorded for the reminder: %s",
                strip_prefix_from_error(exc),
            )
        return {**_done(result), "not_copied": [printable(path) for path in asked.not_copied]}

    def answer(self, locale: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": "copy",
            **self.progress(),
            "disk": str(self.asked.disk.root),
            "disk_label": self.asked.disk_label,
            "folder": self.asked.folder.name,
            "removable": self.asked.disk.removable,
            "can_check": sys.platform == "win32",
        }
        if payload["status"] != "running":
            payload.update(self.outcome)
        if payload["status"] == "failed":
            payload["message"] = _reason_sentence(self.reason, locale)
        return payload


def _done(result: CopyResult) -> dict[str, Any]:
    return {
        "archive": result.archive,
        "plain": result.plain,
        "checked": result.checked,
        "unlocked": result.unlocked,
        "installer": result.installer,
        "text": result.text,
        "size": result.size,
        "copied_files": result.files,
        "missing": [
            {"name": printable(name), "folder": folder}
            for name, folder in result.missing[:_MISSING_SHOWN]
        ],
        "missing_total": len(result.missing),
        "outside": [printable(path) for path in result.outside],
        "detail": printable(result.detail),
        "aside": result.aside,
        "aside_stopped": result.aside_stopped,
        "aside_file": PLAIN_NAME,
    }


class _Other(Protocol):
    status: str


@dataclass(slots=True)
class _Slot:
    """The one job of the panel, a copy or a restore; ``lock`` guards who takes it."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    job: _Job | None = None
    # The job of :mod:`datacron.companion.restore`, kept apart: its answers differ.
    restore: _Other | None = None
    # The job of :mod:`datacron.companion.locked`.
    locked: _Other | None = None


_SLOT: Final = _Slot()


def busy() -> str:
    """Say which job runs: ``copy``, ``locked``, ``restore``, or nothing."""
    for name, job in (("copy", _SLOT.job), ("locked", _SLOT.locked), ("restore", _SLOT.restore)):
        if job is not None and job.status == "running":
            return name
    return ""


def _reason_sentence(reason: str, locale: str) -> str:
    return t(f"companion.errors.emergency_fail_{reason}", locale=locale)


def _refusal(
    code: str, locale: str, *, message: str = "", status: HTTPStatus = HTTPStatus.CONFLICT
) -> CompanionRefusalError:
    sentence = message or t(f"companion.errors.emergency_{code}", locale=locale)
    return CompanionRefusalError(sentence, code=code, http_status=status)


def current_job(locale: str) -> dict[str, Any] | None:
    """Return the job of this panel, running or ended and not yet closed."""
    job = _SLOT.job
    return None if job is None else job.answer(locale)


@dataclass(frozen=True, slots=True)
class _Context:
    """What the profile of the panel allows now."""

    locale: str
    blocked: str
    damage: str = ""
    vault: Path | None = None
    memory: Path | None = None
    settings: Settings | None = None
    not_copied: tuple[str, ...] = ()

    @property
    def folders(self) -> list[Path]:
        return [folder for folder in (self.vault, self.memory) if folder is not None]

    def message(self) -> str:
        if not self.blocked:
            return ""
        if self.blocked == "read_only":
            return t("companion.errors.read_only_policy", locale=self.locale)
        return t(f"companion.errors.emergency_{self.blocked}", locale=self.locale)


def _context(profile_path: Path | None) -> _Context:
    snapshot = read_companion_profile(profile_path)
    locale = api.companion_locale(profile_path)
    if snapshot.present and not snapshot.valid:
        damage = t(
            "companion.errors.profile_damaged_action",
            locale=locale,
            path=snapshot.config_path,
            errors="; ".join(snapshot.errors),
        )
        return _Context(locale, "profile_damaged", damage)
    vault, settings = api._build_runtime_settings(snapshot.profile)
    if settings.read_only:
        return _Context(locale, "read_only")
    if vault is None:
        return _Context(locale, "no_vault")
    memory = settings.memory_root
    blocked = ""
    folders = (vault, memory)
    if not any(openable_path(folder).is_dir() for folder in folders if folder is not None):
        blocked = "folders_missing"
    others = tuple(str(path) for path in settings.extra_read_vaults.values())
    return _Context(locale, blocked, "", vault, memory, settings, others)


def _label(disk: DiskInReach, locale: str) -> str:
    return disk_label(disk.name, disk.letter, removable=disk.removable, locale=locale)


def _disk_row(disk: DiskInReach, locale: str) -> dict[str, Any]:
    return {
        "id": str(disk.root),
        "label": _label(disk, locale),
        "name": printable(disk.name),
        "letter": disk.letter,
        "system": disk.system,
        "free": disk.free,
        "removable": disk.removable,
        "refused": disk.refused,
    }


async def list_emergency_disks(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """List the disks at once: nothing of the vaults is read."""
    context = _context(profile_path)
    disks: list[DiskInReach] = []
    looking = False
    if not context.blocked:
        disks, looking = await asyncio.to_thread(
            disks_in_reach, context.folders, seconds=_DISKS_SECONDS
        )
    takeable = [disk for disk in disks if disk.removable and not disk.refused]
    return {
        "blocked": context.blocked,
        "message": context.message(),
        "detail": printable(context.damage),
        "folders": [
            {"path": str(folder), "missing": not openable_path(folder).is_dir()}
            for folder in context.folders
        ],
        "not_copied": list(context.not_copied),
        "disks": [_disk_row(disk, context.locale) for disk in disks],
        "chosen": str(takeable[0].root) if len(takeable) == 1 else None,
        "looking": looking,
        "job": current_job(context.locale),
    }


def _measure(context: _Context, vault: Path) -> dict[str, Any]:
    try:
        count, size = measure(vault, context.memory)
        measured = True
    except OSError:
        count = size = 0
        measured = False
    free, needed = temporary_room(size)
    installer = installer_here()
    extra = installer.stat().st_size if installer is not None else 0
    disks, _looking = disks_in_reach(context.folders, seconds=ASKED_LOOK_SECONDS)
    base = context.memory or vault
    try:
        found = api._found_backup(base)
    except (OSError, ValueError):
        found = None
    profile = None
    if found is not None:
        # A copy that failed a check made by this panel is never one to take.
        sound = [record for record in found[1].archives if backups._sound(record)]
        profile = replace(found[1], archives=sound)
    now = datetime.now().astimezone()
    rows: list[dict[str, Any]] = []
    for disk in disks:
        may = ""
        if measured and size + extra > disk.free:
            may = "space"
        elif measured and size > _FAT_LIMIT and disk.system.upper() in FAT_SYSTEMS:
            may = "fat32"
        usual = usual_backup_on(disk.root, profile)
        rows.append(
            {
                "id": str(disk.root),
                "may_not_fit": may,
                "usual": None if usual is None else as_row(usual, now),
            }
        )
    return {
        "measured": measured,
        "files": count,
        "bytes": size,
        "minutes": list(length) if measured and (length := minutes(size)) else None,
        "temp": {
            "folder": tempfile.gettempdir(),
            "free": free,
            "needed": needed,
            "short": measured and free < needed,
        },
        "installer": installer is not None,
        "disks": rows,
    }


async def measure_emergency_copy(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Count and size what will be copied. A courtesy: the copy never waits for it."""
    context = _context(profile_path)
    if context.blocked:
        raise _refusal(context.blocked, context.locale, message=context.message())
    vault = context.vault
    if vault is None:
        raise _refusal("no_vault", context.locale)
    return await asyncio.to_thread(_measure, context, vault)


def _start(context: _Context, vault: Path, settings: Settings, chosen: str) -> dict[str, Any]:
    locale = context.locale
    # Only the chosen disk: a silent one elsewhere must not delay the start.
    disks, _looking = disks_in_reach(context.folders, seconds=ASKED_LOOK_SECONDS, only=chosen)
    disk = next((item for item in disks if not item.refused), None)
    with _SLOT.lock:
        running = busy()
        if running == "copy":
            raise _refusal("job_running", locale)
        if running == "restore":
            raise _refusal("restore_running", locale)
        if running == "locked":
            sentence = t("companion.errors.locked_running", locale=locale)
            raise _refusal("locked_running", locale, message=sentence)
        if disk is None:
            raise _refusal("disk_left", locale)
        created = datetime.now().astimezone()
        try:
            folder = new_folder(disk.root, created)
        except OSError as exc:
            reason = failure_reason(exc, disk.root)
            _LOGGER.warning("No folder could be made: %s", strip_prefix_from_error(exc))
            raise _refusal(reason, locale, message=_reason_sentence(reason, locale)) from exc
        job = _Job(
            _Asked(
                vault=vault,
                memory=context.memory,
                settings=settings,
                disk=disk,
                disk_label=_label(disk, locale),
                folder=folder,
                locale=locale,
                created=created,
                not_copied=context.not_copied,
            )
        )
        job.start()
        _SLOT.job = job
    return job.answer(locale)


async def start_emergency_copy(
    payload: Mapping[str, Any], *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Make the folder on the disk, then copy in a thread. The disk is judged again here."""
    context = _context(profile_path)
    if context.blocked == "read_only":
        raise ReadOnlyModeError(context.message())
    if context.blocked:
        raise _refusal(context.blocked, context.locale, message=context.message())
    chosen = payload.get("disk")
    vault, settings = context.vault, context.settings
    if vault is None or settings is None:
        raise _refusal("no_vault", context.locale)
    disk = chosen if isinstance(chosen, str) else ""
    return await asyncio.to_thread(_start, context, vault, settings, disk)


async def get_emergency_progress(
    _query: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Say where the job is."""
    return current_job(api.companion_locale(profile_path)) or dict(_NONE)


async def cancel_emergency_copy(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Ask a running copy to stop. No question is asked and nothing else is checked."""
    job = _SLOT.job
    if job is not None:
        job.cancel()
    return await get_emergency_progress(profile_path=profile_path)


async def close_emergency_copy(
    _payload: Mapping[str, Any] | None = None, *, profile_path: Path | None = None
) -> dict[str, Any]:
    """Forget an ended job; a running one stays."""
    with _SLOT.lock:
        if _SLOT.job is not None and _SLOT.job.status != "running":
            _SLOT.job = None
    return await get_emergency_progress(profile_path=profile_path)
