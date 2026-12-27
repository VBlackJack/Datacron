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
"""Reading of ripgrep's diagnostics, checked on every platform and without ripgrep."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from datacron.indexing import ripgrep as ripgrep_module


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Clients: private", "Clients: private"), ("Meeting: plan.md", "Meeting: plan.md")],
)
def test_the_longest_existing_prefix_is_the_failed_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, expected: str
) -> None:
    # Windows cannot hold such a name, so existence is answered for it here.
    existing = str(tmp_path / name)
    monkeypatch.setattr(os.path, "lexists", lambda path: str(path) == existing)

    paths = ripgrep_module._diagnostic_paths(
        f"rg: ./{name}: Permission denied (os error 13)\n", tmp_path
    )

    assert paths == [expected]
