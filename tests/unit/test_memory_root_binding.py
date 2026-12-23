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
"""An environment memory root binds only to the vault it was configured for.

Regression tests for two incidents (2026-12-01 and 2026-12-06) where a
``DATACRON_MEMORY_ROOT`` exported without ``DATACRON_VAULT_ROOT`` attached to a vault
it was never configured for and had its ``.datacron/VAULT.yaml`` written. Every root
here is a fake temporary folder.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from datacron import cli as cli_module
from datacron import cli_support
from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.companion.api import run_companion_sync
from datacron.companion.folders import CompanionRefusalError
from datacron.config_contract import write_companion_profile_cas
from datacron.core.config import Settings, get_settings, reset_settings_cache
from datacron.core.paths import (
    effective_extra_read_vaults,
    effective_memory_root,
    sidecar_vault_config,
)
from datacron.i18n import t
from datacron.setup_wizard import CLIENT_NONE, SetupPlan, run_setup

ENV_MEMORY = "DATACRON_MEMORY_ROOT"
ENV_VAULT = "DATACRON_VAULT_ROOT"
ENV_EXTRA = "DATACRON_EXTRA_READ_VAULTS"
CONFIG_LOGGER = "datacron.core.config"


def _env_memory_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a fake initialized memory vault and export it as the environment memory root."""
    memory = tmp_path / "env-memory"
    initialize_vault(memory)
    monkeypatch.setenv(ENV_MEMORY, str(memory))
    reset_settings_cache()
    return memory


def _config_bytes(root: Path) -> bytes:
    return sidecar_vault_config(root).read_bytes()


class TestSettingsSources:
    def test_vault_root_kwarg_drops_the_environment_memory_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv(ENV_MEMORY, str(tmp_path / "env-memory"))
        with caplog.at_level(logging.WARNING, logger=CONFIG_LOGGER):
            settings = Settings(vault_root=tmp_path / "vault")
        assert settings.memory_root is None
        assert any("memory_root" in record.getMessage() for record in caplog.records)

    def test_vault_root_kwarg_drops_the_environment_extra_mounts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_EXTRA, f"docs={tmp_path / 'mount'}")
        assert Settings(vault_root=tmp_path / "vault").extra_read_vaults == {}

    def test_explicit_memory_root_is_kept(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_MEMORY, str(tmp_path / "env-memory"))
        kept = tmp_path / "mine"
        settings = Settings(vault_root=tmp_path / "vault", memory_root=kept)
        assert settings.vault_root == (tmp_path / "vault").resolve()
        assert settings.memory_root == kept.resolve()

    def test_environment_with_both_roots_keeps_both(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_VAULT, str(tmp_path / "vault"))
        monkeypatch.setenv(ENV_MEMORY, str(tmp_path / "env-memory"))
        reset_settings_cache()
        settings = get_settings()
        assert settings.vault_root == (tmp_path / "vault").resolve()
        assert settings.memory_root == (tmp_path / "env-memory").resolve()

    def test_environment_alone_still_loads_the_memory_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_MEMORY, str(tmp_path / "env-memory"))
        reset_settings_cache()
        assert get_settings().memory_root == (tmp_path / "env-memory").resolve()


class TestEffectiveRoots:
    def test_unset_vault_root_applies_to_no_vault(self, tmp_path: Path) -> None:
        settings = Settings(memory_root=tmp_path / "memory")
        assert settings.vault_root is None
        assert effective_memory_root(tmp_path / "other", settings=settings) is None

    def test_matching_vault_root_gets_the_memory_root(self, tmp_path: Path) -> None:
        settings = Settings(vault_root=tmp_path / "vault", memory_root=tmp_path / "memory")
        assert (
            effective_memory_root(tmp_path / "vault", settings=settings)
            == (tmp_path / "memory").resolve()
        )
        assert effective_memory_root(tmp_path / "other", settings=settings) is None

    def test_explicit_memory_root_argument_still_works(self, tmp_path: Path) -> None:
        settings = Settings()
        assert (
            effective_memory_root(
                tmp_path / "vault", memory_root=tmp_path / "memory", settings=settings
            )
            == (tmp_path / "memory").resolve()
        )

    def test_unset_vault_root_applies_no_extra_mounts(self, tmp_path: Path) -> None:
        settings = Settings(extra_read_vaults={"docs": tmp_path / "mount"})
        assert effective_extra_read_vaults(tmp_path / "vault", settings=settings) == {}
        bound = Settings(vault_root=tmp_path / "vault", extra_read_vaults={"docs": tmp_path / "m"})
        assert effective_extra_read_vaults(tmp_path / "vault", settings=bound) == {
            "docs": (tmp_path / "m").resolve()
        }


class TestIncidentRepros:
    def test_sidecar_of_a_plain_vault_ignores_the_environment_memory_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """2026-12-01: the sidecar of any vault pointed into the environment memory root."""
        memory = _env_memory_vault(tmp_path, monkeypatch)
        vault = tmp_path / "vault"
        config = sidecar_vault_config(vault)
        assert not config.resolve().is_relative_to(memory.resolve())

    def test_sidecar_with_code_built_settings_ignores_the_environment_memory_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """2026-12-06: Settings(vault_root=...) inherited the environment memory root."""
        memory = _env_memory_vault(tmp_path, monkeypatch)
        vault = tmp_path / "vault"
        config = sidecar_vault_config(vault, settings=Settings(vault_root=vault))
        assert not config.resolve().is_relative_to(memory.resolve())

    def test_initialize_vault_never_reads_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        monkeypatch.setenv(ENV_VAULT, str(tmp_path / "vault"))
        reset_settings_cache()
        before = _config_bytes(memory)
        result = initialize_vault(tmp_path / "vault", force=True)
        assert _config_bytes(memory) == before
        assert result.config_path.parent.parent == (tmp_path / "vault").resolve()

    def test_initialize_vault_honours_an_explicit_memory_root(self, tmp_path: Path) -> None:
        result = initialize_vault(tmp_path / "vault", memory_root=tmp_path / "memory")
        assert result.config_path == (tmp_path / "memory").resolve() / ".datacron" / "VAULT.yaml"


class TestInitCommand:
    def test_init_refuses_an_unbound_environment_memory_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        before = _config_bytes(memory)
        target = tmp_path / "other"
        result = CliRunner().invoke(app, ["init", str(target), "--force"])
        assert result.exit_code == 2
        assert (
            t("cli.error.init_with_unbound_env_memory", memory_root=memory.resolve())
            in (result.output.replace("\n", " "))
            or "DATACRON_MEMORY_ROOT" in result.output
        )
        assert _config_bytes(memory) == before
        assert not target.exists()

    def test_refusal_message_exists_in_both_languages(self, tmp_path: Path) -> None:
        for locale in ("en", "fr"):
            text = t("cli.error.init_with_unbound_env_memory", locale=locale, memory_root="M")
            assert "DATACRON_MEMORY_ROOT" in text
            assert "{" not in text
        assert (
            "supprimer"
            in t("cli.error.init_with_unbound_env_memory", locale="fr", memory_root="M").lower()
        )

    def test_init_of_the_memory_root_itself_is_allowed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        result = CliRunner().invoke(app, ["init", str(memory)])
        assert result.exit_code == 0, result.output

    def test_init_with_a_bound_vault_root_writes_the_memory_sidecar(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        memory = tmp_path / "env-memory"
        vault = tmp_path / "vault"
        monkeypatch.setenv(ENV_MEMORY, str(memory))
        monkeypatch.setenv(ENV_VAULT, str(vault))
        reset_settings_cache()
        result = CliRunner().invoke(app, ["init", str(vault)])
        assert result.exit_code == 0, result.output
        assert (memory / ".datacron" / "VAULT.yaml").is_file()
        assert not (vault / ".datacron" / "VAULT.yaml").exists()

    def test_init_without_environment_is_unchanged(self, tmp_path: Path) -> None:
        result = CliRunner().invoke(app, ["init", str(tmp_path / "plain")])
        assert result.exit_code == 0, result.output
        assert (tmp_path / "plain" / ".datacron" / "VAULT.yaml").is_file()


class TestSetupAndCompanion:
    def test_setup_with_another_memory_vault_leaves_the_environment_one_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env_memory = _env_memory_vault(tmp_path, monkeypatch)
        before = _config_bytes(env_memory)
        docs = tmp_path / "docs"
        chosen = tmp_path / "chosen-memory"
        asyncio.run(
            run_setup(
                SetupPlan(
                    vault_path=docs,
                    memory_vault_path=chosen,
                    client=CLIENT_NONE,
                    build_index=False,
                    force=True,
                )
            )
        )
        assert _config_bytes(env_memory) == before
        assert (chosen / ".datacron" / "VAULT.yaml").is_file()

    def test_companion_sync_initializes_the_profile_memory_vault(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env_memory = _env_memory_vault(tmp_path, monkeypatch)
        before = _config_bytes(env_memory)
        docs = tmp_path / "docs"
        docs.mkdir()
        chosen = tmp_path / "profile-memory"
        profile_path = tmp_path / "companion.json"
        write_companion_profile_cas(
            {"vault_path": str(docs), "memory_vault_path": str(chosen)},
            path=profile_path,
            expect_absent=True,
        )
        # A stored folder that is not there is never created by the index update.
        with pytest.raises(CompanionRefusalError) as refused:
            asyncio.run(run_companion_sync({"rebuild": False}, profile_path=profile_path))
        assert (refused.value.code, refused.value.field) == ("folder_missing", "memory_vault_path")
        assert not chosen.exists()
        assert _config_bytes(env_memory) == before

        chosen.mkdir()
        asyncio.run(run_companion_sync({"rebuild": False}, profile_path=profile_path))
        assert _config_bytes(env_memory) == before
        assert (chosen / ".datacron" / "VAULT.yaml").is_file()


class TestServeAndDiscovery:
    def test_mcp_serve_passes_bound_settings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env_memory = _env_memory_vault(tmp_path, monkeypatch)
        vault = tmp_path / "vault"
        vault.mkdir()
        captured: dict[str, Any] = {}

        async def fake_run_stdio(*, settings: Settings, vault_root: Path) -> None:
            captured["settings"] = settings
            captured["vault_root"] = vault_root

        monkeypatch.setattr("datacron.mcp.server.run_stdio", fake_run_stdio)
        result = CliRunner().invoke(app, ["mcp", "serve", "--vault", str(vault)])
        assert result.exit_code == 0, result.output
        bound = captured["settings"]
        assert bound.vault_root == vault.resolve()
        assert bound.memory_root == env_memory.resolve()
        assert captured["vault_root"] == vault.resolve()

    def test_discovery_from_the_current_folder_uses_the_environment_memory_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _env_memory_vault(tmp_path, monkeypatch)
        docs = tmp_path / "docs"
        docs.mkdir()
        monkeypatch.chdir(docs)
        found = cli_support.resolve_vault_root(None, get_settings())
        assert found == docs.resolve()


def _setup_args(vault: Path, *extra: str) -> list[str]:
    return ["setup", "--vault", str(vault), "--client", "none", "--no-index", "--yes", *extra]


class TestSetupWithInheritedMemoryRoot:
    def test_force_on_an_inherited_memory_root_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        before = _config_bytes(memory)
        result = CliRunner().invoke(app, _setup_args(tmp_path / "docs", "--force"))
        assert result.exit_code == 2
        assert "DATACRON_MEMORY_ROOT" in result.output
        assert _config_bytes(memory) == before

    def test_reset_on_an_inherited_memory_root_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        before = _config_bytes(memory)
        result = CliRunner().invoke(app, _setup_args(tmp_path / "docs", "--reset"))
        assert result.exit_code == 2
        assert _config_bytes(memory) == before

    def test_plain_setup_warns_about_the_inherited_memory_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        docs = tmp_path / "docs"
        result = CliRunner().invoke(app, _setup_args(docs))
        assert result.exit_code == 0, result.output
        expected = t(
            "cli.warning.env_memory_root_used", memory_root=memory.resolve(), vault=docs.resolve()
        )
        assert expected in result.output
        assert "DATACRON_VAULT_ROOT" in expected

    def test_self_contained_vault_is_refused_without_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        before = _config_bytes(memory)
        docs = tmp_path / "docs"
        initialize_vault(docs)
        result = CliRunner().invoke(app, _setup_args(docs))
        assert result.exit_code == 2
        assert "--single-vault" in result.output
        assert _config_bytes(memory) == before

    @pytest.mark.parametrize("extra", [(), ("--force",), ("--reset",)])
    def test_single_vault_flag_keeps_the_environment_memory_vault_out(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: tuple[str, ...]
    ) -> None:
        """An installer-shaped Single-Vault run is not bound to the environment memory root."""
        memory = _env_memory_vault(tmp_path, monkeypatch)
        before = _config_bytes(memory)
        docs = tmp_path / "docs"
        initialize_vault(docs)
        result = CliRunner().invoke(
            app,
            [*_setup_args(docs, "--single-vault", *extra), "--scope", "user"],
        )
        assert result.exit_code == 0, result.output
        assert _config_bytes(memory) == before
        assert (docs / ".datacron" / "VAULT.yaml").is_file()

    def test_single_vault_config_check_loads_the_vault_own_sidecar(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A broken VAULT.yaml in V must be seen even though M holds a valid one."""
        _env_memory_vault(tmp_path, monkeypatch)
        docs = tmp_path / "docs"
        initialize_vault(docs)
        sidecar_vault_config(docs).write_text("encoding: [unclosed\n", encoding="utf-8")
        monkeypatch.setenv(ENV_VAULT, str(docs))
        reset_settings_cache()
        plan = SetupPlan(vault_path=docs, client=CLIENT_NONE, build_index=False, single_vault=True)
        with pytest.raises(ValueError, match=r"VAULT\.yaml"):
            asyncio.run(run_setup(plan))

    def test_explicit_memory_vault_with_force_still_works(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        result = CliRunner().invoke(
            app, _setup_args(tmp_path / "docs", "--memory-vault", str(memory), "--force")
        )
        assert result.exit_code == 0, result.output

    def test_force_is_allowed_when_the_environment_names_the_vault(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _env_memory_vault(tmp_path, monkeypatch)
        docs = tmp_path / "docs"
        monkeypatch.setenv(ENV_VAULT, str(docs))
        reset_settings_cache()
        result = CliRunner().invoke(app, _setup_args(docs, "--force"))
        assert result.exit_code == 0, result.output

    @pytest.mark.parametrize("reset", [False, True])
    def test_single_vault_setup_targets_its_own_sidecar(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reset: bool
    ) -> None:
        """With both variables set, a single-vault run must not reach the memory vault."""
        memory = _env_memory_vault(tmp_path, monkeypatch)
        before = _config_bytes(memory)
        docs = tmp_path / "docs"
        monkeypatch.setenv(ENV_VAULT, str(docs))
        reset_settings_cache()
        asyncio.run(
            run_setup(
                SetupPlan(
                    vault_path=docs,
                    client=CLIENT_NONE,
                    build_index=False,
                    force=True,
                    reset=reset,
                    single_vault=True,
                )
            )
        )
        assert _config_bytes(memory) == before
        assert (docs / ".datacron" / "VAULT.yaml").is_file()


class TestDiscoveryAndMounts:
    def test_discovery_from_the_current_folder_warns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        docs = tmp_path / "docs"
        docs.mkdir()
        monkeypatch.chdir(docs)
        cli_support.resolve_vault_root(None, get_settings())
        assert str(memory.resolve()) in capsys.readouterr().err

    def test_mcp_entry_binds_like_mcp_serve(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env_memory = _env_memory_vault(tmp_path, monkeypatch)
        vault = tmp_path / "vault"
        vault.mkdir()
        monkeypatch.setenv(ENV_VAULT, str(vault))
        reset_settings_cache()
        captured: dict[str, Any] = {}

        async def fake_run_stdio(*, settings: Settings, vault_root: Path) -> None:
            captured["settings"] = settings

        monkeypatch.setattr("datacron.mcp.server.run_stdio", fake_run_stdio)
        cli_module.mcp_entry()
        assert captured["settings"].memory_root == env_memory.resolve()
        assert captured["settings"].read_paths

    def test_mcp_serve_refuses_a_self_contained_vault_when_only_memory_is_set(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _env_memory_vault(tmp_path, monkeypatch)
        vault = tmp_path / "vault"
        initialize_vault(vault)
        result = CliRunner().invoke(app, ["mcp", "serve", "--vault", str(vault)])
        assert result.exit_code == 2

    def test_extra_mounts_are_dropped_for_another_vault(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_VAULT, str(tmp_path / "env-vault"))
        monkeypatch.setenv(ENV_EXTRA, f"docs={tmp_path / 'mount'}")
        reset_settings_cache()
        other = tmp_path / "other"
        other.mkdir()
        bound = cli_support.settings_for_cli_vault(get_settings(), other)
        assert bound.extra_read_vaults == {}
        same = cli_support.settings_for_cli_vault(get_settings(), tmp_path / "env-vault")
        assert same.extra_read_vaults == {"docs": (tmp_path / "mount").resolve()}


class TestWarningsForOtherVaults:
    def test_dropped_mounts_are_named(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv(ENV_VAULT, str(tmp_path / "env-vault"))
        monkeypatch.setenv(ENV_EXTRA, f"docs={tmp_path / 'mount'}")
        reset_settings_cache()
        other = tmp_path / "other"
        other.mkdir()
        cli_support.settings_for_cli_vault(get_settings(), other)
        err = capsys.readouterr().err
        assert "DATACRON_EXTRA_READ_VAULTS" in err
        assert "docs=" in err

    def test_no_warning_when_the_vault_is_the_memory_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        memory = _env_memory_vault(tmp_path, monkeypatch)
        cli_support.settings_for_cli_vault(get_settings(), memory, explicit_vault=True)
        assert capsys.readouterr().err == ""
