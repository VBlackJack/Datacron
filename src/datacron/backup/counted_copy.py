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
"""The last complete emergency or locked copy of a vault, which the reminder counts.

One small file per vault beside the backup settings. The reminder relies on this record:
nothing looks for the copy itself.
"""

from __future__ import annotations

import json
import os
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Final, Literal, get_args

from datacron.backup import make_private
from datacron.backup.settings import (
    backup_config_path,
    key_digest,
    profile_key,
    read_profiles,
)
from datacron.core.durability import atomic_durable_write
from datacron.core.logger import get_logger
from datacron.core.paths import strip_extended_length_prefix

__all__ = [
    "CopyKind",
    "CountedCopy",
    "count_copy",
    "folders_with_files",
    "lexical",
    "read_counted_copy",
]

CopyKind = Literal["emergency", "locked"]

_LOGGER = get_logger(__name__)

_FILENAME: Final[str] = "counted-copy-{digest}.json"


@dataclass(frozen=True, slots=True)
class CountedCopy:
    """A copy that counts for the reminder: its kind, and when it was made."""

    kind: CopyKind
    # ISO 8601, with its timezone.
    created: str


def lexical(path: str | Path) -> str:
    """Return ``path`` in a form that two spellings of it share, without reading a disk."""
    return os.path.normcase(os.path.abspath(os.path.expanduser(path)))


def _folder_form(folder: str | Path) -> str:
    return os.path.normcase(strip_extended_length_prefix(Path(folder)))


def folders_with_files(
    files: Iterable[tuple[str, str]], roots: Mapping[str, Path]
) -> frozenset[str]:
    """Return every folder, up to the root of its role, that holds one of ``files``.

    ``files`` are ``(role, relative posix path)``, as an archive names them.
    """
    parents = {(role, PurePosixPath(relative).parent) for role, relative in files}
    plain = {role: strip_extended_length_prefix(root) for role, root in roots.items()}
    return frozenset(
        _folder_form(plain[role].joinpath(*folder.parts))
        for role, parent in parents
        for folder in (parent, *parent.parents)
    )


def _record_path(key: str) -> Path:
    return backup_config_path().with_name(_FILENAME.format(digest=key_digest(key)))


def count_copy(
    memory_base: Path,
    documents: Path,
    kind: CopyKind,
    created: datetime,
    *,
    missing: Collection[object],
    damaged_journal: bool,
    folders: Collection[str],
    plain: bool = False,
) -> None:
    """Record a finished copy that holds everything; any other one leaves the record.

    ``folders`` are those the copy holds files of. One that the regular backup knows to
    hold files and that is not among them makes the copy not count, unless the last run
    already found it emptied: the regular backup itself completes with such a folder.
    """
    if plain or missing or damaged_journal:
        return
    key = profile_key(memory_base)
    profile = read_profiles()[0].get(key)
    if profile is not None:
        emptied = {_folder_form(record.folder) for record in profile.emptied}
        wanted = {_folder_form(held) for held in profile.held_folders} - emptied
        lacking = [folder for folder in wanted if folder not in folders]
        if lacking:
            _LOGGER.info(
                "The copy does not count for the reminder: it holds no file of %d folder(s) "
                "that the regular backup holds files of",
                len(lacking),
            )
            return
    row = {
        "key": key,
        "documents": str(documents.expanduser().resolve()),
        "kind": kind,
        "created": created.isoformat(timespec="seconds"),
    }
    path = _record_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    atomic_durable_write(path, json.dumps(row, indent=1).encode("utf-8"))
    if new:
        make_private(path)


def read_counted_copy(key: str, documents: str) -> CountedCopy | None:
    """Return the recorded copy of the vault ``key`` taken with ``documents``; never raises.

    No path is resolved and no vault is touched.
    """
    try:
        row = json.loads(_record_path(key).read_text(encoding="utf-8"))
        if row["key"] != key or lexical(row["documents"]) != lexical(documents):
            return None
        kind, created = row["kind"], row["created"]
        # Without a timezone the date cannot be compared with the clock.
        if kind not in get_args(CopyKind) or datetime.fromisoformat(created).tzinfo is None:
            return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return CountedCopy(kind, created)
