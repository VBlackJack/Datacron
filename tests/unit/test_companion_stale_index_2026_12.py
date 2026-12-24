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
"""The panel must not keep saying that all is well after it met a damaged index."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import IO, Any, Final

import pytest

from datacron import doctor
from datacron.companion import api as companion_api
from datacron.companion import server as server_module
from datacron.companion.api import (
    companion_i18n_bundle,
    get_companion_doctor,
    get_companion_state,
)
from datacron.config_contract import read_companion_profile
from datacron.core.config import VaultConfig, reset_settings_cache
from datacron.i18n import t
from datacron.indexing.rebuild import rebuild_index_atomic
from datacron.mcp.tools import payloads

from .test_audit_20261221_companion import _run_page, needs_node
from .test_companion_damaged_index_2026_12 import (
    _SAVE_THEN_NO_STATE,
    _break_full_text,
    _cause,
    _damaged_answer,
    _hot_journal,
    _indexed,
    _serve,
    _sqlite_error,
)


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    reset_settings_cache()


# --- the server: what the process has met stays true in the state -------------------


def _problem(profile: Path) -> object:
    stats = asyncio.run(get_companion_state(profile))["readiness"]["index_stats"]
    return stats.get("problem")


def _checks(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[Path], str | None] | None = None
) -> list[bool]:
    """Record the checks of the state, True for a thorough one."""
    made: list[bool] = []
    real = doctor.quick_check_index

    def check(db_path: Path, *, thorough: bool = False) -> str | None:
        made.append(thorough)
        if answer is not None and thorough:
            return answer(db_path)
        return real(db_path, thorough=thorough)

    monkeypatch.setattr(companion_api, "quick_check_index", check)
    return made


def _search(profile: Path) -> tuple[int, object, object]:
    with _serve(profile) as post:
        return _cause(post("/api/search", {"query": "supervision"}))


def _meet_damage_through_a_route(profile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def handler(_payload: Mapping[str, Any], *, profile_path: Path | None) -> None:
        raise _sqlite_error(sqlite3.SQLITE_CORRUPT)

    monkeypatch.setitem(server_module._POST_ROUTES, "/api/compact-memory", handler)
    with _serve(profile) as post:
        status, body = post("/api/compact-memory", {})
    assert (status, body["code"]) == (409, "index_damaged")


def _remembered(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Index with damaged word lists, met by one search."""
    vault, profile, db_path = _indexed(tmp_path)
    _break_full_text(db_path)
    assert _search(profile) == _damaged_answer()
    return vault, profile, db_path


def _move(db_path: Path) -> None:
    status = db_path.stat()
    os.utime(db_path, ns=(status.st_atime_ns, status.st_mtime_ns + 5_000_000_000))


def _search_check(profile: Path) -> dict[str, Any]:
    report = asyncio.run(get_companion_doctor({}, profile_path=profile))
    check: dict[str, Any] = next(
        item for item in report["checks"] if item["name"] == "search_index"
    )
    return check


def test_the_state_says_what_a_search_met_at_no_further_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    _break_full_text(db_path)
    assert _problem(profile) is None

    assert _search(profile) == _damaged_answer()
    made = _checks(monkeypatch)

    assert [_problem(profile), _problem(profile)] == ["damaged", "damaged"]
    assert made == []


def test_damage_met_by_any_request_is_said_until_the_file_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    _break_full_text(db_path)
    _meet_damage_through_a_route(profile, monkeypatch)
    made = _checks(monkeypatch)

    assert [_problem(profile), _problem(profile)] == ["damaged", "damaged"]
    assert made == []
    _move(db_path)
    assert [_problem(profile), _problem(profile)] == ["damaged", "damaged"]
    assert made == [True]


def test_damage_met_in_a_file_that_moved_and_reads_clean_is_forgotten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    _meet_damage_through_a_route(profile, monkeypatch)
    made = _checks(monkeypatch)

    assert _problem(profile) == "damaged"
    assert made == []
    _move(db_path)
    assert _problem(profile) is None
    assert made == [True]
    assert _problem(profile) is None
    assert made.count(True) == 1


def test_the_state_follows_a_diagnosis_that_finds_damage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    _break_full_text(db_path)

    check = _search_check(profile)
    made = _checks(monkeypatch)

    assert check["details"]["damaged"] is True
    assert _problem(profile) == "damaged"
    assert made == []


def _empty_file(db_path: Path, _monkeypatch: pytest.MonkeyPatch) -> None:
    db_path.write_bytes(b"")


def _refused_opening(_db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(_path: Path) -> int:
        error = sqlite3.OperationalError("unable to open database file")
        error.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN
        raise error

    monkeypatch.setattr(doctor, "_read_index_count", refused)


def _locked_index(_db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def locked(_path: Path) -> int:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(doctor, "_read_index_count", locked)


@pytest.mark.parametrize("unreadable", [_empty_file, _refused_opening, _locked_index])
def test_an_index_that_only_cannot_be_read_is_not_called_damaged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unreadable: Callable[[Path, pytest.MonkeyPatch], None],
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    unreadable(db_path, monkeypatch)

    check = _search_check(profile)

    assert check["details"].get("damaged") is not True
    assert str(db_path) not in companion_api._DAMAGED_INDEX
    assert _problem(profile) is None


def test_a_diagnosis_of_another_index_does_not_mark_the_one_of_the_panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _vault, profile, db_path = _indexed(tmp_path / "a")
    _other, _other_profile, other_db = _indexed(tmp_path / "b")
    _break_full_text(other_db)
    monkeypatch.setattr(doctor, "sidecar_index_db", lambda *_args, **_kwargs: other_db)

    check = _search_check(profile)

    assert (check["status"], check["details"]["db_path"]) == ("error", str(other_db))
    assert str(db_path) not in companion_api._DAMAGED_INDEX
    assert str(other_db) not in companion_api._DAMAGED_INDEX
    assert _problem(profile) is None


def _finds(_db_path: Path) -> str | None:
    return "broken"


def _raises_corrupt(_db_path: Path) -> str | None:
    raise _sqlite_error(sqlite3.SQLITE_CORRUPT)


@pytest.mark.parametrize("answer", [_finds, _raises_corrupt], ids=["finding", "raises"])
def test_a_file_that_moved_is_checked_thoroughly_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: Callable[[Path], str | None]
) -> None:
    _vault, profile, db_path = _remembered(tmp_path)
    _move(db_path)
    made = _checks(monkeypatch, answer)

    assert _problem(profile) == "damaged"
    assert made == [True]
    assert _problem(profile) == "damaged"
    assert made == [True]


def test_a_rebuild_from_the_panel_ends_the_memory_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, _db_path = _remembered(tmp_path)
    assert _problem(profile) == "damaged"

    with _serve(profile) as post:
        rebuilt, _body = post("/api/sync", {"rebuild": True})
    made = _checks(monkeypatch)

    assert rebuilt == 200
    assert _problem(profile) is None
    assert True not in made


def test_a_rebuild_by_another_program_is_recognised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, profile, db_path = _remembered(tmp_path)
    assert _problem(profile) == "damaged"
    _root, settings = companion_api._build_runtime_settings(read_companion_profile(profile).profile)

    asyncio.run(rebuild_index_atomic(vault.resolve(), settings, VaultConfig()))
    _move(db_path)
    made = _checks(monkeypatch)

    assert _problem(profile) is None
    assert made.count(True) == 1
    assert _problem(profile) is None
    assert made.count(True) == 1


def test_the_mark_is_that_of_the_file_before_the_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)

    async def moved_then_damaged(*_args: object, **_kwargs: object) -> dict[str, Any]:
        _move(db_path)
        causes = payloads._INTERNAL_CAUSES.get()
        assert causes is not None
        causes.append(_sqlite_error(sqlite3.SQLITE_CORRUPT))
        return {"error": {"message": "internal error"}}

    monkeypatch.setattr(companion_api, "search_text_impl", moved_then_damaged)
    assert _search(profile) == _damaged_answer()
    made = _checks(monkeypatch)

    assert _problem(profile) is None
    assert made == [True]


def test_damage_no_check_can_see_is_still_remembered(tmp_path: Path) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    connection = sqlite3.connect(db_path)
    connection.execute("UPDATE chunks_fts SET header_path = CAST(X'FFFE' AS TEXT);")
    connection.commit()
    connection.close()
    assert doctor.quick_check_index(db_path, thorough=True) is None
    assert _problem(profile) is None

    assert _search(profile) == _damaged_answer()

    assert _problem(profile) == "damaged"


def test_a_lock_during_the_thorough_check_is_raised_and_forgets_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _remembered(tmp_path)
    _move(db_path)

    def locked(_db_path: Path) -> str | None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        _checks(patched, locked)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            asyncio.run(get_companion_state(profile))

    assert _problem(profile) == "damaged"


def test_remembered_damage_does_not_refuse_the_update_that_clears_a_journal(
    tmp_path: Path,
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    journal = _hot_journal(db_path)
    companion_api._DAMAGED_INDEX[str(db_path)] = companion_api._index_mark(db_path)

    with _serve(profile) as post:
        updated, _body = post("/api/sync", {})
        gone = not journal.exists()
        rebuilt, _stats = post("/api/sync", {"rebuild": True})

    assert (updated, gone, rebuilt) == (200, True, 200)
    assert _problem(profile) is None


def test_a_clean_check_does_not_erase_a_newer_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _remembered(tmp_path)
    _move(db_path)

    def met_again_meanwhile(path: Path) -> str | None:
        companion_api._DAMAGED_INDEX[str(path)] = (1, 2)
        return None

    _checks(monkeypatch, met_again_meanwhile)

    assert _problem(profile) is None
    assert companion_api._DAMAGED_INDEX[str(db_path)] == (1, 2)


def test_the_memory_belongs_to_one_index_file(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _vault_a, profile_a, _db_a = _remembered(tmp_path / "a")
    _vault_b, profile_b, _db_b = _indexed(tmp_path / "b")
    profile = tmp_path / "panel.json"

    said = []
    for source in (profile_a, profile_b, profile_a):
        profile.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        said.append(_problem(profile))

    assert said == ["damaged", None, "damaged"]


# --- the page ----------------------------------------------------------------------

_PAGE_SETUP: Final[str] = r"""
const DAMAGED = { note_count: 0, chunk_count: 0, generation: 0, problem: "damaged" };
const HEALTHY = { note_count: 3, chunk_count: 3, generation: 1 };
STATE.readiness.vault_ready = true;
STATE.readiness.vault_mode = "single";
STATE.readiness.index_stats = HEALTHY;
const check = (status, details) => [200, { overall: status === "ok" ? "ok" : "error",
  checks: [{ name: "search_index", status: status, summary: "INDEX " + status,
    details: details || {} }] }];
routes["/api/doctor"] = () => check("ok");
routes["/api/stats"] = () => [200, {}];
const nav = byId("nav-doctor");
nav.attrs["data-tab"] = "doctor";
document.querySelectorAll = (s) => (s === ".nav-btn" ? [nav] : []);
windowListeners["DOMContentLoaded"]();
await settle();
calls.length = 0;
const asked = (path) => calls.filter((c) => c[0] === path).length;
const reads = () => asked("/api/state");
const home = () => [byId("home-status-badge").textContent, byId("home-verdict").textContent,
  byId("vaults-index-damaged").hidden ? "" : byId("vaults-index-damaged").textContent];
const shown = () => byId("doctor-checks").textContent;
// As the panel does since it remembers: once met, the damage is in the state.
const refuse = (error) => () => {
  STATE.readiness.index_stats = DAMAGED;
  return [409, { error: error, code: "index_damaged" }];
};
const finds = () => {
  STATE.readiness.index_stats = DAMAGED;
  return check("error", { present: true, damaged: true });
};
const changeLanguage = async (lang, bundle) => {
  byId("lang-select").value = lang;
  routes["/api/preferences"] = () => {
    STATE.profile_snapshot.profile.ui_language = lang;
    return [200, { i18n: bundle || STATE.i18n, profile_snapshot: STATE.profile_snapshot }];
  };
  byId("lang-select").listeners.change.forEach((fn) => fn());
  await settle();
};
"""


def _damage_words(lang: str = "en", *, read_only: bool = False) -> list[str]:
    key = "verdict_index_damaged_read_only" if read_only else "verdict_index_damaged"
    sentence = t(f"companion.home.{key}", locale=lang)
    return [t("companion.home.status_index_damaged", locale=lang), sentence, sentence]


@needs_node
@pytest.mark.parametrize("read_only", [False, True], ids=["writable", "read-only"])
@pytest.mark.parametrize("action", ["update", "search"])
def test_a_refusal_for_damage_brings_the_state_that_names_it(
    tmp_path: Path, action: str, read_only: bool
) -> None:
    words = _damage_words(read_only=read_only)
    button = "btn-sync-inc" if action == "update" else "btn-search-run"
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + f"""
STATE.read_only = {json.dumps(read_only)};
await click("btn-global-refresh");
calls.length = 0;
routes["/api/sync"] = refuse({json.dumps(words[1])});
routes["/api/search"] = refuse({json.dumps(words[1])});
byId("inp-search-query").value = "q";
await click("{button}");
out.home = home();
out.bar = byId("status-error").textContent;
out.reads = reads();
""",
    )

    assert out["bar"].endswith(words[1])
    assert (out["home"], out["reads"]) == (words, 1)


@needs_node
def test_a_green_result_is_not_kept_after_a_refusal_for_damage(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
await click("nav-doctor");
routes["/api/sync"] = refuse("REFUSED");
routes["/api/doctor"] = () => check("error", { present: true, damaged: true });
await click("btn-sync-inc");
calls.length = 0;
await click("nav-doctor");
out.asked = asked("/api/doctor");
out.shown = shown();
""",
    )

    assert out["asked"] == 1
    assert "INDEX error" in out["shown"]
    assert "INDEX ok" not in out["shown"]


@needs_node
def test_the_reload_after_a_refusal_keeps_what_was_typed_and_chosen(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
byId("inp-vault").value = "typed-folder";
byId("txt-excluded").value = "typed/**";
byId("inp-search-query").value = "typed words";
const ids = ["inp-vault", "txt-excluded", "inp-search-query", "sel-mcp-client",
  "sel-mcp-scope", "sel-migrate-scope"];
["sel-mcp-client", "sel-mcp-scope", "sel-migrate-scope"].forEach((id) => {
  const options = byId(id).options;
  if (options.length) byId(id).value = options[options.length - 1].value;
});
document.activeElement = byId("inp-search-query");
const before = ids.map((id) => byId(id).value);
routes["/api/search"] = refuse("REFUSED");
await click("btn-search-run");
out.same = ids.map((id, i) => byId(id).value === before[i]);
out.focus = document.activeElement.id;
""",
    )

    assert out == {"same": [True] * 6, "focus": "inp-search-query"}


@needs_node
def test_a_page_that_already_says_damaged_does_not_read_again(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
STATE.readiness.index_stats = DAMAGED;
await click("btn-global-refresh");
calls.length = 0;
routes["/api/sync"] = refuse("REFUSED");
await click("btn-sync-inc");
out.reads = reads();
out.bar = byId("status-error").textContent;
""",
    )

    assert out["bar"].endswith("REFUSED")
    assert out["reads"] == 0


@needs_node
def test_a_read_that_fails_after_a_refusal_stays_quiet(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
routes["/api/state"] = () => [503, { error: "busy" }];
routes["/api/sync"] = refuse("REFUSED");
await click("btn-sync-inc");
out.reads = reads();
out.bar = byId("status-error").textContent;
out.badge = home()[0];
""",
    )

    assert out["bar"].endswith("REFUSED")
    assert (out["reads"], out["badge"]) == (1, t("companion.home.state_old", locale="en"))


_AFTER_THE_DIAGNOSIS: Final[str] = r"""
out.reads = reads();
out.asked = asked("/api/doctor");
out.home = home();
out.loaded = DOCTOR_LOADED;
out.shown = shown().includes("INDEX error");
"""


@needs_node
def test_a_diagnosis_that_finds_damage_brings_the_state_and_keeps_its_result(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + 'routes["/api/doctor"] = finds;\nawait click("btn-doctor-run");\n'
        + _AFTER_THE_DIAGNOSIS,
    )

    assert out == {
        "reads": 1,
        "asked": 1,
        "home": _damage_words(),
        "loaded": True,
        "shown": True,
    }


@needs_node
def test_a_diagnosis_run_by_a_language_change_brings_the_state_too(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
await click("btn-doctor-run");
calls.length = 0;
routes["/api/doctor"] = finds;
await changeLanguage("en");
"""
        + _AFTER_THE_DIAGNOSIS,
    )

    # One read for the card of the backups, one for the diagnosis.
    assert out == {
        "reads": 2,
        "asked": 1,
        "home": _damage_words(),
        "loaded": True,
        "shown": True,
    }


@needs_node
def test_a_diagnosis_and_a_state_that_keep_disagreeing_do_not_loop(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
STATE.readiness.index_stats = DAMAGED;
await click("btn-global-refresh");
calls.length = 0;
await click("btn-doctor-run");
out.first = [reads(), asked("/api/doctor"), DOCTOR_LOADED];
await click("btn-doctor-run");
out.second = [reads(), asked("/api/doctor"), DOCTOR_LOADED];
""",
    )

    assert out == {"first": [1, 1, True], "second": [2, 2, True]}


@needs_node
def test_a_diagnosis_that_finds_the_index_readable_follows_a_repair(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
out.normal = home();
STATE.readiness.index_stats = DAMAGED;
await click("btn-global-refresh");
STATE.readiness.index_stats = HEALTHY;
await click("btn-doctor-run");
out.after = home();
""",
    )

    assert out["after"] == out["normal"]


@needs_node
def test_a_diagnosis_that_proves_nothing_new_reads_no_state(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
const answers = [check("ok"), check("error", { present: true, damaged: false }),
  check("error", { present: true }), check("warn", { present: true }),
  check("warn", { present: false })];
for (const answer of answers) {
  routes["/api/doctor"] = () => answer;
  await click("btn-doctor-run");
}
out.reads = reads();
out.asked = asked("/api/doctor");
""",
    )

    assert out == {"reads": 0, "asked": 5}


@needs_node
def test_a_refused_figure_does_not_drop_the_diagnosis_just_drawn(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
routes["/api/doctor"] = finds;
routes["/api/stats"] = refuse("REFUSED");
await click("btn-doctor-run");
"""
        + _AFTER_THE_DIAGNOSIS,
    )

    assert out == {
        "reads": 1,
        "asked": 1,
        "home": _damage_words(),
        "loaded": True,
        "shown": True,
    }


@needs_node
def test_a_language_change_does_not_drop_the_damage_it_reads(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + f"""
STATE.readiness.index_stats = DAMAGED;
await changeLanguage("fr", {json.dumps(companion_i18n_bundle("fr"))});
out.home = home();
out.reads = reads();
""",
    )

    assert out == {"home": _damage_words("fr"), "reads": 1}


@needs_node
def test_a_late_answer_does_not_cover_a_newer_state(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
out.normal = home();
const real = apiCall;
let release;
const gate = new Promise((resolve) => { release = resolve; });
let held = true;
apiCall = async (...args) => {
  const hold = held && args[0] === "/api/state";
  if (hold) held = false;
  const answer = await real(...args);
  if (hold) await gate;
  return answer;
};
STATE.readiness.index_stats = DAMAGED;
const late = redrawBackup();
STATE.readiness.index_stats = HEALTHY;
await refreshState("");
release();
await late;
out.after = home();
""",
    )

    assert out["after"] == out["normal"]


@needs_node
def test_a_save_does_not_claim_a_page_that_was_reloaded_was_not(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _SAVE_THEN_NO_STATE
        + r"""
routes["/api/sync"] = () => {
  answer();
  STATE.readiness.index_stats = { note_count: 0, chunk_count: 0, generation: 0,
    problem: "damaged" };
  return [409, { error: "REFUSED", code: "index_damaged" }];
};
STATE.readiness.vault_ready = true;
await click("btn-global-refresh");
byId("txt-excluded").value = "private";
await click("btn-save-vault-cfg");
out.said = byId("status-error").textContent + byId("status-message").textContent;
""",
    )

    assert "REFUSED" in out["said"]
    assert t("companion.vaults.page_not_reloaded", locale="en") not in out["said"]


@needs_node
@pytest.mark.parametrize(("status", "reads"), [(400, 1), (409, 0)], ids=["refusal", "question"])
def test_a_missing_folder_is_still_read_again(tmp_path: Path, status: int, reads: int) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + f"""
routes["/api/sync"] = () => [{status}, {{ error: "gone", code: "folder_missing" }}];
await click("btn-sync-inc");
out.reads = reads();
""",
    )

    assert out == {"reads": reads}


# --- damage that SQLite meets and its quick check passes ----------------------------


def _stale_index_entry(db_path: Path) -> None:
    """Change a row while its index is hidden: the index keeps the entry of the old value."""
    connection = sqlite3.connect(db_path)
    name = "notes_writer_version"
    select = "SELECT type, name, tbl_name, rootpage, sql FROM sqlite_master WHERE name = ?;"
    entry = connection.execute(select, (name,)).fetchone()
    connection.execute("PRAGMA writable_schema = ON;")
    connection.execute("DELETE FROM sqlite_master WHERE name = ?;", (name,))
    connection.commit()
    connection.close()
    connection = sqlite3.connect(db_path)
    connection.execute("UPDATE notes SET writer_version = writer_version || 'x';")
    connection.execute("PRAGMA writable_schema = ON;")
    connection.execute("INSERT INTO sqlite_master VALUES (?, ?, ?, ?, ?);", entry)
    connection.commit()
    connection.close()


def _update_meets_damage(tmp_path: Path) -> tuple[Path, Path]:
    vault, profile, db_path = _indexed(tmp_path)
    _stale_index_entry(db_path)
    assert doctor.quick_check_index(db_path, thorough=True) is None
    assert _problem(profile) is None
    (vault / "note-00.md").write_text("# Note 0\n\nchanged words\n", encoding="utf-8")
    with _serve(profile) as post:
        assert _cause(post("/api/sync", {})) == _damaged_answer()
    return profile, db_path


def test_the_state_keeps_the_damage_an_update_met(tmp_path: Path) -> None:
    profile, _db_path = _update_meets_damage(tmp_path)

    assert [_problem(profile), _problem(profile)] == ["damaged", "damaged"]


def test_a_diagnosis_does_not_call_readable_what_a_request_could_not_read(
    tmp_path: Path,
) -> None:
    profile, db_path = _update_meets_damage(tmp_path)

    report = asyncio.run(get_companion_doctor({}, profile_path=profile))

    check = next(item for item in report["checks"] if item["name"] == "search_index")
    assert (report["overall"], check["status"], check["details"]["damaged"]) == (
        "error",
        "error",
        True,
    )
    assert check["details"]["db_path"] == str(db_path)
    assert check["remediation"] == (
        "Close your AI assistants, open the Vaults & Index page, then click Rebuild the "
        "whole index."
    )
    assert _problem(profile) == "damaged"


def test_a_clean_diagnosis_ends_what_only_a_check_had_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, _db_path = _indexed(tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(doctor, "quick_check_index", lambda *_args, **_kwargs: "broken")
        assert _search_check(profile)["details"]["damaged"] is True
    assert _problem(profile) == "damaged"

    assert _search_check(profile)["status"] == "ok"

    assert _problem(profile) is None


# --- a line that only says that SQLite could not look -------------------------------

_IO_PAGE: Final[str] = f"Tree 3 page 9: unable to get the page. error code={sqlite3.SQLITE_IOERR}"
_CORRUPT_PAGE: Final[str] = (
    f"Tree 3 page 9: unable to get the page. error code={sqlite3.SQLITE_CORRUPT}"
)
_FTS_UNVALIDATED: Final[str] = (
    "unable to validate the inverted index for FTS5 table main.chunks_fts: "
)
_FTS_READ_ONLY: Final[str] = _FTS_UNVALIDATED + "attempt to write a readonly database"
_FTS_IO: Final[str] = _FTS_UNVALIDATED + "disk I/O error"
_NO_PAGE: Final[str] = "failed to get page 7"
_NEVER_USED: Final[str] = "Page 4 is never used"


def _sqlite_says(monkeypatch: pytest.MonkeyPatch, *rows: str) -> None:
    """Make every quick_check of the doctor answer these rows."""

    class Connection:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._real = sqlite3.connect(*args, **kwargs)

        def execute(self, sql: str) -> Any:
            if sql.startswith("PRAGMA quick_check"):
                marks = ", ".join(["(?)"] * len(rows))
                return self._real.execute(f"VALUES {marks};", rows)
            return self._real.execute(sql)

        def close(self) -> None:
            self._real.close()

    monkeypatch.setattr(
        doctor,
        "sqlite3",
        SimpleNamespace(**{**vars(sqlite3), "connect": Connection}),
    )


@pytest.mark.parametrize("line", [_IO_PAGE, _FTS_IO], ids=["page", "full-text"])
def test_a_line_that_says_sqlite_could_not_look_is_said_but_not_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)

    with monkeypatch.context() as patched:
        _sqlite_says(patched, line)
        check = _search_check(profile)
        made = _checks(patched)
        assert [_problem(profile), _problem(profile)] == ["damaged", "damaged"]
        # No mark is stored for such a read: every read of the state looks again.
        assert made == [False, False]
        with _serve(profile) as post:
            assert _cause(post("/api/sync", {})) == _damaged_answer()

    assert (check["status"], check["details"]["damaged"]) == ("error", False)
    assert str(db_path) not in companion_api._DAMAGED_INDEX
    made = _checks(monkeypatch)
    assert [_problem(profile), _problem(profile)] == [None, None]
    # One look finds the index healthy, and the next read trusts it.
    assert made == [False]
    with _serve(profile) as post:
        updated, _body = post("/api/sync", {})
    assert updated == 200


@pytest.mark.parametrize(
    "rows",
    [
        (_CORRUPT_PAGE,),
        (_FTS_IO, _NEVER_USED),
        (_FTS_READ_ONLY, _NEVER_USED),
    ],
    ids=["corrupt-page", "beside-full-text", "beside-read-only-full-text"],
)
def test_damage_beside_a_line_that_could_not_look_is_still_damage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: tuple[str, ...]
) -> None:
    _vault, profile, _db_path = _indexed(tmp_path)
    _sqlite_says(monkeypatch, *rows)

    assert _search_check(profile)["details"]["damaged"] is True
    assert _problem(profile) == "damaged"


@pytest.mark.parametrize(
    ("rows", "unread"),
    [
        ((_IO_PAGE, "row 3 missing from index chunk_lookup_note_id"), _IO_PAGE),
        (("*** in database main ***\n" + _IO_PAGE + "\n" + _NEVER_USED,), _IO_PAGE),
        (("wrong # of entries in index chunk_lookup_note_id", _IO_PAGE), _IO_PAGE),
        (("*** in database main ***\n" + _NO_PAGE + "\n" + _NEVER_USED,), _NO_PAGE),
        ((_FTS_IO, _NEVER_USED, _NO_PAGE), _NO_PAGE),
    ],
    ids=["a-later-row", "one-row", "an-earlier-row", "failed-to-get", "after-full-text"],
)
def test_the_lines_that_follow_a_page_not_read_are_not_damage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: tuple[str, ...], unread: str
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    _sqlite_says(monkeypatch, *rows)

    check = _search_check(profile)

    assert check["details"]["damaged"] is False
    assert unread in check["summary"]
    assert str(db_path) not in companion_api._DAMAGED_INDEX
    assert _problem(profile) == "damaged"


def test_the_state_runs_no_check_after_the_first_line_it_finds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    connection = sqlite3.connect(db_path)
    try:
        (tables,) = connection.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND rootpage > 0;"
        ).fetchone()
    finally:
        connection.close()
    assert tables > 1
    checked: list[str] = []

    class Connection:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._real = sqlite3.connect(*args, **kwargs)

        def execute(self, sql: str) -> Any:
            if not sql.startswith("PRAGMA quick_check"):
                return self._real.execute(sql)
            checked.append(sql)
            row = _NEVER_USED if len(checked) == 1 else "ok"
            return self._real.execute("VALUES (?);", (row,))

        def close(self) -> None:
            self._real.close()

    monkeypatch.setattr(
        doctor, "sqlite3", SimpleNamespace(**{**vars(sqlite3), "connect": Connection})
    )

    assert _problem(profile) == "damaged"
    assert len(checked) == 1


def test_a_table_that_cannot_be_checked_does_not_hide_the_damage_of_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, _db_path = _indexed(tmp_path)
    checked: list[str] = []

    class Connection:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._real = sqlite3.connect(*args, **kwargs)

        def execute(self, sql: str) -> Any:
            if not sql.startswith("PRAGMA quick_check"):
                return self._real.execute(sql)
            checked.append(sql)
            if len(checked) > 1:
                raise _sqlite_error(sqlite3.SQLITE_IOERR)
            return self._real.execute("VALUES (?);", (_NEVER_USED,))

        def close(self) -> None:
            self._real.close()

    monkeypatch.setattr(
        doctor, "sqlite3", SimpleNamespace(**{**vars(sqlite3), "connect": Connection})
    )

    assert _problem(profile) == "damaged"
    assert len(checked) == 1


def test_a_diagnosis_that_could_not_read_makes_the_next_state_look_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    assert _problem(profile) is None
    made = _checks(monkeypatch)
    assert _problem(profile) is None
    assert made == []
    mark = companion_api._index_mark(db_path)

    with monkeypatch.context() as patched:
        _sqlite_says(patched, _IO_PAGE)
        assert _search_check(profile)["details"]["damaged"] is False
        assert companion_api._index_mark(db_path) == mark
        assert _problem(profile) == "damaged"

    assert made == [False]


def _set_range_lock(handle: IO[bytes], start: int, size: int, *, locked: bool) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(start)
        mode = msvcrt.LK_NBLCK if locked else msvcrt.LK_UNLCK
        msvcrt.locking(handle.fileno(), mode, size)
    else:
        raise NotImplementedError("byte-range locks are those of Windows")


def _lock_page(db_path: Path, name: str) -> Iterator[None]:
    """Make Windows refuse every read of the first page of one table or index."""
    connection = sqlite3.connect(db_path)
    size = connection.execute("PRAGMA page_size;").fetchone()[0]
    select = "SELECT rootpage FROM sqlite_master WHERE name = ?;"
    page = connection.execute(select, (name,)).fetchone()[0]
    connection.close()
    with db_path.open("r+b") as handle:
        _set_range_lock(handle, (page - 1) * size, size, locked=True)
        try:
            yield
        finally:
            _set_range_lock(handle, (page - 1) * size, size, locked=False)


# An empty index gives the line of the page alone. The other one gives also the lines
# that follow from it, which SQLite words like damage.
@pytest.mark.skipif(sys.platform != "win32", reason="needs the byte-range locks of Windows")
@pytest.mark.parametrize("name", ["note_frontmatter_lookup", "sqlite_autoindex_ulid_paths_1"])
def test_a_page_that_really_cannot_be_read_is_said_and_not_remembered(
    tmp_path: Path, name: str
) -> None:
    _vault, profile, db_path = _indexed(tmp_path)
    assert _problem(profile) is None

    with contextmanager(_lock_page)(db_path, name):
        check = _search_check(profile)
        during = _problem(profile)

    assert "unable to get the page" in check["summary"]
    assert check["details"]["damaged"] is False
    assert during == "damaged"
    assert str(db_path) not in companion_api._DAMAGED_INDEX
    assert _problem(profile) is None


def test_a_full_text_check_refused_to_a_read_only_connection_walks_the_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _vault, profile, _db_path = _indexed(tmp_path / "a")
    _other, broken_profile, broken_db = _indexed(tmp_path / "b")
    _break_full_text(broken_db)
    _sqlite_says(monkeypatch, _FTS_READ_ONLY)

    assert _search_check(profile)["status"] == "ok"
    assert _search_check(broken_profile)["details"]["damaged"] is True


def test_a_confirmation_that_could_not_look_forgets_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _vault, profile, db_path = _remembered(tmp_path)
    _move(db_path)
    made = _checks(monkeypatch, lambda _path: _IO_PAGE)

    assert [_problem(profile), _problem(profile)] == ["damaged", "damaged"]
    assert made == [True, True]


def test_a_cold_journal_does_not_leave_the_two_buttons_refusing_each_other(
    tmp_path: Path,
) -> None:
    _vault, profile, db_path = _remembered(tmp_path)
    journal = db_path.with_name(f"{db_path.name}-journal")
    journal.write_bytes(bytes(512))

    with _serve(profile) as post:
        first, _refusal = post("/api/sync", {"rebuild": True})
        updated, _body = post("/api/sync", {})
        gone = not journal.exists()
        rebuilt, _stats = post("/api/sync", {"rebuild": True})

    assert (first, updated, gone, rebuilt) == (409, 200, True, 200)
    assert _problem(profile) is None


# --- the page: what the read for a refusal or a diagnosis must leave -----------------


@needs_node
def test_a_refusal_for_damage_is_not_blamed_on_a_vault_yaml_repaired_since(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
STATE.vault_config_snapshot.valid = false;
await click("btn-global-refresh");
STATE.vault_config_snapshot.valid = true;
calls.length = 0;
routes["/api/search"] = refuse("REFUSED");
byId("inp-search-query").value = "q";
await click("btn-search-run");
out.bar = byId("status-error").textContent;
out.home = home();
out.reads = reads();
out.box = byId("search-results-list").textContent;
""",
    )

    assert out["bar"].endswith("REFUSED")
    assert (out["home"], out["reads"]) == (_damage_words(), 1)
    assert out["box"].startswith(_damage_words()[1])


@needs_node
@pytest.mark.parametrize("path", ["diagnosis", "language"])
def test_the_read_for_a_diagnosis_keeps_the_reset_that_was_asked_for(
    tmp_path: Path, path: str
) -> None:
    run = (
        'routes["/api/doctor"] = finds;\nawait click("btn-doctor-run");'
        if path == "diagnosis"
        else 'await click("btn-doctor-run");\nrouteDamage();\nawait changeLanguage("en");'
    )
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
const routeDamage = () => { routes["/api/doctor"] = finds; };
STATE.vault_config_snapshot.valid = false;
await click("btn-global-refresh");
const box = byId("chk-vault-cfg-reset");
box.checked = true;
(box.listeners.change || []).forEach((fn) => fn());
byId("txt-excluded").value = "typed/**";
"""
        + run
        + r"""
out.damaged = shownDamage();
out.ticked = box.checked;
out.field = [byId("txt-excluded").value, Boolean(byId("txt-excluded").disabled)];
out.save = Boolean(byId("btn-save-vault-cfg").disabled);
""",
    )

    assert out == {"damaged": True, "ticked": True, "field": ["typed/**", False], "save": False}


@needs_node
def test_the_read_for_a_diagnosis_does_not_tick_the_reset_of_another_file(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
STATE.vault_config_snapshot.valid = false;
await click("btn-global-refresh");
byId("chk-vault-cfg-reset").checked = true;
STATE.vault_config_snapshot.content_hash = "changed";
routes["/api/doctor"] = finds;
await click("btn-doctor-run");
out.ticked = byId("chk-vault-cfg-reset").checked;
""",
    )

    assert out == {"ticked": False}


@needs_node
@pytest.mark.parametrize("path", ["diagnosis", "language"])
def test_the_read_for_a_diagnosis_keeps_what_earlier_actions_said(
    tmp_path: Path, path: str
) -> None:
    run = (
        'routes["/api/doctor"] = finds;\nawait click("btn-doctor-run");'
        if path == "diagnosis"
        else 'await click("btn-doctor-run");\nroutes["/api/doctor"] = finds;\n'
        'await changeLanguage("en");'
    )
    out = _run_page(
        tmp_path,
        _PAGE_SETUP
        + r"""
renderMcpSetup({ installed: [{ display_name: "ASSISTANT", scope: "user", installed: false,
  detail: "DETAIL" }], warnings: ["WARNING"] });
byId("backup-result").textContent = "LEFT OUT";
"""
        + run
        + r"""
out.damaged = shownDamage();
const said = byId("mcp-targets-box").textContent;
out.configure = ["ASSISTANT", "DETAIL", "WARNING"].map((word) => said.includes(word));
out.backup = byId("backup-result").textContent;
""",
    )

    # A change of language writes the line of the backup off before any diagnosis.
    backup = "LEFT OUT" if path == "diagnosis" else ""
    assert out == {"damaged": True, "configure": [True] * 3, "backup": backup}


def test_a_row_of_several_findings_gives_each_of_them_and_no_empty_one() -> None:
    rows = [f"*** in database main ***\n{_NEVER_USED}\n{_NO_PAGE}\n", "ok\n"]
    values = ", ".join(f"('{row}')" for row in rows)

    connection = sqlite3.connect(":memory:")
    try:
        findings = list(doctor._quick_check_lines(connection, [f"VALUES {values};"]))
    finally:
        connection.close()

    assert findings == [_NEVER_USED, _NO_PAGE]
