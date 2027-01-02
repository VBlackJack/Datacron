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
"""Dracula-themed single-page application renderer for Datacron Companion."""

from __future__ import annotations

import base64
import html
import json
import re
from collections.abc import Mapping
from importlib import resources
from typing import Final

from datacron.backup.emergency import README_NAME
from datacron.backup.locked_copy import NOTE_NAME
from datacron.companion.theme import DARK_THEME_COLORS, LAYOUT_TOKENS
from datacron.companion.ui_locked import (
    LOCKED_CARD_HTML,
    LOCKED_CSS,
    LOCKED_JS,
    LOCKED_SHEET_HTML,
)
from datacron.companion.wording import ACTOR_CLIENT_NAMES, ACTOR_WORD_KEYS
from datacron.core.config import INBOX_DEFAULT_LIMIT, INBOX_MAX_LIMIT

__all__ = ["render_companion_html"]

_DEFAULT_HTML_LANG: Final[str] = "fr"
_FAVICON_FILE: Final[str] = "favicon-32.png"
_FAVICON_MIME_TYPE: Final[str] = "image/png"
_BRAND_ICON_SLOT: Final[str] = "__brand_icon__"
_LOCKED_CARD_SLOT: Final[str] = "__locked_card__"
_RELEASES_URL: Final[str] = "https://github.com/VBlackJack/Datacron/releases/latest"
# The help page of the backup, in the language of the panel.
_BACKUP_HELP_URL: Final[str] = (
    "https://github.com/VBlackJack/Datacron/blob/main/docs/{lang}/backup-and-transfer.md"
)

_CSS_TEMPLATE: Final[str] = """
:root {
  color-scheme: dark;
  --bg: __background__;
  --surface: __surface__;
  --card: __card__;
  --highlight: __highlight__;
  --accent: __accent__;
  --accent-hover: __accent_hover__;
  --accent-pressed: __accent_pressed__;
  --danger: __danger__;
  --danger-hover: __danger_hover__;
  --danger-pressed: __danger_pressed__;
  --text-primary: __text_primary__;
  --text-secondary: __text_secondary__;
  --border: __border__;
  --focus: __focus__;
  --success: __success__;
  --warning: __warning__;
  --error: __error__;
  --info: __info__;
  --rail-width: __nav_rail_width__;
  --card-radius: __card_radius__;
  --control-radius: __control_radius__;
  --card-padding: __card_padding__;
  --page-padding: __page_padding__;
  --control-height: __control_min_height__;
  --status-bar-clearance: __status_bar_clearance__;
  --font-sans: __font_sans__;
  --font-mono: __font_mono__;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  background: var(--bg);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 13px;
  height: 100vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.shell { display: flex; flex: 1; min-height: 0; overflow: hidden; }
.nav-rail {
  width: var(--rail-width);
  flex-shrink: 0;
  overflow-y: auto;
  background: var(--surface);
  border-right: 1px solid var(--card);
  display: flex;
  flex-direction: column;
  padding: 20px 12px;
  gap: 6px;
}
.brand-row { display: flex; align-items: center; flex-shrink: 0; }
.brand-icon { width: 32px; height: 32px; margin: 0 0 0 8px; flex-shrink: 0; }
.brand-title { font-size: 18px; font-weight: 700; color: var(--text-primary); padding: 0 8px; }
.brand-sub {
  font-size: 11px;
  color: var(--text-secondary);
  padding: 2px 8px 16px 8px;
  line-height: 1.35;
}
.nav-btn {
  background: transparent;
  color: var(--text-secondary);
  border: none;
  border-left: 3px solid transparent;
  border-radius: var(--control-radius);
  min-height: var(--control-height);
  padding: 8px 12px;
  text-align: left;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}
.nav-btn:hover { background: var(--highlight); color: var(--text-primary); }
.nav-btn:disabled, .list-item:disabled { opacity: 0.6; cursor: progress; }
.nav-btn:not(.active):disabled:hover { background: transparent; color: var(--text-secondary); }
.list-item:disabled:hover { border-color: var(--border); }
.nav-btn.active {
  background: var(--highlight);
  color: var(--text-primary);
  border-left-color: var(--accent);
}
.nav-btn:focus-visible, button:focus-visible, input:focus-visible,
select:focus-visible, textarea:focus-visible, .list-item:focus-visible,
.mono-box:focus-visible, .diff-box:focus-visible,
a:focus-visible, summary:focus-visible, .verdict:focus-visible {
  outline: 2px solid var(--focus);
  outline-offset: 2px;
}
.rail-footer { margin-top: auto; padding-top: 12px; border-top: 1px solid var(--card); }
.main-area {
  flex: 1;
  padding: var(--page-padding);
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.banner {
  background: var(--card);
  border: 1px solid var(--border);
  border-left: 4px solid var(--warning);
  border-radius: var(--control-radius);
  padding: 10px 14px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  color: var(--text-primary);
}
.page { display: none; flex-direction: column; gap: 18px; }
.page.active { display: flex; }
.card > h2, .card > .row > h2, summary h2 { font-size: 18px; }
.headline { font-size: 24px; font-weight: 700; color: var(--text-primary); }
.card {
  background: var(--card);
  border-radius: var(--card-radius);
  padding: var(--card-padding);
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }
.grid-2 { display: grid; grid-template-columns: repeat(2, 1fr); gap: 16px; }
.grid-4 > *, .grid-2 > * { min-width: 0; }
#inbox-detail, #search-preview-card {
  position: sticky;
  top: 0;
  align-self: start;
  max-height: calc(100vh - var(--status-bar-clearance));
  overflow-y: auto;
}
#inbox-detail > *, #search-preview-card > * { flex-shrink: 0; }
.skip-link { position: absolute; left: -10000px; }
.skip-link:focus {
  position: static;
  align-self: flex-start;
  margin-bottom: 8px;
  padding: 4px 8px;
  background: var(--highlight);
  color: var(--info);
  border: 1px solid var(--border);
  border-radius: var(--control-radius);
}
.stat-box {
  background: var(--highlight);
  border-radius: var(--control-radius);
  padding: 14px;
}
.stat-label { font-size: 11px; color: var(--text-secondary); text-transform: uppercase; }
.stat-value { font-size: 20px; font-weight: 700; margin-top: 4px; color: var(--text-primary); }
label { font-size: 12px; font-weight: 600; color: var(--text-secondary); display: block;
  /* Room for the focus ring of the field, which would cover the label. */
  margin-bottom: 4px; }
input[type="text"], input[type="number"], select, textarea {
  width: 100%;
  min-height: var(--control-height);
  background: var(--surface);
  color: var(--text-primary);
  border: 1px solid var(--border);
  border-radius: var(--control-radius);
  padding: 8px 12px;
  font-family: var(--font-sans);
  font-size: 13px;
}
input::placeholder, textarea::placeholder {
  color: var(--text-secondary);
  opacity: 1;
}
textarea { font-family: var(--font-mono); min-height: 90px; resize: vertical; }
.row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.btn {
  min-height: var(--control-height);
  padding: 8px 16px;
  border-radius: var(--control-radius);
  border: 1px solid var(--border);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  background: var(--highlight);
  color: var(--text-primary);
}
.btn:hover { border-color: var(--focus); }
.btn-primary { background: var(--accent); color: var(--surface); border: 1px solid transparent; }
.btn-primary:hover { background: var(--accent-hover); }
.btn-primary:active { background: var(--accent-pressed); }
.btn-danger { background: var(--danger); color: var(--surface); border: 1px solid transparent; }
.btn-danger:hover { background: var(--danger-hover); }
.btn-danger:active { background: var(--danger-pressed); }
.badge {
  display: inline-block;
  padding: 3px 8px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 700;
  background: var(--highlight);
  color: var(--info);
  max-width: 100%;
  overflow-wrap: anywhere;
}
input:disabled, textarea:disabled, select:disabled {
  opacity: 0.55;
  border-style: dashed;
  cursor: not-allowed;
}
#mcp-manual-steps textarea { margin: 6px 0; }
#mcp-targets-box li > * { margin-right: 8px; }
#mcp-targets-box details { margin: 4px 0 8px; overflow-wrap: anywhere; }
/* Many follow each other here: half the padding of the other disclosures. */
#mcp-targets-box summary { padding-block: calc((var(--control-height) - 1.5em) / 4); }
.badge-ok { color: var(--success); }
.badge-warn { color: var(--warning); }
.badge-err { color: var(--error); }
.field-error { color: var(--error); overflow-wrap: anywhere; }
.banner p { overflow-wrap: anywhere; }
#folder-banner { border-color: var(--error); }
#stopped-banner { border-color: var(--error); position: sticky; top: 0; z-index: 10; }
#backup-card[data-state="failed"] { border-left: 4px solid var(--error); }
#backup-card[data-state="late"], #backup-card[data-state="incomplete"] {
  border-left: 4px solid var(--warning);
}
#backup-last, #backup-scope, #backup-command, #backup-docs-command { overflow-wrap: anywhere; }
#backup-verify-result, #backup-verify-detail, #backup-restore-choice, #status-message,
#status-error { overflow-wrap: anywhere; }
/* An empty line stays a live region and takes no room in the card. */
#backup-status:empty, #backup-result:empty { position: absolute; }
#backup-list-view { display: flex; flex-direction: column; gap: 10px; }
#backup-list-summary:empty, #backup-verify-result:empty { position: absolute; }
#backup-restore-command, #mcp-assistants-text { overflow-wrap: anywhere; }
#backup-list-rows li > * { margin-right: 8px; }
#backup-destination, #backup-review-facts, #backup-review-title,
#backup-yes-label, #backup-docs-label, #backup-dest-hint { overflow-wrap: anywhere; }
#backup-choice, #backup-review, #backup-dest-rows {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
#backup-dest-status:empty { position: absolute; }
#backup-review-facts { padding-left: 20px; }
#backup-question { border: 0; padding: 0; min-width: 0; }
.choice-btn { width: 100%; text-align: left; white-space: normal; overflow-wrap: anywhere; }
.nowrap { white-space: nowrap; }
#emergency-card { overflow-wrap: anywhere; }
#emergency-view, #emergency-facts, #emergency-disk-rows {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
#emergency-disks { border: 0; padding: 0; min-width: 0; }
#emergency-disk-rows { align-items: flex-start; gap: 4px; }
#emergency-bar { width: 100%; }
#emergency-missing { padding-left: 20px; }
#emergency-now:empty, #emergency-stalled:empty, #emergency-error:empty { position: absolute; }
#restore-card { overflow-wrap: anywhere; }
#restore-view, #restore-form, #restore-words, #restore-facts, #restore-copy-rows {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
#restore-copies { border: 0; padding: 0; min-width: 0; }
#restore-copy-rows { align-items: flex-start; gap: 4px; }
#restore-bar { width: 100%; }
#restore-now:empty, #restore-error:empty, #restore-words-error:empty { position: absolute; }
#restore-title:focus-visible, #restore-now:focus-visible,
#emergency-title:focus-visible, #emergency-now:focus-visible {
  outline: 2px solid var(--focus);
  outline-offset: 2px;
}
.step-done::before { content: "\\2713  "; }
body[data-stopped] [data-retry-btn] { display: none; }
.mono-box {
  background: var(--surface);
  border: 1px solid transparent;
  border-radius: var(--control-radius);
  padding: 12px;
  font-family: var(--font-mono);
  font-size: 12px;
  max-height: 320px;
  overflow-y: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.to-review { color: var(--warning); }
.status-bar {
  position: sticky;
  bottom: 0;
  z-index: 2;
  gap: 12px;
  background: var(--surface);
  border-top: 1px solid var(--card);
  padding: 8px 20px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  color: var(--text-secondary);
}
.status-text { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.status-error:not(:empty) {
  display: inline-block;
  color: var(--text-primary);
  font-weight: 700;
  border: 1px solid var(--error);
  border-left-width: 6px;
  border-radius: var(--control-radius);
  padding: 4px 8px;
}
.status-error[data-kind="warn"]:not(:empty) { border-color: var(--warning); }
html { scroll-padding-bottom: var(--status-bar-clearance); }
.list-item {
  width: 100%;
  min-height: var(--control-height);
  text-align: left;
  color: var(--text-primary);
  font: inherit;
  display: block;
  background: var(--highlight);
  border: 1px solid var(--border);
  border-radius: var(--control-radius);
  padding: 10px 12px;
  margin-bottom: 8px;
  cursor: pointer;
}
.list-item:hover { border-color: var(--focus); }
.headline:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
.hint { font-size: 12px; color: var(--text-secondary); }
.link { color: var(--info); }
.verdict { font-size: 16px; font-weight: 600; overflow-wrap: anywhere; }
summary {
  line-height: 1.5;
  padding-block: calc((var(--control-height) - 1.5em) / 2);
  cursor: pointer;
}
summary h2 { display: inline; }
#doctor-checks { overflow-wrap: anywhere; }
#doctor-checks ul { padding-inline-start: 1.5em; }
.panel h2 { font-size: 14px; font-weight: 700; margin: 10px 0 6px 0; color: var(--text-primary); }
.panel h3 { font-size: 13px; margin: 10px 0 6px 0; color: var(--text-primary); }
.panel ul { list-style: none; display: flex; flex-direction: column; gap: 4px; }
.panel li { overflow-wrap: anywhere; }
.btn:disabled {
  background: var(--surface);
  color: var(--text-secondary);
  border-color: var(--card);
  cursor: not-allowed;
}
.btn[data-locked]:disabled {
  background: transparent;
  border: 1px dashed var(--text-secondary);
  opacity: 0.5;
}
.list-item.selected {
  border-color: var(--accent);
  border-left: 4px solid var(--accent);
  background: var(--surface);
  outline: 1px solid var(--accent);
}
.list-item.selected:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
.list-line { display: block; }
.list-meta { font-size: 11px; color: var(--text-secondary); }
.check-row {
  min-height: var(--control-height);
  display: inline-flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
}
.check-row input[type="checkbox"], .check-row input[type="radio"] {
  width: 18px;
  height: 18px;
  flex: none;
  accent-color: var(--accent);
}
.input-compact { width: 180px; max-width: 100%; }
/* A list of choices is as wide as its longest one, never cut. */
#sel-search-mode { width: auto; min-width: 180px; }
#search-preview-box ul { margin-bottom: 8px; }
#search-file-path, #inbox-file-path { overflow-wrap: anywhere; }
/* A long new note must leave the buttons under it in sight. */
#inbox-diff { max-height: min(480px, 40vh); }
.input-narrow { width: 160px; max-width: 100%; }
.diff-box { max-height: 480px; white-space: pre; overflow: auto; }
.diff-line { display: block; }
.diff-add { color: var(--success); border-left: 3px solid var(--success); padding-left: 6px; }
.diff-del { color: var(--error); border-left: 3px solid var(--error); padding-left: 6px; }
.diff-hunk { color: var(--info); }
.diff-meta { color: var(--text-secondary); }
[hidden] { display: none !important; }
@media (max-width: 900px), (max-height: 700px) {
  body { height: auto; min-height: 100vh; overflow-y: auto; }
  .shell { overflow: visible; }
  .grid-4, .grid-2 { grid-template-columns: 1fr; }
  #inbox-detail, #search-preview-card { position: static; max-height: none; }
}
@media (max-width: 900px) {
  .shell { flex-direction: column; }
  .nav-rail {
    width: 100%;
    border-right: none;
    border-bottom: 1px solid var(--card);
    max-height: 260px;
  }
  .next-steps .btn-primary { order: -1; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition: none !important; animation: none !important; }
}
"""

_HTML_BODY: Final[str] = """
<div class="shell">
  <nav class="nav-rail" aria-label="Primary" data-i18n-aria="nav.primary_aria">
    <div class="brand-row">
      __brand_icon__
      <div class="brand-title" data-i18n="app.title"></div>
    </div>
    <div class="brand-sub" data-i18n="app.subtitle"></div>
    <button class="nav-btn active" aria-current="page" data-tab="home"
      data-i18n="nav.home"></button>
    <button class="nav-btn" data-tab="vaults" data-i18n="nav.vaults"></button>
    <button class="nav-btn" data-tab="search" data-i18n="nav.search"></button>
    <button class="nav-btn" data-tab="graph" data-i18n="nav.graph"></button>
    <button class="nav-btn" data-tab="mcp" data-i18n="nav.mcp"></button>
    <button class="nav-btn" data-tab="history" data-i18n="nav.history"></button>
    <button class="nav-btn" data-tab="inbox" data-i18n="nav.inbox"></button>
    <button class="nav-btn" data-tab="doctor" data-i18n="nav.doctor"></button>
    <button class="nav-btn" data-tab="settings" data-i18n="nav.settings"></button>
    <div class="rail-footer">
      <label for="lang-select" data-i18n="app.language_label"></label>
      <select id="lang-select">
        <option value="fr" lang="fr" data-i18n="app.lang_fr"></option>
        <option value="en" lang="en" data-i18n="app.lang_en"></option>
      </select>
    </div>
  </nav>

  <main class="main-area">
    <div id="policy-banner" class="banner" role="note" hidden>
      <p id="banner-read-only-settings" data-i18n="app.banner_read_only_settings" hidden></p>
      <p id="banner-read-only-policy" data-i18n="app.banner_read_only_policy" hidden></p>
      <p id="banner-read-only-way" hidden></p>
      <p id="banner-read-only-configure" data-i18n="app.banner_read_only_configure" hidden></p>
      <p id="banner-policy-active" data-i18n="app.banner_policy_active" hidden></p>
      <p id="banner-read-only-ineffective" hidden></p>
    </div>
    <div id="stopped-banner" class="banner" role="alert" hidden></div>
    <div id="profile-banner" class="banner" role="alert" hidden></div>
    <div id="folder-banner" class="banner" hidden>
      <p id="folder-banner-text" role="alert"></p>
      <p data-i18n="app.folder_banner_locks"></p>
      <button class="btn" id="btn-folder-recheck" data-i18n="app.folder_check_again"></button>
    </div>
    <section id="tab-home" class="page active">
      <h1 class="headline" tabindex="-1" data-i18n="nav.home"></h1>
      <p class="hint" data-i18n="home.headline"></p>
      <div class="row" id="home-assistants" hidden>
        <p id="home-assistants-text"></p>
        <button class="btn" data-jump="mcp" data-i18n="mcp.open_page"></button>
      </div>
      <div class="card">
        <div class="row">
          <span id="home-status-badge" class="badge" hidden></span>
        </div>
        <p class="verdict" id="home-verdict" tabindex="-1"></p>
        <div class="row" id="home-restore" hidden>
          <p data-i18n="restore.question"></p>
          <button type="button" class="btn" id="home-cta-restore" data-always="1"
            data-i18n="restore.open"></button>
        </div>
        <div class="row next-steps">
          <button class="btn" id="home-cta-retry" data-i18n="app.retry" hidden></button>
          <button class="btn" id="home-cta-vaults" data-i18n="home.cta_configure"></button>
          <button class="btn" id="home-cta-sync" data-i18n="home.cta_sync"></button>
          <button class="btn" id="home-cta-connect" data-i18n="home.cta_connect"></button>
          <button class="btn" id="home-cta-search" data-i18n="home.cta_search"></button>
          <button class="btn" id="home-cta-settings" data-i18n="home.cta_settings"></button>
        </div>
        <p class="hint" id="why-home" hidden></p>
        <div class="row" id="home-restart" hidden>
          <p id="home-restart-text"></p>
          <button type="button" class="btn" id="btn-restart-dismiss"
            data-i18n="home.restart_dismiss"></button>
        </div>
        <div class="row" id="home-review" hidden>
          <p id="home-review-text"></p>
          <button class="btn" id="home-cta-inbox" data-i18n="home.review_open"></button>
        </div>
        <div class="grid-4">
          <div class="stat-box">
            <div class="stat-label" data-i18n="home.card_notes"></div>
            <div class="stat-value" id="stat-notes">-</div>
          </div>
          <div class="stat-box">
            <div class="stat-label" data-i18n="home.card_chunks"></div>
            <div class="stat-value" id="stat-chunks">-</div>
          </div>
          <div class="stat-box">
            <div class="stat-label" data-i18n="home.card_clients"></div>
            <div class="stat-value" id="stat-clients">-</div>
          </div>
          <div class="stat-box">
            <div class="stat-label" data-i18n="home.card_mode"></div>
            <div class="stat-value" id="stat-mode">-</div>
          </div>
        </div>
      </div>
      <div class="card" id="emergency-card">
        <h2 data-i18n="emergency.title"></h2>
        <p class="hint" data-i18n="emergency.intro"></p>
        <div class="row">
          <button type="button" class="btn" id="btn-emergency-open" data-always="1"
            aria-expanded="false"
            aria-controls="emergency-view" data-i18n="emergency.open"></button>
        </div>
        <p id="emergency-read-only" data-i18n="emergency.read_only" hidden></p>
        <p class="hint" id="why-emergency" hidden></p>
        <div id="emergency-view" hidden>
          <h3 id="emergency-title" tabindex="-1"></h3>
          <p id="emergency-now" class="verdict" role="status" tabindex="-1"></p>
          <p id="emergency-stalled" role="status"></p>
          <p id="emergency-error" class="field-error" role="alert"></p>
          <progress id="emergency-bar" aria-labelledby="emergency-now" hidden></progress>
          <p id="emergency-amount" hidden></p>
          <fieldset id="emergency-disks" hidden>
            <legend data-i18n="emergency.disks_legend"></legend>
            <div id="emergency-disk-rows"></div>
          </fieldset>
          <p id="emergency-missing-title" hidden></p>
          <ul id="emergency-missing" hidden></ul>
          <div id="emergency-facts" hidden></div>
          <p class="hint" id="emergency-typed" hidden></p>
          <details id="emergency-detail" hidden>
            <summary data-i18n="backups.details"></summary>
            <p id="emergency-detail-text"></p>
          </details>
          <div class="row">
            <button type="button" class="btn btn-primary" id="btn-emergency-start" data-always="1"
              data-i18n="emergency.start" hidden></button>
            <button type="button" class="btn" id="btn-emergency-stop" data-always="1"
              hidden></button>
            <button type="button" class="btn" id="btn-emergency-retry" data-always="1"
              data-i18n="emergency.retry" hidden></button>
            <button type="button" class="btn" id="btn-emergency-folders" data-always="1"
              data-i18n="emergency.folders" hidden></button>
            <button type="button" class="btn" id="btn-emergency-again" data-always="1"
              data-i18n="emergency.again" hidden></button>
            <button type="button" class="btn" id="btn-emergency-close" data-always="1"
              data-i18n="emergency.close" hidden></button>
          </div>
        </div>
      </div>
      __locked_card__
      <div class="card" id="restore-card">
        <h2 data-i18n="restore.title"></h2>
        <p class="hint" data-i18n="restore.intro"></p>
        <div class="row">
          <button type="button" class="btn" id="btn-restore-open" data-always="1"
            aria-expanded="false"
            aria-controls="restore-view" data-i18n="restore.open"></button>
        </div>
        <p id="restore-read-only" data-i18n="restore.read_only" hidden></p>
        <p class="hint" id="why-restore" hidden></p>
        <div id="restore-view" hidden>
          <h3 id="restore-title" tabindex="-1"></h3>
          <p id="restore-now" class="verdict" role="status" tabindex="-1"></p>
          <p id="restore-error" class="field-error" role="alert"></p>
          <progress id="restore-bar" role="progressbar" aria-labelledby="restore-now"
            hidden></progress>
          <p id="restore-amount" hidden></p>
          <div id="restore-facts" hidden></div>
          <p id="restore-help" hidden><a class="link" id="restore-help-link" target="_blank"
            rel="noopener noreferrer" data-i18n="home.backup_help_link"></a></p>
          <details id="restore-detail" hidden>
            <summary data-i18n="backups.details"></summary>
            <p id="restore-detail-text"></p>
          </details>
          <div id="restore-form" hidden>
            <fieldset id="restore-copies" hidden>
              <legend data-i18n="restore.legend"></legend>
              <div id="restore-copy-rows"></div>
            </fieldset>
            <p class="hint" id="restore-slow" hidden></p>
            <div id="restore-words" hidden>
              <label for="inp-restore-words" id="restore-words-label"></label>
              <input type="text" id="inp-restore-words"
                aria-describedby="restore-words-error restore-words-hint"
                spellcheck="false" autocomplete="off" autocorrect="off" autocapitalize="off"
                writingsuggestions="false" />
              <p id="restore-words-error" class="field-error" role="alert"></p>
              <p class="hint" id="restore-words-hint" data-i18n="locked.type_hint"></p>
              <div class="row">
                <button type="button" class="btn btn-primary" id="btn-restore-unlock"
                  data-always="1" data-i18n="restore.unlock"></button>
              </div>
            </div>
            <div>
              <label for="inp-restore-path" data-i18n="restore.path_label"></label>
              <input type="text" id="inp-restore-path" aria-describedby="restore-path-hint" />
              <p class="hint" id="restore-path-hint"></p>
            </div>
            <div id="restore-target-box">
              <label for="inp-restore-target" data-i18n="restore.target_label"></label>
              <input type="text" id="inp-restore-target"
                aria-describedby="restore-target-hint" />
              <p class="hint" id="restore-target-hint"></p>
            </div>
          </div>
          <div class="row">
            <button type="button" class="btn btn-primary" id="btn-restore-start" data-always="1"
              data-i18n="restore.start" hidden></button>
            <button type="button" class="btn btn-primary" id="btn-restore-use" data-always="1"
              data-i18n="restore.use" hidden></button>
            <button type="button" class="btn" id="btn-restore-mcp" data-always="1"
              data-i18n="mcp.open_page" hidden></button>
            <button type="button" class="btn" id="btn-restore-stop" data-always="1"
              hidden></button>
            <button type="button" class="btn" id="btn-restore-other" data-always="1"
              data-i18n="restore.other" hidden></button>
            <button type="button" class="btn" id="btn-restore-again" data-always="1"
              data-i18n="restore.again" hidden></button>
            <button type="button" class="btn" id="btn-restore-close" data-always="1"
              data-i18n="restore.close" hidden></button>
          </div>
        </div>
      </div>
      <div class="card" id="backup-card" hidden>
        <div class="row">
          <h2 data-i18n="home.backup_title"></h2>
          <span id="backup-badge" class="badge" hidden></span>
        </div>
        <p id="backup-status"></p>
        <p id="backup-destination" hidden></p>
        <p id="backup-last" hidden></p>
        <p id="backup-scope" hidden></p>
        <p class="mono-box" id="backup-docs-command" hidden></p>
        <div class="row" id="row-copy-docs-command">
          <button class="btn" id="btn-copy-docs-command" data-i18n="home.backup_copy"
            data-i18n-aria="home.backup_copy_docs_label" aria-label="" hidden></button>
        </div>
        <p class="hint" id="backup-emptied" hidden></p>
        <p class="mono-box" id="backup-command" hidden></p>
        <div class="row" id="row-copy-backup-command">
          <button class="btn" id="btn-copy-backup-command" data-i18n="home.backup_copy"
            data-i18n-aria="home.backup_copy_label" aria-label="" hidden></button>
        </div>
        <p class="hint" id="backup-command-where" data-i18n="home.backup_where" hidden></p>
        <div class="row" id="row-backup-run">
          <button class="btn" id="btn-backup-run" data-i18n="home.backup_run" hidden></button>
          <button type="button" class="btn" id="btn-backup-accept" aria-expanded="false"
            aria-controls="backup-choice" data-i18n="home.backup_accept" hidden></button>
          <button type="button" class="btn" id="btn-backup-choose" aria-expanded="false"
            aria-controls="backup-choice" hidden></button>
        </div>
        <p class="hint" id="why-backup" hidden></p>
        <p id="backup-result" role="status"></p>
        <div id="row-backup-remind" hidden>
          <label for="sel-backup-remind" data-i18n="home.backup_remind_label"></label>
          <select id="sel-backup-remind" aria-describedby="backup-remind-hint"></select>
          <p class="hint" id="backup-remind-hint"><span
            data-i18n="home.backup_remind_hint"></span> <span id="backup-remind-copies"
            data-i18n="home.backup_remind_copies" hidden></span></p>
        </div>
        <div id="backup-choice" hidden>
          <h3 id="backup-choice-title" tabindex="-1" data-i18n="backups.choose_title"></h3>
          <p class="hint" data-i18n="backups.choose_intro"></p>
          <div id="backup-dest-rows" tabindex="-1"></div>
          <p class="hint" id="backup-dest-none" hidden></p>
          <div class="row">
            <button type="button" class="btn" id="btn-backup-dest-again"
              data-i18n="backups.choose_again" hidden></button>
          </div>
          <label for="inp-backup-dest" data-i18n="backups.folder_label"></label>
          <input type="text" id="inp-backup-dest" spellcheck="false" autocomplete="off"
            aria-describedby="backup-dest-hint err-inp-backup-dest">
          <p class="hint" id="backup-dest-hint" hidden></p>
          <p class="field-error" id="err-inp-backup-dest" hidden></p>
          <div class="row">
            <button type="button" class="btn" id="btn-backup-dest-check"
              data-i18n="backups.check_folder"></button>
            <button type="button" class="btn" id="btn-backup-dest-cancel"
              data-i18n="backups.cancel"></button>
          </div>
          <p id="backup-dest-status" role="status"></p>
          <div id="backup-review" hidden>
            <h3 id="backup-review-title" tabindex="-1"></h3>
            <ul id="backup-review-facts"></ul>
            <div id="row-backup-docs" hidden>
              <label class="check-row"><input type="checkbox" id="chk-backup-docs"
                aria-describedby="backup-docs-hint"><span id="backup-docs-label"></span></label>
              <p class="hint" id="backup-docs-hint" data-i18n="backups.docs_hint"></p>
            </div>
            <fieldset id="backup-question" hidden>
              <legend data-i18n="backups.uploads_question"></legend>
              <label class="check-row"><input type="radio" name="backup-uploads"
                id="rad-backup-uploads-yes"
                aria-describedby="err-rad-backup-uploads-yes"><span
                data-i18n="backups.uploads_yes"></span></label>
              <label class="check-row"><input type="radio" name="backup-uploads"
                id="rad-backup-uploads-no"
                aria-describedby="err-rad-backup-uploads-yes"><span
                data-i18n="backups.uploads_no"></span></label>
              <p class="field-error" id="err-rad-backup-uploads-yes" hidden></p>
            </fieldset>
            <div id="row-backup-yes" hidden>
              <label class="check-row"><input type="checkbox" id="chk-backup-yes"
                aria-describedby="err-chk-backup-yes"><span id="backup-yes-label"></span></label>
              <p class="field-error" id="err-chk-backup-yes" hidden></p>
            </div>
            <div class="row">
              <button type="button" class="btn btn-primary" id="btn-backup-dest-save"
                data-i18n="backups.use_folder"></button>
            </div>
          </div>
        </div>
        <div class="row" id="row-backup-list" hidden>
          <button type="button" class="btn" id="btn-backup-list" aria-expanded="false"
            aria-controls="backup-list-view" data-i18n="backups.show"></button>
        </div>
        <div id="backup-list-view" hidden>
          <h3 id="backup-list-title" data-i18n="backups.title"></h3>
          <p class="hint" data-i18n="backups.intro"></p>
          <p id="backup-list-summary" role="status"></p>
          <div id="backup-list-rows" class="panel"></div>
          <div class="row">
            <button type="button" class="btn" id="btn-backup-list-all"
              data-i18n="backups.show_all" hidden></button>
            <button type="button" class="btn" id="btn-backup-verify"
              hidden></button>
            <button type="button" class="btn" id="btn-backup-list-refresh"
              data-i18n="backups.refresh"></button>
          </div>
          <p class="hint" id="why-backup-verify" hidden></p>
          <p id="backup-verify-result" role="status"></p>
          <details id="backup-verify-details" hidden>
            <summary data-i18n="backups.details"></summary>
            <p id="backup-verify-detail"></p>
          </details>
          <p id="backup-restore-choice" hidden></p>
          <details id="backup-restore-line" hidden>
          <summary data-i18n="restore.command_line"></summary>
          <p class="hint" id="backup-restore-hint" hidden></p>
          <p class="mono-box" id="backup-restore-command" hidden></p>
          <div class="row">
            <button type="button" class="btn" id="btn-copy-restore-command"
              data-i18n="home.backup_copy" data-i18n-aria="backups.copy_restore_label"
              aria-label="" hidden></button>
          </div>
          <p class="hint" id="backup-restore-where" data-i18n="home.backup_where" hidden></p>
          </details>
        </div>
        <p class="hint" id="backup-restore-way"></p>
        <p><a class="link" id="backup-help-link" target="_blank" rel="noopener noreferrer"
          data-i18n="home.backup_help_link"></a></p>
      </div>
      <details class="card" id="home-guide" open>
        <summary><h2 data-i18n="home.getting_started_title"></h2></summary>
        <button type="button" class="list-item" data-jump="vaults">
          <span data-i18n="home.step1_title"></span>
          <span class="list-meta" id="home-step1-state"></span>
        </button>
        <button type="button" class="list-item" data-jump="vaults">
          <span data-i18n="home.step2_title"></span>
          <span class="list-meta" id="home-step2-state"></span>
        </button>
        <button type="button" class="list-item" data-jump="vaults">
          <span data-i18n="home.step3_title"></span>
          <span class="list-meta" id="home-step3-state"></span>
        </button>
        <button type="button" class="list-item" data-jump="mcp">
          <span data-i18n="home.step4_title"></span>
          <span class="list-meta" id="home-step4-state"></span>
        </button>
      </details>
    </section>

    <section id="tab-vaults" class="page">
      <h1 class="headline" tabindex="-1" data-i18n="nav.vaults"></h1>
      <p class="hint" data-i18n="vaults.headline"></p>
      <div class="card">
        <h2 data-i18n="vaults.folders_title"></h2>
        <label for="inp-vault" data-i18n="vaults.docs_vault_label"></label>
        <input type="text" id="inp-vault" aria-describedby="err-inp-vault" />
        <p class="field-error" id="err-inp-vault" hidden></p>
        <label for="inp-mem-vault" data-i18n="vaults.memory_vault_label"></label>
        <input type="text" id="inp-mem-vault"
          aria-describedby="mem-env-hint err-inp-mem-vault" />
        <p class="hint" id="mem-env-hint" hidden></p>
        <p class="field-error" id="err-inp-mem-vault" hidden></p>
        <label for="inp-extra-vaults" data-i18n="vaults.extra_vaults_label"></label>
        <textarea id="inp-extra-vaults" aria-describedby="err-inp-extra-vaults"></textarea>
        <p class="field-error" id="err-inp-extra-vaults" hidden></p>
        <div class="row">
          <button class="btn btn-primary" id="btn-save-topology"
            data-i18n="vaults.save_topology"></button>
          <button class="btn" id="btn-sync-inc" data-i18n="vaults.sync_now"></button>
          <button class="btn" id="btn-sync-rebuild" data-i18n="vaults.rebuild_now"></button>
          <span class="hint" id="topology-unsaved" data-i18n="vaults.unsaved" hidden></span>
        </div>
        <p class="hint" id="why-vaults" hidden></p>
        <p class="field-error" id="vaults-index-damaged" hidden></p>
        <p class="hint" id="vaults-output-hint" data-i18n="vaults.output_hint"></p>
        <div tabindex="0" role="region" aria-label="" data-i18n-aria="vaults.output_label"
          id="vaults-output" class="mono-box panel" hidden></div>
        <div class="row" id="vaults-assistants" hidden>
          <p id="vaults-assistants-text"></p>
          <button class="btn" data-jump="mcp" data-i18n="mcp.open_page"></button>
        </div>
      </div>
      <details class="card" id="vaults-migrate">
        <summary><h2 data-i18n="vaults.migrate_title"></h2></summary>
        <p data-i18n="vaults.migrate_desc"></p>
        <label class="row check-row">
          <input type="checkbox" id="chk-keep-source" checked />
          <span data-i18n="vaults.migrate_keep_source"></span>
        </label>
        <label class="row check-row">
          <input type="checkbox" id="chk-migrate-clients" checked />
          <span data-i18n="vaults.migrate_reconfigure_clients"></span>
        </label>
        <details>
          <summary data-i18n="mcp.advanced"></summary>
          <label for="sel-migrate-scope" data-i18n="vaults.install_scope_label"></label>
          <select id="sel-migrate-scope"></select>
        </details>
        <div class="row">
          <button class="btn" id="btn-migrate-dual"
            data-i18n="vaults.migrate_button"></button>
        </div>
        <div class="row" id="row-cleanup-only" hidden>
          <button class="btn btn-danger" id="btn-cleanup-only"
            data-i18n="vaults.cleanup_only_button"></button>
        </div>
        <p class="hint" id="why-migrate" hidden></p>
      </details>
    </section>

    <section id="tab-search" class="page">
      <h1 class="headline" tabindex="-1" data-i18n="nav.search"></h1>
      <p class="hint" data-i18n="search.headline"></p>
      <div class="card">
        <div class="grid-2">
          <div>
            <label for="inp-search-query" data-i18n="search.query_label"></label>
            <input type="text" id="inp-search-query"
              data-i18n-placeholder="search.query_placeholder" />
          </div>
          <div>
            <label for="inp-search-folder" data-i18n="search.folder_label"></label>
            <input type="text" id="inp-search-folder"
              data-i18n-placeholder="search.folder_placeholder" />
          </div>
        </div>
        <div class="row">
          <div>
            <label for="sel-search-mode" data-i18n="search.mode_label"></label>
            <select id="sel-search-mode" aria-label="Search mode"
              data-i18n-aria="search.mode_label" class="input-compact">
              <option value="fts" data-i18n="search.mode_fts"></option>
              <option value="regex" data-i18n="search.mode_regex"></option>
            </select>
          </div>
          <button class="btn btn-primary" id="btn-search-run"
            data-i18n="search.run_button"></button>
          <button class="btn" id="btn-search-clear" data-i18n="search.clear_button"></button>
        </div>
      </div>
      <div class="grid-2">
        <div class="card" id="search-results-list" tabindex="-1" role="group" aria-label=""
          data-i18n-aria="search.results_label">
          <p class="hint" data-i18n="search.results_hint"></p>
        </div>
        <div class="card" id="search-preview-card">
          <div class="row">
            <button type="button" class="btn" id="btn-search-back" aria-label=""
              data-i18n-aria="search.back_to_list" data-i18n="search.back_to_list" hidden></button>
          </div>
          <h2 id="search-preview-title" tabindex="-1" data-i18n="search.preview_title"></h2>
          <p class="hint" id="search-preview-box-hint" data-i18n="search.preview_hint"></p>
          <div id="search-preview-box" tabindex="0" role="region"
            aria-labelledby="search-preview-title" class="mono-box panel" hidden></div>
          <p class="mono-box" id="search-file-path" hidden></p>
          <div class="row">
            <button type="button" class="btn" id="btn-copy-search-path" aria-label=""
              data-i18n-aria="search.copy_path" data-i18n="search.copy_path" hidden></button>
          </div>
        </div>
      </div>
    </section>

    <section id="tab-graph" class="page">
      <h1 class="headline" tabindex="-1" data-i18n="nav.graph"></h1>
      <p class="hint" data-i18n="graph.headline"></p>
      <div class="card">
        <h2 data-i18n="graph.check_title"></h2>
        <div class="row">
          <button class="btn btn-primary" id="btn-graph-analyze"
            data-i18n="graph.analyze_button"></button>
        </div>
        <p class="hint" id="graph-output-hint" data-i18n="graph.output_hint"></p>
        <div tabindex="0" role="region" aria-label="" data-i18n-aria="graph.output_label"
          id="graph-output" class="mono-box panel" hidden></div>
      </div>
      <div class="card">
        <h2 id="compact-title" data-i18n="graph.compaction_title"></h2>
        <label for="inp-compact-days" data-i18n="graph.compaction_days_label"></label>
        <input type="number" id="inp-compact-days" value="30" min="0" class="input-narrow" />
        <div class="row">
          <button class="btn btn-primary" id="btn-compact-preview"
            data-i18n="graph.compaction_preview_btn"></button>
          <button class="btn btn-danger" id="btn-compact-apply"
            data-i18n="graph.compaction_apply_btn"></button>
        </div>
        <p class="hint" id="why-compaction" hidden></p>
        <p class="hint" id="compact-preview-required" data-i18n="app.disabled_preview_required"
          hidden></p>
        <p class="hint" id="compact-write-off" data-i18n="app.disabled_write_off" hidden></p>
        <p class="hint" id="compact-nothing" data-i18n="app.disabled_nothing_to_archive"
          hidden></p>
        <p class="hint" id="compact-output-hint" data-i18n="graph.compaction_hint"></p>
        <div id="compact-output" tabindex="0" role="region" aria-labelledby="compact-title"
          class="mono-box panel" hidden></div>
      </div>
    </section>

    <section id="tab-mcp" class="page">
      <h1 class="headline" tabindex="-1" data-i18n="nav.mcp"></h1>
      <p class="hint" data-i18n="mcp.headline"></p>
      <p id="mcp-assistants-text" hidden></p>
      <div class="card">
        <h2 data-i18n="mcp.setup_title"></h2>
        <div class="grid-2">
          <div>
            <label for="sel-mcp-client" data-i18n="mcp.client_label"></label>
            <select id="sel-mcp-client"></select>
          </div>
          <details>
            <summary data-i18n="mcp.advanced"></summary>
            <label for="sel-mcp-scope" data-i18n="mcp.scope_label"></label>
            <select id="sel-mcp-scope"></select>
          </details>
        </div>
        <label class="row check-row">
          <input type="checkbox" id="chk-mcp-write" />
          <span data-i18n="mcp.enable_write_label"></span>
        </label>
        <p class="hint" id="mcp-write-hint" role="status" hidden></p>
        <div class="row">
          <button type="button" class="btn" id="btn-mcp-write-keep"
            data-i18n="mcp.write_keep_button" hidden></button>
        </div>
        <div class="row">
          <button class="btn btn-primary" id="btn-mcp-configure"
            data-i18n="mcp.configure_button"></button>
        </div>
        <div tabindex="0" role="region" aria-label="" data-i18n-aria="mcp.targets_label"
          id="mcp-targets-box" class="panel"></div>
        <div id="mcp-manual-steps"></div>
      </div>
    </section>

    <section id="tab-history" class="page">
      <h1 class="headline" tabindex="-1" data-i18n="nav.history"></h1>
      <p class="hint" data-i18n="history.headline"></p>
      <div class="card">
        <h2 data-i18n="history.recent_title"></h2>
        <div class="row">
          <button class="btn" id="btn-history-reload"
            data-i18n="history.reload_button"></button>
          <button class="btn" id="btn-audit-export-json"
            data-i18n="history.export_json"></button>
          <button class="btn" id="btn-audit-export-csv"
            data-i18n="history.export_csv"></button>
        </div>
        <p class="hint" id="history-output-hint" data-i18n="history.output_hint"></p>
        <div tabindex="0" role="region" aria-label="" data-i18n-aria="history.output_label"
          id="history-output" class="mono-box panel" hidden></div>
        <div class="row">
          <button type="button" class="btn" id="btn-history-all" aria-label=""
            data-i18n-aria="history.open_inbox" data-i18n="history.open_inbox"></button>
        </div>
      </div>
    </section>

    <section id="tab-inbox" class="page">
      <h1 class="headline" tabindex="-1" data-i18n="nav.inbox"></h1>
      <p class="hint" data-i18n="inbox.headline"></p>
      <div class="card" role="group" aria-label="Inbox filters"
        data-i18n-aria="inbox.filters_label">
        <label class="row check-row">
          <input type="checkbox" id="chk-inbox-unreviewed" aria-label="Unreviewed only"
            data-i18n-aria="inbox.filter_unreviewed" checked />
          <span data-i18n="inbox.filter_unreviewed"></span>
        </label>
        <details id="inbox-filters">
        <summary id="inbox-filters-summary" data-i18n="inbox.filters_more"></summary>
        <datalist id="inbox-tool-options"></datalist>
        <datalist id="inbox-actor-options"></datalist>
        <div class="grid-2">
          <div>
            <label for="inp-inbox-note" data-i18n="inbox.filter_note"></label>
            <input type="text" id="inp-inbox-note" aria-label="Note path filter"
              data-i18n-aria="inbox.filter_note" />
          </div>
          <div>
            <label for="inp-inbox-tool" data-i18n="inbox.filter_tool"></label>
            <input type="text" id="inp-inbox-tool" aria-label="Tool filter"
              list="inbox-tool-options" data-i18n-aria="inbox.filter_tool" />
          </div>
          <div>
            <label for="inp-inbox-actor" data-i18n="inbox.filter_actor"></label>
            <input type="text" id="inp-inbox-actor" aria-label="Actor filter"
              list="inbox-actor-options" data-i18n-aria="inbox.filter_actor" />
          </div>
          <div>
            <label for="sel-inbox-since" data-i18n="inbox.filter_since"></label>
            <select id="sel-inbox-since" aria-label="Period" data-i18n-aria="inbox.filter_since">
              <option value="all" data-i18n="inbox.since_all"></option>
              <option value="24h" data-i18n="inbox.since_24h"></option>
              <option value="7d" data-i18n="inbox.since_7d"></option>
              <option value="30d" data-i18n="inbox.since_30d"></option>
            </select>
          </div>
        </div>
        </details>
        <div class="row">
          <button class="btn" id="btn-inbox-reload" aria-label="Reload the inbox"
            data-i18n-aria="inbox.reload_button" data-i18n="inbox.reload_button"></button>
          <button type="button" class="btn" id="btn-inbox-clear" aria-label=""
            data-i18n-aria="inbox.clear_filters" data-i18n="inbox.clear_filters"></button>
          <span class="hint" id="inbox-summary" role="status"></span>
        </div>
        <p class="hint" id="inbox-writes-hint" data-i18n="inbox.writes_disabled_hint"
          hidden></p>
      </div>
      <div class="grid-2">
        <div class="card">
          <button type="button" class="btn" id="btn-inbox-review-all"
            data-i18n-aria="inbox.review_all_aria" hidden></button>
          <p class="hint" id="inbox-filter-pending" role="status" hidden></p>
          <div id="inbox-list" tabindex="-1" role="group" aria-label="Journaled changes"
            data-i18n-aria="inbox.list_label"></div>
          <button class="btn" id="btn-inbox-more" aria-label="Load more"
            data-i18n-aria="inbox.load_more" data-i18n="inbox.load_more" hidden></button>
        </div>
        <div class="card" id="inbox-detail">
          <div class="row">
            <button type="button" class="btn" id="btn-inbox-back" aria-label=""
              data-i18n-aria="inbox.back_to_list" data-i18n="inbox.back_to_list" hidden></button>
          </div>
          <h2 id="inbox-detail-title" tabindex="-1" data-i18n="inbox.diff_title"></h2>
          <p class="hint" id="inbox-detail-note" role="status" data-i18n="inbox.diff_hint"></p>
          <div class="mono-box diff-box" id="inbox-diff" tabindex="0" role="region"
            aria-label="Change" data-i18n-aria="inbox.diff_title" hidden></div>
          <p class="hint" id="inbox-diff-after" hidden></p>
          <details id="inbox-technical" hidden>
            <summary data-i18n="inbox.technical_detail"></summary>
            <p class="hint" id="inbox-technical-meta"></p>
            <div class="mono-box diff-box" id="inbox-full-diff" tabindex="0" role="region"
              aria-label="" data-i18n-aria="inbox.technical_detail" hidden></div>
          </details>
          <p class="hint" id="why-inbox" hidden></p>
          <div class="row">
            <button class="btn btn-primary" id="btn-inbox-review"
              data-i18n-aria="inbox.mark_reviewed_aria" hidden></button>
            <button class="btn" id="btn-inbox-revert"
              aria-label="Revert this change" data-i18n-aria="inbox.revert_aria"
              data-i18n="inbox.revert_button" hidden></button>
          </div>
          <div class="row">
            <button type="button" class="btn" id="btn-inbox-see-restore" aria-label=""
              data-i18n-aria="inbox.see_restore" data-i18n="inbox.see_restore" hidden></button>
          </div>
          <p class="hint" id="inbox-revert-hint" hidden></p>
          <p class="mono-box" id="inbox-file-path" hidden></p>
          <div class="row">
            <button type="button" class="btn" id="btn-copy-inbox-path" aria-label=""
              data-i18n-aria="inbox.copy_path" data-i18n="inbox.copy_path" hidden></button>
          </div>
        </div>
      </div>
    </section>

    <section id="tab-doctor" class="page">
      <h1 class="headline" tabindex="-1" data-i18n="nav.doctor"></h1>
      <p class="hint" data-i18n="doctor.headline"></p>
      <div class="card">
        <h2 data-i18n="doctor.checks_title"></h2>
        <div class="row">
          <button class="btn btn-primary" id="btn-doctor-run"
            data-i18n="doctor.run_button"></button>
          <span id="doctor-overall-badge" class="badge" role="status"></span>
        </div>
        <div tabindex="0" role="region" aria-label="" data-i18n-aria="doctor.output_label"
          id="doctor-output" class="mono-box panel" aria-live="polite"></div>
        <div id="doctor-checks" hidden></div>
        <p class="hint" id="app-version"></p>
        <p class="hint"><span data-i18n="doctor.update_hint"></span>
          <a class="link" id="releases-link" target="_blank" rel="noopener noreferrer"
            data-i18n="doctor.releases_link"></a></p>
      </div>
      <div class="card">
        <div class="row">
          <h2 id="doctor-stats-title" data-i18n="doctor.stats_title"></h2>
          <button class="btn" id="btn-stats-reload"
            data-i18n="doctor.stats_reload_button"></button>
        </div>
        <div tabindex="0" role="region" aria-labelledby="doctor-stats-title"
          id="doctor-stats-output" class="mono-box panel"></div>
      </div>
    </section>

    <section id="tab-settings" class="page">
      <h1 class="headline" tabindex="-1" data-i18n="nav.settings"></h1>
      <p class="hint" data-i18n="settings.headline"></p>
      <div class="card">
        <h2 data-i18n="settings.vault_title"></h2>
        <div class="row">
          <span class="badge" id="lbl-vault-cfg-status" role="status"></span>
        </div>
        <div tabindex="0" role="region" aria-labelledby="vault-cfg-errors-title"
          id="vault-cfg-errors" class="panel" hidden>
          <h2 id="vault-cfg-errors-title" data-i18n="settings.errors_title"></h2>
          <p data-i18n="settings.errors_intro"></p>
          <details>
            <summary data-i18n="settings.errors_details"></summary>
            <ul class="mono-box" id="vault-cfg-error-list"></ul>
          </details>
        </div>
        <p class="hint" id="vault-cfg-stale" role="status"
          data-i18n="settings.values_not_from_vault" hidden></p>
        <label class="row check-row" id="row-vault-cfg-reset" hidden>
          <input type="checkbox" id="chk-vault-cfg-reset" />
          <span data-i18n="settings.reset_label"></span>
        </label>
        <p class="hint" id="vault-cfg-unreadable" data-i18n="settings.folder_unreadable"
          hidden></p>
        <label for="txt-excluded" data-i18n="settings.excluded_folders_label"></label>
        <textarea id="txt-excluded"
          aria-describedby="excluded-hint err-txt-excluded"></textarea>
        <p class="hint" id="excluded-hint" data-i18n="settings.excluded_folders_hint"></p>
        <p class="field-error" id="err-txt-excluded" hidden></p>
        <label for="txt-archive-tags" data-i18n="settings.archive_tags_label"></label>
        <textarea id="txt-archive-tags"></textarea>
        <label for="sel-durability" data-i18n="settings.durability_label"></label>
        <select id="sel-durability"></select>
        <div class="row" id="row-durability-hint" hidden>
          <p class="hint" id="durability-hint" role="status"></p>
          <button class="btn" data-jump="mcp" data-i18n="mcp.open_page"></button>
        </div>
        <details id="settings-advanced">
          <summary data-i18n="settings.advanced"></summary>
          <label for="txt-query-exp" data-i18n="settings.query_expansion_label"></label>
          <textarea id="txt-query-exp" aria-describedby="err-txt-query-exp"></textarea>
          <p class="field-error" id="err-txt-query-exp" hidden></p>
          <p class="hint" id="lbl-cas-hash-title" data-i18n="settings.cas_hash_label"></p>
          <p><span class="badge" id="lbl-cas-hash" aria-labelledby="lbl-cas-hash-title"></span></p>
        </details>
        <div class="row">
          <button class="btn btn-primary" id="btn-save-vault-cfg"
            data-i18n="settings.save_vault_config_btn"></button>
        </div>
        <p class="hint" id="why-settings" hidden></p>
      </div>
    </section>
  </main>
</div>
<footer class="status-bar">
  <div class="status-text">
    <span id="status-progress" role="status"></span>
    <span id="status-message" role="status" aria-live="polite"></span>
    <span id="status-error" class="status-error" role="alert"></span>
  </div>
  <button class="btn" id="btn-global-refresh" data-i18n="app.refresh"></button>
</footer>
"""

_JS_APP: Final[str] = """
let APP_STATE = null;
// The VAULT.yaml hash and values the Settings view was loaded with: a save sends only
// the fields edited since, and fails with a conflict if the file changed meanwhile.
let VAULT_CFG_BASE = null;
let BUSY = false;
// The panel process no longer answers: said once in a banner until a request succeeds.
let PANEL_STOPPED = false;
// The label of the running action, and whether it has said something of its own.
let ACTION_LABEL = "";
let ACTION_SAID = false;
let PENDING_FOCUS = null;
let CONNECTED_ANNOUNCED = false;
let GRAPH_CACHE = null;
let HISTORY_CACHE = null;
let STATS_CACHE = null;
let SYNC_CACHE = null;
let MIGRATION_CACHE = null;
let MIGRATION_LANG = "";
let MCP_SETUP_CACHE = null;
let MCP_SETUP_LANG = "";
let LAST_SEARCH_REQUEST = null;
let COMPACT_CACHE = null;
let LAST_SEARCH_RES = null;
let SELECTED_SEARCH_INDEX = 0;

function i18nText(dotted) {
  const source = (APP_STATE && APP_STATE.i18n) || FALLBACK_I18N;
  return resolveI18n(source, dotted);
}

function formatText(template, params) {
  return template.replace(/\\{(\\w+)\\}/g, (whole, name) =>
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : whole
  );
}

// The colon belongs to the language: French puts a space before it.
function labelled(key, value) {
  return formatText(i18nText("app.labelled"), { label: i18nText(key), value: value });
}

// "warn" is for an action that worked with a reserve: announced, but not called an error.
function setStatus(text, isError) {
  if (BUSY) ACTION_SAID = true;
  const statusEl = document.getElementById("status-message");
  const errorEl = document.getElementById("status-error");
  const failed = Boolean(isError && errorEl);
  if (errorEl) {
    const warned = isError === "warn";
    errorEl.setAttribute("data-kind", warned ? "warn" : "error");
    errorEl.textContent = failed
      ? formatText(i18nText(warned ? "app.warning_status" : "app.error_status"), { message: text })
      : "";
  }
  if (statusEl) statusEl.textContent = failed ? "" : text;
}

// Moves the message just set to the alert region.
function markStatusAsError() {
  const statusEl = document.getElementById("status-message");
  if (statusEl) setStatus(statusEl.textContent, true);
}

// Requests sent with POST that only read.
const READING_PATHS = ["/api/history", "/api/graph-health", "/api/search"];

// What a request is doing, in words. A migration preview says nothing: a question follows it.
// The one sentence of an action that has its own, in place of the general one.
let SYNC_SENTENCE = "";

function progressText(path, method, body) {
  const data = body || {};
  if (path === "/api/sync" && SYNC_SENTENCE) return SYNC_SENTENCE;
  if (path === "/api/sync") {
    return i18nText(data.rebuild ? "app.progress_rebuild" : "app.progress_sync");
  }
  if (path === "/api/migrate") {
    if (data.preview) return "";
    return i18nText(data.cleanup_only ? "app.progress_cleanup" : "app.progress_migration");
  }
  // The backup button has said its own sentence before the request, and the check of
  // an archive writes its own under the list.
  if (path === "/api/backup" || path === "/api/backup/verify") return "";
  if (path === "/api/backup/destination/check") return i18nText("backups.checking_folder");
  if (path === "/api/backup/destination") return i18nText("backups.saving_folder");
  if (path === "/api/compact-memory" && !data.dry_run) return i18nText("app.progress_compaction");
  if (method === "GET" || READING_PATHS.includes(path)) return i18nText("app.loading");
  return ACTION_LABEL
    ? formatText(i18nText("app.progress_named"), { action: ACTION_LABEL })
    : i18nText("app.progress");
}

// Said when a request leaves, so never while a question is still open or after a Cancel. A
// plain reload that follows the action keeps the sentence of the action itself.
function showProgress(path, method, body) {
  const line = document.getElementById("status-progress");
  const text = progressText(path, method, body);
  if (!line || !text || (method === "GET" && line.textContent)) return;
  if (line.textContent !== text) line.textContent = text;
  // The sentence of an earlier action would read as the answer to this one.
  const said = document.getElementById("status-message");
  if (!ACTION_SAID && said) said.textContent = "";
}

// The notice of the banner: a panel that no longer answers, or a window left from an
// earlier one, which the panel now running refuses.
let STOPPED_KEY = "app.panel_stopped";

function showPanelStopped(key) {
  PANEL_STOPPED = true;
  STOPPED_KEY = key || "app.panel_stopped";
  // The retry buttons leave by this mark: nothing asked from this window can succeed.
  document.body.setAttribute("data-stopped", "");
  const banner = document.getElementById("stopped-banner");
  if (!banner) return;
  const notice = i18nText(STOPPED_KEY);
  if (banner.textContent !== notice) banner.textContent = notice;
  banner.hidden = false;
  setBadge(document.getElementById("home-status-badge"), "error",
    i18nText("app.disconnected"));
  // The sentence of the last state would read as the present one.
  const verdict = document.getElementById("home-verdict");
  if (verdict) verdict.textContent = i18nText("home.verdict_stopped");
  // No step can be taken from here: none is highlighted.
  showNextStep("");
  document.getElementById("home-cta-retry").hidden = true;
  ["btn-backup-run", "btn-backup-accept", "btn-backup-choose"].forEach((id) => {
    document.getElementById(id).className = "btn";
  });
  document.getElementById("home-restart").hidden = true;
  // "Up to date" was true of the last answer, not of now.
  setBadge(document.getElementById("backup-badge"), "info", "");
  // A count and ticks of earlier would read as known now. A late answer is dropped too.
  REVIEW_REQUEST += 1;
  REVIEW_COUNT = null;
  renderReviewCount();
  HOME_GUIDE_STEPS.forEach((step) => {
    const tick = document.getElementById("home-step" + step + "-state");
    if (!tick) return;
    tick.textContent = "";
    tick.className = "list-meta";
  });
}

function hidePanelStopped() {
  PANEL_STOPPED = false;
  document.body.removeAttribute("data-stopped");
  const banner = document.getElementById("stopped-banner");
  if (banner) banner.hidden = true;
  if (DIAGNOSIS_OLD) {
    DIAGNOSIS_OLD = false;
    outdateDiagnosis();
  }
  if (!APP_STATE) return;
  renderBackup(APP_STATE.backup, APP_STATE.read_only);
  renderHome(APP_STATE);
}

const HOME_GUIDE_STEPS = [1, 2, 3, 4];

// "quiet" is for a request nobody asked for: its failure stays out of the status bar, but a
// panel that no longer answers is still said in the banner.
async function apiCall(path, method = "GET", body = null, quiet = false) {
  const headers = { "X-Datacron-Token": SESSION_TOKEN };
  if (body !== null) headers["Content-Type"] = "application/json";
  if (BUSY && !quiet) showProgress(path, method, body);
  let res = null;
  let rawText = "";
  try {
    res = await fetch(path, {
      method,
      headers,
      body: body !== null ? JSON.stringify(body) : null
    });
    rawText = await res.text();
  } catch (networkErr) {
    showPanelStopped();
    if (quiet) throw networkErr;
    throw new Error(i18nText("app.no_answer"));
  }
  // A 403 can be another panel on the same port refusing this page: the notice stays.
  if (PANEL_STOPPED && res.status !== 403) hidePanelStopped();
  let data = {};
  if (rawText) {
    try {
      data = JSON.parse(rawText);
    } catch (_parseErr) {
      data = { error: rawText.slice(0, 200) };
    }
  }
  if (res.status === 403 && data && data.code === "invalid_token") {
    showPanelStopped("app.old_window");
  }
  if (!res.ok) {
    const fallbackErr = ("HTTP " + res.status + " " + (res.statusText || "")).trim();
    const failure = new Error((data && data.error) || fallbackErr);
    failure.status = res.status;
    failure.payload = data;
    failure.code = data && data.code;
    failure.field = data && data.field;
    // The server wrote or restored the profile before refusing: follow its hash, or the
    // next save of this page is taken for a conflict.
    if (data && data.profile_hash && APP_STATE && APP_STATE.profile_snapshot) {
      APP_STATE.profile_snapshot.content_hash = data.profile_hash;
    }
    throw failure;
  }
  return data;
}

// Controls the server refuses while read-only mode (settings or policy) is active, each one
// matching a read-only gate in api.py or inbox.py. MCP Configure, language, compaction
// Preview, search, graph, history, doctor and stats stay available.
const READ_ONLY_LOCKED_IDS = [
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
  "btn-inbox-review-all"
];
// The buttons that would read or change the archives while a check reads one of them.
let BACKUP_CHECKING = false;
const BACKUP_CHECK_LOCKED_IDS = [
  "btn-backup-verify",
  "btn-backup-run",
  "btn-backup-list",
  "btn-backup-list-refresh",
  "btn-backup-accept",
  "btn-backup-choose",
  "btn-backup-dest-check",
  "btn-backup-dest-save"
];
// The check buttons of the rows now drawn, locked as the other check button is.
let ROW_CHECKS = [];
// The form of a preview that found nothing to archive: there is nothing to write.
let COMPACT_EMPTY = null;
// Set by the inbox while a typed filter is not applied.
let FILTERS_PENDING = false;
// Controls the server refuses, or that would show or write what cannot be read, while a vault
// folder is gone. Saving the folders stays open: it is the way to correct the path.
const FOLDER_LOCKED_IDS = [
  "btn-sync-inc",
  "btn-sync-rebuild",
  "home-cta-sync",
  "btn-migrate-dual",
  "btn-cleanup-only",
  "btn-compact-apply",
  "btn-backup-run",
  "btn-save-vault-cfg",
  "btn-mcp-configure"
];
// Lists whose value could not be saved while a folder is gone: locked like the buttons.
const FOLDER_LOCKED_CHOICES = ["sel-durability"];
// An index update takes the saved folders: it is locked while the fields show others.
const UNSAVED_LOCKED_IDS = ["btn-sync-inc", "btn-sync-rebuild"];
const PATH_INPUT_IDS = ["inp-vault", "inp-mem-vault", "inp-extra-vaults"];
const UNSAVED_REASON_KEY = "app.disabled_unsaved";
const POLICY_BANNER_ID = "policy-banner";
const FOLDER_BANNER_ID = "folder-banner";
const FOLDER_MISSING_REASON_KEY = "app.disabled_folder_missing";
const READ_ONLY_REASON_KEY = "app.disabled_read_only";
// Where the way out of read-only mode is written, each beside the buttons it locks.
const READ_ONLY_WHY_IDS = [
  "banner-read-only-way", "why-home", "why-backup", "why-backup-verify", "why-vaults",
  "why-migrate", "why-compaction", "why-inbox", "why-settings", "why-emergency",
  "why-restore"
];
const PREVIEW_REQUIRED_REASON_KEY = "app.disabled_preview_required";
const BACKSLASH = "\\\\";
// The saved vaults and the days a compaction preview ran with; Apply stays locked until they
// match again.
let COMPACT_PREVIEW = null;
const DRIVE_ROOT_PATTERN = /^[a-z]:[/]$/i;

// Paths typed in the form are compared without separator, trailing slash or drive-letter case
// differences.
function normalizeVaultPath(raw) {
  let path = String(raw || "").trim().split(BACKSLASH).join("/");
  while (path.length > 1 && path.endsWith("/") && !DRIVE_ROOT_PATTERN.test(path)) {
    path = path.slice(0, -1);
  }
  return /^[a-z]:/i.test(path) ? path.toLowerCase() : path;
}

// One key for two spellings of the same folders, one per line, "name=path" or a path.
function pathLines(text) {
  return String(text || "").split("\\n").map((line) => {
    const cut = line.indexOf("=");
    return cut < 0 ? normalizeVaultPath(line)
      : line.slice(0, cut).trim() + "=" + normalizeVaultPath(line.slice(cut + 1));
  }).filter(Boolean).join("\\n");
}

// Fails open on purpose: without a remembered value nothing is known to be unsaved.
function pathsUnsaved() {
  return PATH_INPUT_IDS.some((id) => {
    const el = document.getElementById(id);
    if (!el || !el.dataset || el.dataset.serverValue === undefined) return false;
    return pathLines(el.value) !== pathLines(el.dataset.serverValue);
  });
}

function compactionDays() {
  const input = document.getElementById("inp-compact-days");
  if (!input) return NaN;
  return parseInt(input.value || input.defaultValue, 10);
}

// The server compacts the saved profile, so the key holds the saved vault and memory vault;
// only the days come from the form.
function compactionFormKey() {
  const st = APP_STATE || {};
  const profile = (st.profile_snapshot && st.profile_snapshot.profile) || {};
  const memoryRoot = (st.readiness && st.readiness.memory_root) || "";
  return [
    normalizeVaultPath(profile.vault_path),
    normalizeVaultPath(memoryRoot),
    String(compactionDays())
  ].join("|");
}

function forgetCompactionPreview() {
  COMPACT_PREVIEW = null;
}

// Fails open on purpose: a page without the compaction form has no Apply button to gate.
function compactionPreviewMissing() {
  if (!document.getElementById("inp-compact-days")) return false;
  return COMPACT_PREVIEW !== compactionFormKey();
}

// A new preview starts from nothing, so a failed one never keeps the key of an earlier one.
async function runCompactionPreview() {
  forgetCompactionPreview();
  const previewKey = compactionFormKey();
  const out = await apiCall("/api/compact-memory", "POST", {
    older_than_days: compactionDays(),
    dry_run: true
  });
  renderCompaction(out);
  COMPACT_PREVIEW = previewKey;
  const found = (out.candidate_journals || []).length;
  COMPACT_EMPTY = out.dry_run && Array.isArray(out.candidate_journals) && !found
    ? previewKey : null;
  focusAfterAction(document.getElementById("compact-output"));
  setStatus(pluralText("graph.compaction_preview_done", found, {}));
}

// Any confirmed Apply attempt consumes the preview, whether the request succeeds or fails.
async function runCompactionApply() {
  if (compactionPreviewMissing()) return;
  if (!window.confirm(i18nText("graph.compaction_apply_confirm"))) return;
  forgetCompactionPreview();
  const out = await apiCall("/api/compact-memory", "POST", {
    older_than_days: compactionDays(),
    dry_run: false
  });
  await refreshState();
  renderCompaction(out);
  focusAfterAction(document.getElementById("compact-output"));
  // A skipped month or note means the run did only part of what the preview offered.
  const count = out.compacted_count || 0;
  const skipped = out.skipped_notes || [];
  // A digest can be listed with every note archived: no note was left aside then.
  const digests = new Set((out.digests_planned || []).map((digest) => digest.digest_rel_path));
  let said;
  if (!skipped.length) {
    said = pluralText("graph.compaction_apply_done", count, {});
  } else if (skipped.every((entry) => digests.has(entry.rel_path))) {
    said = pluralText("graph.compaction_apply_check", count, {});
  } else {
    said = pluralText("graph.compaction_apply_partial", count, {});
  }
  if (out.index_behind) {
    setStatus(said + " " + i18nText("graph.compaction_index_behind"), "warn");
  } else {
    setStatus(said);
  }
}

function wireCompactionInputs() {
  ["inp-vault", "inp-mem-vault", "inp-compact-days"].forEach((inputId) => {
    document.getElementById(inputId).addEventListener("input", refreshActionAvailability);
  });
}

function serverGates() {
  const st = APP_STATE || {};
  const policy = st.policy || {};
  return {
    readOnly: Boolean(st.read_only),
    readOnlySource: st.read_only_source || "none",
    policyActive: Boolean(policy.active),
    ineffectiveReadOnly: st.ineffective_read_only || "",
    strictDurability: Boolean(policy.require_strict_durability),
    profileWrite: st.profile_write_enabled !== false,
    folderMissing: Boolean(st.readiness && st.readiness.folder_missing),
    previewMissing: compactionPreviewMissing(),
    nothingToArchive: COMPACT_EMPTY !== null && COMPACT_EMPTY === compactionFormKey(),
    filtersPending: FILTERS_PENDING,
    pathsUnsaved: pathsUnsaved()
  };
}

function lockReasonKey(id, gates) {
  if (gates.readOnly && READ_ONLY_LOCKED_IDS.includes(id)) return READ_ONLY_REASON_KEY;
  if (BACKUP_CHECKING && BACKUP_CHECK_LOCKED_IDS.includes(id)) return "app.disabled_checking";
  if (gates.folderMissing &&
      (FOLDER_LOCKED_IDS.includes(id) || FOLDER_LOCKED_CHOICES.includes(id))) {
    return FOLDER_MISSING_REASON_KEY;
  }
  if (gates.pathsUnsaved && UNSAVED_LOCKED_IDS.includes(id)) return UNSAVED_REASON_KEY;
  if (id === "btn-inbox-review-all" && gates.filtersPending) return "app.disabled_filter_pending";
  if (id === "btn-compact-apply" && !gates.profileWrite) return "app.disabled_write_off";
  if (id === "btn-compact-apply" && gates.nothingToArchive) {
    return "app.disabled_nothing_to_archive";
  }
  if (id === "btn-compact-apply" && gates.previewMissing) return PREVIEW_REQUIRED_REASON_KEY;
  return "";
}

// Explains a locked control: the title always, the banner reference only when the banner
// itself states the reason (it is hidden for the write-off reason).
function setLockExplanation(el, reasonKey) {
  el.title = i18nText(reasonKey);
  const hintId = el.id === "btn-compact-apply" ? showLockHint(reasonKey) : "";
  if (hintId) {
    el.setAttribute("aria-describedby", hintId);
  } else if (reasonKey === READ_ONLY_REASON_KEY) {
    el.setAttribute("aria-describedby", POLICY_BANNER_ID);
  } else if (reasonKey === FOLDER_MISSING_REASON_KEY) {
    el.setAttribute("aria-describedby", FOLDER_BANNER_ID);
  } else {
    el.removeAttribute("aria-describedby");
  }
}

function clearLockExplanation(el) {
  el.removeAttribute("title");
  el.removeAttribute("aria-describedby");
  // A description the page had given the control comes back with it.
  if (el.dataset && el.dataset.describedBy) {
    el.setAttribute("aria-describedby", el.dataset.describedBy);
  }
  if (el.id === "btn-compact-apply") showLockHint("");
}

// The reasons with no banner are written under the compaction buttons: a tooltip is out
// of reach of a keyboard or a finger. Returns the id of the sentence now shown, if any.
function showLockHint(reasonKey) {
  const ids = {
    [PREVIEW_REQUIRED_REASON_KEY]: "compact-preview-required",
    "app.disabled_write_off": "compact-write-off",
    "app.disabled_nothing_to_archive": "compact-nothing"
  };
  Object.values(ids).forEach((id) => {
    const hint = document.getElementById(id);
    if (hint) hint.hidden = id !== ids[reasonKey];
  });
  return ids[reasonKey] || "";
}

function applyRowCheckLocks(gates) {
  ROW_CHECKS.forEach((el) => applyControlLock("btn-backup-verify", gates, el));
}

function applyControlLock(id, gates, el = document.getElementById(id)) {
  if (!el) return;
  const reasonKey = lockReasonKey(id, gates);
  if (reasonKey) {
    el.dataset.locked = "1";
    setLockExplanation(el, reasonKey);
    if (!BUSY) el.disabled = true;
  } else if (el.dataset.locked) {
    delete el.dataset.locked;
    clearLockExplanation(el);
    if (!BUSY && id !== "btn-save-vault-cfg") el.disabled = false;
  }
}

function applyBanner(gates) {
  const banner = document.getElementById(POLICY_BANNER_ID);
  if (!banner) return;
  const bySettings = gates.readOnly && gates.readOnlySource !== "policy";
  const byPolicy = gates.readOnly && gates.readOnlySource === "policy";
  document.getElementById("banner-read-only-settings").hidden = !bySettings;
  document.getElementById("banner-read-only-policy").hidden = !byPolicy;
  document.getElementById("banner-policy-active").hidden = !gates.policyActive;
  const ineffective = document.getElementById("banner-read-only-ineffective");
  if (ineffective) {
    ineffective.hidden = !gates.ineffectiveReadOnly;
    ineffective.textContent = gates.ineffectiveReadOnly
      ? formatText(i18nText("app.banner_read_only_ineffective"),
        { path: gates.ineffectiveReadOnly })
      : "";
  }
  // A missing folder locks Configure too: nothing then says that it stays available.
  const configure = document.getElementById("banner-read-only-configure");
  if (configure) configure.hidden = !gates.readOnly || gates.folderMissing;
  banner.hidden = !(gates.readOnly || gates.policyActive || gates.ineffectiveReadOnly);
  // The one sentence, the same everywhere, on where read-only mode was set and what to do.
  const way = gates.readOnly ? i18nText(gates.readOnlySource === "policy"
    ? "app.read_only_way_policy" : "app.read_only_way_settings") : "";
  READ_ONLY_WHY_IDS.forEach((id) => {
    const line = document.getElementById(id);
    if (!line) return;
    line.textContent = way;
    line.hidden = !way;
  });
}

function readOnlyWay() {
  const why = document.getElementById("banner-read-only-way");
  return why.textContent;
}

// Until the person touches the write box, it shows what the entries of this vault allow and
// a configuration keeps the right of each one. A touched box is a choice for all of them.
let WRITE_TOUCHED = false;
// Set when another choice of assistants dropped a touch, so the line under the box says it.
let WRITE_DROPPED = false;

function writeBoxState(targets) {
  const client = document.getElementById("sel-mcp-client").value;
  const one = Boolean(client) && client !== "all";
  const values = (targets || [])
    .filter((target) => target.registration === "registered_this_vault" &&
      (!one || target.client_id === client))
    .map((target) => target.write);
  let hint = "";
  if (values.some((value) => value !== true && value !== false)) {
    hint = "mcp.write_unknown_hint";
  } else if (values.includes(true) && values.includes(false)) {
    hint = one ? "mcp.write_mixed_one_hint" : "mcp.write_mixed_hint";
  }
  // Unticking removes the key of an entry, so a permission of the whole computer then applies.
  if (hint && machineGrantsWrite()) hint += "_machine";
  return { checked: values.length > 0 && values.every((value) => value === true), hint: hint };
}

// Under the box: what a touched box will do, or why an untouched one needs attention.
function writeHintKey(shown) {
  if (serverGates().readOnly) return "";
  if (WRITE_TOUCHED) {
    if (document.getElementById("chk-mcp-write").checked) return "mcp.write_touched_on";
    return machineGrantsWrite() ? "mcp.write_touched_off_machine" : "mcp.write_touched_off";
  }
  const profile = APP_STATE && APP_STATE.profile_snapshot && APP_STATE.profile_snapshot.profile;
  // The box shows the entries; undo in the inbox follows the profile.
  if (shown.checked && profile && profile.enable_write === false) return "mcp.write_undo_off_hint";
  return shown.hint;
}

// An untouched box can be ticked from the whole computer while the vault folder would get an
// entry that can only read: the way to change that is not obvious.
function folderReadsHint() {
  if (WRITE_TOUCHED || serverGates().readOnly || machineGrantsWrite()) return "";
  const client = document.getElementById("sel-mcp-client").value;
  const readers = folderReaders(client, document.getElementById("sel-mcp-scope").value);
  if (!readers.length) return "";
  const way = document.getElementById("chk-mcp-write").checked
    ? "mcp.write_folder_reads_untick" : "mcp.write_folder_reads_tick";
  // The box is one choice for every chosen assistant, not only for those named here.
  const reach = client === "all" ? i18nText("mcp.write_folder_reads_all") : "";
  return [namedSentence("mcp.confirm_folder_reads", readers), i18nText(way), reach]
    .filter(Boolean).join(" ");
}

function renderWriteHint(shown) {
  const hint = document.getElementById("mcp-write-hint");
  const key = writeHintKey(shown);
  const reads = folderReadsHint();
  // "Nothing changes unless you touch this box" would contradict the sentence about the folder.
  const stated = key && !(reads && key === shown.hint) ? i18nText(key) : "";
  const content = [WRITE_DROPPED ? i18nText("mcp.write_touch_dropped") : "", stated, reads]
    .filter(Boolean).join(" ");
  if (hint.textContent !== content) hint.textContent = content;
  hint.hidden = !content;
  document.getElementById("btn-mcp-write-keep").hidden = !WRITE_TOUCHED;
}

function renderWriteBox(targets) {
  const shown = writeBoxState(targets);
  if (!WRITE_TOUCHED) {
    document.getElementById("chk-mcp-write").checked = !serverGates().readOnly && shown.checked;
  }
  renderWriteHint(shown);
}

// A choice made while the box showed one assistant is not a choice for another.
function onClientChanged() {
  WRITE_DROPPED = WRITE_TOUCHED;
  WRITE_TOUCHED = false;
  renderWriteBox(APP_STATE && APP_STATE.mcp_targets);
}

function onWriteBoxChanged() {
  WRITE_DROPPED = false;
  WRITE_TOUCHED = true;
  renderWriteBox(APP_STATE && APP_STATE.mcp_targets);
}

function keepEachRight() {
  WRITE_TOUCHED = false;
  renderWriteBox(APP_STATE && APP_STATE.mcp_targets);
  // The button has just hidden itself: the focus goes back to the box it was about.
  document.getElementById("chk-mcp-write").focus();
}

function joinNames(targets) {
  return new Intl.ListFormat(document.documentElement.lang || "en", {
    style: "long", type: "conjunction"
  }).format(assistantNames(targets).sort());
}

// One sentence about the assistants it names, or nothing when it names none.
function namedSentence(key, targets) {
  return targets.length ? formatText(i18nText(key), { names: joinNames(targets) }) : "";
}

function policyLimitsWrites() {
  const policy = (APP_STATE && APP_STATE.policy) || {};
  return Boolean((policy.allowed_write_roots || []).length);
}

function machineGrantsWrite() {
  return Boolean(APP_STATE && APP_STATE.machine_write);
}

// An assistant with no entry of its own can only read, unless the computer says otherwise.
function newEntrySentence() {
  return machineGrantsWrite()
    ? machineSentence("mcp.confirm_machine_keep") : i18nText("mcp.confirm_new_reads");
}

// The steps of Windows lead to the variables of the account: they are given only when the
// variable is there.
function machineSentence(key) {
  return i18nText(APP_STATE && APP_STATE.machine_write_in_account ? key : key + "_other");
}

const NO_ENTRY_REGISTRATIONS = ["not_registered", "no_config_file"];

// Setup gives a new entry of the vault folder no write folders, and it overrides the entry of
// the whole computer there: these assistants lose writing in that folder.
function folderReaders(client, scope) {
  if (scope === "user") return [];
  const rows = (APP_STATE && APP_STATE.mcp_targets) || [];
  return rows.filter((target) => (client === "all" || target.client_id === client) &&
    target.scope === "project" && NO_ENTRY_REGISTRATIONS.includes(target.registration) &&
    rows.some((other) => other.client_id === target.client_id && other.scope === "user" &&
      other.same_vault && other.write === true));
}

// One sentence for each assistant that loses writing in one place and keeps it in another:
// naming it in both lists would not say what the click does.
function splitSentences(losers) {
  const rows = (APP_STATE && APP_STATE.mcp_targets) || [];
  const places = (entries) => entries.map((entry) => i18nText("mcp.place_" + entry.scope))
    .join(", ");
  const lines = new Map();
  losers.forEach((loser) => {
    const kept = rows.filter((row) => row.client_id === loser.client_id &&
      row.write === true && row.same_vault);
    if (!kept.length) return;
    lines.set(loser.client_id, formatText(i18nText("mcp.confirm_keep_split"), {
      name: loser.display_name,
      kept: places(kept),
      lost: places(losers.filter((other) => other.client_id === loser.client_id))
    }));
  });
  return lines;
}

// What a configuration that keeps each right does, from what the entries hold today.
function keptRightSentences(targets, readers) {
  const named = (target) => target.registration !== "not_registered" &&
    target.registration !== "no_config_file" && target.registration !== "unreadable";
  const losers = targets.filter((target) => target.write === true && !target.same_vault);
  const narrowed = new Set(readers.map((target) => target.client_id));
  const split = splitSentences(losers);
  const lost = namedSentence("mcp.confirm_keep_lose",
    losers.filter((target) => !split.has(target.client_id)));
  // A loss comes first: "does not change" would be false beside it.
  let head = [i18nText("mcp.confirm_keep")];
  if (readers.length) {
    // A permission of the whole computer may still let them write: the last line says it.
    head = [lost, ...split.values(),
      machineGrantsWrite() ? "" : namedSentence("mcp.confirm_folder_reads", readers)];
  } else if (losers.length) {
    head = [lost, ...split.values(), i18nText("mcp.confirm_keep_others")];
  }
  return head.concat([
    namedSentence("mcp.confirm_keep_writers", targets.filter((target) =>
      target.write === true && target.same_vault && !narrowed.has(target.client_id) &&
      !split.has(target.client_id))),
    namedSentence("mcp.confirm_keep_unknown",
      targets.filter((target) => named(target) && target.write === null)),
    newEntrySentence()
  ]);
}

// The entries of the vault folder that name another folder: a configuration of the whole
// computer leaves them as they are, so the question says it and gives the way out.
function folderElsewhereSentence(client, scope, key) {
  if (scope !== "user") return "";
  const elsewhere = ((APP_STATE && APP_STATE.mcp_targets) || []).filter((target) =>
    (client === "all" || target.client_id === client) && target.scope === "project" &&
    target.registration === "registered_other_vault" && !target.same_vault);
  // Choosing the folder for every assistant would also create entries that can only read.
  const several = assistantNames(elsewhere).length > 1 ? "_several" : "";
  return elsewhere.length ? formatText(i18nText(key + several), {
    names: joinNames(elsewhere),
    choice: translateChoice("scope", "project"),
    section: i18nText("mcp.advanced"),
    page: i18nText("nav.mcp"),
    button: i18nText("mcp.configure_button")
  }) : "";
}

// Which settings files of the vault folder are new and which are only updated. An assistant
// with no row for that folder has no settings file for a single one. `unread` says that the
// rows are not those of this vault, typed and not saved: files may then be added.
function folderFileSentences(rows, unread) {
  const folder = rows.filter((target) => target.scope === "project");
  const added = unread || folder.some((target) => target.registration === "no_config_file");
  const updated = folder.filter((target) =>
    target.registration !== "no_config_file" && target.registration !== "unreadable");
  return [added ? i18nText("mcp.confirm_project_files") : "",
    namedSentence("mcp.confirm_folder_updated", updated)].filter(Boolean);
}

// What the question of a migration adds: the folder it creates and who can write after it.
function migrationSentences(reconfigure, memory, memoryMissing) {
  const lines = [memoryMissing
    ? formatText(i18nText("vaults.migrate_confirm_creates"), { path: memory }) : ""];
  if (reconfigure) {
    const targets = affectedTargets();
    const scope = document.getElementById("sel-migrate-scope").value;
    // Under the computer's permission only an entry with write folders of its own is blocked.
    let generic = (scope === "user" ? "vaults.migrate_confirm_rights_generic"
      : "vaults.migrate_confirm_rights_generic_folder") +
      (machineGrantsWrite() ? "_machine" : "");
    // Both places are written: the sentence that names the vault folder alone would not do.
    if (scope === "both") {
      generic = "vaults.migrate_confirm_rights_generic_both" +
        (machineGrantsWrite() ? "_machine" : "");
    }
    lines.push(...(targets.length ? keptRightSentences(targets, folderReaders("all", scope))
      : [i18nText(generic), newEntrySentence()]));
    if (scope !== "user") lines.push(...folderFileSentences(targets, !savedVaultTyped()));
    // The rows of the state are those of the saved vault: none when another one is typed.
    if (targets.length) {
      lines.push(folderElsewhereSentence(
        "all", scope, "mcp.folder_elsewhere_after_migration"));
    }
  }
  return lines.filter(Boolean);
}

// Built from the request that will be sent, never from the box alone. `others` are the
// entries of the chosen assistants that the request does not write.
function writeSentences(targets, body, others, readers) {
  const writers = targets.filter((target) => target.write === true);
  if (serverGates().readOnly) {
    return [i18nText("mcp.confirm_read_only"), namedSentence("mcp.confirm_lose", writers)];
  }
  if (body.keep_write) return keptRightSentences(targets, readers);
  if (body.enable_write) {
    return [i18nText("mcp.configure_confirm_write"),
      namedSentence("mcp.confirm_gain", targets.filter((target) => target.write !== true)),
      namedSentence("mcp.confirm_lift_read_only", targets.filter((target) => target.read_only)),
      policyLimitsWrites() ? i18nText("mcp.confirm_policy_roots") : ""];
  }
  // Without the computer's permission the losers are named. With it, an entry loses its own
  // folders, and one that was blocked by an empty value is no longer blocked.
  const rights = machineGrantsWrite()
    ? [namedSentence("mcp.confirm_lose_own_folders", writers),
      machineSentence("mcp.confirm_machine_refuse"),
      namedSentence("mcp.confirm_machine_gain",
        targets.filter((target) => target.write === false && !target.read_only))]
    : [namedSentence("mcp.confirm_lose", writers)];
  return [i18nText("mcp.configure_confirm_no_write"),
    ...rights,
    namedSentence("mcp.confirm_other_writers",
      others.filter((target) => target.write === true && target.same_vault)),
    i18nText("mcp.confirm_undo_lost")];
}

// The rows a configuration writes: the chosen assistants in the chosen scope and, when it
// covers the whole computer, their entries of this vault in its folder.
function chosenTargets(client, scope) {
  return ((APP_STATE && APP_STATE.mcp_targets) || []).filter((target) =>
    (client === "all" || target.client_id === client) &&
    (scope === "both" || target.scope === scope || (scope === "user" && target.same_vault)));
}

function configureConfirmText(client, scope, body) {
  const intro = formatText(i18nText("mcp.configure_confirm"), {
    client: client === "all" ? i18nText("mcp.all_inline") : translateChoice("client", client),
    scope: translateChoice("scope", scope)
  });
  const rows = chosenTargets(client, scope);
  const others = ((APP_STATE && APP_STATE.mcp_targets) || []).filter((target) =>
    (client === "all" || target.client_id === client) && !rows.includes(target));
  const files = scope === "user"
    ? [namedSentence("mcp.confirm_also_folder", rows.filter((target) => target.scope !== scope))]
    : folderFileSentences(rows);
  const elsewhere = folderElsewhereSentence(client, scope, "mcp.folder_elsewhere");
  const readers = folderReaders(client, scope);
  return [intro].concat(writeSentences(rows, body, others, readers), files, [elsewhere])
    .filter(Boolean).join("\\n\\n");
}

// Some assistants keep no settings file inside a folder: for those alone, the folder scope
// writes nothing, and no question is worth asking.
function folderlessTargets(client, scope) {
  if (scope !== "project") return [];
  const mine = ((APP_STATE && APP_STATE.mcp_targets) || []).filter((target) =>
    client === "all" || target.client_id === client);
  return mine.some((target) => target.scope === "project") ? [] : mine;
}

async function runMcpSetup() {
  // Said before any question: the server refuses without a vault, whatever is answered.
  if (noVault()) {
    MCP_SETUP_CACHE = null;
    sayChooseFolder(document.getElementById("mcp-targets-box"));
    setStatus(i18nText("app.choose_folder_first"), "warn");
    return;
  }
  const client = document.getElementById("sel-mcp-client").value;
  const scope = document.getElementById("sel-mcp-scope").value;
  const folderless = folderlessTargets(client, scope);
  if (folderless.length) {
    setStatus(formatText(i18nText("mcp.configure_none_folder"), {
      names: joinNames(folderless), section: i18nText("mcp.advanced"),
      choice: translateChoice("scope", "user")
    }), true);
    return;
  }
  const body = { client: client, install_scope: scope };
  if (WRITE_TOUCHED && !serverGates().readOnly) {
    body.enable_write = document.getElementById("chk-mcp-write").checked;
  } else {
    body.keep_write = true;
  }
  if (!window.confirm(configureConfirmText(client, scope, body))) return;
  WRITE_DROPPED = false;
  const out = await apiCall("/api/mcp-setup", "POST", body);
  const rows = out.installed || [];
  RESTART_PENDING = Array.from(new Set(RESTART_PENDING.concat(
    assistantNames(rows.filter((row) => row.installed)))));
  // A run that did not write everything keeps the choice, for the retry.
  if (rows.length && rows.every((row) => row.installed)) WRITE_TOUCHED = false;
  try {
    await refreshState();
  } finally {
    renderMcpSetup(out);
  }
  announceMcpSetup(out, client, scope);
}

function applyWriteCheckbox(gates) {
  const chk = document.getElementById("chk-mcp-write");
  if (!chk) return;
  if (gates.readOnly) {
    chk.checked = false;
    WRITE_TOUCHED = false;
    // Nothing is left to undo, and the line under the box spoke of the touched one.
    ["btn-mcp-write-keep", "mcp-write-hint"].forEach((id) => {
      const stale = document.getElementById(id);
      if (stale) stale.hidden = true;
    });
    chk.dataset.locked = "1";
    setLockExplanation(chk, READ_ONLY_REASON_KEY);
  } else if (chk.dataset.locked) {
    delete chk.dataset.locked;
    clearLockExplanation(chk);
  }
  chk.disabled = gates.readOnly;
}

function applyDurabilityLocks(gates) {
  const sel = document.getElementById("sel-durability");
  if (!sel) return;
  const template = i18nText("app.locked_by_policy");
  Array.from(sel.options).forEach((opt) => {
    const locked = gates.strictDurability && opt.value !== "strict";
    const label = translateChoice("durability", opt.value);
    opt.disabled = locked;
    opt.textContent = locked ? formatText(template, { label }) : label;
  });
  const chosen = sel.options[sel.selectedIndex];
  if (gates.strictDurability && chosen && chosen.disabled) sel.value = "strict";
}

// The one place that turns the server gates into disabled controls. runAction re-enables every
// button when it finishes, so it is called again from refreshActionAvailability and renderState.
function applyServerGates() {
  const gates = serverGates();
  applyBanner(gates);
  FOLDER_LOCKED_CHOICES.forEach((id) => applyControlLock(id, gates));
  new Set(READ_ONLY_LOCKED_IDS.concat(FOLDER_LOCKED_IDS, BACKUP_CHECK_LOCKED_IDS))
    .forEach((id) => applyControlLock(id, gates));
  applyRowCheckLocks(gates);
  applyWriteCheckbox(gates);
  applyDurabilityLocks(gates);
  const unsaved = document.getElementById("topology-unsaved");
  if (unsaved) unsaved.hidden = !gates.pathsUnsaved;
}

function refreshActionAvailability() {
  applyServerGates();
  updateVaultCfgSaveState();
}

// A .btn is disabled while an action runs, so focus aimed at one is deferred to runAction's
// finally block, after the buttons are enabled again.
function focusAfterAction(el) {
  PENDING_FOCUS = el;
}

// Input of each field a refusal can name.
const FIELD_INPUTS = {
  vault_path: "inp-vault",
  memory_vault_path: "inp-mem-vault",
  extra_read_vaults: "inp-extra-vaults",
  excluded_folders: "txt-excluded",
  query_expansion: "txt-query-exp",
  destination: "inp-backup-dest",
  uploads: "rad-backup-uploads-yes",
  accept: "chk-backup-yes"
};

function setFieldError(inputId, text) {
  const input = inputId ? document.getElementById(inputId) : null;
  const box = input ? document.getElementById("err-" + inputId) : null;
  if (!box) return;
  input.setAttribute("aria-invalid", "true");
  // A field of a closed block cannot take the focus either.
  const block = input.closest ? input.closest("details") : null;
  if (block) block.open = true;
  box.textContent = text;
  box.hidden = false;
  // A field of a page that is not shown cannot take the focus.
  const page = input.closest ? input.closest(".page") : null;
  if (!page || page.classList.contains("active")) focusAfterAction(input);
}

function clearFieldError(inputId) {
  const input = document.getElementById(inputId);
  const box = document.getElementById("err-" + inputId);
  if (!input || !box) return;
  input.removeAttribute("aria-invalid");
  box.textContent = "";
  box.hidden = true;
}

function clearFieldErrors() {
  Object.values(FIELD_INPUTS).forEach(clearFieldError);
}

function isFocusable(el) {
  return Boolean(el && el.isConnected && !el.disabled && !el.hidden);
}

// Whether the page says now that the index is damaged. An old state says nothing of now.
function shownDamage() {
  const stats = ((APP_STATE && APP_STATE.readiness) || {}).index_stats || {};
  return !STATE_OLD && stats.problem === "damaged";
}

// A read for a refusal or a diagnosis is not the result of an action: what earlier ones left
// on the page stays, as do typed fields. A failed read stays quiet: what called for it
// matters more.
async function readStateAgain() {
  const vault = LAST_VAULT_KEY;
  const configured = MCP_SETUP_CACHE;
  const backup = document.getElementById("backup-result");
  const said = backup.textContent;
  const reset = vaultCfgResetRequested();
  const hash = reset ? APP_STATE.vault_config_snapshot.content_hash : null;
  try {
    await refreshState("");
  } catch (refreshErr) {
    return false;
  }
  // None of it is about another vault.
  if (LAST_VAULT_KEY !== vault) return true;
  backup.textContent = said;
  if (configured) {
    MCP_SETUP_CACHE = configured;
    renderMcpSetup(configured);
  }
  // The reset asked for is that of the file still on disk.
  if (reset && configInvalid() && APP_STATE.vault_config_snapshot.content_hash === hash) {
    document.getElementById("chk-vault-cfg-reset").checked = true;
    lockVaultCfgFields(Boolean(APP_STATE.readiness.folder_missing));
    updateVaultCfgSaveState();
  }
  return true;
}

// A refusal that denies what the page shows brings the state again: badge, notices and
// locks. A question about a new folder (409) is not one. Says whether it was read.
async function reloadIfDenied(err) {
  const folder = err && err.code === "folder_missing" && err.status !== 409;
  // With an invalid VAULT.yaml the damage line is hidden, and the file may be repaired by now.
  const index = err && err.code === "index_damaged" && (configInvalid() || !shownDamage());
  return folder || index ? readStateAgain() : false;
}

async function runAction(btn, fn) {
  if (BUSY) {
    setStatus(i18nText("app.busy"));
    return;
  }
  BUSY = true;
  ACTION_SAID = false;
  ACTION_LABEL = (btn && btn.textContent) || "";
  PENDING_FOCUS = null;
  // A new action supersedes the refusal an earlier one left under a field and in the bar.
  clearFieldErrors();
  const staleError = document.getElementById("status-error");
  if (staleError) staleError.textContent = "";
  const activeEl = document.activeElement;
  // The emergency copy is never held back by another action.
  const buttons = Array.from(document.querySelectorAll("button.btn"))
    .filter((b) => !(b.dataset && b.dataset.always));
  buttons.forEach((b) => { b.disabled = true; });
  const extraControls = [
    document.getElementById("lang-select"),
    document.getElementById("chk-inbox-unreviewed"),
    document.getElementById("sel-inbox-since"),
    // An answer changed now would be shown and not saved.
    document.getElementById("rad-backup-uploads-yes"),
    document.getElementById("rad-backup-uploads-no"),
    document.getElementById("chk-backup-docs"),
    document.getElementById("chk-backup-yes"),
    document.getElementById("sel-backup-remind"),
    ...Array.from(document.querySelectorAll(".nav-btn, .list-item"))
  ].filter((el) => el && !el.disabled);
  extraControls.forEach((el) => { el.disabled = true; });
  const origText = btn ? btn.textContent : null;
  const pendingText = origText ? origText + "..." : null;
  if (btn && pendingText !== null) {
    btn.textContent = pendingText;
  }
  document.body.setAttribute("aria-busy", "true");
  try {
    await fn();
  } catch (err) {
    await reloadIfDenied(err);
    const kind = err && err.declined ? false : (err && err.warn ? "warn" : true);
    setStatus(err && err.message ? err.message : String(err), kind);
    // The bar may hold a short sentence: the field keeps the whole one.
    if (err && err.field) setFieldError(FIELD_INPUTS[err.field], err.detail || err.message);
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
    extraControls.forEach((el) => { el.disabled = false; });
    // A proposal that arrived during the action was drawn locked.
    const drawn = document.getElementById("backup-dest-rows");
    if (drawn) Array.from(drawn.children || []).forEach((b) => { b.disabled = false; });
    if (btn && origText !== null && btn.textContent === pendingText) {
      btn.textContent = origText;
    }
    document.body.removeAttribute("aria-busy");
    const progress = document.getElementById("status-progress");
    if (progress) progress.textContent = "";
    BUSY = false;
    refreshActionAvailability();
    const pendingFocus = PENDING_FOCUS;
    PENDING_FOCUS = null;
    const lockedOut = activeEl && activeEl.disabled && activeEl.dataset &&
      activeEl.dataset.locked && serverGates().folderMissing &&
      (document.activeElement === activeEl || document.activeElement === document.body ||
        !document.activeElement);
    if (isFocusable(pendingFocus)) {
      pendingFocus.focus({ preventScroll: true });
    } else if (lockedOut) {
      // The pressed button is now locked: the notice says why and holds the way on.
      document.getElementById("btn-folder-recheck").focus({ preventScroll: true });
    } else if (
      activeEl &&
      activeEl.isConnected &&
      !activeEl.disabled &&
      !activeEl.hidden &&
      (document.activeElement === document.body || !document.activeElement)
    ) {
      activeEl.focus({ preventScroll: true });
    }
  }
}

function resolveI18n(i18n, dotted) {
  const parts = dotted.split(".");
  let cur = i18n;
  for (const p of parts) {
    if (!cur || typeof cur !== "object") return "";
    cur = cur[p];
  }
  return typeof cur === "string" ? cur : "";
}

const BADGE_CLASSES = { ok: "badge-ok", warn: "badge-warn", error: "badge-err", info: "" };

// A badge always says a word: the colour alone never carries the state.
function setBadge(el, kind, text) {
  if (!el) return;
  el.className = ("badge " + (BADGE_CLASSES[kind] || "")).trim();
  el.textContent = text;
  el.hidden = !text;
}

function createBadge(kind, text) {
  const el = document.createElement("span");
  setBadge(el, kind, text);
  return el;
}

// The assistants whose entry names these folders, each counted once however many entries.
function configuredAssistants(targets) {
  return new Set((targets || [])
    .filter((target) => target.registration === "registered_this_vault")
    .map((target) => target.display_name)).size;
}

// The Home answer, worst state first: the badge, one sentence, and the id of the button of
// the next step. It reads files only, so it speaks of what is configured, never of a live
// connection.
function homeStatus(state) {
  const rdy = state.readiness || {};
  const targets = state.mcp_targets || [];
  const status = (kind, key, verdict, next) =>
    ({ kind: kind, key: key, params: {}, verdict: "home." + verdict, next: next });
  // A step whose page is locked in read-only mode is not highlighted: the sentence says
  // that the mode comes off first.
  const locked = (kind, key, verdict, next) => state.read_only
    ? status(kind, key, verdict + "_read_only", "") : status(kind, key, verdict, next);
  if (state.profile_snapshot && state.profile_snapshot.valid === false) {
    return locked("error", "home.status_profile_invalid", "verdict_profile_invalid",
      "home-cta-vaults");
  }
  if (rdy.folder_missing) {
    return locked("error", "home.status_folder_missing", "verdict_folder_missing",
      "home-cta-vaults");
  }
  // The server of an assistant does not start on such a file.
  if (state.vault_config_snapshot && state.vault_config_snapshot.valid === false) {
    return locked("error", "home.status_config_invalid", "verdict_config_invalid",
      "home-cta-settings");
  }
  const dual = rdy.vault_mode === "dual";
  if (!dual && !rdy.vault_ready) {
    return locked("info", "home.status_unconfigured", "verdict_unconfigured",
      "home-cta-vaults");
  }
  // Before the count: a damaged index counts nothing, which is not an empty one.
  if (rdy.index_stats && rdy.index_stats.problem === "damaged") {
    return locked("error", "home.status_index_damaged", "verdict_index_damaged",
      "home-cta-vaults");
  }
  if (rdy.index_stats && rdy.index_stats.note_count === 0) {
    return locked("warn", "home.status_no_note", "verdict_no_note", "home-cta-sync");
  }
  const registrations = targets.map((target) => target.registration);
  const named = (key, sentence) =>
    ({ kind: "warn", key: key, params: {}, sentence: sentence, next: "home-cta-connect" });
  const elsewhere = () => Object.assign(named("home.status_assistant_other_folders",
    [assistantSentences(targets), alsoSentence(targets)].filter(Boolean).join(" ")),
  // The verdict names them: the line above the card would say it a second time.
  { covers: true });
  if (!registrations.includes("registered_this_vault")) {
    // An entry that exists is never reported as no assistant at all.
    if (registrations.includes("registered_other_vault")) return elsewhere();
    // Such an entry alone cannot say which folder it serves.
    if (registrations.includes("registered_vault_unspecified")) {
      return named("home.status_assistant_unnamed",
        troubleSentence(targets, "registered_vault_unspecified"));
    }
    if (registrations.includes("unreadable")) {
      return named("home.status_assistant_unreadable",
        troubleSentence(targets, "unreadable"));
    }
    return status("warn", "home.status_no_assistant", "verdict_no_assistant",
      "home-cta-connect");
  }
  // One assistant set right does not settle the ones the notice still names.
  if (registrations.includes("registered_other_vault") || STALE_ASSISTANTS.length) {
    return elsewhere();
  }
  // Another one that cannot be read is not settled either: the line above the card says
  // which, and the verdict is not a plain green one.
  if (registrations.includes("unreadable")) {
    return status("warn", "home.status_assistant_unreadable", "verdict_ready",
      "home-cta-connect");
  }
  return status("ok", dual ? "home.status_dual" : "home.status_single", "verdict_ready",
    "home-cta-search");
}

// What an entry can be that neither proves nor disproves the folders it serves.
const ASSISTANT_TROUBLES = ["unreadable", "registered_vault_unspecified"];

// The notice naming every folder that is gone, one or both.
function folderNotice(readiness, prefix) {
  const first = readiness.folder_missing;
  const all = readiness.folders_missing || [first];
  return all.length > 1
    ? formatText(i18nText(prefix + "_both"), { path: all[0].path, other: all[1].path })
    : formatText(i18nText(prefix), { path: first.path });
}

function renderFolderBanner(readiness) {
  const missing = readiness.folder_missing || null;
  const banner = document.getElementById(FOLDER_BANNER_ID);
  const line = document.getElementById("folder-banner-text");
  if (!banner || !line) return;
  const notice = missing ? folderNotice(readiness, "app.folder_banner") : "";
  // An alert region announces each write: a refresh must not repeat the same notice.
  if (line.textContent !== notice) line.textContent = notice;
  banner.hidden = !missing;
}

// Assistants that were on the saved folders before a change made here and are not yet back.
// Each is one entry: its name alone would outlive the entry that proves the claim.
let STALE_ASSISTANTS = [];

function assistantNames(targets) {
  return Array.from(new Set(targets.map((target) => target.display_name)));
}

// Whether what was on the previous folders still is, as far as the entries tell. A project
// entry of the previous vault leaves the list with it: it then counts while its assistant
// is listed and not configured again.
function stillOnPrevious(old, targets) {
  const mine = targets.filter((target) => target.display_name === old.display_name);
  const same = mine.find((target) => target.config_path === old.config_path);
  if (same) return same.registration === "registered_other_vault";
  if (old.scope !== "project" || !mine.length) return false;
  const states = mine.map((target) => target.registration);
  return !states.includes("registered_this_vault") || states.includes("registered_other_vault");
}

// Read from the state before the save and the one it answered: an entry counts when it
// named the previous folders and is proved not to name the ones of the panel.
function assistantsLeftBehind(before, after) {
  return (before.mcp_targets || []).filter((target) =>
    target.registration === "registered_this_vault" &&
    stillOnPrevious(target, after.mcp_targets || []));
}

function savedFoldersChanged(before, after) {
  const profileOf = (state) => (state.profile_snapshot && state.profile_snapshot.profile) || {};
  const old = profileOf(before);
  const now = profileOf(after);
  return pathKey(old.vault_path) !== pathKey(now.vault_path) ||
    pathKey(old.memory_vault_path) !== pathKey(now.memory_vault_path);
}

// Forgets what the entries no longer prove: configured again, removed or uninstalled.
function forgetReconnected(targets) {
  STALE_ASSISTANTS = STALE_ASSISTANTS.filter((old) => stillOnPrevious(old, targets));
}

// Every assistant whose entry is not for these folders: first those a change made here left
// behind, then the ones that were already elsewhere.
function assistantSentences(targets) {
  const previous = assistantNames(STALE_ASSISTANTS);
  const others = assistantNames(
    targets.filter((target) => target.registration === "registered_other_vault"))
    .filter((name) => !previous.includes(name));
  return [
    previous.length ? pluralText("mcp.still_previous", previous.length,
      { names: previous.join(", ") }) : "",
    others.length ? pluralText("mcp.use_other", others.length,
      { names: others.join(", ") }) : ""
  ].filter(Boolean).join(" ");
}

// The assistants set on these folders and on no other ones: said beside those elsewhere.
function alsoSentence(targets) {
  const away = assistantNames(STALE_ASSISTANTS.concat(
    targets.filter((target) => target.registration === "registered_other_vault")));
  const names = assistantNames(
    targets.filter((target) => target.registration === "registered_this_vault"))
    .filter((name) => !away.includes(name));
  return names.length
    ? pluralText("home.also_these_folders", names.length, { names: names.join(", ") }) : "";
}

// The entries that cannot be read, or name no folder: which assistant, and what to do.
// The page that holds the button does not send to itself: it has its own wording.
function troubleSentence(targets, registration, here) {
  const hit = targets.filter((target) => target.registration === registration);
  if (!hit.length) return "";
  const names = assistantNames(hit);
  const paths = Array.from(new Set(hit.map((target) => target.config_path)));
  const words = {
    names: names.join(", "), paths: paths.join(", "),
    button: i18nText("mcp.configure_button"), page: i18nText("nav.mcp")
  };
  if (registration === "unreadable") {
    return here ? pluralText("mcp.unreadable_here", paths.length, words)
      : pluralText("home.verdict_unreadable", paths.length, words);
  }
  return here ? pluralText("mcp.unnamed_here", names.length, words)
    : pluralText("home.verdict_unnamed", names.length, words);
}

// What to do about those lines on the page that holds the button. An entry of the vault
// folder that names another folder has its own way out.
function connectSentences(state) {
  if ((state.readiness || {}).folder_missing) return [];
  const profile = (state.profile_snapshot && state.profile_snapshot.profile) || {};
  const reachable = (state.mcp_targets || []).filter((target) =>
    target.registration === "registered_other_vault" &&
    (target.same_vault ? Boolean(profile.memory_vault_path) : target.scope === "user"));
  const words = {
    all: translateChoice("client", "all"), choice: translateChoice("scope", "user"),
    section: i18nText("mcp.advanced"), button: i18nText("mcp.configure_button")
  };
  const one = assistantNames(reachable).length === 1;
  return [reachable.length ? formatText(
    one ? i18nText("mcp.press_configure_one") : i18nText("mcp.press_configure"), words) : "",
  folderElsewhereSentence("all", "user", "mcp.folder_elsewhere")];
}

// The persistent line of the assistants that are elsewhere.
function renderAssistantLines(state, covered) {
  const targets = state.mcp_targets || [];
  const line = assistantSentences(targets);
  // The page that configures also says which settings file or entry is in trouble.
  const trouble = (here) => (state.readiness || {}).folder_missing ? []
    : ASSISTANT_TROUBLES.map((registration) => troubleSentence(targets, registration, here));
  // Home names them when its verdict speaks of another assistant: otherwise it does.
  const beside = targets.some((target) =>
    ["registered_this_vault", "registered_other_vault"].includes(target.registration));
  const unread = beside && trouble(false).length
    ? troubleSentence(targets, "unreadable") : "";
  // A verdict that names the folders already says the first line.
  const home = [covered && unread ? "" : line, unread].filter(Boolean).join(" ");
  [["home-assistants", "home-assistants-text", home],
    ["vaults-assistants", "vaults-assistants-text", line],
    ["mcp-assistants-text", "mcp-assistants-text",
      [line, ...(line ? connectSentences(state) : []), ...trouble(true)]
        .filter(Boolean).join(" ")]
  ].forEach(([boxId, textId, content]) => {
    document.getElementById(textId).textContent = content;
    document.getElementById(boxId).hidden = !content;
  });
  if (covered && !unread) document.getElementById("home-assistants").hidden = true;
}

// Where the memory folder of an empty field comes from, or why the variable is not used.
function renderMemoryHint(state) {
  const rdy = state.readiness || {};
  const input = document.getElementById("inp-mem-vault");
  const hint = document.getElementById("mem-env-hint");
  let content = "";
  input.removeAttribute("placeholder");
  if (rdy.memory_source === "environment" && rdy.memory_root) {
    input.setAttribute("placeholder", rdy.memory_root);
    content = formatText(state.i18n.vaults.memory_from_env_hint, { path: rdy.memory_root });
  } else if (rdy.memory_env_unused_root) {
    content = formatText(state.i18n.vaults.memory_env_not_applied_hint,
      { path: rdy.memory_env_unused_root });
  }
  hint.textContent = content;
  hint.hidden = !content;
}

const HOME_STEP_BUTTONS = [
  "home-cta-vaults", "home-cta-sync", "home-cta-connect", "home-cta-search", "home-cta-retry",
  "home-cta-settings"
];
// Whether every step needed was done when the guide was last drawn: it is folded or opened
// only when that changes, so a choice made by hand stays.
let GUIDE_DONE = null;

// Each button keeps its own action and lock: only the main look moves to the next step.
function showNextStep(next) {
  HOME_STEP_BUTTONS.forEach((id) => {
    document.getElementById(id).className = id === next ? "btn btn-primary" : "btn";
  });
}

function renderVerdict(state, status) {
  const stats = state.readiness.index_stats || {};
  document.getElementById("home-verdict").textContent = status.sentence ||
    formatText(i18nText(status.verdict), {
      notes: pluralText("home.verdict_notes", stats.note_count || 0, {}),
      assistants: pluralText("home.verdict_assistants",
        configuredAssistants(state.mcp_targets), {})
    });
  document.getElementById("home-cta-retry").hidden = true;
  showNextStep(status.next);
}

// Assistants configured from this window, to be restarted. The panel cannot know that one
// was restarted: the line stays until the person dismisses it or the window closes.
let RESTART_PENDING = [];

function renderRestart() {
  const content = RESTART_PENDING.length
    ? formatText(i18nText("home.restart_pending"), { names: RESTART_PENDING.join(", ") }) : "";
  document.getElementById("home-restart-text").textContent = content;
  document.getElementById("home-restart").hidden = !content;
}

function dismissRestart() {
  RESTART_PENDING = [];
  renderRestart();
  document.getElementById("home-verdict").focus({ preventScroll: true });
}

// The steps of the guide, ticked from the facts of the badge. Nothing is ticked while a
// folder is gone.
function renderGuide(state) {
  const rdy = state.readiness;
  const known = !rdy.folder_missing;
  const done = [
    known && Boolean(rdy.vault_ready),
    known && rdy.vault_mode === "dual",
    known && Boolean(rdy.index_stats && rdy.index_stats.note_count > 0),
    known && configuredAssistants(state.mcp_targets) > 0
  ];
  done.forEach((ticked, index) => {
    const optional = index === 1 ? i18nText("home.step_optional") : "";
    const mark = document.getElementById("home-step" + (index + 1) + "-state");
    mark.textContent = ticked ? i18nText("home.step_done") : optional;
    mark.className = ticked ? "badge badge-ok step-done" : "list-meta";
  });
  const allDone = done[0] && done[2] && done[3];
  if (allDone !== GUIDE_DONE) {
    document.getElementById("home-guide").open = !allDone;
    GUIDE_DONE = allDone;
  }
}

// How many changes wait for review; null while it is not known, which shows nothing.
let REVIEW_COUNT = null;
let REVIEW_REQUEST = 0;

// Dates are read in local time; the exact UTC stays in the technical details and titles.
function formatWhen(value) {
  const when = new Date(value);
  if (!value || Number.isNaN(when.getTime())) return value || "";
  const lang = document.documentElement.lang || "en";
  const now = new Date();
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  const time = when.toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" });
  if (when.toDateString() === now.toDateString()) {
    return formatText(i18nText("app.when_today"), { time: time });
  }
  if (when.toDateString() === yesterday.toDateString()) {
    return formatText(i18nText("app.when_yesterday"), { time: time });
  }
  return when.toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" });
}

// The word of each writing tool; a tool without one is shown by its own name.
const TOOL_WORDS = {
  create_note_ai: () => i18nText("inbox.op_create"),
  append_journal: () => i18nText("inbox.op_append"),
  patch_note_section: () => i18nText("inbox.op_edit"),
  patch_note_preamble: () => i18nText("inbox.op_edit"),
  rename_note_section: () => i18nText("inbox.op_edit"),
  delete_note_section: () => i18nText("inbox.op_edit"),
  move_note_section: () => i18nText("inbox.op_edit"),
  set_frontmatter: () => i18nText("inbox.op_edit"),
  revert_note: () => i18nText("inbox.op_restore"),
  apply_organization_manifest: () => i18nText("inbox.op_move"),
  compact_vault_memory: () => i18nText("inbox.op_summary"),
  compact_memory_source: () => i18nText("inbox.op_archive_mark"),
  datacron_ops_repair: () => i18nText("inbox.op_repair"),
  datacron_ops_repair_id: () => i18nText("inbox.op_repair")
};

function toolWord(tool) {
  const word = TOOL_WORDS[tool];
  return word ? word() : formatText(i18nText("inbox.op_other"), { tool: tool || "" });
}

// The name of an author; a code nothing here knows is shown as it is written.
function actorWord(actor) {
  if (ACTOR_WORD_KEYS[actor]) return i18nText(ACTOR_WORD_KEYS[actor]);
  const client = /^mcp-client:([^/]+)(?:\\/.*)?$/.exec(actor || "");
  return (client && ACTOR_CLIENT_NAMES[client[1]]) || actor;
}

// Marking a journal note as archived is the same tool as writing the monthly summary.
const ARCHIVE_MARK_OP = "compact_memory_source";
// The tool name the archive mark is recorded under, shared with the monthly summary.
const ARCHIVE_TOOL_NAME = "compact_vault_memory";

function changeWord(change) {
  return toolWord(change.op === ARCHIVE_MARK_OP ? change.op : change.tool);
}

// One line of the inbox or the history: what was done, when, by whom, to which note.
function changeLine(change, own) {
  const actor = own ? i18nText("inbox.by_you") : actorWord(change.actor);
  return formatText(i18nText(actor ? "inbox.row_meta" : "inbox.row_meta_no_actor"), {
    op: changeWord(change), when: formatWhen(change.timestamp), actor: actor,
    path: change.rel_path
  });
}

function renderReviewCount() {
  const box = document.getElementById("home-review");
  if (!box) return;
  // With a folder gone, nothing can be said about what there is to review.
  const rdy = APP_STATE && APP_STATE.readiness;
  const known = REVIEW_COUNT !== null && Boolean(rdy && rdy.vault_ready && !rdy.folder_missing);
  box.hidden = !known;
  let content = "";
  if (known) {
    content = REVIEW_COUNT === 0
      ? i18nText("home.review_none") : pluralText("home.review_waiting", REVIEW_COUNT, {});
  }
  document.getElementById("home-review-text").textContent = content;
  // A button to review nothing would deny the sentence beside it.
  document.getElementById("home-cta-inbox").hidden = known && REVIEW_COUNT === 0;
}

// Asked on its own, after the page is drawn, and by the same request as the inbox: a long
// journal never delays the page, and both pages count by the same rule.
async function loadReviewCount() {
  REVIEW_REQUEST += 1;
  const request = REVIEW_REQUEST;
  REVIEW_COUNT = null;
  renderReviewCount();
  const rdy = APP_STATE && APP_STATE.readiness;
  if (!rdy || !rdy.vault_ready || rdy.folder_missing) return;
  try {
    const res = await apiCall(
      "/api/inbox?unreviewed=true&since=all&count_only=true", "GET", null, true);
    if (request !== REVIEW_REQUEST || typeof res.total !== "number") return;
    REVIEW_COUNT = res.total;
  } catch (err) {
    // No count is better than a zero nothing proves.
    return;
  }
  renderReviewCount();
}

// Home and Search send the person to this page: it says why, beside the buttons.
function renderVaultsIndexDamage(state) {
  const rdy = state.readiness;
  const line = document.getElementById("vaults-index-damaged");
  const key = state.read_only
    ? "home.verdict_index_damaged_read_only" : "home.verdict_index_damaged";
  // The server refuses a rebuild on an invalid VAULT.yaml: Home names that problem first.
  line.hidden = Boolean(rdy.folder_missing) || rdy.index_stats.problem !== "damaged" ||
    configInvalid(state);
  line.textContent = line.hidden ? "" : i18nText(key);
}

// Counts, mode, badge and banner of the current state. A vault that cannot be found has
// no count and no mode: zero and "Unconfigured" would read as lost or never set up.
function renderHome(state) {
  const rdy = state.readiness;
  const missing = rdy.folder_missing || null;
  [["stat-notes", "note_count"], ["stat-chunks", "chunk_count"]]
    .forEach(([id, name]) => {
      document.getElementById(id).textContent =
        missing || rdy.index_stats.problem ? "-" : String(rdy.index_stats[name]);
    });
  document.getElementById("stat-clients").textContent =
    missing ? "-" : String(configuredAssistants(state.mcp_targets));
  document.getElementById("stat-mode").textContent = missing ? "-" : i18nText(
    rdy.vault_mode === "dual"
      ? "home.mode_dual"
      : (rdy.vault_ready ? "home.mode_single" : "home.mode_unconfigured")
  );
  forgetReconnected(state.mcp_targets || []);
  const status = homeStatus(state);
  setBadge(document.getElementById("home-status-badge"), status.kind,
    formatText(i18nText(status.key), status.params));
  renderVerdict(state, status);
  renderVaultsIndexDamage(state);
  renderGuide(state);
  renderHomeRestore(state);
  renderReviewCount();
  renderFolderBanner(rdy);
  renderAssistantLines(state, status.covers);
  renderRestart();
  // A redraw of what was last read must not read as the present state.
  if (PANEL_STOPPED) showPanelStopped(STOPPED_KEY);
  else if (STATE_OLD) markHomeOld();
}

function vaultCfgStatus(vcfg) {
  if (!vcfg.valid) return { kind: "error", key: "settings.config_invalid" };
  if (vcfg.present) return { kind: "ok", key: "settings.config_valid" };
  if (APP_STATE && APP_STATE.readiness && APP_STATE.readiness.folder_missing) {
    return { kind: "error", key: "home.status_folder_missing" };
  }
  // Saving is refused without a vault: nothing promises that it creates the file.
  if (APP_STATE && APP_STATE.readiness && APP_STATE.readiness.vault_ready === false) {
    return { kind: "info", key: "settings.choose_vault_first" };
  }
  // Nothing was checked: neutral, never the green of a valid file.
  return { kind: "info", key: "settings.config_absent" };
}

// Sends a request that names folders, asking once for each folder the server is unsure of.
// The same body goes again with the same hash, so the conflict check still holds.
async function postWithFolderAnswer(path, body) {
  const answers = {
    folder_missing: "create_missing", extra_missing: "keep_missing",
    settings_change: "accept_settings"
  };
  for (;;) {
    try {
      return await apiCall(path, "POST", body);
    } catch (err) {
      const list = err.status === 409 ? answers[err.code] : "";
      const asked = err.payload && err.payload.path;
      if (!list || !asked || (body[list] || []).includes(asked)) throw err;
      if (!window.confirm(err.message)) {
        // Keeping the previous settings is a choice, not a path to correct.
        err.declined = err.code === "settings_change";
        if (err.declined) delete err.field;
        err.message = i18nText(err.declined ? "vaults.kept_previous" : "vaults.not_saved");
        throw err;
      }
      body[list] = (body[list] || []).concat([asked]);
    }
  }
}

function applyTranslations(i18n, currentLang) {
  document.documentElement.lang = currentLang || "en";
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const val = resolveI18n(i18n, el.getAttribute("data-i18n"));
    if (val) el.textContent = val;
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    const val = resolveI18n(i18n, el.getAttribute("data-i18n-placeholder"));
    if (val) el.setAttribute("placeholder", val);
  });
  document.querySelectorAll("[data-i18n-aria]").forEach((el) => {
    const val = resolveI18n(i18n, el.getAttribute("data-i18n-aria"));
    if (val) el.setAttribute("aria-label", val);
  });
  setDocumentTitle(i18n);
}

// The window is named after the page shown, as the menu names it.
function setDocumentTitle(i18n) {
  const shown = document.querySelector(".nav-btn.active");
  const page = shown
    ? resolveI18n(i18n, shown.getAttribute("data-i18n") || "") : "";
  const format = resolveI18n(i18n, "app.document_title");
  const title = page && format ? formatText(format, { page: page })
    : resolveI18n(i18n, "app.title");
  if (title) document.title = title;
}

function activateTab(tabName, moveFocus) {
  // A message belongs to the page it was said on. Without a first state it explains every
  // empty page, so it stays.
  const shown = document.querySelector(".page.active");
  if (!BUSY && APP_STATE && shown && shown.id !== "tab-" + tabName) setStatus("");
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    const isActive = btn.getAttribute("data-tab") === tabName;
    btn.classList.toggle("active", isActive);
    if (isActive) {
      btn.setAttribute("aria-current", "page");
    } else {
      btn.removeAttribute("aria-current");
    }
  });
  document.querySelectorAll(".page").forEach((sec) => {
    sec.classList.toggle("active", sec.id === "tab-" + tabName);
  });
  setDocumentTitle((APP_STATE && APP_STATE.i18n) || FALLBACK_I18N);
  // The sheet of words is printable only while its page is in view.
  renderLockedSheet();
  if (moveFocus) {
    const page = document.getElementById("tab-" + tabName);
    const heading = page ? page.querySelector(".headline") : null;
    if (heading) heading.focus();
  }
  loadRepaired(tabName);
}

function populateSelect(id, items, selectedVal, labelFn) {
  const sel = document.getElementById(id);
  sel.innerHTML = "";
  items.forEach((item) => {
    const opt = document.createElement("option");
    opt.value = String(item);
    opt.textContent = labelFn ? labelFn(item) : String(item);
    if (String(item) === String(selectedVal)) opt.selected = true;
    sel.appendChild(opt);
  });
}

function translateChoice(prefix, value) {
  const raw = String(value || "");
  const norm = raw.replace(/-/g, "_");
  const names = APP_STATE && APP_STATE.choices && APP_STATE.choices.client_names;
  if (prefix === "client" && names && names[raw]) return names[raw];
  return i18nText("choices." + prefix + "_" + norm) || raw;
}

function populateAllChoiceSelects(state, preserveSelection) {
  const choices = (state && state.choices) || {};
  const prof = state && state.profile_snapshot ? state.profile_snapshot.profile : {};
  const readVal = (id, fallback) => {
    if (!preserveSelection) return fallback;
    const el = document.getElementById(id);
    return (el && el.value) ? el.value : fallback;
  };
  populateSelect(
    "sel-mcp-client",
    // Choosing no client configures nothing: the page does not offer it.
    (choices.clients || []).filter((client) => client !== "none"),
    readVal("sel-mcp-client", "all"),
    (val) => translateChoice("client", val)
  );
  populateSelect(
    "sel-mcp-scope",
    choices.scopes || [],
    readVal("sel-mcp-scope", "user"),
    (val) => translateChoice("scope", val)
  );
  populateSelect(
    "sel-migrate-scope",
    choices.scopes || [],
    readVal("sel-migrate-scope", "user"),
    (val) => translateChoice("scope", val)
  );
  populateSelect(
    "sel-durability",
    choices.durability_modes || [],
    readVal("sel-durability", prof.durability || "best-effort"),
    (val) => translateChoice("durability", val)
  );
}

function appendRows(container, title, rows) {
  if (title) {
    const heading = document.createElement("h2");
    heading.textContent = title;
    container.appendChild(heading);
  }
  const list = document.createElement("ul");
  rows.forEach(([label, value]) => {
    const item = document.createElement("li");
    item.textContent = formatText(i18nText("app.label_value"), { label, value: String(value) });
    list.appendChild(item);
  });
  container.appendChild(list);
}

function appendList(container, title, lines) {
  if (title) {
    const heading = document.createElement("h2");
    heading.textContent = title;
    container.appendChild(heading);
  }
  const list = document.createElement("ul");
  const shown = lines.length ? lines : [i18nText("graph.none_found")];
  shown.forEach((line) => {
    const item = document.createElement("li");
    item.textContent = line;
    list.appendChild(item);
  });
  container.appendChild(list);
}

function appendSentence(container, text) {
  const line = document.createElement("p");
  line.textContent = text;
  container.appendChild(line);
}

function renderGraph(out) {
  GRAPH_CACHE = out;
  showPanel("graph-output", true);
  const box = document.getElementById("graph-output");
  box.replaceChildren();
  appendRows(box, i18nText("graph.summary_title"), [
    [i18nText("graph.total_notes"), out.total_notes],
    [i18nText("graph.total_links"), out.total_links],
    [i18nText("graph.resolved_links"), out.resolved_links]
  ]);
  // The counts above leave those notes out: a smaller number is never shown in silence.
  if (out.unreadable_note_count) {
    appendSentence(box, pluralText("graph.unreadable", out.unreadable_note_count, {}));
  }
  if (out.identity_error) {
    appendSentence(box, formatText(i18nText("graph.identity_damaged"),
      { detail: out.identity_error }));
  }
  appendList(box, i18nText("graph.broken_links_title") + " (" + out.broken_link_count + ")",
    (out.broken_links || []).map((b) => b.source_rel_path + " -> [[" + b.target_alias + "]]"));
  if (out.broken_link_count) appendSentence(box, i18nText("graph.broken_advice"));
  const orphans = document.createElement("h2");
  orphans.textContent = i18nText("graph.orphan_notes_title") + " (" + out.orphan_note_count + ")";
  box.appendChild(orphans);
  // Said before the names, which can be many.
  if (out.orphan_note_count) {
    appendSentence(box, i18nText("graph.orphan_hint"));
    appendSentence(box, i18nText("graph.orphan_journals"));
  }
  appendList(box, null, (out.orphan_notes || []).map((o) => o.rel_path));
  appendList(box, i18nText("graph.hub_notes_title"),
    (out.hub_notes || []).filter((h) => h.incoming_count + h.outgoing_count > 0)
      .map((h) => h.rel_path + " - " + formatText(i18nText("graph.hub_counts"),
        { incoming: h.incoming_count, outgoing: h.outgoing_count })));
  // With one vault there is nothing to link across.
  const dual = Boolean(APP_STATE && APP_STATE.readiness &&
    APP_STATE.readiness.vault_mode === "dual");
  if (!out.cross_vault_link_count && !dual) return;
  appendList(box, i18nText("graph.cross_vault_title") + " (" + out.cross_vault_link_count + ")",
    (out.cross_vault_links || []).map((c) =>
      c.source_vault + ":" + c.source_rel_path + " -> " +
      c.target_vault + ":" + c.target_rel_path));
}

const MCP_REGISTRATION_LABELS = {
  registered_this_vault: () => i18nText("mcp.status_registered_this_vault"),
  registered_other_vault: () => i18nText("mcp.status_registered_other_vault"),
  not_registered: () => i18nText("mcp.status_not_registered"),
  no_config_file: () => i18nText("mcp.status_no_config_file"),
  registered_vault_unspecified: () => i18nText("mcp.status_vault_unspecified"),
  unreadable: () => i18nText("mcp.status_unreadable")
};

function mcpRegistrationLabel(state) {
  const label = MCP_REGISTRATION_LABELS[state];
  return label ? label() : i18nText("mcp.status_unknown");
}

// Worst first: what an assistant is told as a whole when its two places differ.
const REGISTRATION_ORDER = [
  "unreadable", "registered_other_vault", "registered_vault_unspecified",
  "registered_this_vault", "not_registered", "no_config_file"
];
const REGISTRATION_BADGES = {
  unreadable: "error", registered_other_vault: "warn", registered_vault_unspecified: "warn",
  registered_this_vault: "ok"
};
const ENTRY_REGISTRATIONS = [
  "registered_other_vault", "registered_vault_unspecified", "registered_this_vault"
];

function assistantRows(targets) {
  const rows = new Map();
  targets.forEach((target) => {
    const key = target.client_id || target.display_name;
    if (!rows.has(key)) rows.set(key, { name: target.display_name, entries: [] });
    rows.get(key).entries.push(target);
  });
  const rank = (entry) => REGISTRATION_ORDER.indexOf(entry.registration);
  return Array.from(rows.values()).map((row) => ({
    name: row.name,
    entries: row.entries,
    state: row.entries.slice().sort((left, right) => rank(left) - rank(right))[0].registration
  }));
}

// What the entries of one assistant allow, or nothing when it has no entry.
function rowWriteText(entries) {
  const values = entries
    .filter((entry) => ENTRY_REGISTRATIONS.includes(entry.registration))
    .map((entry) => entry.write);
  if (!values.length) return "";
  if (values.some((value) => value !== true && value !== false)) {
    return i18nText("mcp.row_write_unknown");
  }
  if (values.every((value) => value === true)) return i18nText("mcp.row_can_write");
  return i18nText(values.includes(true) ? "mcp.row_write_mixed" : "mcp.row_read_only");
}

function scopeName(scope) {
  return translateChoice("scope_short", scope);
}

function assistantItem(row) {
  const item = document.createElement("li");
  const name = document.createElement("strong");
  name.textContent = row.name;
  item.appendChild(name);
  // An installed assistant without a settings file is simply not connected yet.
  const shown = row.state === "no_config_file" ? "not_registered" : row.state;
  item.appendChild(createBadge(REGISTRATION_BADGES[shown] || "info", mcpRegistrationLabel(shown)));
  const write = document.createElement("span");
  write.textContent = rowWriteText(row.entries);
  item.appendChild(write);
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = i18nText("mcp.details");
  details.appendChild(summary);
  appendList(details, null, row.entries.map((entry) => [
    formatText(i18nText("mcp.detail_line"), {
      scope: scopeName(entry.scope), state: mcpRegistrationLabel(entry.registration)
    }),
    rowWriteText([entry]), entry.config_path
  ].filter(Boolean).join(" - ")));
  item.appendChild(details);
  return item;
}

// A browser that refuses the clipboard leaves the text selected, to be copied by hand.
async function copyText(field) {
  try {
    await navigator.clipboard.writeText(field.value);
    setStatus(i18nText("mcp.copied"));
  } catch (err) {
    field.focus();
    field.select();
    setStatus(i18nText("mcp.copy_failed"), "warn");
  }
}

// A browser that refuses the clipboard leaves the line selected, to be copied by hand.
async function copyCommand(lineId) {
  const line = document.getElementById(lineId);
  try {
    await navigator.clipboard.writeText(line.textContent);
    setStatus(i18nText("mcp.copied"));
  } catch (err) {
    const range = document.createRange();
    range.selectNodeContents(line);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    setStatus(i18nText("mcp.copy_failed"), "warn");
  }
}

// The warning of a refused copy is about the line that was shown then.
function forgetCopyFailure() {
  const shown = document.getElementById("status-error").textContent;
  const failure = { message: i18nText("mcp.copy_failed") };
  if (shown === formatText(i18nText("app.warning_status"), failure)) {
    setStatus("");
  }
}

// The steps no configuration can do: the line to paste is shown to be copied.
function renderManualSteps(steps) {
  const box = document.getElementById("mcp-manual-steps");
  box.replaceChildren();
  if (!steps.length) return;
  const heading = document.createElement("h2");
  heading.textContent = i18nText("mcp.manual_title");
  box.appendChild(heading);
  steps.forEach((step) => {
    const text = i18nText("mcp.manual_" + step.client_id.replace(/-/g, "_"));
    const label = document.createElement("p");
    label.textContent = text;
    const line = document.createElement("textarea");
    line.readOnly = true;
    line.rows = step.line.includes("\\n") ? 8 : 2;
    line.value = step.line;
    line.setAttribute("aria-label", text);
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "btn";
    copy.textContent = i18nText("mcp.copy_button");
    copy.setAttribute("aria-label",
      formatText(i18nText("mcp.copy_label"), { name: step.display_name }));
    copy.addEventListener("click", () => copyText(line));
    box.appendChild(label);
    box.appendChild(line);
    box.appendChild(copy);
  });
}

function renderMcpTargets(targets) {
  MCP_SETUP_CACHE = null;
  const box = document.getElementById("mcp-targets-box");
  box.replaceChildren();
  const rows = assistantRows(targets || []);
  if (rows.length) {
    const list = document.createElement("ul");
    rows.forEach((row) => list.appendChild(assistantItem(row)));
    box.appendChild(list);
    return;
  }
  const note = document.createElement("p");
  note.className = "hint";
  note.textContent = i18nText("graph.none_found");
  box.appendChild(note);
}

const WRITE_LABELS = new Map([
  [true, "mcp.row_can_write"], [false, "mcp.row_read_only"], [null, "mcp.row_write_unknown"]
]);

// The right of an entry that was just written, after its result.
function writeSuffix(item) {
  const key = item.installed ? WRITE_LABELS.get(item.write) : "";
  return key ? ", " + i18nText(key) : "";
}

function renderMcpSetup(out) {
  if (out !== MCP_SETUP_CACHE) MCP_SETUP_LANG = document.documentElement.lang;
  MCP_SETUP_CACHE = out;
  // The server wrote its sentences once: after a change of language they are left out.
  const worded = MCP_SETUP_LANG === document.documentElement.lang;
  const box = document.getElementById("mcp-targets-box");
  box.replaceChildren();
  appendList(box, null, (out.installed || []).map((item) =>
    formatText(i18nText("mcp.result_line"), {
      name: item.display_name,
      scope: scopeName(item.scope),
      status: i18nText(item.installed ? "mcp.status_installed" : "mcp.status_failed")
    }) +
    writeSuffix(item) +
    (worded && item.detail
      ? formatText(i18nText("mcp.target_detail"), { detail: item.detail }) : "")));
  const sentences = (out.warnings || []).length + (out.errors || []).length +
    (out.installed || []).filter((item) => item.detail).length;
  if (!worded && sentences) appendList(box, null, [i18nText("mcp.messages_left_out")]);
  if (worded && out.warnings && out.warnings.length) {
    appendList(box, i18nText("mcp.warnings_title"), out.warnings);
  }
  if (worded && out.errors && out.errors.length) {
    appendList(box, i18nText("mcp.errors_title"), out.errors);
  }
  if (out.stdio_config) {
    const heading = document.createElement("h2");
    heading.textContent = i18nText("mcp.stdio_config_title");
    box.appendChild(heading);
    const snippet = document.createElement("textarea");
    snippet.readOnly = true;
    snippet.rows = 10;
    snippet.setAttribute("aria-label", i18nText("mcp.stdio_config_title"));
    snippet.value = out.stdio_config;
    box.appendChild(snippet);
  }
}

// Assistants are counted, not rows: one has a row for each scope. An assistant has failed
// only when none of its rows was written.
function announceMcpSetup(out, client, scope) {
  const results = out.installed || [];
  const assistants = (installed) => new Set(results
    .filter((item) => Boolean(item.installed) === installed)
    .map((item) => item.client_id || item.display_name));
  const written = assistants(true);
  const unwritten = Array.from(assistants(false));
  const failed = unwritten.filter((id) => !written.has(id)).length;
  const partial = unwritten.length - failed;
  if (written.size) {
    const done = [pluralText("mcp.configure_done", written.size, { failed: failed }),
      partial ? pluralText("mcp.configure_partial", partial, {}) : ""];
    setStatus(done.filter(Boolean).join(" "), unwritten.length > 0);
  } else if (results.length || (out.errors || []).length) {
    setStatus(i18nText("mcp.configure_none_failed"), true);
  } else if (mayBeInstalled(client, scope)) {
    // An installed assistant may have no configuration for the scope: see the warnings.
    setStatus(i18nText("mcp.configure_none"), true);
  } else if (client === "all") {
    setStatus(i18nText("mcp.configure_none_all"), true);
  } else {
    setStatus(formatText(i18nText("mcp.configure_none_named"),
      { client: translateChoice("client", client) }), true);
  }
}

// An empty answer proves an absence only for the user scope and an assistant not listed.
function mayBeInstalled(client, scope) {
  return scope === "project" || ((APP_STATE && APP_STATE.mcp_targets) || []).some(
    (target) => client === "all" || target.client_id === client);
}

function syncModeLabel(mode) {
  return i18nText(mode === "rebuild" ? "vaults.sync_mode_rebuild" : "vaults.sync_mode_incremental");
}

// The notes the pass could not take, by kind, with the names the server sent.
const SYNC_LEFT_OUT = ["unreadable", "undecodable"];
const SYNC_STATUS_NAMES = 3;
// Rows that say nothing to the person, or nothing when zero.
const SYNC_HIDDEN_STATS = ["db_path", "generation"];
const SYNC_HIDDEN_WHEN_ZERO = ["deleted_notes"];

function leftOutNotes(out) {
  return SYNC_LEFT_OUT
    .map((kind) => ({ kind: kind, report: out[kind] || { count: 0, paths: [] } }))
    .filter((item) => item.report.count > 0);
}

// The sentences naming the notes left out, empty when the pass took every note.
function leftOutSentences(out) {
  return leftOutNotes(out).map(({ kind, report }) => {
    const shown = report.paths.slice(0, SYNC_STATUS_NAMES);
    const hidden = report.count - shown.length;
    const names = shown.join(", ") +
      (hidden > 0 ? " " + pluralText("vaults.sync_more", hidden, {}) : "");
    return kind === "unreadable"
      ? pluralText("vaults.sync_unreadable", report.count, { names: names })
      : pluralText("vaults.sync_undecodable", report.count, { names: names });
  });
}

// What an update could not do: notes left out, and removed words still in the index file.
function syncProblems(out) {
  return leftOutSentences(out)
    .concat(out.words_left ? [i18nText("vaults.words_left")] : []);
}

function announceSync(out, stale) {
  const reindexed = Number((out.stats || {}).reindexed_notes || 0);
  const problems = syncProblems(out);
  setStatus([pluralText("vaults.sync_done", reindexed, { mode: syncModeLabel(out.mode) }),
    ...problems, stale].filter(Boolean).join(" "), problems.length > 0 && "warn");
}

// The server counts an unreadable note among the unchanged ones.
function syncStatRows(out) {
  const unread = (out.unreadable && out.unreadable.count) || 0;
  return Object.entries(out.stats || {})
    .filter(([key, value]) => !SYNC_HIDDEN_STATS.includes(key) &&
      !(SYNC_HIDDEN_WHEN_ZERO.includes(key) && !value))
    .map(([key, value]) => [
      i18nText("vaults.sync_stat_" + key) || key,
      key === "skipped_notes" ? value - unread : value
    ]);
}

function renderSync(out) {
  SYNC_CACHE = out;
  MIGRATION_CACHE = null;
  showPanel("vaults-output", true);
  const box = document.getElementById("vaults-output");
  box.replaceChildren();
  appendRows(box, null, [[i18nText("vaults.result_mode"), syncModeLabel(out.mode)]]);
  appendRows(box, i18nText("vaults.result_stats"), syncStatRows(out));
  if (out.words_left) appendSentence(box, i18nText("vaults.words_left"));
  leftOutNotes(out).forEach(({ kind, report }) => {
    const hidden = report.count - report.paths.length;
    appendList(box, i18nText("vaults.sync_" + kind + "_title"),
      hidden > 0 ? report.paths.concat(pluralText("vaults.sync_more", hidden, {})) : report.paths);
  });
}

// A cleanup copies nothing and configures no assistant: it has its own, shorter result.
function renderCleanup(box, mig, worded) {
  const outcome = document.createElement("h2");
  outcome.textContent = formatText(i18nText(mig.source_cleaned
    ? "vaults.cleanup_removed" : "vaults.cleanup_not_removed"),
  { memory: mig.memory_vault_path });
  box.appendChild(outcome);
  const sent = mig.warnings || [];
  const warnings = worded || !sent.length ? sent : [i18nText("mcp.messages_left_out")];
  if (warnings.length) appendList(box, i18nText("vaults.result_warnings"), warnings);
}

function renderMigration(mig, clientsRequested, cleanup) {
  if (!MIGRATION_CACHE || MIGRATION_CACHE.mig !== mig) {
    MIGRATION_LANG = document.documentElement.lang;
  }
  const worded = MIGRATION_LANG === document.documentElement.lang;
  MIGRATION_CACHE = { mig: mig, clientsRequested: clientsRequested, cleanup: cleanup };
  SYNC_CACHE = null;
  showPanel("vaults-output", true);
  const box = document.getElementById("vaults-output");
  box.replaceChildren();
  if (cleanup) {
    renderCleanup(box, mig, worded);
    return;
  }
  appendRows(box, null, [
    [i18nText("vaults.result_docs_label"), mig.vault_path],
    [i18nText("vaults.result_memory_label"), mig.memory_vault_path],
    [i18nText("vaults.result_verified"), mig.verified_files],
    [i18nText("vaults.result_resumed"), mig.resumed_files],
    [i18nText("vaults.result_indexed"), mig.indexed_notes]
  ]);
  const sourceState = document.createElement("h2");
  sourceState.textContent = i18nText(mig.source_cleaned
    ? "vaults.result_source_cleaned" : "vaults.result_source_kept");
  box.appendChild(sourceState);
  if (clientsRequested) {
    appendList(box, i18nText("vaults.result_clients"), (mig.client_installs || []).map((item) => {
      const detail = worded && !item.installed && item.detail
        ? formatText(i18nText("vaults.result_client_detail"), { detail: item.detail }) : "";
      return item.display_name + " (" + scopeName(item.scope) + "): " +
        i18nText(item.installed ? "mcp.status_installed" : "mcp.status_failed") +
        writeSuffix(item) + detail;
    }));
  }
  const sent = [...(mig.warnings || []), ...(mig.client_errors || [])];
  const warnings = worded ? sent : (sent.length ? [i18nText("mcp.messages_left_out")] : []);
  if (!clientsRequested) warnings.push(i18nText("vaults.migrate_clients_reminder"));
  if (warnings.length) appendList(box, i18nText("vaults.result_warnings"), warnings);
}

function renderHistory(out) {
  HISTORY_CACHE = out;
  const box = document.getElementById("history-output");
  box.replaceChildren();
  const ops = out.operations || [];
  // With a folder gone, nothing can be said about what was written.
  const missing = Boolean(APP_STATE && APP_STATE.readiness && APP_STATE.readiness.folder_missing);
  showPanel("history-output", Boolean(ops.length) || !missing);
  if (!ops.length) {
    if (!missing && noVault()) sayChooseFolder(box);
    else box.textContent = missing ? "" : i18nText("history.empty_log");
    return;
  }
  const latest = document.createElement("p");
  latest.textContent = pluralText("history.latest", ops.length,
    { total: out.total === undefined ? ops.length : out.total });
  box.appendChild(latest);
  const list = document.createElement("ul");
  ops.forEach((op) => {
    const item = document.createElement("li");
    item.textContent = changeLine(op, op.own);
    item.title = op.timestamp;
    list.appendChild(item);
  });
  box.appendChild(list);
}

// The result boxes are empty until an action fills them: meanwhile a sentence says what
// will appear, and nothing that looks like a field takes the keyboard.
const RESULT_PANELS = [
  "vaults-output", "search-preview-box", "graph-output", "compact-output", "history-output"
];

function showPanel(boxId, filled) {
  if (!RESULT_PANELS.includes(boxId)) return;
  document.getElementById(boxId).hidden = !filled;
  document.getElementById(boxId + "-hint").hidden = filled;
}

// The empty result card of a search still says what it is for.
function emptyResultsList() {
  const hint = document.createElement("p");
  hint.className = "hint";
  hint.setAttribute("data-i18n", "search.results_hint");
  hint.textContent = i18nText("search.results_hint");
  document.getElementById("search-results-list").replaceChildren(hint);
}

let DOCTOR_LOADED = false;
let DOCTOR_CACHE = null;
// A result was dropped as no longer current, and the checks have not run since.
let DOCTOR_DUE = false;
let LAST_VAULT_KEY = "";

// No backup is not a fault of the installation, but it is something left to do.
const DOCTOR_TODO_STATES = ["none", "waiting"];

function isToDo(check) {
  return check.name === "backup" && check.status === "ok" &&
    DOCTOR_TODO_STATES.includes((check.details || {}).state);
}

function doctorStatusLabel(status) {
  if (status === "error") return i18nText("doctor.status_error") || "ERROR";
  if (status === "warn") return i18nText("doctor.status_warn") || "WARN";
  return i18nText("doctor.status_ok") || "OK";
}

// With a folder gone there is no result to show and nothing to run: the badge says why.
function renderDoctorEmptyHint(refused) {
  const missing = refused || Boolean(
    APP_STATE && APP_STATE.readiness && APP_STATE.readiness.folder_missing);
  setBadge(document.getElementById("doctor-overall-badge"), missing ? "error" : "info",
    missing ? i18nText("home.status_folder_missing") : "");
  forgetChecks();
  const box = document.getElementById("doctor-output");
  if (!box) return;
  if (!missing && noVault()) sayChooseFolder(box);
  else box.textContent = missing ? "" : i18nText("doctor.empty_hint");
}

function forgetDiagnosis() {
  DOCTOR_LOADED = false;
  DOCTOR_CACHE = null;
  forgetStats();
}

// An action may have changed what the checks look at: the kept result is not shown again.
function outdateDiagnosis() {
  if (!DOCTOR_LOADED) return;
  DOCTOR_DUE = true;
  DOCTOR_LOADED = false;
  DOCTOR_CACHE = null;
  renderDoctorEmptyHint();
}

function forgetStats() {
  STATS_CACHE = null;
  const stats = document.getElementById("doctor-stats-output");
  if (stats) stats.replaceChildren();
}

// The box of a list that could not be loaded says so and holds the way to try again: an
// empty box would read as "nothing there".
function renderLoadFailure(box, retry) {
  const line = document.createElement("p");
  line.setAttribute("data-i18n", "app.load_failed");
  line.textContent = i18nText("app.load_failed");
  const again = document.createElement("button");
  again.type = "button";
  again.className = "btn";
  again.setAttribute("data-i18n", "app.retry");
  again.textContent = i18nText("app.retry");
  again.setAttribute("data-retry-btn", "");
  again.addEventListener("click", () => runAction(again, async () => {
    try {
      await retry();
    } finally {
      // The pressed button is gone, whether the retry succeeded or not.
      focusAfterAction(box);
    }
  }));
  if (PANEL_STOPPED) box.replaceChildren(line);
  else box.replaceChildren(line, again);
}

// VAULT.yaml as last read: the pages that fail on it say so instead of offering a retry.
function configInvalid(state = APP_STATE) {
  const config = state && state.vault_config_snapshot;
  return Boolean(config && config.valid === false);
}

// Whether that file is why a box failed: not when the panel did not answer, nor for the
// list of backups, which does not read it.
function configStops(boxId) {
  return !PANEL_STOPPED && boxId !== "backup-list-rows" && configInvalid();
}

// The boxes that blame VAULT.yaml, each with the line it was given.
const CONFIG_BLAMED = new Map();
// The boxes emptied by a repair: each is loaded again when its page is next opened.
const REPAIRED = new Set();

// Trying again cannot succeed: the way on is the page that corrects the file. In
// read-only mode that page is locked too, so the sentence of Home is the one that holds.
function renderConfigInvalid(box) {
  const line = document.createElement("p");
  CONFIG_BLAMED.set(box.id, line);
  if (serverGates().readOnly) {
    line.textContent = i18nText("home.verdict_config_invalid_read_only") + " " + readOnlyWay();
    box.replaceChildren(line);
    return;
  }
  line.setAttribute("data-i18n", "app.config_invalid_page");
  line.textContent = i18nText("app.config_invalid_page");
  box.replaceChildren(line, pageButton("home.cta_settings", "settings"));
}

// The file is good again: a box that still blames it would read as a failed repair.
function forgetBlame(blamed) {
  blamed.forEach((line, boxId) => {
    const box = document.getElementById(boxId);
    if (box.children[0] !== line) return;
    // Still marked as to be loaded: Refresh, or opening the page, asks again.
    REPAIRED.add(boxId);
    if (boxId === "search-results-list") {
      emptyResultsList();
      return;
    }
    box.replaceChildren();
    showPanel(boxId, false);
  });
  blamed.clear();
}

function pageButton(labelKey, tab) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn";
  button.setAttribute("data-i18n", labelKey);
  button.textContent = i18nText(labelKey);
  button.addEventListener("click", () => activateTab(tab, true));
  return button;
}

// The boxes that blame the index, each with the line it was given.
const INDEX_BLAMED = new Map();

// Trying again cannot succeed until a rebuild: the box names the damage and leads there.
// In read-only mode the rebuild is locked, so there is nowhere to send.
function renderIndexDamaged(box) {
  const readOnly = serverGates().readOnly;
  const key = readOnly ? "home.verdict_index_damaged_read_only" : "home.verdict_index_damaged";
  const line = document.createElement("p");
  line.setAttribute("data-i18n", key);
  line.textContent = i18nText(key);
  INDEX_BLAMED.set(box.id, line);
  if (readOnly) box.replaceChildren(line);
  else box.replaceChildren(line, pageButton("nav.vaults", "vaults"));
}

// The boxes whose last load failed: nothing is held of them, so Refresh asks again.
const LOAD_FAILED = {};

// A page that only loads on a button would stay empty after its repair.
function loadRepaired(tabName) {
  const load = { graph: ["graph-output", loadGraph],
    search: ["search-results-list", reloadSearch] }[tabName];
  if (load && !BUSY && REPAIRED.has(load[0])) runAction(null, load[1]);
}

async function loadInto(boxId, retry, load) {
  REPAIRED.delete(boxId);
  const box = document.getElementById(boxId);
  if (boxId === "doctor-output") forgetChecks();
  const waiting = i18nText(boxId === "doctor-output" ? "doctor.checking" : "app.loading");
  box.textContent = waiting;
  showPanel(boxId, true);
  try {
    await load();
    delete LOAD_FAILED[boxId];
  } catch (err) {
    forgetResult(boxId);
    LOAD_FAILED[boxId] = !noVault();
    // With no folder chosen there is nothing to report as an error: one calm sentence.
    if (noVault()) {
      sayChooseFolder(box);
      return;
    }
    // Before VAULT.yaml is blamed: the server reads that file before it can find damage.
    if (err.code === "index_damaged") {
      renderIndexDamaged(box);
      throw err;
    }
    // With a folder gone, which has its own notice, trying again would not answer.
    if (!FOLDER_REFUSAL_CODES.includes(err.code) && configStops(boxId)) {
      renderConfigInvalid(box);
      throw new Error(i18nText("app.config_invalid_page"));
    }
    if (!FOLDER_REFUSAL_CODES.includes(err.code)) renderLoadFailure(box, retry);
    else if (boxId === "search-results-list") emptyResultsList();
    else if (box.textContent === waiting) {
      box.textContent = "";
      showPanel(boxId, false);
    }
    throw err;
  }
}

// Marked for translation: a language switch redraws it.
function sayChooseFolder(box) {
  const line = document.createElement("p");
  line.setAttribute("data-i18n", "app.choose_folder_first");
  line.textContent = i18nText("app.choose_folder_first");
  box.replaceChildren(line, pageButton("home.cta_configure", "vaults"));
}

// What an earlier load left in memory or beside the box would read as the answer.
function forgetResult(boxId) {
  if (boxId === "doctor-output") forgetChecks();
  if (boxId === "history-output") HISTORY_CACHE = null;
  if (boxId === "graph-output") GRAPH_CACHE = null;
  if (boxId === "search-results-list") {
    LAST_SEARCH_RES = null;
    renderSearchPreview(null);
  }
}

// A diagnosis or metrics the server refuses leave no earlier result on screen.
const FOLDER_REFUSAL_CODES = ["folder_missing", "not_folder", "unreachable"];

async function fetchDiagnosis(path) {
  try {
    return await apiCall(path);
  } catch (err) {
    const folderRefused = FOLDER_REFUSAL_CODES.includes(err.code);
    if (path === "/api/stats" && !folderRefused) {
      forgetStats();
    } else {
      forgetDiagnosis();
      renderDoctorEmptyHint(folderRefused);
    }
    throw err;
  }
}

// What the panel counts: an optional check does not make the installation one to check.
function panelOverall(report) {
  const checks = report.checks || [];
  if (!checks.some((check) => check.optional)) return String(report.overall || "ok");
  const states = checks.filter((check) => !check.optional).map((check) => check.status);
  if (states.includes("error")) return "error";
  return states.includes("warn") ? "warn" : "ok";
}

function renderDoctor(report) {
  DOCTOR_CACHE = report;
  DOCTOR_LOADED = true;
  DOCTOR_DUE = false;
  // Drawn after any failed state read: the next answer of the panel must not drop it.
  DIAGNOSIS_OLD = false;
  const badge = document.getElementById("doctor-overall-badge");
  const overall = panelOverall(report);
  badge.textContent = formatText(i18nText("doctor.overall_label"), {
    status: doctorStatusLabel(overall)
  });
  badge.className = "badge " + (overall === "error"
    ? "badge-err" : (overall === "warn" ? "badge-warn" : "badge-ok"));
  badge.hidden = false;
  const checks = report.checks || [];
  const toDo = checks.filter(isToDo);
  const errors = checks.filter((check) => check.status === "error");
  const others = toDo.concat(checks.filter((check) => check.status !== "error" &&
    !isToDo(check) && !check.optional && (check.status !== "ok" || check.manual_step)));
  const passed = checks.filter((check) => !errors.includes(check) && !others.includes(check));
  // The live region says the verdict alone: thirty checks read aloud would be noise.
  document.getElementById("doctor-output").textContent = errors.length || others.length
    ? formatText(i18nText("doctor.verdict_todo"),
      { errors: errors.length, others: others.length })
    : i18nText("doctor.verdict_clean");
  const box = document.getElementById("doctor-checks");
  box.replaceChildren();
  const problems = errors.concat(others);
  if (problems.length) {
    const heading = document.createElement("h3");
    heading.textContent = formatText(i18nText("doctor.problems_title"),
      { count: problems.length });
    box.appendChild(heading);
    box.appendChild(doctorList(problems));
  }
  if (passed.length) {
    const block = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = pluralText("doctor.passed", passed.length, {});
    block.appendChild(summary);
    block.appendChild(doctorList(passed));
    box.appendChild(block);
  }
  box.hidden = !checks.length;
}

// One check: a word in a badge, its name, what was found and what to do.
function doctorItem(check) {
  const toDo = isToDo(check);
  let status = check.manual_step
    ? i18nText("doctor.status_manual") : doctorStatusLabel(check.status);
  if (toDo) status = i18nText("doctor.status_todo");
  let kind = toDo || check.manual_step ? "warn" : check.status;
  if (check.optional) {
    status = doctorStatusLabel("ok");
    kind = "ok";
  }
  const item = document.createElement("li");
  item.className = "doctor-item";
  item.appendChild(createBadge(kind, status));
  const name = document.createElement("strong");
  name.textContent = " " + (i18nText("doctor.check_" + check.name) || check.name);
  item.appendChild(name);
  const found = document.createElement("div");
  found.className = "list-line";
  found.textContent = check.summary;
  item.appendChild(found);
  if (check.remediation) {
    const fix = document.createElement("div");
    fix.className = "list-line";
    fix.textContent = labelled("doctor.remediation_label", check.remediation);
    item.appendChild(fix);
  }
  return item;
}

function doctorList(checks) {
  const list = document.createElement("ul");
  checks.forEach((check) => list.appendChild(doctorItem(check)));
  return list;
}

// An old report leaves with whatever empties the verdict.
function forgetChecks() {
  const box = document.getElementById("doctor-checks");
  if (!box) return;
  box.replaceChildren();
  box.hidden = true;
}

// What a diagnosis proves of the index: damaged, not damaged, or nothing (null).
function diagnosedDamage(report) {
  const check = (report.checks || []).find((item) => item.name === "search_index");
  if (!check) return null;
  if (check.status === "ok") return false;
  return (check.details || {}).damaged === true ? true : null;
}

async function loadDoctor() {
  await loadInto("doctor-output", loadDiagnostics, async () => {
    const report = await fetchDiagnosis("/api/doctor");
    // Before the result is drawn: a state read again drops the one on screen.
    const damaged = diagnosedDamage(report);
    if (damaged !== null && damaged !== shownDamage()) await readStateAgain();
    renderDoctor(report);
  });
}

async function loadDiagnostics() {
  try {
    await loadDoctor();
  } catch (err) {
    // The metrics are not asked for after a failed diagnosis: their box says so too.
    if (!noVault() && !FOLDER_REFUSAL_CODES.includes(err.code)) {
      const line = document.createElement("p");
      line.setAttribute("data-i18n", "app.load_failed");
      line.textContent = i18nText("app.load_failed");
      document.getElementById("doctor-stats-output").replaceChildren(line);
    }
    throw err;
  }
  await loadStats();
}

function renderStats(stats) {
  STATS_CACHE = stats;
  const box = document.getElementById("doctor-stats-output");
  box.replaceChildren();
  const fr = stats.freshness || {};
  const audit = stats.audit || {};
  const policyLabel = i18nText(
    stats.system_policy_active ? "doctor.policy_active" : "doctor.policy_inactive"
  );
  const reviewNeeded = (fr.stale || 0) + (fr.unverified || 0) + (fr.invalid || 0);
  if (reviewNeeded > 0) {
    const warning = document.createElement("p");
    warning.className = "badge badge-warn";
    warning.textContent = pluralText("doctor.stats_review_needed", reviewNeeded, {});
    box.appendChild(warning);
  }
  const yesNo = (flag) => i18nText(flag ? "app.bool_true" : "app.bool_false");
  const listed = (parts, separator) =>
    parts.map((part) => labelled(part[0], part[1])).join(separator);
  appendRows(box, null, [
    [
      i18nText("doctor.stats_notes"),
      stats.total_notes + " (" + listed([
        ["doctor.stats_field_docs", stats.docs_notes],
        ["doctor.stats_field_memory", stats.memory_notes],
        ["doctor.stats_field_runbooks", stats.runbook_notes]
      ], ", ") + ")"
    ],
    [
      i18nText("doctor.stats_freshness"),
      listed([
        ["doctor.stats_field_fresh", fr.fresh || 0],
        ["doctor.stats_field_stale", fr.stale || 0],
        ["doctor.stats_field_unverified", fr.unverified || 0],
        ["doctor.stats_field_invalid", fr.invalid || 0]
      ], "; ")
    ],
    [
      i18nText("doctor.stats_audit"),
      listed([
        ["doctor.stats_field_ops", audit.total_operations || 0],
        ["doctor.stats_field_notes", audit.unique_notes_modified || 0],
        ["doctor.stats_field_chain_verified", yesNo(audit.chain_verified)]
      ], "; ")
    ],
    [
      i18nText("doctor.stats_governance"),
      listed([
        ["doctor.stats_field_read_only", yesNo(stats.read_only)],
        ["doctor.stats_field_durability", translateChoice("durability", stats.durability)],
        ["doctor.stats_field_redaction", translateChoice("redaction", stats.secret_redaction)],
        ["doctor.stats_field_policy", policyLabel]
      ], "; ")
    ]
  ]);
}

async function loadStats() {
  await loadInto("doctor-stats-output", loadStats,
    async () => renderStats(await fetchDiagnosis("/api/stats")));
}

async function downloadAuditExport(fmt) {
  const res = await apiCall("/api/audit/export?format=" + encodeURIComponent(fmt));
  const blob = new Blob([res.content || ""], { type: res.content_type || "text/plain" });
  const link = document.createElement("a");
  const url = URL.createObjectURL(blob);
  link.href = url;
  link.download = res.filename || ("datacron-audit-export." + fmt);
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  const exportMessages = [pluralText("history.export_done", res.count, {
    format: String(res.format || fmt).toUpperCase()
  })];
  if (res.chain_verified === false) {
    exportMessages.push(i18nText("history.export_chain_broken"));
  }
  if (res.omitted_count > 0) {
    exportMessages.push(pluralText("history.export_omitted", res.omitted_count, {}));
  }
  setStatus(exportMessages.join(" "));
}

// Memory inbox state: the rows loaded so far, the review-state hash the next mark must
// present, and the row whose diff is open.
const INBOX_ROW_ID_PREFIX = "inbox-row-";
const INBOX = {
  rows: [], total: 0, stateHash: null, writesEnabled: false, selected: null, loaded: false,
  diff: null, filtered: false, unreviewedOnly: true, tools: [], actors: [],
  // The typed filters the rows were asked with, and the note a restore just put back.
  applied: null, params: "", activeFilters: 0, restored: ""
};
const INBOX_TEXT_FILTERS = ["inp-inbox-note", "inp-inbox-tool", "inp-inbox-actor"];

function typedFilters() {
  return JSON.stringify(INBOX_TEXT_FILTERS.map(
    (id) => document.getElementById(id).value.trim()));
}

// A filter typed and not applied yet: the rows on screen are not those it names.
function notePendingFilters() {
  FILTERS_PENDING = INBOX.loaded && INBOX.applied !== null && typedFilters() !== INBOX.applied;
}

// A filter left is applied once the click that left its field has been handled: a button
// that a load disables would never receive it.
const FILTER_APPLY_DELAY_MS = 10;
let FILTER_APPLY_TIMER = null;
let POINTER_HELD = false;

// Waits for the pointer and for a running action. A field the person is back in waits
// until it is left again.
function applyFilterSoon(field, apply) {
  clearTimeout(FILTER_APPLY_TIMER);
  FILTER_APPLY_TIMER = setTimeout(() => {
    // Waited for first: until the first load ends there are no rows to differ from.
    if (BUSY || POINTER_HELD) {
      applyFilterSoon(field, apply);
      return;
    }
    notePendingFilters();
    if (!FILTERS_PENDING || (field && document.activeElement === field)) return;
    apply();
  }, FILTER_APPLY_DELAY_MS);
}

// Words are compared without case nor accents, as the server compares them.
function foldText(text) {
  return String(text || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
}

// Clears every filter but the one that shows what is left to review.
function clearInboxFilters() {
  document.getElementById("sel-inbox-since").value = "all";
  ["inp-inbox-note", "inp-inbox-tool", "inp-inbox-actor"].forEach((id) => {
    document.getElementById(id).value = "";
  });
}

// The filters of the count shown on Home.
function resetInboxFilters() {
  document.getElementById("chk-inbox-unreviewed").checked = true;
  clearInboxFilters();
}

function inboxFilterParams(offset) {
  const params = new URLSearchParams();
  params.set("unreviewed", document.getElementById("chk-inbox-unreviewed").checked
    ? "true" : "false");
  params.set("since", document.getElementById("sel-inbox-since").value);
  [["note", "inp-inbox-note"], ["tool", "inp-inbox-tool"], ["actor", "inp-inbox-actor"]]
    .forEach(([name, id]) => {
      const value = document.getElementById(id).value.trim();
      if (value) params.set(name, value);
    });
  if (offset) params.set("offset", String(offset));
  // The rows show words: a typed word stands for the tools it names.
  const typed = foldText(params.get("tool"));
  const named = typed ? INBOX.tools.filter((tool) =>
    foldText(tool).includes(typed) || foldText(toolWord(tool)).includes(typed) ||
    (tool === ARCHIVE_MARK_OP && typed !== ARCHIVE_TOOL_NAME &&
      ARCHIVE_TOOL_NAME.includes(typed))) : [];
  if (named.length) {
    params.delete("tool");
    params.set("tools", named.join(","));
  }
  return params;
}

function inboxSelectedRow() {
  return INBOX.rows.find((row) => row.operation_id === INBOX.selected) || null;
}

function inboxRowElement(operationId) {
  const rows = Array.from(document.querySelectorAll("#inbox-list [data-operation-id]"));
  return rows.find((el) => el.getAttribute("data-operation-id") === operationId) || null;
}

// Focus the row of a change, or the list itself when that row is gone.
function focusInboxRow(operationId) {
  const target = (operationId && inboxRowElement(operationId)) ||
    document.getElementById("inbox-list");
  target.focus({ preventScroll: true });
}

// On a narrow window the detail sits below the list: show it without moving the focus.
function bringIntoView(id) {
  const el = document.getElementById(id);
  if (!el || typeof el.getBoundingClientRect !== "function") return;
  const top = el.getBoundingClientRect().top;
  if (top < 0 || top > window.innerHeight / 2) el.scrollIntoView({ block: "start" });
}

// Seen on focus only: the keyboard goes from a row to its detail without the rows below.
function skipLink(key, targetId) {
  const link = document.createElement("button");
  link.type = "button";
  link.className = "skip-link";
  link.textContent = i18nText(key);
  link.addEventListener("click", () => {
    document.getElementById(targetId).focus();
    bringIntoView(targetId);
  });
  return link;
}

function inboxRowStateKey(row) {
  // The person's own restores are never to review, taken back or not.
  if (row.own) return row.undone ? "inbox.row_undone" : "inbox.row_own";
  if (row.undone) {
    return row.reviewed || row.taken_back ? "inbox.row_undone" : "inbox.row_undone_unreviewed";
  }
  return row.reviewed ? "inbox.row_reviewed" : "inbox.row_unreviewed";
}

function rowsToReview() {
  return INBOX.rows.filter((row) => !row.reviewed && !row.own && !row.taken_back);
}

// The changes on screen still to review: the only ones a bulk mark names.
function shownToReview() {
  return rowsToReview().map((row) => row.operation_id).slice(0, INBOX_MARK_MAX);
}

// What a bulk mark of so many changes leaves to review, or nothing.
function leftToReview(named) {
  let left = 0;
  if (INBOX.unreviewedOnly) left = INBOX.total - named;
  else if (INBOX.rows.length < INBOX.total) return i18nText("inbox.review_all_left_unknown");
  else left = rowsToReview().length - named;
  if (left <= 0) return "";
  return INBOX.filtered ? pluralText("inbox.review_all_left_filtered", left, {})
    : pluralText("inbox.review_all_left", left, {});
}

function renderReviewAll() {
  const button = document.getElementById("btn-inbox-review-all");
  const count = shownToReview().length;
  const label = pluralText("inbox.review_all", count, {});
  button.textContent = label;
  button.setAttribute("aria-label", label);
  button.hidden = !count;
  renderFilterState();
}

// What the filters are doing, said while their fields are folded away.
function renderFilterState() {
  notePendingFilters();
  const active = INBOX.loaded ? INBOX.activeFilters : 0;
  document.getElementById("inbox-filters-summary").textContent = active
    ? pluralText("inbox.filters_active", active, {}) : i18nText("inbox.filters_more");
  const hint = document.getElementById("inbox-filter-pending");
  const pending = FILTERS_PENDING && !document.getElementById("btn-inbox-review-all").hidden;
  hint.textContent = pending ? i18nText("app.disabled_filter_pending") : "";
  hint.hidden = !pending;
}

function fillOptions(listId, values) {
  const list = document.getElementById(listId);
  list.replaceChildren();
  values.forEach((value) => {
    const option = document.createElement("option");
    option.value = value;
    option.label = listId === "inbox-tool-options" ? toolWord(value) : actorWord(value);
    list.appendChild(option);
  });
}

// An empty list says why: filters that hide changes are not "nothing to review".
function renderInboxEmpty(list) {
  if (!INBOX.filtered) {
    list.textContent = i18nText(INBOX.unreviewedOnly ? "inbox.empty" : "inbox.empty_all");
    return;
  }
  const line = document.createElement("p");
  line.textContent = i18nText("inbox.empty_filtered");
  const clear = document.createElement("button");
  clear.type = "button";
  clear.className = "btn";
  clear.textContent = i18nText("inbox.clear_filters");
  clear.addEventListener("click", () => runAction(clear, async () => {
    clearInboxFilters();
    await loadInbox(false);
    focusAfterAction(list);
  }));
  list.replaceChildren(line, clear);
}

// No folder was chosen yet: a list then has nothing to be empty about.
function noVault() {
  const rdy = APP_STATE && APP_STATE.readiness;
  return Boolean(rdy && rdy.vault_ready === false && !rdy.folder_missing);
}

function renderInboxList() {
  const list = document.getElementById("inbox-list");
  const active = document.activeElement;
  const focusedId = active && active !== list && list.contains(active)
    ? active.getAttribute("data-operation-id") : null;
  list.replaceChildren();
  if (noVault()) {
    sayChooseFolder(list);
    document.getElementById("inbox-summary").textContent = "";
    document.getElementById("btn-inbox-more").hidden = true;
    document.getElementById("inbox-writes-hint").hidden = true;
    document.getElementById("btn-inbox-review-all").hidden = true;
    return;
  }
  // With a folder gone, nothing can be said about what there is to review.
  const missing = Boolean(APP_STATE && APP_STATE.readiness && APP_STATE.readiness.folder_missing);
  if (!INBOX.rows.length) {
    if (missing) list.textContent = "";
    else renderInboxEmpty(list);
  }
  INBOX.rows.forEach((row, index) => {
    const item = document.createElement("button");
    item.type = "button";
    item.setAttribute("data-operation-id", row.operation_id);
    item.className = "list-item" + (row.operation_id === INBOX.selected ? " selected" : "");
    if (row.operation_id === INBOX.selected) item.setAttribute("aria-current", "true");
    const idBase = INBOX_ROW_ID_PREFIX + index;
    const title = document.createElement("span");
    title.id = idBase + "-title";
    title.className = "list-line";
    title.textContent = row.title || row.rel_path;
    const state = document.createElement("span");
    state.id = idBase + "-state";
    // The words say it; the colour only makes what waits easier to find.
    state.className = "list-line list-meta" +
      (inboxRowStateKey(row) === "inbox.row_unreviewed" ? " to-review" : "");
    state.textContent = i18nText(inboxRowStateKey(row));
    const meta = document.createElement("span");
    meta.id = idBase + "-meta";
    meta.className = "list-line list-meta";
    meta.textContent = changeLine(row, row.own);
    item.title = row.timestamp;
    item.setAttribute("aria-labelledby", title.id + " " + state.id);
    item.setAttribute("aria-describedby", meta.id);
    item.appendChild(title);
    item.appendChild(state);
    item.appendChild(meta);
    item.addEventListener("click", () => runAction(null, async () => {
      await openInboxRow(row.operation_id);
      bringIntoView("inbox-detail");
    }));
    list.appendChild(item);
    if (row.operation_id === INBOX.selected) {
      list.appendChild(skipLink("inbox.go_to_change", "inbox-detail-title"));
    }
  });
  renderReviewAll();
  document.getElementById("inbox-summary").textContent = missing ? "" : formatText(
    i18nText("inbox.summary"), { returned: INBOX.rows.length, total: INBOX.total });
  document.getElementById("btn-inbox-more").hidden = INBOX.rows.length >= INBOX.total;
  const writes = document.getElementById("inbox-writes-hint");
  writes.hidden = INBOX.writesEnabled;
  // In read-only mode the write box is not the cause, and ticking it would change nothing.
  const readOnly = serverGates().readOnly;
  writes.setAttribute("data-i18n",
    readOnly ? "inbox.writes_read_only_hint" : "inbox.writes_disabled_hint");
  writes.textContent = i18nText(
    readOnly ? "inbox.writes_read_only_hint" : "inbox.writes_disabled_hint");
  if (focusedId) focusInboxRow(focusedId);
  else if (active === list) list.focus({ preventScroll: true });
}

function renderInboxDiff(result) {
  const box = document.getElementById("inbox-diff");
  const note = document.getElementById("inbox-detail-note");
  box.replaceChildren();
  box.hidden = true;
  note.textContent = "";
  const after = document.getElementById("inbox-diff-after");
  after.textContent = "";
  after.hidden = true;
  renderTechnical(result);
  if (result.status === "unavailable") {
    note.textContent = i18nText("inbox.diff_unavailable");
    return;
  }
  if (result.status === "too_large") {
    note.textContent = i18nText("inbox.diff_too_large");
    return;
  }
  if (result.status === "created") {
    box.hidden = !result.text;
    let key = result.text ? "inbox.diff_created" : "inbox.diff_created_empty";
    if (result.text_lost) {
      key = result.edited_since ? "inbox.diff_created_edited" : "inbox.diff_created_lost";
    }
    note.textContent = i18nText(key);
    // Said after the text: two sentences glued after a colon read as one.
    if (result.has_header) {
      after.textContent = i18nText("inbox.diff_created_header");
      after.hidden = false;
    }
    box.textContent = result.text;
  } else if (result.status === "earlier") {
    box.hidden = !result.text;
    note.textContent = i18nText(result.text ? "inbox.diff_earlier" : "inbox.diff_earlier_empty");
    box.textContent = result.text;
  } else {
    // The text first; the header lines are announced below, never silently left out.
    const blocks = result.text_changes || [];
    box.hidden = !blocks.length;
    blocks.forEach((block) => {
      const kind = "diff-line " + (block.kind === "added" ? "diff-add" : "diff-del");
      appendDiffLine(box, kind, block.section
        ? formatText(i18nText("inbox.text_block_" + block.kind + "_in"),
          { section: block.section })
        : i18nText("inbox.text_block_" + block.kind));
      block.text.split("\\n").forEach((line) => appendDiffLine(box, kind, line));
    });
    if (result.redacted_change_only) {
      note.textContent = i18nText("inbox.diff_redacted_change_only");
    } else if (result.line_endings_only) {
      note.textContent = i18nText("inbox.diff_line_endings_only");
    } else if (result.blank_lines_only) {
      note.textContent = result.technical_changed
        ? i18nText("inbox.diff_blank_in_text") + " " + changeSummary(result, true)
        : i18nText("inbox.diff_blank_only");
    } else if (!result.diff) {
      note.textContent = i18nText("inbox.diff_empty");
    } else {
      note.textContent = changeSummary(result);
    }
  }
  const cut = result.status === "created" || result.status === "earlier"
    ? result.text_truncated
    : (result.truncated || result.text_truncated);
  if (cut) note.textContent += " " + i18nText("inbox.diff_truncated");
}

function appendDiffLine(box, className, text) {
  const span = document.createElement("span");
  span.className = className;
  span.textContent = text === "" ? " " : text;
  box.appendChild(span);
}

// Counts of text lines, then what changed outside the text.
function changeSummary(result, afterText) {
  const textChanged = Boolean(result.text_added || result.text_removed);
  const parts = [];
  if (textChanged) {
    parts.push(inboxPlural("inbox.diff_added", result.text_added) + ", " +
      inboxPlural("inbox.diff_removed", result.text_removed) + ".");
  }
  if (result.technical_changed) {
    parts.push(i18nText(textChanged || afterText
      ? "inbox.technical_too" : "inbox.technical_only"));
    const values = (result.technical_values || []).map(headerChange).join("; ");
    const fields = values || (result.technical_fields || []).join(", ") ||
      (result.technical_date_only ? i18nText("inbox.technical_date") : "");
    if (fields) parts.push(formatText(i18nText("inbox.technical_fields"), { fields: fields }));
  }
  // A diff with no line counted, such as a byte order mark removed before the header.
  if (!parts.length) return i18nText("inbox.technical_only");
  return parts.join(" ");
}

// One header value in words.
function headerValue(value) {
  if (value === null || (Array.isArray(value) && !value.length) || value === "") {
    return i18nText("inbox.value_none");
  }
  if (typeof value === "boolean") return i18nText(value ? "inbox.value_yes" : "inbox.value_no");
  if (Array.isArray(value)) return value.map(headerValue).join(", ");
  if (typeof value !== "object") return String(value);
  // A value the server shortened says so, and a long list says how much it leaves out.
  if (value.items) {
    return pluralText("inbox.value_more", value.more,
      { items: value.items.map(headerValue).join(", ") });
  }
  return formatText(i18nText("inbox.value_cut"), { value: value.cut });
}

// A header field by its plain name, with what it held before and holds now.
function headerChange(change) {
  return formatText(i18nText("inbox.technical_change"), {
    name: i18nText("inbox.field_" + change.field) || change.field,
    old: headerValue(change.old), new: headerValue(change.new)
  });
}

// The exact facts and the whole diff, header included, folded away.
function renderTechnical(result) {
  const row = inboxSelectedRow();
  const holder = document.getElementById("inbox-technical");
  const full = document.getElementById("inbox-full-diff");
  full.replaceChildren();
  full.hidden = true;
  holder.hidden = !row;
  const facts = row ? [
    ["inbox.detail_when", row.timestamp], ["inbox.detail_tool", row.tool],
    ["inbox.detail_actor", row.actor], ["inbox.detail_path", row.rel_path]
  ].filter(([_key, value]) => value)
    .map(([key, value]) => formatText(i18nText(key), { value: value })) : [];
  document.getElementById("inbox-technical-meta").textContent = facts.join(" | ");
  if (result && result.status === "created") {
    full.hidden = false;
    full.textContent = result.content;
    return;
  }
  const lines = result && result.diff ? result.diff.split("\\n") : [];
  full.hidden = !lines.length;
  lines.forEach((line, index) => {
    let kind = "diff-line";
    let text = line;
    if (index < 2) {
      kind += " diff-meta";
      text = line.slice(0, 4) + i18nText(index ? "inbox.diff_after" : "inbox.diff_before");
    } else if (line.startsWith("+")) kind += " diff-add";
    else if (line.startsWith("-")) kind += " diff-del";
    else if (line.startsWith("@")) kind += " diff-hunk";
    appendDiffLine(full, kind, text);
  });
}

function pluralText(keyPrefix, count, extraParams) {
  const rule = new Intl.PluralRules(document.documentElement.lang || "en").select(count);
  const suffix = rule === "one" ? "_one" : "_other";
  return formatText(i18nText(keyPrefix + suffix), Object.assign({ count: count }, extraParams));
}

function inboxPlural(keyPrefix, count) {
  return pluralText(keyPrefix, count, {});
}

function clearInboxDetail() {
  INBOX.selected = null;
  INBOX.diff = null;
  const box = document.getElementById("inbox-diff");
  box.replaceChildren();
  box.hidden = true;
  const after = document.getElementById("inbox-diff-after");
  after.textContent = "";
  after.hidden = true;
  document.getElementById("inbox-detail-note").textContent = i18nText("inbox.diff_hint");
  renderTechnical(null);
  renderInboxActions("");
}

function forgetInbox() {
  INBOX.loaded = false;
  INBOX.rows = [];
  INBOX.total = 0;
  INBOX.stateHash = null;
  INBOX.applied = null;
  INBOX.restored = "";
  clearInboxDetail();
  document.getElementById("inbox-summary").textContent = "";
  document.getElementById("btn-inbox-more").hidden = true;
  document.getElementById("inbox-writes-hint").hidden = true;
  document.getElementById("btn-inbox-review-all").hidden = true;
}

// Redraws what the inbox shows from its held state, so a language switch retranslates it.
function renderInboxAll() {
  if (!INBOX.loaded) return;
  renderInboxList();
  if (INBOX.diff) {
    renderInboxDiff(INBOX.diff);
    renderInboxActions(INBOX.diff.status);
  } else {
    clearInboxDetail();
  }
}

function renderInboxActions(diffStatus) {
  const row = inboxSelectedRow();
  const reviewBtn = document.getElementById("btn-inbox-review");
  const revertBtn = document.getElementById("btn-inbox-revert");
  const hint = document.getElementById("inbox-revert-hint");
  hint.hidden = true;
  hint.textContent = "";
  const path = document.getElementById("inbox-file-path");
  const copyBtn = document.getElementById("btn-copy-inbox-path");
  path.hidden = true;
  path.textContent = "";
  copyBtn.hidden = true;
  document.getElementById("btn-inbox-back").hidden = !row;
  document.getElementById("inbox-detail-title").textContent = row
    ? (row.title || row.rel_path) : i18nText("inbox.diff_title");
  document.getElementById("btn-inbox-see-restore").hidden = Boolean(row) || !INBOX.restored;
  if (!row) {
    reviewBtn.hidden = true;
    revertBtn.hidden = true;
    return;
  }
  const reviewKey = row.reviewed ? "inbox.mark_unreviewed" : "inbox.mark_reviewed";
  reviewBtn.textContent = i18nText(reviewKey);
  reviewBtn.setAttribute("aria-label", i18nText(reviewKey + "_aria"));
  // The person's own restores, and what they took back, are never to review.
  reviewBtn.hidden = Boolean(row.own || row.taken_back) && !row.reviewed;
  revertBtn.hidden = !row.can_revert;
  let key = "";
  if (row.undone) key = "inbox.undone_hint";
  else if (row.content_hash === null) key = "inbox.revert_missing";
  else if (diffStatus === "created") key = "inbox.revert_unavailable_creation";
  else if (row.at_earlier_text) key = "inbox.revert_already";
  else if (diffStatus === "unavailable" && !row.can_revert && INBOX.writesEnabled) {
    key = "inbox.revert_unavailable_history";
  }
  if (key) {
    hint.textContent = i18nText(key);
    hint.hidden = false;
  }
  // A creation is removed by hand: give the whole path, with the root it really has.
  const filePath = diffStatus === "created" && INBOX.diff ? INBOX.diff.file_path : "";
  if (filePath) {
    path.textContent = filePath;
    path.hidden = false;
    copyBtn.hidden = false;
  }
}

async function openInboxRow(operationId) {
  INBOX.selected = operationId;
  INBOX.restored = "";
  renderInboxList();
  let result = null;
  try {
    result = await apiCall(
      "/api/inbox/diff?operation_id=" + encodeURIComponent(operationId));
  } catch (err) {
    clearInboxDetail();
    renderInboxList();
    throw err;
  }
  INBOX.diff = result;
  renderInboxDiff(result);
  renderInboxActions(result.status);
}

async function loadInbox(append) {
  const offset = append ? INBOX.rows.length : 0;
  const list = document.getElementById("inbox-list");
  if (!append && !INBOX.rows.length) list.textContent = i18nText("app.loading");
  // Further rows follow the filters of those on screen, never filters typed since.
  const further = append && INBOX.applied !== null;
  const params = further ? new URLSearchParams(INBOX.params) : inboxFilterParams(offset);
  if (further) params.set("offset", String(offset));
  const asked = further ? INBOX.applied : typedFilters();
  let res = null;
  try {
    res = await apiCall("/api/inbox?" + params.toString());
  } catch (err) {
    // Rows already shown stay when only the next ones fail.
    if (!append) {
      forgetInbox();
      LOAD_FAILED["inbox-list"] = !noVault();
      if (FOLDER_REFUSAL_CODES.includes(err.code)) list.textContent = "";
      else if (configStops("inbox-list")) {
        renderConfigInvalid(list);
        throw new Error(i18nText("app.config_invalid_page"));
      } else renderLoadFailure(list, () => loadInbox(false));
    }
    throw err;
  }
  delete LOAD_FAILED["inbox-list"];
  const firstAppended = append && res.operations.length ? res.operations[0].operation_id : null;
  takeInbox(res, params, asked, append);
  if (firstAppended && INBOX.rows.length >= INBOX.total) focusInboxRow(firstAppended);
}

// Holds what the server answered and draws it.
function takeInbox(res, params, asked, append) {
  INBOX.rows = append ? INBOX.rows.concat(res.operations) : res.operations;
  INBOX.applied = asked;
  const kept = new URLSearchParams(params.toString());
  kept.delete("offset");
  kept.delete("limit");
  INBOX.params = kept.toString();
  INBOX.activeFilters = ["note", "actor"].filter((name) => params.has(name)).length +
    (params.has("tool") || params.has("tools") ? 1 : 0) +
    ((params.get("since") || "all") !== "all" ? 1 : 0);
  INBOX.total = res.total;
  INBOX.stateHash = res.state_hash;
  INBOX.writesEnabled = Boolean(res.writes_enabled);
  INBOX.loaded = true;
  // What the rows were asked with: the fields may be edited before the next load.
  INBOX.unreviewedOnly = params.get("unreviewed") === "true";
  INBOX.filtered = INBOX.activeFilters > 0;
  INBOX.tools = res.tools || [];
  INBOX.actors = res.actors || [];
  fillOptions("inbox-tool-options", INBOX.tools);
  fillOptions("inbox-actor-options", INBOX.actors);
  if (!inboxSelectedRow()) clearInboxDetail();
  renderInboxList();
  refreshActionAvailability();
}

// The page opened again: the journal is asked again, and a list that did not change keeps
// its selection, its scroll and what is open. The filter fields are never written.
async function refreshInbox() {
  const params = inboxFilterParams(0);
  const asked = typedFilters();
  params.set("limit",
    String(Math.min(Math.max(INBOX.rows.length, INBOX_PAGE_SIZE), INBOX_MARK_MAX)));
  let res = null;
  try {
    res = await apiCall("/api/inbox?" + params.toString());
  } catch (err) {
    // The load says the failure in the list: the old rows must not pass for current ones.
    await loadInbox(false);
    return;
  }
  const shown = INBOX.rows.slice(0, res.operations.length);
  const beyond = INBOX.rows.length > res.operations.length &&
    res.operations.length < INBOX_MARK_MAX;
  if (asked === INBOX.applied && res.total === INBOX.total && !beyond &&
      JSON.stringify(shown) === JSON.stringify(res.operations)) {
    INBOX.stateHash = res.state_hash;
    return;
  }
  takeInbox(res, params, asked, false);
  if (INBOX.selected) await openInboxRow(INBOX.selected);
}

// The restore just made is the newest one of its note.
async function seeRestore() {
  const path = INBOX.restored;
  document.getElementById("chk-inbox-unreviewed").checked = false;
  clearInboxFilters();
  await loadInbox(false);
  const row = INBOX.rows.find((item) => item.own && item.rel_path === path);
  if (!row) return;
  await openInboxRow(row.operation_id);
  bringIntoView("inbox-detail");
  focusAfterAction(document.getElementById("inbox-detail-title"));
}

async function postInboxReview(row) {
  return postReviewMarks({ operation_id: row.operation_id, reviewed: !row.reviewed });
}

async function postReviewMarks(marks) {
  const body = Object.assign({ expected_state_hash: INBOX.stateHash }, marks);
  try {
    return await apiCall("/api/inbox/review", "POST", body);
  } catch (err) {
    // Marks of different changes commute, so one retry on the state the server reports
    // is safe; a revert never retries this way.
    if (err.status === 409 && err.payload && err.payload.state_hash) {
      body.expected_state_hash = err.payload.state_hash;
      return await apiCall("/api/inbox/review", "POST", body);
    }
    throw err;
  }
}

async function toggleInboxReview() {
  const row = inboxSelectedRow();
  if (!row) return;
  const res = await postInboxReview(row);
  INBOX.stateHash = res.state_hash;
  row.reviewed = res.reviewed;
  loadReviewCount();
  setStatus(i18nText(res.reviewed ? "inbox.marked_reviewed" : "inbox.marked_unreviewed"));
  if (res.reviewed && document.getElementById("chk-inbox-unreviewed").checked) {
    const removedIndex = INBOX.rows.findIndex((item) => item.operation_id === row.operation_id);
    INBOX.rows = INBOX.rows.filter((item) => item.operation_id !== row.operation_id);
    INBOX.total = Math.max(0, INBOX.total - 1);
    clearInboxDetail();
    renderInboxList();
    const nextRow = INBOX.rows[removedIndex] || INBOX.rows[removedIndex - 1];
    focusInboxRow(nextRow ? nextRow.operation_id : null);
    return;
  }
  renderInboxActions(INBOX.diff ? INBOX.diff.status : "");
  renderInboxList();
}

// Exactly the ids on screen: a change written meanwhile has not been seen.
async function reviewShownChanges() {
  const ids = shownToReview();
  notePendingFilters();
  if (!ids.length || FILTERS_PENDING) return;
  // Changes not on screen are not marked: the question says so.
  const question = [pluralText("inbox.review_all_confirm", ids.length, {}),
    leftToReview(ids.length)].filter(Boolean).join(" ");
  if (!window.confirm(question)) return;
  const res = await postReviewMarks({ operation_ids: ids, reviewed: true });
  clearInboxDetail();
  await loadInbox(false);
  loadReviewCount();
  focusAfterAction(document.getElementById("inbox-list"));
  setStatus(pluralText("inbox.review_all_done", res.marked, {}));
}

// What the restore takes with it. The short question only when nothing else is proved.
function revertWarning(row) {
  const parts = [];
  if (row.newer_changes) parts.push(pluralText("inbox.revert_newer", row.newer_changes, {}));
  if (row.edited_outside) parts.push(i18nText("inbox.revert_edited_outside"));
  if (!parts.length && !(row.newer_changes === 0 && row.after_current)) {
    parts.push(i18nText("inbox.revert_unsure"));
  }
  return parts.join("");
}

async function revertInboxRow() {
  const row = inboxSelectedRow();
  if (!row || !row.can_revert) return;
  if (!window.confirm(formatText(i18nText("inbox.revert_confirm"),
      { path: row.rel_path, warning: revertWarning(row) }))) {
    return;
  }
  const position = INBOX.rows.findIndex((item) => item.operation_id === row.operation_id);
  // The rows after this one, then those before, nearest first: the restore may remove some.
  const neighbours = INBOX.rows.slice(position + 1)
    .concat(INBOX.rows.slice(0, position).reverse()).map((item) => item.operation_id);
  // The hash the person saw is sent as it is. A conflict ends the attempt: the list is
  // reloaded for the person to look again, never retried with a fresh hash.
  let res = null;
  try {
    res = await apiCall("/api/inbox/revert", "POST", {
      operation_id: row.operation_id,
      expected_hash: row.content_hash
    });
  } catch (err) {
    await loadInbox(false);
    if (INBOX.selected) await openInboxRow(INBOX.selected);
    if (err.status === 409 && err.payload && err.payload.status === "conflict") {
      setStatus(i18nText("inbox.revert_conflict"), true);
    } else if (err.status === 503) {
      setStatus(i18nText("inbox.revert_busy"), true);
    } else {
      setStatus(err.message, true);
    }
    return;
  }
  let key = "inbox.revert_done";
  if (res.replayed) key = "inbox.revert_replayed";
  else if (!res.indexed) key = "inbox.revert_index_incomplete";
  // The change taken back was on screen: it is reviewed. A mark that fails leaves it
  // to review, and the restore is still done.
  try {
    INBOX.stateHash = (await postReviewMarks(
      { operation_id: row.operation_id, reviewed: true })).state_hash;
  } catch (markErr) {
    // The restore is what is announced.
  }
  await loadInbox(false);
  loadReviewCount();
  if (INBOX.selected) await openInboxRow(INBOX.selected);
  forgetResult("history-output");
  showPanel("history-output", false);
  // The figures of Home changed with the note. A failed read of them undoes nothing.
  try {
    await refreshState("");
  } catch (refreshErr) {
    // The restore is what is announced.
  }
  if (!inboxSelectedRow()) {
    INBOX.restored = row.rel_path;
    renderInboxActions("");
  }
  // The detail keeps the change when it is still listed; otherwise the next row is reached.
  const next = neighbours.find((id) => INBOX.rows.some((item) => item.operation_id === id));
  const review = document.getElementById("btn-inbox-review");
  focusAfterAction(inboxSelectedRow()
    ? (review.hidden ? document.getElementById("inbox-detail-title") : review)
    : (next && inboxRowElement(next)) || document.getElementById("inbox-list"));
  setStatus(key === "inbox.revert_done"
    ? formatText(i18nText("inbox.revert_done_named"), { title: row.title || row.rel_path })
    : i18nText(key));
}

function vaultCfgFieldValues() {
  const written = document.getElementById("txt-excluded").value.split("\\n");
  written.forEach((line, index) => {
    const name = line.trim();
    // One trailing separator is only how a folder is often written: the program drops it.
    const bare = /[\\/\\\\]$/.test(name) ? name.slice(0, -1).trim() : name;
    if (!/[\\/\\\\]/.test(bare) && (bare || !name)) return;
    const failure = new Error(formatText(i18nText("settings.excluded_folders_path"),
      { line: index + 1, name: name }));
    failure.field = "excluded_folders";
    throw failure;
  });
  const excluded = written.map((s) => s.trim()).filter(Boolean);
  const archive = document.getElementById("txt-archive-tags").value
    .split("\\n").map((s) => s.trim()).filter(Boolean);
  let qexp = null;
  try {
    qexp = JSON.parse(document.getElementById("txt-query-exp").value || "{}");
  } catch (err) {
    qexp = null;
  }
  if (qexp === null || typeof qexp !== "object" || Array.isArray(qexp)) {
    const failure = new Error(i18nText("settings.query_expansion_invalid"));
    failure.field = "query_expansion";
    throw failure;
  }
  const notList = Object.keys(qexp).find((word) => !Array.isArray(qexp[word]) ||
    qexp[word].some((term) => typeof term !== "string"));
  if (notList !== undefined) {
    const failure = new Error(formatText(i18nText("settings.query_expansion_lists"),
      { word: notList }));
    failure.field = "query_expansion";
    throw failure;
  }
  return { excluded_folders: excluded, archive_tags: archive, query_expansion: qexp };
}

function vaultCfgResetRequested() {
  return Boolean(VAULT_CFG_BASE && !VAULT_CFG_BASE.valid &&
    document.getElementById("chk-vault-cfg-reset").checked);
}

function settingsPreferencesDirty() {
  if (!APP_STATE || !APP_STATE.profile_snapshot || !APP_STATE.profile_snapshot.profile) {
    return false;
  }
  const prof = APP_STATE.profile_snapshot.profile;
  const durEl = document.getElementById("sel-durability");
  const durability = durEl ? durEl.value : "";
  const durabilityBaseline = serverGates().strictDurability ? "strict" : prof.durability;
  return Boolean(durability && durability !== durabilityBaseline);
}

// An assistant keeps the durability mode written in its entry: say what the entries hold.
function renderDurabilityHint() {
  const hint = document.getElementById("durability-hint");
  const select = document.getElementById("sel-durability");
  if (!hint || !select) return;
  const connected = ((APP_STATE && APP_STATE.mcp_targets) || []).filter((target) =>
    target.registration === "registered_this_vault" ||
    target.registration === "registered_vault_unspecified");
  let key = "";
  // A policy that imposes strict binds every assistant, whatever its entry says.
  if (!serverGates().strictDurability) {
    if (select.value === "strict") {
      if (connected.some((target) => !target.strict)) key = "settings.durability_reconnect";
    } else if (connected.some((target) => target.strict)) {
      key = "settings.durability_stays_strict";
    }
  }
  const content = key ? i18nText(key) : "";
  if (hint.textContent !== content) hint.textContent = content;
  document.getElementById("row-durability-hint").hidden = !key;
}

function updateVaultCfgSaveState() {
  renderDurabilityHint();
  const btn = document.getElementById("btn-save-vault-cfg");
  if (!btn || BUSY) return;
  const invalidConfig = vaultCfgUnusable() && !vaultCfgResetRequested() &&
    !settingsPreferencesDirty();
  btn.disabled = invalidConfig || Boolean(btn.dataset.locked);
}

// What a settings field shows for the loaded VAULT.yaml.
function vaultCfgText(id) {
  const base = VAULT_CFG_BASE.values;
  if (id === "txt-excluded") return base.excluded_folders.join("\\n");
  if (id === "txt-archive-tags") return base.archive_tags.join("\\n");
  return JSON.stringify(base.query_expansion, null, 2);
}

// A file that can be used says nothing: the badge is for what blocks the page.
function renderVaultCfgBadge(vcfg) {
  const el = document.getElementById("lbl-vault-cfg-status");
  const summary = vaultCfgStatus(vcfg);
  setBadge(el, summary.kind, i18nText(summary.key));
  if (summary.kind === "ok" || summary.key === "settings.config_absent") el.hidden = true;
}

// The base of the fields is older than the file when typed text is kept over a change: the
// last state alone says whether the file can be used now.
function vaultCfgUnusable() {
  return Boolean(VAULT_CFG_BASE && !VAULT_CFG_BASE.valid) && configInvalid();
}

// What is typed for a file that cannot be used is not saved unless its reset is asked for.
function lockVaultCfgFields(missing) {
  const unusable = vaultCfgUnusable() && !vaultCfgResetRequested();
  VAULT_CFG_FIELDS.forEach((id) => {
    // With no vault there is no file to fill: the badge says to choose a folder.
    document.getElementById(id).disabled = missing || noVault() || unusable;
  });
}

// With a folder gone the settings cannot be read: defaults must not pass for those of the
// vault. Fields are emptied and locked, except what the person typed; once readable again, a
// field not reloaded from the file gets its loaded value back.
function showVaultCfgReadable(missing, kept) {
  lockVaultCfgFields(missing);
  VAULT_CFG_FIELDS.forEach((id) => {
    const el = document.getElementById(id);
    if (missing && !(id in kept)) {
      el.value = "";
      delete el.dataset.serverValue;
      el.dataset.emptied = "1";
    } else if (!missing && el.dataset.emptied) {
      delete el.dataset.emptied;
      if (!el.value) {
        el.value = vaultCfgText(id);
        el.dataset.serverValue = el.value;
      }
    }
  });
  if (missing) document.getElementById("lbl-cas-hash").textContent = "";
  document.getElementById("vault-cfg-unreadable").hidden = !missing;
}

function renderVaultCfg(vcfg) {
  const values = vcfg.values || {};
  VAULT_CFG_BASE = {
    hash: vcfg.content_hash,
    valid: Boolean(vcfg.valid),
    empty: Boolean(vcfg.empty),
    values: {
      excluded_folders: values.excluded_folders || [],
      archive_tags: values.archive_tags || [],
      query_expansion: values.query_expansion || {}
    }
  };
  VAULT_CFG_FIELDS.forEach((id) => {
    document.getElementById(id).value = vaultCfgText(id);
  });
  document.getElementById("lbl-cas-hash").textContent = vcfg.content_hash;
  const errorsBox = document.getElementById("vault-cfg-errors");
  const errorList = document.getElementById("vault-cfg-error-list");
  const resetRow = document.getElementById("row-vault-cfg-reset");
  errorList.replaceChildren();
  document.getElementById("chk-vault-cfg-reset").checked = false;
  renderVaultCfgBadge(vcfg);
  if (!vcfg.valid) {
    (vcfg.errors || []).forEach((msg) => {
      const item = document.createElement("li");
      item.textContent = msg;
      errorList.appendChild(item);
    });
    errorsBox.hidden = false;
    // A file that could not be read has no hash: nothing is offered in its place.
    resetRow.hidden = vcfg.content_hash === "absent";
  } else {
    errorsBox.hidden = true;
    resetRow.hidden = true;
  }
  updateVaultCfgSaveState();
}

// Fields filled from the server state. Each remembers the value it was given, so that
// a later state never replaces what the user has typed since.
const VAULT_CFG_FIELDS = ["txt-excluded", "txt-archive-tags", "txt-query-exp"];
const PREFERENCE_FIELDS = ["sel-durability"];
const TOPOLOGY_FIELDS = ["inp-vault", "inp-mem-vault", "inp-extra-vaults"];
const STATE_FIELDS = [
  ...TOPOLOGY_FIELDS, ...VAULT_CFG_FIELDS, ...PREFERENCE_FIELDS
];

function fieldValue(el) {
  return el.type === "checkbox" ? String(el.checked) : String(el.value);
}

function setFieldValue(el, value) {
  if (el.type === "checkbox") el.checked = value === "true";
  else el.value = value;
}

function fieldEdited(id) {
  const el = document.getElementById(id);
  return Boolean(el && el.dataset && el.dataset.serverValue !== undefined &&
    fieldValue(el) !== el.dataset.serverValue);
}

const SAVED_SCOPES = {
  "topology": TOPOLOGY_FIELDS,
  "vault-config": VAULT_CFG_FIELDS,
  "preferences": PREFERENCE_FIELDS,
  "settings": [...VAULT_CFG_FIELDS, ...PREFERENCE_FIELDS],
  "vault-paths": ["inp-vault", "inp-mem-vault"],
  "all": STATE_FIELDS
};

// Called for what was just saved or given up: the next state replaces those fields.
function forgetEdits(scope) {
  (SAVED_SCOPES[scope] || []).forEach((id) => {
    const el = document.getElementById(id);
    if (el && el.dataset) delete el.dataset.serverValue;
  });
}

function editedFieldValues() {
  const kept = {};
  STATE_FIELDS.forEach((id) => {
    if (fieldEdited(id)) kept[id] = fieldValue(document.getElementById(id));
  });
  return kept;
}

function rememberServerValues(skipped) {
  STATE_FIELDS.forEach((id) => {
    const el = document.getElementById(id);
    if (el && el.dataset && !skipped.includes(id)) el.dataset.serverValue = fieldValue(el);
  });
}

function renderProfileBanner(snapshot) {
  const banner = document.getElementById("profile-banner");
  const damaged = snapshot.valid === false;
  const notice = damaged
    ? formatText(i18nText("app.banner_profile_invalid"), {
      path: snapshot.config_path,
      errors: (snapshot.errors || []).join("; ")
    })
    : "";
  // An alert region announces each write: a refresh must not repeat the same notice.
  if (banner.textContent !== notice) banner.textContent = notice;
  banner.hidden = !damaged;
}

function backupDate(value) {
  if (!value) return i18nText("home.backup_never");
  return formatWhen(value);
}

const BACKUP_BADGES = {
  ok: "ok", late: "warn", failed: "error", incomplete: "warn", waiting: "warn",
  none: "info", moved: "warn", unreadable: "error"
};
const BACKUP_ATTENTION = ["failed", "incomplete", "late"];
const BACKUP_COPY_STATES = ["ok", "late", "failed", "incomplete"];
const BACKUP_NAMES_SHOWN = 3;

// Why a copy is not offered for a restore: the same words on the card, in the list and
// beside the command.
function backupWhy(why) {
  return i18nText("backups.why_" + why);
}

function newerSentence(newer) {
  return newer ? formatText(i18nText("backups.newer"),
    { date: formatWhen(newer.date), why: backupWhy(newer.why) }) : "";
}

// The complete run that is newer than the copy named, and why it cannot be restored.
function lostSentence(lost) {
  if (!lost) return "";
  let key = lost.why === "missing"
    ? "home.backup_last_missing" : "home.backup_last_refused";
  if (lost.why === "other_disk") key = "home.backup_last_elsewhere";
  return formatText(i18nText(key),
    { date: formatWhen(lost.date), folder: lost.folder, why: backupWhy(lost.why) });
}

// The last complete copy, with its folder only when the server proves it for that copy.
function backupLastCopy(view) {
  // What no setting of today names is still on the disk: said from the list this computer
  // keeps, and no folder is looked at.
  if (view.state === "unreadable") return i18nText("home.backup_earlier_unread");
  if (view.earlier) {
    return pluralText("home.backup_earlier", view.earlier.count,
      { folder: view.earlier.folder });
  }
  const copy = view.last_copy;
  // Waiting for a first run since the choice, a copy made before it is still on a disk.
  const earlierCopy = view.state === "waiting" && copy;
  if (!earlierCopy && !BACKUP_COPY_STATES.includes(view.state)) return "";
  // A folder that is away cannot be looked into: the settings of this computer say what
  // was written there last. A complete copy that is still found elsewhere comes first.
  const usable = copy && !copy.why && !copy.missing && !copy.older;
  const known = backupIsAway(view) && !(copy && copy.check_failed) && !usable &&
    view.last_known;
  if (known && known.other_disk) {
    return formatText(i18nText("home.backup_last_elsewhere_away"),
      { date: copyWhen(known.date), folder: known.folder });
  }
  if (known) {
    return formatText(i18nText(known.only_local
      ? "home.backup_last_local" : "home.backup_last_in"),
    { date: copyWhen(known.date), folder: known.folder });
  }
  if (copy) {
    const words = { date: copyWhen(copy.date), folder: copy.folder,
      light: copy.light_folder, why: copy.why ? backupWhy(copy.why) : "" };
    let key = copy.only_local ? "home.backup_last_local" : "home.backup_last_in";
    if (copy.without_history) key = "home.backup_last_light";
    if (copy.light_folder) key = "home.backup_last_full_light";
    if (copy.older) {
      key = copy.only_local ? "home.backup_older_local" : "home.backup_older_in";
      if (copy.light_folder) key = "home.backup_older_full_light";
    }
    if (copy.why) key = "home.backup_last_refused";
    if (copy.why === "other_disk") key = "home.backup_last_elsewhere";
    if (copy.missing) key = "home.backup_last_missing";
    const failed = copy.check_failed && !copy.check_failed.said
      ? formatText(i18nText("home.backup_check_failed_copy"),
        { date: formatWhen(copy.check_failed.date), folder: copy.check_failed.folder }) : "";
    return [formatText(i18nText(key), words),
      copy.older && copy.without_history ? i18nText("backups.verified_no_history") : "",
      ...notesSentences(cardNotes(view)),
      lostSentence(copy.lost), newerSentence(copy.newer), failed, holdingSentence(copy.holding)]
      .filter(Boolean).join(" ");
  }
  if (view.last_complete) {
    return formatText(i18nText("home.backup_last"), { date: copyWhen(view.last_complete) });
  }
  return i18nText("home.backup_last_none");
}

// What an archive holds of the person's other notes, counted in it, then what its own run
// recorded as left out. Holding some never says that it holds them all.
function notesSentences(notes) {
  if (!notes) return [];
  let held = i18nText("backups.verified_unknown");
  if (notes.held === 0) held = nothingElse(notes) ? "" : i18nText("backups.verified_none");
  else if (notes.held) held = pluralText("backups.verified_held", notes.held, {});
  return [held, notes.left_out
    ? pluralText("backups.verified_left_out", notes.left_out, {}) : ""].filter(Boolean);
}

// Its run left nothing out and no backup holds more: holding none says no lack.
function nothingElse(notes) {
  return notes.left_out === 0 && !notes.lacking;
}

// The line under the card already says that the last backup left files out.
function cardNotes(view) {
  const notes = view.last_copy.notes;
  const said = view.documents_excluded && view.left_out_by_last_run;
  return notes && said ? Object.assign({}, notes, { left_out: null }) : notes;
}

// For a person who lost notes: a backup that holds some, when the one in view holds none.
function holdingSentence(holding) {
  if (!holding) return "";
  const words = { date: formatWhen(holding.date), folder: holding.folder };
  return holding.incomplete
    ? pluralText("backups.other_holds_incomplete", holding.held, words)
    : pluralText("backups.other_holds", holding.held, words);
}

// What the badge says in place of the state of the runs, when the copy to restore is in
// doubt: the runs may be fine and the file not.
const COPY_BADGES = {
  failed_check: ["error", "check_failed"], missing: ["warn", "missing"],
  unreachable: ["warn", "unreachable"], unknown: ["warn", "silent"],
  unseen: ["warn", "silent"], denied: ["warn", "denied"], incomplete: ["warn", "incomplete"],
  other_disk: ["warn", "other_disk"]
};

function backupBadge(view) {
  const copy = view.last_copy;
  if (copy && view.state !== "failed") {
    if (copy.check_failed) return COPY_BADGES.failed_check;
    const why = copy.why || (copy.missing ? "missing" : "") ||
      (copy.lost ? copy.lost.why : "") || (copy.newer ? copy.newer.why : "");
    // "Up to date" over a copy that cannot be found would say the opposite of the line
    // below.
    if (view.state === "ok" && why) return COPY_BADGES[why];
  }
  // A folder chosen again has had no run, which is not to have never run.
  const again = view.state === "waiting" && view.has_archives;
  return [BACKUP_BADGES[view.state], again ? "waiting_again" : view.state];
}

function setLine(id, text) {
  const line = document.getElementById(id);
  line.textContent = text;
  line.hidden = !text;
}

// The option stays on one piece: a line cut at one of its hyphens reads as two options.
function setDocsCommand(command) {
  const line = document.getElementById("backup-docs-command");
  const option = " --include-docs";
  if (command.endsWith(option)) {
    const head = document.createElement("span");
    head.textContent = command.slice(0, 1 - option.length);
    const tail = document.createElement("span");
    tail.className = "nowrap";
    tail.textContent = option.slice(1);
    line.replaceChildren(head, tail);
  } else {
    line.textContent = command;
  }
  line.hidden = !command;
}

// The files an incomplete archive lacks, the first of them by name.
function backupMissingNames(missing) {
  if (!missing) return "";
  const shown = missing.paths.slice(0, BACKUP_NAMES_SHOWN);
  const hidden = missing.count - shown.length;
  const names = shown.join(", ") +
    (hidden > 0 ? " " + pluralText("vaults.sync_more", hidden, {}) : "");
  return formatText(i18nText("home.backup_missing_names"), { names: names });
}

// The date of a copy, with its age once it is no longer of today or yesterday.
function copyWhen(value) {
  const when = new Date(value);
  const said = formatWhen(value);
  if (!value || Number.isNaN(when.getTime())) return said;
  const day = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const days = Math.round((day(new Date()) - day(when)) / 86400000);
  return days < 2 ? said : pluralText("home.backup_when", days, { date: said });
}

// The folder is not there, whatever the reason: one state, and no alarm. An incomplete
// backup keeps its own, which says what is missing.
function backupIsAway(view) {
  return Boolean(view.away) && view.state !== "incomplete";
}

// What to do about a folder that is not there, then what is known about it. No sentence
// names a button that the card does not show.
function backupAwayText(view, runShown, choosable) {
  let key = "home.backup_away_plain";
  if (runShown) key = choosable ? "home.backup_away" : "home.backup_away_run";
  const light = view.destination && view.destination.light;
  let fact = "";
  if (view.away.normal) fact = i18nText("home.backup_away_normal");
  else if (view.away.tried_at) {
    fact = formatText(i18nText(light
      ? "home.backup_away_tried_light" : "home.backup_away_tried"),
    { date: formatWhen(view.away.tried_at) });
  }
  return [i18nText(key), fact].filter(Boolean).join(" ");
}

function backupDestinationText(view) {
  const destination = view.destination;
  if (!destination) return "";
  let key = destination.synced ? "home.backup_to_synced" : "home.backup_to";
  if (destination.light) key = "home.backup_to_light";
  return formatText(i18nText(key),
    { folder: destination.path, local: destination.local_folder });
}

// What a run did not find is there again: a fact of the past, and no alarm.
function backupBackText(view) {
  const light = view.destination && view.destination.light;
  return [formatText(i18nText(light
    ? "home.backup_away_tried_light" : "home.backup_away_tried"),
  { date: formatWhen(view.back.tried_at) }), i18nText("home.backup_back")].join(" ");
}

function renderBackup(backup, readOnly) {
  const view = backup || { state: "none" };
  // Hidden until a state is read: a title over an empty card would say nothing.
  document.getElementById("backup-card").hidden = false;
  const status = document.getElementById("backup-status");
  const away = backupIsAway(view);
  // The server alone says when the reminder the person chose is due.
  const due = Boolean(view.due);
  const back = !away && view.state === "failed" && Boolean(view.back);
  // Only a failed run interrupts a screen reader; the other states are information.
  if (view.state === "failed" && !away && !back) status.setAttribute("role", "alert");
  else status.removeAttribute("role");
  // Read-only mode refuses a choice; the server says when the card cannot offer one.
  const choosable = Boolean(view.can_choose && !readOnly);
  const wayOut = view.state === "failed" && !away ? view.way_out : null;
  // With a button for it, the card gives no command to choose with.
  const byButton = choosable && view.state === "none";
  // The server refuses the run in read-only mode, and the banner says why. A run that
  // cannot succeed before another choice is not offered either.
  const runHidden = Boolean(view.command || view.command_hidden || view.state === "no_vault" ||
    readOnly || wayOut === "accept" || wayOut === "destination" || view.unaccepted);
  let text;
  if (due) {
    text = [i18nText("home.backup_remind_due"),
      away ? backupAwayText(view, !runHidden, choosable) : ""].filter(Boolean).join(" ");
  } else if (away) {
    text = backupAwayText(view, !runHidden, choosable);
  } else if (back) {
    text = backupBackText(view);
  } else if (byButton) {
    text = i18nText("home.backup_none_choose");
  } else if (view.state === "incomplete") {
    text = pluralText("home.backup_incomplete", view.problems || 0, {
      date: backupDate(view.last_success) });
    if (view.late) text += " " + i18nText("home.backup_also_late");
    if (view.missing) text += " " + backupMissingNames(view.missing);
    if (view.away) text += " " + backupAwayText(view, !runHidden, choosable);
  } else if (view.state === "waiting" && view.new_destination &&
    (view.last_copy || view.has_archives)) {
    text = i18nText("home.backup_new_destination");
  } else if (view.state === "waiting" && view.new_destination === false) {
    // The folder has records: that it holds archives is said only when one was seen in it.
    text = i18nText(view.holds_here ? "home.backup_again" : "home.backup_none_since");
  } else {
    // The badge already says that a backup is up to date.
    const key = view.command_hidden ? view.state + "_no_command" : view.state;
    const said = view.state === "ok" || view.state === "late";
    text = said ? "" : formatText(i18nText("home.backup_" + key), {
      date: backupDate(view.last_error_at), reason: view.reason || "", old: view.old || "" });
  }
  // Said where it reads well: a failed or incomplete backup keeps its own sentences.
  const covered = Boolean(view.covered) && (away || view.state === "ok");
  if (covered) {
    text = [text, formatText(i18nText("home.backup_covered_" + view.covered.kind),
      { date: formatWhen(view.covered.created) })].filter(Boolean).join(" ");
  }
  if (view.unaccepted) {
    text = [text, i18nText("home.backup_unaccepted")].filter(Boolean).join(" ");
  }
  // Writing the same text again would make a screen reader repeat the alert.
  if (status.textContent !== text) status.textContent = text;
  // A failed check of a copy stays in the badge: it is true with the disk away too.
  // A due reminder is no failure: it is said as calmly as a folder that is not there.
  const quiet = (due && "late") || (away && "away") || (back && "back");
  let [kind, word] = quiet && !(view.last_copy && view.last_copy.check_failed)
    ? ["info", quiet] : backupBadge(view);
  // "Up to date" would be untrue: the copy is why nothing is asked for.
  if (covered && word === "ok") [kind, word] = ["info", "covered"];
  setBadge(document.getElementById("backup-badge"), kind || "info",
    kind && !PANEL_STOPPED ? i18nText("home.backup_badge_" + word) : "");
  document.getElementById("backup-card").setAttribute("data-state",
    (due && "due") || (away && "away") || view.state);
  setLine("backup-destination", backupDestinationText(view));
  setLine("backup-last", backupLastCopy(view));
  let scope = view.documents_pending ? i18nText("home.backup_docs_pending") : "";
  if (view.documents_excluded) {
    scope = [i18nText(view.left_out_by_last_run
      ? "home.backup_docs_left_out" : "home.backup_docs_excluded"),
    view.docs_command
      ? i18nText(choosable ? "home.backup_docs_choose" : "home.backup_docs_run") : ""]
      .filter(Boolean).join(" ");
  }
  setLine("backup-scope", scope);
  const docsCommand = choosable ? "" : view.docs_command || "";
  setDocsCommand(docsCommand);
  const emptied = document.getElementById("backup-emptied");
  emptied.textContent = (view.emptied || []).join(" ");
  emptied.hidden = !emptied.textContent;
  const command = document.getElementById("backup-command");
  const shownCommand = byButton ? "" : view.command || "";
  command.textContent = shownCommand;
  command.hidden = !shownCommand;
  // A folder name that cannot be shown gives a notice in place of the command.
  const copyable = Boolean(shownCommand) && !view.command_is_notice;
  const docsCopyable = Boolean(docsCommand) && !view.docs_command_is_notice;
  document.getElementById("btn-copy-backup-command").hidden = !copyable;
  document.getElementById("btn-copy-docs-command").hidden = !docsCopyable;
  document.getElementById("backup-command-where").hidden = !(copyable || docsCopyable);
  document.getElementById("backup-help-link").setAttribute("href", BACKUP_HELP_URL.replace(
    "{lang}", document.documentElement.lang === "fr" ? "fr" : "en"));
  const run = document.getElementById("btn-backup-run");
  run.hidden = runHidden;
  const retry = view.state === "failed" && !away && !back;
  run.textContent = i18nText(retry ? "home.backup_retry" : "home.backup_run");
  // A folder chosen and never written to: running is the next thing to do. A reminder
  // that is due makes it so with the disk away too.
  const next = BACKUP_ATTENTION.includes(view.state) || view.state === "waiting" ||
    view.documents_pending;
  run.className = due || (!away && next) ? "btn btn-primary" : "btn";
  // What to do with the disk is read with the button, before it is pressed.
  if (view.away) {
    run.dataset.describedBy = "backup-status";
    run.setAttribute("aria-describedby", "backup-status");
  } else if (run.dataset.describedBy) {
    delete run.dataset.describedBy;
    run.removeAttribute("aria-describedby");
  }
  const accept = document.getElementById("btn-backup-accept");
  accept.hidden = !(choosable && (wayOut === "accept" || view.unaccepted));
  accept.className = "btn btn-primary";
  const choose = document.getElementById("btn-backup-choose");
  choose.hidden = !choosable;
  const chooseKey = view.state === "none" ? "home.backup_choose" : "home.backup_change";
  choose.setAttribute("data-i18n", chooseKey);
  choose.textContent = i18nText(chooseKey);
  choose.className = view.state === "none" || wayOut === "destination"
    ? "btn btn-primary" : "btn";
  // An open block would keep its yes box with no button left to close it.
  if (!choosable) forgetBackupChoice();
  // A row whose button is hidden would still leave its gap in the card.
  const listable = BACKUP_LIST_STATES.includes(view.state);
  BACKUP_REMINDER = (choosable && listable && view.reminder) || null;
  document.getElementById("backup-remind-copies").hidden = !view.copies_count;
  renderBackupReminder();
  document.getElementById("row-backup-list").hidden = !listable;
  // An open list would keep its rows and command with no button left to close it.
  if (!listable) forgetBackupList();
  ["copy-docs-command", "copy-backup-command"].forEach((name) => {
    document.getElementById("row-" + name).hidden =
      document.getElementById("btn-" + name).hidden;
  });
  document.getElementById("row-backup-run").hidden =
    run.hidden && accept.hidden && choose.hidden;
  if (STATE_OLD && !PANEL_STOPPED) markBackupOld();
}

// Where the backups go, chosen from the card. The server decides and stores; the page
// shows the facts of one folder and sends the answers given for that folder only.
let BACKUP_CHOICE = null;
let BACKUP_REVIEW = null;
let BACKUP_CHOICE_ASKED = 0;
// A check answers only for the screen it was asked from.
let BACKUP_REVIEW_ASKED = 0;
let BACKUP_CHOICE_OPENER = "btn-backup-choose";
const BACKUP_OPENERS = ["btn-backup-accept", "btn-backup-choose"];
// The check is no longer that of the settings: it runs again and asks for a new yes.
const BACKUP_CHECK_AGAIN = ["choice_changed", "backup_settings_changed"];
// The lines of the reminder list of the card and the one selected, when it can be changed.
let BACKUP_REMINDER = null;

// The page computes no delay: the server sends the lines to show.
function renderBackupReminder() {
  const reminder = BACKUP_REMINDER;
  // A change while a folder is under review would ask for that review again.
  document.getElementById("row-backup-remind").hidden =
    !reminder || !document.getElementById("backup-choice").hidden;
  if (!reminder) return;
  const value = (days) => days === null ? "" : String(days);
  const list = document.getElementById("sel-backup-remind");
  list.replaceChildren(...reminder.options.map((line) => {
    const option = document.createElement("option");
    option.value = value(line.value);
    // A line without days says that nothing is chosen.
    option.textContent = line.value === 0 ? i18nText("home.backup_remind_never")
      : line.days === null ? i18nText("home.backup_remind_unset")
        : pluralText("home.backup_remind_days", line.days, {});
    return option;
  }));
  list.value = value(reminder.selected);
}

// Saved on change, as the language is: a refusal puts the former line back.
async function saveBackupReminder() {
  const list = document.getElementById("sel-backup-remind");
  const days = list.value === "" ? null : Number(list.value);
  try {
    await apiCall("/api/backup/reminder", "POST",
      { days: days, vault: BACKUP_REMINDER.vault });
  } catch (err) {
    // A backup removed elsewhere, or a panel moved to other notes: the card is read
    // again, and the refusal stays the answer.
    if (err.code === "reminder_gone" || err.code === "reminder_other_vault") {
      await refreshState().catch(() => {});
    }
    renderBackupReminder();
    throw err;
  }
  let stale = "";
  try {
    await refreshState();
  } catch (err) {
    stale = i18nText("vaults.page_not_reloaded");
  }
  setStatus([i18nText("home.backup_remind_saved"), stale].filter(Boolean).join(" "),
    stale ? "warn" : undefined);
}

function forgetBackupReview() {
  BACKUP_REVIEW = null;
  BACKUP_REVIEW_ASKED += 1;
  document.getElementById("backup-review").hidden = true;
  ["chk-backup-yes", "chk-backup-docs", "rad-backup-uploads-yes", "rad-backup-uploads-no"]
    .forEach((id) => { document.getElementById(id).checked = false; });
  document.getElementById("backup-dest-status").textContent = "";
}

function forgetBackupChoice() {
  BACKUP_CHOICE = null;
  BACKUP_CHOICE_ASKED += 1;
  forgetBackupReview();
  document.getElementById("backup-choice").hidden = true;
  BACKUP_OPENERS.forEach((id) => {
    document.getElementById(id).setAttribute("aria-expanded", "false");
  });
  document.getElementById("inp-backup-dest").value = "";
  document.getElementById("backup-dest-rows").replaceChildren();
  document.getElementById("btn-backup-dest-again").hidden = true;
  renderBackupReminder();
}

function closeBackupChoice() {
  forgetBackupChoice();
  const opener = document.getElementById(BACKUP_CHOICE_OPENER);
  (opener.hidden ? document.getElementById("btn-backup-choose") : opener).focus();
}

function openBackupChoice(openerId) {
  const view = (APP_STATE && APP_STATE.backup) || {};
  forgetBackupChoice();
  BACKUP_CHOICE_OPENER = openerId;
  ["inp-backup-dest", "rad-backup-uploads-yes", "chk-backup-yes"].forEach(clearFieldError);
  const field = document.getElementById("inp-backup-dest");
  field.value = view.destination ? view.destination.path : "";
  document.getElementById("backup-choice").hidden = false;
  renderBackupReminder();
  BACKUP_OPENERS.forEach((id) => {
    document.getElementById(id).setAttribute("aria-expanded", "true");
  });
  loadBackupProposals();
  // The same folder, to be accepted: it is looked at without another press.
  if (openerId === "btn-backup-accept") runAction(null, () => checkBackupFolder(false));
  else document.getElementById("backup-choice-title").focus();
}

// Outside the lock of the actions: a silent drive can hold this answer for a long time,
// and the field stays usable meanwhile. "again" says aloud a search the person asked for.
async function loadBackupProposals(again) {
  BACKUP_CHOICE_ASKED += 1;
  const asked = BACKUP_CHOICE_ASKED;
  const status = document.getElementById("backup-dest-status");
  BACKUP_CHOICE = null;
  renderBackupProposals();
  if (again) status.textContent = i18nText("backups.choose_loading");
  let out;
  try {
    out = await apiCall("/api/backup/destinations", "GET", null, true);
  } catch (err) {
    if (asked === BACKUP_CHOICE_ASKED) {
      if (again) status.textContent = i18nText("app.load_failed");
      // Kept: a card drawn again must not say that a search is still running.
      BACKUP_CHOICE = { failed: true };
      renderBackupProposals();
    }
    return;
  }
  if (asked !== BACKUP_CHOICE_ASKED) return;
  BACKUP_CHOICE = out;
  renderBackupProposals();
  if (!again) return;
  status.textContent = out.rows.length
    ? pluralText("backups.choose_found", out.rows.length, {})
    : backupRefusedSentence(out) || i18nText("backups.choose_none");
}

// What the policy refuses is said: a list without it would send the person after disks.
function backupRefusedSentence(list) {
  if (!list.refused) return "";
  const count = list.refused.count;
  const words = { roots: list.refused.roots };
  // Beside proposals, what is refused is not on the screen.
  return list.rows.length
    ? pluralText("backups.choose_refused_more", count, words)
    : pluralText("backups.choose_refused", count, words);
}

function backupProposal(row) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn choice-btn";
  const words = { kind: i18nText("backups.kind_" + row.kind), path: row.path,
    label: row.label };
  if (row.label) {
    // A disk is named as File Explorer names it, its folder below.
    const name = document.createElement("span");
    name.className = "list-line";
    name.textContent = formatText(i18nText(row.current
      ? "backups.choose_row_named_current" : "backups.choose_row_named"), words);
    const folder = document.createElement("span");
    folder.className = "list-line list-meta";
    folder.textContent = row.path;
    button.appendChild(name);
    button.appendChild(folder);
  } else {
    button.textContent = formatText(i18nText(row.current
      ? "backups.choose_row_current" : "backups.choose_row"), words);
  }
  button.disabled = BUSY;
  button.addEventListener("click", () => {
    // A folder written under a running check would not be the one it answers for.
    if (BUSY) {
      setStatus(i18nText("app.busy"));
      return;
    }
    // What was read of another folder is gone before anything else happens.
    forgetBackupReview();
    document.getElementById("inp-backup-dest").value = row.path;
    runAction(button, () => checkBackupFolder(false));
  });
  return button;
}

function renderBackupProposals() {
  const list = BACKUP_CHOICE;
  const box = document.getElementById("backup-dest-rows");
  if (list && list.failed) {
    renderLoadFailure(box, loadBackupProposals);
    document.getElementById("btn-backup-dest-again").removeAttribute("aria-disabled");
    setLine("backup-dest-none", "");
    setLine("backup-dest-hint", "");
    return;
  }
  if (list) box.replaceChildren(...list.rows.map(backupProposal));
  else box.textContent = i18nText("backups.choose_loading");
  // A locked disk is left out of the list without a word: say what to do about one.
  const refused = list ? backupRefusedSentence(list) : "";
  let none = "";
  if (list && list.look_again) {
    if (list.rows.length) none = i18nText("backups.choose_missing");
    else if (!refused) none = i18nText("backups.choose_none");
  }
  setLine("backup-dest-none", [refused, none].filter(Boolean).join(" "));
  // Kept while a search runs: a button that goes takes the keyboard focus with it.
  const again = document.getElementById("btn-backup-dest-again");
  if (list) {
    again.hidden = !list.look_again;
    again.removeAttribute("aria-disabled");
  } else {
    again.setAttribute("aria-disabled", "true");
  }
  setLine("backup-dest-hint", list
    ? formatText(i18nText("backups.folder_hint"), { example: list.example }) : "");
}

function backupUploadsAnswer() {
  if (document.getElementById("rad-backup-uploads-yes").checked) return true;
  return document.getElementById("rad-backup-uploads-no").checked ? false : null;
}

// "keep" checks the folder on screen again with the answers given for it; anything else
// is a folder for which nothing has been answered.
async function checkBackupFolder(keep) {
  const field = document.getElementById("inp-backup-dest");
  const last = keep ? BACKUP_REVIEW : null;
  const body = {
    destination: last ? last.folder : field.value,
    answered_for: last ? last.folder : null,
    uploads: last ? backupUploadsAnswer() : null,
    documents: last && last.documents
      ? document.getElementById("chk-backup-docs").checked : null
  };
  forgetBackupReview();
  const asked = BACKUP_REVIEW_ASKED;
  field.disabled = true;
  let out;
  try {
    out = await apiCall("/api/backup/destination/check", "POST", body);
  } finally {
    field.disabled = false;
  }
  // Closed meanwhile: another vault, or read-only mode.
  if (document.getElementById("backup-choice").hidden || asked !== BACKUP_REVIEW_ASKED) return;
  BACKUP_REVIEW = out;
  renderBackupReview();
  document.getElementById("backup-dest-status").textContent =
    i18nText("backups.checked_folder");
  focusAfterAction(document.getElementById("backup-review-title"));
  bringIntoView("backup-review-title");
}

// One sentence for each former folder, with its own count.
function leftBehindSentences(left) {
  return (left ? [left, ...(left.others || [])] : []).map((place) =>
    pluralText("backups.review_left_behind", place.count, { folder: place.folder }));
}

// Each sentence only when it is true of this folder.
function backupReviewFacts(review) {
  const say = (key, words) => formatText(i18nText(key), words || {});
  const facts = [
    review.exists ? "" : say("backups.review_create"),
    review.moved ? say("backups.review_moved") : "",
    review.other_disk
      ? pluralText("backups.review_other_disk", review.other_disk.count, {}) : "",
    pluralText("backups.review_files", review.files, { size: archiveSize(review.bytes) }),
    say("backups.review_kept", { count: review.kept }),
    review.reminder ? say("backups.review_reminder", { count: review.reminder }) : "",
    say("backups.review_" + review.kind)
  ];
  if (review.synced) {
    // Always said: the yes covers the histories, found today or later.
    facts.push(say(review.git ? "backups.review_git_found" : "backups.review_git_none"));
    if (review.light) {
      facts.push(say("backups.review_light", { local: review.local_folder }));
    } else if (review.local_refused) {
      facts.push(say("backups.review_local_refused"));
    } else if (review.with_history) {
      facts.push(say("backups.review_history"));
    }
    facts.push(review.secrets
      ? pluralText("backups.review_secrets", review.secrets, {})
      : say("backups.review_secrets_none"), say("backups.review_searched"));
  }
  const documents = review.documents;
  if (review.synced && documents && documents.chosen && !documents.count) {
    facts.push(say("backups.review_docs_later"));
  }
  facts.push(...leftBehindSentences(review.left_behind));
  if (review.local_stay) {
    facts.push(say("backups.review_local_stay", { local: review.local_stay }));
  }
  if (review.replaced.length) {
    facts.push(say("backups.review_replaced", { vaults: review.replaced.join(", ") }));
  }
  return facts.filter(Boolean);
}

function renderBackupReview() {
  const review = BACKUP_REVIEW;
  document.getElementById("backup-review").hidden = !review;
  if (!review) return;
  document.getElementById("backup-review-title").textContent =
    formatText(i18nText("backups.review_title"), { folder: review.folder });
  document.getElementById("backup-review-facts").replaceChildren(
    ...backupReviewFacts(review).map((fact) => {
      const line = document.createElement("li");
      line.textContent = fact;
      return line;
    }));
  const documents = review.documents;
  document.getElementById("row-backup-docs").hidden = !documents;
  if (documents) {
    document.getElementById("chk-backup-docs").checked = documents.chosen;
    document.getElementById("backup-docs-label").textContent = documents.count
      ? pluralText("backups.docs_label", documents.count,
        { size: archiveSize(documents.bytes) })
      : i18nText("backups.docs_label_none");
  }
  document.getElementById("backup-question").hidden = !review.question;
  document.getElementById("rad-backup-uploads-yes").checked = review.uploads === true;
  document.getElementById("rad-backup-uploads-no").checked = review.uploads === false;
  document.getElementById("row-backup-yes").hidden = !review.needs_yes;
  // Never ticked in advance, and unticked again whenever its sentence is written anew.
  document.getElementById("chk-backup-yes").checked = false;
  document.getElementById("backup-yes-label").textContent =
    formatText(i18nText("backups.yes_label"), { folder: review.folder });
}

async function saveBackupFolder() {
  const review = BACKUP_REVIEW;
  if (!review) return;
  // What is saved is what the screen shows: an answer changed since the check is checked.
  const documentsShown = document.getElementById("chk-backup-docs").checked;
  if ((review.question && backupUploadsAnswer() !== review.uploads) ||
      (review.documents && documentsShown !== review.documents.chosen)) {
    await checkBackupFolder(true);
    return;
  }
  if (review.question && review.uploads === null) {
    setFieldError("rad-backup-uploads-yes", i18nText("backups.answer_required"));
    return;
  }
  const yes = document.getElementById("chk-backup-yes");
  if (review.needs_yes && !yes.checked) {
    setFieldError("chk-backup-yes", i18nText("backups.yes_required"));
    return;
  }
  let out;
  try {
    out = await apiCall("/api/backup/destination", "POST", {
      destination: review.folder,
      answered_for: review.folder,
      uploads: review.uploads,
      documents: review.documents ? review.documents.chosen : null,
      accept: Boolean(review.needs_yes && yes.checked),
      settings_hash: review.settings_hash,
      review: review.review
    });
  } catch (err) {
    if (BACKUP_CHECK_AGAIN.includes(err.code)) {
      await refreshState();
      // Another vault has closed the block: there is no folder left to check again.
      if (BACKUP_REVIEW && !document.getElementById("backup-choice").hidden) {
        await checkBackupFolder(true);
      }
      err.warn = true;
    }
    throw err;
  }
  let stale = "";
  try {
    await refreshState();
  } catch (err) {
    stale = i18nText("vaults.page_not_reloaded");
  }
  forgetBackupChoice();
  const said = [formatText(i18nText("backups.saved"), { folder: out.folder }),
    out.moved ? i18nText("backups.review_moved") : "",
    ...leftBehindSentences(out.left_behind)].filter(Boolean).join(" ");
  document.getElementById("backup-result").textContent = said;
  const short = formatText(i18nText("backups.saved_short"), { folder: out.folder });
  setStatus([short, stale].filter(Boolean).join(" "), stale ? "warn" : undefined);
  const run = document.getElementById("btn-backup-run");
  focusAfterAction(run.hidden ? document.getElementById("btn-backup-choose") : run);
}

function wireBackupChoice() {
  document.getElementById("sel-backup-remind").addEventListener("change",
    () => runAction(null, saveBackupReminder));
  BACKUP_OPENERS.forEach((id) => {
    document.getElementById(id).addEventListener("click", () => {
      if (!BUSY) openBackupChoice(id);
    });
  });
  const field = document.getElementById("inp-backup-dest");
  const check = document.getElementById("btn-backup-dest-check");
  check.addEventListener("click", () => runAction(check, () => checkBackupFolder(false)));
  field.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter") return;
    ev.preventDefault();
    runAction(check, () => checkBackupFolder(false));
  });
  // The facts on screen are those of the folder that was typed before.
  field.addEventListener("input", forgetBackupReview);
  ["chk-backup-docs", "rad-backup-uploads-yes", "rad-backup-uploads-no"].forEach((id) => {
    document.getElementById(id).addEventListener("change",
      () => runAction(null, () => checkBackupFolder(true)));
  });
  document.getElementById("chk-backup-yes").addEventListener("change",
    () => clearFieldError("chk-backup-yes"));
  const save = document.getElementById("btn-backup-dest-save");
  save.addEventListener("click", () => runAction(save, saveBackupFolder));
  const again = document.getElementById("btn-backup-dest-again");
  again.addEventListener("click", () => {
    if (again.getAttribute("aria-disabled") !== "true") loadBackupProposals(true);
  });
  document.getElementById("btn-backup-dest-cancel")
    .addEventListener("click", closeBackupChoice);
}

// The list of archives of the backup card. The folders are looked at by the server only for
// these requests, which the person makes: never when the page loads.
let BACKUP_LIST = null;
let BACKUP_LIST_ALL = false;
let BACKUP_VERIFIED = null;
let BACKUP_POLL_MS = 2000;
const STATUS_MAX_CHARS = 200;
const BACKUP_ROWS_SHOWN = 5;
const BACKUP_LIST_STATES = ["ok", "late", "failed", "incomplete", "waiting"];
const PRESENCE_BADGES = {
  present: "ok", missing: "error", unreachable: "warn", denied: "warn", unknown: "info",
  other_disk: "info"
};
// Steps of 1024, as "datacron backup list" counts them: one archive has one size.
const SIZE_STEP = 1024;
const SIZE_UNITS = [["backups.size_gb", SIZE_STEP ** 3], ["backups.size_mb", SIZE_STEP ** 2],
  ["backups.size_kb", SIZE_STEP]];

function archiveSize(bytes) {
  const [key, unit] = SIZE_UNITS.find(([_key, size]) => bytes >= size) ||
    SIZE_UNITS[SIZE_UNITS.length - 1];
  const value = (bytes / unit).toLocaleString(document.documentElement.lang || "en",
    { maximumFractionDigits: 1 });
  return formatText(i18nText(key), { size: value });
}

// One backup with its places under it: the two copies of a run are one backup.
function backupRuns(rows) {
  const runs = new Map();
  rows.forEach((row) => {
    const key = row.set || row.name;
    if (!runs.has(key)) runs.set(key, []);
    runs.get(key).push(row);
  });
  return Array.from(runs.values());
}

function copyLine(row, size) {
  const line = document.createElement("div");
  line.className = "list-line";
  // "Complete" never stands alone, nor in green, over an archive that may lack notes.
  const notes = row.notes;
  const some = !notes || (notes.held !== null && !notes.left_out && !notes.lacking);
  line.appendChild(createBadge(row.complete && some ? "ok" : "warn",
    row.complete ? i18nText("backups.complete")
      : pluralText("backups.incomplete", row.problems, {})));
  if (notes) {
    let held = i18nText("backups.notes_unknown");
    if (notes.held === 0) held = i18nText("backups.notes_none");
    else if (notes.held) held = pluralText("backups.notes_held", notes.held, {});
    const doubt = notes.held === null || notes.lacking ||
      (notes.held === 0 && notes.left_out > 0);
    line.appendChild(createBadge(doubt ? "warn" : "info", held));
    if (notes.left_out) {
      line.appendChild(createBadge("warn",
        pluralText("backups.notes_left_out", notes.left_out, {})));
    }
  }
  line.appendChild(createBadge(PRESENCE_BADGES[row.presence],
    i18nText("backups.presence_" + row.presence)));
  if (row.failed_check) {
    line.appendChild(createBadge("error", i18nText("backups.failed_check")));
  }
  if (row.offered) line.appendChild(createBadge("info", i18nText("backups.offered")));
  const where = document.createElement("span");
  where.className = "list-meta";
  where.textContent = [
    formatText(i18nText(row.only_local ? "backups.in_local" : "backups.in_folder"),
      { folder: row.folder }),
    size ? archiveSize(row.size) : "",
    row.history ? "" : i18nText("backups.without_history"), row.name
  ].filter(Boolean).join(" - ");
  line.appendChild(where);
  // The offered copy changes once a check fails: this is the way back for that one.
  if (row.failed_check) line.appendChild(rowCheckButton(row));
  return line;
}

function rowCheckButton(row) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn";
  button.textContent = i18nText("backups.verify_row");
  button.setAttribute("aria-label", formatText(i18nText("backups.verify_row_label"),
    { date: formatWhen(row.created), folder: row.folder }));
  button.addEventListener("click", () => verifyBackup(row.name, true));
  ROW_CHECKS.push(button);
  return button;
}

function archiveItem(run) {
  const item = document.createElement("li");
  // Reachable by the script only: "Show all" leads to the first row it adds.
  item.tabIndex = -1;
  const head = document.createElement("strong");
  const alone = run.length === 1;
  head.textContent = alone
    ? formatText(i18nText("backups.row"),
      { date: formatWhen(run[0].created), size: archiveSize(run[0].size) })
    : formatWhen(run[0].created);
  item.appendChild(head);
  run.forEach((row) => item.appendChild(copyLine(row, !alone)));
  return item;
}

// Each option stays on one piece: a line cut at one of its hyphens reads as two options.
const COMMAND_OPTIONS = /(--(?:memory-vault|vault|dry-run))/;

function setWithWholeOptions(line, text) {
  line.replaceChildren(...text.split(COMMAND_OPTIONS).map((piece, index) => {
    const span = document.createElement("span");
    span.textContent = piece;
    if (index % 2) span.className = "nowrap";
    return span;
  }));
}

// The command to restore the last copy, as a preview that writes nothing.
function restoreCommand(restore) {
  // Double quotes, as the archive has them: a Windows shell keeps single ones in the name.
  const folder = (key) => '"' + i18nText(key) + '"';
  return ["datacron import", restore.archive, "--vault", folder("backups.folder_word"),
    ...(restore.separate_memory
      ? ["--memory-vault", folder("backups.memory_folder_word")] : []),
    "--dry-run"].join(" ");
}

// A check passed, and yet the archive does not hold all of the vault: said as the command
// line says it.
function verifyReserves(out) {
  const held = [];
  if (out.incomplete) held.push(i18nText("backups.verified_incomplete"));
  if (out.emptied) held.push(pluralText("backups.verified_emptied", out.emptied, {}));
  if (out.missing_history) {
    held.push(formatText(i18nText("backups.verified_missing_history"),
      { count: out.missing_history }));
  }
  if (out.history_included === false) held.push(i18nText("backups.verified_no_history"));
  const notes = checkedNotes(out);
  if (notes.left_out) {
    held.push(pluralText("backups.verified_left_out", notes.left_out, {}));
  }
  if (held.length && !out.incomplete) held.unshift(i18nText("backups.verified_partial"));
  // A vault may have no other note: holding none is a reserve only when something shows
  // that notes are missing.
  if (notes.held === 0 && lacksNotes(notes)) held.push(i18nText("backups.verified_none"));
  else if (notes.held === null) held.push(i18nText("backups.verified_unknown"));
  return held;
}

// The check counts the copy it read; what was left out is the record of the last run.
function checkedNotes(out) {
  const recorded = out.notes || {};
  return { held: out.held === undefined ? recorded.held : out.held,
    left_out: recorded.left_out, lacking: recorded.lacking };
}

function lacksNotes(notes) {
  return Boolean(notes.lacking || notes.left_out > 0);
}

// What the check says of the count when it is no reserve.
function countSentence(notes) {
  if (notes.held) return pluralText("backups.verified_held", notes.held, {});
  return notes.held === 0 && !lacksNotes(notes) && !nothingElse(notes)
    ? i18nText("backups.verified_none") : "";
}

// The copy offered is not the newest: every sentence about it says which one it is.
function offeredIsOlder() {
  return Boolean(BACKUP_LIST && BACKUP_LIST.offered && BACKUP_LIST.newer);
}

// The date of the copy a check reads, when it is not of the newest backup.
function olderTarget() {
  return (BACKUP_LIST && BACKUP_LIST.older_target) || null;
}

// Said of the copy that was read, never of the one the list names now: a drive may have
// been connected, or a backup made, since the check started.
function verifiedSentence(out) {
  const list = BACKUP_LIST;
  const rows = (list && list.rows) || [];
  const row = rows.find((item) => item.name === out.name);
  if (offeredIsOlder() && list.offered.name === out.name) {
    return pluralText("backups.verified_offered", out.files, {});
  }
  // The rows are newest first.
  if (row && row.set === rows[0].set) return pluralText("backups.verified", out.files, {});
  const date = out.date || (row && row.created);
  // "Older" is said only when the list shows the copy behind a newer backup.
  const words = { date: formatWhen(date) };
  return row ? pluralText("backups.verified_dated", out.files, words)
    : pluralText("backups.verified_copy", out.files, words);
}

function verifyText(out) {
  if (!out) return "";
  const asked = out.row && out.status !== "verified" ? formatText(i18nText("backups.checked_row"),
    { date: formatWhen(out.row.date), folder: out.row.folder }) : "";
  const which = out.only_local
    ? formatText(i18nText("backups.checked_local"), { folder: out.folder }) : "";
  // A result read again from the list says when it was found: it is not one just made.
  const when = out.checked_at
    ? formatText(i18nText("backups.checked_at"), { date: formatWhen(out.checked_at) }) : "";
  if (out.status === "verified") {
    return [verifiedSentence(out), ...verifyReserves(out),
      countSentence(checkedNotes(out)), which, when]
      .filter(Boolean).join(" ");
  }
  const lang = document.documentElement.lang || "en";
  const text = formatText(i18nText("backups.check_" + out.status),
    { reason: (out.reasons && out.reasons[lang]) || out.reason || "" });
  // Never the copy that has just failed, which an old list may still offer.
  const offered = out.status === "failed" && BACKUP_LIST && BACKUP_LIST.offered &&
    BACKUP_LIST.offered.name !== out.name && BACKUP_LIST.offered;
  const instead = offered ? formatText(i18nText("backups.offered_now"),
    { date: formatWhen(offered.date), folder: offered.folder }) : "";
  return [asked, text, which, when, instead].filter(Boolean).join(" ");
}

function verifyKind(out) {
  return out.status === "verified" && !verifyReserves(out).length ? false : "warn";
}

function renderVerdictLine() {
  // While a check starts, what the list still shows of an earlier one is not its answer.
  const out = BACKUP_VERIFIED ||
    (!BACKUP_CHECKING && BACKUP_LIST && BACKUP_LIST.check) || null;
  document.getElementById("backup-verify-result").textContent =
    BACKUP_CHECKING && !out ? i18nText("backups.checking") : verifyText(out);
  const detail = (out && out.detail) || "";
  document.getElementById("backup-verify-detail").textContent = detail;
  document.getElementById("backup-verify-details").hidden = !detail;
  setLine("backup-restore-choice", restoreChoice(BACKUP_LIST, out));
}

// What the command names, what it holds, and why it is not the newest copy. The reserves
// come right after the copy they are about, never after a sentence about another one.
// A verdict just above about that same copy has said what it holds: not said twice.
function restoreChoice(list, verdict) {
  const offered = list && list.offered;
  // With nothing offered, the sentence comes after the reason, in the hint.
  if (!offered) return "";
  const holding = holdingSentence(list.holding);
  const said = verdict && verdict.status === "verified" && verdict.name === offered.name;
  const about = said ? [] : [
    offered.history === false ? i18nText("backups.verified_no_history") : "",
    ...notesSentences(offered.notes)
  ].filter(Boolean);
  return [
    list.newer || about.length || holding ? formatText(i18nText("backups.restore_choice"),
      { date: formatWhen(offered.date), folder: offered.folder }) : "",
    ...about, newerSentence(list.newer), holding
  ].filter(Boolean).join(" ");
}

function comparedSentence(holding) {
  if (!holding) return "";
  return formatText(i18nText("backups.other_compared"),
    { date: formatWhen(holding.compared) }) + " " + holdingSentence(holding);
}

function renderBackupList() {
  const list = BACKUP_LIST;
  const rows = (list && list.rows) || [];
  const runs = backupRuns(rows);
  const box = document.getElementById("backup-list-rows");
  const summary = document.getElementById("backup-list-summary");
  box.replaceChildren();
  ROW_CHECKS = [];
  summary.textContent = "";
  if (list) {
    summary.textContent = list.state !== "listed" ? i18nText("backups.state_" + list.state)
      : (runs.length ? pluralText("backups.count", runs.length, {})
        : i18nText("backups.empty"));
  }
  if (runs.length) {
    const items = document.createElement("ul");
    (BACKUP_LIST_ALL ? runs : runs.slice(0, BACKUP_ROWS_SHOWN))
      .forEach((run) => items.appendChild(archiveItem(run)));
    box.appendChild(items);
  }
  document.getElementById("btn-backup-list-all").hidden =
    BACKUP_LIST_ALL || runs.length <= BACKUP_ROWS_SHOWN;
  const verify = document.getElementById("btn-backup-verify");
  verify.hidden = !(list && list.last);
  verify.textContent = offeredIsOlder() ? i18nText("backups.verify_offered")
    : (olderTarget()
      ? formatText(i18nText("backups.verify_dated"), { date: formatWhen(olderTarget().date) })
      : i18nText("backups.verify"));
  applyRowCheckLocks(serverGates());
  // A check still going, or one that ended after its request gave up, is told by the list.
  renderVerdictLine();
  const restore = list && list.last ? list.restore : null;
  // No copy fits: said with the reason, and no command.
  const none = Boolean(list && list.last && !list.offered && list.newer);
  const hint = document.getElementById("backup-restore-hint");
  hint.hidden = !(list && list.last);
  const line = document.getElementById("backup-restore-line");
  line.hidden = hint.hidden;
  // With no command, why there is none is not left under a closed line.
  if (none) line.open = true;
  const hintKey = !restore ? "backups.restore_hidden"
    : (restore.separate_memory ? "backups.restore_hint_two" : "backups.restore_hint");
  if (none) {
    // An incomplete backup can still be put back by the block of the Home page.
    const why = list.newer.why === "incomplete"
      ? "backups.restore_none_incomplete" : "backups.restore_none";
    hint.textContent = [formatText(i18nText(why), { date: formatWhen(list.newer.date),
      why: backupWhy(list.newer.why), button: i18nText("restore.open") }),
    list.older ? i18nText("backups.restore_none_older") : "",
    comparedSentence(list.holding)].filter(Boolean).join(" ");
  } else {
    setWithWholeOptions(hint, i18nText(hintKey));
  }
  const command = document.getElementById("backup-restore-command");
  setWithWholeOptions(command, restore ? restoreCommand(restore) : "");
  command.hidden = !restore;
  document.getElementById("backup-restore-where").hidden = !restore;
  document.getElementById("btn-copy-restore-command").hidden = !restore;
}

function showBackupList(open) {
  document.getElementById("backup-list-view").hidden = !open;
  const button = document.getElementById("btn-backup-list");
  button.setAttribute("aria-expanded", String(open));
  const key = open ? "backups.hide" : "backups.show";
  button.setAttribute("data-i18n", key);
  button.textContent = i18nText(key);
}

// Another vault, or a new archive: what was listed no longer holds.
function forgetBackupList() {
  BACKUP_LIST = null;
  BACKUP_VERIFIED = null;
  BACKUP_LIST_ALL = false;
  document.getElementById("backup-list-rows").replaceChildren();
  showBackupList(false);
}

async function loadBackupList() {
  showBackupList(true);
  BACKUP_LIST = null;
  // Nothing of the last answer stays to be pressed or copied while this one is awaited.
  renderBackupList();
  await loadInto("backup-list-rows", loadBackupList, async () => {
    BACKUP_LIST = await apiCall("/api/backup/archives");
    renderBackupList();
    // The card says what the list has just counted.
    const shown = APP_STATE && APP_STATE.backup;
    if (BACKUP_LIST.card && shown && shown.last_copy) {
      shown.last_copy = BACKUP_LIST.card;
      // The whole card: its badge judges the same copy as its line.
      renderBackup(shown, APP_STATE.read_only);
    }
    // A check started before this page was loaded, or in another window: followed here
    // too, so that its result is said and the backup buttons wait.
    const running = BACKUP_LIST.running;
    if (running && !BACKUP_CHECKING) {
      followBackupCheck(running, () => askBackupCheck(running));
    }
  });
}

// An open list is read again: a file may have gone, or a check may have marked one.
async function reloadOpenBackupList() {
  if (document.getElementById("backup-list-view").hidden || !BACKUP_LIST) return;
  // The list says its own failure in its place.
  await loadBackupList().catch(() => {});
}

const backupPause = () => new Promise((resolve) => setTimeout(resolve, BACKUP_POLL_MS));

const askBackupCheck = (name) => apiCall(
  "/api/backup/check?name=" + encodeURIComponent(name), "GET", null, true);

async function verifyBackup(name, only) {
  if (BUSY) {
    setStatus(i18nText("app.busy"));
    return;
  }
  if (BACKUP_CHECKING || !name) return;
  await followBackupCheck(name,
    () => apiCall("/api/backup/verify", "POST",
      only ? { name: name, only: true } : { name: name }, true), only);
  // The lock took the focus from the pressed button, and a row that passed has none left.
  const focused = document.activeElement;
  if (focused && focused !== document.body) return;
  const button = ["btn-backup-verify", "btn-backup-list-refresh"]
    .map((id) => document.getElementById(id)).find(isFocusable);
  if (button) button.focus();
}

const verifyLastBackup = () => verifyBackup(BACKUP_LIST && BACKUP_LIST.last);

// The bar holds one line: a long result is read under the list, and the bar gives its
// outcome and says where.
function sayBackupCheck(result) {
  const said = verifyText(result);
  let key = "check_see_list_unread";
  if (result.status === "failed") key = "check_see_list_failed";
  else if (result.status === "verified") {
    key = verifyReserves(result).length ? "check_see_list_reserves" : "check_see_list";
  }
  setStatus(said.length > STATUS_MAX_CHARS ? i18nText("backups." + key) : said,
    verifyKind(result));
}

// A check reads a whole archive, which can take minutes: only the backup buttons wait for
// it, and its end is said in the status bar wherever the person is by then.
async function followBackupCheck(name, ask, fromRow) {
  const vault = LAST_VAULT_KEY;
  const row = (BACKUP_LIST.rows || []).find((item) => item.name === name) || {};
  BACKUP_CHECKING = true;
  BACKUP_VERIFIED = null;
  refreshActionAvailability();
  renderVerdictLine();
  try {
    let out = await ask();
    if (out.status === "running") {
      BACKUP_VERIFIED = out;
      renderVerdictLine();
      setStatus(i18nText("backups.check_running"));
    }
    while (out.status === "running") {
      await backupPause();
      out = await askBackupCheck(name);
    }
    while (BUSY) await backupPause();
    // The panel shows another vault by now: the result is not about it.
    if (vault !== LAST_VAULT_KEY) {
      BACKUP_VERIFIED = null;
      return;
    }
    // The diagnosis reads what the check has just recorded. Outdated before anything else is
    // awaited, so one started meanwhile is not emptied under its feet.
    outdateDiagnosis();
    // Held here too: Refresh may drop the shown one while the list is read again.
    // The server names the copy it read, which may be the other copy of the run.
    const read = (BACKUP_LIST && (BACKUP_LIST.rows || [])
      .find((item) => item.name === out.name)) || row;
    // A check asked from a row is about that copy: some answers name none.
    const result = Object.assign({ notes: read.notes, name: name }, out,
      fromRow ? { row: { date: row.created, folder: row.folder } } : {});
    // Written before anything else is asked: a list that fails to reload must not lose it.
    BACKUP_VERIFIED = result;
    renderBackupList();
    await reloadOpenBackupList();
    // The list just read may have counted what the first one could not.
    const again = BACKUP_LIST && (BACKUP_LIST.rows || []).find((item) => item.name === out.name);
    if (again && BACKUP_VERIFIED === result) {
      result.notes = again.notes;
      renderVerdictLine();
    }
    // The card names a copy too, and a failed check is recorded in the catalog.
    if (BACKUP_LIST_STATES.includes(((APP_STATE && APP_STATE.backup) || {}).state)) {
      await redrawBackup();
    }
    // Another action may have started meanwhile: the end of the check is said after it.
    while (BUSY) await backupPause();
    const page = document.querySelector(".page.active");
    if (DOCTOR_DUE && page && page.id === "tab-doctor") await runAction(null, loadDiagnostics);
    sayBackupCheck(result);
  } catch (err) {
    BACKUP_VERIFIED = null;
    // These requests are quiet: a panel that no longer answers gives the browser's words.
    // An answer with a status came from a panel: its own sentence says what is wrong.
    setStatus(PANEL_STOPPED && !err.status ? i18nText("app.no_answer") : err.message, true);
  } finally {
    BACKUP_CHECKING = false;
    refreshActionAvailability();
    renderVerdictLine();
  }
}

// The emergency copy. Its card is in the page whatever the state answers, and its buttons
// work while another action runs: nothing here goes through runAction, which leaves alone
// a button marked data-always.
let EMERGENCY_POLL_MS = 1000;
// How many times a slow disk is asked for again, and a silent panel before giving up.
const EMERGENCY_LOOKS = 20;
const EMERGENCY_LOST_AFTER = 5;
const EMERGENCY = {
  open: false, disks: null, measure: null, picked: null, job: null, asked: 0, error: "",
  starting: false, stopping: false, following: false, lost: false, busy: false, drawn: ""
};
const emergencyPause = () => new Promise((resolve) => setTimeout(resolve, EMERGENCY_POLL_MS));

function emergencyText(key, params) {
  return formatText(i18nText(key), params || {});
}

function panelError(err) {
  return err && err.status ? err.message : i18nText("app.no_answer");
}

// A live line is written only when its words change: it is announced once.
function sayLine(id, text) {
  const line = document.getElementById(id);
  if (line.textContent !== text) line.textContent = text;
}

function showIf(id, shown) {
  document.getElementById(id).hidden = !shown;
}

function showLines(id, lines, tag) {
  const box = document.getElementById(id);
  box.replaceChildren(...lines.map((text) => {
    const line = document.createElement(tag || "p");
    line.textContent = text;
    return line;
  }));
  box.hidden = !lines.length;
}

function chosenDisk() {
  const rows = ((EMERGENCY.disks || {}).disks || []).filter((disk) => !disk.refused);
  const has = (id) => rows.some((disk) => disk.id === id);
  if (has(EMERGENCY.picked)) return EMERGENCY.picked;
  const offered = (EMERGENCY.disks || {}).chosen;
  return has(offered) ? offered : null;
}

// A disk that is perhaps inside the computer and cannot receive the copy is not listed.
function listedDisks() {
  return ((EMERGENCY.disks || {}).disks || [])
    .filter((disk) => disk.removable || !disk.refused);
}

function diskRowText(disk) {
  let row = emergencyText("emergency.disk_row",
    { label: disk.label, free: archiveSize(disk.free) });
  if (!disk.removable) row = emergencyText("emergency.disk_inside", { row: row });
  return disk.refused ? emergencyText("emergency.disk_refused",
    { row: row, why: i18nText("emergency.refused_" + disk.refused) }) : row;
}

// Drawn again only when a row changes: a radio that holds the focus is left alone.
function drawRadios(view, boxId, group, rows, chosen, pick) {
  const drawn = JSON.stringify(rows.map((row) => [row.value, row.text, row.disabled]));
  const box = document.getElementById(boxId);
  if (drawn !== view.drawn) {
    view.drawn = drawn;
    box.replaceChildren(...rows.map((row) => {
      const label = document.createElement("label");
      label.className = "check-row";
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = group;
      radio.value = row.value;
      radio.disabled = row.disabled;
      radio.addEventListener("change", () => pick(row.value));
      // A radio already checked sends no change.
      if (view.clicks) radio.addEventListener("click", () => pick(row.value));
      const text = document.createElement("span");
      text.textContent = row.text;
      label.appendChild(radio);
      label.appendChild(text);
      return label;
    }));
  }
  Array.from(box.children || []).forEach((label) => {
    label.children[0].checked = label.children[0].value === chosen;
  });
}

function renderEmergencyDisks(shown) {
  const disks = shown ? listedDisks() : [];
  showIf("emergency-disks", Boolean(disks.length));
  drawRadios(EMERGENCY, "emergency-disk-rows", "emergency-disk",
    disks.map((disk) =>
      ({ value: disk.id, text: diskRowText(disk), disabled: Boolean(disk.refused) })),
    chosenDisk(), (id) => {
      EMERGENCY.picked = id;
      EMERGENCY.error = "";
      renderEmergency();
    });
}

// Only these may pass for the stick or disk that was plugged in.
function removableDisks() {
  return listedDisks().filter((disk) => disk.removable);
}

// Whether one of them can receive the copy.
function removableReceives() {
  return removableDisks().some((disk) => !disk.refused);
}

// Said aloud once the search has ended: what was found, or what to do. A disk inside the
// computer never hides that no removable one can receive.
function emergencyFound(chosen) {
  const removable = removableDisks();
  if (removable.length && !removableReceives()) {
    const words = [i18nText("emergency.all_refused")];
    if (removable.some((disk) => disk.refused === "read_only")) {
      words.push(i18nText("emergency.switch_hint"));
    }
    return words.join(" ");
  }
  const usable = listedDisks().filter((disk) => !disk.refused);
  if (chosen) {
    return emergencyText("emergency.chosen_disk",
      { disk: usable.find((disk) => disk.id === chosen).label });
  }
  return usable.length ? emergencyText("emergency.choose_disk", { count: usable.length }) : "";
}

// The typed folder is offered only when the backup card below does take one.
function typedFolderOffered() {
  return !document.getElementById("backup-card").hidden &&
    !document.getElementById("btn-backup-choose").hidden;
}

// What is true of the chosen disk, when its measure has come.
function emergencyDiskFacts(chosen) {
  const facts = [];
  const measure = EMERGENCY.measure || {};
  const row = (measure.disks || []).find((item) => item.id === chosen);
  if (!row) return facts;
  const disk = listedDisks().find((item) => item.id === chosen);
  if (row.may_not_fit) {
    facts.push(emergencyText("emergency.may_" + row.may_not_fit,
      { free: archiveSize(disk.free) }));
  }
  const usual = row.usual;
  if (!usual) return facts;
  const date = new Date(usual.date)
    .toLocaleDateString(document.documentElement.lang || "en");
  const held = usual.age_days < 1 ? i18nText("emergency.usual_today")
    : pluralText("emergency.usual", usual.age_days, { date: date });
  facts.push(held + " " +
    i18nText("emergency.usual_" + (usual.opens_in_explorer ? "take" : "closed")));
  return facts;
}

// Said before the start: what will be copied, and what the person must know.
function emergencyChoiceFacts() {
  const look = EMERGENCY.disks;
  if (!look || look.blocked) return [];
  const facts = [i18nText("emergency.what")];
  const present = look.folders.filter((folder) => !folder.missing);
  if (look.folders.length > 1 && present.length > 1) {
    facts.push(emergencyText("emergency.two_folders",
      { folders: present.map((folder) => folder.path).join(", ") }));
  }
  look.folders.filter((folder) => folder.missing).forEach((folder) => {
    facts.push(emergencyText("emergency.folder_missing", { path: folder.path }));
  });
  if (look.not_copied.length) {
    facts.push(emergencyText("emergency.not_copied", { folders: look.not_copied.join(", ") }));
  }
  if (listedDisks().some((disk) => disk.refused === "policy")) {
    facts.push(i18nText("emergency.policy_help"));
  }
  const measure = EMERGENCY.measure;
  if (!measure) {
    facts.push(i18nText("emergency.measuring"));
  } else if (!measure.measured) {
    facts.push(i18nText("emergency.not_measured"));
  } else {
    facts.push(pluralText("emergency.size", measure.files,
      { size: archiveSize(measure.bytes) }));
    if (measure.minutes) {
      const [low, high] = measure.minutes;
      facts.push(emergencyText(low === high ? "emergency.duration_about"
        : "emergency.duration",
        { low: low, high: high }));
    }
    if (measure.temp.short) {
      facts.push(emergencyText("emergency.temp_short", { needed: archiveSize(measure.temp.needed),
        free: archiveSize(measure.temp.free), folder: measure.temp.folder }));
    }
  }
  const chosen = chosenDisk();
  if (chosen) facts.push(...emergencyDiskFacts(chosen));
  facts.push(i18nText("emergency.open_to_all"), i18nText("emergency.password"));
  return facts;
}

// The first line of an ended copy, and how the status bar says it.
function emergencyOutcome(job) {
  if (job.status === "stopped") return [i18nText("emergency.stopped"), false];
  if (job.status === "failed") return [job.message, true];
  if (job.missing_total) return [i18nText("emergency.done_incomplete"), "warn"];
  if (job.checked) return [i18nText("emergency.done"), false];
  // A system that cannot read from the disk itself has nothing to warn of.
  return job.can_check === false ? [i18nText("emergency.done_reread"), false]
    : [i18nText("emergency.done_unchecked"), "warn"];
}

function emergencyDoneFacts(job) {
  const facts = [];
  // Where the disk cannot be read directly, nothing is said of the reading of an
  // incomplete copy: it would sound finished.
  if (job.missing_total && !job.checked && job.can_check !== false) {
    facts.push(i18nText("emergency.done_unchecked"));
  }
  facts.push(pluralText("emergency.where", job.copied_files,
    { size: archiveSize(job.size), folder: job.folder, disk: job.disk_label }));
  if (job.plain) facts.push(emergencyText("emergency.plain", { file: job.archive }));
  if (job.aside) {
    facts.push(pluralText("emergency.aside", job.aside, { file: job.aside_file }));
  }
  if (job.aside_stopped) facts.push(i18nText("emergency.aside_stopped"));
  if (job.unlocked) facts.push(i18nText("emergency.unlocked"));
  if (job.outside.length) {
    facts.push(emergencyText("emergency.outside", { paths: job.outside.join(", ") }));
  }
  const notCopied = job.not_copied || (EMERGENCY.disks || {}).not_copied || [];
  if (notCopied.length) {
    facts.push(emergencyText("emergency.not_copied", { folders: notCopied.join(", ") }));
  }
  if (!job.installer && !job.plain) facts.push(i18nText("emergency.no_installer"));
  facts.push(job.text ? emergencyText("emergency.open_text", { file: EMERGENCY_TEXT_NAME })
    : emergencyText("emergency.no_text", { file: job.archive }));
  facts.push(i18nText(job.removable === false ? "emergency.eject_inside" : "emergency.eject"),
    i18nText("emergency.open_to_all"),
    i18nText("emergency.password"));
  return facts;
}

function emergencyMissing(job) {
  if (!job.missing_total) return [];
  const rows = job.missing.map((item) => item.folder
    ? emergencyText("emergency.missing_folder", { name: item.name }) : item.name);
  const more = job.missing_total - job.missing.length;
  if (more > 0) rows.push(pluralText("emergency.missing_more", more, {}));
  return rows;
}

function emergencyEndFacts(job) {
  if (job.status === "done") return emergencyDoneFacts(job);
  const facts = [];
  if (job.needed && job.free) {
    facts.push(emergencyText("emergency.full_need",
      { needed: archiveSize(job.needed), free: archiveSize(job.free) }));
  }
  facts.push(emergencyText("emergency.left_" + job.left, { folder: job.folder }));
  return facts;
}

// What the running copy says: the step aloud, the numbers quietly.
function emergencyProgress(job, barId) {
  const bar = document.getElementById(barId || "emergency-bar");
  if (job.total) {
    bar.setAttribute("max", job.total);
    bar.setAttribute("value", job.done);
  } else {
    bar.removeAttribute("value");
  }
  if (job.stalled_seconds) {
    return emergencyText("emergency.stalled_for", { seconds: job.stalled_seconds });
  }
  if (job.step === "finishing") return "";
  if (!job.total) {
    return job.files ? pluralText("emergency.files", job.files, {}) : "";
  }
  const parts = [emergencyText("emergency.amount",
    { done: archiveSize(job.done), total: archiveSize(job.total) })];
  if (job.seconds_left !== null) {
    parts.push(job.seconds_left < 60 ? i18nText("emergency.left_short")
      : pluralText("emergency.left", Math.round(job.seconds_left / 60), {}));
  }
  return parts.join(" ");
}

function renderEmergency() {
  // The locked copy that was in the way has ended.
  if (EMERGENCY.busy && !lockedRunning()) {
    EMERGENCY.busy = false;
    EMERGENCY.error = "";
  }
  const job = EMERGENCY.job;
  const look = EMERGENCY.disks || {};
  const readOnly = Boolean(APP_STATE && APP_STATE.read_only) || look.blocked === "read_only";
  const shown = EMERGENCY.open && (Boolean(job) || !(APP_STATE && APP_STATE.read_only));
  const running = Boolean(job) && job.status === "running";
  const ended = Boolean(job) && !running;
  const choosing = shown && !job;
  const open = document.getElementById("btn-emergency-open");
  open.hidden = readOnly || shown;
  open.setAttribute("aria-expanded", shown ? "true" : "false");
  showIf("emergency-read-only", readOnly && !job);
  showIf("emergency-view", shown);
  const looking = choosing && !EMERGENCY.error &&
    (!EMERGENCY.disks || (look.looking && !removableReceives()));
  const searched = choosing && !looking && Boolean(EMERGENCY.disks) && !look.blocked;
  const none = searched && !removableDisks().length;
  const refused = searched && !none && !removableReceives();
  // Disks that are perhaps inside this computer: listed only when they can receive.
  const inner = listedDisks().some((disk) => !disk.removable);
  const lost = running && EMERGENCY.lost;
  const chosen = choosing && !look.blocked ? chosenDisk() : null;
  // An ended or running copy is introduced by its own first line.
  setLine("emergency-title", job ? "" : i18nText("emergency.choose_title"));
  let now = "";
  if (lost) {
    now = emergencyText("emergency.lost", { folder: job.folder });
  } else if (running) {
    const step = job.step === "checking" && job.can_check === false ? "rereading" : job.step;
    now = emergencyText("emergency.step_" + step, { disk: job.disk_label });
  } else if (ended) {
    now = emergencyOutcome(job)[0];
  } else if (looking) {
    now = i18nText("emergency.looking");
  } else if (choosing && look.blocked) {
    now = look.message;
  } else if (none) {
    now = i18nText("emergency.none");
  } else if (choosing && EMERGENCY.disks) {
    now = emergencyFound(chosen);
  }
  sayLine("emergency-now", now);
  sayLine("emergency-stalled",
    running && !lost && job.stalled_seconds ? i18nText("emergency.stalled") : "");
  sayLine("emergency-error", EMERGENCY.error);
  showIf("emergency-bar", running && !lost);
  const amount = running && !lost ? emergencyProgress(job) : "";
  document.getElementById("emergency-amount").textContent = amount;
  showIf("emergency-amount", Boolean(amount));
  renderEmergencyDisks(choosing && !look.blocked);
  let facts = [];
  if (running) {
    facts = lost ? [] : [i18nText("emergency.keep_open")];
  } else if (ended) {
    facts = emergencyEndFacts(job);
  } else if (none || ((looking || refused) && inner)) {
    // No removable disk to take: the stick to plug in first, then what the rows are.
    facts = none ? [i18nText("emergency.none_hint")] : [];
    if (inner) facts.push(i18nText("emergency.inside_only"));
    if (chosen) {
      facts.push(...emergencyChoiceFacts());
    } else if (refused && listedDisks().some((disk) => disk.refused === "policy")) {
      facts.push(i18nText("emergency.policy_help"));
    }
  } else if (choosing && !looking) {
    facts = emergencyChoiceFacts();
  }
  showLines("emergency-facts", facts);
  setLine("emergency-typed", none && !chosen && typedFolderOffered()
    ? i18nText("emergency.typed_folder") : "");
  const missing = ended && job.status === "done" ? emergencyMissing(job) : [];
  setLine("emergency-missing-title",
    missing.length ? pluralText("emergency.missing", job.missing_total, {}) : "");
  showLines("emergency-missing", missing, "li");
  const blocked = choosing && look.blocked ? look.detail || "" : "";
  const detail = ended ? job.detail || "" : blocked;
  // The sentence of another failure names its cause already.
  showIf("emergency-detail", Boolean(detail) && (!ended || job.status === "done" ||
    ["disk", "other"].includes(job.reason)));
  document.getElementById("emergency-detail-text").textContent = detail;
  const start = document.getElementById("btn-emergency-start");
  start.hidden = !(choosing && !look.blocked && listedDisks().length);
  start.disabled = EMERGENCY.starting || !chosenDisk();
  showIf("btn-emergency-again",
    (choosing && Boolean(EMERGENCY.disks || EMERGENCY.error)) || (running && EMERGENCY.lost));
  const stop = document.getElementById("btn-emergency-stop");
  stop.hidden = !(running && !lost && (job.can_stop || job.stopping));
  stop.disabled = running && (job.stopping || EMERGENCY.stopping);
  // Beside a finished copy, the button stops only the files that are being added.
  const beside = running && job.step === "aside";
  const word = beside ? "emergency.cancel_aside" : "emergency.cancel";
  const waiting = beside ? "emergency.cancelling_aside" : "emergency.cancelling";
  stop.textContent = i18nText(stop.disabled ? waiting : word);
  showIf("btn-emergency-retry", ended && job.status !== "done");
  showIf("btn-emergency-folders", choosing &&
    ["profile_damaged", "no_vault", "folders_missing"].includes(look.blocked));
  showIf("btn-emergency-close", shown && !running);
}

async function measureEmergency(asked) {
  let measure;
  try {
    measure = await apiCall("/api/emergency/measure", "POST", {}, true);
  } catch (_err) {
    // A courtesy: the copy never waits for it.
    measure = { measured: false };
  }
  // A held button keeps its click: Close may make this answer stale.
  while (RESTORE.held) await RESTORE.held;
  if (asked !== EMERGENCY.asked) return;
  EMERGENCY.measure = measure;
  renderEmergency();
}

// The disks first, at once; a slow one is asked for again. "kept" is a refusal to leave said.
async function lookForDisks(kept) {
  const asked = ++EMERGENCY.asked;
  EMERGENCY.disks = EMERGENCY.measure = null;
  EMERGENCY.error = kept || "";
  EMERGENCY.busy = false;
  renderEmergency();
  let measuring = false;
  try {
    for (let look = 0; look < EMERGENCY_LOOKS; look += 1) {
      const answer = await apiCall("/api/emergency/disks", "POST", {}, true);
      while (RESTORE.held) await RESTORE.held;
      if (asked !== EMERGENCY.asked) return;
      // The last answers of a slow disk are the last word on "looking".
      if (look === EMERGENCY_LOOKS - 1) answer.looking = false;
      EMERGENCY.disks = answer;
      if (answer.job) {
        adoptEmergencyJob(answer.job);
        return;
      }
      if (!measuring && !answer.blocked) {
        measuring = true;
        measureEmergency(asked);
      }
      renderEmergency();
      if (!answer.looking) return;
      await emergencyPause();
      if (asked !== EMERGENCY.asked) return;
    }
  } catch (err) {
    while (RESTORE.held) await RESTORE.held;
    if (asked !== EMERGENCY.asked) return;
    EMERGENCY.error = panelError(err);
    renderEmergency();
  }
}

function adoptEmergencyJob(job) {
  EMERGENCY.job = job;
  EMERGENCY.open = true;
  renderEmergency();
  if (job.status === "running") followEmergency();
  // Ended while this page was not following it.
  else refreshBackupCard(job);
}

function cardHoldsFocus(id) {
  return document.getElementById(id).contains(document.activeElement);
}

// The end is said wherever the person is; the focus moves only if it was in the card.
async function announceEnd(view, inside, nowId, outcome) {
  if (inside) document.getElementById(nowId).focus();
  while (BUSY) await backupPause();
  if (!view.job || view.job.status === "running") return;
  const [text, kind] = outcome(view.job);
  setStatus(text, kind);
}

// Ask where the job is until it ends, or until the panel stops answering.
async function followJob(view, options) {
  if (view.following) return;
  view.following = true;
  view.lost = false;
  let failures = 0;
  let inside = false;
  while (view.job && view.job.status === "running") {
    await options.pause();
    let answer = null;
    try {
      answer = await apiCall(options.path, "GET", null, true);
      failures = 0;
      view.error = "";
    } catch (err) {
      failures += 1;
      view.error = panelError(err);
    }
    // A redraw of the card waits for the click of a held button.
    while (RESTORE.held) await RESTORE.held;
    if (!view.job) break;
    inside = cardHoldsFocus(options.card);
    if (answer && answer.status === "none") {
      view.job = null;
      view.open = false;
    } else if (answer) {
      view.job = answer;
    }
    view.lost = failures >= EMERGENCY_LOST_AFTER;
    options.render();
    if (view.lost) break;
  }
  view.following = false;
  // A job closed elsewhere: the cards that named it say so no longer.
  if (!view.job) {
    renderEmergency();
    renderRestore();
    renderLocked();
  }
  if (view.job && view.job.status !== "running") await options.ended(inside);
}

// An ended job is forgotten by the panel too; a running one stays and is shown.
async function dropJob(view, path, adopt, render) {
  if (!view.job) return true;
  try {
    const answer = await apiCall(path, "POST", {}, true);
    if (answer.status !== "none") {
      adopt(answer);
      return false;
    }
  } catch (err) {
    view.error = panelError(err);
    render();
    return false;
  }
  return true;
}

// The copies already answered for: a job is adopted again at each reading of the state.
const COPIES_READ_FOR = new Set();

// A copy that has just ended may be why the card no longer asks for a backup, or no longer
// says that it is late. Only that card is read again: what is typed or open elsewhere stays.
async function refreshBackupCard(job) {
  const shown = APP_STATE;
  if (!job || job.status !== "done") return;
  const copy = JSON.stringify([job.kind, job.disk, job.folder, job.name, job.date]);
  if (COPIES_READ_FOR.has(copy)) return;
  if (!shown || !shown.backup || !(shown.backup.due || shown.backup.late)) return;
  COPIES_READ_FOR.add(copy);
  try {
    shown.backup = (await apiCall("/api/state", "GET", null, true)).backup;
  } catch (err) {
    COPIES_READ_FOR.delete(copy); // the card keeps what it had, and may be asked again
    return;
  }
  if (APP_STATE === shown) renderBackup(shown.backup, shown.read_only);
}

async function announceEmergencyEnd(inside) {
  refreshBackupCard(EMERGENCY.job);
  renderRestore();
  renderLocked();
  await announceEnd(EMERGENCY, inside, "emergency-now", emergencyOutcome);
}

function followEmergency() {
  return followJob(EMERGENCY, { path: "/api/emergency/progress", card: "emergency-card",
    pause: emergencyPause, render: renderEmergency, ended: announceEmergencyEnd });
}

async function startEmergency() {
  const disk = chosenDisk();
  if (EMERGENCY.starting || !disk) return;
  EMERGENCY.starting = true;
  EMERGENCY.error = "";
  renderEmergency();
  let job = null;
  try {
    job = await apiCall("/api/emergency/start", "POST", { disk: disk }, true);
  } catch (err) {
    EMERGENCY.starting = false;
    if (err.code === "job_running") {
      // The disks answer names the job: it is followed from there.
      await lookForDisks();
    } else if (["disk_left", "profile_damaged", "no_vault", "folders_missing"]
      .includes(err.code)) {
      await lookForDisks(panelError(err));
    } else if (err.code === "locked_running") {
      try {
        EMERGENCY.error = await followRunningLocked(panelError(err));
        EMERGENCY.busy = true;
      } catch (lost) {
        EMERGENCY.error = panelError(lost);
      }
      renderEmergency();
    } else {
      EMERGENCY.error = panelError(err);
      renderEmergency();
    }
    // The button lost the focus while it was disabled.
    const start = document.getElementById("btn-emergency-start");
    if (!EMERGENCY.job) {
      (start.hidden || start.disabled
        ? document.getElementById("emergency-title") : start).focus();
    }
    return;
  }
  EMERGENCY.starting = false;
  EMERGENCY.stopping = false;
  EMERGENCY.asked += 1;
  adoptEmergencyJob(job);
  document.getElementById("emergency-now").focus();
  // A very small copy can have ended before its first answer.
  if (job.status !== "running") await announceEmergencyEnd(false);
}

async function stopEmergency() {
  // The button is about to be disabled: the focus would be lost with it.
  document.getElementById("emergency-now").focus();
  EMERGENCY.stopping = true;
  renderEmergency();
  try {
    const answer = await apiCall("/api/emergency/cancel", "POST", {}, true);
    // The end is left to the loop that follows the copy: it announces it.
    if (answer.status === "running") EMERGENCY.job = answer;
  } catch (err) {
    EMERGENCY.error = panelError(err);
  }
  EMERGENCY.stopping = false;
  renderEmergency();
}

function forgetEmergency() {
  EMERGENCY.asked += 1;
  EMERGENCY.open = false;
  EMERGENCY.job = EMERGENCY.disks = EMERGENCY.measure = EMERGENCY.picked = null;
  EMERGENCY.error = "";
  EMERGENCY.busy = false;
}

function dropEmergencyJob() {
  return dropJob(EMERGENCY, "/api/emergency/close", adoptEmergencyJob, renderEmergency);
}

async function closeEmergency() {
  if (!await dropEmergencyJob()) return;
  forgetEmergency();
  renderEmergency();
  const open = document.getElementById("btn-emergency-open");
  if (!open.hidden) open.focus();
}

function openEmergency() {
  forgetEmergency();
  EMERGENCY.open = true;
  lookForDisks();
  document.getElementById("emergency-title").focus();
}

// After a change of language. The panel names the disks: they are looked for again.
function relabelEmergency() {
  // Written in the former language.
  EMERGENCY.error = "";
  if (EMERGENCY.open && !EMERGENCY.job) lookForDisks();
  else renderEmergency();
}

function wireEmergency() {
  const on = (id, act) => document.getElementById(id).addEventListener("click", act);
  const card = document.getElementById("emergency-card");
  card.addEventListener("pointerdown", holdRestore);
  card.addEventListener("keydown", holdRestore);
  on("btn-emergency-open", openEmergency);
  on("btn-emergency-start", startEmergency);
  on("btn-emergency-stop", stopEmergency);
  on("btn-emergency-close", closeEmergency);
  on("btn-emergency-again", () => {
    const held = Boolean(EMERGENCY.job);
    if (held) followEmergency();
    else lookForDisks();
    document.getElementById(held ? "emergency-now" : "emergency-title").focus();
  });
  on("btn-emergency-retry", async () => {
    if (!await dropEmergencyJob()) return;
    openEmergency();
  });
  on("btn-emergency-folders", () => activateTab("vaults", true));
  renderEmergency();
}

// Getting the notes back from a copy. As the emergency copy, it is in the page whatever
// the state answers and works while another action runs; only the save of the folders
// is an action of the page.
let RESTORE_POLL_MS = 1000;
let RESTORE_HOLD_MS = 2000;
// How long the click is waited for after the release, when none comes (a drag).
let RESTORE_CLICK_MS = 400;
// What starts is the row checked. `pick` is the last row picked by hand or started,
// `answered` the text of the field the list answers, `looking` the one being looked at.
const RESTORE = {
  open: false, look: null, checked: null, pick: null, answered: null, looking: null,
  asked: 0, shown: null, named: false, held: null, release: null, wait: null, seen: false,
  job: null, used: null, skipWaiting: false, targetTouched: false, noTarget: false,
  error: "", starting: false, stopping: false, saving: false, following: false,
  lost: false, busy: false, drawn: "", clicks: true,
  // The locked copy opened with its words, the path its words were typed for.
  opened: null, wordsFor: null, unlocking: false, unlockAsked: 0,
  // What is said under the words field, and whether the words themselves are wrong.
  wordsError: "", wordsBad: false
};
// The answers that say the words are not those of the copy.
const RESTORE_WRONG_WORDS = [
  "empty", "unknown", "missing", "extra", "order", "sheet", "refused"
];
const restorePause = () => new Promise((resolve) => setTimeout(resolve, RESTORE_POLL_MS));
const RESTORE_STEPS = {
  preparing: "restore.step_preparing", checking: "restore.step_checking",
  writing: "restore.step_writing", finishing: "restore.step_finishing"
};
const RESTORE_TITLES = {
  choose: "restore.choose_title", running: "restore.running_title",
  done: "restore.end_title", waiting: "restore.end_title", used: "restore.used_title",
  ended: "restore.failed_title"
};
const RESTORE_KINDS = {
  copy: "restore.row_copy", backup: "restore.row_backup", other: "restore.row_copy"
};
const RESTORE_REASONS = {
  gone: "restore.fail_gone", online: "restore.fail_online", foreign: "restore.fail_foreign",
  target: "restore.fail_target", other: "restore.fail_other", aside: "restore.row_aside",
  words: "restore.fail_words", not_ours: "restore.unlock_not_ours"
};

// The panel is on this computer: its browser says which system it is.
function onWindows() {
  return typeof navigator !== "undefined" && /Windows/.test(navigator.userAgent || "");
}

function restoreText(key, params) {
  return formatText(i18nText(key), params || {});
}

function restoreField(id) {
  return document.getElementById(id).value.trim();
}

function restoreWaiting() {
  return (!RESTORE.skipWaiting && RESTORE.look && RESTORE.look.waiting) || null;
}

function restoreStage() {
  if (RESTORE.used) return "used";
  const job = RESTORE.job;
  if (job && job.status === "running") return "running";
  if (job) return job.status === "done" ? "done" : "ended";
  return restoreWaiting() ? "waiting" : "choose";
}

// A locked copy counts: its words open it.
function restoreOpenable(row) {
  return row.state === "ok" || row.state === "locked";
}

function restoreUsable(path) {
  return RESTORE.look.copies.some((row) => row.path === path && restoreOpenable(row));
}

// The locked copy checked, while its words have not opened it.
function restoreLocked() {
  const look = RESTORE.look;
  return (look && look.copies.find((row) =>
    row.path === RESTORE.checked && row.state === "locked")) || null;
}

// The row an answer of a look checks. A picked copy that left checks no other one.
function restoreToCheck() {
  const look = RESTORE.look;
  if (RESTORE.pick) return restoreUsable(RESTORE.pick) ? RESTORE.pick : null;
  // For a typed path the server's choice counts only once its disk has answered.
  if (look.typed && !look.also) return null;
  return restoreUsable(look.chosen) ? look.chosen : null;
}

// Why the text answered has no row checked.
function restoreWhy() {
  const look = RESTORE.look;
  const typed = restoreField("inp-restore-path");
  if (!look || RESTORE.checked || typed !== RESTORE.answered) return "";
  if (RESTORE.pick && !restoreUsable(RESTORE.pick)) return i18nText("restore.chosen_gone");
  if (!typed || typed !== look.typed) return "";
  const also = look.also;
  if (!also) return i18nText("restore.slow");
  const words = { path: also.path };
  if (also.kind === "missing") return restoreText("restore.also_missing", words);
  if (also.failed) return restoreText("restore.also_failed", words);
  if (restoreUsable(look.chosen)) return "";
  return restoreText(also.kind === "folder" ? "restore.also_empty"
    : "restore.also_unusable", words);
}

// The folders of a plain ZIP, each with the field of the Vaults page that takes it.
function restorePlainWay(row) {
  const words = { page: i18nText("nav.vaults"), settings: i18nText("nav.settings") };
  const target = (RESTORE.look || {}).target || "";
  const folders = row.plain_folders || [];
  const known = folders.includes("docs") &&
    folders.every((name) => name === "docs" || name === "memory");
  if (!target || !known) return restoreText("restore.row_plain_way", words);
  const at = (name) => target + (target.includes("\\\\") ? "\\\\" : "/") + name;
  Object.assign(words, { target: target, notes: at("docs"), memory: at("memory") });
  return restoreText(folders.includes("memory")
    ? "restore.row_plain_two" : "restore.row_plain_one", words);
}

// One sentence on why a row cannot be chosen, and the way on.
function restoreRowWay(row) {
  const ways = [];
  if (row.state === "newer") {
    ways.push(row.installer
      ? restoreText("restore.row_newer_installer", { installer: row.installer })
      : restoreText("restore.row_newer", { url: RELEASES_URL }));
  } else if (row.state === "damaged" && row.not_ours) {
    // Someone else may have made or changed it: nothing invites to type the words.
    ways.push(i18nText("restore.unlock_not_ours"));
  } else if (row.state === "damaged") {
    ways.push(i18nText(row.unreadable ? "restore.row_unreadable" : "restore.row_damaged"));
    // Only a locked copy has a sheet. It is opened away from where it is kept, so that
    // nothing readable lands there; one that could not be read has no files to promise.
    if (row.sheet !== undefined) {
      if (!row.unreadable) ways.push(i18nText("restore.damaged_locked"));
    } else if (!row.explorer_opens) ways.push(i18nText("restore.row_other_program"));
  } else if (row.state === "plain") {
    ways.push(restorePlainWay(row));
  } else if (row.state === "online") {
    ways.push(i18nText("restore.row_online"));
  } else if (row.state === "foreign") {
    ways.push(i18nText("restore.row_foreign"));
  }
  return ways;
}

function restoreRowText(row) {
  const words = { name: row.name, place: row.disk || row.folder,
    date: row.created ? formatWhen(row.created) : "", sheet: row.sheet };
  if (row.state === "locked" || (row.sheet && row.state !== "ok")) {
    const locked = restoreText(words.date ? "restore.row_locked" : "restore.row_locked_undated",
      words);
    const failed = row.failed ? [i18nText("restore.row_failed")] : [];
    return [locked].concat(failed, restoreRowWay(row)).join(" ");
  }
  if (row.state === "aside") {
    return restoreText("restore.row_undated", words) + " " + i18nText("restore.row_aside");
  }
  const dated = words.date && RESTORE_KINDS[row.kind];
  const parts = [row.kind === "plain" ? restoreText("restore.row_plain", words)
    : restoreText(dated || "restore.row_undated", words)];
  if (row.missing) {
    parts.push(pluralText("restore.row_missing", row.missing, {}));
  } else if (row.incomplete) {
    parts.push(i18nText("restore.row_incomplete"));
  }
  if (row.own_notes === false) parts.push(i18nText("restore.row_memory_only"));
  if (row.failed) parts.push(i18nText("restore.row_failed"));
  return parts.concat(restoreRowWay(row)).join(" ");
}

function restoreNames(part, renamed) {
  const names = part.names.join(", ");
  const more = part.count - part.names.length;
  if (more <= 0) return names;
  // The new names are in no list: they are made while the files are written.
  return renamed ? names + ", " + pluralText("restore.more_renamed", more, {})
    : names + ". " + pluralText("emergency.missing_more", more, {});
}

// Before anything is used: the two folders, and what the copy could not give back.
function restoreEndFacts(result) {
  const facts = [];
  if (result.date) {
    facts.push(restoreText("restore.copy_date", { date: formatWhen(result.date) }));
  }
  if (result.memory && result.own_notes !== false) {
    facts.push(i18nText("restore.two_folders"));
  }
  const missing = result.missing;
  if (missing && missing.count) {
    facts.push(pluralText("restore.missing", missing.count, { names: restoreNames(missing) }));
  }
  const renamed = result.renamed;
  if (renamed && renamed.count) {
    const names = restoreNames(renamed, true);
    facts.push(pluralText("restore.renamed", renamed.count, { names: names }));
  }
  if (result.too_long) facts.push(pluralText("restore.too_long", result.too_long, {}));
  if (result.aside) {
    facts.push(restoreText(onWindows() ? "restore.aside_windows" : "restore.aside",
      { file: result.aside }));
  }
  facts.push(restoreText("restore.use_hint", { button: i18nText("restore.use") }));
  return facts;
}

// What to do next, then what else is true of this failure.
function restoreFailure(job) {
  const params = job.params || {};
  const facts = [];
  let now = "";
  if (job.reason === "room") {
    now = params.filled ? restoreText("restore.fail_filled", params)
      : restoreText("restore.fail_room", { folder: params.folder,
        needed: archiveSize(params.needed), free: archiveSize(params.free) });
  } else if (job.reason === "newer") {
    now = restoreText(params.installer ? "restore.fail_newer_installer" : "restore.fail_newer",
      params);
  } else if (job.reason === "damaged") {
    now = restoreText(params.unreadable ? "restore.fail_unreadable" : "restore.fail_damaged",
      params);
    if (params.file) facts.push(restoreText("restore.damaged_file", params));
    if (params.locked) {
      if (!params.unreadable) facts.push(i18nText("restore.damaged_locked"));
    } else if (!params.explorer_opens) {
      facts.push(i18nText("restore.damaged_program"));
    } else if (!params.unreadable) {
      facts.push(i18nText("restore.damaged_open"));
    }
  } else if (job.reason === "plain") {
    now = restoreText("restore.fail_plain", { path: params.path, target: params.target,
      folders: (params.folders || []).join(", "), page: i18nText("nav.vaults") });
    facts.push(restoreText("restore.plain_settings", { page: i18nText("nav.settings") }));
  } else if (job.reason === "target" && params.confined) {
    now = i18nText("restore.confined");
  } else if (job.reason === "target" && params.online) {
    now = restoreText("restore.fail_target_online", params);
  } else {
    now = restoreText(RESTORE_REASONS[job.reason] || "restore.fail_other", params);
    if (params.allowed) {
      facts.push(restoreText("restore.allowed", { paths: params.allowed.join(", ") }));
    }
  }
  return { now: now, facts: facts };
}

// The first line of an ended restore, and how the status bar says it.
function restoreOutcome(job) {
  if (job.status === "done") {
    const files = job.result.files;
    const words = { folder: job.result.folder };
    return [job.result.own_notes === false
      ? pluralText("restore.done_memory", files, words)
      : pluralText("restore.done", files, words), false];
  }
  if (job.status === "stopped") return [i18nText("restore.stopped"), false];
  return [restoreFailure(job).now, true];
}

function restoreEndedFacts(job) {
  const facts = job.status === "failed" ? restoreFailure(job).facts : [];
  // A locked copy not open hides the folder field: say how to get it back.
  if (job.status === "failed" && ["target", "room"].includes(job.reason) &&
      !(job.params || {}).confined && restoreLocked() &&
      restoreField("inp-restore-path") === RESTORE.answered) {
    facts.push(i18nText("restore.target_after_words"));
  }
  facts.push(i18nText("restore.nothing_changed"));
  if (job.left) facts.push(restoreText("restore.left", { folder: job.left }));
  return facts;
}

function restoreRunningFacts() {
  return [i18nText("restore.keep_open"),
    i18nText(onWindows() ? "restore.page_closed_windows" : "restore.page_closed")];
}

// The two passes each go through every file: the files are counted within one.
function restoreAmount(job) {
  const files = job.total / 2;
  if (!files || !["checking", "writing"].includes(job.step)) return "";
  const done = job.step === "writing" ? job.done - files : job.done;
  return restoreText("restore.amount",
    { done: Math.min(files, Math.max(0, done)), total: files });
}

function restoreBar(job) {
  const bar = document.getElementById("restore-bar");
  [["max", "aria-valuemax", job.total], ["value", "aria-valuenow", job.done]]
    .forEach(([name, aria, value]) => {
      if (job.total) {
        bar.setAttribute(name, value);
        bar.setAttribute(aria, value);
      } else {
        bar.removeAttribute(name);
        bar.removeAttribute(aria);
      }
    });
}

// The copy now checked, named where the person has not chosen it.
function restoreNamed() {
  const row = RESTORE.named && !restoreLocked() &&
    RESTORE.look.copies.find((one) => one.path === RESTORE.checked);
  if (!row) return "";
  const copy = (row.created ? formatWhen(row.created) : row.name) + ", " +
    (row.disk || row.folder);
  return restoreText("restore.checked_now",
    { copy: copy, button: i18nText("restore.start") });
}

// The live line while the copy is chosen.
function restoreChoosing() {
  const look = RESTORE.look;
  const typed = restoreField("inp-restore-path");
  const looking = i18nText("restore.looking");
  if (!look) return RESTORE.error ? "" : looking;
  if (typed === RESTORE.looking) return looking;
  if (typed !== RESTORE.answered) {
    return restoreText("restore.field_changed", { button: i18nText("restore.start") });
  }
  if (RESTORE.unlocking) return i18nText("restore.step_preparing");
  if (RESTORE.opened && RESTORE.opened.path === RESTORE.checked) {
    return i18nText("restore.unlocked");
  }
  const named = restoreNamed();
  if (named) return named;
  const count = look.copies.length;
  if (!count) return i18nText(look.looking ? "restore.slow" : "restore.none");
  if (!look.copies.some(restoreOpenable)) return i18nText("restore.none_usable");
  return RESTORE.checked ? pluralText("restore.found_chosen", count, {})
    : pluralText("restore.found", count, {});
}

function restoreSearchFacts() {
  return APP_STATE && configuredAssistants(APP_STATE.mcp_targets) === 0
    ? [restoreText("restore.connect", { page: i18nText("nav.mcp") })] : [];
}

function renderRestoreForm(shown) {
  const look = RESTORE.look;
  const copies = shown && look ? look.copies : [];
  showIf("restore-form", shown && Boolean(look));
  showIf("restore-copies", Boolean(copies.length));
  const box = document.getElementById("restore-copy-rows");
  const radios = () => Array.from(box.children || []).map((label) => label.children[0]);
  const had = radios().find((radio) => radio === document.activeElement);
  drawRadios(RESTORE, "restore-copy-rows", "restore-copy",
    copies.map((row) => ({ value: row.path, text: restoreRowText(row),
      disabled: !restoreOpenable(row) })),
    RESTORE.checked, pickCopy);
  // A redraw takes the focus with it: it goes back to its row, else to the title.
  if (had) {
    const now = radios().find((radio) => radio.value === had.value);
    if (!now || now.disabled) document.getElementById("restore-title").focus();
    else if (now !== had) now.focus();
  }
  setLine("restore-slow", look && look.looking && look.copies.length
    ? i18nText("restore.slow") : "");
  document.getElementById("restore-path-hint").textContent =
    i18nText(onWindows() ? "restore.path_hint_windows" : "restore.path_hint");
  const field = document.getElementById("inp-restore-target");
  if (look && !RESTORE.targetTouched) field.value = look.target;
  let hint = "restore.target_hint";
  if (look && look.confined) hint = "restore.confined";
  else if (look && !look.target && !RESTORE.targetTouched) hint = "restore.target_none";
  document.getElementById("restore-target-hint").textContent = i18nText(hint);
}

// A row picked by hand, even the one checked, answers the text of the field. A look
// still running was asked before it: its answer is dropped.
function pickCopy(path) {
  RESTORE.checked = RESTORE.pick = RESTORE.shown = path;
  RESTORE.answered = restoreField("inp-restore-path");
  RESTORE.asked += 1;
  RESTORE.looking = null;
  RESTORE.named = false;
  dropUnlock();
  RESTORE.error = "";
  renderRestore();
}

// The count follows what the panel knows now, not what it knew at the press.
function restoreUsedText() {
  if (STATE_OLD) return i18nText("restore.used_unread");
  const stats = ((APP_STATE && APP_STATE.readiness) || {}).index_stats || {};
  const count = stats.note_count || 0;
  if (count) return pluralText("restore.searchable", count, {});
  return restoreText("restore.search_later",
    { page: i18nText("nav.vaults"), button: i18nText("home.cta_sync") });
}

// The long paths are explained in the help page, in the language of the panel.
function renderRestoreHelp(result) {
  showIf("restore-help", Boolean(result && result.too_long));
  document.getElementById("restore-help-link").setAttribute("href", BACKUP_HELP_URL.replace(
    "{lang}", document.documentElement.lang === "fr" ? "fr" : "en") +
    "#" + i18nText("restore.help_anchor"));
}

function renderRestore() {
  // The other copy or restore that was in the way has ended.
  if (RESTORE.busy && !(EMERGENCY.job && EMERGENCY.job.status === "running") &&
      !lockedRunning()) {
    RESTORE.busy = false;
    RESTORE.error = "";
  }
  const job = RESTORE.job;
  const look = RESTORE.look || {};
  const stage = restoreStage();
  // The words go with the card, and with a restore that is done or cancelled.
  if (!RESTORE.open || stage === "used" ||
      (job && (job.status === "done" || job.status === "stopped")) ||
      (RESTORE.checked && RESTORE.wordsFor && RESTORE.checked !== RESTORE.wordsFor)) {
    clearRestoreWords();
  }
  const readOnly = Boolean(APP_STATE && APP_STATE.read_only) || look.blocked === "read_only";
  const shown = RESTORE.open &&
    (Boolean(job) || stage === "used" || !(APP_STATE && APP_STATE.read_only));
  const open = document.getElementById("btn-restore-open");
  open.hidden = readOnly || shown;
  open.setAttribute("aria-expanded", shown ? "true" : "false");
  showIf("restore-read-only", readOnly && !job && stage !== "used");
  showIf("restore-view", shown);
  const running = stage === "running";
  const lost = running && RESTORE.lost;
  const choosing = shown && !readOnly && (stage === "choose" || stage === "ended");
  const problem = choosing ? restoreWhy() : "";
  let shownResult = null;
  setLine("restore-title", i18nText(RESTORE_TITLES[stage]));
  let now = "";
  let facts = [];
  let detail = "";
  if (lost) {
    now = i18nText("restore.lost");
  } else if (running) {
    now = i18nText(job.stopping || RESTORE.stopping
      ? "restore.cancelling" : RESTORE_STEPS[job.step]);
    facts = restoreRunningFacts();
  } else if (stage === "done") {
    now = restoreOutcome(job)[0];
    shownResult = job.result;
    facts = restoreEndFacts(shownResult);
  } else if (stage === "waiting") {
    shownResult = look.waiting_result || restoreWaiting();
    now = restoreText(shownResult.own_notes === false
      ? "restore.waiting_memory" : "restore.waiting",
    { folder: restoreWaiting().folder, date: formatWhen(look.waiting_date) });
    facts = restoreEndFacts(shownResult);
  } else if (stage === "used") {
    now = restoreUsedText();
    facts = restoreSearchFacts();
    detail = RESTORE.used.detail;
  } else if (stage === "ended") {
    now = restoreOutcome(job)[0];
    facts = restoreEndedFacts(job);
    // The line keeps the failure: what the look says is under it.
    if (RESTORE.looking !== null && !RESTORE.look) facts.push(i18nText("restore.looking"));
    else if (restoreNamed()) facts.push(restoreNamed());
    detail = (job.params || {}).detail || "";
  } else {
    now = restoreChoosing();
    if (RESTORE.look && !look.copies.length && !look.looking && onWindows()) {
      facts = [i18nText("restore.none_locked")];
    }
    const differs = restoreDateDiffers();
    if (differs) facts.push(differs);
  }
  sayLine("restore-now", now);
  sayLine("restore-error", RESTORE.error ||
    (RESTORE.noTarget ? i18nText("restore.target_empty") : problem));
  renderRestoreHelp(shown ? shownResult : null);
  showIf("restore-bar", running && !lost);
  if (running) restoreBar(job);
  const amount = running && !lost ? restoreAmount(job) : "";
  setLine("restore-amount", amount);
  showLines("restore-facts", facts);
  showIf("restore-detail", Boolean(detail));
  document.getElementById("restore-detail-text").textContent = detail;
  renderRestoreForm(choosing);
  const typed = restoreField("inp-restore-path");
  // A locked copy is opened first: only then is its new folder asked for.
  const locked = choosing && typed === RESTORE.answered ? restoreLocked() : null;
  showIf("restore-words", Boolean(locked));
  setLine("restore-words-label", locked
    ? restoreText("restore.words_label", { sheet: locked.sheet }) : "");
  sayLine("restore-words-error", locked ? RESTORE.wordsError : "");
  const words = document.getElementById("inp-restore-words");
  if (locked && RESTORE.wordsBad) words.setAttribute("aria-invalid", "true");
  else words.removeAttribute("aria-invalid");
  showIf("restore-target-box", !locked);
  const start = document.getElementById("btn-restore-start");
  start.hidden = !(choosing && RESTORE.look) || Boolean(locked);
  start.disabled = RESTORE.starting || (typed === RESTORE.answered ? !RESTORE.checked
    : typed === RESTORE.looking);
  const use = document.getElementById("btn-restore-use");
  use.hidden = !(shown && !readOnly && (stage === "done" || stage === "waiting"));
  use.disabled = RESTORE.saving;
  showIf("btn-restore-mcp", stage === "used" && Boolean(restoreSearchFacts().length));
  const stop = document.getElementById("btn-restore-stop");
  stop.hidden = !(running && !lost && (job.can_stop || job.stopping));
  stop.disabled = running && (job.stopping || RESTORE.stopping);
  stop.textContent = i18nText(stop.disabled ? "restore.cancelling" : "restore.cancel");
  showIf("btn-restore-other", stage === "waiting");
  showIf("btn-restore-again", lost ||
    (choosing && (stage === "ended" || Boolean(RESTORE.look || RESTORE.error))));
  showIf("btn-restore-close", shown && !running && !RESTORE.saving);
}

// A redraw under a held button, finger or Space would take the click away: the answers
// of both cards wait for the release and then for the click, and never for long.
function holdRestore(event) {
  if (event && (event.type === "keydown" ? event.key !== " " : event.button > 0)) return;
  if (RESTORE.held) {
    // Pressed again before the click came. A repeated key is the same press.
    if (RESTORE.wait && !(event && event.repeat)) RESTORE.wait(RESTORE_HOLD_MS);
    return;
  }
  RESTORE.held = new Promise((resolve) => {
    let timer = null;
    RESTORE.release = () => {
      clearTimeout(timer);
      RESTORE.release = RESTORE.wait = null;
      // The handlers of the click run first.
      setTimeout(() => {
        RESTORE.held = null;
        resolve();
      }, 0);
    };
    RESTORE.wait = (delay) => {
      clearTimeout(timer);
      timer = setTimeout(RESTORE.release, delay);
    };
    RESTORE.wait(RESTORE_HOLD_MS);
  });
}

function applyLook(answer, typed, pressed) {
  answer.typed = typed;
  RESTORE.look = answer;
  keepOpened();
  RESTORE.answered = typed;
  RESTORE.checked = restoreToCheck();
  const moved = Boolean(RESTORE.shown) && RESTORE.shown !== RESTORE.checked;
  RESTORE.named = Boolean(RESTORE.checked) && (pressed || moved);
  RESTORE.shown = RESTORE.checked || RESTORE.shown;
  // A restore never used takes the place of the list with the first answer only.
  if (!RESTORE.seen && !answer.waiting) RESTORE.skipWaiting = true;
  RESTORE.seen = true;
}

// `way` is "press" or "enter" when the person asks for the text of the field. A later
// look, a pick and a start make an earlier answer stale.
function lookForCopies(way) {
  const asked = ++RESTORE.asked;
  const typed = restoreField("inp-restore-path");
  // Another text: no row stays checked, and the former pick is not asked for.
  if (typed !== RESTORE.answered || (way === "enter" && typed)) {
    RESTORE.answered = RESTORE.checked = null;
    RESTORE.named = false;
    if (typed) RESTORE.pick = null;
  }
  RESTORE.looking = typed;
  RESTORE.error = "";
  RESTORE.busy = false;
  dropUnlock();
  const done = (async () => {
    let answer = null;
    let error = "";
    try {
      answer = await apiCall("/api/restore/look", "POST",
        typed ? { also: typed } : {}, true);
    } catch (err) {
      error = panelError(err);
    }
    while (RESTORE.held) await RESTORE.held;
    if (asked !== RESTORE.asked) return;
    RESTORE.looking = null;
    if (answer) {
      applyLook(answer, typed, way === "press");
      if (answer.job && !RESTORE.job) adoptRestoreJob(answer.job);
    } else {
      RESTORE.error = error;
    }
    renderRestore();
  })();
  renderRestore();
  return done;
}

// An ended restore that did not succeed gives way to what the person does next.
function dropEndedRestore() {
  const job = RESTORE.job;
  if (job && (job.status === "failed" || job.status === "stopped")) {
    RESTORE.job = null;
    apiCall("/api/restore/close", "POST", {}, true).catch(() => {});
  }
}

// A look the person asks for leaves a failure behind: the list is shown again.
function askForCopies(way) {
  dropEndedRestore();
  return lookForCopies(way);
}

// Another window used or closed this ended restore: it is not shown any longer.
async function dropStaleRestore() {
  const job = RESTORE.job;
  if (!job || job.status === "running" || RESTORE.saving) return;
  let answer = null;
  try {
    answer = await apiCall("/api/restore/progress", "GET", null, true);
  } catch (_err) {
    return;
  }
  if (answer.status !== "none" || RESTORE.job !== job || RESTORE.saving) return;
  RESTORE.job = null;
  if (RESTORE.open) lookForCopies();
  else renderRestore();
}

function adoptRestoreJob(job) {
  // A state read again shows the same failure: it is not a new one.
  const known = Boolean(RESTORE.job && RESTORE.job.status === "failed");
  RESTORE.job = job;
  RESTORE.open = true;
  RESTORE.used = null;
  renderRestore();
  if (job.status === "running") followRestore();
  else lookAfterFailure(!known);
}

// After a failure another copy is chosen here, without starting over. The copy that
// just failed as damaged is not checked nor asked for any longer.
function lookAfterFailure(fresh) {
  const job = RESTORE.job;
  if (!job || job.status === "done") return;
  if (fresh && job.reason === "damaged") {
    if (RESTORE.checked === job.archive) RESTORE.checked = null;
    if (RESTORE.pick === job.archive) RESTORE.pick = null;
    renderRestore();
  }
  // A folder sent to the internet is no slip to correct: the proposed one takes its place.
  if (fresh && job.status === "failed" && (job.params || {}).online) {
    RESTORE.targetTouched = false;
    renderRestore();
  }
  if (!RESTORE.look && RESTORE.looking === null) lookForCopies();
}

async function announceRestoreEnd(inside) {
  lookAfterFailure(true);
  renderLocked();
  await announceEnd(RESTORE, inside, "restore-title", restoreOutcome);
}

function followRestore() {
  return followJob(RESTORE, { path: "/api/restore/progress", card: "restore-card",
    pause: restorePause, render: renderRestore, ended: announceRestoreEnd });
}

// Another copy or restore holds the panel: say which, and where it is seen.
async function showRunningJob(refusal) {
  try {
    const restore = await apiCall("/api/restore/progress", "GET", null, true);
    if (restore.status === "running") {
      adoptRestoreJob(restore);
      return;
    }
    RESTORE.error = refusal + " " +
      restoreText("restore.busy_copy", { card: i18nText("emergency.title") });
    const copy = await apiCall("/api/emergency/progress", "GET", null, true);
    if (copy.status === "running") adoptEmergencyJob(copy);
    RESTORE.busy = true;
  } catch (err) {
    RESTORE.error = panelError(err);
  }
  renderRestore();
}

// A text not answered is only looked at: the next press starts what that look checks.
async function pressRestore() {
  if (RESTORE.starting) return;
  if (restoreField("inp-restore-path") !== RESTORE.answered) {
    const button = document.getElementById("btn-restore-start");
    const line = document.getElementById("restore-now");
    // The button is disabled while Datacron looks: the focus would be lost with it.
    const had = document.activeElement === button;
    const done = askForCopies("press");
    if (had) line.focus();
    await done;
    if (had && document.activeElement === line && RESTORE.looking === null) {
      const words = document.getElementById("inp-restore-words");
      if (restoreLocked()) words.focus();
      else (RESTORE.checked ? button : document.getElementById("restore-title")).focus();
    }
    return;
  }
  // A locked copy starts only once opened.
  if (restoreLocked()) return;
  const target = restoreField("inp-restore-target");
  if (!target) {
    RESTORE.noTarget = true;
    renderRestore();
    document.getElementById("inp-restore-target").focus();
  } else if (RESTORE.checked) {
    await startRestore(RESTORE.checked, target);
  }
}

async function startRestore(archive, target) {
  RESTORE.starting = true;
  RESTORE.pick = archive;
  RESTORE.asked += 1;
  RESTORE.looking = null;
  RESTORE.named = false;
  RESTORE.error = "";
  sayWords("", false);
  renderRestore();
  const body = { archive: archive, target: target };
  if (RESTORE.opened && RESTORE.opened.path === archive) {
    body.words = document.getElementById("inp-restore-words").value;
  }
  let job = null;
  let back = "restore-title";
  try {
    job = await apiCall("/api/restore/start", "POST", body, true);
  } catch (err) {
    if (err.code === "job_running") {
      await showRunningJob(panelError(err));
    } else if (err.code === "locked_running") {
      try {
        RESTORE.error = await followRunningLocked(panelError(err));
        RESTORE.busy = true;
      } catch (lost) {
        RESTORE.error = panelError(lost);
      }
    } else if (err.code === "words" && err.payload && err.payload.problem) {
      closeOpened();
      back = "inp-restore-words";
      sayWords(wordsProblem(err.payload), true);
    } else {
      RESTORE.error = panelError(err);
    }
  }
  RESTORE.starting = false;
  if (!job) {
    renderRestore();
    // The button lost the focus while it was disabled.
    document.getElementById(restoreLocked() ? back : "restore-title").focus();
    return;
  }
  RESTORE.stopping = false;
  RESTORE.asked += 1;
  // The copies of before this restore are read again should it fail.
  RESTORE.look = RESTORE.checked = RESTORE.opened = null;
  adoptRestoreJob(job);
  document.getElementById("restore-title").focus();
  // A very small copy can have ended before its first answer.
  if (job.status !== "running") await announceRestoreEnd(false);
}

async function stopRestore() {
  // The button is about to be disabled: the focus would be lost with it.
  document.getElementById("restore-now").focus();
  RESTORE.stopping = true;
  renderRestore();
  try {
    const answer = await apiCall("/api/restore/cancel", "POST", {}, true);
    // The end is left to the loop that follows the restore: it announces it.
    if (answer.status === "running") RESTORE.job = answer;
  } catch (err) {
    RESTORE.error = panelError(err);
  }
  RESTORE.stopping = false;
  renderRestore();
}

function clearRestoreWords() {
  dropUnlock();
  // Without its words the copy is the locked row again, with its field.
  closeOpened();
  RESTORE.wordsFor = null;
  document.getElementById("inp-restore-words").value = "";
}

// An unlock under way is not waited for: its answer is dropped.
function dropUnlock() {
  RESTORE.unlockAsked += 1;
  RESTORE.unlocking = false;
  sayWords("", false);
}

function sayWords(text, wrong) {
  RESTORE.wordsError = text;
  RESTORE.wordsBad = wrong;
}

// A list read again keeps the copy its words have opened.
function keepOpened() {
  const opened = RESTORE.opened;
  if (!opened) return;
  const rows = RESTORE.look.copies;
  const index = rows.findIndex((row) => row.path === opened.path && row.state === "locked");
  if (index < 0) RESTORE.opened = null;
  else rows[index] = opened.row;
}

// The words no longer open it: the row is the locked one again.
function closeOpened() {
  const opened = RESTORE.opened;
  RESTORE.opened = null;
  if (!opened || !RESTORE.look) return;
  const rows = RESTORE.look.copies;
  const index = rows.findIndex((row) => row.path === opened.path);
  if (index >= 0) rows[index] = opened.locked;
}

// The date of the list is that of the label, which is not protected by the lock.
function restoreDateDiffers() {
  const opened = RESTORE.opened;
  if (!opened || opened.path !== RESTORE.checked) return "";
  const listed = opened.locked.created;
  const real = opened.row.created;
  if (!listed || !real || Math.abs(new Date(real) - new Date(listed)) <= DAY_MS) return "";
  return restoreText("restore.date_differs", { date: formatWhen(real) });
}

function unlockProblem(answer, row) {
  if (answer.problem === "sheet") {
    return restoreText("restore.unlock_sheet", { sheet: answer.sheet, typed: answer.typed });
  }
  if (answer.problem === "gone") return restoreText("restore.fail_gone", { path: row.path });
  if (answer.problem === "online") return i18nText("restore.row_online");
  if (answer.problem === "newer") {
    return restoreText("restore.row_newer", { url: RELEASES_URL });
  }
  // A file the disk or another program refused says nothing of the copy itself.
  if (answer.problem === "damaged" && answer.unreadable) {
    return restoreText("restore.fail_unreadable", { path: row.path });
  }
  if (["refused", "damaged", "not_ours", "slow"].includes(answer.problem)) {
    return i18nText("restore.unlock_" + answer.problem);
  }
  return wordsProblem(answer);
}

// The words are tried on the copy: it then says its real date and content.
async function unlockCopy() {
  const locked = restoreLocked();
  if (!locked || RESTORE.unlocking) return;
  const field = document.getElementById("inp-restore-words");
  // The line is now that of the words, no longer that of an earlier failure.
  dropEndedRestore();
  const asked = ++RESTORE.unlockAsked;
  RESTORE.unlocking = true;
  RESTORE.wordsFor = locked.path;
  RESTORE.error = "";
  sayWords("", false);
  renderRestore();
  let answer = null;
  let error = "";
  let wrong = false;
  try {
    answer = await apiCall("/api/restore/unlock", "POST",
      { archive: locked.path, words: field.value }, true);
  } catch (err) {
    wrong = Boolean(err.code === "words" && err.payload && err.payload.problem);
    error = wrong ? wordsProblem(err.payload) : panelError(err);
  }
  while (RESTORE.held) await RESTORE.held;
  if (asked !== RESTORE.unlockAsked || !RESTORE.look) return;
  RESTORE.unlocking = false;
  if (!answer || !answer.ok) {
    sayWords(answer ? unlockProblem(answer, locked) : error,
      answer ? RESTORE_WRONG_WORDS.includes(answer.problem) : wrong);
    renderRestore();
    field.focus();
    return;
  }
  const rows = RESTORE.look.copies;
  const index = rows.findIndex((row) => row.path === locked.path);
  RESTORE.opened = { path: locked.path, row: answer.row, locked: rows[index] };
  rows[index] = answer.row;
  if (answer.row.state !== "ok") {
    RESTORE.checked = null;
    RESTORE.error = restoreRowText(answer.row);
  }
  renderRestore();
  document.getElementById("restore-now").focus();
}

// The save of the folders, then the update the panel already runs after it.
function useRestored() {
  if (RESTORE.saving) return;
  const result = RESTORE.job ? RESTORE.job.result : restoreWaiting();
  runAction(document.getElementById("btn-restore-use"), async () => {
    RESTORE.saving = true;
    RESTORE.error = "";
    renderRestore();
    try {
      if (!APP_STATE) throw new Error(i18nText("app.no_answer"));
      RESTORED_FOLDERS = { vault_path: result.vault, memory_vault_path: result.memory || "" };
      const saved = await saveTopology();
      if (!saved) {
        RESTORE.error = i18nText("restore.not_changed");
        return;
      }
      RESTORE.used = {
        detail: saved.indexed && saved.indexed.failed ? saved.indexed.text : ""
      };
      if (RESTORE.job) {
        try {
          await apiCall("/api/restore/close", "POST", {}, true);
        } catch (_err) {
          // The folders are saved: the panel forgets the job when it closes.
        }
        RESTORE.job = null;
      }
      focusAfterAction(document.getElementById("restore-title"));
    } catch (err) {
      RESTORE.error = err.message;
      throw err;
    } finally {
      RESTORE.saving = false;
      renderRestore();
    }
  });
}

function forgetRestore() {
  RESTORE.asked += 1;
  RESTORE.open = RESTORE.skipWaiting = RESTORE.targetTouched = false;
  RESTORE.noTarget = RESTORE.named = RESTORE.seen = false;
  RESTORE.job = RESTORE.look = RESTORE.used = RESTORE.looking = null;
  RESTORE.checked = RESTORE.pick = RESTORE.answered = RESTORE.shown = null;
  RESTORE.error = "";
  clearRestoreWords();
  document.getElementById("inp-restore-path").value = "";
  document.getElementById("inp-restore-target").value = "";
}

function dropRestoreJob() {
  return dropJob(RESTORE, "/api/restore/close", adoptRestoreJob, renderRestore);
}

async function closeRestore() {
  if (!await dropRestoreJob()) return;
  forgetRestore();
  renderRestore();
  const open = document.getElementById("btn-restore-open");
  if (!open.hidden) open.focus();
}

function openRestore() {
  if (!RESTORE.open || RESTORE.used) {
    forgetRestore();
    RESTORE.open = true;
    lookForCopies();
  }
  document.getElementById("restore-title").focus();
}

function wireRestore() {
  // The second click of a double click and a key held down are not a press.
  const on = (id, act) => {
    const button = document.getElementById(id);
    button.addEventListener("click", (event) => {
      if (!(event && event.detail > 1)) act();
    });
    button.addEventListener("keydown", (event) => {
      if (event && event.repeat && ["Enter", " "].includes(event.key)) event.preventDefault();
    });
  };
  const card = document.getElementById("restore-card");
  card.addEventListener("pointerdown", holdRestore);
  card.addEventListener("keydown", holdRestore);
  on("btn-restore-open", openRestore);
  on("home-cta-restore", openRestore);
  on("btn-restore-start", pressRestore);
  // A mouse press leaves the focus where it is: an erased folder is not filled under it.
  document.getElementById("btn-restore-start")
    .addEventListener("mousedown", (event) => event.preventDefault());
  on("btn-restore-use", useRestored);
  on("btn-restore-unlock", unlockCopy);
  const words = document.getElementById("inp-restore-words");
  words.addEventListener("input", () => {
    dropUnlock();
    closeOpened();
    RESTORE.error = "";
    RESTORE.wordsFor = RESTORE.checked;
    renderRestore();
  });
  words.addEventListener("keydown", (event) => {
    if (!event || event.key !== "Enter" || event.repeat || event.isComposing) return;
    event.preventDefault();
    unlockCopy();
  });
  on("btn-restore-stop", stopRestore);
  on("btn-restore-close", closeRestore);
  on("btn-restore-mcp", () => activateTab("mcp", true));
  on("btn-restore-other", () => {
    RESTORE.skipWaiting = true;
    renderRestore();
    document.getElementById("restore-title").focus();
  });
  on("btn-restore-again", () => {
    if (RESTORE.job && RESTORE.lost) followRestore();
    else askForCopies();
    document.getElementById("restore-title").focus();
  });
  const path = document.getElementById("inp-restore-path");
  path.addEventListener("input", () => {
    RESTORE.named = false;
    renderRestore();
  });
  path.addEventListener("keydown", async (event) => {
    if (!event || event.key !== "Enter" || event.repeat || event.isComposing) return;
    event.preventDefault();
    await askForCopies("enter");
    // A locked copy found asks for its words above the field: the focus goes there.
    if (document.activeElement === path && RESTORE.looking === null &&
        restoreField("inp-restore-path") === RESTORE.answered && restoreLocked()) {
      words.focus();
    }
  });
  const target = document.getElementById("inp-restore-target");
  target.addEventListener("input", () => {
    RESTORE.targetTouched = true;
    if (restoreField("inp-restore-target")) RESTORE.noTarget = false;
    renderRestore();
  });
  // Left empty, the proposed folder comes back. A window left is not a field left.
  target.addEventListener("blur", async () => {
    // The refill moves the card: a press that took the focus gets its click first.
    while (RESTORE.held) await RESTORE.held;
    if (document.activeElement === target || restoreField("inp-restore-target")) return;
    RESTORE.targetTouched = RESTORE.noTarget = false;
    renderRestore();
  });
  renderRestore();
}

// The question of Home, when there is no note to show.
function renderHomeRestore(state) {
  const rdy = state.readiness;
  const damaged = state.profile_snapshot && state.profile_snapshot.valid === false;
  const unchosen = !rdy.vault_ready && rdy.vault_mode !== "dual";
  showIf("home-restore", !state.read_only && Boolean(
    damaged || unchosen || rdy.folder_missing || rdy.note_files === false));
}

async function runBackupNow() {
  forgetBackupList();
  const result = document.getElementById("backup-result");
  result.textContent = "";
  let out;
  try {
    out = await apiCall("/api/backup", "POST", {});
  } finally {
    // A failed run is recorded too, and the card has to show it.
    await refreshState();
  }
  let text;
  if (out.status === "busy") {
    text = i18nText("home.backup_busy");
  } else if (out.problems) {
    text = pluralText("home.backup_done_incomplete", out.problems, {});
  } else {
    text = i18nText("home.backup_done");
  }
  // The card shows the command with its copy button: the answer of the run says the fact.
  const command = APP_STATE && APP_STATE.backup && APP_STATE.backup.docs_command;
  const short = document.getElementById("btn-backup-choose").hidden
    ? "home.backup_documents_left_out_short" : "home.backup_documents_left_out_choose";
  const notices = (out.notices || []).map((notice) => command && notice.includes(command)
    ? i18nText(short) : notice);
  if (out.eject) notices.push(i18nText("home.backup_eject"));
  result.textContent = [text, ...notices].join(" ");
  setStatus(text);
}

function renderVersion(state) {
  const line = document.getElementById("app-version");
  line.textContent = state.version
    ? formatText(i18nText("doctor.version"), { version: state.version }) : "";
  document.getElementById("releases-link").setAttribute("href", RELEASES_URL);
}

function renderRestoreWay() {
  document.getElementById("backup-restore-way").textContent = formatText(
    i18nText("home.backup_cli_only"), { button: i18nText("restore.open") });
}

function renderState(state) {
  renderVersion(state);
  // Removing migrated originals means something only once the memory has its own vault.
  document.getElementById("row-cleanup-only").hidden =
    (state.readiness || {}).vault_mode !== "dual";
  const kept = editedFieldValues();
  STATE_OLD = false;
  APP_STATE = state;
  if (!configInvalid()) forgetBlame(CONFIG_BLAMED);
  if (!((state.readiness || {}).index_stats || {}).problem) forgetBlame(INDEX_BLAMED);
  const prof = state.profile_snapshot.profile;
  // A language that could not be saved still holds for this window.
  const language = WINDOW_LANG || prof.ui_language;
  if (WINDOW_LANG) state.i18n = OTHER_I18N[WINDOW_LANG];
  applyTranslations(state.i18n, language);
  const rdy = state.readiness;
  // Once nothing is missing, an accepted folder that disappears later is asked about again.
  if (!rdy.folder_missing) ACCEPTED_FOLDERS = [];

  document.getElementById("lang-select").value = language;
  if (!CONNECTED_ANNOUNCED) {
    CONNECTED_ANNOUNCED = true;
    setStatus(state.i18n.app.connected);
  }
  // The line of an earlier run can contradict the card that was just read again.
  document.getElementById("backup-result").textContent = "";
  renderBackup(state.backup, state.read_only);
  // A copy under way or ended is shown again after a reload of the page.
  const copying = (state.emergency || {}).job;
  if (copying && !EMERGENCY.following) adoptEmergencyJob(copying);
  else renderEmergency();
  const locking = (state.locked || {}).job;
  if (locking && !LOCKED.following) adoptLockedJob(locking);
  else renderLocked();
  const restoring = (state.restore || {}).job;
  if (restoring && !RESTORE.following && !RESTORE.saving && !RESTORE.used) {
    adoptRestoreJob(restoring);
  } else {
    renderRestore();
    if (state.restore && !restoring) dropStaleRestore();
  }
  renderRestoreWay();
  renderProfileBanner(state.profile_snapshot);
  renderHome(state);

  document.getElementById("inp-vault").value = prof.vault_path || "";
  const memInput = document.getElementById("inp-mem-vault");
  memInput.value = prof.memory_vault_path || "";
  renderMemoryHint(state);
  const extraLines = Object.entries(prof.extra_read_vaults || {}).map(([k, v]) => k + "=" + v);
  document.getElementById("inp-extra-vaults").value = extraLines.join("\\n");

  const vaultKey = pathKey(prof.vault_path) + "|" + pathKey(prof.memory_vault_path);
  const vaultChanged = Boolean(LAST_VAULT_KEY && vaultKey !== LAST_VAULT_KEY);
  // Another vault has another VAULT.yaml: edits of the previous one do not follow.
  if (vaultChanged) VAULT_CFG_FIELDS.forEach((id) => { delete kept[id]; });
  // A file changed on disk under unsaved edits is not loaded over them: the view keeps
  // its old hash, so saving reports the conflict instead of overwriting the file.
  const keepVaultCfg = Boolean(VAULT_CFG_BASE &&
    VAULT_CFG_BASE.hash !== state.vault_config_snapshot.content_hash &&
    VAULT_CFG_FIELDS.some((id) => id in kept));
  if (keepVaultCfg) {
    renderVaultCfgBadge(state.vault_config_snapshot);
    if (!configInvalid()) {
      // Repaired: its errors and the offer to reset it are those of a file that is gone.
      document.getElementById("vault-cfg-errors").hidden = true;
      document.getElementById("row-vault-cfg-reset").hidden = true;
      document.getElementById("chk-vault-cfg-reset").checked = false;
    }
    document.getElementById("lbl-cas-hash").textContent =
      state.vault_config_snapshot.content_hash;
  } else {
    renderVaultCfg(state.vault_config_snapshot);
  }
  showVaultCfgReadable(Boolean(rdy.folder_missing), kept);
  // With a folder gone the badge and the notice already say why.
  document.getElementById("vault-cfg-stale").hidden = !keepVaultCfg ||
    Boolean(rdy.folder_missing);

  // The client and scope lists are choices of the user, not server values: keep them.
  const choices = ["sel-mcp-client", "sel-mcp-scope", "sel-migrate-scope"]
    .map((id) => [id, document.getElementById(id).value]);
  populateAllChoiceSelects(state, false);
  choices.forEach(([id, value]) => {
    if (value) document.getElementById(id).value = value;
  });
  // A choice made for one vault is not one for another.
  if (LAST_VAULT_KEY && vaultKey !== LAST_VAULT_KEY) WRITE_TOUCHED = WRITE_DROPPED = false;
  renderWriteBox(state.mcp_targets);
  renderManualSteps(state.manual_steps || []);
  renderMcpTargets(state.mcp_targets);
  if (LAST_VAULT_KEY && vaultKey !== LAST_VAULT_KEY) {
    STATS_CACHE = null;
    GRAPH_CACHE = null;
    HISTORY_CACHE = null;
    SYNC_CACHE = null;
    MIGRATION_CACHE = null;
    COMPACT_CACHE = null;
    forgetCompactionPreview();
    LAST_SEARCH_RES = null;
    SELECTED_SEARCH_INDEX = 0;
    forgetInbox();
    renderInboxList();
    [
      "backup-result",
      "doctor-stats-output",
      "graph-output",
      "history-output",
      "vaults-output",
      "compact-output",
      "search-results-list",
      "search-preview-box"
    ].forEach((boxId) => {
      const box = document.getElementById(boxId);
      if (box) box.replaceChildren();
      showPanel(boxId, false);
    });
    emptyResultsList();
    forgetBackupList();
    forgetBackupChoice();
    // The disks and the sizes read were those of the other folders.
    if (!EMERGENCY.job) {
      forgetEmergency();
      renderEmergency();
    }
    LOCKED.made = null;
    if (!LOCKED.job) {
      forgetLocked();
      renderLocked();
    }
    REPAIRED.clear();
  }
  // Another vault has another journal: the count of the previous one does not follow.
  if (LAST_VAULT_KEY && vaultKey !== LAST_VAULT_KEY) loadReviewCount();
  LAST_VAULT_KEY = vaultKey;
  refreshActionAvailability();
  rememberServerValues(keepVaultCfg ? VAULT_CFG_FIELDS : []);
  Object.entries(kept).forEach(([id, value]) => {
    if (!(keepVaultCfg && VAULT_CFG_FIELDS.includes(id))) {
      setFieldValue(document.getElementById(id), value);
    }
  });
  refreshActionAvailability();
  renderInboxAll();
  if (HISTORY_CACHE) renderHistory(HISTORY_CACHE);
  if (rdy.folder_missing) forgetDiagnosis();
  // A state read again follows an action, or may say what the kept result denies.
  outdateDiagnosis();
  renderDoctorEmptyHint();
}

// The last read of the state failed: every redraw of what is held says so.
let STATE_OLD = false;
// The diagnosis kept while the panel was stopped no longer counts once it answers.
let DIAGNOSIS_OLD = false;

// What is on screen was true when it was read: it must not pass for the present state.
function markStateOld() {
  STATE_OLD = true;
  markHomeOld();
  markBackupOld();
}

function markBackupOld() {
  const backup = document.getElementById("backup-badge");
  if (!backup.hidden) setBadge(backup, "warn", i18nText("home.state_old"));
}

function markHomeOld() {
  // A rebuild may have repaired the index that this line still calls damaged.
  document.getElementById("vaults-index-damaged").hidden = true;
  setBadge(document.getElementById("home-status-badge"), "warn", i18nText("home.state_old"));
  document.getElementById("home-verdict").textContent = i18nText("home.verdict_old");
  document.getElementById("home-cta-retry").hidden = false;
  showNextStep("home-cta-retry");
}

async function refreshState(saved) {
  let st;
  try {
    st = await apiCall("/api/state");
  } catch (err) {
    if (APP_STATE && !PANEL_STOPPED) markStateOld();
    // The action is done all the same, though the page could not be read after it. A stopped
    // panel cannot run the checks again: their result stays until the panel answers.
    if (PANEL_STOPPED) DIAGNOSIS_OLD = true;
    else outdateDiagnosis();
    throw err;
  }
  forgetEdits(saved);
  renderState(st);
}

// Without a first state the page holds no fact: it says so instead of showing zeros.
async function loadFirstState() {
  try {
    await refreshState();
  } catch (err) {
    if (!APP_STATE && !PANEL_STOPPED) {
      setBadge(document.getElementById("home-status-badge"), "error",
        i18nText("home.state_not_loaded"));
      document.getElementById("home-verdict").textContent =
        i18nText("home.verdict_not_loaded");
      document.getElementById("home-cta-retry").hidden = false;
      showNextStep("home-cta-retry");
    }
    throw err;
  }
  loadReviewCount();
}

function collectProfileDraft() {
  const extraRaw = document.getElementById("inp-extra-vaults").value.split("\\n");
  const extraMap = {};
  extraRaw.forEach((line, index) => {
    const t = line.trim();
    if (!t) return;
    const idx = t.indexOf("=");
    const prefix = idx < 0 ? "" : t.slice(0, idx).trim();
    const refusal = idx < 0 ? "vaults.extra_line_invalid"
      : (Object.prototype.hasOwnProperty.call(extraMap, prefix)
        ? "vaults.extra_line_duplicate" : "");
    if (refusal) {
      const failure = new Error(formatText(i18nText(refusal), { line: index + 1, text: t }));
      failure.field = "extra_read_vaults";
      throw failure;
    }
    extraMap[prefix] = t.slice(idx + 1).trim();
  });
  // Nothing on the page edits the timeout: a stored one is written back unchanged.
  const held = APP_STATE && APP_STATE.profile_snapshot && APP_STATE.profile_snapshot.profile;
  const draft = {
    vault_path: document.getElementById("inp-vault").value.trim(),
    memory_vault_path: document.getElementById("inp-mem-vault").value.trim(),
    extra_read_vaults: extraMap,
    ui_language: document.getElementById("lang-select").value,
    cli_timeout_seconds: (held && held.cli_timeout_seconds) || 30
  };
  // Under a strict policy the select shows the forced value, not the user's choice: keep a stored
  // strict, and otherwise leave the key out so the stored (default) mode survives the policy.
  const stored = APP_STATE && APP_STATE.profile_snapshot.profile.durability;
  if (!serverGates().strictDurability) {
    draft.durability = document.getElementById("sel-durability").value || "best-effort";
  } else if (stored === "strict") {
    draft.durability = "strict";
  }
  return draft;
}

// Two spellings of one folder give one key: separators, trailing slash, Windows case.
function pathKey(path) {
  const unified = (path || "").trim().split("\\\\").join("/");
  const unc = unified.startsWith("//");
  const key = unified.split("/").filter(
    (part, index) => part !== "." && (part !== "" || index === 0 || (unc && index === 1))
  ).join("/");
  return unc || key.charAt(1) === ":" ? key.toLowerCase() : key;
}

// VAULT.yaml belongs to one vault: moving to another one drops its unsaved edits.
function confirmVaultChange(vaultPath, memoryPath) {
  const snapshot = APP_STATE && APP_STATE.profile_snapshot;
  const stored = snapshot && snapshot.profile;
  if (!stored || (pathKey(vaultPath) === pathKey(stored.vault_path) &&
      pathKey(memoryPath) === pathKey(stored.memory_vault_path))) return true;
  if (!VAULT_CFG_FIELDS.some(fieldEdited)) return true;
  return window.confirm(i18nText("vaults.vault_change_discards_settings"));
}

// Folders the user accepted to create in a save that failed. The profile may already store
// them, so the server would neither ask again nor create them without this list.
let ACCEPTED_FOLDERS = [];
// A failed save left another vault stored: the save that succeeds still has to index it.
let INDEX_PENDING = false;

// The server stored the folders and could not describe them: they are the saved ones now.
function acceptSavedTopology(draft) {
  const snapshot = APP_STATE && APP_STATE.profile_snapshot;
  if (!snapshot || !snapshot.profile) return;
  const before = { profile_snapshot: { profile: snapshot.profile } };
  snapshot.profile = Object.assign({}, snapshot.profile, draft);
  TOPOLOGY_FIELDS.forEach((id) => {
    const el = document.getElementById(id);
    el.dataset.serverValue = fieldValue(el);
  });
  ACCEPTED_FOLDERS = [];
  // Saved, and no state is read: the checks and the lines on screen are of the former folders.
  outdateDiagnosis();
  if (!PANEL_STOPPED) markStateOld();
  if (savedFoldersChanged(before, APP_STATE)) INDEX_PENDING = true;
}

// When set, these replace the two folders of the stored profile; the fields are not read.
let RESTORED_FOLDERS = null;
async function saveTopology() {
  const folders = RESTORED_FOLDERS;
  RESTORED_FOLDERS = null;
  const draft = folders ? Object.assign({ extra_read_vaults: {} },
    APP_STATE.profile_snapshot.profile,
    { ui_language: document.getElementById("lang-select").value }, folders)
    : collectProfileDraft();
  if (!confirmVaultChange(draft.vault_path, draft.memory_vault_path)) return null;
  if (APP_STATE && APP_STATE.profile_snapshot && APP_STATE.profile_snapshot.profile) {
    const stored = APP_STATE.profile_snapshot.profile;
    draft.cli_timeout_seconds = stored.cli_timeout_seconds;
    draft.enable_write = stored.enable_write;
    if (!serverGates().strictDurability) {
      draft.durability = stored.durability;
    } else if (stored.durability === "strict") {
      draft.durability = "strict";
    } else {
      delete draft.durability;
    }
  }
  const body = {
    expected_hash: APP_STATE ? APP_STATE.profile_snapshot.content_hash : null,
    profile: draft
  };
  if (APP_STATE && APP_STATE.profile_snapshot.valid === false) {
    // Home shows no value: the question of a restore names the folder it brings.
    const question = folders
      ? formatText(i18nText("restore.profile_reset"), { folder: folders.vault_path })
      : i18nText("vaults.profile_reset_confirm");
    if (!window.confirm(question)) return null;
    body.reset_profile = true;
  }
  // The restored folders bring their own settings: asking would be asking twice.
  if (folders) {
    body.accept_settings = [folders.vault_path, folders.memory_vault_path].filter(Boolean);
  }
  if (ACCEPTED_FOLDERS.length) body.create_missing = ACCEPTED_FOLDERS.slice();
  let st = null;
  try {
    st = await postWithFolderAnswer("/api/topology", body);
  } catch (err) {
    if (err.declined) {
      ["inp-vault", "inp-mem-vault"].forEach((id) => {
        const el = document.getElementById(id);
        if (el.dataset.serverValue !== undefined) el.value = el.dataset.serverValue;
      });
    }
    if (err.code === "saved_reload_failed") {
      acceptSavedTopology(draft);
      err.warn = true;
    }
    if (err.code === "folder_failed") {
      const prior = APP_STATE;
      // Show what the server kept, under the fields still being edited.
      try {
        await refreshState("");
      } catch (refreshErr) {
        // The refusal matters more than a failed refresh.
      }
      // Kept after the refresh, which empties the list when it finds no folder missing.
      ACCEPTED_FOLDERS = body.create_missing || [];
      if (prior && savedFoldersChanged(prior, APP_STATE)) INDEX_PENDING = true;
    }
    throw err;
  }
  ACCEPTED_FOLDERS = [];
  const before = APP_STATE || {};
  const changed = Boolean(APP_STATE) && (INDEX_PENDING || savedFoldersChanged(before, st));
  INDEX_PENDING = false;
  if (changed) {
    // Before the state is rendered: the lines of this change are drawn from the list.
    STALE_ASSISTANTS = STALE_ASSISTANTS.concat(assistantsLeftBehind(before, st));
  }
  forgetEdits("topology");
  renderState(st);
  setStatus(i18nText("vaults.topology_saved"));
  const stored = (st.profile_snapshot && st.profile_snapshot.profile) || {};
  const created = (body.create_missing || []).some(
    (path) => pathKey(path) === pathKey(stored.vault_path));
  const indexed = (changed || folders) && canIndexAfterSave(st)
    ? await indexSavedVault(created) : null;
  const result = indexed || { text: i18nText("vaults.topology_saved"), failed: false };
  setStatus([result.text, assistantSentences(st.mcp_targets || [])].filter(Boolean).join(" "),
    result.failed);
  return { indexed: indexed };
}

// Never on a folder the server would refuse, nor where a policy confines the writes.
function canIndexAfterSave(state) {
  const readiness = state.readiness || {};
  const roots = (state.policy && state.policy.allowed_write_roots) || [];
  return Boolean(readiness.vault_ready && !readiness.folder_missing && !state.read_only &&
    !roots.length);
}

// A failed reload of the page is not a failed update: it is told apart.
async function updateIndex(rebuild) {
  const out = await apiCall("/api/sync", "POST", { rebuild: Boolean(rebuild) });
  let stale = "";
  try {
    await refreshState();
  } catch (err) {
    stale = i18nText("vaults.page_not_reloaded");
  }
  renderSync(out);
  return { out: out, stale: stale };
}

async function updateIndexAndAnnounce(rebuild) {
  const { out, stale } = await updateIndex(rebuild);
  announceSync(out, stale);
}

// A message put before another sentence has to end its own.
function asSentence(text) {
  return /[.!?]$/.test(text) ? text : text + ".";
}

// The save is done: a failed update is told after it, never as a failed save. A note left
// out of the update, or a VAULT.yaml that stops it, is a warning.
async function indexSavedVault(created) {
  SYNC_SENTENCE = i18nText("vaults.saved_indexing");
  setStatus("");
  try {
    const { out, stale } = await updateIndex();
    const notes = APP_STATE.readiness.index_stats.note_count;
    let first = i18nText("vaults.saved_index_updated");
    if (!stale && notes === 0 && !(out.stats || {}).checked_notes) {
      first = i18nText(created ? "vaults.saved_new_folder" : "vaults.saved_no_note");
    } else if (!stale) {
      first = pluralText("vaults.saved_indexed", notes, {});
    }
    const problems = syncProblems(out);
    return { text: [first, ...problems, stale].filter(Boolean).join(" "),
      failed: problems.length > 0 && "warn" };
  } catch (err) {
    await reloadIfDenied(err);
    return { text: formatText(i18nText("vaults.saved_not_indexed"),
      { message: asSentence(err.message) }),
    failed: err.code === "vault_config_invalid" && "warn" };
  } finally {
    SYNC_SENTENCE = "";
  }
}

// Excluded folders are applied by an index update: it follows a save that changed them.
async function saveSettings() {
  const excluded = () => JSON.stringify(
    (VAULT_CFG_BASE && VAULT_CFG_BASE.values.excluded_folders) || []);
  const before = excluded();
  const saved = await saveVaultConfig();
  if (!saved || excluded() === before || !canIndexAfterSave(APP_STATE || {})) return;
  let update;
  let failed = saved.failed;
  try {
    const { out, stale } = await updateIndex();
    const first = stale ? i18nText("vaults.index_updated_uncounted")
      : pluralText("vaults.index_updated", APP_STATE.readiness.index_stats.note_count, {});
    const problems = syncProblems(out);
    // A warning when this reload failed after the one of the save already had.
    failed = failed || (problems.length > 0 || (saved.stale && stale) ? "warn" : false);
    update = [first, ...problems, stale].filter(Boolean).join(" ");
  } catch (err) {
    const reloaded = await reloadIfDenied(err);
    if (err.code === "vault_config_invalid" || saved.stale) failed = failed || "warn";
    // Unless the page was read for this refusal, the reload of the save is the last one.
    update = [reloaded ? "" : saved.stale, formatText(i18nText("vaults.index_not_updated"),
      { message: asSentence(err.message) })].filter(Boolean).join(" ");
  }
  setStatus(saved.text + " " + update, failed);
}

async function reloadActiveTab() {
  const page = document.querySelector(".page.active");
  const tab = page && page.id ? page.id.replace("tab-", "") : "";
  if (tab === "inbox" && (INBOX.loaded || LOAD_FAILED["inbox-list"])) {
    await loadInbox(false);
    if (INBOX.selected) await openInboxRow(INBOX.selected);
  } else if (tab === "doctor" &&
      (DOCTOR_LOADED || DOCTOR_DUE || LOAD_FAILED["doctor-output"])) {
    await loadDiagnostics();
  } else if (tab === "history" && (HISTORY_CACHE || LOAD_FAILED["history-output"])) {
    await loadHistory();
  } else if (tab === "graph" && (GRAPH_CACHE || LOAD_FAILED["graph-output"])) {
    await loadGraph();
  } else if (tab === "search" && LAST_SEARCH_REQUEST &&
      (LAST_SEARCH_RES || LOAD_FAILED["search-results-list"])) {
    await reloadSearch();
  }
}

// The last search again, as it was sent: the fields may hold another one by now.
async function reloadSearch() {
  await loadInto("search-results-list", reloadSearch, async () => renderSearchResults(
    await apiCall("/api/search", "POST", LAST_SEARCH_REQUEST)));
}

async function refreshAndAnnounce(recheck) {
  const discard = STATE_FIELDS.some(fieldEdited) &&
    window.confirm(i18nText("app.discard_edits_confirm"));
  await refreshState(discard ? "all" : "");
  const readiness = (APP_STATE && APP_STATE.readiness) || {};
  // Asked about the folder: answer about it, and do not reload a page the server would refuse.
  if (recheck && readiness.folder_missing) {
    setStatus(folderNotice(readiness, "app.folder_still_missing"));
    return;
  }
  await reloadActiveTab();
  // A result shown before this refresh may be about a file that is gone.
  if (!BACKUP_CHECKING) BACKUP_VERIFIED = null;
  await reloadOpenBackupList();
  loadReviewCount();
  setStatus(i18nText("app.refreshed"));
  if (recheck) {
    // The button leaves with the notice: the focus goes to the title of the page shown.
    const page = document.querySelector(".page.active");
    const heading = page ? page.querySelector(".headline") : null;
    if (heading) focusAfterAction(heading);
  }
}

function announceMigration(mig) {
  setStatus(pluralText("vaults.migration_done", Number(mig.verified_files || 0), {
    source: i18nText(mig.source_cleaned
      ? "vaults.result_source_cleaned" : "vaults.result_source_kept")
  }));
}

async function savePreferences(preferences) {
  const res = await apiCall("/api/preferences", "POST", {
    expected_hash: APP_STATE ? APP_STATE.profile_snapshot.content_hash : null,
    preferences
  });
  if (APP_STATE) APP_STATE.profile_snapshot.content_hash = res.profile_snapshot.content_hash;
  return res;
}

// The reason of a failure is a sentence of the panel: it is taken again for the same copy.
// A running job, and one that the panel no longer has, stay as they are.
function retellFailure(view, fresh) {
  const job = view.job;
  if (!job || job.status !== "failed" || !fresh || fresh.status !== "failed") return;
  if (fresh.reason === job.reason && fresh.folder === job.folder) job.message = fresh.message;
}

// The card mixes catalog sentences with ones the server wrote: it is asked for them again.
// "language" draws the open block again too. The end of a check does not: it would take
// the focus from a proposal and untick the yes of a review that has not changed.
async function redrawBackup(language) {
  // This can run beside an action: a late answer must not cover a newer state.
  const shown = APP_STATE;
  try {
    const read = await apiCall("/api/state");
    shown.backup = read.backup;
    // The reason of an ended copy was written in the former language.
    if (language) {
      retellFailure(EMERGENCY, (read.emergency || {}).job);
      retellFailure(LOCKED, (read.locked || {}).job);
    }
    // The same answer can say that the index is damaged: the page must not deny it.
    const stats = (read.readiness || {}).index_stats || {};
    if (stats.problem) {
      shown.readiness.index_stats = stats;
      renderHome(APP_STATE);
    }
  } catch (err) {
    // The card keeps what it had, and says that it is old.
    if (!PANEL_STOPPED) markStateOld();
  }
  // Written in the previous language.
  document.getElementById("backup-result").textContent = "";
  renderBackup(APP_STATE.backup, APP_STATE.read_only);
  if (language && !document.getElementById("backup-choice").hidden) {
    document.getElementById("backup-dest-status").textContent = "";
    renderBackupProposals();
    renderBackupReview();
  }
}

// The language chosen in this window when saving it was refused.
let WINDOW_LANG = "";

// The warning of a language change that was not saved: a later change must not bring it back.
let LANGUAGE_WARNING = "";

// What the bar says now, unless it only says that the page is connected.
function lastBarMessage() {
  const said = document.getElementById("status-message").textContent;
  const errorEl = document.getElementById("status-error");
  const failed = errorEl.textContent === LANGUAGE_WARNING ? "" : errorEl.textContent;
  return { said: said === i18nText("app.connected") ? "" : said, failed: failed,
    kind: errorEl.getAttribute("data-kind") };
}

async function saveLanguage(last) {
  const selectEl = document.getElementById("lang-select");
  const lang = selectEl.value;
  const prevLang = document.documentElement.lang;
  let res;
  try {
    res = await savePreferences({ ui_language: lang });
  } catch (err) {
    // The page holds every language: the window changes, and says nothing was saved.
    const bundle = OTHER_I18N[lang];
    if (!bundle) {
      selectEl.value = prevLang;
      throw err;
    }
    WINDOW_LANG = lang;
    await applyLanguage({ i18n: bundle,
      profile_snapshot: APP_STATE && APP_STATE.profile_snapshot }, lang);
    setStatus(formatText(i18nText("app.language_not_saved"),
      { message: asSentence(err.message) }), "warn");
    LANGUAGE_WARNING = document.getElementById("status-error").textContent;
    return;
  }
  WINDOW_LANG = "";
  await applyLanguage(res, lang);
  // The result of the last action stays: it is not lost with the old language.
  if (last && (last.said || last.failed)) {
    document.getElementById("status-message").textContent = last.said;
    const errorEl = document.getElementById("status-error");
    errorEl.textContent = last.failed;
    // A warning stays a warning: the colour says whether the action worked.
    if (last.failed) errorEl.setAttribute("data-kind", last.kind);
  }
}

async function applyLanguage(res, lang) {
  if (APP_STATE) {
    APP_STATE.i18n = res.i18n;
    APP_STATE.profile_snapshot = res.profile_snapshot;
    applyTranslations(res.i18n, lang);
    setStatus(res.i18n.app.connected);
    renderProfileBanner(APP_STATE.profile_snapshot);
    renderHome(APP_STATE);
    renderMemoryHint(APP_STATE);
    renderVersion(APP_STATE);
    await redrawBackup(true);
    renderRestoreWay();
    renderRestore();
    relabelEmergency();
    relabelLocked();
    populateAllChoiceSelects(APP_STATE, true);
    applyBanner(serverGates());
    applyDurabilityLocks(serverGates());
    if (MCP_SETUP_CACHE) renderMcpSetup(MCP_SETUP_CACHE);
    else renderMcpTargets(APP_STATE.mcp_targets);
    renderWriteBox(APP_STATE.mcp_targets);
    renderManualSteps(APP_STATE.manual_steps || []);
    const vcfg = APP_STATE.vault_config_snapshot;
    if (vcfg) renderVaultCfgBadge(vcfg);
  } else {
    applyTranslations(res.i18n, lang);
  }
  renderInboxAll();
  if (SYNC_CACHE) renderSync(SYNC_CACHE);
  if (MIGRATION_CACHE) {
    renderMigration(MIGRATION_CACHE.mig, MIGRATION_CACHE.clientsRequested,
      MIGRATION_CACHE.cleanup);
  }
  if (LAST_SEARCH_RES) renderSearchResults(LAST_SEARCH_RES);
  if (BACKUP_LIST) renderBackupList();
  if (GRAPH_CACHE) renderGraph(GRAPH_CACHE);
  if (COMPACT_CACHE) renderCompaction(COMPACT_CACHE);
  if (HISTORY_CACHE) renderHistory(HISTORY_CACHE);
  if (STATS_CACHE) renderStats(STATS_CACHE);
  if (DOCTOR_LOADED) {
    try {
      await loadDoctor();
    } catch (err) {
      // Like the figures below: the box of the checks says it, not the language change.
      await reloadIfDenied(err);
    }
  } else {
    renderDoctorEmptyHint();
  }
  // Read again, not only relabelled: the notes may have changed since they were counted.
  if (STATS_CACHE) {
    try {
      await loadStats();
    } catch (err) {
      // The box of the figures shows the failure and its retry button: the change of
      // language still has its own result to say.
      await reloadIfDenied(err);
    }
  }
}

// The key of VAULT.yaml each of its fields holds.
const VAULT_CFG_KEYS = {
  "txt-excluded": "excluded_folders",
  "txt-archive-tags": "archive_tags",
  "txt-query-exp": "query_expansion"
};

// The page could not be read again after a save. A field that was really saved takes what it
// held at the press as its reference, one that was not sent keeps its own, and text changed
// since the press stays. No reference is dropped: without one, typed text is no edit.
function keepSavedFields(written, noted, saved) {
  saved.forEach((id) => { document.getElementById(id).dataset.serverValue = noted[id]; });
  // The answer of the save holds what the file says now.
  const snapshot = written && written.vault_config_snapshot;
  if (!snapshot || !snapshot.values || !snapshot.content_hash) return;
  const held = VAULT_CFG_FIELDS.map((id) => [id, document.getElementById(id).value]);
  APP_STATE.vault_config_snapshot = Object.assign({ empty: false }, snapshot);
  renderVaultCfg(APP_STATE.vault_config_snapshot);
  held.forEach(([id, value]) => {
    const el = document.getElementById(id);
    if (value !== noted[id]) el.value = value;
    // The saved value as the file spells it: not an edit.
    else if (saved.includes(id)) el.dataset.serverValue = el.value;
  });
  lockVaultCfgFields(false);
  document.getElementById("vault-cfg-stale").hidden = true;
}

async function saveVaultConfig() {
  if (!APP_STATE || !VAULT_CFG_BASE) return;
  // What the fields held at the press: text typed while the save runs was not saved.
  const noted = {};
  SAVED_SCOPES.settings.forEach((id) => {
    noted[id] = fieldValue(document.getElementById(id));
  });
  const reset = vaultCfgResetRequested();
  const prof = APP_STATE.profile_snapshot.profile;
  const preferences = {};
  const durability = document.getElementById("sel-durability").value;
  // A select the policy forced to strict is not an edit: only a value the user chose is sent.
  const durabilityBaseline = serverGates().strictDurability ? "strict" : prof.durability;
  if (durability && durability !== durabilityBaseline) preferences.durability = durability;
  const edited = {};
  if (VAULT_CFG_BASE.valid || reset) {
    const current = vaultCfgFieldValues();
    Object.keys(current).forEach((key) => {
      if (reset || JSON.stringify(current[key]) !== JSON.stringify(VAULT_CFG_BASE.values[key])) {
        edited[key] = current[key];
      }
    });
  } else if (!Object.keys(preferences).length) {
    throw new Error(i18nText(configInvalid()
      ? "settings.config_invalid" : "settings.values_not_from_vault"));
  }
  if (!Object.keys(edited).length && !Object.keys(preferences).length) {
    setStatus(i18nText("settings.nothing_to_save"));
    return;
  }
  if (reset && !window.confirm(i18nText(VAULT_CFG_BASE.empty
    ? "settings.reset_empty_confirm" : "settings.reset_confirm"))) return;
  let vaultConfigSaved = false;
  let written = null;
  // The server found that the file already says what was sent.
  let unwritten = false;
  let nowhere = [];
  // What the save says of the copy it kept of the previous VAULT.yaml, when it made one.
  let copied = "";
  if (Object.keys(edited).length) {
    written = await apiCall("/api/vault-config", "POST", {
      expected_hash: VAULT_CFG_BASE.hash,
      values: edited,
      reset
    });
    nowhere = (written && written.folders_not_found) || [];
    if (written && written.previous_copy_name) {
      // A reset has said in its question that the content goes: only the name is left.
      copied = formatText(
        i18nText(reset ? "settings.previous_copy" : "settings.previous_copy_comments"),
        { name: written.previous_copy_name });
    }
    unwritten = Boolean(written && written.unchanged);
    vaultConfigSaved = !unwritten;
  }
  const savedFields = written
    ? VAULT_CFG_FIELDS.filter((id) => VAULT_CFG_KEYS[id] in edited) : [];
  if (Object.keys(preferences).length) {
    // VAULT.yaml and the per-user profile are two files: they cannot change together.
    // When the second write fails, say which half was kept instead of a bare error.
    try {
      await savePreferences(preferences);
    } catch (err) {
      if (!vaultConfigSaved) throw err;
      // The full conflict sentence says nothing was saved, which is false for this half.
      const reason = err && err.code === "settings_changed"
        ? i18nText("settings.partial_conflict_reason")
        : (err && err.message ? err.message : String(err));
      const partial = [formatText(i18nText("settings.partial_saved"), { error: reason }),
        copied].filter(Boolean).join(" ");
      try {
        await refreshState("vault-config");
      } catch (refreshErr) {
        // The partial-save message matters more than a failed refresh.
        keepSavedFields(written, noted, savedFields);
      }
      setStatus(partial, true);
      return { text: partial, stale: "", failed: true };
    }
  }
  // A VAULT.yaml that cannot be used took nothing: what was typed for it stays.
  const unsent = !VAULT_CFG_BASE.valid && !reset;
  const left = unsent && VAULT_CFG_FIELDS.some(fieldEdited);
  const scope = unsent ? "preferences" : "settings";
  let stale = "";
  try {
    await refreshState(scope);
  } catch (err) {
    // What was written stays written: say so, and do not keep it as a pending edit.
    if (preferences.durability) {
      APP_STATE.profile_snapshot.profile.durability = preferences.durability;
      savedFields.push("sel-durability");
    }
    keepSavedFields(written, noted, savedFields);
    stale = i18nText("vaults.page_not_reloaded");
  }
  // The pressed button can be locked again: the next step takes the focus.
  if (unsent && configInvalid()) {
    focusAfterAction(document.getElementById("chk-vault-cfg-reset"));
  }
  if (left) {
    const kept = [i18nText(configInvalid() ? "settings.vault_config_not_saved"
      : "settings.vault_config_repaired_not_saved"), stale].filter(Boolean).join(" ");
    // No index update follows: nothing of VAULT.yaml was sent.
    setStatus(kept, "warn");
    return { text: kept, stale: "", failed: "warn" };
  }
  const said = [];
  if (!unwritten || Object.keys(preferences).length) said.push(i18nText("settings.saved"));
  if (unwritten) said.push(i18nText("settings.nothing_written"));
  if (copied) said.push(copied);
  if (nowhere.length) {
    said.push(formatText(i18nText("settings.folder_not_found"), { names: nowhere.join(", ") }));
  }
  const text = said.join(" ");
  const failed = unwritten ? "warn" : false;
  setStatus([text, stale].filter(Boolean).join(" "), stale ? "warn" : failed);
  // Apart from the text: an index update that follows reloads the page again.
  return { text: text, stale: stale, failed: failed };
}

function translateSourceVault(rawSource) {
  const src = String(rawSource || "docs");
  if (src === "docs") return i18nText("search.source_docs") || src;
  if (src === "memory") return i18nText("search.source_memory") || src;
  if (src.startsWith("extra:")) {
    return (i18nText("search.source_extra") || "extra") + ":" + src.slice(6);
  }
  return src;
}

// "pattern" is absent for a word search; for a pattern it says whether numbers are a floor.
function renderSearchPreview(item, pattern) {
  const box = document.getElementById("search-preview-box");
  box.replaceChildren();
  showPanel("search-preview-box", Boolean(item));
  const path = document.getElementById("search-file-path");
  const filePath = (item && item.file_path) || "";
  path.textContent = filePath;
  path.hidden = !filePath;
  document.getElementById("btn-copy-search-path").hidden = !filePath;
  document.getElementById("btn-search-back").hidden = !item;
  if (!item) return;
  appendRows(box, item.note_title || item.note_rel_path || "", [
    [i18nText("search.preview_section") || "section", item.section_title || "-"],
    [i18nText("search.preview_source") || "source", translateSourceVault(item.source_vault)]
  ]);
  const text = item.text || item.snippet || item.content || "";
  if (text) appendSnippet(box, text);
  previewNotes(item, pattern).forEach((sentence) => {
    const more = document.createElement("p");
    more.className = "hint";
    more.textContent = sentence;
    box.appendChild(more);
  });
}

// The text as it reads: the found words in bold, without the marks of its headings.
function appendSnippet(box, text) {
  const body = document.createElement("p");
  const parts = text.replace(/^#{1,6}[ \\t]+/gm, "").split("**");
  // An unpaired mark is part of the text.
  const paired = parts.length % 2 === 1;
  (paired ? parts : [parts.join("**")]).forEach((part, index) => {
    if (!part) return;
    const span = document.createElement(index % 2 ? "strong" : "span");
    span.textContent = part;
    body.appendChild(span);
  });
  box.appendChild(body);
}

// What the preview does not show of the note.
function previewNotes(item, pattern) {
  if (pattern !== undefined) {
    const rest = (item.note_matches || 0) - 1;
    if (rest < 1) return [];
    return [pattern || item.matches_floor
      ? pluralText("search.others_first_floor", rest, {})
      : pluralText("search.others_first", rest, {})];
  }
  if (item.note_matches === 0) return [i18nText("search.title_only_preview")];
  if (item.shown_matches === false) {
    return [i18nText("search.match_in_title"),
      pluralText("search.holding", item.note_matches, {})];
  }
  const rest = (item.note_matches || 0) - 1;
  return rest < 1 ? [] : [pluralText("search.others", rest, {})];
}

const SEARCH_ERROR_DETAIL_MAX_CHARS = 300;
const SEARCH_ERROR_KEYS_BY_CODE = {
  search_query_too_large: () => i18nText("search.error_query_too_large"),
  search_index_stale: () => i18nText("search.error_index_stale"),
  vault_lock_busy: () => i18nText("search.error_lock_busy"),
  regex_glob_invalid: () => i18nText("search.error_glob_invalid"),
  regex_glob_no_files: () => i18nText("search.error_glob_no_files"),
  duplicate_note_identity: () => i18nText("search.error_duplicate_identity"),
  regex_frame_too_large: () => i18nText("search.error_frame_too_large"),
  internal_error: () => formatText(i18nText("search.error_internal"),
    { folder: (APP_STATE && APP_STATE.log_folder) || "" })
};
const SEARCH_ERROR_KEYS_BY_TYPE = {
  ValueError: () => i18nText("search.error_invalid_pattern"),
  FileNotFoundError: () => i18nText("search.error_folder"),
  PathConfinementError: () => i18nText("search.error_folder")
};

// Normalizes the search error payload (an object, or a plain string) into the
// localized headline, the optional reference and the sanitized technical detail.
function searchErrorParts(error) {
  const info = (error && typeof error === "object") ? error : { message: String(error) };
  const byCode = SEARCH_ERROR_KEYS_BY_CODE[info.code];
  const byType = SEARCH_ERROR_KEYS_BY_TYPE[info.type];
  const pick = byCode || byType;
  const headline = pick ? pick() : i18nText("search.error_generic");
  const cleaned = String(info.message || "")
    .replace(/[\\x00-\\x1f\\x7f\\u2028\\u2029\\u202a-\\u202e\\u2066-\\u2069]+/g, " ")
    .trim();
  const detail = Array.from(cleaned).slice(0, SEARCH_ERROR_DETAIL_MAX_CHARS).join("");
  const reference = info.correlation_id ? String(info.correlation_id) : "";
  return { headline: headline, detail: detail, reference: reference };
}

function renderSearchError(listEl, error) {
  const parts = searchErrorParts(error);
  const title = document.createElement("h3");
  title.textContent = i18nText("search.error_title");
  const headline = document.createElement("p");
  headline.textContent = parts.headline;
  listEl.appendChild(title);
  listEl.appendChild(headline);
  // Here the program knows that the notes changed: the way to it, with no "if".
  if (error && error.code === "search_index_stale") {
    offerIndexUpdate(listEl, LAST_SEARCH_REQUEST || {}, true);
  }
  if (parts.reference) {
    const ref = document.createElement("p");
    ref.textContent = formatText(i18nText("search.error_reference"), {
      reference: parts.reference
    });
    listEl.appendChild(ref);
  }
  if (parts.detail) {
    const detail = document.createElement("p");
    detail.className = "mono-box";
    detail.textContent = formatText(i18nText("search.error_details"), {
      detail: parts.detail
    });
    listEl.appendChild(detail);
  }
}

// What a result list does not show: matches past the cap, and notes left out because
// they changed since they were indexed.
function searchCaveats(res) {
  const caveats = [];
  if (res && res.limit_reached && (res.results || []).length) {
    caveats.push(pluralText("search.results_limited", (res.results || []).length, {}));
  }
  if (res && res.dropped_notes) {
    caveats.push(pluralText("search.results_dropped", res.dropped_notes, {}));
  }
  if (res && res.skipped_unreadable_notes) {
    caveats.push(pluralText("search.results_unreadable", res.skipped_unreadable_notes, {}));
  }
  if (res && res.search_incomplete) {
    caveats.push(i18nText("search.results_incomplete"));
  }
  return caveats;
}

function renderSearchResults(res) {
  LAST_SEARCH_RES = res;
  const listEl = document.getElementById("search-results-list");
  listEl.replaceChildren();
  if (res && res.error) {
    SELECTED_SEARCH_INDEX = 0;
    renderSearchError(listEl, res.error);
    renderSearchPreview(null);
    return;
  }
  const items = (res && res.results) || [];
  if (!items.length) {
    SELECTED_SEARCH_INDEX = 0;
    renderSearchEmpty(listEl, res);
    renderSearchPreview(null);
    return;
  }
  if (SELECTED_SEARCH_INDEX < 0 || SELECTED_SEARCH_INDEX >= items.length) {
    SELECTED_SEARCH_INDEX = 0;
  }
  searchCaveats(res).forEach((text) => {
    const note = document.createElement("p");
    note.className = "hint";
    note.textContent = text;
    listEl.appendChild(note);
  });
  const buttons = [];
  const skips = [];
  items.forEach((item, index) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "list-item" + (index === SELECTED_SEARCH_INDEX ? " selected" : "");
    if (index === SELECTED_SEARCH_INDEX) btn.setAttribute("aria-current", "true");
    searchRowLines(item, Boolean(res.matches_partial)).forEach((text, line) => {
      const span = document.createElement("span");
      span.className = line ? "list-line list-meta" : "list-line";
      span.textContent = text;
      btn.appendChild(span);
    });
    btn.addEventListener("click", () => {
      SELECTED_SEARCH_INDEX = index;
      forgetCopyFailure();
      buttons.forEach((b) => {
        b.classList.remove("selected");
        b.removeAttribute("aria-current");
      });
      btn.classList.add("selected");
      btn.setAttribute("aria-current", "true");
      renderSearchPreview(item, res.matches_partial);
      skips.forEach((skip, other) => { skip.hidden = other !== index; });
      bringIntoView("search-preview-card");
    });
    buttons.push(btn);
    listEl.appendChild(btn);
    // One per row, shown after the selected one only, so the keyboard meets one.
    const skip = skipLink("search.go_to_preview", "search-preview-title");
    skip.hidden = index !== SELECTED_SEARCH_INDEX;
    skips.push(skip);
    listEl.appendChild(skip);
  });
  renderSearchPreview(items[SELECTED_SEARCH_INDEX], res.matches_partial);
}

function searchRowLines(item, floor) {
  const source = translateSourceVault(item.source_vault);
  const lines = [item.note_title || item.note_rel_path, `[${source}] ${item.note_rel_path}`];
  if (item.note_matches) {
    lines.push(floor || item.matches_floor
      ? pluralText("search.passages_floor", item.note_matches, {})
      : pluralText("search.passages", item.note_matches, {}));
  } else if (item.note_matches === 0) {
    lines.push(i18nText("search.title_only"));
  }
  return lines;
}

// A button under a "nothing found" sentence, which then brings the person to the results.
function searchButton(listEl, label, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn";
  button.textContent = label;
  button.addEventListener("click", () => runAction(button, async () => {
    await action();
    focusAfterAction(document.getElementById("search-results-list"));
  }));
  listEl.appendChild(button);
}

// Notes written just now may not be in the index yet: a possibility, with the way to it.
function offerIndexUpdate(listEl, request, known) {
  const sync = document.getElementById("btn-sync-inc");
  if (sync.dataset.locked) return;
  if (!known) {
    const line = document.createElement("p");
    line.className = "hint";
    line.textContent = i18nText("search.maybe_not_indexed");
    listEl.appendChild(line);
  }
  searchButton(listEl, i18nText("search.update_index"), async () => {
    const { out, stale } = await updateIndex(false);
    await runSearch(request);
    announceSync(out, stale);
  });
}

// Nothing found: say why it can happen, and offer the wider look as a choice.
function renderSearchEmpty(listEl, res) {
  const request = LAST_SEARCH_REQUEST || {};
  const line = document.createElement("p");
  listEl.appendChild(line);
  if (res && res.folder_unknown) {
    const found = res.folder_spelled;
    const spelled = found
      ? [formatText(i18nText("search.folder_spelled"), { folder: found })] : [];
    line.textContent = [...spelled, formatText(i18nText("search.folder_unknown"),
      { folder: request.folder }), ...searchCaveats(res)].join(" ");
    if (found) {
      searchButton(listEl, formatText(i18nText("search.search_in_folder"), { folder: found }),
        async () => {
          document.getElementById("inp-search-folder").value = found;
          await runSearch({ query: request.query, folder: found, mode: request.mode });
        });
    }
    offerIndexUpdate(listEl, request);
    return;
  }
  const words = request.mode === "regex" ? [] : String(request.query || "").trim().split(/\\s+/)
    .filter(Boolean);
  let empty = request.mode === "regex" ? "search.empty_pattern" : "search.empty_state";
  if (res && res.in_folder) {
    empty = request.mode === "regex" ? "search.empty_pattern_in_folder" : "search.empty_in_folder";
  }
  line.textContent = [i18nText(empty), ...searchCaveats(res)].join(" ");
  if (words.length) {
    searchButton(listEl, i18nText("search.inside_words"), async () => {
      const escaped = words.map((word) => word.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&"));
      await runSearch({ query: "(?i)" + escaped.join("|"), folder: request.folder, mode: "regex" });
    });
  }
  offerIndexUpdate(listEl, request);
}

async function loadHistory() {
  await loadInto("history-output", loadHistory,
    async () => renderHistory(await apiCall("/api/history", "POST", {})));
}

// The page opened again: an old list must not pass for the current one.
async function reopenHistory() {
  let out = null;
  try {
    out = await apiCall("/api/history", "POST", {});
  } catch (err) {
    await loadHistory();
    return;
  }
  if (JSON.stringify(out) !== JSON.stringify(HISTORY_CACHE)) renderHistory(out);
}

// Assistants write while the panel is open: both lists are asked again at each opening.
function loadTabData(tabName) {
  if (tabName === "inbox" && !INBOX.loaded) runAction(null, () => loadInbox(false));
  else if (tabName === "inbox" && !BUSY) runAction(null, refreshInbox);
  if (tabName === "history" && !HISTORY_CACHE) runAction(null, loadHistory);
  else if (tabName === "history" && !BUSY) runAction(null, reopenHistory);
}

async function loadGraph() {
  await loadInto("graph-output", loadGraph,
    async () => renderGraph(await apiCall("/api/graph-health", "POST", {})));
}

async function executeSearch() {
  const field = document.getElementById("inp-search-query");
  if (!field.value.trim()) {
    // Nothing was asked: no request, and no "nothing found".
    LAST_SEARCH_REQUEST = null;
    LAST_SEARCH_RES = null;
    SELECTED_SEARCH_INDEX = 0;
    document.getElementById("search-results-list").textContent = i18nText("search.type_word");
    renderSearchPreview(null);
    setStatus(i18nText("search.type_word"));
    field.focus();
    return;
  }
  await runSearch({
    query: field.value,
    folder: document.getElementById("inp-search-folder").value,
    mode: document.getElementById("sel-search-mode").value
  });
}

async function runSearch(request) {
  SELECTED_SEARCH_INDEX = 0;
  LAST_SEARCH_REQUEST = request;
  let res = null;
  await loadInto("search-results-list", () => runSearch(request), async () => {
    res = await apiCall("/api/search", "POST", LAST_SEARCH_REQUEST);
    renderSearchResults(res);
  });
  if (!res && noVault()) return;
  if (res && res.error) {
    setStatus(searchErrorParts(res.error).headline);
    markStatusAsError();
    return;
  }
  const count = ((res && res.results) || []).length;
  const caveats = searchCaveats(res);
  // A cut list with nothing left to show has no "first results" to announce.
  if (!(res && res.limit_reached && count)) {
    caveats.unshift(pluralText("search.results_found", count, {}));
  }
  setStatus(caveats.join(" "));
}

function clearSearch() {
  LAST_SEARCH_RES = null;
  SELECTED_SEARCH_INDEX = 0;
  document.getElementById("inp-search-query").value = "";
  document.getElementById("inp-search-folder").value = "";
  emptyResultsList();
  renderSearchPreview(null);
}

// The rows of the state are read for the saved vault only.
function savedVaultTyped() {
  const profile = APP_STATE && APP_STATE.profile_snapshot && APP_STATE.profile_snapshot.profile;
  const typed = normalizeVaultPath(document.getElementById("inp-vault").value);
  return Boolean(profile && typed && typed === normalizeVaultPath(profile.vault_path));
}

// Client names are listed only when the form still holds the saved vault: the targets in the
// state were discovered for that vault, not for another one typed in the field.
// The rows a migration rewrites: the chosen scope, and every entry already on this vault.
function affectedTargets() {
  if (!savedVaultTyped()) return [];
  const scope = document.getElementById("sel-migrate-scope").value;
  return ((APP_STATE && APP_STATE.mcp_targets) || []).filter((target) =>
    (scope !== "user" && scope !== "project") || target.scope === scope ||
    target.same_vault || target.registration === "registered_this_vault");
}

function affectedClientNames() {
  return Array.from(new Set(affectedTargets().map((target) => target.display_name))).sort();
}

function migrationConfirmText(keepSource, reconfigure) {
  const paragraphs = [
    i18nText(keepSource ? "vaults.migrate_confirm_keep" : "vaults.migrate_confirm_remove")
  ];
  if (reconfigure) {
    const names = affectedClientNames();
    paragraphs.push(names.length
      ? formatText(i18nText("vaults.migrate_confirm_clients_named"), {
        clients: new Intl.ListFormat(document.documentElement.lang || "en", {
          style: "long", type: "conjunction"
        }).format(names)
      })
      : i18nText("vaults.migrate_confirm_clients_generic"));
  }
  paragraphs.push(i18nText("vaults.migrate_confirm_stop_clients"));
  return paragraphs.join("\\n\\n");
}

// An empty folder field is said under it, before any question.
function requireFolderText(inputId, key) {
  const value = document.getElementById(inputId).value.trim();
  if (!value) {
    setFieldError(inputId, i18nText(key));
    setStatus(i18nText(key), true);
  }
  return value;
}

async function runMigration() {
  const keepSource = document.getElementById("chk-keep-source").checked;
  const reconfigure = document.getElementById("chk-migrate-clients").checked;
  const vault = requireFolderText("inp-vault", "vaults.vault_required");
  if (!vault) return;
  const memory = requireFolderText("inp-mem-vault", "vaults.memory_required");
  if (!memory) return;
  const check = await apiCall("/api/migrate", "POST",
    { vault_path: vault, memory_vault_path: memory, preview: true });
  const missing = Boolean(check.preview && check.preview.memory_missing);
  const question = [migrationConfirmText(keepSource, reconfigure)]
    .concat(migrationSentences(reconfigure, memory, missing)).join("\\n\\n");
  if (!window.confirm(question)) return;
  if (!confirmVaultChange(vault, memory)) return;
  const out = await apiCall("/api/migrate", "POST", {
    vault_path: vault,
    memory_vault_path: memory,
    keep_source: keepSource,
    confirm_cleanup: !keepSource,
    client: reconfigure ? "all" : "none",
    install_scope: document.getElementById("sel-migrate-scope").value || "user"
  });
  // Set before the state is read again, which redraws the line.
  RESTART_PENDING = Array.from(new Set(RESTART_PENDING.concat(
    assistantNames((out.migration.client_installs || []).filter((row) => row.installed)))));
  await refreshState("vault-paths");
  // Kept originals are removed with a button of this block, which the result names.
  if (keepSource) document.getElementById("vaults-migrate").open = true;
  renderMigration(out.migration, reconfigure);
  announceMigration(out.migration);
}

async function runCleanupOnly() {
  const vault = requireFolderText("inp-vault", "vaults.vault_required");
  if (!vault) return;
  const memory = requireFolderText("inp-mem-vault", "vaults.memory_required");
  if (!memory) return;
  if (!window.confirm(i18nText("vaults.cleanup_only_confirm"))) return;
  let out;
  try {
    out = await apiCall("/api/migrate", "POST", {
      vault_path: vault,
      memory_vault_path: memory,
      cleanup_only: true,
      confirm_cleanup: true
    });
  } catch (err) {
    // The bar holds one line: a long refusal is written on the page, in full.
    if (!err.status || err.message.length <= STATUS_MAX_CHARS) throw err;
    // An earlier result kept here would be drawn over the refusal at the next change of
    // language.
    MIGRATION_CACHE = null;
    SYNC_CACHE = null;
    showPanel("vaults-output", true);
    const output = document.getElementById("vaults-output");
    output.textContent = err.message;
    focusAfterAction(output);
    // What the refusal is about goes along: the state is read again and the field marked.
    const refused = new Error(i18nText("vaults.cleanup_refused_see"));
    refused.code = err.code;
    refused.field = err.field;
    refused.status = err.status;
    refused.detail = err.message;
    throw refused;
  }
  await refreshState();
  renderMigration(out.migration, false, true);
  setStatus(formatText(i18nText("vaults.cleanup_done"), {
    source: i18nText(out.migration.source_cleaned
      ? "vaults.result_source_cleaned" : "vaults.result_source_kept")
  }));
}

function formatCompactionValue(val) {
  if (typeof val === "boolean") {
    return i18nText(val ? "app.bool_true" : "app.bool_false");
  }
  if (Array.isArray(val)) {
    return val.join(", ");
  }
  return val;
}

function translateCompactionField(key) {
  return i18nText("graph.compact_field_" + key) || key;
}

function renderCompaction(out) {
  COMPACT_CACHE = out;
  showPanel("compact-output", true);
  const box = document.getElementById("compact-output");
  box.replaceChildren();
  const report = out || {};
  const candidates = report.candidate_journals;
  if (report.dry_run && Array.isArray(candidates) && !candidates.length &&
      !(report.skipped_notes || []).length) {
    const nothing = document.createElement("p");
    nothing.textContent = formatText(i18nText("graph.compaction_nothing"),
      { days: report.older_than_days });
    box.appendChild(nothing);
    return;
  }
  // Said above the counts, so the report never reads as if search were up to date.
  if (report.index_behind) {
    const behind = document.createElement("p");
    behind.textContent = i18nText("graph.compaction_index_behind");
    box.appendChild(behind);
  }
  // A preview archives and writes nothing: its two zero counts would only confuse.
  const unsaid = report.dry_run ? ["dry_run", "compacted_count", "digests_written"] : ["dry_run"];
  unsaid.push("index_behind");
  const rows = Object.entries(report)
    .filter(([k, v]) => !unsaid.includes(k) && !Array.isArray(v) &&
      (v === null || typeof v !== "object"))
    .map(([k, v]) => [translateCompactionField(k), formatCompactionValue(v)]);
  if (rows.length) appendRows(box, null, rows);
  Object.entries(report).forEach(([k, v]) => {
    if (Array.isArray(v) && v.length) {
      appendList(box, translateCompactionField(k), v.map((entry) => compactionLine(k, entry)));
      if (k === "skipped_notes") appendExactReasons(box, v);
    }
  });
}

// The reasons the engine gives for leaving a note aside, by what their English line says.
const SKIP_REASONS = [
  [/anchor or alias/, "graph.reason_anchor"],
  [/more than once/, "graph.reason_duplicate"],
  [/explicit YAML frontmatter|closed YAML frontmatter/, "graph.reason_no_header"],
  [/not valid YAML/, "graph.reason_invalid_header"],
  [/block YAML mapping/, "graph.reason_header_shape"]
];

// The writer's secret refusal, which may stand inside a longer sentence.
const SECRET_REASONS = [
  [/Write refused: [\\w ]+ matches a secret redaction rule while block_secret_writes is enabled\\./,
    "graph.reason_secret"],
  [/Write refused: redaction timeout, .*? while block_secret_writes is enabled\\./,
    "graph.reason_secret_timeout"]
];

// A reason nothing here knows is shown as the engine wrote it.
function skipReason(reason) {
  const secret = SECRET_REASONS.find(([pattern]) => pattern.test(reason || ""));
  if (secret) {
    return reason.replace(secret[0], (match, offset, whole) => {
      const said = i18nText(secret[1]);
      return whole.charAt(offset + match.length) === ";" ? said.replace(/\\.$/, "") : said;
    });
  }
  const known = SKIP_REASONS.find(([pattern]) => pattern.test(reason || ""));
  return known ? i18nText(known[1]) : reason;
}

// The exact English lines of the reasons said in the language of the page.
function appendExactReasons(container, skipped) {
  const translated = skipped.filter((entry) => skipReason(entry.reason) !== entry.reason);
  if (!translated.length) return;
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = i18nText("inbox.technical_detail");
  details.appendChild(summary);
  appendList(details, null, translated.map((entry) => entry.rel_path + " - " + entry.reason));
  container.appendChild(details);
}

// One entry of a compaction list, as a sentence or the path alone.
function compactionLine(field, entry) {
  if (typeof entry === "string") return entry;
  if (field === "candidate_journals") return entry.rel_path;
  if (field === "skipped_notes") {
    return formatText(i18nText("graph.compact_skipped_item"),
      { path: entry.rel_path, reason: skipReason(entry.reason) });
  }
  if (field === "digests_planned") {
    return pluralText("graph.compact_planned_item", entry.source_note_count,
      { month: entry.month_bucket, path: entry.digest_rel_path });
  }
  return Object.entries(entry)
    .map(([key, value]) => translateCompactionField(key) + ": " + formatCompactionValue(value))
    .join(", ");
}

window.addEventListener("DOMContentLoaded", () => {
  applyTranslations(FALLBACK_I18N, document.documentElement.lang);
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tabName = btn.getAttribute("data-tab");
      activateTab(tabName, true);
      // Assistants write while the panel is open: coming back Home counts again.
      if (tabName === "home" && APP_STATE) loadReviewCount();
      loadTabData(tabName);
      if (tabName === "doctor" && !DOCTOR_LOADED) {
        runAction(null, loadDiagnostics);
      }
    });
  });
  document.querySelectorAll("[data-jump]").forEach((el) => {
    const target = el.getAttribute("data-jump");
    el.addEventListener("click", () => activateTab(target, true));
  });
  document.getElementById("home-cta-vaults").addEventListener("click",
    () => activateTab("vaults", true));
  document.getElementById("home-cta-search").addEventListener("click",
    () => activateTab("search", true));
  document.getElementById("home-cta-connect").addEventListener("click",
    () => activateTab("mcp", true));
  document.getElementById("home-cta-settings").addEventListener("click",
    () => activateTab("settings", true));
  const retryBtn = document.getElementById("home-cta-retry");
  retryBtn.addEventListener("click", () => runAction(retryBtn, async () => {
    await loadFirstState();
    // The button is gone: the focus goes to the answer it asked for.
    focusAfterAction(document.getElementById("home-verdict"));
  }));
  document.getElementById("btn-restart-dismiss").addEventListener("click", dismissRestart);
  document.getElementById("home-cta-inbox").addEventListener("click", () => {
    activateTab("inbox", true);
    if (!BUSY) resetInboxFilters();
    runAction(null, () => loadInbox(false));
  });
  const homeSyncBtn = document.getElementById("home-cta-sync");
  homeSyncBtn.addEventListener("click",
    () => runAction(homeSyncBtn, () => updateIndexAndAnnounce(false)));
  const backupBtn = document.getElementById("btn-backup-run");
  backupBtn.addEventListener("click", () => {
    // Said before runAction disables the buttons; a busy page keeps its own message.
    if (!BUSY) setStatus(i18nText("home.backup_running"));
    runAction(backupBtn, runBackupNow);
  });
  wireBackupChoice();
  wireEmergency();
  wireLocked();
  wireRestore();
  const listBtn = document.getElementById("btn-backup-list");
  listBtn.addEventListener("click", () => {
    // A second press closes the view: no folder is looked at for that.
    if (!document.getElementById("backup-list-view").hidden && BACKUP_LIST) {
      forgetBackupList();
    } else {
      runAction(listBtn, async () => {
        await loadBackupList();
        bringIntoView("backup-list-view");
      });
    }
  });
  const listRefreshBtn = document.getElementById("btn-backup-list-refresh");
  listRefreshBtn.addEventListener("click", () => runAction(listRefreshBtn, () => {
    BACKUP_VERIFIED = null;
    return loadBackupList();
  }));
  document.getElementById("btn-backup-list-all").addEventListener("click", () => {
    BACKUP_LIST_ALL = true;
    renderBackupList();
    // The pressed button is gone: the focus goes to the first row it added.
    const items = document.getElementById("backup-list-rows").children[0];
    if (items) items.children[BACKUP_ROWS_SHOWN].focus();
  });
  document.getElementById("btn-backup-verify").addEventListener("click", verifyLastBackup);
  [["btn-copy-restore-command", "backup-restore-command"],
    ["btn-copy-backup-command", "backup-command"],
    ["btn-copy-docs-command", "backup-docs-command"]].forEach(([buttonId, lineId]) => {
    document.getElementById(buttonId).addEventListener("click", () => copyCommand(lineId));
  });
  const globalRefreshBtn = document.getElementById("btn-global-refresh");
  globalRefreshBtn.addEventListener("click", () => runAction(globalRefreshBtn, refreshAndAnnounce));
  const recheckBtn = document.getElementById("btn-folder-recheck");
  recheckBtn.addEventListener("click", () => runAction(recheckBtn, () => refreshAndAnnounce(true)));
  Object.values(FIELD_INPUTS).forEach((inputId) => {
    document.getElementById(inputId).addEventListener("input", () => clearFieldError(inputId));
  });
  document.getElementById("lang-select").addEventListener("change", () => {
    // Read before the action starts, which clears the bar.
    const last = lastBarMessage();
    runAction(null, () => saveLanguage(last));
  });
  const saveTopoBtn = document.getElementById("btn-save-topology");
  saveTopoBtn.addEventListener("click", () => runAction(saveTopoBtn, saveTopology));
  const syncIncBtn = document.getElementById("btn-sync-inc");
  syncIncBtn.addEventListener("click",
    () => runAction(syncIncBtn, () => updateIndexAndAnnounce(false)));
  const syncRebuildBtn = document.getElementById("btn-sync-rebuild");
  syncRebuildBtn.addEventListener("click", () => runAction(syncRebuildBtn, async () => {
    if (!window.confirm(i18nText("vaults.rebuild_confirm"))) return;
    await updateIndexAndAnnounce(true);
  }));
  const migrateBtn = document.getElementById("btn-migrate-dual");
  migrateBtn.addEventListener("click", () => runAction(migrateBtn, runMigration));
  const cleanupBtn = document.getElementById("btn-cleanup-only");
  cleanupBtn.addEventListener("click", () => runAction(cleanupBtn, runCleanupOnly));
  const searchRunBtn = document.getElementById("btn-search-run");
  searchRunBtn.addEventListener("click", () => runAction(searchRunBtn, executeSearch));
  document.getElementById("btn-search-clear").addEventListener("click", clearSearch);
  ["inp-search-query", "inp-search-folder"].forEach((inputId) => {
    const inp = document.getElementById(inputId);
    inp.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        runAction(searchRunBtn, executeSearch);
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        clearSearch();
      }
    });
  });
  const graphBtn = document.getElementById("btn-graph-analyze");
  graphBtn.addEventListener("click", () => runAction(graphBtn, async () => {
    await loadGraph();
    if (noVault()) return;
    const out = GRAPH_CACHE;
    setStatus(pluralText("graph.analysis_done", out.broken_link_count, { notes: out.total_notes }));
  }));
  const compactPrevBtn = document.getElementById("btn-compact-preview");
  compactPrevBtn.addEventListener("click", () => runAction(compactPrevBtn, runCompactionPreview));
  wireCompactionInputs();
  document.getElementById("inp-extra-vaults").addEventListener("input", refreshActionAvailability);
  const compactApplyBtn = document.getElementById("btn-compact-apply");
  compactApplyBtn.addEventListener("click", () => runAction(compactApplyBtn, runCompactionApply));
  const mcpBtn = document.getElementById("btn-mcp-configure");
  mcpBtn.addEventListener("click", () => runAction(mcpBtn, runMcpSetup));
  document.getElementById("sel-mcp-client").addEventListener("change", () => {
    if (APP_STATE) onClientChanged();
  });
  document.getElementById("sel-mcp-scope").addEventListener("change", () => {
    if (APP_STATE) renderWriteBox(APP_STATE.mcp_targets);
  });
  document.getElementById("chk-mcp-write").addEventListener("change", onWriteBoxChanged);
  document.getElementById("btn-mcp-write-keep").addEventListener("click", keepEachRight);
  const historyBtn = document.getElementById("btn-history-reload");
  historyBtn.addEventListener("click", () => runAction(historyBtn, async () => {
    await loadHistory();
    if (noVault()) return;
    setStatus(pluralText("history.reloaded", (HISTORY_CACHE.operations || []).length, {}));
  }));
  document.getElementById("btn-history-all").addEventListener("click", () => {
    activateTab("inbox", true);
    if (!BUSY) {
      resetInboxFilters();
      document.getElementById("chk-inbox-unreviewed").checked = false;
    }
    runAction(null, () => loadInbox(false));
  });
  const auditJsonBtn = document.getElementById("btn-audit-export-json");
  auditJsonBtn.addEventListener("click", () => runAction(auditJsonBtn, () =>
    downloadAuditExport("json")));
  const auditCsvBtn = document.getElementById("btn-audit-export-csv");
  auditCsvBtn.addEventListener("click", () => runAction(auditCsvBtn, () =>
    downloadAuditExport("csv")));
  const doctorRunBtn = document.getElementById("btn-doctor-run");
  doctorRunBtn.addEventListener("click", () => runAction(doctorRunBtn, async () => {
    await loadDiagnostics();
    if (!DOCTOR_CACHE) return;
    // doctor-output stays a live region (a test pins it), so the result may be spoken twice.
    setStatus(formatText(i18nText("doctor.announce_done"), {
      status: doctorStatusLabel(panelOverall(DOCTOR_CACHE))
    }));
  }));
  const statsReloadBtn = document.getElementById("btn-stats-reload");
  statsReloadBtn.addEventListener("click", () => runAction(statsReloadBtn, async () => {
    await loadStats();
    if (noVault() && !STATS_CACHE) return;
    setStatus(i18nText("doctor.stats_reloaded"));
  }));
  const inboxReloadBtn = document.getElementById("btn-inbox-reload");
  const reloadInbox = () => runAction(inboxReloadBtn, () => loadInbox(false));
  inboxReloadBtn.addEventListener("click", reloadInbox);
  ["chk-inbox-unreviewed", "sel-inbox-since"].forEach((controlId) => {
    document.getElementById(controlId).addEventListener("change", reloadInbox);
  });
  INBOX_TEXT_FILTERS.forEach((inputId) => {
    const input = document.getElementById(inputId);
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        if (BUSY) applyFilterSoon(null, reloadInbox);
        else reloadInbox();
      }
    });
    input.addEventListener("input", () => {
      renderFilterState();
      refreshActionAvailability();
    });
    // Leaving the field applies it, as choosing a period does.
    ["change", "blur"].forEach((name) => {
      input.addEventListener(name, () => applyFilterSoon(input, reloadInbox));
    });
  });
  window.addEventListener("pointerdown", () => { POINTER_HELD = true; }, true);
  ["pointerup", "pointercancel", "dragend"].forEach((name) => {
    window.addEventListener(name, (event) => {
      POINTER_HELD = false;
      if (!RESTORE.release || (event && event.button > 0)) return;
      // The click follows the release, later with a finger: nothing else brings one.
      if (name === "pointerup") RESTORE.wait(RESTORE_CLICK_MS);
      else RESTORE.release();
    }, true);
  });
  window.addEventListener("click", () => {
    if (RESTORE.release) RESTORE.release();
  }, true);
  window.addEventListener("keyup", (event) => {
    if (RESTORE.release && event.key === " ") RESTORE.release();
  }, true);
  const clearBtn = document.getElementById("btn-inbox-clear");
  clearBtn.addEventListener("click", () => runAction(clearBtn, async () => {
    clearInboxFilters();
    await loadInbox(false);
  }));
  const seeBtn = document.getElementById("btn-inbox-see-restore");
  seeBtn.addEventListener("click", () => runAction(seeBtn, seeRestore));
  const inboxMoreBtn = document.getElementById("btn-inbox-more");
  inboxMoreBtn.addEventListener("click", () => runAction(inboxMoreBtn, () => loadInbox(true)));
  const inboxReviewBtn = document.getElementById("btn-inbox-review");
  inboxReviewBtn.addEventListener("click", () => runAction(inboxReviewBtn, toggleInboxReview));
  const reviewAllBtn = document.getElementById("btn-inbox-review-all");
  reviewAllBtn.addEventListener("click", () => runAction(reviewAllBtn, reviewShownChanges));
  document.getElementById("btn-copy-search-path")
    .addEventListener("click", () => copyCommand("search-file-path"));
  document.getElementById("btn-search-back").addEventListener("click", () => {
    const rows = Array.from(document.getElementById("search-results-list").children)
      .filter((child) => String(child.className).startsWith("list-item"));
    const row = rows[SELECTED_SEARCH_INDEX];
    if (!row) return;
    row.focus();
    if (row.scrollIntoView) row.scrollIntoView({ block: "nearest" });
  });
  document.getElementById("btn-copy-inbox-path")
    .addEventListener("click", () => copyCommand("inbox-file-path"));
  document.getElementById("btn-inbox-back").addEventListener("click", () => {
    focusInboxRow(INBOX.selected);
    const row = inboxRowElement(INBOX.selected);
    if (row && row.scrollIntoView) row.scrollIntoView({ block: "nearest" });
  });
  const inboxRevertBtn = document.getElementById("btn-inbox-revert");
  inboxRevertBtn.addEventListener("click", () => runAction(inboxRevertBtn, revertInboxRow));
  const saveVaultCfgBtn = document.getElementById("btn-save-vault-cfg");
  saveVaultCfgBtn.addEventListener("click", () => runAction(saveVaultCfgBtn, saveSettings));
  document.getElementById("chk-vault-cfg-reset").addEventListener("change", () => {
    lockVaultCfgFields(serverGates().folderMissing);
    updateVaultCfgSaveState();
  });
  document.getElementById("sel-durability").addEventListener("change", updateVaultCfgSaveState);
  window.addEventListener("keydown", (ev) => {
    // A pointer released outside the window never says so.
    POINTER_HELD = false;
    if (ev.key === "F5") { ev.preventDefault(); runAction(globalRefreshBtn, refreshAndAnnounce); }
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
      ev.preventDefault();
      const activePage = document.querySelector(".page.active");
      if (activePage && activePage.id === "tab-vaults" && !saveTopoBtn.disabled) {
        runAction(saveTopoBtn, saveTopology);
      } else if (activePage && activePage.id === "tab-settings" && !saveVaultCfgBtn.disabled) {
        runAction(saveVaultCfgBtn, saveSettings);
      }
    }
  });
  runAction(null, loadFirstState);
});
"""

_I18N_TEXT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'(?P<open>data-i18n="(?P<key>[a-z_]+\.[a-z0-9_]+)"[^>]*>)(?P<close></)'
)
_I18N_ARIA_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'aria-label="[^"]*"(?P<mid>(?:\s+[^>]*?)?\s+)data-i18n-aria="(?P<key>[a-z_]+\.[a-z0-9_]+)"'
)
_I18N_PLACEHOLDER_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'data-i18n-placeholder="(?P<key>[a-z_]+\.[a-z0-9_]+)"'
)


def _render_css() -> str:
    css = _CSS_TEMPLATE
    for key, val in DARK_THEME_COLORS.items():
        css = css.replace(f"__{key}__", val)
    for key, val in LAYOUT_TOKENS.items():
        css = css.replace(f"__{key}__", val)
    return css


def _lookup(bundle: Mapping[str, Mapping[str, str]], dotted: str) -> str:
    section, _sep, key = dotted.partition(".")
    return str(bundle.get(section, {}).get(key, ""))


def _fill_fallback_labels(body: str, bundle: Mapping[str, Mapping[str, str]]) -> str:
    """Write every static label into the HTML, so the page reads before any script runs."""

    def _replace(match: re.Match[str]) -> str:
        text = _lookup(bundle, match.group("key"))
        return f"{match.group('open')}{html.escape(text, quote=False)}{match.group('close')}"

    def _replace_aria(match: re.Match[str]) -> str:
        text = _lookup(bundle, match.group("key"))
        key = match.group("key")
        mid = match.group("mid") or " "
        if text:
            return f'aria-label="{html.escape(text)}"{mid}data-i18n-aria="{key}"'
        return match.group(0)

    def _replace_placeholder(match: re.Match[str]) -> str:
        text = _lookup(bundle, match.group("key"))
        key = match.group("key")
        if text:
            return f'placeholder="{html.escape(text)}" data-i18n-placeholder="{key}"'
        return match.group(0)

    rendered = _I18N_ARIA_PATTERN.sub(_replace_aria, body)
    rendered = _I18N_PLACEHOLDER_PATTERN.sub(_replace_placeholder, rendered)
    return _I18N_TEXT_PATTERN.sub(_replace, rendered)


def _script_json(value: object) -> str:
    """Serialize ``value`` for an inline script without letting it close the element."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _icon_data_url() -> str:
    """Return the application icon as a data URL, or nothing when it cannot be read.

    Inlined so that the page policy allows it and the server needs no unauthenticated
    route for it.
    """
    try:
        raw = resources.files(__package__).joinpath(_FAVICON_FILE).read_bytes()
    except OSError:
        return ""
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{_FAVICON_MIME_TYPE};base64,{encoded}"


def _favicon_link() -> str:
    """Return the favicon declaration, or nothing without the image."""
    href = _icon_data_url()
    if not href:
        return ""
    return f'  <link rel="icon" type="{_FAVICON_MIME_TYPE}" href="{href}" />\n'


def _brand_image() -> str:
    """Return the icon shown beside the name; its alternative text is empty on purpose."""
    href = _icon_data_url()
    return f'<img class="brand-icon" alt="" src="{href}" />' if href else ""


def render_companion_html(
    session_token: str,
    *,
    i18n: Mapping[str, Mapping[str, str]] | None = None,
    lang: str = _DEFAULT_HTML_LANG,
    nonce: str | None = None,
    other_i18n: Mapping[str, Mapping[str, Mapping[str, str]]] | None = None,
) -> str:
    """Render the self-contained Dracula-themed Companion HTML shell.

    ``i18n`` is the Companion catalog bundle for ``lang``: its labels are written into
    the markup and handed to the script, so the page is readable even when the state
    request fails. ``nonce`` is the per-response script nonce the CSP header allows.
    """
    css = _render_css() + LOCKED_CSS
    bundle: Mapping[str, Mapping[str, str]] = i18n or {}
    markup = _HTML_BODY.replace(_LOCKED_CARD_SLOT, LOCKED_CARD_HTML) + LOCKED_SHEET_HTML
    body = _fill_fallback_labels(markup, bundle) if bundle else markup
    body = body.replace(_BRAND_ICON_SLOT, _brand_image())
    nonce_attr = f' nonce="{html.escape(nonce)}"' if nonce else ""
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{html.escape(lang)}">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1" />\n'
        f"  <title>{html.escape(_lookup(bundle, 'app.title'))}</title>\n"
        f"{_favicon_link()}"
        f"  <style{nonce_attr}>{css}</style>\n"
        "</head>\n"
        "<body>\n"
        f"{body}\n"
        f"  <script{nonce_attr}>const SESSION_TOKEN = {_script_json(session_token)};\n"
        f"const FALLBACK_I18N = {_script_json(dict(bundle))};\n"
        f"const OTHER_I18N = {_script_json(dict(other_i18n or {}))};\n"
        f"const BACKUP_HELP_URL = {_script_json(_BACKUP_HELP_URL)};\n"
        f"const RELEASES_URL = {_script_json(_RELEASES_URL)};\n"
        f"const EMERGENCY_TEXT_NAME = {_script_json(README_NAME)};\n"
        f"const LOCKED_TEXT_NAME = {_script_json(NOTE_NAME)};\n"
        f"const INBOX_MARK_MAX = {INBOX_MAX_LIMIT};\n"
        f"const INBOX_PAGE_SIZE = {INBOX_DEFAULT_LIMIT};\n"
        f"const ACTOR_CLIENT_NAMES = {json.dumps(ACTOR_CLIENT_NAMES)};\n"
        f"const ACTOR_WORD_KEYS = {json.dumps(ACTOR_WORD_KEYS)};\n"
        f"{_JS_APP}{LOCKED_JS}</script>\n"
        "</body>\n"
        "</html>\n"
    )
