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
"""Regression tests for 2026-12-12 audit Lot 1 (Dual-Vault, locks, and core safety)."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
import yaml

from datacron.bootstrap import initialize_vault
from datacron.config_contract import (
    ConfigValidationError,
    read_vault_config_snapshot,
    write_vault_config_cas,
)
from datacron.core.batch_transaction import OrganizationBatchTransaction
from datacron.core.config import OrganizationConfig, Settings, VaultConfig
from datacron.core.durability import (
    IDENTITY_LOCK_KEY,
    VAULT_CONFIG_LOCK_KEY,
    VaultLockBusyError,
    hold_advisory_lock,
)
from datacron.core.frontmatter import (
    FrontmatterError,
    assert_unique_yaml_mapping_keys,
    strict_frontmatter_block,
)
from datacron.core.manifest_types import parse_organization_note_strict
from datacron.core.models import ChunkType
from datacron.core.operation_log import OperationJournal
from datacron.core.paths import (
    PathConfinementError,
    assert_creatable_vault_rel_path,
    assert_vault_rel_path,
)
from datacron.core.policy import SystemPolicyError, load_system_policy
from datacron.core.scope import SingleTenantVaultScope
from datacron.core.vault import FilesystemVaultReader, JsonIdStore
from datacron.indexing.wikilinks import extract_wikilink_targets
from datacron.organization.manifest import _collect_admitted_note_paths
from datacron.organization.planner import DeviationKind, plan_organization, snapshot_note
from datacron.quality_check import run_quality_check
from datacron.secret_scan import scan_vault_secrets

_SHORT_TIMEOUT = 0.2
_FAKE_SECRET = "hvs." + "Z9Y8X7W6V5U4T3S2R1Q0P9O8"


def test_dual_vault_runbooks_routing_in_planner_and_batch_transaction(tmp_path: Path) -> None:
    """P1-01: _runbooks routes to memory_root in planner and OrganizationBatchTransaction."""
    docs_root = tmp_path / "docs"
    mem_root = tmp_path / "memory"
    docs_root.mkdir()
    mem_root.mkdir()
    initialize_vault(docs_root, memory_root=mem_root)
    runbook_dir = mem_root / "_runbooks" / "ops"
    runbook_dir.mkdir(parents=True)
    note_path = runbook_dir / "2026-12-12-entry.md"
    note_path.write_text(
        "---\nid: 01J5S0C0000000000000000001\ntags:\n  - runbook/ops\n---\n# Entry\n",
        encoding="utf-8",
    )
    settings = Settings(
        vault_root=docs_root,
        memory_root=mem_root,
        read_paths=[docs_root, mem_root],
        write_paths=[mem_root / "_runbooks"],
    )
    cfg = VaultConfig(
        organization=OrganizationConfig.model_validate(
            {
                "scope": "_runbooks",
                "rules": [{"tag": "runbook/ops", "folder": "_runbooks/ops"}],
            }
        )
    )
    plan = plan_organization(docs_root, cfg, settings=settings)
    assert plan.scope == "_runbooks"
    assert plan.scanned == 1
    assert plan.governed == 1

    journal = OperationJournal(mem_root, retention_days=30, history_mode="full")
    tx = OrganizationBatchTransaction(
        docs_root,
        journal,
        write_paths=[mem_root / "_runbooks"],
        memory_root=mem_root,
    )
    assert tx._root_for_rel_path("_runbooks/ops/2026-12-12-entry.md") == mem_root.resolve()
    assert tx._relative_path(note_path.resolve()) == "_runbooks/ops/2026-12-12-entry.md"


def test_manifest_inventory_skips_masked_extra_read_vault_in_docs_root(tmp_path: Path) -> None:
    """P1-01: masked folder in docs_root does not abort manifest inventory collection."""
    docs_root = tmp_path / "docs"
    ext_root = tmp_path / "external"
    (docs_root / "shared").mkdir(parents=True)
    ext_root.mkdir()
    (docs_root / "shared" / "same.md").write_text("# Masked\n", encoding="utf-8")
    (ext_root / "same.md").write_text("# Mounted\n", encoding="utf-8")
    (docs_root / "local.md").write_text("# Local\n", encoding="utf-8")

    settings = Settings(
        vault_root=docs_root,
        extra_read_vaults={"shared": ext_root},
        read_paths=[docs_root, ext_root],
    )
    scope = SingleTenantVaultScope(docs_root, settings)
    collected = _collect_admitted_note_paths(docs_root.resolve(), scope)
    assert collected == (docs_root.resolve() / "local.md", ext_root.resolve() / "same.md")


def test_initialize_vault_force_honors_vault_config_lock_and_json_id_store_locks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-01: initialize_vault(force=True) respects vault-config lock; JsonIdStore locks sidecar."""
    import datacron.bootstrap as bootstrap_mod

    vault = tmp_path / "vault"
    initialize_vault(vault)
    sidecar = vault.resolve() / ".datacron"
    assert not (sidecar / "locks").exists()

    monkeypatch.setattr(bootstrap_mod, "DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS", _SHORT_TIMEOUT)
    with (
        hold_advisory_lock(sidecar, key=VAULT_CONFIG_LOCK_KEY, timeout_seconds=_SHORT_TIMEOUT),
        pytest.raises(VaultLockBusyError),
    ):
        initialize_vault(vault, force=True)

    store = JsonIdStore(sidecar / "ulids.json", lock_timeout_seconds=_SHORT_TIMEOUT)
    with hold_advisory_lock(sidecar, key=IDENTITY_LOCK_KEY, timeout_seconds=_SHORT_TIMEOUT):
        # A busy identity lock never fails a read-driven set: the mapping stays
        # pending and is flushed once the lock is free.
        asyncio.run(store.set("note.md", "01J5S0C0000000000000000001"))
    assert not (sidecar / "ulids.json").exists()


def test_config_contract_and_policy_redact_offending_values(tmp_path: Path) -> None:
    """P2-02: config_contract and policy errors omit raw offending YAML/input values."""
    vault = tmp_path / "vault"
    initialize_vault(vault)
    cfg_path = vault / ".datacron" / "VAULT.yaml"
    cfg_path.write_text(f"history_mode: {_FAKE_SECRET}\n", encoding="utf-8")

    snap = read_vault_config_snapshot(vault)
    assert snap.valid is False
    assert all(_FAKE_SECRET not in err for err in snap.errors)

    initialize_vault(vault, force=True)
    with pytest.raises(ConfigValidationError) as exc_info:
        write_vault_config_cas(vault, {"history_mode": _FAKE_SECRET})
    assert _FAKE_SECRET not in str(exc_info.value)

    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(f"policy_version: 1\nrogue_secret: {_FAKE_SECRET}\n", encoding="utf-8")
    with pytest.raises(SystemPolicyError) as policy_exc:
        load_system_policy(policy_path)
    assert _FAKE_SECRET not in str(policy_exc.value)


def test_four_hyphen_frontmatter_fences_enforce_duplicate_key_and_wikilink_rules() -> None:
    """P2-03: 4+ hyphen frontmatter fences do not bypass duplicate-key or wikilink guards."""
    payload = "----\nid: 01J5S0C0000000000000000001\ntags:\n  - a\ntags:\n  - b\n----\n# Body\n"
    block = strict_frontmatter_block(payload)
    assert block is not None
    with pytest.raises(yaml.YAMLError, match="duplicate"):
        assert_unique_yaml_mapping_keys(block)
    with pytest.raises(FrontmatterError, match="duplicate"):
        parse_organization_note_strict(payload)

    targets = extract_wikilink_targets(
        "----\nlink: '[[HiddenInFrontmatter]]'\n----\nVisible [[RealTarget]]\n",
        ChunkType.NARRATIVE,
    )
    assert targets == ["RealTarget"]


def test_reserved_names_hardlinks_and_nfd_extra_mount_masking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-04: Win32 reserved names, hardlinked notes, and NFD extra_read_vaults masking."""
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(PathConfinementError, match="reserved device name"):
        assert_creatable_vault_rel_path("notes/CON.md")
    with pytest.raises(PathConfinementError, match="reserved device name"):
        assert_creatable_vault_rel_path("com1.txt.md")
    # Existing notes with such names stay readable: only creation is refused.
    assert assert_vault_rel_path("notes/CON.md") == "notes/CON.md"

    vault = tmp_path / "vault"
    vault.mkdir()
    outside = tmp_path / "outside-secret.md"
    outside.write_text("# Secret\n", encoding="utf-8")
    hardlinked = vault / "linked.md"
    try:
        os.link(outside, hardlinked)
    except OSError:
        pytest.skip("hardlinks unsupported on this filesystem")

    settings = Settings(vault_root=vault, read_paths=[vault])
    scope = SingleTenantVaultScope(vault, settings)
    assert scope.authorize_note_rel_path("linked.md") == hardlinked.resolve()
    reader = FilesystemVaultReader(vault, read_only=True, settings=settings)
    assert "linked.md" in asyncio.run(reader.stat_notes())

    nfd_name = "Cafe\u0301"
    nfc_name = "Caf\u00e9"
    ext = tmp_path / "mounted"
    ext.mkdir()
    (ext / "doc.md").write_text("# Mounted\n", encoding="utf-8")
    masked_dir = vault / nfd_name
    masked_dir.mkdir(exist_ok=True)
    (masked_dir / "hidden.md").write_text("# Hidden\n", encoding="utf-8")
    mount_settings = Settings(
        vault_root=vault,
        extra_read_vaults={nfc_name: ext},
        read_paths=[vault, ext],
    )
    mount_reader = FilesystemVaultReader(vault, read_only=True, settings=mount_settings)
    listed = asyncio.run(mount_reader.stat_notes())
    assert f"{nfc_name}/doc.md" in listed
    assert not any(key.endswith("hidden.md") for key in listed)


def test_secret_scan_and_quality_check_default_exclusions_and_malformed_vault_yaml(
    tmp_path: Path,
) -> None:
    """P2-05: the scan never covers less than before; malformed VAULT.yaml is reported."""
    bare = tmp_path / "bare"
    (bare / "_trash").mkdir(parents=True)
    (bare / "_trash" / "trashed.md").write_text(
        f"# Trash\n\ntoken: {_FAKE_SECRET}\n",
        encoding="utf-8",
    )
    (bare / "ok.md").write_text("# Clean\n\nAll good.\n", encoding="utf-8")
    bare_scan = scan_vault_secrets(bare)
    assert bare_scan.finding_count == 2  # one note, two rules
    assert bare_scan.scan_errors == ()
    bare_qc = run_quality_check(bare, fail_on_secrets=True)
    assert bare_qc.passed is False
    assert bare_qc.failed_gates == ("secrets",)
    assert bare_qc.secret_count == 2
    assert bare_qc.scan_error_count == 0

    corrupt = tmp_path / "corrupt"
    initialize_vault(corrupt)
    (corrupt / "Private").mkdir()
    (corrupt / "Private" / "secret.md").write_text(
        f"# Private\n\ntoken: {_FAKE_SECRET}\n",
        encoding="utf-8",
    )
    (corrupt / ".datacron" / "VAULT.yaml").write_text(":::broken yaml\n", encoding="utf-8")

    corrupt_scan = scan_vault_secrets(corrupt)
    assert corrupt_scan.scanned_notes == 1
    assert corrupt_scan.finding_count == 2
    assert corrupt_scan.scan_errors == (".datacron/VAULT.yaml",)

    corrupt_qc = run_quality_check(corrupt, fail_on_secrets=True)
    assert corrupt_qc.passed is False
    assert corrupt_qc.failed_gates == ("secrets", "scan_errors")
    assert corrupt_qc.secret_count == 2
    assert corrupt_qc.scan_error_count == 1
    assert corrupt_qc.finding_count == 3
    assert any("Private" in f.rel_path for f in corrupt_qc.findings)


def test_planner_nested_four_backtick_and_inline_fences_are_balanced() -> None:
    """P2-13: 4-backtick outer fence containing 3-backtick block is balanced."""
    nested_body = "````markdown\nExample:\n```python\nx = 1\n```\n````\nInline ```code``` span.\n"
    snap = snapshot_note("_memory/facts/2026-12-12-test.md", len(nested_body), {}, nested_body)
    assert snap.fence_lines == 2
    assert snap.fence_balanced is True

    unclosed_four = "````markdown\n```python\nx = 1\n```\n"
    unclosed_snap = snapshot_note(
        "_memory/facts/2026-12-12-open.md",
        len(unclosed_four),
        {},
        unclosed_four,
    )
    assert unclosed_snap.fence_balanced is False
    assert DeviationKind.UNBALANCED_FENCE.value == "UNBALANCED_FENCE"
