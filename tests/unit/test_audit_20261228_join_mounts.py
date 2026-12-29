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
"""An assistant moved to a restored vault starts although an old mount is on a locked disk."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from datacron.core.config import get_settings, reset_settings_cache
from datacron.mcp.server import build_app

from .test_audit_20261228_locked_disk import (
    _CLIENT,
    _archive,
    _entry_env,
    _invoke,
    _old_entry,
    _private_backup_settings,
    _write_entry,
    disk,
)
from .test_backup_destination_look import _lock_volume

__all__ = ["_private_backup_settings", "disk"]


@pytest.mark.parametrize("healthy_mount", [False, True], ids=["alone", "beside another"])
def test_the_assistant_registered_by_import_starts(
    healthy_mount: bool, tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _archive(tmp_path, dual=False)
    kept = tmp_path.resolve() / "kept"
    kept.mkdir()
    mounts = {"ref": str(disk / "other")}
    if healthy_mount:
        mounts["kept"] = str(kept)
    config = _write_entry({**_old_entry(disk, 1), "DATACRON_EXTRA_READ_VAULTS": json.dumps(mounts)})
    _lock_volume(monkeypatch, disk)
    target = tmp_path.resolve() / "restored"

    _invoke("import", archive, "--vault", target, "--client", _CLIENT)

    written = _entry_env(config)
    for name, value in written.items():
        monkeypatch.setenv(name, value)
    reset_settings_cache()
    app = build_app(settings=get_settings(), vault_root=target)
    asyncio.run(app.store.close())
    left = json.loads(written.get("DATACRON_EXTRA_READ_VAULTS", "{}"))
    assert left == ({"kept": str(kept)} if healthy_mount else {})
