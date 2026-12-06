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
"""``datacron doctor --runbook-vault``: the runbook vault doctor validates domains against."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from datacron.cli import app
from datacron.cli_locale import ENV_CLI_LANG
from datacron.core.config import reset_settings_cache
from datacron.core.policy import ENV_POLICY_FILE

_ENV_RUNBOOK = "DATACRON_RUNBOOK_VAULT"
_DOMAIN = "CPDC"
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
        "variables": {"stem": "90-variables", "match": r"^\d{2}-variables$", "title": "Variables"},
    },
    "labels": {
        "symptom": "Symptom",
        "cause": "Cause",
        "fix": "Fix",
        "not_captured": "Not captured",
        "update": "Update",
        "placeholder": "Placeholder",
    },
}


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    # tests/conftest.py already strips every Settings variable and isolates the profile
    # and the log directory; only the settings cache needs resetting here.
    reset_settings_cache()
    yield
    reset_settings_cache()


def _vault(root: Path, *, domain_root: str = _DOMAIN, create_domain: bool = True) -> Path:
    """Build a vault whose runbook domain folder lives directly under the vault root."""
    root.mkdir(parents=True)
    (root / "_memory").mkdir()
    if create_domain:
        (root / domain_root).mkdir()
    runbooks = {
        "templates": {"infra": copy.deepcopy(_TEMPLATE)},
        "domains": {"work": {"root": domain_root, "members": ["wsus"]}},
    }
    config = root / ".datacron" / "VAULT.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(yaml.safe_dump({"runbooks": runbooks}, sort_keys=False), encoding="utf-8")
    return root


def _doctor(*args: str) -> Any:
    reset_settings_cache()
    env: dict[str, str | None] = {}
    if "--vault" in args:
        # Doctor binds no default write scope, so grant the memory folder like a real install.
        env["DATACRON_WRITE_PATHS"] = str(Path(args[args.index("--vault") + 1]) / "_memory")
    return CliRunner().invoke(app, ["doctor", *args], env=env)


def _checks(result: Any) -> dict[str, dict[str, Any]]:
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    payload = json.loads(result.stdout)
    return {row["name"]: row for row in payload["checks"]}


def _boundary(vault: Path, *args: str, expect_exit: int) -> dict[str, Any]:
    result = _doctor("--vault", str(vault), "--json", *args)
    assert result.exit_code == expect_exit, result.output
    return _checks(result)["write_boundary"]


def _assert_default_error(check: dict[str, Any], vault: Path) -> None:
    assert check["status"] == "error"
    assert "not an existing folder" in check["summary"]
    assert str(vault / "_runbooks") in check["remediation"]
    assert "--runbook-vault" in check["remediation"]
    assert check["details"]["runbook_vault_source"] == "default"


def test_default_vault_error_names_the_checked_base(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault")
    _assert_default_error(_boundary(vault, expect_exit=1), vault)


def test_option_points_doctor_at_the_runbook_vault(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault")
    check = _boundary(vault, "--runbook-vault", str(vault), expect_exit=0)
    assert check["status"] == "ok"
    assert check["details"]["runbook_folder"] == ""


def test_environment_is_honoured_without_the_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path / "vault")
    monkeypatch.setenv(_ENV_RUNBOOK, str(vault))
    assert _boundary(vault, expect_exit=0)["status"] == "ok"


def test_option_beats_a_bad_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path / "vault")
    bad = tmp_path / "elsewhere"
    bad.mkdir()
    monkeypatch.setenv(_ENV_RUNBOOK, str(bad))
    check = _boundary(vault, "--runbook-vault", str(vault), expect_exit=0)
    assert check["status"] == "ok"


def test_bad_option_outside_the_vault_beats_a_good_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path / "vault")
    monkeypatch.setenv(_ENV_RUNBOOK, str(vault))
    bad = tmp_path / "elsewhere"
    bad.mkdir()
    check = _boundary(vault, "--runbook-vault", str(bad), expect_exit=1)
    assert check["status"] == "error"
    assert "must be a folder inside the served vault" in check["summary"]
    assert "--runbook-vault or DATACRON_RUNBOOK_VAULT" in check["remediation"]
    assert "runbook_vault_source" not in check["details"]


def test_bad_option_masked_by_the_memory_vault_beats_a_good_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path / "vault")
    memory = tmp_path / "memory"
    (memory / "_memory").mkdir(parents=True)
    monkeypatch.setenv(_ENV_RUNBOOK, str(vault))
    masked = vault / "_memory"
    check = _boundary(
        vault, "--memory-vault", str(memory), "--runbook-vault", str(masked), expect_exit=1
    )
    assert check["status"] == "error"
    assert "masked by the memory vault" in check["summary"]
    assert "--runbook-vault or DATACRON_RUNBOOK_VAULT" in check["remediation"]
    assert "runbook_vault_source" not in check["details"]


def test_foreign_vault_keeps_the_option(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(other))
    vault = _vault(tmp_path / "vault")
    check = _boundary(vault, "--runbook-vault", str(vault), expect_exit=0)
    assert check["status"] == "ok"


def test_policy_that_excludes_the_option_drops_it_without_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path / "vault")
    approved = tmp_path / "approved"
    approved.mkdir()
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        yaml.safe_dump({"policy_version": 1, "allowed_write_roots": [str(approved)]}),
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    result = _doctor("--vault", str(vault), "--json", "--runbook-vault", str(vault))
    check = _checks(result)["write_boundary"]
    assert check["status"] == "error"
    assert check["details"]["runbook_vault_source"] == "default"
    assert "--runbook-vault" in check["remediation"]


def _invalid_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad_policy = tmp_path / "bad_policy.yaml"
    bad_policy.write_text("policy_version: 99\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(bad_policy))


def test_invalid_policy_fallback_honours_the_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path / "vault")
    _invalid_policy(tmp_path, monkeypatch)
    checks = _checks(_doctor("--vault", str(vault), "--json", "--runbook-vault", str(vault)))
    assert checks["system_policy"]["status"] == "error"
    assert checks["write_boundary"]["status"] == "ok"


def test_invalid_policy_fallback_honours_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path / "vault")
    _invalid_policy(tmp_path, monkeypatch)
    monkeypatch.setenv(_ENV_RUNBOOK, str(vault))
    checks = _checks(_doctor("--vault", str(vault), "--json"))
    assert checks["write_boundary"]["status"] == "ok"


def test_configured_vault_with_a_bad_domain_keeps_the_original_remediation(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path / "vault", domain_root="Missing", create_domain=False)
    check = _boundary(vault, "--runbook-vault", str(vault), expect_exit=1)
    assert check["status"] == "error"
    assert check["details"]["runbook_vault_source"] == "configured"
    assert "--runbook-vault" not in check["remediation"]
    assert "Fix runbooks.domains" in check["remediation"]


def _bundle_boundary(tmp_path: Path, vault: Path, *extra: str) -> dict[str, Any]:
    bundle_file = tmp_path / "bundle.json"
    result = _doctor("--vault", str(vault), *extra, "--support-bundle", str(bundle_file))
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    text = bundle_file.read_text(encoding="utf-8")
    for raw in (str(tmp_path), tmp_path.as_posix(), str(tmp_path).replace("\\", "\\\\")):
        assert raw not in text
    bundle = json.loads(text)
    checks = {row["name"]: row for row in bundle["doctor"]["checks"]}
    boundary: dict[str, Any] = checks["write_boundary"]
    return boundary


def test_support_bundle_hides_the_default_runbook_vault_path(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault")
    boundary = _bundle_boundary(tmp_path, vault)
    assert "<vault>/" in boundary["remediation"]


def test_support_bundle_hides_the_default_runbook_vault_path_with_a_memory_vault(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path / "vault")
    memory = _vault(tmp_path / "memory")
    boundary = _bundle_boundary(tmp_path, vault, "--memory-vault", str(memory))
    assert "<memory>/" in boundary["remediation"]


def test_support_bundle_does_not_leak_a_configured_runbook_path(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault")
    sub = vault / "secret-runbook-folder"
    sub.mkdir()
    bundle_file = tmp_path / "bundle.json"
    result = _doctor(
        "--vault", str(vault), "--runbook-vault", str(sub), "--support-bundle", str(bundle_file)
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    assert "secret-runbook-folder" not in bundle_file.read_text(encoding="utf-8")


def test_an_empty_option_value_is_treated_as_unset(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault")
    _assert_default_error(_boundary(vault, "--runbook-vault", "", expect_exit=1), vault)


def test_french_text_mode_uses_the_french_remediation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path / "vault")
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    result = _doctor("--vault", str(vault))
    assert result.exit_code == 1
    assert "vérifiés par rapport au vault des runbooks par défaut" in result.stdout
    assert "--runbook-vault" in result.stdout


def test_json_stays_english_under_a_french_locale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path / "vault")
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    check = _boundary(vault, expect_exit=1)
    _assert_default_error(check, vault)
    assert "Domains were checked against the default runbook vault" in check["remediation"]


def test_help_lists_the_option() -> None:
    result = _doctor("--help")
    assert result.exit_code == 0
    assert "--runbook-vault" in result.stdout
