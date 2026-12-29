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
"""A OneDrive reached by a link is recognised, and nothing readable is sent without a yes."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from datacron import cli_backup
from datacron.backup import BackupError, destinations
from datacron.backup import runner as runner_module
from datacron.backup.settings import (
    backup_config_path,
    local_backups_dir,
    profile_key,
    read_profiles,
)
from datacron.backup.status import BackupStatus, describe_last_error
from datacron.companion import api, destination
from datacron.companion import restore as panel_restore
from datacron.config_contract import read_companion_profile
from datacron.core.config import get_settings
from datacron.i18n import t as translate
from datacron.setup_wizard import default_write_paths

from .backup_vaults import Vaults
from .emergency_disks import pretend
from .test_backup_commands import (
    _configure,
    _flags,
    _invoke,
    _private_backup_settings,
    _profile,
    vaults,
)
from .test_backup_destination_look import _lock_volume
from .test_backup_visibility import _companion_profile
from .test_companion_destination import _back_up, _card, _check, _refused
from .test_companion_restore import _link

__all__ = ["_private_backup_settings", "vaults"]

_SHORT_SECONDS = 0.3
_STUCK_SECONDS = 30.0


@pytest.fixture(autouse=True)
def _no_real_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(destinations, "_LOOKS", {})
    monkeypatch.setattr(destinations, "fixed_drives", list)
    monkeypatch.setattr(destinations, "removable_drives", list)


@pytest.fixture
def panel(vaults: Vaults, tmp_path: Path) -> Path:
    return _companion_profile(vaults, tmp_path)


@pytest.fixture
def cloud(tmp_path: Path) -> Path:
    """The real folder of a OneDrive; its name says nothing."""
    real = tmp_path.resolve() / "cloud"
    real.mkdir()
    return real


@pytest.fixture
def link(tmp_path: Path, cloud: Path) -> Path:
    shortcut = tmp_path.resolve() / "shortcut"
    _link(shortcut, cloud)
    return shortcut


@pytest.fixture
def variable(monkeypatch: pytest.MonkeyPatch, link: Path) -> Path:
    monkeypatch.setenv("OneDrive", str(link))
    return link


@pytest.fixture
def silent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[list[str]]:
    """OneDrive variables whose disk never answers; return what was asked of it."""
    released = threading.Event()
    asked: list[str] = []
    folders = {
        name: str(tmp_path.resolve() / "mute" / name)
        for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
    }
    for name, folder in folders.items():
        monkeypatch.setenv(name, folder)
    real = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        if str(self) in folders.values():
            asked.append(str(self))
            released.wait(_STUCK_SECONDS)
        return real(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(destinations, "_ONEDRIVE_RESOLVE_SECONDS", _SHORT_SECONDS, raising=False)
    yield asked
    released.set()


def _zips(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.glob("*.zip"))


def _local_zips(vaults: Vaults) -> list[str]:
    return _zips(local_backups_dir(profile_key(vaults.base)))


def _run_now(vaults: Vaults) -> runner_module.RunOutcome:
    (key,) = read_profiles()[0]
    return runner_module.run_backup(key, vaults.settings)


# Recognising it


def test_a_folder_behind_the_variable_is_reached_without_a_read_in_is_synced(
    cloud: Path, variable: Path
) -> None:
    folder = cloud / "Datacron Backups"

    assert not destinations.is_synced(folder)
    assert destinations.reaches_onedrive(folder)
    assert destinations.reaches_onedrive(variable / "x")
    assert destinations.onedrive_roots() == [variable, cloud]
    assert destinations.sent_online(folder) == "yes"
    assert destinations.account_root(folder) == cloud


def test_a_relative_or_network_variable_is_never_looked_at(tmp_path: Path) -> None:
    environ = {"OneDrive": "relative", "OneDriveConsumer": "//server/share"}

    assert destinations.onedrive_roots(environ) == []
    assert not destinations.reaches_onedrive(tmp_path.resolve(), environ)
    assert not destinations.reaches_onedrive(tmp_path.resolve() / "relative", environ)


def test_a_link_and_its_target_are_one_account(cloud: Path, link: Path) -> None:
    environ = {"OneDrive": str(link), "OneDriveConsumer": str(cloud)}

    assert [item.path for item in destinations.onedrive_accounts(environ)] == [cloud]
    found = destinations.resolve_destination("onedrive", environ=environ)
    assert found == cloud / "Datacron Backups"


def test_a_locked_onedrive_disk_raises_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = tmp_path.resolve() / "disk" / "OD"
    monkeypatch.setenv("OneDrive", str(locked))
    _lock_volume(monkeypatch, tmp_path.resolve() / "disk")
    folder = tmp_path.resolve() / "other"

    assert destinations.onedrive_roots() == [locked]
    assert not destinations.reaches_onedrive(folder)
    assert destinations.account_root(locked / "x") == locked


def test_a_silent_onedrive_disk_is_waited_for_once_and_says_nothing_of_its_path(
    tmp_path: Path, silent: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    started = time.monotonic()

    assert not destinations.reaches_onedrive(tmp_path.resolve() / "other")

    assert time.monotonic() - started < 3 * _SHORT_SECONDS
    assert len(silent) == 3
    assert "OneDriveCommercial" in caplog.text
    assert "mute" not in caplog.text


def test_a_silent_onedrive_disk_holds_neither_the_page_nor_the_usb_disks(
    vaults: Vaults,
    tmp_path: Path,
    panel: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    _configure(vaults, tmp_path / "plain")
    asked: list[str] = request.getfixturevalue("silent")
    stick = tmp_path.resolve() / "stick"
    stick.mkdir()
    pretend(monkeypatch, removable=[stick])

    _card(panel)
    emergency, waiting = destinations.disks_in_reach([], seconds=30.0)
    locked, _waiting = destinations.disks_in_reach((vaults.vault,), seconds=30.0)

    assert asked == []
    assert [(disk.root, disk.refused) for disk in emergency] == [(stick, "")]
    assert [disk.root for disk in locked] == [stick]
    assert not waiting


# datacron backup configure


@pytest.mark.parametrize("named", ["shortcut", "target", "link"])
def test_configure_needs_the_yes_for_a_onedrive_behind_a_link(
    vaults: Vaults, cloud: Path, variable: Path, named: str
) -> None:
    typed = {"shortcut": "onedrive", "target": cloud / "b", "link": variable / "b"}[named]

    refused = _configure(vaults, typed, "--yes", "--not-synced", expect=1)

    assert "--acknowledge-cleartext" in refused.output
    assert not backup_config_path().exists()

    _configure(vaults, typed, "--acknowledge-cleartext")

    assert (_profile().synced, _profile().cleartext_acknowledged) == (True, True)
    assert Path(_profile().destination).is_relative_to(cloud)


def test_a_folder_picked_from_the_list_asks_the_yes(
    vaults: Vaults, cloud: Path, variable: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    result = _invoke("backup", "configure", *_flags(vaults), expect=1, keys="1\nn\n")

    shown = translate("cli.backup.cleartext", path=str(cloud / "Datacron Backups"))
    assert shown in result.output
    assert not backup_config_path().exists()


def test_the_shortcut_is_synced_even_when_its_disk_cannot_say(
    vaults: Vaults, cloud: Path, variable: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(destinations, "onedrive_roots", lambda _environ=None: [], raising=False)

    _configure(vaults, "onedrive", "--yes", expect=1)

    assert not backup_config_path().exists()


def test_a_link_named_onedrive_is_synced(vaults: Vaults, tmp_path: Path, cloud: Path) -> None:
    named = tmp_path.resolve() / "OneDrive"
    _link(named, cloud)

    _configure(vaults, named, "--yes", "--not-synced", expect=1)
    _configure(vaults, named, "--acknowledge-cleartext")

    assert (_profile().synced, _profile().destination) == (True, str(cloud))


def test_a_link_named_like_a_drive_is_treated_as_that_name(
    vaults: Vaults, tmp_path: Path, cloud: Path
) -> None:
    named = tmp_path.resolve() / "Dropbox"
    _link(named, cloud)

    result = _configure(vaults, named, "--yes")

    assert translate("backup.notice.looks_online", path=str(cloud)) in result.output

    _configure(vaults, named, "--not-synced")
    assert (_profile().synced, _profile().declared_local) == (False, True)

    # A run again that keeps the stored folder keeps what was stored.
    _invoke("backup", "configure", "--yes", *_flags(vaults))
    assert (_profile().synced, _profile().declared_local) == (False, True)


def test_a_drive_name_reached_through_dots_is_still_judged(
    vaults: Vaults, tmp_path: Path, cloud: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _link(tmp_path.resolve() / "Dropbox", cloud)
    (tmp_path / "projects").mkdir()
    monkeypatch.chdir(tmp_path / "projects")

    result = _configure(vaults, Path("..", "Dropbox", "b"), "--yes")

    assert translate("backup.notice.looks_online", path=str(cloud / "b")) in result.output


def test_a_drive_name_left_through_dots_is_not_judged(vaults: Vaults, tmp_path: Path) -> None:
    (tmp_path / "OneDrive").mkdir()

    _configure(vaults, tmp_path / "OneDrive" / ".." / "plain", "--yes")

    assert (_profile().synced, _profile().declared_local) == (False, False)


@pytest.mark.parametrize("how", ["behind the variable", "typed link"])
def test_an_export_there_gives_its_notice(
    vaults: Vaults, tmp_path: Path, cloud: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    named = tmp_path.resolve() / ("shortcut" if how == "behind the variable" else "Dropbox")
    _link(named, cloud)
    if how == "behind the variable":
        monkeypatch.setenv("OneDrive", str(named))
        output = cloud / "copy.zip"
    else:
        output = named / "copy.zip"

    result = _invoke("export", output, *_flags(vaults))

    notice = translate("backup.notice.export_synced", path=str(cloud / "copy.zip"))
    assert notice in result.output


def test_an_export_from_inside_a_linked_drive_folder_gives_its_notice(
    vaults: Vaults, tmp_path: Path, cloud: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = tmp_path.resolve() / "Dropbox"
    _link(named, cloud)
    monkeypatch.chdir(named)
    # A shell names the folder it entered; chdir alone does not.
    monkeypatch.setenv("PWD", str(named))

    result = _invoke("export", "copy.zip", *_flags(vaults))

    notice = translate("backup.notice.export_synced", path=str(cloud / "copy.zip"))
    assert notice in result.output


def test_a_relative_path_starts_from_the_folder_the_shell_names(
    tmp_path: Path, cloud: Path, link: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")
    monkeypatch.chdir(cloud)
    typed = Path("copy.zip")
    followed = Path(os.getcwd()) / typed

    monkeypatch.setenv("PWD", str(link))
    assert destinations.typed_folder(typed) == link / typed
    assert destinations.typed_folder(cloud / typed) == cloud / typed

    stale, relative, missing = str(tmp_path.resolve()), os.path.relpath(link), str(link / "gone")
    for ignored in (stale, relative, missing, ""):
        monkeypatch.setenv("PWD", ignored)
        assert destinations.typed_folder(typed) == followed, ignored
    monkeypatch.delenv("PWD")
    assert destinations.typed_folder(typed) == followed

    def unreadable(_first: str, _second: str) -> bool:
        raise OSError

    monkeypatch.setenv("PWD", str(link))
    monkeypatch.setattr(os.path, "samefile", unreadable)
    assert destinations.typed_folder(typed) == followed


def test_windows_takes_no_folder_from_the_environment(
    cloud: Path, link: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(destinations, "_platform", lambda: "win32")
    monkeypatch.chdir(cloud)
    monkeypatch.setenv("PWD", str(link))

    assert destinations.typed_folder(Path("copy.zip")) == Path(os.getcwd()) / "copy.zip"


def test_an_export_that_leaves_a_drive_folder_through_dots_gives_no_notice(
    vaults: Vaults, tmp_path: Path
) -> None:
    (tmp_path / "OneDrive").mkdir()

    result = _invoke("export", tmp_path / "OneDrive" / ".." / "copy.zip", *_flags(vaults))

    target = str(tmp_path.resolve() / "copy.zip")
    assert translate("backup.notice.export_synced", path=target) not in result.output


# A restore typed from inside a folder


def _import_from(
    folder: Path,
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *words: str,
    expect: int = 0,
) -> str:
    """Restore to relative targets, typed by a shell that stands in ``folder``."""
    archive = tmp_path.resolve() / "copy.zip"
    _invoke("export", archive, *_flags(vaults))
    monkeypatch.chdir(folder)
    monkeypatch.setenv("PWD", str(folder))
    targets = ("--vault", "out", "--memory-vault", "out-memory")
    return _invoke("import", archive, *targets, *words, expect=expect).output


def test_a_restore_from_inside_a_linked_drive_folder_is_refused(
    vaults: Vaults, tmp_path: Path, cloud: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = tmp_path.resolve() / "Dropbox"
    _link(named, cloud)

    said = _import_from(named, vaults, tmp_path, monkeypatch, expect=1)

    assert translate("backup.error.target_online", path="out", online=str(named)) in said
    assert not list(cloud.iterdir())


def test_the_permission_restores_into_a_linked_drive_folder(
    vaults: Vaults, tmp_path: Path, cloud: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = tmp_path.resolve() / "Dropbox"
    _link(named, cloud)

    _import_from(named, vaults, tmp_path, monkeypatch, "--allow-online")

    assert (cloud / "out").is_dir()


def test_a_relative_target_in_an_ordinary_folder_is_taken(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ordinary = tmp_path.resolve() / "ordinary"
    ordinary.mkdir()

    _import_from(ordinary, vaults, tmp_path, monkeypatch)

    assert (ordinary / "out").is_dir()


# A backup set up before


def _set_up_before(
    vaults: Vaults, cloud: Path, link: Path, monkeypatch: pytest.MonkeyPatch, *words: str
) -> Path:
    folder = cloud / "Backups"
    _configure(vaults, folder, *words)
    assert not _profile().synced
    monkeypatch.setenv("OneDrive", str(link))
    return folder


@pytest.mark.parametrize("history", ["--with-history", "--without-history"])
@pytest.mark.parametrize("gone", [False, True], ids=["folder there", "folder gone"])
def test_a_folder_never_accepted_keeps_the_local_copy_and_receives_nothing(
    vaults: Vaults,
    cloud: Path,
    link: Path,
    monkeypatch: pytest.MonkeyPatch,
    history: str,
    gone: bool,
) -> None:
    folder = _set_up_before(vaults, cloud, link, monkeypatch, history)
    if gone:
        folder.rename(cloud / "away")

    with pytest.raises(BackupError) as caught:
        _run_now(vaults)

    assert caught.value.key == "backup.error.acknowledge_required"
    assert [notice.key for notice in caught.value.notices] == ["backup.notice.local_kept"]
    assert not _zips(folder)
    (kept,) = _local_zips(vaults)
    assert kept.endswith("-full.zip")
    assert (_profile().synced, _profile().last_error) == (
        True,
        "backup.error.acknowledge_required",
    )


def test_after_the_yes_the_next_archive_is_light(
    vaults: Vaults, cloud: Path, link: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _set_up_before(vaults, cloud, link, monkeypatch)
    with pytest.raises(BackupError):
        _run_now(vaults)

    _configure(vaults, folder, "--acknowledge-cleartext")
    _run_now(vaults)

    (sent,) = _zips(folder)
    assert sent.endswith("-light.zip")


def test_without_a_local_folder_the_refusal_comes_at_once(
    vaults: Vaults, cloud: Path, link: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _set_up_before(vaults, cloud, link, monkeypatch)
    monkeypatch.setattr(runner_module, "_local_folder", lambda _key, _sources: (None, []))
    monkeypatch.setattr(runner_module, "snapshot_vault", pytest.fail)

    with pytest.raises(BackupError) as caught:
        _run_now(vaults)

    assert caught.value.key == "backup.error.acknowledge_required"
    assert not _zips(folder)


def test_the_stored_refusal_does_not_advise_another_run() -> None:
    status = BackupStatus(
        "v", None, None, "backup.error.acknowledge_required", {"path": "X"}, None, late=False
    )

    said = describe_last_error(status, locale="en")

    assert said == translate("backup.error.acknowledge_required", locale="en", path="X")


# The panel


def test_the_panel_knows_the_folder_without_a_question(
    vaults: Vaults, cloud: Path, variable: Path, panel: Path
) -> None:
    review = _check(panel, cloud / "Backups")

    assert (review["question"], review["synced"]) == (False, True)


def test_the_panel_marks_the_onedrive_row_synced(
    vaults: Vaults, cloud: Path, variable: Path, panel: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(destination, "_platform", lambda: "win32")

    listed = asyncio.run(destination.list_backup_destinations(profile_path=panel))

    assert [(row["kind"], row["synced"]) for row in listed["rows"]] == [("onedrive", True)]


def test_back_up_now_answers_with_the_refusal_of_the_card(
    vaults: Vaults, cloud: Path, link: Path, panel: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _set_up_before(vaults, cloud, link, monkeypatch)

    refusal = _refused(lambda: _back_up(panel))

    assert (refusal.code, refusal.http_status) == ("acknowledge_required", 409)
    assert refusal.path == str(folder)
    (kept,) = _local_zips(vaults)
    local = local_backups_dir(profile_key(vaults.base)) / kept
    assert translate("backup.notice.local_kept", locale="en", path=str(local)) in str(refusal)
    assert not _zips(folder)
    assert _card(panel)["unaccepted"] is True
    assert _card(panel)["way_out"] == "accept"
    again = _refused(lambda: _back_up(panel))
    assert (again.code, again.path) == (refusal.code, refusal.path)


# The panel when its own notes are on a locked disk


@pytest.mark.parametrize("which", ["vault", "memory"])
@pytest.mark.parametrize("from_environment", [False, True], ids=["profile", "environment"])
def test_the_panel_still_reads_its_settings_with_its_notes_on_a_locked_disk(
    vaults: Vaults,
    tmp_path: Path,
    panel: Path,
    monkeypatch: pytest.MonkeyPatch,
    which: str,
    from_environment: bool,
) -> None:
    if from_environment:
        monkeypatch.setenv("DATACRON_VAULT_ROOT", str(vaults.vault))
        monkeypatch.setenv("DATACRON_MEMORY_ROOT", str(vaults.base))
        monkeypatch.setenv("DATACRON_WRITE_PATHS", str(vaults.base / "_memory"))
    # The panel reads the environment when it starts, before the disk locks.
    get_settings()
    locked = vaults.vault if which == "vault" else vaults.base
    _lock_volume(monkeypatch, locked)

    profile = read_companion_profile(panel).profile
    vault_root, settings = api._build_runtime_settings(profile)

    assert (vault_root, settings.memory_root) == (vaults.vault, vaults.base)
    assert locked in panel_restore._context(panel).current
    if not from_environment:
        expected = default_write_paths(vaults.vault, memory_root=vaults.base)
    elif which == "vault":
        expected = [vaults.base / "_memory"]
    else:
        # The only folder that was allowed cannot be judged: nothing else becomes writable.
        expected = []
    assert settings.write_paths == expected


def test_a_policy_on_write_folders_does_not_stop_the_panel_on_a_locked_disk(
    vaults: Vaults, tmp_path: Path, panel: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text(f"allowed_write_roots:\n  - '{tmp_path.resolve()}'\n", encoding="utf-8")
    monkeypatch.setenv("DATACRON_POLICY_FILE", str(policy))
    monkeypatch.setenv("DATACRON_RUNBOOK_VAULT", str(vaults.vault / "runbooks"))
    get_settings()
    _lock_volume(monkeypatch, vaults.vault)

    _vault, settings = api._build_runtime_settings(read_companion_profile(panel).profile)

    assert settings.write_paths == [vaults.base / "_memory"]
    assert settings.runbook_vault is None
    assert vaults.vault in panel_restore._context(panel).current
