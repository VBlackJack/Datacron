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
"""A file or index that cannot be used ends in one sentence, never in a traceback."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from datacron import cli
from datacron.core.paths import sidecar_index_db
from datacron.i18n import t
from datacron.indexing import fts5_store

_PASTED = "hunter2-do-not-show"
_LIBRARY = ["library", "split", "--source", "a.md"]


def _invoke(*arguments: str | Path) -> Result:
    return CliRunner().invoke(cli.app, [str(argument) for argument in arguments])


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    result = _invoke("init", vault)
    assert result.exit_code == 0, result.output
    (vault / "a.md").write_text("# A\n", encoding="utf-8")
    return vault


def _assert_one_sentence(result: Result, *, code: int) -> None:
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == code, result.output
    assert "Traceback" not in result.output
    assert _PASTED not in result.output


def _commands(tmp_path: Path, vault: Path) -> Iterator[tuple[list[str | Path], int]]:
    options = tmp_path / "options.json"
    options.write_text("{}", encoding="utf-8")
    yield ["status", "--vault", vault], 2
    yield ["index", "--vault", vault], 2
    yield ["graph-health", "--vault", vault], 2
    yield ["graph-health", "--vault", vault, "--json"], 2
    yield ["compact-memory", "--vault", vault, "--apply"], 2
    yield ["reorganize", "--vault", vault, "--dry-run"], 2
    yield ["mcp", "serve", "--vault", vault], 2
    yield ["migrate-memory", "--vault", vault, "--memory-vault", tmp_path / "memory"], 1
    yield [*_LIBRARY, "--options", options, "--vault", vault], 2
    yield ["library", "audit", "--options", options, "--vault", vault], 2


@pytest.mark.parametrize("bad", [f'key: "{_PASTED}\n', f"vault_id: [{_PASTED}]\n"])
@pytest.mark.parametrize("position", range(10))
def test_a_malformed_vault_yaml_is_named_without_its_content(
    tmp_path: Path, position: int, bad: str
) -> None:
    vault = _vault(tmp_path)
    arguments, code = list(_commands(tmp_path, vault))[position]
    (vault / ".datacron" / "VAULT.yaml").write_text(bad, encoding="utf-8")

    result = _invoke(*arguments)

    _assert_one_sentence(result, code=code)
    assert "VAULT.yaml" in result.stderr
    if "serve" in arguments:
        assert result.stdout == ""


@pytest.mark.parametrize("position", [0, 1, 2, 4, 5, 8])
def test_a_refused_vault_yaml_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, position: int
) -> None:
    vault = _vault(tmp_path)
    arguments, code = list(_commands(tmp_path, vault))[position]

    def refuse(_path: Path) -> None:
        raise PermissionError(13, "Access is denied", str(_path))

    monkeypatch.setattr(cli, "load_vault_config", refuse)

    result = _invoke(*arguments)

    _assert_one_sentence(result, code=code)
    assert "VAULT.yaml" in result.stderr
    assert "Access is denied" in result.stderr


@pytest.mark.parametrize("command", ["status", "stats", "scan-secrets", "check"])
def test_a_refused_stat_of_a_note_names_the_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    vault = _vault(tmp_path)
    (vault / "locked.md").write_text("# Locked\n", encoding="utf-8")
    real_stat = Path.stat

    def stat(self: Path, *, follow_symlinks: bool = True) -> object:
        # Only the stat that dates the note: the walk has its own look at the file.
        if self.name == "locked.md" and follow_symlinks:
            raise PermissionError(13, "Access is denied", str(self))
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", stat)

    result = _invoke(command, "--vault", vault)

    _assert_one_sentence(result, code=1)
    assert "locked.md" in result.stderr
    assert "Access is denied" in result.stderr


def _sqlite_error(code: int) -> sqlite3.OperationalError:
    error = sqlite3.OperationalError("database or disk is full")
    error.sqlite_errorcode = code
    return error


def _eval_arguments(tmp_path: Path, vault: Path) -> list[str | Path]:
    questions = tmp_path / "questions.yaml"
    questions.write_text("[]\n", encoding="utf-8")
    return ["eval", "--questions", questions, "--vault", vault]


@pytest.mark.parametrize("command", ["scrub", "eval"])
@pytest.mark.parametrize(
    ("code", "key"),
    [
        (sqlite3.SQLITE_BUSY, "cli.index.busy"),
        (sqlite3.SQLITE_CORRUPT, "cli.index.damaged"),
        (sqlite3.SQLITE_FULL, "cli.index.unavailable"),
    ],
)
def test_scrub_and_eval_explain_an_index_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, code: int, key: str
) -> None:
    vault = _vault(tmp_path)
    assert _invoke("index", "--vault", vault).exit_code == 0
    assert sidecar_index_db(vault).exists()

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise _sqlite_error(code)

    monkeypatch.setattr(fts5_store.SQLiteFTS5Store, "open", fail)
    monkeypatch.setattr("datacron.eval.harness.load_eval_questions", lambda *_a, **_k: [])
    arguments = (
        ["scrub", "--vault", vault] if command == "scrub" else _eval_arguments(tmp_path, vault)
    )

    result = _invoke(*arguments)

    _assert_one_sentence(result, code=1)
    assert t(key, detail="database or disk is full") in result.stderr
    if key != "cli.index.damaged":
        assert "reindex" not in result.stderr


def test_eval_json_keeps_the_index_failure_in_english(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    assert _invoke("index", "--vault", vault).exit_code == 0

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise _sqlite_error(sqlite3.SQLITE_BUSY)

    monkeypatch.setattr(fts5_store.SQLiteFTS5Store, "open", fail)
    monkeypatch.setattr("datacron.eval.harness.load_eval_questions", lambda *_a, **_k: [])
    monkeypatch.setenv("DATACRON_LANG", "fr")

    result = _invoke(*_eval_arguments(tmp_path, vault), "--json")

    _assert_one_sentence(result, code=1)
    assert t("cli.index.busy", locale="en") in result.stderr


@pytest.mark.parametrize("command", ["index", "reindex"])
@pytest.mark.parametrize(
    "failure",
    [_sqlite_error(sqlite3.SQLITE_FULL), PermissionError(13, "database or disk is full")],
)
def test_index_and_reindex_explain_a_refusal_without_naming_a_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, failure: Exception
) -> None:
    vault = _vault(tmp_path)

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise failure

    monkeypatch.setattr(cli, "_run_index", fail)

    result = _invoke(command, "--vault", vault)

    _assert_one_sentence(result, code=1)
    # The system reason alone for a refused file: never the errno or the raw exception.
    detail = failure.strerror if isinstance(failure, OSError) else failure
    assert t("cli.index.unavailable", detail=detail) in result.stderr
    assert "reindex" not in result.stderr


def test_the_scan_secrets_json_stays_usable_for_a_readable_vault(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    result = _invoke("scan-secrets", "--vault", vault, "--format", "json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["scanned_notes"] == 1


@pytest.mark.parametrize("command", ["index", "reindex"])
def test_index_does_not_blame_itself_for_a_refused_identity_file(
    tmp_path: Path, command: str
) -> None:
    vault = _vault(tmp_path)
    sidecar = vault / ".datacron" / "ulids.json"
    sidecar.unlink(missing_ok=True)
    # A folder where the file should be is refused by the system on every platform.
    sidecar.mkdir()

    result = _invoke(command, "--vault", vault)

    _assert_one_sentence(result, code=1)
    assert t("cli.index.identity_damaged", detail="").strip() in result.stderr
    assert ".datacron/ulids.json" in result.stderr
    assert "Errno" not in result.stderr
    assert tmp_path.name not in result.stderr


@pytest.mark.parametrize("command", ["index", "reindex"])
def test_index_names_the_note_the_system_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    vault = _vault(tmp_path)

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "Access is denied", str(vault / "locked.md"))

    monkeypatch.setattr(cli, "_run_index", fail)

    result = _invoke(command, "--vault", vault)

    _assert_one_sentence(result, code=1)
    expected = t("cli.config.not_loadable", path=vault / "locked.md", detail="Access is denied")
    assert expected in result.stderr


@pytest.mark.parametrize("command", ["index", "reindex"])
def test_index_gives_the_system_reason_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    vault = _vault(tmp_path)

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "Access is denied", str(vault / "index.db"))

    monkeypatch.setattr(cli, "_run_index", fail)

    result = _invoke(command, "--vault", vault)

    _assert_one_sentence(result, code=1)
    assert t("cli.index.unavailable", detail="Access is denied") in result.stderr
    assert "Errno" not in result.stderr


def test_migrate_memory_names_a_vault_yaml_that_is_not_utf8(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / ".datacron" / "VAULT.yaml").write_bytes("# caf\u00e9\n".encode("cp1252"))

    result = _invoke("migrate-memory", "--vault", vault, "--memory-vault", tmp_path / "memory")

    _assert_one_sentence(result, code=1)
    assert "VAULT.yaml" in result.stderr
    assert not (tmp_path / "memory").exists()


@pytest.mark.parametrize("bad", [f'key: "{_PASTED}\n', f"vault_id: [{_PASTED}]\n"])
@pytest.mark.parametrize("command", ["scrub", "scrub-init"])
def test_scrub_reports_a_malformed_vault_yaml_as_an_operational_failure(
    tmp_path: Path, command: str, bad: str
) -> None:
    vault = _vault(tmp_path)
    (vault / ".datacron" / "VAULT.yaml").write_text(bad, encoding="utf-8")

    result = _invoke(command, "--vault", vault)

    # 2 means "anomalies found" for the scrubber, so a scheduled job must not get it here.
    _assert_one_sentence(result, code=1)
    assert "VAULT.yaml" in result.stderr
