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
"""What a person sees while and after a backup: progress, schedule, dates, consent."""

from __future__ import annotations

import io
import json
import os
import time
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Self

import pytest

from datacron import cli_backup
from datacron.backup import schedule as scheduler
from datacron.backup.rotation import DAILY_KEPT, WEEKLY_KEPT, expired
from datacron.backup.settings import ArchiveRecord, read_profiles
from datacron.cli_locale import ENV_CLI_LANG
from datacron.i18n import t

from .backup_vaults import Vaults
from .test_backup_commands import (
    _configure,
    _flags,
    _invoke,
    _private_backup_settings,
    vaults,
)

__all__ = ["_private_backup_settings", "vaults"]

_NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
# A scheduler that answers 1 to everything: a failure, not an absent task.
_FAILING = "failing"


def _steps(language: str = "en") -> list[str]:
    names = ("reading", "writing", "checking")
    return [t(f"cli.backup.progress.{name}", locale=language) for name in names]


def _watched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_backup, "_watched", lambda: True)


def _windows(monkeypatch: pytest.MonkeyPatch, answer: int | str | Exception) -> list[list[str]]:
    """Stand in for Windows and its scheduler; return the calls made to it."""
    calls: list[list[str]] = []

    def runner(arguments: list[str]) -> tuple[int, str]:
        calls.append(arguments)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, str):
            return 1, "localized words"
        # The probe succeeds on a scheduler that works.
        return (answer if "Datacron Backup" in arguments else 0), "localized words"

    monkeypatch.setattr(cli_backup, "_platform", lambda: "win32")
    monkeypatch.setattr(cli_backup, "_SCHEDULE_RUNNER", runner)
    return calls


# Progress


def test_a_watched_run_says_each_step_once_on_the_error_stream(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    _watched(monkeypatch)

    result = _invoke("backup", "run")

    lines = result.stderr.splitlines()
    assert [line for line in lines if line in _steps()] == _steps()
    assert not set(_steps()) & set(result.stdout.splitlines())
    assert t("cli.backup.progress.keep_open") not in result.stderr


def test_the_scheduled_run_asks_to_keep_the_window_open(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    _watched(monkeypatch)

    due = _invoke("backup", "run", "--if-due")
    again = _invoke("backup", "run", "--if-due")

    assert due.stderr.splitlines()[0] == t("cli.backup.progress.keep_open")
    assert t("cli.backup.progress.keep_open") not in again.stderr


def test_json_and_an_unwatched_stream_get_no_progress(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    plain = _invoke("backup", "run")
    _watched(monkeypatch)

    machine = _invoke("backup", "run", "--json")

    for result in (plain, machine):
        assert not set(_steps()) & set(result.stderr.splitlines())
    assert json.loads(machine.stdout)[0]["status"] == "done"


def test_a_console_that_fails_never_stops_a_backup(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "dest"
    _configure(vaults, destination)

    def broken() -> bool:
        raise OSError("the console is gone")

    monkeypatch.setattr(cli_backup, "_watched", broken)

    _invoke("backup", "run")

    assert list(destination.glob("*.zip"))


def test_export_verify_and_import_say_what_they_do(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _watched(monkeypatch)
    archive = tmp_path / "a.zip"

    exported = _invoke("export", archive, *_flags(vaults))
    verified = _invoke("backup", "verify", archive)
    imported = _invoke(
        "import", archive, "--vault", tmp_path / "docs", "--memory-vault", tmp_path / "mem"
    )

    assert set(_steps()) <= set(exported.stderr.splitlines())
    assert t("cli.backup.progress.checking") in verified.stderr.splitlines()
    for name in ("restoring", "rebuilding"):
        assert t(f"cli.backup.progress.{name}") in imported.stderr.splitlines()


def test_a_pipe_is_not_a_console() -> None:
    assert not cli_backup._is_console(io.StringIO())
    # Windows calls the null device a terminal, and nobody reads it.
    with open(os.devnull, encoding="utf-8") as null:
        assert not cli_backup._is_console(null)


# The daily run


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize(
    ("answer", "state"),
    [
        (0, "on"),
        (1, "off"),
        (5, "unknown"),
        (_FAILING, "unknown"),
        (TimeoutError(), "unknown"),
        (OSError(), "unknown"),
    ],
)
def test_the_list_says_whether_the_daily_run_is_scheduled(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: int | str | Exception,
    state: str,
    language: str,
) -> None:
    _configure(vaults, tmp_path / "dest")
    calls = _windows(monkeypatch, answer)
    monkeypatch.setenv(ENV_CLI_LANG, language)

    result = _invoke("backup", "list")

    assert t(f"cli.backup.daily_{state}", locale=language) in result.stdout.splitlines()
    asked = [["schtasks", "/Query", "/TN", "Datacron Backup"]]
    # Code 1 does not say why, so the scheduler is then asked something that must succeed.
    if answer in (1, _FAILING):
        asked.append(["schtasks", "/Query", "/TN", "\\Microsoft\\Windows\\Defrag\\"])
    assert calls == asked


def test_other_systems_say_unknown_and_ask_nothing(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    calls = _windows(monkeypatch, 0)
    monkeypatch.setattr(cli_backup, "_platform", lambda: "linux")

    assert t("cli.backup.daily_unknown") in _invoke("backup", "list").stdout
    assert not calls


def test_configure_says_it_and_json_and_run_ask_nothing(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _windows(monkeypatch, 1)

    configured = _configure(vaults, tmp_path / "dest")

    assert t("cli.backup.daily_off") in configured.stdout
    # The task, then the question that tells an absent task from a failed query.
    assert [call[-1] for call in calls] == ["Datacron Backup", "\\Microsoft\\Windows\\Defrag\\"]
    _invoke("backup", "run")
    report = json.loads(_invoke("backup", "list", "--json").stdout)
    assert set(report) == {"vaults", "archives"}
    # Nothing more was asked since `configure`.
    assert len(calls) == 2


def test_the_query_is_given_a_few_seconds_only(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[float] = []

    def run(arguments: list[str], timeout: float) -> tuple[int, str]:
        given.append(timeout)
        raise TimeoutError

    monkeypatch.setattr(scheduler, "_run", run)

    assert scheduler.is_scheduled() is None
    assert len(given) == 1
    assert given[0] <= 5


def test_both_questions_share_the_same_few_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[float] = []

    def run(arguments: list[str], timeout: float) -> tuple[int, str]:
        given.append(timeout)
        time.sleep(0.05)
        return 1, ""

    monkeypatch.setattr(scheduler, "_run", run)

    assert scheduler.is_scheduled() is None
    assert len(given) == 2
    assert given[1] < given[0] <= 5


@pytest.mark.parametrize(("answer", "said"), [(0, True), (1, False), (OSError(), False)])
def test_removing_the_last_backup_names_the_task_left_behind(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: int | Exception,
    said: bool,
) -> None:
    _configure(vaults, tmp_path / "dest")
    _windows(monkeypatch, answer)

    result = _invoke("backup", "configure", "--remove", *_flags(vaults))

    assert (t("cli.backup.task_left") in result.stdout) is said


# Dates


def test_the_list_shows_local_days_and_times(vaults: Vaults, tmp_path: Path) -> None:
    _configure(vaults, tmp_path / "dest")
    _invoke("backup", "run")

    output = _invoke("backup", "list").stdout

    (profile,) = read_profiles()[0].values()
    (record,) = profile.archives
    moment = datetime.fromisoformat(record.created).astimezone()
    shown = f"{moment:%d %b %Y}, {moment:%H:%M}"
    assert f"{shown}  {record.path}" in output.splitlines()
    assert record.created not in output
    assert profile.last_success
    assert profile.last_success not in output
    raw = json.loads(_invoke("backup", "list", "--json").stdout)
    assert raw["archives"][0]["created"] == record.created


def test_a_late_backup_says_how_long_and_what_to_run(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    later = datetime.now(UTC) + timedelta(days=30)

    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls.fromtimestamp(later.timestamp(), tz)

    monkeypatch.setattr(cli_backup, "datetime", Later)

    lines = _invoke("backup", "list").stdout.splitlines()

    index = lines.index(t("cli.backup.status_late", hours=48))
    assert lines[index + 1].strip().startswith("datacron backup run --vault")


# What is consented to


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_synced_folder_is_explained_once_and_says_nothing_was_saved(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)
    # Assembled at run time so the repository holds no token-shaped literal.
    vaults.write("_memory/key.md", "# Key\n\n" + "AKIA" + "Q7WXZ4RTBN2KMPLD" + "\n")

    refused = _configure(vaults, tmp_path / "dest", "--synced", expect=1)

    output = refused.stderr
    assert t("cli.backup.nothing_saved", locale=language) in output
    assert t("cli.backup.secret_count", locale=language, count=1) in output
    assert t("cli.backup.secret_where", locale=language) in output
    assert f'datacron scan-secrets --vault "{vaults.base.resolve()}"' in output
    path = (tmp_path / "dest").resolve()
    assert t("backup.error.acknowledge_required", locale=language, path=path) not in output
    assert output.count(t("cli.backup.cleartext", locale=language, path=path)) == 1
    assert not read_profiles()[0]


def test_the_command_that_names_the_secrets_finds_the_one_counted(vaults: Vaults) -> None:
    vaults.write("_memory/key.md", "# Key\n\n" + "AKIA" + "Q7WXZ4RTBN2KMPLD" + "\n")

    output = _invoke("scan-secrets", "--vault", vaults.base, expect=1).output

    assert "key.md" in output


def test_the_size_and_the_kept_archives_are_short_and_true(vaults: Vaults, tmp_path: Path) -> None:
    output = _configure(vaults, tmp_path / "dest").stdout

    assert t("cli.backup.archives_kept", count=12, days=7, weeks=5) in output
    assert "up to 12 archives" in output
    assert "incomplete" in output


@pytest.mark.parametrize(("language", "overlap"), [("en", "overlap"), ("fr", "se recoupent")])
def test_the_kept_sentence_promises_no_more_than_retention_keeps(
    language: str, overlap: str
) -> None:
    said = t(
        "cli.backup.archives_kept",
        locale=language,
        count=DAILY_KEPT + WEEKLY_KEPT,
        days=DAILY_KEPT,
        weeks=WEEKLY_KEPT,
    )
    for last in range(7):
        # Retention counts local days: noon here, not noon in UTC.
        newest = datetime(2026, 6, 1, 12, 0).astimezone() + timedelta(days=last)
        records = [
            ArchiveRecord(
                name=str(age),
                directory="dest",
                size=1,
                set_id="set",
                kind="regular",
                history=False,
                sequence=1000 - age,
                created=(newest - timedelta(days=age)).isoformat(),
                complete=True,
                verified=True,
                pending=False,
            )
            for age in range(91)
        ]
        gone = {record.name for record in expired(records, local=False)}
        oldest = max(int(record.name) for record in records if record.name not in gone)
        # The weeks run from this one backwards: they are not added after the days.
        assert 7 * (WEEKLY_KEPT - 1) <= oldest + (6 - last) < 7 * WEEKLY_KEPT + 6
        assert oldest < DAILY_KEPT + 7 * (WEEKLY_KEPT - 1)
    assert overlap in said


def test_the_count_says_it_speaks_of_the_notes_the_archive_takes(
    vaults: Vaults, tmp_path: Path
) -> None:
    vaults.write("_memory/key.md", "# Key\n\n" + "AKIA" + "Q7WXZ4RTBN2KMPLD" + "\n")

    refused = _configure(vaults, tmp_path / "dest", "--synced", expect=1)

    assert "in the Markdown notes the archive takes" in refused.stderr
    assert "reads the whole vault" in refused.stderr


@pytest.mark.parametrize(("answer", "state"), [(0, "on"), (1, "off"), (5, "unknown")])
def test_configure_never_advises_a_task_it_just_found(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: int,
    state: str,
) -> None:
    _windows(monkeypatch, answer)

    output = _configure(vaults, tmp_path / "dest").stdout

    key = "configure_next" if state == "unknown" else "configure_run_now"
    assert t(f"cli.backup.{key}") in output.splitlines()
    assert output.count("datacron backup schedule") == (0 if state == "on" else 1)
