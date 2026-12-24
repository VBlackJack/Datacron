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
"""Settings, migration, diagnostics and the words of the panel."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

from datacron.backup.settings import ENV_BACKUP_CONFIG
from datacron.companion import api, backups
from datacron.companion.api import (
    companion_i18n_bundle,
    get_companion_doctor,
    get_companion_state,
)
from datacron.companion.inbox import _split_header, _technical_changes
from datacron.companion.ui import render_companion_html
from datacron.config_contract import VAULT_CONFIG_MAX_BYTES, ConfigValidationError
from datacron.core.config import get_settings, reset_settings_cache
from datacron.core.scope import SingleTenantVaultScope
from datacron.i18n import t
from datacron.installers.mcp_clients import client_display_name

from .test_audit_20261221_companion import _run_page as _run_wired
from .test_companion_backups_2026_12 import _LIGHT, _Machine
from .test_companion_backups_use_2026_12 import _LISTED
from .test_companion_true_states import _STATE_JS, _profile, _run_page, needs_node


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial", "DATACRON_WRITE_PATHS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    reset_settings_cache()


_QUIET = r"""
const sent = [];
apiCall = async (path, method, body) => { sent.push([path, body || null]); return {}; };
refreshState = async () => {};
renderMcpSetup = () => {};
announceMcpSetup = () => {};
const value = (id, text) => { document.getElementById(id).value = text; };
const bar = () => document.getElementById("status-error").textContent ||
  document.getElementById("status-message").textContent;
"""


# --- what was false or could harm -------------------------------------------------


@needs_node
def test_configure_without_a_vault_asks_nothing(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + _QUIET
        + r"""
APP_STATE = state({ readiness: unset, mcp_targets: [] });
value("sel-mcp-client", "all"); value("sel-mcp-scope", "user");
await runMcpSetup();
out.asked = asked.length;
out.sent = sent.length;
out.bar = bar();
""",
    )

    assert (out["asked"], out["sent"]) == (0, 0)
    assert "Choose a notes folder first." in out["bar"]


@needs_node
def test_the_folder_scope_is_refused_before_the_question_when_it_would_write_nothing(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + _QUIET
        + r"""
const desktop = { client_id: "claude-desktop", display_name: "Claude Desktop", scope: "user",
  registration: "not_registered", write: false };
APP_STATE = state({ mcp_targets: [desktop] });
value("sel-mcp-client", "all"); value("sel-mcp-scope", "project");
await runMcpSetup();
out.alone = [asked.length, sent.length, bar()];
APP_STATE = state({ mcp_targets: [desktop, { client_id: "claude-code",
  display_name: "Claude Code", scope: "project", registration: "no_config_file",
  write: false }] });
await runMcpSetup();
out.both = [asked.length, sent.length];
""",
    )

    asked, sent, bar = out["alone"]
    assert (asked, sent) == (0, 0)
    assert "no setting inside a single folder for Claude Desktop" in bar
    assert out["both"] == [1, 1]


@needs_node
def test_an_old_error_does_not_stay_after_the_next_action(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
refreshActionAvailability = () => {};
setStatus("Nothing was saved.", true);
await runAction(null, async () => {});
out.bar = document.getElementById("status-error").textContent;
""",
    )

    assert out["bar"] == ""


@pytest.mark.parametrize(
    ("content", "empty"),
    [("", True), ("# only a comment\n", True), ("- a list\n", False), ("vault: [\n", False)],
)
def test_the_state_tells_an_empty_settings_file_from_a_broken_one(
    tmp_path: Path, content: str, empty: bool
) -> None:
    vault = tmp_path / "vault"
    (vault / ".datacron").mkdir(parents=True)
    (vault / ".datacron" / "VAULT.yaml").write_text(content, "utf-8")

    state = asyncio.run(get_companion_state(_profile(tmp_path, vault_path=str(vault))))

    assert state["vault_config_snapshot"]["valid"] is False
    assert state["vault_config_snapshot"]["empty"] is empty


@needs_node
@pytest.mark.parametrize("empty", [True, False])
def test_the_reset_question_announces_only_what_the_file_holds(tmp_path: Path, empty: bool) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + _QUIET
        + f"""
APP_STATE = state({{}});
renderVaultCfg({{ valid: false, empty: {json.dumps(empty)}, present: true,
  content_hash: "h", values: {{}}, errors: [] }});
document.getElementById("chk-vault-cfg-reset").checked = true;
value("sel-durability", ""); value("txt-query-exp", "{{}}");
answer = false;
await saveVaultConfig();
out.asked = asked.slice();
""",
    )

    (question,) = out["asked"]
    assert ("holds no setting" in question) is empty
    assert ("identity" in question) is not empty


def _checks(tmp_path: Path) -> dict[str, dict[str, Any]]:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Note\n", "utf-8")
    report = asyncio.run(
        get_companion_doctor(
            profile_path=_profile(
                tmp_path, vault_path=str(vault), enable_write=False, ui_language="en"
            )
        )
    )
    return {check["name"]: check for check in report["checks"]}


def test_diagnostics_point_to_the_pages_of_the_panel(tmp_path: Path) -> None:
    checks = _checks(tmp_path)

    writing = checks["write_boundary"]
    assert writing["status"] == "warn"
    assert "MCP Clients page" in writing["remediation"]
    assert "shell" not in writing["summary"]
    assert "datacron" not in writing["remediation"]
    index = checks["search_index"]
    assert "Vaults & Index page" in index["remediation"]
    assert "datacron" not in index["remediation"]
    settings_file = checks["vault_config"]
    assert settings_file["status"] == "warn"
    assert settings_file["optional"] is True
    assert "remediation" not in settings_file
    assert settings_file["summary"] == "No VAULT.yaml file: the default settings apply."


# --- the list of backups ----------------------------------------------------------


def test_a_press_on_a_row_reads_the_archive_after_an_untold_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = _Machine(tmp_path)
    # Checks are kept by set id for the whole process: none of another test may answer here.
    monkeypatch.setattr(backups, "_CHECKING", {})
    monkeypatch.setattr(backups, "_FAILED", set())
    read: list[Path] = []

    def check(path: Path, _locale: str, outcome: dict[str, Any]) -> None:
        read.append(path)
        outcome["status"] = "failed"
        outcome["reason"] = "broken"

    monkeypatch.setattr(backups, "_check", check)
    started, _ = backups._start(
        "key", "b", next(r for r in _records(machine) if r.name == _LIGHT), "en"
    )
    assert started is not None
    started.join()

    out = asyncio.run(
        backups.verify_companion_backup(
            {"name": _LIGHT, "only": True}, profile_path=machine.profile
        )
    )

    assert len(read) == 2
    assert "checked_at" not in out


def _records(machine: _Machine) -> list[Any]:
    from datacron.backup.settings import profile_key, read_profiles

    return list(read_profiles()[0][profile_key(machine.vault)].archives)


@needs_node
@pytest.mark.parametrize("status", ["missing", "unreachable", "denied"])
def test_a_row_check_that_reads_nothing_names_its_copy(tmp_path: Path, status: str) -> None:
    out = _run_wired(
        tmp_path,
        _LISTED
        + f"""
await open(two());
routes["/api/backup/verify"] = () => [200, {{ status: "{status}" }}];
await verifyBackup("light.zip", true);
out.row = byId("backup-verify-result").textContent;
await verifyBackup("light.zip", false);
out.other = byId("backup-verify-result").textContent;
""",
    )

    assert out["row"].startswith("The copy of ")
    assert ", in " in out["row"]
    assert not out["other"].startswith("The copy of ")


@needs_node
def test_a_refusal_of_another_panel_is_not_called_no_answer(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
refreshActionAvailability = () => {};
BACKUP_LIST = { rows: [] };
PANEL_STOPPED = true;
const refused = new Error("This page comes from an earlier Companion.");
refused.status = 403;
await followBackupCheck("a.zip", async () => { throw refused; });
out.bar = document.getElementById("status-error").textContent;
""",
    )

    assert "earlier Companion" in out["bar"]
    assert "no longer answers" not in out["bar"]


# --- headers of a change ----------------------------------------------------------


def _bomb(levels: int, width: int) -> str:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for level in range(1, levels):
        aliases = ", ".join([f"*a{level - 1}"] * width)
        lines.append(f"a{level}: &a{level} [{aliases}]")
    return "\n".join(lines)


def _timed(work: Callable[[], dict[str, Any]]) -> tuple[dict[str, Any], float]:
    begun = time.monotonic()
    result = work()
    return result, time.monotonic() - begun


def test_a_header_of_repeated_aliases_stays_small_and_quick() -> None:
    before = ["---", *_bomb(6, 10).split("\n"), "owner: x", "---"]
    after = ["---", *_bomb(6, 10).split("\n"), "owner: y", "---"]

    values, spent = _timed(
        lambda: _technical_changes(_split_header(before)[0], _split_header(after)[0])
    )

    assert values["technical_fields"] == ["owner"]
    changed = _technical_changes(_split_header(["---", "---"])[0], _split_header(before)[0])
    assert len(json.dumps(changed)) < 200_000
    assert spent < 20


# --- diagnostics and the migration card -------------------------------------------


_REPORT = {
    "overall": "error",
    "checks": [
        {"name": "vault_directory", "status": "ok", "summary": "fine"},
        {"name": "search_index", "status": "warn", "summary": "old", "remediation": "Do it."},
        {"name": "recovery", "status": "error", "summary": "broken"},
    ],
}


@needs_node
def test_diagnostics_open_on_a_verdict_then_the_work_then_the_closed_checks(
    tmp_path: Path,
) -> None:
    out = _run_wired(
        tmp_path,
        f"""
renderDoctor({json.dumps(_REPORT)});
out.verdict = byId("doctor-output").textContent;
const box = byId("doctor-checks");
out.heading = box.children[0].textContent;
out.work = box.children[1].children.map((li) => li.children.map((c) => c.textContent));
out.summary = box.children[2].children[0].textContent;
out.open = Boolean(box.children[2].open);
out.passed = box.children[2].children[1].children.length;
renderDoctorEmptyHint();
out.after = [box.hidden, box.children.length];
""",
    )

    assert out["verdict"] == "Errors: 1. Warnings and things to do: 1."
    assert out["heading"] == "What to do (2)"
    assert out["work"] == [
        ["ERROR", " Interrupted writes", "broken"],
        ["TO CHECK", " Search index", "old", "What to do: Do it."],
    ]
    assert (out["summary"], out["open"], out["passed"]) == ("1 check passed", False, 1)
    assert out["after"] == [True, 0]


@needs_node
def test_the_cleanup_button_shows_only_once_the_memory_has_its_own_vault(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    served = asyncio.run(
        get_companion_state(_profile(tmp_path, vault_path=str(vault), ui_language="en"))
    )
    out = _run_page(
        tmp_path,
        f"const served = {json.dumps(served)};"
        + r"""
const row = () => document.getElementById("row-cleanup-only").hidden;
renderState(served);
out.single = row();
renderState(Object.assign({}, served,
  { readiness: Object.assign({}, served.readiness, { vault_mode: "dual" }) }));
out.dual = row();
""",
    )

    assert (out["single"], out["dual"]) == (True, False)


@needs_node
def test_a_cleanup_with_an_empty_folder_asks_nothing(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _QUIET
        + r"""
value("inp-vault", "D:/docs"); value("inp-mem-vault", "");
await runCleanupOnly();
out.asked = asked.length;
out.sent = sent.length;
out.field = document.getElementById("err-inp-mem-vault").textContent;
""",
    )

    assert (out["asked"], out["sent"]) == (0, 0)
    assert out["field"] == "Enter the memory folder."


def test_the_migration_block_is_closed_until_asked_for() -> None:
    html = render_companion_html("tok", i18n=companion_i18n_bundle("en"), lang="en")
    assert '<details class="card" id="vaults-migrate">' in html
    assert '<button class="btn" id="btn-migrate-dual"' in html
    assert '<div class="row" id="row-cleanup-only" hidden>' in html


# --- settings ----------------------------------------------------------------------


def _page(lang: str = "en") -> str:
    return render_companion_html("t", i18n=companion_i18n_bundle(lang), nonce="n", lang=lang)


def test_the_settings_nobody_needs_stay_in_a_closed_block() -> None:
    html = _page()
    start = html.index('<details id="settings-advanced">')
    block = html[start : html.index("</details>", start)]

    assert 'id="txt-query-exp"' in block
    assert 'id="lbl-cas-hash"' in block
    assert 'id="txt-excluded"' not in block
    assert "sel-timeout" not in html


@needs_node
def test_a_path_among_the_folder_names_is_refused_with_its_line(tmp_path: Path) -> None:
    out = _run_wired(
        tmp_path,
        r"""
const value = (id, text) => { byId(id).value = text; };
const saves = () => calls.filter((c) => c[0] === "/api/vault-config").length;
value("txt-excluded", "Private\nProjects/old");
await click("btn-save-vault-cfg");
out.first = [saves(), byId("err-txt-excluded").textContent];
value("txt-excluded", "Private\nC:\\Notes");
await click("btn-save-vault-cfg");
out.second = byId("err-txt-excluded").textContent;
value("txt-excluded", "Private");
value("txt-query-exp", "{\"car\": \"auto\"}");
await click("btn-save-vault-cfg");
out.third = [saves(), byId("err-txt-query-exp").textContent];
""",
    )

    assert out["first"][0] == 0
    assert "line 2: write only the name, not the path Projects/old." in out["first"][1]
    assert "C:\\Notes" in out["second"]
    assert out["third"][0] == 0
    assert "car needs a list of words" in out["third"][1]


@needs_node
def test_a_change_of_language_keeps_the_last_result(tmp_path: Path) -> None:
    out = _run_wired(
        tmp_path,
        r"""
routes["/api/preferences"] = () => [200, {
  i18n: STATE.i18n, profile_snapshot: STATE.profile_snapshot }];
setStatus("Three notes indexed.");
byId("lang-select").value = "en";
byId("lang-select").listeners.change.forEach((fn) => fn());
await settle();
out.bar = byId("status-message").textContent;
""",
    )

    assert out["bar"] == "Three notes indexed."


@needs_node
def test_a_long_refusal_of_the_cleanup_is_written_on_the_page(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _QUIET
        + r"""
const long = "The source was kept. " + "x".repeat(400);
apiCall = async () => {
  const failure = new Error(long); failure.status = 400; failure.field = "vault_path";
  throw failure;
};
value("inp-vault", "D:/docs"); value("inp-mem-vault", "D:/memory");
window.confirm = () => true;
await runAction(null, runCleanupOnly);
out.bar = bar();
out.page = document.getElementById("vaults-output").textContent === long;
out.field = document.getElementById("err-inp-vault").textContent === long;
""",
    )

    assert out["bar"].endswith("the reason is written on this page.")
    assert len(out["bar"]) < 100
    assert out["page"] is True
    # The focus goes to the field: the reason is there too, not only a pointer to it.
    assert out["field"] is True


# --- the words ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lang", "gone", "said"),
    [
        (
            "en",
            (
                "Synchronize Index",
                "Atomic Full Rebuild",
                "FTS5",
                "Docs Vault",
                "Documentation Vault",
                "Save VAULT.yaml",
                "Save Topology",
                "Topolog",
                "topolog",
                "Single-Vault",
                "dedicated",
                "Durability Mode",
                "Remove the migrated source",
                "Command Timeout",
            ),
            (
                "Update the index",
                "Rebuild the whole index",
                "documentation vault",
                "Save the vaults",
                "Remove the originals",
            ),
        ),
        (
            "fr",
            (
                "Synchroniser l'index",
                "Vault Docs",
                "FTS5",
                "Enregistrer VAULT.yaml",
                "Enregistrer la topologie",
                "Topolog",
                "topolog",
                "Single-Vault",
                "dédié",
                "durabilité",
                "Supprimer la source migrée",
                "résumés mensuels",
            ),
            (
                "Mettre l'index à jour",
                "Reconstruire tout l'index",
                "vault de documentation",
                "Enregistrer les vaults",
                "Supprimer les originaux",
            ),
        ),
    ],
)
def test_the_panel_uses_one_word_for_one_thing(
    lang: str, gone: tuple[str, ...], said: tuple[str, ...]
) -> None:
    # The words a person reads: a key may keep an older name.
    words = "\n".join(
        value for section in companion_i18n_bundle(lang).values() for value in section.values()
    )

    assert [word for word in gone if word in words] == []
    assert [word for word in said if word not in words] == []


@needs_node
def test_the_badge_shows_only_what_blocks_and_the_fields_wait_for_a_vault(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + r"""
const badge = document.getElementById("lbl-vault-cfg-status");
renderVaultCfgBadge({ valid: true, present: true });
out.fine = badge.hidden;
renderVaultCfgBadge({ valid: false, present: true });
out.broken = badge.hidden;
APP_STATE = state({ readiness: unset });
showVaultCfgReadable(false, {});
out.none = document.getElementById("txt-excluded").disabled;
""",
    )

    assert out == {"fine": True, "broken": False, "none": True}


@pytest.mark.parametrize(
    ("name", "english", "french"),
    [
        ("search.error_glob_no_files", "empty the folder field", "videz le champ dossier"),
        ("errors.inbox_note_missing", "Reload the inbox.", "Rechargez la boîte de réception."),
        ("errors.inbox_not_found", "Reload the inbox.", "Rechargez la boîte de réception."),
        ("errors.inbox_revert_secret_blocked", "password, key", "mot de passe, clé"),
        ("history.export_chain_broken", "Open Diagnostics.", "Ouvrez Diagnostics."),
    ],
)
def test_a_failure_says_what_to_do_next(name: str, english: str, french: str) -> None:
    # Read as the server reads them: the errors are not sent to the page with its words.
    assert english in t(f"companion.{name}", locale="en")
    assert french in t(f"companion.{name}", locale="fr")


@needs_node
def test_a_saved_language_change_drops_the_warning_of_the_refused_one(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + _QUIET
        + r"""
APP_STATE = state({});
renderDoctorEmptyHint = () => {};
redrawBackup = async () => {};
const select = document.getElementById("lang-select");
const errorEl = document.getElementById("status-error");
OTHER_I18N.fr = FALLBACK_I18N;
savePreferences = async () => { throw new Error("busy"); };
select.value = "fr";
await saveLanguage(lastBarMessage());
out.refused = [errorEl.textContent !== "", errorEl.getAttribute("data-kind")];
savePreferences = async () => ({ i18n: FALLBACK_I18N, profile_snapshot:
  APP_STATE.profile_snapshot });
select.value = "en";
await saveLanguage(lastBarMessage());
out.saved = errorEl.textContent;
setStatus("half done", "warn");
await saveLanguage(lastBarMessage());
out.kept = [errorEl.textContent.includes("half done"), errorEl.getAttribute("data-kind")];
""",
    )

    assert out["refused"] == [True, "warn"]
    assert out["saved"] == ""
    assert out["kept"] == [True, "warn"]


@needs_node
def test_a_refused_cleanup_stays_on_the_page_after_a_change_of_language(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + _QUIET
        + r"""
APP_STATE = state({});
redrawBackup = async () => {};
value("inp-vault", "/docs"); value("inp-mem-vault", "/mem");
renderMigration({ vault_path: "/docs", memory_vault_path: "/mem", verified_files: 7,
  resumed_files: 0, indexed_notes: 7, source_cleaned: false, warnings: [] }, false);
const long = "The originals stay. ".repeat(20);
apiCall = async () => { const err = new Error(long); err.status = 409; throw err; };
try { await runCleanupOnly(); } catch (err) { out.bar = err.message; }
const box = document.getElementById("vaults-output");
await applyLanguage({ i18n: FALLBACK_I18N, profile_snapshot: APP_STATE.profile_snapshot }, "fr");
out.kept = [box.textContent === long, PENDING_FOCUS === box];
""",
    )

    assert "written on this page" in out["bar"]
    assert out["kept"] == [True, True]


@pytest.mark.parametrize("granted", [False, True])
def test_the_write_check_does_not_forget_the_permission_of_the_computer(
    monkeypatch: pytest.MonkeyPatch, granted: bool
) -> None:
    if granted:
        monkeypatch.setenv("DATACRON_WRITE_PATHS", "elsewhere")
    monkeypatch.setattr(api, "get_user_write_env", lambda: None)
    check = {
        "name": "write_boundary",
        "status": "warn",
        "summary": t("doctor_check.write_empty_summary", locale="en"),
        "remediation": t("doctor_check.write_empty_fix", locale="en"),
    }

    api._word_checks_for_panel({"checks": [check]}, "en", read_only=False)

    said = check["summary"] + " " + check["remediation"]
    assert ("neither this panel nor an AI assistant" in said) is not granted
    assert ("there is nothing to do" in said) is not granted
    assert ("whole computer (DATACRON_WRITE_PATHS)" in said) is granted
    assert check["status"] == "warn"


_NO_SETTINGS_FILE = {
    "name": "vault_config",
    "status": "warn",
    "summary": t("doctor_check.config_absent_summary", locale="en"),
    "remediation": t("doctor_check.config_absent_fix", locale="en"),
}


def test_a_vault_without_a_settings_file_is_marked_as_nothing_to_do() -> None:
    check: dict[str, Any] = dict(_NO_SETTINGS_FILE)

    api._word_checks_for_panel({"checks": [check]}, "en", read_only=False)

    assert check["optional"] is True
    assert "remediation" not in check
    assert check["status"] == "warn"


@needs_node
def test_an_optional_check_is_among_the_passed_ones_and_keeps_the_verdict_clean(
    tmp_path: Path,
) -> None:
    out = _run_wired(
        tmp_path,
        r"""
renderDoctor({ overall: "warn", checks: [
  { name: "vault_config", status: "warn", summary: "No file.", optional: true } ] });
const box = byId("doctor-checks");
out.verdict = byId("doctor-output").textContent;
out.badge = byId("doctor-overall-badge").className;
out.blocks = [box.children.length, box.children[0].children[0].textContent];
out.item = box.children[0].children[1].children[0].children[0].className;
out.announced = panelOverall(DOCTOR_CACHE);
""",
    )

    assert out == {
        "verdict": "Every check passed.",
        "badge": "badge badge-ok",
        "blocks": [1, "1 check passed"],
        "item": "badge badge-ok",
        "announced": "ok",
    }


@pytest.mark.parametrize(
    ("fix", "button", "read_only_keeps_the_command"),
    [
        ("config_invalid_fix", "The Settings page", True),
        ("index_absent_fix", "click Update the index", True),
        ("index_invalid_fix", "click Rebuild the whole index", False),
        ("health_failed_fix", "Run Diagnostics", False),
        ("health_issues_fix", "Graph & Memory page", False),
        ("client_config_unreadable_fix", "Run Diagnostics", False),
        ("memory_root_clients_disagree_fix", "Save the vaults", True),
        ("memory_root_client_missing_fix", "click Configure", True),
        ("backup_waiting_fix", 'click "Back up now"', True),
        ("backup_late_fix", 'click "Back up now"', True),
        ("backup_failed_fix", 'click "Try again"', True),
        ("backup_incomplete_fix", 'click "Back up now"', True),
    ],
)
def test_advice_names_a_button_of_the_panel_only_where_it_can_be_pressed(
    fix: str, button: str, read_only_keeps_the_command: bool
) -> None:
    command_line = t(f"doctor_check.{fix}", locale="en")
    said = {}
    for read_only in (False, True):
        check = {"name": "any", "status": "warn", "remediation": command_line}
        api._word_checks_for_panel({"checks": [check]}, "en", read_only=read_only)
        said[read_only] = check["remediation"]

    assert button in said[False]
    assert (said[True] == command_line) is read_only_keeps_the_command
    if fix == "index_invalid_fix":
        # Its command is refused while read-only: the mode has to come off first.
        assert said[True] == t("companion.doctor.fix_index_invalid_read_only", locale="en")
        assert said[True].startswith("Turn read-only mode off")


@needs_node
def test_the_french_colons_come_from_the_catalog(tmp_path: Path) -> None:
    french = json.dumps(companion_i18n_bundle("fr"))
    out = _run_wired(
        tmp_path,
        f"APP_STATE = {{ i18n: {french} }};"
        + r"""
renderDoctor({ overall: "warn", checks: [
  { name: "recovery", status: "warn", summary: "x", remediation: "y" } ] });
const items = (node) => node.children.flatMap(
  (c) => c.className === "doctor-item" ? [c] : items(c));
out.fix = items(byId("doctor-checks"))[0].children[3].textContent;
renderStats({ total_notes: 1, docs_notes: 1, memory_notes: 0, runbook_notes: 0 });
const text = (node) => node.textContent + node.children.map(text).join(" ");
out.stats = text(byId("doctor-stats-output"));
""",
    )

    assert out["fix"] == "À faire : y"
    assert "à jour : 0; à revérifier : 0" in out["stats"]


@needs_node
def test_a_folder_written_with_its_trailing_separator_is_accepted(tmp_path: Path) -> None:
    out = _run_wired(
        tmp_path,
        r"""
const field = byId("txt-excluded");
const read = (text) => {
  field.value = text;
  try { return vaultCfgFieldValues().excluded_folders; } catch (err) { return err.field; }
};
out.slash = read("Private/\nOld\\");
out.path = read("Notes/garden");
out.deep = read("Notes/garden/");
out.alone = read("/");
""",
    )

    assert out == {
        "slash": ["Private/", "Old\\"],
        "path": "excluded_folders",
        "deep": "excluded_folders",
        "alone": "excluded_folders",
    }


@needs_node
def test_the_result_of_a_migration_names_the_vaults_without_the_hints_of_the_form(
    tmp_path: Path,
) -> None:
    out = _run_wired(
        tmp_path,
        r"""
renderMigration({ vault_path: "/docs", memory_vault_path: "/mem", warnings: [] }, false);
const text = (node) => node.own + " " + node.children.map(text).join(" ");
out.text = text(byId("vaults-output"));
""",
    )

    assert "Memory vault" in out["text"]
    assert "leave empty" not in out["text"]
    assert "(your notes)" not in out["text"]


# Names the page script puts together, which a plain search of it cannot find.
_BUILT_NAMES = ("choices.", "home.verdict_", "inbox.actor_")
_BUILT_ENDINGS = ("_machine", "_several")


def test_every_word_sent_to_the_page_is_used_by_it() -> None:
    script = render_companion_html("t", i18n={}, nonce="n", lang="en")
    families = (*re.findall(r'"([a-z_]+\.[a-z0-9_]*[._])"\s*\+', script), *_BUILT_NAMES)
    endings = (*re.findall(r'\+\s*"(_[a-z_]+)"', script), *_BUILT_ENDINGS)

    def used(name: str) -> bool:
        plain = re.sub(r"_(one|other)$", "", name)
        if any(re.search(re.escape(n) + r"(?![a-z0-9_])", script) for n in (name, plain)):
            return True
        if name.startswith(families):
            return True
        return any(name.endswith(end) and used(name.removesuffix(end)) for end in endings)

    sent = [f"{s}.{key}" for s, words in companion_i18n_bundle("en").items() for key in words]

    assert [name for name in sent if not used(name)] == []


@pytest.mark.parametrize(
    ("added", "nowhere"),
    [(["private", "Nowhere"], ["Nowhere"]), (["private"], [])],
)
def test_a_folder_name_found_nowhere_is_noted_after_the_save(
    tmp_path: Path, added: list[str], nowhere: list[str]
) -> None:
    vault = tmp_path / "vault"
    (vault / "deep" / "Private").mkdir(parents=True)
    profile = _profile(tmp_path, vault_path=str(vault))

    out = asyncio.run(
        api.save_vault_config(
            {"values": {"excluded_folders": added}, "expected_hash": None}, profile_path=profile
        )
    )

    assert out.get("folders_not_found", []) == nowhere
    assert out["vault_config_snapshot"]["values"]["excluded_folders"] == added
    again = asyncio.run(
        api.save_vault_config({"values": {"excluded_folders": added}}, profile_path=profile)
    )
    assert "folders_not_found" not in again


@needs_node
def test_the_page_says_which_folder_name_was_found_nowhere(tmp_path: Path) -> None:
    out = _run_wired(
        tmp_path,
        r"""
APP_STATE = { profile_snapshot: { profile: { durability: "best-effort" } } };
byId("sel-durability").value = "best-effort";
VAULT_CFG_BASE = { valid: true, hash: "h", values: { excluded_folders: [] } };
refreshState = async () => {};
byId("txt-excluded").value = "Nowhere";
apiCall = async () => ({ folders_not_found: ["Nowhere"] });
out.said = (await saveVaultConfig()).text;
""",
    )

    assert out["said"].endswith("No folder of the documentation vault is named: Nowhere.")


@needs_node
def test_a_failed_search_names_the_folder_of_the_log(tmp_path: Path) -> None:
    out = _run_wired(
        tmp_path,
        r"""
APP_STATE = { log_folder: "/var/log-folder" };
out.headline = searchErrorParts({ code: "internal_error" }).headline;
""",
    )

    assert "/var/log-folder" in out["headline"]


@needs_node
def test_a_change_of_language_reads_the_figures_again(tmp_path: Path) -> None:
    out = _run_wired(
        tmp_path,
        r"""
const read = [];
APP_STATE = null;
STATS_CACHE = { total_notes: 1 };
renderInboxAll = () => {};
renderDoctorEmptyHint = () => {};
applyTranslations = () => {};
loadStats = async () => { read.push("stats"); };
await applyLanguage({ i18n: {} }, "fr");
out.read = read;
""",
    )

    assert out["read"] == ["stats"]


# --- the last reading ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("lang", "false_words", "limit"),
    [
        ("en", "or file", "A single note cannot be left out here."),
        ("fr", "ou fichiers", "Une note seule ne peut pas être laissée de côté ici."),
    ],
)
def test_the_hint_of_the_left_out_folders_promises_only_what_admission_does(
    tmp_path: Path, lang: str, false_words: str, limit: str
) -> None:
    vault = tmp_path / "vault"
    (vault / ".datacron").mkdir(parents=True)
    (vault / ".datacron" / "VAULT.yaml").write_text(
        "excluded_folders: [Private, Salaries.md]\n", "utf-8"
    )
    scope = SingleTenantVaultScope(vault, get_settings())

    # A name typed in the field leaves out folders, never a note of that name.
    assert scope.admits_note_path("Salaries.md")
    assert not scope.admits_note_path("Work/Private/plan.md")
    hint = t("companion.settings.excluded_folders_hint", locale=lang)
    assert false_words not in hint
    assert limit in hint


@pytest.mark.parametrize(
    ("content", "key"),
    [
        ("", "config_contract.vault_yaml_empty"),
        ("#" * (VAULT_CONFIG_MAX_BYTES + 1), "config_contract.vault_yaml_too_large"),
    ],
    ids=["empty", "oversized"],
)
def test_the_french_panel_says_in_french_why_it_refuses_the_settings_file(
    tmp_path: Path, content: str, key: str
) -> None:
    vault = tmp_path / "vault"
    (vault / ".datacron").mkdir(parents=True)
    (vault / ".datacron" / "VAULT.yaml").write_text(content, "utf-8")
    profile = _profile(tmp_path, vault_path=str(vault), ui_language="fr")
    french = t(key, locale="fr", limit=VAULT_CONFIG_MAX_BYTES)
    assert french != t(key, locale="en", limit=VAULT_CONFIG_MAX_BYTES)

    state = asyncio.run(get_companion_state(profile))
    with pytest.raises(ConfigValidationError) as refused:
        asyncio.run(
            api.save_vault_config({"values": {"excluded_folders": ["x"]}}, profile_path=profile)
        )

    assert state["vault_config_snapshot"]["errors"] == [french]
    assert french in str(refused.value)


@needs_node
def test_unreadable_figures_do_not_hide_that_the_language_is_not_saved(tmp_path: Path) -> None:
    out = _run_wired(
        tmp_path,
        f"OTHER_I18N.fr = {json.dumps(companion_i18n_bundle('fr'))};"
        + r"""
renderStats({ total_notes: 1, docs_notes: 1, memory_notes: 0, runbook_notes: 0 });
routes["/api/stats"] = () => [500, { error: "figures unreadable" }];
routes["/api/preferences"] = () => [500, { error: "disk full" }];
byId("lang-select").value = "fr";
byId("lang-select").listeners.change.forEach((fn) => fn());
await settle();
out.asked = calls.filter((c) => c[0] === "/api/stats").length;
out.bar = byId("status-error").textContent;
""",
    )

    assert out["asked"] == 1
    assert "disk full" in out["bar"]
    assert "figures unreadable" not in out["bar"]


@needs_node
def test_a_long_refusal_of_the_cleanup_keeps_its_folder_and_its_field(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _QUIET
        + r"""
let reloaded = 0;
refreshState = async () => { reloaded += 1; };
apiCall = async () => {
  const failure = new Error("Folder not found. " + "x".repeat(400));
  failure.status = 400; failure.code = "folder_missing"; failure.field = "vault_path";
  throw failure;
};
value("inp-vault", "D:/docs"); value("inp-mem-vault", "D:/memory");
window.confirm = () => true;
await runAction(null, runCleanupOnly);
out.reloaded = reloaded;
out.field = document.getElementById("err-inp-vault").textContent;
""",
    )

    assert out["reloaded"] == 1
    assert out["field"] == "Folder not found. " + "x" * 400


def test_no_tag_of_the_page_writes_an_attribute_twice() -> None:
    twice: list[tuple[str, str]] = []

    class _Tags(HTMLParser):
        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            names = [name for name, _value in attrs]
            twice.extend((tag, name) for name in set(names) if names.count(name) > 1)

    _Tags().feed(_page())

    assert twice == []


# --- the last reading of the settings page -------------------------------------------

_NOT_SAVED = (
    "Writing mode saved. The other settings of this page were not saved: VAULT.yaml cannot "
    "be used. What you typed stays in the fields."
)

# A settings file that cannot be used, and a writing mode the server accepts.
_BROKEN_SETTINGS = r"""
routes["/api/preferences"] = () => [200, {
  i18n: STATE.i18n, profile_snapshot: STATE.profile_snapshot }];
const field = byId("txt-excluded");
const reset = (ticked) => {
  byId("chk-vault-cfg-reset").checked = ticked;
  byId("chk-vault-cfg-reset").listeners.change.forEach((fn) => fn());
};
const said = () => [byId("status-message").textContent, byId("status-error").textContent];
"""


def _broken_settings_page(tmp_path: Path, scenario: str) -> dict[str, Any]:
    vault = tmp_path / "vault"
    (vault / ".datacron").mkdir(parents=True)
    (vault / ".datacron" / "VAULT.yaml").write_text("excluded_folders: [\n", "utf-8")
    return _run_wired(tmp_path, _BROKEN_SETTINGS + scenario)


@needs_node
def test_a_save_that_left_typed_settings_out_does_not_say_saved(tmp_path: Path) -> None:
    out = _broken_settings_page(
        tmp_path,
        r"""
reset(true);
field.value = "Private";
reset(false);
byId("sel-durability").value = "strict";
await click("btn-save-vault-cfg");
out.said = said();
out.kind = byId("status-error").getAttribute("data-kind");
out.kept = field.value;
out.sent = calls.filter((c) => c[0] === "/api/vault-config").length;
""",
    )

    assert out["said"] == ["", f"Warning: {_NOT_SAVED}"]
    assert out["kind"] == "warn"
    assert out["kept"] == "Private"
    assert out["sent"] == 0


@needs_node
def test_a_writing_mode_saved_alone_beside_a_broken_file_is_said_saved(tmp_path: Path) -> None:
    out = _broken_settings_page(
        tmp_path,
        r"""
byId("sel-durability").value = "strict";
await click("btn-save-vault-cfg");
out.said = said();
""",
    )

    assert out["said"] == ["Settings saved.", ""]


def test_the_french_sentence_says_which_settings_were_saved() -> None:
    assert t("companion.settings.vault_config_not_saved", locale="fr") == (
        "Mode d'écriture enregistré. Les autres réglages de cette page ne sont pas "
        "enregistrés : VAULT.yaml ne peut pas être utilisé. Ce que vous avez saisi reste "
        "dans les champs."
    )


_FIELDS_LOCKED = (
    '["txt-excluded", "txt-archive-tags", "txt-query-exp"].map((id) => byId(id).disabled)'
)


@needs_node
def test_the_settings_of_a_broken_file_wait_for_the_reset_box(tmp_path: Path) -> None:
    out = _broken_settings_page(
        tmp_path,
        rf"""
out.loaded = {_FIELDS_LOCKED};
reset(true);
out.ticked = {_FIELDS_LOCKED};
reset(false);
out.unticked = {_FIELDS_LOCKED};
""",
    )

    assert out == {
        "loaded": [True, True, True],
        "ticked": [False, False, False],
        "unticked": [True, True, True],
    }


@needs_node
def test_a_setting_typed_before_the_file_broke_stays_open_and_is_refused(
    tmp_path: Path,
) -> None:
    (tmp_path / "vault").mkdir()
    out = _run_wired(
        tmp_path,
        r"""
const field = byId("txt-excluded");
field.value = "Private";
STATE.vault_config_snapshot = Object.assign({}, STATE.vault_config_snapshot,
  { valid: false, present: true, content_hash: "broken" });
routes["/api/vault-config"] = () => [400, { error: "VAULT.yaml is invalid" }];
await refreshState();
await click("btn-save-vault-cfg");
out.field = [field.value, field.disabled];
out.bar = byId("status-error").textContent;
""",
    )

    assert out["field"] == ["Private", False]
    assert "VAULT.yaml is invalid" in out["bar"]


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        (
            "en",
            "This panel can change notes only in: {folders}. What each AI assistant can do is "
            "on the MCP Clients page.",
        ),
        (
            "fr",
            "Ce panneau ne peut modifier des notes que dans : {folders}. Ce que chaque "
            "assistant IA peut faire est indiqué sur la page Clients MCP.",
        ),
    ],
)
@pytest.mark.parametrize("folders", [1, 3, 4], ids=["one", "three", "dual"])
def test_the_write_check_names_the_folders_of_this_panel(
    lang: str, expected: str, folders: int
) -> None:
    paths = ["D:/docs/a", "D:/docs/b", "D:/docs/c", "E:/memory/_memory"][:folders]
    check = {
        "summary": t("doctor_check.write_ok_summary", locale=lang, count=folders),
        "details": {"write_paths": paths},
    }

    api._word_write_folders(check, lang)

    assert check["summary"] == expected.format(folders=", ".join(paths))


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        (
            "en",
            "As set for Claude Code, notes can be changed only in: D:/docs/a, D:/docs/b. "
            "What each AI assistant can do is on the MCP Clients page.",
        ),
        (
            "fr",
            "D'après les réglages de Claude Code, les notes ne peuvent être modifiées que "
            "dans : D:/docs/a, D:/docs/b. Ce que chaque assistant IA peut faire est indiqué "
            "sur la page Clients MCP.",
        ),
    ],
)
def test_the_write_check_names_the_folders_of_the_assistants(lang: str, expected: str) -> None:
    names = client_display_name("claude-code")
    check = {
        "summary": t("doctor_check.write_client_summary", locale=lang, count=2, clients=names),
        "details": {"write_paths": ["D:/docs/a", "D:/docs/b"], "clients": ["claude-code"]},
    }

    api._word_write_folders(check, lang)

    assert names == "Claude Code"
    assert check["summary"] == expected


@needs_node
def test_a_failed_diagnosis_does_not_lose_the_result_of_a_language_change(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + _QUIET
        + r"""
APP_STATE = state({});
redrawBackup = async () => {};
OTHER_I18N.fr = FALLBACK_I18N;
savePreferences = async () => { throw new Error("busy"); };
DOCTOR_LOADED = true;
STATS_CACHE = {};
loadDoctor = async () => { throw new Error("no diagnosis"); };
let figures = 0;
loadStats = async () => { figures += 1; };
renderStats = () => {};
const select = document.getElementById("lang-select");
const errorEl = document.getElementById("status-error");
select.value = "fr";
await saveLanguage(lastBarMessage());
out.said = [errorEl.textContent.includes("busy"), errorEl.getAttribute("data-kind")];
out.figures = figures;
""",
    )

    assert out == {"said": [True, "warn"], "figures": 1}


@pytest.mark.parametrize(
    ("lang", "warning"),
    [
        (
            "en",
            "The search no longer shows these folders after the save. An AI assistant that is "
            "open still sees them until you restart it. A backup can still take them.",
        ),
        (
            "fr",
            "La recherche ne montre plus ces dossiers après l'enregistrement. Un assistant IA "
            "déjà ouvert les voit encore jusqu'à son redémarrage. Une sauvegarde peut quand "
            "même les prendre.",
        ),
    ],
)
def test_the_hint_of_the_left_out_folders_says_that_backups_can_take_them(
    lang: str, warning: str
) -> None:
    assert t("companion.settings.excluded_folders_hint", locale=lang).endswith(warning)


@pytest.mark.parametrize("dual", [False, True], ids=["single", "dual"])
def test_the_diagnosis_itself_names_the_folders_of_this_panel(tmp_path: Path, dual: bool) -> None:
    vault, memory = tmp_path / "vault", tmp_path / "memory"
    vault.mkdir()
    memory.mkdir()
    values: dict[str, Any] = {"vault_path": str(vault), "enable_write": True, "ui_language": "en"}
    if dual:
        values["memory_vault_path"] = str(memory)

    report = asyncio.run(get_companion_doctor({}, profile_path=_profile(tmp_path, **values)))

    check = next(item for item in report["checks"] if item["name"] == "write_boundary")
    paths = check["details"]["write_paths"]
    assert paths
    assert ", ".join(paths) in check["summary"]
    assert check["summary"].startswith("This panel can change notes only in: ")
    assert any(str(memory.resolve()) in path for path in paths) is dual
