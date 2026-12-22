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
"""A whole vault, documents and git histories included, without holding the writer."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import shutil
import subprocess
import sys
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from datacron.backup import BackupError, Notice, destinations, rotation, runner
from datacron.backup import archive as archive_module
from datacron.backup import layout as layout_module
from datacron.backup.archive import Manifest, verify_archive
from datacron.backup.layout import VaultSources, discover_sources
from datacron.backup.restore import import_archive
from datacron.backup.runner import export_archive
from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    ArchiveRecord,
    BackupProfile,
    read_profiles,
    update_profile,
)
from datacron.cli import app
from datacron.core.config import Settings
from datacron.core.operation_log import OperationJournal, OperationRecord
from datacron.core.vault_writer import FilesystemVaultWriter

from .backup_vaults import Vaults, make_vaults
from .core.test_batch_transaction import _apply
from .test_backup_archive import _BEFORE, _move_batch

_WINDOWS = sys.platform == "win32"


@pytest.fixture(autouse=True)
def _no_real_onedrive(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)


def _put(root: Path, relative: str, content: str = "x\n") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def _export(
    vaults: Vaults,
    output: Path,
    *,
    sources: VaultSources | None = None,
    **options: Any,
) -> tuple[Manifest, list[Notice]]:
    options.setdefault("include_documents", True)
    manifest, notices, _left = export_archive(
        output, sources or vaults.sources(), vaults.settings, **options
    )
    return manifest, notices


def _content(archive: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(archive) as opened:
        return {name: opened.read(name) for name in opened.namelist() if name != "manifest.json"}


def _labels(manifest: Manifest) -> set[tuple[str, str, str]]:
    return {(item.role, item.path, item.reason) for item in manifest.problems}


def _make_link(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            raise


# The writer only waits for what is short


def test_runbooks_as_the_whole_vault_do_not_make_the_vault_too_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source")
    for index in range(20):
        _put(source.vault, f"books/book-{index:02d}/README.md")
    _put(source.vault, "_memory/alpha.md")
    settings = source.settings.model_copy(update={"runbook_vault": source.vault})
    sources, _notices = discover_sources(source.vault, None, settings)
    # A clock that only listing a folder of documents moves: each costs a whole budget.
    clock = [0.0]
    listing = layout_module._listing
    managed = [source.vault / name for name in ("_memory", "_runbooks", ".datacron")]

    def slow(folder: Path, report: Any) -> Any:
        if not any(folder.is_relative_to(root) for root in managed):
            clock[0] += archive_module.LOCKED_BUDGET_SECONDS
        return listing(folder, report)

    monkeypatch.setattr(layout_module, "_listing", slow)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    manifest, _said = _export(source, tmp_path / "a.zip", sources=sources)

    assert not manifest.incomplete
    assert "docs/books/book-19/README.md" in _content(tmp_path / "a.zip")


def _with_books(tmp_path: Path) -> tuple[Vaults, Settings, Path]:
    source = make_vaults(tmp_path / "source")
    books = source.vault / "books"
    books.mkdir()
    settings = source.settings.model_copy(
        update={
            "runbook_vault": books,
            "write_paths": [*source.settings.write_paths, books],
        }
    )
    return Vaults(source.vault, None, settings), settings, books


def test_writes_between_the_copy_and_the_locks_are_in_the_archive(tmp_path: Path) -> None:
    source, settings, books = _with_books(tmp_path)
    source.write("_drafts/draft.md", "# Draft\n\nfirst\n")
    source.write("books/book.md", "# Book\n\nfirst\n")
    sources, _notices = discover_sources(source.vault, None, settings)

    def concurrent(phase: str) -> None:
        if phase == "copied":
            source.write("_drafts/draft.md", "# Draft\n\nsecond, longer\n")
            source.write("books/book.md", "# Book\n\nsecond, longer\n")
            source.write("books/late.md", "# Late\n")

    manifest, _said = _export(
        source,
        tmp_path / "a.zip",
        sources=sources,
        include_documents=False,
        on_phase=concurrent,
    )
    held = _content(tmp_path / "a.zip")

    assert not manifest.incomplete
    for relative in ("_drafts/draft.md", "books/book.md", "books/late.md"):
        assert held[f"docs/{relative}"] == (source.vault / relative).read_bytes()
    assert books.is_dir()


@pytest.mark.parametrize("include", [False, True], ids=["write-folder", "documents"])
def test_a_batch_move_between_the_copy_and_the_locks_is_followed(
    tmp_path: Path, include: bool
) -> None:
    source = make_vaults(tmp_path / "source")
    old, new = "notes/old/note.md", "notes/new/note.md"
    bundle = _move_batch(source.vault, old, new)
    writer = FilesystemVaultWriter(source.vault, Settings(write_paths=[source.vault]))
    sources, _notices = discover_sources(
        source.vault, None, source.settings, extra_write_folders=(source.vault / "notes",)
    )

    def concurrent(phase: str) -> None:
        if phase == "copied":
            asyncio.run(_apply(writer, bundle))

    manifest, _said = _export(
        source,
        tmp_path / "a.zip",
        sources=sources,
        include_documents=include,
        on_phase=concurrent,
    )
    held = _content(tmp_path / "a.zip")

    assert not manifest.incomplete
    assert f"docs/{old}" not in held
    assert held[f"docs/{new}"] == (source.vault / new).read_bytes() != _BEFORE


def _journal(vault: Path, relative: str) -> None:
    journal = OperationJournal(vault, retention_days=30, history_mode="full")
    journal.append_record(
        OperationRecord(
            operation_id=hashlib.sha256(relative.encode()).hexdigest()[:32],
            timestamp=journal.next_timestamp(),
            op="patch_note_section",
            tool="patch_note_section",
            note_id=None,
            rel_path=relative,
            before_hash=None,
            after_hash="1" * 64,
            actor="test",
            parameters={},
            history_stored=False,
        )
    )


def test_a_journaled_deletion_between_the_copy_and_the_locks_is_followed(tmp_path: Path) -> None:
    source, settings, books = _with_books(tmp_path)
    _put(books, "gone.md")
    sources, _notices = discover_sources(source.vault, None, settings)

    def concurrent(phase: str) -> None:
        if phase == "copied":
            (books / "gone.md").unlink()
            _journal(source.vault, "books/gone.md")

    manifest, _said = _export(source, tmp_path / "a.zip", sources=sources, on_phase=concurrent)

    assert not manifest.incomplete
    assert "docs/books/gone.md" not in _content(tmp_path / "a.zip")


@pytest.mark.skipif(not _WINDOWS, reason="needs a filesystem that ignores case")
def test_a_path_named_in_another_case_stays_one_entry(tmp_path: Path) -> None:
    source, settings, books = _with_books(tmp_path)
    _put(books, "One.md", "first\n")
    sources, _notices = discover_sources(source.vault, None, settings)

    def concurrent(phase: str) -> None:
        if phase == "copied":
            _put(books, "One.md", "second, longer\n")
            _journal(source.vault, "Books/one.MD")

    _export(source, tmp_path / "a.zip", sources=sources, on_phase=concurrent)
    held = _content(tmp_path / "a.zip")

    assert [name for name in held if name.casefold() == "docs/books/one.md"] == [
        "docs/books/One.md"
    ]
    assert held["docs/books/One.md"] == b"second, longer\n"


# Nothing missing from an archive called complete


def test_a_folder_renamed_during_the_copy_is_wholly_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source")
    names = [f"file-{index}.txt" for index in range(5)]
    for name in names:
        _put(source.vault, f"papers/old/{name}")
    read = archive_module._stable_read

    def renaming(path: Path, *rest: Any) -> Any:
        if path.parent.name == "old" and path.parent.is_dir():
            path.parent.rename(path.parent.with_name("new"))
        return read(path, *rest)

    monkeypatch.setattr(archive_module, "_stable_read", renaming)

    manifest, _said = _export(source, tmp_path / "a.zip")
    held = _content(tmp_path / "a.zip")

    assert not manifest.incomplete
    assert {f"docs/papers/new/{name}" for name in names} <= set(held)
    assert not [name for name in held if "/old/" in name]


def test_a_link_and_an_unreadable_folder_stay_listed_after_the_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "papers/closed/secret.txt")
    _make_link(source.vault / "papers" / "link", tmp_path / "outside")
    closed = source.vault / "papers" / "closed"
    scandir = os.scandir

    def refusing(path: Any) -> Any:
        # ``shutil.rmtree`` passes an open descriptor on Linux and macOS.
        if isinstance(path, (str, os.PathLike)) and Path(path) == closed:
            raise PermissionError("denied")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", refusing)

    manifest, _said = _export(source, tmp_path / "a.zip")

    assert _labels(manifest) == {
        ("docs", "papers/closed", "unreadable"),
        ("docs", "papers/link", "link"),
    }


def _moving(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[int], object], *, listings: int
) -> list[int]:
    """Call ``change`` before each of the first ``listings`` full listings."""
    made: list[int] = []
    real = layout_module.iter_taken_files

    def listing(sources: VaultSources, report: Any) -> Iterator[Any]:
        made.append(len(made))
        if len(made) <= listings:
            change(len(made))
        yield from real(sources, report)

    monkeypatch.setattr(archive_module, "iter_taken_files", listing)
    return made


def test_a_file_that_vanishes_at_the_last_listing_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "papers/fleeting.txt")
    real = layout_module.iter_taken_files

    def listing(sources: VaultSources, report: Any) -> Iterator[Any]:
        _put(source.vault, "papers/fleeting.txt")
        found = list(real(sources, report))
        (source.vault / "papers" / "fleeting.txt").unlink()
        yield from found

    monkeypatch.setattr(archive_module, "iter_taken_files", listing)

    manifest, _said = _export(source, tmp_path / "a.zip")

    assert _labels(manifest) == {("docs", "papers/fleeting.txt", "keeps_changing")}


def test_a_write_folder_that_is_the_vault_takes_its_repository(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, ".git/HEAD", "ref: refs/heads/main\n")
    _put(source.vault, ".obsidian/app.json")
    _put(source.vault, "note.md")
    sources, _notices = discover_sources(
        source.vault, None, source.settings, extra_write_folders=(source.vault,)
    )

    _export(source, tmp_path / "a.zip", sources=sources, include_documents=False)
    held = set(_content(tmp_path / "a.zip"))

    assert {"docs/.git/HEAD", "docs/note.md"} <= held
    assert "docs/.obsidian/app.json" not in held


def test_both_vaults_are_taken_whole_and_the_rest_is_counted(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source", dual=True)
    _put(source.base, "README.md")
    _put(source.base, ".git/HEAD")
    _put(source.vault, "scan.pdf")
    _put(source.vault, ".obsidian/app.json")
    _put(source.vault, ".git/index.lock")
    _put(source.vault, "Thumbs.db")

    _manifest, _notices, left_out = export_archive(
        tmp_path / "some.zip", source.sources(), source.settings
    )
    _export(source, tmp_path / "all.zip")
    held = set(_content(tmp_path / "all.zip"))
    measured = layout_module.measure_files(layout_module.iter_left_out(source.sources()))

    assert left_out == measured[0] == 4
    assert measured[1] == 4 * len("x\n")
    assert {"memory/README.md", "memory/.git/HEAD", "docs/scan.pdf"} <= held
    assert "docs/.obsidian/app.json" in held
    assert not {"docs/.git/index.lock", "docs/Thumbs.db"} & held


def test_a_profile_that_includes_documents_runs_with_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setattr(destinations, "fixed_drives", list)
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "scan.pdf")
    configured = CliRunner().invoke(
        app,
        [
            "backup",
            "configure",
            "--vault",
            str(source.vault),
            "--destination",
            str(tmp_path / "backups"),
        ],
    )
    assert configured.exit_code == 0, configured.output
    ((key, _profile),) = read_profiles()[0].items()

    def include(held: BackupProfile | None) -> BackupProfile:
        assert held is not None
        held.include_documents = True
        return held

    update_profile(key, include)

    outcome = runner.run_backup(key, source.settings)

    assert outcome.documents_left_out == 0
    (archive,) = (tmp_path / "backups").glob("*.zip")
    assert "docs/scan.pdf" in _content(archive)


# Git repositories


def _git(folder: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(folder), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


@pytest.fixture
def _private_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    config = _put(
        tmp_path,
        "gitconfig",
        "[user]\n\tname = Test\n\temail = test@example.invalid\n"
        '[protocol "file"]\n\tallow = always\n[init]\n\tdefaultBranch = main\n',
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _repository(folder: Path) -> Path:
    folder.mkdir(parents=True)
    _git(folder, "init", "-q")
    for number in ("one", "two"):
        _put(folder, f"{number}.txt", f"{number}\n")
        _git(folder, "add", "-A")
        _git(folder, "commit", "-q", "-m", number)
    return folder


@pytest.mark.usefixtures("_private_git")
def test_repositories_come_back_with_their_history(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    library = _repository(tmp_path / "library")
    plain = _repository(source.vault / "projects" / "plain")
    _git(plain, "submodule", "add", "-q", str(library), "library")
    _git(plain, "commit", "-q", "-m", "submodule")
    bare = source.vault / "projects" / "bare.git"
    _git(source.vault, "clone", "-q", "--bare", str(library), str(bare))
    module = plain / ".git" / "modules" / "library"
    for repository in (plain, plain / "library", bare):
        _git(repository, "gc", "-q")
    lock = _put(plain / ".git", "index.lock")
    half = _put(plain / ".git", "objects/pack/tmp_pack_1")
    history = {
        name: _git(source.vault / "projects" / name, "log", "--all", "--format=%H %s")
        for name in ("plain", "plain/library", "bare.git")
    }
    assert module.is_dir()

    manifest, notices = _export(source, tmp_path / "a.zip")
    held = set(_content(tmp_path / "a.zip"))
    lock.unlink()
    half.unlink()
    import_archive(tmp_path / "a.zip", tmp_path / "new", None, Settings())

    assert not manifest.incomplete
    assert not [item for item in notices if item.key == "backup.notice.git_elsewhere"]
    assert not [name for name in held if name.endswith(("index.lock", "tmp_pack_1"))]
    assert set(archive_module.git_repositories(manifest.files)) == {
        ("docs", "projects/plain/.git"),
        ("docs", "projects/plain/.git/modules/library"),
        ("docs", "projects/bare.git"),
    }
    for name, log in history.items():
        restored = tmp_path / "new" / "projects" / name
        _git(restored, "fsck", "--full")
        assert _git(restored, "log", "--all", "--format=%H %s") == log


def _fake_repository(vault: Path) -> Path:
    _put(vault, "projects/repo/.git/HEAD", "ref: refs/heads/main\n")
    _put(vault, "projects/repo/.git/config")
    return vault / "projects" / "repo" / ".git"


@pytest.mark.parametrize(("listings", "moving"), [(1, False), (2, False), (9, True)])
def test_a_repository_that_never_settles_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listings: int, moving: bool
) -> None:
    source = make_vaults(tmp_path / "source")
    repository = _fake_repository(source.vault)
    made = _moving(
        monkeypatch,
        lambda number: _put(repository, "refs/heads/main", "a" * number),
        listings=listings,
    )

    manifest, _said = _export(source, tmp_path / "a.zip")

    expected = {("docs", "projects/repo/.git", "keeps_changing")} if moving else set()
    assert _labels(manifest) == expected
    assert len(made) == min(listings + 1, archive_module.UNLOCKED_PASSES)
    assert "docs/projects/repo/.git/refs/heads/main" in _content(tmp_path / "a.zip")
    verify_archive(tmp_path / "a.zip")


def test_history_kept_outside_the_archive_is_said(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    _put(source.vault, "inside/.git", "gitdir: ../projects/repo/.git\n")
    _put(source.vault, "away/.git", f"gitdir: {outside.as_posix()}\n")
    repository = _fake_repository(source.vault)
    _put(repository, "objects/info/alternates", f"{outside.as_posix()}\n")

    _manifest, notices = _export(source, tmp_path / "a.zip", include_history=False)

    said = {item.params["path"] for item in notices if item.key == "backup.notice.git_elsewhere"}
    assert said == {"docs/away/.git", "docs/projects/repo/.git/objects/info/alternates"}
    (counted,) = [item for item in notices if item.key == "backup.notice.git_history_in"]
    assert counted.params == {"count": 1}


# Speed


def _samples() -> dict[str, bytes]:
    noise = hashlib.shake_128(b"noise").digest(3 * 1024**2)
    return {
        "noise": noise,
        "zeros": bytes(3 * 1024**2),
        "text": b"a line of text\n" * 100_000,
        "noise-then-zeros": noise[: 8 * 1024] + bytes(4 * 1024**2),
        "zeros-then-noise": bytes(4 * 1024**2) + noise[: 64 * 1024],
        "small": b"0" * 1500,
        "tiny": b"0" * 10,
    }


@pytest.mark.parametrize("name", list(_samples()))
def test_the_compression_probe_stops_early_with_the_same_decision(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _samples()[name]
    ceiling = len(zlib.compress(data)) * archive_module.MAX_COMPRESSION_RATIO // 2
    past = len(data) >= archive_module._RATIO_PROBE_MIN_BYTES and len(data) > ceiling
    fed: list[int] = []
    real = zlib.compressobj

    class Counting:
        def __init__(self) -> None:
            self._probe = real()

        def compress(self, part: bytes) -> bytes:
            fed.append(len(part))
            return self._probe.compress(part)

        def flush(self) -> bytes:
            return self._probe.flush()

    monkeypatch.setattr(zlib, "compressobj", Counting)
    snapshot: Any = SimpleNamespace(chunks=lambda _item: iter([data]))
    item: Any = SimpleNamespace(entry=SimpleNamespace(size=len(data)))

    decided = archive_module._compression(snapshot, item)

    assert decided == (zipfile.ZIP_STORED if past else zipfile.ZIP_DEFLATED)
    if name == "noise":
        assert sum(fed) < len(data) // 4


def test_sources_take_everything_only_when_asked_or_runbooks_are_the_vault(
    tmp_path: Path,
) -> None:
    source = make_vaults(tmp_path / "source")
    sources = source.sources()

    assert not sources.takes_everything
    assert replace(sources, include_documents=True).takes_everything
    assert replace(sources, runbook_vault=source.vault).takes_everything
    assert not replace(sources, runbook_vault=source.vault.parent).takes_everything


# A vault root is expected to give files


def _configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, dual: bool) -> Vaults:
    """Return a vault whose regular backup to ``tmp_path / "backups"`` is configured."""
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setattr(destinations, "fixed_drives", list)
    source = make_vaults(tmp_path / "source", dual=dual)
    _put(source.base, "_memory/alpha.md")
    _put(source.vault, "papers/file.txt")
    flags = ["--vault", str(source.vault), "--destination", str(tmp_path / "backups")]
    if source.memory is not None:
        flags += ["--memory-vault", str(source.memory)]
    configured = CliRunner().invoke(app, ["backup", "configure", *flags])
    assert configured.exit_code == 0, configured.output
    return source


def _change_profile(**values: Any) -> None:
    ((key, _profile),) = read_profiles()[0].items()

    def change(held: BackupProfile | None) -> BackupProfile:
        assert held is not None
        for name, value in values.items():
            setattr(held, name, value)
        return held

    update_profile(key, change)


def _run(source: Vaults, settings: Settings, hour: int) -> runner.RunOutcome:
    ((key, _profile),) = read_profiles()[0].items()
    moment = datetime(2026, 3, 1, hour, tzinfo=UTC)
    return runner.run_backup(key, settings, now=moment)


@pytest.mark.parametrize("by_runbooks", [False, True], ids=["option", "runbooks"])
def test_a_vault_emptied_between_two_runs_is_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by_runbooks: bool
) -> None:
    source = _configured(tmp_path, monkeypatch, dual=True)
    settings = source.settings
    if by_runbooks:
        settings = settings.model_copy(update={"runbook_vault": source.vault})
    else:
        _change_profile(include_documents=True)
    assert not _run(source, settings, 1).problems
    shutil.rmtree(source.vault / "papers")

    emptied = _run(source, settings, 2)
    again = _run(source, settings, 3)

    for outcome in (emptied, again):
        assert [(p.role, p.path, p.reason) for p in outcome.problems] == [
            ("docs", ".", "empty_folder")
        ]


@pytest.mark.parametrize("gone", [True, False], ids=["vanished", "emptied"])
def test_a_vault_root_lost_during_the_run_keeps_what_was_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gone: bool
) -> None:
    source = make_vaults(tmp_path / "source", dual=True)
    _put(source.vault, "papers/file.txt")

    def unplug(number: int) -> None:
        if number != 2:
            return
        if gone:
            source.vault.rename(source.vault.with_name("unplugged"))
        else:
            shutil.rmtree(source.vault / "papers")

    _moving(monkeypatch, unplug, listings=9)

    manifest, _said = _export(source, tmp_path / "a.zip")

    reason = "missing_folder" if gone else "empty_folder"
    assert ("docs", ".", reason) in _labels(manifest)
    assert "docs/papers/file.txt" in _content(tmp_path / "a.zip")


# A file moved by hand


def test_a_managed_folder_moved_by_hand_is_found_again(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "_memory/project/plan.md", "# only copy\n")
    _put(source.vault, "notes/a.md")
    sources, _notices = discover_sources(
        source.vault, None, source.settings, extra_write_folders=(source.vault / "notes",)
    )
    phases: list[str] = []

    def move(phase: str) -> None:
        phases.append(phase)
        if phase == "copied":
            (source.vault / "_memory" / "project").rename(source.vault / "notes" / "project")

    manifest, _said = _export(
        source, tmp_path / "a.zip", sources=sources, include_documents=False, on_phase=move
    )

    assert not manifest.incomplete
    assert "docs/notes/project/plan.md" in _content(tmp_path / "a.zip")
    assert phases.count("locked") == phases.count("relocked") == 1


def test_files_moved_under_every_hold_keep_their_copy(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    names = [f"_memory/note-{index}.md" for index in range(archive_module.LOCKED_ATTEMPTS)]
    for name in names:
        _put(source.vault, name)
    holds: list[str] = []

    def delete(phase: str) -> None:
        if phase in ("locked", "relocked"):
            (source.vault / names[len(holds)]).unlink()
            holds.append(phase)

    manifest, _said = _export(source, tmp_path / "a.zip", on_phase=delete)
    held = _content(tmp_path / "a.zip")

    assert len(holds) == archive_module.LOCKED_ATTEMPTS
    assert not manifest.incomplete
    assert f"memory/{names[-1]}" in held
    assert not {f"memory/{name}" for name in names[:-1]} & set(held)


def test_a_journaled_managed_deletion_needs_one_hold(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "_memory/gone.md")
    phases: list[str] = []

    def delete(phase: str) -> None:
        phases.append(phase)
        if phase == "copied":
            (source.vault / "_memory" / "gone.md").unlink()
            _journal(source.vault, "_memory/gone.md")

    _export(source, tmp_path / "a.zip", on_phase=delete)

    assert "memory/_memory/gone.md" not in _content(tmp_path / "a.zip")
    assert "relocked" not in phases


# What a listing no longer finds


def test_a_folder_moved_during_the_last_listing_keeps_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "inbox/project/file.txt", "precious\n")
    _put(source.vault, "log.txt")
    real = layout_module.iter_taken_files
    made: list[int] = []

    def listing(sources: VaultSources, report: Any) -> Iterator[Any]:
        made.append(1)
        _put(source.vault, "log.txt", "x" * len(made))
        for item in real(sources, report):
            # As if moved to a folder the listing had already been through.
            if not (len(made) == archive_module.UNLOCKED_PASSES and "project" in item[1]):
                yield item

    monkeypatch.setattr(archive_module, "iter_taken_files", listing)

    manifest, _said = _export(source, tmp_path / "a.zip")

    assert not manifest.incomplete
    assert "docs/inbox/project/file.txt" in _content(tmp_path / "a.zip")


@pytest.mark.parametrize("at", [2, archive_module.UNLOCKED_PASSES])
def test_a_folder_that_stops_opening_keeps_the_copies_below_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: int
) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "papers/closed/deep/secret.txt")
    closed = source.vault / "papers" / "closed"
    state = [0]
    scandir = os.scandir

    def refusing(path: Any) -> Any:
        # ``shutil.rmtree`` passes an open descriptor on Linux and macOS.
        if isinstance(path, (str, os.PathLike)) and Path(path) == closed and state[0] >= at:
            raise PermissionError("denied")
        return scandir(path)

    def move(number: int) -> None:
        state[0] = number
        _put(source.vault, "log.txt", "x" * number)

    monkeypatch.setattr(os, "scandir", refusing)
    _moving(monkeypatch, move, listings=9)

    manifest, _said = _export(source, tmp_path / "a.zip")

    assert ("docs", "papers/closed", "unreadable") in _labels(manifest)
    assert "docs/papers/closed/deep/secret.txt" in _content(tmp_path / "a.zip")


def test_only_the_files_git_is_writing_are_left_out(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    scratch = ["objects/tmp_a", "objects/ab/tmp_b", "objects/pack/tmp_c", "index.lock"]
    scratch.append("modules/lib/objects/0f/tmp_d")
    kept = [
        "refs/heads/objects/tmp_import",
        "logs/refs/heads/objects/tmp_import",
        "modules/objects/lib/tmp_note",
        "modules/objects/tmp_sub/HEAD",
        "objects/info/tmp_e",
        "objects/tmp_objdir-1/ab/cdef",
        "tmp_f",
    ]
    for name in (*scratch, *kept):
        _put(source.vault / "repo" / ".git", name)

    _export(source, tmp_path / "a.zip")

    held = {name for name in _content(tmp_path / "a.zip") if name.startswith("docs/repo/")}
    assert held == {f"docs/repo/.git/{name}" for name in kept}


def test_a_full_temporary_disk_is_not_blamed_on_the_file_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "papers/big.txt", "y" * 100_000)
    opened = Path.open

    class Full:
        def __init__(self, stream: Any) -> None:
            self._stream = stream

        def write(self, data: bytes) -> int:
            raise OSError(errno.ENOSPC, "No space left on device")

        def __getattr__(self, name: str) -> Any:
            return getattr(self._stream, name)

    def filling(path: Path, *arguments: Any, **options: Any) -> Any:
        stream = opened(path, *arguments, **options)
        return Full(stream) if path.name == "spool" and arguments == ("x+b",) else stream

    monkeypatch.setattr(Path, "open", filling)

    with pytest.raises(BackupError) as refused:
        _export(source, tmp_path / "a.zip")

    assert refused.value.key == "backup.error.io"
    assert "No space left" in str(refused.value.params["detail"])
    assert not (tmp_path / "a.zip").exists()


def test_a_single_vault_with_runbooks_at_its_root_and_only_memory_stays_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _configured(tmp_path, monkeypatch, dual=False)
    settings = source.settings.model_copy(update={"runbook_vault": source.vault})
    shutil.rmtree(source.vault / "papers")
    # As 2026.1222.00 recorded it: the root held files, all of them memory.
    _change_profile(held_folders=[str(source.vault)], held_files={str(source.vault): 2})

    outcomes = [_run(source, settings, hour) for hour in (1, 2)]

    assert [outcome.problems for outcome in outcomes] == [(), ()]


def test_folders_seen_by_incomplete_runs_are_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _configured(tmp_path, monkeypatch, dual=True)
    _change_profile(include_documents=True)
    link = source.vault / "link"
    _make_link(link, tmp_path / "outside")
    for hour in (1, 2):
        assert _run(source, source.settings, hour).problems
    (profile,) = read_profiles()[0].values()
    assert str(source.vault) in profile.held_folders
    assert profile.held_files[str(source.vault)] == 1
    link.unlink() if link.is_symlink() else link.rmdir()
    shutil.rmtree(source.vault / "papers")

    emptied = _run(source, source.settings, 3)

    assert [(p.role, p.path, p.reason) for p in emptied.problems] == [("docs", ".", "empty_folder")]


# A synced folder accepted before git histories


def _synced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, history: bool, repository: str | None
) -> Vaults:
    """Return a configured vault whose destination is synced, as 2026.1222.00 stored it."""
    source = _configured(tmp_path, monkeypatch, dual=False)
    if repository is not None:
        _put(source.vault, f"{repository}/.git/HEAD")
        _put(source.vault, f"{repository}/.git/config")
    _change_profile(synced=True, cleartext_acknowledged=True, with_history=history)
    return source


def _sent(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "backups").glob("*.zip"))


@pytest.mark.parametrize("repository", ["_drafts/repo", "_memory/repo"], ids=["write", "managed"])
def test_a_repository_is_not_sent_to_a_folder_accepted_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repository: str
) -> None:
    source = _synced(tmp_path, monkeypatch, history=True, repository=repository)

    with pytest.raises(BackupError) as refused:
        _run(source, source.settings, 1)

    assert refused.value.key == "backup.error.scope_not_acknowledged"
    assert not _sent(tmp_path)
    (profile,) = read_profiles()[0].values()
    assert profile.last_error == "backup.error.scope_not_acknowledged"
    _change_profile(git_acknowledged=True)
    assert _run(source, source.settings, 2).archives
    assert len(_sent(tmp_path)) == 1


def test_the_local_copy_is_made_when_the_synced_folder_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    source = _synced(tmp_path, monkeypatch, history=False, repository="_drafts/repo")

    with pytest.raises(BackupError) as refused:
        _run(source, source.settings, 1)

    assert refused.value.key == "backup.error.scope_not_acknowledged"
    assert [notice.key for notice in refused.value.notices] == ["backup.notice.local_kept"]
    assert not _sent(tmp_path)
    (profile,) = read_profiles()[0].values()
    (record,) = profile.archives
    assert record.kind == "local"
    assert record.path.is_file()


def test_the_whole_vault_is_refused_before_anything_is_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _synced(tmp_path, monkeypatch, history=True, repository=None)
    settings = source.settings.model_copy(update={"runbook_vault": source.vault})
    copied: list[str] = []
    ((key, _profile),) = read_profiles()[0].items()

    with pytest.raises(BackupError) as refused:
        runner.run_backup(key, settings, on_phase=copied.append)

    assert refused.value.key == "backup.error.scope_not_acknowledged"
    assert not copied


def test_a_synced_folder_still_takes_what_holds_no_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _synced(tmp_path, monkeypatch, history=True, repository=None)

    assert _run(source, source.settings, 1).archives


# A copy kept although its file was not found


_NOTE = "# the only note\n"


def test_a_file_moved_before_the_last_listing_is_held_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "old/plan.md", _NOTE)
    _put(source.vault, "other/same.md", "twin\n")
    _put(source.vault, "gone/same.md", "twin\n")

    def change(number: int) -> None:
        _put(source.vault, "log.txt", "x" * number)
        if number == archive_module.UNLOCKED_PASSES:
            (source.vault / "old").rename(source.vault / "new")
            (source.vault / "gone" / "same.md").unlink()

    _moving(monkeypatch, change, listings=9)

    _export(source, tmp_path / "a.zip")
    held = set(_content(tmp_path / "a.zip"))

    assert "docs/new/plan.md" in held
    assert "docs/old/plan.md" not in held
    # The twin was taken before: nothing says the deleted file went there.
    assert {"docs/gone/same.md", "docs/other/same.md"} <= held


def test_a_managed_file_moved_under_every_hold_is_held_once(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "_memory/p0/plan.md", _NOTE)
    holds: list[str] = []

    def move(phase: str) -> None:
        if phase in ("locked", "relocked"):
            number = len(holds)
            memory = source.vault / "_memory"
            (memory / f"p{number}").rename(memory / f"p{number + 1}")
            holds.append(phase)

    _export(source, tmp_path / "a.zip", on_phase=move)

    plans = [name for name in _content(tmp_path / "a.zip") if name.endswith("plan.md")]
    assert plans == [f"memory/_memory/p{archive_module.LOCKED_ATTEMPTS}/plan.md"]


@pytest.mark.parametrize("folder", [True, False], ids=["file-to-folder", "folder-to-file"])
def test_a_file_that_became_a_folder_does_not_fail_the_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: bool
) -> None:
    source = make_vaults(tmp_path / "source")
    before, after = ("refs/foo", "refs/foo/bar") if folder else ("refs/foo/bar", "refs/foo")
    _put(source.vault, before, "a\n")

    def change(number: int) -> None:
        _put(source.vault, "log.txt", "x" * number)
        if number == archive_module.UNLOCKED_PASSES:
            (source.vault / before).unlink()
            if not folder:
                (source.vault / "refs" / "foo").rmdir()
            _put(source.vault, after, "b\n")

    _moving(monkeypatch, change, listings=9)

    _export(source, tmp_path / "a.zip")
    held = set(_content(tmp_path / "a.zip"))

    assert f"docs/{after}" in held
    assert f"docs/{before}" not in held


def test_a_move_by_hand_uses_no_attempt_of_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "_memory/p0/plan.md")
    moves = archive_module.LOCKED_ATTEMPTS - 1
    holds: list[str] = []
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    real = layout_module.iter_locked_files

    def locked(sources: VaultSources, report: Any) -> Iterator[Any]:
        # Two holds in which a file moved, then one that runs too long.
        if len(holds) == moves + 1:
            clock[0] += 1000.0
        yield from real(sources, report)

    def move(phase: str) -> None:
        if phase in ("locked", "relocked"):
            if len(holds) < moves:
                memory = source.vault / "_memory"
                (memory / f"p{len(holds)}").rename(memory / f"p{len(holds) + 1}")
            holds.append(phase)

    monkeypatch.setattr(archive_module, "iter_locked_files", locked)

    manifest, _said = _export(source, tmp_path / "a.zip", on_phase=move)

    assert not manifest.incomplete
    assert len(holds) == moves + 2


# Named paths the writer waits for


def test_a_named_path_behind_a_link_is_refused(tmp_path: Path) -> None:
    source, settings, books = _with_books(tmp_path)
    _put(books, "sub/x.md")
    sources, _notices = discover_sources(source.vault, None, settings)

    def swap(phase: str) -> None:
        if phase == "copied":
            (books / "sub").rename(books / "real")
            _make_link(books / "sub", books / "real")
            _journal(source.vault, "books/sub/x.md")

    manifest, _said = _export(
        source, tmp_path / "a.zip", sources=sources, include_documents=False, on_phase=swap
    )

    assert ("docs", "books/sub", "link") in _labels(manifest)


def test_a_named_path_listed_but_not_found_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, settings, books = _with_books(tmp_path)
    _put(books, "x.md")
    sources, _notices = discover_sources(source.vault, None, settings)

    def lost(*_arguments: Any) -> Any:
        raise FileNotFoundError("too long for this system")

    monkeypatch.setattr(archive_module, "_link_on_the_way", lost)

    def name_it(phase: str) -> None:
        if phase == "copied":
            _journal(source.vault, "books/x.md")

    manifest, _said = _export(
        source, tmp_path / "a.zip", sources=sources, include_documents=False, on_phase=name_it
    )

    assert _labels(manifest) == {("docs", "books/x.md", "unreadable")}


# The last archive that holds an emptied folder


def test_the_last_archive_of_an_emptied_folder_is_not_rotated_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    source = _configured(tmp_path, monkeypatch, dual=True)
    # To a synced folder, a complete copy of each run stays on this computer too.
    _change_profile(
        include_documents=True, synced=True, cleartext_acknowledged=True, git_acknowledged=True
    )
    _make_link(source.vault / "link", tmp_path / "outside")  # every run is incomplete
    for hour in (1, 2):
        assert _run(source, source.settings, hour).problems
    shutil.rmtree(source.vault / "papers")

    for hour in range(3, 3 + 2 * rotation.INCOMPLETE_KEPT):
        _run(source, source.settings, hour)

    (profile,) = read_profiles()[0].values()
    holding = {
        (record.kind, datetime.fromisoformat(record.created).hour)
        for record in profile.archives
        if "docs/papers/file.txt" in _content(record.path)
    }
    # The second run, not the first: what is remembered follows the incomplete runs.
    assert holding == {("local", 2), ("destination", 2)}


# Git data without the files that name a repository


@pytest.mark.parametrize(
    "name",
    ["_drafts/repo/.git/config", "_drafts/repo/.git/refs/heads/main", "_drafts/tree/.git"],
    ids=["no-head", "neither", "git-file"],
)
def test_part_of_a_repository_is_not_sent_to_a_folder_accepted_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    source = _synced(tmp_path, monkeypatch, history=True, repository=None)
    _put(source.vault, name)

    with pytest.raises(BackupError) as refused:
        _run(source, source.settings, 1)

    assert refused.value.key == "backup.error.scope_not_acknowledged"
    assert not _sent(tmp_path)


def test_git_data_is_recognised_in_part_and_bare() -> None:
    bare = [("docs", "mirror.git/HEAD"), ("docs", "mirror.git/config")]

    assert archive_module.holds_git(bare)
    assert not archive_module.holds_git([("docs", "notes/.gitignore"), bare[1]])


# Same bytes, but not a move


def test_a_twin_copied_before_a_deletion_does_not_drop_the_kept_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source")
    _put(source.vault, "gone/same.md", _NOTE)
    twin = _put(source.vault, "other/same.md", _NOTE)

    def change(number: int) -> None:
        _put(source.vault, "log.txt", "x" * number)
        if number == 2:  # copied again, after the file that will be deleted
            os.utime(twin, ns=(0, twin.stat().st_mtime_ns + 10**9))
        if number == archive_module.UNLOCKED_PASSES:
            (source.vault / "gone" / "same.md").unlink()

    _moving(monkeypatch, change, listings=9)

    _export(source, tmp_path / "a.zip")

    assert {"docs/gone/same.md", "docs/other/same.md"} <= set(_content(tmp_path / "a.zip"))


# Incomplete archives while they are all there is


def _dated_record(number: int, *, complete: bool) -> ArchiveRecord:
    return ArchiveRecord(
        name=f"{number}.zip",
        directory="d",
        size=1,
        created=(datetime(2026, 3, 1, 12, tzinfo=UTC) + timedelta(days=number)).isoformat(),
        set_id=str(number),
        kind="destination",
        history=True,
        pending=False,
        complete=complete,
        sequence=number,
    )


@pytest.mark.parametrize("complete", [True, False], ids=["after-a-complete-one", "none-complete"])
def test_incomplete_archives_keep_days_while_nothing_newer_is_complete(complete: bool) -> None:
    records = [_dated_record(0, complete=complete)]
    records += [_dated_record(number, complete=False) for number in range(1, 7)]

    assert rotation.expired(records, local=False) == []
    # The copies on this computer keep their small allowance.
    assert len(rotation.expired(records, local=True)) == 6 - rotation.INCOMPLETE_KEPT + (
        0 if complete else 1
    )


def test_incomplete_archives_older_than_a_complete_one_keep_the_small_allowance() -> None:
    records = [_dated_record(number, complete=False) for number in range(6)]
    records.append(_dated_record(6, complete=True))

    gone = {record.name for record in rotation.expired(records, local=False)}

    assert gone == {"0.zip", "1.zip", "2.zip"}


def test_the_last_archive_of_a_folder_no_longer_wanted_and_gone_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _configured(tmp_path, monkeypatch, dual=True)
    extra = source.vault / "extra"
    _put(extra, "e.md")
    named = source.settings.model_copy(
        update={"write_paths": [*source.settings.write_paths, extra]}
    )
    _make_link(source.base / "_memory" / "link", tmp_path / "outside")  # never complete
    for hour in (1, 2):
        assert _run(source, named, hour).problems
    shutil.rmtree(extra)

    for hour in range(3, 3 + 2 * rotation.INCOMPLETE_KEPT):
        _run(source, source.settings, hour)

    (profile,) = read_profiles()[0].values()
    holding = {
        datetime.fromisoformat(record.created).hour
        for record in profile.archives
        if "docs/extra/e.md" in _content(record.path)
    }
    assert holding == {2}
