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

import hashlib
import json
import os
import shutil
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from datacron import cli_backup
from datacron.backup import BackupError
from datacron.backup import archive as archive_module
from datacron.backup import destinations as destinations_module
from datacron.backup import runner as runner_module
from datacron.backup.layout import discover_sources
from datacron.backup.restore import import_archive
from datacron.backup.runner import export_archive
from datacron.backup.schedule import backup_command
from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    BackupProfile,
    hold_run_lock,
    read_profiles,
)
from datacron.cli import app
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.policy import ENV_POLICY_FILE

from .backup_vaults import Vaults, make_vaults

_INCOMPLETE_EXIT = 3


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


@pytest.mark.parametrize("emptied", [False, True], ids=["missing", "empty"])
def test_a_folder_the_last_complete_archive_held_makes_the_next_one_incomplete(
    vaults: Vaults, tmp_path: Path, emptied: bool
) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    (vaults.vault / "_drafts").mkdir()
    (vaults.vault / "_drafts" / "note.md").write_text("# Draft\n", encoding="utf-8")
    assert not _run(vaults, _day(0)).problems
    shutil.rmtree(vaults.vault / "_drafts")
    if emptied:
        (vaults.vault / "_drafts").mkdir()

    result = _invoke("backup", "run", expect=_INCOMPLETE_EXIT)
    listed = json.loads(_invoke("backup", "list", "--json").output)

    assert "_drafts" in result.output
    assert sorted(row["complete"] for row in listed["archives"]) == [False, True]
    assert _profile().last_complete == _day(0).isoformat(timespec="seconds")
    _configure(vaults, destination)
    _invoke("backup", "run")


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
    assert len(_archives(destination)) == 4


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


def test_names_a_casefold_would_confuse_are_both_archived(vaults: Vaults, tmp_path: Path) -> None:
    for name in ("Stra\u00dfe", "Strasse"):
        (vaults.base / "_memory" / f"{name}.md").write_text(name, encoding="utf-8")

    _invoke("export", tmp_path / "a.zip", *_flags(vaults))
    import_archive(tmp_path / "a.zip", tmp_path / "d", tmp_path / "m", Settings())

    restored = {path.name for path in (tmp_path / "m" / "_memory").glob("Stra*")}
    assert restored == {"Stra\u00dfe.md", "Strasse.md"}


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


def test_list_says_late_and_shows_the_last_error(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "backups"
    _configure(vaults, destination)
    _run(vaults, datetime.now(UTC) - timedelta(days=9))
    shutil.rmtree(destination)
    with pytest.raises(BackupError):
        _run(vaults, datetime.now(UTC))

    text = _invoke("backup", "list").output
    (health,) = json.loads(_invoke("backup", "list", "--json").output)["vaults"]

    assert "LATE" in text
    assert "last error" in text
    assert health["late"] is True
    assert health["last_error_at"]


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


def test_a_busy_run_has_its_own_exit_code_and_is_not_a_success(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "backups")
    (key,) = read_profiles()[0]

    with hold_run_lock(key):
        _invoke("backup", "run", expect=4)

    assert _profile().last_success is None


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


def test_the_printed_setup_command_is_complete(vaults: Vaults, tmp_path: Path) -> None:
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
    assert not (tmp_path / "d" / ".git").exists()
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
