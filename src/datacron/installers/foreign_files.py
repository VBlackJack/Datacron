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
"""Replace a file that belongs to the user's editor, not to Datacron.

Client configs and agent instruction files were each rewritten by their own
copy of the same few lines, and the copies had drifted: only the instruction
writer refused a symlink, and none of them noticed that nothing had changed. A
second identical setup run therefore refreshed the ``.datacron-backup`` copy
with the already-rewritten file, so the comments the first run dropped were lost
for good, and a config kept in a dotfiles repository behind a link was replaced
by a regular file that the repository no longer tracked.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from datacron.core.durability import atomic_durable_write
from datacron.core.paths import FILE_ATTRIBUTE_REPARSE_POINT, is_link_stat

__all__ = [
    "BACKUP_SUFFIX",
    "ForeignFileRefusal",
    "foreign_file_check",
    "foreign_file_refusal",
    "replace_foreign_file",
]

BACKUP_SUFFIX: Final[str] = ".datacron-backup"
_FILE_ATTRIBUTE_REPARSE_POINT: Final[int] = FILE_ATTRIBUTE_REPARSE_POINT


def _link_target(path: Path) -> str | None:
    """Describe what ``path`` links to, or return ``None`` when it is not a link."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(status.st_mode):
        return os.readlink(path)
    if is_link_stat(status):
        return "a reparse point"
    return None


@dataclass(frozen=True)
class ForeignFileRefusal:
    """Why a foreign file would be refused: ``linked`` or ``uninspectable``."""

    kind: Literal["linked", "uninspectable"]
    message: str


def foreign_file_check(path: Path) -> ForeignFileRefusal | None:
    """Return the refusal :func:`replace_foreign_file` would raise for ``path``, or ``None``.

    The refusals are a ``path`` that is itself a link, a ``path`` that cannot be
    inspected, and a ``<name>.datacron-backup`` beside it that is a link or cannot
    be inspected. Links in parent folders are accepted, as the write accepts them.
    Permissions and read-only files are not checked: they cannot be told reliably
    before writing, so a permission error can still surface at write time.
    """
    try:
        target = _link_target(path)
    except OSError as exc:
        return ForeignFileRefusal("uninspectable", f"cannot inspect {path}: {exc}")
    if target is not None:
        return ForeignFileRefusal(
            "linked",
            f"{path} is a link to {target}; Datacron will not replace a link with a "
            "regular file. Edit the target directly, or remove the link first.",
        )
    backup_path = path.with_name(f"{path.name}{BACKUP_SUFFIX}")
    try:
        backup_target = _link_target(backup_path)
    except OSError as exc:
        return ForeignFileRefusal("uninspectable", f"cannot inspect {backup_path}: {exc}")
    if backup_target is not None:
        return ForeignFileRefusal(
            "linked",
            f"{backup_path} is a link to {backup_target}; Datacron will not write a "
            "backup through a link. Remove the link first.",
        )
    return None


def foreign_file_refusal(path: Path) -> str | None:
    """Return the message :func:`replace_foreign_file` would raise for ``path``, or ``None``."""
    refusal = foreign_file_check(path)
    return None if refusal is None else refusal.message


def replace_foreign_file(
    path: Path,
    payload: bytes,
    *,
    error: Callable[[str], Exception],
    expected_bytes: bytes | None = None,
    expect_absent: bool = False,
) -> bool:
    """Write ``payload`` to ``path`` unless it already holds exactly those bytes.

    A link is refused rather than replaced: ``os.replace`` onto it writes a
    regular file over the link. The previous content is copied next to the file
    before a real change, and only then. When ``expected_bytes`` or
    ``expect_absent`` is given, the current file state is verified immediately
    before replacing so concurrent edits made after the caller's read are not
    clobbered. Returns whether the file was written.

    Args:
        path: The foreign file to replace.
        payload: The complete new content.
        error: Builds the exception the caller's module raises.
        expected_bytes: Exact bytes the caller read before preparing ``payload``.
        expect_absent: Require ``path`` not to exist before writing.

    Raises:
        Exception: Whatever ``error`` builds, when ``path`` is a link, cannot
            be inspected, or changed concurrently since it was read.
    """
    refusal = foreign_file_refusal(path)
    if refusal is not None:
        raise error(refusal)
    backup_path = path.with_name(f"{path.name}{BACKUP_SUFFIX}")
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    if expect_absent and exists:
        raise error(
            f"{path} appeared while Datacron was preparing the update; "
            "refusing to overwrite concurrent edits."
        )
    if expected_bytes is not None:
        if not exists:
            raise error(
                f"{path} disappeared while Datacron was preparing the update; "
                "refusing to overwrite concurrent edits."
            )
        current_bytes = path.read_bytes()
        if current_bytes != expected_bytes:
            raise error(
                f"{path} changed while Datacron was preparing the update; "
                "refusing to overwrite concurrent edits."
            )
        if current_bytes == payload:
            return False
        shutil.copy2(path, backup_path)
    elif exists:
        if path.read_bytes() == payload:
            return False
        shutil.copy2(path, backup_path)
    atomic_durable_write(path, payload)
    return True
