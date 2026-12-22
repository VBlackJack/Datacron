#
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
import time
from pathlib import Path
from typing import Final

__all__ = ["STALE_AFTER_SECONDS", "remove_leftovers"]

STALE_AFTER_SECONDS: Final[int] = 24 * 60 * 60
_REPARSE_POINT: Final[int] = 0x400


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
            attributes = getattr(status, "st_file_attributes", 0)
            if status.st_mtime > limit or attributes & _REPARSE_POINT:
                continue
            if stat.S_ISDIR(status.st_mode):
                shutil.rmtree(entry.path, ignore_errors=True)
            elif stat.S_ISREG(status.st_mode):
                os.unlink(entry.path)
        except OSError:
            continue
