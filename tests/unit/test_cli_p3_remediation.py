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
"""CLI exit codes, preset matching and read-only configuration writes."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.cli import app
from datacron.config_contract import EXIT_VALIDATION_ERROR
from datacron.core.config import reset_settings_cache
from datacron.core.policy import ENV_POLICY_FILE
from datacron.i18n import t

_RUNNER = CliRunner()
_EXIT_GATE_FAILED = 1
_EXIT_USAGE = 2
_FAKE_PYPI = "pypi-" + "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6"


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    reset_settings_cache()
    yield
    reset_settings_cache()


def _clean_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "ok.md").write_text("# Clean\n\nNothing to report.\n", encoding="utf-8")
    return vault


@pytest.mark.parametrize("command", ["check", "scan-secrets"])
def test_ci_gates_exit_2_on_a_bad_format_and_a_missing_vault(command: str, tmp_path: Path) -> None:
    vault = _clean_vault(tmp_path)

    bad_format = _RUNNER.invoke(app, [command, "--vault", str(vault), "--format", "xml"])
    missing_vault = _RUNNER.invoke(app, [command, "--vault", str(tmp_path / "absent")])
    passing = _RUNNER.invoke(app, [command, "--vault", str(vault)])

    assert bad_format.exit_code == _EXIT_USAGE, bad_format.output
    assert missing_vault.exit_code == _EXIT_USAGE, missing_vault.output
    assert passing.exit_code == 0, passing.output


@pytest.mark.parametrize("command", ["check", "scan-secrets"])
def test_ci_gates_exit_1_when_the_gate_fails(command: str, tmp_path: Path) -> None:
    vault = _clean_vault(tmp_path)
    (vault / "leak.md").write_text(f"# Leak\n\npublish = {_FAKE_PYPI}\n", encoding="utf-8")

    result = _RUNNER.invoke(app, [command, "--vault", str(vault), "--format", "json"])

    assert result.exit_code == _EXIT_GATE_FAILED, result.output


def test_ci_gate_help_documents_the_exit_codes() -> None:
    for key in ("cli.check.help", "cli.scan_secrets.help"):
        for locale in ("en", "fr"):
            text = t(key, locale=locale)
            assert "0" in text
            assert "1" in text
            assert "2" in text


@pytest.mark.parametrize(
    "extra",
    [["--format", "xml"], ["--since", "not-a-date"], ["--until", "2026-13-45"]],
)
def test_audit_export_usage_errors_exit_2(extra: list[str], tmp_path: Path) -> None:
    vault = _clean_vault(tmp_path)

    result = _RUNNER.invoke(app, ["audit", "export", "--vault", str(vault), *extra])

    assert result.exit_code == _EXIT_USAGE, result.output


def test_setup_preset_is_matched_case_insensitively_before_the_runbook_prompt(
    tmp_path: Path,
) -> None:
    vault = _clean_vault(tmp_path)

    result = _RUNNER.invoke(
        app,
        [
            "setup",
            "--vault",
            str(vault),
            "--single-vault",
            "--client",
            "none",
            "--no-index",
            "--preset",
            "Enterprise-ReadOnly",
        ],
        input="\n" * 20,
    )

    assert result.exit_code == 0, result.output
    assert t("cli.setup.runbook_vault_prompt") not in result.output


def _config_set_payload() -> str:
    return json.dumps({"excluded_folders": ["_scratch"]})


def test_config_set_refuses_a_vault_write_under_read_only_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _clean_vault(tmp_path)
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    result = _RUNNER.invoke(
        app, ["config", "set", "--vault", str(vault), "--values-json", _config_set_payload()]
    )

    assert result.exit_code == EXIT_VALIDATION_ERROR, result.output
    assert not (vault / ".datacron" / "VAULT.yaml").exists()


def test_config_set_refuses_a_vault_write_under_policy_force_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _clean_vault(tmp_path)
    policy = tmp_path / "policy.yaml"
    policy.write_text("policy_version: 1\nforce_read_only: true\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()

    result = _RUNNER.invoke(
        app, ["config", "set", "--vault", str(vault), "--values-json", _config_set_payload()]
    )

    assert result.exit_code == EXIT_VALIDATION_ERROR, result.output
    assert not (vault / ".datacron" / "VAULT.yaml").exists()


def test_config_set_still_writes_without_read_only(tmp_path: Path) -> None:
    vault = _clean_vault(tmp_path)

    result = _RUNNER.invoke(
        app, ["config", "set", "--vault", str(vault), "--values-json", _config_set_payload()]
    )

    assert result.exit_code == 0, result.output
    assert "_scratch" in (vault / ".datacron" / "VAULT.yaml").read_text(encoding="utf-8")


def test_setup_prompts_are_translated() -> None:
    for key in (
        "cli.setup.read_only_prompt",
        "cli.setup.protocol_prompt",
        "cli.setup.reset_prompt",
        "cli.setup.reset_cancelled",
        "cli.setup.current_setting",
    ):
        assert t(key, locale="fr") != t(key, locale="en")


def test_preset_and_tool_profile_messages_carry_no_python_reprs() -> None:
    from datacron.setup_wizard import SetupPlan, apply_setup_preset

    with pytest.raises(ValueError, match="Expected one of") as excinfo:
        apply_setup_preset("nope", SetupPlan(vault_path=Path(".")))

    assert "[" not in str(excinfo.value)
    assert "enterprise-readonly, team-runbook" in str(excinfo.value)


@pytest.mark.parametrize(
    ("values", "expected_exit"),
    [({"durability": "strict"}, EXIT_VALIDATION_ERROR), ({"ui_language": "en"}, 0)],
)
def test_config_set_companion_target_follows_the_read_only_rule(
    values: dict[str, str],
    expected_exit: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = tmp_path / "companion.json"
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(profile))
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    result = _RUNNER.invoke(
        app, ["config", "set", "--target", "companion", "--values-json", json.dumps(values)]
    )

    assert result.exit_code == expected_exit, result.output
    assert profile.exists() is (expected_exit == 0)
