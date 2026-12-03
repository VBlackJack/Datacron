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


def test_scan_text_redacts_multiline_pem_with_inline_secret_bytes() -> None:
    redactor = SecretRedactor()
    pem = (
        "-----BEGIN PRIVATE KEY----- INLINE_KEY_MATERIAL_987654321\n"
        "MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKg=\n"
        "-----END PRIVATE KEY-----\n"
    )
    hits = redactor.scan_text(pem)
    assert hits
    for hit in hits:
        assert "INLINE_KEY_MATERIAL_987654321" not in hit.snippet
        assert REDACTED in hit.snippet


def test_scan_vault_secrets_and_quality_check_redact_secret_filenames(tmp_path: Path) -> None:
    from datacron.quality_check import run_quality_check

    vault = tmp_path / "vault"
    initialize_vault(vault)
    secret_name = f"notes-{_FAKE_HASHICORP}.md"
    (vault / secret_name).write_text(f"# Leak\n\ntoken: {_FAKE_NPM}\n", encoding="utf-8")
    (vault / "linker.md").write_text(
        f"# Linker\n\nSee [[{secret_name}]] and [[missing-{_FAKE_HASHICORP}]].\n",
        encoding="utf-8",
    )

    scan_rep = scan_vault_secrets(vault)
    assert all(_FAKE_HASHICORP not in item.rel_path for item in scan_rep.findings)
    assert all(_FAKE_NPM not in item.snippet for item in scan_rep.findings)

    qc = run_quality_check(vault, fail_on_secrets=True, fail_on_broken_links=True)
    serialized = json.dumps(qc.to_sarif())
    assert _FAKE_HASHICORP not in serialized
    assert _FAKE_NPM not in serialized


def test_block_secret_writes_enforced_in_apply_organization_manifest(tmp_path: Path) -> None:
    from datacron.core.hashing import sha256_bytes
    from datacron.core.scope import SingleTenantVaultScope
    from datacron.organization.manifest import (
        load_organization_bundle,
        validate_organization_bundle,
    )

    vault = tmp_path / "vault"
    initialize_vault(vault)
    (vault / "_memory").mkdir(parents=True, exist_ok=True)
    vault_yaml = (
        b"schema_version: 1\n"
        b"history_mode: full\n"
        b"organization:\n"
        b"  scope: _memory\n"
        b"  rules:\n"
        b"    - tag: memory/fact\n"
        b"      folder: _memory/facts\n"
        b"      naming: kebab-case\n"
    )
    (vault / ".datacron" / "VAULT.yaml").write_bytes(vault_yaml)
    note_id = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    raw_bytes = (
        f"---\nid: {note_id}\ntitle: Leak\ntags:\n  - memory/fact\n---\n\n"
        f"# Leak\n\ntoken: {_FAKE_HASHICORP}\n"
    ).encode()
    payload_sha = sha256_bytes(raw_bytes)
    bundle_dir = tmp_path / "bundle"
    payloads_dir = bundle_dir / "payloads"
    payloads_dir.mkdir(parents=True)
    (payloads_dir / f"{payload_sha}.md").write_bytes(raw_bytes)
    manifest_data = {
        "schema": "organization-apply-v1",
        "operations": [
            {
                "kind": "create_exact",
                "target": "_memory/facts/secret-batch.md",
                "payload_sha256": payload_sha,
                "result": {"id": note_id, "aliases": []},
            }
        ],
    }
    manifest_path = bundle_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest_data), encoding="utf-8")

    settings = Settings(
        vault_root=vault,
        read_paths=[vault],
        write_paths=[vault / "_memory"],
        block_secret_writes=True,
    )
    scope = SingleTenantVaultScope(vault, settings)
    loaded = load_organization_bundle(manifest_path, vault_root=vault)
    validated = validate_organization_bundle(loaded, vault_root=vault, scope=scope)
    writer = FilesystemVaultWriter(vault, settings)

    with pytest.raises(SecretWriteBlockedError, match="block_secret_writes"):
        asyncio.run(
            writer.apply_organization_manifest(
                validated,
                confirmation_token="d" * 64,
                projected_report_sha256="e" * 64,
                precommit_validator=lambda: None,
                operation=OperationContext(
                    op="apply_manifest",
                    tool="apply_organization_manifest",
                    actor="test",
                    parameters={},
                ),
            )
        )
    assert not (vault / "_memory" / "facts" / "secret-batch.md").exists()


def test_secret_redactor_markdown_yaml_boundaries_pem_and_sarif_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datacron.quality_check import run_quality_check
    from datacron.secret_scan import sarif_uri

    redactor = SecretRedactor()
    assert REDACTED in redactor.redact_text("**Password:** supersecretvalue99")
    yaml_block = "password: |\n  supersecretvalue99\n"
    assert "supersecretvalue99" not in redactor.redact_text(yaml_block)
    assert redactor.contains_secret("password: [REDACTED]") is False
    assert REDACTED in redactor.redact_text(f"tok-{_FAKE_NPM}")
    assert sarif_uri("sub\\my note #1.md") == "sub/my%20note%20%231.md"

    opt = SecretRedactor(custom_patterns=(r"token=(?P<secret>abc)|plain_tag",))
    out = opt.redact_text("plain_tag token=abc")
    assert out == "[REDACTED] token=[REDACTED]"

    vault = tmp_path / "broken-vault"
    initialize_vault(vault)
    (vault / ".datacron" / "VAULT.yaml").write_text(
        "organization:\n  scope: _memory\n  rules:\n    - tag: kind/fact\n"
        "      folder: _memory\n      review_after_days: 30\n",
        encoding="utf-8",
    )
    bad_note = vault / "_memory" / "broken note.md"
    bad_note.parent.mkdir(parents=True, exist_ok=True)
    bad_note.write_bytes(b"\xff\xfe# Body\n")
    qc_corrupt = run_quality_check(vault)
    assert qc_corrupt.passed is False
    assert "scan_errors" in qc_corrupt.failed_gates
    assert any(
        "broken%20note.md" in r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        for r in qc_corrupt.to_sarif()["runs"][0]["results"]
    )

    from typing import Any

    real_open: Any = Path.open

    def _deny_md_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.suffix == ".md":
            raise OSError("denied")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _deny_md_open)
    rep = scan_vault_secrets(vault)
    assert rep.scan_errors
    assert any(r["ruleId"] == "datacron/scan-error" for r in rep.to_sarif()["runs"][0]["results"])
