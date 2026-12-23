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
"""What a real use of the inbox, the history, the search and the graph found wrong."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from datacron.backup.settings import ENV_BACKUP_CONFIG
from datacron.companion import api as companion_api
from datacron.companion.api import companion_i18n_bundle, get_companion_history
from datacron.companion.inbox import (
    _text_changes,
    get_companion_inbox_diff,
    revert_companion_inbox,
)
from datacron.companion.ui import render_companion_html
from datacron.companion.wording import actor_word
from datacron.core.config import COMPANION_REVERT_ACTOR, reset_settings_cache

from .test_audit_20261221_companion import _run_page, needs_node
from .test_companion_inbox import (
    NOTE_REL,
    _list,
    _replace_text,
    _seed_four,
    _vault,
)
from .test_companion_inbox import (
    _profile as _inbox_profile,
)
from .test_companion_review_2026_12 import _ROW, _search, _search_vault


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    reset_settings_cache()


def _edited(tmp_path: Path) -> tuple[Path, Path]:
    """A vault with the four seeded writes, then two more edits of the same line."""
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    asyncio.run(_replace_text(vault, "second line", "one"))
    asyncio.run(_replace_text(vault, "one", "two"))
    return vault, _inbox_profile(tmp_path, vault)


def _revert(profile: Path, row: dict[str, Any]) -> None:
    asyncio.run(
        revert_companion_inbox(
            {"operation_id": row["operation_id"], "expected_hash": row["content_hash"]},
            profile_path=profile,
        )
    )


def _diff(profile: Path, operation_id: str) -> dict[str, Any]:
    query = {"operation_id": operation_id}
    return asyncio.run(get_companion_inbox_diff(query, profile_path=profile))


def _hand_edit(vault: Path, text: str) -> None:
    note = vault / NOTE_REL
    note.write_bytes(note.read_bytes() + text.encode())


# --- what is to review ------------------------------------------------------------


def test_what_the_persons_own_restore_took_back_is_no_longer_to_review(tmp_path: Path) -> None:
    _vault_path, profile = _edited(tmp_path)
    second, first = _list(profile)["operations"][:2]
    before = _list(profile, count_only="true")["total"]

    _revert(profile, first)

    waiting = {row["operation_id"] for row in _list(profile)["operations"]}
    assert not {first["operation_id"], second["operation_id"]} & waiting
    assert _list(profile, count_only="true")["total"] == before - 2
    rows = _list(profile, unreviewed="false")["operations"]
    assert [row["taken_back"] for row in rows if row["operation_id"] == second["operation_id"]] == [
        True
    ]


def test_an_assistants_restore_never_hides_a_change(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    profile = _inbox_profile(tmp_path, vault)

    rows = _list(profile)["operations"]

    # The last seeded write is a restore by an assistant: the patch it took back waits.
    assert [row["tool"] for row in rows] == [
        "revert_note",
        "patch_note_section",
        "append_journal",
        "create_note_ai",
    ]
    assert [(row["undone"], row["taken_back"]) for row in rows][1] == (True, False)


def test_an_assistant_that_restores_the_persons_restore_brings_the_change_back(
    tmp_path: Path,
) -> None:
    _vault_path, profile = _edited(tmp_path)
    second = _list(profile)["operations"][0]
    _revert(profile, second)
    restore = _list(profile, unreviewed="false")["operations"][0]
    assert restore["actor"] == COMPANION_REVERT_ACTOR

    # The restore is taken back by the panel's own writer path, under an assistant's name.
    from datacron.mcp.tools.write import revert_note_impl

    from .test_companion_inbox import _settings

    current = _list(profile, unreviewed="false")["operations"][0]["content_hash"]

    async def undo() -> None:
        from datacron.core.paths import sidecar_index_db
        from datacron.mcp.server import build_app

        vault = tmp_path / "vault"
        app = build_app(settings=_settings(vault), vault_root=vault)
        await app.store.open(sidecar_index_db(vault, settings=_settings(vault)))
        try:
            result = await revert_note_impl(
                app,
                note=NOTE_REL,
                to_hash=second["content_hash"],
                expected_hash=current,
                actor="mcp-client:claude-code/2.1.4",
            )
            assert "error" not in result, result
        finally:
            await app.store.close()

    asyncio.run(undo())

    waiting = {row["operation_id"]: row for row in _list(profile)["operations"]}
    assert waiting[second["operation_id"]]["undone"] is False


# --- a text that is kept nowhere any more ----------------------------------------------


def test_an_edit_corrected_by_hand_shows_the_text_it_replaced(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    asyncio.run(_replace_text(vault, "second line", "one"))
    profile = _inbox_profile(tmp_path, vault)
    edit = _list(profile)["operations"][0]["operation_id"]
    _hand_edit(vault, "typed by hand\n")

    result = _diff(profile, edit)

    assert result["status"] == "earlier"
    assert "second line" in result["text"]
    assert "typed by hand" not in result["text"]


def test_a_creation_corrected_by_hand_keeps_its_sentence_and_its_path(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    profile = _inbox_profile(tmp_path, vault)
    creation = _list(profile)["operations"][-1]["operation_id"]
    # The first text is kept by no later write, as when the person edits a new note.
    history = next(vault.rglob("history"))
    wanted = _diff(profile, creation)
    for blob in history.rglob("*"):
        if blob.is_file() and b"first line" in blob.read_bytes():
            blob.unlink()
    _hand_edit(vault, "typed by hand\n")

    result = _diff(profile, creation)

    assert wanted["status"] == result["status"] == "created"
    assert result["text_lost"] is True
    assert Path(result["file_path"]) == (vault / NOTE_REL).resolve()


@needs_node
@pytest.mark.parametrize(
    ("result", "said"),
    [
        (
            {"status": "earlier", "text": "Before."},
            "The note was changed by hand since. This is the text it had before this change:",
        ),
        (
            {"status": "created", "text": "", "text_lost": True, "edited_since": True},
            "This change created the note. Its first text is no longer kept: the note was "
            "changed by hand since.",
        ),
        (
            {"status": "created", "text": "", "text_lost": True, "edited_since": False},
            "This change created the note. Its first text is no longer kept.",
        ),
    ],
)
def test_a_text_kept_nowhere_is_said_with_its_reason(
    tmp_path: Path, result: dict[str, Any], said: str
) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + f"""
INBOX.rows = [row()];
INBOX.selected = "op-1";
renderInboxDiff({result!r});
out.said = byId("inbox-detail-note").textContent;
""".replace("True", "true").replace("False", "false"),
    )

    assert out["said"] == said


# --- readable lines ---------------------------------------------------------------


def test_blank_lines_are_not_counted_and_the_section_is_named() -> None:
    before = ["# Plan", "", "## Network", "", "old"]
    after = [*before, "", "new"]

    result = _text_changes(before, after)

    assert (result["text_added"], result["text_removed"]) == (1, 0)
    assert result["text_changes"] == [{"kind": "added", "text": "\nnew", "section": "Network"}]
    assert result["blank_lines_only"] is False
    blank = _text_changes(before, [*before, ""])
    assert (blank["text_changes"], blank["blank_lines_only"]) == ([], True)


def test_a_header_change_gives_what_each_field_held(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    asyncio.run(_replace_text(vault, "confidence: high", "confidence: low"))
    profile = _inbox_profile(tmp_path, vault)

    result = _diff(profile, _list(profile)["operations"][0]["operation_id"])

    assert result["technical_values"] == [{"field": "confidence", "old": "high", "new": "low"}]


@needs_node
def test_a_header_change_reads_with_plain_names_and_both_values(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
out.text = changeSummary({ technical_changed: true, technical_values: [
  { field: "confidence", old: "high", new: "low" },
  { field: "tags", old: ["a"], new: [] },
  { field: "archived", old: null, new: true },
  { field: "owner", old: "x", new: "y" }] });
out.label = byId("inbox-detail-note").textContent;
""",
    )

    assert out["text"] == (
        "Only the note's technical information changed. Changed: Confidence: was high, now low; "
        "Tags: was a, now nothing; Archived: was nothing, now yes; owner: was x, now y."
    )


def test_an_author_is_named_only_when_the_code_is_certain() -> None:
    assert actor_word("mcp-client:claude-code/2.1.4", "en") == "Claude Code"
    assert actor_word("datacron:memory_compaction", "fr") == "Archivage des notes de journal"
    assert actor_word("mcp-client:other-tool/1.0", "en") == "mcp-client:other-tool/1.0"
    assert actor_word("agent-a", "en") == "agent-a"


@needs_node
def test_a_row_names_its_author_and_an_archive_mark(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const line = (over) => changeLine(Object.assign({ tool: "compact_vault_memory",
  timestamp: "2020-01-05T10:00:00+00:00", rel_path: "a.md" }, over), false);
out.mark = line({ op: "compact_memory_source", actor: "datacron:memory_compaction" });
out.digest = line({ op: "compact_memory_digest", actor: "mcp-client:claude-code/2.1.4" });
out.unknown = line({ op: "compact_memory_digest", actor: "mcp-client:other/1" });
""",
    )

    assert out["mark"].startswith("Archive mark, ")
    assert ", by Archiving of journal notes - a.md" in out["mark"]
    assert out["digest"].startswith("Monthly summary, ")
    assert ", by Claude Code - a.md" in out["digest"]
    assert ", by mcp-client:other/1 - a.md" in out["unknown"]


def test_the_history_says_what_each_write_was(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    profile = _inbox_profile(tmp_path, vault)

    ops = asyncio.run(get_companion_history({}, profile_path=profile))["operations"]

    assert ops[0]["op"] == "revert"


def test_the_filters_find_what_the_rows_show(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    asyncio.run(_replace_text(vault, "title: Inbox note", "title: Équipe Réseau"))
    asyncio.run(_replace_text(vault, "second line", "one"))
    profile = _inbox_profile(tmp_path, vault)
    everything = _list(profile, unreviewed="false")["total"]

    # The title of the row, typed without its accents.
    assert _list(profile, unreviewed="false", note="equipe reseau")["total"] == everything
    assert _list(profile, unreviewed="false", note="nowhere")["total"] == 0
    # The person's own author word, which no journal code holds.
    _revert(profile, _list(profile)["operations"][0])
    mine = _list(profile, unreviewed="false", actor="you")["operations"]
    assert [row["own"] for row in mine] == [True]


# --- the page ---------------------------------------------------------------------


@needs_node
def test_the_french_word_of_a_removed_change_says_it_is_no_longer_there() -> None:
    words = companion_i18n_bundle("fr")["inbox"]

    assert words["row_undone"] == "Annulé"
    assert words["row_undone_unreviewed"] == "Annulé, à relire"
    assert words["undone_hint"].startswith("Annulé : une restauration plus récente")
    assert words["filter_tool"] == "Action"
    assert words["filter_actor"] == "Auteur"


@needs_node
def test_a_row_taken_back_or_made_by_you_offers_no_review(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
INBOX.selected = "op-1";
const shown = (over) => { INBOX.rows = [row(over)]; renderInboxActions("diff");
  return [byId("btn-inbox-review").hidden, byId("inbox-detail-title").textContent,
    i18nText(inboxRowStateKey(row(over)))]; };
out.plain = shown({ title: "Server plan" });
out.own = shown({ own: true });
out.back = shown({ undone: true, taken_back: true });
out.undone = shown({ undone: true });
INBOX.rows = [row({ own: true }), row({ operation_id: "op-2", taken_back: true })];
out.bulk = shownToReview();
""",
    )

    assert out["plain"] == [False, "Server plan", "To review"]
    assert out["own"][0] is True
    assert out["back"] == [True, "A", "Undone"]
    assert out["undone"] == [False, "A", "Undone, to review"]
    assert out["bulk"] == []


@needs_node
def test_a_note_put_back_by_hand_is_said_to_hold_the_earlier_text(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
INBOX.writesEnabled = true;
INBOX.selected = "op-1";
INBOX.rows = [row({ can_revert: false, at_earlier_text: true })];
renderInboxActions("unavailable");
out.hint = byId("inbox-revert-hint").textContent;
""",
    )

    assert out["hint"] == companion_i18n_bundle("en")["inbox"]["revert_already"]


@needs_node
def test_a_typed_filter_locks_mark_all_until_it_is_applied(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
const asked = [];
const real = apiCall;
apiCall = (path, ...rest) => { asked.push(path); return real(path, ...rest); };
routes["/api/inbox"] = () => listing([row()]);
routes["/api/inbox/review"] = () => [200, { marked: 1, state_hash: "s2" }];
await click("btn-inbox-reload");
const field = byId("inp-inbox-note");
const fire = async (name) => {
  (field.listeners[name] || []).forEach((fn) => fn());
  await settle();
};
field.value = "fait-1";
await fire("input");
const button = byId("btn-inbox-review-all");
out.locked = [button.disabled, byId("inbox-filter-pending").textContent];
await reviewShownChanges();
out.asked = window.asked.length;
asked.length = 0;
await fire("change");
out.applied = asked.filter((p) => p.startsWith("/api/inbox?") && p.includes("note=fait-1")).length;
out.after = [Boolean(button.dataset.locked), byId("inbox-filter-pending").hidden,
  byId("inbox-filters-summary").textContent];
byId("btn-inbox-clear").listeners.click.forEach((fn) => fn());
await settle();
out.cleared = [field.value, byId("inbox-filters-summary").textContent];
""",
    )

    assert out["locked"] == [
        True,
        "Apply the filter first: press Enter or leave its field.",
    ]
    assert out["asked"] == 0
    assert out["applied"] == 1
    assert out["after"] == [False, True, "Filters (1 active)"]
    assert out["cleared"] == ["", "Filters"]


@needs_node
def test_mark_all_says_how_many_changes_are_left(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
window.answer = false;
routes["/api/inbox"] = () => [200, { operations: [row(), row({ operation_id: "op-2" })],
  total: 5, state_hash: "s", writes_enabled: true, tools: [], actors: [] }];
await click("btn-inbox-reload");
out.label = byId("btn-inbox-review-all").textContent;
await click("btn-inbox-review-all");
out.asked = window.asked[0];
""",
    )

    assert out["label"] == "Mark these 2 as reviewed"
    assert out["asked"].endswith("3 other changes stay to be reviewed.")


@needs_node
@pytest.mark.parametrize(("tab", "route"), [("inbox", "/api/inbox"), ("history", "/api/history")])
def test_a_page_opened_again_asks_the_server_again(tmp_path: Path, tab: str, route: str) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + f"""
let rows = [row()];
routes["/api/inbox"] = () => listing(rows);
routes["/api/history"] = () => [200, {{ operations: rows, total: rows.length }}];
routes["/api/inbox/diff"] = () => [200, {{ status: "unavailable" }}];
const open = async () => {{ loadTabData("{tab}"); await settle(); }};
const count = () => calls.filter((c) => c[0].startsWith("{route}")
  && !c[0].includes("count_only")).length;
byId("inp-inbox-note").value = "a";
await open();
INBOX.selected = "op-1";
const before = count();
await open();
out.same = [count() - before, INBOX.selected, byId("inp-inbox-note").value];
rows = [row(), row({{ operation_id: "op-2", title: "B", rel_path: "b.md" }})];
await open();
out.shown = "{tab}" === "inbox" ? INBOX.rows.length : HISTORY_CACHE.operations.length;
""",
    )

    assert out["same"] == [1, "op-1", "a"]
    assert out["shown"] == 2


@needs_node
def test_a_restore_names_the_note_and_offers_to_see_it(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
let done = false;
const own = row({ operation_id: "op-9", own: true, tool: "revert_note" });
routes["/api/inbox"] = () => listing(done ? [row({ operation_id: "op-2", title: "B" })]
  : [row(), row({ operation_id: "op-2", title: "B" })]);
routes["/api/inbox/revert"] = () => { done = true; return [200, { indexed: true }]; };
routes["/api/inbox/diff"] = () => [200, { status: "unavailable" }];
routes["/api/inbox/review"] = () => [200, { state_hash: "s2" }];
await click("btn-inbox-reload");
INBOX.selected = "op-1";
await runAction(null, revertInboxRow);
out.said = byId("status-message").textContent;
out.offered = byId("btn-inbox-see-restore").hidden;
routes["/api/inbox"] = () => listing([own]);
await click("btn-inbox-see-restore");
out.seen = [INBOX.selected, byId("chk-inbox-unreviewed").checked];
""",
    )

    assert out["said"] == '"A": earlier version restored.'
    assert out["offered"] is False
    assert out["seen"] == ["op-9", False]


@needs_node
def test_a_conflict_does_not_ask_to_reload_a_list_just_reloaded() -> None:
    for locale, word in (("en", "Reload the inbox"), ("fr", "Rechargez")):
        assert word not in companion_i18n_bundle(locale)["inbox"]["revert_conflict"]


# --- search ------------------------------------------------------------------------


def _indexed(tmp_path: Path, name: str, text: str) -> Path:
    profile = _search_vault(tmp_path)
    note = tmp_path / "searched" / "Notes" / f"{name}.md"
    note.write_text(text, encoding="utf-8", newline="\n")
    asyncio.run(companion_api.run_companion_sync({}, profile_path=profile))
    return profile


def _rows(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["note_rel_path"]: row for row in result["results"]}


def test_only_the_passages_that_hold_the_word_are_counted(tmp_path: Path) -> None:
    sections = "## One\n\nNothing here.\n\n## Two\n\nNor here.\n"
    profile = _indexed(tmp_path, "titled", f"---\ntitle: Gateway\n---\n\n{sections}")
    heading = tmp_path / "searched" / "Notes" / "headed.md"
    heading.write_text(f"# Gateway\n\n{sections}", encoding="utf-8", newline="\n")
    asyncio.run(companion_api.run_companion_sync({}, profile_path=profile))

    rows = _rows(_search(profile, query="gateway"))

    assert rows["Notes/titled.md"]["note_matches"] == 0
    # The line of the heading is the text of its own passage, not of those under it.
    assert rows["Notes/headed.md"]["note_matches"] == 1
    held = _rows(_search(profile, query="server"))["Notes/long.md"]
    assert (held["note_matches"], held["shown_matches"]) == (3, True)


def test_a_long_note_keeps_its_share_of_the_lines_and_says_so(tmp_path: Path) -> None:
    profile = _indexed(tmp_path, "flood", "# Flood\n\n" + "A server line.\n" * 300)

    result = _search(profile, query="server", mode="regex")

    rows = _rows(result)
    assert set(rows) == {"Notes/flood.md", "Notes/long.md", "Notes/short.md"}
    assert rows["Notes/flood.md"]["matches_floor"] is True
    assert "matches_floor" not in rows["Notes/short.md"]
    assert rows["Notes/long.md"]["note_matches"] == 3


def test_the_indexed_fallback_keeps_the_same_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = _indexed(
        tmp_path,
        "flood",
        "".join(f"## Part {index}\n\nA server line.\n\n" for index in range(30)),
    )
    monkeypatch.setattr("datacron.indexing.ripgrep._resolve_ripgrep_path", lambda _: "missing-rg")

    rows = _rows(_search(profile, query="server", mode="regex"))

    assert rows["Notes/flood.md"]["note_matches"] == 10
    assert rows["Notes/long.md"]["note_matches"] == 3


def test_a_folder_typed_without_its_accents_is_recognised(tmp_path: Path) -> None:
    profile = _search_vault(tmp_path)
    folder = tmp_path / "searched" / "Réseau"
    folder.mkdir()
    (folder / "a.md").write_text("# A\n\nText.\n", encoding="utf-8")
    asyncio.run(companion_api.run_companion_sync({}, profile_path=profile))

    result = _search(profile, query="server", folder="reseau")

    assert result["folder_spelled"] == "Réseau"


@needs_node
def test_nothing_found_offers_to_update_the_index_and_comes_back(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const asked = [];
routes["/api/search"] = (body) => { asked.push(body.query); return [200, { results: [] }]; };
routes["/api/sync"] = () => [200, { stats: {} }];
byId("inp-search-query").value = "word";
await click("btn-search-run");
const find = (label) => byId("search-results-list").children.find((c) => c.textContent === label);
out.text = byId("search-results-list").textContent;
const button = find("Update the index");
button.listeners.click.forEach((fn) => fn());
await settle();
out.asked = asked;
out.synced = calls.filter((c) => c[0] === "/api/sync").length;
byId("btn-sync-inc").dataset.locked = "1";
await click("btn-search-run");
out.locked = byId("search-results-list").textContent;
""",
    )

    assert "If you have just modified your notes, update the index." in out["text"]
    assert out["asked"][:2] == ["word", "word"]
    assert out["synced"] == 1
    assert "update the index" not in out["locked"]


@needs_node
def test_the_spelled_folder_can_be_searched_at_once(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const asked = [];
routes["/api/search"] = (body) => { asked.push(body.folder); return [200, { results: [],
  in_folder: true, folder_unknown: asked.length === 1, folder_spelled: "Notes" }]; };
byId("inp-search-query").value = "word";
byId("inp-search-folder").value = "notes";
await click("btn-search-run");
const button = byId("search-results-list").children.find(
  (c) => c.textContent === "Search in Notes");
button.listeners.click.forEach((fn) => fn());
await settle();
out.asked = asked;
out.field = byId("inp-search-folder").value;
""",
    )

    assert out["asked"] == ["notes", "Notes"]
    assert out["field"] == "Notes"


@needs_node
def test_a_result_says_what_its_passage_shows(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const show = (over) => {
  renderSearchPreview(Object.assign({ note_title: "A", section_title: "S",
    source_vault: "docs", snippet: "## Head\\n\\nThe **word** here" }, over), undefined);
  return byId("search-preview-box");
};
const box = show({ note_matches: 0, shown_matches: false });
out.title = box.textContent;
out.row = searchRowLines({ note_title: "A", note_rel_path: "a.md", note_matches: 0 }, false)[2];
out.elsewhere = show({ note_matches: 2, shown_matches: false }).textContent;
const body = show({ note_matches: 1, shown_matches: true, snippet: "## Head\\nThe **word**." })
  .children.find((c) => c.children.some((s) => s.textContent === "word"));
out.body = body ? body.children.map((c) => c.textContent) : [];
out.odd = show({ note_matches: 1, shown_matches: true, snippet: "2 ** 3" }).textContent;
""",
    )

    assert "its title or one of its headings does." in out["title"]
    assert "**" not in out["title"]
    assert "##" not in out["title"]
    assert out["body"] == ["Head\nThe ", "word", "."]
    assert "2 ** 3" in out["odd"]
    assert out["row"] == "Found in a title only"
    assert "2 passages of this note hold the word." in out["elsewhere"]


def test_the_french_preview_spaces_its_colons() -> None:
    assert companion_i18n_bundle("fr")["app"]["label_value"] == "{label} : {value}"


def test_the_results_limit_says_how_to_see_more() -> None:
    for locale, word in (("en", "give a folder"), ("fr", "indiquez un dossier")):
        words = companion_i18n_bundle(locale)["search"]
        assert word in words["results_limited_other"]


# --- graph and archiving -----------------------------------------------------------


@needs_node
def test_the_link_check_says_what_it_leaves_out_and_how_to_repair(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderGraph({ total_notes: 3, broken_link_count: 1, orphan_note_count: 1,
  broken_links: [{ source_rel_path: "a.md", target_alias: "gone" }],
  orphan_notes: [{ rel_path: "alone.md" }], cross_vault_link_count: 0,
  hub_notes: [{ rel_path: "hub.md", incoming_count: 2, outgoing_count: 0 },
    { rel_path: "idle.md", incoming_count: 0, outgoing_count: 0 }] });
out.text = byId("graph-output").textContent;
""",
    )

    text = out["text"]
    assert text.index("This is not an error.") < text.index("alone.md")
    assert "Journal notes and archived notes are not counted here." in text
    assert "To repair a broken link" in text
    assert "hub.md" in text
    assert "idle.md" not in text


@needs_node
def test_a_reason_of_the_engine_is_said_in_the_language_of_the_page(tmp_path: Path) -> None:
    reason = "'tags' carries or uses a YAML anchor or alias in this note's frontmatter"
    out = _run_page(
        tmp_path,
        f"""
renderCompaction({{ dry_run: false, compacted_count: 0, candidate_journals: [],
  skipped_notes: [{{ rel_path: "j/one.md", reason: "{reason}" }}] }});
out.text = byId("compact-output").textContent;
""",
    )

    said, exact = out["text"].split("Technical details")
    assert "j/one.md: its header shares one value between several fields" in said
    assert reason not in said
    assert f"j/one.md - {reason}" in exact


@needs_node
def test_a_preview_that_found_nothing_offers_no_write(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
let found = [];
routes["/api/compact-memory"] = () => [200, { dry_run: true, older_than_days: 30,
  candidate_journals: found, skipped_notes: [] }];
APP_STATE.read_only = false;
APP_STATE.profile_write_enabled = true;
byId("inp-compact-days").value = "30";
const apply = byId("btn-compact-apply");
await runAction(null, runCompactionPreview);
out.empty = [Boolean(apply.dataset.locked), apply.title];
found = [{ rel_path: "j/one.md" }];
await runAction(null, runCompactionPreview);
out.found = Boolean(apply.dataset.locked);
""",
    )

    assert out["empty"] == [True, "The preview found nothing to archive."]
    assert out["found"] is False


def test_days_out_of_range_are_refused_in_plain_words(tmp_path: Path) -> None:
    profile = _search_vault(tmp_path)

    with pytest.raises(ValueError, match=r"^The number of days must be") as caught:
        asyncio.run(
            companion_api.run_companion_compaction({"older_than_days": -5}, profile_path=profile)
        )

    assert "older_than_days" not in str(caught.value)


def test_the_partial_run_does_not_point_to_a_place_on_screen() -> None:
    for locale, word in (("en", "below"), ("fr", "ci-dessous")):
        words = companion_i18n_bundle(locale)["graph"]
        assert word not in words["compaction_apply_partial_other"]


@needs_node
def test_the_archiving_report_takes_the_focus(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/compact-memory"] = () => [200, { dry_run: true, older_than_days: 30,
  candidate_journals: [{ rel_path: "j/one.md" }], skipped_notes: [] }];
APP_STATE.read_only = false;
APP_STATE.profile_write_enabled = true;
byId("inp-compact-days").value = "30";
let focused = 0;
byId("compact-output").focus = () => { focused += 1; };
await runAction(null, runCompactionPreview);
out.preview = focused;
await runAction(null, runCompactionApply);
out.apply = focused;
""",
    )

    assert (out["preview"], out["apply"]) == (1, 2)


@needs_node
def test_a_restore_moves_on_to_the_next_row(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
let done = false;
const second = row({ operation_id: "op-2", title: "B" });
routes["/api/inbox"] = () => listing(done ? [second] : [row(), second]);
routes["/api/inbox/revert"] = () => { done = true; return [200, { indexed: true }]; };
routes["/api/inbox/diff"] = () => [200, { status: "unavailable" }];
routes["/api/inbox/review"] = () => [200, { state_hash: "s2" }];
await click("btn-inbox-reload");
INBOX.selected = "op-1";
let focused = "";
const real = inboxRowElement;
inboxRowElement = (id) => ({ focus: () => { focused = id; }, isConnected: true,
  disabled: false, hidden: false }) || real(id);
await runAction(null, revertInboxRow);
out.focused = focused;
""",
    )

    assert out["focused"] == "op-2"


@needs_node
def test_another_result_drops_the_copy_warning_of_the_one_before(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
setStatus(i18nText("mcp.copy_failed"), "warn");
forgetCopyFailure();
out.after = byId("status-error").textContent;
setStatus("Another failure", true);
forgetCopyFailure();
out.other = byId("status-error").textContent;
""",
    )

    assert out["after"] == ""
    assert "Another failure" in out["other"]


@pytest.mark.parametrize(
    "rule",
    [
        "#sel-search-mode { width: auto; min-width: 180px; }",
        "#search-file-path, #inbox-file-path { overflow-wrap: anywhere; }",
        "#inbox-diff { max-height: min(480px, 40vh); }",
        "margin-bottom: 4px; }\n",
    ],
)
def test_the_layout_cuts_nothing_and_keeps_the_buttons_in_sight(rule: str) -> None:
    assert rule in render_companion_html("token")
