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
"""The archive engine and the import: consistency, round trip and refusals."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import sys
import warnings
import zipfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from datacron.backup import BackupError
from datacron.backup import archive as archive_module
from datacron.backup.archive import snapshot_vault, verify_archive, write_archive
from datacron.backup.restore import import_archive
from datacron.backup.runner import export_archive
from datacron.core import durability
from datacron.core.config import Settings
from datacron.core.operation_log import OperationJournal, OperationRecord
from datacron.core.vault_writer import VaultLockBusyError

from .backup_vaults import Vaults, make_vaults, tree


@pytest.fixture(autouse=True)
def _no_real_onedrive(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)


def _export(vaults: Vaults, output: Path, **options: Any) -> None:
    export_archive(output, vaults.sources(), vaults.settings, **options)


def _populate(vaults: Vaults) -> None:
    vaults.write("_memory/alpha.md", "# Alpha\n\nfirst version\n")
    vaults.write("_memory/alpha.md", "# Alpha\n\nsecond version\n")
    vaults.write("_drafts/draft.md", "# Draft\n\ntext\n")
    vaults.write("_memory/Ann\u00e9e 2026/r\u00e9sum\u00e9.md", "# R\u00e9sum\u00e9\n")
    (vaults.base / ".datacron" / "ulids.json.migrated").write_text("{}\n", encoding="utf-8")
    (vaults.base / "_runbooks" / "demo-runbook").mkdir(parents=True)
    (vaults.base / "_runbooks" / "demo-runbook" / "README.md").write_bytes(b"# Demo\r\n")
    (vaults.vault / "handbook.md").write_text("owner document\n", encoding="utf-8")


@pytest.mark.parametrize("dual", [False, True], ids=["single", "dual"])
def test_round_trip_is_byte_exact(tmp_path: Path, dual: bool) -> None:
    source = make_vaults(tmp_path / "source", dual=dual)
    _populate(source)
    sidecar = source.base / ".datacron"
    for name in ("logs", "scrubber", "locks", "index"):
        (sidecar / name).mkdir(exist_ok=True)
        (sidecar / name / "machine.txt").write_text("x", encoding="utf-8")
    (sidecar / ".ulids.json.0123456789abcdef0123456789abcdef.tmp").write_text("x")
    os.utime(source.base / "_memory" / "alpha.md", ns=(10**18, 10**18))
    archive = tmp_path / "all.zip"

    _export(source, archive)
    target = tmp_path / "new"
    memory_target = tmp_path / "new-memory" if dual else None
    result = import_archive(archive, target, memory_target, Settings())

    base = result.memory_root or result.vault_root
    for name in ("_memory", "_runbooks"):
        assert tree(base, name) == tree(source.base, name)
    assert tree(result.vault_root, "_drafts") == tree(source.vault, "_drafts")
    for name in ("oplog", "history"):
        assert tree(base / ".datacron", name) == tree(sidecar, name)
    assert tree(base / ".datacron", "history")
    assert (base / ".datacron" / "ulids.json.migrated").is_file()
    assert (base / ".datacron" / "VAULT.yaml").read_bytes() == (sidecar / "VAULT.yaml").read_bytes()
    assert (base / "_memory" / "alpha.md").stat().st_mtime_ns == 10**18
    assert not (result.vault_root / "handbook.md").exists()
    assert not list((base / ".datacron" / "scrubber").glob("*"))
    with zipfile.ZipFile(archive) as opened:
        names = opened.namelist()
    assert names[-1] == "manifest.json"
    banned = ("machine.txt", ".tmp", ".lock", ".db")
    assert not [name for name in names if name.endswith(banned)]


def test_documents_outside_the_write_folders_are_counted(tmp_path: Path) -> None:
    source = make_vaults(tmp_path, dual=True)
    _populate(source)

    _, _, left_out = export_archive(tmp_path / "a.zip", source.sources(), source.settings)

    assert left_out == 1


def test_writes_during_the_copy_are_consistent(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source", dual=True)
    _populate(source)
    source.write("_memory/moved.md", "# Moved\n")
    source.write("_memory/removed.md", "# Removed\n")
    memory = source.base / "_memory"
    busy: list[type[Exception]] = []

    def concurrent(phase: str) -> None:
        if phase == "copied":
            source.write("_memory/alpha.md", "# Alpha\n\nthird version\n")
            source.write("_memory/late.md", "# Late\n")
            (memory / "moved.md").rename(memory / "renamed.md")
            (memory / "removed.md").unlink()
        if phase == "locked":
            try:
                asyncio.run(
                    source.writer(lock_timeout=0.1).write_note_atomic(
                        "_memory/blocked.md", "x", overwrite=False
                    )
                )
            except VaultLockBusyError as exc:
                busy.append(type(exc))

    archive = tmp_path / "a.zip"
    _export(source, archive, on_phase=concurrent)
    result = import_archive(archive, tmp_path / "new", tmp_path / "new-mem", Settings())

    assert busy, "the writer was not excluded while the snapshot was finalized"
    assert result.memory_root is not None
    assert tree(result.memory_root, "_memory") == tree(source.base, "_memory")
    assert tree(result.memory_root / ".datacron", "oplog", "history") == tree(
        source.base / ".datacron", "oplog", "history"
    )


def test_locked_phase_does_not_reread_unchanged_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path)
    for index in range(300):
        (source.base / "_memory" / f"note-{index:03d}.md").write_text(f"# {index}\n")
    reads: Counter[str] = Counter()
    real = archive_module._stable_read

    def counting(path: Path) -> Any:
        reads[path.name] += 1
        return real(path)

    monkeypatch.setattr(archive_module, "_stable_read", counting)

    with snapshot_vault(source.sources()) as snapshot:
        locked = snapshot.locked_seconds

    assert [count for name, count in reads.items() if name.startswith("note-")] == [1] * 300
    assert locked < source.settings.vault_lock_timeout_seconds


def test_a_pending_operation_is_archived_labelled_and_restored(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    _populate(source)
    journal = OperationJournal(source.vault, retention_days=30, history_mode="full")
    journal.write_pending(
        OperationRecord(
            operation_id="0123456789abcdef",
            timestamp=journal.next_timestamp(),
            op="patch_note_section",
            tool="patch_note_section",
            note_id=None,
            rel_path="_memory/alpha.md",
            before_hash="0" * 64,
            after_hash="1" * 64,
            actor="test",
            parameters={},
            history_stored=False,
        )
    )
    pending = tree(source.vault / ".datacron" / "oplog", "pending")

    archive = tmp_path / "a.zip"
    manifest, notices, _ = export_archive(archive, source.sources(), source.settings)
    result = import_archive(archive, tmp_path / "new", None, Settings())

    assert pending
    assert manifest.pending_operation
    assert "backup.notice.pending_operation" in {notice.key for notice in notices}
    assert tree(result.vault_root / ".datacron" / "oplog", "pending") == pending


def test_a_corrupted_journal_is_never_published(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    _populate(source)
    journal = source.vault / ".datacron" / "oplog" / "operations.jsonl"
    lines = journal.read_bytes().splitlines(keepends=True)
    journal.write_bytes(b"".join(lines[1:]))

    with pytest.raises(BackupError) as refused:
        _export(source, tmp_path / "a.zip")

    assert refused.value.key == "backup.error.journal_invalid"
    assert not list(tmp_path.glob("*.zip*"))


def test_export_never_overwrites_nor_writes_inside_the_vault(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    existing = tmp_path / "a.zip"
    existing.write_bytes(b"keep")

    for output, key in (
        (existing, "backup.error.output_exists"),
        (source.vault / "a.zip", "backup.error.inside_vault"),
    ):
        with pytest.raises(BackupError) as refused:
            _export(source, output)
        assert refused.value.key == key
    assert existing.read_bytes() == b"keep"


def test_a_link_in_an_archived_folder_is_refused(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = source.vault / "_memory" / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        # Creating a symlink needs a privilege on Windows; a junction does not.
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(outside), str(link))
        else:
            raise

    with pytest.raises(BackupError) as refused:
        _export(source, tmp_path / "a.zip")

    assert refused.value.key == "backup.error.link"


def test_a_highly_compressible_file_stays_restorable(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    (source.vault / "_memory" / "zeros.md").write_bytes(b"0" * (4 * 1024 * 1024))

    _export(source, tmp_path / "a.zip")

    assert verify_archive(tmp_path / "a.zip")


Mutation = Callable[[dict[str, Any], dict[str, bytes]], None]


def _rewrite(source: Path, target: Path, mutate: Mutation) -> None:
    """Copy an archive after changing its manifest and members."""
    with zipfile.ZipFile(source) as opened:
        members = {name: opened.read(name) for name in opened.namelist()}
    manifest = json.loads(members.pop("manifest.json"))
    mutate(manifest, members)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as written:
        for name, data in members.items():
            info = zipfile.ZipInfo(name)
            info.filename = name
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            written.writestr(info, data)
        written.writestr("manifest.json", json.dumps(manifest))


def _add(manifest: dict[str, Any], members: dict[str, bytes], path: str, data: bytes) -> None:
    manifest["files"].append(
        {
            "role": "memory",
            "path": path,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "mtime_ns": 0,
        }
    )
    members[f"memory/{path}"] = data


@pytest.fixture
def good_archive(tmp_path: Path) -> Path:
    source = make_vaults(tmp_path / "source")
    _populate(source)
    archive = tmp_path / "good.zip"
    _export(source, archive)
    return archive


def _assert_refused(archive: Path, tmp_path: Path, key: str) -> None:
    target = tmp_path / "target"
    with pytest.raises(BackupError) as refused:
        import_archive(archive, target, None, Settings())
    assert refused.value.key == key
    assert not target.exists()
    assert not list(tmp_path.glob(".dc-import-*"))


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "C:/temp/x.md",
        "../escape.md",
        "_memory/../../escape.md",
        "_memory\\escape.md",
        "_memory//x.md",
        "./x.md",
        "_memory/CON",
        "_memory/nul.md",
        "_memory/com1.txt",
        "_memory/trailing./x.md",
        "_memory/trailing ",
        "_memory/control\x01.md",
        "_memory/stream:x.md",
    ],
)
def test_unsafe_names_are_refused_before_any_write(
    good_archive: Path, tmp_path: Path, path: str
) -> None:
    bad = tmp_path / "bad.zip"
    _rewrite(good_archive, bad, lambda manifest, members: _add(manifest, members, path, b"x"))

    _assert_refused(bad, tmp_path, "backup.error.unsafe_name")
    assert not (tmp_path / "escape.md").exists()


@pytest.mark.parametrize(
    "paths",
    [
        ("_memory/Case.md", "_memory/case.md"),
        ("_memory/Dir/a.md", "_memory/dir/b.md"),
        ("_memory/caf\u00e9.md", "_memory/cafe\u0301.md"),
        ("_memory/both", "_memory/both/inside.md"),
    ],
)
def test_colliding_names_are_refused(
    good_archive: Path, tmp_path: Path, paths: tuple[str, str]
) -> None:
    def mutate(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        for path in paths:
            _add(manifest, members, path, b"x")

    bad = tmp_path / "bad.zip"
    _rewrite(good_archive, bad, mutate)

    _assert_refused(bad, tmp_path, "backup.error.name_collision")


def _tamper(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    name = "memory/_memory/alpha.md"
    members[name] = members[name].upper()


def _resize(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    members["memory/_memory/alpha.md"] += b"more"


def _extra(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    members["memory/_memory/unlisted.md"] = b"x"


def _absent(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    del members["memory/_memory/alpha.md"]


def _newer(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    manifest["format_version"] = 99


def _bomb(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    _add(manifest, members, "_memory/bomb.md", b"\x00" * (8 * 1024 * 1024))


def _wrong_blob(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    _add(manifest, members, f".datacron/history/{'a' * 64}", b"not that hash")


@pytest.mark.parametrize(
    ("mutate", "key"),
    [
        (_tamper, "backup.error.content_differs"),
        (_resize, "backup.error.content_differs"),
        (_extra, "backup.error.entries_differ"),
        (_absent, "backup.error.entries_differ"),
        (_newer, "backup.error.newer_format"),
        (_bomb, "backup.error.too_large"),
        (_wrong_blob, "backup.error.content_differs"),
    ],
)
def test_altered_archives_are_refused(
    good_archive: Path, tmp_path: Path, mutate: Mutation, key: str
) -> None:
    bad = tmp_path / "bad.zip"
    _rewrite(good_archive, bad, mutate)

    _assert_refused(bad, tmp_path, key)


def test_a_symlink_entry_is_refused(good_archive: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(good_archive) as opened, zipfile.ZipFile(bad, "w") as written:
        for info in opened.infolist():
            data = opened.read(info.filename)
            if info.filename == "memory/_memory/alpha.md":
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            written.writestr(info, data)

    _assert_refused(bad, tmp_path, "backup.error.unsafe_name")


@pytest.mark.parametrize("ceiling", ["MAX_ENTRIES", "MAX_TOTAL_BYTES"])
def test_the_ceilings_are_enforced(
    good_archive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ceiling: str
) -> None:
    monkeypatch.setattr(archive_module, ceiling, 1)

    _assert_refused(good_archive, tmp_path, "backup.error.too_large")


@pytest.mark.parametrize("keep", [0.5, 0.99])
def test_a_truncated_archive_is_refused(good_archive: Path, tmp_path: Path, keep: float) -> None:
    bad = tmp_path / "bad.zip"
    data = good_archive.read_bytes()
    bad.write_bytes(data[: int(len(data) * keep)])

    _assert_refused(bad, tmp_path, "backup.error.corrupt")


def test_a_duplicate_entry_is_refused(good_archive: Path, tmp_path: Path) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(good_archive, "a") as opened:
            opened.writestr("memory/_memory/alpha.md", b"second")

    _assert_refused(good_archive, tmp_path, "backup.error.invalid_manifest")


def test_a_non_empty_target_is_left_untouched(good_archive: Path, tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "mine.md").write_text("mine")

    with pytest.raises(BackupError) as refused:
        import_archive(good_archive, target, None, Settings())

    assert refused.value.key == "backup.error.target_not_empty"
    assert [path.name for path in target.iterdir()] == ["mine.md"]


def test_an_empty_target_is_used_and_a_dry_run_writes_nothing(
    good_archive: Path, tmp_path: Path
) -> None:
    target = tmp_path / "target"

    dry = import_archive(good_archive, target, None, Settings(), dry_run=True)
    assert not dry.restored
    assert not target.exists()

    target.mkdir()
    assert import_archive(good_archive, target, None, Settings()).restored
    assert (target / "_memory" / "alpha.md").is_file()


def test_a_failed_second_move_leaves_both_targets_as_they_were(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "source", dual=True)
    _populate(source)
    archive = tmp_path / "a.zip"
    _export(source, archive)
    docs, memory = tmp_path / "out" / "docs", tmp_path / "out2" / "memory"
    docs.mkdir(parents=True)

    real = durability.replace_with_windows_retry

    def failing(origin: Path, destination: Path) -> None:
        if destination == memory.resolve():
            raise PermissionError("held")
        real(origin, destination)

    monkeypatch.setattr("datacron.backup.restore.replace_with_windows_retry", failing)

    with pytest.raises(PermissionError):
        import_archive(archive, docs, memory, Settings())

    assert docs.is_dir()
    assert not list(docs.iterdir())
    assert not memory.exists()
    assert not memory.parent.exists()
    assert not list(tmp_path.rglob(".dc-import-*"))


def test_layout_and_targets_must_match(good_archive: Path, tmp_path: Path) -> None:
    for target, memory, key in (
        (tmp_path / "a", tmp_path / "b", "backup.error.memory_target_refused"),
        (Path.home(), None, "backup.error.target_unsafe"),
    ):
        with pytest.raises(BackupError) as refused:
            import_archive(good_archive, target, memory, Settings())
        assert refused.value.key == key


def test_an_archive_is_written_from_one_snapshot_twice(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "source")
    _populate(source)

    with snapshot_vault(source.sources()) as snapshot:
        full = write_archive(snapshot, tmp_path / "full.zip", include_history=True)
        light = write_archive(snapshot, tmp_path / "light.zip", include_history=False)

    assert full.set_id == light.set_id
    assert full.history_included
    assert not light.history_included
    assert light.missing_history > 0 == full.missing_history
    assert not [entry for entry in light.files if "/history/" in entry.path]
