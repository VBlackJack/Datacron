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
"""The reminder of a late backup: where it is stored, when it is due, what is advised."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from datacron import doctor
from datacron.backup import runner as runner_module
from datacron.backup.configure import Choice, store_choice
from datacron.backup.settings import (
    ArchiveRecord,
    BackupProfile,
    backup_config_path,
    profile_key,
    read_profiles,
    update_profile,
)
from datacron.backup.status import late_after_hours, reminder_chosen, status_of
from datacron.i18n import t

from .backup_vaults import Vaults
from .test_backup_commands import (
    _NOW,
    _configure,
    _invoke,
    _private_backup_settings,
    _profile,
    _run,
    _schedule_on,
    _Scheduler,
    vaults,
)
from .test_backup_last_run import _FIRST_READER_KEYS
from .test_backup_visibility import _serve_tools

__all__ = ["_private_backup_settings", "vaults"]

_SCHEDULE_WORDS: Final[str] = "backup schedule"


def _made(*, days_since: float | None, reminder: int | None = None, interval: int = 24) -> Any:
    now = datetime.now(UTC)
    since = None if days_since is None else (now - timedelta(days=days_since)).isoformat()
    return BackupProfile(
        vault_root="v",
        memory_root=None,
        destination="d",
        interval_hours=interval,
        reminder_days=reminder,
        configured_at=since,
        last_success=since,
        last_complete=since,
    )


def _late(profile: BackupProfile) -> bool:
    return status_of(profile, datetime.now(UTC)).late


def _remind(vaults: Vaults, days: int | None) -> None:
    def change(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.reminder_days = days
        return current

    update_profile(profile_key(vaults.base), change)


def _age(vaults: Vaults, *, days: int, complete: bool = True) -> None:
    moment = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")

    def change(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.configured_at = moment
        current.last_success = current.last_complete = moment if complete else None
        return current

    update_profile(profile_key(vaults.base), change)


# The rule


def test_a_stored_reminder_counts_from_the_last_complete_backup() -> None:
    assert not _late(_made(days_since=29, reminder=30))
    assert _late(_made(days_since=31, reminder=30))
    # It wins over the interval, in both directions.
    assert not _late(_made(days_since=20, reminder=30, interval=1))
    assert _late(_made(days_since=8, reminder=7, interval=360))


def test_before_the_first_complete_backup_the_rule_of_the_interval_applies() -> None:
    profile = _made(days_since=None, reminder=30)
    now = datetime.now(UTC)
    profile.configured_at = (now - timedelta(hours=49)).isoformat()

    assert status_of(profile, now).late
    profile.configured_at = (now - timedelta(hours=47)).isoformat()
    assert not status_of(profile, now).late
    assert late_after_hours(profile) == 48


def test_never_remind_is_never_late() -> None:
    now = datetime.now(UTC)
    for since in (None, 400, -3):
        profile = _made(days_since=since, reminder=0)
        assert not status_of(profile, now).late, since
        assert late_after_hours(profile) is None


@pytest.mark.parametrize(
    ("interval", "days", "late", "chosen"),
    [
        (360, 29, False, True),
        (360, 31, True, True),
        (24, 47 / 24, False, False),
        (24, 49 / 24, True, False),
    ],
)
def test_without_a_stored_reminder_the_interval_decides(
    interval: int, days: float, late: bool, chosen: bool
) -> None:
    profile = _made(days_since=days, interval=interval)

    assert _late(profile) is late
    assert reminder_chosen(profile) is chosen


def test_an_own_interval_counts_from_the_last_success_without_a_complete_backup() -> None:
    profile = _made(days_since=31, interval=360)
    now = datetime.now(UTC)
    profile.last_complete = None
    profile.last_success = now.isoformat()

    assert not status_of(profile, now).late
    # The default interval is no choice: it still counts from the configuration.
    profile.interval_hours = 24
    assert status_of(profile, now).late


def test_a_stored_reminder_is_a_choice_of_the_person() -> None:
    assert reminder_chosen(_made(days_since=1, reminder=0))
    assert reminder_chosen(_made(days_since=1, reminder=30))


# Storage


def test_the_reminder_stands_beside_the_vaults_and_never_in_a_profile(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "dest")
    assert "reminder_days" not in backup_config_path().read_text(encoding="utf-8")

    _remind(vaults, 30)
    stored = json.loads(backup_config_path().read_text(encoding="utf-8"))

    assert stored["reminder_days"] == {profile_key(vaults.base): 30}
    for profile in stored["vaults"].values():
        assert set(profile) <= _FIRST_READER_KEYS
    assert _profile().reminder_days == 30

    _remind(vaults, 0)
    assert _profile().reminder_days == 0


@pytest.mark.parametrize("stored", [True, "30", -1, 9999, 1.5, None, [30]])
def test_a_reminder_that_cannot_be_used_reads_as_none(
    vaults: Vaults, tmp_path: Path, stored: object
) -> None:
    _configure(vaults, tmp_path / "dest")
    path = backup_config_path()
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["reminder_days"] = {profile_key(vaults.base): stored}
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert _profile().reminder_days is None


# Who writes it


def test_the_command_line_keeps_the_stored_reminder(vaults: Vaults, tmp_path: Path) -> None:
    _configure(vaults, tmp_path / "dest")
    _remind(vaults, 90)

    _configure(vaults, tmp_path / "dest")
    _configure(vaults, tmp_path / "dest", "--interval-hours", "48")
    _configure(vaults, tmp_path / "other")
    _invoke("backup", "run")

    assert _profile().reminder_days == 90


def test_a_choice_sets_the_reminder_only_for_a_vault_that_had_no_backup(
    vaults: Vaults, tmp_path: Path
) -> None:
    key = profile_key(vaults.base)

    def choose(days: int | None) -> BackupProfile:
        choice = Choice(
            folder=tmp_path / "dest",
            with_history=True,
            synced=False,
            acknowledged=False,
            interval_hours=24,
            destination_id="mark",
            include_documents=False,
            git_acknowledged=False,
            reminder_days=days,
        )
        return store_choice(
            key,
            vaults.sources(),
            choice,
            now=datetime.now(UTC),
            expected_hash=read_profiles()[1],
            replacing=(),
        )

    assert choose(30).reminder_days == 30
    assert choose(None).reminder_days == 30
    assert choose(7).reminder_days == 30


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_scheduling_a_daily_run_brings_the_daily_rule_back(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    _configure(vaults, tmp_path / "dest")
    _remind(vaults, 30)
    _schedule_on(monkeypatch, platform)

    _invoke("backup", "schedule")

    assert _profile().reminder_days is None
    assert "reminder_days" not in backup_config_path().read_text(encoding="utf-8")


def test_a_refused_or_removed_task_leaves_the_reminder(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    _remind(vaults, 30)

    _schedule_on(monkeypatch, "win32", _Scheduler(1, "Access is denied."))
    _invoke("backup", "schedule", expect=1)
    assert _profile().reminder_days == 30

    _schedule_on(monkeypatch, "win32")
    _invoke("backup", "schedule", "--remove")
    assert _profile().reminder_days == 30


# Advice


def _advice(vaults: Vaults, locale: str) -> str:
    check = doctor._check_backup(vaults.vault, vaults.memory, locale=locale)
    assert check.status == "warn", check
    return check.remediation or ""


@pytest.mark.parametrize("locale", ["en", "fr"])
@pytest.mark.parametrize("chosen", ["reminder", "interval"])
def test_the_advice_never_pushes_a_daily_run_on_a_chosen_delay(
    vaults: Vaults, tmp_path: Path, locale: str, chosen: str
) -> None:
    extra = ["--interval-hours", "360"] if chosen == "interval" else []
    _configure(vaults, tmp_path / "dest", *extra)
    if chosen == "reminder":
        _remind(vaults, 30)
    _age(vaults, days=40)

    advice = _advice(vaults, locale)

    assert "datacron backup run" in advice
    assert _SCHEDULE_WORDS not in advice


def test_the_advice_of_the_default_names_the_reminder_and_the_daily_run(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "dest")
    _age(vaults, days=9)

    advice = _advice(vaults, "en")

    assert _SCHEDULE_WORDS in advice
    assert "reminder" in advice


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_no_two_backup_advices_read_the_same(locale: str) -> None:
    keys = ("waiting", "late", "late_chosen", "failed", "incomplete")

    said = [t(f"doctor_check.backup_{key}_fix", locale=locale) for key in keys]

    assert len(set(said)) == len(keys)


@pytest.mark.parametrize(("stored", "warned"), [(30, True), (0, False)])
def test_assistants_hear_of_a_backup_only_when_the_reminder_is_due(
    vaults: Vaults, tmp_path: Path, stored: int, warned: bool
) -> None:
    _configure(vaults, tmp_path / "dest")
    _remind(vaults, stored)
    _age(vaults, days=31)

    health, context = _serve_tools(vaults)

    assert health["backup"]["late"] is warned
    assert set(health["backup"]) == {
        "configured",
        "last_success",
        "last_complete",
        "late",
        "last_error",
    }
    assert ("warnings" in context) is warned


# A disk that comes back under a new letter, named from the command line


def _zips(folder: Path) -> set[str]:
    return {path.name for path in folder.glob("datacron-*.zip")}


def _destination_records() -> dict[str, ArchiveRecord]:
    return {
        record.name: record
        for record in _profile().archives
        if record.kind == runner_module.KIND_DESTINATION
    }


def _two_backups(vaults: Vaults, folder: Path) -> list[str]:
    _configure(vaults, folder)
    _run(vaults, _NOW)
    _run(vaults, _NOW + timedelta(days=1))
    return sorted(_destination_records())


def test_a_moved_disk_keeps_its_archives_in_the_rotation(vaults: Vaults, tmp_path: Path) -> None:
    former, moved = tmp_path / "disk_h", tmp_path / "disk_i"
    older, newer = _two_backups(vaults, former)
    former.rename(moved)
    (moved / "datacron-foreign.zip").write_bytes(b"not ours")

    result = _configure(vaults, moved)

    assert str(former) not in result.output
    records = _destination_records()
    assert {record.directory for record in records.values()} == {str(moved.resolve())}

    _run(vaults, _NOW + timedelta(days=1, hours=2))

    left = _zips(moved)
    assert newer not in left
    assert {older, "datacron-foreign.zip"} <= left
    listed = _invoke("backup", "list").output
    assert t("cli.backup.flag.unreachable") not in listed
    assert str(former) not in listed


def test_a_file_that_is_not_the_recorded_one_stays_where_it_was_recorded(
    vaults: Vaults, tmp_path: Path
) -> None:
    former, moved = tmp_path / "disk_h", tmp_path / "disk_i"
    older, newer = _two_backups(vaults, former)
    former.rename(moved)
    (moved / older).write_bytes(b"other bytes")
    kept = tmp_path / "elsewhere" / newer
    kept.parent.mkdir()
    (moved / newer).rename(kept)

    result = _configure(vaults, moved)

    records = _destination_records()
    assert {record.directory for record in records.values()} == {str(former.resolve())}
    assert str(former.resolve() / older) in result.output
    assert str(former.resolve() / newer) in result.output
    _run(vaults, _NOW + timedelta(days=1, hours=2))
    assert older in _zips(moved)


def test_a_copy_of_the_disk_does_not_take_over_its_archives(vaults: Vaults, tmp_path: Path) -> None:
    former, copy = tmp_path / "disk_h", tmp_path / "copy"
    names = _two_backups(vaults, former)
    shutil.copytree(former, copy)

    result = _configure(vaults, copy)

    records = _destination_records()
    assert {records[name].directory for name in names} == {str(former.resolve())}
    assert all(str(former.resolve() / name) in result.output for name in names)


def test_a_folder_of_another_disk_takes_nothing_over(vaults: Vaults, tmp_path: Path) -> None:
    former, other = tmp_path / "disk_h", tmp_path / "other"
    names = _two_backups(vaults, former)
    shutil.copytree(former, other)
    (other / ".datacron-backup-destination").write_text("0" * 32, encoding="ascii")
    former.rename(tmp_path / "in_the_drawer")

    _configure(vaults, other)

    records = _destination_records()
    assert {records[name].directory for name in names} == {str(former.resolve())}


# When every archive is incomplete


def test_a_stored_reminder_counts_from_the_last_success_without_a_complete_one() -> None:
    now = datetime.now(UTC)
    profile = _made(days_since=100, reminder=90)
    profile.last_complete = None
    profile.last_success = (now - timedelta(minutes=1)).isoformat()

    assert not status_of(profile, now).late
    assert late_after_hours(profile) == 90 * 24
    profile.last_success = (now - timedelta(days=91)).isoformat()
    assert status_of(profile, now).late


def test_without_a_stored_reminder_incomplete_runs_do_not_hide_a_late_backup() -> None:
    now = datetime.now(UTC)
    profile = _made(days_since=3)
    profile.last_complete = None
    profile.last_success = (now - timedelta(minutes=1)).isoformat()

    assert status_of(profile, now).late


# The dates of a disk under a new letter


def test_a_moved_disk_keeps_the_dates_of_its_backups(vaults: Vaults, tmp_path: Path) -> None:
    former, moved = tmp_path / "disk_h", tmp_path / "disk_i"
    _two_backups(vaults, former)
    before = (_profile().last_success, _profile().last_complete)
    assert None not in before
    former.rename(moved)

    _configure(vaults, moved)

    assert (_profile().last_success, _profile().last_complete) == before


def test_a_moved_disk_without_its_archives_keeps_the_dates(vaults: Vaults, tmp_path: Path) -> None:
    former, moved = tmp_path / "disk_h", tmp_path / "disk_i"
    _two_backups(vaults, former)
    before = _profile().last_complete
    former.rename(moved)
    for archive in moved.glob("datacron-*.zip"):
        archive.unlink()

    _configure(vaults, moved)

    assert _profile().last_complete == before


@pytest.mark.parametrize("kind", ["copy", "another"])
def test_a_folder_that_is_not_the_moved_disk_starts_again(
    vaults: Vaults, tmp_path: Path, kind: str
) -> None:
    former, other = tmp_path / "disk_h", tmp_path / "other"
    _two_backups(vaults, former)
    shutil.copytree(former, other)
    if kind == "another":
        (other / ".datacron-backup-destination").write_text("0" * 32, encoding="ascii")
        former.rename(tmp_path / "in_the_drawer")

    _configure(vaults, other)

    assert (_profile().last_success, _profile().last_complete) == (None, None)
