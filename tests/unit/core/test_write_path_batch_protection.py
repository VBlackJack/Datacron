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
"""A pending organization batch survives every command, and a scrub a held note."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from datacron import scrubber
from datacron.companion.api import save_vault_config
from datacron.config_contract import (
    EXIT_CAS_CONFLICT,
    ConfigPendingBatchError,
    write_companion_profile_cas,
)
from datacron.core.config import Settings, VaultConfig
from datacron.core.durability import (
    DurabilityStatus,
    WritePolicy,
    read_bytes_with_windows_retry,
)
from datacron.core.scope import SingleTenantVaultScope
from datacron.i18n import t
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.rebuild import rebuild_index_atomic

from .test_batch_transaction import _leave_pending, _move_bundle_with_sidecar, _note
from .test_startup_held_files import _run_cli
from .test_vault_writer import _writer
from .test_write_path_held_handles import _SHARE_NOTHING, _open_handle, windows_only


async def _pending_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "plain.md").write_bytes(b"# Plain\n")
    await _leave_pending(_writer(vault), _move_bundle_with_sidecar(vault))
    return vault


def _protected(vault: Path) -> dict[str, bytes | None]:
    sidecar = vault / ".datacron"
    names = ("ulids.json", "ulids.json.migrated", "VAULT.yaml")
    return {
        name: (sidecar / name).read_bytes() if (sidecar / name).is_file() else None
        for name in names
    }


@pytest.mark.parametrize(
    "command",
    [("index",), ("config", "set", "--values-json", '{"history_retention_days": 11}')],
    ids=["index", "config-set"],
)
async def test_a_command_leaves_a_pending_batch_recoverable(
    tmp_path: Path, command: tuple[str, ...]
) -> None:
    vault = await _pending_vault(tmp_path)
    before = _protected(vault)

    code, output = await _run_cli(vault, tmp_path / "logs", *command, "--vault", str(vault))

    assert _protected(vault) == before, output
    if command[0] == "config":
        assert code != 0, output
    assert await _writer(vault).recover_operations() == 1


async def test_identity_repair_is_refused_while_a_batch_is_pending(tmp_path: Path) -> None:
    vault = await _pending_vault(tmp_path)
    before = _protected(vault)

    code, output = await _run_cli(
        vault,
        tmp_path / "logs",
        "ops",
        "repair-id",
        "--rel-path",
        "plain.md",
        "--action",
        "adopt-index",
        "--expected-hash",
        "0" * 64,
        "--confirm",
        "plain.md",
        "--vault",
        str(vault),
    )

    assert code != 0
    assert "batch" in output.lower() or " lot " in output.lower(), output
    assert _protected(vault) == before


async def test_the_companion_refuses_vault_settings_while_a_batch_is_pending(
    tmp_path: Path,
) -> None:
    vault = await _pending_vault(tmp_path)
    profile = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(vault), "memory_vault_path": "", "enable_write": True},
        path=profile,
        expect_absent=True,
    )
    before = _protected(vault)

    with pytest.raises(ConfigPendingBatchError) as raised:
        await save_vault_config({"values": {"history_retention_days": 11}}, profile_path=profile)

    assert str(raised.value) == t("config_contract.pending_batch", locale="fr")
    assert _protected(vault) == before


@windows_only
async def test_a_scrub_reads_a_briefly_held_note_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / "held.md"
    note.write_bytes(_note("01HQXR7K9YZ8M2N3PQRSTV4WX5", "Held"))
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        scrub_notes_per_second=1_000_000.0,
        scrub_mebibytes_per_second=1_000_000.0,
    )
    await rebuild_index_atomic(vault, settings, VaultConfig())
    store = SQLiteFTS5Store()
    await store.open(vault / ".datacron" / "index" / "datacron.db")
    close = _open_handle(note, _SHARE_NOTHING)
    timers: list[threading.Timer] = []
    read = read_bytes_with_windows_retry

    def release_after_the_first_refusal(path: Path) -> bytes:
        try:
            return read(path)
        except PermissionError:
            if not timers:
                timers.append(threading.Timer(0.05, close))
                timers[0].start()
            raise

    monkeypatch.setattr(scrubber, "read_bytes_with_windows_retry", release_after_the_first_refusal)
    try:
        state = await scrubber.run_integrity_scrub(
            vault,
            settings,
            SingleTenantVaultScope(vault, settings),
            WritePolicy(settings, DurabilityStatus(backend="test", directory_flush_supported=True)),
            store,
        )
    finally:
        await store.close()
        for timer in timers:
            timer.join()

    assert timers
    assert [item for item in state.anomalies if item.source == "note"] == []


async def test_glossary_import_is_refused_without_a_traceback(tmp_path: Path) -> None:
    vault = await _pending_vault(tmp_path)
    source = tmp_path / "terms.csv"
    source.write_text("term,equivalents\nADR,architecture decision record\n", encoding="utf-8")
    before = _protected(vault)

    code, output = await _run_cli(
        vault, tmp_path / "logs", "glossary", "import", str(source), "--vault", str(vault)
    )

    assert code == 1, output
    assert "Traceback" not in output
    assert "ops inspect" in output, output
    assert _protected(vault) == before


@pytest.mark.parametrize(
    "key", ["config_contract.pending_batch", "cli.ops.id_repair_pending_batch"]
)
@pytest.mark.parametrize(
    ("locale", "steps"),
    [
        ("en", ("Write a note or start", "`datacron ops inspect`", "close that program")),
        ("fr", ("Écrivez une note ou démarrez", "`datacron ops inspect`", "fermez ce programme")),
    ],
)
def test_a_pending_batch_refusal_covers_each_way_out(
    key: str, locale: str, steps: tuple[str, str, str]
) -> None:
    message = t(key, locale=locale)

    positions = [message.index(step) for step in steps]

    assert positions == sorted(positions)


async def test_init_force_is_refused_while_a_batch_is_pending(tmp_path: Path) -> None:
    vault = await _pending_vault(tmp_path)
    (vault / ".datacron" / "VAULT.yaml").write_bytes(b"version: kept\n")
    before = _protected(vault)

    code, output = await _run_cli(vault, tmp_path / "logs", "init", str(vault), "--force")

    assert code != 0, output
    assert "Traceback" not in output
    assert "ops inspect" in output, output
    assert _protected(vault) == before


@pytest.mark.parametrize("flag", ["--reset", "--force"])
async def test_setup_deletes_nothing_while_a_batch_is_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    profile = tmp_path / "profile"
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(profile))
    vault = await _pending_vault(tmp_path)
    assert (vault / ".datacron" / "VAULT.yaml").is_file()
    index = vault / ".datacron" / "index"
    index.mkdir(exist_ok=True)
    (index / "kept.db").write_bytes(b"kept")
    before = _protected(vault)

    code, output = await _run_cli(
        vault,
        tmp_path / "logs",
        "setup",
        "--vault",
        str(vault),
        "--client",
        "claude-code",
        "--no-index",
        "--yes",
        flag,
    )

    assert _protected(vault) == before, output
    assert (index / "kept.db").read_bytes() == b"kept"
    assert code == EXIT_CAS_CONFLICT, output
    assert "ops inspect" in output, output
    assert await _writer(vault).recover_operations() == 1
