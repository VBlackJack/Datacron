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
"""The owner learns about a failed, late or missing backup without asking for it."""

from __future__ import annotations

import asyncio
import http.client
import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, get_args
from urllib.parse import urlparse

import pytest
from typer.testing import CliRunner

from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    ArchiveRecord,
    BackupProfile,
    hold_run_lock,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.backup_health import BackupState, configure_command, read_backup_health
from datacron.cli import app
from datacron.cli_backup import _run_settings
from datacron.companion import server as server_module
from datacron.companion import ui as ui_module
from datacron.companion.api import (
    _backup_settings,
    companion_i18n_bundle,
    get_companion_state,
    run_companion_backup,
)
from datacron.core.config import reset_settings_cache
from datacron.core.durability import ReadOnlyModeError
from datacron.core.memory_protocol import SESSION_MIN_TOKENS
from datacron.core.paths import sidecar_index_db
from datacron.doctor import build_support_bundle, run_doctor
from datacron.i18n import t
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.health import build_health
from datacron.mcp.server import build_app
from datacron.mcp.tools.session import session_context
from datacron.setup_wizard import default_write_paths

from .backup_vaults import Vaults, make_vaults
from .test_audit_20261221_companion import _iss, _profile, _routine, _run_page, needs_node

_DESTINATION_NAME: Final[str] = "secret-destination"
_STATES: Final[tuple[str, ...]] = (
    "none",
    "waiting",
    "ok",
    "late",
    "failed",
    "incomplete",
    "unreadable",
)
_WARNING_STATES: Final[frozenset[str]] = frozenset({"late", "failed", "incomplete", "unreadable"})


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(tmp_path / "companion.json"))
    reset_settings_cache()


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=True)
    made.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    return made


def _ago(**age: int) -> str:
    return (datetime.now(UTC) - timedelta(**age)).isoformat(timespec="seconds")


def _set_state(vaults: Vaults, tmp_path: Path, state: str) -> None:
    """Write the settings file the way a run of the backup would leave it."""
    if state == "none":
        return
    if state == "unreadable":
        config = tmp_path / "machine" / "backup.json"
        config.parent.mkdir(parents=True)
        config.write_text("{damaged", encoding="utf-8")
        return
    destination = tmp_path / _DESTINATION_NAME
    profile = BackupProfile(
        vault_root=str(vaults.vault),
        memory_root=str(vaults.base),
        destination=str(destination),
        configured_at=_ago(hours=1),
    )
    if state != "waiting":
        profile.last_success = profile.last_complete = _ago(hours=2)
    if state == "late":
        profile.last_success = profile.last_complete = _ago(days=9)
    if state == "failed":
        profile.last_error = "backup.error.destination_unavailable"
        profile.last_error_params = {"path": str(destination)}
        profile.last_error_at = _ago(minutes=5)
    if state == "incomplete":
        profile.last_complete = _ago(hours=20)
        profile.archives = [
            ArchiveRecord(
                name="datacron-x.zip",
                directory=str(destination),
                size=1,
                created=_ago(hours=2),
                set_id="x",
                kind="destination",
                history=True,
                pending=False,
                sequence=2,
                complete=False,
                problems=3,
            )
        ]
    update_profile(profile_key(vaults.base), lambda _current: profile)


# doctor


@pytest.mark.parametrize("state", _STATES)
def test_doctor_reports_each_state_of_the_backup_and_never_as_an_error(
    vaults: Vaults, tmp_path: Path, state: str
) -> None:
    _set_state(vaults, tmp_path, state)

    report = run_doctor(vaults.vault, settings=vaults.settings, clients=[])

    (row,) = [check for check in report.checks if check.name == "backup"]
    assert row.details["state"] == state
    assert row.status == ("warn" if state in _WARNING_STATES else "ok")
    assert (row.remediation is None) is (state == "ok")
    if state == "none":
        assert row.remediation == f"Run: {configure_command(vaults.vault, vaults.base)}"
    if state == "failed":
        assert _DESTINATION_NAME in row.summary
    if state == "incomplete":
        assert "entries missing: 3" in row.summary


def test_the_exit_code_of_doctor_does_not_change_with_the_backup(
    vaults: Vaults, tmp_path: Path
) -> None:
    arguments = ["doctor", "--vault", str(vaults.vault), "--memory-vault", str(vaults.base)]
    before = CliRunner().invoke(app, arguments)
    _set_state(vaults, tmp_path, "failed")

    after = CliRunner().invoke(app, arguments)

    assert "backup" in after.output
    assert after.exit_code == before.exit_code


def test_a_support_bundle_does_not_carry_the_backup_destination(
    vaults: Vaults, tmp_path: Path
) -> None:
    _set_state(vaults, tmp_path, "failed")

    bundle = json.dumps(build_support_bundle(vaults.vault, settings=vaults.settings, clients=[]))

    assert "backup.error.destination_unavailable" in bundle
    assert _DESTINATION_NAME not in bundle


# get_health and session_context


def _serve_tools(vaults: Vaults) -> tuple[Any, Any]:
    """Return the health payload and the session context of the memory vault."""

    async def probe() -> tuple[Any, Any]:
        store = SQLiteFTS5Store()
        database = sidecar_index_db(vaults.vault, memory_root=vaults.base, settings=vaults.settings)
        database.parent.mkdir(parents=True, exist_ok=True)
        await store.open(database)
        try:
            built = build_app(
                settings=vaults.settings,
                vault_root=vaults.vault,
                chunker=MarkdownChunker(),
                store=store,
            )
            return await build_health(built), await session_context(built)
        finally:
            await store.close()

    return asyncio.run(probe())


@pytest.mark.parametrize("state", _STATES)
def test_health_and_session_context_say_what_the_backup_does(
    vaults: Vaults, tmp_path: Path, state: str
) -> None:
    baseline, _ = _serve_tools(vaults)
    _set_state(vaults, tmp_path, state)

    health, context = _serve_tools(vaults)

    assert health["status"] == baseline["status"]
    block = health["backup"]
    assert set(block) == {"configured", "last_success", "last_complete", "late", "last_error"}
    assert block["configured"] is (state not in {"none", "unreadable"})
    assert block["late"] is (state == "late")
    assert block["last_error"] == {
        "failed": "backup.error.destination_unavailable",
        "unreadable": "backup.error.settings_invalid",
    }.get(state)
    spoken = json.dumps([block, context.get("warnings")])
    assert _DESTINATION_NAME not in spoken
    assert tmp_path.name not in spoken
    if state in {"late", "failed"}:
        (line,) = context["warnings"]
        assert ("late" if state == "late" else "backup.error.destination_unavailable") in line
    else:
        assert "warnings" not in context


# the Companion


def _companion_profile(vaults: Vaults, tmp_path: Path) -> Path:
    return _profile(
        tmp_path,
        vault_path=str(vaults.vault),
        memory_vault_path=str(vaults.base),
        ui_language="en",
    )


@pytest.mark.parametrize("state", _STATES)
def test_the_companion_state_describes_the_backup(
    vaults: Vaults, tmp_path: Path, state: str
) -> None:
    _set_state(vaults, tmp_path, state)

    view = asyncio.run(get_companion_state(_companion_profile(vaults, tmp_path)))["backup"]

    assert view["state"] == state
    if state in {"none", "unreadable"}:
        assert view["command"] == (
            f'datacron backup configure --vault "{vaults.vault}" --memory-vault "{vaults.base}"'
        )
    else:
        assert "command" not in view
    if state == "failed":
        assert _DESTINATION_NAME in view["reason"]
    if state == "incomplete":
        assert view["problems"] == 3


def _configure(vaults: Vaults, destination: Path) -> None:
    flags = ["--vault", str(vaults.vault), "--memory-vault", str(vaults.base)]
    done = CliRunner().invoke(
        app, ["backup", "configure", "--destination", str(destination), *flags]
    )
    assert done.exit_code == 0, done.output
    reset_settings_cache()


def test_back_up_now_writes_an_archive_and_says_when_one_is_running(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "destination"
    _configure(vaults, destination)
    profile = _companion_profile(vaults, tmp_path)

    done = asyncio.run(run_companion_backup({}, profile_path=profile))
    with hold_run_lock(profile_key(vaults.base)):
        busy = asyncio.run(run_companion_backup({}, profile_path=profile))

    assert (done["status"], done["problems"]) == ("done", 0)
    assert list(destination.glob("datacron-*.zip"))
    assert busy["status"] == "busy"
    assert next(iter(read_profiles()[0].values())).last_success is not None


def test_back_up_now_reports_a_failure_in_words_and_records_it(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "destination"
    _configure(vaults, destination)
    destination.rename(tmp_path / "unplugged")
    profile = _companion_profile(vaults, tmp_path)

    with pytest.raises(ValueError, match="destination") as caught:
        asyncio.run(run_companion_backup({}, profile_path=profile))

    assert "backup.error" not in str(caught.value)
    assert str(destination) in str(caught.value)
    assert next(iter(read_profiles()[0].values())).last_error is not None


def test_back_up_now_is_refused_when_nothing_is_configured_or_writes_are_off(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = _companion_profile(vaults, tmp_path)
    with pytest.raises(ValueError, match="backup configure"):
        asyncio.run(run_companion_backup({}, profile_path=profile))

    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()
    with pytest.raises(ReadOnlyModeError):
        asyncio.run(run_companion_backup({}, profile_path=profile))


@contextmanager
def _server(profile: Path) -> Iterator[tuple[str, str]]:
    server, url, token = server_module.create_companion_server(profile_path=profile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield url, token
    finally:
        server.shutdown()
        server.server_close()


def test_the_backup_route_refuses_a_request_without_the_token(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "destination"
    _configure(vaults, destination)

    with _server(_companion_profile(vaults, tmp_path)) as (url, token):

        def post(headers: dict[str, str]) -> int:
            connection = http.client.HTTPConnection(urlparse(url).netloc, timeout=60)
            try:
                headers = {"Content-Type": "application/json", **headers}
                connection.request("POST", "/api/backup", body=b"{}", headers=headers)
                response = connection.getresponse()
                response.read()
                return response.status
            finally:
                connection.close()

        assert post({}) == 403
        assert not list(destination.glob("datacron-*.zip"))
        # The same request with the token is served, so the refusal is the token's.
        assert post({server_module.TOKEN_HEADER_NAME: token}) == 200
        assert list(destination.glob("datacron-*.zip"))


@needs_node
def test_the_home_card_puts_each_state_in_words(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const views = {
  none: { state: "none", command: "datacron backup configure" },
  ok: { state: "ok", last_complete: "2026-12-20T10:00:00+00:00",
        emptied: ["One is empty.", "Two is empty."] },
  late: { state: "late", last_complete: "2026-12-01T10:00:00+00:00" },
  failed: { state: "failed", reason: "The disk is <full>." },
  incomplete: { state: "incomplete", problems: 3 },
};
for (const [name, view] of Object.entries(views)) {
  renderBackup(view);
  out[name] = {
    emptied: byId("backup-emptied").textContent,
    text: byId("backup-status").textContent,
    badge: byId("backup-badge").textContent,
    role: byId("backup-status").getAttribute("role"),
    button: !byId("btn-backup-run").hidden,
    command: byId("backup-command").textContent,
  };
}
""",
    )

    assert out["none"]["command"] == "datacron backup configure"
    assert not out["none"]["button"]
    assert out["ok"]["button"]
    assert out["ok"]["emptied"] == "One is empty. Two is empty."
    assert out["late"]["emptied"] == ""
    # The badge says "Up to date"; the sentence under it no longer repeats it.
    assert out["ok"]["text"] == ""
    # Late is the word of the badge: the sentence under it no longer repeats it.
    assert out["late"]["text"] == ""
    assert out["late"]["badge"] == "Late"
    assert "The disk is <full>." in out["failed"]["text"]
    assert "3 entries are missing" in out["incomplete"]["text"]
    assert [name for name, view in out.items() if view["role"] == "alert"] == ["failed"]


@needs_node
def test_read_only_mode_offers_no_backup_button(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderBackup({ state: "ok" }, true);
out.hidden = byId("btn-backup-run").hidden;
""",
    )

    assert out["hidden"]


@needs_node
def test_the_button_runs_the_backup_and_shows_what_happened(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
let answer = [200, { status: "busy", problems: 0, notices: [] }];
routes["/api/backup"] = () => answer;
await click("btn-backup-run");
out.busy = byId("backup-result").textContent;
answer = [200, { status: "done", problems: 0, notices: ["Kept locally."] }];
await click("btn-backup-run");
out.done = byId("backup-result").textContent;
const before = calls.filter((c) => c[0] === "/api/state").length;
answer = [400, { error: "The destination is absent." }];
await click("btn-backup-run");
out.error = byId("status-error").textContent;
out.reloaded = calls.filter((c) => c[0] === "/api/state").length - before;
""",
    )

    assert out["busy"].startswith("A backup is already running.")
    assert out["done"] == "Backup written. Kept locally."
    assert "The destination is absent." in out["error"]
    assert out["reloaded"] == 1


# the installer, the search results and the compaction status


def test_the_uninstaller_removes_the_scheduled_backup_and_never_blocks() -> None:
    remover = _routine("CurUninstallStepChanged")
    command = remover.index("'backup schedule --remove'")
    step = remover[command : remover.index("'protocol uninstall", command)]

    assert "RunDatacronLogged(" in step
    runner = _routine("RunDatacronLogged")
    assert "ExecAndLogOutput(" in runner
    assert "ewWaitUntilTerminated" in runner
    assert "Log(" in step
    assert "Abort" not in step
    assert "MsgBox" not in step
    assert command < remover.index("usPostUninstall")
    assert "backup.json" not in _iss()


@needs_node
def test_the_search_results_say_how_many_locked_notes_were_left_out(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderSearchResults({ results: [], skipped_unreadable_notes: 2 });
out.empty = byId("search-results-list").textContent;
renderSearchResults({
  results: [{ note_rel_path: "a.md" }], skipped_unreadable_notes: 1 });
out.found = byId("search-results-list").textContent;
""",
    )

    assert "2 locked or unreadable notes were left out" in out["empty"]
    assert "1 locked or unreadable note was left out" in out["found"]


@needs_node
def test_a_compaction_that_skipped_a_month_says_done_in_part(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
let skipped = [{ rel_path: "_memory/_archive/journal-2026-01.md", reason: "refused" }];
routes["/api/compact-memory"] = (body) => [200, {
  dry_run: body.dry_run, compacted_count: 1, skipped_notes: body.dry_run ? [] : skipped }];
await click("btn-compact-preview");
await click("btn-compact-apply");
out.partial = byId("status-message").textContent;
skipped = [];
await click("btn-compact-preview");
await click("btn-compact-apply");
out.complete = byId("status-message").textContent;
""",
    )

    assert out["partial"] == (
        "Done in part: 1 journal note archived. The report lists the notes left aside."
    )
    assert out["complete"] == "Monthly summaries written, 1 journal note archived."


# review fixes


@pytest.mark.parametrize("damaged", [False, True])
def test_without_a_usable_profile_the_card_asks_for_a_vault_and_gives_no_command(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damaged: bool
) -> None:
    _set_state(vaults, tmp_path, "ok")
    monkeypatch.delenv("DATACRON_VAULT_ROOT", raising=False)
    reset_settings_cache()
    profile = tmp_path / "companion.json"
    if damaged:
        profile.write_text("{damaged", encoding="utf-8")

    view = asyncio.run(get_companion_state(profile))["backup"]

    assert view == {"state": "no_vault", "problems": 0}


@needs_node
def test_the_card_without_a_vault_offers_neither_command_nor_button(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderBackup({ state: "no_vault" });
out.text = byId("backup-status").textContent;
out.button = !byId("btn-backup-run").hidden;
out.command = !byId("backup-command").hidden;
""",
    )

    assert out["text"].startswith("Choose a vault first")
    assert not out["button"]
    assert not out["command"]


@pytest.mark.parametrize("late", [False, True])
def test_an_incomplete_backup_that_is_late_says_both(
    vaults: Vaults, tmp_path: Path, late: bool
) -> None:
    _set_state(vaults, tmp_path, "incomplete")
    if late:

        def _age(current: BackupProfile | None) -> BackupProfile:
            assert current is not None
            current.last_complete = _ago(days=9)
            return current

        update_profile(profile_key(vaults.base), _age)

    report = run_doctor(vaults.vault, settings=vaults.settings, clients=[])
    view = asyncio.run(get_companion_state(_companion_profile(vaults, tmp_path)))["backup"]

    (row,) = [check for check in report.checks if check.name == "backup"]
    assert ("The backup is also late." in row.summary) is late
    assert (view["state"], view["late"]) == ("incomplete", late)


@needs_node
def test_the_card_adds_the_late_sentence_to_an_incomplete_backup(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderBackup({ state: "incomplete", problems: 1, late: true });
out.late = byId("backup-status").textContent;
renderBackup({ state: "incomplete", problems: 1, late: false });
out.current = byId("backup-status").textContent;
""",
    )

    assert out["late"].endswith("The backup is also late.")
    assert "late" not in out["current"]


def test_back_up_now_counts_the_documents_left_out(vaults: Vaults, tmp_path: Path) -> None:
    (vaults.vault / "manual.md").write_text("# Manual\n", encoding="utf-8")
    _configure(vaults, tmp_path / "destination")

    done = asyncio.run(run_companion_backup({}, profile_path=_companion_profile(vaults, tmp_path)))

    count = done["documents_left_out"]
    assert count >= 1
    command = configure_command(vaults.vault, vaults.base)
    form = "one" if count == 1 else "other"
    expected = t(
        f"companion.home.backup_documents_left_out_{form}",
        locale="en",
        count=count,
        command=f"{command} --include-docs",
    )
    assert expected in done["notices"]


def test_an_interval_too_large_for_a_duration_breaks_no_report(
    vaults: Vaults, tmp_path: Path
) -> None:
    _set_state(vaults, tmp_path, "ok")

    def _stretch(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.interval_hours = 10**12
        return current

    update_profile(profile_key(vaults.base), _stretch)

    health, context = _serve_tools(vaults)
    report = run_doctor(vaults.vault, settings=vaults.settings, clients=[])

    assert "error" not in context, context
    block = health["backup"]
    assert (block["configured"], block["late"], block["last_error"]) == (True, False, None)
    (row,) = [check for check in report.checks if check.name == "backup"]
    assert row.details["state"] == "ok"


def test_an_overflow_while_reading_the_backup_reads_as_unreadable(
    vaults: Vaults, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _overflow(_memory_base: Path) -> None:
        raise OverflowError

    monkeypatch.setattr("datacron.backup_health.backup_status", _overflow)

    assert read_backup_health(vaults.base).state == "unreadable"


def test_the_backup_line_never_turns_an_answer_into_a_refusal(
    vaults: Vaults, tmp_path: Path
) -> None:
    notes = [f"_memory/absent-note-with-a-long-name-{index:02d}.md" for index in range(6)]

    async def sweep() -> list[tuple[int, bool]]:
        """Return the budgets just above the smallest answered one, and what they got."""
        store = SQLiteFTS5Store()
        database = sidecar_index_db(vaults.vault, memory_root=vaults.base, settings=vaults.settings)
        database.parent.mkdir(parents=True, exist_ok=True)
        await store.open(database)
        try:
            built = build_app(
                settings=vaults.settings,
                vault_root=vaults.vault,
                chunker=MarkdownChunker(),
                store=store,
            )

            async def answered(budget: int) -> bool:
                # A subject lengthens ``coverage`` after the backup line was sized.
                context = await session_context(
                    built, subject="alpha", note_paths=notes, max_tokens=budget
                )
                return "contract" in context

            low, high = SESSION_MIN_TOKENS, built.settings.max_result_tokens
            while low < high:
                middle = (low + high) // 2
                if await answered(middle):
                    high = middle
                else:
                    low = middle + 1
            smallest = low
            _set_state(vaults, tmp_path, "late")
            return [(budget, await answered(budget)) for budget in range(smallest, smallest + 80)]
        finally:
            await store.close()

    refused = [budget for budget, ok in asyncio.run(sweep()) if not ok]

    assert refused == []


@needs_node
def test_the_card_rewrites_its_alert_only_when_the_text_changes(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const status = byId("backup-status");
let writes = 0, text = "";
Object.defineProperty(status, "textContent", {
  get() { return text; }, set(v) { writes += 1; text = String(v); } });
const view = { state: "failed", reason: "The disk is full." };
renderBackup(view);
renderBackup(view);
out.same = writes;
renderBackup({ state: "failed", reason: "The disk is absent." });
out.changed = writes;
""",
    )

    assert (out["same"], out["changed"]) == (1, 2)


@needs_node
def test_the_page_says_a_backup_is_running_before_it_disables_the_buttons(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        """
out.atDisable = [];
const probe = { set disabled(v) {
  if (v) out.atDisable.push(byId("status-message").textContent); } };
document.querySelectorAll = (s) => (s === "button.btn" ? [probe] : []);
routes["/api/backup"] = () => [200, { status: "done", problems: 0, notices: [] }];
await click("btn-backup-run");
""",
    )

    assert out["atDisable"] == ["Backup running, this may take several minutes."]


@pytest.mark.parametrize("dual", [False, True])
def test_the_companion_and_the_command_line_bind_the_same_settings(
    tmp_path: Path, dual: bool
) -> None:
    profile = BackupProfile(
        vault_root=str(tmp_path / "documents"),
        memory_root=str(tmp_path / "memory") if dual else None,
        destination=str(tmp_path / "destination"),
        configured_at=_ago(hours=1),
    )

    assert _backup_settings(profile).model_dump() == _run_settings(profile).model_dump()


def test_a_support_bundle_names_no_folder_in_the_configure_command(vaults: Vaults) -> None:
    bundle = json.dumps(build_support_bundle(vaults.vault, settings=vaults.settings, clients=[]))

    command = 'backup configure --vault "<vault>" --memory-vault "<memory>"'
    assert json.dumps(command)[1:-1] in bundle


def test_health_and_session_context_say_the_memory_vault_changed(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "destination"
    _configure(vaults, destination)
    former = vaults.base
    moved = make_vaults(tmp_path / "moved", dual=True)
    now_used = Vaults(vaults.vault, moved.base, vaults.settings.model_copy(
        update={"memory_root": moved.base, "read_paths": [vaults.vault, moved.base],
                "write_paths": default_write_paths(vaults.vault, moved.base)}
    ))  # fmt: skip

    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(vaults.vault))
    monkeypatch.setenv("DATACRON_MEMORY_ROOT", str(moved.base))
    reset_settings_cache()

    health, context = _serve_tools(now_used)

    assert health["backup"]["other_memory_vault"] is True
    assert health["backup"]["configured"] is False
    assert str(former) not in json.dumps(health["backup"])
    (warning,) = context["warnings"]
    assert str(former) in warning
    assert "datacron backup configure" in warning


# The browser bundle holds every text the page asks for

# A key prefix the page completes with "_one" or "_other".
_PLURAL_CALL = r'(?:pluralText|inboxPlural)\(\s*"([^"]+)"'


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_the_bundle_holds_a_text_for_every_backup_state(locale: str) -> None:
    home = companion_i18n_bundle(locale)["home"]
    keys = {"backup_also_late"}
    # renderBackup builds "home.backup_" + state, and counts the entries of an incomplete one.
    for state in (*get_args(BackupState), "no_vault"):
        if state == "incomplete":
            keys |= {"backup_incomplete_one", "backup_incomplete_other"}
        else:
            keys.add(f"backup_{state}")

    assert not {key for key in keys if not home.get(key)}


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_the_bundle_holds_a_text_for_every_key_written_in_the_page(locale: str) -> None:
    source = Path(ui_module.__file__).read_text(encoding="utf-8")
    bundle = companion_i18n_bundle(locale)
    plural = set(re.findall(_PLURAL_CALL, source))
    # Any quoted "section.key", so that a key picked by a condition counts too.
    written = set(re.findall(rf'["\']((?:{"|".join(bundle)})\.[a-z0-9_]+)["\']', source))
    wanted = {key for key in written - plural if not key.endswith("_")}
    wanted |= {prefix + suffix for prefix in plural for suffix in ("_one", "_other")}

    missing = {key for key in wanted if not bundle[key.split(".")[0]].get(key.split(".", 1)[1])}

    assert "home.backup_done" in wanted
    assert "home.backup_done_incomplete_other" in wanted
    assert not missing
