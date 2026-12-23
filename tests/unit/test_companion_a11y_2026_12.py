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
"""Accessibility regressions: keyboard focus, quiet live regions, named panels, row markup."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Final

import pytest

import datacron
from datacron.companion.api import _COMPANION_I18N_SECTIONS, companion_i18n_bundle
from datacron.companion.ui import render_companion_html

_LOCALES_DIR: Final[Path] = Path(datacron.__file__).parent / "i18n" / "locales"
_PANEL_PATTERN: Final[re.Pattern[str]] = re.compile(r"<div\b[^>]*\btabindex=\"0\"[^>]*>")
_LIVE_PANEL_ALLOWED: Final[str] = "doctor-output"
_MIN_PANEL_COUNT: Final[int] = 9
_SPAN_COUNT_PER_ROW: Final[int] = 3
_MIN_PLURAL_PREFIXES: Final[int] = 8
_FILTER_INPUT_IDS: Final[tuple[str, ...]] = (
    "inp-inbox-note",
    "inp-inbox-tool",
    "inp-inbox-actor",
)
_NEW_KEYS: Final[tuple[str, ...]] = (
    "vaults.output_label",
    "vaults.sync_done_one",
    "vaults.sync_done_other",
    "search.results_found_one",
    "search.results_found_other",
    "graph.output_label",
    "graph.analysis_done_one",
    "graph.analysis_done_other",
    "graph.compaction_preview_done_one",
    "graph.compaction_preview_done_other",
    "graph.compaction_apply_done_one",
    "graph.compaction_apply_done_other",
    "mcp.targets_label",
    "history.output_label",
    "history.reloaded_one",
    "history.reloaded_other",
    "doctor.output_label",
    "doctor.announce_done",
    "doctor.stats_reloaded",
    "app.refreshed",
    "vaults.topology_saved",
    "vaults.migration_done_one",
    "vaults.migration_done_other",
    "vaults.cleanup_done",
    "mcp.configure_done_one",
    "mcp.configure_done_other",
)


@pytest.fixture(scope="module")
def html() -> str:
    return render_companion_html("token", i18n=companion_i18n_bundle("en"), lang="en")


def _panels(page: str) -> list[str]:
    return [tag for tag in _PANEL_PATTERN.findall(page) if "panel" in tag]


def _function_body(page: str, name: str) -> str:
    start = page.index(f"function {name}(")
    return page[start : page.index("\n}\n", start)]


def test_inbox_rows_carry_their_operation_id_and_the_list_is_a_focus_fallback(html: str) -> None:
    assert 'item.setAttribute("data-operation-id", row.operation_id)' in html
    assert re.search(r'id="inbox-list"[^>]*tabindex="-1"', html)
    body = _function_body(html, "renderInboxList")
    assert "focusInboxRow(focusedId)" in body
    assert "list.contains(active)" in body


def test_pending_focus_slot_is_consumed_after_buttons_are_re_enabled(html: str) -> None:
    assert "function focusAfterAction(el)" in html
    run_action = _function_body(html, "runAction")
    finally_block = run_action[run_action.index("} finally {") :]
    assert finally_block.index("b.disabled = false") < finally_block.index("PENDING_FOCUS")
    assert "pendingFocus.focus({ preventScroll: true })" in finally_block
    assert "activeEl.focus({ preventScroll: true })" in finally_block
    revert = _function_body(html, "revertInboxRow")
    assert "focusAfterAction(inboxSelectedRow()" in revert
    assert 'document.getElementById("btn-inbox-review")' in revert


def test_review_and_load_more_move_focus_to_a_row_or_the_list(html: str) -> None:
    toggle = _function_body(html, "toggleInboxReview")
    assert "focusInboxRow(nextRow ? nextRow.operation_id : null)" in toggle
    load = _function_body(html, "loadInbox")
    assert "focusInboxRow(firstAppended)" in load
    focus_row = _function_body(html, "focusInboxRow")
    assert 'document.getElementById("inbox-list")' in focus_row


def test_only_the_doctor_panel_stays_a_live_region(html: str) -> None:
    for tag in _panels(html):
        if f'id="{_LIVE_PANEL_ALLOWED}"' in tag:
            assert 'aria-live="polite"' in tag
        else:
            assert "aria-live" not in tag, tag
    assert 'id="search-results-list" aria-live' not in html
    assert 'id="doctor-output" class="mono-box panel" aria-live="polite"></div>' in html


def test_every_focusable_panel_is_a_named_region(html: str) -> None:
    panels = _panels(html)
    assert len(panels) >= _MIN_PANEL_COUNT
    for tag in panels:
        assert 'role="region"' in tag, tag
        assert "aria-labelledby=" in tag or "data-i18n-aria=" in tag, tag
        if "aria-labelledby=" in tag:
            target = re.search(r'aria-labelledby="([^"]+)"', tag)
            assert target is not None
            assert re.search(rf'<h2 id="{target.group(1)}"', html), tag
        else:
            assert re.search(r'aria-label="[^"]+"', tag), tag


def test_panel_labels_use_the_new_catalogue_keys(html: str) -> None:
    for key in (
        "vaults.output_label",
        "graph.output_label",
        "mcp.targets_label",
        "history.output_label",
        "doctor.output_label",
    ):
        assert f'data-i18n-aria="{key}"' in html


def test_titles_are_no_longer_duplicated_inside_the_panels(html: str) -> None:
    assert "if (title) {" in _function_body(html, "appendList")
    assert "assistantRows(targets || [])" in html
    assert 'createElement("h2")' not in _function_body(html, "renderMcpTargets")
    assert "appendList(box, null, (out.installed || [])" in html
    assert 'appendList(box, i18nText("history.headline")' not in html
    assert 'appendList(box, i18nText("mcp.headline")' not in html
    assert 'appendRows(box, i18nText("graph.compaction_title")' not in html


def test_inbox_rows_are_made_of_spans_with_ids_and_aria_relations(html: str) -> None:
    body = _function_body(html, "renderInboxList")
    assert 'document.createElement("div")' not in body
    assert body.count('document.createElement("span")') == _SPAN_COUNT_PER_ROW
    assert 'item.setAttribute("aria-labelledby", title.id + " " + state.id)' in body
    assert 'item.setAttribute("aria-describedby", meta.id)' in body
    assert ".list-line { display: block; }" in html


def test_inbox_filters_have_no_placeholder_attribute(html: str) -> None:
    for input_id in _FILTER_INPUT_IDS:
        tag = re.search(rf'<input[^>]*id="{input_id}"[^>]*>', html)
        assert tag is not None
        assert "placeholder" not in tag.group(0)
        assert "data-i18n-aria=" in tag.group(0)
        assert 'aria-label="' in tag.group(0)


def test_new_keys_exist_in_both_languages_with_the_same_placeholders() -> None:
    whitelist = {f"{section}.{key}" for section, keys in _COMPANION_I18N_SECTIONS for key in keys}
    catalogues = {
        lang: json.loads((_LOCALES_DIR / f"{lang}.json").read_text(encoding="utf-8"))
        for lang in ("en", "fr")
    }
    for key in _NEW_KEYS:
        assert key in whitelist, key
        section, name = key.split(".")
        texts = {lang: cat["companion"][section][name] for lang, cat in catalogues.items()}
        assert all(texts.values()), key
        placeholders = {lang: set(re.findall(r"\{(\w+)\}", text)) for lang, text in texts.items()}
        assert placeholders["en"] == placeholders["fr"], key
    for lang in ("en", "fr"):
        bundle = companion_i18n_bundle(lang)
        for key in _NEW_KEYS:
            section, name = key.split(".")
            assert bundle[section][name], (lang, key)


def test_plural_keys_come_in_one_and_other_pairs() -> None:
    names = set(_NEW_KEYS)
    for key in _NEW_KEYS:
        if key.endswith("_one"):
            assert key[: -len("_one")] + "_other" in names


def test_connected_status_is_set_on_the_first_load_only(html: str) -> None:
    body = _function_body(html, "renderState")
    assert "if (!CONNECTED_ANNOUNCED) {" in body
    assert body.count("setStatus(state.i18n.app.connected)") == 1
    guarded = body[body.index("if (!CONNECTED_ANNOUNCED) {") :]
    assert guarded.index("CONNECTED_ANNOUNCED = true") < guarded.index("setStatus(")


def test_announcements_come_from_handlers_not_from_render_functions(html: str) -> None:
    for name in (
        "renderGraph",
        "renderCompaction",
        "renderHistory",
        "renderSync",
        "renderSearchResults",
        "renderDoctor",
    ):
        assert "setStatus(" not in _function_body(html, name), name
    for call in (
        'pluralText("graph.analysis_done"',
        'pluralText("graph.compaction_preview_done"',
        'pluralText("graph.compaction_apply_done"',
        'pluralText("history.reloaded"',
        'pluralText("search.results_found"',
        'pluralText("vaults.sync_done"',
        'i18nText("doctor.announce_done")',
    ):
        assert call in html, call


def test_every_plural_announcement_has_one_and_other_keys_everywhere(html: str) -> None:
    prefixes = set(re.findall(r'pluralText\("([a-z_]+\.[a-z0-9_]+)"', html))
    assert len(prefixes) >= _MIN_PLURAL_PREFIXES
    whitelist = {f"{section}.{key}" for section, keys in _COMPANION_I18N_SECTIONS for key in keys}
    for lang in ("en", "fr"):
        catalogue = json.loads((_LOCALES_DIR / f"{lang}.json").read_text(encoding="utf-8"))
        for prefix in prefixes:
            section, name = prefix.split(".")
            for suffix in ("_one", "_other"):
                assert catalogue["companion"][section][name + suffix], (lang, prefix, suffix)
                assert prefix + suffix in whitelist, prefix + suffix


def test_status_is_set_after_a_refresh_or_a_topology_save(html: str) -> None:
    assert 'setStatus(i18nText("app.refreshed"))' in _function_body(html, "refreshAndAnnounce")
    assert 'setStatus(i18nText("vaults.topology_saved"))' in _function_body(html, "saveTopology")
    assert "runAction(globalRefreshBtn, refreshState)" not in html


def test_sync_mode_label_uses_literal_keys(html: str) -> None:
    body = _function_body(html, "syncModeLabel")
    assert '"vaults.sync_mode_rebuild"' in body
    assert '"vaults.sync_mode_incremental"' in body
    assert '"vaults.sync_mode_" +' not in html
