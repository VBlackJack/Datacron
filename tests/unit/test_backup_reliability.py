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
"""A backup that says "done" can be relied on: what is missing is said, never rotated in."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import html
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import typer
from pydantic_settings import SettingsError
from typer.testing import CliRunner, Result

import datacron
from datacron import backup_health as backup_health_module
from datacron import cli_backup
from datacron.backup import BackupError, shell_quoted
from datacron.backup import archive as archive_module
from datacron.backup import destinations as destinations_module
from datacron.backup import runner as runner_module
from datacron.backup.layout import discover_sources
from datacron.backup.restore import import_archive
from datacron.backup.rotation import expired
from datacron.backup.runner import export_archive
from datacron.backup.schedule import backup_command, task_xml
from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    ArchiveRecord,
    BackupProfile,
    backup_config_path,
    hold_run_lock,
    profile_key,
    read_profiles,
)
from datacron.backup_health import configure_command, read_backup_health
from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.cli_backup import refuse_backup_run
from datacron.companion.api import get_companion_state
from datacron.config_contract import ENV_COMPANION_CONFIG
from datacron.core.config import (
    Settings,
    named_configuration_error_detail,
    reset_settings_cache,
    unresolved_home_setting,
)
from datacron.core.logger import configure_logging, shutdown_logging
from datacron.core.policy import ENV_POLICY_FILE
from datacron.doctor import build_support_bundle, run_doctor
from datacron.i18n import t as i18n_t

from .backup_vaults import Vaults, make_vaults
from .test_audit_20261221_companion import _profile as _page_profile

_USAGE_EXIT = 2
_INCOMPLETE_EXIT = 3
# Generous: the computer that runs the tests is often busy.
_PROCESS_TIMEOUT_SECONDS = 240


@pytest.fixture(autouse=True)
def _private_backup_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setattr(destinations_module, "fixed_drives", list)


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=True)
    made.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    made.write("_memory/alpha.md", "# Alpha\n\nsecond\n")
    return made


@pytest.fixture
def _quiet_busy_lock(caplog: pytest.LogCaptureFixture) -> None:
    """Keep the expected busy-lock warning off the captured stream.

    The log listener thread can write it after the command line runner closed it.
    """
    caplog.set_level(logging.ERROR, logger="datacron.core.durability")


@pytest.fixture
def _quiet_layout(caplog: pytest.LogCaptureFixture) -> None:
    """Keep the unreadable-vaults warning off the captured stream, for the same reason."""
    caplog.set_level(logging.ERROR, logger="datacron.backup.layout")


def _invoke(*arguments: object, expect: int = 0) -> Result:
    result = CliRunner().invoke(app, [str(argument) for argument in arguments])
    assert result.exit_code == expect, f"{result.output}\n{result.exception!r}"
    return result


def _flags(vaults: Vaults) -> list[object]:
    return ["--vault", vaults.vault, "--memory-vault", vaults.base]


def _configure(vaults: Vaults, destination: Path) -> None:
    _invoke("backup", "configure", "--destination", destination, *_flags(vaults))


def _profile() -> BackupProfile:
    (profile,) = read_profiles()[0].values()
    return profile


def _run(vaults: Vaults, moment: datetime, **options: Any) -> Any:
    (key,) = read_profiles()[0]
    settings = options.pop("settings", vaults.settings)
    return runner_module.run_backup(key, settings, now=moment, **options)


def _archives(folder: Path) -> set[str]:
    return {path.name for path in folder.glob("*.zip")}


def _day(number: int, hour: int = 12) -> datetime:
    return datetime(2026, 3, 1, hour, 30, tzinfo=UTC) + timedelta(days=number)


def _with_runbooks(vaults: Vaults) -> tuple[Settings, Path]:
    runbooks = vaults.vault / "books"
    runbooks.mkdir()
    (runbooks / "one.md").write_text("# One\n", encoding="utf-8")
    return vaults.settings.model_copy(update={"runbook_vault": runbooks}), runbooks


# Missing folders


def test_an_absent_documents_drive_refuses_the_run_and_keeps_the_archives(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    for number in range(3):
        _run(vaults, _day(number))
    before = _archives(destination)
    vaults.vault.rename(tmp_path / "unplugged")

    with pytest.raises(BackupError) as refused:
        _run(vaults, _day(40))

    assert refused.value.key == "backup.error.vault_missing"
    assert _archives(destination) == before
    assert _profile().last_error is not None


def _backup_check(vaults: Vaults) -> Any:
    report = run_doctor(vaults.vault, settings=vaults.settings, clients=[])
    (check,) = [item for item in report.checks if item.name == "backup"]
    return check


def _card_profile(vaults: Vaults, tmp_path: Path) -> Path:
    return _page_profile(
        tmp_path,
        vault_path=str(vaults.vault),
        memory_vault_path=str(vaults.base),
        ui_language="en",
    )


def _mounted(monkeypatch: pytest.MonkeyPatch, *folders: Path) -> None:
    """Make exactly ``folders`` answer as mount points."""
    points = {os.path.normcase(folder.resolve()) for folder in folders}
    monkeypatch.setattr(os.path, "ismount", lambda path: os.path.normcase(path) in points)


@pytest.mark.parametrize("lost_mount", [False, True], ids=["missing", "unmounted"])
def test_a_folder_the_last_complete_archive_held_makes_the_next_one_incomplete(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lost_mount: bool
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    drafts = vaults.vault / "_drafts"
    drafts.mkdir(exist_ok=True)
    (drafts / "note.md").write_text("# Draft\n", encoding="utf-8")
    _mounted(monkeypatch, drafts) if lost_mount else _mounted(monkeypatch)
    assert not _run(vaults, _day(0)).problems
    shutil.rmtree(drafts)
    if lost_mount:
        drafts.mkdir()
    _mounted(monkeypatch)

    result = _invoke("backup", "run", expect=_INCOMPLETE_EXIT)
    listed = json.loads(_invoke("backup", "list", "--json").output)

    assert "_drafts" in result.output
    assert sorted(row["complete"] for row in listed["archives"]) == [False, True]
    assert _profile().last_complete == _day(0).isoformat(timespec="seconds")
    _configure(vaults, destination)
    again = _invoke("backup", "run", expect=_INCOMPLETE_EXIT)
    assert "_drafts" in again.output


@pytest.mark.parametrize("mounted", [False, True], ids=["ordinary", "still-mounted"])
def test_an_emptied_folder_is_named_until_it_holds_files_again(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mounted: bool
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    drafts = vaults.vault / "_drafts"
    drafts.mkdir(exist_ok=True)
    for name in ("one.md", "two.md"):
        (drafts / name).write_text("# Draft\n", encoding="utf-8")
    _mounted(monkeypatch, *([drafts] if mounted else []))
    _run(vaults, _day(0))
    (drafts / "one.md").unlink()
    (drafts / "two.md").unlink()
    _run(vaults, _day(1))
    before = _archives(destination)

    emptied = json.loads(_invoke("backup", "run", "--json").output)
    (archive,) = _archives(destination) - before
    checked = _invoke("backup", "verify", destination / archive)
    listed = _invoke("backup", "list")
    check = _backup_check(vaults)
    bundle = json.dumps(build_support_bundle(vaults.vault, settings=vaults.settings, clients=[]))
    view = asyncio.run(get_companion_state(_card_profile(vaults, tmp_path)))["backup"]
    _configure(vaults, destination)
    kept = _invoke("backup", "list")

    sentence = "docs/_drafts has been empty since the archive of 2026-03-01 (2 file(s))."
    assert [n["message"] for n in emptied[0]["notices"]].count(sentence) == 1
    assert not emptied[0]["incomplete"]
    assert checked.output.count(sentence) == 1
    assert sentence in listed.output
    assert sentence in kept.output
    assert (check.status, check.summary.count(sentence)) == ("ok", 1)
    assert "_drafts" not in bundle
    assert view["emptied"] == [sentence]
    (drafts / "one.md").write_text("# Draft\n", encoding="utf-8")
    assert "is empty" not in _invoke("backup", "run").output
    assert "has been empty" not in _invoke("backup", "list").output


def test_an_emptied_folder_that_leaves_the_configuration_is_forgotten(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, books = _with_runbooks(vaults)
    monkeypatch.setenv("DATACRON_RUNBOOK_VAULT", str(books))
    reset_settings_cache()
    _configure(vaults, tmp_path / "backups")
    _run(vaults, _day(0), settings=settings)
    (books / "one.md").unlink()
    _run(vaults, _day(1), settings=settings)
    assert _profile().emptied
    monkeypatch.delenv("DATACRON_RUNBOOK_VAULT")
    reset_settings_cache()

    _configure(vaults, tmp_path / "backups")

    assert not _profile().emptied


@pytest.mark.parametrize("name", ["_memory", "_runbooks"])
def test_an_emptied_reserved_folder_makes_the_archive_incomplete(
    vaults: Vaults, tmp_path: Path, name: str
) -> None:
    _configure(vaults, tmp_path / "backups")
    folder = vaults.base / name
    folder.mkdir(exist_ok=True)
    (folder / "note.md").write_text("# Note\n", encoding="utf-8")
    _run(vaults, _day(0))
    for path in sorted(folder.rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()

    result = _invoke("backup", "run", expect=_INCOMPLETE_EXIT)

    assert f"memory/{name}" in result.output
    assert _profile().last_complete == _day(0).isoformat(timespec="seconds")


def test_an_emptied_memory_vault_is_still_refused(vaults: Vaults, tmp_path: Path) -> None:
    _configure(vaults, tmp_path / "backups")
    _run(vaults, _day(0))
    shutil.rmtree(vaults.base)
    vaults.base.mkdir()

    result = _invoke("backup", "run", expect=1)

    assert str(vaults.base) in result.output


def test_a_configured_runbook_folder_that_is_gone_is_reported(
    vaults: Vaults, tmp_path: Path
) -> None:
    settings, runbooks = _with_runbooks(vaults)
    _configure(vaults, tmp_path / "backups")
    shutil.rmtree(runbooks)

    outcome = _run(vaults, _day(0), settings=settings)

    assert [(p.path, p.reason) for p in outcome.problems] == [("books", "missing_folder")]


# Due rule


@pytest.mark.parametrize(
    ("last", "now", "interval", "due"),
    [
        (_day(0, 15), _day(1, 12), 24, True),
        (_day(0, 9), _day(0, 15), 24, False),
        (_day(30), _day(1), 24, True),
        (_day(30), _day(1), 6, True),
        (_day(0, 9), _day(0, 12), 6, False),
    ],
    ids=["afternoon-run", "same-day", "clock-back", "clock-back-hours", "hour-rule"],
)
def test_when_a_run_is_due(last: datetime, now: datetime, interval: int, due: bool) -> None:
    profile = BackupProfile(vault_root="v", memory_root=None, destination="d")
    profile.interval_hours = interval
    profile.last_success = last.isoformat()

    assert runner_module.is_due(profile, now) is due


# Rotation


def test_a_clock_once_far_ahead_does_not_delete_the_archive_just_written(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    for number in range(8):
        _run(vaults, datetime(2031, 1, 6, tzinfo=UTC) + timedelta(weeks=number))

    outcome = _run(vaults, _day(0))

    assert outcome.archives[-1].path.is_file()


def test_incomplete_archives_never_push_a_complete_one_out(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "backups"
    settings, runbooks = _with_runbooks(vaults)
    _configure(vaults, destination)
    complete = _run(vaults, _day(0), settings=settings).archives[-1].path
    shutil.rmtree(runbooks)

    for number in range(1, 40):
        _run(vaults, _day(number), settings=settings)

    assert complete.is_file()
    assert len(_archives(destination)) == 11


def test_a_destination_that_vanishes_before_rotation_keeps_its_catalog(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    _run(vaults, _day(0))
    real = runner_module._publish

    def publish_then_unplug(*args: Any, **kwargs: Any) -> Any:
        record = real(*args, **kwargs)
        destination.rename(tmp_path / "unplugged")
        return record

    monkeypatch.setattr(runner_module, "_publish", publish_then_unplug)
    with pytest.raises(BackupError, match=r"backup\.error\.destination_lost"):
        _run(vaults, _day(1))

    assert len(_profile().archives) == 2


# The locked phase


def test_the_locked_phase_does_not_open_unchanged_files_one_by_one(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(30):
        vaults.write(f"_memory/many/{number}.md", f"# {number}\n")
    held: list[bool] = [False]
    stats: list[str] = []
    real = os.stat

    def counted(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if held[0] and "many" in str(path):
            stats.append(str(path))
        return real(path, *args, **kwargs)

    def phase(name: str) -> None:
        held[0] = name == "locked"

    monkeypatch.setattr(os, "stat", counted)
    with archive_module.snapshot_vault(vaults.sources(), on_phase=phase):
        pass

    assert not stats


def test_a_locked_pass_over_budget_releases_the_writer_then_gives_up(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive_module, "LOCKED_BUDGET_SECONDS", -1.0)
    phases: list[str] = []

    def phase(name: str) -> None:
        phases.append(name)
        if name == "released":
            vaults.write("_memory/beta.md", f"# Beta\n\n{len(phases)}\n")

    with (
        pytest.raises(BackupError) as refused,
        archive_module.snapshot_vault(vaults.sources(), on_phase=phase),
    ):
        pass

    assert refused.value.key == "backup.error.vault_too_busy"
    assert phases.count("locked") == archive_module.LOCKED_ATTEMPTS


def test_a_single_slow_pass_is_retried(vaults: Vaults, monkeypatch: pytest.MonkeyPatch) -> None:
    budgets = iter([-1.0, 60.0])
    monkeypatch.setattr(archive_module, "LOCKED_BUDGET_SECONDS", next(budgets))

    def phase(name: str) -> None:
        if name == "released":
            monkeypatch.setattr(archive_module, "LOCKED_BUDGET_SECONDS", 60.0)

    with archive_module.snapshot_vault(vaults.sources(), on_phase=phase) as snapshot:
        assert ("memory", "_memory/alpha.md") in snapshot.files


# One odd file


def _unreadable(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    real = archive_module._stable_read

    def refusing(path: Path, *sink: Any) -> Any:
        if path.name == name:
            raise PermissionError(13, "locked", str(path))
        return real(path, *sink)

    monkeypatch.setattr(archive_module, "_stable_read", refusing)


def test_a_locked_file_is_listed_and_the_rest_is_archived(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vaults.write("_memory/held.md", "# Held\n")
    _unreadable(monkeypatch, "held.md")
    archive = tmp_path / "a.zip"

    result = _invoke("export", archive, *_flags(vaults), expect=_INCOMPLETE_EXIT)
    imported = _invoke(
        "import",
        archive,
        "--vault",
        tmp_path / "d",
        "--memory-vault",
        tmp_path / "m",
        expect=_INCOMPLETE_EXIT,
    )

    assert "_memory/held.md" in result.output
    assert "_memory/held.md" in imported.output
    assert (tmp_path / "m" / "_memory" / "alpha.md").is_file()
    with zipfile.ZipFile(archive) as opened:
        manifest = json.loads(opened.read("manifest.json"))
    assert manifest["incomplete"] is True
    assert manifest["problems"] == [
        {"role": "memory", "path": "_memory/held.md", "reason": "unreadable"}
    ]


@pytest.mark.parametrize("name", ["VAULT.yaml", "operations.jsonl"])
def test_an_unreadable_essential_file_fails_the_export(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _unreadable(monkeypatch, name)

    _invoke("export", tmp_path / "a.zip", *_flags(vaults), expect=1)

    assert not (tmp_path / "a.zip").exists()


def test_a_link_is_listed_and_not_followed(vaults: Vaults, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("elsewhere", encoding="utf-8")
    link = vaults.base / "_memory" / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(outside), str(link))
        else:
            raise

    result = _invoke("export", tmp_path / "a.zip", *_flags(vaults), expect=_INCOMPLETE_EXIT)

    assert "_memory/link" in result.output
    with zipfile.ZipFile(tmp_path / "a.zip") as opened:
        assert not [name for name in opened.namelist() if "secret" in name]


def test_a_journal_damaged_in_the_middle_is_archived_as_it_is(
    vaults: Vaults, tmp_path: Path
) -> None:
    journal = vaults.base / ".datacron" / "oplog" / "operations.jsonl"
    lines = journal.read_bytes().split(b"\n")
    damaged = b"\n".join([lines[0], b"{ damaged", *lines[1:]])
    journal.write_bytes(damaged)

    _invoke("export", tmp_path / "a.zip", *_flags(vaults), expect=_INCOMPLETE_EXIT)
    import_archive(tmp_path / "a.zip", tmp_path / "d", tmp_path / "m", Settings())

    assert (tmp_path / "m" / ".datacron" / "oplog" / "operations.jsonl").read_bytes() == damaged


def test_an_impossible_date_is_clamped(vaults: Vaults, tmp_path: Path) -> None:
    os.utime(vaults.base / "_memory" / "alpha.md", (0, 0))

    _invoke("export", tmp_path / "a.zip", *_flags(vaults))

    with zipfile.ZipFile(tmp_path / "a.zip") as opened:
        rows = json.loads(opened.read("manifest.json"))["files"]
    (row,) = [row for row in rows if row["path"] == "_memory/alpha.md"]
    assert datetime.fromtimestamp(row["mtime_ns"] / 1e9, UTC).year == 1980


def _held_apart(folder: Path, first: str, second: str) -> bool:
    """Probe whether the disk under ``folder`` keeps two names as two files."""
    folder.mkdir()
    for name in (first, second):
        (folder / name).write_text(name, encoding="utf-8")
    return len(list(folder.iterdir())) == 2


def test_names_a_casefold_would_confuse_are_both_archived(vaults: Vaults, tmp_path: Path) -> None:
    names = ("Stra\u00dfe.md", "Strasse.md")
    if not _held_apart(tmp_path / "probe", *names):
        pytest.skip("this disk holds the two names as one file, so no vault here has both")
    for name in names:
        (vaults.base / "_memory" / name).write_text(name, encoding="utf-8")

    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    import_archive(tmp_path / "a.zip", tmp_path / "d", tmp_path / "m", Settings())

    restored = {path.name for path in (tmp_path / "m" / "_memory").glob("Stra*")}
    assert restored == set(names)


def _merge_names(monkeypatch: pytest.MonkeyPatch, *paths: str) -> None:
    """Make the import staging folders blind to case and Unicode form for ``paths``.

    Only the names the test gives are folded: every other one, the configuration the
    import writes and renames for instance, must stay as it is on any disk.
    """
    given = {archive_module._folded(name) for path in paths for name in path.split("/")}
    real_open, real_mkdir, real_utime = Path.open, Path.mkdir, os.utime

    def merged(path: Path) -> Path:
        parts = path.parts
        for index, part in enumerate(parts):
            if part.startswith(".dc-import-"):
                inside = (
                    folded if (folded := archive_module._folded(name)) in given else name
                    for name in parts[index + 1 :]
                )
                return Path(*parts[: index + 1], *inside)
        return path

    def opened(path: Path, *args: Any, **kwargs: Any) -> Any:
        return real_open(merged(path), *args, **kwargs)

    def made(path: Path, *args: Any, **kwargs: Any) -> None:
        real_mkdir(merged(path), *args, **kwargs)

    def dated(path: Path, *args: Any, **kwargs: Any) -> None:
        real_utime(merged(Path(path)), *args, **kwargs)

    monkeypatch.setattr(os, "utime", dated)
    monkeypatch.setattr(Path, "open", opened)
    monkeypatch.setattr(Path, "mkdir", made)


def _archive_holding(vaults: Vaults, tmp_path: Path, *paths: str) -> Path:
    """Export the vault and add ``paths`` to the archive, as another disk would hold them."""
    archive = tmp_path / "base.zip"
    _invoke("export", archive, *_flags(vaults))
    for number, path in enumerate(paths):
        if path != "_memory/alpha.md":  # the vault holds that one already
            _add_entry(archive, tmp_path / f"{number}.zip", path, path.encode())
            archive = tmp_path / f"{number}.zip"
    return archive


def _new_targets(tmp_path: Path) -> list[object]:
    return ["--vault", tmp_path / "pc2" / "d", "--memory-vault", tmp_path / "pc2" / "m"]


@pytest.mark.parametrize(
    ("first", "second", "landed"),
    [
        ("_memory/alpha.md", "_memory/ALPHA.md", "_memory/ALPHA (2).md"),
        ("_memory/caf\u00e9.md", "_memory/cafe\u0301.md", "_memory/cafe\u0301 (2).md"),
        ("_memory/Stra\u00dfe.md", "_memory/Strasse.md", "_memory/Strasse (2).md"),
    ],
    ids=["case", "unicode-form", "full-case-folding"],
)
def test_names_the_disk_merges_are_both_restored_and_named(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
    second: str,
    landed: str,
) -> None:
    archive = _archive_holding(vaults, tmp_path, first, second)
    _merge_names(monkeypatch, first, second)

    result = _invoke("import", archive, *_new_targets(tmp_path), "--json")

    restored = json.loads(result.output)
    assert restored["renamed"] == [{"name": f"memory/{second}", "restored_as": f"memory/{landed}"}]
    kept = {path.read_bytes() for path in (tmp_path / "pc2" / "m" / "_memory").glob("*.md")}
    assert second.encode() in kept
    assert (b"# Alpha\n\nsecond\n" if first == "_memory/alpha.md" else first.encode()) in kept


def test_folders_the_disk_merges_stay_merged_and_are_named(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = ("_memory/proj/one.md", "_memory/PROJ/two.md")
    archive = _archive_holding(vaults, tmp_path, *paths)
    _merge_names(monkeypatch, *paths)

    result = _invoke("import", archive, *_new_targets(tmp_path))

    assert "memory/_memory/PROJ and memory/_memory/proj are one folder" in result.output
    folder = tmp_path / "pc2" / "m" / "_memory" / "proj"
    assert sorted(path.name for path in folder.iterdir()) == ["one.md", "two.md"]


def _add_entry(archive: Path, output: Path, path: str, content: bytes) -> None:
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(output, "w") as target:
        manifest = json.loads(source.read("manifest.json"))
        for info in source.infolist():
            if info.filename != "manifest.json":
                target.writestr(info, source.read(info))
        manifest["files"].append(
            {
                "role": "memory",
                "path": path,
                "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "mtime_ns": manifest["files"][0]["mtime_ns"],
            }
        )
        target.writestr(f"memory/{path}", content)
        target.writestr("manifest.json", json.dumps(manifest))


def test_a_name_the_disk_already_holds_gets_a_suffix(vaults: Vaults, tmp_path: Path) -> None:
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    _add_entry(tmp_path / "a.zip", tmp_path / "b.zip", "_memory/ALPHA.md", b"upper")

    result = import_archive(tmp_path / "b.zip", tmp_path / "d", tmp_path / "m", Settings())

    restored = {path.name: path.read_bytes() for path in (tmp_path / "m" / "_memory").iterdir()}
    assert b"upper" in restored.values()
    assert b"# Alpha\n\nsecond\n" in restored.values()
    if "alpha (2)" in " ".join(restored).casefold():  # a case-insensitive disk
        assert result.renamed == (("memory/_memory/ALPHA.md", "memory/_memory/ALPHA (2).md"),)


# Status


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("en", ("LATE", "last error", "The destination is not available", "to try again")),
        ("fr", ("EN RETARD", "dernière erreur", "La destination n'est pas", "pour réessayer")),
    ],
)
def test_list_says_late_and_shows_the_last_error(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    expected: tuple[str, ...],
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    _run(vaults, datetime.now(UTC) - timedelta(days=9))
    shutil.rmtree(destination)
    with pytest.raises(BackupError):
        _run(vaults, datetime.now(UTC))
    monkeypatch.setenv("DATACRON_LANG", language)

    text = _invoke("backup", "list").output
    (health,) = json.loads(_invoke("backup", "list", "--json").output)["vaults"]

    for part in (*expected, str(destination.resolve())):
        assert part in text
    assert "backup.error." not in text
    assert health["late"] is True
    assert health["last_error"] == "backup.error.destination_unavailable"
    assert health["last_error_at"]


@pytest.mark.parametrize("logging_started", [False, True])
@pytest.mark.usefixtures("_quiet_layout")
def test_a_run_refused_before_it_starts_is_recorded(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, logging_started: bool
) -> None:
    _configure(vaults, tmp_path / "backups")
    policy = tmp_path / "policy.yaml"
    policy.write_text("policy_version: nonsense\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()
    # Both ways in, whatever ran before: a process that already logs, and a fresh one.
    if logging_started:
        configure_logging()
    else:
        shutdown_logging()

    result = _invoke("backup", "run", expect=1)

    assert "enterprise policy cannot be used" in result.output
    assert "File operation failed" not in result.output
    assert _profile().last_error == "backup.error.configuration"
    assert _profile().last_error_at


def _fresh_process(*arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the command as the scheduler does, in a process that has read nothing yet."""
    environment = {**os.environ, "PYTHONPATH": str(Path(datacron.__file__).parents[1])}
    return subprocess.run(
        [sys.executable, "-m", "datacron.cli", *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**environment, "PYTHONIOENCODING": "utf-8", "COLUMNS": "200"},
        timeout=_PROCESS_TIMEOUT_SECONDS,
        check=False,
    )


def _break(cause: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the configuration unusable in one of the ways a computer can."""
    if cause == "policy":
        policy = tmp_path / "policy.yaml"
        policy.write_text("policy_version: nonsense\n", encoding="utf-8")
        monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    elif cause == "value":
        monkeypatch.setenv("DATACRON_MAX_RESULT_TOKENS", "plenty")
    elif cause == "home":
        # A "~name" folder nobody can resolve. Windows guesses it for a profile
        # folder named after its user, so the user is renamed too.
        monkeypatch.setenv("USERNAME", "datacron-nobody")
        monkeypatch.setenv("DATACRON_LOG_DIR", "~nobody-here/logs")
    elif cause == "list":
        monkeypatch.setenv("DATACRON_SESSION_CONTEXT_PATHS", "not json")
    else:
        occupied = tmp_path / "occupied"
        occupied.write_text("a file\n", encoding="utf-8")
        monkeypatch.setenv("DATACRON_LOG_DIR", str(occupied))


@pytest.mark.parametrize(
    ("cause", "reason"),
    [
        ("policy", "policy_version"),
        ("value", "DATACRON_MAX_RESULT_TOKENS: Input should be a valid integer"),
        ("list", "DATACRON_SESSION_CONTEXT_PATHS: "),
        ("home", "DATACRON_LOG_DIR starts with '~' and that home directory cannot be found"),
        ("logs", "occupied"),
    ],
)
def test_a_fresh_process_records_the_run_its_configuration_refuses(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cause: str,
    reason: str,
) -> None:
    _configure(vaults, tmp_path / "backups")
    _run(vaults, datetime.now(UTC) - timedelta(days=2))
    before = _profile()
    with monkeypatch.context() as broken:
        _break(cause, tmp_path, broken)
        result = _fresh_process("backup", "run", "--if-due")

    from datacron.backup.status import describe_last_error, status_of

    after = _profile()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert "configuration or enterprise policy cannot be used" in result.stderr
    # An unresolved home folder is kept as its own error, translated when shown.
    home = cause == "home"
    key = "backup.error.home_unresolved" if home else "backup.error.configuration"
    assert after.last_error == key
    said = describe_last_error(status_of(after, datetime.now(UTC)), locale="en")
    assert said is not None
    assert reason in said
    assert after.last_error_at
    assert (after.last_success, after.last_complete) == (before.last_success, before.last_complete)
    assert read_backup_health(vaults.base).state == "failed"
    # Read once the fault is gone: while it lasts, these commands are refused too.
    listed = _invoke("backup", "list").output
    assert "configuration or enterprise policy cannot be used" in listed
    (shown,) = json.loads(_invoke("backup", "list", "--json").output)["vaults"]
    assert set(shown["last_error_params"]) == ({"variable", "value"} if home else {"detail"})
    report = run_doctor(vaults.vault, settings=vaults.settings, clients=[])
    checked = next(check for check in report.checks if check.name == "backup")
    assert checked.details["last_error"] == key


@pytest.mark.parametrize(
    ("variable", "value", "wanted"),
    [
        (
            "DATACRON_TOOL_PROFILE",
            "nonsense",
            "DATACRON_TOOL_PROFILE must be one of ['essential', 'standard']",
        ),
        (
            "DATACRON_SESSION_CONTEXT_PATHS",
            "not json",
            "DATACRON_SESSION_CONTEXT_PATHS: error parsing value",
        ),
        (
            "DATACRON_SESSION_CONTEXT_PATHS",
            "[1, 2]",
            "DATACRON_SESSION_CONTEXT_PATHS: Input should be a valid string",
        ),
        (
            "DATACRON_SESSION_CONTEXT_SECTIONS",
            '{"a": 1, "b": 2}',
            "DATACRON_SESSION_CONTEXT_SECTIONS: Input should be a valid list",
        ),
    ],
)
def test_a_configuration_fault_names_its_variable_once_and_ends_once(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str, wanted: str
) -> None:
    monkeypatch.setenv("USERNAME", "datacron-nobody")
    monkeypatch.setenv(variable, value)
    reset_settings_cache()
    with pytest.raises((ValueError, RuntimeError, SettingsError)) as refused:
        Settings()

    detail = named_configuration_error_detail(refused.value)

    assert detail == wanted
    sentence = i18n_t("backup.error.configuration", locale="en", detail=detail)
    assert ".." not in sentence
    assert sentence.count(variable) == 1


@pytest.mark.parametrize(
    ("variable", "value", "path"),
    [
        ("DATACRON_LOG_DIR", "~nobody-here/logs", "~nobody-here/logs"),
        ("DATACRON_WRITE_PATHS", "~nobody-here/notes", "~nobody-here/notes"),
        ("DATACRON_WRITE_PATHS", "~nobody-here/a=b", "~nobody-here/a=b"),
        ("DATACRON_EXTRA_READ_VAULTS", "team=~nobody-here/notes", "~nobody-here/notes"),
        ("DATACRON_EXTRA_READ_VAULTS", "team= ~nobody-here/notes", "~nobody-here/notes"),
        ("DATACRON_EXTRA_READ_VAULTS", '{"team": " ~nobody-here/notes"}', "~nobody-here/notes"),
    ],
)
def test_an_unresolved_home_is_recorded_with_its_setting_in_the_readers_language(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
    path: str,
) -> None:
    _configure(vaults, tmp_path / "backups")
    monkeypatch.setenv("USERNAME", "datacron-nobody")
    monkeypatch.setenv(variable, value)
    reset_settings_cache()
    with pytest.raises(RuntimeError) as refused:
        Settings()

    with pytest.raises(typer.Exit):
        refuse_backup_run(refused.value)

    from datacron.backup.status import backup_status, describe_last_error

    monkeypatch.delenv(variable)
    status = backup_status(vaults.base)
    assert status is not None
    assert status.last_error == "backup.error.home_unresolved"
    assert status.last_error_params == {"variable": variable, "value": path}
    wanted = {
        "en": f"{variable} starts with '~' and that home directory cannot be found: {path}.",
        "fr": f"{variable} commence par '~' et ce dossier personnel est introuvable : {path}.",
    }
    for locale, sentence in wanted.items():
        said = describe_last_error(status, locale=locale)
        assert said is not None
        assert sentence in said
        assert said.count(variable) == 1
        assert ".." not in said


@pytest.mark.parametrize("value", ["~nobody-here/x", " ~nobody-here/x "])
def test_an_unresolved_home_in_the_policy_names_the_file_and_the_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text(f"allowed_write_roots:\n  - '{value}'\n", encoding="utf-8")
    monkeypatch.setenv("USERNAME", "datacron-nobody")
    monkeypatch.setenv("DATACRON_POLICY_FILE", str(policy))
    reset_settings_cache()
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as refused:
        Settings()

    detail = named_configuration_error_detail(refused.value)
    assert "policy.yaml" in detail
    assert "allowed_write_roots starts with '~'" in detail
    assert "~nobody-here/x" in detail


def test_backup_settings_under_an_unresolved_home_are_said_not_raised(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("USERNAME", "datacron-nobody")
    monkeypatch.setenv("DATACRON_BACKUP_CONFIG", "~nobody-here/backup.json")

    with pytest.raises(BackupError) as refused:
        read_profiles()
    assert refused.value.key == "backup.error.home_unresolved"
    with pytest.raises(typer.Exit):
        refuse_backup_run(ValueError("boom"))

    said = capsys.readouterr().err
    assert "DATACRON_BACKUP_CONFIG starts with '~'" in said
    assert "boom" in said


def test_a_later_run_with_nothing_due_forgets_a_refused_start(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "backups")
    _run(vaults, datetime.now(UTC))
    with monkeypatch.context() as broken:
        _break("value", tmp_path, broken)
        assert _fresh_process("backup", "run", "--if-due").returncode == 1
    assert _profile().last_error == "backup.error.configuration"

    _invoke("backup", "run", "--if-due")

    after = _profile()
    assert (after.last_error, after.last_error_params, after.last_error_at) == (None, {}, None)


def test_a_run_with_nothing_due_keeps_an_error_met_during_a_backup(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "backups")
    _run(vaults, datetime.now(UTC))
    (key,) = read_profiles()[0]
    runner_module.record_failure(key, datetime.now(UTC), ValueError("met while saving"))
    stored = _profile()

    _invoke("backup", "run", "--if-due")

    assert (
        _profile().last_error_params == stored.last_error_params == {"detail": "met while saving"}
    )


def test_a_refused_start_gives_back_the_error_a_backup_had_met(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "backups")
    _run(vaults, datetime.now(UTC))
    (key,) = read_profiles()[0]
    met = datetime.now(UTC) - timedelta(hours=1)
    runner_module.record_failure(key, met, ValueError("met while saving"))
    real = _profile()

    # Refused twice: the second refusal must not take the first for the real error.
    for _ in range(2):
        with monkeypatch.context() as broken:
            _break("value", tmp_path, broken)
            assert _fresh_process("backup", "run", "--if-due").returncode == 1
        assert _profile().last_error == "backup.error.configuration"
        assert "DATACRON_MAX_RESULT_TOKENS" in _profile().last_error_params["detail"]
    (shown,) = json.loads(_invoke("backup", "list", "--json").output)["vaults"]
    assert set(shown["last_error_params"]) == {"detail"}

    _invoke("backup", "run", "--if-due")

    after = _profile()
    assert (after.last_error, after.last_error_params, after.last_error_at) == (
        real.last_error,
        {"detail": "met while saving"},
        real.last_error_at,
    )


@pytest.mark.parametrize(
    "arguments", [("backup", "list"), ("backup", "run", "--help"), ("status",)]
)
def test_no_other_command_records_a_refused_run(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: tuple[str, ...]
) -> None:
    _configure(vaults, tmp_path / "backups")
    stored = backup_config_path().read_bytes()
    _break("value", tmp_path, monkeypatch)

    result = _fresh_process(*arguments)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Invalid Datacron configuration" in result.stderr
    assert backup_config_path().read_bytes() == stored


def test_a_refused_run_leaves_settings_it_cannot_read_and_says_so(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "backups")
    backup_config_path().write_bytes(b"{ not json")
    _break("value", tmp_path, monkeypatch)

    result = _fresh_process("backup", "run")

    assert result.returncode == 1, result.stdout + result.stderr
    assert str(backup_config_path()) in result.stderr
    assert "configuration or enterprise policy cannot be used" in result.stderr
    assert backup_config_path().read_bytes() == b"{ not json"


@pytest.mark.parametrize("given", [[], ["--not-synced", "--without-history"]])
def test_configure_again_keeps_what_is_not_given(
    vaults: Vaults, tmp_path: Path, given: list[str]
) -> None:
    destination = tmp_path / "cloud"
    base = ["backup", "configure", "--destination", destination, *_flags(vaults)]
    _invoke(
        *base, "--synced", "--with-history", "--acknowledge-cleartext", "--interval-hours", "12"
    )

    result = _invoke(*base, *given)

    profile = _profile()
    assert profile.interval_hours == 12
    assert (profile.synced, profile.with_history) == (not given, not given)
    assert "--interval-hours 12" in result.output
    assert ("--synced --with-history" in result.output) is not bool(given)


@pytest.mark.parametrize("root", ["vault", "base"])
def test_a_write_folder_that_is_a_vault_root_is_named_again(
    vaults: Vaults, tmp_path: Path, root: str
) -> None:
    folder = getattr(vaults, root)
    (vaults.vault / "handbook.md").write_text("# Handbook\n", encoding="utf-8")
    settings = vaults.settings.model_copy(
        update={"write_paths": [*vaults.settings.write_paths, folder]}
    )
    sources, _notices = discover_sources(vaults.vault, vaults.memory, settings)
    export_archive(tmp_path / "a.zip", sources, settings)
    docs, memory = (tmp_path / "pc2" / "d").resolve(), (tmp_path / "pc2" / "m").resolve()

    result = _invoke("import", tmp_path / "a.zip", "--vault", docs, "--memory-vault", memory)

    restored = docs if root == "vault" else memory
    assert str(restored) in result.output.split("DATACRON_WRITE_PATHS")[1].split()


def test_the_status_reads_only_the_settings(vaults: Vaults, tmp_path: Path) -> None:
    from datacron.backup.status import backup_status

    _configure(vaults, tmp_path / "backups")
    _run(vaults, _day(0))
    shutil.rmtree(vaults.base)
    shutil.rmtree(tmp_path / "backups")

    status = backup_status(vaults.base, now=_day(1))
    later = backup_status(vaults.base, now=_day(3))

    assert status is not None
    assert later is not None
    assert status.last_complete == _day(0).isoformat(timespec="seconds")
    assert (status.late, later.late) == (False, True)
    assert backup_status(tmp_path / "other") is None


@pytest.mark.usefixtures("_quiet_busy_lock")
def test_a_busy_run_has_its_own_exit_code_and_is_not_a_success(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "backups")
    (key,) = read_profiles()[0]

    with hold_run_lock(key):
        _invoke("backup", "run", expect=4)

    assert _profile().last_success is None


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_the_last_error_is_stored_as_a_key_and_rendered_for_the_reader(
    vaults: Vaults, tmp_path: Path, locale: str
) -> None:
    from datacron.backup.status import backup_status, describe_last_error
    from datacron.i18n import t

    destination = tmp_path / "backups"
    _configure(vaults, destination)
    shutil.rmtree(destination)
    with pytest.raises(BackupError):
        _run(vaults, _day(0))

    status = backup_status(vaults.base, now=_day(1))

    assert status is not None
    assert status.last_error == "backup.error.destination_unavailable"
    assert status.last_error_params["path"] == str(destination.resolve())
    expected = t(status.last_error, locale=locale, **status.last_error_params)
    sentence = describe_last_error(status, locale=locale)
    assert sentence == f"{expected} {t('backup.advice.run_again', locale=locale)}"


@pytest.mark.parametrize(
    ("stored", "key", "shown"),
    [
        ("backup.error.destination_unmarked {'path': 'E:/x'}", "destination_unmarked", "E:/x"),
        (
            "backup.error.destination_unmarked {'path': PosixPath('/x')}",
            "destination_unmarked",
            "?",
        ),
        ("[Errno 13] denied: 'E:/x'", "io", "denied"),
        ("backup.error.from_the_future", "from_the_future", "from_the_future"),
    ],
)
def test_an_error_stored_by_an_earlier_build_still_reads(stored: str, key: str, shown: str) -> None:
    from datacron.backup.status import describe_last_error, status_of

    profile = BackupProfile(vault_root="v", memory_root=None, destination="d", last_error=stored)

    status = status_of(profile, _day(0))
    sentence = describe_last_error(status, locale="fr")

    assert status.last_error == f"backup.error.{key}"
    assert sentence is not None
    assert shown in sentence


# The local copy and the destination


def _synced(vaults: Vaults, destination: Path) -> None:
    _invoke(
        "backup",
        "configure",
        "--destination",
        destination,
        "--synced",
        "--acknowledge-cleartext",
        *_flags(vaults),
    )


def test_an_absent_destination_neither_skips_nor_piles_up_local_copies(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "cloud"
    _synced(vaults, destination)
    shutil.rmtree(destination)

    for number in range(5):
        with pytest.raises(BackupError) as refused:
            _run(vaults, _day(number))

    assert refused.value.key == "backup.error.destination_unavailable"
    assert [record.kind for record in _profile().archives] == ["local"] * 3
    assert not destination.exists()


def test_a_destination_without_its_marker_receives_nothing(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    shutil.rmtree(destination)
    destination.mkdir()

    with pytest.raises(BackupError) as refused:
        _run(vaults, _day(0))

    assert refused.value.key == "backup.error.destination_unmarked"
    assert not list(destination.iterdir())
    _configure(vaults, destination)
    assert _run(vaults, _day(0)).status == "done"


def test_a_policy_without_the_local_folder_skips_the_local_copy(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = tmp_path / "policy.yaml"
    destination = tmp_path / "source" / "cloud"
    policy.write_text(
        f"policy_version: 1\nallowed_write_roots: ['{tmp_path / 'source'}']\n", encoding="utf-8"
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()
    _synced(vaults, destination)

    result = _invoke("backup", "run")

    assert "no complete local copy" in result.output
    assert [record.kind for record in _profile().archives] == ["destination"]


def test_a_stale_stored_runbook_folder_does_not_win(vaults: Vaults, tmp_path: Path) -> None:
    settings, _old = _with_runbooks(vaults)
    stored = vaults.vault / "books"
    new = vaults.vault / "new-books"
    new.mkdir()
    (new / "two.md").write_text("# Two\n", encoding="utf-8")

    sources, _notices = discover_sources(
        vaults.vault,
        vaults.memory,
        settings.model_copy(update={"runbook_vault": new}),
        stored_runbook_vault=stored,
    )

    assert sources.runbook_vault == new


# Untrusted archives


def _rewrite_manifest(archive: Path, output: Path, **changes: Any) -> None:
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(output, "w") as target:
        manifest = json.loads(source.read("manifest.json"))
        padding = changes.pop("padding", b"")
        for info in source.infolist():
            if info.filename != "manifest.json":
                target.writestr(info, source.read(info))
        manifest.update(changes)
        target.writestr(
            "manifest.json",
            json.dumps(manifest).encode() + padding,
            compress_type=zipfile.ZIP_DEFLATED,
        )


def test_a_manifest_that_unpacks_hugely_is_refused_before_it_is_read(
    vaults: Vaults, tmp_path: Path
) -> None:
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    _rewrite_manifest(tmp_path / "a.zip", tmp_path / "b.zip", padding=b" " * (8 * 1024**2))

    with pytest.raises(BackupError) as refused:
        import_archive(tmp_path / "b.zip", tmp_path / "d", tmp_path / "m", Settings())

    assert refused.value.key == "backup.error.too_large"


def test_control_characters_of_a_manifest_are_not_printed(vaults: Vaults, tmp_path: Path) -> None:
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    _rewrite_manifest(
        tmp_path / "a.zip", tmp_path / "b.zip", format_version=99, datacron_version="\x1b[2Jx"
    )

    result = _invoke("backup", "verify", tmp_path / "b.zip", expect=1)

    assert "\x1b" not in result.output
    assert "\\x1b" in result.output


# Another computer


@pytest.mark.parametrize("windows", [True, False])
def test_the_printed_setup_command_is_complete(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    monkeypatch.setattr(
        cli_backup, "shell_quoted", functools.partial(shell_quoted, windows=windows)
    )
    (vaults.vault / "inbox").mkdir()
    (vaults.vault / "inbox" / "a.md").write_text("a", encoding="utf-8")
    (vaults.vault / "books").mkdir()
    (vaults.vault / "books" / "b.md").write_text("b", encoding="utf-8")
    settings = vaults.settings.model_copy(
        update={
            "write_paths": [*vaults.settings.write_paths, vaults.vault / "inbox"],
            "runbook_vault": vaults.vault / "books",
        }
    )
    sources, _notices = discover_sources(vaults.vault, vaults.memory, settings)
    export_archive(tmp_path / "a.zip", sources, settings)
    docs, memory = (tmp_path / "pc2" / "d").resolve(), (tmp_path / "pc2" / "m").resolve()

    result = _invoke("import", tmp_path / "a.zip", "--vault", docs, "--memory-vault", memory)

    expected = (
        f'datacron setup --vault "{docs}" --memory-vault "{memory}" --enable-write '
        f'--runbook-vault "{docs / "books"}" --client all --scope user --yes'
    )
    assert expected in result.output
    assert str(docs / "inbox") in result.output.split("DATACRON_WRITE_PATHS")[1]


@pytest.mark.parametrize("include", [False, True])
def test_the_whole_documents_vault_on_request(
    vaults: Vaults, tmp_path: Path, include: bool
) -> None:
    (vaults.vault / "handbook.md").write_text("mine", encoding="utf-8")
    (vaults.vault / "sheets").mkdir()
    (vaults.vault / "sheets" / "data.bin").write_bytes(b"\x01" * (9 * 1024**2))
    (vaults.vault / ".git").mkdir()
    (vaults.vault / ".git" / "config").write_text("x", encoding="utf-8")
    options = ["--include-docs"] if include else []

    result = _invoke("export", tmp_path / "a.zip", *_flags(vaults), *options)
    import_archive(tmp_path / "a.zip", tmp_path / "d", tmp_path / "m", Settings())

    assert (tmp_path / "d" / "handbook.md").is_file() is include
    assert (tmp_path / "d" / "sheets" / "data.bin").is_file() is include
    assert (tmp_path / "d" / ".git").exists() is include
    assert ("--include-docs" in result.output) is not include


def test_a_failing_client_setup_after_a_restore_is_a_message(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(_plan: Any) -> Any:
        raise RuntimeError("datacron-mcp is missing")

    monkeypatch.setattr(cli_backup, "run_setup", broken)
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))

    result = _invoke(
        "import",
        tmp_path / "a.zip",
        "--vault",
        tmp_path / "d",
        "--memory-vault",
        tmp_path / "m",
        "--client",
        "cursor",
        expect=1,
    )

    assert "datacron-mcp is missing" in result.output
    assert "datacron setup --vault" in result.output
    assert (tmp_path / "m" / "_memory" / "alpha.md").is_file()


def test_an_invalid_policy_is_a_message(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    policy = tmp_path / "policy.yaml"
    policy.write_text("policy_version: nonsense\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()

    result = _invoke("import", tmp_path / "a.zip", "--vault", tmp_path / "d", expect=1)

    assert isinstance(result.exception, SystemExit)


@pytest.mark.parametrize("target", ["inside-memory", "inside-documents"])
def test_import_refuses_a_target_inside_a_live_vault(
    vaults: Vaults, tmp_path: Path, target: str
) -> None:
    _configure(vaults, tmp_path / "backups")
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    root = vaults.base if target == "inside-memory" else vaults.vault

    result = _invoke(
        "import",
        tmp_path / "a.zip",
        "--vault",
        root / "restored",
        "--memory-vault",
        tmp_path / "m",
        expect=1,
    )

    assert "inside a vault" in result.output
    assert not (root / "restored").exists()


# Scheduling


def test_removing_a_task_that_does_not_exist(
    vaults: Vaults, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_backup, "_platform", lambda: "win32")
    monkeypatch.setattr(cli_backup, "_SCHEDULE_RUNNER", lambda _arguments: (1, "not found"))

    assert "no scheduled task" in _invoke("backup", "schedule", "--remove").output


@pytest.mark.skipif(sys.platform != "win32", reason="pythonw.exe exists on Windows only")
def test_the_task_of_a_source_install_opens_no_console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pythonw.exe").write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))

    assert backup_command()[0] == str(tmp_path / "pythonw.exe")


# Leftovers, damaged files and refusals


def _age(path: Path, days: float) -> None:
    moment = datetime.now(UTC).timestamp() - days * 86400
    os.utime(path, (moment, moment))


def test_what_a_killed_run_left_is_removed_after_a_day(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temporary = tmp_path / "temp"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    archive = f"datacron-{'a' * 8}-20200101T000000Z-{'b' * 8}-full.zip"
    stale = [
        temporary / f"datacron-backup-{'a' * 32}",
        destination / f".{archive}.{'c' * 32}.partial",
    ]
    fresh = temporary / f"datacron-backup-{'b' * 32}"
    # Names a person could have chosen, a plain file, and one of ours holding a stranger.
    folders = [
        temporary / name
        for name in (
            "datacron-backup-20261201",
            "datacron-backup-personal",
            "datacron-backup-my_notes",
            f"datacron-backup-{'c' * 32}",
        )
    ]
    foreign = [*folders, temporary / f"datacron-backup-{'d' * 32}", destination / "notes.partial"]
    for folder in (stale[0], fresh, *folders):
        folder.mkdir()
    (stale[0] / "spool").write_bytes(b"half")
    (folders[-1] / "my-notes.md").write_text("x", encoding="utf-8")
    for file in (stale[1], *foreign[-2:]):
        file.write_bytes(b"half")
    for path in (*stale, *foreign):
        _age(path, 2)

    assert _run(vaults, datetime.now(UTC)).status == "done"

    assert not any(path.exists() for path in stale)
    assert all(path.exists() for path in (fresh, *foreign))


def test_an_import_removes_the_folder_an_earlier_one_left(vaults: Vaults, tmp_path: Path) -> None:
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    target = tmp_path / "pc2"
    target.mkdir()
    stale = target / ".dc-import-0123abcd"
    stale.mkdir()
    (stale / "note.md").write_text("x", encoding="utf-8")
    _age(stale, 2)

    import_archive(tmp_path / "a.zip", target / "d", target / "m", Settings())

    assert not stale.exists()


def test_configure_sets_unreadable_settings_aside(vaults: Vaults, tmp_path: Path) -> None:
    config = backup_config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes(b"{ not json")

    result = _invoke("backup", "configure", "--destination", tmp_path / "backups", *_flags(vaults))

    (aside,) = config.parent.glob(f"{config.name}.unreadable-*")
    assert aside.read_bytes() == b"{ not json"
    assert "set aside" in result.output
    assert _profile().destination


def test_a_last_record_without_its_newline_is_pending_and_said_so(
    vaults: Vaults, tmp_path: Path
) -> None:
    journal = vaults.base / ".datacron" / "oplog" / "operations.jsonl"
    data = journal.read_bytes()
    assert data.endswith(b"\n")
    journal.write_bytes(data[:-1])

    exported = _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    imported = _invoke(
        "import", tmp_path / "a.zip", "--vault", tmp_path / "d", "--memory-vault", tmp_path / "m"
    )

    with zipfile.ZipFile(tmp_path / "a.zip") as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["pending_operation"]
    assert manifest["journal_torn_tail"]
    assert "journal is incomplete" in exported.output
    assert "journal is incomplete" in imported.output


def test_backup_run_refuses_read_only_mode(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    result = _invoke("backup", "run", expect=1)

    assert "ead-only" in result.output
    assert not list(destination.glob("*.zip"))


def test_one_failing_vault_does_not_stop_the_others(vaults: Vaults, tmp_path: Path) -> None:
    other = tmp_path / "other"
    initialize_vault(other)
    (other / "_memory").mkdir(exist_ok=True)
    (other / "_memory" / "one.md").write_text("# One\n", encoding="utf-8")
    _invoke("backup", "configure", "--destination", tmp_path / "b1", "--vault", other)
    _configure(vaults, tmp_path / "b2")
    shutil.rmtree(tmp_path / "b1")

    result = _invoke("backup", "run", expect=1)

    assert "not available" in result.output
    assert list((tmp_path / "b2").glob("*.zip"))


def test_a_task_that_cannot_be_removed_is_an_error(
    vaults: Vaults, monkeypatch: pytest.MonkeyPatch
) -> None:
    def scheduler(arguments: list[str]) -> tuple[int, str]:
        return (0, "") if "/Query" in arguments else (1, "Access is denied")

    monkeypatch.setattr(cli_backup, "_platform", lambda: "win32")
    monkeypatch.setattr(cli_backup, "_SCHEDULE_RUNNER", scheduler)

    result = _invoke("backup", "schedule", "--remove", expect=1)

    assert "Access is denied" in result.output
    assert "could not be removed" in result.output


def test_the_task_definition_survives_spaces_and_ampersands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program = "C:\\Tools & Apps\\data cron\\datacron.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", program)

    definition = task_xml("07:05", "R&D\\me")

    command = definition.split("<Command>")[1].split("</Command>")[0]
    user = definition.split("<UserId>")[1].split("</UserId>")[0]
    assert "&amp;" in command
    assert "& " not in command
    assert html.unescape(command) == program
    assert html.unescape(user) == "R&D\\me"


# Listed, yet not found


def _refuse_names(monkeypatch: pytest.MonkeyPatch, function: str, name: str) -> None:
    """Make ``os.<function>`` answer "not found" for ``name``, as Windows does for some."""
    real = getattr(os, function)

    def missing(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(str(path)).name == name:
            raise FileNotFoundError(2, "not found", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, function, missing)


@pytest.mark.parametrize(
    ("function", "name", "relative", "options"),
    [
        ("stat", "ghost.md", "memory/_memory/ghost.md", []),
        ("scandir", "closed", "memory/_memory/closed", []),
        ("stat", "ghost.txt", "docs/ghost.txt", ["--include-docs"]),
    ],
)
def test_a_listed_entry_that_cannot_be_found_is_not_taken_for_deleted(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    function: str,
    name: str,
    relative: str,
    options: list[str],
) -> None:
    (vaults.base / "_memory" / "ghost.md").write_text("x", encoding="utf-8")
    (vaults.base / "_memory" / "closed").mkdir()
    (vaults.base / "_memory" / "closed" / "inside.md").write_text("x", encoding="utf-8")
    (vaults.vault / "ghost.txt").write_text("x", encoding="utf-8")
    _refuse_names(monkeypatch, function, name)

    result = _invoke(
        "export", tmp_path / "a.zip", *_flags(vaults), *options, expect=_INCOMPLETE_EXIT
    )

    assert relative in result.output


def test_a_file_really_deleted_meanwhile_says_nothing(vaults: Vaults, tmp_path: Path) -> None:
    ghost = vaults.base / "_memory" / "ghost.md"
    ghost.write_text("x", encoding="utf-8")
    sources, _notices = discover_sources(vaults.vault, vaults.memory, vaults.settings)

    def delete(phase: str) -> None:
        if phase == "locked":
            ghost.unlink()

    manifest, _more, _left = export_archive(
        tmp_path / "a.zip", sources, vaults.settings, on_phase=delete
    )

    assert not manifest.problems
    assert "_memory/ghost.md" not in {entry.path for entry in manifest.files}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows cannot open such a name")
def test_a_folder_whose_name_ends_with_a_dot_is_listed(vaults: Vaults, tmp_path: Path) -> None:
    odd = f"\\\\?\\{vaults.base / '_memory' / 'proj.'}"
    os.mkdir(odd)
    try:
        with open(f"{odd}\\note.md", "w", encoding="utf-8") as stream:
            stream.write("x")

        result = _invoke("export", tmp_path / "a.zip", *_flags(vaults), expect=_INCOMPLETE_EXIT)

        assert "memory/_memory/proj." in result.output
    finally:
        shutil.rmtree(odd)


# A printed command runs nothing


@pytest.mark.parametrize("windows", [True, False])
def test_the_printed_command_quotes_every_path_for_powershell(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    monkeypatch.setattr(
        cli_backup, "shell_quoted", functools.partial(shell_quoted, windows=windows)
    )
    books = vaults.vault / "it's $(calc) \u2019x"
    books.mkdir()
    (books / "b.md").write_text("b", encoding="utf-8")
    hidden = vaults.vault / "in\u202ebox"
    hidden.mkdir()
    (hidden / "a.md").write_text("a", encoding="utf-8")
    settings = vaults.settings.model_copy(
        update={"write_paths": [*vaults.settings.write_paths, hidden], "runbook_vault": books}
    )
    sources, _notices = discover_sources(vaults.vault, vaults.memory, settings)
    export_archive(tmp_path / "a.zip", sources, settings)
    docs, memory = (tmp_path / "pc2" / "d").resolve(), (tmp_path / "pc2" / "m").resolve()

    result = _invoke("import", tmp_path / "a.zip", "--vault", docs, "--memory-vault", memory)

    quoted = (
        f"'{docs}{os.sep}it''s $(calc) \u2019\u2019x'"
        if windows
        else shlex.quote(f"{docs}{os.sep}it's $(calc) \u2019x")
    )
    assert f"--runbook-vault {quoted}" in result.output
    assert "\u202e" not in result.output
    assert "in\\u202ebox" in result.output


# What a second data loss test found beyond silent loss


def test_the_whole_documents_of_a_dual_vault_include_its_own_managed_names(
    vaults: Vaults, tmp_path: Path
) -> None:
    for name in ("_memory", "_runbooks"):
        (vaults.vault / name).mkdir(exist_ok=True)
        (vaults.vault / name / "own.md").write_text("mine", encoding="utf-8")

    left = _invoke("export", tmp_path / "light.zip", *_flags(vaults), "--json")
    _invoke("export", tmp_path / "a.zip", *_flags(vaults), "--include-docs")
    import_archive(tmp_path / "a.zip", tmp_path / "d", tmp_path / "m", Settings())

    assert json.loads(left.output)["documents_left_out"] >= 2
    assert (tmp_path / "d" / "_memory" / "own.md").is_file()
    assert (tmp_path / "d" / "_runbooks" / "own.md").is_file()


@pytest.mark.parametrize(("ahead", "late"), [(0.5, False), (48.0, True)])
def test_a_reference_in_the_future_does_not_hide_lateness(ahead: float, late: bool) -> None:
    from datacron.backup.status import status_of

    reference = (_day(0) + timedelta(hours=ahead)).isoformat()
    profile = BackupProfile(
        vault_root="v", memory_root=None, destination="d", last_complete=reference
    )

    assert status_of(profile, _day(0)).late is late


def test_an_empty_mount_point_keeps_the_catalog(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    for number in range(3):
        _run(vaults, _day(number))
    before = [record.name for record in _profile().archives]
    shutil.rmtree(destination)
    destination.mkdir()
    (key,) = read_profiles()[0]

    with pytest.raises(BackupError) as refused:
        runner_module._rotate(key, destination, "destination", set())

    assert refused.value.key == "backup.error.destination_lost"

    assert [record.name for record in _profile().archives] == before


def test_a_folder_empty_from_the_start_is_not_a_loss(vaults: Vaults, tmp_path: Path) -> None:
    books = vaults.vault / "books"
    books.mkdir()
    settings = vaults.settings.model_copy(update={"runbook_vault": books})
    sources, _notices = discover_sources(vaults.vault, vaults.memory, settings)

    manifest, _more, _left = export_archive(tmp_path / "a.zip", sources, settings)

    assert not manifest.problems


def test_any_failure_of_one_vault_is_recorded_and_the_next_one_runs(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    initialize_vault(other)
    (other / "_memory").mkdir(exist_ok=True)
    (other / "_memory" / "one.md").write_text("# One\n", encoding="utf-8")
    _invoke("backup", "configure", "--destination", tmp_path / "b1", "--vault", other)
    _configure(vaults, tmp_path / "b2")

    def recursing(vault: Path, *args: Any, **kwargs: Any) -> Any:
        if vault == other.resolve():
            raise RecursionError("nested too deeply")
        return discover_sources(vault, *args, **kwargs)

    monkeypatch.setattr("datacron.backup.runner.discover_sources", recursing)

    result = _invoke("backup", "run", expect=1)

    assert "RecursionError" in result.output
    assert list((tmp_path / "b2").glob("*.zip"))
    errors = {p.last_error for p in read_profiles()[0].values()}
    assert errors == {None, "backup.error.unexpected"}


def test_days_of_retention_are_local_ones() -> None:
    # Early and late on one local day, which are two days in UTC away from Greenwich.
    records = [
        ArchiveRecord(
            name=f"{number}.zip",
            directory="d",
            size=1,
            created=datetime(2026, 11, 4, hour, 30).astimezone().astimezone(UTC).isoformat(),
            set_id=str(number),
            kind="destination",
            history=True,
            pending=False,
            sequence=number,
        )
        for number, hour in enumerate((0, 23))
    ]

    assert [record.name for record in expired(records, local=False)] == ["0.zip"]


def test_locked_attempts_pause_and_end_with_a_longer_one(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []
    monkeypatch.setattr(archive_module, "LOCKED_BUDGET_SECONDS", -1.0)
    monkeypatch.setattr("datacron.backup.archive.time.sleep", pauses.append)
    sources, _notices = discover_sources(vaults.vault, vaults.memory, vaults.settings)

    with pytest.raises(BackupError) as refused:
        export_archive(tmp_path / "a.zip", sources, vaults.settings)

    assert refused.value.params["seconds"] == -1.5
    assert pauses.count(archive_module.LOCKED_PAUSE_SECONDS) == 2
    assert archive_module.LOCKED_PAUSE_SECONDS >= 0.25


def test_one_large_file_is_left_as_soon_as_the_budget_is_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive_module, "_STREAM_ABOVE_BYTES", 0)
    monkeypatch.setattr(archive_module, "_CHUNK_BYTES", 4)
    large = tmp_path / "large.md"
    large.write_bytes(b"0123456789abcdef")
    calls: list[int] = []

    def spent() -> None:
        calls.append(1)
        if len(calls) > 1:
            raise TimeoutError

    with (tmp_path / "spool").open("x+b") as sink:
        with pytest.raises(TimeoutError):
            archive_module._stable_read(large, sink, spent)
        assert sink.tell() == 4


@pytest.mark.parametrize("damage", ["encrypted", "nested-journal", "long-line"])
def test_a_hostile_archive_is_refused_in_one_sentence(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    archive = tmp_path / "b.zip"
    if damage == "encrypted":
        data = bytearray((tmp_path / "a.zip").read_bytes())
        for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            data[data.rfind(signature) + offset] |= 1
        archive.write_bytes(bytes(data))
    else:
        journal = b"[" * 200_000 + b"\n"
        if damage == "long-line":
            monkeypatch.setattr(archive_module, "MAX_JOURNAL_LINE_BYTES", 8)
        _replace_journal(tmp_path / "a.zip", archive, journal)

    result = _invoke("backup", "verify", archive, expect=1)

    assert isinstance(result.exception, SystemExit)
    assert result.output.strip().count("\n") == 0


def _replace_journal(source: Path, output: Path, content: bytes) -> None:
    name = "memory/.datacron/oplog/operations.jsonl"
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(output, "w") as target:
        manifest = json.loads(original.read("manifest.json"))
        for row in manifest["files"]:
            if f"{row['role']}/{row['path']}" == name:
                row["size"] = len(content)
                row["sha256"] = hashlib.sha256(content).hexdigest()
        for info in original.infolist():
            if info.filename == name:
                target.writestr(info.filename, content)
            elif info.filename != "manifest.json":
                target.writestr(info, original.read(info))
        target.writestr("manifest.json", json.dumps(manifest))


def test_list_marks_an_archive_that_cannot_be_opened(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    _run(vaults, _day(0))
    (archive,) = destination.glob("*.zip")
    archive.write_bytes(b"\0" * archive.stat().st_size)

    assert "CANNOT BE OPENED" in _invoke("backup", "list").output


@pytest.mark.parametrize(
    ("language", "expected", "advice"),
    [
        ("en", "Nothing was changed", "delete"),
        ("fr", "Rien n'a \u00e9t\u00e9 modifi\u00e9", "supprim"),
    ],
)
def test_a_filled_target_is_named_and_no_deletion_is_advised(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    expected: str,
    advice: str,
) -> None:
    (vaults.vault / "_drafts").mkdir(exist_ok=True)
    (vaults.vault / "_drafts" / "draft.md").write_text("d", encoding="utf-8")
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    docs = (tmp_path / "pc2" / "d").resolve()
    # Real documents, unchanged since the archive, and a new memory target.
    shutil.copytree(vaults.vault / "_drafts", docs / "_drafts")
    monkeypatch.setenv("DATACRON_LANG", language)

    result = _invoke(
        "import",
        tmp_path / "a.zip",
        "--vault",
        docs,
        "--memory-vault",
        tmp_path / "pc2" / "m",
        expect=1,
    )

    assert str(docs) in result.output
    assert expected in result.output
    assert advice not in result.output.casefold()
    assert (docs / "_drafts" / "draft.md").is_file()


@pytest.mark.parametrize(
    ("language", "message"), [("en", "cannot exceed 8760 hours"), ("fr", "8760 heures")]
)
def test_an_interval_above_one_year_is_refused(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    message: str,
) -> None:
    monkeypatch.setenv("DATACRON_LANG", language)

    result = _invoke(
        "backup",
        "configure",
        "--destination",
        tmp_path / "backups",
        *_flags(vaults),
        "--interval-hours",
        "99999999999",
        expect=1,
    )

    assert message in result.output
    assert not read_profiles()[0]


def test_a_huge_interval_already_stored_is_read_as_the_maximum() -> None:
    from datacron.backup.status import status_of

    profile = BackupProfile(
        vault_root="v",
        memory_root=None,
        destination="d",
        interval_hours=99_999_999_999,
        last_success=_day(0).isoformat(),
        last_complete=_day(0).isoformat(),
    )

    assert status_of(profile, _day(700)).late is False
    assert status_of(profile, _day(800)).late is True
    assert runner_module.is_due(profile, _day(300)) is False
    assert runner_module.is_due(profile, _day(400)) is True


# The last pass


@pytest.mark.parametrize("gone", ["marker", "folder"])
def test_a_destination_lost_after_the_publication_fails_the_run(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    _run(vaults, _day(0))
    real = runner_module._publish

    def publish(*args: Any, **kwargs: Any) -> Any:
        record = real(*args, **kwargs)
        if gone == "folder":
            shutil.rmtree(destination)
        else:
            (destination / destinations_module.MARKER_NAME).unlink()
        return record

    monkeypatch.setattr(runner_module, "_publish", publish)

    result = _invoke("backup", "run", expect=1)

    assert "went away" in result.output
    assert _profile().last_error == "backup.error.destination_lost"
    assert len(_profile().archives) == 2


@pytest.mark.parametrize("windows", [True, False])
def test_the_card_command_quotes_every_single_quote_of_powershell(
    monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    monkeypatch.setattr(
        backup_health_module, "shell_quoted", functools.partial(shell_quoted, windows=windows)
    )

    # Alone, the curly quote is read as itself between double quotes.
    alone = configure_command("C:\\it\u2019s", None)
    # A name that double quotes would rewrite takes the form of the system.
    command = configure_command("C:\\it\u2019s $x", None)

    assert alone == 'datacron backup configure --vault "C:\\it\u2019s"'
    quoted = "'C:\\it\u2019\u2019s $x'" if windows else "'C:\\it\u2019s $x'"
    assert command == f"datacron backup configure --vault {quoted}"


def test_no_command_holds_a_folder_name_that_cannot_be_shown(
    vaults: Vaults, tmp_path: Path
) -> None:
    assert configure_command(tmp_path / "in\u202ebox", None) is None
    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    docs, memory = tmp_path / "pc2" / "d\u202e", tmp_path / "pc2" / "m"

    result = _invoke("import", tmp_path / "a.zip", "--vault", docs, "--memory-vault", memory)

    assert "invisible character" in result.output
    assert "datacron setup --vault" not in result.output


@pytest.mark.usefixtures("_quiet_busy_lock")
def test_an_export_waits_for_no_run_and_says_it_did_nothing(vaults: Vaults, tmp_path: Path) -> None:
    with hold_run_lock(profile_key(vaults.base)):
        result = _invoke("export", tmp_path / "a.zip", *_flags(vaults), expect=4)

    assert "Nothing was done" in result.output
    assert not (tmp_path / "a.zip").exists()


def test_configure_again_still_reports_a_mount_lost_since(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, books = _with_runbooks(vaults)
    monkeypatch.setenv("DATACRON_RUNBOOK_VAULT", str(books))
    reset_settings_cache()
    _configure(vaults, tmp_path / "backups")
    _mounted(monkeypatch, books)
    _run(vaults, _day(0), settings=settings)
    (books / "one.md").unlink()
    _mounted(monkeypatch)

    _configure(vaults, tmp_path / "backups")
    outcome = _run(vaults, _day(1), settings=settings)

    assert [problem.reason for problem in outcome.problems] == ["empty_folder"]


def test_configure_again_names_the_folder_it_no_longer_expects(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, books = _with_runbooks(vaults)
    monkeypatch.setenv("DATACRON_RUNBOOK_VAULT", str(books))
    reset_settings_cache()
    _configure(vaults, tmp_path / "backups")
    _run(vaults, _day(0), settings=settings)
    monkeypatch.delenv("DATACRON_RUNBOOK_VAULT")
    reset_settings_cache()

    result = _invoke("backup", "configure", "--destination", tmp_path / "backups", *_flags(vaults))

    assert str(books.resolve()) in result.output
    assert str(books.resolve()) not in _profile().held_folders
    assert _profile().held_folders


@pytest.mark.skipif(sys.platform != "win32", reason="Windows cannot open such a name")
@pytest.mark.parametrize("end", [".", " "])
def test_a_dotted_folder_beside_an_empty_one_is_listed(
    vaults: Vaults, tmp_path: Path, end: str
) -> None:
    (vaults.base / "_memory" / "proj").mkdir()
    odd = f"\\\\?\\{vaults.base / '_memory' / 'proj'}{end}"
    os.mkdir(odd)
    try:
        with open(f"{odd}\\note.md", "w", encoding="utf-8") as stream:
            stream.write("x")

        result = _invoke("export", tmp_path / "a.zip", *_flags(vaults), expect=_INCOMPLETE_EXIT)

        assert f"memory/_memory/proj{end}" in result.output
    finally:
        shutil.rmtree(odd)


# The regular backup follows the memory vault

_MOVED = "still saves"


def _other_memory(tmp_path: Path) -> Path:
    memory = (tmp_path / "memory2").resolve()
    initialize_vault(memory)
    (memory / "_memory").mkdir(exist_ok=True)
    return memory


def _declare(monkeypatch: pytest.MonkeyPatch, vaults: Vaults, memory: Path) -> None:
    """Make the environment name ``memory`` as the memory vault of the documents vault."""
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(vaults.vault))
    monkeypatch.setenv("DATACRON_MEMORY_ROOT", str(memory))
    reset_settings_cache()


def test_doctor_and_the_card_say_the_backup_saves_another_memory_vault(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "backups")
    memory = _other_memory(tmp_path)
    _client_file(vaults, ".mcp.json", "mcpServers", memory)
    settings = vaults.settings.model_copy(update={"memory_root": memory})

    report = run_doctor(vaults.vault, settings=settings, clients=[])
    (check,) = [item for item in report.checks if item.name == "backup"]
    (bundled,) = [
        item
        for item in build_support_bundle(vaults.vault, settings=settings, clients=[])["doctor"][
            "checks"
        ]
        if item["name"] == "backup"
    ]
    profile = _page_profile(
        tmp_path,
        vault_path=str(vaults.vault),
        memory_vault_path=str(memory),
        ui_language="en",
    )
    card = asyncio.run(get_companion_state(profile))["backup"]

    assert check.status == "warn"
    assert _MOVED in check.summary
    assert str(vaults.base) in check.summary
    assert str(memory) in (check.remediation or "")
    assert str(vaults.base) not in json.dumps(bundled)
    assert str(memory) not in json.dumps(bundled)
    assert card["state"] == "moved"
    assert card["old"] == str(vaults.base)
    assert str(memory) in card["command"]


def test_a_run_for_a_memory_vault_no_longer_in_use_is_not_a_success(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "backups")
    _invoke("backup", "run")
    memory = _other_memory(tmp_path)
    _declare(monkeypatch, vaults, memory)

    result = _invoke("backup", "run", expect=_INCOMPLETE_EXIT)
    (row,) = json.loads(_invoke("backup", "run", "--json", expect=_INCOMPLETE_EXIT).stdout)

    assert _MOVED in result.output
    assert row["memory_vault_changed"] == str(memory)
    assert row["archives"]


def test_configure_for_the_same_documents_vault_replaces_the_former_backup(
    tmp_path: Path,
) -> None:
    vaults = make_vaults(tmp_path / "single")
    vaults.write("_memory/alpha.md", "# Alpha\n")
    destination = tmp_path / "backups"
    _invoke(
        "backup", "configure", "--destination", destination, "--interval-hours", "48",
        "--vault", vaults.vault,
    )  # fmt: skip
    _invoke("backup", "run")
    kept = _archives(destination)
    memory = _other_memory(tmp_path)
    _client_file(vaults, ".mcp.json", "mcpServers", memory)

    result = _invoke("backup", "configure", "--vault", vaults.vault, "--memory-vault", memory)
    profile = _profile()

    assert profile.memory_root == str(memory)
    assert profile.destination == str(destination.resolve())
    assert profile.interval_hours == 48
    assert profile.archives == []
    assert profile.last_complete is None
    assert "archives already written are kept" in result.output
    assert "old archives are no longer deleted automatically" in result.output
    assert all(name in result.output for name in kept)
    assert _archives(destination) == kept


def test_remove_forgets_a_backup_and_keeps_its_archives(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    _invoke("backup", "run")
    kept = _archives(destination)

    _invoke("backup", "configure", "--remove", expect=_USAGE_EXIT)
    _invoke(
        "backup", "configure", "--remove", "--destination", destination, *_flags(vaults),
        expect=_USAGE_EXIT,
    )  # fmt: skip
    refused = _invoke(
        "backup", "configure", "--remove", "--vault", vaults.vault, expect=_USAGE_EXIT
    )
    result = _invoke("backup", "configure", "--remove", *_flags(vaults))

    assert "nothing was removed" in refused.output
    assert read_profiles()[0] == {}
    assert all(name in result.output for name in kept)
    assert _archives(destination) == kept


@pytest.mark.parametrize("command", ["setup", "migrate-memory"])
def test_the_commands_that_move_the_memory_say_the_backup_did_not_follow(
    tmp_path: Path, command: str
) -> None:
    single = make_vaults(tmp_path / "source")
    single.write("_memory/alpha.md", "# Alpha\n")
    _invoke("backup", "configure", "--destination", tmp_path / "backups", "--vault", single.vault)
    before = backup_config_path().read_bytes()
    memory = tmp_path / "memory2"
    _client_file(single, ".mcp.json", "mcpServers", memory)
    extra: list[object] = ["--yes"] if command == "setup" else []

    result = _invoke(
        command, "--vault", single.vault, "--memory-vault", memory, "--client", "none", *extra
    )

    assert _MOVED in result.output
    assert "datacron backup configure" in result.output
    assert backup_config_path().read_bytes() == before


def test_verify_in_json_exits_like_the_plain_form(vaults: Vaults, tmp_path: Path) -> None:
    (vaults.base / "_memory" / "gone").mkdir()
    (vaults.base / ".datacron" / "migration-tombstone-1" / "_memory").mkdir(parents=True)
    (vaults.base / ".datacron" / "migration-tombstone-1" / "_memory" / "a.md").write_text(
        "# A\n", encoding="utf-8"
    )
    archive = tmp_path / "a.zip"
    _invoke("export", archive, *_flags(vaults), expect=_INCOMPLETE_EXIT)

    _invoke("backup", "verify", archive, expect=_INCOMPLETE_EXIT)
    result = _invoke("backup", "verify", archive, "--json", expect=_INCOMPLETE_EXIT)

    assert json.loads(result.stdout)["incomplete"] is True


def test_notes_left_by_a_migration_are_reported_in_both_sidecars(
    vaults: Vaults, tmp_path: Path
) -> None:
    for root in (vaults.vault, vaults.base):
        left = root / ".datacron" / "migration-tombstone-1" / "_memory"
        left.mkdir(parents=True)
        (left / "a.md").write_text("# A\n", encoding="utf-8")
    empty = vaults.base / ".datacron" / "migration-tombstone-2"
    empty.mkdir()

    manifest, _notices, _left = export_archive(
        tmp_path / "a.zip", vaults.sources(), vaults.settings
    )

    assert sorted((item.role, item.path, item.reason) for item in manifest.problems) == [
        ("docs", ".datacron/migration-tombstone-1", "left_by_migration"),
        ("memory", ".datacron/migration-tombstone-1", "left_by_migration"),
    ]


# A former memory vault is replaced only when nothing declares it any more


def _client_file(vaults: Vaults, relative: str, key: str, memory: Path) -> None:
    """Write a project-scoped client entry of the documents vault."""
    env = {"DATACRON_VAULT_ROOT": str(vaults.vault), "DATACRON_MEMORY_ROOT": str(memory)}
    config = vaults.vault / relative
    config.parent.mkdir(parents=True, exist_ok=True)
    entry = {"command": "datacron-mcp", "env": env}
    config.write_text(json.dumps({key: {"datacron": entry}}), encoding="utf-8")


def _damaged_client_file(vaults: Vaults) -> None:
    config = vaults.vault / ".vscode" / "mcp.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("{ damaged", encoding="utf-8")


def _state_for(vaults: Vaults, memory: Path) -> str:
    settings = vaults.settings.model_copy(update={"memory_root": memory})
    report = run_doctor(vaults.vault, settings=settings, clients=[])
    (check,) = [item for item in report.checks if item.name == "backup"]
    return str(check.details["state"])


def test_a_damaged_client_file_stops_no_backup_and_moves_nothing(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    memory = _other_memory(tmp_path)
    _client_file(vaults, ".mcp.json", "mcpServers", memory)
    _damaged_client_file(vaults)

    result = _invoke("backup", "run")

    assert _MOVED not in result.output
    assert _archives(destination)
    assert _profile().last_complete is not None
    assert read_backup_health(memory, vaults.vault).state == "none"


def test_a_failing_memory_check_stops_no_backup(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_arguments: object, **_options: object) -> None:
        raise RuntimeError("unexpected")

    destination = tmp_path / "backups"
    _configure(vaults, destination)
    monkeypatch.setattr(cli_backup, "memories_that_replaced", broken)

    _invoke("backup", "run")

    assert _archives(destination)
    assert _profile().last_complete is not None


def test_two_clients_on_two_memory_vaults_keep_two_backups(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "backups"
    memory = _other_memory(tmp_path)
    _client_file(vaults, ".mcp.json", "mcpServers", vaults.base)
    _client_file(vaults, ".vscode/mcp.json", "servers", memory)
    _configure(vaults, destination)
    before = _state_for(vaults, memory)

    second = _invoke("backup", "configure", "--destination", destination,
                     "--vault", vaults.vault, "--memory-vault", memory)  # fmt: skip
    ran = _invoke("backup", "run")

    assert before == "none"
    assert "replaces" not in second.output
    assert _MOVED not in ran.output
    profiles = read_profiles()[0]
    assert {profile.memory_root for profile in profiles.values()} == {
        str(vaults.base),
        str(memory),
    }
    assert all(profile.last_complete for profile in profiles.values())
    assert _state_for(vaults, memory) == _state_for(vaults, vaults.base) == "ok"


def test_backups_sharing_a_destination_are_rotated_apart(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "backups"
    memory = _other_memory(tmp_path)
    _client_file(vaults, ".mcp.json", "mcpServers", vaults.base)
    _client_file(vaults, ".vscode/mcp.json", "servers", memory)
    _configure(vaults, destination)
    _invoke("backup", "configure", "--destination", destination,
            "--vault", vaults.vault, "--memory-vault", memory)  # fmt: skip
    first, other = sorted(
        read_profiles()[0], key=lambda key: read_profiles()[0][key].memory_root != str(vaults.base)
    )
    runner_module.run_backup(other, vaults.settings.model_copy(update={"memory_root": memory}),
                             now=_day(0))  # fmt: skip
    kept_apart = {record.name for record in read_profiles()[0][other].archives}

    for number in range(1, 40):
        runner_module.run_backup(first, vaults.settings, now=_day(number))

    held = read_profiles()[0]
    assert {record.name for record in held[other].archives} == kept_apart
    assert kept_apart <= _archives(destination)
    assert len(_archives(destination)) < 40


def test_a_real_migration_is_still_said_and_replaced(tmp_path: Path) -> None:
    vaults = make_vaults(tmp_path / "single")
    vaults.write("_memory/alpha.md", "# Alpha\n")
    destination = tmp_path / "backups"
    _invoke("backup", "configure", "--destination", destination, "--vault", vaults.vault)
    memory = _other_memory(tmp_path)
    _client_file(vaults, ".mcp.json", "mcpServers", memory)

    state = _state_for(vaults, memory)
    replaced = _invoke("backup", "configure", "--vault", vaults.vault, "--memory-vault", memory)

    assert state == "moved"
    assert "replaces" in replaced.output
    assert _profile().memory_root == str(memory)


def test_with_nothing_declared_both_backups_are_kept_and_one_can_be_removed(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    memory = _other_memory(tmp_path)
    before = _state_for(vaults, memory)

    second = _invoke("backup", "configure", "--destination", destination,
                     "--vault", vaults.vault, "--memory-vault", memory)  # fmt: skip
    (line,) = [row for row in second.output.splitlines() if "is kept" in row]
    command = shlex.split(line.split("run: ", 1)[1])
    shutil.rmtree(vaults.base)
    removed = _invoke(*command[1:])

    assert before == "none"
    assert command[0] == "datacron"
    assert str(vaults.base) in removed.output
    assert [profile.memory_root for profile in read_profiles()[0].values()] == [str(memory)]


def test_another_dedicated_memory_vault_is_warned_about_and_both_backups_are_kept(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "backups"
    _client_file(vaults, ".mcp.json", "mcpServers", vaults.base)
    _configure(vaults, destination)
    memory = _other_memory(tmp_path)
    _client_file(vaults, ".mcp.json", "mcpServers", memory)

    state = _state_for(vaults, memory)
    warned = _invoke("backup", "run", expect=_INCOMPLETE_EXIT)
    configured = _invoke("backup", "configure", "--destination", destination,
                         "--vault", vaults.vault, "--memory-vault", memory)  # fmt: skip
    quiet = _invoke("backup", "run")

    assert state == "moved"
    assert _MOVED in warned.output
    assert "is kept" in configured.output
    assert "replaces" not in configured.output
    assert _MOVED not in quiet.output
    assert len(read_profiles()[0]) == 2
    assert _state_for(vaults, memory) == "ok"


@pytest.mark.parametrize("form", ["both", "documents-only"])
def test_removing_twice_never_removes_a_second_backup(tmp_path: Path, form: str) -> None:
    single = make_vaults(tmp_path / "single")
    destination = tmp_path / "backups"
    _invoke("backup", "configure", "--destination", destination, "--vault", single.vault)
    memory = _other_memory(tmp_path)
    _invoke("backup", "configure", "--destination", destination,
            "--vault", single.vault, "--memory-vault", memory)  # fmt: skip
    named: list[object] = ["--vault", single.vault]
    if form == "both":
        named += ["--memory-vault", single.vault]

    _invoke("backup", "configure", "--remove", *named)
    again = _invoke("backup", "configure", "--remove", *named, expect=_USAGE_EXIT)

    assert [profile.memory_root for profile in read_profiles()[0].values()] == [str(memory)]
    assert "nothing was removed" in again.output
    assert "--memory-vault" in again.output
    assert str(memory) in again.output


def test_a_nul_in_a_client_path_counts_as_an_unreadable_entry(
    vaults: Vaults, tmp_path: Path
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    _client_file(vaults, ".mcp.json", "mcpServers", Path("bad\0name"))

    _invoke("backup", "run")

    assert _profile().last_complete is not None


def test_an_unresolved_home_before_the_policy_path_still_names_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("USERNAME", "datacron-nobody")
    monkeypatch.setenv(ENV_POLICY_FILE, " ~nobody-here/policy.yaml ")
    reset_settings_cache()
    with pytest.raises(RuntimeError) as refused:
        Settings()

    assert unresolved_home_setting(refused.value) == (ENV_POLICY_FILE, "~nobody-here/policy.yaml")


def test_the_companion_profile_under_an_unresolved_home_is_said_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("USERNAME", "datacron-nobody")
    monkeypatch.delenv(ENV_BACKUP_CONFIG, raising=False)
    monkeypatch.setenv(ENV_COMPANION_CONFIG, "~nobody-here/companion.json")

    with pytest.raises(BackupError) as refused:
        backup_config_path()

    assert refused.value.key == "backup.error.home_unresolved"
    assert refused.value.params == {
        "variable": ENV_COMPANION_CONFIG,
        "value": "~nobody-here/companion.json",
    }


@pytest.mark.parametrize("variable", [ENV_BACKUP_CONFIG, ENV_COMPANION_CONFIG])
def test_a_link_loop_is_not_said_to_be_an_unresolved_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.delenv(ENV_BACKUP_CONFIG, raising=False)
    monkeypatch.delenv(ENV_COMPANION_CONFIG, raising=False)
    monkeypatch.setenv(variable, str(tmp_path / "loop.json"))

    def looping(path: Path, strict: bool = False) -> Path:
        # What Path.resolve raises for a link loop before Python 3.13.
        raise RuntimeError(f"Symlink loop from {path.name!r}")

    with monkeypatch.context() as broken:
        broken.setattr(Path, "resolve", looping)
        with pytest.raises(BackupError) as refused:
            backup_config_path()

    assert refused.value.key == "backup.error.configuration"
    assert refused.value.params == {"detail": f"{variable}: Symlink loop from 'loop.json'"}


@pytest.mark.parametrize("variable", ["DATACRON_LOG_DIR", "DATACRON_WRITE_PATHS"])
@pytest.mark.parametrize(
    "command", [("doctor",), ("status",), ("backup", "list")], ids=["doctor", "status", "list"]
)
def test_a_command_stopped_by_an_unresolved_home_names_the_setting(
    monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...], variable: str
) -> None:
    monkeypatch.setenv("USERNAME", "datacron-nobody")
    monkeypatch.setenv(variable, "~nobody-here/x")
    # Logging that an earlier test left set up would not read the settings again.
    shutdown_logging()
    reset_settings_cache()

    result = _invoke(*command, expect=1)

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    wanted = f"{variable} starts with '~' and that home directory cannot be found: ~nobody-here/x"
    assert wanted in result.output


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_an_unresolved_home_sends_to_no_command_that_stops_on_it(locale: str) -> None:
    said = i18n_t("backup.error.home_unresolved", locale=locale, variable="V", value="~x")

    assert "datacron doctor" not in said
    assert said.endswith("~x.")
