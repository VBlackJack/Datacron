# Copyright 2027 Julien Bombled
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
"""A masked memory folder spelled in another case is moved on every system."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

import pytest

from datacron import setup_wizard
from datacron.installers import env_merge
from datacron.installers.env_merge import (
    ENV_MEMORY_ROOT,
    ENV_RUNBOOK_VAULT,
    ENV_VAULT_ROOT,
    ENV_WRITE_PATHS,
    merge_server_env,
)


def _posix_key(path_text: str) -> PurePosixPath:
    return PurePosixPath(Path(path_text).expanduser().resolve().as_posix())


@pytest.fixture(autouse=True)
def _case_sensitive_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    # Reproduces the Linux and Mac comparison rule on Windows, where both normcase
    # and WindowsPath fold the case: whole paths are compared as POSIX paths. No
    # folder is created, so no spelling already on disk interferes.
    monkeypatch.setattr(env_merge, "_normalized", _posix_key)
    monkeypatch.setattr(setup_wizard, "_path_key", lambda path: _posix_key(str(path)))


def _merged(tmp_path: Path, **held: str) -> dict[str, object]:
    existing = {
        ENV_VAULT_ROOT: str(tmp_path / "docs"),
        ENV_MEMORY_ROOT: str(tmp_path / "memory"),
        **held,
    }
    return merge_server_env(existing, {})


@pytest.mark.parametrize(
    ("spelled", "canonical"),
    [("_Memory", "_memory"), ("_MEMORY", "_memory"), ("_Runbooks", "_runbooks")],
)
def test_other_case_grant_moves_under_the_canonical_name(
    tmp_path: Path, spelled: str, canonical: str
) -> None:
    held = tmp_path / "docs" / spelled / "Sub" / "_Memory"

    result = _merged(tmp_path, **{ENV_WRITE_PATHS: str(held)})

    # Compared as text: path equality on Windows would hide a wrong spelling.
    assert result[ENV_WRITE_PATHS] == str(
        tmp_path.resolve() / "memory" / canonical / "Sub" / "_Memory"
    )
    assert merge_server_env(result, {}) == result


def test_both_spellings_collapse_into_one_grant(tmp_path: Path) -> None:
    held = os.pathsep.join(str(tmp_path / "docs" / name) for name in ("_Memory", "_memory"))

    result = _merged(tmp_path, **{ENV_WRITE_PATHS: held})

    assert result[ENV_WRITE_PATHS] == str(tmp_path.resolve() / "memory" / "_memory")


def test_other_case_runbook_vault_moves(tmp_path: Path) -> None:
    held = str(tmp_path / "docs" / "_RunBooks" / "Ops")

    result = _merged(tmp_path, **{ENV_RUNBOOK_VAULT: held})

    assert result[ENV_RUNBOOK_VAULT] == str(tmp_path.resolve() / "memory" / "_runbooks" / "Ops")


@pytest.mark.parametrize("name", ["_Memory2", "x_Memory", "notes/_Memory"])
def test_lookalike_and_nested_folders_are_untouched(tmp_path: Path, name: str) -> None:
    held = str(tmp_path / "docs" / name)

    result = _merged(tmp_path, **{ENV_WRITE_PATHS: held})

    assert result[ENV_WRITE_PATHS] == held


def test_runbook_vault_is_not_moved_for_the_memory_folder(tmp_path: Path) -> None:
    held = str(tmp_path / "docs" / "_Memory")

    result = _merged(tmp_path, **{ENV_RUNBOOK_VAULT: held})

    assert result[ENV_RUNBOOK_VAULT] == held


@pytest.mark.parametrize(
    ("spelled", "canonical"), [("_Memory", "_memory"), ("_Runbooks", "_runbooks")]
)
def test_single_vault_grant_moves_when_setup_adds_a_memory_vault(
    tmp_path: Path, spelled: str, canonical: str
) -> None:
    docs = tmp_path / "docs"
    held = os.pathsep.join(str(docs / name) for name in (f"{spelled}/Sub", f"{spelled}2"))
    current = {ENV_VAULT_ROOT: str(docs), ENV_WRITE_PATHS: held}

    kept = setup_wizard._kept_write_paths(current, docs, tmp_path / "memory")

    assert kept == [
        str(tmp_path.resolve() / "memory" / canonical / "Sub"),
        str(docs / f"{spelled}2"),
    ]
