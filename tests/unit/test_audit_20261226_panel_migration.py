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
"""Moving the memory from the panel: the durability kept, and folders refused up front."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Final

import pytest

from datacron.companion.api import run_companion_migration
from datacron.companion.folders import CompanionRefusalError
from datacron.config_contract import write_companion_profile_cas
from datacron.i18n import t

from .test_migration_keep_client_write import (
    _cursor_user,
    _deterministic_detection,
    _entry_env,
    _gemini_user,
    _single_vault,
    _write_entry,
)

__all__ = ["_deterministic_detection"]

_ENV_DURABILITY: Final[str] = "DATACRON_DURABILITY"


def _migrate(
    tmp_path: Path, vault: Path, memory: Path, *, durability: str = "strict", **payload: Any
) -> dict[str, Any]:
    profile = tmp_path / "companion.json"
    write_companion_profile_cas(
        {
            "vault_path": str(vault),
            "memory_vault_path": "",
            "ui_language": "en",
            "durability": durability,
        },
        path=profile,
        expect_absent=True,
    )
    body = {"vault_path": str(vault), "memory_vault_path": str(memory), **payload}
    return asyncio.run(run_companion_migration(body, profile_path=profile))


@pytest.mark.parametrize(
    ("chosen", "held", "expected"),
    [
        ("strict", "best-effort", "strict"),
        ("strict", None, "strict"),
        ("best-effort", "strict", "strict"),
        ("best-effort", None, "best-effort"),
    ],
)
def test_a_move_keeps_the_durability_of_the_panel(
    tmp_path: Path, chosen: str, held: str | None, expected: str
) -> None:
    vault = _single_vault(tmp_path / "vault")
    _write_entry(_cursor_user(), vault, {_ENV_DURABILITY: held} if held else None)

    out = _migrate(
        tmp_path, vault, tmp_path / "memory", durability=chosen, client="all", keep_source=True
    )

    assert out["migration"]["client_errors"] == []
    assert _entry_env(_cursor_user())[_ENV_DURABILITY] == expected
    assert not _gemini_user().exists()


@pytest.mark.parametrize("case", ["same", "inside_missing", "inside_ready", "around"])
def test_the_preview_refuses_folders_that_overlap(tmp_path: Path, case: str) -> None:
    vault = _single_vault(tmp_path / "outer" / "vault")
    memory = {
        "same": vault,
        "inside_missing": vault / "new",
        "inside_ready": vault / "_memory",
        "around": vault.parent,
    }[case]

    with pytest.raises(CompanionRefusalError) as refused:
        _migrate(tmp_path, vault, memory, preview=True)

    assert refused.value.field == "memory_vault_path"
    if case == "same":
        expected = t("cli.migrate_memory.same_root", locale="en", path=str(vault))
    else:
        expected = t(
            "companion.errors.topology_memory_overlap",
            locale="en",
            memory=memory,
            vault=vault,
        )
    assert str(refused.value) == expected
