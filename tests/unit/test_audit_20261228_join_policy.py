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
"""A locked root listed first in the policy must not hide the healthy one after it."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from datacron.companion.api import (
    get_companion_state,
    run_companion_mcp_setup,
    save_companion_topology,
)
from datacron.config_contract import write_companion_profile_cas, write_vault_config_cas
from datacron.core.config import Settings, reset_settings_cache
from datacron.glossary import import_glossary
from datacron.mcp.tools.runbook import runbook_capture_offered
from datacron.migration import migrate_vault_to_dual

from .backup_vaults import make_vaults
from .mcp.test_runbook_capture import _open
from .test_audit_20261228_locked_disk import (
    _CLIENT,
    _entry_env,
    _invoke,
    _joined,
    _policy,
    _private_backup_settings,
    _set_env,
    _write_entry,
    disk,
)
from .test_backup_destination_look import _lock_volume

__all__ = ["_private_backup_settings", "disk"]


@pytest.fixture
def healthy(tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An allowed root on a healthy disk, listed after the root on the disk that gets locked."""
    folder = (tmp_path / "healthy").resolve()
    make_vaults(folder)
    _policy(monkeypatch, tmp_path, disk, folder)
    return folder


async def test_the_server_offers_the_runbook_capture(
    healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lock_volume(monkeypatch, disk)

    async for app in _open(healthy / "docs"):
        assert runbook_capture_offered(app)


def test_the_panel_saves_a_new_vault(
    tmp_path: Path, healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lock_volume(monkeypatch, disk)
    target = healthy / "new"

    asyncio.run(
        save_companion_topology(
            {"profile": {"vault_path": str(target)}, "create_missing": [str(target)]},
            profile_path=tmp_path / "companion.json",
        )
    )

    assert (target / ".datacron" / "VAULT.yaml").is_file()


def test_the_panel_registers_an_assistant_with_write_access(
    tmp_path: Path, healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "companion.json"
    write_companion_profile_cas({"vault_path": str(healthy / "docs")}, path=profile)
    config = _write_entry({"DATACRON_VAULT_ROOT": str(healthy / "docs")})
    _lock_volume(monkeypatch, disk)

    answer = asyncio.run(
        run_companion_mcp_setup(
            {"client": _CLIENT, "install_scope": "user", "enable_write": True},
            profile_path=profile,
        )
    )

    assert answer["installed"], answer
    assert str(healthy / "docs" / "_memory") in _entry_env(config)["DATACRON_WRITE_PATHS"]


def test_the_vault_settings_and_the_glossary_are_written(
    tmp_path: Path, healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    words = tmp_path / "words.csv"
    words.write_text("term,expansion\nTLS,transport layer security\n", encoding="utf-8")
    _lock_volume(monkeypatch, disk)

    written = write_vault_config_cas(healthy / "docs", {"excluded_folders": ["Tmp"]})
    imported = import_glossary(healthy / "docs", words)

    assert written.values["excluded_folders"] == ["Tmp"]
    assert imported.added_terms == 1


def test_the_memory_folder_moves_inside_the_healthy_root(
    healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lock_volume(monkeypatch, disk)
    settings = Settings(vault_root=healthy / "docs", read_paths=[healthy / "docs"])

    result = asyncio.run(
        migrate_vault_to_dual(healthy / "docs", healthy / "mem", settings=settings)
    )

    assert (healthy / "mem" / ".datacron" / "VAULT.yaml").is_file(), result


@pytest.mark.parametrize("also_healthy", [True, False])
def test_mcp_install_drops_a_held_write_folder_it_cannot_judge(
    also_healthy: bool,
    tmp_path: Path,
    healthy: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept = [healthy / "docs" / "_drafts"] if also_healthy else []
    config = tmp_path / "desktop.json"
    env = {
        "DATACRON_VAULT_ROOT": str(healthy / "docs"),
        "DATACRON_WRITE_PATHS": _joined(disk / "other", *kept),
    }
    entry = {"command": "datacron-mcp", "args": [], "env": env}
    config.write_text(json.dumps({"mcpServers": {"datacron": entry}}), encoding="utf-8")
    _lock_volume(monkeypatch, disk)

    _invoke(
        "mcp", "install", "--client", _CLIENT, "--vault", healthy / "docs", "--config-path", config
    )

    written = _entry_env(config)
    assert written.get("DATACRON_WRITE_PATHS") == (_joined(*kept) if kept else None)


@pytest.mark.parametrize("held_on_the_disk", [False, True])
def test_doctor_judges_the_write_folders_of_an_assistant(
    held_on_the_disk: bool, healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = healthy / "docs"
    held = [docs / "_memory", *([disk / "other"] if held_on_the_disk else [])]
    _write_entry(
        {
            "DATACRON_VAULT_ROOT": str(docs),
            "DATACRON_WRITE_PATHS": _joined(*held),
            "DATACRON_RUNBOOK_VAULT": str(docs / "Ops"),
        }
    )
    _set_env(monkeypatch, vault_root=docs)
    _lock_volume(monkeypatch, disk)
    reset_settings_cache()

    result = _invoke("doctor", "--vault", docs, "--json")

    checks = {check["name"]: check for check in json.loads(result.stdout)["checks"]}
    assert checks["write_boundary"]["details"]["write_paths"] == [str(docs / "_memory")], checks


def test_the_panel_says_that_an_assistant_may_write(
    tmp_path: Path, healthy: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "companion.json"
    docs = healthy / "docs"
    write_companion_profile_cas({"vault_path": str(docs)}, path=profile)
    _write_entry({"DATACRON_VAULT_ROOT": str(docs), "DATACRON_WRITE_PATHS": str(docs / "_memory")})
    _lock_volume(monkeypatch, disk)

    state = asyncio.run(get_companion_state(profile))

    rows = [row for row in state["mcp_targets"] if row["client_id"] == _CLIENT]
    assert [row["write"] for row in rows] == [True], rows
