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
"""A path the system will not describe counts as a folder, whatever pathlib answers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from datacron.indexing import ripgrep


def test_a_refused_path_is_taken_for_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = tmp_path / "locked.md"
    refused.mkdir()
    real_stat = os.stat

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if str(path) == str(refused):
            raise PermissionError(13, "Access is denied", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    # Since Python 3.12 is_dir answers False for a refusal instead of raising it.
    monkeypatch.setattr(Path, "is_dir", lambda _self: False)
    monkeypatch.setattr(ripgrep, "_is_absent", lambda _path: False)

    with ripgrep.collect_search_gaps(lambda _rel_path: True) as gaps:
        ripgrep._record_gaps(
            ["locked.md"],
            root_dir=tmp_path,
            prefix=None,
            glob=None,
            admit=None,
            shadowed_prefixes=(),
        )

    assert gaps.incomplete is True
    assert gaps.unreadable_notes == set()
