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
"""The runbook vault alone on a locked disk: the server starts, the capture writes nothing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from datacron.core.config import Settings
from datacron.mcp.server import build_app, create_server
from datacron.mcp.tools.runbook import _runbook_capture_impl, runbook_capture_offered

from .backup_vaults import make_vaults
from .mcp.test_runbook_capture import _ORGANIZATION, _RUNBOOKS
from .test_audit_20261228_locked_disk import (
    _invoke,
    _policy,
    _private_backup_settings,
    _set_env,
    disk,
)
from .test_backup_destination_look import _lock_volume

__all__ = ["_private_backup_settings", "disk"]

_DOMAINS: dict[str, Any] = {"work": {"root": "CORP", "directory_naming": "{slug}-runbook"}}


def _vault(tmp_path: Path, *, domains: bool) -> Path:
    vault = make_vaults(tmp_path.resolve() / "healthy").vault
    config = vault / ".datacron" / "VAULT.yaml"
    document: dict[str, Any] = yaml.safe_load(config.read_text("utf-8")) or {}
    runbooks = {**_RUNBOOKS, "domains": _DOMAINS} if domains else _RUNBOOKS
    document.update(runbooks=runbooks, organization=_ORGANIZATION)
    config.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return vault


def _everything(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


@pytest.mark.parametrize("policy", [False, True], ids=["no policy", "policy"])
@pytest.mark.parametrize("domains", [False, True], ids=["one domain", "declared domains"])
@pytest.mark.parametrize("where", ["outside the vault", "mounted in the vault"])
async def test_the_capture_is_not_offered_and_writes_nothing(
    where: str,
    domains: bool,
    policy: bool,
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _vault(tmp_path, domains=domains)
    if policy:
        _policy(monkeypatch, tmp_path, vault.parent)
    locked = disk if where == "outside the vault" else vault / "Ops"
    (locked / "CORP").mkdir(parents=True, exist_ok=True)
    before = _everything(vault), _everything(disk)
    _set_env(monkeypatch, vault_root=vault, runbook_vault=locked, write_paths=vault / "_memory")

    with monkeypatch.context() as lock:
        _lock_volume(lock, locked)
        app = build_app(settings=Settings(), vault_root=vault)
        offered = runbook_capture_offered(app)
        tools = {tool.name for tool in await create_server(app).list_tools()}
        answer = await _runbook_capture_impl(
            app,
            subject="mail",
            kind="error_fix",
            evidence="measured",
            source="incident 2026-10-20",
            fields={"symptom": "Queue stalls", "cause": "Allow list", "fix": "Add the relay"},
            observed_on="2026-10-20",
            create_runbook=True,
        )

    assert not offered
    assert "runbook_capture" not in tools
    assert answer["error"]["type"] == "RunbookRoutingError", answer
    assert "runbook capture is not configured" in answer["error"]["message"], answer
    assert (_everything(vault), _everything(disk)) == before


def test_the_server_command_starts(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path, domains=False)
    _set_env(monkeypatch, vault_root=vault, runbook_vault=disk)
    _lock_volume(monkeypatch, disk)

    _invoke("mcp", "serve")
