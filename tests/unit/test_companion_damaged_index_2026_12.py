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
"""The panel with a damaged index, and the copy it names when VAULT.yaml loses text."""

from __future__ import annotations

import asyncio
import http.client
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlparse

import pytest

from datacron.companion import api as companion_api
from datacron.companion import server as server_module
from datacron.companion.api import (
    get_companion_doctor,
    get_companion_state,
    run_companion_sync,
    save_vault_config,
)
from datacron.config_contract import read_vault_config_snapshot
from datacron.core.config import reset_settings_cache
from datacron.core.paths import sidecar_index_db, sidecar_vault_config
from datacron.i18n import t
from datacron.indexing.rebuild import IndexRebuildError

from .test_audit_20261221_companion import _run_page, needs_node

_PAGE: Final[int] = 4096
_DAMAGE_OFFSET: Final[int] = 8192
_NOTES: Final[int] = 40
_NOISE: Final[bytes] = bytes(range(256)) * (_PAGE // 256)


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    reset_settings_cache()


def _indexed(tmp_path: Path) -> tuple[Path, Path, Path]:
    vault = tmp_path / "notes-vault"
    vault.mkdir()
    for number in range(_NOTES):
        (vault / f"note-{number:02d}.md").write_text(
            f"# Note {number}\n\n" + f"supervision passage {number} " * 40, encoding="utf-8"
        )
    profile = tmp_path / "panel.json"
    profile.write_text(
        json.dumps({"vault_path": str(vault), "ui_language": "en"}), encoding="utf-8"
    )
    asyncio.run(run_companion_sync({"rebuild": True}, profile_path=profile))
    return vault, profile, sidecar_index_db(vault)


def _random_bytes(db_path: Path) -> None:
    db_path.write_bytes(_NOISE * 4)


def _truncated(db_path: Path) -> None:
    db_path.write_bytes(db_path.read_bytes()[: db_path.stat().st_size // 2])


def _altered_page(db_path: Path) -> None:
    payload = bytearray(db_path.read_bytes())
    payload[_DAMAGE_OFFSET : _DAMAGE_OFFSET + _PAGE] = _NOISE
    db_path.write_bytes(bytes(payload))


_DAMAGES: Final = [_random_bytes, _truncated, _altered_page]


@contextmanager
def _serve(profile: Path) -> Iterator[Callable[..., tuple[int, dict[str, Any]]]]:
    server, url, token = server_module.create_companion_server(profile_path=profile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(path: str, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        connection = http.client.HTTPConnection(urlparse(url).netloc, timeout=30)
        try:
            headers = {server_module.TOKEN_HEADER_NAME: token, "Content-Type": "application/json"}
            connection.request("POST", path, body=json.dumps(body), headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    try:
        yield post
    finally:
        server.shutdown()
        server.server_close()


def _cause(answer: tuple[int, dict[str, Any]]) -> tuple[int, object, object]:
    status, body = answer
    return status, body.get("code"), body.get("error")


def _damaged_answer() -> tuple[int, object, object]:
    return 409, "index_damaged", t("companion.errors.index_damaged", locale="en")


@pytest.mark.parametrize("damage", _DAMAGES)
def test_the_state_of_a_damaged_index_loads_and_says_so(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    damage(db_path)

    state = asyncio.run(get_companion_state(profile))

    assert state["readiness"]["index_stats"] == {
        "note_count": 0,
        "chunk_count": 0,
        "generation": 0,
        "problem": "damaged",
    }


def test_an_empty_index_file_counts_as_no_index(tmp_path: Path) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    db_path.write_bytes(b"")

    state = asyncio.run(get_companion_state(profile))

    assert state["readiness"]["index_stats"] == {"note_count": 0, "chunk_count": 0, "generation": 0}
    with _serve(profile) as post:
        status, body = post("/api/search", {"query": "supervision"})
    assert (status, body["error"]) == (400, t("companion.errors.index_missing", locale="en"))


def test_a_locked_index_is_never_called_damaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, _db_path = _indexed(tmp_path)

    def locked(_db_path: Path) -> str | None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(companion_api, "quick_check_index", locked)

    with pytest.raises(sqlite3.OperationalError):
        asyncio.run(get_companion_state(profile))


@pytest.mark.parametrize("damage", [_random_bytes, _truncated])
def test_search_and_update_name_the_damage_and_a_rebuild_repairs_it(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    vault, profile, db_path = _indexed(tmp_path)
    damage(db_path)
    notes = {path: path.read_bytes() for path in vault.glob("*.md")}

    with _serve(profile) as post:
        searched = post("/api/search", {"query": "supervision"})
        updated = post("/api/sync", {})
        rebuilt, body = post("/api/sync", {"rebuild": True})

    assert _cause(searched) == _damaged_answer()
    assert _cause(updated) == _damaged_answer()
    assert (rebuilt, body["stats"]["checked_notes"]) == (200, _NOTES)
    assert {path: path.read_bytes() for path in vault.glob("*.md")} == notes
    state = asyncio.run(get_companion_state(profile))
    assert state["readiness"]["index_stats"]["note_count"] == _NOTES


def test_an_update_refuses_a_partly_damaged_index(tmp_path: Path) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    _altered_page(db_path)

    with _serve(profile) as post:
        answered = post("/api/sync", {})

    assert _cause(answered) == _damaged_answer()


@pytest.mark.parametrize("damaged", [True, False])
def test_a_refused_rebuild_of_a_damaged_index_does_not_advise_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damaged: bool
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    if damaged:
        _random_bytes(db_path)

    async def held(*_args: object, **_kwargs: object) -> None:
        raise IndexRebuildError("held")

    monkeypatch.setattr(companion_api, "rebuild_index_atomic", held)

    with _serve(profile) as post:
        status, body = post("/api/sync", {"rebuild": True})

    key = "index_damaged" if damaged else "index_rebuild_refused"
    assert (status, body["error"]) == (409, t(f"companion.errors.{key}", locale="en"))


def _sqlite_error(code: int | None) -> sqlite3.DatabaseError:
    error = sqlite3.DatabaseError("broken")
    if code is not None:
        error.sqlite_errorcode = code
    return error


@pytest.mark.parametrize(
    ("code", "status"), [(sqlite3.SQLITE_CORRUPT, 409), (sqlite3.SQLITE_NOTADB, 409), (None, 500)]
)
def test_a_damaged_index_met_by_any_request_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int | None, status: int
) -> None:
    async def handler(_payload: Mapping[str, Any], *, profile_path: Path | None) -> None:
        raise _sqlite_error(code)

    monkeypatch.setitem(server_module._POST_ROUTES, "/api/compact-memory", handler)
    _vault, profile, _db_path = _indexed(tmp_path)

    with _serve(profile) as post:
        answered, body = post("/api/compact-memory", {})

    assert answered == status
    assert body.get("code") == ("index_damaged" if status == 409 else None)


def test_diagnostics_names_the_button_and_the_assistants_to_close(tmp_path: Path) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    _altered_page(db_path)

    report = asyncio.run(get_companion_doctor({}, profile_path=profile))

    check = next(item for item in report["checks"] if item["name"] == "search_index")
    assert check["status"] == "error"
    assert check["remediation"] == (
        "Close your AI assistants, open the Vaults & Index page, then click Rebuild the "
        "whole index."
    )


@needs_node
def test_home_says_the_index_is_damaged_and_shows_no_count(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
const state = copy(STATE);
state.readiness.vault_ready = true;
state.readiness.vault_mode = "single";
state.readiness.index_stats = { note_count: 0, chunk_count: 0, generation: 0,
  problem: "damaged" };
const draw = () => {
  APP_STATE = state;
  renderHome(state);
  return [byId("home-status-badge").textContent, byId("home-verdict").textContent,
    byId("stat-notes").textContent, byId("stat-chunks").textContent];
};
out.normal = draw();
state.read_only = true;
out.locked = draw();
""",
    )

    assert out["normal"] == [
        t("companion.home.status_index_damaged", locale="en"),
        t("companion.home.verdict_index_damaged", locale="en"),
        "-",
        "-",
    ]
    assert out["locked"][1] == t("companion.home.verdict_index_damaged_read_only", locale="en")


# --- the copy of VAULT.yaml --------------------------------------------------------


def test_a_save_that_drops_comments_names_the_copy_and_an_unchanged_one_does_not(
    tmp_path: Path,
) -> None:
    vault, profile, _db_path = _indexed(tmp_path)
    config = sidecar_vault_config(vault)
    config.write_bytes(config.read_bytes() + b"# keep me\n")
    before = config.read_bytes()

    def save(folders: list[str]) -> dict[str, Any]:
        payload = {
            "values": {"excluded_folders": folders},
            "expected_hash": read_vault_config_snapshot(vault).content_hash,
        }
        return asyncio.run(save_vault_config(payload, profile_path=profile))

    same = save(read_vault_config_snapshot(vault).values["excluded_folders"])
    assert "previous_copy_name" not in same
    assert config.read_bytes() == before

    changed = save(["private"])
    assert (config.parent / changed["previous_copy_name"]).read_bytes() == before


@needs_node
@pytest.mark.parametrize(
    ("reset", "key"), [(False, "previous_copy_comments"), (True, "previous_copy")]
)
def test_the_page_says_the_name_of_the_copy(tmp_path: Path, reset: bool, key: str) -> None:
    vault = tmp_path / "vault"
    if reset:
        (vault / ".datacron").mkdir(parents=True)
        (vault / ".datacron" / "VAULT.yaml").write_text("excluded_folders: [\n", "utf-8")
    out = _run_page(
        tmp_path,
        rf"""
window.confirm = () => true;
routes["/api/vault-config"] = () => [200, {{ vault_config_snapshot: {{}},
  previous_copy_name: "VAULT.yaml.datacron-backup" }}];
byId("chk-vault-cfg-reset").checked = {"true" if reset else "false"};
byId("txt-excluded").value = "private";
await click("btn-save-vault-cfg");
out.said = byId("status-message").textContent;
""",
    )

    copied = t(f"companion.settings.{key}", locale="en", name="VAULT.yaml.datacron-backup")
    assert out["said"] == f"Settings saved. {copied}"


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_no_panel_text_says_that_a_replaced_vault_yaml_is_lost(lang: str) -> None:
    copied = "cop"
    for key in (
        "companion.settings.reset_confirm",
        "companion.settings.reset_empty_confirm",
        "companion.doctor.fix_config_invalid",
    ):
        text = t(key, locale=lang)
        assert copied in text, key
        assert not any(word in text for word in ("are lost", "loses", "perdu", "perd ")), key
