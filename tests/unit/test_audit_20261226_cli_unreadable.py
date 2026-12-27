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
"""A note that cannot be read is reported by check and counted by graph-health."""

from __future__ import annotations

import ctypes
import json
import sys
import time
from collections import Counter
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from datacron import cli
from datacron.core.models import Note
from datacron.core.vault import FilesystemVaultReader
from datacron.i18n import t


def _invoke(*arguments: str | Path) -> Result:
    return CliRunner().invoke(cli.app, [str(argument) for argument in arguments])


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    result = _invoke("init", vault)
    assert result.exit_code == 0, result.output
    (vault / "good.md").write_text("# Good\n\nSee [[Good]].\n", encoding="utf-8")
    return vault


def _cp1252(vault: Path, name: str) -> None:
    (vault / name).write_bytes("# Vieux\n\nCaf\u00e9 [[Nowhere]]\n".encode("cp1252"))


def _damaged(sidecar: Path) -> None:
    (sidecar / "ulids.json").write_text('{"good.md": ', encoding="utf-8")


def _unreadable(sidecar: Path) -> None:
    # A folder where the file should be is refused by the system on every platform.
    (sidecar / "ulids.json").unlink(missing_ok=True)
    (sidecar / "ulids.json").mkdir()


def test_check_reports_an_unreadable_note_without_review_windows(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _cp1252(vault, "old.md")

    result = _invoke("check", "--vault", vault, "--format", "json")

    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout)
    assert report["scan_error_count"] == 1
    assert [f["rel_path"] for f in report["findings"]] == ["old.md"]


@pytest.mark.parametrize("harm", [_damaged, _unreadable])
def test_check_reports_a_broken_identity_file_once(tmp_path: Path, harm: object) -> None:
    vault = _vault(tmp_path)
    (vault / "other.md").write_text("# Other\n", encoding="utf-8")
    harm(vault / ".datacron")  # type: ignore[operator]

    result = _invoke("check", "--vault", vault, "--strict", "--format", "json")

    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout)
    assert report["scan_error_count"] == 1
    assert len(report["findings"]) == 1
    assert report["findings"][0]["rel_path"] == ".datacron/ulids.json"
    expected = t("cli.index.identity_damaged", detail="").strip()
    assert expected in report["findings"][0]["message"]


@pytest.mark.parametrize(("count", "key"), [(1, "unreadable_one"), (2, "unreadable_other")])
def test_graph_health_says_how_many_notes_it_could_not_read(
    tmp_path: Path, count: int, key: str
) -> None:
    vault = _vault(tmp_path)
    for number in range(count):
        _cp1252(vault, f"old-{number}.md")

    text = _invoke("graph-health", "--vault", vault)
    data = _invoke("graph-health", "--vault", vault, "--json")

    assert text.exit_code == 0, text.output
    assert t(f"cli.graph_health.{key}", count=count) in text.stdout
    assert json.loads(data.stdout)["unreadable_note_count"] == count


@pytest.mark.parametrize("harm", [_damaged, _unreadable])
def test_graph_health_names_a_broken_identity_file(tmp_path: Path, harm: object) -> None:
    vault = _vault(tmp_path)
    harm(vault / ".datacron")  # type: ignore[operator]

    result = _invoke("graph-health", "--vault", vault)

    assert result.exit_code == 0, result.output
    assert t("cli.graph_health.unreadable_one", count=1) in result.stdout
    assert t("cli.index.identity_damaged", detail="").strip() in result.stdout
    assert "ulids.json" in result.stdout


def test_graph_health_says_nothing_about_a_readable_vault(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    result = _invoke("graph-health", "--vault", vault, "--json")

    assert json.loads(result.stdout)["unreadable_note_count"] == 0


_HELD_NOTES = 20
_ID = "01J00000000000000000000000"


def _graph(vault: Path) -> dict[str, object]:
    result = _invoke("graph-health", "--vault", vault, "--json")
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert isinstance(report, dict)
    return report


def test_graph_health_reads_each_refused_note_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    held = {f"held-{number}.md" for number in range(_HELD_NOTES)}
    for name in held:
        (vault / name).write_text("# Held\n", encoding="utf-8")
    reads: Counter[str] = Counter()
    real_read = FilesystemVaultReader.read_note

    async def read_note(self: FilesystemVaultReader, path: Path) -> Note:
        reads[path.name] += 1
        if path.name in held:
            raise PermissionError(13, "Access is denied", str(path))
        return await real_read(self, path)

    monkeypatch.setattr(FilesystemVaultReader, "read_note", read_note)

    report = _graph(vault)

    assert report["unreadable_note_count"] == _HELD_NOTES
    assert {name: reads[name] for name in held} == dict.fromkeys(held, 1)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses a held file")
def test_graph_health_does_not_wait_for_notes_another_program_holds(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    for number in range(_HELD_NOTES):
        (vault / f"held-{number}.md").write_text("# Held\n", encoding="utf-8")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    # Read access, shared with nobody, on a file that exists.
    handles = [
        kernel32.CreateFileW(str(vault / f"held-{n}.md"), 0x80000000, 0, None, 3, 0, None)
        for n in range(_HELD_NOTES)
    ]
    try:
        started = time.perf_counter()
        report = _graph(vault)
        elapsed = time.perf_counter() - started
    finally:
        for handle in handles:
            kernel32.CloseHandle(handle)

    assert report["unreadable_note_count"] == _HELD_NOTES
    assert elapsed < 2.0


def _assert_no_broken_link(vault: Path, *, unverified: int) -> None:
    report = _graph(vault)
    assert report["broken_link_count"] == 0, report["broken_links"]
    assert report["unverified_link_count"] == unverified
    check = _invoke("check", "--vault", vault, "--strict", "--format", "json")
    checked = json.loads(check.stdout)
    assert checked["broken_link_count"] == 0, checked["findings"]
    assert checked["scan_error_count"] == 1


@pytest.mark.parametrize("link", ["old", "OLD.md", "sub/old", "sub\\Old.md"])
def test_a_link_to_an_unreadable_note_is_not_called_broken(tmp_path: Path, link: str) -> None:
    vault = _vault(tmp_path)
    (vault / "sub").mkdir()
    _cp1252(vault, "sub/old.md")
    (vault / "good.md").write_text(f"# Good\n\nSee [[{link}]].\n", encoding="utf-8")

    _assert_no_broken_link(vault, unverified=1)


def test_a_damaged_identity_file_blames_no_link(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "good.md").write_text(
        f"---\nid: {_ID}\n---\n# Good\n\n[[a]] [[b]] [[c]]\n", encoding="utf-8"
    )
    for name in ("a", "b", "c"):
        (vault / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    _damaged(vault / ".datacron")

    _assert_no_broken_link(vault, unverified=3)


def test_a_link_to_nothing_stays_broken_beside_an_unreadable_note(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _cp1252(vault, "old.md")
    (vault / "good.md").write_text("# Good\n\n[[nowhere]] [[old]]\n", encoding="utf-8")

    report = _graph(vault)
    text = _invoke("graph-health", "--vault", vault)

    assert report["broken_link_count"] == 1
    assert report["unverified_link_count"] == 1
    assert report["resolved_links"] == 0
    assert report["total_links"] == 2
    assert "[[old]]" not in text.stdout


def _not_a_mapping(sidecar: Path) -> None:
    # The reason of this refusal quotes the absolute path of the file.
    (sidecar / "ulids.json").write_text("[1]", encoding="utf-8")


@pytest.mark.parametrize("harm", [_damaged, _unreadable, _not_a_mapping])
@pytest.mark.parametrize(
    "arguments",
    [
        ("check", "--format", "json"),
        ("check", "--format", "sarif"),
        ("check",),
        ("graph-health", "--json"),
        ("graph-health",),
    ],
)
def test_a_broken_identity_file_is_named_by_its_relative_path(
    tmp_path: Path, harm: object, arguments: tuple[str, ...]
) -> None:
    vault = _vault(tmp_path)
    harm(vault / ".datacron")  # type: ignore[operator]

    result = _invoke(*arguments, "--vault", vault)

    # The header of the text report and the root of the JSON name the vault itself.
    said = [line for line in result.stdout.splitlines() if "ulids.json" in line]
    assert said, result.stdout
    assert ".datacron/ulids.json" in "".join(said)
    for line in said:
        assert tmp_path.name not in line
        assert "ulids.json'" not in line
