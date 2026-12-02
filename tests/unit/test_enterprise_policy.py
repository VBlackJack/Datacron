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
"""Unit tests for the locked enterprise system policy."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.core.config import Settings, enforce_system_policy, reset_settings_cache
from datacron.core.policy import (
    ENV_POLICY_FILE,
    SystemPolicyError,
    default_system_policy_path,
    load_system_policy,
)
from datacron.doctor import run_doctor


def test_absent_default_policy_is_inert() -> None:
    path, policy = load_system_policy()
    if not path.exists():
        assert policy is None


def test_default_system_policy_path_is_platform_specific() -> None:
    path = default_system_policy_path()
    assert path.name == "policy.yaml"


def test_enterprise_policy_enforces_security_ceilings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    allowed_dir = vault / "_memory"
    disallowed_dir = vault / "_drafts"
    allowed_dir.mkdir(parents=True)
    disallowed_dir.mkdir(parents=True)

    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text(
        "\n".join(
            [
                "policy_version: 1",
                "forbid_disable_secret_redaction: true",
                "required_redact_secrets: retrieval",
                "require_strict_durability: true",
                "allowed_tool_profiles:",
                "  - essential",
                "allowed_write_roots:",
                f"  - {allowed_dir}",
                "extra_secret_redaction_patterns:",
                '  - "CORP-[0-9]{6}"',
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    monkeypatch.setenv("DATACRON_REDACT_SECRETS", "off")
    monkeypatch.setenv("DATACRON_DURABILITY", "best-effort")
    monkeypatch.setenv("DATACRON_TOOL_PROFILE", "standard")
    reset_settings_cache()

    try:
        settings = Settings(
            vault_root=vault,
            read_paths=[vault],
            write_paths=[allowed_dir, disallowed_dir],
            runbook_vault=disallowed_dir,
        )
        assert settings.redact_secrets == "all"
        assert settings.durability == "strict"
        assert settings.tool_profile == "essential"
        assert settings.write_paths == [allowed_dir.resolve()]
        assert settings.runbook_vault is None
        assert "CORP-[0-9]{6}" in settings.secret_redaction_patterns

        # model_copy bypasses Pydantic validators, so enforce_system_policy closes that gap.
        weakened = settings.model_copy(
            update={
                "redact_secrets": "log",
                "durability": "best-effort",
                "write_paths": [disallowed_dir],
            }
        )
        re_enforced = enforce_system_policy(weakened)
        assert re_enforced.redact_secrets == "all"
        assert re_enforced.durability == "strict"
        assert re_enforced.write_paths == []

        # required_redact_secrets: retrieval upgrades "off" without forcing "all".
        policy_file.write_text(
            "policy_version: 1\nrequired_redact_secrets: retrieval\n",
            encoding="utf-8",
        )
        reset_settings_cache()
        retrieval_settings = Settings(vault_root=vault, read_paths=[vault])
        assert retrieval_settings.redact_secrets == "retrieval"
    finally:
        reset_settings_cache()


def test_enterprise_policy_force_read_only_and_doctor_reporting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text(
        "\n".join(
            [
                "policy_version: 1",
                "force_read_only: true",
                "required_redact_secrets: all",
                "require_strict_durability: true",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()

    try:
        settings = Settings(
            vault_root=vault,
            read_paths=[vault],
            write_paths=[vault],
            read_only=False,
        )
        assert settings.read_only is True
        assert settings.write_paths == []
        assert settings.redact_secrets == "all"
        assert settings.durability == "strict"

        report = run_doctor(vault, settings=settings, clients=())
        checks = {item.name: item for item in report.checks}
        assert checks["system_policy"].status == "ok"
        assert checks["system_policy"].details["active"] is True
        assert checks["system_policy"].details["enforced"]["force_read_only"] is True
        assert checks["write_boundary"].details["read_only"] is True
    finally:
        reset_settings_cache()


def test_enterprise_policy_fails_closed_on_missing_or_invalid_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "missing-policy.yaml"
    monkeypatch.setenv(ENV_POLICY_FILE, str(missing))
    reset_settings_cache()
    try:
        with pytest.raises(SystemPolicyError, match="not found"):
            load_system_policy()
        with pytest.raises(ValidationError, match="not found"):
            Settings()
    finally:
        reset_settings_cache()

    bad_policy = tmp_path / "bad-policy.yaml"
    bad_policy.write_text("policy_version: 99\nunknown_key: true\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(bad_policy))
    reset_settings_cache()
    try:
        with pytest.raises(ValidationError):
            Settings()

        vault = tmp_path / "vault"
        vault.mkdir()
        runner = CliRunner()
        res = runner.invoke(app, ["doctor", "--vault", str(vault), "--json"])
        assert res.exit_code != 0
        assert not (vault / ".datacron").exists()
    finally:
        reset_settings_cache()

    # Corrupted policy discovered during doctor run against prebuilt settings emits error check.
    monkeypatch.delenv(ENV_POLICY_FILE)
    reset_settings_cache()
    pre_settings = Settings()
    monkeypatch.setenv(ENV_POLICY_FILE, str(bad_policy))
    report = run_doctor(vault, settings=pre_settings, clients=())
    assert report.overall == "error"
    checks = {item.name: item for item in report.checks}
    assert checks["system_policy"].status == "error"
    assert json.loads(json.dumps(report.to_dict()))["overall"] == "error"


def test_enterprise_policy_rejects_catastrophic_regex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redos_policy = tmp_path / "redos-policy.yaml"
    redos_policy.write_text(
        "\n".join(
            [
                "policy_version: 1",
                "extra_secret_redaction_patterns:",
                '  - "(a+)+"',
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(redos_policy))
    reset_settings_cache()
    try:
        with pytest.raises(ValueError, match="catastrophic"):
            Settings()
    finally:
        reset_settings_cache()
