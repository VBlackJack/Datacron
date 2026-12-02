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
"""Pure stdlib symlink, junction, and reparse-point inspection primitives."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Final

__all__ = [
    "FILE_ATTRIBUTE_REPARSE_POINT",
    "IO_REPARSE_TAG_MOUNT_POINT",
    "IO_REPARSE_TAG_SYMLINK",
    "LINK_REPARSE_TAGS",
    "assert_unlinked_host_path",
    "inspect_unlinked_host_path",
    "is_link_stat",
    "is_within",
]

FILE_ATTRIBUTE_REPARSE_POINT: Final[int] = 0x0400
# The documented Win32 tag values. The stat module defines them on every platform,
# but its type stubs only on Windows, and the check below runs everywhere.
IO_REPARSE_TAG_SYMLINK: Final[int] = 0xA000000C
IO_REPARSE_TAG_MOUNT_POINT: Final[int] = 0xA0000003
LINK_REPARSE_TAGS: Final[frozenset[int]] = frozenset(
    {IO_REPARSE_TAG_SYMLINK, IO_REPARSE_TAG_MOUNT_POINT}
)

_DARWIN_SYSTEM_SYMLINKS: Final[dict[Path, frozenset[str]]] = {
    Path("/") / "var": frozenset({"private/var", "/private/var"}),
    Path("/") / "tmp": frozenset({"private/tmp", "/private/tmp"}),
    Path("/") / "etc": frozenset({"private/etc", "/private/etc"}),
}


def is_link_stat(component_stat: os.stat_result) -> bool:
    """Return whether one ``lstat`` result is a symlink, a junction, or a mount point.

    Only those redirect a path elsewhere. OneDrive Files-On-Demand cloud
    placeholders carry ``FILE_ATTRIBUTE_REPARSE_POINT`` with a non-link tag and
    are allowed. When ``st_reparse_tag`` is absent on a mocked stat object, fall
    back to refusing ``FILE_ATTRIBUTE_REPARSE_POINT`` fail-closed.
    """
    if stat.S_ISLNK(component_stat.st_mode):
        return True
    attributes = getattr(component_stat, "st_file_attributes", 0)
    if not attributes & FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    reparse_tag = getattr(component_stat, "st_reparse_tag", None)
    if reparse_tag is None:
        return True
    return reparse_tag in LINK_REPARSE_TAGS


def _is_exempt_system_symlink(component: Path, component_stat: os.stat_result) -> bool:
    if sys.platform == "darwin":
        allowed_targets = _DARWIN_SYSTEM_SYMLINKS.get(component)
        if allowed_targets is not None and stat.S_ISLNK(component_stat.st_mode):
            try:
                return os.readlink(component) in allowed_targets
            except OSError:
                return False
    return False


def inspect_unlinked_host_path(
    target: Path,
    *,
    allow_missing: bool = False,
) -> tuple[Path, os.stat_result | None]:
    """Walk every path component from filesystem anchor and refuse links."""
    raw_abs = Path(os.path.abspath(os.fspath(target.expanduser())))
    chain = (*reversed(raw_abs.parents), raw_abs)
    leaf_stat: os.stat_result | None = None
    for index, component in enumerate(chain):
        try:
            component_stat = os.lstat(component)
        except FileNotFoundError:
            if allow_missing:
                return raw_abs, None
            raise
        if is_link_stat(component_stat) and not _is_exempt_system_symlink(
            component, component_stat
        ):
            raise ValueError(f"Refusing linked path component: {component}")
        if index == len(chain) - 1:
            leaf_stat = component_stat
    return raw_abs, leaf_stat


def assert_unlinked_host_path(target: Path, *, allow_missing: bool = False) -> Path:
    """Validate that no existing component of ``target`` is a symlink or junction."""
    raw_abs, _ = inspect_unlinked_host_path(target, allow_missing=allow_missing)
    return raw_abs


def is_within(path: Path, root: Path) -> bool:
    """Return ``True`` if ``path`` is the same as or a descendant of ``root``.

    Both arguments are resolved (symlinks followed). No I/O check is performed
    on existence - this is a pure path-relationship test.
    """
    try:
        Path(path).expanduser().resolve().relative_to(Path(root).expanduser().resolve())
    except ValueError:
        return False
    return True
