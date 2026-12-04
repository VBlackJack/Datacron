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
"""Git safety of a runbook write: repository discovery, busy markers, conflict markers."""

from __future__ import annotations

from pathlib import Path

import pytest

from datacron.core.runbook_git import (
    GIT_IN_PROGRESS_MARKERS,
    assert_git_idle,
    assert_no_conflict_markers,
    find_git_dir,
    has_conflict_markers,
)
from datacron.core.runbook_scope import RunbookScopeError


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    (root / "projects" / "datacron").mkdir(parents=True)
    return root


def test_no_repository_means_no_git_dir(vault: Path) -> None:
    assert find_git_dir(vault / "projects" / "datacron", vault) is None


def test_the_nearest_enclosing_git_directory_is_found(vault: Path) -> None:
    (vault / ".git").mkdir()
    (vault / "projects" / ".git").mkdir()

    assert (
        find_git_dir(vault / "projects" / "datacron", vault)
        == (vault / "projects" / ".git").resolve()
    )


def test_a_repository_at_the_vault_root_is_found_and_a_missing_folder_is_walked_up(
    vault: Path,
) -> None:
    (vault / ".git").mkdir()

    assert find_git_dir(vault / "projects" / "new-one", vault) == (vault / ".git").resolve()


def test_a_git_file_is_followed_to_its_directory(vault: Path, tmp_path: Path) -> None:
    real = tmp_path / "gitdirs" / "wt"
    real.mkdir(parents=True)
    (vault / "projects" / ".git").write_text(f"gitdir: {real}\n", encoding="utf-8")

    assert find_git_dir(vault / "projects" / "datacron", vault) == real.resolve()


def test_a_relative_git_file_is_resolved_from_its_own_folder(vault: Path) -> None:
    real = vault / "projects" / "meta" / "wt"
    real.mkdir(parents=True)
    (vault / "projects" / ".git").write_text("gitdir: meta/wt\n", encoding="utf-8")

    assert find_git_dir(vault / "projects" / "datacron", vault) == real.resolve()


@pytest.mark.parametrize("content", ["not a pointer\n", "", "   \n"])
def test_a_git_file_that_is_not_a_pointer_is_refused(vault: Path, content: str) -> None:
    (vault / "projects" / ".git").write_text(content, encoding="utf-8")

    with pytest.raises(RunbookScopeError, match="not a pointer"):
        find_git_dir(vault / "projects" / "datacron", vault)


def test_the_walk_never_leaves_the_vault(vault: Path) -> None:
    (vault.parent / ".git").mkdir()

    assert find_git_dir(vault / "projects" / "datacron", vault) is None


def test_an_idle_git_directory_is_accepted(vault: Path) -> None:
    (vault / ".git").mkdir()

    assert_git_idle(vault / ".git")


@pytest.mark.parametrize("marker", GIT_IN_PROGRESS_MARKERS)
@pytest.mark.parametrize("as_directory", [False, True])
def test_every_in_progress_marker_refuses_the_write(
    vault: Path, marker: str, as_directory: bool
) -> None:
    git_dir = vault / ".git"
    git_dir.mkdir()
    if as_directory:
        (git_dir / marker).mkdir()
    else:
        (git_dir / marker).write_text("x", encoding="utf-8")

    with pytest.raises(RunbookScopeError, match=f"git repository is busy.*{marker}"):
        assert_git_idle(git_dir)


def test_the_six_documented_markers_are_checked() -> None:
    assert set(GIT_IN_PROGRESS_MARKERS) == {
        "index.lock",
        "MERGE_HEAD",
        "rebase-merge",
        "rebase-apply",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
    }


@pytest.mark.parametrize(
    "text",
    [
        "a\n<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> branch\n",
        "<<<<<<< HEAD\n",
        "x\n>>>>>>> branch\n",
        "<<<<<<<\n",
        "a\r\n<<<<<<< HEAD\r\nb\r\n",
    ],
)
def test_conflict_markers_are_detected(text: str) -> None:
    assert has_conflict_markers(text)
    with pytest.raises(RunbookScopeError, match="unresolved git conflict"):
        assert_no_conflict_markers(text, rel_path="p/x.md")


@pytest.mark.parametrize(
    "text",
    [
        "# Title\n=======\n",
        "Heading\n=======\ntext\n",
        "indented <<<<<<< HEAD is not at line start\n",
        "  <<<<<<< HEAD\n",
        "a <<<<<<<< b\n",
        "plain text\n",
        "",
    ],
)
def test_a_setext_underline_and_look_alikes_are_not_conflicts(text: str) -> None:
    assert not has_conflict_markers(text)
    assert_no_conflict_markers(text, rel_path="p/x.md")


@pytest.mark.parametrize("fence", ["```", "~~~", "````"])
def test_conflict_markers_inside_a_fenced_code_block_are_ignored(fence: str) -> None:
    text = (
        f"# Runbook\n\nExample of a conflict:\n\n{fence}\n<<<<<<< HEAD\nours\n=======\n"
        f"theirs\n>>>>>>> branch\n{fence}\n\nAfter the fence.\n"
    )

    assert not has_conflict_markers(text)
    assert_no_conflict_markers(text, rel_path="p/x.md")


def test_a_conflict_after_a_closed_fence_is_still_detected() -> None:
    text = "```\n<<<<<<< HEAD\n```\n\n<<<<<<< HEAD\nours\n"

    assert has_conflict_markers(text)


def test_an_unclosed_fence_above_a_real_conflict_does_not_hide_it() -> None:
    assert has_conflict_markers("```\n\n<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> branch\n")


def test_an_unclosed_list_item_fence_above_a_real_conflict_does_not_hide_it() -> None:
    text = "- ```bash\n  echo hi\n\n<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> branch\n"

    assert has_conflict_markers(text)


def test_an_unclosed_fence_without_a_conflict_is_clean() -> None:
    assert not has_conflict_markers("```\nplain code\n")


@pytest.mark.parametrize(
    "text",
    [
        "<<<<<<<<\nSetext\n=======\n",
        "<<<<<<<x\nSetext\n=======\n",
        ">>>>>>>>\nSetext\n=======\n",
        ">>>>>>>x\n",
        "Title\n=======\n\n<<<<<<<<<< long run\n",
    ],
)
def test_a_longer_or_glued_run_is_not_a_marker_even_before_a_setext_underline(text: str) -> None:
    assert not has_conflict_markers(text)


@pytest.mark.parametrize(
    "opener", ["<<<<<<<", "<<<<<<< ", "<<<<<<< HEAD", ">>>>>>>", ">>>>>>> topic"]
)
def test_an_opener_or_closer_is_seven_signs_then_a_space_or_the_end(opener: str) -> None:
    assert has_conflict_markers(f"Title\n=======\n{opener}\n")
