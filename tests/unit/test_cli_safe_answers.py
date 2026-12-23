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
"""Questions of the command line: the words they accept, and what a stopped one leaves."""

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
import typer
from typer.testing import CliRunner, Result

from datacron import cli, cli_backup, cli_support
from datacron.backup import destinations as destinations_module
from datacron.backup.runner import run_backup
from datacron.backup.settings import ENV_BACKUP_CONFIG, read_profiles
from datacron.cli import app
from datacron.cli_locale import ENV_CLI_LANG
from datacron.i18n import t
from datacron.installers.mcp_clients import ClientTarget

from .backup_vaults import Vaults, make_vaults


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
    (made.vault / "manual.pdf").write_bytes(b"%PDF")
    return made


def _invoke(*arguments: object, expect: int = 0, keys: str | None = None) -> Result:
    result = CliRunner().invoke(app, [str(argument) for argument in arguments], input=keys)
    assert result.exit_code == expect, f"{result.output}\n{result.exception!r}"
    return result


def _flags(vaults: Vaults) -> list[object]:
    return ["--vault", vaults.vault, "--memory-vault", vaults.base]


def _ask(monkeypatch: pytest.MonkeyPatch, keys: str, *, default: bool) -> tuple[object, str]:
    """Run one question of the helper and return its answer and what was printed."""
    probe = typer.Typer()
    answers: list[bool] = []

    @probe.command()
    def question() -> None:
        answers.append(cli_support.confirm("Sure?", default=default))

    result = CliRunner().invoke(probe, [], input=keys)
    return (answers[0] if answers else result.exit_code), result.output


@pytest.mark.parametrize(
    ("keys", "default", "expected"),
    [
        ("o\n", False, True),
        ("OUI\n", False, True),
        ("y\n", False, True),
        ("yes\n", False, True),
        ("n\n", True, False),
        ("non\n", True, False),
        ("no\n", True, False),
        ("\n", True, True),
        ("\n", False, False),
    ],
)
def test_french_answers_are_accepted(
    monkeypatch: pytest.MonkeyPatch, keys: str, default: bool, expected: bool
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, "fr")

    answer, output = _ask(monkeypatch, keys, default=default)

    assert answer is expected
    assert ("[O/n]" if default else "[o/N]") in output


def test_an_unknown_word_is_asked_again_in_french(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, "fr")

    answer, output = _ask(monkeypatch, "peut-etre\noui\n", default=False)

    assert answer is True
    assert t("cli.confirm.retry", locale="fr") in output


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_closed_input_aborts_in_both_languages(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)

    answer, output = _ask(monkeypatch, "", default=True)

    assert answer == 1
    assert "Aborted" in output


def test_the_null_device_is_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    with open(os.devnull, encoding="utf-8") as nobody:
        monkeypatch.setattr(sys, "stdin", nobody)

        assert not cli_backup._interactive()


def test_oui_takes_the_documents(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    _invoke(
        "backup", "configure", "--destination", tmp_path / "dest", *_flags(vaults), keys="oui\n"
    )

    (profile,) = read_profiles()[0].values()
    assert profile.include_documents


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_stopped_configure_says_that_nothing_was_saved(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)
    settings_file = tmp_path / "machine" / "backup.json"
    settings_file.parent.mkdir()
    settings_file.write_text("{broken", encoding="utf-8")
    destination = tmp_path / "dest"

    result = _invoke(
        "backup", "configure", "--destination", destination, *_flags(vaults), keys="", expect=1
    )

    assert t("backup.error.cancelled", locale=language) in result.output
    assert settings_file.read_text(encoding="utf-8") == "{broken"
    assert not destination.exists()
    assert [path.name for path in settings_file.parent.iterdir()] == ["backup.json"]


def test_a_finished_configure_still_sets_a_damaged_settings_file_aside(
    vaults: Vaults, tmp_path: Path
) -> None:
    settings_file = tmp_path / "machine" / "backup.json"
    settings_file.parent.mkdir()
    settings_file.write_text("{broken", encoding="utf-8")

    result = _invoke("backup", "configure", "--destination", tmp_path / "dest", *_flags(vaults))

    (aside,) = settings_file.parent.glob("backup.json.unreadable-*")
    assert aside.read_text(encoding="utf-8") == "{broken"
    assert aside.name in result.output.replace("\n", "")
    assert len(read_profiles()[0]) == 1


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_stopped_setup_says_that_nothing_was_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)
    vault = tmp_path / "vault"

    result = _invoke("setup", "--vault", vault, "--client", "none", keys="", expect=1)

    assert t("cli.setup.stopped", locale=language) in result.output
    assert not vault.exists()


# What an export leaves out


def _export(vaults: Vaults, target: Path, *extra: object, keys: str | None = None) -> Result:
    return _invoke("export", target, *extra, *_flags(vaults), keys=keys)


def _holds_the_manual(archive: Path) -> bool:
    with zipfile.ZipFile(archive) as bundle:
        return any(name.endswith("manual.pdf") for name in bundle.namelist())


@pytest.mark.parametrize("language", ["en", "fr"])
def test_an_export_without_a_terminal_warns_before_the_success_line(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)
    target = tmp_path / "a.zip"

    result = _export(vaults, target)

    warning = t("cli.backup.export_left_out", locale=language, count=1)
    success = t("cli.backup.exported", locale=language, path=target.resolve(), count=2)
    success = success.split(" (")[0]
    assert result.output.index(warning) < result.output.index(success)
    assert not _holds_the_manual(target)


@pytest.mark.parametrize(("keys", "taken"), [("\n", True), ("n\n", False)])
def test_an_export_in_a_terminal_asks_with_its_own_words(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    keys: str,
    taken: bool,
) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)
    target = tmp_path / "a.zip"

    result = _export(vaults, target, keys=keys)

    size = t("cli.backup.size.bytes", value="4")
    assert t("cli.backup.export_documents_question", count=1, size=size) in result.output
    assert _holds_the_manual(target) is taken
    assert (t("cli.backup.export_left_out", count=1) in result.output) is not taken


@pytest.mark.parametrize("option", ["--include-docs", "--without-docs", "--json"])
def test_an_option_or_json_skips_the_export_question(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)
    target = tmp_path / "a.zip"

    result = _export(vaults, target, option, keys="")

    assert "Put them in this archive" not in result.output
    assert _holds_the_manual(target) is (option == "--include-docs")


def test_a_stopped_export_writes_no_archive(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)
    target = tmp_path / "a.zip"

    result = _invoke("export", target, *_flags(vaults), keys="", expect=1)

    assert t("cli.backup.export_cancelled") in result.output
    assert not target.exists()


# One verdict per archive


def _files(archive: Path, *, expect: int = 0) -> int:
    report = _invoke("backup", "verify", archive, "--json", expect=expect).stdout
    return int(json.loads(report)["files"])


def _incomplete_archive(vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Export while one note cannot be read."""
    unreadable = vaults.base / "_memory" / "locked.md"
    unreadable.write_text("locked", encoding="utf-8")
    opened = Path.open

    def refuse(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.name == unreadable.name:
            raise PermissionError("locked")
        return opened(path, *args, **kwargs)

    target = tmp_path / "partial.zip"
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", refuse)
        _invoke("export", target, "--include-docs", *_flags(vaults), expect=3)
    return target


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("command", ["verify", "dry-run"])
def test_an_incomplete_archive_has_one_verdict_and_it_comes_first(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    command: str,
) -> None:
    archive = _incomplete_archive(vaults, tmp_path, monkeypatch)
    monkeypatch.setenv(ENV_CLI_LANG, language)
    arguments: list[object] = ["backup", "verify", archive]
    if command == "dry-run":
        arguments = ["import", archive, "--dry-run", "--vault", tmp_path / "v"]
        arguments += ["--memory-vault", tmp_path / "m"]

    result = _invoke(*arguments, expect=3)

    files = _files(archive, expect=3)
    path = archive.resolve()
    verdict = t("cli.backup.verdict_incomplete", locale=language, missing=1, count=files, path=path)
    assert result.output.startswith(verdict)
    assert t("cli.backup.verified", locale=language, count=files, path=path) not in result.output
    assert not (tmp_path / "v").exists()


def test_a_complete_archive_is_called_complete(vaults: Vaults, tmp_path: Path) -> None:
    target = tmp_path / "a.zip"
    _export(vaults, target, "--include-docs")

    result = _invoke("import", target, "--dry-run", "--vault", tmp_path / "v",
                     "--memory-vault", tmp_path / "m")  # fmt: skip

    path = target.resolve()
    assert result.output.startswith(t("cli.backup.verified", count=_files(target), path=path))
    assert t("cli.backup.dry_run_ok") in result.output


def test_an_archive_without_history_is_not_called_complete(vaults: Vaults, tmp_path: Path) -> None:
    target = tmp_path / "a.zip"
    _export(vaults, target, "--include-docs", "--no-history")

    result = _invoke("backup", "verify", target)

    path = target.resolve()
    assert result.output.startswith(
        t("cli.backup.verdict_partial", count=_files(target), path=path)
    )
    assert t("backup.notice.restored_without_history") in result.output


# What the list may call the last complete backup


def _configured(vaults: Vaults, destination: Path) -> Path:
    _invoke("backup", "configure", "--destination", destination, *_flags(vaults))
    _invoke("backup", "run")
    (archive,) = destination.glob("*.zip")
    return archive


def _listed(language: str, key: str) -> str:
    """The text of a headline up to its first date."""
    (profile,) = read_profiles()[0].values()
    vault = profile.memory_root or profile.vault_root
    text = t(key, locale=language, vault=vault, complete="\x00", success="")
    return text.split("\x00")[0]


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_missing_archive_is_not_called_the_last_complete_one(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    archive = _configured(vaults, tmp_path / "dest")
    archive.unlink()
    monkeypatch.setenv(ENV_CLI_LANG, language)

    result = _invoke("backup", "list")

    assert _listed(language, "cli.backup.status_missing") in result.output
    assert _listed(language, "cli.backup.status") not in result.output
    nothing = t("cli.backup.none_present", locale=language, path=(tmp_path / "dest").resolve())
    assert nothing in result.output
    report = json.loads(_invoke("backup", "list", "--json").stdout)
    assert report["vaults"][0]["last_complete"]
    assert report["archives"][0]["present"] is False


def test_an_absent_destination_is_said_absent_not_lost(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "dest"
    _configured(vaults, destination)
    shutil.rmtree(destination)

    result = _invoke("backup", "list")

    assert t("cli.backup.destination_absent", path=destination.resolve()) in result.output
    assert "NO COMPLETE ARCHIVE" not in result.output
    assert t("cli.backup.flag.unreachable") in result.output
    assert t("cli.backup.flag.missing") not in result.output


def test_an_older_archive_left_is_dated(vaults: Vaults, tmp_path: Path) -> None:
    destination = tmp_path / "dest"
    first = _configured(vaults, destination)
    (key,) = read_profiles()[0]
    later = datetime.now(UTC) + timedelta(days=1)
    run_backup(key, vaults.settings, now=later)
    (second,) = [path for path in destination.glob("*.zip") if path != first]
    second.unlink()

    result = _invoke("backup", "list")

    (older,) = [r.created for r in read_profiles()[0][key].archives if r.path == first]
    assert t("cli.backup.newest_missing", date=_local(older)) in result.output
    assert _listed("en", "cli.backup.status_missing") in result.output


def test_a_local_copy_alone_is_not_a_good_backup(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = tmp_path / "OneDrive - Acme"
    cloud.mkdir()
    monkeypatch.setenv("OneDriveCommercial", str(cloud))
    _invoke(
        "backup", "configure", "--destination", "onedrive", "--acknowledge-cleartext",
        *_flags(vaults),
    )  # fmt: skip
    _invoke("backup", "run")
    for sent in cloud.rglob("*.zip"):
        sent.unlink()

    result = _invoke("backup", "list")

    (profile,) = read_profiles()[0].values()
    (local,) = [record for record in profile.archives if record.kind == "local"]
    folder = profile.destination
    assert t("cli.backup.only_local", path=folder, copy=local.path) in result.output


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_new_computer_is_told_where_the_archives_are(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)

    result = _invoke("backup", "list", expect=1)

    assert t("backup.error.not_configured", locale=language) in result.output
    assert t("cli.backup.list_new_computer", locale=language) in result.output


# Reconfiguring keeps the destination only while its marker matches


def _destination() -> str:
    (profile,) = read_profiles()[0].values()
    return profile.destination


def test_one_option_keeps_the_marked_destination(vaults: Vaults, tmp_path: Path) -> None:
    _configured(vaults, tmp_path / "dest")

    result = _invoke("backup", "configure", "--include-docs", *_flags(vaults))

    assert t("cli.backup.destination_kept", path=_destination()) in result.output
    assert _destination() == str((tmp_path / "dest").resolve())


@pytest.mark.parametrize("damage", ["marker-gone", "other-marker"])
def test_an_unmarked_destination_is_asked_again(
    vaults: Vaults, tmp_path: Path, damage: str
) -> None:
    destination = tmp_path / "dest"
    _configured(vaults, destination)
    marker = destination / destinations_module.MARKER_NAME
    marker.unlink()
    if damage == "other-marker":
        marker.write_text("0" * 32, encoding="ascii")

    result = _invoke("backup", "configure", "--include-docs", *_flags(vaults), expect=2)

    assert "--destination" in result.output
    assert marker.exists() is (damage == "other-marker")


def test_enter_keeps_the_destination_without_a_second_question(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configured(vaults, tmp_path / "dest")
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    # Enter keeps the folder, then "n" answers the question about the documents.
    result = _invoke("backup", "configure", *_flags(vaults), keys="\nn\n")

    assert t("cli.backup.destination_kept", path=_destination()) in result.output
    assert "Send the backups to" not in result.output


@pytest.mark.parametrize("wrong", ["9", "D", "D:", "oui", "backups"])
def test_a_wrong_pick_is_asked_again(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: str
) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)
    monkeypatch.chdir(tmp_path)
    destination = tmp_path / "dest"

    result = _invoke(
        "backup", "configure", "--include-docs", *_flags(vaults),
        keys=f"{wrong}\n{destination}\ny\n",
    )  # fmt: skip

    assert t("cli.backup.destination_not_listed", answer=wrong) in result.output
    assert _destination() == str(destination.resolve())
    assert not (tmp_path / wrong.rstrip(":")).exists()


# Words people type


@pytest.mark.parametrize("arguments", [(), ("a.zip",), ("a.zip", "--vault", "v", "--force")])
def test_restore_names_the_command_and_restores_nothing(arguments: tuple[str, ...]) -> None:
    result = _invoke("restore", *arguments, expect=2)

    assert t("cli.backup.restore_hint") in result.stderr
    assert not result.stdout


def test_backup_status_is_backup_list(vaults: Vaults, tmp_path: Path) -> None:
    _configured(vaults, tmp_path / "dest")

    listed = _invoke("backup", "list", "--json").stdout
    status = _invoke("backup", "status", "--json").stdout

    assert json.loads(status) == json.loads(listed)
    assert "status" not in _invoke("backup", "--help").output.split()
    assert "restore" not in _invoke("--help").output.split()


# Refusals that say what to do


def test_a_folder_given_to_export_asks_for_a_file_name(vaults: Vaults, tmp_path: Path) -> None:
    result = _invoke("export", tmp_path, *_flags(vaults), expect=1)

    example = tmp_path.resolve() / "datacron.zip"
    expected = t("backup.error.output_is_folder", path=tmp_path.resolve(), example=example)
    assert expected in result.output
    assert not example.exists()


def test_removing_when_nothing_is_configured_names_no_command(vaults: Vaults) -> None:
    result = _invoke("backup", "configure", "--remove", *_flags(vaults), expect=2)

    assert t("cli.backup.remove_none_configured") in result.output
    assert "exact command" not in result.output


def test_removing_an_unknown_vault_does_not_announce_a_command_it_lacks(
    vaults: Vaults, tmp_path: Path
) -> None:
    _configured(vaults, tmp_path / "dest")

    result = _invoke("backup", "configure", "--remove", "--vault", tmp_path / "x", expect=2)

    assert t("cli.backup.remove_none_matching") in result.output
    assert "exact command" not in result.output
    assert len(read_profiles()[0]) == 1


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_a_damaged_archive_says_what_to_do_without_the_list_of_this_computer(
    locale: str,
) -> None:
    """Restoring happens on a new computer too, where 'backup list' is empty."""
    for key in ("corrupt", "archive_missing", "invalid_manifest", "entries_differ",
                "content_differs", "config_invalid", "identities_invalid"):  # fmt: skip
        text = t(f"backup.error.{key}", locale=locale)
        assert "datacron-*.zip" in text, key
        assert "backup list" not in text, key


# What a verdict cannot prove


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("command", ["verify", "dry-run"])
def test_an_export_without_the_other_files_is_never_called_whole(
    vaults: Vaults,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    command: str,
) -> None:
    target = tmp_path / "a.zip"
    _export(vaults, target, "--without-docs")
    monkeypatch.setenv(ENV_CLI_LANG, language)
    arguments: list[object] = ["backup", "verify", target]
    if command == "dry-run":
        arguments = ["import", target, "--dry-run", "--vault", tmp_path / "v"]
        arguments += ["--memory-vault", tmp_path / "m"]

    result = _invoke(*arguments)

    # The paths of this test are not part of what is claimed.
    said = result.output.replace(str(tmp_path.resolve()), "").casefold()
    assert "complete" not in said
    assert "compl\u00e8te" not in said
    path = target.resolve()
    assert result.output.startswith(
        t("cli.backup.verified", locale=language, count=_files(target), path=path)
    )


def test_an_incomplete_export_says_so_before_the_success_line(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results: list[Result] = []
    invoke = CliRunner.invoke

    def keep(*args: Any, **kwargs: Any) -> Result:
        results.append(invoke(*args, **kwargs))
        return results[-1]

    with monkeypatch.context() as patch:
        patch.setattr(CliRunner, "invoke", keep)
        _incomplete_archive(vaults, tmp_path, monkeypatch)

    (result,) = results
    success = t("cli.backup.exported", path="\x00", count=0).split("\x00")[0]
    missing = t("cli.backup.incomplete", count=1)
    assert result.output.index(missing) < result.output.index(success)


def _with_a_broken_config(archive: Path, target: Path) -> Path:
    """Rewrite the archive with a VAULT.yaml that does not load, its digest matching."""
    with zipfile.ZipFile(archive) as bundle:
        members = {name: bundle.read(name) for name in bundle.namelist()}
    (config,) = [name for name in members if name.endswith("VAULT.yaml")]
    broken = b"[unclosed"
    old = hashlib.sha256(members[config]).hexdigest()
    old_size = len(members[config])
    members[config] = broken
    (manifest_name,) = [name for name, data in members.items() if old.encode() in data
                        and name.endswith(".json")]  # fmt: skip
    manifest = json.loads(members[manifest_name])
    for entry in manifest["files"]:
        if entry["sha256"] == old and entry["size"] == old_size:
            entry["sha256"] = hashlib.sha256(broken).hexdigest()
            entry["size"] = len(broken)
    members[manifest_name] = (json.dumps(manifest, indent=1) + "\n").encode("ascii")
    with zipfile.ZipFile(target, "w") as bundle:
        for name, data in members.items():
            bundle.writestr(name, data)
    return target


def test_verifying_a_damaged_config_points_to_another_archive(
    vaults: Vaults, tmp_path: Path
) -> None:
    good = tmp_path / "a.zip"
    _export(vaults, good)

    result = _invoke("backup", "verify", _with_a_broken_config(good, tmp_path / "b.zip"), expect=1)

    assert "VAULT.yaml does not load" in result.output
    assert "datacron-*.zip" in result.output


@pytest.mark.parametrize("language", ["en", "fr"])
def test_an_essential_file_left_out_does_not_only_blame_a_program(language: str) -> None:
    text = t("backup.error.essential_unreadable", locale=language, path="p", reason="link")

    assert ("is not a link" if language == "en" else "pas un lien") in text


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_folder_never_set_up_is_sent_to_setup(language: str) -> None:
    text = t("backup.error.not_a_vault", locale=language, path="p")

    assert "'datacron setup'" in text


# What else the list may not claim


def _local(stamp: str, language: str = "en") -> str:
    """The local day and time a person reads for a stored timestamp."""
    moment = datetime.fromisoformat(stamp).astimezone()
    if language == "fr":
        return f"{moment:%d/%m/%Y} à {moment:%H:%M}"
    return f"{moment:%d %b %Y}, {moment:%H:%M}"


def _headline(language: str, key: str) -> str:
    (profile,) = read_profiles()[0].values()
    return t(
        key,
        locale=language,
        vault=profile.memory_root or profile.vault_root,
        complete=_local(profile.last_complete or "", language),
        success=_local(profile.last_success or "", language),
    )


def _later_run(vaults: Vaults, days: int) -> None:
    (key,) = read_profiles()[0]
    run_backup(key, vaults.settings, now=datetime.now(UTC) + timedelta(days=days))


def _created(archive: Path) -> str:
    (profile,) = read_profiles()[0].values()
    (created,) = [record.created for record in profile.archives if record.path == archive]
    return created


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_only_archive_gone_is_said_missing(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    _configured(vaults, tmp_path / "dest").unlink()
    monkeypatch.setenv(ENV_CLI_LANG, language)

    result = _invoke("backup", "list")

    headline = _headline(language, "cli.backup.status_missing")
    assert headline in result.output
    assert ("is missing" if language == "en" else "est introuvable") in headline


def test_a_record_forgotten_by_rotation_still_counts_as_missing(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "dest"
    first = _configured(vaults, destination)
    _later_run(vaults, 1)
    (second,) = [path for path in destination.glob("*.zip") if path != first]
    second.unlink()
    opened = Path.open

    def refuse(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.name == "alpha.md":
            raise PermissionError("locked")
        return opened(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", refuse)
        _later_run(vaults, 2)
    (profile,) = read_profiles()[0].values()
    assert second not in [record.path for record in profile.archives]

    result = _invoke("backup", "list")

    assert _headline("en", "cli.backup.status_missing") in result.output
    assert t("cli.backup.newest_missing", date=_local(_created(first))) in result.output


@pytest.mark.parametrize("language", ["en", "fr"])
def test_another_folder_at_the_destination_is_not_a_loss(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    destination = tmp_path / "dest"
    _configured(vaults, destination)
    shutil.rmtree(destination)
    destination.mkdir()
    monkeypatch.setenv(ENV_CLI_LANG, language)

    result = _invoke("backup", "list")

    path = destination.resolve()
    assert t("cli.backup.destination_other", locale=language, path=path) in result.output
    assert _headline(language, "cli.backup.status_recorded") in result.output
    assert t("cli.backup.none_present", locale=language, path=path) not in result.output
    assert t("cli.backup.flag.other_folder", locale=language) in result.output
    assert t("cli.backup.flag.missing", locale=language) not in result.output


def _moved(vaults: Vaults, tmp_path: Path) -> Path:
    """One archive in a first folder, then another destination; return the first archive."""
    first = _configured(vaults, tmp_path / "first")
    _invoke("backup", "configure", "--destination", tmp_path / "second", *_flags(vaults))
    return first


def test_an_archive_of_a_former_folder_is_named_with_its_path(
    vaults: Vaults, tmp_path: Path
) -> None:
    first = _moved(vaults, tmp_path)
    _later_run(vaults, 1)
    (second,) = (tmp_path / "second").glob("*.zip")
    second.unlink()

    result = _invoke("backup", "list")

    path = (tmp_path / "second").resolve()
    assert _headline("en", "cli.backup.status_missing") in result.output
    assert t("cli.backup.in_former_folder", path=path, archive=first) in result.output
    assert t("cli.backup.newest_missing", date=_local(_created(first))) not in result.output


def _move_to_a_synced_folder(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Send the next archives to a synced folder, which keeps complete copies here."""
    cloud = tmp_path / "OneDrive - Acme"
    cloud.mkdir()
    monkeypatch.setenv("OneDriveCommercial", str(cloud))
    _invoke(
        "backup", "configure", "--destination", "onedrive", "--acknowledge-cleartext",
        *_flags(vaults),
    )  # fmt: skip
    return cloud


def _local_copies() -> list[Path]:
    (profile,) = read_profiles()[0].values()
    records = sorted(profile.archives, key=lambda record: record.created)
    return [record.path for record in records if record.kind == "local"]


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_newer_local_copy_is_named_before_an_archive_of_a_former_folder(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    first = _configured(vaults, tmp_path / "first")
    cloud = _move_to_a_synced_folder(vaults, tmp_path, monkeypatch)
    _later_run(vaults, 1)
    for sent in cloud.rglob("*.zip"):
        sent.unlink()
    monkeypatch.setenv(ENV_CLI_LANG, language)

    result = _invoke("backup", "list")

    (profile,) = read_profiles()[0].values()
    (copy,) = _local_copies()
    path = profile.destination
    assert _headline(language, "cli.backup.status_missing_at_destination") in result.output
    assert t("cli.backup.local_copy_present", locale=language, path=copy) in result.output
    former = t("cli.backup.in_former_folder", locale=language, path=path, archive=first)
    assert former not in result.output
    # The folder in use holds none, and the command that fills it is given.
    assert t("cli.backup.none_present", locale=language, path=path) in result.output


def test_an_older_local_copy_is_not_said_to_be_the_one_missing_at_the_destination(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = _move_to_a_synced_folder(vaults, tmp_path, monkeypatch)
    _invoke("backup", "run")
    (copy,) = _local_copies()
    destination = tmp_path / "plain"
    _configured(vaults, destination)
    _later_run(vaults, 1)
    for sent in [*destination.rglob("*.zip"), *cloud.rglob("*.zip")]:
        sent.unlink()

    result = _invoke("backup", "list")

    assert _headline("en", "cli.backup.status_missing") in result.output
    assert _headline("en", "cli.backup.status_missing_at_destination") not in result.output
    assert t("cli.backup.only_local", path=destination.resolve(), copy=copy) in result.output


def test_a_newer_local_copy_is_named_beside_an_older_archive_of_the_destination(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = _move_to_a_synced_folder(vaults, tmp_path, monkeypatch)
    _invoke("backup", "run")
    (first,) = cloud.rglob("*.zip")
    _later_run(vaults, 1)
    (second,) = [path for path in cloud.rglob("*.zip") if path != first]
    second.unlink()

    result = _invoke("backup", "list")

    newest = _local_copies()[-1]
    assert _headline("en", "cli.backup.status_missing_at_destination") in result.output
    assert t("cli.backup.local_copy_present", path=newest) in result.output
    assert t("cli.backup.newest_missing", date=_local(_created(first))) in result.output


def test_the_french_moved_backup_sentence_repeats_its_preposition() -> None:
    text = t("doctor_check.backup_moved_summary", locale="fr", old="x")

    assert "porte encore sur x, pas sur le vault mémoire utilisé" in text


@pytest.mark.parametrize("language", ["en", "fr"])
def test_an_archive_that_failed_its_check_does_not_count(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    archive = _configured(vaults, tmp_path / "dest")
    archive.write_bytes(bytes(archive.stat().st_size))
    _invoke("backup", "verify", archive, expect=1)
    monkeypatch.setenv(ENV_CLI_LANG, language)

    result = _invoke("backup", "list")

    assert _headline(language, "cli.backup.status_damaged") in result.output
    assert t("cli.backup.failed_check", locale=language, path=archive) in result.output
    path = (tmp_path / "dest").resolve()
    assert t("cli.backup.none_usable", locale=language, path=path) in result.output


# Questions come after the refusals, where they can be seen


def test_a_refused_output_is_said_before_the_question(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)
    target = tmp_path / "a.zip"
    target.write_bytes(b"kept")

    result = _invoke("export", target, *_flags(vaults), keys="", expect=1)

    assert t("backup.error.output_exists", path=target.resolve()) in result.output
    assert "Put them in this archive" not in result.output
    assert target.read_bytes() == b"kept"


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_export_question_stays_visible_with_a_redirected_output(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    result = _export(vaults, tmp_path / "a.zip", keys="\n")

    size = t("cli.backup.size.bytes", locale=language, value="4")
    question = t("cli.backup.export_documents_question", locale=language, count=1, size=size)
    assert question in result.stderr
    assert question not in result.stdout


@pytest.mark.parametrize("interactive", [True, False])
def test_damaged_settings_are_said_before_the_first_question(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interactive: bool
) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: interactive)
    settings_file = tmp_path / "machine" / "backup.json"
    settings_file.parent.mkdir()
    settings_file.write_text("{broken", encoding="utf-8")

    result = _invoke(
        "backup", "configure", "--include-docs", *_flags(vaults),
        keys="", expect=1 if interactive else 2,
    )  # fmt: skip

    notice = t("backup.notice.settings_unreadable")
    asked = t("cli.backup.destination_prompt") if interactive else "--destination"
    assert result.output.index(notice) < result.output.index(asked)
    assert settings_file.read_text(encoding="utf-8") == "{broken"


_TARGET = ClientTarget("cursor", "Cursor", "user", Path("mcp.json"), "json-mcpservers")


@pytest.mark.parametrize("language", ["en", "fr"])
def test_a_stopped_unregister_removes_nothing(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, language)
    removed: list[object] = []
    monkeypatch.setattr(cli, "discover_unregistration_targets", lambda **_kwargs: [_TARGET])
    # The file holds a Datacron entry, so there is something to ask about.
    monkeypatch.setattr(cli, "read_datacron_env", lambda _target: {})
    monkeypatch.setattr(cli, "unregister_targets", removed.append)

    result = _invoke("unregister", "--scope", "user", keys="", expect=1)

    assert t("cli.setup.stopped", locale=language) in result.output
    assert not removed
