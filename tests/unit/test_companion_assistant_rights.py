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
"""The panel changes a right only when asked to, and says which assistant holds which."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.companion import api as companion_api
from datacron.companion.api import (
    get_companion_doctor,
    get_companion_state,
    run_companion_mcp_setup,
    run_companion_migration,
    save_companion_topology,
)
from datacron.companion.folders import CompanionRefusalError
from datacron.companion.ui import render_companion_html
from datacron.config_contract import read_companion_profile, write_companion_profile_cas
from datacron.core.config import reset_settings_cache
from datacron.core.memory_protocol import PROTOCOL_BLOCK
from datacron.core.policy import EnterprisePolicy
from datacron.i18n import t
from datacron.installers import mcp_clients
from datacron.installers.claude_desktop import MCPServerInvocation

from .test_audit_20261221_companion import _run_page, needs_node

_WRITE = "DATACRON_WRITE_PATHS"
_VAULT = "DATACRON_VAULT_ROOT"
_CANARY = "secret-env-value"


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(tmp_path / "companion.json"))
    # Only the folders of the private profile decide which assistants are installed. The
    # module is replaced, not the function: the page tests still have to find node.
    monkeypatch.setattr(mcp_clients, "shutil", SimpleNamespace(which=lambda _name: None))
    monkeypatch.setattr(companion_api, "get_user_write_env", lambda: None)
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command="datacron-mcp", args=()),
    )
    reset_settings_cache()


def _vault(tmp_path: Path, name: str = "vault") -> Path:
    vault = (tmp_path / name).resolve()
    initialize_vault(vault)
    return vault


def _profile(tmp_path: Path, vault: Path, **values: Any) -> Path:
    path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(vault), "memory_vault_path": "", "ui_language": "en", **values},
        path=path,
        expect_absent=True,
    )
    return path


def _config(client: str) -> Path:
    home = Path.home()
    return {
        "cursor": home / ".cursor" / "mcp.json",
        "gemini-cli": home / ".gemini" / "settings.json",
    }[client]


def _entry(config: Path, vault: Path, env: dict[str, str] | None = None) -> None:
    config.parent.mkdir(parents=True, exist_ok=True)
    entry = {"command": "datacron-mcp", "args": [], "env": {_VAULT: str(vault), **(env or {})}}
    config.write_text(json.dumps({"mcpServers": {"datacron": entry}}), encoding="utf-8")


def _env(config: Path) -> dict[str, str]:
    env: dict[str, str] = json.loads(config.read_text("utf-8"))["mcpServers"]["datacron"]["env"]
    return env


def _configure(profile: Path, **payload: Any) -> dict[str, Any]:
    body = {"client": "all", "install_scope": "user", **payload}
    return asyncio.run(run_companion_mcp_setup(body, profile_path=profile))


@pytest.mark.parametrize("stored", [True, False])
def test_an_untouched_box_changes_no_right_and_not_the_profile(
    tmp_path: Path, stored: bool
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault, enable_write=stored)
    writable = str(vault / "_drafts")
    _entry(_config("cursor"), vault, {_WRITE: writable})
    _entry(_config("gemini-cli"), vault)

    out = _configure(profile, keep_write=True)

    assert out["errors"] == []
    assert _env(_config("cursor"))[_WRITE] == writable
    assert _WRITE not in _env(_config("gemini-cli"))
    assert read_companion_profile(profile).profile.enable_write is stored
    assert {row["client_id"]: row["write"] for row in out["installed"]} == {
        "cursor": True,
        "gemini-cli": False,
    }


def test_an_untouched_box_stays_inside_the_folders_a_policy_allows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    drafts, memory = str(vault / "_drafts"), str(vault / "_memory")
    _entry(_config("cursor"), vault, {_WRITE: os.pathsep.join((drafts, memory))})
    _entry(_config("gemini-cli"), vault)
    policy = EnterprisePolicy(allowed_write_roots=(vault / "_drafts",))
    for module in (companion_api, setup_wizard):
        monkeypatch.setattr(module, "load_system_policy", lambda: (Path("p.yaml"), policy))

    _configure(profile, keep_write=True)

    assert _env(_config("cursor"))[_WRITE] == drafts
    assert _WRITE not in _env(_config("gemini-cli"))
    rows = asyncio.run(get_companion_state(profile))["mcp_targets"]
    assert {row["client_id"]: row["write"] for row in rows if row["scope"] == "user"} == {
        "cursor": True,
        "gemini-cli": False,
    }


@pytest.mark.parametrize(
    "payload",
    [{"keep_write": True, "enable_write": True}, {"keep_write": False}],
)
def test_a_request_that_keeps_and_sets_the_right_is_refused(
    tmp_path: Path, payload: dict[str, Any]
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    _entry(_config("cursor"), vault)
    before = _config("cursor").read_bytes()

    with pytest.raises(ValueError, match="only one of the two"):
        _configure(profile, **payload)

    assert _config("cursor").read_bytes() == before


@pytest.mark.parametrize(
    ("env", "machine", "expected"),
    [
        ({_WRITE: "somewhere"}, None, True),
        ({_WRITE: ""}, "D:/machine", False),
        ({}, None, False),
        ({}, "D:/machine", None),
        ({_WRITE: "somewhere", "DATACRON_READ_ONLY": "true"}, None, False),
    ],
)
def test_the_state_says_whether_each_entry_can_write_and_sends_no_value(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    machine: str | None,
    expected: bool | None,
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    _entry(_config("cursor"), vault, {**env, "OTHER": _CANARY})
    monkeypatch.setattr(companion_api, "get_user_write_env", lambda: machine)

    state = asyncio.run(get_companion_state(profile))

    (row,) = state["mcp_targets"][:1]
    assert (row["client_id"], row["write"], row["same_vault"]) == ("cursor", expected, True)
    sent = json.dumps(state["mcp_targets"])
    assert _CANARY not in sent
    assert "somewhere" not in sent
    assert "D:/machine" not in sent


# -- the page ------------------------------------------------------------------------

_ROWS_JS = r"""
const row = (id, name, write, same = true) => ({ client_id: id, display_name: name,
  scope: "user", config_path: id, write: write, same_vault: same,
  registration: same ? "registered_this_vault" : "registered_other_vault" });
const chk = byId("chk-mcp-write");
const touch = (value) => {
  chk.checked = value;
  chk.listeners.change.forEach((fn) => fn());
};
routes["/api/mcp-setup"] = () => [200, { installed: [] }];
const sent = () => calls.filter((c) => c[0] === "/api/mcp-setup").map((c) => c[1]);
window.answer = false;
let body = null;
const ask = async () => {
  window.answer = true;
  await click("btn-mcp-configure");
  body = sent()[sent().length - 1];
  return window.asked[window.asked.length - 1];
};
const show = async (rows) => {
  STATE.mcp_targets = rows;
  await click("btn-global-refresh");
  return [chk.checked, byId("mcp-write-hint").hidden, byId("mcp-write-hint").textContent];
};
"""


@needs_node
def test_the_box_shows_what_the_entries_allow_and_sends_nothing_new(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
out.all = await show([row("a", "Cursor", true), row("b", "Codex CLI", true)]);
out.none = await show([row("a", "Cursor", false)]);
out.mixed = await show([row("a", "Cursor", true), row("b", "Codex CLI", false),
  row("c", "Windsurf", true, false)]);
out.confirm = await ask();
out.body = body;
""",
    )

    assert out["all"] == [True, True, ""]
    assert out["none"] == [False, True, ""]
    assert out["mixed"][:2] == [False, False]
    assert "Nothing changes unless you touch this box." in out["mixed"][2]
    assert out["body"] == {"client": "all", "install_scope": "user", "keep_write": True}
    assert "Can write today and still will: Cursor." in out["confirm"]
    assert "their entry names another folder: Windsurf." in out["confirm"]
    # "does not change" beside a loss would be false, and it is the line people read.
    assert "Write access does not change." not in out["confirm"]
    assert out["confirm"].index("their entry names another folder: Windsurf.") < out[
        "confirm"
    ].index("The other assistants keep the access they have.")


@needs_node
def test_with_no_loss_the_question_says_that_access_does_not_change(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
await show([row("a", "Cursor", true), row("b", "Codex CLI", false)]);
out.confirm = await ask();
""",
    )

    assert "Write access does not change." in out["confirm"]
    assert "connected for the first time can only read." in out["confirm"]
    assert "The other assistants keep" not in out["confirm"]


@needs_node
def test_a_touched_box_is_sent_and_the_question_names_who_gains_or_loses(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
await show([row("a", "Cursor", true), row("b", "Codex CLI", false)]);
touch(true);
out.gain = await ask();
out.gainBody = body;
touch(false);
window.answer = false;
await click("btn-global-refresh");
out.kept = chk.checked;
out.lose = await ask();
out.loseBody = body;
""",
    )

    assert out["gainBody"]["enable_write"] is True
    assert "keep_write" not in out["gainBody"]
    assert "Gaining write access: Codex CLI." in out["gain"]
    assert out["kept"] is False
    assert out["loseBody"]["enable_write"] is False
    assert "Losing write access: Cursor." in out["lose"]
    assert "can no longer undo a change" in out["lose"]


@needs_node
def test_read_only_sends_no_choice_and_names_who_loses_writing(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
STATE.read_only = true;
out.box = await show([row("a", "Cursor", true)]);
out.locked = chk.disabled;
out.confirm = await ask();
out.body = body;
""",
    )

    assert out["box"][0] is False
    assert out["locked"] is True
    assert out["body"]["keep_write"] is True
    assert "enable_write" not in out["body"]
    assert "read-only mode" in out["confirm"]
    assert "Losing write access: Cursor." in out["confirm"]


# -- migration -------------------------------------------------------------------------


def _migrate(profile: Path, vault: Path, memory: Path, **payload: Any) -> dict[str, Any]:
    body = {"vault_path": str(vault), "memory_vault_path": str(memory), **payload}
    return asyncio.run(run_companion_migration(body, profile_path=profile))


def test_a_migration_refreshes_the_project_entries_and_creates_none(tmp_path: Path) -> None:
    vault, memory = _vault(tmp_path), tmp_path / "memory"
    profile = _profile(tmp_path, vault)
    project = vault / ".cursor" / "mcp.json"
    _entry(_config("cursor"), vault)
    _entry(project, vault, {_WRITE: str(vault / "_drafts")})
    _entry(_config("gemini-cli"), vault)

    out = _migrate(profile, vault, memory)["migration"]

    assert out["client_errors"] == []
    assert _env(project)["DATACRON_MEMORY_ROOT"] == str(memory.resolve())
    assert _env(project)[_WRITE] == str(vault / "_drafts")
    assert not (vault / ".gemini").exists()
    assert not (vault / ".mcp.json").exists()
    assert {(row["client_id"], row["scope"], row["write"]) for row in out["client_installs"]} == {
        ("cursor", "user", False),
        ("cursor", "project", True),
        ("gemini-cli", "user", False),
    }


def test_a_migration_says_that_an_entry_of_another_folder_cannot_write_any_more(
    tmp_path: Path,
) -> None:
    vault, other = _vault(tmp_path), _vault(tmp_path, "other")
    profile = _profile(tmp_path, vault)
    _entry(_config("cursor"), other, {_WRITE: str(other / "_drafts")})
    state = asyncio.run(get_companion_state(profile))
    before = [row for row in state["mcp_targets"] if row["scope"] == "user"]

    out = _migrate(profile, vault, tmp_path / "memory")["migration"]

    assert [(row["write"], row["same_vault"]) for row in before] == [(True, False)]
    assert [row["write"] for row in out["client_installs"]] == [False]
    assert _env(_config("cursor"))[_WRITE] == ""


def test_a_preview_of_a_migration_writes_nothing(tmp_path: Path) -> None:
    vault, memory = _vault(tmp_path), tmp_path / "memory"
    profile = _profile(tmp_path, vault)
    _entry(_config("cursor"), vault)
    before = _config("cursor").read_bytes()

    out = _migrate(profile, vault, memory, preview=True)

    assert out == {"preview": {"memory_missing": True}}
    assert not memory.exists()
    assert _config("cursor").read_bytes() == before
    memory.mkdir()
    assert _migrate(profile, vault, memory, preview=True) == {"preview": {"memory_missing": False}}


@needs_node
def test_the_migration_asks_for_the_folder_before_any_question(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
byId("inp-mem-vault").value = "";
await click("btn-migrate-dual");
out.field = byId("err-inp-mem-vault").textContent;
out.asked = window.asked.length;
out.calls = calls.filter((c) => c[0] === "/api/migrate").length;
""",
    )

    assert out == {"field": "Enter the memory folder.", "asked": 0, "calls": 0}


@needs_node
def test_the_migration_question_names_the_new_folder_and_who_keeps_writing(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
await show([row("a", "Cursor", true), row("b", "Windsurf", true, false)]);
routes["/api/migrate"] = () => [200, { preview: { memory_missing: true } }];
byId("inp-mem-vault").value = "D:/new-memory";
byId("chk-migrate-clients").checked = true;
window.answer = false;
await click("btn-migrate-dual");
out.question = window.asked[window.asked.length - 1];
out.sent = calls.filter((c) => c[0] === "/api/migrate").map((c) => c[1].preview);
out.scopes = [byId("sel-mcp-scope").value, byId("sel-migrate-scope").value];
byId("sel-migrate-scope").value = "both";
await click("btn-migrate-dual");
out.both = window.asked[window.asked.length - 1];
await show([row("a", "Cursor", true), Object.assign(row("a", "Cursor", true, false),
  { scope: "project", registration: "no_config_file", write: null })]);
await click("btn-migrate-dual");
out.missing = window.asked[window.asked.length - 1];
byId("inp-vault").value = "D:/another-vault";
await click("btn-migrate-dual");
out.typed = window.asked[window.asked.length - 1];
""",
    )

    assert "does not exist and will be created: D:/new-memory" in out["question"]
    assert "Can write today and still will: Cursor." in out["question"]
    assert "their entry names another folder: Windsurf." in out["question"]
    assert "Settings files will be added" not in out["question"]
    # No row for the vault folder: these assistants have no settings file for a single one.
    assert "Settings files will be added" not in out["both"]
    for name in ("missing", "typed"):
        assert "Settings files will be added to your notes folder." in out[name], out[name]
    assert out["sent"] == [True]
    assert out["scopes"] == ["user", "user"]


# -- the screen ------------------------------------------------------------------------


@needs_node
def test_the_list_has_one_row_per_assistant_with_the_worst_state(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
const project = (entry) => Object.assign(entry, { scope: "project" });
await show([row("cursor", "Cursor", true), project(row("cursor", "Cursor", false, false)),
  { client_id: "codex", display_name: "Codex CLI", scope: "user", config_path: "c",
    registration: "no_config_file", write: null, same_vault: false }]);
const box = byId("mcp-targets-box");
const items = box.children[0].children;
out.count = items.length;
out.head = items[0].children.slice(0, 3).map((child) => child.textContent);
out.closed = !items[0].children[3].open;
out.boxes = box.children.length;
out.second = items[1].children.slice(0, 3).map((child) => child.textContent);
out.details = items[0].children[3].textContent;
""",
    )

    assert out["count"] == 2
    assert out["head"] == [
        "Cursor",
        "connected to another vault",
        "can write, but not everywhere it is set up: see Details",
    ]
    assert out["closed"] is True
    # An installed assistant without a settings file is a plain row, not a fault.
    assert out["second"] == ["Codex CLI", "not connected", ""]
    assert out["boxes"] == 1
    assert "this computer: connected to this vault - can read and write - cursor" in out["details"]
    assert "vault folder: connected to another vault - can only read" in out["details"]


@needs_node
def test_the_page_names_assistants_and_scopes_in_words(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const labels = (id) => byId(id).children.map((option) => option.textContent);
out.clients = labels("sel-mcp-client");
out.scopes = labels("sel-mcp-scope");
window.answer = false;
await click("btn-mcp-configure");
out.question = window.asked[0];
""",
    )

    assert "Claude Desktop" in out["clients"]
    assert "Windsurf" in out["clients"]
    assert not {"claude-desktop", "windsurf", "user", "both"} & set(out["clients"] + out["scopes"])
    assert out["question"].startswith("Connect all detected assistants to this vault?")


def test_a_setup_message_names_the_scope_in_words(tmp_path: Path) -> None:
    messages = companion_api._companion_messages(
        ["Cursor (project): kept", "C:/cursor/(x)"], client="all", locale="fr"
    )

    assert messages == ["Cursor (le dossier du vault): kept", "C:/cursor/(x)"]


# -- the step by hand ------------------------------------------------------------------


def _detect(*clients: str) -> None:
    for client in clients:
        _config(client).parent.mkdir(parents=True, exist_ok=True)


def test_the_state_gives_the_line_to_paste_only_for_detected_assistants(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)

    assert asyncio.run(get_companion_state(profile))["manual_steps"] == []
    _detect("cursor")
    (step,) = asyncio.run(get_companion_state(profile))["manual_steps"]

    assert step == {"client_id": "cursor", "display_name": "Cursor", "line": PROTOCOL_BLOCK}


@pytest.mark.parametrize("detected", [True, False])
def test_a_diagnosis_does_not_pass_a_step_done_by_hand(tmp_path: Path, detected: bool) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    if detected:
        _detect("cursor")

    report = asyncio.run(get_companion_doctor(profile_path=profile))
    (check,) = [item for item in report["checks"] if item["name"] == "client_protocols"]

    assert check.get("manual_step", False) is detected
    if detected:
        assert check["summary"] == t(
            "companion.doctor.manual_step_summary", locale="en", names="Cursor"
        )
    else:
        assert check["details"]["manual"] == []
        assert check["summary"] == t("doctor_check.protocols_none_summary", locale="en")


@needs_node
def test_the_page_shows_the_line_and_words_the_step_as_not_checked(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.manual_steps = [{ client_id: "claude-desktop", display_name: "Claude Desktop",
  line: "PASTE ME" }];
await click("btn-global-refresh");
const box = byId("mcp-manual-steps");
out.title = box.children[0].textContent;
out.label = box.children[1].textContent;
out.line = box.children[2].value;
routes["/api/doctor"] = () => [200, { overall: "ok", checks: [
  { name: "client_protocols", status: "ok", summary: "S", manual_step: true }] }];
routes["/api/stats"] = () => [200, {}];
await click("btn-doctor-run");
const items = (node) => node.children.flatMap(
  (c) => c.className === "doctor-item" ? [c] : items(c));
out.doctor = items(byId("doctor-checks"))[0].children.map((c) => c.textContent);
""",
    )

    assert out["title"] == "To do by hand"
    assert out["label"].startswith("Claude Desktop: paste this line")
    assert out["line"] == "PASTE ME"
    assert out["doctor"] == ["To do by hand", " Memory instructions of the assistants", "S"]


# -- the settings that come with a folder ------------------------------------------------


def _save(profile: Path, memory: Path, **payload: Any) -> dict[str, Any]:
    stored = read_companion_profile(profile)
    body = {
        "profile": {"memory_vault_path": str(memory)},
        "expected_hash": stored.content_hash,
        **payload,
    }
    return asyncio.run(save_companion_topology(body, profile_path=profile))


def _leave_out(folder: Path, name: str) -> None:
    config = folder / ".datacron" / "VAULT.yaml"
    text = config.read_text("utf-8").replace(
        "excluded_folders:\n", f"excluded_folders:\n- {name}\n"
    )
    config.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("new_vault_yaml", [True, False])
def test_a_memory_folder_with_other_settings_is_asked_about_before_the_save(
    tmp_path: Path, new_vault_yaml: bool
) -> None:
    vault, memory = _vault(tmp_path), _vault(tmp_path, "memory")
    _leave_out(vault, "Private")
    profile = _profile(tmp_path, vault)
    if not new_vault_yaml:
        (memory / ".datacron" / "VAULT.yaml").unlink()
    before = profile.read_bytes()

    with pytest.raises(CompanionRefusalError) as refused:
        _save(profile, memory)

    assert (refused.value.code, refused.value.field) == ("settings_change", "memory_vault_path")
    assert "Private" in str(refused.value)
    assert profile.read_bytes() == before
    _save(profile, memory, accept_settings=[str(memory)])
    assert read_companion_profile(profile).profile.memory_vault_path == str(memory)
    config = memory / ".datacron" / "VAULT.yaml"
    assert not config.exists() or "Private" not in config.read_text("utf-8")


def test_a_memory_folder_with_the_same_settings_asks_nothing(tmp_path: Path) -> None:
    vault, memory = _vault(tmp_path), _vault(tmp_path, "memory")
    profile = _profile(tmp_path, vault)

    _save(profile, memory)

    assert read_companion_profile(profile).profile.memory_vault_path == str(memory)


def test_a_settings_file_that_cannot_be_read_is_asked_about(tmp_path: Path) -> None:
    vault, memory = _vault(tmp_path), _vault(tmp_path, "memory")
    profile = _profile(tmp_path, vault)
    (memory / ".datacron" / "VAULT.yaml").write_text("- not a mapping\n", encoding="utf-8")

    with pytest.raises(CompanionRefusalError) as refused:
        _save(profile, memory)

    assert refused.value.code == "settings_change"


@needs_node
def test_the_page_asks_about_the_settings_and_sends_the_answer(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
let count = 0;
routes["/api/vaults"] = (body) => (body.accept_settings ? [200, copy(STATE)]
  : [409, { code: "settings_change", path: "D:/m", error: "SETTINGS?" }]);
const body = { profile: {} };
await postWithFolderAnswer("/api/vaults", body);
out.asked = window.asked;
out.sent = body.accept_settings;
""",
    )

    assert out == {"asked": ["SETTINGS?"], "sent": ["D:/m"]}


# -- the durability hint ------------------------------------------------------------------


@needs_node
def test_the_durability_hint_waits_for_every_connected_assistant(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const entry = (name, strict) => ({ client_id: name, display_name: name, scope: "user",
  config_path: name, registration: "registered_this_vault", strict: strict, write: false,
  same_vault: true });
const shown = async (targets) => {
  STATE.mcp_targets = targets;
  await click("btn-global-refresh");
  byId("sel-durability").value = "strict";
  renderDurabilityHint();
  return byId("row-durability-hint").hidden;
};
out.one = await shown([entry("a", true), entry("b", false)]);
out.all = await shown([entry("a", true), entry("b", true)]);
""",
    )

    assert out == {"one": False, "all": True}


# -- the entries in the vault folder ---------------------------------------------------


@pytest.mark.parametrize("stored", [True, False])
def test_a_refusal_also_reaches_the_entry_in_the_vault_folder(tmp_path: Path, stored: bool) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault, enable_write=stored)
    drafts = str(vault / "_drafts")
    project = vault / ".cursor" / "mcp.json"
    _entry(_config("cursor"), vault, {_WRITE: drafts})
    _entry(project, vault, {_WRITE: drafts})

    out = _configure(profile, enable_write=False)

    assert out["errors"] == []
    assert not _env(_config("cursor")).get(_WRITE)
    assert not _env(project).get(_WRITE)
    assert {(row["scope"], row["write"]) for row in out["installed"]} == {
        ("user", False),
        ("project", False),
    }
    assert not (vault / ".mcp.json").exists()


def test_the_default_configuration_repairs_the_entries_of_the_previous_memory_folder(
    tmp_path: Path,
) -> None:
    vault, old, new = _vault(tmp_path), _vault(tmp_path, "old"), _vault(tmp_path, "new")
    profile = _profile(tmp_path, vault, memory_vault_path=str(new))
    project = vault / ".cursor" / "mcp.json"
    previous = {"DATACRON_MEMORY_ROOT": str(old)}
    _entry(_config("cursor"), vault, previous)
    _entry(project, vault, {**previous, _WRITE: str(vault / "_drafts")})

    out = _configure(profile, keep_write=True)
    state = asyncio.run(get_companion_state(profile))

    assert out["errors"] == []
    assert _env(project)["DATACRON_MEMORY_ROOT"] == str(new)
    assert _env(project)[_WRITE] == str(vault / "_drafts")
    assert {
        row["registration"] for row in state["mcp_targets"] if row["client_id"] == "cursor"
    } == {"registered_this_vault"}


def test_the_vault_folder_choice_leaves_the_other_entries_alone(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    drafts = str(vault / "_drafts")
    _entry(_config("cursor"), vault, {_WRITE: drafts})
    _entry(vault / ".cursor" / "mcp.json", vault, {_WRITE: drafts})

    _configure(profile, install_scope="project", enable_write=False)

    assert _env(_config("cursor"))[_WRITE] == drafts


@needs_node
def test_the_question_names_the_entries_of_the_vault_folder(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
const project = (entry) => Object.assign(entry, { scope: "project" });
await show([row("cursor", "Cursor", true), project(row("cursor", "Cursor", true))]);
touch(false);
out.all = await ask();
byId("sel-mcp-scope").value = "project";
await show([row("cursor", "Cursor", true), project(row("cursor", "Cursor", false))]);
touch(false);
out.folder = await ask();
""",
    )

    assert "The settings already in your vault folder are updated too: Cursor." in out["all"]
    assert "Losing write access: Cursor." in out["all"]
    assert "not changed and can still write: Cursor." not in out["all"]
    assert "not changed and can still write: Cursor." in out["folder"]
    assert "Losing write access" not in out["folder"]


# -- the permission of the whole computer ----------------------------------------------


@pytest.mark.parametrize(
    ("user", "system", "expected"),
    [(None, None, False), ("D:/machine", None, True), (None, "D:/machine", True)],
)
def test_the_state_says_that_the_computer_grants_writing_and_not_where(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    user: str | None,
    system: str | None,
    expected: bool,
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    _entry(_config("cursor"), vault)
    monkeypatch.setattr(companion_api, "get_user_write_env", lambda: user)
    if system:
        monkeypatch.setenv(_WRITE, system)

    state = asyncio.run(get_companion_state(profile))

    assert state["machine_write"] is expected
    assert state["mcp_targets"][0]["write"] is (None if expected else False)
    assert "D:/machine" not in json.dumps(state["mcp_targets"])


@needs_node
def test_no_question_promises_a_block_that_the_computer_permission_lifts(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
STATE.machine_write = true;
await show([row("a", "Cursor", true), row("b", "Codex CLI", null)]);
out.keep = await ask();
touch(false);
out.refuse = await ask();
routes["/api/migrate"] = () => [200, { preview: { memory_missing: false } }];
byId("inp-mem-vault").value = "D:/new-memory";
byId("chk-migrate-clients").checked = true;
window.answer = false;
await click("btn-migrate-dual");
out.migrate = window.asked[window.asked.length - 1];
byId("inp-vault").value = "D:/typed-and-not-saved";
await click("btn-migrate-dual");
out.generic = window.asked[window.asked.length - 1];
for (const scope of ["project", "both"]) {
  byId("sel-migrate-scope").value = scope;
  await click("btn-migrate-dual");
  out[scope] = window.asked[window.asked.length - 1];
}
""",
    )

    for key in ("keep", "migrate", "generic", "project", "both"):
        assert "set for the whole computer" in out[key], key
        assert "can only read" not in out[key], key
        assert "only be able to read" not in out[key], key
    for key in ("generic", "project", "both"):
        assert "sets write folders for another folder can no longer write" in out[key], key
    assert "these assistants can still write where it allows" in out["refuse"]
    assert "Losing write access" not in out["refuse"]


# -- read-only -------------------------------------------------------------------------


def test_a_ticked_box_lifts_the_read_only_mode_of_an_entry(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    _entry(_config("cursor"), vault, {"DATACRON_READ_ONLY": "true"})
    state = asyncio.run(get_companion_state(profile))

    out = _configure(profile, enable_write=True)

    assert state["mcp_targets"][0]["read_only"] is True
    assert "DATACRON_READ_ONLY" not in _env(_config("cursor"))
    assert [row["write"] for row in out["installed"]] == [True]


def test_an_untouched_box_keeps_the_read_only_mode_of_an_entry(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    _entry(_config("cursor"), vault, {"DATACRON_READ_ONLY": "true"})

    _configure(profile, keep_write=True)

    assert _env(_config("cursor"))["DATACRON_READ_ONLY"] == "true"


def test_read_only_mode_takes_the_write_access_the_question_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault, enable_write=True)
    _entry(_config("cursor"), vault, {_WRITE: str(vault / "_drafts")})
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    out = _configure(profile, keep_write=True)

    assert [row["write"] for row in out["installed"]] == [False]
    assert _env(_config("cursor"))["DATACRON_READ_ONLY"] == "true"
    assert read_companion_profile(profile).profile.enable_write is True


@needs_node
def test_a_ticked_box_says_that_it_lifts_read_only(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
await show([Object.assign(row("a", "Cursor", false), { read_only: true })]);
touch(true);
out.confirm = await ask();
""",
    )

    assert "The read-only mode set in their entry is removed: Cursor." in out["confirm"]


# -- the box and undo ------------------------------------------------------------------


@needs_node
def test_the_way_back_to_undo_can_be_followed_when_the_box_is_ticked(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
STATE.profile_snapshot.profile.enable_write = false;
out.box = await show([row("a", "Cursor", true)]);
touch(false);
touch(true);
await ask();
out.body = body;
""",
    )

    assert out["box"][:2] == [True, False]
    assert "untick this box, tick it again, then click Configure" in out["box"][2]
    assert out["body"]["enable_write"] is True


def test_ticking_again_stores_the_choice_that_gives_undo_back(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault, enable_write=False)
    _entry(_config("cursor"), vault, {_WRITE: str(vault / "_drafts")})

    _configure(profile, enable_write=True)

    assert read_companion_profile(profile).profile.enable_write is True


@needs_node
def test_a_touched_box_says_what_will_be_sent_and_offers_the_way_back(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
const keep = byId("btn-mcp-write-keep");
const hint = () => [keep.hidden, byId("mcp-write-hint").textContent];
await show([row("a", "Cursor", true), row("b", "Codex CLI", false)]);
out.before = hint();
touch(true);
touch(false);
out.touched = hint();
let focused = 0;
chk.focus = () => { focused += 1; };
await click("btn-mcp-write-keep");
out.focused = focused;
out.back = hint();
await ask();
out.body = body;
""",
    )

    assert out["before"][0] is True
    assert out["touched"][0] is False
    assert "will remove the write permission" in out["touched"][1]
    assert out["back"] == out["before"]
    assert out["body"]["keep_write"] is True
    assert out["focused"] == 1


@needs_node
def test_read_only_turned_on_after_a_touch_leaves_no_way_back_beside_a_locked_box(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
await show([row("a", "Cursor", true)]);
touch(false);
STATE.read_only = true;
await click("btn-global-refresh");
out.state = [chk.disabled, byId("btn-mcp-write-keep").hidden, byId("mcp-write-hint").hidden];
""",
    )

    assert out["state"] == [True, True, True]


# -- the settings question -------------------------------------------------------------


def _question(profile: Path, memory: Path, lang: str) -> str:
    stored = read_companion_profile(profile)
    values = {**asdict(stored.profile), "ui_language": lang}
    write_companion_profile_cas(values, path=profile, expected_hash=stored.content_hash)
    with pytest.raises(CompanionRefusalError) as refused:
        _save(profile, memory)
    return str(refused.value)


def _vault_yaml(folder: Path, edit: Callable[[dict[str, Any]], None]) -> None:
    config = folder / ".datacron" / "VAULT.yaml"
    data = yaml.safe_load(config.read_text("utf-8"))
    edit(data)
    config.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_an_unreadable_old_file_does_not_make_the_new_one_unreadable(
    tmp_path: Path, lang: str
) -> None:
    vault, memory = _vault(tmp_path), _vault(tmp_path, "memory")
    profile = _profile(tmp_path, vault)
    (vault / ".datacron" / "VAULT.yaml").write_text("- not a mapping\n", encoding="utf-8")
    _vault_yaml(memory, lambda data: data.update(excluded_folders=["Private"]))

    question = _question(profile, memory, lang)

    assert question.count(t("companion.errors.settings_unreadable", locale=lang)) == 1
    assert "Private." in question


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_an_empty_list_of_folders_is_said_in_a_word(tmp_path: Path, lang: str) -> None:
    vault, memory = _vault(tmp_path), _vault(tmp_path, "memory")
    profile = _profile(tmp_path, vault)
    _vault_yaml(vault, lambda data: data.update(excluded_folders=[]))

    question = _question(profile, memory, lang)

    none = t("companion.errors.settings_none", locale=lang)
    assert none in ("none", "aucun")
    assert f": {none}. " in question


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_the_question_names_the_setting_that_differs(tmp_path: Path, lang: str) -> None:
    vault, memory = _vault(tmp_path), _vault(tmp_path, "memory")
    profile = _profile(tmp_path, vault)
    _vault_yaml(memory, lambda data: data.update(archive_tags=["old"]))

    question = _question(profile, memory, lang)

    assert "archive_tags" in question
    assert ".git" not in question


# -- what a setup run says -------------------------------------------------------------


@pytest.mark.parametrize("operation", ["configure", "migrate"])
def test_an_entry_of_an_absent_assistant_is_named_in_words(tmp_path: Path, operation: str) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault, ui_language="en")
    project = vault / ".mcp.json"
    _entry(project, vault)
    _entry(_config("cursor"), vault)
    before = project.read_bytes()

    if operation == "configure":
        warnings = _configure(profile, keep_write=True)["warnings"]
    else:
        warnings = _migrate(profile, vault, tmp_path / "memory")["migration"]["warnings"]

    assert project.read_bytes() == before
    expected = t("companion.mcp.warn_not_updated", locale="en", names="Claude Code (vault folder)")
    assert expected in warnings
    assert not any("'project'" in item or "claude-code" in item for item in warnings)


# Setup texts with an option that are refusals of an argument the panel never sends.
_OPTION_REFUSALS = frozenset(
    {
        "help",
        "machine_wide_requires_write",
        "memory_layouts_differ_destructive",
        "memory_vaults_differ_destructive",
        "preset_ro_no_mutable",
        "preset_ro_no_runbook",
        "preset_ro_no_write_paths",
        "preset_team_no_disable_write",
        "profile_root_refused",
        "single_vault_conflict",
        "summary_index_skipped",
        "vault_required_non_interactive",
        "write_path_help",
        "write_path_no_write",
    }
)


def _option_texts() -> list[str]:
    catalog = json.loads(
        (Path(companion_api.__file__).parents[1] / "i18n" / "locales" / "en.json").read_text(
            "utf-8"
        )
    )
    return sorted(
        key
        for key, text in catalog["cli"]["setup"].items()
        if isinstance(text, str) and "--" in text and key not in _OPTION_REFUSALS
    )


@pytest.mark.parametrize("key", _option_texts())
@pytest.mark.parametrize("lang", ["en", "fr"])
def test_a_panel_user_is_never_told_to_pass_an_option(key: str, lang: str) -> None:
    template = t(f"cli.setup.{key}", locale="en")
    values = {field: f"<{field}>" for field in re.findall(r"{(\w+)}", template)}
    message = t(f"cli.setup.{key}", locale=lang, **values)

    (worded,) = companion_api._companion_messages([message], client="all", locale=lang)

    assert all(value in worded for value in values.values()), worded
    assert "--" not in worded


@pytest.mark.parametrize("limited", [False, True])
@pytest.mark.parametrize("operation", ["keep", "refuse", "migrate"])
def test_no_write_folder_of_an_entry_leaves_the_server_in_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, limited: bool
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    drafts, outside = vault / "_drafts", (vault / "_journal", vault / "_memory")
    held = os.pathsep.join(map(str, (drafts, *outside)))
    _entry(_config("cursor"), vault, {_WRITE: held})
    _entry(_config("gemini-cli"), vault, {"DATACRON_READ_ONLY": "true"})
    if limited:
        policy = EnterprisePolicy(allowed_write_roots=(drafts,))
        for module in (companion_api, setup_wizard):
            monkeypatch.setattr(module, "load_system_policy", lambda: (Path("p.yaml"), policy))

    if operation == "migrate":
        warnings = _migrate(profile, vault, tmp_path / "memory")["migration"]["warnings"]
    else:
        payload = {"keep_write": True} if operation == "keep" else {"enable_write": False}
        warnings = _configure(profile, **payload)["warnings"]

    for folder in (drafts, *outside, tmp_path / "memory" / "_memory"):
        assert not any(str(folder) in item for item in warnings), folder
    differ = [item for item in warnings if "do not all hold" in item]
    assert len(differ) == (1 if operation == "refuse" else 0)
    said = t("companion.mcp.warn_folders_outside_policy", locale="en")
    # An untouched box and a migration drop the folders the policy refuses; said once.
    assert warnings.count(said) == (1 if limited and operation != "refuse" else 0)


def test_the_warning_of_mixed_settings_is_replaced_by_names() -> None:
    message = t("cli.setup.settings_differ", locale="en", details="Cursor (user): write D:/x")

    assert companion_api._panel_warnings([message], differ=None, locale="en") == []
    assert companion_api._panel_warnings([message], differ="NAMES", locale="en") == ["NAMES"]


def test_a_refusal_of_the_migration_names_the_scope_in_words() -> None:
    text = 'used by Cursor (user) "other": C:/x; Claude Code (project): C:/y'

    worded = companion_api._name_scopes(text, "fr")

    assert worded == (
        'used by Cursor (tout l\'ordinateur) "other": C:/x; Claude Code (le dossier du vault): C:/y'
    )


def test_the_french_words_of_the_assistants_page_are_consistent() -> None:
    assert "Relier" not in t("companion.mcp.headline", locale="fr")
    assert "Relier" not in t("companion.mcp.configure_confirm", locale="fr")
    assert "restaurer" in t("companion.mcp.confirm_undo_lost", locale="fr")


# -- the entries of a folder that was renamed ------------------------------------------


def _renamed(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Return a vault whose entries, in both places, still name its previous folder."""
    vault, old = _vault(tmp_path), tmp_path / "previous-name"
    env = {_WRITE: str(old / "_drafts"), "DATACRON_READ_PATHS": str(old)}
    project = vault / ".cursor" / "mcp.json"
    _entry(_config("cursor"), old, env)
    _entry(project, old, env)
    return vault, old, project


def _sentence(key: str, lang: str = "en") -> str:
    return t(
        f"companion.mcp.{key}",
        locale=lang,
        names="Cursor",
        choice=t("companion.choices.scope_project", locale=lang),
        section=t("companion.mcp.advanced", locale=lang),
        page=t("companion.nav.mcp", locale=lang),
        button=t("companion.mcp.configure_button", locale=lang),
    )


@pytest.mark.parametrize("operation", ["configure", "migrate"])
def test_an_entry_of_the_folder_that_names_another_one_is_said_with_the_way_out(
    tmp_path: Path, operation: str
) -> None:
    vault, old, project = _renamed(tmp_path)
    profile = _profile(tmp_path, vault)
    before = project.read_bytes()

    if operation == "configure":
        warnings = _configure(profile, keep_write=True)["warnings"]
        expected = _sentence("folder_elsewhere")
    else:
        memory = tmp_path / "memory"
        warnings = _migrate(profile, vault, memory)["migration"]["warnings"]
        expected = _sentence("folder_elsewhere_after_migration")
        stored = read_companion_profile(profile).profile
        assert stored.memory_vault_path == str(memory.resolve())

    assert expected in warnings
    assert project.read_bytes() == before

    out = _configure(profile, install_scope="project", keep_write=True)
    rows = asyncio.run(get_companion_state(profile))["mcp_targets"]

    assert out["errors"] == []
    assert all(row["installed"] for row in out["installed"])
    assert not any("name another folder" in item for item in out["warnings"])
    assert str(old) not in project.read_text("utf-8").replace("\\\\", "\\")
    assert {row["registration"] for row in rows if row["client_id"] == "cursor"} == {
        "registered_this_vault"
    }
    assert not any(row["registration"] == "registered_other_vault" for row in rows)


@needs_node
def test_after_the_way_out_no_line_and_no_badge_is_left(tmp_path: Path) -> None:
    vault, _old, _project = _renamed(tmp_path)
    profile = _profile(tmp_path, vault)
    _configure(profile, keep_write=True)
    left = asyncio.run(get_companion_state(profile))["mcp_targets"]
    _configure(profile, install_scope="project", keep_write=True)
    done = asyncio.run(get_companion_state(profile))["mcp_targets"]

    out = _run_page(
        tmp_path,
        _ROWS_JS
        + f"""
const shown = async (rows) => {{
  await show(rows);
  return [byId("mcp-assistants-text").textContent, byId("home-status-badge").textContent];
}};
STATE.readiness.index_stats.note_count = 3;
out.left = await shown({json.dumps(left)});
out.done = await shown({json.dumps(done)});
""",
    )

    assert "Cursor uses other folders than this panel." in out["left"][0]
    assert out["done"][0] == ""
    assert out["done"][1] != out["left"][1]


@needs_node
def test_both_questions_name_the_entry_of_the_folder_that_is_not_changed(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
const project = (entry) => Object.assign(entry, { scope: "project" });
await show([row("cursor", "Cursor", true), project(row("cursor", "Cursor", true, false))]);
out.configure = await ask();
routes["/api/migrate"] = () => [200, { preview: { memory_missing: false } }];
byId("inp-mem-vault").value = "D:/new-memory";
byId("chk-migrate-clients").checked = true;
window.answer = false;
await click("btn-migrate-dual");
out.migrate = window.asked[window.asked.length - 1];
byId("sel-mcp-scope").value = "project";
out.way = await ask();
byId("sel-mcp-scope").value = "user";
await show([row("cursor", "Cursor", true), project(row("cursor", "Cursor", true))]);
out.same = await ask();
""",
    )

    assert _sentence("folder_elsewhere") in out["configure"], out["configure"]
    assert _sentence("folder_elsewhere_after_migration") in out["migrate"]
    assert "name another folder" not in out["way"]
    assert "name another folder" not in out["same"]


# -- a later run that is refused -------------------------------------------------------


@pytest.mark.parametrize("broken", ["overlap", "invalid_settings"])
def test_a_refused_entry_of_the_folder_keeps_what_the_first_run_wrote(
    tmp_path: Path, broken: str
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault, enable_write=False)
    if broken == "overlap":
        memory = vault / "inner"
        memory.mkdir()
    else:
        memory = _vault(tmp_path, "memory")
        (memory / ".datacron" / "VAULT.yaml").write_text("- not a mapping\n", encoding="utf-8")
    project = vault / ".cursor" / "mcp.json"
    _entry(_config("cursor"), vault)
    _entry(project, vault, {"DATACRON_MEMORY_ROOT": str(memory)})
    before = project.read_bytes()

    out = _configure(profile, enable_write=True)

    assert project.read_bytes() == before
    assert {(row["scope"], row["installed"], row["write"]) for row in out["installed"]} == {
        ("user", True, True),
        ("project", False, None),
    }
    (detail,) = [row["detail"] for row in out["installed"] if row["scope"] == "project"]
    assert str(memory.resolve()) in detail
    assert "--" not in detail
    assert read_companion_profile(profile).profile.enable_write is True


def test_a_refused_run_of_a_migration_keeps_the_result(tmp_path: Path) -> None:
    vault, memory = _vault(tmp_path), tmp_path / "memory"
    profile = _profile(tmp_path, vault)
    project = vault / ".cursor" / "mcp.json"
    _entry(_config("cursor"), vault)
    _entry(project, vault)

    real = setup_wizard.run_setup

    async def refusing(plan: Any) -> Any:
        if plan.install_scope == "project":
            raise ValueError("REFUSED")
        return await real(plan)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(companion_api, "run_setup", refusing)
        out = _migrate(profile, vault, memory)["migration"]

    failed = [row for row in out["client_installs"] if not row["installed"]]
    assert [(row["scope"], row["detail"]) for row in failed] == [("project", "REFUSED")]
    assert out["profile_updated"] is True


# -- the way out touches the assistant concerned only ----------------------------------


def _two_writers(tmp_path: Path) -> tuple[Path, Path]:
    """Cursor and Claude Code write everywhere; only Cursor's folder entry names another."""
    vault, old = _vault(tmp_path), _vault(tmp_path, "old-notes")
    writable = {_WRITE: str(vault / "_drafts")}
    _entry(_config("cursor"), vault, writable)
    _entry(Path.home() / ".claude.json", vault, writable)
    _entry(vault / ".cursor" / "mcp.json", old, {_WRITE: str(old / "_drafts")})
    return vault, old


def _rights(profile: Path) -> dict[tuple[str, str], tuple[str, bool | None]]:
    rows = asyncio.run(get_companion_state(profile))["mcp_targets"]
    return {
        (row["client_id"], row["scope"]): (row["registration"], row["write"])
        for row in rows
        if row["client_id"] in ("cursor", "claude-code")
    }


def _folder_reads(names: str) -> str:
    return t("companion.mcp.confirm_folder_reads", locale="en", names=names)


_ASK_JS = r"""
const askFor = async (client, scope) => {
  byId("sel-mcp-client").value = client;
  byId("sel-mcp-scope").value = scope;
  return ask();
};
const askMigration = async (scope) => {
  routes["/api/migrate"] = () => [200, { preview: { memory_missing: false } }];
  byId("inp-mem-vault").value = "D:/new-memory";
  byId("chk-migrate-clients").checked = true;
  byId("sel-migrate-scope").value = scope;
  window.answer = false;
  await click("btn-migrate-dual");
  return window.asked[window.asked.length - 1];
};
"""


def _assert_names_the_folder_readers(question: str) -> None:
    assert _folder_reads("Claude Code") in question, question
    assert "Write access does not change." not in question
    assert "The other assistants keep" not in question
    assert "still will: Claude Code" not in question


@needs_node
def test_the_questions_name_who_will_only_read_in_the_vault_folder(tmp_path: Path) -> None:
    vault, _old = _two_writers(tmp_path)
    profile = _profile(tmp_path, vault)
    before = asyncio.run(get_companion_state(profile))["mcp_targets"]

    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + f"""
await show({json.dumps(before)});
out.everywhere = await askFor("all", "user");
out.wayOut = await askFor("cursor", "project");
out.folder = await askFor("all", "project");
out.both = await askFor("all", "both");
out.migrateFolder = await askMigration("project");
out.migrateBoth = await askMigration("both");
out.migrateUser = await askMigration("user");
STATE.machine_write = true;
await show({json.dumps(before)});
out.machine = await askFor("all", "both");
""",
    )

    sentence = t(
        "companion.mcp.folder_elsewhere",
        locale="en",
        names="Cursor",
        choice=t("companion.choices.scope_project", locale="en"),
        section=t("companion.mcp.advanced", locale="en"),
        button=t("companion.mcp.configure_button", locale="en"),
    )
    assert "choose Cursor in the assistant list" in sentence
    # The way out names the choices as such and ends with the button to press.
    assert 'then "Only in this vault folder" in "Advanced options", then click Configure.' in (
        sentence
    )
    assert sentence in out["everywhere"], out["everywhere"]
    assert "Claude Code" not in out["wayOut"]
    for name in ("folder", "both", "migrateFolder", "migrateBoth"):
        _assert_names_the_folder_readers(out[name])
    assert "only be able to read:" not in out["everywhere"]
    assert "only be able to read:" not in out["migrateUser"]
    # A permission of the whole computer may still allow writing: nothing is promised.
    assert "only be able to read:" not in out["machine"]
    assert "Write access does not change." not in out["machine"]


@needs_node
def test_without_a_loss_a_new_folder_entry_still_is_not_called_unchanged(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + """
const missing = (entry) => Object.assign(entry,
  { scope: "project", registration: "no_config_file", same_vault: false, write: null });
await show([row("claude-code", "Claude Code", true),
  missing(row("claude-code", "Claude Code", true))]);
out.both = await askFor("all", "both");
byId("inp-vault").value = "D:/another-vault";
out.typed = await askMigration("both");
""",
    )

    _assert_names_the_folder_readers(out["both"])
    generic = t("companion.vaults.migrate_confirm_rights_generic_both", locale="en")
    assert generic in out["typed"], out["typed"]
    assert "does not change" not in out["typed"]


def test_the_way_out_changes_the_entry_of_the_assistant_concerned_only(tmp_path: Path) -> None:
    vault, _old = _two_writers(tmp_path)
    profile = _profile(tmp_path, vault)
    user_files = [_config("cursor"), Path.home() / ".claude.json"]
    held = [path.read_bytes() for path in user_files]
    other_folder = ("registered_other_vault", True)
    assert _rights(profile) == {
        ("cursor", "user"): ("registered_this_vault", True),
        ("cursor", "project"): other_folder,
        ("claude-code", "user"): ("registered_this_vault", True),
        ("claude-code", "project"): ("no_config_file", None),
    }

    out = _configure(profile, client="cursor", install_scope="project", keep_write=True)

    assert out["errors"] == []
    assert not (vault / ".mcp.json").exists()
    assert [path.read_bytes() for path in user_files] == held
    rights = _rights(profile)
    assert rights[("cursor", "project")] == ("registered_this_vault", False)
    assert rights[("claude-code", "project")] == ("no_config_file", None)
    assert rights[("claude-code", "user")] == ("registered_this_vault", True)

    # What the question announces for every assistant at once is what setup does.
    _configure(profile, install_scope="project", keep_write=True)

    assert _rights(profile)[("claude-code", "project")] == ("registered_this_vault", False)


@pytest.mark.parametrize("operation", ["configure", "migrate"])
def test_several_folder_entries_are_taken_one_assistant_at_a_time(
    tmp_path: Path, operation: str
) -> None:
    vault, old = _two_writers(tmp_path)
    _entry(vault / ".mcp.json", old)
    profile = _profile(tmp_path, vault)

    if operation == "configure":
        warnings = _configure(profile, keep_write=True)["warnings"]
        key = "folder_elsewhere_several"
    else:
        warnings = _migrate(profile, vault, tmp_path / "memory")["migration"]["warnings"]
        key = "folder_elsewhere_after_migration_several"

    (line,) = [item for item in warnings if "name another folder" in item]
    assert "one assistant at a time" in line
    assert line == t(
        f"companion.mcp.{key}",
        locale="en",
        names="Claude Code, Cursor",
        choice=t("companion.choices.scope_project", locale="en"),
        section=t("companion.mcp.advanced", locale="en"),
        page=t("companion.nav.mcp", locale="en"),
        button=t("companion.mcp.configure_button", locale="en"),
    )


@needs_node
def test_the_page_says_to_take_several_assistants_one_at_a_time(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + """
const elsewhere = (id, name) =>
  Object.assign(row(id, name, true, false), { scope: "project" });
await show([row("cursor", "Cursor", true), elsewhere("cursor", "Cursor"),
  elsewhere("claude-code", "Claude Code")]);
out.ask = await askFor("all", "user");
""",
    )

    assert "take one assistant at a time" in out["ask"], out["ask"]


# -- a memory vault only an entry names -------------------------------------------------


def test_the_way_out_of_a_kept_memory_vault_works(tmp_path: Path) -> None:
    vault, memory = _vault(tmp_path), _vault(tmp_path, "memory")
    profile = _profile(tmp_path, vault)
    writable = str(memory / "_drafts")
    _entry(_config("cursor"), vault, {"DATACRON_MEMORY_ROOT": str(memory), _WRITE: writable})

    first = _configure(profile, keep_write=True)

    page = t("companion.nav.vaults", locale="en")
    assert (
        t("companion.mcp.warn_memory_kept", locale="en", path=str(memory), page=page)
        in first["warnings"]
    )
    assert any("save, then configure again." in item for item in first["warnings"])
    assert _rights(profile)[("cursor", "user")][0] == "registered_other_vault"

    # What the page sends on Save: the whole profile.
    stored = read_companion_profile(profile)
    body = {
        "profile": {**asdict(stored.profile), "memory_vault_path": str(memory)},
        "expected_hash": stored.content_hash,
    }
    asyncio.run(save_companion_topology(body, profile_path=profile))
    second = _configure(profile, keep_write=True)

    assert not any(str(memory) in item for item in second["warnings"]), second["warnings"]
    assert _rights(profile)[("cursor", "user")] == ("registered_this_vault", True)
    assert _env(_config("cursor"))[_WRITE] == writable


# -- a refusal of the first run ---------------------------------------------------------


def test_a_settings_file_that_does_not_load_is_refused_in_the_words_of_the_panel(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    _entry(_config("cursor"), vault)
    (vault / ".datacron" / "VAULT.yaml").write_text("- not a mapping\n", encoding="utf-8")
    before = _config("cursor").read_bytes()

    with pytest.raises(ValueError, match="does not load") as refusal:
        _configure(profile, keep_write=True)

    text = str(refusal.value)
    assert "--" not in text, text
    assert "Correct this file, then configure again." in text
    assert _config("cursor").read_bytes() == before


# -- what a real browser showed --------------------------------------------------------


@needs_node
def test_an_assistant_that_keeps_writing_in_one_place_has_its_own_sentence(
    tmp_path: Path,
) -> None:
    vault, _old = _two_writers(tmp_path)
    profile = _profile(tmp_path, vault)
    before = asyncio.run(get_companion_state(profile))["mcp_targets"]

    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + f"""
await show({json.dumps(before)});
out.both = await askFor("cursor", "both");
out.wayOut = await askFor("cursor", "project");
STATE.machine_write = true;
await show({json.dumps(before)});
out.machine = await askFor("cursor", "both");
""",
    )

    split = t(
        "companion.mcp.confirm_keep_split",
        locale="en",
        name="Cursor",
        kept="on this computer",
        lost="in this vault folder",
    )
    for name in ("both", "wayOut"):
        assert split in out[name], out[name]
        assert "Will no longer be able to write" not in out[name]
        assert "still will" not in out[name]
    # The entry that loses writing gets an empty value, which the computer does not lift.
    assert split in out["machine"], out["machine"]
    assert "gets no write folder of its own" not in out["machine"]
    assert "still will: Cursor" not in out["machine"]


@needs_node
def test_a_change_of_language_rewrites_the_step_by_hand_and_the_hint(tmp_path: Path) -> None:
    french = companion_api.companion_i18n_bundle("fr")

    out = _run_page(
        tmp_path,
        _ROWS_JS
        + f"""
STATE.manual_steps = [{{ client_id: "cursor", display_name: "Cursor", line: "X" }}];
await show([row("a", "Cursor", true), row("b", "Codex CLI", false)]);
routes["/api/preferences"] = () => [200, {{
  i18n: {json.dumps(french)}, profile_snapshot: STATE.profile_snapshot }}];
byId("lang-select").value = "fr";
byId("lang-select").listeners.change.forEach((fn) => fn());
await settle();
out.title = byId("mcp-manual-steps").children[0].textContent;
out.hint = byId("mcp-write-hint").textContent;
""",
    )

    assert out["title"] == t("companion.mcp.manual_title", locale="fr")
    assert out["hint"] == t("companion.mcp.write_mixed_hint", locale="fr")


@needs_node
def test_the_write_box_follows_the_chosen_assistant(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + """
await show([row("cursor", "Cursor", true), row("codex-cli", "Codex CLI", false)]);
out.all = byId("mcp-write-hint").textContent;
const choose = (id) => {
  byId("sel-mcp-client").value = id;
  byId("sel-mcp-client").listeners.change.forEach((fn) => fn());
  return [chk.checked, byId("mcp-write-hint").textContent];
};
out.cursor = choose("cursor");
out.codex = choose("codex-cli");
await show([row("cursor", "Cursor", true),
  Object.assign(row("cursor", "Cursor", false), { scope: "project" })]);
out.one = choose("cursor");
STATE.read_only = true;
await show([row("cursor", "Cursor", true)]);
out.readOnly = choose("cursor")[0];
""",
    )

    assert "To remove the right, tick the box, then untick it." in out["all"]
    assert out["cursor"] == [True, ""]
    assert out["codex"] == [False, ""]
    assert out["one"] == [False, t("companion.mcp.write_mixed_one_hint", locale="en")]
    assert out["readOnly"] is False


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_read_only_says_that_the_loss_stays_and_that_configure_stays_open(lang: str) -> None:
    after = {"en": "after read-only mode is turned off", "fr": "après la fin du mode lecture"}
    button = t("companion.mcp.configure_button", locale=lang)

    assert after[lang] in t("companion.mcp.confirm_read_only", locale=lang)
    assert button in t("companion.app.banner_read_only_configure", locale=lang)
    for source in ("settings", "policy"):
        assert button not in t(f"companion.app.banner_read_only_{source}", locale=lang)


@needs_node
def test_keeping_the_previous_settings_is_not_an_error_and_puts_the_folder_back(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        """
const field = byId("inp-mem-vault");
const saved = field.value;
field.value = "D:/other-memory";
routes["/api/topology"] = () => [409, { code: "settings_change", path: "D:/other-memory",
  field: "memory_vault_path", error: "SETTINGS?" }];
window.answer = false;
await click("btn-save-topology");
out.back = field.value === saved;
out.status = byId("status-message").textContent;
out.kind = byId("status-message").className;
out.underField = byId("err-inp-mem-vault").textContent;
""",
    )

    assert out["back"] is True
    assert out["status"] == t("companion.vaults.kept_previous", locale="en")
    assert "status-error" not in out["kind"]
    assert out["underField"] == ""


@needs_node
def test_the_lines_of_assistants_elsewhere_say_what_to_do(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
const line = () => byId("mcp-assistants-text").textContent;
await show([row("cursor", "Cursor", true, false)]);
out.user = line();
out.home = byId("home-assistants-text").textContent;
await show([row("cursor", "Cursor", true),
  Object.assign(row("cursor", "Cursor", true, false), { scope: "project" })]);
out.folder = line();
""",
    )

    press = t(
        "companion.mcp.press_configure_one",
        locale="en",
        all=t("companion.choices.client_all", locale="en"),
        choice=t("companion.choices.scope_user", locale="en"),
        section=t("companion.mcp.advanced", locale="en"),
        button=t("companion.mcp.configure_button", locale="en"),
    )
    assert press in out["user"], out["user"]
    assert press not in out["home"]
    # A configuration of the whole computer does not touch the folder entry.
    assert press not in out["folder"]
    assert "choose Cursor in the assistant list" in out["folder"]


def test_the_scope_that_names_both_places_comes_last(tmp_path: Path) -> None:
    profile = _profile(tmp_path, _vault(tmp_path))

    scopes = asyncio.run(get_companion_state(profile))["choices"]["scopes"]

    assert scopes == ["user", "project", "both"]
    for lang, words in (("en", "this vault folder"), ("fr", "dans le dossier de ce vault")):
        assert words in t("companion.choices.scope_both", locale=lang)
    assert len(t("companion.choices.scope_user", locale="en")) < 32


@pytest.mark.parametrize("key", ["confirm_machine_keep", "confirm_machine_refuse"])
def test_the_permission_of_the_computer_says_where_to_remove_it(key: str) -> None:
    assert "Edit environment variables for your account" in t(f"companion.mcp.{key}", locale="en")
    assert "Modifier les variables d'environnement pour votre compte" in t(
        f"companion.mcp.{key}", locale="fr"
    )


@needs_node
def test_the_step_by_hand_says_why_and_can_be_copied(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.manual_steps = [{ client_id: "cursor", display_name: "Cursor", line: "PASTE ME" }];
await click("btn-global-refresh");
const box = byId("mcp-manual-steps");
out.label = box.children[1].textContent;
const copy = box.children[3];
let copied = "";
Object.defineProperty(globalThis, "navigator",
  { value: { clipboard: { writeText: async (v) => { copied = v; } } }, configurable: true });
copy.listeners.click.forEach((fn) => fn());
await settle();
out.button = [copy.textContent, copy.attrs["aria-label"]];
out.copied = copied;
out.status = byId("status-message").textContent;
""",
    )

    assert "at the start of each conversation" in out["label"]
    assert out["button"] == ["Copy", "Copy the text for Cursor"]
    assert out["copied"] == "PASTE ME"
    assert out["status"] == "Copied."


@needs_node
def test_a_french_result_has_its_space_before_the_colon(tmp_path: Path) -> None:
    french = companion_api.companion_i18n_bundle("fr")

    out = _run_page(
        tmp_path,
        f"""
APP_STATE.i18n = {json.dumps(french)};
renderMcpSetup({{ installed: [{{ display_name: "Cursor", scope: "user", installed: true }}] }});
out.result = byId("mcp-targets-box").textContent;
""",
    )

    assert "Cursor (tout l'ordinateur) : " in out["result"], out["result"]


def test_the_button_that_leaves_each_access_has_the_width_of_its_text() -> None:
    html = render_companion_html("t", i18n=companion_api.companion_i18n_bundle("en"), nonce="n")

    # A button placed straight in the card, a column, is stretched across it.
    assert re.search(r'<div class="row">\s*<button[^>]*id="btn-mcp-write-keep"', html)


# -- the permission of the computer, in the hints and when the box is unticked ---------


def test_unticking_removes_an_empty_value_that_blocked_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    profile = _profile(tmp_path, vault)
    _entry(_config("cursor"), vault, {_WRITE: ""})
    monkeypatch.setattr(companion_api, "get_user_write_env", lambda: "D:/machine")
    before = asyncio.run(get_companion_state(profile))["mcp_targets"][0]["write"]

    _configure(profile, enable_write=False)

    # What the question has to announce: this entry was blocked and no longer is.
    assert before is False
    assert _WRITE not in _env(_config("cursor"))


@needs_node
@pytest.mark.parametrize(
    ("values", "key"),
    [
        ("[null, false]", "write_unknown_hint"),
        ("[true, false]", "write_mixed_hint"),
    ],
)
def test_under_the_computer_permission_no_hint_says_that_unticking_removes_the_right(
    tmp_path: Path, values: str, key: str
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + f"""
STATE.machine_write = true;
const [first, second] = {values};
out.hint = (await show([row("cursor", "Cursor", first),
  row("codex-cli", "Codex CLI", second)]))[2];
touch(true);
touch(false);
out.touched = byId("mcp-write-hint").textContent;
out.confirm = await ask();
""",
    )

    assert out["hint"] == t(f"companion.mcp.{key}_machine", locale="en")
    assert "untick it" not in out["hint"]
    assert out["touched"] == t("companion.mcp.write_touched_off_machine", locale="en")
    gain = t("companion.mcp.confirm_machine_gain", locale="en", names="Codex CLI")
    assert gain in out["confirm"], out["confirm"]
    if values == "[true, false]":
        lost = t("companion.mcp.confirm_lose_own_folders", locale="en", names="Cursor")
        assert lost in out["confirm"], out["confirm"]


@needs_node
def test_the_steps_of_windows_are_given_only_for_a_variable_of_the_account(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
STATE.machine_write = true;
for (const inAccount of [true, false]) {
  STATE.machine_write_in_account = inAccount;
  await show([row("cursor", "Cursor", true)]);
  keepEachRight();
  out["keep" + inAccount] = await ask();
  touch(false);
  out["refuse" + inAccount] = await ask();
}
""",
    )

    for name in ("keep", "refuse"):
        assert "Edit environment variables for your account" in out[f"{name}true"]
        assert "Edit environment variables" not in out[f"{name}false"]
        assert "may need an administrator" in out[f"{name}false"]


@pytest.mark.parametrize(("user", "expected"), [("D:/machine", True), (None, False), ("", False)])
def test_the_state_says_whether_the_variable_is_one_of_the_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user: str | None, expected: bool
) -> None:
    profile = _profile(tmp_path, _vault(tmp_path))
    monkeypatch.setattr(companion_api, "get_user_write_env", lambda: user)
    monkeypatch.setenv(_WRITE, "D:/system")

    state = asyncio.run(get_companion_state(profile))

    assert state["machine_write_in_account"] is expected


# -- the other assistants, one scope at a time -----------------------------------------


@needs_node
def test_the_way_to_the_other_assistants_names_the_scope_that_stays_chosen(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + """
byId("sel-mcp-scope").value = "project";
await show([row("claude-code", "Claude Code", true, false)]);
out.line = byId("mcp-assistants-text").textContent;
out.scope = byId("sel-mcp-scope").value;
""",
    )

    assert out["scope"] == "project"
    choice = t("companion.choices.scope_user", locale="en")
    assert f'"{choice}" in "Advanced options", then click Configure.' in out["line"]


def test_following_both_ways_out_leaves_no_entry_elsewhere(tmp_path: Path) -> None:
    vault, old = _vault(tmp_path), _vault(tmp_path, "old-notes")
    profile = _profile(tmp_path, vault)
    _entry(vault / ".cursor" / "mcp.json", old)
    _entry(Path.home() / ".claude.json", old)

    _configure(profile, client="cursor", install_scope="project", keep_write=True)
    _configure(profile, client="all", install_scope="user", keep_write=True)

    rows = asyncio.run(get_companion_state(profile))["mcp_targets"]
    assert not any(row["registration"] == "registered_other_vault" for row in rows)


# -- a touched box and another choice of assistants ------------------------------------


@needs_node
@pytest.mark.parametrize(("first", "then"), [("cursor", "all"), ("cursor", "codex-cli")])
def test_a_touched_box_does_not_follow_to_another_choice(
    tmp_path: Path, first: str, then: str
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + f"""
const choose = (id) => {{
  byId("sel-mcp-client").value = id;
  byId("sel-mcp-client").listeners.change.forEach((fn) => fn());
}};
await show([row("cursor", "Cursor", true), row("codex-cli", "Codex CLI", false)]);
choose("{first}");
touch(false);
choose("{then}");
out.box = [chk.checked, byId("btn-mcp-write-keep").hidden,
  byId("mcp-write-hint").textContent];
await ask();
out.body = body;
""",
    )

    assert out["box"][:2] == [False, True]
    assert t("companion.mcp.write_touch_dropped", locale="en") in out["box"][2]
    assert out["body"] == {"client": then, "install_scope": "user", "keep_write": True}


# -- the box and the vault folder ------------------------------------------------------


@needs_node
def test_the_box_says_how_to_let_an_assistant_write_in_the_vault_folder(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + """
const missing = (entry) => Object.assign(entry,
  { scope: "project", registration: "no_config_file", same_vault: false, write: null });
const rows = () => [row("claude-code", "Claude Code", true),
  missing(row("claude-code", "Claude Code", true))];
const scope = (value) => {
  byId("sel-mcp-scope").value = value;
  byId("sel-mcp-scope").listeners.change.forEach((fn) => fn());
  return byId("mcp-write-hint").textContent;
};
await show(rows());
out.folder = scope("project");
out.box = chk.checked;
out.user = scope("user");
STATE.machine_write = true;
await show(rows());
out.machine = scope("project");
""",
    )

    assert out["box"] is True
    assert out["folder"] == " ".join(
        (
            _folder_reads("Claude Code"),
            t("companion.mcp.write_folder_reads_untick", locale="en"),
            t("companion.mcp.write_folder_reads_all", locale="en"),
        )
    )
    assert out["user"] == ""
    assert out["machine"] == ""


# -- settings files that are already there ----------------------------------------------


@needs_node
def test_a_file_that_is_already_in_the_folder_is_said_updated_not_added(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + """
const project = (entry) => Object.assign(entry, { scope: "project" });
await show([row("cursor", "Cursor", true), project(row("cursor", "Cursor", true, false))]);
out.configure = await askFor("cursor", "project");
out.migrate = await askMigration("project");
""",
    )

    updated = t("companion.mcp.confirm_folder_updated", locale="en", names="Cursor")
    for name in ("configure", "migrate"):
        assert updated in out[name], out[name]
        assert "Settings files will be added" not in out[name], out[name]


# -- read-only mode with a folder gone ---------------------------------------------------


@needs_node
def test_the_banner_does_not_offer_a_configure_button_that_is_locked(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const line = () => byId("banner-read-only-configure").hidden;
STATE.read_only = true;
await click("btn-global-refresh");
out.open = line();
STATE.readiness.folder_missing = { path: "D:/gone" };
await click("btn-global-refresh");
out.locked = [line(), byId("btn-mcp-configure").disabled];
""",
    )

    assert out["open"] is False
    assert out["locked"] == [True, True]


# -- a change of language ----------------------------------------------------------------


@needs_node
def test_no_sentence_stays_in_the_previous_language(tmp_path: Path) -> None:
    french = companion_api.companion_i18n_bundle("fr")

    out = _run_page(
        tmp_path,
        f"""
STATE.readiness.memory_source = "environment";
STATE.readiness.memory_root = "D:/mem";
await click("btn-global-refresh");
routes["/api/mcp-setup"] = () => [200, {{ installed: [{{ display_name: "Cursor",
  scope: "user", installed: false, detail: "DETAIL-EN" }}], warnings: ["WARNING-EN"],
  errors: ["ERROR-EN"] }}];
await click("btn-mcp-configure");
out.before = byId("mcp-targets-box").textContent;
routes["/api/preferences"] = () => [200, {{
  i18n: {json.dumps(french)}, profile_snapshot: STATE.profile_snapshot }}];
byId("lang-select").value = "fr";
byId("lang-select").listeners.change.forEach((fn) => fn());
await settle();
out.after = byId("mcp-targets-box").textContent;
out.memory = byId("mem-env-hint").textContent;
renderMigration({{ warnings: ["MIGRATION-FR"] }}, false, true);
APP_STATE.i18n = STATE.i18n;
document.documentElement.lang = "en";
renderMigration(MIGRATION_CACHE.mig, false, true);
out.migration = byId("vaults-output").textContent;
""",
    )

    for sent in ("DETAIL-EN", "WARNING-EN", "ERROR-EN"):
        assert sent in out["before"]
        assert sent not in out["after"]
    assert t("companion.mcp.messages_left_out", locale="fr") in out["after"]
    assert "Cursor" in out["after"]
    assert out["memory"] == t("companion.vaults.memory_from_env_hint", locale="fr", path="D:/mem")
    assert "MIGRATION-FR" not in out["migration"]


# -- what the questions and hints say ----------------------------------------------------


@needs_node
def test_the_generic_sentence_of_a_migration_claims_only_the_places_it_writes(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + """
await show([]);
out.plainFolder = await askMigration("project");
out.plainBoth = await askMigration("both");
STATE.machine_write = true;
await show([]);
out.folder = await askMigration("project");
out.both = await askMigration("both");
""",
    )

    for lang, place in (("en", "In that folder, a"), ("fr", "Dans ce dossier, u")):
        folder = t("companion.vaults.migrate_confirm_rights_generic_folder", locale=lang)
        both = t("companion.vaults.migrate_confirm_rights_generic_both", locale=lang)
        first, second = folder.split(". ")
        assert second.startswith(place), folder
        assert both == f"{first}. {both.split('. ')[1]}", both
        assert second.endswith(both.split(". ")[1][1:]), folder
    plain_folder = t("companion.vaults.migrate_confirm_rights_generic_folder", locale="en")
    plain_both = t("companion.vaults.migrate_confirm_rights_generic_both", locale="en")
    assert plain_both.split(". ")[1].startswith("An assistant whose entry")
    assert plain_folder in out["plainFolder"], out["plainFolder"]
    assert plain_both in out["plainBoth"], out["plainBoth"]
    assert "In that folder" not in out["plainBoth"], out["plainBoth"]
    for lang in ("en", "fr"):
        folder = t("companion.vaults.migrate_confirm_rights_generic_folder_machine", locale=lang)
        both = t("companion.vaults.migrate_confirm_rights_generic_both_machine", locale=lang)
        assert folder.endswith(both[1:]), folder
    assert t(
        "companion.vaults.migrate_confirm_rights_generic_folder_machine", locale="en"
    ).startswith("In your vault folder, an assistant whose entry")
    assert t(
        "companion.vaults.migrate_confirm_rights_generic_folder_machine", locale="fr"
    ).startswith("Dans le dossier de votre vault, un assistant dont l'entrée")
    folder = t("companion.vaults.migrate_confirm_rights_generic_folder_machine", locale="en")
    both = t("companion.vaults.migrate_confirm_rights_generic_both_machine", locale="en")
    assert both.startswith("An assistant whose entry")
    assert folder in out["folder"], out["folder"]
    assert both in out["both"], out["both"]
    assert "In your vault folder" not in out["both"], out["both"]


@needs_node
def test_configure_announces_no_new_file_for_an_assistant_without_a_folder_setting(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + """
await show([row("windsurf", "Windsurf", true)]);
await askFor("windsurf", "project");
out.questions = window.asked.length;
out.bar = byId("status-error").textContent;
""",
    )

    # Nothing would be written, so no question is asked at all and the bar says why.
    assert out["questions"] == 0
    assert "no setting inside a single folder for Windsurf" in out["bar"]


@pytest.mark.parametrize("key", ["confirm_machine_keep_other", "confirm_machine_refuse_other"])
def test_after_a_removal_from_the_account_the_assistants_restart_too(key: str) -> None:
    english = t(f"companion.mcp.{key}", locale="en")
    french = t(f"companion.mcp.{key}", locale="fr")

    assert english.endswith(
        "If you have just removed it from your account, first restart this panel and your "
        "assistants: there may be nothing else to remove."
    )
    assert french.endswith(
        "Si vous venez de la supprimer de votre compte, redémarrez d'abord ce panneau et vos "
        "assistants : il n'y a peut-être rien d'autre à supprimer."
    )
    # An assistant already open still carries the removed variable: its server can still write.
    assert "your assistants" in english.rsplit(". ", 1)[-1]
    assert "vos assistants" in french.rsplit(". ", 1)[-1]


@needs_node
@pytest.mark.parametrize("second", ["false", "null"])
def test_the_sentence_about_the_folder_stands_without_a_hint_that_contradicts_it(
    tmp_path: Path, second: str
) -> None:
    out = _run_page(
        tmp_path,
        _ROWS_JS
        + _ASK_JS
        + f"""
const missing = (entry) => Object.assign(entry,
  {{ scope: "project", registration: "no_config_file", same_vault: false, write: null }});
await show([row("claude-code", "Claude Code", true),
  missing(row("claude-code", "Claude Code", true)), row("cursor", "Cursor", {second})]);
const choose = (client) => {{
  byId("sel-mcp-client").value = client;
  byId("sel-mcp-scope").value = "project";
  byId("sel-mcp-scope").listeners.change.forEach((fn) => fn());
  return byId("mcp-write-hint").textContent;
}};
out.all = choose("all");
out.one = choose("claude-code");
""",
    )

    reads = _folder_reads("Claude Code")
    # Alone, Claude Code shows a ticked box; beside a reader of the computer the box is empty.
    untick = t("companion.mcp.write_folder_reads_untick", locale="en")
    tick = t("companion.mcp.write_folder_reads_tick", locale="en")
    assert out["one"] == f"{reads} {untick}"
    assert out["all"] == f"{reads} {tick} {t('companion.mcp.write_folder_reads_all', locale='en')}"
