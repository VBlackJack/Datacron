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
"""Private files and folders are never readable by another account, even briefly."""

from __future__ import annotations

import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from datacron.config_contract import write_companion_profile_cas
from datacron.core import logger as logger_module
from datacron.core.config import Settings
from datacron.core.durability import atomic_durable_write
from datacron.core.logger import configure_logging, shutdown_logging
from datacron.installers.foreign_files import keep_backup

_PRIVATE_FILE = 0o600
_PRIVATE_FOLDER = 0o700
_SHARED_FILE = 0o644
_posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """Record the files created through ``os.open`` with the rights asked for."""
    asked: list[tuple[str, int]] = []
    real = os.open

    def record(path: Any, flags: int, mode: int = 0o777, **kwargs: Any) -> int:
        if flags & os.O_CREAT:
            asked.append((Path(path).name, mode))
        return real(path, flags, mode, **kwargs)

    monkeypatch.setattr(os, "open", record)
    return asked


@pytest.fixture
def chmods(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    asked: list[tuple[str, int]] = []
    real = os.chmod

    def record(path: Any, mode: int, *args: Any, **kwargs: Any) -> None:
        asked.append((Path(path).name, mode))
        real(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", record)
    return asked


# --- companion.json ---------------------------------------------------------


def _write_profile(target: Path, **kwargs: Any) -> str:
    values = {"ui_language": "fr", "vault_path": str(target.parent / "vault")}
    return write_companion_profile_cas(values, path=target, **kwargs).content_hash


def test_only_a_new_panel_profile_is_made_private(
    tmp_path: Path, chmods: list[tuple[str, int]]
) -> None:
    target = tmp_path / "machine" / "companion.json"

    first = _write_profile(target, expect_absent=True)
    assert ("companion.json", _PRIVATE_FILE) in chmods

    chmods.clear()
    _write_profile(target, expected_hash=first)
    assert ("companion.json", _PRIVATE_FILE) not in chmods


@_posix_only
def test_the_panel_profile_has_private_rights_and_then_keeps_its_own(tmp_path: Path) -> None:
    target = tmp_path / "machine" / "companion.json"

    first = _write_profile(target, expect_absent=True)
    assert _mode(target) == _PRIVATE_FILE

    target.chmod(_SHARED_FILE)
    _write_profile(target, expected_hash=first)
    assert _mode(target) == _SHARED_FILE


# --- the temporary file of a replacement ------------------------------------


def test_the_temporary_file_of_an_existing_file_is_created_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: list[tuple[str, int]]
) -> None:
    target = tmp_path / "private.json"
    target.write_bytes(b"old")
    monkeypatch.setattr(sys, "platform", "linux")

    atomic_durable_write(target, b"new")

    created = [mode for name, mode in opened if name.endswith(".tmp")]
    assert created == [_PRIVATE_FILE]
    assert target.read_bytes() == b"new"


@pytest.mark.parametrize(("platform", "exists"), [("linux", False), ("win32", True)])
def test_other_temporary_files_are_created_as_before(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: list[tuple[str, int]],
    platform: str,
    exists: bool,
) -> None:
    target = tmp_path / "note.md"
    if exists:
        target.write_bytes(b"old")
    monkeypatch.setattr(sys, "platform", platform)

    atomic_durable_write(target, b"new")

    assert [mode for name, mode in opened if name.endswith(".tmp")] == []
    assert target.read_bytes() == b"new"


@_posix_only
@pytest.mark.parametrize("original", [_PRIVATE_FILE, _SHARED_FILE])
def test_the_content_is_never_wider_than_the_owner_while_replacing(
    tmp_path: Path, original: int
) -> None:
    target = tmp_path / "private.json"
    target.write_bytes(b"old")
    target.chmod(original)
    seen: list[int] = []

    def look(point: str) -> None:
        if point == "after_temp_write":
            (temporary,) = tmp_path.glob(".private.json.*.tmp")
            seen.append(_mode(temporary))

    atomic_durable_write(target, b"new", fault_injector=look)

    assert seen == [_PRIVATE_FILE]
    assert _mode(target) == original


def test_an_original_removed_during_the_replacement_keeps_its_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chmods: list[tuple[str, int]]
) -> None:
    target = tmp_path / "note.md"
    target.write_bytes(b"old")
    target.chmod(_SHARED_FILE)
    # Windows reports its own bits for the file, so the expected mode is read back.
    original = _mode(target)
    monkeypatch.setattr(sys, "platform", "linux")

    def remove(point: str) -> None:
        if point == "after_temp_write":
            target.unlink()

    atomic_durable_write(target, b"new", fault_injector=remove)

    assert [mode for name, mode in chmods if name.endswith(".tmp")] == [original]
    assert _mode(target) == original
    assert target.read_bytes() == b"new"


# --- the copy kept aside ----------------------------------------------------


@pytest.fixture
def copies(monkeypatch: pytest.MonkeyPatch) -> list[bytes | None]:
    """Record what the destination holds when the content copy starts."""
    before: list[bytes | None] = []
    real = shutil.copy2

    def look(source: Any, target: Any, **kwargs: Any) -> Any:
        path = Path(target)
        before.append(path.read_bytes() if path.exists() else None)
        return real(source, target, **kwargs)

    monkeypatch.setattr(shutil, "copy2", look)
    return before


def test_the_copy_is_created_private_before_the_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: list[tuple[str, int]],
    copies: list[bytes | None],
) -> None:
    source = tmp_path / "claude.json"
    source.write_bytes(b"token")
    monkeypatch.setattr(sys, "platform", "linux")

    copy = keep_backup(source)

    assert (copy.name, _PRIVATE_FILE) in opened
    assert copies == [b""]
    assert copy.read_bytes() == b"token"


def test_windows_copies_as_before(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: list[tuple[str, int]],
    copies: list[bytes | None],
) -> None:
    source = tmp_path / "claude.json"
    source.write_bytes(b"token")
    monkeypatch.setattr(sys, "platform", "win32")

    copy = keep_backup(source)

    assert (copy.name, _PRIVATE_FILE) not in opened
    assert copies == [None]
    assert copy.read_bytes() == b"token"


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_a_copy_that_fails_half_way_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    source = tmp_path / "claude.json"
    source.write_bytes(b"token")

    def cut(_source: Any, target: Any, **_kwargs: Any) -> None:
        Path(target).write_bytes(b"to")
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copy2", cut)
    monkeypatch.setattr(sys, "platform", platform)

    with pytest.raises(OSError, match="disk full"):
        keep_backup(source)

    assert [entry.name for entry in tmp_path.glob("claude*")] == ["claude.json"]


@_posix_only
def test_the_copy_is_private_until_it_takes_the_rights_of_the_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "claude.json"
    source.write_bytes(b"token")
    source.chmod(_SHARED_FILE)
    os.utime(source, (1_000_000, 1_000_000))
    seen: list[tuple[bytes, int]] = []
    real = shutil.copystat

    def look(origin: Any, target: Any, **kwargs: Any) -> None:
        seen.append((Path(target).read_bytes(), _mode(Path(target))))
        real(origin, target, **kwargs)

    monkeypatch.setattr(shutil, "copystat", look)

    copy = keep_backup(source)

    assert seen == [(b"token", _PRIVATE_FILE)]
    assert _mode(copy) == _SHARED_FILE
    assert copy.stat().st_mtime == 1_000_000


# --- the folder of the log --------------------------------------------------


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, int]]:
    asked: list[tuple[Path, int]] = []
    real = Path.mkdir

    def record(self: Path, mode: int = 0o777, *args: Any, **kwargs: Any) -> None:
        asked.append((self, mode))
        real(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", record)
    return asked


def _log_to(
    folder: Path, monkeypatch: pytest.MonkeyPatch, *, default: Path, variable: bool
) -> None:
    monkeypatch.delenv("DATACRON_LOG_DIR", raising=False)
    if variable:
        monkeypatch.setenv("DATACRON_LOG_DIR", str(folder))
    # The real default sits in the profile, which a test must not touch.
    monkeypatch.setattr(logger_module, "DEFAULT_LOG_DIR", default)
    shutdown_logging()
    try:
        configure_logging(Settings().model_copy(update={"log_dir": folder}))
    finally:
        shutdown_logging()


@pytest.mark.parametrize(
    ("platform", "is_default", "variable", "expected"),
    [
        ("linux", True, False, _PRIVATE_FOLDER),
        ("linux", True, True, 0o777),
        ("linux", False, False, 0o777),
        # From Python 3.13 this mode also narrows the rights of a Windows folder.
        ("win32", True, False, 0o777),
    ],
)
def test_the_mode_asked_for_the_log_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    made: list[tuple[Path, int]],
    platform: str,
    is_default: bool,
    variable: bool,
    expected: int,
) -> None:
    folder = tmp_path / ".datacron" / "logs"
    default = folder if is_default else tmp_path / "elsewhere"
    monkeypatch.setattr(sys, "platform", platform)

    _log_to(folder, monkeypatch, default=default, variable=variable)

    assert folder.is_dir()
    # Creating missing parents makes mkdir call itself a second time.
    assert {mode for path, mode in made if path == folder} == {expected}


@_posix_only
def test_only_a_new_default_log_folder_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    previous = os.umask(0o022)
    try:
        folder = tmp_path / ".datacron" / "logs"
        _log_to(folder, monkeypatch, default=folder, variable=False)
        assert _mode(folder) == _PRIVATE_FOLDER
        assert _mode(folder.parent) == 0o755

        folder.chmod(0o755)
        _log_to(folder, monkeypatch, default=folder, variable=False)
        assert _mode(folder) == 0o755
    finally:
        os.umask(previous)
