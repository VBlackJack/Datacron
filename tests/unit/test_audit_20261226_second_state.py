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
"""The panel state says when a read_only line of VAULT.yaml protects nothing."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from datacron.companion.api import get_companion_state
from datacron.core.config import reset_settings_cache

from .test_audit_20261221_companion import _profile
from .test_audit_20261226_second_read_only import _vault


def _state(tmp_path: Path, **profile: Any) -> dict[str, Any]:
    reset_settings_cache()
    path = _profile(tmp_path, ui_language="en", **profile)
    return asyncio.run(get_companion_state(path))


@pytest.mark.parametrize(
    ("line", "expected"), [("read_only: true\n", True), ("read_only: false\n", False)]
)
def test_the_state_says_a_line_that_protects_nothing(
    tmp_path: Path, line: str, expected: bool
) -> None:
    vault = _vault(tmp_path / "vault", line)

    said = str(vault.resolve() / ".datacron" / "VAULT.yaml") if expected else None

    assert _state(tmp_path, vault_path=str(vault))["ineffective_read_only"] == said


@pytest.mark.parametrize("holder", ["docs", "memory"])
def test_the_state_looks_at_both_vaults(tmp_path: Path, holder: str) -> None:
    line = "read_only: true\n"
    docs = _vault(tmp_path / "docs", line if holder == "docs" else None)
    memory = _vault(tmp_path / "memory", line if holder == "memory" else None)

    state = _state(tmp_path, vault_path=str(docs), memory_vault_path=str(memory))

    held = {"docs": docs, "memory": memory}[holder].resolve() / ".datacron" / "VAULT.yaml"
    assert state["ineffective_read_only"] == str(held)


def test_the_state_says_nothing_in_real_read_only_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    vault = _vault(tmp_path / "vault", "read_only: true\n")

    assert _state(tmp_path, vault_path=str(vault))["ineffective_read_only"] is None
