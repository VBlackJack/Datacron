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
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from datacron.backup.settings import ENV_BACKUP_CONFIG
from datacron.companion import backups
from datacron.companion.api import get_companion_doctor, get_companion_state
from datacron.companion.inbox import _split_header, _technical_changes
from datacron.core.config import reset_settings_cache

from .test_companion_backups_2026_12 import _LIGHT, _Machine
from .test_companion_backups_use_2026_12 import _LISTED
from .test_companion_backups_use_2026_12 import _run_page as _run_listed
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
    assert settings_file["remediation"] == "Nothing to do: this file is optional."
    assert settings_file["summary"] == "No VAULT.yaml file: the default settings apply."


# --- the list of backups ----------------------------------------------------------


def test_a_press_on_a_row_reads_the_archive_after_an_untold_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = _Machine(tmp_path)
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
    out = _run_listed(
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
