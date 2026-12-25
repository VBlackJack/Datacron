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
"""What the panel says an archive holds of the person's other notes: counted in it.

The archives are written by the backup code itself, so the names counted are the ones a
real run gives them.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from datacron.backup import destinations as destinations_module
from datacron.backup.runner import run_backup
from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    BackupProfile,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.cli import app
from datacron.companion import api, backups
from datacron.companion.api import companion_i18n_bundle, get_companion_state
from datacron.config_contract import write_companion_profile_cas
from datacron.core.config import reset_settings_cache

from .backup_vaults import Vaults, make_vaults
from .test_audit_20261221_companion import _run_page, needs_node
from .test_companion_backups_use_2026_12 import _LISTED

_FIRST_DAY = datetime(2026, 12, 1, 10, tzinfo=UTC)
_SECOND_DAY = datetime(2026, 12, 2, 10, tzinfo=UTC)
_THIRD_DAY = datetime(2026, 12, 3, 10, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _private(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("DATACRON_RUNBOOK_VAULT", raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setattr(destinations_module, "fixed_drives", list)
    for held in (backups._LOOKING, backups._CHECKING, backups._COUNTING, backups._COUNTS):
        held.clear()
    backups._FAILED.clear()
    reset_settings_cache()


class _Real:
    """A vault with notes of its own and notes where the assistants write."""

    def __init__(self, tmp_path: Path, *, dual: bool) -> None:
        self.vaults: Vaults = make_vaults(tmp_path / "source", dual=dual)
        self.dual = dual
        self.tmp = tmp_path
        self.vaults.write("_memory/alpha.md", "# Alpha\n")
        # Three notes of the person, and files that are no other notes of theirs.
        for name in ("projects/a.md", "projects/b.md", "top.md"):
            self.note(name)
        for name in ("_drafts/draft.md", "_journal/day.md", "projects/picture.png"):
            self.note(name)
        self.profile = tmp_path / "companion.json"
        stored = {"vault_path": str(self.vaults.vault), "ui_language": "en"}
        if dual:
            stored["memory_vault_path"] = str(self.vaults.base)
        write_companion_profile_cas(stored, path=self.profile, expect_absent=True)

    def note(self, name: str) -> None:
        path = self.vaults.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {name}\n", encoding="utf-8")

    def configure(self, *extra: object, destination: object = None) -> None:
        arguments: list[object] = ["backup", "configure", "--vault", self.vaults.vault]
        if self.dual:
            arguments += ["--memory-vault", self.vaults.base]
        arguments += ["--destination", destination or self.tmp / "dest", *extra]
        result = CliRunner().invoke(app, [str(item) for item in arguments])
        assert result.exit_code == 0, f"{result.output}\n{result.exception!r}"

    def run(self, moment: datetime) -> None:
        ((key, profile),) = read_profiles()[0].items()
        run_backup(key, api._backup_settings(profile), now=moment)

    def stored(self) -> BackupProfile:
        (profile,) = read_profiles()[0].values()
        return profile

    def listed(self) -> dict[str, Any]:
        return asyncio.run(backups.list_companion_backups({}, profile_path=self.profile))

    def card(self) -> dict[str, Any]:
        state = asyncio.run(get_companion_state(self.profile))
        view: dict[str, Any] = state["backup"]["last_copy"]
        return view


def _held(view: dict[str, Any]) -> list[int | None]:
    return [row["notes"]["held"] for row in view["rows"]]


def _scenario(tmp_path: Path, *, dual: bool) -> _Real:
    """One archive with the other notes, then one without, a day apart."""
    real = _Real(tmp_path, dual=dual)
    real.configure("--include-docs")
    real.run(_FIRST_DAY)
    real.configure("--without-docs")
    real.run(_SECOND_DAY)
    return real


@pytest.mark.parametrize("dual", [False, True], ids=["single", "dual"])
def test_todays_settings_say_nothing_of_an_older_archive(tmp_path: Path, dual: bool) -> None:
    real = _scenario(tmp_path, dual=dual)

    view = real.listed()

    # Newest first. The drafts and the journal are taken by both, and are not counted.
    assert _held(view) == [0, 3]
    newest, older = view["rows"]
    assert newest["notes"]["left_out"] >= 3
    assert older["notes"]["left_out"] is None
    assert view["offered"]["notes"] == newest["notes"]
    assert view["holding"] == {
        "date": older["created"],
        "folder": str(tmp_path / "dest"),
        "held": 3,
    }


def test_the_card_opens_nothing_and_uses_what_the_list_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _scenario(tmp_path, dual=False)
    real_count = backups._other_notes

    def refuse(path: Path) -> backups._Counted | None:
        raise AssertionError(f"opened on a page load: {path}")

    monkeypatch.setattr(backups, "_other_notes", refuse)
    before = real.card()
    assert before["notes"]["held"] is None
    assert before["notes"]["left_out"] >= 3
    assert "holding" not in before

    monkeypatch.setattr(backups, "_other_notes", real_count)
    listed = real.listed()
    monkeypatch.setattr(backups, "_other_notes", refuse)
    after = real.card()

    assert after["notes"]["held"] == 0
    assert after["holding"]["held"] == 3
    assert after["holding"]["date"] == "2026-12-01T10:00:00+00:00"
    assert listed["card"] == after


@pytest.mark.parametrize("dual", [False, True], ids=["single", "dual"])
def test_a_check_counts_the_copy_it_read(tmp_path: Path, dual: bool) -> None:
    real = _scenario(tmp_path, dual=dual)
    newest, older = sorted(real.stored().archives, key=lambda r: r.sequence, reverse=True)

    said = [
        asyncio.run(
            backups.verify_companion_backup({"name": record.name}, profile_path=real.profile)
        )
        for record in (newest, older)
    ]

    assert [(out["status"], out["held"]) for out in said] == [("verified", 0), ("verified", 3)]


def test_both_copies_of_a_run_are_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced = tmp_path / "OneDrive - Acme"
    synced.mkdir()
    monkeypatch.setenv("OneDriveCommercial", str(synced))
    real = _Real(tmp_path, dual=False)
    real.configure("--include-docs", "--acknowledge-cleartext", destination="onedrive")
    real.run(_FIRST_DAY)

    view = real.listed()

    assert sorted(row["history"] for row in view["rows"]) == [False, True]
    assert _held(view) == [3, 3]


def test_an_incomplete_archive_counts_the_notes_of_a_custom_write_folder(
    tmp_path: Path,
) -> None:
    real = _Real(tmp_path, dual=False)
    real.note("inbox/in.md")
    real.configure("--include-docs")
    inbox = str(real.vaults.vault / "inbox")

    def declare(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.write_folders.append(inbox)
        return current

    update_profile(profile_key(real.vaults.vault), declare)
    real.run(_FIRST_DAY)
    shutil.rmtree(real.vaults.vault / "inbox")
    real.run(_SECOND_DAY)

    view = real.listed()

    assert [row["complete"] for row in view["rows"]] == [False, True]
    # The note of the folder opened to the assistants is the person's: the first archive
    # holds it, the second one lacks it.
    assert _held(view) == [3, 4]


def test_an_archive_is_counted_once_until_its_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _scenario(tmp_path, dual=False)
    opened: list[str] = []
    count = backups._other_notes

    def counting(path: Path) -> backups._Counted | None:
        opened.append(path.name)
        return count(path)

    monkeypatch.setattr(backups, "_other_notes", counting)
    real.listed()
    real.listed()
    assert len(opened) == 2

    changed = max(real.stored().archives, key=lambda record: record.sequence).path
    changed.write_bytes(b"not an archive any more")
    view = real.listed()

    assert opened[2:] == [changed.name]
    assert _held(view) == [None, 3]


def test_a_cloud_placeholder_is_never_opened_by_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _scenario(tmp_path, dual=False)
    monkeypatch.setattr(backups, "cloud_only", lambda _status: True)
    monkeypatch.setattr(backups, "_other_notes", pytest.fail)

    assert _held(real.listed()) == [None, None]


def test_a_count_past_the_time_limit_is_said_not_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _scenario(tmp_path, dual=False)
    release = threading.Event()

    def slow(path: Path) -> backups._Counted | None:
        release.wait(30)
        return backups._Counted(frozenset({"docs/late.md"}), True)

    # _PRESENCE_SECONDS is not lowered: the folder has to be looked at within it.
    monkeypatch.setattr(backups, "_other_notes", slow)
    try:
        view = real.listed()
    finally:
        release.set()
        for thread, _found, _covered in list(backups._COUNTING.values()):
            thread.join(30)

    assert [row["presence"] for row in view["rows"]] == ["present", "present"]
    assert _held(view) == [None, None]
    assert view["holding"] is None


_PAGE_SAYS: dict[str, dict[str, str]] = {
    "en": {
        "row_none": "holds none of your other notes",
        "row_some": "holds 3 of your other notes",
        "row_out": "4 files left out",
        "card": "It holds none of your other notes. 4 of your files were left out of it "
        "when it was made.",
        "unknown": "How many of your other notes it holds is not known.",
        "other": "), in E:/S, holds 3 of your other notes.",
        "checked": "It holds 3 of your other notes.",
    },
    "fr": {
        "row_none": "ne contient aucune de vos autres notes",
        "row_some": "contient 3 de vos autres notes",
        "row_out": "4 fichiers laissés de côté",
        "card": "Elle ne contient aucune de vos autres notes. 4 de vos fichiers ont été "
        "laissés de côté quand elle a été faite.",
        "unknown": "On ne sait pas combien de vos autres notes elle contient.",
        "other": "), dans E:/S, contient 3 de vos autres notes.",
        "checked": "Elle contient 3 de vos autres notes.",
    },
}


@needs_node
@pytest.mark.parametrize("lang", ["en", "fr"])
def test_the_page_says_what_was_counted(tmp_path: Path, lang: str) -> None:
    said = _PAGE_SAYS[lang]
    out = _run_page(
        tmp_path,
        _LISTED
        + f"OTHER_I18N.fr = {json.dumps(companion_i18n_bundle('fr'))};"
        + f'const lang = "{lang}";'
        + """
if (lang === "fr") { APP_STATE.i18n = OTHER_I18N.fr; document.documentElement.lang = "fr"; }
const none = { held: 0, left_out: 4 };
const holding = { date: "2026-12-01T10:00:00+00:00", folder: "E:/S", held: 3 };
const offered = { date: "2026-12-20T10:00:00+00:00", folder: "D:/copies", history: true,
  notes: none };
const answer = two({ offered: offered, newer: null, holding: holding });
answer.rows[0].notes = none;
answer.rows[1].notes = { held: 3, left_out: null };
await open(answer);
const badges = (copy) => items()[0].children[copy].children.map(
  (child) => [child.textContent, child.className]);
out.first = badges(1);
out.second = badges(2);
out.choice = byId("backup-restore-choice").textContent;
const copy = { date: offered.date, folder: "D:/copies", notes: none, holding: holding };
out.card = backupLastCopy({ state: "ok", last_copy: copy });
out.said = backupLastCopy({ state: "ok", documents_excluded: true,
  left_out_by_last_run: true, last_copy: copy });
out.unknown = backupLastCopy({ state: "ok",
  last_copy: { date: offered.date, folder: "D:/copies", notes: { held: null } } });
out.checked = verifyText({ status: "verified", files: 5, held: 3, name: "x" });
out.reserves = verifyReserves({ status: "verified", files: 5, held: 3 });
""",
    )

    first = [text for text, _kind in out["first"]]
    assert said["row_none"] in first
    assert said["row_out"] in first
    assert out["first"][0][1] == "badge badge-warn"
    # Holding some is no reserve, and never said as holding them all.
    assert out["second"][0][1] == "badge badge-ok"
    assert said["row_some"] in [text for text, _kind in out["second"]]
    assert said["card"] in out["choice"]
    # The reserve follows the copy it is about, and the other backup comes last.
    assert out["choice"].index("D:/copies") < out["choice"].index(said["card"])
    assert out["choice"].endswith(said["other"])
    assert said["card"] in out["card"]
    assert out["card"].endswith(said["other"])
    # The line under the card already says that files were left out: not twice in a row.
    holds, left_out = said["card"].split(". ")
    assert holds in out["said"]
    assert left_out not in out["said"]
    assert said["unknown"] in out["unknown"]
    assert said["checked"] in out["checked"]
    assert out["reserves"] == []


@needs_node
def test_the_card_on_screen_takes_what_the_list_counted(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _LISTED
        + """
const copy = { date: "2026-12-20T10:00:00+00:00", folder: "D:/copies" };
APP_STATE.backup = { state: "ok", last_copy: copy };
const answer = two({ card: Object.assign({ notes: { held: 0, left_out: null },
  holding: { date: "2026-12-01T10:00:00+00:00", folder: "E:/S", held: 3 } }, copy) });
routes["/api/backup/archives"] = () => [200, answer];
renderBackup(APP_STATE.backup);
out.before = byId("backup-last").textContent;
await click("btn-backup-list");
out.after = byId("backup-last").textContent;
""",
    )

    assert "other notes" not in out["before"]
    assert "It holds none of your other notes." in out["after"]
    assert out["after"].endswith("), in E:/S, holds 3 of your other notes.")


def _declare(real: _Real, *, write: str = "", runbooks: str = "") -> None:
    """Open a folder of the person's notes to the assistants, after a first run."""

    def change(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        if write:
            current.write_folders.append(str(real.vaults.vault / write))
        if runbooks:
            current.runbook_vault = str(real.vaults.vault / runbooks)
        return current

    update_profile(profile_key(real.vaults.vault), change)


@pytest.mark.parametrize("opened", ["write", "runbooks"])
def test_a_folder_opened_to_the_assistants_still_holds_the_persons_notes(
    tmp_path: Path, opened: str
) -> None:
    real = _Real(tmp_path, dual=False)
    (real.vaults.vault / "top.md").unlink()
    real.configure("--include-docs")
    real.run(_FIRST_DAY)
    real.configure("--without-docs")
    _declare(real, **{opened: "projects"})
    real.run(_SECOND_DAY)

    view = real.listed()

    # Both hold the same two notes: the older one is no place to send anybody to.
    assert _held(view) == [2, 2]
    assert view["holding"] is None
    assert "holding" not in view["card"]
    assert [row["notes"].get("lacking") for row in view["rows"]] == [None, None]


def test_an_older_backup_is_named_for_the_notes_the_newest_lacks(tmp_path: Path) -> None:
    real = _Real(tmp_path, dual=False)
    real.configure("--include-docs")
    real.run(_FIRST_DAY)
    real.configure("--without-docs")
    _declare(real, write="projects")
    real.run(_SECOND_DAY)

    view = real.listed()

    # projects/ is in both; top.md is in the first one only.
    assert _held(view) == [2, 3]
    assert view["holding"] == {
        "date": "2026-12-01T10:00:00+00:00",
        "folder": str(tmp_path / "dest"),
        "held": 3,
    }
    assert view["rows"][0]["notes"]["lacking"] is True


@pytest.mark.parametrize("newest_complete", [True, False], ids=["complete", "incomplete"])
@pytest.mark.parametrize("change", ["renamed", "deleted"])
def test_one_note_changed_in_an_opened_folder_does_not_hide_the_backup_with_all(
    tmp_path: Path, change: str, newest_complete: bool
) -> None:
    real = _Real(tmp_path, dual=False)
    for number in range(99):
        real.note(f"other/n{number:02}.md")
    real.configure("--include-docs")
    real.run(_FIRST_DAY)
    real.configure("--without-docs")
    _declare(real, write="projects")
    # A second folder of the assistants: once it is gone, a run is incomplete.
    (real.vaults.vault / "inbox").mkdir()
    _declare(real, write="inbox")
    real.run(_SECOND_DAY)
    if not newest_complete:
        (real.vaults.vault / "inbox").rmdir()
    note = real.vaults.vault / "projects" / "b.md"
    if change == "renamed":
        note.rename(note.with_name("c.md"))
    else:
        note.unlink()
    real.run(_THIRD_DAY)

    view = real.listed()

    assert view["rows"][0]["complete"] is newest_complete
    assert view["offered"]["date"] == (_THIRD_DAY if newest_complete else _SECOND_DAY).isoformat()
    expected = {
        "date": _FIRST_DAY.isoformat(),
        "folder": str(tmp_path / "dest"),
        "held": 102,
    }
    assert view["holding"] == expected
    assert view["card"]["holding"] == expected


def test_a_note_deleted_on_purpose_does_not_name_an_older_full_backup(tmp_path: Path) -> None:
    real = _Real(tmp_path, dual=False)
    real.configure("--include-docs")
    real.run(_FIRST_DAY)
    (real.vaults.vault / "top.md").unlink()
    real.run(_SECOND_DAY)

    view = real.listed()

    # The copy in view holds notes outside the assistants' folders: nothing is said.
    assert _held(view) == [2, 3]
    assert view["holding"] is None
    assert "holding" not in view["card"]


def _assert_named(real: _Real, day: datetime, held: int) -> None:
    view = real.listed()

    assert view["offered"]["date"] == _THIRD_DAY.isoformat()
    expected = {"date": day.isoformat(), "folder": str(real.tmp / "dest"), "held": held}
    assert view["holding"] == expected
    assert view["card"]["holding"] == expected
    assert real.card()["holding"] == expected


def test_a_newer_backup_with_as_many_notes_is_named_before_an_older_full_one(
    tmp_path: Path,
) -> None:
    real = _Real(tmp_path, dual=False)
    (real.vaults.vault / "top.md").unlink()
    real.configure("--include-docs")
    real.run(_FIRST_DAY)
    real.configure("--without-docs")
    _declare(real, write="projects")
    real.run(_SECOND_DAY)
    (real.vaults.vault / "projects" / "b.md").unlink()
    real.run(_THIRD_DAY)

    _assert_named(real, _SECOND_DAY, 2)


def test_a_newer_backup_with_more_notes_is_named_before_an_older_full_one(
    tmp_path: Path,
) -> None:
    real = _Real(tmp_path, dual=False)
    (real.vaults.vault / "top.md").unlink()
    for number in range(38):
        real.note(f"projects/first{number:02}.md")
    real.configure("--include-docs")
    real.run(_FIRST_DAY)
    real.configure("--without-docs")
    _declare(real, write="projects")
    for number in range(60):
        real.note(f"projects/later{number:02}.md")
    real.run(_SECOND_DAY)
    (real.vaults.vault / "projects" / "b.md").unlink()
    real.run(_THIRD_DAY)

    _assert_named(real, _SECOND_DAY, 100)


def test_the_newer_of_two_full_backups_is_named(tmp_path: Path) -> None:
    real = _Real(tmp_path, dual=False)
    for number in range(99):
        real.note(f"other/n{number:02}.md")
    real.configure("--include-docs")
    real.run(_FIRST_DAY)
    (real.vaults.vault / "top.md").unlink()
    real.run(_SECOND_DAY)
    real.configure("--without-docs")
    _declare(real, write="projects")
    real.run(_THIRD_DAY)

    _assert_named(real, _SECOND_DAY, 101)


@pytest.mark.parametrize("counted", [True, False], ids=["counted", "not-counted"])
def test_a_run_that_left_nothing_out_is_not_said_to_lack_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, counted: bool
) -> None:
    real = _Real(tmp_path, dual=False)
    for name in ("projects/a.md", "projects/b.md", "projects/picture.png", "top.md"):
        (real.vaults.vault / name).unlink()
    real.configure()
    real.run(_FIRST_DAY)
    if not counted:
        monkeypatch.setattr(backups, "cloud_only", lambda _status: True)

    view = real.listed()

    assert real.stored().documents_left_out == 0
    assert view["rows"][0]["notes"] == ({"held": 0, "left_out": 0} if counted else None)
    assert view["holding"] is None


def test_the_memory_vault_of_an_archive_is_counted_outside_its_own_folders(
    tmp_path: Path,
) -> None:
    real = _Real(tmp_path, dual=True)
    for name in ("projects/a.md", "projects/b.md", "top.md"):
        (real.vaults.vault / name).unlink()
    for name in ("perso/x.md", "perso/y.md"):
        path = real.vaults.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# n\n", encoding="utf-8")
    real.configure("--include-docs")
    real.run(_FIRST_DAY)

    assert _held(real.listed()) == [2]


@pytest.mark.parametrize(
    ("taken", "held"), [("--without-docs", 0), ("--include-docs", 3)], ids=["light", "full"]
)
def test_the_drafts_of_a_vault_kept_inside_the_memory_vault_are_not_counted(
    tmp_path: Path, taken: str, held: int
) -> None:
    real = _Real(tmp_path, dual=True)
    nested = real.vaults.base / "Docs"
    shutil.move(str(real.vaults.vault), str(nested))
    real.vaults.vault = nested
    write_companion_profile_cas(
        {"vault_path": str(nested), "memory_vault_path": str(real.vaults.base)},
        path=(profile := tmp_path / "nested.json"),
        expect_absent=True,
    )
    real.profile = profile
    real.configure(taken)
    real.run(_FIRST_DAY)

    assert _held(real.listed()) == [held]


def test_a_slow_folder_does_not_use_the_time_of_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _Real(tmp_path, dual=False)
    real.configure("--include-docs")
    real.run(_FIRST_DAY)
    real.configure("--without-docs", destination=tmp_path / "other")
    real.run(_SECOND_DAY)
    release = threading.Event()
    look = backups._look_at

    def slow(records: list[Any], found: dict[Path, str]) -> None:
        if Path(records[0].directory) == tmp_path / "other":
            release.wait(30)
        look(records, found)

    # _PRESENCE_SECONDS is not lowered: the other folder is looked at and counted within it.
    monkeypatch.setattr(backups, "_look_at", slow)
    try:
        view = real.listed()
    finally:
        release.set()
        for thread, _found, _covered in list(backups._LOOKING.values()):
            thread.join(30)

    assert [row["presence"] for row in view["rows"]] == ["unknown", "present"]
    assert _held(view) == [None, 3]


def test_a_check_counts_a_file_that_kept_its_cloud_attributes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _scenario(tmp_path, dual=False)
    monkeypatch.setattr(backups, "cloud_only", lambda _status: True)
    older = min(real.stored().archives, key=lambda record: record.sequence)

    out = asyncio.run(
        backups.verify_companion_backup({"name": older.name}, profile_path=real.profile)
    )

    assert (out["status"], out.get("held")) == ("verified", 3)
    # What was counted then serves the list, which opens no such file itself.
    assert _held(real.listed()) == [None, 3]


@pytest.mark.parametrize("nothing_offered", [False, True], ids=["offered", "none"])
def test_an_incomplete_backup_named_for_its_notes_is_said_incomplete(
    tmp_path: Path, nothing_offered: bool
) -> None:
    real = _scenario(tmp_path, dual=False)

    def change(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.archives = [
            replace(record, complete=False) if record.sequence == first else record
            for record in current.archives
        ]
        return current

    first = min(record.sequence for record in real.stored().archives)
    update_profile(profile_key(real.vaults.vault), change)
    if nothing_offered:
        newest = max(real.stored().archives, key=lambda record: record.sequence)
        backups._FAILED.add(newest.path)

    holding = real.listed()["holding"]

    assert holding["incomplete"] is True
    assert holding.get("compared") == ("2026-12-02T10:00:00+00:00" if nothing_offered else None)


_SPOKEN: dict[str, dict[str, str]] = {
    "en": {
        "none": "holds none of your other notes",
        "sentence": "It holds none of your other notes.",
        "incomplete": "), in E:/S, is incomplete but holds 3 of your other notes.",
        "compared": "Compared with the backup of ",
    },
    "fr": {
        "none": "ne contient aucune de vos autres notes",
        "sentence": "Elle ne contient aucune de vos autres notes.",
        "incomplete": "), dans E:/S, est incomplète mais contient 3 de vos autres notes.",
        "compared": "Par rapport à la sauvegarde du ",
    },
}


def _spoken_page(lang: str) -> str:
    return (
        _LISTED
        + f"OTHER_I18N.fr = {json.dumps(companion_i18n_bundle('fr'))};"
        + f'const lang = "{lang}";'
        + """
if (lang === "fr") { APP_STATE.i18n = OTHER_I18N.fr; document.documentElement.lang = "fr"; }
const when = "2026-12-20T10:00:00+00:00";
const answerFor = (notes, over) => {
  const answer = two(Object.assign({ offered: { name: "full.zip", date: when,
    folder: "D:/copies", history: true, notes: notes }, newer: null }, over || {}));
  answer.rows.forEach((row) => { row.notes = notes; });
  return answer;
};
"""
    )


@needs_node
@pytest.mark.parametrize("lang", ["en", "fr"])
@pytest.mark.parametrize("left_out", [0, None], ids=["nothing-left-out", "no-record"])
def test_holding_none_without_a_sign_of_loss_is_no_reserve(
    tmp_path: Path, lang: str, left_out: int | None
) -> None:
    out = _run_page(
        tmp_path,
        _spoken_page(lang)
        + f"const notes = {{ held: 0, left_out: {json.dumps(left_out)} }};"
        + """
await open(answerFor(notes));
out.badges = items()[0].children[1].children.map((c) => [c.textContent, c.className]);
out.choice = byId("backup-restore-choice").textContent;
const read = { status: "verified", files: 5, held: 0, name: "full.zip", notes: notes };
out.reserves = verifyReserves(read);
out.kind = verifyKind(read);
out.verdict = verifyText(read);
out.card = backupLastCopy({ state: "ok",
  last_copy: { date: when, folder: "D:/copies", notes: notes } });
""",
    )

    said = _SPOKEN[lang]
    assert out["badges"][0][1] == "badge badge-ok"
    assert out["badges"][1] == [said["none"], "badge"]
    assert out["reserves"] == []
    assert out["kind"] is False
    # An archive with no record keeps the sentence, as information.
    for key in ("choice", "verdict", "card"):
        assert (said["sentence"] in out[key]) is (left_out is None), key


@needs_node
@pytest.mark.parametrize("lang", ["en", "fr"])
def test_holding_none_while_another_holds_some_stays_a_reserve(tmp_path: Path, lang: str) -> None:
    out = _run_page(
        tmp_path,
        _spoken_page(lang)
        + """
const notes = { held: 0, left_out: 0, lacking: true };
await open(answerFor(notes));
out.badges = items()[0].children[1].children.map((c) => [c.textContent, c.className]);
out.choice = byId("backup-restore-choice").textContent;
out.reserves = verifyReserves({ status: "verified", files: 5, held: 0, notes: notes });
""",
    )

    said = _SPOKEN[lang]
    assert [kind for _text, kind in out["badges"][:2]] == ["badge badge-warn"] * 2
    assert said["sentence"] in out["choice"]
    assert out["reserves"] == [said["sentence"]]


@needs_node
@pytest.mark.parametrize("lang", ["en", "fr"])
def test_the_verdict_and_the_restore_line_do_not_say_the_notes_twice(
    tmp_path: Path, lang: str
) -> None:
    out = _run_page(
        tmp_path,
        _spoken_page(lang)
        + """
const notes = { held: 0, left_out: 2 };
await open(answerFor(notes));
routes["/api/backup/verify"] = () => [200,
  { status: "verified", files: 5, held: 0, name: "full.zip" }];
await click("btn-backup-verify");
out.both = byId("backup-verify-result").textContent + " | " +
  byId("backup-restore-choice").textContent;
""",
    )

    assert out["both"].count(_SPOKEN[lang]["sentence"]) == 1


@needs_node
@pytest.mark.parametrize("lang", ["en", "fr"])
def test_the_pointer_says_incomplete_and_names_what_it_compares_with(
    tmp_path: Path, lang: str
) -> None:
    out = _run_page(
        tmp_path,
        _spoken_page(lang)
        + """
const holding = { date: "2026-12-01T10:00:00+00:00", folder: "E:/S", held: 3,
  incomplete: true, compared: when };
await open(answerFor(null, { offered: null, restore: null, holding: holding, older: true,
  newer: { date: when, why: "failed_check" } }));
out.choice = byId("backup-restore-choice").textContent;
out.hint = byId("backup-restore-hint").textContent;
""",
    )

    said = _SPOKEN[lang]
    assert out["choice"] == ""
    # After the reason, and naming the backup it is compared with.
    assert said["compared"] in out["hint"]
    assert out["hint"].index(said["compared"]) > 0
    assert out["hint"].endswith(said["incomplete"])
