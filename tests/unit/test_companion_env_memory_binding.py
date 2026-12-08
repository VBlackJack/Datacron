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
"""The Companion applies DATACRON_MEMORY_ROOT only to the vault DATACRON_VAULT_ROOT names."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from datacron.bootstrap import initialize_vault
from datacron.companion.api import (
    _build_runtime_settings,
    companion_i18n_bundle,
    get_companion_state,
    run_companion_sync,
)
from datacron.companion.ui import render_companion_html
from datacron.config_contract import CompanionProfile, write_companion_profile_cas
from datacron.core.config import reset_settings_cache

ENV_VAULT = "DATACRON_VAULT_ROOT"
ENV_MEMORY = "DATACRON_MEMORY_ROOT"


def _dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    docs = tmp_path / "docs"
    docs.mkdir()
    memory = tmp_path / "env-memory"
    memory.mkdir()
    monkeypatch.setenv(ENV_MEMORY, str(memory))
    reset_settings_cache()
    return docs, memory


def _state(profile: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas(profile, path=profile_path, expect_absent=True)
    return asyncio.run(get_companion_state(profile_path))


def test_memory_env_without_vault_env_is_not_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory = _dirs(tmp_path, monkeypatch)
    _root, settings = _build_runtime_settings(CompanionProfile(vault_path=str(docs)))
    assert settings.memory_root is None
    readiness = _state({"vault_path": str(docs)}, tmp_path)["readiness"]
    assert readiness["vault_mode"] == "single"
    assert readiness["memory_root"] is None
    assert readiness["memory_source"] != "environment"
    assert readiness["memory_env_unused_root"] == str(memory.resolve())


def test_memory_env_applies_when_the_environment_vault_is_the_profile_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory = _dirs(tmp_path, monkeypatch)
    monkeypatch.setenv(ENV_VAULT, str(docs))
    reset_settings_cache()
    readiness = _state({"vault_path": str(docs)}, tmp_path)["readiness"]
    assert readiness["vault_mode"] == "dual"
    assert readiness["memory_source"] == "environment"
    assert readiness["memory_root"] == str(memory.resolve())
    assert readiness["memory_env_unused_root"] is None


def test_memory_env_is_not_applied_to_another_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory = _dirs(tmp_path, monkeypatch)
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv(ENV_VAULT, str(other))
    reset_settings_cache()
    readiness = _state({"vault_path": str(docs)}, tmp_path)["readiness"]
    assert readiness["vault_mode"] == "single"
    assert readiness["memory_root"] is None
    assert readiness["memory_env_unused_root"] == str(memory.resolve())


@pytest.mark.parametrize("env_vault_is_profile_vault", [False, True])
def test_profile_memory_vault_wins_over_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_vault_is_profile_vault: bool
) -> None:
    docs, _memory = _dirs(tmp_path, monkeypatch)
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    if env_vault_is_profile_vault:
        monkeypatch.setenv(ENV_VAULT, str(docs))
        reset_settings_cache()
    readiness = _state({"vault_path": str(docs), "memory_vault_path": str(chosen)}, tmp_path)[
        "readiness"
    ]
    assert readiness["vault_mode"] == "dual"
    assert readiness["memory_source"] == "profile"
    assert readiness["memory_root"] == str(chosen.resolve())
    assert readiness["memory_env_unused_root"] is None


def test_sync_leaves_the_unapplied_environment_memory_vault_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "note.md").write_text("# Note\n\nbody\n", encoding="utf-8")
    memory = tmp_path / "env-memory"
    initialize_vault(memory)
    monkeypatch.setenv(ENV_MEMORY, str(memory))
    reset_settings_cache()

    def snapshot() -> dict[str, bytes]:
        return {
            str(path.relative_to(memory)): path.read_bytes()
            for path in sorted((memory / ".datacron").rglob("*"))
            if path.is_file()
        }

    before = snapshot()
    assert "VAULT.yaml" in {Path(key).name for key in before}
    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas({"vault_path": str(docs)}, path=profile_path, expect_absent=True)
    asyncio.run(run_companion_sync({"rebuild": False}, profile_path=profile_path))
    assert snapshot() == before


@pytest.mark.parametrize("env_vault_set", [False, True])
def test_env_memory_equal_to_the_vault_reports_no_unused_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_vault_set: bool
) -> None:
    docs, _memory = _dirs(tmp_path, monkeypatch)
    monkeypatch.setenv(ENV_MEMORY, str(docs))
    if env_vault_set:
        monkeypatch.setenv(ENV_VAULT, str(docs))
    reset_settings_cache()
    readiness = _state({"vault_path": str(docs)}, tmp_path)["readiness"]
    assert readiness["vault_mode"] == "single"
    assert readiness["memory_env_unused_root"] is None


def test_unconfigured_profile_reports_no_unused_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dirs(tmp_path, monkeypatch)
    readiness = _state({}, tmp_path)["readiness"]
    assert readiness["vault_mode"] == "unconfigured"
    assert readiness["memory_env_unused_root"] is None


@pytest.mark.skipif(os.name != "nt", reason="case-insensitive paths are Windows-only")
def test_env_vault_differing_by_case_and_trailing_separator_still_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory = _dirs(tmp_path, monkeypatch)
    monkeypatch.setenv(ENV_VAULT, str(docs).upper() + os.sep)
    reset_settings_cache()
    readiness = _state({"vault_path": str(docs)}, tmp_path)["readiness"]
    assert readiness["vault_mode"] == "dual"
    assert readiness["memory_source"] == "environment"
    assert readiness["memory_root"] == str(memory.resolve())


def test_unapplied_env_memory_keeps_the_single_vault_memory_folder_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory = _dirs(tmp_path, monkeypatch)
    monkeypatch.setenv(
        "DATACRON_WRITE_PATHS",
        os.pathsep.join(
            str(path) for path in (docs / "_drafts", docs / "_journal", memory / "_memory")
        ),
    )
    reset_settings_cache()
    _root, settings = _build_runtime_settings(
        CompanionProfile(vault_path=str(docs), enable_write=True)
    )
    assert settings.memory_root is None
    writes = [path.resolve() for path in settings.write_paths]
    assert (docs / "_memory").resolve() in writes
    assert (docs / "_drafts").resolve() in writes
    assert len(writes) == len(set(writes))
    assert not any(path == memory.resolve() or memory.resolve() in path.parents for path in writes)


@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        ("en", "DATACRON_MEMORY_ROOT ({path}) is not used for this vault."),
        ("fr", "DATACRON_MEMORY_ROOT ({path}) n'est pas utilisé pour ce vault."),
    ],
)
def test_not_applied_hint_text_and_ui_wiring(locale: str, expected: str) -> None:
    hint = companion_i18n_bundle(locale)["vaults"]["memory_env_not_applied_hint"]
    assert hint.startswith(expected)
    assert hint.format(path="/x/y").count("/x/y") == 1
    html = render_companion_html("token", i18n=companion_i18n_bundle(locale), lang=locale)
    assert "memory_env_unused_root" in html
    assert "memory_env_not_applied_hint" in html


def _writes(
    monkeypatch: pytest.MonkeyPatch, docs: Path, entries: list[Path], **env: str
) -> list[Path]:
    monkeypatch.setenv("DATACRON_WRITE_PATHS", os.pathsep.join(str(path) for path in entries))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    reset_settings_cache()
    _root, settings = _build_runtime_settings(
        CompanionProfile(vault_path=str(docs), enable_write=True)
    )
    return [path.resolve() for path in settings.write_paths]


def test_no_single_vault_memory_folder_when_the_environment_memory_root_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory = _dirs(tmp_path, monkeypatch)
    writes = _writes(
        monkeypatch,
        docs,
        [docs / "_drafts", memory / "_memory"],
        DATACRON_VAULT_ROOT=str(docs),
    )
    assert (docs / "_memory").resolve() not in writes
    assert (memory / "_memory").resolve() in writes


def test_no_single_vault_memory_folder_for_a_foreign_environment_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory = _dirs(tmp_path, monkeypatch)
    other = tmp_path / "other"
    other.mkdir()
    writes = _writes(
        monkeypatch,
        docs,
        [other / "_drafts", memory / "_memory"],
        DATACRON_VAULT_ROOT=str(other),
    )
    # Foreign environment vault: the environment entries are ignored, the defaults apply.
    assert (other / "_drafts").resolve() not in writes
    assert not any(path == memory.resolve() or memory.resolve() in path.parents for path in writes)


def test_no_single_vault_memory_folder_without_an_entry_under_the_environment_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, _memory = _dirs(tmp_path, monkeypatch)
    writes = _writes(monkeypatch, docs, [docs / "_drafts", docs / "_journal"])
    assert (docs / "_memory").resolve() not in writes


def test_no_single_vault_memory_folder_for_a_dropped_entry_outside_the_memory_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory = _dirs(tmp_path, monkeypatch)
    writes = _writes(monkeypatch, docs, [docs / "_drafts", memory / "Notes"])
    assert (docs / "_memory").resolve() not in writes
    assert not any(path == memory.resolve() or memory.resolve() in path.parents for path in writes)


def test_no_redundant_single_vault_memory_folder_under_a_kept_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory = _dirs(tmp_path, monkeypatch)
    writes = _writes(monkeypatch, docs, [docs, memory / "_memory"])
    assert (docs / "_memory").resolve() not in writes
    assert docs.resolve() in writes
