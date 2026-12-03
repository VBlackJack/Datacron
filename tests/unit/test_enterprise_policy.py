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
    EnterprisePolicy,
    SystemPolicyError,
    default_system_policy_path,
    load_system_policy,
    merge_policies,
)
from datacron.doctor import run_doctor
from datacron.glossary import GlossaryImportError, import_glossary
from datacron.mcp.server import build_app
from datacron.mcp.tools.runbook import runbook_capture_offered
from datacron.setup_wizard import SetupPlan, run_setup


def test_absent_default_policy_is_inert() -> None:
    path, policy = load_system_policy()
    if not path.exists():
        assert policy is None


@pytest.mark.usefixtures("real_default_system_policy_path")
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
        with pytest.raises(SystemPolicyError, match="catastrophic"):
            load_system_policy(redos_policy)
        monkeypatch.delenv(ENV_POLICY_FILE, raising=False)
        reset_settings_cache()
        runner = CliRunner()
        val_res = runner.invoke(app, ["policy", "validate", str(redos_policy), "--json"])
        assert val_res.exit_code != 0
        assert json.loads(val_res.stdout)["valid"] is False
    finally:
        reset_settings_cache()


@pytest.mark.usefixtures("real_default_system_policy_path")
def test_default_system_policy_path_ignores_windows_programdata_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    import datacron.core.policy as policy_mod

    monkeypatch.setattr(sys, "platform", "linux")
    assert policy_mod.default_system_policy_path() == Path("/etc/datacron/policy.yaml")

    monkeypatch.setattr(sys, "platform", "darwin")
    assert policy_mod.default_system_policy_path() == Path(
        "/Library/Application Support/Datacron/policy.yaml"
    )

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMDATA", r"C:\Temp\FakeProgramData")
    resolved = policy_mod.default_system_policy_path()
    assert "FakeProgramData" not in str(resolved)
    assert resolved.name == "policy.yaml"


def test_system_policy_merges_with_os_policy_and_rejects_linked_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import datacron.core.policy as policy_mod

    vault_parent = tmp_path / "roots"
    sub_root = vault_parent / "team"
    sub_root.mkdir(parents=True)

    os_policy = tmp_path / "os_policy.yaml"
    os_policy.write_text(
        "\n".join(
            [
                "policy_version: 1",
                "force_read_only: true",
                "required_redact_secrets: log",
                "allowed_tool_profiles: [essential, standard]",
                f"allowed_write_roots: [{vault_parent}]",
                'extra_secret_redaction_patterns: ["CORP-[0-9]{4}"]',
            ]
        ),
        encoding="utf-8",
    )
    env_policy = tmp_path / "env_policy.yaml"
    env_policy.write_text(
        "\n".join(
            [
                "policy_version: 1",
                "force_read_only: false",
                "required_redact_secrets: retrieval",
                "block_secret_writes: true",
                "allowed_tool_profiles: [standard]",
                f"allowed_write_roots: [{sub_root}]",
                'extra_secret_redaction_patterns: ["ORG-[0-9]{4}"]',
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(policy_mod, "default_system_policy_path", lambda: os_policy)
    monkeypatch.setenv(ENV_POLICY_FILE, str(env_policy))
    reset_settings_cache()
    try:
        _path, merged = load_system_policy()
        assert merged is not None
        assert merged.force_read_only is True
        assert merged.block_secret_writes is True
        assert merged.required_redact_secrets == "all"
        assert merged.allowed_tool_profiles == ("standard",)
        assert merged.allowed_write_roots == (sub_root.resolve(),)
        assert merged.extra_secret_redaction_patterns == ("CORP-[0-9]{4}", "ORG-[0-9]{4}")

        with pytest.raises(SystemPolicyError, match="Conflicting allowed_tool_profiles"):
            merge_policies(
                EnterprisePolicy(allowed_tool_profiles=("essential",)),
                EnterprisePolicy(allowed_tool_profiles=("standard",)),
            )
        with pytest.raises(SystemPolicyError, match="Conflicting allowed_write_roots"):
            merge_policies(
                EnterprisePolicy(allowed_write_roots=(tmp_path / "a",)),
                EnterprisePolicy(allowed_write_roots=(tmp_path / "b",)),
            )
    finally:
        reset_settings_cache()

    # Symlinked parent directory fails closed when os.lstat reports a symlink.
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    target_policy = real_dir / "policy.yaml"
    target_policy.write_text("policy_version: 1\n", encoding="utf-8")
    link_dir = tmp_path / "link_dir"
    try:
        link_dir.symlink_to(real_dir, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks require elevated privileges on this Windows host")
    with pytest.raises(SystemPolicyError, match="linked"):
        load_system_policy(link_dir / "policy.yaml")


def test_allowed_write_roots_disables_runbook_capture_outside_approved_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    mem_dir = vault / "_memory"
    mem_dir.mkdir(parents=True)
    initialize_vault(vault)
    (vault / ".datacron" / "VAULT.yaml").write_text(
        "\n".join(
            [
                "vault_id: 01J50000000000000000000001",
                "runbooks:",
                "  templates:",
                "    infra:",
                "      language: en",
                "      readme: README",
                "      observation_label: On site",
                "      roles:",
                "        troubleshooting:",
                "          stem: 50-troubleshooting",
                "          match: '^50-troubleshooting$'",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text(
        f"policy_version: 1\nallowed_write_roots:\n  - {mem_dir}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()
    try:
        settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[mem_dir])
        app_bundle = build_app(settings=settings, vault_root=vault)
        assert app_bundle.runbook_writer is None
        assert runbook_capture_offered(app_bundle) is False
    finally:
        reset_settings_cache()


def test_force_read_only_blocks_setup_glossary_and_cli_commands_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    vault = tmp_path / "vault"
    initialize_vault(vault)
    csv_file = tmp_path / "glossary.csv"
    csv_file.write_text("slo,service level objective\n", encoding="utf-8")

    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text("policy_version: 1\nforce_read_only: true\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()
    try:
        with pytest.raises(GlossaryImportError, match="read-only"):
            import_glossary(vault, csv_file)

        with pytest.raises(ValueError, match="read-only"):
            asyncio.run(run_setup(SetupPlan(vault_path=vault, enable_write=True, client="none")))
    finally:
        reset_settings_cache()

    bad_policy = tmp_path / "bad.yaml"
    bad_policy.write_text("unknown_field: 1\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(bad_policy))
    reset_settings_cache()
    try:
        runner = CliRunner()
        for args in (
            ["stats", "--vault", str(vault)],
            ["scan-secrets", "--vault", str(vault)],
            ["check", "--vault", str(vault)],
            ["audit", "export", "--vault", str(vault)],
        ):
            res = runner.invoke(app, args)
            assert res.exit_code != 0
            assert "Traceback" not in res.output
    finally:
        reset_settings_cache()


def test_enterprise_policy_validation_and_loader_edge_cases(tmp_path: Path) -> None:
    from types import SimpleNamespace

    import datacron.core.policy as policy_mod

    # Reparse tag stat classification (Windows link vs cloud placeholder)
    assert policy_mod._is_link_stat(
        SimpleNamespace(st_mode=0, st_file_attributes=0x0400, st_reparse_tag=None)  # type: ignore[arg-type]
    )
    assert policy_mod._is_link_stat(
        SimpleNamespace(st_mode=0, st_file_attributes=0x0400, st_reparse_tag=0xA000000C)  # type: ignore[arg-type]
    )
    assert not policy_mod._is_link_stat(
        SimpleNamespace(st_mode=0, st_file_attributes=0x0400, st_reparse_tag=0x9000101A)  # type: ignore[arg-type]
    )

    for bad_payload in (
        {"policy_version": True},
        {"allowed_tool_profiles": 123},
        {"allowed_tool_profiles": [123]},
        {"allowed_tool_profiles": ["invalid-profile"]},
        {"allowed_write_roots": 123},
        {"allowed_write_roots": [""]},
        {"extra_secret_redaction_patterns": "not-a-list"},
        {"extra_secret_redaction_patterns": ["[unclosed"]},
    ):
        with pytest.raises(ValidationError):
            EnterprisePolicy.model_validate(bad_payload)

    summary = EnterprisePolicy(
        allowed_tool_profiles="essential",  # type: ignore[arg-type]
        allowed_write_roots=str(tmp_path),  # type: ignore[arg-type]
        extra_secret_redaction_patterns=("FOO-[0-9]+",),
        forbid_disable_secret_redaction=True,
        required_redact_secrets="all",
        require_strict_durability=True,
        block_secret_writes=True,
    ).enforced_summary()
    assert summary["allowed_tool_profiles"] == ["essential"]
    assert summary["extra_secret_redaction_pattern_count"] == 1

    assert (
        merge_policies(
            EnterprisePolicy(required_redact_secrets=None),
            EnterprisePolicy(required_redact_secrets="log"),
        ).required_redact_secrets
        == "log"
    )
    assert (
        merge_policies(
            EnterprisePolicy(required_redact_secrets="all"),
            EnterprisePolicy(required_redact_secrets="all"),
        ).required_redact_secrets
        == "all"
    )

    with pytest.raises(SystemPolicyError, match="regular file"):
        load_system_policy(tmp_path)

    non_dict = tmp_path / "list.yaml"
    non_dict.write_text("- item1\n", encoding="utf-8")
    with pytest.raises(SystemPolicyError, match="YAML mapping"):
        load_system_policy(non_dict)

    bad_utf8 = tmp_path / "bytes.yaml"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(SystemPolicyError, match="parse"):
        load_system_policy(bad_utf8)


@pytest.mark.usefixtures("real_default_system_policy_path")
def test_windows_system_drive_policy_ignores_spoofed_systemdrive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    import datacron.core.policy as policy_mod

    monkeypatch.setenv("SYSTEMDRIVE", "Z:")
    monkeypatch.setenv("PROGRAMDATA", "Z:\\SpoofedProgramData")
    if sys.platform == "win32":
        resolved = policy_mod.default_system_policy_path()
        assert not str(resolved).upper().startswith("Z:")


def test_settings_model_copy_reapplies_enterprise_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text(
        "policy_version: 1\nforce_read_only: true\nrequired_redact_secrets: all\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()
    try:
        base = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])
        copied = base.model_copy(
            update={"read_only": False, "redact_secrets": "off", "write_paths": [vault]}
        )
        assert copied.read_only is True
        assert copied.write_paths == []
        assert copied.redact_secrets == "all"
    finally:
        reset_settings_cache()


def test_vault_writer_repair_and_runbook_admit_enforce_scope_and_lexicals(
    tmp_path: Path,
) -> None:
    import asyncio
    import hashlib

    from datacron.core.config import RunbookRole, RunbooksConfig, RunbookTemplate
    from datacron.core.operation_log import OperationJournal, OperationRecord
    from datacron.core.paths import PathConfinementError
    from datacron.core.runbook_scope import RunbookScopeError, admit_runbook_write
    from datacron.core.vault_writer import FilesystemVaultWriter

    vault = tmp_path / "vault"
    initialize_vault(vault)
    (vault / "docs").mkdir()
    (vault / "docs" / "ro.md").write_text("# RO\n", encoding="utf-8")
    (vault / "_memory" / "facts").mkdir(parents=True)

    journal = OperationJournal(vault, retention_days=30, history_mode="full")
    journal.write_pending(
        OperationRecord(
            operation_id="01J6REP0000000000000000001",
            timestamp="2026-10-10T09:00:00+00:00",
            op="create",
            tool="create_note_ai",
            note_id="01J6REP0000000000000000002",
            rel_path="docs/ro.md",
            before_hash=None,
            after_hash="a" * 64,
            actor="alice",
            parameters={},
            history_stored=False,
        )
    )
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault / "_memory"])
    writer = FilesystemVaultWriter(vault, settings)
    disk_hash = hashlib.sha256((vault / "docs" / "ro.md").read_bytes()).hexdigest()
    with pytest.raises(PathConfinementError):
        asyncio.run(
            writer.repair_recovery(
                operation_id="01J6REP0000000000000000001",
                action="adopt-disk",
                expected_disk_hash=disk_hash,
                actor="cli",
            )
        )

    runbooks_cfg = RunbooksConfig(
        templates={
            "infra": RunbookTemplate(
                language="en",
                readme="README",
                observation_label="On site",
                roles={
                    "troubleshooting": RunbookRole(
                        stem="50-troubleshooting",
                        match=r"^50-troubleshooting$",
                    )
                },
            )
        }
    )
    with pytest.raises(RunbookScopeError, match="outside DATACRON_RUNBOOK_VAULT"):
        admit_runbook_write(
            "Ops/mail-runbook/../other.md",
            vault_root=vault,
            runbook_vault=vault / "Ops",
            runbooks=runbooks_cfg,
        )


def test_load_system_policy_rejects_duplicate_yaml_keys(tmp_path: Path) -> None:
    policy_file = tmp_path / "dup-policy.yaml"
    policy_file.write_text(
        "policy_version: 1\nforce_read_only: false\nforce_read_only: true\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemPolicyError, match="duplicate mapping key"):
        load_system_policy(policy_file)


def test_policy_secret_patterns_accept_colon_sets_and_refuse_posix_classes() -> None:
    pattern = r"password[:=]\s*(?P<secret>\S+)"
    accepted = EnterprisePolicy(extra_secret_redaction_patterns=(pattern,))
    assert accepted.extra_secret_redaction_patterns == (pattern,)
    with pytest.raises(ValidationError, match="unsupported regex syntax"):
        EnterprisePolicy(extra_secret_redaction_patterns=("[[:digit:]]+",))
