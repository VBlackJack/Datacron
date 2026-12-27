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
"""Private working folders stay out of a `git add -A`."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Final

_ROOT: Final[Path] = Path(__file__).resolve().parents[2]


def test_any_file_dropped_in_the_archive_folder_is_ignored() -> None:
    git = shutil.which("git")
    assert git is not None

    result = subprocess.run(
        [git, "check-ignore", "-q", "--no-index", "docs/archive/some-new-note.md"],
        cwd=_ROOT,
        check=False,
        timeout=60,
    )

    assert result.returncode == 0
