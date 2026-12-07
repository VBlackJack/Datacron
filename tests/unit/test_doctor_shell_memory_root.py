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
"""``_shell_memory_root`` resolves the memory root this shell provides."""

from __future__ import annotations

from pathlib import Path

import pytest

from datacron.core.config import Settings
from datacron.doctor import _shell_memory_root


def test_explicit_memory_root_is_resolved(tmp_path: Path) -> None:
    vault = (tmp_path / "vault").resolve()
    memory = tmp_path / "memory" / ".." / "memory"

    result = _shell_memory_root(Settings(vault_root=vault), vault, memory)

    assert result == (tmp_path / "memory").resolve()


def test_tilde_memory_root_is_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    vault = (tmp_path / "vault").resolve()

    result = _shell_memory_root(Settings(vault_root=vault), vault, Path("~/mem"))

    assert result == (home / "mem").resolve()


def test_no_memory_root_gives_none(tmp_path: Path) -> None:
    vault = (tmp_path / "vault").resolve()

    assert _shell_memory_root(Settings(vault_root=vault, memory_root=None), vault, None) is None


def test_memory_root_setting_naming_the_vault_counts_as_given(tmp_path: Path) -> None:
    vault = (tmp_path / "vault").resolve()

    assert _shell_memory_root(Settings(vault_root=vault, memory_root=vault), vault, None) == vault
