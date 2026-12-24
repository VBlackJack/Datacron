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
"""Names too long for the Windows shell are shortened inside the archive only."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from datacron import cli_backup
from datacron.backup import BackupError
from datacron.backup import archive as archive_module
from datacron.backup.archive import (
    Problem,
    snapshot_vault,
    validate_entry_path,
    verify_archive,
    write_archive,
)
from datacron.backup.restore import import_archive
from datacron.backup.runner import verify_named_archive
from datacron.companion import backups
from datacron.core.config import Settings
from datacron.i18n import t

from .backup_vaults import Vaults, make_vaults, tree
from .test_backup_archive import _assert_refused, _export, _rewrite
from .test_backup_reliability import _configure, _invoke, _profile

LIMIT = 259
LIST_NAME = "NOMS-RACCOURCIS_SHORTENED-NAMES.txt"
# The entry name of a memory file of a single or dual vault starts with this.
PREFIX = "memory/_memory/"


@pytest.fixture(autouse=True)
def _no_real_onedrive(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)


def _named(size: int, *, stem: str = "a", suffix: str = ".md") -> str:
    """Return a path below ``_memory`` whose entry name holds ``size`` bytes."""
    head = f"{PREFIX}{'d' * 100}/"
    left = size - len(head.encode()) - len(suffix.encode())
    repeated = stem * (left // len(stem.encode()))
    name = head + repeated + "x" * (left - len(repeated.encode())) + suffix
    assert len(name.encode()) == size
    return name.removeprefix("memory/")


# Long for four different reasons.
ASCII_NAME = _named(260)
ACCENTED_NAME = _named(300, stem="\u00e9")
# Four bytes each: the cut falls inside one of them.
EMOJI_NAME = _named(301, stem="\U0001f600")
# The folders alone are over the limit, so the cut falls in a folder name.
DEEP_NAME = f"_memory/{'e' * 120}/{'f' * 120}/{'g' * 30}/note.md"
LONG_NAMES = (ASCII_NAME, ACCENTED_NAME, EMOJI_NAME, DEEP_NAME)


def _put(vaults: Vaults, relative: str, text: str = "content\n") -> Path:
    path = vaults.base / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
    os.utime(path, ns=(10**18, 10**18))
    return path


def _source(root: Path, *names: str, dual: bool = False) -> Vaults:
    vaults = make_vaults(root, dual=dual)
    vaults.write("_memory/short.md", "# Short\n")
    for number, name in enumerate(names):
        _put(vaults, name, f"long file {number}\n")
    return vaults


def _manifest(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(path) as opened:
        value: dict[str, Any] = json.loads(opened.read("manifest.json"))
    return value


def _stored(path: Path) -> dict[str, str]:
    """Return the short name of every shortened file of an archive, by real name."""
    return {
        f"{row['role']}/{row['path']}": row["stored"]
        for row in _manifest(path)["files"]
        if "stored" in row
    }


@pytest.mark.parametrize("dual", [False, True], ids=["single", "dual"])
def test_long_names_are_shortened_in_the_archive_and_restored(tmp_path: Path, dual: bool) -> None:
    source = _source(tmp_path / "s", *LONG_NAMES, dual=dual)
    archive = tmp_path / "a.zip"

    manifest, _, _ = _export(source, archive)

    with zipfile.ZipFile(archive) as opened:
        infos = opened.infolist()
        text = opened.read(LIST_NAME)
    names = [info.filename for info in infos]
    assert names[-2:] == [LIST_NAME, "manifest.json"]
    assert max(len(name.encode()) for name in names) <= LIMIT
    for name in names:
        validate_entry_path(name)
    short = _stored(archive)
    assert set(short) == {f"memory/{name}" for name in LONG_NAMES}
    assert set(short.values()) <= set(names)
    assert manifest.format_version == 2 == _manifest(archive)["format_version"]
    # The list: a byte order mark, both languages, CRLF, every real name, by short name.
    assert text.startswith(b"\xef\xbb\xbf")
    decoded = text.decode("utf-8-sig")
    assert "\n" not in decoded.replace("\r\n", "")
    french = decoded.index(t("backup.shortened_list.intro", locale="fr"))
    english = decoded.index(t("backup.shortened_list.intro", locale="en"))
    assert french < english
    for real, stored in short.items():
        assert t("backup.shortened_list.real", locale="fr", name=real) in decoded
        assert t("backup.shortened_list.stored", locale="en", name=stored) in decoded
    positions = [decoded.index(stored) for stored in sorted(short.values())]
    assert positions == sorted(positions)

    result = import_archive(archive, tmp_path / "n", tmp_path / "nm" if dual else None, Settings())

    base = result.memory_root or result.vault_root
    assert tree(base, "_memory") == tree(source.base, "_memory")
    for name in LONG_NAMES:
        assert (base / name).stat().st_mtime_ns == 10**18
    assert not (base / LIST_NAME).exists()
    assert not (result.vault_root / LIST_NAME).exists()
    assert not result.renamed


def test_the_limit_is_259_bytes(tmp_path: Path) -> None:
    at = tmp_path / "at.zip"
    _export(_source(tmp_path / "a", _named(LIMIT)), at)
    over = tmp_path / "over.zip"
    _export(_source(tmp_path / "o", _named(LIMIT + 1)), over)

    with zipfile.ZipFile(at) as opened:
        assert LIST_NAME not in opened.namelist()
        assert f"memory/{_named(LIMIT)}" in opened.namelist()
        # Nothing was shortened: the manifest is the one of format 1.
        assert b'"stored"' not in opened.read("manifest.json")
    assert _manifest(at)["format_version"] == 1
    assert _manifest(over)["format_version"] == 2
    assert len(_stored(over)) == 1


def test_each_archive_of_one_snapshot_is_right(tmp_path: Path) -> None:
    source = _source(tmp_path / "s", ASCII_NAME)
    with snapshot_vault(source.sources()) as snapshot:
        for name, history in (("light.zip", False), ("full.zip", True)):
            write_archive(snapshot, tmp_path / name, include_history=history)
            assert list(_stored(tmp_path / name)) == [f"memory/{ASCII_NAME}"]
    assert all(not item.entry.stored for item in snapshot.files.values())


def test_the_short_name_keeps_the_extension_and_whole_characters() -> None:
    real = f"docs/{'z' * 100}/{chr(0xE9) * 100}.docx"
    mark = hashlib.sha256(real.encode()).hexdigest()[:8]

    stored = archive_module.shortened_names([real])[real]

    assert stored.startswith(f"docs/{'z' * 100}/{chr(0xE9)}")
    assert stored.endswith(f"{chr(0xE9)} ({mark}).docx")
    assert LIMIT - 1 <= len(stored.encode()) <= LIMIT
    kept = f"docs/{'z' * 100}/{'y' * 200}.{'e' * 15}"
    assert archive_module.shortened_names([kept])[kept].endswith(f").{'e' * 15}")
    dropped = f"docs/{'z' * 100}/{'y' * 200}.{'e' * 16}"
    assert archive_module.shortened_names([dropped])[dropped].endswith(")")


def test_a_short_name_does_not_depend_on_the_other_files() -> None:
    parts = [f"docs/{'z' * 250}/part {number}.docx" for number in (1, 2, 3)]

    alone = archive_module.shortened_names(parts[1:])
    together = archive_module.shortened_names(parts)

    assert [together[name] for name in parts[1:]] == [alone[name] for name in parts[1:]]
    assert len(set(together.values())) == 3


@pytest.mark.parametrize("taken_by", ["file", "folder"])
def test_a_taken_short_name_takes_more_of_the_digest(taken_by: str) -> None:
    real = f"docs/{'z' * 100}/{'y' * 200}.md"
    first = archive_module.shortened_names([real])[real]
    other = first.upper() if taken_by == "file" else f"{first.upper()}/inside.md"
    digest = hashlib.sha256(real.encode()).hexdigest()

    stored = archive_module.shortened_names([real, other])[real]

    assert stored.endswith(f"({digest[:9]}).md")
    assert len(stored.encode()) <= LIMIT


def test_a_real_file_holding_the_short_name_is_restored_beside_it(tmp_path: Path) -> None:
    real = f"memory/{ASCII_NAME}"
    taken = archive_module.shortened_names([real])[real].removeprefix("memory/")
    source = _source(tmp_path / "s", ASCII_NAME, taken)
    archive = tmp_path / "a.zip"
    _export(source, archive)

    result = import_archive(archive, tmp_path / "n", None, Settings())

    assert tree(result.vault_root, "_memory") == tree(source.base, "_memory")


def _long_archive(tmp_path: Path) -> Path:
    source = _source(tmp_path / "source", ASCII_NAME, EMOJI_NAME)
    archive = tmp_path / "good.zip"
    _export(source, archive)
    return archive


def _rows(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in manifest["files"] if "stored" in row]


def _rename(stored: Callable[[str], str]) -> Callable[[dict[str, Any], dict[str, bytes]], None]:
    """Give the first shortened file another short name, in its row and as a member."""

    def mutate(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        row = _rows(manifest)[0]
        new = stored(row["stored"])
        members[new] = members.pop(row["stored"])
        row["stored"] = new

    return mutate


def _same_stored(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    first, second = _rows(manifest)
    del members[second["stored"]]
    second.update(stored=first["stored"], size=first["size"], sha256=first["sha256"])


def _stored_is_another_file(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    short = next(r for r in manifest["files"] if r["path"] == "_memory/short.md")
    row = _rows(manifest)[0]
    del members[row["stored"]]
    row.update(stored="memory/_memory/short.md", size=short["size"], sha256=short["sha256"])


def _version_one(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    manifest["format_version"] = 1


def _list_without_version_two(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    manifest["format_version"] = 1
    for row in _rows(manifest):
        members[f"{row['role']}/{row['path']}"] = members.pop(row.pop("stored"))


def _another_extra(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    members["other.txt"] = b"x"


def _escaping_path(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
    _rows(manifest)[0]["path"] = "../escape.md"


@pytest.mark.parametrize(
    ("mutate", "key"),
    [
        (_rename(lambda _: "memory/../escape.md"), "backup.error.unsafe_name"),
        (_rename(lambda _: "memory/C:/escape.md"), "backup.error.unsafe_name"),
        (_rename(lambda _: "memory/_memory\\escape.md"), "backup.error.unsafe_name"),
        (_rename(lambda _: "docs/_memory/other-role.md"), "backup.error.invalid_manifest"),
        (_rename(lambda old: f"{old[:-3]}{'n' * 10}.md"), "backup.error.invalid_manifest"),
        (_rename(lambda _: ""), "backup.error.invalid_manifest"),
        (_same_stored, "backup.error.invalid_manifest"),
        (_stored_is_another_file, "backup.error.invalid_manifest"),
        (_version_one, "backup.error.invalid_manifest"),
        (_list_without_version_two, "backup.error.entries_differ"),
        (_another_extra, "backup.error.entries_differ"),
        (_escaping_path, "backup.error.unsafe_name"),
    ],
    ids=[
        "dot-dot",
        "drive",
        "backslash",
        "other-role",
        "too-long",
        "empty",
        "stored-twice",
        "stored-is-a-file",
        "version-1",
        "list-in-version-1",
        "other-extra",
        "real-path-escapes",
    ],
)
def test_a_forged_short_name_is_refused_before_any_write(
    tmp_path: Path, mutate: Callable[[dict[str, Any], dict[str, bytes]], None], key: str
) -> None:
    good = _long_archive(tmp_path)
    bad = tmp_path / "bad.zip"
    _rewrite(good, bad, mutate)

    _assert_refused(bad, tmp_path, key)
    assert not (tmp_path / "escape.md").exists()


@pytest.mark.parametrize("damage", ["symlink", "content"])
def test_the_list_is_checked_like_any_member(tmp_path: Path, damage: str) -> None:
    good = _long_archive(tmp_path)
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(good) as opened, zipfile.ZipFile(bad, "w") as written:
        for info in opened.infolist():
            data = opened.read(info.filename)
            if info.filename == LIST_NAME and damage == "symlink":
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            info.compress_type = zipfile.ZIP_STORED
            written.writestr(info, data)
    if damage == "content":
        raw = bytearray(bad.read_bytes())
        raw[raw.index(b"\xef\xbb\xbf") + 3] ^= 1
        bad.write_bytes(bytes(raw))

    key = "backup.error.unsafe_name" if damage == "symlink" else "backup.error.corrupt"
    _assert_refused(bad, tmp_path, key)


def test_a_damaged_shortened_file_is_named_by_its_real_name(tmp_path: Path) -> None:
    good = _long_archive(tmp_path)
    real = f"memory/{ASCII_NAME}"
    stored = _stored(good)[real]
    bad = tmp_path / "bad.zip"

    def mutate(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        members[stored] = members[stored].upper()

    _rewrite(good, bad, mutate)
    with pytest.raises(BackupError) as refused:
        verify_archive(bad)

    assert refused.value.key == "backup.error.content_differs"
    assert refused.value.params["path"] == real


def test_a_reader_of_format_one_refuses_a_shortened_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = _long_archive(tmp_path)
    monkeypatch.setattr(archive_module, "FORMAT_VERSION", 1)

    _assert_refused(good, tmp_path, "backup.error.newer_format")


def _unshortened(source: Path, target: Path) -> None:
    """Write ``source`` again as the releases of format 1 did: every member by its real name."""

    def mutate(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        manifest["format_version"] = 1
        members.pop(LIST_NAME, None)
        for row in _rows(manifest):
            members[f"{row['role']}/{row['path']}"] = members.pop(row.pop("stored"))

    with zipfile.ZipFile(source) as opened:
        members = {name: opened.read(name) for name in opened.namelist()}
    manifest = json.loads(members.pop("manifest.json"))
    mutate(manifest, members)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as written:
        for name, data in members.items():
            written.writestr(name, data)
        # Laid out as Datacron writes it, which the panel relies on.
        written.writestr("manifest.json", json.dumps(manifest, indent=1) + "\n")


def test_an_archive_already_written_with_a_long_name_is_still_restored(tmp_path: Path) -> None:
    old = tmp_path / "old.zip"
    _unshortened(_long_archive(tmp_path), old)

    result = import_archive(old, tmp_path / "n", None, Settings())

    assert (result.vault_root / ASCII_NAME).is_file()


def test_the_panel_counts_and_compares_by_real_names(tmp_path: Path) -> None:
    note = f"projects/{'d' * 100}/{'a' * 150}.md"
    new = tmp_path / "new.zip"
    _export(_source(tmp_path / "s", note), new, include_documents=True)
    assert _stored(new)
    old = tmp_path / "old.zip"
    _unshortened(new, old)

    counted = backups._other_notes(new)

    assert counted is not None
    assert counted == backups._other_notes(old)
    assert f"docs/{note}" in counted.paths


def test_a_newer_format_is_not_recorded_as_a_failed_check(tmp_path: Path) -> None:
    source = _source(tmp_path / "s")
    _configure(source, tmp_path / "dest")
    _invoke("backup", "run")
    record = _profile().archives[0]
    before = record.verified

    def mutate(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        manifest["format_version"] = 99

    _rewrite(record.path, tmp_path / "newer.zip", mutate)
    record.path.write_bytes((tmp_path / "newer.zip").read_bytes())
    with pytest.raises(BackupError) as refused:
        verify_named_archive(record.name)

    assert refused.value.key == "backup.error.newer_format"
    assert _profile().archives[0].verified == before
    assert before is not False


# The Windows shell: what a double click on the archive shows.

_SHELL_WALK = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$folder = (New-Object -ComObject Shell.Application).NameSpace($env:DC_ZIP)
$found = @{ root = 0; name = $null; size = $null }
if ($folder -ne $null) {
    $found.root = $folder.Items().Count
    $item = $null
    foreach ($part in $env:DC_ENTRY.Split('/')) {
        if ($folder -eq $null) { $item = $null; break }
        # By name: past 259 characters the shell gives an item of a ZIP no path. The name
        # lacks the extension when Explorer is set to hide the known ones.
        $item = $folder.Items() |
            Where-Object { $part -eq $_.Name -or $part.StartsWith($_.Name + '.') } |
            Select-Object -First 1
        if ($item -eq $null) { break }
        $folder = if ($item.IsFolder) { $item.GetFolder } else { $null }
    }
    if ($item -ne $null) {
        $found.name = $item.Name
        $found.size = $item.Size
    }
}
ConvertTo-Json $found -Compress
"""


def _walk(archive: Path, entry: str) -> dict[str, Any]:
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _SHELL_WALK],
        env={**os.environ, "DC_ZIP": str(archive), "DC_ENTRY": entry},
        capture_output=True,
        encoding="utf-8",
        timeout=120,
        check=True,
    )
    found: dict[str, Any] = json.loads(done.stdout)
    return found


@pytest.mark.skipif(sys.platform != "win32", reason="asks the Windows shell")
def test_the_windows_shell_reaches_a_shortened_entry(tmp_path: Path) -> None:
    real = _named(330, stem="\u00e9")
    # Five folders deep, and the shortened entry is exactly at the limit.
    deep = "_memory/" + "/".join(letter * 40 for letter in "abcde") + f"/{'h' * 80}.md"
    source = _source(tmp_path / "s", real, deep)
    archive = tmp_path / "a.zip"
    _export(source, archive)
    short = _stored(archive)
    assert LIMIT in {len(name.encode()) for name in short.values()}

    for name in (deep, real):
        stored = short[f"memory/{name}"]
        found = _walk(archive, stored)
        assert found["root"] > 0
        leaf = stored.rsplit("/", 1)[1]
        assert found["name"] in {leaf, leaf.removesuffix(".md")}
        assert found["size"] == (source.base / name).stat().st_size

    # The controls, so that the question is known to be able to fail.
    old = tmp_path / "old.zip"
    _unshortened(archive, old)
    assert _walk(old, f"memory/{real}")["root"] == 0
    cut = tmp_path / "cut.zip"
    cut.write_bytes(archive.read_bytes()[: archive.stat().st_size // 2])
    assert _walk(cut, short[f"memory/{real}"])["root"] == 0


def test_the_list_does_not_count_against_the_ceiling_of_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = _long_archive(tmp_path)
    monkeypatch.setattr(archive_module, "MAX_ENTRIES", len(_manifest(good)["files"]))

    assert verify_archive(good).format_version == 2


def test_a_list_that_compresses_past_the_ceiling_is_stored(tmp_path: Path) -> None:
    source = _source(tmp_path / "s")
    # Thousands of names alike give such a text; one repeated line stands for them.
    text = b"the same line\r\n" * 200_000
    with snapshot_vault(source.sources()) as snapshot:
        created = snapshot.created
    with zipfile.ZipFile(tmp_path / "list.zip", "w") as written:
        archive_module._write_shortened_list(written, text, created)

    with zipfile.ZipFile(tmp_path / "list.zip") as opened:
        assert opened.getinfo(LIST_NAME).compress_type == zipfile.ZIP_STORED


# 273 and 276 bytes: each name is under the 255 characters Windows allows.
_JAPANESE_NAME = "\u8b70\u4e8b\u9332" * 30 + ".md"
_FRENCH_NAME = "\u00e9" * 33 + "a" * 207 + ".md"
# 256 bytes: one folder name, one over the limit.
_LONG_PART = "\u00e9" * 128


@pytest.mark.parametrize("name", [_JAPANESE_NAME, _FRENCH_NAME], ids=["japanese", "french"])
@pytest.mark.skipif(sys.platform != "win32", reason="other systems cannot hold such a name")
def test_an_export_says_why_it_leaves_out_a_name_over_255_bytes(tmp_path: Path, name: str) -> None:
    assert len(name) <= 255 < len(name.encode())
    source = _source(tmp_path / "s")
    _put(source, f"Docs/{name}")

    result = _invoke(
        "export",
        tmp_path / "a.zip",
        "--vault",
        source.vault,
        "--memory-vault",
        source.base,
        "--include-docs",
        expect=3,
    )

    assert t("cli.backup.reason.name_too_long") in result.output
    assert t("cli.backup.reason.unsafe_name") not in result.output


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (f"Docs/{_JAPANESE_NAME}", "name_too_long"),
        (f"{_LONG_PART}/note.md", "name_too_long"),
        ("a" * 256, "name_too_long"),
        # Shortening such a name would not be enough.
        (f"{_LONG_PART}/what?.md", "unsafe_name"),
        (f"{_LONG_PART}.", "unsafe_name"),
        ("\u00e9" * 127 + "a", "unsafe_name"),
    ],
    ids=["file", "folder", "ascii", "also-forbidden", "also-dot", "at-the-limit"],
)
def test_a_refused_name_is_given_the_reason_that_applies(
    path: str, reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_backup._show_problem_rows([Problem("docs", path, "unsafe_name")])

    assert capsys.readouterr().err.rstrip("\n").endswith(f": {t(f'cli.backup.reason.{reason}')}")


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_the_reason_of_a_name_over_255_bytes_is_written(locale: str) -> None:
    assert "255" in t("cli.backup.reason.name_too_long", locale=locale)


@pytest.mark.parametrize("renamed", [True, False], ids=["gone", "still-there"])
@pytest.mark.skipif(sys.platform != "win32", reason="other systems cannot hold such a name")
def test_a_journal_name_over_255_bytes_is_reported_only_while_its_file_is_there(
    tmp_path: Path, renamed: bool
) -> None:
    vaults = make_vaults(tmp_path / "s")
    name = f"_drafts/{_JAPANESE_NAME}"
    vaults.write(name, "content\n")
    if renamed:
        (vaults.vault / name).rename(vaults.vault / "_drafts" / "short.md")

    with snapshot_vault(vaults.sources()) as snapshot:
        manifest = write_archive(snapshot, tmp_path / "a.zip", include_history=True)

    assert [problem.path for problem in manifest.problems] == ([] if renamed else [name])
