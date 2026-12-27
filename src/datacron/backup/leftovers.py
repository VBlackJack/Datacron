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
"""Remove what a killed run left behind.

Only names this program creates are touched, and only once they are old enough
that no running command can still own them.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final
from uuid import uuid4

from datacron.core.logger import get_logger
from datacron.core.paths import is_link_stat

__all__ = [
    "STALE_AFTER_SECONDS",
    "new_temporary_folder",
    "remove_leftovers",
    "remove_temporary_folder",
    "remove_temporary_folders",
    "temporary_folder",
]

STALE_AFTER_SECONDS: Final[int] = 24 * 60 * 60
# How long a working folder is waited for while another program holds a file of it.
_REMOVAL_WAIT_SECONDS: Final[float] = 3.0
_REMOVAL_PAUSE_SECONDS: Final[float] = 0.1
_TEMPORARY_PREFIX: Final[str] = "datacron-backup-"
_TEMPORARY_NAME: Final[re.Pattern[str]] = re.compile(rf"{_TEMPORARY_PREFIX}[0-9a-f]{{32}}")
# Every name this program writes inside one of its temporary folders.
_TEMPORARY_CONTENT: Final[re.Pattern[str]] = re.compile(
    r"spool|archive\.zip|task\.xml|VAULT\.yaml|ulids\.json|\.datacron|oplog|operations\.jsonl|locks"
    r"|[0-9a-f]{64}\.lock"
    r"|datacron-[0-9a-f]{8}-\d{8}T\d{6}Z-[0-9a-f]{8}-(?:full|light)\.zip"
)
_LOGGER = get_logger(__name__)


def new_temporary_folder() -> Path:
    """Create a private folder in the system temporary folder, named as only we do."""
    folder = Path(tempfile.gettempdir()).resolve() / f"{_TEMPORARY_PREFIX}{uuid4().hex}"
    folder.mkdir(mode=0o700)
    return folder


@contextmanager
def temporary_folder() -> Iterator[Path]:
    folder = new_temporary_folder()
    try:
        yield folder
    finally:
        remove_temporary_folder(folder)


def remove_temporary_folder(folder: Path) -> None:
    """Remove a working folder, which may hold the notes in clear; never raise.

    A scanner or an indexer may hold a file for a moment, and Windows then refuses to
    delete it. What still stays after the wait is named in the log.
    """
    # Only Windows refuses to delete an open file, so only there is it worth waiting.
    deadline = time.monotonic() + (_REMOVAL_WAIT_SECONDS if os.name == "nt" else 0)
    while True:
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.lexists(folder):
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(_REMOVAL_PAUSE_SECONDS)
    _LOGGER.warning("A temporary folder could not be removed and stays: %s", folder)


def _holds_only_ours(folder: str) -> bool:
    with os.scandir(folder) as entries:
        for entry in entries:
            status = entry.stat(follow_symlinks=False)
            if not _TEMPORARY_CONTENT.fullmatch(entry.name) or is_link_stat(status):
                return False
            if stat.S_ISDIR(status.st_mode) and not _holds_only_ours(entry.path):
                return False
    return True


def remove_temporary_folders(root: Path, *, now: float | None = None) -> None:
    """Delete the stale temporary folders of ``root`` that are certainly ours.

    A real folder, named with one of our identifiers and holding only names we
    create; anything else is left alone.
    """
    limit = (time.time() if now is None else now) - STALE_AFTER_SECONDS
    try:
        with os.scandir(root) as entries:
            found = [entry for entry in entries if _TEMPORARY_NAME.fullmatch(entry.name)]
    except OSError:
        return
    for entry in found:
        try:
            status = entry.stat(follow_symlinks=False)
            if status.st_mtime > limit or is_link_stat(status) or not stat.S_ISDIR(status.st_mode):
                continue
            if _holds_only_ours(entry.path):
                shutil.rmtree(entry.path, ignore_errors=True)
        except OSError:
            continue


def remove_leftovers(folder: Path, name: re.Pattern[str], *, now: float | None = None) -> None:
    """Delete the stale files and folders of ``folder`` whose whole name matches ``name``.

    Links are never followed or removed, and a failure leaves the entry in place:
    cleaning up must not stop a backup.
    """
    limit = (time.time() if now is None else now) - STALE_AFTER_SECONDS
    try:
        with os.scandir(folder) as entries:
            found = [entry for entry in entries if name.fullmatch(entry.name)]
    except OSError:
        return
    for entry in found:
        try:
            status = entry.stat(follow_symlinks=False)
            if status.st_mtime > limit or is_link_stat(status):
                continue
            if stat.S_ISDIR(status.st_mode):
                shutil.rmtree(entry.path, ignore_errors=True)
            elif stat.S_ISREG(status.st_mode):
                os.unlink(entry.path)
        except OSError:
            continue
