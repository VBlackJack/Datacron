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
"""The export, import and backup commands: destinations, rotation, scheduling and refusals."""

from __future__ import annotations

import asyncio
import json
import os
import plistlib
import shutil
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from datacron import cli_backup
from datacron.backup import BackupError
from datacron.backup import destinations as destinations_module
from datacron.backup import runner as runner_module
from datacron.backup.destinations import check_destination, resolve_destination, suggestions
from datacron.backup.rotation import expired
from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    ArchiveRecord,
    BackupProfile,
    hold_run_lock,
    read_profiles,
)
from datacron.cli import app
from datacron.core.config import reset_settings_cache
from datacron.core.paths import sidecar_index_db
from datacron.core.policy import ENV_POLICY_FILE
from datacron.i18n import t as translate
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools import _append_journal_impl, _create_note_ai_impl
from datacron.mcp.tools.ops import _get_note_history_impl
from datacron.mcp.tools.search import _search_text_impl
from datacron.mcp.tools.write import _revert_note_impl

from .backup_vaults import Vaults, make_vaults

_NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)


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


def _invoke(*arguments: object, expect: int = 0, keys: str | None = None) -> Result:
    result = CliRunner().invoke(app, [str(argument) for argument in arguments], input=keys)
    assert result.exit_code == expect, f"{result.output}\n{result.exception!r}"
    return result


def _flags(vaults: Vaults) -> list[object]:
    return ["--vault", vaults.vault, "--memory-vault", vaults.base]


def _configure(vaults: Vaults, destination: object, *extra: object, expect: int = 0) -> Result:
    return _invoke(
        "backup",
        "configure",
        "--destination",
        destination,
        *extra,
        *_flags(vaults),
        expect=expect,
    )


def _profile() -> BackupProfile:
    (profile,) = read_profiles()[0].values()
    return profile


def _run(vaults: Vaults, moment: datetime, *, if_due: bool = False) -> str:
    (key,) = read_profiles()[0]
    outcome = runner_module.run_backup(key, vaults.settings, if_due=if_due, now=moment)
    return outcome.status


def _account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, name: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    monkeypatch.setenv(variable, str(folder))
    return folder.resolve()


# Export and import through the command line


async def _open_app(vault: Path, memory: Path) -> tuple[DatacronApp, SQLiteFTS5Store]:
    settings = make_settings(vault, memory)
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(vault, memory_root=memory, settings=settings))
    built = build_app(
        settings=settings,
        vault_root=vault,
        chunker=MarkdownChunker(),
        store=store,
    )
    return built, store


def make_settings(vault: Path, memory: Path) -> Any:
    from datacron.core.config import Settings

    return Settings(
        vault_root=vault,
        memory_root=memory,
        read_paths=[vault, memory],
        write_paths=[memory / "_memory"],
        durability="best-effort",
    )


async def _write_history(vault: Path, memory: Path) -> tuple[str, str]:
    built, store = await _open_app(vault, memory)
    try:
        created = await _create_note_ai_impl(
            built,
            rel_path="_memory/history.md",
            title="History",
            body="# History\n\n## Log\n\nzanzibar marker\n",
            origin="human",
            confidence="high",
            tags=["memory/fact"],
        )
        assert "error" not in created, created
        first = created["content_hash"]
        appended = await _append_journal_impl(
            built,
            rel_path="_memory/history.md",
            heading="Log",
            entry="Second entry.",
            expected_hash=first,
        )
        assert "error" not in appended, appended
        return created["created"]["id"], first
    finally:
        await store.close()


@pytest.mark.parametrize("history", [True, False], ids=["complete", "without-history"])
def test_an_imported_vault_searches_and_remembers(
    vaults: Vaults, tmp_path: Path, history: bool
) -> None:
    note_id, first = asyncio.run(_write_history(vaults.vault, vaults.base))
    archive = tmp_path / "move.zip"
    extra = [] if history else ["--no-history"]
    _invoke("export", archive, *_flags(vaults), *extra)
    docs, memory = tmp_path / "pc2" / "docs", tmp_path / "pc2" / "memory"
    result = _invoke("import", archive, "--vault", docs, "--memory-vault", memory)
    assert "datacron setup --vault" in result.output

    async def probe() -> tuple[Any, Any, Any]:
        built, store = await _open_app(docs, memory)
        try:
            found = await _search_text_impl(built, query="zanzibar", limit=5)
            listed = await _get_note_history_impl(built, note=note_id, limit=10)
            reverted = await _revert_note_impl(built, note=note_id, to_hash=first)
            return found, listed, reverted
        finally:
            await store.close()

    found, listed, reverted = asyncio.run(probe())
    assert "history.md" in json.dumps(found, default=str)
    assert "error" not in listed, listed
    assert first in json.dumps(listed, default=str)
    if history:
        assert "error" not in reverted, reverted
    else:
        assert "history" in json.dumps(reverted["error"], default=str).lower()


def test_import_dry_run_and_json(vaults: Vaults, tmp_path: Path) -> None:
    archive = tmp_path / "move.zip"
    _invoke("export", archive, *_flags(vaults), "--json")
    target = tmp_path / "pc2"

    result = _invoke(
        "import",
        archive,
        "--vault",
        target / "d",
        "--memory-vault",
        target / "m",
        "--dry-run",
        "--json",
    )

    assert json.loads(result.output)["restored"] is False
    assert not target.exists()


def test_import_registers_a_client_only_when_asked(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans: list[Any] = []

    async def fake_setup(plan: Any) -> Any:
        plans.append(plan)
        return SimpleNamespace(client_errors=[], warnings=["registered"], client_installs=[])

    monkeypatch.setattr(cli_backup, "run_setup", fake_setup)
    archive = tmp_path / "move.zip"
    _invoke("export", archive, *_flags(vaults))
    docs, memory = (tmp_path / "pc2" / "docs").resolve(), (tmp_path / "pc2" / "mem").resolve()

    _invoke("import", archive, "--vault", tmp_path / "a", "--memory-vault", tmp_path / "b")
    assert not plans
    result = _invoke(
        "import", archive, "--vault", docs, "--memory-vault", memory, "--client", "cursor"
    )

    (plan,) = plans
    assert "registered" in result.output
    assert plan.client == "cursor"
    assert plan.vault_path == docs
    assert plan.memory_vault_path == memory
    assert set(plan.write_paths) == {memory / "_memory", docs / "_drafts", docs / "_journal"}


def test_export_without_the_memory_vault_of_a_client_is_refused(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datacron.backup import layout

    (vaults.vault / ".datacron").mkdir()
    (vaults.vault / ".datacron" / "VAULT.yaml").write_text("{}\n", encoding="utf-8")
    entry = {
        "DATACRON_VAULT_ROOT": str(vaults.vault),
        "DATACRON_MEMORY_ROOT": str(vaults.base),
    }
    monkeypatch.setattr(layout, "read_client_environments", lambda _vault: ([entry], 0))

    result = _invoke("export", tmp_path / "a.zip", "--vault", vaults.vault, expect=1)

    assert "--memory-vault" in result.output
    assert not (tmp_path / "a.zip").exists()


def test_write_folders_of_client_entries_are_archived(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datacron.backup import layout

    (vaults.vault / "inbox").mkdir()
    (vaults.vault / "inbox" / "client.md").write_text("x", encoding="utf-8")
    entry = {
        "DATACRON_VAULT_ROOT": str(vaults.vault),
        "DATACRON_MEMORY_ROOT": str(vaults.base),
        "DATACRON_WRITE_PATHS": str(vaults.vault / "inbox"),
    }
    monkeypatch.setattr(layout, "read_client_environments", lambda _vault: ([entry], 0))

    result = _invoke("export", tmp_path / "a.zip", *_flags(vaults), "--json")

    assert json.loads(result.output)["documents_left_out"] == 0
    with zipfile.ZipFile(tmp_path / "a.zip") as archive:
        assert "docs/inbox/client.md" in archive.namelist()


@pytest.mark.parametrize("command", ["export", "import", "configure"])
def test_read_only_mode_refuses(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    archive = tmp_path / "a.zip"
    _invoke("export", archive, *_flags(vaults))
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()
    arguments: dict[str, list[object]] = {
        "export": ["export", tmp_path / "b.zip", *_flags(vaults)],
        "import": ["import", archive, "--vault", tmp_path / "x", "--memory-vault", tmp_path / "y"],
        "configure": ["backup", "configure", "--destination", tmp_path / "d", *_flags(vaults)],
    }

    result = _invoke(*arguments[command], expect=1)

    assert "ead-only" in result.output
    assert not any((tmp_path / name).exists() for name in ("b.zip", "x", "y", "d"))


def test_policy_refusal_names_the_destination_and_the_setting(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        f"policy_version: 1\nallowed_write_roots: ['{vaults.vault.parent}']\n", encoding="utf-8"
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()
    destination = tmp_path / "elsewhere"

    result = _configure(vaults, destination, expect=1)

    assert str(destination.resolve()) in result.output
    assert "allowed_write_roots" in result.output
    assert "administrator" in result.output
    assert not destination.exists()


# Destinations


def test_an_arbitrary_folder_is_accepted(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "any" / "folder"

    result = _configure(vaults, destination)

    assert _profile().destination == str(destination.resolve())
    assert destination.is_dir()
    assert "same volume" in result.output


def test_a_destination_inside_a_vault_is_refused(vaults: Vaults) -> None:
    for inside in (vaults.vault / "backups", vaults.base):
        _configure(vaults, inside, expect=1)
    assert not read_profiles()[0]


def test_a_network_path_is_checked_without_reaching_it(
    vaults: Vaults, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_stat = os.stat

    def no_network(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        assert "nas-invalid" not in str(path), "the server was contacted"
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", no_network)
    monkeypatch.setattr(os, "lstat", no_network)
    for name in ("mkdir", "scandir", "listdir", "open"):
        real = getattr(os, name)

        def guarded(path: Any, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            assert "nas-invalid" not in str(path), "the server was contacted"
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(os, name, guarded)

    folder = resolve_destination("//nas-invalid/share/Datacron")
    check_destination(folder, [vaults.vault, vaults.base])

    assert "nas-invalid" in str(folder)


def test_without_a_terminal_the_choice_is_never_made_for_the_owner(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    company = _account(tmp_path, monkeypatch, "OneDriveCommercial", "OneDrive - Acme")

    result = _invoke("backup", "configure", *_flags(vaults), expect=2)

    assert str(company / "Datacron Backups") in result.output
    assert "datacron backup configure --destination" in result.output
    assert not read_profiles()[0]


def test_suggestions_list_company_first_then_personal_then_other_drives(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    personal = _account(tmp_path, monkeypatch, "OneDriveConsumer", "OneDrive")
    company = _account(tmp_path, monkeypatch, "OneDriveCommercial", "OneDrive - Acme")
    monkeypatch.setenv("OneDrive", str(company))
    other = tmp_path / "drive"
    monkeypatch.setattr(destinations_module, "same_volume", lambda drive, _root: drive != other)

    found = suggestions([vaults.vault], drives=lambda: [other, tmp_path])

    assert [item.path for item in found] == [
        company / "Datacron Backups",
        personal / "Datacron Backups",
        other / "Datacron Backups",
    ]


def test_an_interactive_pick_uses_the_suggestion(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    company = _account(tmp_path, monkeypatch, "OneDriveCommercial", "OneDrive - Acme")
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    _invoke("backup", "configure", *_flags(vaults), keys="1\ny\ny\n")

    assert _profile().destination == str(company / "Datacron Backups")
    assert _profile().cleartext_acknowledged


def test_the_onedrive_shortcut_refuses_two_accounts(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    personal = _account(tmp_path, monkeypatch, "OneDriveConsumer", "OneDrive")
    company = _account(tmp_path, monkeypatch, "OneDriveCommercial", "OneDrive - Acme")

    result = _configure(vaults, "onedrive", "--acknowledge-cleartext", expect=1)

    for account in (personal, company):
        assert str(account / "Datacron Backups") in result.output
    assert not read_profiles()[0]


def test_a_company_onedrive_needs_one_acknowledgement_only(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    company = _account(tmp_path, monkeypatch, "OneDriveCommercial", "OneDrive - Acme")
    # Assembled at run time so the repository holds no token-shaped literal.
    vaults.write("_memory/key.md", "# Key\n\n" + "AKIA" + "Q7WXZ4RTBN2KMPLD" + "\n")

    refused = _configure(vaults, "onedrive", expect=1)
    assert "administer" in refused.output
    assert "1 possible secrets" in refused.output
    assert not read_profiles()[0]

    accepted = _configure(vaults, "onedrive", "--acknowledge-cleartext")
    assert "administer" in accepted.output
    again = _configure(vaults, "onedrive")
    assert "administer" not in again.output
    assert _profile().destination == str(company / "Datacron Backups")


@pytest.mark.parametrize("with_history", [False, True])
def test_a_synced_folder_gets_the_light_archive_by_default(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_history: bool
) -> None:
    _account(tmp_path, monkeypatch, "OneDriveCommercial", "OneDrive - Acme")
    extra = ["--with-history"] if with_history else []
    _configure(vaults, "onedrive", "--acknowledge-cleartext", *extra)

    result = _invoke("backup", "run")

    assert "upload not confirmed" in result.output
    records = {record.kind: record for record in _profile().archives}
    assert records["destination"].history is with_history
    if with_history:
        assert "local" not in records
    else:
        assert records["local"].history
        assert records["local"].set_id == records["destination"].set_id
        assert Path(records["local"].directory).is_relative_to(tmp_path / "machine")


def test_changing_the_destination_leaves_the_old_archives_alone(
    vaults: Vaults, tmp_path: Path
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    _configure(vaults, first)
    for day in range(3):
        assert _run(vaults, _NOW + timedelta(days=day)) == "done"
    old = sorted(path.name for path in first.glob("*.zip"))

    result = _configure(vaults, second)

    assert all(name in result.output for name in old)
    for day in range(3, 40):
        if day % 6 == 0:
            _run(vaults, _NOW + timedelta(days=day))
    assert sorted(path.name for path in first.glob("*.zip")) == old
    assert list(second.glob("*.zip"))


# Regular runs


def test_due_tolerates_a_daily_task_that_finished_late(vaults: Vaults, tmp_path: Path) -> None:
    _configure(vaults, tmp_path / "dest")

    assert _run(vaults, _NOW, if_due=True) == "done"
    assert _run(vaults, _NOW + timedelta(hours=6), if_due=True) == "not_due"
    assert _run(vaults, _NOW + timedelta(hours=23, minutes=59), if_due=True) == "done"


def test_rotation_with_a_clock(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "dest"
    _configure(vaults, destination)
    foreign = destination / "datacron-00000000-20000101T000000Z-00000000-full.zip"
    foreign.write_bytes(b"someone else's")
    for week in range(8):
        _run(vaults, _NOW - timedelta(weeks=8 - week))
    for day in range(10):
        _run(vaults, _NOW + timedelta(days=day))

    records = _profile().archives
    days = sorted(datetime.fromisoformat(record.created).date() for record in records)

    assert foreign.read_bytes() == b"someone else's"
    assert len(list(destination.glob("*.zip"))) == len(records) + 1
    assert days[-7:] == [(_NOW + timedelta(days=day)).date() for day in range(3, 10)]
    assert len({day.isocalendar()[:2] for day in days}) == 5


def test_an_altered_file_is_never_deleted(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "dest"
    _configure(vaults, destination)
    _run(vaults, _NOW - timedelta(weeks=20))
    (old,) = destination.glob("*.zip")
    old.write_bytes(b"replaced by the owner")

    for day in range(9):
        _run(vaults, _NOW + timedelta(weeks=day))

    assert old.read_bytes() == b"replaced by the owner"
    assert old.name not in {record.name for record in _profile().archives}


def _record(number: int, moment: datetime, **changes: Any) -> ArchiveRecord:
    values: dict[str, Any] = {
        "name": f"{number}.zip",
        "directory": "d",
        "size": 1,
        "created": moment.isoformat(),
        "set_id": str(number),
        "kind": "destination",
        "history": True,
        "pending": False,
    }
    return ArchiveRecord(**{**values, **changes})


def test_retention_ignores_pending_and_unverified_archives() -> None:
    records = [_record(number, _NOW - timedelta(weeks=number)) for number in range(10)]
    records += [
        _record(100, _NOW - timedelta(weeks=60), pending=True),
        _record(101, _NOW - timedelta(weeks=60), verified=False),
    ]

    gone = {record.name for record in expired(records, local=False)}
    local = {record.name for record in expired(records[:5], local=True)}

    assert gone == {"7.zip", "8.zip", "9.zip"}
    assert local == {"3.zip", "4.zip"}


def test_a_failed_deletion_is_a_warning(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    for week in range(7):
        _run(vaults, _NOW - timedelta(weeks=7 - week))
    real = Path.unlink

    def locked(path: Path, missing_ok: bool = False) -> None:
        if path.parent == (tmp_path / "dest").resolve() and path.suffix == ".zip":
            raise PermissionError("held")
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", locked)

    result = _invoke("backup", "run")

    assert "could not be deleted" in result.output
    assert len(list((tmp_path / "dest").glob("*.zip"))) == len(_profile().archives)


def test_one_run_at_a_time_and_a_missing_drive(vaults: Vaults, tmp_path: Path) -> None:
    drive = tmp_path / "usb"
    _configure(vaults, drive / "backups")
    (key,) = read_profiles()[0]

    with hold_run_lock(key):
        assert _run(vaults, _NOW) == "busy"
    shutil.rmtree(drive)
    result = _invoke("backup", "run", expect=1)

    assert "not available" in result.output
    assert not drive.exists()
    assert _profile().last_error
    assert _profile().last_success is None


def test_list_and_verify(vaults: Vaults, tmp_path: Path) -> None:
    _configure(vaults, tmp_path / "dest")
    _invoke("backup", "run")
    (row,) = json.loads(_invoke("backup", "list", "--json").output)["archives"]
    assert row["present"]
    assert row["age_days"] == 0

    path = tmp_path / "dest" / row["name"]
    files = json.loads(_invoke("backup", "verify", row["name"], "--json").output)["files"]
    verdict = translate("cli.backup.verified", path=path.resolve(), count=files)
    assert verdict in _invoke("backup", "verify", row["name"]).output
    path.write_bytes(path.read_bytes()[:-30])
    _invoke("backup", "verify", path, expect=1)

    assert _profile().archives[0].verified is False
    assert "failed verification" in _invoke("backup", "list").output


def test_run_without_configuration_says_what_to_do() -> None:
    assert "backup configure" in _invoke("backup", "run", expect=1).output


def test_only_configure_replaces_an_unreadable_settings_file(
    vaults: Vaults, tmp_path: Path
) -> None:
    settings_file = tmp_path / "machine" / "backup.json"
    settings_file.parent.mkdir()
    settings_file.write_text("{broken", encoding="utf-8")

    _invoke("backup", "run", expect=1)

    assert settings_file.read_text(encoding="utf-8") == "{broken"


# Scheduling


class _Scheduler:
    def __init__(self, code: int = 0, output: str = "") -> None:
        self.calls: list[list[str]] = []
        self.definition = ""
        self._answer = (code, output)

    def __call__(self, arguments: list[str]) -> tuple[int, str]:
        self.calls.append(arguments)
        if "/XML" in arguments:
            path = arguments[arguments.index("/XML") + 1]
            self.definition = Path(path).read_text(encoding="utf-16")
        return self._answer


def _schedule_on(
    monkeypatch: pytest.MonkeyPatch, platform: str, scheduler: _Scheduler | None = None
) -> _Scheduler:
    chosen = scheduler or _Scheduler()
    monkeypatch.setattr(cli_backup, "_platform", lambda: platform)
    monkeypatch.setattr(cli_backup, "_SCHEDULE_RUNNER", chosen)
    return chosen


def test_windows_schedule_and_removal(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    scheduler = _schedule_on(monkeypatch, "win32")

    _invoke("backup", "schedule", "--at", "07:05")
    _invoke("backup", "schedule", "--remove")

    create, query, delete = scheduler.calls
    assert query == ["schtasks", "/Query", "/TN", "Datacron Backup"]
    assert create[:4] == ["schtasks", "/Create", "/TN", "Datacron Backup"]
    assert delete == ["schtasks", "/Delete", "/TN", "Datacron Backup", "/F"]
    definition = scheduler.definition
    assert "backup run --if-due</Arguments>" in definition
    assert "T07:05:00</StartBoundary>" in definition
    assert "<StartWhenAvailable>true</StartWhenAvailable>" in definition
    assert "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>" in definition


def test_a_refused_task_keeps_the_settings_and_gives_the_command(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    _schedule_on(monkeypatch, "win32", _Scheduler(1, "Access is denied."))

    result = _invoke("backup", "schedule", expect=1)

    assert "Access is denied." in result.output
    assert "backup run --if-due" in result.output
    assert _profile().destination == str((tmp_path / "dest").resolve())


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_elsewhere_the_entry_is_printed_and_nothing_runs(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    _configure(vaults, tmp_path / "dest")
    scheduler = _schedule_on(monkeypatch, platform)

    output = _invoke("backup", "schedule", "--at", "7:05").output

    assert not scheduler.calls
    if platform == "linux":
        assert "5 7 * * * " in output
        assert "backup run --if-due" in output
    else:
        entry = plistlib.loads(output[output.index("<?xml") :].encode("utf-8"))
        assert entry["StartCalendarInterval"] == {"Hour": 7, "Minute": 5}
        assert entry["ProgramArguments"][-3:] == ["backup", "run", "--if-due"]


def test_schedule_refuses_a_bad_time(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "dest")
    scheduler = _schedule_on(monkeypatch, "win32")

    _invoke("backup", "schedule", "--at", "25:00", expect=1)

    assert not scheduler.calls
    with pytest.raises(BackupError):
        resolve_destination("  ")


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_command_without_a_terminal_names_the_folder_in_the_language(
    vaults: Vaults, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv("DATACRON_LANG", language)

    result = _invoke("backup", "configure", *_flags(vaults), expect=2)

    placeholder = translate("cli.backup.folder_placeholder", locale=language)
    assert f'datacron backup configure --destination "{placeholder}"' in result.output
