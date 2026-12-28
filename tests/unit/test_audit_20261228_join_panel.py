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
"""The panel while a folder it is set on is on a locked or failing disk."""

from __future__ import annotations

import asyncio
import errno
from pathlib import Path
from typing import Any

import pytest

from datacron.companion.api import get_companion_state, save_vault_config
from datacron.config_contract import write_companion_profile_cas

from .backup_vaults import Vaults, make_vaults, tree
from .test_audit_20261221_companion import _run_page, needs_node
from .test_audit_20261228_locked_disk import _private_backup_settings
from .test_backup_commands import _configure
from .test_backup_destination_look import _lock_volume

__all__ = ["_private_backup_settings"]


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    """A docs vault and a memory vault, each in its own folder of the temporary one."""
    return make_vaults(tmp_path / "old", dual=True)


@pytest.fixture
def panel(vaults: Vaults, tmp_path: Path) -> Path:
    profile = tmp_path / "companion.json"
    write_companion_profile_cas(
        {
            "vault_path": str(vaults.vault),
            "memory_vault_path": str(vaults.memory),
            "ui_language": "en",
        },
        path=profile,
    )
    return profile


def _everything(vaults: Vaults) -> dict[str, bytes]:
    return tree(vaults.vault.parent, vaults.vault.name, vaults.base.name)


def _state(panel: Path) -> dict[str, Any]:
    return asyncio.run(get_companion_state(panel))


@pytest.mark.parametrize("locked", ["memory", "docs", "both"])
def test_the_home_page_answers_and_leads_to_the_restore(
    locked: str, vaults: Vaults, panel: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _everything(vaults)
    folders = {
        "memory": [vaults.base],
        "docs": [vaults.vault],
        "both": [vaults.vault.parent],
    }[locked]
    with monkeypatch.context() as lock:
        for folder in folders:
            _lock_volume(lock, folder)

        state = _state(panel)

    ready = state["readiness"]
    # The page words a missing folder before anything about the vault or its settings.
    named = vaults.base if locked == "memory" else vaults.vault
    assert ready["folder_missing"]["path"] == str(named)
    assert ready["index_stats"]["note_count"] == 0
    assert ready["note_files"] is None
    assert not state["vault_config_snapshot"]["present"]
    assert _everything(vaults) == before


@pytest.mark.parametrize("locked", ["memory", "docs"])
def test_a_backup_that_is_set_up_is_not_said_to_be_absent(
    locked: str, vaults: Vaults, panel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(vaults, tmp_path / "backups")
    with monkeypatch.context() as lock:
        _lock_volume(lock, vaults.base if locked == "memory" else vaults.vault)

        backup = _state(panel)["backup"]

    assert backup["state"] not in ("none", "ok"), backup


def test_the_settings_of_a_locked_memory_vault_are_not_saved_over(
    vaults: Vaults, panel: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _everything(vaults)
    with monkeypatch.context() as lock:
        _lock_volume(lock, vaults.base)
        snapshot = _state(panel)["vault_config_snapshot"]

        with pytest.raises((ValueError, OSError)):
            asyncio.run(
                save_vault_config(
                    {
                        "values": {"excluded_folders": ["Tmp"]},
                        "expected_hash": snapshot["content_hash"],
                    },
                    profile_path=panel,
                )
            )

    assert _everything(vaults) == before


def test_a_settings_file_that_cannot_be_read_is_shown_as_unusable(
    vaults: Vaults, panel: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = vaults.base / ".datacron" / "VAULT.yaml"
    before = _everything(vaults)
    real = Path.open

    def failing(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == config:
            raise OSError(errno.EIO, "I/O device error", str(path))
        return real(path, *args, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(Path, "open", failing)
        state = _state(panel)
        snapshot = state["vault_config_snapshot"]

        with pytest.raises((ValueError, OSError)):
            asyncio.run(
                save_vault_config(
                    {
                        "values": {"excluded_folders": ["Tmp"]},
                        "expected_hash": snapshot["content_hash"],
                    },
                    profile_path=panel,
                )
            )

    assert (snapshot["present"], snapshot["valid"], snapshot["empty"]) == (True, False, False)
    assert "I/O device error" in snapshot["errors"][0]
    assert _everything(vaults) == before


@needs_node
def test_the_page_offers_no_reset_of_a_file_it_could_not_read(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
STATE.vault_config_snapshot = { present: true, valid: false, content_hash: "absent",
  errors: ["I/O device error"], values: {} };
await click("btn-global-refresh");
out.hidden = [byId("vault-cfg-errors").hidden, byId("row-vault-cfg-reset").hidden];
out.fields = ["txt-excluded", "txt-archive-tags", "txt-query-exp"].map((id) => byId(id).disabled);
""",
    )

    assert out["hidden"] == [False, True]
    assert out["fields"] == [True, True, True]
