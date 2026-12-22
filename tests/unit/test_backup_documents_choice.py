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
"""Documents in regular backups: the stored choice, what configure says, and repositories."""

from __future__ import annotations

import json
import os
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from datacron import cli_backup
from datacron.backup import destinations as destinations_module
from datacron.backup.rotation import DAILY_KEPT, WEEKLY_KEPT
from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    BackupProfile,
    backup_config_path,
    read_profiles,
)
from datacron.cli import app
from datacron.cli_locale import ct as t
from datacron.core.config import reset_settings_cache
from datacron.i18n import t as translate

from .backup_vaults import Vaults, make_vaults

_PAYLOAD = b"%PDF" + b"x" * 2044


@pytest.fixture(autouse=True)
def _private_backup_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("DATACRON_RUNBOOK_VAULT", raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setattr(destinations_module, "fixed_drives", list)


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=True)
    made.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    (made.vault / "manual.pdf").write_bytes(_PAYLOAD)
    return made


def _invoke(*arguments: object, expect: int = 0, keys: str | None = None) -> Result:
    result = CliRunner().invoke(app, [str(argument) for argument in arguments], input=keys)
    assert result.exit_code == expect, f"{result.output}\n{result.exception!r}"
    return result


def _flags(vaults: Vaults) -> list[object]:
    return ["--vault", vaults.vault, "--memory-vault", vaults.base]


def _configure(
    vaults: Vaults,
    destination: object,
    *extra: object,
    expect: int = 0,
    keys: str | None = None,
) -> Result:
    arguments = ["backup", "configure", "--destination", destination, *extra, *_flags(vaults)]
    return _invoke(*arguments, expect=expect, keys=keys)


def _profile() -> BackupProfile:
    (profile,) = read_profiles()[0].values()
    return profile


def _stored() -> dict[str, object]:
    payload = json.loads(backup_config_path().read_text(encoding="utf-8"))
    (value,) = payload["vaults"].values()
    return dict(value)


def _archived(folder: Path) -> set[str]:
    (archive,) = folder.glob("*.zip")
    with zipfile.ZipFile(archive) as bundle:
        return set(bundle.namelist())


def _onedrive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "OneDrive - Acme"
    folder.mkdir()
    monkeypatch.setenv("OneDriveCommercial", str(folder))
    return folder


def test_the_choice_follows_the_vault_to_another_destination(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "first", "--include-docs")
    assert _stored()["include_documents"] is True

    moved = _configure(vaults, tmp_path / "second")

    assert _profile().include_documents
    assert "--include-docs" in moved.output
    _invoke("backup", "run")
    assert any(name.endswith("manual.pdf") for name in _archived(tmp_path / "second"))

    _configure(vaults, tmp_path / "second", "--without-docs")

    assert not _profile().include_documents
    assert "include_documents" not in _stored()


def test_keys_of_a_newer_version_do_not_lose_the_catalog(vaults: Vaults, tmp_path: Path) -> None:
    _configure(vaults, tmp_path / "dest")
    _invoke("backup", "run")
    path = backup_config_path()
    payload = json.loads(path.read_text(encoding="utf-8"))
    (value,) = payload["vaults"].values()
    value["from_the_future"] = True
    value["archives"][0]["from_the_future"] = True
    value["emptied"] = [
        {"folder": "f", "label": "l", "since": "s", "files": 1, "from_the_future": True}
    ]
    path.write_text(json.dumps(payload), encoding="utf-8")

    profile = _profile()

    assert len(profile.archives) == 1
    assert profile.emptied[0].files == 1


@pytest.mark.parametrize(("answer", "taken"), [("\n", True), ("n\n", False)])
def test_a_terminal_is_asked_with_the_number_and_the_size(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    taken: bool,
) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    result = _configure(vaults, tmp_path / "dest", keys=answer)

    size = t("cli.backup.size.kilobytes", value="2.0")
    assert t("cli.backup.documents_question", count=1, size=size) in result.output
    assert _profile().include_documents is taken


def test_without_a_terminal_the_documents_stay_out_and_it_is_said(
    vaults: Vaults, tmp_path: Path
) -> None:
    result = _configure(vaults, tmp_path / "dest")

    size = t("cli.backup.size.kilobytes", value="2.0")
    assert t("cli.backup.documents_not_taken", count=1, size=size) in result.output
    assert not _profile().include_documents


def test_the_size_of_a_run_is_said_before_the_confirmation(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onedrive(tmp_path, monkeypatch)
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    result = _configure(vaults, "onedrive", "--include-docs", keys="n\n", expect=1)

    assert "before compression" in result.output
    assert f"up to {DAILY_KEPT + WEEKLY_KEPT} archives" in result.output
    assert result.output.index("before compression") < result.output.index("Publish")


def test_adding_documents_to_a_synced_folder_is_acknowledged_again(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onedrive(tmp_path, monkeypatch)
    _configure(vaults, "onedrive", "--acknowledge-cleartext")

    refused = _configure(vaults, "onedrive", "--include-docs", expect=1)

    assert "--acknowledge-cleartext" in refused.output
    assert not _profile().include_documents
    _configure(vaults, "onedrive", "--include-docs", "--acknowledge-cleartext")
    kept = _configure(vaults, "onedrive")
    assert "administer" not in kept.output
    assert _profile().include_documents


def test_the_secret_count_covers_the_notes_the_archive_takes(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onedrive(tmp_path, monkeypatch)
    # Assembled at run time so the repository holds no token-shaped literal.
    (vaults.vault / "private.md").write_text(
        "# Key\n\n" + "AKIA" + "Q7WXZ4RTBN2KMPLD" + "\n", encoding="utf-8"
    )

    without = _configure(vaults, "onedrive", expect=1)
    taken = _configure(vaults, "onedrive", "--include-docs", expect=1)

    assert "reports 0 possible secrets" in without.output
    assert "reports 1 possible secrets" in taken.output


def test_runbooks_that_are_the_documents_vault_cannot_be_left_out(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_RUNBOOK_VAULT", str(vaults.vault))
    reset_settings_cache()

    refused = _configure(vaults, tmp_path / "dest", "--without-docs", expect=2)

    assert t("backup.error.runbooks_are_documents") in refused.output
    assert not read_profiles()[0]


@pytest.mark.parametrize("option", ["--include-docs", "--without-docs"])
def test_remove_takes_no_documents_option(vaults: Vaults, tmp_path: Path, option: str) -> None:
    _configure(vaults, tmp_path / "dest")

    _invoke("backup", "configure", "--remove", option, *_flags(vaults), expect=2)

    assert read_profiles()[0]


def test_import_says_how_many_repositories_and_to_trust_their_author(
    vaults: Vaults, tmp_path: Path
) -> None:
    repository = vaults.vault / "project" / ".git"
    repository.mkdir(parents=True)
    (repository / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")
    (repository / "config").write_text("[core]\n", encoding="ascii")
    archive = tmp_path / "move.zip"
    _invoke("export", archive, "--include-docs", *_flags(vaults))
    targets = ["--vault", tmp_path / "docs", "--memory-vault", tmp_path / "memory"]

    checked = _invoke("import", archive, *targets, "--dry-run")
    as_json = _invoke("import", archive, *targets, "--dry-run", "--json")

    assert t("backup.notice.git_repositories", count=1) in checked.output
    assert json.loads(as_json.output)["git_repositories"] == 1


def _junction(link: Path, target: Path) -> None:
    target.mkdir()
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _runbooks_are_the_documents(vaults: Vaults, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATACRON_RUNBOOK_VAULT", str(vaults.vault))
    reset_settings_cache()


def _as_written_by_the_former_version() -> None:
    """Drop the settings 2026.1222.00 did not know."""
    path = backup_config_path()
    payload = json.loads(path.read_text(encoding="utf-8"))
    (value,) = payload["vaults"].values()
    for name in ("include_documents", "git_acknowledged"):
        value.pop(name, None)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _repository(vaults: Vaults) -> None:
    repository = vaults.vault / "_drafts" / "project" / ".git"
    repository.mkdir(parents=True)
    (repository / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")
    (repository / "config").write_text("[core]\n", encoding="ascii")


@pytest.mark.parametrize("brought_by", [_runbooks_are_the_documents, None])
def test_git_histories_are_accepted_before_they_go_to_a_synced_folder(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    brought_by: Callable[[Vaults, pytest.MonkeyPatch], None] | None,
) -> None:
    _onedrive(tmp_path, monkeypatch)
    _configure(vaults, "onedrive", "--acknowledge-cleartext")
    _as_written_by_the_former_version()
    if brought_by is None:
        _repository(vaults)
    else:
        brought_by(vaults, monkeypatch)

    refused = _configure(vaults, "onedrive", expect=1)

    assert "--acknowledge-cleartext" in refused.output
    assert not _profile().git_acknowledged
    _configure(vaults, "onedrive", "--acknowledge-cleartext")
    assert _stored()["git_acknowledged"] is True
    assert "include_documents" not in _stored()
    assert "administer" not in _configure(vaults, "onedrive").output


def test_a_repository_without_its_head_is_asked_about_too(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onedrive(tmp_path, monkeypatch)
    _configure(vaults, "onedrive", "--acknowledge-cleartext")
    _as_written_by_the_former_version()
    _repository(vaults)
    (vaults.vault / "_drafts" / "project" / ".git" / "HEAD").unlink()

    refused = _configure(vaults, "onedrive", expect=1)

    assert "--acknowledge-cleartext" in refused.output


def test_a_linked_git_folder_is_asked_about_and_the_command_lifts_the_refusal(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onedrive(tmp_path, monkeypatch)
    _configure(vaults, "onedrive", "--acknowledge-cleartext")
    _as_written_by_the_former_version()
    project = vaults.vault / "_drafts" / "project"
    project.mkdir(parents=True)
    _junction(project / ".git", tmp_path / "elsewhere")

    refused = _invoke("backup", "run", expect=1)
    asked = _configure(vaults, "onedrive", expect=1)

    assert t("backup.error.scope_not_acknowledged") in refused.output
    assert "--acknowledge-cleartext" in asked.output
    _configure(vaults, "onedrive", "--acknowledge-cleartext")
    # The link stays outside the archive, which is published and said incomplete.
    _invoke("backup", "run", expect=3)


def test_the_flag_accepts_git_histories_the_listing_does_not_see(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onedrive(tmp_path, monkeypatch)
    _configure(vaults, "onedrive", "--acknowledge-cleartext")
    _as_written_by_the_former_version()

    _configure(vaults, "onedrive", "--acknowledge-cleartext")

    assert _stored()["git_acknowledged"] is True


def test_without_a_repository_the_former_acknowledgement_still_holds(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onedrive(tmp_path, monkeypatch)
    _configure(vaults, "onedrive", "--acknowledge-cleartext")
    _as_written_by_the_former_version()

    again = _configure(vaults, "onedrive")

    assert "administer" not in again.output
    assert "git_acknowledged" not in _stored()


def test_an_ordinary_folder_stores_no_choice_of_its_own(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _runbooks_are_the_documents(vaults, monkeypatch)

    _configure(vaults, tmp_path / "dest")

    assert "include_documents" not in _stored()
    assert "git_acknowledged" not in _stored()


@pytest.mark.parametrize("terminal", [True, False])
def test_the_command_a_refused_run_gives_lifts_the_refusal(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, terminal: bool
) -> None:
    folder = _onedrive(tmp_path, monkeypatch)
    _runbooks_are_the_documents(vaults, monkeypatch)
    _configure(vaults, "onedrive", "--acknowledge-cleartext")
    destination = _profile().destination
    _as_written_by_the_former_version()

    refused = _invoke("backup", "run", expect=1)
    listed = _invoke("backup", "list")

    assert t("backup.error.scope_not_acknowledged") in refused.output
    assert not list(folder.rglob("*.zip"))
    assert t("backup.error.scope_not_acknowledged") in listed.output
    assert t("backup.advice.run_again") not in listed.output

    command = ["backup", "configure", "--acknowledge-cleartext", *_flags(vaults)]
    if terminal:
        monkeypatch.setattr(cli_backup, "_interactive", lambda: True)
        _invoke(*command, keys=f"{destination}\ny\n")
    else:
        _invoke(*command, "--destination", destination)

    _invoke("backup", "run")
    assert list(folder.rglob("*.zip"))


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_the_refusal_of_a_run_has_a_text(locale: str) -> None:
    key = "backup.error.scope_not_acknowledged"

    assert "datacron backup configure" in translate(key, locale=locale)


@pytest.mark.parametrize(("locale", "word"), [("en", "volume"), ("fr", "volume")])
def test_an_emptied_folder_is_not_blamed_on_a_volume_alone(locale: str, word: str) -> None:
    text = translate("cli.backup.reason.empty_folder", locale=locale)

    assert word in text
    assert translate("cli.backup.reason.empty_folder", locale=locale).count(";") == 2


def test_a_link_below_nested_write_folders_is_named_once(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outer, inner = vaults.vault / "outer", vaults.vault / "outer" / "inner"
    inner.mkdir(parents=True)
    monkeypatch.setenv("DATACRON_WRITE_PATHS", os.pathsep.join([str(outer), str(inner)]))
    reset_settings_cache()
    _junction(inner / "linked", tmp_path / "elsewhere")

    result = _configure(vaults, tmp_path / "dest")

    assert t("cli.backup.cannot_take", count=1) in result.output
    assert result.output.count("docs/outer/inner/linked:") == 1


def test_configure_names_what_it_cannot_take(vaults: Vaults, tmp_path: Path) -> None:
    _junction(vaults.vault / "linked", tmp_path / "elsewhere")

    result = _configure(vaults, tmp_path / "dest", "--include-docs")

    assert t("cli.backup.cannot_take", count=1) in result.output
    assert f"docs/linked: {t('cli.backup.reason.link')}" in result.output


def test_a_size_no_archive_may_hold_is_said_before_the_confirmation(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = 100
    monkeypatch.setattr(cli_backup, "MAX_TOTAL_BYTES", limit)
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)
    _onedrive(tmp_path, monkeypatch)

    result = _configure(vaults, "onedrive", "--include-docs", keys="n\n", expect=1)

    warning = t("cli.backup.size_over_limit", limit=t("cli.backup.size.bytes", value=str(limit)))
    assert result.output.index(warning) < result.output.index("Publish")


def test_removing_a_backup_leaves_settings_an_older_version_reads(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configure(vaults, tmp_path / "dest", "--include-docs")
    _invoke("backup", "run")

    _invoke("backup", "configure", "--remove", *_flags(vaults))

    assert "include_documents" not in backup_config_path().read_text(encoding="utf-8")
    assert list((tmp_path / "dest").glob("*.zip"))


@pytest.mark.parametrize(
    ("page", "erases"),
    [("en", "Formatting a disk erases everything"), ("fr", "Formater un disque efface tout")],
)
def test_the_page_says_how_to_go_back_and_what_to_watch(page: str, erases: str) -> None:
    root = Path(__file__).resolve().parents[2]
    text = (root / "docs" / page / "backup-and-transfer.md").read_text(encoding="utf-8")

    assert "datacron backup configure --remove --vault" in text
    assert "git worktree repair" in text
    assert "`git_acknowledged`" in text
    assert ("in each attempt" if page == "en" else "à chaque tentative") in text
    assert erases in text
    assert "format it," not in text
    assert "formate-le" not in text
