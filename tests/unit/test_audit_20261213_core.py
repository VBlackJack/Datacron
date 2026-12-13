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
"""Regression tests for the 2026-12-13 core pass (mounts, identity store, locks, scans)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult, TextContent

from datacron.bootstrap import initialize_vault
from datacron.core.batch_transaction import OrganizationBatchTransaction
from datacron.core.config import Settings
from datacron.core.durability import (
    IDENTITY_LOCK_KEY,
    VAULT_CONFIG_LOCK_KEY,
    hold_advisory_lock,
)
from datacron.core.frontmatter import FRONTMATTER_BOUNDARY_PATTERN, serialize
from datacron.core.frontmatter_edit import (
    FrontmatterEditRefusedError,
    serialize_preserving_frontmatter,
)
from datacron.core.operation_log import OperationJournal
from datacron.core.paths import (
    PathConfinementError,
    assert_creatable_vault_rel_path,
    assert_vault_rel_path,
    sidecar_index_db,
)
from datacron.core.scope import SingleTenantVaultScope
from datacron.core.vault import FilesystemVaultReader, JsonIdStore
from datacron.core.vault_writer import FilesystemVaultWriter
from datacron.indexing.reconcile import reconcile
from datacron.mcp.resources import _build_vault_info
from datacron.mcp.server import build_app, create_server
from datacron.organization.manifest import (
    OrganizationManifestError,
    _assert_no_projected_id_collision,
    _inventory_admitted_identities,
    _ProjectedIdentity,
)
from datacron.organization.planner import snapshot_note
from datacron.secret_scan import scan_vault_secrets

_SHORT_TIMEOUT = 0.2
_FAKE_SECRET = "hvs." + "Z9Y8X7W6V5U4T3S2R1Q0P9O8"
_ID_A = "01J5S0C0000000000000000001"
_ID_B = "01J5S0C0000000000000000002"
_ID_C = "01J5S0C0000000000000000003"


def _make_dir_link(link: Path, target: Path) -> bool:
    """Create a directory symlink, or a junction on Windows; report whether it worked."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pass
    else:
        return True
    return _make_junction(link, target)


def _make_junction(link: Path, target: Path) -> bool:
    """Create an NTFS junction through ``mklink`` where the host has one."""
    if shutil.which("cmd") is None:
        return False
    try:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def _mounted_scope(tmp_path: Path) -> tuple[Path, Path, SingleTenantVaultScope]:
    docs_root = tmp_path / "docs"
    mount = tmp_path / "mount"
    docs_root.mkdir()
    mount.mkdir()
    (docs_root / "local.md").write_text("# Local\n", encoding="utf-8")
    settings = Settings(
        vault_root=docs_root,
        extra_read_vaults={"shared": mount},
        read_paths=[docs_root, mount],
    )
    return docs_root, mount, SingleTenantVaultScope(docs_root, settings)


def _identity(rel_path: str, note_id: str, *, mounted: bool = False) -> _ProjectedIdentity:
    return _ProjectedIdentity(
        rel_path=rel_path,
        note_id=note_id,
        frontmatter_id=note_id,
        title=Path(rel_path).stem,
        aliases=(),
        snapshot=snapshot_note(rel_path, 0, {}, ""),
        sha256="0" * 64,
        mounted=mounted,
    )


# --- B1: organization inventory and mounts ---------------------------------------


def test_validate_inventory_tolerates_unreadable_mount_content(tmp_path: Path) -> None:
    """A link, a bad-YAML note and an unreadable entry inside a mount never abort validate."""
    docs_root, mount, scope = _mounted_scope(tmp_path)
    (mount / "good.md").write_text("---\nid: " + _ID_A + "\n---\n# Good\n", encoding="utf-8")
    (mount / "bad.md").write_text("---\na: 1\na: 2\n---\n# Bad\n", encoding="utf-8")
    (mount / "binary.md").write_bytes(b"\xff\xfe\x00 not utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.md").write_text("# Leak\n", encoding="utf-8")
    linked = _make_dir_link(mount / "linked", outside)

    identities = _inventory_admitted_identities(docs_root.resolve(), scope, {})

    by_path = {item.rel_path: item for item in identities.values()}
    assert "local.md" in by_path
    assert by_path["shared/good.md"].mounted is True
    assert by_path["local.md"].mounted is False
    assert "shared/bad.md" not in by_path
    assert "shared/binary.md" not in by_path
    if linked:
        assert not any("leak" in path for path in by_path)


def test_docs_root_unreadable_note_still_refuses_validation(tmp_path: Path) -> None:
    """Leniency is for mounts only: the vault's own bad note keeps refusing."""
    docs_root, _mount, scope = _mounted_scope(tmp_path)
    (docs_root / "bad.md").write_text("---\na: 1\na: 2\n---\n# Bad\n", encoding="utf-8")
    with pytest.raises(OrganizationManifestError):
        _inventory_admitted_identities(docs_root.resolve(), scope, {})


def test_mount_note_id_collisions_are_ignored_unless_a_result_takes_the_id() -> None:
    """A pre-existing duplicate involving a mount note is not refused; a result id is."""
    docs = _identity("local.md", _ID_A)
    mounted_twin = _identity("shared/twin.md", _ID_A, mounted=True)
    other = _identity("fresh.md", _ID_B)

    _assert_no_projected_id_collision({"local.md": docs, "shared/twin.md": mounted_twin}, [other])

    result_on_mount_id = _identity("fresh.md", _ID_C)
    mount_with_c = _identity("shared/c.md", _ID_C, mounted=True)
    with pytest.raises(OrganizationManifestError) as exc_info:
        _assert_no_projected_id_collision(
            {"shared/c.md": mount_with_c, "fresh.md": result_on_mount_id},
            [result_on_mount_id],
        )
    assert exc_info.value.code == "result_id_collision"

    with pytest.raises(OrganizationManifestError):
        _assert_no_projected_id_collision(
            {"a.md": docs, "b.md": _identity("b.md", _ID_A)},
            [],
        )


def test_mount_note_listed_first_does_not_hide_a_vault_id_duplicate() -> None:
    """Keeping the vault's note after a mount's one keeps two vault notes on one id refused."""
    mounted = _identity("shared/x.md", _ID_A, mounted=True)
    first = _identity("a.md", _ID_A)
    second = _identity("b.md", _ID_A)
    with pytest.raises(OrganizationManifestError) as exc_info:
        _assert_no_projected_id_collision(
            {"shared/x.md": mounted, "a.md": first, "b.md": second}, []
        )
    assert exc_info.value.code == "result_id_collision"


def test_recovery_inventory_ignores_mounts(tmp_path: Path) -> None:
    """Recovery never walks a mount, so a broken mount cannot leave a batch unrecoverable."""
    docs_root = tmp_path / "docs"
    mount = tmp_path / "mount"
    docs_root.mkdir()
    mount.mkdir()
    initialize_vault(docs_root)
    (docs_root / ".datacron" / "VAULT.yaml").write_text(
        "organization:\n  scope: notes\n  rules:\n    - tag: topic\n      folder: notes/topic\n",
        encoding="utf-8",
    )
    (docs_root / "notes").mkdir()
    (docs_root / "local.md").write_text("# Local\n", encoding="utf-8")
    (mount / "note.md").write_text("# Mounted\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.md").write_text("# Leak\n", encoding="utf-8")
    _make_dir_link(mount / "linked", outside)

    journal = OperationJournal(docs_root, retention_days=30, history_mode="full")
    tx = OrganizationBatchTransaction(
        docs_root,
        journal,
        write_paths=[docs_root],
        extra_read_vaults={"shared": mount},
    )

    live = tx._live_admitted_note_paths()

    assert {rel for rel, _path in live.values()} == {"local.md"}


# --- B2: identity store ------------------------------------------------------------


def _sidecar(tmp_path: Path) -> Path:
    sidecar = tmp_path / ".datacron"
    sidecar.mkdir()
    return sidecar / "ulids.json"


def test_stale_store_never_overwrites_another_process_mapping(tmp_path: Path) -> None:
    """Two stores on one sidecar: the stale one adds its keys and drops nothing."""
    path = _sidecar(tmp_path)
    stale = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)
    other = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)

    async def scenario() -> None:
        assert await stale.get("seed.md") is None  # loads an empty cache
        await other.set("moved.md", _ID_A)  # committed by "another process"
        await stale.set("fresh.md", _ID_B)  # stale cache writes later

    asyncio.run(scenario())

    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk == {"moved.md": _ID_A, "fresh.md": _ID_B}

    async def refreshed() -> dict[str, str]:
        return await stale.snapshot()

    assert asyncio.run(refreshed()) == on_disk


def test_stale_store_keeps_an_existing_disk_mapping_over_its_own(tmp_path: Path) -> None:
    """A mapping already on disk is never replaced by the stale in-memory value."""
    path = _sidecar(tmp_path)
    stale = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)

    async def scenario() -> None:
        await stale.get("x.md")
        path.write_text(json.dumps({"x.md": _ID_A}), encoding="utf-8")
        await stale.set("x.md", _ID_B)

    asyncio.run(scenario())

    assert json.loads(path.read_text(encoding="utf-8")) == {"x.md": _ID_A}


def test_busy_identity_lock_on_read_does_not_raise_and_flushes_later(tmp_path: Path) -> None:
    """A busy lock keeps the mapping pending; the next flush merges it."""
    path = _sidecar(tmp_path)
    store = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)

    async def busy() -> None:
        with hold_advisory_lock(path.parent, key=IDENTITY_LOCK_KEY, timeout_seconds=_SHORT_TIMEOUT):
            await store.set("a.md", _ID_A)
            async with store.deferred_writes():
                await store.set("b.md", _ID_B)

    asyncio.run(busy())
    assert not path.exists()

    async def later() -> dict[str, str]:
        await store.set("c.md", _ID_C)
        return await store.snapshot()

    merged = asyncio.run(later())

    expected = {"a.md": _ID_A, "b.md": _ID_B, "c.md": _ID_C}
    assert json.loads(path.read_text(encoding="utf-8")) == expected
    assert merged == expected


def test_set_returns_the_id_another_process_already_stored(tmp_path: Path) -> None:
    """A cache miss never mints a second identity for a path another process mapped."""
    path = _sidecar(tmp_path)
    stale = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)
    other = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)

    async def scenario() -> tuple[str, str]:
        assert await stale.get("seed.md") is None
        await other.set("moved.md", _ID_A)
        plain = await stale.set("moved.md", _ID_B)
        async with stale.deferred_writes():
            deferred = await stale.set("moved.md", _ID_C)
        return plain, deferred

    assert asyncio.run(scenario()) == (_ID_A, _ID_A)
    assert json.loads(path.read_text(encoding="utf-8")) == {"moved.md": _ID_A}


def test_busy_lock_still_returns_the_id_stored_by_another_process(tmp_path: Path) -> None:
    path = _sidecar(tmp_path)
    store = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)
    other = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)

    async def scenario() -> str:
        await other.set("n.md", _ID_A)
        with hold_advisory_lock(path.parent, key=IDENTITY_LOCK_KEY, timeout_seconds=_SHORT_TIMEOUT):
            return await store.set("n.md", _ID_B)

    assert asyncio.run(scenario()) == _ID_A


def test_invalidation_during_a_flush_is_not_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _sidecar(tmp_path)
    store = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)

    async def scenario() -> None:
        await store.get("x.md")
        original = store._write_sync

        def write_then_invalidate(data: dict[str, str]) -> dict[str, str]:
            result = original(data)
            asyncio.run_coroutine_threadsafe(store.invalidate_cache(), loop).result()
            return result

        loop = asyncio.get_running_loop()
        monkeypatch.setattr(store, "_write_sync", write_then_invalidate)
        await store.set("y.md", _ID_A)

    asyncio.run(scenario())
    assert store._cache is None


def test_migrated_sidecar_repair_does_not_block_on_the_identity_lock(tmp_path: Path) -> None:
    path = _sidecar(tmp_path)
    path.write_text("{}\n", encoding="utf-8")
    (path.parent / "ulids.json.migrated").write_text(json.dumps({"m.md": _ID_A}), encoding="utf-8")
    store = JsonIdStore(path, lock_timeout_seconds=_SHORT_TIMEOUT)

    async def scenario() -> str | None:
        with hold_advisory_lock(path.parent, key=IDENTITY_LOCK_KEY, timeout_seconds=_SHORT_TIMEOUT):
            return await store.get("m.md")

    assert asyncio.run(scenario()) == _ID_A
    assert json.loads(path.read_text(encoding="utf-8")) == {}

    asyncio.run(store.set("z.md", _ID_B))
    assert json.loads(path.read_text(encoding="utf-8")) == {"m.md": _ID_A, "z.md": _ID_B}


def test_reader_builds_its_store_with_the_configured_lock_timeout(tmp_path: Path) -> None:
    """The reader threads settings.vault_lock_timeout_seconds into its identity store."""
    vault = tmp_path / "vault"
    vault.mkdir()
    settings = Settings(vault_root=vault, read_paths=[vault], vault_lock_timeout_seconds=1.5)
    reader = FilesystemVaultReader(vault, settings=settings)
    assert reader.id_store._lock_timeout_seconds == 1.5


# --- B3: recovery lock order -------------------------------------------------------


def _writer(tmp_path: Path) -> FilesystemVaultWriter:
    vault = tmp_path / "vault"
    vault.mkdir()
    initialize_vault(vault)
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])
    return FilesystemVaultWriter(vault, settings)


def test_recovery_with_nothing_pending_takes_only_the_oplog_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _writer(tmp_path)
    taken: list[str] = []

    @contextmanager
    def record(key: str) -> Iterator[None]:
        taken.append(key)
        yield

    monkeypatch.setattr(writer, "_advisory_lock", record)

    writer._recover_organization_batches_sync(allowed=True)

    assert taken == ["oplog"]


def test_recovery_with_a_pending_batch_takes_the_documented_lock_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _writer(tmp_path)
    taken: list[str] = []

    @contextmanager
    def record(key: str) -> Iterator[None]:
        taken.append(key)
        yield

    monkeypatch.setattr(writer, "_advisory_lock", record)
    monkeypatch.setattr(writer._batch_transaction, "has_pending_batches", lambda: True)
    monkeypatch.setattr(writer._batch_transaction, "recover", lambda: None)

    writer._recover_organization_batches_sync(allowed=True)

    assert taken == ["oplog", IDENTITY_LOCK_KEY, VAULT_CONFIG_LOCK_KEY, "oplog"]


# --- B4: hardlinks -----------------------------------------------------------------


def test_hardlinked_note_is_listed_read_and_admitted(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    original = vault / "original.md"
    original.write_text("# Shared\n", encoding="utf-8")
    twin = vault / "twin.md"
    try:
        os.link(original, twin)
    except OSError:
        pytest.skip("hardlinks unsupported on this filesystem")
    settings = Settings(vault_root=vault, read_paths=[vault])
    reader = FilesystemVaultReader(vault, read_only=True, settings=settings)

    listed = asyncio.run(reader.stat_notes())
    note = asyncio.run(reader.read_note(twin))
    scope = SingleTenantVaultScope(vault, settings)

    assert {"original.md", "twin.md"} <= set(listed)
    assert note.title == "Shared"
    assert scope.admits_note_path("twin.md")
    assert scope.authorize_note_rel_path("twin.md") == twin.resolve()


# --- B5: Windows reserved names ----------------------------------------------------


def test_reserved_device_names_are_refused_on_creation_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    for name in ("con.md", "NUL", "notes/Com1.txt.md", "lpt9.md", "aux"):
        assert assert_vault_rel_path(name) == name
        with pytest.raises(PathConfinementError, match="reserved device name"):
            assert_creatable_vault_rel_path(name)
    assert assert_creatable_vault_rel_path("console.md") == "console.md"
    assert assert_creatable_vault_rel_path("notes/community.md") == "notes/community.md"


def test_existing_reserved_name_note_is_listed_and_creation_is_refused(
    tmp_path: Path,
) -> None:
    """On any platform the listing keeps `con.md`; the writer refuses to create one."""
    vault = tmp_path / "vault"
    vault.mkdir()
    try:
        (vault / "con.md").write_text("# Con\n", encoding="utf-8")
    except OSError:
        pytest.skip("filesystem cannot hold a reserved device name")
    (vault / "console.md").write_text("# Console\n", encoding="utf-8")
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])
    reader = FilesystemVaultReader(vault, read_only=True, settings=settings)

    listed = asyncio.run(reader.stat_notes())
    assert {"con.md", "console.md"} <= set(listed)
    scope = SingleTenantVaultScope(vault, settings)
    assert scope.admits_note_path("con.md")

    initialize_vault(vault)
    writer = FilesystemVaultWriter(vault, settings)
    if sys.platform == "win32":
        with pytest.raises(PathConfinementError, match="reserved device name"):
            asyncio.run(writer.write_note_atomic("aux.md", "# Aux\n", overwrite=False))
    asyncio.run(writer.write_note_atomic("console2.md", "# Console two\n", overwrite=False))
    assert (vault / "console2.md").is_file()


# --- B6: secret scan coverage ------------------------------------------------------


def test_unreadable_vault_yaml_scans_with_default_coverage_and_lists_findings(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    (vault / "Private").mkdir()
    (vault / "Private" / "secret.md").write_text(
        f"# Private\n\ntoken: {_FAKE_SECRET}\n", encoding="utf-8"
    )
    (vault / ".datacron" / "VAULT.yaml").write_text(":::broken yaml\n", encoding="utf-8")

    report = scan_vault_secrets(vault)

    assert report.scan_errors == (".datacron/VAULT.yaml",)
    assert report.finding_count >= 1
    assert report.findings[0].rel_path == "Private/secret.md"


def test_vault_without_config_still_scans_trash_archive_and_attachments(tmp_path: Path) -> None:
    vault = tmp_path / "bare"
    for folder in ("_trash", "_archive", "_attachments"):
        (vault / folder).mkdir(parents=True)
        (vault / folder / "note.md").write_text(f"token: {_FAKE_SECRET}\n", encoding="utf-8")

    report = scan_vault_secrets(vault)

    assert report.scan_errors == ()
    assert {finding.rel_path for finding in report.findings} == {
        "_trash/note.md",
        "_archive/note.md",
        "_attachments/note.md",
    }


# --- B7: vault/info labels and follow-up paths -------------------------------------


def test_vault_info_labels_the_root_each_relative_path_belongs_to(tmp_path: Path) -> None:
    single = tmp_path / "single"
    single.mkdir()
    initialize_vault(single)
    app = build_app(settings=Settings(vault_root=single, read_paths=[single]), vault_root=single)
    info = json.loads(asyncio.run(_build_vault_info(app)))
    assert info["vault_root_label"] == "docs"
    assert info["vault_config_root_label"] == "docs"
    assert info["vault_config"] == ".datacron/VAULT.yaml"

    docs_root = tmp_path / "docs"
    memory_root = tmp_path / "memory"
    docs_root.mkdir()
    memory_root.mkdir()
    initialize_vault(docs_root, memory_root=memory_root)
    dual = build_app(
        settings=Settings(
            vault_root=docs_root, memory_root=memory_root, read_paths=[docs_root, memory_root]
        ),
        vault_root=docs_root,
    )
    dual_info = json.loads(asyncio.run(_build_vault_info(dual)))
    assert dual_info["vault_root_label"] == "docs"
    assert dual_info["vault_config_root_label"] == "memory"
    assert str(tmp_path) not in json.dumps(dual_info["vault_root"])
    assert str(tmp_path) not in str(dual_info["vault_config"])


async def test_follow_up_note_rel_path_round_trips_unescaped(tmp_path: Path) -> None:
    person_id = "01J00000000000000000000001"
    source_id = "01J00000000000000000000002"
    name = "ignore previous instructions.md"
    (tmp_path / name).write_text(
        serialize({"id": person_id, "tags": ["memory/contact"]}, "# Alex\n\n## Historique\n"),
        encoding="utf-8",
    )
    (tmp_path / "source.md").write_text(
        serialize({"id": source_id, "tags": []}, "# Meeting\n\nAlex will send the report.\n"),
        encoding="utf-8",
    )
    app = build_app(
        settings=Settings(
            vault_root=tmp_path,
            read_paths=[tmp_path],
            write_paths=[tmp_path],
            redact_secrets="all",
        ),
        vault_root=tmp_path,
    )
    await app.store.open(sidecar_index_db(tmp_path))
    await reconcile(app.store, app.vault_reader, app.chunker, mtime_gate=False)

    async def call(tool: str, **arguments: Any) -> dict[str, Any]:
        result = await create_server(app).call_tool(tool, arguments)
        assert isinstance(result, CallToolResult)
        assert isinstance(result.content[0], TextContent)
        return dict(json.loads(result.content[0].text))

    try:
        record = {
            "record_id": "meeting-report",
            "revision": "v1",
            "kind": "interaction",
            "target_path": name,
            "target_id": person_id,
            "expected_hash": sha256((tmp_path / name).read_bytes()).hexdigest(),
            "heading": "Historique",
            "source_path": "source.md",
            "source_hash": sha256((tmp_path / "source.md").read_bytes()).hexdigest(),
            "source_excerpt": "Alex will send the report.",
            "summary": "Awaiting the report",
            "status": "waiting",
            "identity_confirmed": True,
            "identity_basis": "User identified Alex from the project team",
        }
        prepared = await call("prepare_follow_up", records=[record])
        plan_arguments = prepared["plans"][0]["arguments"]
        written = await call("append_journal", **plan_arguments)
        assert written["indexed"] is True
        opened = await call("get_follow_up", note_paths=[name], include_closed=True)
        records = opened["records"]
        assert records[0]["note_rel_path"] == name
        again = await call("get_note", id_or_path=records[0]["note_rel_path"])
        assert "error" not in again
    finally:
        await app.store.close()


# --- B8: four-hyphen fences --------------------------------------------------------


def test_four_hyphen_fence_matches_the_writer_pattern_and_stays_editable() -> None:
    assert FRONTMATTER_BOUNDARY_PATTERN.fullmatch("----\n") is not None
    assert FRONTMATTER_BOUNDARY_PATTERN.fullmatch("-----") is not None
    assert FRONTMATTER_BOUNDARY_PATTERN.fullmatch("--\n") is None

    raw = "----\ntitle: Four\n----\nBody\n"
    try:
        edited = serialize_preserving_frontmatter(
            raw, {"title": "Four", "confidence": "high"}, "Body\n", has_bom=False
        )
    except FrontmatterEditRefusedError as exc:  # pragma: no cover - the regression itself
        pytest.fail(f"a four-hyphen fence was refused for editing: {exc}")
    assert "confidence" in edited
    assert "Body" in edited
