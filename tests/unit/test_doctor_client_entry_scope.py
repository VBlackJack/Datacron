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
"""Borrowed memory roots are keyed by client entry scope, and the remediation paths."""

from __future__ import annotations

import json
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.core.config import Settings
from datacron.core.paths import sidecar_vault_config
from datacron.doctor import _shell_memory_root, run_doctor
from datacron.installers.mcp_clients import ClientTarget

_OPS_DOMAIN: dict[str, Any] = {"ops": {"root": "ops", "directory_naming": "{slug}-runbook"}}
_TEMPLATE: dict[str, Any] = {
    "language": "en",
    "readme": "README",
    "observation_label": "On site",
    "roles": {
        "troubleshooting": {
            "stem": "50-troubleshooting",
            "match": r"^\d{2}-troubleshooting$",
            "title": "Troubleshooting",
        },
    },
    "labels": {
        "symptom": "Symptom",
        "cause": "Cause",
        "fix": "Fix",
        "not_captured": "Not captured",
        "update": "Update",
        "placeholder": "Placeholder",
        "meaning": "Meaning",
        "value": "On site",
        "skeleton": "Not captured yet.",
        "readme_title": "{slug} runbook",
        "documents": "Documents",
    },
    "routing": {"error_fix": "troubleshooting"},
}


def _vault_with_domains(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    config_path = sidecar_vault_config(vault, settings=Settings(vault_root=vault))
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    config["runbooks"] = {"templates": {"infra": _TEMPLATE}, "domains": _OPS_DOMAIN}
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return vault.resolve()


def _register(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entries: Sequence[tuple[str, str, str, dict[str, str]]],
) -> None:
    """Route discovery to temp configs, one per ``(client id, display name, scope, env)``."""
    targets: list[ClientTarget] = []
    for client_id, display_name, scope, env in entries:
        config = tmp_path / "clients" / scope / client_id / "mcp.json"
        config.parent.mkdir(parents=True)
        config.write_text(
            json.dumps({"mcpServers": {"datacron": {"command": "x", "args": [], "env": env}}}),
            encoding="utf-8",
        )
        targets.append(ClientTarget(client_id, display_name, scope, config, "json-mcpservers"))
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: targets)


def _check(vault: Path, settings: Settings, locale: str = "en") -> dict[str, Any]:
    report = run_doctor(vault, settings=settings, locale=locale)
    return {row.name: row for row in report.checks}["write_boundary"].to_dict()


def test_same_client_at_two_scopes_keeps_each_memory_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    vault = vault.resolve()
    user_memory = (tmp_path / "memory-user").resolve()
    project_memory = (tmp_path / "memory-project").resolve()
    user_memory.mkdir()
    project_memory.mkdir()
    user_path = user_memory / "_memory"
    project_path = project_memory / "_memory"
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                "user",
                {
                    "DATACRON_VAULT_ROOT": str(vault),
                    "DATACRON_MEMORY_ROOT": str(user_memory),
                    "DATACRON_WRITE_PATHS": str(user_path),
                },
            ),
            (
                "cursor",
                "Cursor",
                "project",
                {
                    "DATACRON_VAULT_ROOT": str(vault),
                    "DATACRON_MEMORY_ROOT": str(project_memory),
                    "DATACRON_WRITE_PATHS": str(project_path),
                },
            ),
        ],
    )

    check = _check(vault, Settings(vault_root=vault, read_paths=[vault], write_paths=[]))

    assert check["status"] == "ok"
    assert check["details"]["source"] == "client_config"
    assert sorted(check["details"]["write_paths"]) == sorted([str(user_path), str(project_path)])


def test_memory_derived_runbook_vault_failure_names_the_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault_with_domains(tmp_path)
    memory = (tmp_path / "memory").resolve()
    (memory / "_runbooks").mkdir(parents=True)
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                "user",
                {"DATACRON_VAULT_ROOT": str(vault), "DATACRON_MEMORY_ROOT": str(memory)},
            )
        ],
    )
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[])

    english = _check(vault, settings)
    french = _check(vault, settings, locale="fr")

    assert english["status"] == "error"
    assert (
        "derived from the memory root of the MCP client entry of Cursor" in (english["remediation"])
    )
    assert str(memory / "_runbooks") in english["remediation"]
    assert french["status"] == "error"
    assert (
        "déduit de la racine mémoire de l'entrée de client MCP de Cursor" in (french["remediation"])
    )


def _entry_memory(tmp_path: Path) -> Path:
    """Create a memory vault root, with a runbook folder, that differs from the shell's."""
    entry_memory = (tmp_path / "entry-memory").resolve()
    (entry_memory / "_runbooks").mkdir(parents=True)
    return entry_memory


def test_shell_memory_root_naming_the_vault_counts_as_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault_with_domains(tmp_path)
    entry_memory = _entry_memory(tmp_path)
    shutil.copy(sidecar_vault_config(vault), entry_memory / "VAULT.yaml")
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                "user",
                {"DATACRON_VAULT_ROOT": str(vault), "DATACRON_MEMORY_ROOT": str(entry_memory)},
            )
        ],
    )
    settings = Settings(vault_root=vault, read_paths=[vault], memory_root=vault)

    assert _shell_memory_root(settings, vault, None) == vault
    check = _check(vault, settings)

    assert check["status"] == "error"
    assert "client_runbook_vaults" not in check["details"]
    assert check["details"]["runbook_vault_source"] == "default"


def test_shell_memory_root_meant_for_another_vault_counts_as_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault_with_domains(tmp_path)
    other_vault = (tmp_path / "other-vault").resolve()
    other_vault.mkdir()
    entry_memory = _entry_memory(tmp_path)
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                "user",
                {"DATACRON_VAULT_ROOT": str(vault), "DATACRON_MEMORY_ROOT": str(entry_memory)},
            )
        ],
    )
    settings = Settings(
        vault_root=other_vault, read_paths=[vault], memory_root=(tmp_path / "foreign").resolve()
    )

    assert _shell_memory_root(settings, vault, None) is None
    check = _check(vault, settings)

    assert check["details"]["client_runbook_vaults"][0]["memory_root"] == str(entry_memory)
