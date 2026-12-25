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
"""What a restore says to a person who is not at ease with a computer stays true."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import pytest

from datacron.companion import restore as panel_restore

from .emergency_disks import call, copy_to
from .test_audit_20261221_companion import (
    _isolated_home,
    _launch,
    _profile,
    _stored,
    idle_server,
)
from .test_backup_commands import _private_backup_settings
from .test_companion_restore import (
    _failed,
    _look,
    _restore,
    _rewrite,
    copy,
    disks,
    panel,
    stick,
    target,
    vaults,
)
from .test_companion_restore_review import _policy

__all__ = [
    "_isolated_home",
    "_private_backup_settings",
    "copy",
    "disks",
    "idle_server",
    "panel",
    "stick",
    "target",
    "vaults",
]


def test_the_progress_counts_files_and_says_writing_only_while_it_writes(
    panel: Path, stick: Path, target: Path, vaults: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    (vaults.vault / "film.md").write_bytes(b"0123456789abcdef" * (256 * 1024))
    assert copy_to(panel, stick)["status"] == "done"
    archive = next(stick.glob("Datacron */Datacron-copy.zip"))
    seen: list[tuple[str, int, int, int]] = []
    real = panel_restore._Job.check

    def check(job: Any) -> None:
        real(job)
        present = sum(1 for path in target.rglob("*") if path.is_file())
        seen.append((job.current, job.done, job.total, present))

    monkeypatch.setattr(panel_restore._Job, "check", check)

    done = _restore(panel, archive, target)

    assert done["status"] == "done", done
    count = done["result"]["files"]
    assert done["done"] == done["total"] == 2 * count
    checking = [item for item in seen if item[0] == "checking"]
    writing = [item for item in seen if item[0] == "writing"]
    assert checking
    assert writing
    # Nothing is on the disk while the copy is checked, and the bar stays in its half.
    assert all(present == 0 and number <= count for _, number, _, present in checking)
    # While writing, the bar never runs ahead of the files that are there.
    assert all(number - count <= present + 1 for _, number, _, present in writing)


def test_the_few_files_beside_a_copy_are_not_listed_as_a_copy_of_everything(
    panel: Path, copy: Path
) -> None:
    beside = copy.with_name("Datacron-files.zip")
    with zipfile.ZipFile(beside, "w") as made:
        made.writestr("docs/one.md", "one")

    listed = _look(panel)

    assert [row["path"] for row in listed["copies"]] == [str(copy)]
    typed = _look(panel, str(copy.parent))
    assert [row["path"] for row in typed["copies"]] == [str(copy)]
    (row,) = [row for row in _look(panel, str(beside))["copies"] if row["path"] == str(beside)]
    assert row["state"] == "aside"


def test_a_copy_found_damaged_is_not_chosen_again(
    panel: Path, stick: Path, copy: Path, target: Path
) -> None:
    damaged = _rewrite(
        copy,
        stick / "Datacron 9" / "Datacron-copy.zip",
        content={"memory/_memory/lesson.md": b"other"},
        created="2099-01-01T00:00:00+00:00",
    )
    assert _look(panel)["chosen"] == str(damaged)

    _failed(_restore(panel, damaged, target), "damaged")
    call(panel_restore.close_restore, panel)
    listed = _look(panel)

    assert listed["chosen"] == str(copy)
    marks = {row["path"]: row["failed"] for row in listed["copies"]}
    assert marks == {str(damaged): True, str(copy): False}


def test_a_typed_folder_has_its_copy_chosen_and_a_wrong_path_chooses_nothing(
    panel: Path, stick: Path, copy: Path, tmp_path: Path
) -> None:
    older = _rewrite(
        copy,
        tmp_path.resolve() / "elsewhere" / "old.zip",
        created="2001-01-01T00:00:00+00:00",
    )

    assert _look(panel, str(older.parent))["chosen"] == str(older)
    assert _look(panel, str(tmp_path / "no-such-place"))["chosen"] is None


def test_the_end_of_a_restore_and_its_return_say_the_same_facts(
    panel: Path, copy: Path, target: Path
) -> None:
    done = _restore(panel, copy, target)
    result = done["result"]
    assert result["own_notes"] is True
    assert result["date"] == _look(panel)["copies"][0]["created"]
    call(panel_restore.close_restore, panel)

    listed = _look(panel)

    # The folder was typed: it is neither in the home folder nor proposed.
    assert listed["waiting"]["folder"] == str(target)
    assert listed["waiting_result"] == result


def test_an_organization_that_allows_only_the_folder_in_use_is_said_so(
    panel: Path,
    vaults: Any,
    copy: Path,
    target: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _look(panel)["confined"] is False
    _policy(tmp_path, monkeypatch, vaults.vault)

    listed = _look(panel)

    assert (listed["target"], listed["confined"]) == ("", True)
    assert _failed(_restore(panel, copy, target), "target")["confined"] is True


@pytest.mark.usefixtures("idle_server")
def test_the_installer_does_not_leave_restored_notes_for_an_empty_folder(tmp_path: Path) -> None:
    notes, memory, proposed = tmp_path / "notes", tmp_path / "memory", tmp_path / "proposed"
    for folder in (notes, memory, proposed):
        folder.mkdir()
    (notes / "walk.md").write_text("# Walk\n", encoding="utf-8")
    _profile(tmp_path, vault_path=str(notes), memory_vault_path=str(memory))
    before = (tmp_path / "companion.json").read_bytes()
    switch = ("--preset-vault", str(proposed), "--switch-to-preset")

    assert _launch(*switch).exit_code == 0
    assert (tmp_path / "companion.json").read_bytes() == before

    (proposed / "new.md").write_text("# New\n", encoding="utf-8")
    assert _launch(*switch).exit_code == 0
    assert _stored(tmp_path)["vault_path"] == str(proposed.resolve())


def test_a_typed_folder_without_a_copy_chooses_nothing(
    panel: Path, copy: Path, tmp_path: Path
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    listed = _look(panel, str(empty))

    assert [row["path"] for row in listed["copies"]] == [str(copy)]
    assert listed["also"] == {"path": str(empty), "kind": "folder"}
    assert listed["chosen"] is None


def test_a_typed_copy_that_failed_is_not_chosen_again(
    panel: Path, copy: Path, target: Path, tmp_path: Path
) -> None:
    made = tmp_path / "damaged" / "Datacron-copy.zip"
    _rewrite(copy, made, content={"memory/_memory/lesson.md": b"other"})
    assert _look(panel, str(made))["chosen"] == str(made)

    _failed(_restore(panel, made, target), "damaged")
    listed = _look(panel, str(made))

    assert listed["also"] == {"path": str(made), "kind": "file", "failed": True}
    assert listed["chosen"] is None
