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
"""The settings file keeps what the last successful backup run left out."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner

from datacron.backup import BackupError, archive, runner
from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    BackupProfile,
    backup_config_path,
    profile_key,
    read_profiles,
)
from datacron.backup.status import last_run_left_documents_out
from datacron.cli import app
from datacron.core.config import reset_settings_cache

from .backup_vaults import Vaults, make_vaults

# The keys the first released reader of this file accepts in a profile; it refuses any other.
_FIRST_READER_KEYS: Final[frozenset[str]] = frozenset(
    {
        "vault_root",
        "memory_root",
        "destination",
        "with_history",
        "synced",
        "cleartext_acknowledged",
        "interval_hours",
        "write_folders",
        "runbook_vault",
        "last_success",
        "last_complete",
        "last_error",
        "last_error_params",
        "last_error_at",
        "configured_at",
        "destination_id",
        "held_folders",
        "held_mounts",
        "held_files",
        "held_since",
        "emptied",
        "archives",
    }
)


@pytest.fixture
def vaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Vaults:
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(tmp_path / "companion.json"))
    made = make_vaults(tmp_path / "source", dual=True)
    made.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    (made.vault / "manual.md").write_text("# Manual\n", encoding="utf-8")
    return made


def _configure(vaults: Vaults, tmp_path: Path, *extra: str) -> None:
    flags = ["--vault", str(vaults.vault), "--memory-vault", str(vaults.base), *extra]
    destination = str(tmp_path / "destination")
    done = CliRunner().invoke(app, ["backup", "configure", "--destination", destination, *flags])
    assert done.exit_code == 0, done.output
    reset_settings_cache()


def _profile(vaults: Vaults) -> BackupProfile:
    return read_profiles()[0][profile_key(vaults.base)]


def _run(vaults: Vaults) -> runner.RunOutcome:
    return runner.run_backup(profile_key(vaults.base), vaults.settings)


def test_a_run_records_what_it_left_out(vaults: Vaults, tmp_path: Path) -> None:
    _configure(vaults, tmp_path)
    assert last_run_left_documents_out(_profile(vaults)) is None

    outcome = _run(vaults)

    assert outcome.documents_left_out >= 1
    assert _profile(vaults).documents_left_out == outcome.documents_left_out
    assert last_run_left_documents_out(_profile(vaults)) is True


def test_a_runbook_vault_named_only_at_run_time_is_recorded_as_whole(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path)
    named = vaults.settings.model_copy(update={"runbook_vault": vaults.vault})

    runner.run_backup(profile_key(vaults.base), named)

    assert _profile(vaults).documents_left_out == 0
    assert last_run_left_documents_out(_profile(vaults)) is False


def test_a_failed_run_keeps_the_last_record(vaults: Vaults, tmp_path: Path) -> None:
    _configure(vaults, tmp_path)
    recorded = _run(vaults).documents_left_out
    (vaults.vault / "second.md").write_text("# Second\n", encoding="utf-8")
    for marker in (tmp_path / "destination").iterdir():
        if marker.suffix != ".zip":
            marker.unlink()

    with pytest.raises(BackupError):
        _run(vaults)

    assert _profile(vaults).documents_left_out == recorded


def test_a_count_that_could_not_be_made_records_nothing(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path)
    _run(vaults)

    def unreadable(*_arguments: object) -> int:
        raise OSError("unreadable")

    monkeypatch.setattr(archive, "count_documents_left_out", unreadable)

    assert _run(vaults).documents_left_out == 0
    assert last_run_left_documents_out(_profile(vaults)) is None


def test_the_record_stays_out_of_the_profile_that_older_versions_read(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path)
    _run(vaults)

    stored = json.loads(backup_config_path().read_text(encoding="utf-8"))

    for profile in stored["vaults"].values():
        assert set(profile) - _FIRST_READER_KEYS <= {"include_documents", "git_acknowledged"}
    assert stored["documents_left_out"][profile_key(vaults.base)] >= 1


@pytest.mark.parametrize("stored", [None, [], {"other": 3}, "many", True, -1])
def test_a_file_without_a_usable_record_reads_as_unknown(
    vaults: Vaults, tmp_path: Path, stored: object
) -> None:
    _configure(vaults, tmp_path)
    path = backup_config_path()
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(stored, str | bool | int):
        stored = {profile_key(vaults.base): stored}
    if stored is not None:
        payload["documents_left_out"] = stored
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert last_run_left_documents_out(_profile(vaults)) is None


def test_configure_forgets_the_record_only_when_the_documents_taken_change(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path)
    recorded = _run(vaults).documents_left_out

    _configure(vaults, tmp_path, "--interval-hours", "48")
    assert _profile(vaults).documents_left_out == recorded

    _configure(vaults, tmp_path, "--include-docs")
    assert _profile(vaults).documents_left_out is None


def test_configure_forgets_the_record_with_the_last_run_when_the_destination_changes(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path)
    _run(vaults)

    _configure(vaults, tmp_path / "moved")

    assert _profile(vaults).last_success is None
    assert last_run_left_documents_out(_profile(vaults)) is None
