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
"""The panel switches to the restored notes while the former disk is locked."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from datacron.companion import api
from datacron.config_contract import read_companion_profile, write_companion_profile_cas

from .backup_vaults import Vaults
from .test_audit_20261228_restore_locked_disk import _private_backup_settings
from .test_backup_destination_look import _lock_volume
from .test_companion_restore import _WORD, _restore, _vaults, copy, disks, panel, stick

__all__ = ["_private_backup_settings", "copy", "disks", "panel", "stick"]


@pytest.fixture
def vaults(request: pytest.FixtureRequest, tmp_path: Path) -> Vaults:
    return _vaults(tmp_path, dual=request.param)


def _use_restored(panel: Path, result: dict[str, Any]) -> dict[str, Any]:
    """Send what the page sends when the restored notes are chosen."""
    state = asyncio.run(api.get_companion_state(panel))
    snapshot = state["profile_snapshot"]
    folders = {"vault_path": result["vault"], "memory_vault_path": result.get("memory") or ""}
    payload = {
        "expected_hash": snapshot["content_hash"],
        "profile": {**snapshot["profile"], **folders},
        "accept_settings": [path for path in folders.values() if path],
    }
    return asyncio.run(api.save_companion_topology(payload, profile_path=panel))


@pytest.mark.parametrize(
    ("vaults", "mounted"),
    [(True, False), (False, False), (True, True)],
    ids=["dual", "single", "dual with a mount"],
    indirect=["vaults"],
)
def test_the_restored_notes_are_used_indexed_and_searched(
    vaults: Vaults,
    mounted: bool,
    panel: Path,
    copy: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept = tmp_path.resolve() / "kept"
    kept.mkdir()
    if mounted:
        old = vaults.vault.parent / "reference"
        old.mkdir()
        snapshot = read_companion_profile(panel)
        write_companion_profile_cas(
            {
                "vault_path": str(vaults.vault),
                "memory_vault_path": str(vaults.memory or ""),
                "extra_read_vaults": {"old": str(old), "kept": str(kept)},
                "ui_language": "en",
            },
            path=panel,
            expected_hash=snapshot.content_hash,
        )
    _lock_volume(monkeypatch, vaults.vault.parent)
    done = _restore(panel, copy, tmp_path.resolve() / "new")
    assert done["status"] == "done", done

    _use_restored(panel, done["result"])
    asyncio.run(api.run_companion_sync({}, profile_path=panel))
    found = asyncio.run(api.run_companion_search({"query": _WORD}, profile_path=panel))

    profile = read_companion_profile(panel).profile
    assert profile.vault_path == done["result"]["vault"]
    # A mount that still answers stays; one of the locked disk is left out.
    assert dict(profile.extra_read_vaults) == ({"kept": str(kept)} if mounted else {})
    assert found["results"], found
