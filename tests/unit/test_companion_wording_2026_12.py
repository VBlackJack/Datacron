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
"""Wording regressions: migration texts name _runbooks/, FR revert avoids "Annuler"."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import datacron
from datacron.companion.api import companion_i18n_bundle
from datacron.companion.ui import render_companion_html

_LOCALES_DIR = Path(datacron.__file__).parent / "i18n" / "locales"

_MIGRATION_KEYS = (
    "migrate_desc",
    "cleanup_only_confirm",
    "migrate_confirm_keep",
    "migrate_confirm_remove",
)
_FR_REVERT_COMPANION_KEYS = (
    "revert_button",
    "revert_aria",
    "revert_confirm",
    "writes_disabled_hint",
    "revert_done",
    "revert_replayed",
    "revert_conflict",
    "revert_unavailable_creation",
    "revert_already",
    "revert_missing",
    "revert_unavailable_history",
)
_FR_REVERT_ERROR_KEYS = (
    "inbox_writes_disabled",
    "inbox_revert_conflict",
    "inbox_revert_creation",
    "inbox_revert_secret_blocked",
)
_CLI_MIGRATION_PATHS = (
    ("migrate_memory", "help"),
    ("help", "keep_source"),
    ("help", "migrate_cleanup_only"),
    ("migrate_memory", "state_cleaned"),
    ("migrate_memory", "follow_up_source"),
    ("migrate_memory", "cleanup_only_completed"),
)
_FR_REVERT_BUTTON = "Restaurer l'état antérieur"


def _load(locale: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((_LOCALES_DIR / f"{locale}.json").read_text("utf-8"))
    return data


@pytest.mark.parametrize("locale", ["en", "fr"])
@pytest.mark.parametrize("key", _MIGRATION_KEYS)
def test_companion_migration_texts_name_runbooks(locale: str, key: str) -> None:
    assert "_runbooks/" in _load(locale)["companion"]["vaults"][key]


@pytest.mark.parametrize("key", _FR_REVERT_COMPANION_KEYS)
def test_fr_revert_texts_do_not_say_annuler(key: str) -> None:
    text = _load("fr")["companion"]["inbox"][key]
    assert "annul" not in text.lower()


@pytest.mark.parametrize("key", _FR_REVERT_ERROR_KEYS)
def test_fr_revert_errors_do_not_say_annuler(key: str) -> None:
    text = _load("fr")["companion"]["errors"][key]
    assert "annul" not in text.lower()


def test_fr_revert_button_is_restore_wording() -> None:
    assert _load("fr")["companion"]["inbox"]["revert_button"] == _FR_REVERT_BUTTON


@pytest.mark.parametrize("locale", ["en", "fr"])
@pytest.mark.parametrize(("section", "key"), _CLI_MIGRATION_PATHS)
def test_cli_migration_texts_name_runbooks(locale: str, section: str, key: str) -> None:
    assert "_runbooks/" in _load(locale)["cli"][section][key]


def test_apostrophe_is_literal_in_text_and_escaped_in_aria() -> None:
    bundle = {section: dict(values) for section, values in companion_i18n_bundle("fr").items()}
    bundle["inbox"]["revert_button"] = "l'un"
    bundle["inbox"]["diff_title"] = "l'autre"
    page = render_companion_html("token", i18n=bundle, lang="fr")
    assert 'data-i18n="inbox.revert_button" hidden>l\'un<' in page
    assert 'aria-label="l&#x27;autre"' in page
