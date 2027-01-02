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
"""The reminder counts a complete emergency or locked copy: the record and who reads it."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from datacron import doctor
from datacron.backup import counted_copy
from datacron.backup.counted_copy import count_copy, read_counted_copy
from datacron.backup.settings import (
    BackupProfile,
    EmptiedRecord,
    backup_config_path,
    profile_key,
    update_profile,
)
from datacron.backup.status import backup_status, status_of
from datacron.backup_health import read_backup_health
from datacron.core.paths import extended_length_path
from datacron.i18n import t

from .backup_vaults import Vaults
from .test_backup_commands import (
    _configure,
    _flags,
    _invoke,
    _private_backup_settings,
    _run,
    vaults,
)

__all__ = ["_private_backup_settings", "vaults"]

_NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _profile(tmp_path: Path, **changes: Any) -> BackupProfile:
    values: dict[str, Any] = {
        "vault_root": str(tmp_path / "docs"),
        "memory_root": str(tmp_path / "memory"),
        "destination": str(tmp_path / "dest"),
        "configured_at": _iso(_NOW - timedelta(days=100)),
        "last_success": _iso(_NOW - timedelta(days=60)),
        "last_complete": _iso(_NOW - timedelta(days=60)),
        "reminder_days": 30,
    }
    return BackupProfile(**{**values, **changes})


def _key(profile: BackupProfile) -> str:
    assert profile.memory_root is not None
    return profile_key(Path(profile.memory_root))


def _count(profile: BackupProfile, created: datetime, *, documents: str = "", **facts: Any) -> None:
    assert profile.memory_root is not None
    values: dict[str, Any] = {"missing": [], "damaged_journal": False, "folders": frozenset()}
    count_copy(
        Path(profile.memory_root),
        Path(documents or profile.vault_root),
        "emergency",
        created,
        **{**values, **facts},
    )


def _record(profile: BackupProfile) -> Path:
    (path,) = backup_config_path().parent.glob("counted-copy-*.json")
    return path


def test_a_recent_copy_makes_a_late_backup_not_late(tmp_path: Path) -> None:
    profile = _profile(tmp_path)
    assert status_of(profile, _NOW, key=_key(profile)).late

    _count(profile, _NOW - timedelta(days=3))
    status = status_of(profile, _NOW, key=_key(profile))

    assert not status.late
    assert status.covered_by is not None
    assert (status.covered_by.kind, status.covered_by.created) == (
        "emergency",
        _iso(_NOW - timedelta(days=3)),
    )
    # The dates of the regular backup are never those of the copy.
    assert status.last_success == profile.last_success
    assert status.last_complete == profile.last_complete
    # Without the key of the profile, nothing is read.
    assert status_of(profile, _NOW).late


def test_a_backup_that_is_not_late_names_no_copy(tmp_path: Path) -> None:
    profile = _profile(tmp_path, last_complete=_iso(_NOW), last_success=_iso(_NOW))
    _count(profile, _NOW)

    status = status_of(profile, _NOW, key=_key(profile))

    assert (status.late, status.covered_by) == (False, None)


@pytest.mark.parametrize(
    ("changes", "age", "counts"),
    [
        ({}, timedelta(days=30), True),
        ({}, timedelta(days=30, seconds=1), False),
        ({}, timedelta(minutes=-59), True),
        ({}, timedelta(hours=-2), False),
        ({"reminder_days": None}, timedelta(days=1), False),
        # The interval of the person's own, with no reminder: a copy hides nothing.
        ({"reminder_days": None, "interval_hours": 48}, timedelta(days=1), False),
        ({"last_success": None, "last_complete": None}, timedelta(days=1), False),
        ({"last_complete": None}, timedelta(days=1), True),
    ],
)
def test_which_copy_counts_for_the_delay(
    tmp_path: Path, changes: dict[str, Any], age: timedelta, counts: bool
) -> None:
    profile = _profile(tmp_path, **changes)
    _count(profile, _NOW - age)

    status = status_of(profile, _NOW, key=_key(profile))

    assert status.late is not counts
    assert (status.covered_by is not None) is counts


def _naive(row: dict[str, Any]) -> None:
    row["created"] = row["created"][:19]


@pytest.mark.parametrize(
    "spoil",
    [
        _naive,
        lambda row: row.update(created="yesterday"),
        lambda row: row.update(created=3),
        lambda row: row.update(key="another"),
        lambda row: row.update(documents=row["documents"] + "-other"),
        lambda row: row.update(documents="a\0b"),
        lambda row: row.update(kind="regular"),
        lambda row: row.pop("documents"),
    ],
)
def test_a_record_that_cannot_be_trusted_is_no_copy(
    tmp_path: Path, spoil: Callable[[dict[str, Any]], object]
) -> None:
    profile = _profile(tmp_path)
    _count(profile, _NOW)
    assert read_counted_copy(_key(profile), profile.vault_root) is not None
    path = _record(profile)
    row = json.loads(path.read_text(encoding="utf-8"))
    spoil(row)
    path.write_text(json.dumps(row), encoding="utf-8")

    assert read_counted_copy(_key(profile), profile.vault_root) is None
    assert status_of(profile, _NOW, key=_key(profile)).late


@pytest.mark.parametrize(
    "content",
    [b"{", b"[1]", b"null", b"\xff\xfe", b"[" * 100_000],
    ids=["cut", "list", "null", "not-utf-8", "deep"],
)
def test_a_damaged_record_never_raises(tmp_path: Path, content: bytes) -> None:
    profile = _profile(tmp_path)
    _count(profile, _NOW)
    _record(profile).write_bytes(content)

    assert status_of(profile, _NOW, key=_key(profile)).late


@pytest.mark.parametrize(
    "facts",
    [{"missing": [("docs/a.md", False)]}, {"damaged_journal": True}, {"plain": True}],
)
def test_a_copy_that_lacks_something_is_not_recorded(tmp_path: Path, facts: dict[str, Any]) -> None:
    profile = _profile(tmp_path)
    _count(profile, _NOW - timedelta(days=2))
    before = _record(profile).read_bytes()

    _count(profile, _NOW, **facts)

    # The last copy that counted stays.
    assert _record(profile).read_bytes() == before


def test_a_copy_is_recorded_without_any_configured_backup(tmp_path: Path) -> None:
    profile = _profile(tmp_path)

    _count(profile, _NOW)

    assert not backup_config_path().exists()
    assert read_counted_copy(_key(profile), profile.vault_root) is not None


def test_the_folders_of_a_copy_stop_at_the_root_of_their_role(tmp_path: Path) -> None:
    roots = {"docs": tmp_path / "docs", "memory": tmp_path / "docs" / "memory"}

    found = counted_copy.folders_with_files([("memory", "_memory/a/b.md")], roots)

    base = roots["memory"]
    assert found == {
        counted_copy.lexical(path) for path in (base, base / "_memory", base / "_memory" / "a")
    }


def _late_backup(vaults: Vaults, tmp_path: Path) -> None:
    """A backup that ran for real sixty days ago, with a delay of thirty."""
    _configure(vaults, tmp_path / "dest")
    assert _run(vaults, datetime.now(UTC) - timedelta(days=60)) == "done"

    def remind(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.reminder_days = 30
        return current

    update_profile(profile_key(vaults.base), remind)


def _copied(vaults: Vaults) -> None:
    count_copy(
        vaults.base,
        vaults.vault,
        "locked",
        datetime.now().astimezone(),
        missing=[],
        damaged_journal=False,
        folders=_Every(),
    )


class _Every(frozenset[str]):
    """The folders of a copy that holds files of every folder."""

    def __contains__(self, item: object) -> bool:
        return True


def test_every_reader_agrees_and_get_health_keeps_its_five_keys(
    vaults: Vaults, tmp_path: Path
) -> None:
    _late_backup(vaults, tmp_path)
    assert read_backup_health(vaults.base, vaults.vault).state == "late"
    settings = backup_config_path().read_bytes()

    _copied(vaults)

    status = backup_status(vaults.base)
    health = read_backup_health(vaults.base, vaults.vault)
    assert status is not None
    assert not status.late
    assert health.state == "ok"
    assert not health.needs_attention
    assert health.status == status
    assert set(health.report()) == {
        "configured",
        "last_success",
        "last_complete",
        "late",
        "last_error",
    }
    assert health.report()["late"] is False
    assert backup_config_path().read_bytes() == settings


@pytest.mark.parametrize(("locale", "word"), [("en", "record"), ("fr", "enregistr")])
def test_doctor_says_that_the_copy_counts(
    vaults: Vaults, tmp_path: Path, locale: str, word: str
) -> None:
    _late_backup(vaults, tmp_path)
    late = doctor._check_backup(vaults.vault, vaults.memory, locale=locale)
    assert late.status == "warn"

    _copied(vaults)
    check = doctor._check_backup(vaults.vault, vaults.memory, locale=locale)

    status = backup_status(vaults.base)
    assert status is not None
    assert status.covered_by is not None
    assert check.status == "ok"
    assert check.remediation is None
    assert check.summary == t(
        "doctor_check.backup_covered_locked_summary",
        locale=locale,
        date=status.last_complete,
        copied=status.covered_by.created,
    )
    assert word in check.summary
    assert check.details["covered_by"] == {
        "kind": "locked",
        "created": status.covered_by.created,
    }


@pytest.mark.parametrize("language", ["en", "fr"])
def test_backup_list_says_that_the_copy_counts(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv("DATACRON_LANG", language)
    _late_backup(vaults, tmp_path)
    said = t("cli.backup.status_covered_locked", locale=language, date="").split("  ")[-1]
    said = said.split(" of ")[0].split(" du ")[0].strip()
    assert said not in _invoke("backup", "list", *_flags(vaults)).output

    _copied(vaults)
    output = _invoke("backup", "list", *_flags(vaults)).output
    shown = json.loads(_invoke("backup", "list", "--json", *_flags(vaults)).stdout)

    assert said in output
    assert t("cli.backup.status_late", locale=language, hours=720) not in output
    (vault,) = shown["vaults"]
    assert (vault["late"], vault["covered_by"]["kind"]) == (False, "locked")


def test_a_clock_that_moved_is_not_covered_by_a_copy(tmp_path: Path) -> None:
    ahead = _iso(_NOW + timedelta(days=2))
    profile = _profile(tmp_path, last_success=ahead, last_complete=ahead)
    _count(profile, _NOW)

    status = status_of(profile, _NOW, key=_key(profile))

    # "Older than the delay" would be false: the copy says nothing here.
    assert (status.late, status.covered_by) == (True, None)


@pytest.mark.parametrize("emptied_by_the_last_run", [True, False])
def test_a_folder_the_last_run_found_emptied_does_not_stop_the_copy(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    emptied_by_the_last_run: bool,
) -> None:
    _late_backup(vaults, tmp_path)
    gone = str(vaults.vault / "emptied on purpose")

    def held(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.held_folders = [gone]
        if emptied_by_the_last_run:
            current.emptied = [EmptiedRecord(gone, "emptied on purpose", _iso(_NOW), 3)]
        return current

    update_profile(profile_key(vaults.base), held)
    said: list[str] = []
    monkeypatch.setattr(counted_copy._LOGGER, "info", lambda text, *args: said.append(text % args))
    count_copy(
        vaults.base,
        vaults.vault,
        "emergency",
        datetime.now().astimezone(),
        missing=[],
        damaged_journal=False,
        folders=frozenset(),
    )

    recorded = read_counted_copy(profile_key(vaults.base), str(vaults.vault))
    assert (recorded is not None) is emptied_by_the_last_run
    assert bool(said) is not emptied_by_the_last_run
    assert not any("emptied on purpose" in line for line in said)


@pytest.mark.skipif(sys.platform != "win32", reason="the prefix is one of Windows")
def test_a_root_with_the_long_path_prefix_gives_ordinary_folders(tmp_path: Path) -> None:
    long_root = extended_length_path(tmp_path)
    assert str(long_root) != str(tmp_path)

    found = counted_copy.folders_with_files([("docs", "a/b.md")], {"docs": long_root})

    assert found == {counted_copy.lexical(path) for path in (tmp_path, tmp_path / "a")}
