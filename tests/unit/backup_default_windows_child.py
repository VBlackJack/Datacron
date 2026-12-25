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
"""Scenarios of ``test_backup_default_windows``, run in a process of their own.

The process clears the long path bit of its own environment block, which is what a
Windows left at its default gives every program. The registry is never touched.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.backup import BackupError
from datacron.backup import restore as restore_module
from datacron.backup.archive import snapshot_vault, verify_archive, write_archive
from datacron.backup.layout import discover_sources
from datacron.backup.restore import import_archive
from datacron.backup.runner import verify_named_archive
from datacron.cli import app
from datacron.cli_backup import _count_secrets, _say_what_a_run_takes
from datacron.core.config import Settings
from datacron.core.paths import is_over_path_limit
from datacron.i18n import t
from datacron.migration import TOMBSTONE_PREFIX

from .backup_vaults import Vaults, make_vaults

_MAX_PATH = 260
_PREFIX = "\\\\?\\"
_DATE_NS = 10**18
_LONG_PATHS_BIT = 0x80
_PEB_BIT_FIELD = 3


def _turn_long_paths_off() -> None:
    if sys.platform == "win32":
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.RtlGetCurrentPeb.restype = ctypes.c_void_p
        ntdll.RtlAreLongPathsEnabled.restype = ctypes.c_ubyte
        field = ctypes.c_ubyte.from_address(ntdll.RtlGetCurrentPeb() + _PEB_BIT_FIELD)
        field.value &= ~_LONG_PATHS_BIT & 0xFF
        assert ntdll.RtlAreLongPathsEnabled() == 0


def _junction(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def _wide(path: Path) -> Path:
    """Reach a path of any length, without the code under test."""
    return Path(_PREFIX + str(path))


def _put(path: Path, data: bytes = b"content\n") -> None:
    _wide(path.parent).mkdir(parents=True, exist_ok=True)
    _wide(path).write_bytes(data)
    os.utime(_wide(path), ns=(_DATE_NS, _DATE_NS))


def _tree(root: Path) -> dict[str, bytes]:
    base = _wide(root)
    return {
        path.relative_to(base).as_posix(): path.read_bytes()
        for path in base.rglob("*")
        if path.is_file()
    }


def _folders(root: Path) -> set[str]:
    base = _wide(root)
    return {p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_dir()}


# A long file name, and folders that are over the limit by themselves.
_LONG_FILE = f"_memory/{'a' * 230}.md"
_DEEP = f"_memory/{'d' * 120}/{'e' * 120}"
_LONG_FOLDER = f"{_DEEP}/note.md"
_REPOSITORY = f"_drafts/{'r' * 120}/{'s' * 120}"


def _long_vault(root: Path, *, dual: bool) -> tuple[Vaults, list[Path]]:
    """Return a vault with history, long notes and a long git repository."""
    vaults = make_vaults(root, dual=dual)
    vaults.write("_memory/short.md", "# Short\n")
    vaults.write("_memory/short.md", "# Short, again\n")
    repository = vaults.vault / _REPOSITORY
    files = [
        vaults.base / _LONG_FILE,
        vaults.base / _LONG_FOLDER,
        repository / ".git" / "HEAD",
        repository / ".git" / "config",
    ]
    for path in files:
        assert len(str(path)) >= _MAX_PATH
        _put(path)
    return vaults, files


def _export(vaults: Vaults, target: Path) -> None:
    with snapshot_vault(vaults.sources()) as snapshot:
        manifest = write_archive(snapshot, target, include_history=True)
    assert not manifest.problems, manifest.problems
    held = {entry.path for entry in manifest.files}
    wanted = {_LONG_FILE, _LONG_FOLDER, f"{_REPOSITORY}/.git/HEAD", f"{_REPOSITORY}/.git/config"}
    assert wanted <= held, wanted - held
    assert snapshot.documents_left_out == 0


def _no_temporary(folder: Path) -> None:
    left = [p.name for p in _wide(folder).iterdir() if p.name.startswith(".dc-import-")]
    assert not left, left


def round_trip(root: Path, *, dual: bool) -> None:
    vaults, files = _long_vault(root / "s", dual=dual)
    archive = root / "a.zip"
    _export(vaults, archive)
    verify_archive(archive)

    # Over the limit before anything is put in it.
    there = root / ("t" * 120) / ("u" * 130)
    memory = there / "memory" if dual else None
    # What a killed run left, with a file only the long form can delete.
    old = there / ".dc-import-00000000"
    _put(old / ("o" * 100))
    os.utime(_wide(old), ns=(_DATE_NS, _DATE_NS))

    result = import_archive(archive, there / "docs", memory, Settings())

    assert not str(result.vault_root).startswith(_PREFIX)
    assert not str(result.memory_root).startswith(_PREFIX)
    restored = result.memory_root or result.vault_root
    for source, target in ((vaults.base, restored), (vaults.vault, result.vault_root)):
        for name in ("_memory", "_drafts"):
            if (source / name).is_dir():
                assert _tree(target / name) == _tree(source / name)
    for path in files:
        base, into = vaults.vault, result.vault_root
        if "_memory" in path.parts:
            base, into = vaults.base, restored
        assert _wide(into / path.relative_to(base)).stat().st_mtime_ns == _DATE_NS
    git = result.vault_root / _REPOSITORY / ".git"
    assert {"refs", "objects"} <= _folders(git)
    _no_temporary(there)

    # A target that holds something is seen, however long its path.
    with pytest.raises(BackupError) as refused:
        import_archive(archive, result.vault_root, memory and there / "other", Settings())
    assert refused.value.key == "backup.error.target_not_empty"


def failed_import(root: Path) -> None:
    vaults, _ = _long_vault(root / "s", dual=False)
    archive = root / "a.zip"
    _export(vaults, archive)
    there = root / ("t" * 120) / ("u" * 130)

    def fail(memory: Path, **_: object) -> None:
        raise PermissionError(13, "refused", str(memory / _LONG_FILE))

    patch = pytest.MonkeyPatch()
    patch.setattr(restore_module, "initialize_vault", fail)
    with pytest.raises(PermissionError) as failed:
        import_archive(archive, there / "docs", None, Settings())
    assert _PREFIX not in str(failed.value.filename)
    # The temporary folder and every folder made for it are gone.
    assert not _wide(root / ("t" * 120)).exists()

    def clash(_archive: Path, roots: dict[str, Path]) -> None:
        raise FileExistsError(17, "exists", str(roots["docs"] / _LONG_FILE))

    patch.setattr(restore_module, "extract_archive", clash)
    with pytest.raises(BackupError) as refused:
        import_archive(archive, there / "docs", None, Settings())
    assert refused.value.key == "backup.error.name_collision"
    assert _PREFIX not in str(refused.value.params)


def long_archive_path(root: Path) -> None:
    vaults, _ = _long_vault(root / "s", dual=False)
    archive = root / "a.zip"
    _export(vaults, archive)
    far = root / ("z" * 120) / ("y" * 130) / "a.zip"
    _put(far, archive.read_bytes())

    verify_named_archive(str(far))
    # A link given as a target is seen, however long its path.
    link = root / ("z" * 120) / ("j" * 130)
    _junction(_wide(link), _wide(root / "s"))
    with pytest.raises(BackupError) as refused:
        import_archive(far, link, None, Settings())
    os.rmdir(_wide(link))
    assert refused.value.key == "backup.error.link"
    assert _PREFIX not in str(refused.value.params)
    import_archive(far, root / "n", None, Settings())
    assert _wide(root / "n" / _LONG_FILE).is_file()

    with zipfile.ZipFile(_wide(far), "w") as damaged:
        damaged.writestr("x", "x")
    with pytest.raises(BackupError) as refused:
        verify_named_archive(str(far))
    assert _PREFIX not in str(refused.value.params)


def before_a_run(root: Path) -> None:
    """What is counted and said before a run sees the long files too."""
    vaults, _ = _long_vault(root / "s", dual=False)
    secret = "AKIA" + "ABCDEFGHIJKLMNOP"
    _put(vaults.base / _LONG_FILE, f"aws_access_key_id = {secret}\n".encode())
    assert _count_secrets(vaults.sources(), vaults.settings) == 1
    _say_what_a_run_takes(vaults.sources(), history=True, local_copies=False)


def deep_memory_root(root: Path) -> None:
    """History blobs are over the limit under a memory root that is not."""
    deep = root / ("m" * (190 - len(str(root))))
    vaults = make_vaults(deep / "s")
    vaults.write("_memory/short.md", "# Short\n")
    vaults.write("_memory/short.md", "# Short, again\n")
    history = vaults.base / ".datacron" / "history"
    # Made with long paths on: the writer itself cannot take its lock that deep.
    _control(root)
    blobs = [p.name for p in _wide(history).iterdir()]
    assert blobs
    assert len(str(history / blobs[0])) >= _MAX_PATH

    with snapshot_vault(vaults.sources()) as snapshot:
        manifest = write_archive(snapshot, root / "a.zip", include_history=True)

    assert not manifest.problems, manifest.problems
    held = {entry.path for entry in manifest.files}
    assert {f".datacron/history/{name}" for name in blobs} <= held
    _say_what_a_run_takes(vaults.sources(), history=True, local_copies=False)


def deep_vault(root: Path) -> None:
    """The vault itself is over the limit, as after a restore into a deep folder."""
    vaults = make_vaults(root / ("v" * 130) / ("w" * 130))
    vaults.write("_memory/short.md", "# Short\n")
    vaults.write("_memory/short.md", "# Short, again\n")
    assert len(str(vaults.base)) >= _MAX_PATH
    _control(root)
    archive = root / "a.zip"

    with snapshot_vault(vaults.sources()) as snapshot:
        manifest = write_archive(snapshot, archive, include_history=True)

    assert not manifest.problems, manifest.problems
    held = {entry.path for entry in manifest.files}
    assert "_memory/short.md" in held
    assert any(path.startswith(".datacron/history/") for path in held)

    # An emptied vault is still told from a missing one.
    _wide(vaults.base / "_memory" / "short.md").unlink()
    with snapshot_vault(vaults.sources()) as snapshot:
        assert not snapshot.problems, snapshot.problems

    # A vault under this one is not a target, however deep.
    with pytest.raises(BackupError) as refused:
        import_archive(archive, vaults.base / "inside", None, Settings())
    assert refused.value.key == "backup.error.target_in_vault"
    assert _PREFIX not in str(refused.value.params)


def deep_tombstone(root: Path) -> None:
    """Notes left by a migration are seen under a vault that is over the limit."""
    vaults = make_vaults(root / ("v" * 130) / ("w" * 130))
    tombstone = vaults.base / ".datacron" / f"{TOMBSTONE_PREFIX}one"
    _put(tombstone / "_memory" / "left.md")
    _control(root)

    with snapshot_vault(vaults.sources()) as snapshot:
        manifest = write_archive(snapshot, root / "a.zip", include_history=True)

    reasons = [(problem.reason, problem.path) for problem in manifest.problems]
    assert reasons == [("left_by_migration", f".datacron/{tombstone.name}")], reasons


def named_and_pointed(root: Path) -> None:
    """What the journal, a git pointer, a setting or a migration names, all over the limit."""
    vaults = make_vaults(root / "s")
    note = f"_drafts/{'n' * 120}/{'o' * 120}/note.md"
    vaults.write(note, "# Named by the journal\n")
    # Renamed by hand since: the journal still has the former spelling.
    spelled = f"{note.rsplit('/', 1)[0]}/Note.md"
    os.rename(_wide(vaults.vault / note), _wide(vaults.vault / spelled))
    outside = f"{'w' * 120}/{'x' * 120}"
    _put(vaults.vault / outside / "doc.md")
    vaults.settings = vaults.settings.model_copy(
        update={"write_paths": [*vaults.settings.write_paths, vaults.vault / outside]}
    )
    repository = vaults.vault / _REPOSITORY
    for name in ("HEAD", "config"):
        _put(repository / ".git" / name)
    _put(repository / "store" / "objects" / "kept")
    _put(repository / "worktree" / ".git", b"gitdir: ../store\n")
    _put(repository / ".git" / "objects" / "info" / "alternates", b"../../store/objects\n")
    tombstone = vaults.base / ".datacron" / f"{TOMBSTONE_PREFIX}{'z' * 200}"
    _put(tombstone / "_memory" / "left.md")
    _control(root)

    with snapshot_vault(vaults.sources()) as snapshot:
        manifest = write_archive(snapshot, root / "a.zip", include_history=True)

    reasons = [(problem.reason, problem.path) for problem in manifest.problems]
    assert reasons == [("left_by_migration", f".datacron/{tombstone.name}")], reasons
    held = {entry.path for entry in manifest.files}
    assert {spelled, f"{outside}/doc.md"} <= held
    assert note not in held
    assert not snapshot.notices, snapshot.notices


def expected_folders(root: Path) -> None:
    """Folders over the limit are told apart: there and empty, emptied, or outside."""
    vaults = make_vaults(root / ("v" * 130) / ("w" * 130), dual=True)
    empty, former = vaults.vault / ("e" * 120), vaults.vault / ("f" * 120)
    outside = root / ("o" * 130) / ("p" * 130)
    for folder in (empty, former, outside):
        _wide(folder).mkdir(parents=True)
    settings = vaults.settings.model_copy(
        update={"write_paths": [*vaults.settings.write_paths, empty, outside]}
    )
    _control(root)

    sources, notices = discover_sources(vaults.vault, vaults.memory, settings)
    assert [notice.key for notice in notices] == ["backup.notice.write_folder_outside"]

    # A documents vault that never held a file, beside folders that are only empty.
    sources = replace(
        sources,
        include_documents=True,
        held=(former,),
        held_since={str(former): "2026-01-01T00:00:00+00:00"},
    )
    with snapshot_vault(sources) as snapshot:
        assert not snapshot.problems, snapshot.problems
        assert not snapshot.lacking, snapshot.lacking

    # Emptied while the backup runs: said, and the copy already taken stays.
    document = vaults.vault / "doc.md"
    _put(document)

    def empty_the_documents(phase: str) -> None:
        if phase == "copied":
            _wide(document).unlink()
            for folder in _wide(vaults.vault).iterdir():
                folder.rmdir()

    with snapshot_vault(sources, on_phase=empty_the_documents) as snapshot:
        assert snapshot.problems.get(("docs", ".")) == "empty_folder", snapshot.problems


def files_over_the_limit(root: Path) -> None:
    """The restore counts the files a program without long paths cannot open."""
    vaults, _ = _long_vault(root / "s", dual=False)
    archive = root / "a.zip"
    _export(vaults, archive)

    result = import_archive(archive, root / "n", None, Settings())

    restored = _wide(result.vault_root)
    long = [
        path
        for path in restored.rglob("*")
        if path.is_file() and len(str(path).removeprefix(_PREFIX)) >= _MAX_PATH
    ]
    assert long
    assert result.over_path_limit == len(long), (result.over_path_limit, long)

    short = make_vaults(root / "h")
    with snapshot_vault(short.sources()) as snapshot:
        write_archive(snapshot, root / "h.zip", include_history=True)
    assert import_archive(root / "h.zip", root / "m", None, Settings()).over_path_limit == 0


def two_unit_characters(root: Path) -> None:
    """Paths under the limit in characters and over it in the units Windows counts."""
    face, chars, faces = "\U0001f600", 245, 20
    vaults = make_vaults(root / "s")
    folder = vaults.vault / "_drafts"
    plain = chars - len(str(folder / ".md"))
    assert plain >= faces, "the temporary folder is too deep for this scenario"
    name = f"{face * faces}{'a' * (plain - faces)}.md"
    note = folder / name
    assert len(str(note)) == chars
    assert is_over_path_limit(str(note))
    _put(note)
    # A target of the same kind: it is the folder itself that Windows refuses.
    target = root / (face * 120) / "t"
    assert len(str(target)) < 248
    assert is_over_path_limit(str(target))
    _wide(target).mkdir(parents=True)
    _control(root)
    for path in (note, target):
        with pytest.raises(FileNotFoundError):
            os.stat(path)

    archive = root / "a.zip"
    with snapshot_vault(vaults.sources()) as snapshot:
        manifest = write_archive(snapshot, archive, include_history=True)
    assert not manifest.problems, manifest.problems
    assert f"_drafts/{name}" in {entry.path for entry in manifest.files}

    result = import_archive(archive, target, None, Settings())

    assert _tree(result.vault_root / "_drafts") == _tree(folder)
    _no_temporary(target.parent)
    with pytest.raises(BackupError) as refused:
        import_archive(archive, target, None, Settings())
    assert refused.value.key == "backup.error.target_not_empty"


def index_too_long(root: Path) -> None:
    """A restored folder that leaves the search index no room is named as the cause."""
    vaults = make_vaults(root / "s")
    vaults.write("_memory/short.md", "# Short\n")
    archive = root / "a.zip"
    with snapshot_vault(vaults.sources()) as snapshot:
        write_archive(snapshot, archive, include_history=False)

    # No room for the index file and its temporary name, then the folder itself too long.
    for stem, length in (("b", 200), ("c", 300)):
        for form in ("text", "json"):
            target = root / f"{stem}-{form}"
            target = target / ("d" * (length - len(str(target)) - 1))
            assert len(str(target)) == length
            arguments = ["import", str(archive), "--vault", str(target)]
            if form == "json":
                arguments.append("--json")

            done = CliRunner().invoke(app, arguments)

            assert done.exit_code == 0, (done.output, done.exception)
            sentence = t("backup.notice.index_path_too_long")
            if form == "json":
                assert json.loads(done.stdout)["index_error"] == sentence, done.stdout
            else:
                assert sentence in done.output, done.output


def _control(root: Path) -> None:
    """Turn long paths off, and show that a long plain path is refused from here on."""
    _turn_long_paths_off()
    probe = root / ("p" * 100) / ("q" * 160)
    _put(probe)
    try:
        probe.read_bytes()
    except FileNotFoundError:
        return
    raise AssertionError("the control failed: a long plain path still opens")


def main() -> None:
    name, root = sys.argv[1], Path(sys.argv[2]).resolve()
    if name.startswith("round_trip"):
        _control(root)
        round_trip(root, dual=name.endswith("dual"))
    else:
        early = (
            failed_import,
            long_archive_path,
            before_a_run,
            files_over_the_limit,
            index_too_long,
        )
        # The vaults of the others are made while long paths are still on.
        late = (
            deep_memory_root,
            deep_vault,
            deep_tombstone,
            named_and_pointed,
            expected_folders,
            two_unit_characters,
        )
        scenarios = (*early, *late)
        if name in {scenario.__name__ for scenario in early}:
            _control(root)
        {scenario.__name__: scenario for scenario in scenarios}[name](root)
    print("scenario passed")


if __name__ == "__main__":
    main()
