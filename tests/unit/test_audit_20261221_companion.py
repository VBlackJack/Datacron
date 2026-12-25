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
"""Regressions for the 2026-12-21 audit, Companion and Windows installer lot."""

from __future__ import annotations

import asyncio
import http.client
import json
import re
import shutil
import sqlite3
import subprocess
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlparse

import pytest
from typer.testing import CliRunner

from datacron import companion as companion_module
from datacron.cli import app
from datacron.companion import server as server_module
from datacron.companion.api import (
    _cap_search_payload,
    companion_i18n_bundle,
    companion_locale,
    get_companion_state,
    run_companion_compaction,
    run_companion_mcp_setup,
    run_companion_migration,
    run_companion_search,
    run_companion_sync,
    save_companion_topology,
    save_vault_config,
)
from datacron.companion.folders import CompanionRefusalError
from datacron.companion.inbox import revert_companion_inbox, review_companion_inbox
from datacron.companion.ui import render_companion_html
from datacron.config_contract import ConfigValidationError
from datacron.core.config import get_settings
from datacron.core.durability import VaultLockBusyError
from datacron.i18n import t
from datacron.indexing.rebuild import IndexRebuildError

_INSTALLER: Final[Path] = (
    Path(__file__).resolve().parents[2] / "packaging" / "windows" / "datacron-installer.iss"
)
_runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(tmp_path / "companion.json"))
    monkeypatch.chdir(home)


def _profile(tmp_path: Path, **values: Any) -> Path:
    path = tmp_path / "companion.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    return path


def _stored(tmp_path: Path) -> dict[str, Any]:
    result: dict[str, Any] = json.loads((tmp_path / "companion.json").read_text("utf-8"))
    return result


# --- the Start menu shortcut -------------------------------------------------------


class _IdleServer:
    def serve_forever(self) -> None:
        return None

    def server_close(self) -> None:
        return None


@pytest.fixture
def idle_server(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_create(*, port: int) -> tuple[_IdleServer, str, str]:
        return _IdleServer(), "http://127.0.0.1:0/", "token"

    monkeypatch.setattr(companion_module, "create_companion_server", fake_create)


def _launch(*args: str) -> Any:
    return _runner.invoke(app, ["companion", *args, "--no-browser"])


@pytest.mark.usefixtures("idle_server")
def test_preset_vault_fills_an_empty_profile_and_then_leaves_it_alone(tmp_path: Path) -> None:
    preset, preset_memory = tmp_path / "preset", tmp_path / "preset-memory"
    for folder in (preset, preset_memory):
        folder.mkdir()

    first = _launch("--preset-vault", str(preset), "--memory-vault", str(preset_memory))
    assert first.exit_code == 0, first.output
    assert _stored(tmp_path)["vault_path"] == str(preset.resolve())
    assert _stored(tmp_path)["memory_vault_path"] == str(preset_memory.resolve())

    _profile(tmp_path, vault_path=str(tmp_path / "mine"), memory_vault_path=str(tmp_path / "mem"))
    before = (tmp_path / "companion.json").read_bytes()
    again = _launch("--preset-vault", str(preset))
    assert again.exit_code == 0, again.output
    assert (tmp_path / "companion.json").read_bytes() == before


@pytest.mark.usefixtures("idle_server")
def test_preset_vault_leaves_a_damaged_profile_for_the_page(tmp_path: Path) -> None:
    (tmp_path / "companion.json").write_text("{damaged", encoding="utf-8")

    result = _launch("--preset-vault", str(tmp_path))

    assert result.exit_code == 0, result.output
    assert (tmp_path / "companion.json").read_text("utf-8") == "{damaged"


@pytest.mark.usefixtures("idle_server")
def test_preset_vault_cannot_be_combined_with_vault(tmp_path: Path) -> None:
    result = _launch("--vault", str(tmp_path), "--preset-vault", str(tmp_path))

    assert result.exit_code == 2
    assert "cannot be combined" in " ".join(result.output.split())
    assert not (tmp_path / "companion.json").exists()


@pytest.mark.usefixtures("idle_server")
def test_switch_to_preset_replaces_another_stored_vault(tmp_path: Path) -> None:
    chosen, chosen_memory = tmp_path / "chosen", tmp_path / "chosen-memory"
    for folder in (chosen, chosen_memory):
        folder.mkdir()
    old = {"vault_path": str(tmp_path / "old"), "memory_vault_path": str(tmp_path / "old-mem")}

    _profile(tmp_path, **old)
    result = _launch(
        "--preset-vault", str(chosen), "--memory-vault", str(chosen_memory), "--switch-to-preset"
    )
    assert result.exit_code == 0, result.output
    assert _stored(tmp_path)["vault_path"] == str(chosen.resolve())
    assert _stored(tmp_path)["memory_vault_path"] == str(chosen_memory.resolve())

    _profile(tmp_path, **old)
    assert _launch("--preset-vault", str(chosen), "--switch-to-preset").exit_code == 0
    assert _stored(tmp_path)["vault_path"] == str(chosen.resolve())
    assert _stored(tmp_path)["memory_vault_path"] == ""


@pytest.mark.usefixtures("idle_server")
def test_switch_to_preset_leaves_a_profile_already_on_that_vault(tmp_path: Path) -> None:
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    _profile(tmp_path, vault_path=f"{chosen}/", memory_vault_path=str(tmp_path / "mine"))
    before = (tmp_path / "companion.json").read_bytes()

    result = _launch("--preset-vault", str(chosen), "--switch-to-preset")

    assert result.exit_code == 0, result.output
    assert (tmp_path / "companion.json").read_bytes() == before

    (tmp_path / "companion.json").write_text("{damaged", encoding="utf-8")
    assert _launch("--preset-vault", str(chosen), "--switch-to-preset").exit_code == 0
    assert (tmp_path / "companion.json").read_text("utf-8") == "{damaged"


@pytest.mark.usefixtures("idle_server")
def test_switch_to_preset_needs_a_preset_vault(tmp_path: Path) -> None:
    result = _launch("--vault", str(tmp_path), "--switch-to-preset")

    assert result.exit_code == 2
    assert "needs --preset-vault" in " ".join(result.output.split())
    assert not (tmp_path / "companion.json").exists()


# --- the installer -----------------------------------------------------------------


def _iss() -> str:
    return _INSTALLER.read_text(encoding="utf-8")


def _routine(name: str) -> str:
    text = _iss()
    start = re.search(rf"^(function|procedure) {name}\b", text, re.MULTILINE)
    assert start is not None, name
    end = text.index("\nend;", start.start())
    return text[start.start() : end]


def test_installer_offers_the_companion_unchecked_after_a_successful_setup() -> None:
    text = _iss()
    entry = text[text.index("[Run]") : text.index("[Code]")]
    for flag in ("postinstall", "nowait", "skipifsilent", "unchecked"):
        assert flag in entry
    assert 'Parameters: "{code:CompanionShortcutParameters} --switch-to-preset"' in entry
    assert "Result := not SetupFailed;" in _routine("CompanionCanBeOpened")


def test_installer_shortcut_never_switches_a_stored_vault() -> None:
    assert "--switch-to-preset" not in _iss().split("[Code]")[1]
    assert "CompanionLastPageParameters" not in _iss()


def test_installer_caps_each_kept_output_line() -> None:
    assert "Copy(S, 1, SetupOutputLineChars)" in _routine("CaptureSetupLine")


def test_installer_shows_what_setup_reported() -> None:
    capture = _routine("RunDatacronCaptured")
    assert "ExecAndLogOutput(" in capture
    assert "Log('datacron: ' + S);" in _routine("CaptureSetupLine")
    setup = _routine("RunDatacronSetup")
    # One run of setup, through the helper that retries without the marker option,
    # and one of the protocol install.
    assert setup.count("RunSetupCommand(") == 1
    assert setup.count("RunDatacronCaptured(") == 1
    assert _routine("RunSetupCommand").count("RunDatacronCaptured(") == 2
    assert setup.count("WithOutputTail(") == 3


def test_installer_refusal_does_not_claim_an_installation() -> None:
    prepare = _routine("PrepareToInstall")
    assert "MarkSetupFailure(" not in prepare
    assert prepare.count("MarkSetupRefusal(") == 7
    assert "CustomMessage('SetupRefused')" in _routine("MarkSetupRefusal")
    assert "english.SetupRefused=" in _iss()
    french = _INSTALLER.with_name("datacron-french.isl").read_text(encoding="utf-8")
    assert "\nSetupRefused=Rien n'a été installé." in french


# --- refused or locked index -------------------------------------------------------


@contextmanager
def _serve(profile: Path) -> Iterator[tuple[str, str]]:
    server, url, token = server_module.create_companion_server(profile_path=profile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield url, token
    finally:
        server.shutdown()
        server.server_close()


def _post(url: str, token: str) -> tuple[int, dict[str, Any]]:
    connection = http.client.HTTPConnection(urlparse(url).netloc, timeout=30)
    try:
        headers = {server_module.TOKEN_HEADER_NAME: token, "Content-Type": "application/json"}
        connection.request("POST", "/api/sync", body=b"{}", headers=headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("raised", "status", "key"),
    [
        (IndexRebuildError("held"), 409, "index_rebuild_refused"),
        (VaultLockBusyError("busy"), 503, "vault_busy"),
        (sqlite3.OperationalError("database is locked"), 503, "vault_busy"),
        (sqlite3.OperationalError("no such table: notes"), 500, "internal"),
    ],
)
def test_a_refused_or_locked_index_says_what_to_do(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raised: Exception,
    status: int,
    key: str,
) -> None:
    async def handler(_payload: Mapping[str, Any], *, profile_path: Path | None) -> dict[str, Any]:
        raise raised

    monkeypatch.setitem(server_module._POST_ROUTES, "/api/sync", handler)
    profile = _profile(tmp_path, ui_language="en")

    with _serve(profile) as (url, token):
        answered, body = _post(url, token)

    assert answered == status
    bundle = json.loads(
        (Path(server_module.__file__).parents[1] / "i18n" / "locales" / "en.json").read_text(
            "utf-8"
        )
    )
    # The unexpected failure names the folder of the log; the other refusals take no value.
    expected = bundle["companion"]["errors"][key].replace("{folder}", str(get_settings().log_dir))
    assert body == {"error": expected}
    assert "{" not in body["error"]


# --- search counts -----------------------------------------------------------------


def _search_vault(tmp_path: Path, notes: int) -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    vault.mkdir()
    for index in range(notes):
        (vault / f"note{index:02}.md").write_text(
            f"# Note {index}\n\nzebrafish sighting {index}\n", encoding="utf-8"
        )
    profile = _profile(tmp_path, vault_path=str(vault))
    asyncio.run(run_companion_sync({}, profile_path=profile))
    return vault, profile


@pytest.mark.parametrize(("notes", "reached"), [(15, False), (16, True)])
def test_search_says_when_the_list_is_cut(tmp_path: Path, notes: int, reached: bool) -> None:
    _vault, profile = _search_vault(tmp_path, notes)

    found = asyncio.run(run_companion_search({"query": "zebrafish"}, profile_path=profile))

    assert found["returned"] == 15
    assert len(found["results"]) == 15
    assert found["limit_applied"] == 15
    assert found["limit_reached"] is reached
    assert found["dropped_notes"] == 0


def test_search_counts_the_notes_edited_since_indexing(tmp_path: Path) -> None:
    vault, profile = _search_vault(tmp_path, 3)
    (vault / "note01.md").write_text("# Note 1\n\nrewritten\n", encoding="utf-8")

    found = asyncio.run(run_companion_search({"query": "zebrafish"}, profile_path=profile))

    assert found["returned"] == 2
    assert found["dropped_notes"] == 1
    assert found["limit_reached"] is False


@pytest.mark.usefixtures("idle_server")
def test_an_unwritable_profile_without_a_vault_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("locked-profile")

    monkeypatch.setattr("datacron.config_contract.write_companion_profile_cas", refuse)

    result = _launch("--memory-vault", str(tmp_path))

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "locked-profile" in result.output


# --- topology refusals and the damaged profile -------------------------------------


def _save(profile: Path, expected: str, **values: Any) -> dict[str, Any]:
    reset = values.pop("reset", False)
    payload = {"expected_hash": expected, "profile": values, "reset_profile": reset}
    return asyncio.run(save_companion_topology(payload, profile_path=profile))


def test_topology_refusals_are_localized(tmp_path: Path) -> None:
    profile = _profile(tmp_path, ui_language="fr")
    vault = tmp_path / "vault"
    current = asyncio.run(get_companion_state(profile))["profile_snapshot"]["content_hash"]

    with pytest.raises(ConfigValidationError, match="dossiers distincts"):
        _save(profile, current, vault_path=str(vault), memory_vault_path=str(vault / "memory"))
    with pytest.raises(ConfigValidationError, match="chevauche"):
        _save(
            profile,
            current,
            vault_path=str(vault),
            extra_read_vaults={"ref": str(vault / "ref")},
        )
    with pytest.raises(ConfigValidationError, match="nom valide"):
        _save(profile, current, vault_path=str(vault), extra_read_vaults={"a b": str(tmp_path)})


def test_a_damaged_profile_is_reported_and_replaced_only_on_request(tmp_path: Path) -> None:
    profile = tmp_path / "companion.json"
    profile.write_text("{damaged", encoding="utf-8")
    snapshot = asyncio.run(get_companion_state(profile))["profile_snapshot"]
    assert snapshot["valid"] is False
    vault = tmp_path / "vault"

    with pytest.raises(ConfigValidationError, match=r"companion|Companion"):
        _save(profile, snapshot["content_hash"], vault_path=str(vault))
    assert profile.read_text("utf-8") == "{damaged"

    with pytest.raises(CompanionRefusalError) as question:
        _save(profile, snapshot["content_hash"], vault_path=str(vault), reset=True)
    assert (question.value.code, question.value.http_status) == ("folder_missing", 409)
    assert profile.read_bytes() == b"{damaged"
    assert not vault.exists()

    payload = {
        "expected_hash": snapshot["content_hash"],
        "profile": {"vault_path": str(vault)},
        "reset_profile": True,
        "create_missing": [question.value.path],
    }
    asyncio.run(save_companion_topology(payload, profile_path=profile))
    assert _stored(tmp_path)["vault_path"] == str(vault)
    assert vault.is_dir()


def test_a_damaged_profile_blocks_every_action_that_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "environment-vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Note\n", encoding="utf-8")
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(vault))
    launched: list[object] = []

    async def no_setup(plan: object, **_kwargs: object) -> object:
        launched.append(plan)
        raise AssertionError("setup must not run")

    monkeypatch.setattr("datacron.companion.api.run_setup", no_setup)
    profile = tmp_path / "companion.json"
    profile.write_text("{damaged", encoding="utf-8")
    note_hash = "0" * 64
    actions: list[tuple[Any, dict[str, Any]]] = [
        (run_companion_mcp_setup, {"client": "all"}),
        (run_companion_sync, {}),
        (save_vault_config, {}),
        (run_companion_migration, {}),
        (run_companion_compaction, {"dry_run": False}),
        (review_companion_inbox, {"operation_id": "op", "reviewed": True}),
        (revert_companion_inbox, {"operation_id": "op", "expected_hash": note_hash}),
    ]

    locale = companion_locale(profile)
    message = t("companion.errors.profile_damaged_action", locale=locale, path="@", errors="@")
    for action, payload in actions:
        with pytest.raises(ConfigValidationError, match=re.escape(message.split("@")[1])):
            asyncio.run(action(payload, profile_path=profile))

    assert launched == []
    assert sorted(path.name for path in vault.iterdir()) == ["note.md"]


@pytest.mark.parametrize(
    ("returned", "dropped", "truncated", "reached"),
    [(3, 0, True, True), (10, 6, False, True), (10, 5, False, False), (10, 0, False, False)],
)
def test_search_count_is_partial_after_a_budget_cut_or_left_out_notes(
    returned: int, dropped: int, truncated: bool, reached: bool
) -> None:
    payload = {
        "results": [{}] * returned,
        "limit_applied": 16,
        "truncated_for_tokens": truncated,
    }

    capped = _cap_search_payload(payload, limit=15, dropped_notes=dropped)

    assert capped["limit_reached"] is reached


# --- the page ----------------------------------------------------------------------

# Only ends a process that hangs: the slowest scenario takes about 15 s, and several times
# that on a busy computer.
_PAGE_TIMEOUT_SECONDS: Final[int] = 300

_NODE_PAGE: Final[str] = r"""
const elements = {};
function element(id) {
  const el = {
    id: id || "", dataset: {}, children: [], attrs: {}, listeners: {}, style: {},
    className: "", hidden: false, disabled: false, own: "", isConnected: true,
    type: /^chk-/.test(id || "") ? "checkbox" : "", checked: false,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); },
    appendChild(c) { this.children.push(c); return c; },
    replaceChildren(...c) { this.own = ""; this.children = c; forget(); },
    contains() { return false; }, focus() {}, querySelector() { return null; },
    querySelectorAll() { return []; },
    classList: { add() {}, remove() {}, toggle() {} },
    get textContent() { return this.own + this.children.map((c) => c.textContent).join("\n"); },
    set textContent(v) { this.own = String(v); this.children = []; },
    set innerHTML(v) { this.own = ""; this.children = []; forget(); },
    get options() { return this.children; },
  };
  let value = "";
  // As a real select does when its options are replaced.
  function forget() { if (/^sel-/.test(el.id)) value = ""; }
  Object.defineProperty(el, "value", {
    get() {
      if (!/^sel-/.test(el.id) || !el.children.length) return value;
      const found = el.children.find((o) => o.value === value) ||
        el.children.find((o) => o.selected) || el.children[0];
      return found.value;
    },
    set(v) { value = String(v); }
  });
  Object.defineProperty(el, "selectedIndex", {
    get() { return el.children.findIndex((o) => o.value === el.value); },
    set(i) { value = el.children[i] ? el.children[i].value : ""; }
  });
  return el;
}
const byId = (id) => elements[id] || (elements[id] = element(id));
let activePage = null;
const windowListeners = {};
const document = {
  getElementById: byId,
  createElement: () => element(""),
  querySelector: (s) => (s === ".page.active" ? activePage : null),
  querySelectorAll: () => [],
  documentElement: {}, body: element("body"), activeElement: null
};
const window = {
  answer: true, asked: [],
  confirm(text) { this.asked.push(text); return this.answer; },
  addEventListener(t, fn) { windowListeners[t] = fn; }
};
const calls = [];
const routes = {};
const fetch = async (path, init) => {
  const name = path.split("?")[0];
  calls.push([name, init.body ? JSON.parse(init.body) : null]);
  const [status, payload] = routes[name](init.body ? JSON.parse(init.body) : null);
  return { ok: status < 400, status, text: async () => JSON.stringify(payload) };
};
// The time of the page is simulated: once nothing is left to run, it goes straight to the
// next timer. The order of the timers is the one of their delays, however busy the computer
// is. Only promises may be waited for besides: a real file or network answer would come late.
// A scenario fires fewer than 100 timers: a page that polls for ever fails at once.
const MOST_TIMERS = 10000;
const clock = { now: 0, made: 0, fired: 0, timers: new Map(), turning: false };
function turn() {
  if (clock.turning || !clock.timers.size) return;
  clock.turning = true;
  // Runs once every promise already kept has been followed.
  setImmediate(() => {
    clock.turning = false;
    let next = null;
    clock.timers.forEach((timer, id) => {
      if (!next || timer.at < next.at) next = { id: id, at: timer.at, act: timer.act };
    });
    if (!next) return;
    clock.fired += 1;
    if (clock.fired > MOST_TIMERS) throw new Error("the page never stops waiting");
    clock.timers.delete(next.id);
    clock.now = next.at;
    turn();
    next.act();
  });
}
const setTimeout = (act, delay) => {
  clock.made += 1;
  // As in node, a timer waits at least 1 ms.
  clock.timers.set(clock.made, { at: clock.now + Math.max(1, delay || 0), act: act });
  turn();
  return clock.made;
};
const clearTimeout = (id) => { clock.timers.delete(id); };
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const click = async (id) => { byId(id).listeners.click.forEach((fn) => fn()); await settle(); };
const copy = (v) => JSON.parse(JSON.stringify(v));
"""


def _run_page(tmp_path: Path, scenario: str) -> dict[str, Any]:
    """Run the real page script on a minimal DOM, from the state of a real vault."""
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    profile = _profile(tmp_path, vault_path=str(vault), ui_language="en")
    state = asyncio.run(get_companion_state(profile))
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")
    source = html[html.index('<script nonce="n">') + len('<script nonce="n">') :]
    source = source[: source.index("</script>")]
    script = tmp_path / "page.js"
    script.write_text(
        _NODE_PAGE
        + source
        + f"\nconst STATE = {json.dumps(state)};\n"
        + 'routes["/api/state"] = () => [200, copy(STATE)];\n'
        # A panel that answers but has no inbox: no answer at all would read as stopped.
        + 'routes["/api/inbox"] = () => [503, { error: "no inbox" }];\n'
        + "(async () => {\nconst out = {};\n"
        + 'windowListeners["DOMContentLoaded"]();\nawait settle();\n'
        + scenario
        + "\nconsole.log(JSON.stringify(out));\n})();\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        [str(shutil.which("node")), str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_PAGE_TIMEOUT_SECONDS,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


@needs_node
def test_a_late_process_never_changes_the_order_of_the_timers(tmp_path: Path) -> None:
    # The process is late on purpose: 30 ms of work where 5 ms were asked.
    out = _run_page(
        tmp_path,
        """
const seen = [];
const late = () => { const end = performance.now() + 30; while (performance.now() < end); };
const answer = async () => "poll";
const poll = async () => {
  late();
  seen.push(await answer());
  if (seen.length < 4) setTimeout(poll, 5);
};
setTimeout(poll, 5);
setTimeout(() => seen.push("click"), 12);
const dropped = setTimeout(() => seen.push("dropped"), 18);
setTimeout(() => clearTimeout(dropped), 17);
setTimeout(() => seen.push("first"), 19);
setTimeout(() => seen.push("second"), 19);
await settle();
out.seen = seen;
""",
    )

    assert out["seen"] == ["poll", "poll", "click", "poll", "first", "second"]


@needs_node
def test_a_page_that_never_stops_waiting_fails_with_a_reason(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="never stops waiting"):
        _run_page(
            tmp_path,
            """
const again = () => setTimeout(again, 1);
again();
""",
        )


@needs_node
def test_configuring_a_client_reloads_the_profile_hash_and_keeps_the_result(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/mcp-setup"] = () => {
  STATE.profile_snapshot.content_hash = "sha256:after";
  return [200, { installed: [{ display_name: "Client X", scope: "user", installed: true }] }];
};
routes["/api/topology"] = () => [200, copy(STATE)];
await click("btn-mcp-configure");
out.shown = byId("mcp-targets-box").textContent;
byId("lang-select").value = "en";
routes["/api/preferences"] = () => [200, {
  i18n: STATE.i18n, profile_snapshot: STATE.profile_snapshot }];
byId("lang-select").listeners.change.forEach((fn) => fn());
await settle();
out.afterLanguage = byId("mcp-targets-box").textContent;
await click("btn-save-topology");
out.hash = calls.filter((c) => c[0] === "/api/topology")[0][1].expected_hash;
""",
    )

    assert out["hash"] == "sha256:after"
    assert "Client X" in out["shown"]
    assert "Client X" in out["afterLanguage"]


@needs_node
def test_a_failed_configuration_keeps_write_access_unticked(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.profile_snapshot.profile.enable_write = true;
await click("btn-global-refresh");
byId("chk-mcp-write").checked = false;
byId("chk-mcp-write").listeners.change.forEach((fn) => fn());
routes["/api/mcp-setup"] = () => [200, {
  installed: [{ display_name: "Client X", scope: "user", installed: false }] }];
await click("btn-mcp-configure");
out.box = byId("chk-mcp-write").checked;
await click("btn-mcp-configure");
out.sent = calls.filter((c) => c[0] === "/api/mcp-setup").map((c) => c[1].enable_write);
out.confirm = window.asked[window.asked.length - 1];
byId("chk-mcp-write").checked = true;
byId("chk-mcp-write").listeners.change.forEach((fn) => fn());
await click("btn-mcp-configure");
out.confirmWrite = window.asked[window.asked.length - 1];
""",
    )

    assert out["box"] is False
    assert out["sent"] == [False, False]
    assert "gives NO write access" in out["confirm"]
    assert "Write access WILL be given" in out["confirmWrite"]


@needs_node
def test_a_migration_keeps_the_unsaved_extra_vaults(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
byId("inp-extra-vaults").value = "ref=R";
routes["/api/migrate"] = () => [200, { status: "success", source_removed: false }];
byId("inp-vault").value = "typed-docs";
byId("inp-mem-vault").value = "typed-memory";
await click("btn-cleanup-only");
out.cleanup = byId("inp-extra-vaults").value;
byId("inp-mem-vault").value = "typed-memory";
await click("btn-migrate-dual");
out.migrate = byId("inp-extra-vaults").value;
out.calls = calls.filter((c) => c[0] === "/api/migrate" && !c[1].preview).length;
out.previews = calls.filter((c) => c[0] === "/api/migrate" && c[1].preview).length;
""",
    )

    assert out == {"cleanup": "ref=R", "migrate": "ref=R", "calls": 2, "previews": 1}


@needs_node
def test_saving_another_vault_asks_before_dropping_settings_edits(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
byId("txt-excluded").value = "typed/**";
byId("inp-vault").value = "C:/elsewhere";
window.answer = false;
await click("btn-save-topology");
out.saved = calls.filter((c) => c[0] === "/api/topology").length;
out.kept = byId("txt-excluded").value;
out.asked = window.asked.length;
""",
    )

    assert out == {"saved": 0, "kept": "typed/**", "asked": 1}


@needs_node
def test_only_the_unchanged_profile_banner_stays_silent(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const watch = (id) => {
  const seen = { writes: 0 };
  let text = "";
  Object.defineProperty(byId(id), "textContent", {
    get() { return text; }, set(v) { seen.writes += 1; text = v; } });
  return seen;
};
const banner = watch("profile-banner");
const alert = watch("status-error");
STATE.profile_snapshot.valid = false;
STATE.profile_snapshot.errors = ["bad json"];
await click("btn-global-refresh");
await click("btn-global-refresh");
out.banner = banner.writes;
alert.writes = 0;
setStatus("boom", true);
setStatus("boom", true);
out.alert = alert.writes;
""",
    )

    assert out == {"banner": 1, "alert": 2}


@needs_node
def test_another_spelling_of_the_same_vault_asks_nothing(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
STATE.profile_snapshot.profile.vault_path = "C:\\Notes\\Vault";
await click("btn-global-refresh");
byId("txt-excluded").value = "typed/**";
byId("inp-vault").value = "c:/notes/vault/";
routes["/api/topology"] = (body) => {
  STATE.profile_snapshot.profile.vault_path = body.profile.vault_path;
  return [200, copy(STATE)];
};
window.asked.length = 0;
await click("btn-save-topology");
out.asked = window.asked.length;
out.kept = byId("txt-excluded").value;
""",
    )

    assert out == {"asked": 0, "kept": "typed/**"}


@needs_node
def test_a_cleanup_only_run_keeps_the_typed_vault_paths(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
byId("inp-vault").value = "typed-vault";
byId("inp-mem-vault").value = "typed-memory";
routes["/api/migrate"] = () => [200, { status: "success", source_removed: false }];
await click("btn-cleanup-only");
out.vault = byId("inp-vault").value;
out.memory = byId("inp-mem-vault").value;
""",
    )

    assert out == {"vault": "typed-vault", "memory": "typed-memory"}


@needs_node
def test_refresh_keeps_typed_fields_unless_discarded(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
byId("inp-mem-vault").value = "typed by hand";
STATE.profile_snapshot.profile.extra_read_vaults = { ref: "R" };
window.answer = false;
await click("btn-global-refresh");
out.kept = byId("inp-mem-vault").value;
out.untouched = byId("inp-extra-vaults").value;
out.asked = window.asked.length;
window.answer = true;
await click("btn-global-refresh");
out.discarded = byId("inp-mem-vault").value;
""",
    )

    assert out == {"kept": "typed by hand", "untouched": "ref=R", "asked": 1, "discarded": ""}


@needs_node
def test_an_extra_vault_line_without_equals_is_refused_as_an_error(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
byId("inp-extra-vaults").value = "ref=R\\nC:/notes";
await click("btn-save-topology");
out.saved = calls.filter((c) => c[0] === "/api/topology").length;
out.error = byId("status-error").textContent;
out.info = byId("status-message").textContent;
""",
    )

    assert out["saved"] == 0
    assert out["error"].startswith("Error: ")
    assert "line 2" in out["error"]
    assert "C:/notes" in out["error"]
    assert out["info"] == ""


@needs_node
def test_search_announces_a_cut_list_and_left_out_notes(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const item = { note_rel_path: "a.md", section_title: "s", source_vault: "docs" };
routes["/api/search"] = () => [200, {
  results: Array(15).fill(item), limit_reached: true, dropped_notes: 2 }];
byId("inp-search-query").value = "q";
await click("btn-search-run");
out.status = byId("status-message").textContent;
out.list = byId("search-results-list").textContent;
""",
    )

    assert "first 15 notes" in out["status"]
    assert "15 notes found" not in out["status"]
    assert "2 notes changed" in out["status"]
    assert "2 notes changed" in out["list"]


@needs_node
def test_a_failed_diff_leaves_no_change_under_the_buttons(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
INBOX.loaded = true;
INBOX.rows = [{ operation_id: "a", reviewed: false, can_revert: true, rel_path: "a.md" },
  { operation_id: "b", reviewed: false, can_revert: true, rel_path: "b.md" }];
routes["/api/inbox/diff"] = () => [200, { status: "too_large" }];
await openInboxRow("a");
routes["/api/inbox/diff"] = () => [500, { error: "boom" }];
await openInboxRow("b").catch(() => {});
out.selected = INBOX.selected;
out.hidden = [byId("btn-inbox-review").hidden, byId("btn-inbox-revert").hidden];
""",
    )

    assert out == {"selected": None, "hidden": [True, True]}


@needs_node
def test_a_damaged_profile_is_shown_and_asked_about(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.profile_snapshot.valid = false;
STATE.profile_snapshot.errors = ["bad json"];
await click("btn-global-refresh");
out.banner = byId("profile-banner").textContent;
out.badge = byId("home-status-badge").textContent;
window.answer = false;
await click("btn-save-topology");
out.refused = calls.filter((c) => c[0] === "/api/topology").length;
window.answer = true;
routes["/api/topology"] = () => [200, copy(STATE)];
await click("btn-save-topology");
out.reset = calls.filter((c) => c[0] === "/api/topology")[0][1].reset_profile;
""",
    )

    assert "bad json" in out["banner"]
    assert out["badge"] == "Damaged Profile"
    assert out["refused"] == 0
    assert out["reset"] is True


def test_the_status_bar_stays_in_view_and_errors_are_alerts() -> None:
    html = render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")
    bar = html[html.index(".status-bar {") :]
    assert "position: sticky;" in bar[: bar.index("}")]
    assert re.search(r'id="status-error"[^>]*role="alert"', html)


def test_the_doctor_row_for_client_configurations_has_a_label() -> None:
    for locale in ("en", "fr"):
        assert companion_i18n_bundle(locale)["doctor"]["check_client_configs"]
