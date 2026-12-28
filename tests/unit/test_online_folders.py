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
"""Folders sent to the internet: their names, what a restore refuses, what a backup asks."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

from datacron import cli_backup, setup_wizard
from datacron.backup import BackupError, destinations
from datacron.backup import restore as restoring
from datacron.backup.settings import (
    BackupProfile,
    backup_config_path,
    profile_key,
    update_profile,
)
from datacron.companion import api, destination
from datacron.companion import restore as panel_restore
from datacron.core.config import Settings
from datacron.i18n import t as translate

from .backup_vaults import Vaults, make_vaults
from .emergency_disks import pretend
from .test_backup_commands import (
    _configure,
    _flags,
    _invoke,
    _private_backup_settings,
    _profile,
    vaults,
)
from .test_backup_visibility import _companion_profile
from .test_companion_destination import _answered, _card, _check, _save
from .test_companion_restore import _link

__all__ = ["_private_backup_settings", "vaults"]

_NEW_NAMES = ["pCloud Drive", "iCloud Drive"]
_CLOUD_DEVICE = r"\Device\GoogleDriveFs\{0000}"
_DISK_DEVICE = r"\Device\HarddiskVolume3"
_WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="drive letters")


@pytest.fixture(autouse=True)
def _no_real_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(destinations, "_LOOKS", {})
    monkeypatch.setattr(destinations, "fixed_drives", list)
    monkeypatch.setattr(destinations, "removable_drives", list)


@pytest.fixture
def panel(vaults: Vaults, tmp_path: Path) -> Path:
    return _companion_profile(vaults, tmp_path)


@pytest.fixture
def archive(vaults: Vaults, tmp_path: Path) -> Path:
    made = tmp_path / "copy.zip"
    _invoke("export", made, *_flags(vaults))
    return made


def _terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)


def _looks_online(folder: Path) -> str:
    return translate("backup.notice.looks_online", path=str(folder.resolve()))


def _ordinary(folder: Path) -> str:
    return translate("cli.backup.treated_as_ordinary", path=str(folder.resolve()))


def _stored_text() -> str:
    return backup_config_path().read_text(encoding="utf-8")


# The names


@pytest.mark.parametrize("name", _NEW_NAMES)
def test_the_new_names_are_known_to_the_panel_and_not_to_the_runner(
    tmp_path: Path, name: str
) -> None:
    folder = tmp_path / name / "Datacron Backups"

    assert destinations.is_synced_for_panel(folder, environ={})
    assert not destinations.is_synced(folder, environ={})
    assert destinations.drive_by_name(folder) == tmp_path / name
    assert destinations.sent_online(folder) == "yes"


@pytest.mark.parametrize(
    "name", [*sorted(destinations.KNOWN_DRIVE_FOLDERS), "my drive", "mon drive", "OneDrive - A"]
)
def test_the_restore_and_the_names_agree(tmp_path: Path, name: str) -> None:
    folder = tmp_path / name / "mine"

    assert destinations.drive_by_name(folder) == tmp_path / name
    assert panel_restore._drive_of(folder) == tmp_path / name


@pytest.mark.parametrize("name", ["my drive", "mon drive"])
def test_a_name_only_a_restore_refuses_is_no_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")

    assert destinations.account_root(tmp_path / name) is None
    assert not destinations.is_synced_for_panel(tmp_path / name, environ={})


def test_the_wizard_takes_the_same_names_and_loses_none() -> None:
    before = {
        "dropbox",
        "google drive",
        "icloud drive",
        "iclouddrive",
        "kdrive",
        "nextcloud",
        "onedrive",
        "pcloud drive",
        "pclouddrive",
        "proton drive",
        "syncthing",
    }

    assert before <= setup_wizard._KNOWN_SYNC_PATH_PARTS
    added = setup_wizard._KNOWN_SYNC_PATH_PARTS - destinations.KNOWN_DRIVE_FOLDERS
    assert added == {"onedrive", "syncthing"}
    assert destinations.KNOWN_DRIVE_FOLDERS <= setup_wizard._KNOWN_SYNC_PATH_PARTS


def test_a_disk_named_like_a_drive_takes_an_emergency_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = tmp_path.resolve() / "Dropbox"
    disk.mkdir()
    pretend(monkeypatch, removable=[disk])

    found, _waiting = destinations.disks_in_reach([], seconds=30.0)

    assert [(item.root, item.refused) for item in found] == [(disk, "")]


# Letters that are no disk


def _letters(monkeypatch: pytest.MonkeyPatch, device: str | None, *, remote: bool = False) -> None:
    monkeypatch.setattr(destinations, "_platform", lambda: "win32")
    monkeypatch.setattr(destinations, "_query_device", lambda _letter: device)
    shared = [Path("P:\\")] if remote else []
    monkeypatch.setattr(destinations, "_drives_of_type", lambda _kind: shared)


@pytest.mark.parametrize(
    ("device", "remote", "refused"),
    [
        (_CLOUD_DEVICE, False, True),
        (r"\Device\CdRom0", False, True),
        (_DISK_DEVICE, False, False),
        (r"\Device\LanmanRedirector\;P:0\server\share", True, False),
        (r"\??\C:\folder", False, False),
        (None, False, False),
    ],
    ids=["cloud", "other device", "disk", "share", "substituted", "no device"],
)
def test_only_a_letter_with_an_unknown_device_is_unknown(
    monkeypatch: pytest.MonkeyPatch, device: str | None, remote: bool, refused: bool
) -> None:
    _letters(monkeypatch, device, remote=remote)

    found = destinations.unknown_drive(Path("P:/notes"))

    assert found == (Path("P:\\") if refused else None)


def test_no_letter_is_unknown_outside_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    _letters(monkeypatch, _CLOUD_DEVICE)
    monkeypatch.setattr(destinations, "_platform", lambda: "linux")

    assert destinations.unknown_drive(Path("P:/notes")) is None


def test_a_share_and_a_path_without_letter_are_not_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _letters(monkeypatch, _CLOUD_DEVICE)

    assert destinations.unknown_drive(Path("//server/share/notes")) is None
    assert destinations.unknown_drive(Path("/home/notes")) is None


# The import


def _refused(source: Path, vault: Path, memory: Path | None, **options: Any) -> BackupError:
    with pytest.raises(BackupError) as caught:
        restoring.import_archive(source, vault, memory, Settings(), **options)
    return caught.value


@pytest.mark.parametrize("dry_run", [False, True], ids=["restore", "dry run"])
@pytest.mark.parametrize("linked", [False, True], ids=["typed", "through a link"])
@pytest.mark.parametrize("which", ["vault", "memory"])
def test_an_online_target_is_refused_and_nothing_is_created(
    tmp_path: Path, archive: Path, which: str, linked: bool, dry_run: bool
) -> None:
    drive = tmp_path.resolve() / "pCloud Drive"
    drive.mkdir()
    shortcut = tmp_path.resolve() / "shortcut"
    if linked:
        _link(shortcut, drive)
    online = (shortcut if linked else drive) / "new"
    other = tmp_path.resolve() / "stays"
    vault, memory = (online, other) if which == "vault" else (other, online)

    error = _refused(archive, vault, memory, dry_run=dry_run)

    assert error.key == "backup.error.target_online"
    assert error.params == {"path": str(online), "online": str(drive)}
    assert list(drive.iterdir()) == []
    assert not other.exists()


@pytest.mark.parametrize("content", [None, b"not a zip"], ids=["missing", "damaged"])
def test_the_refusal_comes_before_the_archive_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes | None
) -> None:
    source = tmp_path / "copy.zip"
    if content is not None:
        source.write_bytes(content)
    monkeypatch.setattr(restoring, "verify_archive", pytest.fail)

    error = _refused(source, tmp_path / "Dropbox" / "new", None)

    assert error.key == "backup.error.target_online"


@pytest.mark.parametrize("name", ["Dropbox", "My Drive"])
def test_the_command_refuses_and_the_option_lifts_it(
    tmp_path: Path, archive: Path, name: str
) -> None:
    drive = tmp_path.resolve() / name
    drive.mkdir()
    target = drive / "docs"
    words = ["import", archive, "--vault", target, "--memory-vault", tmp_path / "memory"]

    refused = _invoke(*words, expect=1)

    said = translate("backup.error.target_online", online=str(drive))
    assert said in refused.output
    assert not target.exists()

    _invoke(*words, "--allow-online", "--dry-run")
    _invoke(*words, "--allow-online")

    assert target.is_dir()


def test_a_normal_folder_is_still_taken(tmp_path: Path, archive: Path) -> None:
    result = restoring.import_archive(archive, tmp_path / "docs", tmp_path / "memory", Settings())

    assert result.restored


@_WINDOWS_ONLY
def test_a_letter_that_is_no_disk_is_refused_and_the_option_lifts_it(
    tmp_path: Path, archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _letters(monkeypatch, _CLOUD_DEVICE)
    vault, memory = tmp_path.resolve() / "docs", tmp_path.resolve() / "memory"

    error = _refused(archive, vault, memory)

    assert error.key == "backup.error.target_unknown_drive"
    assert error.params["drive"] == f"{vault.drive.upper()}\\"
    assert not vault.exists()
    assert restoring.import_archive(
        archive, vault, memory, Settings(), dry_run=True, allow_online=True
    )


@_WINDOWS_ONLY
def test_a_letter_without_device_is_left_to_the_other_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _letters(monkeypatch, None)

    error = _refused(tmp_path / "missing.zip", tmp_path / "docs", None)

    assert error.key not in {
        "backup.error.target_online",
        "backup.error.target_unknown_drive",
    }


def test_the_panel_says_both_refusals_as_a_folder_to_change() -> None:
    assert {
        "backup.error.target_online",
        "backup.error.target_unknown_drive",
    } <= panel_restore._TARGET_REFUSALS


# Choosing where the backups go


def test_a_terminal_asks_the_same_yes_as_for_onedrive(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch)
    folder = tmp_path / "Dropbox"

    words = ["backup", "configure", "--destination", folder, *_flags(vaults)]
    _invoke(*words, expect=1, keys="n\n")
    assert not backup_config_path().exists()

    result = _invoke(*words, keys="y\n")

    profile = _profile()
    assert (profile.synced, profile.cleartext_acknowledged, profile.declared_local) == (
        True,
        True,
        False,
    )
    local = translate("cli.backup.light_destination", path="")
    assert local.split("{")[0][:20] in result.output
    assert _ordinary(folder) not in result.output


@pytest.mark.parametrize(
    ("terminal", "extra"), [(False, []), (True, ["--yes"])], ids=["no terminal", "--yes"]
)
def test_without_a_question_it_is_saved_as_before_and_warned(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal: bool,
    extra: list[str],
) -> None:
    if terminal:
        _terminal(monkeypatch)
    folder = tmp_path / "pCloud Drive"

    result = _configure(vaults, folder, *extra)

    assert _looks_online(folder) in result.output
    assert _ordinary(folder) not in result.output
    assert (_profile().synced, _profile().declared_local) == (False, False)
    assert "declared_local" not in _stored_text()


def test_not_synced_is_kept_for_that_folder_only(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "Dropbox"

    declared = _configure(vaults, folder, "--not-synced")

    assert _ordinary(folder) in declared.output
    assert _looks_online(folder) not in declared.output
    assert _profile().declared_local

    _terminal(monkeypatch)
    again = _configure(vaults, folder)

    assert _looks_online(folder) not in again.output
    assert (_profile().synced, _profile().declared_local) == (False, True)

    monkeypatch.setattr(cli_backup, "_interactive", lambda: False)
    other = tmp_path / "Nextcloud"
    moved = _configure(vaults, other)

    assert _looks_online(other) in moved.output
    assert not _profile().declared_local
    assert "declared_local" not in _stored_text()


@pytest.mark.parametrize("option", ["--acknowledge-cleartext", "--synced"])
def test_an_option_makes_it_synced_and_it_stays(
    vaults: Vaults, tmp_path: Path, option: str
) -> None:
    folder = tmp_path / "Dropbox"
    _configure(vaults, folder, "--not-synced")
    extra = [option] if option != "--synced" else [option, "--acknowledge-cleartext"]

    _configure(vaults, folder, *extra)

    assert (_profile().synced, _profile().declared_local) == (True, False)

    again = _configure(vaults, folder)

    assert _profile().synced
    assert _looks_online(folder) not in again.output


def test_an_export_into_an_online_drive_is_warned(vaults: Vaults, tmp_path: Path) -> None:
    folder = tmp_path / "Dropbox"
    folder.mkdir()
    made = folder.resolve() / "copy.zip"

    result = _invoke("export", made, *_flags(vaults))

    assert translate("backup.notice.export_synced", path=str(made)) in result.output


# The panel


def test_the_panel_asks_again_about_a_folder_declared_local(
    vaults: Vaults, tmp_path: Path, panel: Path
) -> None:
    folder = (tmp_path / "Dropbox").resolve()
    _configure(vaults, folder, "--not-synced")

    review = _check(panel, folder)

    assert (review["question"], review["uploads"], review["synced"]) == (True, False, False)
    assert not _card(panel)["unaccepted"]
    listed = asyncio.run(destination.list_backup_destinations(profile_path=panel))
    assert listed["current"]["synced"] is False
    _save(panel, review)
    assert (_profile().synced, _profile().declared_local) == (False, True)

    said_yes = _answered(panel, folder, uploads=True)
    _save(panel, said_yes, accept=True)

    assert (_profile().synced, _profile().declared_local) == (True, False)


def test_the_panel_takes_another_drive_folder_as_recognised(
    vaults: Vaults, tmp_path: Path, panel: Path
) -> None:
    _configure(vaults, tmp_path / "Dropbox", "--not-synced")

    review = _check(panel, tmp_path / "pCloud Drive")

    assert (review["question"], review["synced"]) == (False, True)


@pytest.mark.parametrize("declared", [False, True])
def test_a_folder_declared_local_is_shown_and_ejected_as_an_ordinary_one(
    vaults: Vaults,
    tmp_path: Path,
    panel: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared: bool,
) -> None:
    # Whether the folder is on another disk depends on the mounts of the system.
    monkeypatch.setattr(api, "on_other_disk", lambda _folder, _roots: True)
    folder = (tmp_path / "Dropbox").resolve()
    words = ["--not-synced"] if declared else []
    _configure(vaults, folder, *words)

    assert _card(panel)["destination"]["synced"] is not declared
    assert _card(panel)["unaccepted"] is not declared
    if declared:
        done = asyncio.run(api.run_companion_backup({}, profile_path=panel))
        assert done["eject"] is True


def test_the_declaration_never_applies_to_onedrive(
    vaults: Vaults, tmp_path: Path, panel: Path
) -> None:
    folder = (tmp_path / "OneDrive" / "Backups").resolve()
    _configure(vaults, folder, "--acknowledge-cleartext")

    def declare(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.declared_local = True
        current.synced = current.cleartext_acknowledged = False
        return current

    update_profile(profile_key(vaults.base), declare)

    assert destinations.counts_as_synced(folder, declared_local=True)
    assert _card(panel)["destination"]["synced"] is True
    listed = asyncio.run(destination.list_backup_destinations(profile_path=panel))
    assert listed["current"]["synced"] is True
    # The runner takes OneDrive for synced whatever is stored: nothing is left to accept.
    assert _card(panel)["unaccepted"] is False


# Where the system itself syncs


def _system_folder(tmp_path: Path) -> Path:
    return tmp_path.resolve() / "Library" / "CloudStorage" / "OneDrive-Personal"


def test_no_declaration_counts_where_the_system_syncs(tmp_path: Path) -> None:
    folder = _system_folder(tmp_path)

    assert not destinations.is_synced(folder, environ={})
    assert destinations.counts_as_synced(folder, declared_local=True, environ={})
    assert not destinations.counts_as_synced(tmp_path / "Dropbox", declared_local=True, environ={})


@pytest.mark.parametrize("terminal", [False, True], ids=["no terminal", "terminal"])
def test_not_synced_is_ignored_where_the_system_syncs(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, terminal: bool
) -> None:
    folder = _system_folder(tmp_path)
    words = ["backup", "configure", "--destination", folder, "--not-synced", *_flags(vaults)]

    if terminal:
        _terminal(monkeypatch)
        _invoke(*words, keys="y\n")
    else:
        refused = _invoke(*words, expect=1)
        assert "--acknowledge-cleartext" in refused.output
        assert not backup_config_path().exists()
        _invoke(*words, "--acknowledge-cleartext")

    assert (_profile().synced, _profile().declared_local) == (True, False)


def test_without_an_option_the_system_folder_is_saved_and_warned(
    vaults: Vaults, tmp_path: Path
) -> None:
    folder = _system_folder(tmp_path)

    result = _configure(vaults, folder)

    assert _looks_online(folder) in result.output
    assert (_profile().synced, _profile().declared_local) == (False, False)


def test_the_panel_ignores_a_declaration_where_the_system_syncs(
    vaults: Vaults, tmp_path: Path, panel: Path
) -> None:
    folder = _system_folder(tmp_path)
    _configure(vaults, folder)

    def declare(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.declared_local = True
        return current

    update_profile(profile_key(vaults.base), declare)

    review = _check(panel, folder)

    assert (review["question"], review["synced"]) == (False, True)


# The paths of a restore


def test_a_folder_that_a_onedrive_variable_reaches_by_a_link_is_known(
    tmp_path: Path, archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path.resolve() / "cloud"
    real.mkdir()
    link = tmp_path.resolve() / "shortcut"
    _link(link, real)
    monkeypatch.setenv("OneDriveCommercial", str(link))

    assert destinations.drive_by_name(real / "new") == real
    error = _refused(archive, real / "new", tmp_path / "memory")

    assert error.key == "backup.error.target_online"
    assert list(real.iterdir()) == []


def test_two_dots_are_judged_on_the_resolved_path(tmp_path: Path, archive: Path) -> None:
    base = tmp_path.resolve()
    (base / "Dropbox").mkdir()
    (base / "plain").mkdir()

    error = _refused(archive, base / "plain" / ".." / "Dropbox" / "new", base / "memory")
    result = restoring.import_archive(
        archive, base / "Dropbox" / ".." / "notes", base / "memory", Settings()
    )

    assert error.key == "backup.error.target_online"
    assert result.vault_root == base / "notes"


def test_a_relative_path_under_a_drive_is_refused(
    tmp_path: Path, archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = tmp_path.resolve() / "Dropbox"
    drive.mkdir()
    monkeypatch.chdir(drive)

    error = _refused(archive, Path("new"), None)

    assert error.params == {"path": "new", "online": str(drive)}


def test_the_home_of_a_typed_path_is_expanded(
    tmp_path: Path, archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path.resolve() / "Dropbox" / "me"
    home.mkdir(parents=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))

    error = _refused(archive, Path("~") / "new", None)

    assert error.params == {"path": str(home / "new"), "online": str(home.parent)}


@_WINDOWS_ONLY
def test_an_extended_prefix_does_not_hide_the_letter(
    tmp_path: Path, archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _letters(monkeypatch, _CLOUD_DEVICE)
    vault = tmp_path.resolve() / "docs"

    typed = Path(f"\\\\?\\{vault}")
    memory = Path(f"\\\\?\\{vault.parent / 'memory'}")

    error = _refused(archive, typed, memory, dry_run=True)

    assert error.key == "backup.error.target_unknown_drive"


# The texts


@pytest.mark.parametrize(
    "key",
    [
        "backup.error.target_online",
        "backup.error.target_unknown_drive",
        "backup.notice.looks_online",
        "cli.backup.allow_online_help",
        "cli.backup.synced_help",
        "cli.index.words_left",
        "companion.vaults.words_left",
    ],
)
def test_the_texts_exist_in_both_languages(key: str) -> None:
    params = {"online": "X", "drive": "X", "path": "X"}
    english = translate(key, locale="en", **params)
    french = translate(key, locale="fr", **params)

    assert english != key
    assert french not in (key, english)


def test_a_single_vault_also_refuses(tmp_path: Path) -> None:
    single = make_vaults(tmp_path / "one")
    source = tmp_path / "one.zip"
    _invoke("export", source, "--vault", single.vault)

    error = _refused(source, tmp_path / "Dropbox" / "new", None)

    assert error.key == "backup.error.target_online"
