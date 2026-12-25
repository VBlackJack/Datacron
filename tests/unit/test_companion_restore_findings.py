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
"""What a restore says to a person who is not at ease with a computer stays true."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from datacron.companion import restore as panel_restore

from .emergency_disks import copy_to
from .test_backup_commands import _private_backup_settings
from .test_companion_restore import (
    _restore,
    copy,
    disks,
    panel,
    stick,
    target,
    vaults,
)

__all__ = ["_private_backup_settings", "copy", "disks", "panel", "stick", "target", "vaults"]


def test_the_progress_counts_files_and_says_writing_only_while_it_writes(
    panel: Path, stick: Path, target: Path, vaults: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    (vaults.vault / "film.md").write_bytes(b"0123456789abcdef" * (256 * 1024))
    assert copy_to(panel, stick)["status"] == "done"
    archive = next(stick.glob("Datacron */Datacron-copy.zip"))
    seen: list[tuple[str, int, int, int]] = []
    real = panel_restore._Job.check

    def check(job: Any) -> None:
        real(job)
        present = sum(1 for path in target.rglob("*") if path.is_file())
        seen.append((job.current, job.done, job.total, present))

    monkeypatch.setattr(panel_restore._Job, "check", check)

    done = _restore(panel, archive, target)

    assert done["status"] == "done", done
    count = done["result"]["files"]
    assert done["done"] == done["total"] == 2 * count
    checking = [item for item in seen if item[0] == "checking"]
    writing = [item for item in seen if item[0] == "writing"]
    assert checking
    assert writing
    # Nothing is on the disk while the copy is checked, and the bar stays in its half.
    assert all(present == 0 and number <= count for _, number, _, present in checking)
    # While writing, the bar never runs ahead of the files that are there.
    assert all(number - count <= present + 1 for _, number, _, present in writing)
