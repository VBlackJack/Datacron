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
import re
import shutil
import stat
import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from datacron.core.durability import atomic_durable_write
from datacron.core.paths import FILE_ATTRIBUTE_REPARSE_POINT, is_link_stat
from datacron.i18n import DEFAULT_LOCALE, t

__all__ = [
    "BACKUP_SUFFIX",
    "DATED_BACKUPS_KEPT",
    "ForeignFileRefusal",
    "foreign_file_check",
    "foreign_file_refusal",
    "keep_backup",
    "replace_foreign_file",
]

BACKUP_SUFFIX: Final[str] = ".datacron-backup"
# How many dated copies stay beside the first one, which is never replaced or pruned.
DATED_BACKUPS_KEPT: Final[int] = 5
_PRIVATE_FILE_MODE: Final[int] = 0o600
_BACKUP_TIMESTAMP: Final[str] = "%Y%m%dT%H%M%S%fZ"
_BACKUP_TIMESTAMP_PATTERN: Final[str] = r"\.\d{8}T\d{12}Z(-\d+)?"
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


def foreign_file_check(path: Path, *, locale: str = DEFAULT_LOCALE) -> ForeignFileRefusal | None:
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
        return ForeignFileRefusal(
            "uninspectable",
            t("installers.foreign_files.cannot_inspect", locale=locale, path=path, detail=exc),
        )
    if target is not None:
        return ForeignFileRefusal(
            "linked",
            t("installers.foreign_files.linked", locale=locale, path=path, target=target),
        )
    backup_path = path.with_name(f"{path.name}{BACKUP_SUFFIX}")
    try:
        backup_target = _link_target(backup_path)
    except OSError as exc:
        return ForeignFileRefusal(
            "uninspectable",
            t(
                "installers.foreign_files.cannot_inspect",
                locale=locale,
                path=backup_path,
                detail=exc,
            ),
        )
    if backup_target is not None:
        return ForeignFileRefusal(
            "linked",
            t(
                "installers.foreign_files.backup_linked",
                locale=locale,
                path=backup_path,
                target=backup_target,
            ),
        )
    return None


def foreign_file_refusal(path: Path, *, locale: str = DEFAULT_LOCALE) -> str | None:
    """Return the message :func:`replace_foreign_file` would raise for ``path``, or ``None``."""
    refusal = foreign_file_check(path, locale=locale)
    return None if refusal is None else refusal.message


def _dated_backups(first: Path) -> list[Path]:
    """Return the dated backups beside ``first``, oldest first."""
    pattern = re.compile(re.escape(first.name) + _BACKUP_TIMESTAMP_PATTERN)
    return sorted(
        (entry for entry in first.parent.iterdir() if pattern.fullmatch(entry.name)),
        key=lambda entry: entry.name,
    )


def keep_backup(path: Path, first: Path | None = None) -> Path:
    """Copy ``path`` aside before it is replaced or removed, and return the copy.

    The first backup holds the file as the user wrote it, so it is never
    overwritten: a second real change used to replace it with Datacron's own
    rewrite. Later versions get a dated name, and only the newest ones are kept.
    """
    first = first or path.with_name(f"{path.name}{BACKUP_SUFFIX}")
    target = first
    if os.path.lexists(first):
        content = path.read_bytes()
        dated = _dated_backups(first)
        newest = dated[-1] if dated else first
        if first.read_bytes() == content:
            return first
        if newest.read_bytes() == content:
            return newest
        stamp = datetime.now(UTC).strftime(_BACKUP_TIMESTAMP)
        target = first.with_name(f"{first.name}.{stamp}")
        attempt = 0
        while os.path.lexists(target):
            attempt += 1
            target = first.with_name(f"{first.name}.{stamp}-{attempt}")
    # ``copy2`` sets the mode after the content, so a private file would be readable
    # in between. Windows takes the rights of the folder instead.
    platform = sys.platform
    if platform != "win32":
        os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _PRIVATE_FILE_MODE))
    try:
        shutil.copy2(path, target)
    except OSError:
        # A cut copy under the name of the original would be kept for good.
        with suppress(OSError):
            target.unlink(missing_ok=True)
        raise
    # The copy inherits a read-only attribute, which would block pruning it later.
    os.chmod(target, stat.S_IMODE(os.stat(target).st_mode) | stat.S_IWRITE)
    for outdated in _dated_backups(first)[:-DATED_BACKUPS_KEPT]:
        with suppress(OSError):
            outdated.unlink()
    return target


def replace_foreign_file(
    path: Path,
    payload: bytes,
    *,
    error: Callable[[str], Exception],
    expected_bytes: bytes | None = None,
    expect_absent: bool = False,
    locale: str = DEFAULT_LOCALE,
    on_backup: Callable[[Path], None] | None = None,
) -> bool:
    """Write ``payload`` to ``path`` unless it already holds exactly those bytes.

    A link is refused rather than replaced: ``os.replace`` onto it writes a
    regular file over the link. The previous content is copied next to the file
    before a real change, and only then; the first copy is never overwritten. When
    ``expected_bytes`` or ``expect_absent`` is given, the current file state is verified immediately
    before replacing so concurrent edits made after the caller's read are not
    clobbered. Returns whether the file was written.

    Args:
        path: The foreign file to replace.
        payload: The complete new content.
        error: Builds the exception the caller's module raises.
        expected_bytes: Exact bytes the caller read before preparing ``payload``.
        expect_absent: Require ``path`` not to exist before writing.
        locale: Catalog locale of the refusal messages.
        on_backup: Told the path of the copy that holds the previous content.

    Raises:
        Exception: Whatever ``error`` builds, when ``path`` is a link, cannot
            be inspected, or changed concurrently since it was read.
    """
    refusal = foreign_file_refusal(path, locale=locale)
    if refusal is not None:
        raise error(refusal)
    backup_path = path.with_name(f"{path.name}{BACKUP_SUFFIX}")
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    if expect_absent and exists:
        raise error(t("installers.foreign_files.appeared", locale=locale, path=path))
    previous: Path | None = None
    if expected_bytes is not None:
        if not exists:
            raise error(t("installers.foreign_files.disappeared", locale=locale, path=path))
        current_bytes = path.read_bytes()
        if current_bytes != expected_bytes:
            raise error(t("installers.foreign_files.changed", locale=locale, path=path))
        if current_bytes == payload:
            return False
        previous = keep_backup(path, backup_path)
    elif exists:
        if path.read_bytes() == payload:
            return False
        previous = keep_backup(path, backup_path)
    if previous is not None and on_backup is not None:
        on_backup(previous)
    atomic_durable_write(path, payload)
    return True
