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
"""``datacron doctor`` borrows the runbook vault and memory root of client entries."""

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
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.paths import sidecar_vault_config
from datacron.core.policy import ENV_POLICY_FILE, load_system_policy
from datacron.core.runbook_scope import RunbookScopeError, runbook_vault_folder
from datacron.doctor import build_support_bundle, run_doctor
from datacron.installers.mcp_clients import ClientTarget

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
_WORK_DOMAIN: dict[str, Any] = {"work": {"root": "CPDC", "directory_naming": "{slug}-runbook"}}
_OPS_DOMAIN: dict[str, Any] = {"ops": {"root": "ops", "directory_naming": "{slug}-runbook"}}


def _set_domains(vault: Path, domains: dict[str, Any]) -> None:
    config_path = sidecar_vault_config(vault, settings=Settings(vault_root=vault))
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    config["runbooks"] = {"templates": {"infra": _TEMPLATE}, "domains": domains}
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def _single_vault(tmp_path: Path) -> Path:
    """A single vault whose VAULT.yaml declares a domain outside ``<vault>/_runbooks``."""
    vault = tmp_path / "vault"
    initialize_vault(vault)
    (vault / "CPDC").mkdir()
    _set_domains(vault, _WORK_DOMAIN)
    return vault.resolve()


def _dual_vault(tmp_path: Path, *, folder: str = "memory") -> tuple[Path, Path, Path]:
    """A docs vault, a memory vault and the ``_runbooks`` folder holding one domain."""
    vault = tmp_path / "vault"
    initialize_vault(vault)
    memory = tmp_path / folder
    runbook_vault = memory / "_runbooks"
    (runbook_vault / "ops").mkdir(parents=True)
    _set_domains(vault, _OPS_DOMAIN)
    return vault.resolve(), memory.resolve(), runbook_vault.resolve()


def _register(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clients: Sequence[tuple[str, str, dict[str, str]]],
) -> None:
    """Route client discovery to temp configs, one per ``(id, display name, env)``."""
    targets: list[ClientTarget] = []
    for client_id, display_name, env in clients:
        config = tmp_path / "clients" / client_id / "mcp.json"
        config.parent.mkdir(parents=True)
        config.write_text(
            json.dumps({"mcpServers": {"datacron": {"command": "x", "args": [], "env": env}}}),
            encoding="utf-8",
        )
        targets.append(ClientTarget(client_id, display_name, "user", config, "json-mcpservers"))
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: targets)


def _env(vault: Path, **extra: Path | str) -> dict[str, str]:
    env = {"DATACRON_VAULT_ROOT": str(vault)}
    env.update({key: str(value) for key, value in extra.items()})
    return env


def _check(vault: Path, settings: Settings | None = None, **kwargs: Any) -> dict[str, Any]:
    active = settings or Settings(vault_root=vault, read_paths=[vault], write_paths=[])
    report = run_doctor(vault, settings=active, **kwargs)
    return {row.name: row for row in report.checks}["write_boundary"].to_dict()


def _forbid_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(**_kwargs: object) -> list[object]:
        raise AssertionError("client configs must not be read")

    monkeypatch.setattr(setup_wizard, "discover_targets", forbidden)


def _policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text(f"policy_version: 1\n{body}", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()


def test_the_false_error_without_a_client_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: [])

    check = _check(vault)

    assert check["status"] == "error"
    assert check["details"]["runbook_vault_source"] == "default"


def test_single_vault_entry_runbook_vault_clears_the_false_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(vault, DATACRON_RUNBOOK_VAULT=vault))],
    )

    check = _check(vault)

    assert check["status"] == "ok"
    assert check["details"]["runbook_vault_source"] == "client_config"
    assert check["details"]["client_runbook_vaults"] == [
        {
            "clients": ["cursor"],
            "client_names": ["Cursor"],
            "runbook_vault": str(vault),
            "memory_root": None,
        }
    ]
    assert "Cursor" in check["summary"]


def test_dual_vault_entry_borrows_the_memory_root_with_the_runbook_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory, runbook_vault = _dual_vault(tmp_path)
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                _env(vault, DATACRON_MEMORY_ROOT=memory, DATACRON_RUNBOOK_VAULT=runbook_vault),
            )
        ],
    )

    check = _check(vault)

    assert check["status"] == "ok"
    assert check["details"]["client_runbook_vaults"][0]["memory_root"] == str(memory)
    with pytest.raises(RunbookScopeError):
        # Guard: the runbook vault alone, without its memory root, is refused.
        runbook_vault_folder(vault, runbook_vault, memory_root=None)


def test_option_runbook_vault_beats_the_client_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(vault, DATACRON_RUNBOOK_VAULT=vault / "elsewhere"))],
    )
    settings = Settings(vault_root=vault, read_paths=[vault], runbook_vault=vault)

    check = _check(vault, settings)

    assert check["status"] == "ok"
    assert "client_runbook_vaults" not in check["details"]
    assert check["details"].get("runbook_vault_source") is None


def test_entry_with_another_memory_root_than_the_shell_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory, runbook_vault = _dual_vault(tmp_path)
    shell_memory = tmp_path / "shell-memory"
    (shell_memory / ".datacron").mkdir(parents=True)
    shutil.copy(sidecar_vault_config(vault), shell_memory / ".datacron" / "VAULT.yaml")
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                _env(vault, DATACRON_MEMORY_ROOT=memory, DATACRON_RUNBOOK_VAULT=runbook_vault),
            )
        ],
    )
    settings = Settings(vault_root=vault, read_paths=[vault], memory_root=shell_memory)

    check = _check(vault, settings)

    assert check["status"] == "error"
    assert check["details"]["runbook_vault_source"] == "default"
    assert "client_runbook_vaults" not in check["details"]


def test_disagreeing_entries_report_the_failing_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    (vault / "sub").mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [
            ("cursor", "Good Client", _env(vault, DATACRON_RUNBOOK_VAULT=vault)),
            ("windsurf", "Bad Client", _env(vault, DATACRON_RUNBOOK_VAULT=vault / "sub")),
        ],
    )

    check = _check(vault)

    assert check["status"] == "error"
    assert "Bad Client (error)" in check["remediation"]
    assert "Good Client (ok)" in check["remediation"]
    pairs = check["details"]["client_runbook_vaults"]
    assert [pair["clients"] for pair in pairs] == [["cursor"], ["windsurf"]]


def test_a_single_failing_entry_names_its_client_and_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    (vault / "sub").mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [("windsurf", "Bad Client", _env(vault, DATACRON_RUNBOOK_VAULT=vault / "sub"))],
    )

    check = _check(vault)

    assert check["status"] == "error"
    assert "Bad Client" in check["remediation"]
    assert str(vault / "sub") in check["remediation"]


def test_relative_entry_paths_are_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _single_vault(tmp_path)
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(vault, DATACRON_RUNBOOK_VAULT="relative/runbooks"))],
    )

    entries = setup_wizard.registered_client_entries(vault)
    check = _check(vault)

    assert entries is not None
    assert entries[0].runbook_vault is None
    assert check["status"] == "error"
    assert check["details"]["runbook_vault_source"] == "default"


def test_entry_naming_another_vault_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(other.resolve(), DATACRON_RUNBOOK_VAULT=vault))],
    )

    check = _check(vault)

    assert check["status"] == "error"
    assert check["details"]["runbook_vault_source"] == "default"


def test_unreadable_client_configs_keep_the_default_behaviour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)

    def broken(**_kwargs: object) -> list[object]:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(setup_wizard, "discover_targets", broken)

    check = _check(vault)

    assert check["status"] == "error"
    assert check["details"]["runbook_vault_source"] == "default"


def test_no_client_is_inspected_when_clients_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    _forbid_discovery(monkeypatch)

    check = _check(vault, clients=())
    bundle = build_support_bundle(vault, settings=Settings(vault_root=vault), clients=())

    assert check["status"] == "error"
    assert bundle["doctor"]["checks"]


@pytest.mark.parametrize("body", ["force_read_only: true\n", "allowed_write_roots:\n  - {root}\n"])
def test_policy_drops_the_borrowed_runbook_vault(
    body: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    # Built before the policy is active: a Settings object applies the policy itself.
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[])
    _policy(tmp_path, monkeypatch, body.format(root=elsewhere.as_posix()))
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(vault, DATACRON_RUNBOOK_VAULT=vault))],
    )
    try:
        _, loaded_policy = load_system_policy()
        check = _check(vault, settings)
    finally:
        reset_settings_cache()

    assert loaded_policy is not None
    assert check["status"] == "error"
    assert check["details"]["runbook_vault_source"] == "default"


def test_support_bundle_redacts_the_borrowed_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory, runbook_vault = _dual_vault(tmp_path, folder="zz-borrowed-memory")
    (runbook_vault / "ops").rmdir()
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                _env(vault, DATACRON_MEMORY_ROOT=memory, DATACRON_RUNBOOK_VAULT=runbook_vault),
            )
        ],
    )

    bundle = build_support_bundle(
        vault, settings=Settings(vault_root=vault, read_paths=[vault], write_paths=[])
    )

    dump = json.dumps(bundle)
    check = next(row for row in bundle["doctor"]["checks"] if row["name"] == "write_boundary")
    assert check["status"] == "error"
    assert "zz-borrowed-memory" not in dump
    assert str(memory) not in dump
    assert "<runbook_vault>" in check["remediation"]


def test_french_remediation_names_the_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    (vault / "sub").mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [("windsurf", "Bad Client", _env(vault, DATACRON_RUNBOOK_VAULT=vault / "sub"))],
    )

    check = _check(vault, locale="fr")

    assert check["status"] == "error"
    assert "Corrigez cette entrée" in check["remediation"]
    assert "Bad Client" in check["remediation"]


def test_a_borrowed_runbook_vault_keeps_the_client_write_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    write_path = vault / "_memory"
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                _env(vault, DATACRON_RUNBOOK_VAULT=vault, DATACRON_WRITE_PATHS=write_path),
            )
        ],
    )

    check = _check(vault)

    assert check["status"] == "ok"
    assert check["details"]["source"] == "client_config"
    assert check["details"]["clients"] == ["cursor"]
    assert check["details"]["write_paths"] == [str(write_path)]
    assert check["details"]["runbook_vault_source"] == "client_config"


def test_a_borrowed_runbook_vault_keeps_the_client_read_only_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _single_vault(tmp_path)
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                _env(vault, DATACRON_RUNBOOK_VAULT=vault, DATACRON_READ_ONLY="true"),
            )
        ],
    )

    check = _check(vault)

    assert check["status"] == "ok"
    assert check["details"]["read_only"] is True
    assert check["details"]["source"] == "client_config"
    assert check["details"]["clients"] == ["cursor"]


def test_borrowed_memory_root_confines_the_entry_write_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory, runbook_vault = _dual_vault(tmp_path)
    write_path = memory / "_memory"
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                _env(
                    vault,
                    DATACRON_MEMORY_ROOT=memory,
                    DATACRON_RUNBOOK_VAULT=runbook_vault,
                    DATACRON_WRITE_PATHS=write_path,
                ),
            )
        ],
    )

    check = _check(vault)

    assert check["status"] == "ok"
    assert check["details"]["source"] == "client_config"
    assert check["details"]["write_paths"] == [str(write_path)]


def test_a_borrowed_memory_root_alone_does_not_claim_the_runbook_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory, _runbook_vault = _dual_vault(tmp_path)
    shell_runbook_vault = memory / "_runbooks"
    (shell_runbook_vault / "ops").rmdir()
    _register(
        tmp_path,
        monkeypatch,
        [
            (
                "cursor",
                "Cursor",
                _env(
                    vault,
                    DATACRON_MEMORY_ROOT=memory,
                    DATACRON_RUNBOOK_VAULT=shell_runbook_vault,
                ),
            )
        ],
    )
    settings = Settings(vault_root=vault, read_paths=[vault], runbook_vault=shell_runbook_vault)

    check = _check(vault, settings)

    assert check["status"] == "error"
    assert "comes from the MCP client entry" not in check["remediation"]
    assert check["details"]["client_runbook_vaults"][0]["memory_root"] == str(memory)
