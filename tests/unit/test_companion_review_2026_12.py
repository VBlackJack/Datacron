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
"""The pages that show what was written: inbox, history, search and graph."""

from __future__ import annotations

import asyncio
import json
import time
import tracemalloc
from http import HTTPStatus
from pathlib import Path
from typing import Any, Final

import pytest

from datacron.backup.settings import ENV_BACKUP_CONFIG, BackupProfile, profile_key, update_profile
from datacron.companion import api as companion_api
from datacron.companion import inbox
from datacron.companion.inbox import (
    InboxError,
    _text_changes,
    get_companion_inbox_diff,
    list_companion_inbox,
    revert_companion_inbox,
    review_companion_inbox,
)
from datacron.companion.ui import render_companion_html
from datacron.core.config import INBOX_MAX_LIMIT, Settings, reset_settings_cache
from datacron.core.operation_log import OperationRecord

from .test_audit_20261221_companion import _run_page, needs_node
from .test_companion_inbox import (
    NOTE_REL,
    _ids_by_tool,
    _list,
    _patch_section,
    _replace_text,
    _seed_four,
    _vault,
)
from .test_companion_inbox import (
    _profile as _inbox_profile,
)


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


# --- a load that failed ------------------------------------------------------------


@needs_node
@pytest.mark.parametrize(
    ("route", "button", "box", "tab"),
    [
        ("/api/history", "btn-history-reload", "history-output", "history"),
        ("/api/graph-health", "btn-graph-analyze", "graph-output", "graph"),
        ("/api/doctor", "btn-doctor-run", "doctor-output", "doctor"),
        ("/api/search", "btn-search-run", "search-results-list", "search"),
    ],
)
def test_refresh_asks_again_for_a_list_whose_load_failed(
    tmp_path: Path, route: str, button: str, box: str, tab: str
) -> None:
    out = _run_page(
        tmp_path,
        f"""
byId("inp-search-query").value = "word";
activePage = {{ id: "tab-{tab}" }};
let tries = 0;
routes["/api/stats"] = () => [500, {{ error: "boom" }}];
routes["{route}"] = () => {{ tries += 1; return [500, {{ error: "boom" }}]; }};
await click("{button}");
await click("btn-global-refresh");
await click("btn-global-refresh");
out.tries = tries;
""",
    )

    assert out["tries"] == 3


@needs_node
def test_refresh_brings_back_an_inbox_whose_load_failed(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
activePage = { id: "tab-inbox" };
byId("chk-inbox-unreviewed").checked = true;
let broken = false;
routes["/api/inbox"] = () => (broken
  ? [500, { error: "boom" }]
  : [200, { operations: [], total: 0, state_hash: "h", writes_enabled: true }]);
await click("btn-inbox-reload");
broken = true;
await click("btn-global-refresh");
out.failed = byId("inbox-list").children.map((c) => c.textContent);
broken = false;
await click("btn-global-refresh");
out.back = [byId("inbox-list").children.length, byId("inbox-list").textContent];
""",
    )

    assert out["failed"] == ["This could not be loaded.", "Try again"]
    assert out["back"] == [0, "No changes to review."]


@needs_node
def test_a_failed_diagnosis_says_so_in_the_metrics_box_too(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/doctor"] = () => [500, { error: "boom" }];
await click("btn-doctor-run");
out.stats = byId("doctor-stats-output").textContent;
""",
    )

    assert out["stats"] == "This could not be loaded."


@needs_node
def test_try_again_after_a_failed_refresh_sends_the_last_search(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
activePage = { id: "tab-search" };
const sent = [];
let fail = false;
routes["/api/search"] = (body) => {
  sent.push(body.query);
  return fail ? [500, { error: "boom" }] : [200, { results: [] }];
};
byId("inp-search-query").value = "first";
await click("btn-search-run");
fail = true;
await click("btn-global-refresh");
byId("inp-search-query").value = "typed since";
byId("search-results-list").children[1].listeners.click.forEach((fn) => fn());
await settle();
out.sent = sent;
""",
    )

    assert out["sent"] == ["first", "first", "first"]


@needs_node
def test_a_stopped_panel_drops_the_review_count_and_the_guide_ticks(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
REVIEW_COUNT = 3;
renderReviewCount();
byId("home-step1-state").textContent = "Done";
routes["/api/state"] = () => { throw new TypeError("Failed to fetch"); };
await click("btn-global-refresh");
out.review = [byId("home-review").hidden, byId("home-review-text").textContent];
out.tick = byId("home-step1-state").textContent;
""",
    )

    assert out["review"] == [True, ""]
    assert out["tick"] == ""


def test_a_stored_backup_without_a_nameable_command_says_it_holds_a_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    profile = BackupProfile(
        vault_root=str(vault), memory_root=None, destination=str(tmp_path / "copies")
    )
    update_profile(profile_key(vault), lambda _current: profile)
    monkeypatch.setattr(companion_api, "configure_command", lambda _vault, _memory: None)

    view = companion_api._backup_view(vault, Settings(vault_root=vault), "en")

    assert view["documents_excluded"] is True
    assert view["docs_command_is_notice"] is True


@pytest.fixture(scope="module")
def html() -> str:
    return render_companion_html("t", i18n=companion_api.companion_i18n_bundle("en"), nonce="n")


# --- inbox: what happened to a change ------------------------------------------------


def _seeded(tmp_path: Path) -> tuple[Path, Path]:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    return vault, _inbox_profile(tmp_path, vault)


def _by_tool(profile: Path) -> dict[str, dict[str, Any]]:
    """The oldest row of each tool, reviewed or not."""
    rows = _list(profile, unreviewed="false")["operations"]
    return {row["tool"]: row for row in rows}


def test_a_change_taken_back_by_a_restore_is_marked_undone(tmp_path: Path) -> None:
    _vault_path, profile = _seeded(tmp_path)

    rows = _by_tool(profile)

    assert {tool: row["undone"] for tool, row in rows.items()} == {
        "create_note_ai": False,
        "append_journal": False,
        "patch_note_section": True,
        "revert_note": False,
    }
    # The restored patch is not counted as a newer change a restore would remove.
    assert rows["append_journal"]["newer_changes"] == 0
    assert rows["append_journal"]["after_current"] is True
    assert rows["create_note_ai"]["newer_changes"] == 1
    assert rows["append_journal"]["edited_outside"] is False


def test_an_edit_that_writes_the_old_text_back_undoes_nothing(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    asyncio.run(_patch_section(vault, "one\n"))
    asyncio.run(_replace_text(vault, "one", "two"))
    asyncio.run(_replace_text(vault, "two", "one"))
    profile = _inbox_profile(tmp_path, vault)

    rows = _list(profile, unreviewed="false")["operations"]

    assert [row["undone"] for row in rows[:3]] == [False, False, False]
    assert rows[2]["newer_changes"] == 2


def test_an_edit_made_outside_datacron_is_reported_on_every_row(tmp_path: Path) -> None:
    vault, profile = _seeded(tmp_path)
    note = vault / NOTE_REL
    note.write_bytes(note.read_bytes() + b"\nwritten in another editor\n")

    rows = _list(profile, unreviewed="false")["operations"]

    assert all(row["edited_outside"] for row in rows)
    assert not any(row["after_current"] for row in rows)


def test_an_outside_edit_between_two_changes_is_reported_until_it_is_taken_back(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    asyncio.run(_patch_section(vault, "one\n"))
    note = vault / NOTE_REL
    note.write_bytes(note.read_bytes() + b"\nwritten in another editor\n")
    asyncio.run(_replace_text(vault, "one", "two"))
    profile = _inbox_profile(tmp_path, vault)

    last, patch = _list(profile, unreviewed="false")["operations"][:2]

    assert (patch["newer_changes"], patch["edited_outside"]) == (1, True)
    # The last change was made after the edit: restoring it keeps the edit.
    assert last["edited_outside"] is False

    asyncio.run(
        revert_companion_inbox(
            {"operation_id": patch["operation_id"], "expected_hash": patch["content_hash"]},
            profile_path=profile,
        )
    )
    rows = _list(profile, unreviewed="false")["operations"]

    assert not any(row["edited_outside"] for row in rows)


def test_a_change_already_undone_cannot_be_reverted_and_an_earlier_text_is_said(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    asyncio.run(_replace_text(vault, "second line", "one"))
    asyncio.run(_replace_text(vault, "one", "two"))
    profile = _inbox_profile(tmp_path, vault)
    second, first = _list(profile)["operations"][:2]
    asyncio.run(
        revert_companion_inbox(
            {"operation_id": first["operation_id"], "expected_hash": first["content_hash"]},
            profile_path=profile,
        )
    )

    # What the person's own restore took back is listed only without the review filter.
    rows = {row["operation_id"]: row for row in _list(profile, unreviewed="false")["operations"]}

    assert rows[second["operation_id"]]["undone"] is True
    assert rows[second["operation_id"]]["can_revert"] is False
    assert rows[first["operation_id"]]["at_earlier_text"] is True
    assert rows[second["operation_id"]]["at_earlier_text"] is False


def test_filters_take_a_part_of_a_name_and_the_list_offers_the_names(tmp_path: Path) -> None:
    _vault_path, profile = _seeded(tmp_path)

    assert _list(profile, tool="APPEND")["total"] == 1
    assert _list(profile, actor="Agent-C")["total"] == 1
    listing = _list(profile, tool="nothing-like-it")
    assert listing["total"] == 0
    assert listing["actors"] == ["agent-a", "agent-b", "agent-c", "agent-d"]
    assert "append_journal" in listing["tools"]


def test_a_bulk_mark_covers_exactly_the_ids_it_names(tmp_path: Path) -> None:
    vault, profile = _seeded(tmp_path)
    shown = _list(profile)
    ids = [row["operation_id"] for row in shown["operations"]]
    asyncio.run(_patch_section(vault, "written after the list was drawn\n"))

    done = asyncio.run(
        review_companion_inbox(
            {"operation_ids": ids, "reviewed": True, "expected_state_hash": shown["state_hash"]},
            profile_path=profile,
        )
    )

    assert done["marked"] == len(ids)
    left = asyncio.run(list_companion_inbox({}, profile_path=profile))["operations"]
    assert len(left) == 1
    assert left[0]["operation_id"] not in ids


@pytest.mark.parametrize(
    ("ids", "status"),
    [
        ([], HTTPStatus.BAD_REQUEST),
        (["x"] * (INBOX_MAX_LIMIT + 1), HTTPStatus.BAD_REQUEST),
        ("all", HTTPStatus.BAD_REQUEST),
        (["01J00000000000000000000000"], HTTPStatus.NOT_FOUND),
    ],
)
def test_a_bulk_mark_refuses_what_it_cannot_name_and_marks_nothing(
    tmp_path: Path, ids: object, status: HTTPStatus
) -> None:
    _vault_path, profile = _seeded(tmp_path)
    if status == HTTPStatus.NOT_FOUND:
        ids = [next(iter(_ids_by_tool(profile).values())), "01J00000000000000000000000"]

    with pytest.raises(InboxError) as refused:
        asyncio.run(
            review_companion_inbox({"operation_ids": ids, "reviewed": True}, profile_path=profile)
        )

    assert refused.value.http_status == status
    assert _list(profile)["total"] == 4


def _diff(profile: Path, operation_id: str) -> dict[str, Any]:
    query = {"operation_id": operation_id}
    return asyncio.run(get_companion_inbox_diff(query, profile_path=profile))


def test_the_text_of_a_change_is_given_apart_from_the_header(tmp_path: Path) -> None:
    _vault_path, profile = _seeded(tmp_path)

    result = _diff(profile, _ids_by_tool(profile)["append_journal"])

    added = [block["text"] for block in result["text_changes"] if block["kind"] == "added"]
    assert "second line" in "\n".join(added)
    assert "updated:" not in "\n".join(added)
    assert result["technical_changed"] is True
    assert result["technical_date_only"] is True
    assert result["technical_fields"] == []
    # The whole diff is still there, header included.
    assert "updated:" in result["diff"]


def test_a_change_of_the_header_alone_is_named(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    asyncio.run(_seed_four(vault))
    asyncio.run(_replace_text(vault, "confidence: high", "confidence: low"))
    profile = _inbox_profile(tmp_path, vault)

    result = _diff(profile, _list(profile)["operations"][0]["operation_id"])

    assert result["text_changes"] == []
    assert (result["text_added"], result["text_removed"]) == (0, 0)
    assert result["technical_fields"] == ["confidence"]
    assert result["technical_date_only"] is False


def test_an_append_in_a_long_note_full_of_blank_lines_is_compared_quickly_and_exactly() -> None:
    before = [line for index in range(8000) for line in (f"entry {index % 7}", "")]
    after = [*before, "appended line"]

    started = time.monotonic()
    result = _text_changes(before, after)

    assert time.monotonic() - started < 20
    assert (result["text_added"], result["text_removed"]) == (1, 0)


def test_scattered_changes_in_a_long_note_are_compared_quickly() -> None:
    before = [line for index in range(4000) for line in (f"entry {index}", "")]
    after = [f"{line} edited" if at % 40 == 0 else line for at, line in enumerate(before)]

    started = time.monotonic()
    result = _text_changes(before, after)

    assert time.monotonic() - started < 20
    assert (result["text_added"], result["text_removed"]) == (200, 200)


def test_a_creation_gives_its_text_and_the_whole_path_of_its_file(tmp_path: Path) -> None:
    vault, profile = _seeded(tmp_path)

    result = _diff(profile, _ids_by_tool(profile)["create_note_ai"])

    assert result["text"].startswith("# Inbox note")
    assert result["content"].startswith("---")
    assert result["has_header"] is True
    assert Path(result["file_path"]) == (vault / NOTE_REL).resolve()


# --- inbox: the page ----------------------------------------------------------------

_ROW: Final[str] = """
const row = (over) => Object.assign({ operation_id: "op-1", timestamp: "2020-01-05T10:00:00+00:00",
  rel_path: "a.md", title: "A", op: "append", tool: "append_journal", actor: "agent",
  reviewed: false, can_revert: true, content_hash: "h", own: false, undone: false,
  newer_changes: 0, edited_outside: false, after_current: true }, over || {});
const listing = (rows) => [200, { operations: rows, total: rows.length, state_hash: "s",
  writes_enabled: true, tools: ["append_journal"], actors: ["agent"] }];
byId("chk-inbox-unreviewed").checked = true;
byId("sel-inbox-since").value = "all";
"""


@needs_node
def test_the_restore_question_says_what_else_it_replaces(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
window.answer = false;
INBOX.selected = "op-1";
for (const over of [{}, { newer_changes: 2 }, { edited_outside: true, after_current: false },
    { after_current: false },
    { newer_changes: 1, edited_outside: true, after_current: false }]) {
  INBOX.rows = [row(over)];
  await revertInboxRow();
}
out.asked = window.asked;
""",
    )

    plain, newer, outside, unsure, both = out["asked"]
    start = "Put a.md back as it was before this change? "
    end = "The restore is itself recorded, so what it replaces can be restored too."
    assert plain == start + end
    assert "this also removes 2 newer changes to this note" in newer
    assert (
        "also changed outside Datacron, perhaps by you: those changes will be removed too, "
        "including any line you wrote there yourself."
    ) in outside
    assert "including edits made outside Datacron" in unsure
    assert "removes 1 newer change" in both
    assert (
        "also changed outside Datacron, perhaps by you: those changes will be removed too, "
        "including any line you wrote there yourself."
    ) in both


@needs_node
def test_a_restored_change_is_reviewed_and_the_figures_are_read_again(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
const marks = [];
routes["/api/inbox"] = () => listing([row()]);
routes["/api/inbox/revert"] = () => [200, { indexed: true, replayed: false }];
routes["/api/inbox/diff"] = () => [200, { status: "unavailable" }];
routes["/api/inbox/review"] = (body) => { marks.push(body); return [200, { state_hash: "s2" }]; };
await click("btn-inbox-reload");
INBOX.selected = "op-1";
calls.length = 0;
await runAction(null, revertInboxRow);
out.marks = marks.map((m) => [m.operation_id, m.reviewed]);
out.states = calls.filter((c) => c[0] === "/api/state").length;
""",
    )

    assert out["marks"] == [["op-1", True]]
    assert out["states"] == 1


@needs_node
def test_mark_all_sends_the_rows_on_screen_and_asks_first(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
const marks = [];
routes["/api/inbox"] = () => listing([row(), row({ operation_id: "op-2", reviewed: true }),
  row({ operation_id: "op-3" }), row({ operation_id: "op-4", own: true })]);
routes["/api/inbox/review"] = (body) => { marks.push(body);
  return [200, { marked: body.operation_ids.length, state_hash: "s2" }]; };
await click("btn-inbox-reload");
out.label = byId("btn-inbox-review-all").textContent;
window.answer = false;
await click("btn-inbox-review-all");
out.refused = marks.length;
window.answer = true;
await click("btn-inbox-review-all");
out.sent = marks.map((m) => [m.operation_ids, m.reviewed, m.expected_state_hash]);
out.said = byId("status-message").textContent;
""",
    )

    assert out["label"] == "Mark these 2 as reviewed"
    assert out["refused"] == 0
    assert out["sent"] == [[["op-1", "op-3"], True, "s"]]
    assert out["said"] == "2 changes marked as reviewed."


@needs_node
def test_a_filter_that_hides_everything_offers_to_clear_it(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
const asked = [];
routes["/api/inbox"] = () => listing([]);
byId("inp-inbox-tool").value = "append";
await click("btn-inbox-reload");
const list = byId("inbox-list");
out.shown = list.children.map((c) => c.textContent);
list.children[1].listeners.click.forEach((fn) => fn());
await settle();
out.after = [byId("inp-inbox-tool").value, list.textContent];
out.options = byId("inbox-actor-options").children.map((o) => o.value);
""",
    )

    assert out["shown"] == ["No change matches these filters.", "Clear the filters"]
    assert out["after"] == ["", "No changes to review."]
    assert out["options"] == ["agent"]


@needs_node
def test_a_row_reads_in_words_with_the_exact_time_kept(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
const now = new Date().toISOString();
routes["/api/inbox"] = () => listing([row({ timestamp: now }),
  row({ operation_id: "op-2", undone: true }),
  row({ operation_id: "op-3", own: true, actor: "companion:local-operator",
    tool: "revert_note" }),
  row({ operation_id: "op-4", tool: "new_tool" }),
  row({ operation_id: "op-5", own: true, undone: true })]);
routes["/api/inbox/diff"] = () => [200, { status: "unavailable" }];
await click("btn-inbox-reload");
const rows = byId("inbox-list").children;
out.rows = rows.map((r) => [r.title, r.children[1].textContent, r.children[2].textContent]);
rows[1].listeners.click.forEach((fn) => fn());
await settle();
out.hint = byId("inbox-revert-hint").textContent;
const redrawn = byId("inbox-list").children;
out.skip = [redrawn[2].className, redrawn[2].textContent];
out.facts = byId("inbox-technical-meta").textContent;
""",
    )

    today, undone, own, unknown, own_undone = out["rows"]
    assert own_undone[1] == "Undone"
    assert today[1] == "To review"
    assert today[2].startswith("Addition, today at ")
    assert today[2].endswith(", by agent - a.md")
    assert today[0] not in today[2]
    assert undone[1] == "Undone, to review"
    assert own[1] == "Done by you"
    assert own[2].startswith("Restore, ")
    assert own[2].endswith(", by you - a.md")
    assert unknown[2].startswith("Change (new_tool), ")
    assert "later restore" in out["hint"]
    assert out["skip"] == ["skip-link", "Go to the change"]
    assert "Date (UTC): 2020-01-05T10:00:00+00:00" in out["facts"]


@needs_node
def test_a_change_shows_its_text_first_and_announces_the_header(tmp_path: Path) -> None:
    result = {
        "status": "diff",
        "diff": "--- before\n+++ after\n@@ -1 +1 @@\n-status: draft\n+status: done",
        "added": 1,
        "removed": 1,
        "text_changes": [{"kind": "added", "text": "A new sentence."}],
        "text_added": 1,
        "text_removed": 0,
        "technical_changed": True,
        "technical_fields": ["status"],
        "technical_date_only": False,
    }
    out = _run_page(
        tmp_path,
        _ROW
        + f"""
INBOX.rows = [row()];
INBOX.selected = "op-1";
INBOX.diff = {json.dumps(result)};
renderInboxDiff(INBOX.diff);
out.note = byId("inbox-detail-note").textContent;
out.text = byId("inbox-diff").children.map((c) => c.textContent);
out.full = byId("inbox-full-diff").children.map((c) => c.textContent).slice(0, 2);
""",
    )

    assert out["text"] == ["Added", "A new sentence."]
    assert out["note"] == (
        "1 line of text added, 0 lines of text removed. "
        "The technical information of the note changed too. Changed: status."
    )
    assert out["full"] == ["--- before", "+++ after"]


# --- search ---------------------------------------------------------------------------


def _search_vault(tmp_path: Path) -> Path:
    """A vault with one long note and one short one, saved as the profile and indexed."""
    vault = tmp_path / "searched"
    (vault / "Notes").mkdir(parents=True)
    sections = "".join(f"## Part {index}\n\nThe server is backed up.\n\n" for index in range(3))
    (vault / "Notes" / "long.md").write_text(
        f"# Long plan\n\n{sections}", encoding="utf-8", newline="\n"
    )
    (vault / "Notes" / "short.md").write_text(
        "# Short\n\nOne server.\n", encoding="utf-8", newline="\n"
    )
    profile = _inbox_profile(tmp_path, vault)
    asyncio.run(companion_api.run_companion_sync({}, profile_path=profile))
    return profile


def _search(profile: Path, **payload: object) -> dict[str, Any]:
    return asyncio.run(companion_api.run_companion_search(payload, profile_path=profile))


@pytest.mark.parametrize(("mode", "query"), [("fts", "server"), ("regex", "(?i)server")])
def test_a_search_gives_one_row_per_note_with_its_title_and_count(
    tmp_path: Path, mode: str, query: str
) -> None:
    profile = _search_vault(tmp_path)

    result = _search(profile, query=query, mode=mode)

    rows = {row["note_rel_path"]: row for row in result["results"]}
    assert len(result["results"]) == 2
    assert rows["Notes/long.md"]["note_matches"] == 3
    assert rows["Notes/short.md"]["note_matches"] == 1
    assert rows["Notes/long.md"]["note_title"] == "Long plan"
    assert Path(rows["Notes/long.md"]["file_path"]).name == "long.md"
    assert result["limit_reached"] is False


def test_a_folder_that_holds_no_indexed_note_is_said_to_be_unknown(tmp_path: Path) -> None:
    profile = _search_vault(tmp_path)

    unknown = _search(profile, query="server", folder="Elsewhere")
    empty = _search(profile, query="absentword", folder="Notes")

    assert unknown["results"] == []
    assert unknown["folder_unknown"] is True
    assert empty["folder_unknown"] is False


@needs_node
def test_an_empty_search_box_asks_for_a_word_and_sends_nothing(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
byId("inp-search-query").value = "   ";
calls.length = 0;
await click("btn-search-run");
out.sent = calls.filter((c) => c[0] === "/api/search").length;
out.said = byId("search-results-list").textContent;
""",
    )

    assert out["sent"] == 0
    assert out["said"] == "Type a word to search for, then press Enter."


@needs_node
def test_nothing_found_offers_to_look_inside_words_and_waits_for_the_click(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        """
const asked = [];
routes["/api/search"] = (body) => { asked.push(body); return [200, { results: [] }]; };
byId("inp-search-query").value = "tomate v1.2";
byId("sel-search-mode").value = "fts";
await click("btn-search-run");
const list = byId("search-results-list");
out.first = [asked.length, list.children[0].textContent, list.children[1].textContent];
list.children[1].listeners.click.forEach((fn) => fn());
await settle();
out.second = [asked[1].mode, asked[1].query, byId("inp-search-query").value];
""",
    )

    assert out["first"][0] == 1
    assert "try the singular" in out["first"][1]
    assert out["first"][2] == "Search inside words"
    assert out["second"] == ["regex", "(?i)tomate|v1\\.2", "tomate v1.2"]


@needs_node
def test_a_result_row_shows_no_id_and_no_score(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/search"] = () => [200, { results: [{ note_rel_path: "a.md", note_title: "A plan",
  note_matches: 4, section_title: "Part", snippet: "text", chunk_id: "CHUNK-ID", score: 12.5,
  file_path: "C:/vault/a.md" }] }];
byId("inp-search-query").value = "text";
await click("btn-search-run");
out.row = byId("search-results-list").children[0].textContent;
out.preview = byId("search-preview-box").textContent;
out.path = [byId("search-file-path").textContent, byId("btn-copy-search-path").hidden];
""",
    )

    assert out["row"].split("\n")[0] == "A plan"
    assert out["row"].split("\n")[2] == "4 passages"
    for shown in (out["row"], out["preview"]):
        assert "CHUNK-ID" not in shown
        assert "12.5" not in shown
    assert "3 other passages match" in out["preview"]
    assert out["path"] == ["C:/vault/a.md", False]


# --- history, links and old journal notes ---------------------------------------------


def test_the_history_says_how_many_operations_there_are_in_all(tmp_path: Path) -> None:
    _vault_path, profile = _seeded(tmp_path)

    result = asyncio.run(companion_api.get_companion_history({"limit": 2}, profile_path=profile))

    assert result["total"] == 4
    assert len(result["operations"]) == 2
    assert result["operations"][0]["own"] is False


@needs_node
def test_the_history_loads_on_opening_and_names_who_wrote(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/history"] = () => [200, { total: 40, operations: [
  { timestamp: "2020-01-05T10:00:00+00:00", tool: "append_journal", rel_path: "a.md",
    actor: "agent" }] }];
const nav = byId("nav-history");
nav.attrs["data-tab"] = "history";
document.querySelectorAll = (s) => (s === ".nav-btn" ? [nav] : []);
windowListeners["DOMContentLoaded"]();
await settle();
calls.length = 0;
await click("nav-history");
out.loads = calls.filter((c) => c[0] === "/api/history").length;
const box = byId("history-output");
out.said = box.children[0].textContent;
const line = box.children[1].children[0];
out.line = [line.textContent, line.title];
""",
    )

    assert out["loads"] == 1
    assert out["said"] == "Latest 1 of 40 operations."
    assert out["line"][0].startswith("Addition, ")
    assert out["line"][0].endswith(", by agent - a.md")
    assert out["line"][1] == "2020-01-05T10:00:00+00:00"


def test_opening_the_history_page_loads_it(html: str) -> None:
    assert 'if (tabName === "history" && !HISTORY_CACHE) runAction(null, loadHistory);' in html


@needs_node
def test_the_link_check_reads_in_sentences_and_hides_what_one_vault_cannot_have(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        """
const report = { total_notes: 3, broken_link_count: 0, orphan_note_count: 1,
  cross_vault_link_count: 0, orphan_notes: [{ rel_path: "alone.md" }],
  hub_notes: [{ rel_path: "hub.md", incoming_count: 3, outgoing_count: 5 }] };
APP_STATE.readiness.vault_mode = "single";
renderGraph(report);
out.single = byId("graph-output").textContent;
APP_STATE.readiness.vault_mode = "dual";
renderGraph(report);
out.dual = byId("graph-output").textContent;
""",
    )

    assert "This is not an error." in out["single"]
    assert "hub.md - links to it: 3, from it: 5" in out["single"]
    assert "Broken links (0)" in out["single"]
    assert "Links from one vault to another" not in out["single"]
    assert "Links from one vault to another" in out["dual"]


@needs_node
def test_old_journal_results_are_sentences_and_an_empty_preview_says_so(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderCompaction({ dry_run: true, older_than_days: 30, compacted_count: 0,
  candidate_journals: [], digests_planned: [], skipped_notes: [] });
out.nothing = byId("compact-output").textContent;
renderCompaction({ dry_run: true, older_than_days: 30, compacted_count: 0,
  candidate_journals: [{ rel_path: "j/one.md", note_id: "NOTE-ID" }],
  digests_planned: [{ month_bucket: "2020-01", source_note_count: 1,
    digest_rel_path: "a/journal-2020-01.md" }],
  skipped_notes: [{ rel_path: "j/two.md", reason: "locked" }] });
out.some = byId("compact-output").textContent;
""",
    )

    assert out["nothing"] == (
        "Nothing to archive in _memory/journal, the only folder looked at: its notes older "
        "than 30 days are already archived, or there are none."
    )
    some = out["some"]
    assert "2020-01: 1 note into a/journal-2020-01.md" in some
    assert "j/one.md" in some
    assert "j/two.md: locked" in some
    assert "NOTE-ID" not in some
    assert "=" not in some


def test_an_empty_preview_names_the_only_folder_looked_at_in_french() -> None:
    bundle = companion_api.companion_i18n_bundle("fr")["graph"]

    assert bundle["compaction_nothing"] == (
        "Rien à archiver dans _memory/journal, le seul dossier examiné : ses notes de plus "
        "de {days} jours sont déjà archivées, ou il n'y en a pas."
    )


def test_the_archive_question_says_the_notes_stay() -> None:
    for locale, kept in (("en", "stay in place with their text"), ("fr", "restent en place")):
        bundle = companion_api.companion_i18n_bundle(locale)["graph"]
        assert kept in bundle["compaction_apply_confirm"]


# --- layout and keyboard --------------------------------------------------------------


def test_the_detail_stays_in_view_and_the_filters_are_folded(html: str) -> None:
    assert "#inbox-detail, #search-preview-card {\n  position: sticky;" in html
    assert "#inbox-detail, #search-preview-card { position: static; max-height: none; }" in html
    folded = html[html.index('<details id="inbox-filters">') :]
    folded = folded[: folded.index("</details>")]
    for field in ("inp-inbox-note", "inp-inbox-tool", "inp-inbox-actor", "sel-inbox-since"):
        assert f'id="{field}"' in folded
    assert 'id="chk-inbox-unreviewed"' not in folded
    assert ".skip-link { position: absolute; left: -10000px; }" in html


@needs_node
def test_the_keyboard_goes_from_a_result_to_its_preview_and_back(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/search"] = () => [200, { results: [{ note_rel_path: "a.md" },
  { note_rel_path: "b.md" }] }];
byId("inp-search-query").value = "word";
await click("btn-search-run");
const children = byId("search-results-list").children;
const skips = () => children.filter((c) => c.className === "skip-link").map((c) => !c.hidden);
out.first = skips();
const second = children.filter((c) => String(c.className).startsWith("list-item"))[1];
second.listeners.click.forEach((fn) => fn());
out.second = skips();
let focused = 0;
second.focus = () => { focused += 1; };
await click("btn-search-back");
out.back = focused;
""",
    )

    assert out["first"] == [True, False]
    assert out["second"] == [False, True]
    assert out["back"] == 1


@needs_node
def test_an_unknown_folder_is_named_in_the_page(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/search"] = () => [200, { results: [], folder_unknown: true }];
byId("inp-search-query").value = "word";
byId("inp-search-folder").value = "Elsewhere";
await click("btn-search-run");
out.said = byId("search-results-list").textContent;
""",
    )

    assert out["said"].startswith('No indexed note is under the folder "Elsewhere".')


# --- review fixes ---------------------------------------------------------------------


@pytest.mark.parametrize("typed", ["notes", "./Notes", "Notes/", "Notes\\"])
def test_a_typed_folder_is_read_as_the_search_reads_it(tmp_path: Path, typed: str) -> None:
    profile = _search_vault(tmp_path)

    for mode in ("fts", "regex"):
        if typed == "notes" and mode == "regex":
            continue
        result = _search(profile, query="server", folder=typed, mode=mode)

        if typed == "notes":
            assert result["folder_unknown"] is True
            assert result["folder_spelled"] == "Notes"
        else:
            assert len(result["results"]) == 2


def test_a_word_outside_the_folder_is_said_to_be_missing_from_that_folder_only(
    tmp_path: Path,
) -> None:
    profile = _search_vault(tmp_path)

    result = _search(profile, query="absentword", folder="./Notes")

    assert result["in_folder"] is True
    assert result["folder_unknown"] is False


@needs_node
def test_an_empty_folder_search_says_the_folder_and_its_real_spelling(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
let answer = { results: [], in_folder: true, folder_unknown: false };
routes["/api/search"] = () => [200, answer];
byId("inp-search-query").value = "word";
byId("inp-search-folder").value = "notes";
await click("btn-search-run");
out.within = byId("search-results-list").children[0].textContent;
answer = { results: [], in_folder: true, folder_unknown: true, folder_spelled: "Notes" };
await click("btn-search-run");
out.spelled = byId("search-results-list").textContent;
""",
    )

    assert out["within"].startswith("No note in this folder contains this word.")
    assert out["spelled"].startswith('The folder is written "Notes".')


def test_two_matching_lines_of_one_passage_count_once(tmp_path: Path) -> None:
    profile = _search_vault(tmp_path)
    vault = tmp_path / "searched"
    (vault / "Notes" / "short.md").write_text(
        "# Short\n\nOne server.\nTwo server.\n", encoding="utf-8", newline="\n"
    )
    asyncio.run(companion_api.run_companion_sync({}, profile_path=profile))

    result = _search(profile, query="server", mode="regex")

    rows = {row["note_rel_path"]: row for row in result["results"]}
    assert rows["Notes/short.md"]["note_matches"] == 1


def test_a_long_note_does_not_hide_the_others_from_a_pattern_search(tmp_path: Path) -> None:
    profile = _search_vault(tmp_path)
    vault = tmp_path / "searched"
    # Whichever is read first, one of these alone fills the usual cap of lines.
    for name in ("long", "short"):
        (vault / "Notes" / f"{name}.md").write_text(
            f"# {name}\n\n" + "A server line.\n" * 30, encoding="utf-8", newline="\n"
        )
    asyncio.run(companion_api.run_companion_sync({}, profile_path=profile))

    result = _search(profile, query="server", mode="regex")

    assert {row["note_rel_path"] for row in result["results"]} == {
        "Notes/long.md",
        "Notes/short.md",
    }


@needs_node
def test_a_pattern_preview_says_first_passage_and_at_least_when_cut(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
let partial = true;
routes["/api/search"] = () => [200, { matches_partial: partial, results: [
  { note_rel_path: "a.md", note_matches: 3, snippet: "text" }] }];
byId("inp-search-query").value = "text";
byId("sel-search-mode").value = "regex";
await click("btn-search-run");
out.cut = byId("search-preview-box").textContent;
partial = false;
await click("btn-search-run");
out.whole = byId("search-preview-box").textContent;
""",
    )

    assert "first passage is shown; at least 2 other passages" in out["cut"]
    assert "first passage is shown; 2 other passages" in out["whole"]
    assert "best passage" not in out["cut"] + out["whole"]


@needs_node
def test_the_detail_says_why_nothing_can_be_reverted(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
INBOX.writesEnabled = true;
INBOX.selected = "op-1";
INBOX.rows = [row({ can_revert: false, at_earlier_text: true })];
renderInboxActions("diff");
out.earlier = byId("inbox-revert-hint").textContent;
INBOX.rows = [row({ can_revert: false, content_hash: null })];
renderInboxActions("diff");
out.missing = byId("inbox-revert-hint").textContent;
""",
    )

    assert "already holds the text from before this change" in out["earlier"]
    assert "can no longer be read" in out["missing"]


@needs_node
@pytest.mark.parametrize(
    ("result", "shown", "said"),
    [
        (
            {
                "status": "created",
                "text": "Body.",
                "content": "---\na: 1\n---\nBody.",
                "has_header": True,
            },
            False,
            "Note created with this text:",
        ),
        (
            {"status": "created", "text": "", "content": "", "has_header": False},
            True,
            "Note created with no text.",
        ),
    ],
)
def test_a_creation_says_what_is_left_out_and_shows_no_empty_box(
    tmp_path: Path, result: dict[str, Any], shown: bool, said: str
) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + f"""
INBOX.rows = [row()];
INBOX.selected = "op-1";
renderInboxDiff({json.dumps(result)});
out.hidden = byId("inbox-diff").hidden;
out.said = byId("inbox-detail-note").textContent;
out.after = [byId("inbox-diff-after").hidden, byId("inbox-diff-after").textContent];
""",
    )

    assert out["hidden"] is shown
    assert out["said"] == said
    # The sentence on the header is said after the text, never glued to the one before it.
    header = 'Its technical information is under "Technical details".'
    assert out["after"] == ([False, header] if result["has_header"] else [True, ""])


@needs_node
def test_a_typed_word_of_the_rows_filters_the_tools_it_names(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _ROW
        + """
const paths = [];
const real = apiCall;
apiCall = (path, ...rest) => { paths.push(path); return real(path, ...rest); };
routes["/api/inbox"] = () => [200, { operations: [], total: 0, state_hash: "s",
  writes_enabled: true, tools: ["append_journal", "patch_note_section", "set_frontmatter"],
  actors: [] }];
await click("btn-inbox-reload");
out.labels = byId("inbox-tool-options").children.map((o) => o.label);
byId("inp-inbox-tool").value = "Edit";
await click("btn-inbox-reload");
const sent = new URLSearchParams(paths[paths.length - 1].split("?")[1]);
out.sent = [sent.get("tool"), sent.get("tools")];
""",
    )

    assert out["labels"] == ["Addition", "Edit", "Edit"]
    assert out["sent"] == [None, "patch_note_section,set_frontmatter"]


def test_the_named_tools_are_matched_exactly(tmp_path: Path) -> None:
    _vault_path, profile = _seeded(tmp_path)

    assert _list(profile, tools="append_journal,revert_note")["total"] == 2
    assert _list(profile, tools="append")["total"] == 0


# --- left by the review of the inbox and search -----------------------------------------


def test_a_fully_rewritten_note_near_the_limit_is_still_compared_exactly() -> None:
    lines = inbox._EXACT_DIFF_MAX_LINES // 2 - 2

    # Every text line rewritten, between blank lines that stay: the slow case.
    def note(word: str) -> list[str]:
        return ["" if index % 2 else f"{word} line {index}" for index in range(lines)]

    changes = _text_changes(note("old"), note("new"))

    # Compared line by line, each rewritten line is its own change; cut short, the whole
    # note would be one block removed and one added.
    assert len(changes["text_changes"]) == lines
    assert (changes["text_removed"], changes["text_added"]) == (lines // 2, lines // 2)
    # Past this size such a note takes seconds to compare.
    assert inbox._EXACT_DIFF_MAX_LINES <= 800


def _record(number: int, before: str, after: str, op: str = "patch") -> OperationRecord:
    return OperationRecord(
        operation_id=f"op-{number}",
        timestamp="2026-12-22T10:00:00+00:00",
        op=op,
        tool="patch_note_section",
        note_id=None,
        rel_path="Notes/plan.md",
        before_hash=before,
        after_hash=after,
        actor="assistant",
        parameters={},
        history_stored=True,
    )


def test_a_long_history_of_one_note_is_replayed_without_copying_its_changes() -> None:
    count = 3000
    records = [_record(n, f"h{n}", f"h{n + 1}") for n in range(count)]
    # Back to the text before change 2000: that one and all after it are undone.
    records.append(_record(count, f"h{count}", "h2000", op="revert"))
    # An edit outside the journal, then one more change.
    records.append(_record(count + 1, "elsewhere", "last"))

    tracemalloc.start()
    try:
        timeline = inbox._timeline(records)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert timeline.undone == {f"op-{n}" for n in range(2000, count)}
    assert timeline.newer["op-0"] == 2000
    assert timeline.newer["op-1999"] == 1
    assert timeline.newer[f"op-{count + 1}"] == 0
    assert timeline.outside == {f"op-{n}" for n in range(count + 1)}
    assert timeline.latest_hash == {"Notes/plan.md": "last"}
    # One link for each state: a copy of the set for each would take hundreds of megabytes.
    assert peak < 20_000_000


def test_long_matching_lines_do_not_hide_another_note_from_a_pattern_search(
    tmp_path: Path,
) -> None:
    profile = _search_vault(tmp_path)
    vault = tmp_path / "searched"
    line = "A server line " + "with a long tail " * 30 + ".\n"
    for name in ("long", "short"):
        (vault / "Notes" / f"{name}.md").write_text(
            f"# {name}\n\n" + line * 45, encoding="utf-8", newline="\n"
        )
    asyncio.run(companion_api.run_companion_sync({}, profile_path=profile))

    result = _search(profile, query="server", mode="regex")

    assert {row["note_rel_path"] for row in result["results"]} == {
        "Notes/long.md",
        "Notes/short.md",
    }


@needs_node
def test_a_change_that_counts_no_line_is_still_named(tmp_path: Path) -> None:
    result = {
        "status": "diff",
        "diff": "--- before\n+++ after\n@@ -1 +1 @@\n----\n+---",
        "text_changes": [],
        "text_added": 0,
        "text_removed": 0,
        "technical_changed": False,
        "technical_fields": [],
        "technical_date_only": False,
    }
    out = _run_page(
        tmp_path,
        _ROW
        + f"""
INBOX.rows = [row()];
INBOX.selected = "op-1";
INBOX.diff = {json.dumps(result)};
renderInboxDiff(INBOX.diff);
out.note = byId("inbox-detail-note").textContent;
""",
    )

    assert out["note"] == "Only the note's technical information changed."
