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
"""Regressions for the 2026-12-08 audit, Companion lot.

SEC-5: the inbox diff served bytes of a note whose history left the scope.
Q-4: the notes list built a writable app for a read. Q-12: ``/api/state`` shares
the GET error mapping. UX-4-2: a Companion setup without a policy keeps the
client's tool profile. T-6 / T-7: policy ceilings in the Companion setup path and
in the setup wizard.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlparse

import pytest

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.companion import api as companion_api
from datacron.companion import server as companion_server
from datacron.companion.api import list_companion_notes, run_companion_mcp_setup
from datacron.companion.inbox import get_companion_inbox_diff, list_companion_inbox
from datacron.companion.server import TOKEN_HEADER_NAME, create_companion_server
from datacron.config_contract import (
    ConfigCasConflictError,
    ConfigValidationError,
    write_companion_profile_cas,
)
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.durability import ReadOnlyModeError
from datacron.core.operation_log import OperationRecord
from datacron.core.paths import sidecar_index_db
from datacron.core.policy import EnterprisePolicy, SystemPolicyError
from datacron.core.vault_writer import FilesystemVaultWriter
from datacron.i18n import t
from datacron.installers.claude_desktop import MCPServerInvocation
from datacron.installers.mcp_clients import ClientTarget
from datacron.mcp.server import build_app
from datacron.mcp.tools import _create_note_ai_impl, _patch_note_section_impl
from datacron.setup_wizard import SetupPlan, default_write_paths

_NOTE_REL: Final[str] = "_memory/facts/plan.md"
_NOTE_BODY: Final[str] = "# Plan\n\n## Journal\n\nfirst line\n"
_PATCHED_TEXT: Final[str] = "rewritten line"
_MOVED_OPERATION_ID: Final[str] = "01M8VHH00000000000000MOVEP"
_SEALED_FOLDER: Final[str] = "Private"
_MOVE_DELAY: Final[timedelta] = timedelta(hours=1)
_HTTP_TIMEOUT_SECONDS: Final[int] = 30
_ENV_TOOL_PROFILE: Final[str] = "DATACRON_TOOL_PROFILE"
_ENV_WRITE_PATHS: Final[str] = "DATACRON_WRITE_PATHS"
_ENV_DURABILITY: Final[str] = "DATACRON_DURABILITY"
_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_ENV_READ_ONLY: Final[str] = "DATACRON_READ_ONLY"
_CLIENT_ID: Final[str] = "cursor"


def _write_profile(
    tmp_path: Path,
    vault: Path,
    *,
    memory: Path | None = None,
    enable_write: bool = True,
) -> Path:
    path = tmp_path / "companion.json"
    values: dict[str, Any] = {
        "vault_path": str(vault),
        "memory_vault_path": str(memory) if memory is not None else "",
        "enable_write": enable_write,
        "ui_language": "en",
    }
    write_companion_profile_cas(values, path=path, expect_absent=True)
    return path


@contextmanager
def _serve(profile: Path) -> Iterator[tuple[str, str]]:
    server, base_url, token = create_companion_server(port=0, profile_path=profile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield base_url, token
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _get(base_url: str, path: str, *, token: str) -> tuple[int, dict[str, Any]]:
    parsed = urlparse(base_url)
    assert parsed.hostname is not None
    connection = http.client.HTTPConnection(
        parsed.hostname, parsed.port, timeout=_HTTP_TIMEOUT_SECONDS
    )
    try:
        connection.request("GET", path, headers={TOKEN_HEADER_NAME: token})
        response = connection.getresponse()
        return response.status, json.loads(response.read().decode("utf-8"))
    finally:
        connection.close()


# --- SEC-5: the inbox diff honours sealed history -----------------------------------


async def _seed_two_writes(vault: Path) -> None:
    settings = Settings(
        vault_root=vault,
        read_paths=[vault],
        write_paths=[vault],
        durability="best-effort",
    )
    app = build_app(settings=settings, vault_root=vault)
    await app.store.open(sidecar_index_db(vault, settings=settings))
    try:
        created = await _create_note_ai_impl(
            app,
            rel_path=_NOTE_REL,
            title="Plan",
            body=_NOTE_BODY,
            origin="ai",
            confidence="high",
            tags=["memory"],
            actor="agent-a",
        )
        assert "error" not in created, created
        patched = await _patch_note_section_impl(
            app,
            rel_path=_NOTE_REL,
            heading="Journal",
            new_content=_PATCHED_TEXT,
            expected_hash=created["content_hash"],
            actor="agent-b",
        )
        assert "error" not in patched, patched
    finally:
        await app.store.close()


def _exclude_folder(vault: Path, folder: str) -> None:
    config = vault / ".datacron" / "VAULT.yaml"
    config.write_text(f"excluded_folders:\n  - {folder}\n", encoding="utf-8")


def _operation_id(profile: Path, tool: str) -> str:
    listing = asyncio.run(list_companion_inbox({"unreviewed": "false"}, profile_path=profile))
    for row in listing["operations"]:
        if row["tool"] == tool:
            return str(row["operation_id"])
    raise AssertionError(f"no inbox row for {tool}")


def test_inbox_diff_is_unavailable_once_the_note_moved_into_an_excluded_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    _exclude_folder(vault, _SEALED_FOLDER)
    asyncio.run(_seed_two_writes(vault))
    profile = _write_profile(tmp_path, vault)
    operation_id = _operation_id(profile, "patch_note_section")

    control = asyncio.run(
        get_companion_inbox_diff({"operation_id": operation_id}, profile_path=profile)
    )
    assert control["status"] == "diff"
    assert _PATCHED_TEXT in control["diff"]

    original = FilesystemVaultWriter.list_operations

    async def with_move(self: FilesystemVaultWriter) -> list[OperationRecord]:
        records = await original(self)
        last = records[-1]
        moved = OperationRecord(
            operation_id=_MOVED_OPERATION_ID,
            timestamp=(datetime.now(UTC) + _MOVE_DELAY).isoformat(),
            op="apply_organization_manifest",
            tool="apply_organization_manifest",
            note_id=last.note_id,
            rel_path=f"{_SEALED_FOLDER}/plan.md",
            before_hash=last.after_hash,
            after_hash=last.after_hash,
            actor="test",
            parameters={},
            history_stored=False,
        )
        return [*records, moved]

    monkeypatch.setattr(FilesystemVaultWriter, "list_operations", with_move)

    sealed = asyncio.run(
        get_companion_inbox_diff({"operation_id": operation_id}, profile_path=profile)
    )
    assert sealed == {"status": "unavailable"}
    assert _PATCHED_TEXT not in json.dumps(sealed)

    listing = asyncio.run(list_companion_inbox({"unreviewed": "false"}, profile_path=profile))
    rows = {row["tool"]: row for row in listing["operations"]}
    assert rows["patch_note_section"]["operation_id"] == operation_id
    assert rows["patch_note_section"]["rel_path"] == _NOTE_REL


# --- Q-4: the notes list is a read ---------------------------------------------------


def test_list_companion_notes_builds_a_read_only_app_and_returns_indexed_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    asyncio.run(_seed_two_writes(vault))
    profile = _write_profile(tmp_path, vault, enable_write=True)
    seen: list[Settings] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["settings"])
        return build_app(*args, **kwargs)

    monkeypatch.setattr("datacron.companion.api.build_app", spy)

    result = asyncio.run(list_companion_notes({}, profile_path=profile))

    assert result["total"] >= 1
    assert _NOTE_REL in json.dumps(result)
    assert len(seen) == 1
    assert seen[0].read_only is True
    assert seen[0].write_paths == []


# --- Q-12: /api/state goes through the shared GET error mapping ---------------------


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (ConfigValidationError("invalid state"), HTTPStatus.BAD_REQUEST),
        (ConfigCasConflictError("changed on disk"), HTTPStatus.CONFLICT),
        (SystemPolicyError("policy refused"), HTTPStatus.FORBIDDEN),
    ],
    ids=["validation", "cas_conflict", "system_policy"],
)
def test_api_state_maps_errors_like_the_other_get_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    status: HTTPStatus,
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    profile = _write_profile(tmp_path, vault)

    async def failing_state(_profile_path: Path | None) -> dict[str, Any]:
        raise error

    monkeypatch.setattr(companion_server, "get_companion_state", failing_state)

    with _serve(profile) as (base_url, token):
        code, payload = _get(base_url, "/api/state", token=token)

    assert code == status
    if isinstance(error, ConfigCasConflictError):
        # The page shows its own sentence, never the hashes of the exception.
        assert payload == {
            "error": t("companion.errors.settings_changed", locale="en"),
            "code": "settings_changed",
        }
    else:
        assert str(error) in payload["error"]


def test_api_state_still_serves_the_state(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    profile = _write_profile(tmp_path, vault)

    with _serve(profile) as (base_url, token):
        code, payload = _get(base_url, "/api/state", token=token)

    assert code == HTTPStatus.OK
    assert isinstance(payload, dict)


# --- T-6 / UX-4-2: run_companion_mcp_setup ------------------------------------------


def _client_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str] | None = None,
) -> Path:
    """Write one client config under a temp profile and route setup to it."""
    profile_home = tmp_path / "profile"
    profile_home.mkdir(exist_ok=True)
    for variable in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(variable, str(profile_home))
    monkeypatch.setattr(Path, "home", lambda: profile_home)
    config = profile_home / ".cursor" / "mcp.json"
    config.parent.mkdir(parents=True)
    entry: dict[str, object] = {"command": "old", "args": [], "env": env or {}}
    config.write_text(json.dumps({"mcpServers": {"datacron": entry}}), encoding="utf-8")
    target = ClientTarget(_CLIENT_ID, "Cursor", "user", config, "json-mcpservers")
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: [target])
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command="datacron-mcp", args=()),
    )
    return config


def _written_env(config: Path) -> dict[str, str]:
    env: dict[str, str] = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["datacron"][
        "env"
    ]
    return env


def _apply_policy(monkeypatch: pytest.MonkeyPatch, policy: EnterprisePolicy | None) -> None:
    def load(_path: Path | None = None) -> tuple[Path, EnterprisePolicy | None]:
        return Path("policy.yaml"), policy

    monkeypatch.setattr(companion_api, "load_system_policy", load)
    monkeypatch.setattr(setup_wizard, "load_system_policy", load)


def _run_setup(profile: Path, **payload: Any) -> dict[str, Any]:
    body = {"client": _CLIENT_ID, "install_scope": "user", **payload}
    return asyncio.run(run_companion_mcp_setup(body, profile_path=profile))


def test_companion_setup_refuses_write_access_under_a_read_only_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    profile = _write_profile(tmp_path, vault)
    config = _client_config(tmp_path, monkeypatch)
    before = config.read_bytes()
    monkeypatch.setenv(_ENV_READ_ONLY, "true")
    reset_settings_cache()
    try:
        with pytest.raises(ReadOnlyModeError):
            _run_setup(profile, enable_write=True)
    finally:
        reset_settings_cache()
    assert config.read_bytes() == before


def test_companion_setup_filters_write_roots_by_the_policy_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = (tmp_path / "vault").resolve()
    initialize_vault(vault)
    profile = _write_profile(tmp_path, vault)
    config = _client_config(tmp_path, monkeypatch)
    allowed = (vault / "_drafts", vault / "_journal")
    _apply_policy(monkeypatch, EnterprisePolicy(allowed_write_roots=allowed))

    result = _run_setup(profile, enable_write=True)

    assert result["errors"] == []
    written = [Path(part) for part in _written_env(config)[_ENV_WRITE_PATHS].split(os.pathsep)]
    assert sorted(written) == sorted(allowed)


def test_companion_setup_writes_strict_durability_when_the_policy_requires_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = (tmp_path / "vault").resolve()
    initialize_vault(vault)
    profile = _write_profile(tmp_path, vault, enable_write=False)
    config = _client_config(tmp_path, monkeypatch)
    _apply_policy(monkeypatch, EnterprisePolicy(require_strict_durability=True))

    _run_setup(profile)

    assert _written_env(config)[_ENV_DURABILITY] == "strict"


def test_companion_setup_keeps_the_client_tool_profile_without_a_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = (tmp_path / "vault").resolve()
    initialize_vault(vault)
    profile = _write_profile(tmp_path, vault, enable_write=False)
    config = _client_config(tmp_path, monkeypatch, {_ENV_TOOL_PROFILE: "essential"})
    _apply_policy(monkeypatch, None)

    _run_setup(profile)

    assert _written_env(config)[_ENV_TOOL_PROFILE] == "essential"


def test_companion_setup_keeps_the_client_tool_profile_under_a_policy_without_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = (tmp_path / "vault").resolve()
    initialize_vault(vault)
    profile = _write_profile(tmp_path, vault, enable_write=False)
    config = _client_config(tmp_path, monkeypatch, {_ENV_TOOL_PROFILE: "essential"})
    _apply_policy(monkeypatch, EnterprisePolicy(require_strict_durability=True))

    _run_setup(profile)

    assert _written_env(config)[_ENV_TOOL_PROFILE] == "essential"


def test_companion_setup_writes_the_memory_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = (tmp_path / "docs").resolve()
    vault.mkdir()
    memory = (tmp_path / "memory").resolve()
    initialize_vault(memory)
    (memory / "_memory").mkdir()
    profile = _write_profile(tmp_path, vault, memory=memory, enable_write=False)
    config = _client_config(tmp_path, monkeypatch)
    _apply_policy(monkeypatch, None)

    _run_setup(profile)

    assert Path(_written_env(config)[_ENV_MEMORY_ROOT]) == memory


# --- T-7: setup wizard policy ceilings ------------------------------------------------


def test_setup_wizard_filters_default_write_roots_to_the_allowed_subset(tmp_path: Path) -> None:
    vault = (tmp_path / "vault").resolve()
    plan = SetupPlan(vault_path=vault, enable_write=True, write_paths=default_write_paths(vault))
    allowed = (vault / "_drafts", vault / "_journal")

    updated = setup_wizard._enforce_setup_write_roots(plan, allowed)

    assert sorted(updated.write_paths) == sorted(allowed)


def test_setup_wizard_refuses_defaults_when_no_write_root_is_allowed(tmp_path: Path) -> None:
    vault = (tmp_path / "vault").resolve()
    plan = SetupPlan(vault_path=vault, enable_write=True)
    elsewhere = ((tmp_path / "elsewhere").resolve(),)

    with pytest.raises(ValueError, match=r"."):
        setup_wizard._enforce_setup_write_roots(plan, elsewhere)


def test_setup_wizard_replaces_a_tool_profile_the_policy_does_not_allow(tmp_path: Path) -> None:
    plan = SetupPlan(vault_path=(tmp_path / "vault").resolve(), tool_profile="standard")
    warnings: list[str] = []

    updated = setup_wizard._apply_policy_ceilings(
        plan, EnterprisePolicy(allowed_tool_profiles=("essential",)), warnings
    )

    assert updated.tool_profile == "essential"
    assert len(warnings) == 1
    assert "essential" in warnings[0]


def test_setup_wizard_keeps_an_allowed_tool_profile_without_a_warning(tmp_path: Path) -> None:
    plan = SetupPlan(vault_path=(tmp_path / "vault").resolve(), tool_profile="essential")
    warnings: list[str] = []

    updated = setup_wizard._apply_policy_ceilings(
        plan, EnterprisePolicy(allowed_tool_profiles=("essential", "standard")), warnings
    )

    assert updated.tool_profile == "essential"
    assert warnings == []
