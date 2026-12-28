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
"""block_secret_writes covers the configuration an organization manifest replaces."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from datacron.core import security
from datacron.core.config import Settings
from datacron.core.hashing import sha256_bytes
from datacron.core.operation_log import OperationContext
from datacron.core.scope import SingleTenantVaultScope
from datacron.core.security import SecretRedactor
from datacron.core.vault_writer import FilesystemVaultWriter, SecretWriteBlockedError
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.organization import _apply_organization_manifest_impl
from datacron.organization.manifest import load_and_validate_organization_bundle

_NOTE_ID = "01J00000000000000000000001"
_SECRET = "ghp_" + "A" * 36
_NOTE = (
    f"---\nid: {_NOTE_ID}\ntitle: A\naliases: []\ntags:\n  - memory/fact\n---\n# A\n\nOk.\n"
).encode()
_NOTE_AFTER = _NOTE.replace(b"Ok.", b"Done.")
_CONFIG = (
    "organization:\n  scope: memory\n  rules:\n    - tag: memory/fact\n"
    "      folder: memory\n      naming: '{slug}'\n"
)
_COMMENT = f"# token: {_SECRET}\n"
_SLOW_PATTERN = "(?:a+a+)?a+b"

Run = Callable[..., Awaitable[dict[str, Any]]]


class _Vault:
    def __init__(self, root: Path, app: DatacronApp) -> None:
        self.root = root / "vault"
        self.bundle = root / "bundle"
        self.app = app

    @property
    def config(self) -> Path:
        return self.root / ".datacron" / "VAULT.yaml"

    def write_bundle(self, config_after: str, note_after: bytes = _NOTE_AFTER) -> tuple[Path, str]:
        payloads = self.bundle / "payloads"
        payloads.mkdir(parents=True, exist_ok=True)
        config_bytes = config_after.encode()
        (payloads / f"{sha256_bytes(note_after)}.md").write_bytes(note_after)
        (payloads / f"{sha256_bytes(config_bytes)}.yaml").write_bytes(config_bytes)
        identity = {"id": _NOTE_ID, "aliases": []}
        document = {
            "schema": "organization-apply-v1",
            "operations": [
                {
                    "kind": "replace_exact",
                    "target": "memory/a.md",
                    "expected_sha256": sha256_bytes((self.root / "memory" / "a.md").read_bytes()),
                    "expected": identity,
                    "payload_sha256": sha256_bytes(note_after),
                    "result": identity,
                }
            ],
            "config": {
                "kind": "replace_exact",
                "target": ".datacron/VAULT.yaml",
                "expected_sha256": sha256_bytes(self.config.read_bytes()),
                "payload_sha256": sha256_bytes(config_bytes),
            },
        }
        raw = json.dumps(document, separators=(",", ":")).encode()
        manifest = self.bundle / "manifest.json"
        manifest.write_bytes(raw)
        return manifest, sha256_bytes(raw)

    async def run(
        self, manifest: Path, digest: str, mode: Any, token: str | None = None
    ) -> dict[str, Any]:
        return await _apply_organization_manifest_impl(
            self.app,
            manifest_path=str(manifest),
            expected_manifest_sha256=digest,
            mode=mode,
            confirmation_token=token,
        )


@pytest.fixture
async def open_vault(tmp_path: Path) -> AsyncIterator[Callable[..., Awaitable[_Vault]]]:
    stores: list[SQLiteFTS5Store] = []

    async def factory(config: str = _CONFIG, *, block: bool = True, **overrides: Any) -> _Vault:
        root = tmp_path / "vault"
        (root / "memory").mkdir(parents=True)
        (root / ".datacron").mkdir()
        (root / "memory" / "a.md").write_bytes(_NOTE)
        (root / ".datacron" / "VAULT.yaml").write_bytes(config.encode())
        settings = Settings(
            vault_root=root,
            read_paths=[root],
            write_paths=[root / "memory"],
            block_secret_writes=block,
            **overrides,
        )
        store = SQLiteFTS5Store()
        await store.open(root / ".datacron" / "index" / "datacron.db")
        stores.append(store)
        app = build_app(settings=settings, vault_root=root, chunker=MarkdownChunker(), store=store)
        return _Vault(tmp_path, app)

    yield factory
    for store in stores:
        await store.close()


def _assert_refused(result: dict[str, Any], subject: str) -> None:
    assert result.get("error", {}).get("type") == "SecretWriteBlockedError", result
    assert subject in result["error"]["message"]
    assert _SECRET not in json.dumps(result)


async def _apply(vault: _Vault, manifest: Path, digest: str) -> dict[str, Any]:
    preview = await vault.run(manifest, digest, "validate")
    assert preview.get("status") == "validated", preview
    return await vault.run(manifest, digest, "apply", preview["confirmation_token"])


def _writer_arguments() -> dict[str, Any]:
    return {
        "confirmation_token": "d" * 64,
        "projected_report_sha256": "e" * 64,
        "operation": OperationContext(
            op="apply_manifest", tool="apply_organization_manifest", actor="t", parameters={}
        ),
    }


async def _writer_apply(vault: _Vault, bundle: Any) -> None:
    writer = FilesystemVaultWriter(vault.root, vault.app.settings)
    await writer.apply_organization_manifest(
        bundle, precommit_validator=lambda: None, **_writer_arguments()
    )


def _validated(vault: _Vault, manifest: Path) -> Any:
    return load_and_validate_organization_bundle(
        manifest,
        vault_root=vault.root,
        scope=SingleTenantVaultScope(vault.root, vault.app.settings),
    )


@pytest.mark.parametrize(
    "config_after",
    [
        _CONFIG + _COMMENT,
        _CONFIG
        + "  tags:\n    placement_namespace: memory\n    subject_namespace: project\n"
        + "    subjects:\n"
        + f"      - tag: project/x\n        aliases: ['{_SECRET}']\n",
    ],
    ids=["comment", "alias"],
)
async def test_a_secret_in_the_configuration_is_refused(
    open_vault: Callable[..., Awaitable[_Vault]], config_after: str
) -> None:
    vault = await open_vault()
    manifest, digest = vault.write_bundle(config_after)
    before = vault.config.read_bytes()

    preview = await vault.run(manifest, digest, "validate")

    _assert_refused(preview, "organization manifest configuration payload")
    with pytest.raises(SecretWriteBlockedError, match="configuration payload"):
        await _writer_apply(vault, _validated(vault, manifest))
    assert vault.config.read_bytes() == before
    assert (vault.root / "memory" / "a.md").read_bytes() == _NOTE
    assert not list((vault.root / ".datacron").rglob("*batch*"))


async def test_a_note_payload_is_refused_by_validate_too(
    open_vault: Callable[..., Awaitable[_Vault]],
) -> None:
    vault = await open_vault()
    note = _NOTE_AFTER + f"\ntoken: {_SECRET}\n".encode()
    manifest, digest = vault.write_bundle(_CONFIG + "\n", note)

    _assert_refused(await vault.run(manifest, digest, "validate"), "organization manifest payload")


@pytest.mark.parametrize(
    "stored",
    [_COMMENT, "folders:\n  access-key: procedures/access\n"],
    ids=["secret", "label-like folder"],
)
async def test_what_the_configuration_already_holds_does_not_block(
    open_vault: Callable[..., Awaitable[_Vault]], stored: str
) -> None:
    vault = await open_vault(_CONFIG + stored)
    # A check of the whole file would refuse it.
    assert SecretRedactor.from_settings(vault.app.settings).contains_write_secret(stored)
    manifest, digest = vault.write_bundle(_CONFIG + stored + "# reviewed\n")

    result = await _apply(vault, manifest, digest)

    assert result["status"] == "applied", result


async def test_writing_a_stored_value_a_second_time_blocks(
    open_vault: Callable[..., Awaitable[_Vault]],
) -> None:
    vault = await open_vault(_CONFIG + _COMMENT)
    manifest, digest = vault.write_bundle(_CONFIG + _COMMENT + _COMMENT)

    _assert_refused(await vault.run(manifest, digest, "validate"), "configuration payload")


@pytest.mark.parametrize("before_bytes", [None, b"other"])
async def test_without_proven_previous_bytes_the_whole_file_is_checked(
    open_vault: Callable[..., Awaitable[_Vault]], before_bytes: bytes | None
) -> None:
    vault = await open_vault(_CONFIG + _COMMENT)
    manifest, _digest = vault.write_bundle(_CONFIG + _COMMENT + "# reviewed\n")
    bundle = _validated(vault, manifest)
    assert bundle.config_before_bytes == vault.config.read_bytes()

    with pytest.raises(SecretWriteBlockedError, match="configuration payload"):
        await _writer_apply(vault, dataclasses.replace(bundle, config_before_bytes=before_bytes))


async def test_a_committed_manifest_stays_reported_with_the_guard_on(
    open_vault: Callable[..., Awaitable[_Vault]],
) -> None:
    vault = await open_vault(block=False)
    manifest, digest = vault.write_bundle(_CONFIG + _COMMENT)
    preview = await vault.run(manifest, digest, "validate")
    applied_token = preview["confirmation_token"]
    applied = await vault.run(manifest, digest, "apply", applied_token)
    assert applied["status"] == "applied", applied
    assert _SECRET in vault.config.read_text(encoding="utf-8")
    vault.app = build_app(
        settings=vault.app.settings.model_copy(update={"block_secret_writes": True}),
        vault_root=vault.root,
        chunker=MarkdownChunker(),
        store=vault.app.store,
    )

    again = await vault.run(manifest, digest, "validate")

    assert again["status"] == "already_committed", again


async def test_the_guard_off_changes_nothing(
    open_vault: Callable[..., Awaitable[_Vault]],
) -> None:
    vault = await open_vault(block=False)
    manifest, digest = vault.write_bundle(_CONFIG + _COMMENT)

    assert (await _apply(vault, manifest, digest))["status"] == "applied"


async def test_a_slow_custom_pattern_gives_the_timeout_message(
    open_vault: Callable[..., Awaitable[_Vault]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(security, "CUSTOM_REDACTION_TIMEOUT_SECONDS", 0.2)
    vault = await open_vault(secret_redaction_patterns=[_SLOW_PATTERN])
    manifest, digest = vault.write_bundle(_CONFIG + "# " + "a" * 5000 + "\n")

    result = await vault.run(manifest, digest, "validate")

    _assert_refused(result, "organization manifest configuration payload")
    assert "redaction timeout" in result["error"]["message"]
    assert "custom[0]" in result["error"]["message"]
