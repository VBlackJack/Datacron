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
"""Read-only mode and the system policy are visible before the click, not after a 403."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest

import datacron
from datacron.bootstrap import initialize_vault
from datacron.companion import api
from datacron.companion.api import _COMPANION_I18N_SECTIONS, companion_i18n_bundle
from datacron.companion.ui import render_companion_html
from datacron.core.config import reset_settings_cache
from datacron.core.policy import ENV_POLICY_FILE

_LOCALES_DIR: Final[Path] = Path(datacron.__file__).parent / "i18n" / "locales"
_FORBIDDEN_CODEPOINTS: Final[tuple[int, ...]] = (
    0x2013,
    0x2014,
    0x2018,
    0x2019,
    0x201C,
    0x201D,
    0x00AB,
    0x00BB,
    0x00A0,
    0x202F,
    0x2026,
)
_NEW_APP_KEYS: Final[tuple[str, ...]] = (
    "banner_read_only_settings",
    "banner_read_only_policy",
    "banner_policy_active",
    "disabled_read_only",
    "disabled_write_off",
    "locked_by_policy",
)
_LOCKED_IDS: Final[tuple[str, ...]] = (
    "btn-save-topology",
    "btn-save-vault-cfg",
    "chk-vault-cfg-reset",
    "btn-sync-inc",
    "btn-sync-rebuild",
    "home-cta-sync",
    "btn-migrate-dual",
    "btn-cleanup-only",
    "btn-compact-apply",
    "btn-backup-verify",
    "btn-inbox-review",
    "btn-inbox-review-all",
)
_STAYS_ENABLED_IDS: Final[tuple[str, ...]] = (
    "btn-mcp-configure",
    "btn-compact-preview",
    "btn-search-run",
    "btn-graph-analyze",
    "btn-history-reload",
    "btn-doctor-run",
    "btn-stats-reload",
    "btn-global-refresh",
)


@pytest.fixture(scope="module")
def html() -> str:
    return render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")


@pytest.fixture
def clean_settings() -> Iterator[None]:
    reset_settings_cache()
    yield
    reset_settings_cache()


def _state(profile_path: Path) -> dict[str, Any]:
    return asyncio.run(api.get_companion_state(profile_path))


def _vault_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(vault))
    monkeypatch.setenv("DATACRON_READ_PATHS", str(vault))
    return tmp_path / "companion.json"


def _policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text("policy_version: 1\n" + body, encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()


def test_state_without_policy_reports_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_settings: None
) -> None:
    monkeypatch.delenv("DATACRON_READ_ONLY", raising=False)
    monkeypatch.delenv(ENV_POLICY_FILE, raising=False)
    profile_path = _vault_profile(tmp_path, monkeypatch)
    reset_settings_cache()

    state = _state(profile_path)

    assert state["read_only"] is False
    assert state["read_only_source"] == "none"
    assert isinstance(state["profile_write_enabled"], bool)
    assert state["policy"] == {
        "active": False,
        "force_read_only": False,
        "require_strict_durability": False,
        "allowed_tool_profiles": [],
        "allowed_write_roots": [],
    }


def test_state_read_only_by_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_settings: None
) -> None:
    monkeypatch.delenv(ENV_POLICY_FILE, raising=False)
    profile_path = _vault_profile(tmp_path, monkeypatch)
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    state = _state(profile_path)

    assert state["read_only"] is True
    assert state["read_only_source"] == "settings"
    assert state["policy"]["active"] is False


def test_state_read_only_by_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_settings: None
) -> None:
    monkeypatch.delenv("DATACRON_READ_ONLY", raising=False)
    profile_path = _vault_profile(tmp_path, monkeypatch)
    _policy(tmp_path, monkeypatch, "force_read_only: true\n")

    state = _state(profile_path)

    assert state["read_only"] is True
    assert state["read_only_source"] == "policy"
    assert state["policy"]["active"] is True
    assert state["policy"]["force_read_only"] is True


def test_state_policy_ceilings_are_plain_strings_with_documented_keys_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_settings: None
) -> None:
    monkeypatch.delenv("DATACRON_READ_ONLY", raising=False)
    profile_path = _vault_profile(tmp_path, monkeypatch)
    root = tmp_path / "allowed"
    _policy(
        tmp_path,
        monkeypatch,
        "require_strict_durability: true\n"
        "allowed_tool_profiles: [essential]\n"
        f"allowed_write_roots: ['{root.as_posix()}']\n",
    )

    state = _state(profile_path)

    policy = state["policy"]
    assert set(policy) == {
        "active",
        "force_read_only",
        "require_strict_durability",
        "allowed_tool_profiles",
        "allowed_write_roots",
    }
    assert policy["active"] is True
    assert policy["require_strict_durability"] is True
    assert policy["allowed_tool_profiles"] == ["essential"]
    assert all(isinstance(item, str) for item in policy["allowed_write_roots"])
    assert len(policy["allowed_write_roots"]) == 1
    assert state["read_only"] is False


def test_new_keys_are_whitelisted_and_in_both_catalogues() -> None:
    sections = dict(_COMPANION_I18N_SECTIONS)
    for locale in ("en", "fr"):
        catalogue = json.loads((_LOCALES_DIR / f"{locale}.json").read_text("utf-8"))
        for key in _NEW_APP_KEYS:
            assert key in sections["app"]
            assert catalogue["companion"]["app"][key].strip()
        bundle = companion_i18n_bundle(locale)
        assert all(bundle["app"][key] for key in _NEW_APP_KEYS)
    assert "{label}" in companion_i18n_bundle("en")["app"]["locked_by_policy"]
    assert "{label}" in companion_i18n_bundle("fr")["app"]["locked_by_policy"]


def test_new_copy_has_ascii_punctuation_only() -> None:
    forbidden = re.compile("[" + "".join(chr(code) for code in _FORBIDDEN_CODEPOINTS) + "]")
    for locale in ("en", "fr"):
        bundle = companion_i18n_bundle(locale)["app"]
        for key in _NEW_APP_KEYS:
            assert not forbidden.search(bundle[key]), (locale, key)


def test_banner_is_static_hidden_and_not_live(html: str) -> None:
    match = re.search(r'<div id="policy-banner"[^>]*>', html)
    assert match is not None
    tag = match.group(0)
    assert " hidden" in tag
    assert "aria-live" not in tag
    assert 'role="alert"' not in tag
    for key in ("banner_read_only_settings", "banner_read_only_policy", "banner_policy_active"):
        assert f'data-i18n="app.{key}"' in html
    assert companion_i18n_bundle("en")["app"]["banner_read_only_policy"] in html


def test_gate_list_is_literal_and_controls_exist(html: str) -> None:
    block = re.search(r"const READ_ONLY_LOCKED_IDS = \[(.*?)\];", html, re.S)
    assert block is not None
    listed = tuple(re.findall(r'"([a-z-]+)"', block.group(1)))
    assert listed == _LOCKED_IDS
    for control_id in _LOCKED_IDS + _STAYS_ENABLED_IDS:
        assert f'id="{control_id}"' in html
    for control_id in _STAYS_ENABLED_IDS:
        assert control_id not in listed
    assert '"app.disabled_read_only"' in html
    assert '"app.disabled_write_off"' in html
    assert 'i18nText("app.locked_by_policy")' in html


def test_availability_is_reapplied_after_every_action_and_render(html: str) -> None:
    run_action = html[html.index("async function runAction") :]
    run_action = run_action[: run_action.index("\nfunction resolveI18n")]
    reenable = run_action.index("buttons.forEach((b) => { b.disabled = false; })")
    reapply = run_action.index("refreshActionAvailability();")
    assert reenable < reapply
    refresh = html[html.index("function refreshActionAvailability()") :]
    refresh = refresh[: refresh.index("\n}\n")]
    assert "applyServerGates();" in refresh
    render_state = html[html.index("function renderState(state)") :]
    render_state = render_state[: render_state.index("\nasync function refreshState")]
    reapply_in_render = render_state.index("refreshActionAvailability();")
    assert render_state.index("populateAllChoiceSelects(state, false);") < reapply_in_render
    assert render_state.index("renderWriteBox(state.mcp_targets);") < reapply_in_render


def test_banner_css_uses_theme_tokens_only(html: str) -> None:
    banner_css = html[html.index(".banner {") :]
    banner_css = banner_css[: banner_css.index("}")]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", banner_css)
    assert "var(--warning)" in banner_css


_NODE_HARNESS: Final[str] = r"""
const elements = {};
function make(id) {
  const el = {
    id, dataset: {}, disabled: false, hidden: false, title: "", checked: true,
    attrs: {}, options: [], selectedIndex: 0,
    setAttribute(k, v) { this.attrs[k] = v; },
    removeAttribute(k) { delete this.attrs[k]; if (k === "title") this.title = ""; }
  };
  elements[id] = el;
  return el;
}
JSON.parse(process.argv[2]).forEach(make);
const hints = () => ["compact-preview-required", "compact-write-off"]
  .filter((id) => !elements[id].hidden);
const sel = elements["sel-durability"];
sel.options = ["best-effort", "strict"].map((v) => ({ value: v, disabled: false, textContent: v }));
Object.defineProperty(sel, "value", {
  get() { return this.options[this.selectedIndex].value; },
  set(v) { this.selectedIndex = this.options.findIndex((o) => o.value === v); }
});
const document = {
  getElementById: (id) => elements[id] || null,
  querySelectorAll: () => Object.values(elements).filter((e) => e.isButton),
  body: { setAttribute() {}, removeAttribute() {} },
  activeElement: null
};
let PENDING_FOCUS = null;
const setStatus = () => {};
let BUSY = false;
let APP_STATE = null;
const TEXT = {
  "app.disabled_read_only": "RO", "app.disabled_write_off": "WOFF",
  "app.locked_by_policy": "{label} LOCKED"
};
const i18nText = (k) => TEXT[k] || "";
const translateChoice = (p, v) => "label-" + v;
const formatText = (tpl, params) => tpl.replace(/\{(\w+)\}/g, (w, n) => params[n]);
const updateVaultCfgSaveState = () => {
  const b = elements["btn-save-vault-cfg"];
  b.disabled = Boolean(b.dataset.locked);
};
"""

_NODE_SCENARIOS: Final[str] = r"""
const out = {};
const lockedIds = JSON.parse(process.argv[3]);
const free = JSON.parse(process.argv[4]);
function snapshot() {
  const r = {};
  lockedIds.concat(free).forEach((id) => { r[id] = elements[id].disabled; });
  return r;
}
APP_STATE = { read_only: true, read_only_source: "settings", profile_write_enabled: true,
  policy: { active: false } };
refreshActionAvailability();
out.readOnly = snapshot();
out.readOnlyTitle = elements["btn-sync-inc"].title;
out.readOnlyDescribed = elements["btn-sync-inc"].attrs["aria-describedby"];
out.checkbox = [elements["chk-mcp-write"].checked, elements["chk-mcp-write"].disabled];
out.bannerHidden = elements["policy-banner"].hidden;
out.settingsLine = elements["banner-read-only-settings"].hidden;
out.policyLine = elements["banner-read-only-policy"].hidden;
Object.values(elements).forEach((el) => { el.disabled = false; });
refreshActionAvailability();
out.afterAction = snapshot();
APP_STATE = { read_only: false, read_only_source: "none", profile_write_enabled: true,
  policy: { active: false } };
refreshActionAvailability();
out.writable = snapshot();
out.writableTitle = elements["btn-sync-inc"].title;
out.writableBannerHidden = elements["policy-banner"].hidden;
out.writableCheckboxDisabled = elements["chk-mcp-write"].disabled;
APP_STATE = { read_only: false, read_only_source: "none", profile_write_enabled: false,
  policy: { active: false } };
refreshActionAvailability();
out.writeOff = snapshot();
out.writeOffTitle = elements["btn-compact-apply"].title;
APP_STATE = { read_only: false, read_only_source: "none", profile_write_enabled: true,
  policy: { active: true, require_strict_durability: true } };
refreshActionAvailability();
out.durability = elements["sel-durability"].options.map(
  (o) => [o.value, o.disabled, o.textContent]
);
out.durabilityValue = elements["sel-durability"].value;
out.strictBannerHidden = elements["policy-banner"].hidden;
out.policyLineHidden = elements["banner-policy-active"].hidden;
(async () => {
  lockedIds.concat(free).forEach((id) => { elements[id].isButton = true; });
  APP_STATE = { read_only: true, read_only_source: "policy", profile_write_enabled: true,
    policy: { active: true } };
  refreshActionAvailability();
  await runAction(elements["btn-sync-inc"], async () => {});
  out.afterRunAction = snapshot();
  out.busyAfter = BUSY;
  APP_STATE = { read_only: true, read_only_source: "policy", profile_write_enabled: true,
    policy: { active: true } };
  elements["chk-mcp-write"].checked = true;
  refreshActionAvailability();
  out.roCheckbox = [elements["chk-mcp-write"].checked, elements["chk-mcp-write"].title,
    elements["chk-mcp-write"].attrs["aria-describedby"]];
  // renderState restores the stored profile value, then the gates run once read-only is lifted.
  APP_STATE = { read_only: false, read_only_source: "none", profile_write_enabled: true,
    policy: { active: false } };
  elements["chk-mcp-write"].checked = true;
  refreshActionAvailability();
  out.liftedCheckbox = [elements["chk-mcp-write"].checked, elements["chk-mcp-write"].disabled,
    elements["chk-mcp-write"].title, elements["chk-mcp-write"].attrs["aria-describedby"]];
  APP_STATE = { read_only: false, read_only_source: "none", profile_write_enabled: false,
    policy: { active: false } };
  refreshActionAvailability();
  out.writeOffDescribed = elements["btn-compact-apply"].attrs["aria-describedby"] || null;
  out.writeOffHints = hints();
  APP_STATE = { read_only: true, read_only_source: "settings", profile_write_enabled: false,
    policy: { active: false } };
  refreshActionAvailability();
  out.roDescribed = elements["btn-compact-apply"].attrs["aria-describedby"] || null;
  out.roHints = hints();
  APP_STATE = { read_only: false, read_only_source: "none", profile_write_enabled: false,
    policy: { active: false } };
  refreshActionAvailability();
  out.staleDescribed = elements["btn-compact-apply"].attrs["aria-describedby"] || null;
  out.staleHints = hints();
  console.log(JSON.stringify(out));
})();
"""


def _extract_gate_script(html: str) -> str:
    start = html.index("const READ_ONLY_LOCKED_IDS")
    end = html.index("\nfunction resolveI18n")
    return html[start:end]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_gates_survive_run_action_reenable(html: str, tmp_path: Path) -> None:
    script = tmp_path / "gates.js"
    script.write_text(_NODE_HARNESS + _extract_gate_script(html) + _NODE_SCENARIOS, "utf-8")
    ids = [
        *_LOCKED_IDS,
        *_STAYS_ENABLED_IDS,
        "chk-mcp-write",
        "sel-durability",
        "policy-banner",
        "banner-read-only-settings",
        "banner-read-only-policy",
        "banner-policy-active",
        "compact-preview-required",
        "compact-write-off",
    ]
    done = subprocess.run(
        [
            str(shutil.which("node")),
            str(script),
            json.dumps(ids),
            json.dumps(list(_LOCKED_IDS)),
            json.dumps(list(_STAYS_ENABLED_IDS)),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)

    locked_state = {**dict.fromkeys(_LOCKED_IDS, True), **dict.fromkeys(_STAYS_ENABLED_IDS, False)}
    assert out["readOnly"] == locked_state
    assert out["afterAction"] == locked_state
    assert out["readOnlyTitle"] == "RO"
    assert out["readOnlyDescribed"] == "policy-banner"
    assert out["checkbox"] == [False, True]
    assert out["bannerHidden"] is False
    assert out["settingsLine"] is False
    assert out["policyLine"] is True

    everything_free = dict.fromkeys([*_LOCKED_IDS, *_STAYS_ENABLED_IDS], False)
    assert out["writable"] == everything_free
    assert out["writableTitle"] == ""
    assert out["writableBannerHidden"] is True
    assert out["writableCheckboxDisabled"] is False

    assert out["writeOff"] == {**everything_free, "btn-compact-apply": True}
    assert out["writeOffTitle"] == "WOFF"

    assert out["durability"] == [
        ["best-effort", True, "label-best-effort LOCKED"],
        ["strict", False, "label-strict"],
    ]
    assert out["durabilityValue"] == "strict"
    assert out["strictBannerHidden"] is False
    assert out["policyLineHidden"] is False

    assert out["afterRunAction"] == locked_state
    assert out["busyAfter"] is False
    assert out["roCheckbox"] == [False, "RO", "policy-banner"]
    assert out["liftedCheckbox"] == [True, False, "", None]
    assert out["writeOffDescribed"] == "compact-write-off"
    # The named sentence is on screen, alone, and is the one of the reason.
    assert out["writeOffHints"] == ["compact-write-off"]
    assert out["roHints"] == []
    assert out["staleHints"] == ["compact-write-off"]
    assert 'id="compact-write-off" data-i18n="app.disabled_write_off"' in html
    assert out["roDescribed"] == "policy-banner"
    assert out["staleDescribed"] == "compact-write-off"


_NODE_SAVE_HARNESS: Final[str] = r"""
const elements = {};
["inp-extra-vaults", "inp-vault", "inp-mem-vault", "lang-select", "sel-timeout",
 "sel-durability", "chk-mcp-write"].forEach((id) => {
  elements[id] = { value: "", checked: true };
});
elements["inp-vault"].value = "/v";
elements["lang-select"].value = "en";
elements["sel-timeout"].value = "30";
const document = { getElementById: (id) => elements[id] || null };
const calls = [];
const statuses = [];
let APP_STATE = null;
let VAULT_CFG_BASE = { hash: "h", valid: true, values: { a: 1 } };
const TEXT = { "settings.nothing_to_save": "NOTHING" };
const i18nText = (k) => TEXT[k] || "";
const formatText = (tpl) => tpl;
const setStatus = (text) => { statuses.push(text); };
const vaultCfgFieldValues = () => ({ a: 1 });
const vaultCfgResetRequested = () => false;
const refreshState = async () => {};
const window = { confirm: () => true };
const SAVED_SCOPES = { settings: ["sel-durability"] };
const VAULT_CFG_FIELDS = [];
const fieldValue = (el) => String(el.value);
async function apiCall(path, method, body) {
  calls.push([path, body]);
  return { profile_snapshot: { content_hash: "n" } };
}
"""

_NODE_SAVE_SCENARIOS: Final[str] = r"""
const gates = {
  strictDurability: process.argv[3] === "strict"
};
const serverGates = () => gates;
function state(durability) {
  return { profile_snapshot: { content_hash: "c", profile: {
    durability, cli_timeout_seconds: 30, enable_write: true } } };
}
(async () => {
  const out = {};
  APP_STATE = state(process.argv[4] || "best-effort");
  elements["sel-durability"].value = gates.strictDurability ? "strict" : "best-effort";
  await saveVaultConfig();
  out.noEditCalls = calls.length;
  out.noEditStatus = statuses.slice();
  const draft = collectProfileDraft();
  out.draftHasDurability = Object.prototype.hasOwnProperty.call(draft, "durability");
  out.draftDurability = draft.durability;
  if (!gates.strictDurability) {
    elements["sel-durability"].value = "strict";
    await saveVaultConfig();
    out.chosenCalls = calls.map((c) => c[0]);
    out.chosenBody = calls[0][1].preferences;
  }
  console.log(JSON.stringify(out));
})();
"""


def _extract_function(html: str, signature: str) -> str:
    start = html.index(signature)
    end = html.index("\n}\n", start) + 3
    return html[start:end]


def _run_save_harness(
    html: str, tmp_path: Path, policy: str, stored: str = "best-effort"
) -> dict[str, Any]:
    script = tmp_path / f"save_{policy}_{stored}.js"
    body = (
        _NODE_SAVE_HARNESS
        + _extract_function(html, "function collectProfileDraft()")
        + _extract_function(html, "async function savePreferences(preferences)")
        + _extract_function(html, "async function saveVaultConfig()")
        + _NODE_SAVE_SCENARIOS
    )
    script.write_text(body, "utf-8")
    done = subprocess.run(
        [str(shutil.which("node")), str(script), "x", policy, stored],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_policy_forced_durability_is_not_saved_as_an_edit(html: str, tmp_path: Path) -> None:
    out = _run_save_harness(html, tmp_path, "strict")

    assert out["noEditCalls"] == 0
    assert out["noEditStatus"] == ["NOTHING"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_topology_draft_keeps_the_stored_mode_under_a_strict_policy(
    html: str, tmp_path: Path
) -> None:
    omitted = _run_save_harness(html, tmp_path, "strict", "best-effort")
    kept = _run_save_harness(html, tmp_path, "strict", "strict")
    free = _run_save_harness(html, tmp_path, "none", "best-effort")

    assert omitted["draftHasDurability"] is False
    assert kept["draftHasDurability"] is True
    assert kept["draftDurability"] == "strict"
    assert free["draftHasDurability"] is True
    assert free["draftDurability"] == "best-effort"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_chosen_durability_is_still_saved_without_policy(html: str, tmp_path: Path) -> None:
    out = _run_save_harness(html, tmp_path, "none")

    assert out["noEditCalls"] == 0
    assert out["draftDurability"] == "best-effort"
    assert out["chosenCalls"] == ["/api/preferences"]
    assert out["chosenBody"] == {"durability": "strict"}


def test_ctrl_s_on_vaults_tab_respects_the_disabled_save(html: str) -> None:
    assert 'activePage.id === "tab-vaults" && !saveTopoBtn.disabled' in html
