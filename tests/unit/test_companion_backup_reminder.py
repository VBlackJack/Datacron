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
"""The reminder of a late backup in the Companion: the state, the route and the first choice."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from datacron import doctor
from datacron.backup.settings import (
    BackupProfile,
    backup_config_path,
    profile_key,
    update_profile,
)
from datacron.backup.status import status_of
from datacron.bootstrap import initialize_vault
from datacron.companion import api, destination
from datacron.companion import server as server_module
from datacron.companion.folders import CompanionRefusalError
from datacron.core.config import reset_settings_cache
from datacron.core.durability import ReadOnlyModeError
from datacron.i18n import t

from .backup_vaults import Vaults
from .test_audit_20261221_companion import _profile as _panel_on
from .test_backup_commands import (
    _flags,
    _invoke,
    _private_backup_settings,
    _profile,
    _schedule_on,
    vaults,
)
from .test_companion_destination import (
    _answered,
    _card,
    _check,
    _no_real_disk,
    _save,
    panel,
)

__all__ = ["_no_real_disk", "_private_backup_settings", "panel", "vaults"]


def _choose(panel: Path, folder: Path) -> dict[str, Any]:
    review = _answered(panel, folder, uploads=False)
    _save(panel, review)
    return review


def _change(vaults: Vaults, change: Any) -> None:
    def apply(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        change(current)
        return current

    update_profile(profile_key(vaults.base), apply)


def _ago(**age: float) -> str:
    return (datetime.now(UTC) - timedelta(**age)).isoformat(timespec="seconds")


def _backed_up(vaults: Vaults, *, days: int, complete: int | None = None) -> None:
    def change(profile: BackupProfile) -> None:
        profile.configured_at = _ago(days=days + 1)
        profile.last_success = _ago(days=days)
        profile.last_complete = _ago(days=days if complete is None else complete)

    _change(vaults, change)


def _shown(panel: Path) -> str:
    """The vault the card of ``panel`` shows, which the page sends with a line."""
    return str(_card(panel)["reminder"]["vault"])


def _remind(panel: Path, days: object, shown: str | None = None) -> dict[str, Any]:
    payload = {"days": days, "vault": shown or _shown(panel)}
    return asyncio.run(destination.save_backup_reminder(payload, profile_path=panel))


# The first choice


def test_a_first_choice_sets_thirty_days_and_says_it_first(panel: Path, tmp_path: Path) -> None:
    review = _answered(panel, tmp_path / "dest", uploads=False)

    assert review["reminder"] == 30
    _save(panel, review)
    assert _profile().reminder_days == 30


@pytest.mark.parametrize("stored", [None, 0, 90])
def test_a_later_choice_keeps_what_the_backup_has(
    vaults: Vaults, panel: Path, tmp_path: Path, stored: int | None
) -> None:
    _choose(panel, tmp_path / "dest")
    _change(vaults, lambda profile: setattr(profile, "reminder_days", stored))

    review = _choose(panel, tmp_path / "other")

    assert review["reminder"] is None
    assert _profile().reminder_days == stored
    assert _profile().interval_hours == 24


def test_scheduling_after_a_first_choice_brings_the_daily_rule_back(
    vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _choose(panel, tmp_path / "dest")
    _backed_up(vaults, days=3)
    assert not status_of(_profile(), datetime.now(UTC)).late
    _schedule_on(monkeypatch, "win32")

    _invoke("backup", "schedule")

    assert status_of(_profile(), datetime.now(UTC)).late


# What the card is told


def _lines(view: dict[str, Any]) -> tuple[list[tuple[int | None, int | None]], int | None]:
    reminder = view["reminder"]
    return [(row["value"], row["days"]) for row in reminder["options"]], reminder["selected"]


_FIXED = [(7, 7), (30, 30), (90, 90), (0, 0)]


@pytest.mark.parametrize(
    ("interval", "stored", "lines", "selected"),
    [
        (24, None, [(None, None), (2, 2), *_FIXED], None),
        (24, 30, [(2, 2), *_FIXED], 30),
        (24, 2, [(2, 2), *_FIXED], 2),
        (360, None, _FIXED, 30),
        (360, 7, _FIXED, 7),
        (720, None, [(None, 60), *_FIXED], None),
        (1, 0, [(None, 1), *_FIXED], 0),
        (24, 45, [(45, 45), (2, 2), *_FIXED], 45),
    ],
)
def test_the_state_sends_the_lines_of_the_list(
    vaults: Vaults,
    panel: Path,
    tmp_path: Path,
    interval: int,
    stored: int | None,
    lines: list[tuple[int | None, int | None]],
    selected: int | None,
) -> None:
    _choose(panel, tmp_path / "dest")

    def change(profile: BackupProfile) -> None:
        profile.interval_hours = interval
        profile.reminder_days = stored

    _change(vaults, change)

    assert _lines(_card(panel)) == (lines, selected)


@pytest.mark.parametrize(("days", "due"), [(29, False), (31, True)])
def test_a_reminder_is_due_after_its_days(
    vaults: Vaults, panel: Path, tmp_path: Path, days: int, due: bool
) -> None:
    _choose(panel, tmp_path / "dest")
    _backed_up(vaults, days=days)

    view = _card(panel)

    assert view["due"] is due
    assert view["state"] == ("late" if due else "ok")


def test_the_rule_of_the_interval_alone_is_never_due(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    _choose(panel, tmp_path / "dest")
    _change(vaults, lambda profile: setattr(profile, "reminder_days", None))
    _backed_up(vaults, days=9)

    view = _card(panel)

    assert (view["state"], view["due"]) == ("late", False)


def test_an_incomplete_backup_is_never_due(vaults: Vaults, panel: Path, tmp_path: Path) -> None:
    _choose(panel, tmp_path / "dest")
    _backed_up(vaults, days=1, complete=40)

    view = _card(panel)

    assert (view["state"], view["late"], view["due"]) == ("incomplete", True, False)


@pytest.mark.parametrize(("stored", "due"), [(30, True), (None, False)])
@pytest.mark.parametrize("failed", [False, True])
def test_a_folder_that_is_away_stays_due(
    vaults: Vaults,
    panel: Path,
    tmp_path: Path,
    failed: bool,
    stored: int | None,
    due: bool,
) -> None:
    folder = tmp_path / "dest"
    _choose(panel, folder)
    _backed_up(vaults, days=40)

    def change(profile: BackupProfile) -> None:
        profile.reminder_days = stored
        if failed:
            profile.last_error = "backup.error.destination_unavailable"
            profile.last_error_params = {"path": str(folder)}
            profile.last_error_at = _ago(hours=1)

    _change(vaults, change)
    folder.rename(tmp_path / "in_the_drawer")

    view = _card(panel)

    assert view["state"] == ("failed" if failed else "late")
    assert view["due"] is due
    # "This is normal between two backups" is not said once a chosen delay has passed.
    assert view["away"]["normal"] is (not due and not failed)


# The route


@pytest.mark.parametrize("days", [0, 2, 7, 30, 90, None])
def test_the_list_stores_its_line(panel: Path, tmp_path: Path, days: int | None) -> None:
    _choose(panel, tmp_path / "dest")
    _remind(panel, 7)

    assert _remind(panel, days) == {"status": "saved"}
    assert _profile().reminder_days == days


@pytest.mark.parametrize("payload", [{"days": True}, {"days": 31}, {"days": "30"}, {}])
def test_another_value_is_refused_and_nothing_changes(
    panel: Path, tmp_path: Path, payload: dict[str, Any]
) -> None:
    _choose(panel, tmp_path / "dest")
    before = backup_config_path().read_bytes()

    with pytest.raises(CompanionRefusalError) as caught:
        asyncio.run(destination.save_backup_reminder(payload, profile_path=panel))

    assert caught.value.http_status == 400
    assert str(caught.value) == t("companion.errors.backup_reminder_invalid", locale="en")
    assert backup_config_path().read_bytes() == before


def test_the_route_is_refused_in_read_only_mode(
    panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _choose(panel, tmp_path / "dest")
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()
    before = backup_config_path().read_bytes()

    with pytest.raises((CompanionRefusalError, ReadOnlyModeError)):
        _remind(panel, 7)

    assert backup_config_path().read_bytes() == before


def test_the_route_runs_one_at_a_time() -> None:
    assert server_module._POST_ROUTES["/api/backup/reminder"] is destination.save_backup_reminder
    assert "/api/backup/reminder" in server_module._EXCLUSIVE_ROUTES


# Diagnostics


def test_diagnostics_names_the_button_for_a_chosen_delay() -> None:
    command_line = t("doctor_check.backup_late_chosen_fix", locale="en")
    said = {}
    for read_only in (False, True):
        check = {"name": "backup", "status": "warn", "remediation": command_line}
        api._word_checks_for_panel({"checks": [check]}, "en", read_only=read_only)
        said[read_only] = check["remediation"]

    assert 'click "Back up now"' in said[False]
    assert "schedule" not in said[False]
    assert said[True] == command_line


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_diagnostics_names_no_daily_run_for_a_chosen_delay(locale: str) -> None:
    said = t("companion.doctor.fix_backup_late_chosen", locale=locale, run="X")

    assert "schedule" not in said
    assert "datacron" not in said


def test_the_check_sends_nothing_about_the_reminder_it_was_not_asked(
    panel: Path, tmp_path: Path
) -> None:
    _choose(panel, tmp_path / "dest")

    assert _check(panel, tmp_path / "dest")["reminder"] is None


# The line of the daily delay


@pytest.mark.parametrize("scheduled", [False, True])
def test_the_line_of_the_daily_delay_reminds_while_the_folder_is_away(
    vaults: Vaults,
    panel: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scheduled: bool,
) -> None:
    folder = tmp_path / "dest"
    _choose(panel, folder)
    if scheduled:
        _schedule_on(monkeypatch, "win32")
        _invoke("backup", "schedule")
        _invoke("backup", "schedule", "--remove")
    else:
        _remind(panel, None)
    _backed_up(vaults, days=3)
    folder.rename(tmp_path / "in_the_drawer")
    quiet = _card(panel)
    # Nothing is stored: the list does not show a delay that does not remind.
    assert _lines(quiet)[0][0] == (None, None)
    assert (quiet["reminder"]["selected"], quiet["due"]) == (None, False)

    _remind(panel, _lines(quiet)[0][1][0])

    view = _card(panel)
    assert (view["due"], view["away"]["normal"]) == (True, False)


# A reminder of a backup that is gone


def test_a_line_of_a_backup_that_is_gone_says_so(
    vaults: Vaults, panel: Path, tmp_path: Path
) -> None:
    _choose(panel, tmp_path / "dest")
    shown = _shown(panel)
    _invoke("backup", "configure", "--remove", *_flags(vaults))

    with pytest.raises(CompanionRefusalError) as caught:
        _remind(panel, 7, shown)

    assert (caught.value.code, caught.value.http_status) == ("reminder_gone", 409)
    assert str(caught.value) == t("companion.errors.backup_reminder_gone", locale="en")


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_read_only_diagnostics_names_no_list_that_is_hidden(
    vaults: Vaults, panel: Path, tmp_path: Path, locale: str
) -> None:
    _choose(panel, tmp_path / "dest")
    _change(vaults, lambda profile: setattr(profile, "reminder_days", None))
    _backed_up(vaults, days=9)

    found = doctor._check_backup(vaults.vault, vaults.memory, locale=locale, read_only=True)
    check = {"name": "backup", "status": "warn", "remediation": found.remediation}
    api._word_checks_for_panel({"checks": [check]}, locale, read_only=True)

    said = str(check["remediation"])
    assert "datacron backup run" in said
    assert "datacron backup schedule" in said
    assert "Companion" not in said


# A window left on another vault


@pytest.mark.parametrize("backed_up", [False, True])
def test_a_line_of_a_card_of_other_notes_changes_nothing(
    panel: Path, tmp_path: Path, backed_up: bool
) -> None:
    _choose(panel, tmp_path / "dest")
    shown = _shown(panel)
    other = tmp_path / "other_notes"
    other.mkdir()
    initialize_vault(other)
    (other / "_memory").mkdir(exist_ok=True)
    moved = _panel_on(
        tmp_path, vault_path=str(other), memory_vault_path=str(other), ui_language="en"
    )
    assert moved == panel
    if backed_up:
        _choose(panel, tmp_path / "dest_of_the_others")
        assert _shown(panel) != shown
    before = backup_config_path().read_bytes()

    with pytest.raises(CompanionRefusalError) as caught:
        _remind(panel, 7, shown)

    assert (caught.value.code, caught.value.http_status) == ("reminder_other_vault", 409)
    for locale in ("en", "fr"):
        assert t("companion.errors.backup_reminder_other_vault", locale=locale)
    assert str(caught.value) == t("companion.errors.backup_reminder_other_vault", locale="en")
    assert backup_config_path().read_bytes() == before
