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
"""A damaged index ends in one sentence, and never hides what an archiving did."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner, Result

from datacron import cli, memory_compaction
from datacron.companion.api import run_companion_compaction
from datacron.core.config import reset_settings_cache
from datacron.core.paths import sidecar_index_db, sidecar_vault_config
from datacron.i18n import t
from datacron.indexing import fts5_store

from .test_audit_20261221_companion import _profile, _run_page, needs_node

_SERVER_TIMEOUT_SECONDS: Final[int] = 90
_JOURNAL: Final[str] = "_memory/journal/2020-01-10.md"
_DIGEST: Final[str] = "_memory/archive/journal-2020-01.md"
_SERVE: Final[str] = "from datacron.cli import app; app()"
_ENTRY: Final[str] = "from datacron.cli import mcp_entry; mcp_entry()"


def _invoke(*arguments: str | Path) -> Result:
    return CliRunner().invoke(cli.app, [str(argument) for argument in arguments])


def _indexed_vault(tmp_path: Path) -> Path:
    """A vault with one old journal note and a search index."""
    vault = tmp_path / "vault"
    assert _invoke("init", vault).exit_code == 0
    journal = vault / _JOURNAL
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("---\ntitle: entry\n---\nEntry.\n", encoding="utf-8")
    assert _invoke("index", "--vault", vault).exit_code == 0
    return vault


def _damaged_vault(tmp_path: Path) -> Path:
    """The same, with an index that is not a database."""
    vault = _indexed_vault(tmp_path)
    database = sidecar_index_db(vault)
    for suffix in ("-wal", "-shm"):
        database.with_name(database.name + suffix).unlink(missing_ok=True)
    database.write_bytes(b"not a database at all " * 200)
    return vault


def _fail_the_index_update(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the update that follows the archiving meet damage the writer does not see."""

    async def fail(*_args: object, **_kwargs: object) -> None:
        error = sqlite3.DatabaseError("database disk image is malformed")
        error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        raise error

    monkeypatch.setattr(fts5_store.SQLiteFTS5Store, "open", fail)


def _assert_no_trace(result: Result) -> None:
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("language", ["en", "fr"])
def test_compact_memory_reports_what_it_wrote_before_the_index_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    vault = _indexed_vault(tmp_path)
    _fail_the_index_update(monkeypatch)
    monkeypatch.setenv("DATACRON_LANG", language)

    result = _invoke("compact-memory", vault, "--apply")

    _assert_no_trace(result)
    assert (vault / _DIGEST).is_file()
    assert _DIGEST in result.stdout
    assert t("cli.compact_memory.index_behind", locale=language) in result.stderr
    assert t("cli.index.damaged", locale=language) in result.stderr
    assert "reindex" in result.stderr


def test_compact_memory_json_keeps_the_report_when_the_index_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _indexed_vault(tmp_path)
    _fail_the_index_update(monkeypatch)
    monkeypatch.setenv("DATACRON_LANG", "fr")

    result = _invoke("compact-memory", vault, "--apply", "--json")

    _assert_no_trace(result)
    assert json.loads(result.stdout)["digests_written"] == 1
    assert t("cli.compact_memory.index_behind", locale="en") in result.stderr
    assert t("cli.index.damaged", locale="en") in result.stderr


def test_compact_memory_does_not_claim_a_write_when_sqlite_fails_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _indexed_vault(tmp_path)

    def fail(*_args: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(memory_compaction, "_find_candidates", fail)

    result = _invoke("compact-memory", vault, "--apply")

    _assert_no_trace(result)
    assert not (vault / _DIGEST).exists()
    assert t("cli.index.unavailable", detail="disk I/O error") in result.stderr
    assert t("cli.compact_memory.index_behind") not in result.stderr


@pytest.mark.parametrize("program", ["serve", "entry"])
def test_the_server_refuses_a_damaged_index_in_a_sentence(tmp_path: Path, program: str) -> None:
    vault = _damaged_vault(tmp_path)
    environment = {**os.environ, "DATACRON_LANG": "en", "PYTHONIOENCODING": "utf-8"}
    arguments = [sys.executable, "-c", _SERVE, "mcp", "serve", "--vault", str(vault)]
    if program == "entry":
        environment["DATACRON_VAULT_ROOT"] = str(vault)
        arguments = [sys.executable, "-c", _ENTRY]

    done = subprocess.run(
        arguments,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_SERVER_TIMEOUT_SECONDS,
        check=False,
    )

    assert done.returncode == 1, done.stderr
    assert done.stdout == ""
    assert "Traceback" not in done.stderr
    assert t("cli.index.damaged", locale="en") in done.stderr


def _run_entry(environment: dict[str, str], directory: Path) -> subprocess.CompletedProcess[str]:
    """Run ``datacron-mcp`` as its own process, so its exit code is the real one."""
    return subprocess.run(
        [sys.executable, "-c", _ENTRY],
        cwd=directory,
        env={**environment, "DATACRON_LANG": "en", "PYTHONIOENCODING": "utf-8"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_SERVER_TIMEOUT_SECONDS,
        check=False,
    )


@pytest.mark.parametrize(
    "content",
    ['key: "hunter2-do-not-show\n', "vault_id: [hunter2-do-not-show]\n"],
    ids=["scanner", "schema"],
)
def test_the_server_entry_refuses_a_damaged_vault_yaml_in_a_sentence(
    tmp_path: Path, content: str
) -> None:
    vault = _indexed_vault(tmp_path).resolve()
    config = sidecar_vault_config(vault)
    config.write_text(content, encoding="utf-8")

    done = _run_entry({**os.environ, "DATACRON_VAULT_ROOT": str(vault)}, tmp_path)

    assert done.returncode == 2, done.stderr
    assert done.stdout == ""
    assert "Traceback" not in done.stderr
    assert str(config) in done.stderr
    assert "hunter2-do-not-show" not in done.stderr


def test_the_server_entry_refuses_a_missing_vault_in_a_sentence(tmp_path: Path) -> None:
    environment = {k: v for k, v in os.environ.items() if k != "DATACRON_VAULT_ROOT"}

    done = _run_entry(environment, tmp_path)

    assert done.returncode == 1, done.stderr
    assert done.stdout == ""
    assert "Traceback" not in done.stderr
    assert done.stderr.strip()


def test_the_panel_keeps_the_report_when_the_index_is_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _indexed_vault(tmp_path)
    _fail_the_index_update(monkeypatch)
    profile = _profile(tmp_path, vault_path=str(vault), enable_write=True)
    monkeypatch.setenv("DATACRON_WRITE_PATHS", str(vault / "_memory"))
    reset_settings_cache()

    out = asyncio.run(
        run_companion_compaction({"older_than_days": 30, "dry_run": False}, profile_path=profile)
    )

    assert out["digests_written"] == 1
    assert out["index_behind"] is True


@needs_node
def test_the_page_says_the_index_is_behind_after_an_archiving(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/compact-memory"] = (body) => [200, { dry_run: body.dry_run, older_than_days: 30,
  compacted_count: 1, candidate_journals: [{ rel_path: "j/one.md" }],
  digests_planned: [], skipped_notes: [], index_behind: !body.dry_run }];
APP_STATE.read_only = false;
APP_STATE.profile_write_enabled = true;
byId("inp-compact-days").value = "30";
window.confirm = () => true;
await runAction(null, runCompactionPreview);
await runAction(null, runCompactionApply);
out.warned = byId("status-error").textContent;
out.kept = byId("compact-output").textContent;
""",
    )

    sentence = t("cli.compact_memory.index_behind", locale="en")
    assert out["warned"].endswith(sentence)
    assert sentence in out["kept"]
    assert "index_behind" not in out["kept"]
