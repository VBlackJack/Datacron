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
"""Damaged disks, odd targets and paths in the extended form, during backup and restore."""

from __future__ import annotations

import hashlib
import sys
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from datacron.backup import BackupError
from datacron.backup import archive as archive_module
from datacron.backup import restore as restore_module
from datacron.backup.archive import snapshot_vault, verify_archive, write_archive
from datacron.backup.layout import discover_sources
from datacron.backup.restore import import_archive
from datacron.core.config import Settings
from datacron.core.paths import extended_length_path, strip_extended_length_prefix
from datacron.core.scope import LinkedPathError

from .backup_vaults import make_vaults

_PREFIX = "\\\\?\\"
_ON_WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("\\\\?\\Volume{45c7a820}\\docs", "\\\\?\\Volume{45c7a820}\\docs"),
        ("\\\\?\\GLOBALROOT\\Device\\x", "\\\\?\\GLOBALROOT\\Device\\x"),
        ("\\\\?\\unc\\server\\share\\x", "\\\\server\\share\\x"),
    ],
)
def test_the_prefix_stays_unless_a_plain_path_follows(raw: str, expected: str) -> None:
    assert str(strip_extended_length_prefix(Path(raw))) == expected


def test_a_target_that_resolves_to_a_relative_path_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        restore_module, "strip_extended_length_prefix", lambda _: Path("Volume{45c7a820}")
    )

    with pytest.raises(BackupError) as refused:
        restore_module._checked_target(tmp_path / "n", ())

    assert refused.value.key == "backup.error.target_unsafe"


@_ON_WINDOWS
@pytest.mark.parametrize("name", ["Restore ", "Restore."])
@pytest.mark.parametrize("below", ["docs", ""], ids=["parent", "leaf"])
def test_a_new_folder_ending_in_a_space_or_a_dot_is_refused(
    tmp_path: Path, name: str, below: str
) -> None:
    # Windows drops it from the last name of a plain path before Datacron sees it.
    target = tmp_path / name / below if below else Path(f"{_PREFIX}{tmp_path}\\{name}")
    source = make_vaults(tmp_path / "s")
    with snapshot_vault(source.sources()) as snapshot:
        write_archive(snapshot, tmp_path / "a.zip", include_history=False)
    before = sorted(path.name for path in tmp_path.iterdir())

    with pytest.raises(BackupError) as refused:
        import_archive(tmp_path / "a.zip", target, None, Settings())

    assert refused.value.key == "backup.error.target_trailing"
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_a_byte_damaged_on_the_disk_is_named_by_the_real_name(tmp_path: Path) -> None:
    source = make_vaults(tmp_path / "s")
    real = f"_memory/{'d' * 100}/Proc\u00e9dure d'installation {'x' * 140}.docx"
    # Nothing to compress: a changed byte is met by the checksum of the ZIP.
    content = b"".join(hashlib.sha256(bytes([number])).digest() for number in range(64))
    (source.base / real).parent.mkdir(parents=True)
    (source.base / real).write_bytes(content)
    archive = tmp_path / "a.zip"
    with snapshot_vault(source.sources()) as snapshot:
        manifest = write_archive(snapshot, archive, include_history=False)
    stored = next(entry.stored for entry in manifest.files if entry.path == real)
    assert stored
    raw = bytearray(archive.read_bytes())
    at = raw.index(content[1000:1032])
    raw[at] ^= 1
    archive.write_bytes(bytes(raw))

    with pytest.raises(BackupError) as refused:
        verify_archive(archive)

    assert refused.value.key == "backup.error.corrupt"
    detail = str(refused.value.params["detail"])
    assert f"memory/{real}" in detail
    assert stored not in detail


def test_a_list_past_the_ceiling_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "s")
    real = f"_memory/{'d' * 100}/{'x' * 150}.md"
    (source.base / real).parent.mkdir(parents=True)
    (source.base / real).write_bytes(b"long\n")
    ceiling = 1 << 20
    monkeypatch.setattr(archive_module, "MAX_MANIFEST_BYTES", ceiling)
    monkeypatch.setattr(archive_module, "shortened_list", lambda _: b"x" * (ceiling + 1))

    with snapshot_vault(source.sources()) as snapshot:
        write_archive(snapshot, tmp_path / "a.zip", include_history=False)

    with zipfile.ZipFile(tmp_path / "a.zip") as opened:
        assert archive_module.SHORTENED_LIST_NAME not in opened.namelist()
    assert verify_archive(tmp_path / "a.zip").format_version == 2


def _refused_lock(vault: Path) -> OSError:
    """Back up a vault whose first lock file cannot be opened."""
    source = make_vaults(vault)
    lock = source.base / ".datacron" / "locks" / f"{hashlib.sha256(b'mutation').hexdigest()}.lock"
    extended_length_path(lock).unlink(missing_ok=True)
    extended_length_path(lock).mkdir(parents=True)
    refusal = PermissionError if sys.platform == "win32" else IsADirectoryError
    with pytest.raises(refusal) as failed, snapshot_vault(source.sources()):
        pass
    return failed.value


@pytest.mark.parametrize("deep", [False, True], ids=["short", "long"])
def test_a_refused_lock_is_named_without_the_prefix(tmp_path: Path, deep: bool) -> None:
    root = tmp_path / ("v" * 120) / ("w" * 60) if deep else tmp_path / "s"
    try:
        failure = _refused_lock(root)
        # The message holds the name the way repr writes it: each backslash doubled.
        assert "?" not in str(failure), str(failure)
    finally:
        if deep and sys.platform == "win32":
            import shutil

            shutil.rmtree(extended_length_path(tmp_path / ("v" * 120)), ignore_errors=True)


def test_a_linked_folder_met_by_a_lock_is_named_without_the_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_vaults(tmp_path / "s")

    @contextmanager
    def linked(*_args: Any, **_kwargs: Any) -> Iterator[None]:
        raise LinkedPathError(f"Linked path component is forbidden: {_PREFIX}C:\\Documents")
        yield

    monkeypatch.setattr(archive_module, "hold_sidecar_lock", linked)

    with pytest.raises(LinkedPathError) as failed, snapshot_vault(source.sources()):
        pass

    assert str(failed.value) == "Linked path component is forbidden: C:\\Documents"


@_ON_WINDOWS
def test_a_note_written_meanwhile_in_a_vault_given_with_the_prefix_is_no_link(
    tmp_path: Path,
) -> None:
    source = make_vaults(tmp_path / "s")
    sources, _ = discover_sources(Path(f"{_PREFIX}{source.vault}"), None, source.settings)

    def write(phase: str) -> None:
        if phase == "copied":
            source.write("_drafts/meanwhile.md", "# Meanwhile\n")

    with snapshot_vault(sources, on_phase=write) as snapshot:
        assert not snapshot.problems, snapshot.problems
        assert ("docs", "_drafts/meanwhile.md") in snapshot.files or (
            "memory",
            "_drafts/meanwhile.md",
        ) in snapshot.files
