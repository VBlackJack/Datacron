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
"""State that tells the truth: MCP registration, search errors, audit integrity, diagnostics."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Final

import pytest

import datacron
from datacron.companion import api
from datacron.companion.api import _COMPANION_I18N_SECTIONS, companion_i18n_bundle
from datacron.companion.ui import render_companion_html
from datacron.doctor import _check_client_protocols
from datacron.installers.env_merge import env_names_vault
from datacron.installers.mcp_clients import ClientTarget

_LOCALES_DIR: Final[Path] = Path(datacron.__file__).parent / "i18n" / "locales"
_FMT_JSON: Final[str] = "json-mcpservers"
_FMT_TOML: Final[str] = "toml"
_ENV_CANARY: Final[str] = "secret-env-value"

_NEW_COMPANION_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "mcp": (
        "status_registered_this_vault",
        "status_registered_other_vault",
        "status_not_registered",
        "status_no_config_file",
        "status_unreadable",
        "status_vault_unspecified",
        "status_unknown",
    ),
    "search": (
        "error_title",
        "error_query_too_large",
        "error_index_stale",
        "error_lock_busy",
        "error_invalid_pattern",
        "error_glob_invalid",
        "error_glob_no_files",
        "error_folder",
        "error_duplicate_identity",
        "error_frame_too_large",
        "error_internal",
        "error_generic",
        "error_reference",
        "error_details",
    ),
    "history": (
        "export_done_one",
        "export_done_other",
        "export_chain_broken",
        "export_omitted_one",
        "export_omitted_other",
    ),
    "doctor": ("stats_review_needed_one", "stats_review_needed_other"),
}


def _load(locale: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((_LOCALES_DIR / f"{locale}.json").read_text("utf-8"))
    return data


def _target(tmp_path: Path, name: str, fmt: str = _FMT_JSON) -> ClientTarget:
    return ClientTarget("cursor", "Cursor", "user", tmp_path / name, fmt)


def _write_json(target: ClientTarget, entry: dict[str, Any] | None) -> None:
    servers: dict[str, Any] = {} if entry is None else {"datacron": entry}
    target.config_path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    return root


def test_registration_this_vault(tmp_path: Path, vault: Path) -> None:
    target = _target(tmp_path, "this.json")
    _write_json(target, {"env": {"DATACRON_VAULT_ROOT": str(vault), "KEY": _ENV_CANARY}})
    assert api._mcp_registration_state(target, vault) == "registered_this_vault"


def test_registration_other_vault(tmp_path: Path, vault: Path) -> None:
    target = _target(tmp_path, "other.json")
    _write_json(target, {"env": {"DATACRON_VAULT_ROOT": str(tmp_path / "elsewhere")}})
    assert api._mcp_registration_state(target, vault) == "registered_other_vault"


def test_registration_entry_without_env_leaves_the_vault_unspecified(
    tmp_path: Path, vault: Path
) -> None:
    target = _target(tmp_path, "noenv.json")
    _write_json(target, {"command": "datacron"})
    assert api._mcp_registration_state(target, vault) == "registered_vault_unspecified"


def test_registration_env_without_vault_root_is_unspecified(tmp_path: Path, vault: Path) -> None:
    target = _target(tmp_path, "novault.json")
    _write_json(target, {"env": {"OTHER": "x"}})
    assert api._mcp_registration_state(target, vault) == "registered_vault_unspecified"
    _write_json(target, {"env": {"DATACRON_VAULT_ROOT": 5}})
    assert api._mcp_registration_state(target, vault) == "registered_vault_unspecified"


def test_registration_without_companion_vault_is_unspecified(tmp_path: Path, vault: Path) -> None:
    target = _target(tmp_path, "novaultroot.json")
    _write_json(target, {"env": {"DATACRON_VAULT_ROOT": str(vault)}})
    assert api._mcp_registration_state(target, None) == "registered_vault_unspecified"


def test_registration_ignores_trailing_separator(tmp_path: Path, vault: Path) -> None:
    target = _target(tmp_path, "slash.json")
    _write_json(target, {"env": {"DATACRON_VAULT_ROOT": str(vault) + os.sep}})
    assert api._mcp_registration_state(target, vault) == "registered_this_vault"


@pytest.mark.skipif(os.name != "nt", reason="path case only folds on Windows")
def test_registration_ignores_case_on_windows(tmp_path: Path, vault: Path) -> None:
    target = _target(tmp_path, "case.json")
    _write_json(target, {"env": {"DATACRON_VAULT_ROOT": str(vault).swapcase()}})
    assert api._mcp_registration_state(target, vault) == "registered_this_vault"


def test_registration_dual_vault_checks_the_memory_root(tmp_path: Path, vault: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    target = _target(tmp_path, "dual.json")
    base = {"DATACRON_VAULT_ROOT": str(vault)}
    _write_json(target, {"env": {**base, "DATACRON_MEMORY_ROOT": str(memory)}})
    assert api._mcp_registration_state(target, vault, memory) == "registered_this_vault"
    _write_json(target, {"env": {**base, "DATACRON_MEMORY_ROOT": str(tmp_path / "x")}})
    assert api._mcp_registration_state(target, vault, memory) == "registered_other_vault"
    _write_json(target, {"env": base})
    assert api._mcp_registration_state(target, vault, memory) == "registered_other_vault"


def test_failure_outside_the_reader_is_confined_to_its_target(
    tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _target(tmp_path, "first.json")
    second = _target(tmp_path, "second.json")
    _write_json(first, {"env": {"DATACRON_VAULT_ROOT": str(vault)}})
    _write_json(second, {"env": {"DATACRON_VAULT_ROOT": str(vault)}})
    real = env_names_vault
    calls: list[int] = []

    def flaky(env: Any, root: Path) -> bool:
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("embedded null byte")
        return bool(real(env, root))

    monkeypatch.setattr(api, "env_names_vault", flaky)
    monkeypatch.setattr(api, "discover_targets", lambda **_: [first, second])

    rows = api._discover_mcp_targets(vault)

    assert [row["registration"] for row in rows] == ["unreadable", "registered_this_vault"]


def test_registration_not_registered(tmp_path: Path, vault: Path) -> None:
    target = _target(tmp_path, "empty.json")
    _write_json(target, None)
    assert api._mcp_registration_state(target, vault) == "not_registered"


def test_registration_no_config_file(tmp_path: Path, vault: Path) -> None:
    target = _target(tmp_path, "missing.json")
    assert api._mcp_registration_state(target, vault) == "no_config_file"


def test_registration_unreadable_json_and_toml(tmp_path: Path, vault: Path) -> None:
    bad_json = _target(tmp_path, "bad.json")
    bad_json.config_path.write_text("{not json", encoding="utf-8")
    bad_toml = _target(tmp_path, "bad.toml", _FMT_TOML)
    bad_toml.config_path.write_text("[mcp_servers\n", encoding="utf-8")
    assert api._mcp_registration_state(bad_json, vault) == "unreadable"
    assert api._mcp_registration_state(bad_toml, vault) == "unreadable"


def test_discover_keeps_going_past_one_bad_file_and_hides_env(
    tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = _target(tmp_path, "good.json")
    _write_json(good, {"env": {"DATACRON_VAULT_ROOT": str(vault), "KEY": _ENV_CANARY}})
    bad = _target(tmp_path, "bad.json")
    bad.config_path.write_text("{oops", encoding="utf-8")
    monkeypatch.setattr(api, "discover_targets", lambda **_: [bad, good])

    rows = api._discover_mcp_targets(vault)

    assert [row["registration"] for row in rows] == ["unreadable", "registered_this_vault"]
    assert all("already_configured" not in row for row in rows)
    assert _ENV_CANARY not in json.dumps(rows)


@pytest.fixture(scope="module")
def html() -> str:
    return render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")


def test_registration_labels_use_literal_keys(html: str) -> None:
    for key in _NEW_COMPANION_KEYS["mcp"]:
        assert f'i18nText("mcp.{key}")' in html
    assert "already_configured" not in html
    assert "entry.registration" in html


def test_search_error_paths_use_literal_keys(html: str) -> None:
    for key in _NEW_COMPANION_KEYS["search"]:
        assert f'i18nText("search.{key}")' in html
    assert "if (res && res.error)" in html
    assert "renderSearchError(listEl, res.error)" in html
    assert "setStatus(searchErrorParts(res.error).headline)" in html
    for code in (
        "search_query_too_large",
        "search_index_stale",
        "vault_lock_busy",
        "regex_glob_invalid",
        "regex_glob_no_files",
        "duplicate_note_identity",
        "regex_frame_too_large",
        "internal_error",
    ):
        assert f"{code}: () =>" in html


def test_export_and_stats_use_templates(html: str) -> None:
    assert 'pluralText("history.export_done"' in html
    assert 'i18nText("history.export_chain_broken")' in html
    assert 'pluralText("history.export_omitted"' in html
    assert "res.chain_verified === false" in html
    assert 'pluralText("doctor.stats_review_needed"' in html
    assert 'formatText(i18nText("doctor.overall_label")' in html


def test_doctor_none_summary_when_no_client_carries_the_protocol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("datacron.doctor.protocol_status", lambda _target: {"clients": []})
    for locale in ("en", "fr"):
        check = _check_client_protocols(None, locale=locale)
        assert check.status == "ok"
        assert check.summary == _load(locale)["doctor_check"]["protocols_none_summary"]
        assert "0" not in check.summary


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_every_new_key_in_catalogue_and_whitelist(locale: str) -> None:
    catalogue = _load(locale)["companion"]
    whitelist = dict(_COMPANION_I18N_SECTIONS)
    bundle = companion_i18n_bundle(locale)
    for section, keys in _NEW_COMPANION_KEYS.items():
        for key in keys:
            assert catalogue[section][key], (section, key)
            assert key in whitelist[section], (section, key)
            assert bundle[section][key], (section, key)
    assert "{status}" in catalogue["doctor"]["overall_label"]
    assert _load(locale)["doctor_check"]["protocols_none_summary"]


def test_new_keys_share_placeholders_between_catalogues() -> None:
    en, fr = _load("en")["companion"], _load("fr")["companion"]
    for section, keys in _NEW_COMPANION_KEYS.items():
        for key in keys:
            assert _placeholders(en[section][key]) == _placeholders(fr[section][key]), key


def _placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", text))
