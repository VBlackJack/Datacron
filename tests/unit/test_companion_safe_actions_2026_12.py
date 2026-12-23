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
"""Dangerous actions are confirmed once, styled as dangerous and previewed before they apply."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Final

import pytest

import datacron
from datacron.companion.api import _COMPANION_I18N_SECTIONS, companion_i18n_bundle
from datacron.companion.theme import (
    DARK_THEME_COLORS,
    WCAG_AA_TEXT_RATIO,
    verify_theme_wcag_aa,
)
from datacron.companion.ui import render_companion_html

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
_VAULTS_KEYS: Final[tuple[str, ...]] = (
    "migrate_confirm_keep",
    "migrate_confirm_remove",
    "migrate_confirm_clients_named",
    "migrate_confirm_clients_generic",
    "migrate_confirm_stop_clients",
)
_DANGER_IDS: Final[tuple[str, ...]] = ("btn-cleanup-only", "btn-compact-apply")
_LOCKED_IDS: Final[tuple[str, ...]] = (
    "btn-save-topology",
    "btn-save-vault-cfg",
    "btn-sync-inc",
    "btn-sync-rebuild",
    "home-cta-sync",
    "btn-migrate-dual",
    "btn-cleanup-only",
    "btn-compact-apply",
    "btn-inbox-review",
)


@pytest.fixture(scope="module")
def html() -> str:
    return render_companion_html("t", i18n=companion_i18n_bundle("en"), nonce="n")


def _button_tag(html: str, control_id: str) -> str:
    match = re.search(rf'<button[^>]*id="{control_id}"[^>]*>', html)
    assert match is not None, control_id
    return match.group(0)


def test_new_keys_are_whitelisted_and_in_both_catalogues() -> None:
    sections = dict(_COMPANION_I18N_SECTIONS)
    assert "disabled_preview_required" in sections["app"]
    for key in _VAULTS_KEYS:
        assert key in sections["vaults"]
    for locale in ("en", "fr"):
        catalogue = json.loads((_LOCALES_DIR / f"{locale}.json").read_text("utf-8"))["companion"]
        bundle = companion_i18n_bundle(locale)
        assert catalogue["app"]["disabled_preview_required"].strip()
        assert bundle["app"]["disabled_preview_required"]
        for key in _VAULTS_KEYS:
            assert catalogue["vaults"][key].strip()
            assert bundle["vaults"][key]
        assert "{clients}" in bundle["vaults"]["migrate_confirm_clients_named"]


def test_new_copy_has_ascii_punctuation_only() -> None:
    forbidden = re.compile("[" + "".join(chr(code) for code in _FORBIDDEN_CODEPOINTS) + "]")
    for locale in ("en", "fr"):
        bundle = companion_i18n_bundle(locale)
        texts = [bundle["app"]["disabled_preview_required"]]
        texts += [bundle["vaults"][key] for key in _VAULTS_KEYS]
        for text in texts:
            assert not forbidden.search(text), (locale, text)


def test_french_copy_addresses_the_user_with_vous_and_says_vault() -> None:
    bundle = companion_i18n_bundle("fr")
    assert "coffre" not in bundle["vaults"]["migrate_confirm_keep"].lower()
    assert "Arrêtez" in bundle["vaults"]["migrate_confirm_stop_clients"]
    assert "lancez" in bundle["app"]["disabled_preview_required"]


def test_danger_tokens_exist_and_text_on_them_meets_the_text_ratio() -> None:
    for token in ("danger", "danger_hover", "danger_pressed"):
        assert re.fullmatch(r"#[0-9A-F]{6}", DARK_THEME_COLORS[token])
    ratios = verify_theme_wcag_aa()
    for name in (
        "btn_danger_text_on_danger",
        "btn_danger_text_on_danger_hover",
        "btn_danger_text_on_danger_pressed",
    ):
        assert ratios[name] >= WCAG_AA_TEXT_RATIO, name


def test_danger_style_uses_css_variables_only(html: str) -> None:
    for token in ("danger", "danger-hover", "danger-pressed"):
        assert re.search(rf"--{token}: #[0-9A-F]{{6}};", html)
    rules = re.findall(r"\.btn-danger[^{]*\{[^}]*\}", html)
    assert len(rules) == 3
    joined = "\n".join(rules)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", joined)
    for state in (":hover", ":active"):
        assert f".btn-danger{state}" in joined
    assert "var(--danger-hover)" in joined
    assert "var(--danger-pressed)" in joined


def test_danger_style_is_on_the_two_destructive_buttons_only(html: str) -> None:
    carriers = re.findall(r'<button[^>]*class="[^"]*btn-danger[^"]*"[^>]*id="([^"]+)"', html)
    assert tuple(sorted(carriers)) == _DANGER_IDS
    for control_id in _DANGER_IDS:
        assert "btn-primary" not in _button_tag(html, control_id)


def test_revert_and_rebuild_are_secondary_and_preview_is_primary(html: str) -> None:
    for control_id in ("btn-inbox-revert", "btn-sync-rebuild"):
        assert 'class="btn"' in _button_tag(html, control_id)
    assert 'class="btn btn-primary"' in _button_tag(html, "btn-compact-preview")


def test_migration_confirm_is_one_localized_confirm_in_every_case(html: str) -> None:
    start = html.index("async function runMigration()")
    body = html[start : html.index("\n}\n", start)]
    assert body.count("window.confirm(") == 1
    assert "keepSource &&" not in body
    assert 'i18nText("vaults.migrate_cleanup_confirm")' not in body
    assert "migrationConfirmText(keepSource, reconfigure)" in body
    cleanup = html[html.index("async function runCleanupOnly()") :]
    cleanup = cleanup[: cleanup.index("\n}\n")]
    assert 'window.confirm(i18nText("vaults.cleanup_only_confirm"))' in cleanup
    assert "cleanup_only: true" in cleanup


def test_compaction_days_default_is_read_from_the_field(html: str) -> None:
    assert 'inp-compact-days").value || "30"' not in html
    assert "older_than_days: compactionDays()" in html
    assert "input.defaultValue" in html


def test_preview_lock_is_a_central_gate_without_describedby(html: str) -> None:
    assert '"btn-compact-apply" && gates.previewMissing) return PREVIEW_REQUIRED_REASON_KEY' in html
    assert 'const PREVIEW_REQUIRED_REASON_KEY = "app.disabled_preview_required";' in html
    block = html[html.index("function setLockExplanation") :]
    block = block[: block.index("\n}\n")]
    assert "reasonKey === READ_ONLY_REASON_KEY" in block


_NODE_HARNESS: Final[str] = r"""
const elements = {};
function make(id) {
  const el = {
    id, dataset: {}, disabled: false, hidden: false, title: "", checked: true, value: "",
    defaultValue: "", attrs: {}, options: [], selectedIndex: 0,
    setAttribute(k, v) { this.attrs[k] = v; },
    removeAttribute(k) { delete this.attrs[k]; if (k === "title") this.title = ""; },
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    dispatch(type) { (this.listeners[type] || []).forEach((fn) => fn()); }
  };
  elements[id] = el;
  return el;
}
JSON.parse(process.argv[2]).forEach(make);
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
  documentElement: { lang: "en" },
  activeElement: null
};
let PENDING_FOCUS = null;
const setStatus = () => {};
let BUSY = false;
let APP_STATE = null;
const TEXT = {
  "app.disabled_read_only": "RO", "app.disabled_write_off": "WOFF",
  "app.disabled_preview_required": "PREVIEW", "app.locked_by_policy": "{label} LOCKED",
  "vaults.migrate_confirm_keep": "KEEP", "vaults.migrate_confirm_remove": "REMOVE",
  "vaults.migrate_confirm_clients_named": "NAMED {clients}",
  "vaults.migrate_confirm_clients_generic": "GENERIC",
  "vaults.migrate_confirm_stop_clients": "STOP"
};
const i18nText = (k) => TEXT[k] || "";
const translateChoice = (p, v) => "label-" + v;
const formatText = (tpl, params) => tpl.replace(/\{(\w+)\}/g, (w, n) => params[n]);
const updateVaultCfgSaveState = () => {};
"""

_NODE_SCENARIOS: Final[str] = r"""
const out = {};
const apply = elements["btn-compact-apply"];
const preview = elements["btn-compact-preview"];
const days = elements["inp-compact-days"];
days.defaultValue = "7";
days.value = "7";
Object.values(elements).forEach((el) => { el.isButton = el.id.startsWith("btn-"); });
const calls = [];
let failNext = false;
let confirmAnswer = true;
const window = { confirm: () => confirmAnswer };
async function apiCall(path, method, body) {
  calls.push({ dry_run: body.dry_run, days: body.older_than_days, key: COMPACT_PREVIEW });
  if (failNext) throw new Error("boom");
  return { candidate_journals: [], skipped_notes: [], compacted_count: 0 };
}
const refreshState = async () => {};
const renderCompaction = () => {};
const pluralText = () => "";
const writable = () => ({
  read_only: false, read_only_source: "none", profile_write_enabled: true,
  policy: { active: false },
  profile_snapshot: { profile: { vault_path: "C:\\Vault\\" } },
  readiness: { memory_root: "C:\\Memory" }
});
const state = () => [apply.disabled, apply.title, apply.attrs["aria-describedby"] || null];
const hints = () => ["compact-preview-required", "compact-write-off"]
  .filter((id) => !elements[id].hidden);
async function doPreview(fail) {
  failNext = fail;
  await runAction(preview, runCompactionPreview);
  failNext = false;
}
async function doApply(fail) {
  failNext = fail;
  await runAction(apply, runCompactionApply);
  failNext = false;
}
(async () => {
  out.driveRoot = [normalizeVaultPath("C:\\"), normalizeVaultPath("C:")];
  out.trailing = normalizeVaultPath("C:\\Vault\\\\");
  APP_STATE = writable();
  wireCompactionInputs();
  refreshActionAvailability();
  out.initial = state();
  out.initialHints = hints();
  await doApply(false);
  out.applyWithoutPreviewCalls = calls.length;
  await doPreview(false);
  out.afterPreview = state();
  out.busyAfter = BUSY;
  out.previewCall = calls[0];
  days.value = "9";
  days.dispatch("input");
  out.daysChanged = state();
  days.value = "";
  days.dispatch("input");
  out.daysBackToDefault = state();
  days.value = "7";
  APP_STATE.profile_snapshot.profile.vault_path = "C:/Other";
  refreshActionAvailability();
  out.vaultChanged = state();
  APP_STATE.profile_snapshot.profile.vault_path = "c:/vault";
  refreshActionAvailability();
  out.vaultSpelledDifferently = state();
  APP_STATE.readiness.memory_root = "C:/Elsewhere";
  refreshActionAvailability();
  out.memoryChanged = state();
  APP_STATE.readiness.memory_root = "C:\\Memory";
  await doPreview(true);
  out.rejectedPreviewKey = COMPACT_PREVIEW;
  out.rejectedPreviewState = state();
  await doPreview(false);
  confirmAnswer = false;
  const before = calls.length;
  await doApply(false);
  out.cancelledApply = [calls.length - before, COMPACT_PREVIEW !== null, state()[0]];
  confirmAnswer = true;
  await doApply(false);
  out.appliedKey = COMPACT_PREVIEW;
  out.appliedState = state();
  out.applyCall = calls[calls.length - 1];
  await doPreview(false);
  await doApply(true);
  out.rejectedApplyKey = COMPACT_PREVIEW;
  out.rejectedApplyState = state();
  await doPreview(false);
  APP_STATE = { ...writable(), read_only: true, read_only_source: "settings" };
  refreshActionAvailability();
  out.readOnlyWins = state();
  APP_STATE = { ...writable(), profile_write_enabled: false };
  refreshActionAvailability();
  out.writeOffWins = state();
  out.writeOffWinsHints = hints();
  forgetCompactionPreview();
  APP_STATE = { ...writable(), read_only: true, read_only_source: "settings" };
  refreshActionAvailability();
  out.readOnlyNoPreview = state();
  console.log(JSON.stringify(out));
})();
"""


def _extract_function(html: str, signature: str) -> str:
    start = html.index(signature)
    end = html.index("\n}\n", start) + 3
    return html[start:end]


def _gate_script(html: str) -> str:
    return html[html.index("const READ_ONLY_LOCKED_IDS") : html.index("\nfunction resolveI18n")]


def _run_node(script: Path, *args: str) -> dict[str, Any]:
    done = subprocess.run(
        [str(shutil.which("node")), str(script), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


_IDS: Final[list[str]] = [
    *_LOCKED_IDS,
    "btn-compact-preview",
    "inp-compact-days",
    "inp-vault",
    "inp-mem-vault",
    "chk-mcp-write",
    "sel-durability",
    "policy-banner",
    "banner-read-only-settings",
    "banner-read-only-policy",
    "banner-policy-active",
    "compact-preview-required",
    "compact-write-off",
]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_real_preview_and_apply_handlers_drive_the_lock(html: str, tmp_path: Path) -> None:
    script = tmp_path / "preview_gate.js"
    script.write_text(_NODE_HARNESS + _gate_script(html) + _NODE_SCENARIOS, "utf-8")

    out = _run_node(script, json.dumps(_IDS))

    locked = [True, "PREVIEW", "compact-preview-required"]
    assert out["driveRoot"] == ["c:/", "c:"]
    assert out["trailing"] == "c:/vault"
    assert out["initial"] == locked
    assert out["applyWithoutPreviewCalls"] == 0
    assert out["afterPreview"] == [False, "", None]
    assert out["busyAfter"] is False
    assert out["previewCall"] == {"dry_run": True, "days": 7, "key": None}
    assert out["daysChanged"] == locked
    assert out["daysBackToDefault"] == [False, "", None]
    assert out["vaultChanged"] == locked
    assert out["vaultSpelledDifferently"] == [False, "", None]
    assert out["memoryChanged"] == locked
    assert out["rejectedPreviewKey"] is None
    assert out["rejectedPreviewState"] == locked
    assert out["cancelledApply"] == [0, True, False]
    assert out["appliedKey"] is None
    assert out["appliedState"] == locked
    assert out["applyCall"] == {"dry_run": False, "days": 7, "key": None}
    assert out["rejectedApplyKey"] is None
    assert out["rejectedApplyState"] == locked
    assert out["readOnlyWins"] == [True, "RO", "policy-banner"]
    assert out["writeOffWins"] == [True, "WOFF", "compact-write-off"]
    # The named sentence is on screen, alone, and is the one of the reason.
    assert out["initialHints"] == ["compact-preview-required"]
    assert out["writeOffWinsHints"] == ["compact-write-off"]
    for hint, reason in (("preview-required", "preview_required"), ("write-off", "write_off")):
        assert f'id="compact-{hint}" data-i18n="app.disabled_{reason}"' in html
    assert out["readOnlyNoPreview"] == [True, "RO", "policy-banner"]


def test_saved_vault_change_forgets_the_preview(html: str) -> None:
    block = html[html.index("function renderState(state)") :]
    start = block.index("LAST_VAULT_KEY && vaultKey")
    block = block[start : block.index("LAST_VAULT_KEY = vaultKey")]
    assert "forgetCompactionPreview();" in block
    assert "wireCompactionInputs();" in html


_NODE_CONFIRM: Final[str] = r"""
elements["inp-vault"].value = process.argv[3];
elements["sel-migrate-scope"].value = process.argv[4];
document.documentElement.lang = process.argv[5];
APP_STATE = {
  profile_snapshot: { profile: { vault_path: "C:\\Vault" } },
  mcp_targets: [
    { display_name: "Claude Code", scope: "user" },
    { display_name: "Claude Desktop", scope: "user" },
    { display_name: "Cursor", scope: "project" },
    { display_name: "Claude Code", scope: "project" }
  ]
};
console.log(JSON.stringify({
  keep: migrationConfirmText(true, true),
  remove: migrationConfirmText(false, true),
  noClients: migrationConfirmText(true, false)
}));
"""


def _confirm_texts(html: str, tmp_path: Path, vault: str, scope: str, lang: str) -> dict[str, Any]:
    script = tmp_path / "confirm.js"
    script.write_text(
        _NODE_HARNESS
        + _gate_script(html)
        + _extract_function(html, "function savedVaultTyped()")
        + _extract_function(html, "function affectedTargets()")
        + _extract_function(html, "function affectedClientNames()")
        + _extract_function(html, "function migrationConfirmText(keepSource, reconfigure)")
        + _NODE_CONFIRM,
        "utf-8",
    )
    ids = [*_IDS, "sel-migrate-scope"]
    return _run_node(script, json.dumps(ids), vault, scope, lang)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_confirm_names_clients_only_for_the_saved_vault(html: str, tmp_path: Path) -> None:
    saved = _confirm_texts(html, tmp_path, "c:/vault/", "both", "en")
    assert saved["keep"] == "KEEP\n\nNAMED Claude Code, Claude Desktop, and Cursor\n\nSTOP"
    assert saved["remove"] == "REMOVE\n\nNAMED Claude Code, Claude Desktop, and Cursor\n\nSTOP"
    assert saved["noClients"] == "KEEP\n\nSTOP"

    user_scope = _confirm_texts(html, tmp_path, "C:\\Vault", "user", "en")
    assert user_scope["keep"] == "KEEP\n\nNAMED Claude Code and Claude Desktop\n\nSTOP"

    other = _confirm_texts(html, tmp_path, "D:/Elsewhere", "both", "en")
    assert other["keep"] == "KEEP\n\nGENERIC\n\nSTOP"
    assert other["remove"] == "REMOVE\n\nGENERIC\n\nSTOP"

    french = _confirm_texts(html, tmp_path, "C:/Vault", "both", "fr")
    assert french["keep"] == "KEEP\n\nNAMED Claude Code, Claude Desktop et Cursor\n\nSTOP"
