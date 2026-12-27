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
"""Scenarios of ``test_audit_20261226_core_long_paths``, run in a process of their own.

The process clears the long path bit of its own environment block, which is what a
Windows left at its default gives every program. The registry is never touched.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

from datacron.core.durability import atomic_durable_create, atomic_durable_write

from .backup_default_windows_child import _turn_long_paths_off
from .backup_vaults import Vaults, make_vaults

_PREFIX = "?\\"
_LONG_NOTE_UNITS = 230
_OVER_LIMIT_UNITS = 260
# The undo file of a note is 83 characters under the vault root and its temporary
# sibling 121: the first roots are over the limit for the second one only. Past 173
# the lock file of a note, 86 characters under the root, is over the limit itself.
_DEEP_ROOTS = (150, 173)
_TOO_DEEP_ROOT = 177


class _Log(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def _note_of_length(vaults: Vaults, units: int) -> str:
    """Return a note path whose full form has ``units`` characters."""
    name = "n" * (units - len(str(vaults.base / "_memory")) - len("\\.md"))
    rel_path = f"_memory/{name}.md"
    assert len(str(vaults.base / rel_path)) == units
    return rel_path


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _failure(operation: Callable[[], object]) -> OSError:
    try:
        operation()
    except OSError as exc:
        return exc
    raise AssertionError("the write was accepted")


def _assert_plain(exc: BaseException, log: _Log) -> None:
    said = [str(exc), repr(exc), str(getattr(exc, "filename", "")), *log.lines]
    said.append(str(getattr(exc, "filename2", "")))
    assert not [line for line in said if _PREFIX in line or "?\\\\" in line], said


def _long_note(tmp_path: Path, log: _Log) -> None:
    vaults = make_vaults(tmp_path / "v")
    rel_path = _note_of_length(vaults, _LONG_NOTE_UNITS)
    target = vaults.base / rel_path
    vaults.write(rel_path, "# First\n")
    vaults.write(rel_path, "# Second\n")
    assert target.read_text(encoding="utf-8") == "# Second\n"

    sibling = target.with_name("m" + target.name[1:])
    atomic_durable_create(sibling, b"created\n")
    atomic_durable_write(sibling, b"replaced\n")
    assert sibling.read_bytes() == b"replaced\n"
    assert not list((vaults.base / "_memory").glob("*.tmp"))


def _over_limit(tmp_path: Path, log: _Log) -> None:
    vaults = make_vaults(tmp_path / "v")
    rel_path = _note_of_length(vaults, _OVER_LIMIT_UNITS)
    target = vaults.base / rel_path
    for publish in (atomic_durable_write, atomic_durable_create):
        _assert_plain(_failure(partial(publish, target, b"content\n")), log)
    _assert_plain(_failure(lambda: vaults.write(rel_path, "# Refused\n")), log)
    assert not _files(vaults.base / "_memory")
    assert not list(vaults.base.rglob("*.tmp"))


def _vault_of_length(tmp_path: Path, units: int) -> Vaults:
    """Return a vault whose root has ``units`` characters."""
    folder = tmp_path / ("r" * (units - len(str(tmp_path)) - len("\\\\docs")))
    vaults = make_vaults(folder)
    assert len(str(vaults.vault)) == units
    return vaults


def _deep_vault(tmp_path: Path, log: _Log) -> None:
    for units in _DEEP_ROOTS:
        base = tmp_path / str(units)
        base.mkdir()
        vaults = _vault_of_length(base, units)
        first = vaults.write("_memory/short.md", "# First\n")
        vaults.write("_memory/short.md", "# Second\n")
        assert (vaults.base / "_memory/short.md").read_text(encoding="utf-8") == "# Second\n"
        undo = asyncio.run(vaults.writer().read_history_bytes(first))
        assert undo == b"# First\n"
    _leftover_temporaries(vaults)


def _wide(path: Path) -> Path:
    """Reach a path of any length, without the code under test."""
    return Path("\\\\?\\" + str(path))


def _leftover_temporaries(vaults: Vaults) -> None:
    """What a killed process leaves must not block the writes that follow."""
    oplog = vaults.base / ".datacron" / "oplog"
    unique = "0" * 32
    leftovers = [
        oplog / "pending" / f".{unique}.json.{unique}.tmp",
        oplog / "batches" / "pending" / f".{'0' * 64}.json.{unique}.tmp",
        oplog / "batches" / "committed" / f".{'0' * 64}.json.{unique}.tmp",
    ]
    for leftover in leftovers:
        assert len(str(leftover)) >= _OVER_LIMIT_UNITS, leftover
        _wide(leftover.parent).mkdir(parents=True, exist_ok=True)
        _wide(leftover).write_bytes(b"{")
    vaults.write("_memory/short.md", "# Third\n")
    asyncio.run(vaults.writer().recover_operations())
    vaults.write("_memory/short.md", "# Fourth\n")
    assert (vaults.base / "_memory/short.md").read_text(encoding="utf-8") == "# Fourth\n"
    # Recovery removes what a killed process left: nothing may pile up beside the receipts.
    # The first one is a temporary of the operation log, which recovery leaves alone.
    assert not [leftover for leftover in leftovers[1:] if _wide(leftover).exists()]


def _too_deep_vault(tmp_path: Path, log: _Log) -> None:
    vaults = _vault_of_length(tmp_path, _TOO_DEEP_ROOT)
    note = vaults.base / "_memory/short.md"
    note.write_bytes(b"# First\n")
    _assert_plain(_failure(lambda: vaults.write("_memory/short.md", "# Second\n")), log)
    assert note.read_bytes() == b"# First\n"
    assert not list((vaults.base / ".datacron").rglob("*.tmp"))


_SCENARIOS: dict[str, Callable[[Path, _Log], None]] = {
    "long_note": _long_note,
    "over_limit": _over_limit,
    "deep_vault": _deep_vault,
    "too_deep_vault": _too_deep_vault,
}


def _main() -> None:
    _turn_long_paths_off()
    log = _Log()
    logging.getLogger().addHandler(log)
    logging.getLogger("datacron").addHandler(log)
    _SCENARIOS[sys.argv[1]](Path(sys.argv[2]), log)
    print("scenario passed")


if __name__ == "__main__":
    _main()
