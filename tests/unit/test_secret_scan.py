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
"""Unit and CLI tests for secret detection, SARIF scan output, and write secret guard."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.config_contract import write_vault_config_cas
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.operation_log import OperationContext
from datacron.core.policy import ENV_POLICY_FILE
from datacron.core.security import REDACTED, SecretRedactor
from datacron.core.vault_writer import FilesystemVaultWriter, SecretWriteBlockedError
from datacron.secret_scan import SARIF_SCHEMA_URL, scan_vault_secrets

_FAKE_HASHICORP = "hvs." + "A1B2C3D4E5F6G7H8I9J0K1L2"
_FAKE_NPM = "npm_" + "A1B2C3D4E5F6G7H8I9J0K1L2"
_FAKE_AZURE_KEY = "AccountKey=" + "A" * 44


def test_secret_redactor_detects_and_redacts_enterprise_tokens() -> None:
    redactor = SecretRedactor()
    sample = (
        f"vault_tok = {_FAKE_HASHICORP}\n"
        f"npm_tok = {_FAKE_NPM}\n"
        f"conn = DefaultEndpointsProtocol=https;{_FAKE_AZURE_KEY};EndpointSuffix=core.windows.net\n"
    )
    assert redactor.contains_secret(sample) is True
    hits = redactor.scan_text(sample)
    assert len(hits) >= 3
    redacted_all = redactor.redact_text(sample)
    assert _FAKE_HASHICORP not in redacted_all
    assert _FAKE_NPM not in redacted_all
    assert _FAKE_AZURE_KEY not in redacted_all
    assert REDACTED in redacted_all


def test_scan_vault_secrets_reports_sarif_and_respects_exclusions(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    write_vault_config_cas(vault, {"excluded_folders": [".git", "Private"]}, expect_absent=False)
    (vault / "clean.md").write_text("# Clean\n\nNo credentials here.\n", encoding="utf-8")
    (vault / "leak.md").write_text(
        f"# Ops\n\ntoken: {_FAKE_HASHICORP}\n",
        encoding="utf-8",
    )
    private = vault / "Private"
    private.mkdir()
    (private / "ignored.md").write_text(f"npm = {_FAKE_NPM}\n", encoding="utf-8")

    report = scan_vault_secrets(vault)
    assert report.scanned_notes == 2
    assert report.finding_count >= 1
    assert all(item.rel_path == "leak.md" for item in report.findings)
    assert all(_FAKE_HASHICORP not in item.snippet for item in report.findings)

    sarif = report.to_sarif()
    assert sarif["$schema"] == SARIF_SCHEMA_URL
    assert sarif["version"] == "2.1.0"
    assert (
        sarif["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["region"]["startLine"]
        == 3
    )

    runner = CliRunner()
    sarif_res = runner.invoke(app, ["scan-secrets", "--vault", str(vault), "--format", "sarif"])
    assert sarif_res.exit_code == 1
    parsed_sarif = json.loads(sarif_res.stdout)
    assert parsed_sarif["runs"][0]["results"][0]["level"] == "error"

    (vault / "leak.md").write_text("# Ops\n\nReplaced safely.\n", encoding="utf-8")
    clean_res = runner.invoke(app, ["scan-secrets", "--vault", str(vault), "--format", "json"])
    assert clean_res.exit_code == 0, clean_res.output
    assert json.loads(clean_res.stdout)["finding_count"] == 0


def test_block_secret_writes_guard_enforced_by_settings_and_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    mem_dir = vault / "_memory" / "facts"
    mem_dir.mkdir(parents=True)

    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text("policy_version: 1\nblock_secret_writes: true\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()

    try:
        settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])
        assert settings.block_secret_writes is True
        writer = FilesystemVaultWriter(vault, settings)
        with pytest.raises(SecretWriteBlockedError, match="block_secret_writes"):
            asyncio.run(
                writer.write_note_atomic(
                    "_memory/facts/secret.md",
                    f"# Leak\n\ntoken: {_FAKE_HASHICORP}\n",
                    overwrite=False,
                    operation=OperationContext(
                        op="create", tool="remember", actor="test", parameters={}
                    ),
                )
            )
        assert not (mem_dir / "secret.md").exists()
    finally:
        reset_settings_cache()
