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
"""Regression tests for masked memory folders in Dual-Vault entries and the Cursor snippet."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from datacron import setup_wizard
from datacron.installers.env_merge import (
    ENV_DURABILITY,
    ENV_MEMORY_ROOT,
    ENV_RUNBOOK_VAULT,
    ENV_VAULT_ROOT,
    ENV_WRITE_PATHS,
    merge_server_env,
    split_env_paths,
)
from datacron.installers.mcp_clients import CURSOR, InstallOutcome
from datacron.setup_wizard import INSTALL_SCOPE_USER, SetupPlan, run_setup


def _dirs(tmp_path: Path) -> tuple[Path, Path]:
    docs = tmp_path / "docs"
    mem = tmp_path / "mem"
    docs.mkdir()
    mem.mkdir()
    return docs.resolve(), mem.resolve()


def _stale_env(docs: Path, mem: Path, outside: Path) -> dict[str, object]:
    return {
        ENV_VAULT_ROOT: str(docs),
        ENV_MEMORY_ROOT: str(mem),
        ENV_WRITE_PATHS: os.pathsep.join(
            [str(docs / "_memory" / "facts"), str(docs / "_runbooks"), str(outside)]
        ),
        ENV_RUNBOOK_VAULT: str(docs / "_runbooks"),
    }


def _expected_paths(mem: Path, outside: Path) -> list[str]:
    return [str(mem / "_memory" / "facts"), str(mem / "_runbooks"), str(outside)]


def _write_cursor_config(home: Path, env: dict[str, object]) -> Path:
    cfg = home / ".cursor" / "mcp.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        json.dumps(
            {"mcpServers": {"datacron": {"command": "datacron-mcp", "args": [], "env": env}}}
        ),
        encoding="utf-8",
    )
    return cfg


def _read_env(cfg: Path) -> dict[str, str]:
    data = json.loads(cfg.read_text(encoding="utf-8"))
    env: dict[str, str] = data["mcpServers"]["datacron"]["env"]
    return env


def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def test_merge_repairs_masked_folders_when_memory_unchanged_and_is_idempotent(
    tmp_path: Path,
) -> None:
    docs, mem = _dirs(tmp_path)
    outside = tmp_path / "elsewhere"
    existing = _stale_env(docs, mem, outside)

    merged = merge_server_env(existing, {"DATACRON_TOOL_PROFILE": "standard"})

    assert split_env_paths(str(merged[ENV_WRITE_PATHS])) == _expected_paths(mem, outside)
    assert merged[ENV_RUNBOOK_VAULT] == str(mem / "_runbooks")
    assert merge_server_env(merged, {}) == merged


def test_merge_repairs_with_vault_supplied_and_unchanged(tmp_path: Path) -> None:
    docs, mem = _dirs(tmp_path)
    outside = tmp_path / "elsewhere"
    merged = merge_server_env(_stale_env(docs, mem, outside), {ENV_VAULT_ROOT: str(docs)})
    assert split_env_paths(str(merged[ENV_WRITE_PATHS])) == _expected_paths(mem, outside)


def test_merge_does_not_relocate_when_memory_root_removed(tmp_path: Path) -> None:
    docs, mem = _dirs(tmp_path)
    outside = tmp_path / "elsewhere"
    existing = _stale_env(docs, mem, outside)

    merged = merge_server_env(existing, {}, removed=[ENV_MEMORY_ROOT])

    assert ENV_MEMORY_ROOT not in merged
    assert merged[ENV_WRITE_PATHS] == existing[ENV_WRITE_PATHS]
    assert merged[ENV_RUNBOOK_VAULT] == existing[ENV_RUNBOOK_VAULT]


def test_merge_leaves_single_vault_entry_untouched(tmp_path: Path) -> None:
    docs, _mem = _dirs(tmp_path)
    existing: dict[str, object] = {
        ENV_VAULT_ROOT: str(docs),
        ENV_WRITE_PATHS: str(docs / "_memory"),
        ENV_RUNBOOK_VAULT: str(docs / "_runbooks"),
    }
    merged = merge_server_env(existing, {})
    assert merged == existing


def test_merge_never_adds_a_grant(tmp_path: Path) -> None:
    docs, mem = _dirs(tmp_path)
    existing: dict[str, object] = {
        ENV_VAULT_ROOT: str(docs),
        ENV_MEMORY_ROOT: str(mem),
        ENV_WRITE_PATHS: str(docs),
    }
    merged = merge_server_env(existing, {})
    assert merged[ENV_WRITE_PATHS] == str(docs)


def test_run_setup_with_write_kept_repairs_dual_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolated_home(tmp_path, monkeypatch)
    docs, mem = _dirs(tmp_path)
    outside = tmp_path / "elsewhere"
    cfg = _write_cursor_config(home, _stale_env(docs, mem, outside))

    asyncio.run(
        run_setup(
            SetupPlan(
                vault_path=docs,
                client=CURSOR,
                install_scope=INSTALL_SCOPE_USER,
                build_index=False,
                claude_clients_as_detected=True,
                keep_client_write=True,
            )
        )
    )

    env = _read_env(cfg)
    assert split_env_paths(env[ENV_WRITE_PATHS]) == _expected_paths(mem, outside)
    assert env[ENV_RUNBOOK_VAULT] == str(mem / "_runbooks")
    assert env[ENV_MEMORY_ROOT] == str(mem)


def test_kept_write_paths_repairs_dual_entry_and_adds_no_grant(tmp_path: Path) -> None:
    docs, mem = _dirs(tmp_path)
    outside = tmp_path / "elsewhere"
    current = _stale_env(docs, mem, outside)

    kept = setup_wizard._kept_write_paths(current, docs, mem)
    assert kept == _expected_paths(mem, outside)
    assert setup_wizard._kept_write_paths(current, docs, None) == split_env_paths(
        str(current[ENV_WRITE_PATHS])
    )

    broad = {**current, ENV_WRITE_PATHS: str(docs)}
    assert setup_wizard._kept_write_paths(broad, docs, mem) == [str(docs)]


def test_kept_write_paths_moves_old_memory_folders_to_new_memory(tmp_path: Path) -> None:
    docs, mem1 = _dirs(tmp_path)
    mem2 = (tmp_path / "mem2").resolve()
    mem2.mkdir()
    outside = tmp_path / "elsewhere"
    current: dict[str, object] = {
        ENV_VAULT_ROOT: str(docs),
        ENV_MEMORY_ROOT: str(mem1),
        ENV_WRITE_PATHS: os.pathsep.join(
            [str(mem1 / "_memory"), str(mem1 / "_runbooks" / "x"), str(outside), str(mem1 / "keep")]
        ),
    }

    kept = setup_wizard._kept_write_paths(current, docs, mem2)

    assert kept == [
        str(mem2 / "_memory"),
        str(mem2 / "_runbooks" / "x"),
        str(outside),
        str(mem1 / "keep"),
    ]
    assert (
        setup_wizard._kept_write_paths(
            {**current, ENV_WRITE_PATHS: os.pathsep.join(kept)}, docs, mem2
        )
        == kept
    )


def test_cursor_snippet_shows_the_held_strict_durability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolated_home(tmp_path, monkeypatch)
    docs, _mem = _dirs(tmp_path)
    _write_cursor_config(
        home,
        {ENV_VAULT_ROOT: str(docs), "DATACRON_READ_PATHS": str(docs), ENV_DURABILITY: "strict"},
    )

    def _not_installed(*_args: object, **_kwargs: object) -> list[InstallOutcome]:
        return [
            InstallOutcome(CURSOR, "Cursor", "user", home / ".cursor" / "mcp.json", installed=False)
        ]

    monkeypatch.setattr(setup_wizard, "_install_detected_clients", _not_installed)

    result = asyncio.run(
        run_setup(
            SetupPlan(
                vault_path=docs,
                client=CURSOR,
                install_scope=INSTALL_SCOPE_USER,
                build_index=False,
            )
        )
    )

    assert result.stdio_config is not None
    env = json.loads(result.stdio_config)["mcpServers"]["datacron"]["env"]
    assert env[ENV_DURABILITY] == "strict"


def _dual(docs: Path, mem: Path, write: list[str]) -> dict[str, object]:
    return {
        ENV_VAULT_ROOT: str(docs),
        ENV_MEMORY_ROOT: str(mem),
        ENV_WRITE_PATHS: os.pathsep.join(write),
        ENV_RUNBOOK_VAULT: str(docs / "_runbooks"),
    }


@pytest.mark.parametrize("nested", ["_memory", "_memory/m", "_runbooks"])
def test_memory_root_inside_masked_folder_is_left_alone_and_stable(
    tmp_path: Path, nested: str
) -> None:
    docs, _mem = _dirs(tmp_path)
    mem = docs / nested
    existing = _dual(docs, mem, [str(docs / "_memory" / "x")])

    once = merge_server_env(existing, {})
    twice = merge_server_env(once, {})

    assert once == existing
    assert twice == existing
    held = split_env_paths(str(existing[ENV_WRITE_PATHS]))
    assert setup_wizard._kept_write_paths(existing, docs, mem) == held
    assert setup_wizard._kept_write_paths(once, docs, mem) == held


def test_lookalike_and_nested_names_and_relative_entries_are_untouched(tmp_path: Path) -> None:
    docs, mem = _dirs(tmp_path)
    entries = [
        str(docs / "_memoryX"),
        str(docs / "sub" / "_memory"),
        str(docs / "_runbooksY" / "a"),
        os.path.join("_memory", "rel"),
    ]
    existing = _dual(docs, mem, entries)

    merged = merge_server_env(existing, {})

    assert split_env_paths(str(merged[ENV_WRITE_PATHS])) == entries
    assert setup_wizard._kept_write_paths(existing, docs, mem) == entries


@pytest.mark.skipif(os.name != "nt", reason="case-insensitive paths are a Windows behavior")
def test_case_variant_of_masked_folder_follows_the_normalization(tmp_path: Path) -> None:
    docs, mem = _dirs(tmp_path)
    variant = docs / "_MEMORY" / "x"
    existing = _dual(docs, mem, [str(variant)])

    merged = merge_server_env(existing, {})

    assert split_env_paths(str(merged[ENV_WRITE_PATHS])) == [str(mem / "_memory" / "x")]


def test_old_memory_nested_in_new_memory_is_not_relocated(tmp_path: Path) -> None:
    docs, mem = _dirs(tmp_path)
    old = mem / "_memory" / "old"
    held = [str(old / "_memory" / "x")]
    current = _dual(docs, old, held)
    current[ENV_WRITE_PATHS] = held[0]
    assert setup_wizard._kept_write_paths(current, docs, mem) == held
