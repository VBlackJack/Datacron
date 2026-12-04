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
"""Git safety of a runbook write, decided from files alone.

A runbook folder may live in a git repository the owner commits by hand. The
capture never runs git: it only looks for the repository enclosing the folder
(a ``.git`` directory, or a ``.git`` file pointing at the real git directory, as
in worktrees and submodules) and refuses to write while an operation is in
progress there or while the file it would edit still holds a conflict marker.
Only file existence and content reads are used, never a subprocess.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from datacron.core.link_guards import is_within
from datacron.core.markdown_headings import open_fence_after, split_markdown_lines
from datacron.core.runbook_scope import RunbookScopeError

__all__ = [
    "GIT_CONFLICT_CLOSER",
    "GIT_CONFLICT_OPENER",
    "GIT_IN_PROGRESS_MARKERS",
    "assert_git_idle",
    "assert_no_conflict_markers",
    "find_git_dir",
    "has_conflict_markers",
]

GIT_DIRECTORY_NAME: Final[str] = ".git"
GIT_FILE_PREFIX: Final[str] = "gitdir:"
# Files and folders a git directory holds while a commit, merge, rebase,
# cherry-pick or revert is running or was left half done.
GIT_IN_PROGRESS_MARKERS: Final[tuple[str, ...]] = (
    "index.lock",
    "MERGE_HEAD",
    "rebase-merge",
    "rebase-apply",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
)
GIT_CONFLICT_OPENER: Final[str] = "<<<<<<<"
GIT_CONFLICT_CLOSER: Final[str] = ">>>>>>>"
# A ``.git`` pointer file is one short line; a larger one is not a git pointer.
_GIT_FILE_MAX_BYTES: Final[int] = 4096


def _git_dir_of(candidate: Path) -> Path | None:
    """Return the git directory ``candidate/.git`` stands for, or ``None`` when it is absent."""
    dot_git = candidate / GIT_DIRECTORY_NAME
    if dot_git.is_dir():
        return dot_git
    if not dot_git.is_file():
        return None
    try:
        with dot_git.open("rb") as handle:
            raw = handle.read(_GIT_FILE_MAX_BYTES).decode("utf-8", errors="replace")
    except OSError as exc:
        raise RunbookScopeError(
            "runbook write refused: the .git file of the enclosing repository is unreadable"
        ) from exc
    first = raw.strip().replace("\r", "\n").partition("\n")[0].strip()
    if not first.startswith(GIT_FILE_PREFIX):
        raise RunbookScopeError(
            "runbook write refused: the .git file of the enclosing repository is not a pointer"
        )
    target = Path(first[len(GIT_FILE_PREFIX) :].strip())
    return (target if target.is_absolute() else candidate / target).resolve()


def find_git_dir(start: Path, stop: Path) -> Path | None:
    """Return the git directory of the nearest repository enclosing ``start``, or ``None``.

    The walk goes up from ``start`` (which need not exist yet) and ends at ``stop``,
    the served vault root, inclusive. It never looks above the vault.
    """
    boundary = stop.expanduser().resolve()
    current = start.expanduser().resolve()
    while is_within(current, boundary):
        git_dir = _git_dir_of(current)
        if git_dir is not None:
            return git_dir
        if current in {boundary, current.parent}:
            break
        current = current.parent
    return None


def assert_git_idle(git_dir: Path) -> None:
    """Refuse a write while git is in the middle of an operation in ``git_dir``."""
    for marker in GIT_IN_PROGRESS_MARKERS:
        if (git_dir / marker).exists():
            raise RunbookScopeError(
                f"runbook write refused: the enclosing git repository is busy ({marker} is "
                "present); finish or abort the git operation, then repeat"
            )


def _is_marker(line: str, marker: str) -> bool:
    """Return whether ``line`` is ``marker`` alone or followed by a space (a label follows)."""
    return line == marker or line.startswith(f"{marker} ")


def has_conflict_markers(text: str) -> bool:
    """Return whether ``text`` holds a git conflict marker line outside a code fence.

    An opener (seven ``<``) or a closer (seven ``>``) at the start of a line, alone
    or followed by a space, is a conflict. A longer run such as ``<<<<<<<<`` or
    ``<<<<<<<x`` is not, and neither is a lone ``=======``: a Markdown heading
    underline looks the same. Lines inside a fenced code block are ignored, so a
    runbook that quotes a conflict in a fence stays writable.

    A fence still open at the end of the file is no fence: the file is scanned
    again without skipping anything, so a stray opener never hides a real conflict.
    """
    lines = [raw_line.rstrip("\r\n") for raw_line in split_markdown_lines(text)]
    fence: tuple[str, int] | None = None
    for line in lines:
        before = fence
        fence = open_fence_after(line, before)
        if before is not None or fence is not None:
            continue
        if _is_marker(line, GIT_CONFLICT_OPENER) or _is_marker(line, GIT_CONFLICT_CLOSER):
            return True
    if fence is None:
        return False
    return any(
        _is_marker(line, GIT_CONFLICT_OPENER) or _is_marker(line, GIT_CONFLICT_CLOSER)
        for line in lines
    )


def assert_no_conflict_markers(text: str, *, rel_path: str) -> None:
    """Refuse to edit a file that still holds an unresolved git conflict."""
    if has_conflict_markers(text):
        raise RunbookScopeError(
            f"runbook write refused: {rel_path!r} holds an unresolved git conflict; "
            "resolve it first"
        )
