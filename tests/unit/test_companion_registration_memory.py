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
"""A client entry is registered for this vault only when its memory vault agrees too."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Final

import pytest

from datacron.companion import api
from datacron.config_contract import write_companion_profile_cas
from datacron.core.config import reset_settings_cache
from datacron.installers.mcp_clients import ClientTarget

_ENV_VAULT: Final[str] = "DATACRON_VAULT_ROOT"
_ENV_MEMORY: Final[str] = "DATACRON_MEMORY_ROOT"
_THIS: Final[str] = "registered_this_vault"
_OTHER: Final[str] = "registered_other_vault"


def _target(tmp_path: Path, name: str) -> ClientTarget:
    return ClientTarget("cursor", "Cursor", "user", tmp_path / name, "json-mcpservers")


def _write_json(target: ClientTarget, entry: dict[str, Any] | None) -> None:
    servers: dict[str, Any] = {} if entry is None else {"datacron": entry}
    target.config_path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    return root


@pytest.fixture
def memory(tmp_path: Path) -> Path:
    root = tmp_path / "memory"
    root.mkdir()
    return root


_ABSENT: Final[object] = object()


def _state(
    tmp_path: Path, vault: Path, memory_env: object, *, memory_root: Path | None = None
) -> str:
    target = _target(tmp_path, "client.json")
    env: dict[str, object] = {_ENV_VAULT: str(vault)}
    if memory_env is not _ABSENT:
        env[_ENV_MEMORY] = memory_env
    _write_json(target, {"env": env})
    return api._mcp_registration_state(target, vault, memory_root)


def test_single_vault_entry_with_another_memory_vault_is_other(
    tmp_path: Path, vault: Path, memory: Path
) -> None:
    assert _state(tmp_path, vault, str(memory)) == _OTHER


def test_single_vault_entry_naming_the_vault_as_memory_is_this(tmp_path: Path, vault: Path) -> None:
    assert _state(tmp_path, vault, str(vault)) == _THIS
    assert _state(tmp_path, vault, str(vault) + os.sep) == _THIS


@pytest.mark.skipif(os.name != "nt", reason="path case only folds on Windows")
def test_single_vault_memory_case_is_ignored_on_windows(tmp_path: Path, vault: Path) -> None:
    assert _state(tmp_path, vault, str(vault).swapcase()) == _THIS


def test_single_vault_entry_without_memory_is_this(tmp_path: Path, vault: Path) -> None:
    assert _state(tmp_path, vault, _ABSENT) == _THIS
    assert _state(tmp_path, vault, None) == _THIS


@pytest.mark.parametrize("blank", ["", "   "])
def test_single_vault_blank_memory_is_this(tmp_path: Path, vault: Path, blank: str) -> None:
    assert _state(tmp_path, vault, blank) == _THIS


def test_single_vault_non_string_memory_is_other(tmp_path: Path, vault: Path) -> None:
    assert _state(tmp_path, vault, 5) == _OTHER


def test_single_vault_memory_with_forward_slashes_is_this(tmp_path: Path, vault: Path) -> None:
    assert _state(tmp_path, vault, vault.as_posix()) == _THIS


@pytest.mark.parametrize("odd", ["", "   ", 5])
def test_dual_vault_blank_or_non_string_memory_is_other(
    tmp_path: Path, vault: Path, memory: Path, odd: object
) -> None:
    assert _state(tmp_path, vault, odd, memory_root=memory) == _OTHER


def test_dual_vault_memory_with_a_leading_space_is_other(
    tmp_path: Path, vault: Path, memory: Path
) -> None:
    assert _state(tmp_path, vault, " " + str(memory), memory_root=memory) == _OTHER


def test_dual_vault_entry_naming_the_vault_as_memory_is_other(
    tmp_path: Path, vault: Path, memory: Path
) -> None:
    assert _state(tmp_path, vault, str(vault), memory_root=memory) == _OTHER


def test_dual_vault_entry_without_memory_is_other(
    tmp_path: Path, vault: Path, memory: Path
) -> None:
    assert _state(tmp_path, vault, _ABSENT, memory_root=memory) == _OTHER


def test_dual_vault_entry_naming_the_memory_vault_is_this(
    tmp_path: Path, vault: Path, memory: Path
) -> None:
    assert _state(tmp_path, vault, str(memory), memory_root=memory) == _THIS
    assert _state(tmp_path, vault, str(memory) + os.sep, memory_root=memory) == _THIS


@pytest.mark.skipif(os.name != "nt", reason="path case only folds on Windows")
def test_dual_vault_memory_case_is_ignored_on_windows(
    tmp_path: Path, vault: Path, memory: Path
) -> None:
    assert _state(tmp_path, vault, str(memory).swapcase(), memory_root=memory) == _THIS


def test_state_reports_single_vault_entry_with_another_memory_as_other(
    tmp_path: Path, vault: Path, memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(_ENV_VAULT, raising=False)
    monkeypatch.setenv(_ENV_MEMORY, str(memory))
    reset_settings_cache()
    target = _target(tmp_path, "client.json")
    _write_json(target, {"env": {_ENV_VAULT: str(vault), _ENV_MEMORY: str(memory)}})
    monkeypatch.setattr(api, "discover_targets", lambda **_: [target])
    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas({"vault_path": str(vault)}, path=profile_path, expect_absent=True)

    state = asyncio.run(api.get_companion_state(profile_path))

    assert state["readiness"]["vault_mode"] == "single"
    assert [row["registration"] for row in state["mcp_targets"]] == [_OTHER]
    assert str(memory) not in json.dumps(state["mcp_targets"])
