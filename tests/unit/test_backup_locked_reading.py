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
"""Reading a locked copy: the restore through the lock, and what the commands say of one."""

from __future__ import annotations

import hashlib
import io
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
import zipfile
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

import datacron
from datacron.backup import BackupError
from datacron.backup import archive as archive_module
from datacron.backup import destinations as destinations_module
from datacron.backup.archive import Opener, extract_archive, read_manifest, verify_archive
from datacron.backup.layout import DOCS_ROLE, MEMORY_ROLE
from datacron.backup.locked import LockedCopyError, LockedView, lock, opened
from datacron.backup.phrase import Phrase
from datacron.backup.restore import ImportResult, import_archive
from datacron.backup.runner import export_archive, verify_named_archive
from datacron.backup.settings import ENV_BACKUP_CONFIG
from datacron.cli import app
from datacron.core.config import Settings
from datacron.i18n import t

from .backup_vaults import Vaults, make_vaults
from .test_backup_archive import _rewrite
from .test_backup_long_names import _source
from .test_backup_reliability import _configure, _profile

WORDS = "amande barque cerise dalle ferme galet hibou jardin"
NOTE_MARK = "invented walk to the old mill"
LOCKED_NAME = "Datacron-locked-copy-2026-12-25-15h06-sheet-4827.zip"


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setattr(destinations_module, "fixed_drives", list)


def _populated(root: Path, *, dual: bool) -> Vaults:
    vaults = make_vaults(root, dual=dual)
    vaults.write("_memory/alpha.md", f"# Alpha\n\n{NOTE_MARK}\n")
    vaults.write("_memory/alpha.md", f"# Alpha\n\n{NOTE_MARK}, again\n")
    vaults.write("_drafts/draft.md", "# Draft\n\ntext\n")
    vaults.write("_memory/Ann\u00e9e 2026/r\u00e9sum\u00e9.md", "# R\u00e9sum\u00e9\n")
    walk = vaults.base / "_memory" / "walk.bin"
    walk.write_bytes(hashlib.shake_256(b"walk").digest(700_000))
    return vaults


def _plain_archive(root: Path, *, dual: bool = False) -> Path:
    vaults = _populated(root / "source", dual=dual)
    path = root / "plain.zip"
    export_archive(path, vaults.sources(), vaults.settings)
    return path


def _lock(plain: Path, target: Path) -> Path:
    with plain.open("rb") as source, target.open("wb") as sink:
        lock(
            source,
            plain.stat().st_size,
            sink,
            Phrase(WORDS),
            inner_name="your-notes-open-next.zip",
            written=datetime(2026, 12, 25, 15, 6),
            sheet=4827,
            after=lambda done: None,
        )
    return target


def _through(view: LockedView) -> Opener:
    return lambda: nullcontext(view)


def _contents(root: Path) -> dict[str, tuple[str, int]]:
    """The hash and the time of every file under ``root``, by relative path."""
    return {
        path.relative_to(root).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest(),
            path.stat().st_mtime_ns,
        )
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.relative_to(root).as_posix().startswith(".datacron/logs/")
    }


def _report(result: ImportResult) -> tuple[object, ...]:
    return (
        result.manifest,
        result.restored,
        result.renamed,
        result.merged_folders,
        result.over_path_limit,
    )


def _no_leftover(root: Path) -> None:
    assert not list(root.rglob(".dc-import-*"))


@pytest.mark.parametrize("dual", [False, True], ids=["single", "dual"])
def test_import_through_the_lock_is_the_import_of_the_plain_zip(tmp_path: Path, dual: bool) -> None:
    plain = _plain_archive(tmp_path, dual=dual)
    copy = _lock(plain, tmp_path / LOCKED_NAME)

    def restore(archive: Path, name: str, opener: Opener | None = None) -> ImportResult:
        memory = tmp_path / f"{name}-memory" if dual else None
        return import_archive(archive, tmp_path / name, memory, Settings(), opener=opener)

    expected = restore(plain, "plain")
    with opened(copy, Phrase(WORDS)) as view:
        view.prove()
        result = restore(copy, "locked", _through(view))
        assert not view.closed

    assert _report(result) == _report(expected)
    for name, other in (("locked", "plain"), ("locked-memory", "plain-memory"))[: 1 + dual]:
        restored, reference = _contents(tmp_path / name), _contents(tmp_path / other)
        assert restored.keys() == reference.keys()
        for relative, (digest, mtime) in reference.items():
            assert restored[relative][0] == digest, relative
            if relative.startswith(("_memory/", "_drafts/")):
                assert restored[relative][1] == mtime, relative
    _no_leftover(tmp_path)


def test_one_open_view_serves_every_reading_wherever_it_stands(tmp_path: Path) -> None:
    plain = _plain_archive(tmp_path)
    copy = _lock(plain, tmp_path / LOCKED_NAME)
    with opened(copy, Phrase(WORDS)) as view:
        opener = _through(view)
        view.seek(1234)
        assert verify_archive(copy, opener=opener) == verify_archive(plain)
        view.seek(0, os.SEEK_END)
        assert read_manifest(copy, opener=opener) == read_manifest(plain)
        view.seek(7)
        root = tmp_path / "out"
        root.mkdir()
        extract_archive(copy, {DOCS_ROLE: root, MEMORY_ROLE: root}, opener=opener)
        assert not view.closed
        view.prove()


def test_the_opener_is_read_in_place_of_the_path(tmp_path: Path) -> None:
    plain = _plain_archive(tmp_path)
    content = plain.read_bytes()
    nowhere = tmp_path / "nothing-there.zip"

    manifest = verify_archive(nowhere, opener=lambda: nullcontext(io.BytesIO(content)))

    assert manifest == verify_archive(plain)


def _flip(path: Path, offset: int) -> None:
    with path.open("r+b") as stream:
        stream.seek(offset)
        byte = stream.read(1)
        stream.seek(offset)
        stream.write(bytes([byte[0] ^ 1]))


def test_a_damaged_byte_is_refused_and_leaves_nothing(tmp_path: Path) -> None:
    plain = _plain_archive(tmp_path)
    copy = _lock(plain, tmp_path / LOCKED_NAME)
    _flip(copy, copy.stat().st_size // 2)
    target = tmp_path / "new"

    with opened(copy, Phrase(WORDS)) as view:
        with pytest.raises(LockedCopyError) as unproven:
            view.prove()
        with pytest.raises(BackupError) as refused:
            import_archive(copy, target, None, Settings(), opener=_through(view))

    assert unproven.value.reason == "damaged"
    # The words of the caller with an opener are those of today: locked_copy is for
    # a path given without one.
    assert refused.value.key in {"backup.error.corrupt", "backup.error.content_differs"}
    assert not target.exists()
    _no_leftover(tmp_path)


def test_a_cut_copy_is_refused(tmp_path: Path) -> None:
    copy = _lock(_plain_archive(tmp_path), tmp_path / LOCKED_NAME)
    os.truncate(copy, copy.stat().st_size - 100)

    with pytest.raises(LockedCopyError) as refused, opened(copy, Phrase(WORDS)):
        pass

    assert refused.value.reason == "damaged"


def test_a_copy_cut_while_it_is_restored_leaves_nothing(tmp_path: Path) -> None:
    copy = _lock(_plain_archive(tmp_path), tmp_path / LOCKED_NAME)
    target = tmp_path / "new"

    with opened(copy, Phrase(WORDS)) as view:
        view.prove()

        def cut() -> None:
            os.truncate(copy, 200)

        with pytest.raises(LockedCopyError) as refused:
            import_archive(copy, target, None, Settings(), opener=_through(view), on_write=cut)

    assert refused.value.reason == "damaged"
    assert not target.exists()
    _no_leftover(tmp_path)


class _StopError(Exception):
    pass


def _stop_after(count: int) -> Callable[[], None]:
    left = [count]

    def check() -> None:
        left[0] -= 1
        if left[0] < 0:
            raise _StopError

    return check


@pytest.mark.parametrize("writing", [False, True], ids=["checking", "writing"])
def test_a_cancel_leaves_nothing_and_the_view_still_reads(tmp_path: Path, writing: bool) -> None:
    plain = _plain_archive(tmp_path)
    copy = _lock(plain, tmp_path / LOCKED_NAME)
    target = tmp_path / "new"
    started: list[bool] = []
    stop = _stop_after(2)

    def check() -> None:
        if bool(started) is writing:
            stop()

    with opened(copy, Phrase(WORDS)) as view:
        with pytest.raises(_StopError):
            import_archive(
                copy,
                target,
                None,
                Settings(),
                opener=_through(view),
                check=check,
                on_write=lambda: started.append(True),
            )
        assert not view.closed
        assert verify_archive(copy, opener=_through(view)) == verify_archive(plain)

    assert bool(started) is writing
    assert not target.exists()
    _no_leftover(tmp_path)


def test_no_readable_copy_is_written_in_a_temporary_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = _lock(_plain_archive(tmp_path), tmp_path / LOCKED_NAME)
    watched = tmp_path / "temporary"
    watched.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(watched))
    seen: dict[str, bytes] = {}

    def look() -> None:
        for path in watched.rglob("*"):
            if path.is_file():
                seen[path.name] = path.read_bytes()

    remove = shutil.rmtree

    def look_then_remove(folder: Path, ignore_errors: bool = False) -> None:
        look()
        remove(folder, ignore_errors=ignore_errors)

    monkeypatch.setattr(shutil, "rmtree", look_then_remove)

    with opened(copy, Phrase(WORDS)) as view:
        view.prove()
        import_archive(copy, tmp_path / "new", None, Settings(), opener=_through(view), check=look)

    # What the check of the identities and the journal writes, today as for a plain ZIP.
    assert seen
    assert set(seen) <= {"VAULT.yaml", "ulids.json", "operations.jsonl"}
    for content in seen.values():
        assert not content.startswith(b"PK")
        assert NOTE_MARK.encode() not in content
    assert not list(watched.iterdir())


def test_no_word_in_any_log_or_exception(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    copy = _lock(_plain_archive(tmp_path), tmp_path / LOCKED_NAME)
    told: list[str] = []

    def keep(error: BaseException) -> None:
        captured = traceback.TracebackException.from_exception(error, capture_locals=True)
        told.append("".join(captured.format()))
        told.append(repr(error))

    with opened(copy, Phrase(WORDS)) as view:
        stops: tuple[dict[str, Any], ...] = ({"check": _stop_after(1)}, {"check": _stop_after(12)})
        for options in stops:
            try:
                import_archive(
                    copy, tmp_path / "new", None, Settings(), opener=_through(view), **options
                )
            except _StopError as error:
                keep(error)
        _flip(copy, copy.stat().st_size // 2)
        try:
            import_archive(copy, tmp_path / "new", None, Settings(), opener=_through(view))
        except BackupError as error:
            keep(error)
    try:
        verify_archive(copy)
    except BackupError as error:
        keep(error)

    assert len(told) == 8
    text = "\n".join([*told, caplog.text])
    for word in WORDS.split():
        assert word not in text


# A locked copy given to a command


def _invoke(*arguments: object, expect: int) -> Result:
    result = CliRunner().invoke(app, [str(argument) for argument in arguments])
    assert result.exit_code == expect, f"{result.output}\n{result.exception!r}"
    return result


def _cut(path: Path) -> None:
    os.truncate(path, path.stat().st_size - 100)


@pytest.mark.parametrize(
    ("name", "spoil"),
    [
        (LOCKED_NAME, None),
        ("renamed.zip", None),
        (LOCKED_NAME, _cut),
        (LOCKED_NAME, lambda path: path.write_bytes(b"")),
    ],
    ids=["whole", "other name", "cut", "empty"],
)
def test_the_commands_say_that_a_locked_copy_is_one(
    tmp_path: Path, name: str, spoil: Callable[[Path], object] | None
) -> None:
    copy = _lock(_plain_archive(tmp_path), tmp_path / name).resolve()
    if spoil is not None:
        spoil(copy)
    sentence = t("backup.error.locked_copy", path=str(copy))
    target = tmp_path / "new"

    assert sentence in _invoke("import", copy, "--vault", target, expect=1).output
    assert sentence in _invoke("import", copy, "--vault", target, "--dry-run", expect=1).output
    assert sentence in _invoke("backup", "verify", copy, expect=1).output
    assert not target.exists()
    for read in (verify_archive, read_manifest):
        with pytest.raises(BackupError) as refused:
            read(copy)
        assert refused.value.key == "backup.error.locked_copy"


def test_another_broken_file_is_still_called_damaged(tmp_path: Path) -> None:
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not an archive")

    with pytest.raises(BackupError) as refused:
        verify_archive(broken)
    with pytest.raises(BackupError) as missing:
        verify_archive(tmp_path / LOCKED_NAME)

    assert refused.value.key == "backup.error.corrupt"
    assert missing.value.key == "backup.error.archive_missing"


def _key_of(path: Path, read: Callable[[Path], object] = verify_archive) -> str:
    with pytest.raises(BackupError) as refused:
        read(path)
    return refused.value.key


def _newer(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    manifest["format_version"] = 99


def _differs(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    name = next(name for name in members if name.endswith("draft.md"))
    members[name] = members[name].swapcase()


@pytest.mark.parametrize(
    ("mutate", "key"),
    [(_newer, "backup.error.newer_format"), (_differs, "backup.error.content_differs")],
    ids=["newer format", "content differs"],
)
def test_a_readable_archive_under_a_name_of_ours_keeps_its_own_refusal(
    tmp_path: Path, mutate: Callable[[dict[str, Any], dict[str, bytes]], None], key: str
) -> None:
    named = tmp_path / LOCKED_NAME
    _rewrite(_plain_archive(tmp_path), named, mutate)

    assert _key_of(named) == key


def test_a_name_of_ours_is_enough_when_the_label_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = tmp_path / LOCKED_NAME
    named.write_bytes(b"not an archive")

    def refuse(path: Path) -> None:
        raise OSError("unreadable")

    monkeypatch.setattr(archive_module, "read_label", refuse)

    assert _key_of(named) == "backup.error.locked_copy"


def _flip_name_byte(path: Path, signature: bytes, at: int) -> None:
    offset = path.read_bytes().rindex(signature) + at
    with path.open("r+b") as stream:
        stream.seek(offset)
        byte = stream.read(1)
        stream.seek(offset)
        stream.write(bytes([byte[0] ^ 0x80]))


@pytest.mark.parametrize(
    ("signature", "at"),
    [(b"PK\x01\x02", 46), (b"PK\x03\x04", 30)],
    ids=["directory", "local header"],
)
def test_a_damaged_entry_name_is_a_refusal_like_any_other(
    tmp_path: Path, signature: bytes, at: int
) -> None:
    copy = _lock(_plain_archive(tmp_path), tmp_path / LOCKED_NAME)
    plain = tmp_path / "accents.zip"
    with zipfile.ZipFile(plain, "w") as archive:
        archive.writestr("manifest.json", "{}")
        archive.writestr("\u00e9.md", "text")

    _flip_name_byte(plain, signature, at)
    # The local name is only read when its entry is, and no locked entry is.
    if at == 46:
        _flip_name_byte(copy, signature, at)
        assert _key_of(copy) == "backup.error.locked_copy"
        assert _key_of(plain) == "backup.error.corrupt"
    else:
        with pytest.raises(BackupError) as refused, archive_module._opened(plain) as opened_zip:
            opened_zip.read("\u00e9.md")
        assert refused.value.key == "backup.error.corrupt"


_LONG_PATHS_OFF = """
import sys
from pathlib import Path

from datacron.backup import BackupError
from datacron.backup.archive import read_manifest, verify_archive
from tests.unit import backup_default_windows_child as windows

root = Path(sys.argv[1]).resolve()
deep = root / ("z" * 120) / ("y" * 130)
content = Path(sys.argv[2]).read_bytes()
paths = [deep / sys.argv[3], deep / "renamed.zip"]
for path in paths:
    windows._put(path, content)
windows._control(root)
for path in paths:
    for read in (verify_archive, read_manifest):
        try:
            read(path)
        except BackupError as error:
            assert error.key == "backup.error.locked_copy", (path.name, error.key)
        else:
            raise AssertionError(path.name)
print("scenario passed")
"""


@pytest.mark.skipif(sys.platform != "win32", reason="the path limit of Windows")
def test_a_locked_copy_in_a_deep_folder_is_one_with_long_paths_off(tmp_path: Path) -> None:
    copy = _lock(_plain_archive(tmp_path), tmp_path / LOCKED_NAME)
    root = tmp_path / "deep"
    try:
        done = subprocess.run(
            [sys.executable, "-c", _LONG_PATHS_OFF, str(root), str(copy), LOCKED_NAME],
            cwd=Path(__file__).resolve().parents[2],
            env={
                **os.environ,
                "PYTHONPATH": str(Path(datacron.__file__).resolve().parents[1]),
                "PYTHONUTF8": "1",
            },
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert "scenario passed" in done.stdout
    finally:
        shutil.rmtree(f"\\\\?\\{root}", ignore_errors=True)


def test_a_locked_copy_in_place_of_a_catalogued_backup_marks_nothing(tmp_path: Path) -> None:
    source = _source(tmp_path / "s")
    _configure(source, tmp_path / "dest")
    _invoke("backup", "run", expect=0)
    record = _profile().archives[0]
    before = record.verified
    _lock(record.path, tmp_path / LOCKED_NAME)
    record.path.write_bytes((tmp_path / LOCKED_NAME).read_bytes())

    assert _key_of(record.path, lambda path: verify_named_archive(str(path))) == (
        "backup.error.locked_copy"
    )
    assert _profile().archives[0].verified == before
    assert before is not False
