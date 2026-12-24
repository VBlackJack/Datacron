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
import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlparse

import pytest

from datacron import doctor
from datacron.companion import api as companion_api
from datacron.companion import server as server_module
from datacron.companion.api import (
    companion_i18n_bundle,
    get_companion_doctor,
    get_companion_state,
    run_companion_sync,
    save_vault_config,
)
from datacron.config_contract import read_vault_config_snapshot
from datacron.core.config import reset_settings_cache
from datacron.core.paths import sidecar_index_db, sidecar_vault_config
from datacron.i18n import t
from datacron.indexing import fts5_store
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


# --- a journal left by a killed program ------------------------------------------

_KILLED_WRITER: Final[str] = """
import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1], isolation_level=None)
connection.execute("PRAGMA cache_size=1;")
connection.execute("BEGIN IMMEDIATE;")
connection.execute("UPDATE notes SET title = title || hex(randomblob(2000));")
os._exit(0)
"""


def _hot_journal(db_path: Path) -> Path:
    """Stop a writer in the middle of its transaction: its rollback journal stays."""
    subprocess.run([sys.executable, "-c", _KILLED_WRITER, str(db_path)], check=True, timeout=60)
    journal = db_path.with_name(f"{db_path.name}-journal")
    assert journal.stat().st_size
    return journal


def test_update_still_repairs_an_index_left_with_a_journal(tmp_path: Path) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    journal = _hot_journal(db_path)

    with _serve(profile) as post:
        refused = post("/api/sync", {"rebuild": True})
        updated, _body = post("/api/sync", {})
        rebuilt, _stats = post("/api/sync", {"rebuild": True})

    assert (refused[0], refused[1]["error"]) == (
        409,
        t("companion.errors.index_rebuild_refused", locale="en"),
    )
    assert (updated, rebuilt) == (200, 200)
    assert not journal.exists()


def test_a_damaged_index_with_a_journal_can_still_be_repaired(tmp_path: Path) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    journal = _hot_journal(db_path)
    _random_bytes(db_path)

    with _serve(profile) as post:
        first = post("/api/sync", {"rebuild": True})
        updated = post("/api/sync", {})
        rebuilt, _body = post("/api/sync", {"rebuild": True})

    # The rebuild cannot pass the journal: it advises the update, which takes it away.
    assert first[1]["error"] == t("companion.errors.index_rebuild_refused", locale="en")
    assert _cause(updated) == _damaged_answer()
    assert rebuilt == 200
    assert not journal.exists()


def test_a_really_locked_index_answers_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    monkeypatch.setattr(fts5_store, "DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(doctor, "DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS", 0.1)
    holder = sqlite3.connect(db_path)
    try:
        holder.execute("BEGIN EXCLUSIVE;")
        with _serve(profile) as post:
            status, body = post("/api/sync", {})
    finally:
        holder.close()

    assert (status, body["error"]) == (503, t("companion.errors.vault_busy", locale="en"))


# --- damage a count does not meet, and damage without a corrupt code --------------


def _break_full_text(db_path: Path) -> None:
    """Overwrite the word lists of the full-text index; every page stays well formed."""
    connection = sqlite3.connect(db_path)
    try:
        query = "SELECT id, length(block) FROM chunks_fts_data WHERE id > 10;"
        for row_id, length in connection.execute(query).fetchall():
            update = "UPDATE chunks_fts_data SET block = ? WHERE id = ?;"
            connection.execute(update, (b"\xff" * length, row_id))
        connection.commit()
    finally:
        connection.close()


def test_a_search_names_damage_the_check_of_the_pages_passes(tmp_path: Path) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    _break_full_text(db_path)

    with _serve(profile) as post:
        searched = post("/api/search", {"query": "supervision"})

    assert _cause(searched) == _damaged_answer()


def test_the_pages_and_the_update_stay_silent_on_full_text_damage(tmp_path: Path) -> None:
    # The limit the release notes state: only a search or a diagnosis reads those words.
    _vault, profile, db_path = _indexed(tmp_path)
    _break_full_text(db_path)

    state = asyncio.run(get_companion_state(profile))
    with _serve(profile) as post:
        status, body = post("/api/sync", {})

    if sqlite3.sqlite_version_info >= (3, 33, 0):
        assert "problem" not in state["readiness"]["index_stats"]
        assert (status, body["mode"]) == (200, "incremental")


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE notes SET indexed_at = CAST(X'FFFE' AS TEXT) "
        "WHERE rowid = (SELECT MIN(rowid) FROM notes);",
        "UPDATE chunks_fts_config SET v = 99 WHERE k = 'version';",
    ],
    ids=["date", "full-text-format"],
)
def test_the_state_loads_over_damage_without_a_corrupt_code(tmp_path: Path, statement: str) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    connection = sqlite3.connect(db_path)
    connection.execute(statement)
    connection.commit()
    connection.close()

    state = asyncio.run(get_companion_state(profile))

    assert state["readiness"]["index_stats"]["problem"] == "damaged"


# --- read-only mode ---------------------------------------------------------------


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_read_only_mode_never_advises_a_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    values = json.loads(profile.read_text(encoding="utf-8"))
    profile.write_text(json.dumps({**values, "ui_language": lang}), encoding="utf-8")
    _random_bytes(db_path)

    async def handler(_payload: Mapping[str, Any], *, profile_path: Path | None) -> None:
        raise _sqlite_error(sqlite3.SQLITE_NOTADB)

    monkeypatch.setitem(server_module._POST_ROUTES, "/api/compact-memory", handler)
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    with _serve(profile) as post:
        searched = post("/api/search", {"query": "supervision"})
        other = post("/api/compact-memory", {})
    report = asyncio.run(get_companion_doctor({}, profile_path=profile))

    sentence = t("companion.home.verdict_index_damaged_read_only", locale=lang)
    assert _cause(searched) == (409, "index_damaged", sentence)
    assert _cause(other) == (409, "index_damaged", sentence)
    check = next(item for item in report["checks"] if item["name"] == "search_index")
    assert check["remediation"] == t("companion.doctor.fix_index_invalid_read_only", locale=lang)


# --- the page -----------------------------------------------------------------------


@needs_node
@pytest.mark.parametrize("lang", ["en", "fr"])
@pytest.mark.parametrize("read_only", [False, True])
def test_the_search_box_names_the_damage_until_it_is_repaired(
    tmp_path: Path, lang: str, read_only: bool
) -> None:
    key = "verdict_index_damaged_read_only" if read_only else "verdict_index_damaged"
    sentence = t(f"companion.home.{key}", locale=lang)
    out = _run_page(
        tmp_path,
        rf"""
STATE.i18n = {json.dumps(companion_i18n_bundle(lang))};
STATE.profile_snapshot.profile.ui_language = "{lang}";
STATE.read_only = {"true" if read_only else "false"};
STATE.readiness.index_stats.problem = "damaged";
await click("btn-global-refresh");
routes["/api/search"] = () => [409, {{ error: {json.dumps(sentence)}, code: "index_damaged" }}];
byId("inp-search-query").value = "q";
await click("btn-search-run");
const box = byId("search-results-list");
out.box = box.children.map((child) => child.textContent);
delete STATE.readiness.index_stats.problem;
await click("btn-global-refresh");
out.after = box.textContent.includes(out.box[0]);
""",
    )

    button = [] if read_only else [t("companion.nav.vaults", locale=lang)]
    assert out == {"box": [sentence, *button], "after": False}


_STATE_FAILS_AFTER_THE_WRITE: Final[str] = r"""
routes["/api/vault-config"] = () => {
  routes["/api/state"] = () => [503, { error: "busy" }];
  return [200, { vault_config_snapshot: {}, previous_copy_name: "VAULT.yaml.datacron-backup" }];
};
byId("txt-excluded").value = "private";
await click("btn-save-vault-cfg");
out.said = byId("status-error").textContent;
out.kind = byId("status-error").getAttribute("data-kind");
"""


@needs_node
def test_a_save_is_still_announced_when_the_page_cannot_be_reloaded(tmp_path: Path) -> None:
    out = _run_page(tmp_path, _STATE_FAILS_AFTER_THE_WRITE)

    copied = t(
        "companion.settings.previous_copy_comments",
        locale="en",
        name="VAULT.yaml.datacron-backup",
    )
    reloaded = t("companion.vaults.page_not_reloaded", locale="en")
    assert out["kind"] == "warn"
    assert out["said"].endswith(f"Settings saved. {copied} {reloaded}")


@needs_node
def test_a_save_that_wrote_nothing_is_not_called_saved(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
routes["/api/vault-config"] = () => [200, { vault_config_snapshot: {}, unchanged: true }];
byId("txt-excluded").value = "private";
await click("btn-save-vault-cfg");
out.said = byId("status-error").textContent;
out.message = byId("status-message").textContent;
""",
    )

    assert out["said"].endswith(t("companion.settings.nothing_written", locale="en"))
    assert "Settings saved" not in out["said"] + out["message"]


def test_the_panel_says_that_a_save_wrote_nothing(tmp_path: Path) -> None:
    vault, profile, _db_path = _indexed(tmp_path)

    def save(values: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "values": values,
            "expected_hash": read_vault_config_snapshot(vault).content_hash,
        }
        return asyncio.run(save_vault_config(payload, profile_path=profile))

    assert "unchanged" not in save({"query_expansion": {"car": ["auto"]}})
    # The reverse pair is derived: taking it away alone changes nothing in the file.
    assert save({"query_expansion": {"car": ["auto"]}})["unchanged"] is True


_BROKEN_FILE_AND_A_NEW_MODE: Final[str] = r"""
STATE.vault_config_snapshot = { valid: false, present: true, content_hash: "broken",
  errors: ["bad"], values: {} };
await click("btn-global-refresh");
routes["/api/preferences"] = () => [200, {
  i18n: STATE.i18n, profile_snapshot: STATE.profile_snapshot }];
let focused = "";
["chk-vault-cfg-reset", "btn-save-vault-cfg"].forEach((id) => {
  byId(id).focus = () => { focused = id; };
});
const fields = () => ["txt-excluded", "txt-archive-tags", "txt-query-exp"].map(
  (id) => byId(id).disabled);
"""


@needs_node
@pytest.mark.parametrize("typed", [False, True], ids=["mode-only", "typed-too"])
def test_the_focus_goes_to_the_reset_box_after_the_mode_is_saved_alone(
    tmp_path: Path, typed: bool
) -> None:
    setup = 'byId("chk-vault-cfg-reset").checked = true;\n' if typed else ""
    out = _run_page(
        tmp_path,
        _BROKEN_FILE_AND_A_NEW_MODE
        + setup
        + ('byId("txt-excluded").value = "private";\n' if typed else "")
        + r"""
byId("chk-vault-cfg-reset").checked = false;
byId("sel-durability").value = "strict";
await click("btn-save-vault-cfg");
out.focused = focused;
""",
    )

    assert out["focused"] == "chk-vault-cfg-reset"


@needs_node
def test_a_file_repaired_outside_is_no_longer_called_unusable(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _BROKEN_FILE_AND_A_NEW_MODE
        + r"""
byId("chk-vault-cfg-reset").checked = true;
byId("txt-excluded").value = "private";
byId("chk-vault-cfg-reset").checked = false;
STATE.vault_config_snapshot = { valid: true, present: true, content_hash: "repaired",
  values: {} };
window.answer = false;
await click("btn-global-refresh");
out.fields = fields();
out.kept = byId("txt-excluded").value;
out.hidden = [byId("vault-cfg-errors").hidden, byId("row-vault-cfg-reset").hidden];
out.save = byId("btn-save-vault-cfg").disabled;
await click("btn-save-vault-cfg");
out.refused = byId("status-error").textContent;
byId("sel-durability").value = "strict";
await click("btn-save-vault-cfg");
out.said = byId("status-message").textContent + byId("status-error").textContent;
""",
    )

    assert out["fields"] == [False, False, False]
    assert out["kept"] == "private"
    assert out["hidden"] == [True, True]
    assert out["save"] is False
    assert t("companion.settings.values_not_from_vault", locale="en") in out["refused"]
    assert t("companion.settings.vault_config_repaired_not_saved", locale="en") in out["said"]


# --- a save the page could not be reloaded after ------------------------------------

_SAVE_THEN_NO_STATE: Final[str] = r"""
// As the server answers: what was not sent is what the file already held.
const saved = { present: true, valid: true, content_hash: "sha256:saved", errors: [],
  values: Object.assign({}, STATE.vault_config_snapshot.values,
    { excluded_folders: ["private"] }) };
routes["/api/vault-config"] = () => {
  STATE.vault_config_snapshot = Object.assign({}, saved);
  routes["/api/state"] = () => [503, { error: "busy" }];
  return [200, { vault_config_snapshot: saved }];
};
routes["/api/preferences"] = (body) => {
  STATE.profile_snapshot.profile.durability = body.preferences.durability;
  return [200, { i18n: STATE.i18n, profile_snapshot: STATE.profile_snapshot }];
};
routes["/api/sync"] = () => [200, {}];
const answer = () => { routes["/api/state"] = () => [200, copy(STATE)]; };
"""


@needs_node
def test_what_is_typed_after_a_save_without_a_reload_is_an_edit(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _SAVE_THEN_NO_STATE
        + r"""
byId("txt-excluded").value = "private";
byId("sel-durability").value = "strict";
await click("btn-save-vault-cfg");
answer();
window.confirm = (message) => { window.asked.push(message); return false; };
window.asked.length = 0;
byId("txt-excluded").value = "private\ntyped";
await click("btn-global-refresh");
out.asked = window.asked.slice();
out.text = byId("txt-excluded").value;
byId("txt-excluded").value = "private";
window.asked.length = 0;
byId("sel-durability").value = "best-effort";
await click("btn-global-refresh");
out.mode = window.asked.slice();
""",
    )

    question = t("companion.app.discard_edits_confirm", locale="en")
    assert out == {"asked": [question], "text": "private\ntyped", "mode": [question]}


@needs_node
@pytest.mark.parametrize("mode_refused", [False, True], ids=["saved", "mode-refused"])
def test_a_folder_saved_without_a_reload_is_still_indexed(
    tmp_path: Path, mode_refused: bool
) -> None:
    refusal = 'routes["/api/preferences"] = () => [503, { error: "busy" }];\n'
    out = _run_page(
        tmp_path,
        _SAVE_THEN_NO_STATE
        + (refusal + 'byId("sel-durability").value = "strict";\n' if mode_refused else "")
        + r"""
byId("txt-excluded").value = "private";
await click("btn-save-vault-cfg");
out.sent = calls.filter((c) => c[0] === "/api/sync").length;
""",
    )

    assert out["sent"] == 1


# The panel answers the next read of the state again, and every question is refused.
_REFRESH_AND_SAY_NO: Final[str] = r"""
answer();
window.confirm = (message) => { window.asked.push(message); return false; };
window.asked.length = 0;
await click("btn-global-refresh");
out.asked = window.asked.slice();
"""

_MODE_SAVE_THEN_NO_STATE: Final[str] = r"""
const accept = routes["/api/preferences"];
routes["/api/preferences"] = (body) => {
  routes["/api/state"] = () => [503, { error: "busy" }];
  return accept(body);
};
"""


@needs_node
def test_a_folder_typed_after_the_mode_alone_was_saved_is_an_edit(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _SAVE_THEN_NO_STATE
        + _MODE_SAVE_THEN_NO_STATE
        + r"""
byId("sel-durability").value = "strict";
await click("btn-save-vault-cfg");
byId("txt-excluded").value = "typed";
"""
        + _REFRESH_AND_SAY_NO
        + 'out.text = byId("txt-excluded").value;\n',
    )

    question = t("companion.app.discard_edits_confirm", locale="en")
    assert out == {"asked": [question], "text": "typed"}


@needs_node
@pytest.mark.parametrize("mode_refused", [False, True], ids=["not-sent", "refused"])
def test_a_mode_that_was_not_saved_stays_an_edit_without_a_reload(
    tmp_path: Path, mode_refused: bool
) -> None:
    # Not sent: chosen after the save. Refused: chosen before it, and the profile refused it.
    before = 'byId("sel-durability").value = "strict";\n'
    refusal = 'routes["/api/preferences"] = () => [503, { error: "busy" }];\n'
    out = _run_page(
        tmp_path,
        _SAVE_THEN_NO_STATE
        + (refusal + before if mode_refused else "")
        + 'byId("txt-archive-tags").value = "old";\n'
        + 'await click("btn-save-vault-cfg");\n'
        + ("" if mode_refused else before)
        + _REFRESH_AND_SAY_NO
        + 'out.mode = byId("sel-durability").value;\n',
    )

    question = t("companion.app.discard_edits_confirm", locale="en")
    assert out == {"asked": [question], "mode": "strict"}


@needs_node
def test_what_is_typed_while_a_save_runs_stays_an_edit(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _SAVE_THEN_NO_STATE
        + _MODE_SAVE_THEN_NO_STATE
        + r"""
const write = routes["/api/vault-config"];
routes["/api/vault-config"] = () => {
  byId("txt-excluded").value = "private\nlater";
  byId("txt-archive-tags").value = "later";
  return write();
};
const mode = routes["/api/preferences"];
routes["/api/preferences"] = (body) => {
  byId("sel-durability").value = "best-effort";
  return mode(body);
};
byId("txt-excluded").value = "private";
byId("sel-durability").value = "strict";
await click("btn-save-vault-cfg");
"""
        + _REFRESH_AND_SAY_NO
        + 'out.fields = ["txt-excluded", "txt-archive-tags", "sel-durability"]'
        + ".map((id) => byId(id).value);\n",
    )

    question = t("companion.app.discard_edits_confirm", locale="en")
    assert out == {"asked": [question], "fields": ["private\nlater", "later", "best-effort"]}


@needs_node
@pytest.mark.parametrize("snapshot", ["saved", "{}"], ids=["spelled-by-the-file", "no-snapshot"])
def test_what_was_saved_is_no_edit_without_a_reload(tmp_path: Path, snapshot: str) -> None:
    out = _run_page(
        tmp_path,
        _SAVE_THEN_NO_STATE
        + r"""
routes["/api/vault-config"] = () => {
  STATE.vault_config_snapshot = Object.assign({}, saved);
  routes["/api/state"] = () => [503, { error: "busy" }];
  return [200, { vault_config_snapshot: SNAPSHOT }];
};
byId("txt-excluded").value = "private\n";
await click("btn-save-vault-cfg");
""".replace("SNAPSHOT", snapshot)
        + _REFRESH_AND_SAY_NO
        + 'out.text = byId("txt-excluded").value;\n',
    )

    assert out == {"asked": [], "text": "private"}


@needs_node
@pytest.mark.parametrize("lang", ["en", "fr"])
@pytest.mark.parametrize("second", ["reloaded", "not-reloaded", "update-failed"])
def test_the_message_speaks_of_the_last_reload_only(tmp_path: Path, lang: str, second: str) -> None:
    sync = {
        "reloaded": "answer(); return [200, {}];",
        "not-reloaded": "return [200, {}];",
        "update-failed": 'return [503, { error: "no room" }];',
    }[second]
    out = _run_page(
        tmp_path,
        _SAVE_THEN_NO_STATE
        + f"STATE.i18n = {json.dumps(companion_i18n_bundle(lang))};\n"
        + f'STATE.profile_snapshot.profile.ui_language = "{lang}";\n'
        + "STATE.readiness.index_stats.note_count = 3;\n"
        + 'await click("btn-global-refresh");\n'
        + f'routes["/api/sync"] = () => {{ {sync} }};\n'
        + r"""
byId("txt-excluded").value = "private";
await click("btn-save-vault-cfg");
out.said = byId("status-message").textContent;
out.warned = byId("status-error").textContent;
""",
    )

    def said(key: str, **values: Any) -> str:
        return t(f"companion.{key}", locale=lang, **values)

    saved = said("settings.saved")
    reload_sentence = said("vaults.page_not_reloaded")
    if second == "reloaded":
        updated = said("vaults.index_updated_other", count=3)
        assert out == {"said": f"{saved} {updated}", "warned": ""}
        return
    if second == "not-reloaded":
        message = f"{saved} {said('vaults.index_updated_uncounted')} {reload_sentence}"
    else:
        failure = said("vaults.index_not_updated", message="no room.")
        message = f"{saved} {reload_sentence} {failure}"
    assert out == {"said": "", "warned": said("app.warning_status", message=message)}


# --- the check of the tables, not paid at each refresh -----------------------------


def _count_checks(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    checked: list[Path] = []
    real = doctor.quick_check_index

    def counted(db_path: Path) -> str | None:
        checked.append(db_path)
        return real(db_path)

    monkeypatch.setattr(companion_api, "quick_check_index", counted)
    return checked


def _state_of(profile: Path) -> dict[str, Any]:
    state = asyncio.run(get_companion_state(profile))
    return dict(state["readiness"]["index_stats"])


def test_an_index_that_did_not_move_is_checked_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    checked = _count_checks(monkeypatch)

    first = _state_of(profile)
    second = _state_of(profile)

    assert first == second
    assert first["note_count"] == _NOTES
    assert checked == [db_path]

    status = db_path.stat()
    os.utime(db_path, ns=(status.st_atime_ns, status.st_mtime_ns + 1_000_000_000))
    _state_of(profile)

    assert checked == [db_path, db_path]


def test_a_damaged_index_is_checked_at_every_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, _db_path = _indexed(tmp_path)
    checked: list[Path] = []

    def damaged(db_path: Path) -> str | None:
        checked.append(db_path)
        return "row 1 missing from index"

    monkeypatch.setattr(companion_api, "quick_check_index", damaged)

    assert _state_of(profile)["problem"] == "damaged"
    assert _state_of(profile)["problem"] == "damaged"
    assert len(checked) == 2


def test_the_look_before_an_update_always_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, _db_path = _indexed(tmp_path)
    _state_of(profile)
    checked = _count_checks(monkeypatch)

    asyncio.run(run_companion_sync({}, profile_path=profile))

    assert len(checked) == 1


# --- stored text that is no longer UTF-8 -------------------------------------------


def test_a_search_names_the_damage_of_a_text_that_is_not_utf8(tmp_path: Path) -> None:
    vault, profile, db_path = _indexed(tmp_path)
    (vault / "marked.md").write_text("# Marked\n\nzulu passage Zyxqw here\n", encoding="utf-8")
    asyncio.run(run_companion_sync({"rebuild": True}, profile_path=profile))
    payload = db_path.read_bytes()
    assert b"Zyxqw" in payload
    db_path.write_bytes(payload.replace(b"Zyxqw", b"\xff\xfe\xfd\xfc\xfb"))

    with _serve(profile) as post:
        searched = post("/api/search", {"query": "zulu"})

    assert _cause(searched) == _damaged_answer()
