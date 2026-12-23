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
"""A damaged search index is repaired by a rebuild, and every command names it."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from datacron import cli, doctor, setup_wizard
from datacron.core.config import Settings, VaultConfig
from datacron.core.paths import sidecar_index_db
from datacron.i18n import t
from datacron.indexing import fts5_store
from datacron.indexing.fts5_store import is_index_damaged
from datacron.indexing.rebuild import IndexRebuildError, rebuild_index_atomic
from datacron.mcp import server as server_module
from datacron.mcp.server import build_app, create_server

_PAGE = 4096
_DAMAGE_OFFSET = 8192
_NOTES = 40
_NOISE = bytes(range(256)) * (_PAGE // 256)


def _settings(vault: Path) -> Settings:
    return Settings(read_paths=[vault], write_paths=[vault], vault_root=vault)


def _rebuild(vault: Path) -> int:
    stats = asyncio.run(rebuild_index_atomic(vault, _settings(vault), VaultConfig()))
    return stats["generation"]


def _indexed_vault(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    result = CliRunner().invoke(cli.app, ["init", str(vault)])
    assert result.exit_code == 0, result.output
    for number in range(_NOTES):
        (vault / f"note-{number:02d}.md").write_text(
            f"# Note {number}\n\n" + f"supervision passage {number} " * 40, encoding="utf-8"
        )
    _rebuild(vault)
    return vault, sidecar_index_db(vault)


def _random_bytes(db_path: Path) -> None:
    db_path.write_bytes(_NOISE * 4)


def _truncated(db_path: Path) -> None:
    db_path.write_bytes(db_path.read_bytes()[: db_path.stat().st_size // 2])


def _altered_page(db_path: Path) -> None:
    payload = bytearray(db_path.read_bytes())
    payload[_DAMAGE_OFFSET : _DAMAGE_OFFSET + _PAGE] = _NOISE
    db_path.write_bytes(bytes(payload))


def _empty(db_path: Path) -> None:
    db_path.write_bytes(b"")


def _generation(value: str) -> Callable[[Path], None]:
    def damage(db_path: Path) -> None:
        connection = sqlite3.connect(db_path)
        try:
            update = "UPDATE index_meta SET value = ? WHERE key = 'generation';"
            connection.execute(update, (value,))
            connection.commit()
        finally:
            connection.close()

    return damage


def _others(vault: Path, db_path: Path) -> dict[Path, bytes]:
    return {
        path: path.read_bytes()
        for path in vault.rglob("*")
        if path.is_file() and path != db_path and path.suffix != ".lock"
    }


def _integrity(db_path: Path) -> str:
    connection = sqlite3.connect(db_path)
    try:
        return str(connection.execute("PRAGMA integrity_check;").fetchone()[0])
    finally:
        connection.close()


@pytest.mark.parametrize(
    "damage",
    [_random_bytes, _truncated, _altered_page, _empty, _generation("7x"), _generation("-4")],
    ids=["random", "truncated", "altered-page", "empty", "generation-text", "generation-negative"],
)
def test_a_rebuild_repairs_a_damaged_index_and_changes_nothing_else(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    vault, db_path = _indexed_vault(tmp_path)
    damage(db_path)
    before = _others(vault, db_path)

    generation = _rebuild(vault)

    assert generation >= 1
    assert _integrity(db_path) == "ok"
    assert _others(vault, db_path) == before
    assert not list(db_path.parent.glob("*.rebuild"))


@pytest.mark.parametrize("damage", [_random_bytes, _generation("7x"), _generation("-4")])
def test_an_unreadable_generation_starts_again_at_one(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    vault, db_path = _indexed_vault(tmp_path)
    damage(db_path)

    assert _rebuild(vault) == 1


def _sqlite_error(kind: type[sqlite3.Error], code: int | None) -> sqlite3.Error:
    error = kind("boom")
    if code is not None:
        error.sqlite_errorcode = code
    return error


def test_only_corrupt_and_not_a_database_count_as_damage() -> None:
    for code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT | 1 << 8):
        assert is_index_damaged(_sqlite_error(sqlite3.DatabaseError, code))
    for other in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_CANTOPEN, None):
        assert not is_index_damaged(_sqlite_error(sqlite3.OperationalError, other))
    assert not is_index_damaged(ValueError("boom"))


def _invoke(*arguments: str | Path) -> Result:
    return CliRunner().invoke(cli.app, [str(argument) for argument in arguments])


@pytest.mark.parametrize("damage", [_random_bytes, _altered_page])
def test_index_names_the_rebuild_on_a_damaged_file(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    vault, db_path = _indexed_vault(tmp_path)
    damage(db_path)
    # A note to write makes the update reach the damaged pages.
    for number in range(_NOTES):
        (vault / f"note-{number:02d}.md").write_text(f"# Changed {number}\n", encoding="utf-8")

    result = _invoke("index", "--vault", vault)

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert t("cli.index.damaged") in result.stderr
    assert "datacron reindex --vault" in result.stderr

    repaired = _invoke("reindex", "--vault", vault)

    assert repaired.exit_code == 0, repaired.output
    assert _integrity(db_path) == "ok"


def test_a_rebuild_that_fails_is_said_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, _db_path = _indexed_vault(tmp_path)

    async def refuse(*_args: object, **_kwargs: object) -> None:
        raise IndexRebuildError("the index is held open")

    monkeypatch.setattr("datacron.indexing.rebuild.rebuild_index_atomic", refuse)

    result = _invoke("reindex", "--vault", vault)

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert t("cli.reindex.failed", detail="the index is held open") in result.stderr


@pytest.mark.parametrize(
    ("damage", "label", "command"),
    [
        (_empty, "cli.status.index_empty", "datacron index --vault"),
        (_generation("7x"), "cli.status.index_corrupt", "datacron reindex --vault"),
    ],
)
def test_status_says_what_an_unusable_index_needs(
    tmp_path: Path, damage: Callable[[Path], None], label: str, command: str
) -> None:
    vault, db_path = _indexed_vault(tmp_path)
    damage(db_path)

    result = _invoke("status", "--vault", vault)

    assert result.exit_code == 0, result.output
    assert t(label) in result.output
    assert command in result.output


def test_setup_names_the_rebuild_when_the_index_is_damaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def damaged(*_args: object, **_kwargs: object) -> int:
        raise _sqlite_error(sqlite3.DatabaseError, sqlite3.SQLITE_NOTADB)

    monkeypatch.setattr(setup_wizard, "_build_index", damaged)
    vault = tmp_path / "vault"
    vault.mkdir()

    result = _invoke("setup", "--vault", vault, "--client", "none", "--yes")

    assert t("cli.setup.summary_index_damaged") in result.output
    assert t("cli.setup.summary_index_action") not in result.output
    assert "datacron reindex --vault" in result.output


@pytest.mark.asyncio
async def test_a_server_logs_the_damage_and_fails_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    db_path = sidecar_index_db(vault)
    db_path.parent.mkdir(parents=True)
    _random_bytes(db_path)
    app = build_app(settings=_settings(vault), vault_root=vault)
    errors: list[str] = []

    def record(message: str, *args: object, **_kwargs: object) -> None:
        errors.append(message % args)

    monkeypatch.setattr(server_module._LOGGER, "error", record)
    lifespan = create_server(app).settings.lifespan
    assert lifespan is not None

    with pytest.raises(sqlite3.DatabaseError):
        async with lifespan(create_server(app)):
            pass

    assert len(errors) == 1
    assert "datacron reindex" in errors[0]


def _noise_on_table(db_path: Path, table: str) -> None:
    """Overwrite the first page of one table, away from the notes the check counts."""
    connection = sqlite3.connect(db_path)
    try:
        query = "SELECT rootpage FROM sqlite_master WHERE name = ?;"
        page = int(connection.execute(query, (table,)).fetchone()[0])
    finally:
        connection.close()
    payload = bytearray(db_path.read_bytes())
    payload[(page - 1) * _PAGE : page * _PAGE] = _NOISE
    db_path.write_bytes(bytes(payload))


def _index_check(vault: Path) -> doctor.DoctorCheck:
    return asyncio.run(doctor._check_search_index(vault, _settings(vault)))


@pytest.mark.parametrize("per_table", [True, False])
def test_doctor_sees_damage_that_counting_the_notes_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, per_table: bool
) -> None:
    vault, db_path = _indexed_vault(tmp_path)
    if not per_table:
        monkeypatch.setattr(doctor, "_QUICK_CHECK_TABLE_VERSION", (999, 0, 0))
    assert _index_check(vault).status == "ok"
    _noise_on_table(db_path, "chunk_lookup")

    check = _index_check(vault)

    assert check.status == "error"
    assert check.remediation == t("doctor_check.index_invalid_fix")


def test_doctor_calls_a_locked_index_busy_and_names_no_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, db_path = _indexed_vault(tmp_path)
    monkeypatch.setattr(fts5_store, "DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS", 0.1)
    holder = sqlite3.connect(db_path)
    try:
        holder.execute("BEGIN EXCLUSIVE;")
        check = _index_check(vault)
    finally:
        holder.close()

    assert check.status == "warn"
    assert check.summary == t("doctor_check.index_busy_summary")
    assert "reindex" not in f"{check.summary} {check.remediation}"
