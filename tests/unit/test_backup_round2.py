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
"""Targets Windows reads otherwise, plain paths in messages, and long restored paths."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import shutil
import sys
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest

from datacron import cli_backup
from datacron.backup import BackupError
from datacron.backup import restore as restore_module
from datacron.backup import runner as runner_module
from datacron.backup.archive import snapshot_vault, write_archive
from datacron.backup.destinations import resolve_destination
from datacron.backup.restore import import_archive
from datacron.backup.status import failure_of
from datacron.companion import backups
from datacron.core import paths
from datacron.core.config import Settings
from datacron.i18n import t

from .backup_vaults import Vaults, make_vaults
from .test_backup_archive import _rewrite
from .test_backup_reliability import _configure, _invoke, _profile

_ON_WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")
_PREFIX = "\\\\?\\"


@pytest.fixture(autouse=True)
def _no_real_onedrive(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)


def _archive(root: Path, *, dual: bool = False) -> Path:
    source = make_vaults(root / "s", dual=dual)
    source.write("_memory/short.md", "# Short\n")
    with snapshot_vault(source.sources()) as snapshot:
        write_archive(snapshot, root / "a.zip", include_history=False)
    return root / "a.zip"


def _listing(root: Path) -> list[str]:
    return sorted(os.listdir(f"{_PREFIX}{root}"))


# A target in which a folder name ends with a space or a dot.


@_ON_WINDOWS
@pytest.mark.parametrize("form", ["", _PREFIX], ids=["plain", "prefixed"])
@pytest.mark.parametrize("below", ["docs", ""], ids=["parent", "leaf"])
def test_an_existing_folder_ending_in_a_dot_is_refused(
    tmp_path: Path, below: str, form: str
) -> None:
    archive = _archive(tmp_path)
    os.mkdir(f"{_PREFIX}{tmp_path}\\Acme Inc.")
    before = _listing(tmp_path)
    target = f"{form}{tmp_path}\\Acme Inc." + (f"\\{below}" if below else "")

    with pytest.raises(BackupError) as refused:
        import_archive(archive, Path(target), None, Settings())

    assert refused.value.key == "backup.error.target_trailing"
    assert _PREFIX not in str(refused.value.params)
    assert _listing(tmp_path) == before
    assert os.listdir(f"{_PREFIX}{tmp_path}\\Acme Inc.") == []


@_ON_WINDOWS
def test_an_existing_empty_folder_ending_in_a_space_is_refused(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    os.mkdir(f"{_PREFIX}{tmp_path}\\Restore ")
    before = _listing(tmp_path)

    with pytest.raises(BackupError) as refused:
        import_archive(archive, Path(f"{_PREFIX}{tmp_path}\\Restore "), None, Settings())

    assert refused.value.key == "backup.error.target_trailing"
    assert _listing(tmp_path) == before


@_ON_WINDOWS
@pytest.mark.parametrize("name", ["memory ", "memory."])
def test_the_memory_target_is_held_to_the_same_rule(tmp_path: Path, name: str) -> None:
    archive = _archive(tmp_path, dual=True)
    before = _listing(tmp_path)

    with pytest.raises(BackupError) as refused:
        import_archive(archive, tmp_path / "docs", tmp_path / name / "m", Settings())

    assert refused.value.key == "backup.error.target_trailing"
    assert _listing(tmp_path) == before


def test_dots_as_whole_names_and_a_relative_target_still_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _archive(tmp_path)
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    for target in (Path("."), Path("../work"), Path("./here")):
        dry = import_archive(archive, target, None, Settings(), dry_run=True)
        assert dry.vault_root == target.resolve()

    result = import_archive(archive, Path("../work/../made"), None, Settings())

    assert result.vault_root == (tmp_path / "made").resolve()
    assert (tmp_path / "made" / "_memory" / "short.md").is_file()


# No message shows the prefix of a long path.


def _refusal(path: Path) -> PermissionError:
    # The prefix stands before a drive or a share only: elsewhere, a drive is named.
    named = path if sys.platform == "win32" else PureWindowsPath("C:/") / path.name
    return PermissionError(13, "refused", f"{_PREFIX}{named}")


def _assert_plain(text: str) -> None:
    assert "refused" in text
    # Neither the prefix nor the form repr gives it.
    assert "?" not in text, text


@pytest.mark.parametrize(
    "failure",
    [
        _refusal(Path("C:\\long\\note.md")),
        PermissionError(13, "refused", f"{_PREFIX}UNC\\server\\share\\note.md"),
        ValueError(f"refused: {_refusal(Path('C:/long/note.md'))}"),
        RuntimeError(f"refused: {_PREFIX}C:\\long"),
    ],
    ids=["drive", "share", "inside_a_value_error", "unforeseen"],
)
def test_a_recorded_failure_names_plain_paths(failure: Exception) -> None:
    _key, params = failure_of(failure)

    _assert_plain(params["detail"])


@pytest.mark.parametrize("kind", [PermissionError, ValueError])
def test_a_command_names_plain_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: type[Exception]
) -> None:
    def fail(*_: object, **__: object) -> None:
        failure = _refusal(tmp_path / "note.md")
        raise failure if kind is PermissionError else kind(str(failure))

    monkeypatch.setattr(cli_backup, "import_archive", fail)

    done = _invoke("import", str(tmp_path / "a.zip"), "--vault", str(tmp_path / "n"), expect=1)

    _assert_plain(done.output)


def test_the_panel_check_names_plain_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_target: str) -> None:
        raise _refusal(tmp_path / "a.zip")

    monkeypatch.setattr(backups, "verify_named_archive", fail)
    outcome: dict[str, Any] = {}

    backups._check(tmp_path / "a.zip", "en", outcome)

    _assert_plain(outcome["reason"])


def test_a_failed_publication_names_plain_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _configured(tmp_path)

    def fail(*_: object, **__: object) -> None:
        raise _refusal(source.base / "note.md")

    monkeypatch.setattr(runner_module, "_publish", fail)

    done = _invoke("backup", "run", expect=1)

    _assert_plain(done.output)
    _assert_plain(_profile().last_error_params["detail"])


def test_a_failed_rotation_names_plain_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configured(tmp_path)
    _invoke("backup", "run")
    real = Path.unlink

    def fail(path: Path, missing_ok: bool = False) -> None:
        if path.name.startswith("datacron-") and path.suffix == ".zip":
            raise _refusal(path)
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(runner_module, "expired", lambda records, **_: records[:1])
    monkeypatch.setattr(Path, "unlink", fail)

    done = _invoke("backup", "run")

    _assert_plain(done.output)


@pytest.mark.parametrize("step", ["rebuild_index_atomic", "run_setup"])
def test_what_fails_after_a_restore_names_plain_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    archive = _archive(tmp_path)

    def fail(*_: object, **__: object) -> None:
        raise _refusal(tmp_path / "n" / "note.md")

    monkeypatch.setattr(cli_backup, step, fail)
    extra = ["--client", "claude-code"] if step == "run_setup" else []

    code = 1 if step == "run_setup" else 0

    done = _invoke(
        "import", str(archive), "--vault", str(tmp_path / "n"), *extra, "--json", expect=code
    )

    body = json.loads(done.stdout)
    said = body["index_error"] if step == "rebuild_index_atomic" else body["client_messages"][0]
    _assert_plain(said)


def _configured(root: Path) -> Vaults:
    source = make_vaults(root / "s")
    source.write("_memory/short.md", "# Short\n")
    _configure(source, root / "dest")
    return source


# Restored files whose path is too long for this Windows.


def _deep(root: Path) -> Path:
    """Return a target under which every file is over the limit."""
    return root / ("t" * 120) / ("u" * 130)


def _delete_deep(root: Path) -> None:
    shutil.rmtree(paths.extended_length_path(root / ("t" * 120)), ignore_errors=True)


@pytest.mark.parametrize(("off", "deep"), [(True, True), (True, False), (False, True)])
def test_the_import_counts_what_plain_programs_cannot_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: bool, deep: bool
) -> None:
    archive = _archive(tmp_path, dual=True)
    monkeypatch.setattr(restore_module, "long_paths_off", lambda: off)
    base = _deep(tmp_path) if deep else tmp_path / "r"
    try:
        result = import_archive(archive, base / "docs", base / "memory", Settings())

        expected = len(result.manifest.files) if off and deep else 0
        assert result.over_path_limit == expected
    finally:
        _delete_deep(tmp_path)


@pytest.mark.parametrize("off", [True, False])
def test_the_import_says_what_plain_programs_cannot_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: bool
) -> None:
    archive = _archive(tmp_path)
    monkeypatch.setattr(restore_module, "long_paths_off", lambda: off)
    try:
        said = _invoke("import", str(archive), "--vault", str(_deep(tmp_path) / "a"))
        body = json.loads(
            _invoke("import", str(archive), "--vault", str(_deep(tmp_path) / "b"), "--json").stdout
        )

        count = body["files"] if off else 0
        assert body["over_path_limit"] == count
        sentence = t("backup.notice.long_paths", count=body["files"])
        assert (sentence in said.output) is off
    finally:
        _delete_deep(tmp_path)


def test_a_path_is_measured_as_windows_counts_it() -> None:
    assert not paths.is_over_path_limit("a" * 259)
    assert paths.is_over_path_limit("a" * 260)
    # Two units for one character outside the first plane.
    assert paths.is_over_path_limit("a" * 258 + "\U0001f600")


def test_long_paths_are_not_said_off_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(ctypes, "WinDLL", raising=False)

    assert paths.long_paths_off() is False


@_ON_WINDOWS
def test_nothing_is_said_when_windows_cannot_be_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctypes, "WinDLL", lambda _name: object())

    assert paths.long_paths_off() is False


# A newer format is not a failed check, in the panel either.


def test_the_panel_does_not_hold_a_newer_format_as_failed(tmp_path: Path) -> None:
    _configured(tmp_path)
    _invoke("backup", "run")
    record = _profile().archives[0]

    def newer(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        manifest["format_version"] = 99

    _rewrite(record.path, tmp_path / "newer.zip", newer)
    record.path.write_bytes((tmp_path / "newer.zip").read_bytes())
    check = backups._Check(record, "en")

    check.run()

    assert check.outcome["status"] == "failed"
    assert record.path not in backups._FAILED
    record.path.write_bytes(b"not a zip")
    try:
        backups._Check(record, "en").run()
        assert record.path in backups._FAILED
    finally:
        backups._FAILED.discard(record.path)


@pytest.mark.parametrize("prefix", [_PREFIX, f"{_PREFIX}UNC\\"], ids=["drive", "share"])
def test_a_refusal_of_a_backup_holds_plain_paths(prefix: str) -> None:
    rest = "C:\\deep\\a.zip" if prefix == _PREFIX else "server\\share\\a.zip"
    plain = rest if prefix == _PREFIX else f"\\\\{rest}"

    refusal = BackupError("backup.error.archive_missing", path=f"{prefix}{rest}")
    given_as_a_path = BackupError("backup.error.output_exists", path=Path(f"{prefix}{rest}"))

    assert refusal.params["path"] == plain
    assert str(given_as_a_path.params["path"]) == plain
    assert "?" not in str(refusal)


@pytest.mark.skipif(sys.platform != "win32", reason="the prefix of Windows")
@pytest.mark.parametrize("damaged", [False, True], ids=["missing", "damaged"])
def test_an_archive_typed_with_the_prefix_is_named_plain(tmp_path: Path, damaged: bool) -> None:
    archive = tmp_path / "a.zip"
    if damaged:
        archive.write_bytes(b"not a ZIP")

    done = _invoke("backup", "verify", f"{_PREFIX}{archive}", expect=1)

    assert str(archive) in done.output.replace("\n", "")
    assert _PREFIX not in done.output


# A path typed with the prefix: named plain on success, and judged like the plain one.


@_ON_WINDOWS
def test_successes_name_a_typed_archive_plain(tmp_path: Path) -> None:
    source = _configured(tmp_path)
    flags = ["--vault", source.vault]
    first, second = tmp_path / "first.zip", tmp_path / "second.zip"

    text = _invoke("export", f"{_PREFIX}{first}", *flags, "--without-docs").output
    exported = _invoke("export", f"{_PREFIX}{second}", *flags, "--without-docs", "--json")
    checked = _invoke("backup", "verify", f"{_PREFIX}{first}").output
    as_json = _invoke("backup", "verify", f"{_PREFIX}{first}", "--json")
    dry = ["import", f"{_PREFIX}{first}", "--vault", f"{_PREFIX}{tmp_path}\\new", "--dry-run"]
    imported = _invoke(*dry).output
    imported_json = _invoke(*dry, "--json").output

    for output, named in ((text, first), (checked, first), (imported, first)):
        assert str(named) in output.replace("\n", "")
    assert json.loads(exported.stdout)["archive"] == str(second)
    assert json.loads(as_json.stdout)["archive"] == str(first)
    for output in (text, exported.output, checked, as_json.output, imported, imported_json):
        assert "?" not in output


@_ON_WINDOWS
def test_an_export_into_the_vault_is_refused_with_the_prefix_too(tmp_path: Path) -> None:
    source = _configured(tmp_path)
    inside = source.vault / "inside.zip"

    done = _invoke(
        "export", f"{_PREFIX}{inside}", "--vault", source.vault, "--without-docs", expect=1
    )

    expected = t("backup.error.inside_vault", path=str(inside), vault=str(source.vault))
    assert expected.replace("\n", "") in done.output.replace("\n", "")
    assert not inside.exists()


@_ON_WINDOWS
def test_a_destination_in_the_vault_is_refused_with_the_prefix_too(tmp_path: Path) -> None:
    source = _configured(tmp_path)
    inside = source.vault / "saves"

    done = _invoke(
        "backup",
        "configure",
        "--destination",
        f"{_PREFIX}{inside}",
        "--vault",
        source.vault,
        expect=1,
    )

    expected = t("backup.error.inside_vault", path=str(inside), vault=str(source.vault))
    assert expected.replace("\n", "") in done.output.replace("\n", "")
    assert not inside.exists()


@_ON_WINDOWS
def test_a_destination_typed_with_the_prefix_is_the_plain_folder(tmp_path: Path) -> None:
    folder = tmp_path / "saves"

    assert resolve_destination(f"{_PREFIX}{folder}") == folder
    # A volume has no plain form: the prefix is part of its name.
    volume = f"{_PREFIX}Volume{{00000000-0000-0000-0000-000000000000}}\\saves"
    assert str(resolve_destination(volume)) == volume


@pytest.mark.parametrize(
    ("language", "listed", "way_out", "destination"),
    [
        ("en", "over_path_limit", "To avoid it", "The destination of a backup"),
        ("fr", "over_path_limit", "Pour l'éviter", "La destination d'une sauvegarde"),
    ],
)
def test_the_way_out_follows_the_count_of_long_files(
    language: str, listed: str, way_out: str, destination: str
) -> None:
    page = Path(__file__).parents[2] / "docs" / language / "backup-and-transfer.md"
    text = page.read_text(encoding="utf-8")

    assert text.index(listed) < text.index(way_out) < text.index(destination)


@pytest.mark.parametrize("off", [True, False])
def test_a_dry_run_counts_what_plain_programs_would_not_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: bool
) -> None:
    archive = _archive(tmp_path, dual=True)
    monkeypatch.setattr(restore_module, "long_paths_off", lambda: off)
    base = _deep(tmp_path)
    targets = ["--vault", str(base / "docs"), "--memory-vault", str(base / "memory")]

    said = _invoke("import", str(archive), *targets, "--dry-run")
    body = json.loads(_invoke("import", str(archive), *targets, "--dry-run", "--json").stdout)

    assert not (tmp_path / ("t" * 120)).exists()
    assert body["over_path_limit"] == (body["files"] if off else 0)
    expected = t("backup.notice.long_paths_expected", count=body["files"])
    assert (expected in said.output) is off
    assert t("backup.notice.long_paths", count=body["files"]) not in said.output


@_ON_WINDOWS
def test_the_log_of_an_import_shows_plain_paths(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    archive = _archive(tmp_path)

    with caplog.at_level(logging.INFO):
        import_archive(archive, tmp_path / "r", None, Settings())

    assert "already present" in caplog.text
    assert _PREFIX not in caplog.text


@pytest.mark.parametrize(("off", "deep"), [(True, False), (False, True)])
def test_an_index_failure_not_explained_by_the_length_keeps_its_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: bool, deep: bool
) -> None:
    archive = _archive(tmp_path)
    monkeypatch.setattr(cli_backup, "long_paths_off", lambda: off, raising=False)

    async def fail(*_: object, **__: object) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(cli_backup, "rebuild_index_atomic", fail)
    target = _deep(tmp_path) / "a" if deep else tmp_path / "r"
    try:
        said = _invoke("import", str(archive), "--vault", str(target))

        assert t("backup.notice.index_failed", detail="no space left") in said.output
    finally:
        _delete_deep(tmp_path)
