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
"""Companion preferences under read-only mode, translated identifiers and catalog hygiene."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from datacron.bootstrap import initialize_vault
from datacron.companion.api import companion_i18n_bundle, save_companion_preferences
from datacron.companion.ui import render_companion_html
from datacron.config_contract import read_companion_profile
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.durability import ReadOnlyModeError
from datacron.core.policy import ENV_POLICY_FILE
from datacron.doctor import run_doctor
from datacron.i18n import load_locale


@pytest.fixture
def forced_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text("policy_version: 1\nforce_read_only: true\n", encoding="utf-8")
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(vault))
    monkeypatch.setenv("DATACRON_READ_PATHS", str(vault))
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()
    yield tmp_path / "companion.json"
    reset_settings_cache()


def _save(profile_path: Path, preferences: dict[str, Any]) -> dict[str, Any]:
    return asyncio.run(
        save_companion_preferences({"preferences": preferences}, profile_path=profile_path)
    )


def test_language_switch_is_allowed_under_forced_read_only(forced_read_only: Path) -> None:
    result = _save(forced_read_only, {"ui_language": "en"})

    assert result["profile_snapshot"]["profile"]["ui_language"] == "en"
    assert read_companion_profile(forced_read_only).profile.ui_language == "en"


@pytest.mark.parametrize(
    "preferences",
    [
        {"durability": "strict"},
        {"cli_timeout_seconds": 60},
        {"ui_language": "en", "durability": "strict"},
        {},
    ],
)
def test_other_preferences_stay_refused_under_forced_read_only(
    forced_read_only: Path, preferences: dict[str, Any]
) -> None:
    with pytest.raises(ReadOnlyModeError):
        _save(forced_read_only, preferences)

    assert not forced_read_only.exists()


def test_every_doctor_check_has_a_translated_label(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])
    names = {check.name for check in run_doctor(vault, settings=settings, clients=()).checks}

    for lang in ("en", "fr"):
        doctor_section = companion_i18n_bundle(lang)["doctor"]
        for name in names:
            assert doctor_section[f"check_{name}"]
            assert doctor_section[f"check_{name}"] != name


def test_companion_ui_translates_scopes_check_names_and_reports_partial_saves() -> None:
    html = render_companion_html("t" * 32, nonce="n" * 32)

    assert "scopeName(entry.scope)" in html
    assert "scopeName(item.scope)" in html
    assert 'return translateChoice("scope_short", scope);' in html
    assert 'i18nText("doctor.check_" + check.name) || check.name' in html
    assert 'i18nText("settings.partial_saved")' in html
    for lang in ("en", "fr"):
        assert "{error}" in companion_i18n_bundle(lang)["settings"]["partial_saved"]


@pytest.mark.parametrize(
    "dotted",
    [
        "cli.demo.step_confined_write",
        "cli.demo.err_keep_dir",
        "companion.app.save",
        "companion.home.status_ready",
    ],
)
def test_dead_catalog_keys_are_gone(dotted: str) -> None:
    for lang in ("en", "fr"):
        section, leaf = dotted.rsplit(".", maxsplit=1)
        node: Any = load_locale(lang)
        for part in section.split("."):
            node = node[part]
        assert leaf not in node
