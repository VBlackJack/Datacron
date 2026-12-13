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
"""Regression tests for 2026-12-12 audit Lot 2 (setup, migration, installers, policy)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.cli import app
from datacron.core.config import Settings
from datacron.core.policy import EnterprisePolicy
from datacron.eval.baseline import baseline_path, eval_config_hash
from datacron.eval.transport import _normalize_recall_payload, _server_parameters
from datacron.installers.env_merge import (
    ENV_DURABILITY,
    ENV_MEMORY_ROOT,
    ENV_RUNBOOK_VAULT,
    ENV_TOOL_PROFILE,
    ENV_VAULT_ROOT,
    ENV_WRITE_PATHS,
    merge_server_env,
)
from datacron.installers.foreign_files import replace_foreign_file
from datacron.installers.mcp_clients import CURSOR
from datacron.installers.protocol import install_memory_protocol
from datacron.migration import MigrationResult
from datacron.setup_wizard import (
    CLIENT_ALL,
    INSTALL_SCOPE_USER,
    SetupPlan,
    existing_client_durability,
    existing_client_settings,
    run_setup,
)

_RUNNER = CliRunner()


def _write_cursor_config(home: Path, env: dict[str, str]) -> Path:
    cfg = home / ".cursor" / "mcp.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "datacron": {
                        "command": "datacron-mcp",
                        "args": [],
                        "env": env,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return cfg


def _read_cursor_env(cfg: Path) -> dict[str, str]:
    data = json.loads(cfg.read_text(encoding="utf-8"))
    env = data["mcpServers"]["datacron"]["env"]
    assert isinstance(env, dict)
    return {str(k): str(v) for k, v in env.items()}


def test_strict_durability_preserved_while_fresh_install_defaults_best_effort(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-02: SetupPlan defaults preserve strict durability; fresh entries get best-effort."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    vault = tmp_path / "vault"
    vault.mkdir()
    (home / ".cursor").mkdir(parents=True)

    fresh_res = asyncio.run(
        run_setup(
            SetupPlan(
                vault_path=vault,
                client=CURSOR,
                install_scope=INSTALL_SCOPE_USER,
                build_index=False,
            )
        )
    )
    cfg = home / ".cursor" / "mcp.json"
    assert fresh_res.durability == "best-effort"
    assert _read_cursor_env(cfg)[ENV_DURABILITY] == "best-effort"

    _write_cursor_config(
        home,
        {
            ENV_VAULT_ROOT: str(vault.resolve()),
            "DATACRON_READ_PATHS": str(vault.resolve()),
            ENV_DURABILITY: "strict",
        },
    )
    assert existing_client_durability(vault, CURSOR, INSTALL_SCOPE_USER) == "strict"

    rerun = asyncio.run(
        run_setup(
            SetupPlan(
                vault_path=vault,
                client=CURSOR,
                install_scope=INSTALL_SCOPE_USER,
                build_index=False,
            )
        )
    )
    assert rerun.durability == "strict"
    assert _read_cursor_env(cfg)[ENV_DURABILITY] == "strict"


def test_corrupt_client_config_does_not_hide_healthy_client_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-03: One malformed client config is isolated from healthy client entries."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    vault = tmp_path / "docs"
    memory = tmp_path / "memory"
    vault.mkdir()
    memory.mkdir()

    _write_cursor_config(
        home,
        {
            ENV_VAULT_ROOT: str(vault.resolve()),
            ENV_MEMORY_ROOT: str(memory.resolve()),
            "DATACRON_READ_PATHS": os.pathsep.join([str(vault.resolve()), str(memory.resolve())]),
            ENV_WRITE_PATHS: str((memory / "_memory").resolve()),
        },
    )
    broken = home / ".gemini" / "settings.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{not valid json", encoding="utf-8")

    found = existing_client_settings(vault, CLIENT_ALL, INSTALL_SCOPE_USER)
    assert found == (True, False)


def test_replace_foreign_file_detects_concurrent_edit(tmp_path: Path) -> None:
    """P2-06: expected_bytes / expect_absent guard rejects concurrent edits."""
    target = tmp_path / "mcp.json"
    target.write_bytes(b'{"a": 1}\n')
    with pytest.raises(RuntimeError, match="changed while Datacron"):
        replace_foreign_file(
            target,
            b'{"a": 2}\n',
            error=RuntimeError,
            expected_bytes=b'{"a": 0}\n',
        )
    with pytest.raises(RuntimeError, match="appeared while Datacron"):
        replace_foreign_file(
            target,
            b'{"a": 2}\n',
            error=RuntimeError,
            expect_absent=True,
        )


def test_merge_server_env_relocates_memory_write_and_runbook_paths(tmp_path: Path) -> None:
    """P2-10 / P2-11: Single<->Dual and Dual->Dual transitions rewrite _memory and _runbooks."""
    docs = (tmp_path / "docs").resolve()
    mem1 = (tmp_path / "mem1").resolve()
    mem2 = (tmp_path / "mem2").resolve()

    # Single -> Dual
    to_dual = merge_server_env(
        {
            ENV_VAULT_ROOT: str(docs),
            ENV_WRITE_PATHS: os.pathsep.join([str(docs / "_memory"), str(docs / "_drafts")]),
            ENV_RUNBOOK_VAULT: str(docs / "_runbooks"),
        },
        {
            ENV_VAULT_ROOT: str(docs),
            ENV_MEMORY_ROOT: str(mem1),
            "DATACRON_READ_PATHS": os.pathsep.join([str(docs), str(mem1)]),
        },
    )
    assert to_dual[ENV_WRITE_PATHS] == os.pathsep.join(
        [str(mem1 / "_memory"), str(docs / "_drafts")]
    )
    assert to_dual[ENV_RUNBOOK_VAULT] == str(mem1 / "_runbooks")

    # Dual(mem1) -> Dual(mem2)
    to_mem2 = merge_server_env(
        to_dual,
        {
            ENV_VAULT_ROOT: str(docs),
            ENV_MEMORY_ROOT: str(mem2),
            "DATACRON_READ_PATHS": os.pathsep.join([str(docs), str(mem2)]),
        },
    )
    assert to_mem2[ENV_WRITE_PATHS] == os.pathsep.join(
        [str(mem2 / "_memory"), str(docs / "_drafts")]
    )
    assert to_mem2[ENV_RUNBOOK_VAULT] == str(mem2 / "_runbooks")

    # Dual -> Single
    to_single = merge_server_env(
        to_mem2,
        {
            ENV_VAULT_ROOT: str(docs),
            "DATACRON_READ_PATHS": str(docs),
        },
        removed=(ENV_MEMORY_ROOT,),
    )
    assert to_single[ENV_WRITE_PATHS] == os.pathsep.join(
        [str(docs / "_memory"), str(docs / "_drafts")]
    )
    assert to_single[ENV_RUNBOOK_VAULT] == str(docs / "_runbooks")


def test_enterprise_policy_clamps_existing_tool_profile_and_mcp_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-07: Setup clamps forbidden existing tool_profile and mcp install enforces policy."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    vault = tmp_path / "vault"
    vault.mkdir()
    cfg = _write_cursor_config(
        home,
        {
            ENV_VAULT_ROOT: str(vault.resolve()),
            "DATACRON_READ_PATHS": str(vault.resolve()),
            ENV_TOOL_PROFILE: "full",
        },
    )
    policy = EnterprisePolicy(
        force_read_only=False,
        require_strict_durability=True,
        allowed_tool_profiles=("standard", "essential"),
    )
    monkeypatch.setattr(
        "datacron.setup_wizard.load_system_policy",
        lambda path=None: (tmp_path / "policy.yaml", policy),
    )
    res = asyncio.run(
        run_setup(
            SetupPlan(
                vault_path=vault,
                client=CURSOR,
                install_scope=INSTALL_SCOPE_USER,
                build_index=False,
            )
        )
    )
    assert _read_cursor_env(cfg)[ENV_TOOL_PROFILE] == "standard"
    assert _read_cursor_env(cfg)[ENV_DURABILITY] == "strict"
    assert res.warnings

    desktop_cfg = tmp_path / "claude_desktop_config.json"
    ro_policy = EnterprisePolicy(
        force_read_only=True,
        require_strict_durability=True,
        allowed_tool_profiles=("essential",),
    )
    monkeypatch.setattr(
        "datacron.cli.load_system_policy",
        lambda path=None: (tmp_path / "policy.yaml", ro_policy),
    )
    monkeypatch.setattr(
        "datacron.core.config.load_system_policy",
        lambda path=None: (tmp_path / "policy.yaml", ro_policy),
    )
    result = _RUNNER.invoke(
        app,
        [
            "mcp",
            "install",
            "--client",
            "claude-desktop",
            "--vault",
            str(vault),
            "--config-path",
            str(desktop_cfg),
        ],
    )
    assert result.exit_code == 0, result.output
    written = json.loads(desktop_cfg.read_text(encoding="utf-8"))["mcpServers"]["datacron"]["env"]
    assert written["DATACRON_READ_ONLY"] == "true"
    assert written[ENV_DURABILITY] == "strict"
    assert written[ENV_TOOL_PROFILE] == "essential"


def test_eval_dual_vault_baseline_and_transport_env_and_recall_adapter(tmp_path: Path) -> None:
    """P2-07: eval honors Dual-Vault sidecar, extra mounts, and essential recall adapter."""
    docs = tmp_path / "docs"
    mem = tmp_path / "mem"
    ext = tmp_path / "ext"
    docs.mkdir()
    mem.mkdir()
    ext.mkdir()
    settings = Settings(
        vault_root=docs,
        memory_root=mem,
        extra_read_vaults={"ref": ext},
        read_paths=[docs, mem, ext],
        tool_profile="essential",
    )
    assert baseline_path(docs, settings=settings).is_relative_to(mem / ".datacron")
    params = _server_parameters(docs, settings)
    assert params.env is not None
    assert params.env["DATACRON_MEMORY_ROOT"] == str(mem)
    assert params.env["DATACRON_TOOL_PROFILE"] == "essential"
    assert f"ref={ext}" in params.env["DATACRON_EXTRA_READ_VAULTS"]

    from datacron.core.config import VaultConfig

    h1 = eval_config_hash(settings, VaultConfig())
    h2 = eval_config_hash(settings.model_copy(update={"memory_root": None}), VaultConfig())
    assert h1 != h2

    adapted = _normalize_recall_payload({"results": [{"rel_path": "a.md", "title": "A"}]})
    assert adapted["results"][0]["note_rel_path"] == "a.md"


def test_cleanup_only_exits_nonzero_when_source_not_cleaned_and_cursor_manual_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-18: cleanup-only exits 1 with warnings on uncleaned source; Cursor gives manual help."""
    docs = tmp_path / "docs"
    mem = tmp_path / "mem"
    docs.mkdir()
    mem.mkdir()

    async def _fake_migrate(*_args: object, **_kwargs: object) -> MigrationResult:
        return MigrationResult(
            vault_path=docs,
            memory_vault_path=mem,
            copied_sidecar_files=0,
            copied_memory_files=0,
            verified_files=0,
            indexed_notes=0,
            indexed_chunks=0,
            source_cleaned=False,
            warnings=["source still in use"],
        )

    monkeypatch.setattr("datacron.migration.migrate_vault_to_dual", _fake_migrate)
    res = _RUNNER.invoke(
        app,
        ["migrate-memory", "--vault", str(docs), "--memory-vault", str(mem), "--cleanup-only"],
    )
    assert res.exit_code == 1
    assert "source still in use" in res.output

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    legacy = home / ".cursorrules"
    legacy.write_text("<!-- datacron:protocol:begin -->\nonly opening marker\n", encoding="utf-8")
    outcomes = install_memory_protocol(client=CURSOR)
    assert len(outcomes) == 1
    assert outcomes[0].successful is False
    assert outcomes[0].manual_instructions
