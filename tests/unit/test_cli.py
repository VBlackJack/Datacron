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
"""Tests for :mod:`datacron.cli`."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import click
import pytest
import yaml
from typer.testing import CliRunner

from datacron import __version__
from datacron.cli import app
from datacron.core.config import (
    DEFAULT_HISTORY_MODE,
    DEFAULT_HISTORY_RETENTION_DAYS,
    reset_settings_cache,
)
from datacron.core.models import Note
from datacron.core.paths import (
    sidecar_dir,
    sidecar_index_db,
    sidecar_index_dir,
    sidecar_vault_config,
)
from datacron.core.vault import (
    ULID_SIDECAR_FILENAME,
    FilesystemVaultReader,
    _normalize_rel_path,
    _walked_rel_path,
)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


async def _create_empty_index(db_path: Path) -> None:
    from datacron.indexing.fts5_store import SQLiteFTS5Store

    store = SQLiteFTS5Store()
    await store.open(db_path)
    await store.close()


@pytest.mark.parametrize(
    "command",
    [
        ("status", "--help"),
        ("index", "--help"),
        ("reindex", "--help"),
        ("scrub-init", "--help"),
        ("scrub", "--help"),
        ("eval", "--help"),
        ("unregister", "--help"),
        ("ops", "inspect", "--help"),
        ("ops", "repair", "--help"),
        ("ops", "inspect-id", "--help"),
        ("ops", "repair-id", "--help"),
        ("mcp", "serve", "--help"),
        ("mcp", "install", "--help"),
    ],
)
def test_vault_option_help_states_the_current_directory_precondition(
    runner: CliRunner,
    command: tuple[str, ...],
) -> None:
    result = runner.invoke(app, list(command), terminal_width=240)

    assert result.exit_code == 0, result.stdout
    rendered = " ".join(click.unstyle(result.stdout).replace("│", " ").split())
    assert (
        "Fallback: DATACRON_VAULT_ROOT, then cwd containing VAULT.yaml under .datacron." in rendered
    )


class TestInit:
    def test_creates_sidecar(self, runner: CliRunner, tmp_path: Path) -> None:
        vault = tmp_path / "my-vault"
        result = runner.invoke(app, ["init", str(vault)])
        assert result.exit_code == 0, result.stdout
        assert sidecar_dir(vault).is_dir()
        assert sidecar_index_dir(vault).is_dir()
        assert sidecar_vault_config(vault).is_file()

        config = yaml.safe_load(sidecar_vault_config(vault).read_text(encoding="utf-8"))
        assert len(config["vault_id"]) == 26
        assert config["encoding"] == "utf-8"
        assert config["line_endings"] == "lf"
        assert config["history_retention_days"] == DEFAULT_HISTORY_RETENTION_DAYS
        assert config["history_mode"] == DEFAULT_HISTORY_MODE
        assert config["folders"]["drafts"] == "_drafts"
        assert config["excluded_folders"] == [
            "_attachments",
            "_trash",
            "_archive",
        ]
        assert config["excluded_files"] == []
        assert config["query_expansion"]["supervision"] == ["monitoring"]

    def test_init_refuses_overwrite_without_force(self, runner: CliRunner, tmp_path: Path) -> None:
        vault = tmp_path / "my-vault"
        first = runner.invoke(app, ["init", str(vault)])
        assert first.exit_code == 0
        original = sidecar_vault_config(vault).read_text(encoding="utf-8")

        second = runner.invoke(app, ["init", str(vault)])
        assert second.exit_code == 0
        assert sidecar_vault_config(vault).read_text(encoding="utf-8") == original

    def test_init_with_force_overwrites(self, runner: CliRunner, tmp_path: Path) -> None:
        vault = tmp_path / "my-vault"
        runner.invoke(app, ["init", str(vault)])
        original = sidecar_vault_config(vault).read_text(encoding="utf-8")
        result = runner.invoke(app, ["init", str(vault), "--force"])
        assert result.exit_code == 0
        assert sidecar_vault_config(vault).read_text(encoding="utf-8") != original


class TestStatus:
    def test_status_uninitialized(self, runner: CliRunner, tmp_path: Path) -> None:
        result = runner.invoke(app, ["status", "--vault", str(tmp_path)])
        assert result.exit_code == 0
        assert "no (run `datacron init`)" in result.stdout
        assert "not built" in result.stdout

    def test_status_after_init(self, runner: CliRunner, tmp_path: Path) -> None:
        vault = tmp_path / "vault"
        runner.invoke(app, ["init", str(vault)])
        # Add a markdown file
        (vault / "hello.md").write_text("# Hello\n", encoding="utf-8")

        result = runner.invoke(app, ["status", "--vault", str(vault)])
        assert result.exit_code == 0, result.stdout
        assert "initialized: yes" in result.stdout
        assert "notes:      1" in result.stdout
        assert "not built" in result.stdout

    def test_status_names_the_regex_backend(
        self,
        runner: CliRunner,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An absent ripgrep must be legible here, not only in a failing query."""
        vault = tmp_path / "vault"
        runner.invoke(app, ["init", str(vault)])

        monkeypatch.setattr(shutil, "which", lambda _name: None)
        absent = runner.invoke(app, ["status", "--vault", str(vault)])
        assert absent.exit_code == 0, absent.stdout
        assert "ripgrep not found" in absent.stdout

        monkeypatch.setattr(shutil, "which", lambda _name: "C:/tools/rg.exe")
        present = runner.invoke(app, ["status", "--vault", str(vault)])
        assert present.exit_code == 0, present.stdout
        assert "ripgrep not found" not in present.stdout

    def test_status_with_empty_index_file_reports_empty(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        vault = tmp_path / "vault"
        runner.invoke(app, ["init", str(vault)])
        (vault / "hello.md").write_text("# Hello\n", encoding="utf-8")
        asyncio.run(_create_empty_index(sidecar_index_db(vault)))

        result = runner.invoke(app, ["status", "--vault", str(vault)])

        assert result.exit_code == 0, result.stdout
        assert "notes:      1" in result.stdout
        assert "index:      empty" in result.stdout
        assert "run `datacron index`" in result.stdout
        assert "built (" not in result.stdout

    def test_status_after_index_reports_counts(self, runner: CliRunner, tmp_vault: Path) -> None:
        indexed = runner.invoke(app, ["index", "--vault", str(tmp_vault)])
        assert indexed.exit_code == 0, indexed.stdout + indexed.stderr

        result = runner.invoke(app, ["status", "--vault", str(tmp_vault)])

        assert result.exit_code == 0, result.stdout
        assert "index:      built (6 notes," in result.stdout
        assert " chunks)" in result.stdout


class TestVersion:
    def test_eager_version_option(self, runner: CliRunner) -> None:
        result = runner.invoke(app, ["--version"])

        assert result.exit_code == 0
        assert result.stdout.strip() == f"datacron {__version__}"


class TestIndex:
    def test_index_builds_fts5_store_on_demo_vault(
        self, runner: CliRunner, tmp_vault: Path
    ) -> None:
        result = runner.invoke(app, ["index", "--vault", str(tmp_vault)])
        assert result.exit_code == 0, result.stdout + result.stderr

        from datacron.core.paths import sidecar_index_db

        db_path = sidecar_index_db(tmp_vault)
        assert db_path.is_file(), "index() must create the FTS5 database"
        # The demo vault has 6 notes; the stdout summary should reflect that.
        assert "indexed 6/6 notes" in result.stdout
        assert "Indexed 6 notes" in result.stdout

    def test_reindex_drops_then_rebuilds(self, runner: CliRunner, tmp_vault: Path) -> None:
        from datacron.core.paths import sidecar_index_db

        db_path = sidecar_index_db(tmp_vault)
        # First build
        first = runner.invoke(app, ["index", "--vault", str(tmp_vault)])
        assert first.exit_code == 0
        first_size = db_path.stat().st_size

        # Touch a marker file to confirm the parent dir survives the rebuild.
        marker = db_path.parent / "marker.txt"
        marker.write_text("kept", encoding="utf-8")

        second = runner.invoke(app, ["reindex", "--vault", str(tmp_vault)])
        assert second.exit_code == 0
        assert "indexed 6/6 notes" in second.stdout
        assert db_path.is_file()
        assert marker.is_file(), "reindex must not touch unrelated files"
        # File size after rebuild should be sane (non-zero, comparable to first build).
        assert db_path.stat().st_size > 0
        # Within an order of magnitude of the first build.
        assert db_path.stat().st_size <= first_size * 4

    def test_index_uses_vault_excluded_folders(self, runner: CliRunner, tmp_vault: Path) -> None:
        from datacron.core.paths import sidecar_index_db, sidecar_vault_config

        initialized = runner.invoke(app, ["init", str(tmp_vault)])
        assert initialized.exit_code == 0, initialized.stdout + initialized.stderr
        config_path = sidecar_vault_config(tmp_vault)
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config["excluded_folders"] = ["custom-trash"]
        config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

        trash = tmp_vault / "custom-trash"
        trash.mkdir()
        (trash / "ignored.md").write_text("# ignored", encoding="utf-8")

        indexed = runner.invoke(app, ["index", "--vault", str(tmp_vault)])
        assert indexed.exit_code == 0, indexed.stdout + indexed.stderr

        with sqlite3.connect(sidecar_index_db(tmp_vault)) as connection:
            rel_paths = {row[0] for row in connection.execute("SELECT rel_path FROM notes")}

        assert "custom-trash/ignored.md" not in rel_paths

    def test_index_uses_vault_excluded_files(self, runner: CliRunner, tmp_vault: Path) -> None:
        from datacron.core.paths import sidecar_index_db, sidecar_vault_config

        initialized = runner.invoke(app, ["init", str(tmp_vault)])
        assert initialized.exit_code == 0, initialized.stdout + initialized.stderr
        config_path = sidecar_vault_config(tmp_vault)
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config["excluded_files"] = ["00_INDEX.md"]
        config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

        (tmp_vault / "00_INDEX.md").write_text("# ignored", encoding="utf-8")
        nested = tmp_vault / "nested-index"
        nested.mkdir()
        (nested / "00_INDEX.md").write_text("# also ignored", encoding="utf-8")
        (nested / "kept.md").write_text("# kept", encoding="utf-8")

        indexed = runner.invoke(app, ["index", "--vault", str(tmp_vault)])
        assert indexed.exit_code == 0, indexed.stdout + indexed.stderr

        with sqlite3.connect(sidecar_index_db(tmp_vault)) as connection:
            rel_paths = {row[0] for row in connection.execute("SELECT rel_path FROM notes")}

        assert "nested-index/kept.md" in rel_paths
        assert "00_INDEX.md" not in rel_paths
        assert "nested-index/00_INDEX.md" not in rel_paths


class TestScrub:
    def test_init_and_complete_scrub(self, runner: CliRunner, tmp_vault: Path) -> None:
        indexed = runner.invoke(app, ["reindex", "--vault", str(tmp_vault)])
        assert indexed.exit_code == 0, indexed.stdout + indexed.stderr

        initialized = runner.invoke(app, ["scrub-init", "--vault", str(tmp_vault)])
        assert initialized.exit_code == 0, initialized.stdout + initialized.stderr
        assert "2 created" in initialized.stdout

        scrubbed = runner.invoke(app, ["scrub", "--vault", str(tmp_vault)])
        assert scrubbed.exit_code == 0, scrubbed.stdout + scrubbed.stderr
        assert "Integrity scrub complete: 6/6 notes, 0 anomalies" in scrubbed.stdout

    def test_scrub_runs_when_write_paths_are_bounded_to_content(
        self,
        runner: CliRunner,
        tmp_vault: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A content write scope must not stop Datacron writing its own state.

        The scrubber authorizes `.datacron/scrubber/` through the content scope, which
        lists note folders only. Under a real `DATACRON_WRITE_PATHS` both commands
        refused before reading a single note, so no bit-rot detection ran at all --
        while `anomalies_count: 0` kept being reported in the same field, and the same
        shape, as a successful measurement. The other scrub tests do not see this: with
        no `DATACRON_WRITE_PATHS` set, the CLI widens the scope to the vault root by
        itself.
        """
        content = tmp_vault / "_memory"
        content.mkdir(exist_ok=True)
        monkeypatch.setenv("DATACRON_VAULT_ROOT", str(tmp_vault))
        monkeypatch.setenv("DATACRON_WRITE_PATHS", str(content))
        reset_settings_cache()

        indexed = runner.invoke(app, ["reindex", "--vault", str(tmp_vault)])
        assert indexed.exit_code == 0, indexed.stdout + indexed.stderr
        initialized = runner.invoke(app, ["scrub-init", "--vault", str(tmp_vault)])
        assert initialized.exit_code == 0, initialized.stdout + initialized.stderr

        scrubbed = runner.invoke(app, ["scrub", "--vault", str(tmp_vault)])

        assert scrubbed.exit_code == 0, scrubbed.stdout + scrubbed.stderr
        assert "Integrity scrub complete" in scrubbed.stdout
        assert (tmp_vault / ".datacron" / "scrubber" / "checkpoint.json").is_file()

    def test_init_refuses_to_overwrite_altered_canary(
        self,
        runner: CliRunner,
        tmp_vault: Path,
    ) -> None:
        first = runner.invoke(app, ["scrub-init", "--vault", str(tmp_vault)])
        assert first.exit_code == 0, first.stdout + first.stderr
        canary = tmp_vault / ".datacron" / "scrubber" / "canaries" / "exact-byte-lf.md"
        canary.write_bytes(b"altered\x00")

        second = runner.invoke(app, ["scrub-init", "--vault", str(tmp_vault)])

        assert second.exit_code == 1
        assert "refusing to overwrite altered integrity canary" in second.stderr
        assert canary.read_bytes() == b"altered\x00"


class TestEval:
    def test_eval_runs_against_existing_index(
        self, runner: CliRunner, tmp_vault: Path, tmp_path: Path
    ) -> None:
        indexed = runner.invoke(app, ["index", "--vault", str(tmp_vault)])
        assert indexed.exit_code == 0, indexed.stdout + indexed.stderr

        questions = tmp_path / "eval-questions.yaml"
        questions.write_text(
            """
- id: q-welcome
  question: welcome
  expected_paths:
    - welcome.md
""".lstrip(),
            encoding="utf-8",
        )

        result = runner.invoke(
            app,
            [
                "eval",
                "--vault",
                str(tmp_vault),
                "--questions",
                str(questions),
            ],
        )

        assert result.exit_code == 0, result.stdout + result.stderr
        assert "Datacron Eval Summary" in result.stdout
        assert "q-welcome" in result.stdout

    def test_eval_requires_existing_index(
        self, runner: CliRunner, tmp_vault: Path, tmp_path: Path
    ) -> None:
        questions = tmp_path / "eval-questions.yaml"
        questions.write_text("[]\n", encoding="utf-8")

        result = runner.invoke(
            app,
            [
                "eval",
                "--vault",
                str(tmp_vault),
                "--questions",
                str(questions),
            ],
        )

        assert result.exit_code == 1
        assert "No index found" in result.stdout

    def test_eval_json_saves_versioned_baseline(
        self, runner: CliRunner, tmp_vault: Path, tmp_path: Path
    ) -> None:
        indexed = runner.invoke(app, ["index", "--vault", str(tmp_vault)])
        assert indexed.exit_code == 0, indexed.stdout + indexed.stderr
        questions = tmp_path / "eval-questions.yaml"
        questions.write_text(
            """
- id: q-welcome
  question: welcome
  expected_paths:
    - welcome.md
""".lstrip(),
            encoding="utf-8",
        )

        result = runner.invoke(
            app,
            [
                "eval",
                "--vault",
                str(tmp_vault),
                "--questions",
                str(questions),
                "--json",
                "--save-baseline",
            ],
        )

        assert result.exit_code == 0, result.stdout + result.stderr
        payload = json.loads(result.stdout)
        assert payload["summary"]["pipeline"] == "tool"
        assert payload["summary"]["transport"] == "impl"
        baseline = tmp_vault / ".datacron" / "eval" / "baseline.json"
        assert payload["baseline_saved_to"] == str(baseline.resolve())
        assert json.loads(baseline.read_text(encoding="utf-8"))["datacron_version"]

    def test_eval_compare_exits_one_on_regression(
        self, runner: CliRunner, tmp_vault: Path, tmp_path: Path
    ) -> None:
        indexed = runner.invoke(app, ["index", "--vault", str(tmp_vault)])
        assert indexed.exit_code == 0, indexed.stdout + indexed.stderr
        questions = tmp_path / "eval-questions.yaml"
        questions.write_text(
            """
- id: q-welcome
  question: welcome
  expected_paths:
    - welcome.md
""".lstrip(),
            encoding="utf-8",
        )
        saved = runner.invoke(
            app,
            [
                "eval",
                "--vault",
                str(tmp_vault),
                "--questions",
                str(questions),
                "--save-baseline",
            ],
        )
        assert saved.exit_code == 0, saved.stdout + saved.stderr
        questions.write_text(
            """
- id: q-regressed
  question: welcome
  expected_paths:
    - absent.md
""".lstrip(),
            encoding="utf-8",
        )

        compared = runner.invoke(
            app,
            [
                "eval",
                "--vault",
                str(tmp_vault),
                "--questions",
                str(questions),
                "--compare",
            ],
        )

        assert compared.exit_code == 1
        assert "Regression check: FAIL" in compared.stdout
        assert "note_recall_at_5" in compared.stdout
        assert "ndcg_at_10" in compared.stdout


class TestMcpInstall:
    def test_install_writes_config_with_explicit_path(
        self, runner: CliRunner, tmp_vault: Path, tmp_path: Path
    ) -> None:
        config_target = tmp_path / "claude_desktop_config.json"
        result = runner.invoke(
            app,
            [
                "mcp",
                "install",
                "--client",
                "claude-desktop",
                "--vault",
                str(tmp_vault),
                "--config-path",
                str(config_target),
            ],
        )
        assert result.exit_code == 0, result.stdout + result.stderr
        assert "Wrote Datacron MCP entry" in result.stdout
        assert config_target.is_file()

        import json

        data = json.loads(config_target.read_text(encoding="utf-8"))
        # CLI does not expose --command, so the installer resolves an absolute
        # path (PATH lookup, then current venv's Scripts/ dir). The exact path
        # depends on the test runner's environment; assert only that it ends
        # with the expected binary name and is absolute.
        command = data["mcpServers"]["datacron"]["command"]
        expected_binary = "datacron-mcp.exe" if sys.platform == "win32" else "datacron-mcp"
        assert Path(command).is_absolute()
        assert Path(command).name == expected_binary
        assert data["mcpServers"]["datacron"]["env"]["DATACRON_VAULT_ROOT"] == str(
            tmp_vault.resolve()
        )

    def test_install_rejects_unknown_client(self, runner: CliRunner, tmp_vault: Path) -> None:
        result = runner.invoke(
            app,
            [
                "mcp",
                "install",
                "--client",
                "cursor",
                "--vault",
                str(tmp_vault),
            ],
        )
        assert result.exit_code == 1
        assert "Unknown client" in result.stderr


class TestMcpServe:
    """`datacron mcp serve` is wired in Sem 2. Spinning the full stdio loop
    requires an MCP client on the other end of the pipe, which lives in the
    integration tests (tests/integration/test_mcp_e2e.py). Here we only
    assert that the dispatcher resolves the vault and would launch the
    server (no vault -> exit 1 with a clear message)."""

    def test_serve_without_vault_fails_clean(self, runner: CliRunner, tmp_path: Path) -> None:
        # tmp_path is empty: no .datacron/VAULT.yaml, no env var, no --vault.
        # The dispatcher must refuse instead of starting the server.
        result = runner.invoke(app, ["mcp", "serve", "--vault", str(tmp_path / "missing")])
        assert result.exit_code != 0
        combined = (result.stdout + result.stderr).lower()
        assert "vault" in combined or "not found" in combined


class TestStatusDoesNotMutateTheIndex:
    """`status` reports the index; reporting must never migrate or lock it."""

    @staticmethod
    def _schema(db_path: Path) -> tuple[list[str], list[str]]:
        connection = sqlite3.connect(db_path)
        try:
            columns = [str(row[1]) for row in connection.execute("PRAGMA table_info(chunks_fts);")]
            tables = sorted(
                str(row[0])
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table';")
            )
        finally:
            connection.close()
        return columns, tables

    def test_status_leaves_an_unmigrated_index_untouched(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        vault = tmp_path / "vault"
        runner.invoke(app, ["init", str(vault)])
        (vault / "hello.md").write_text("# Hello\n", encoding="utf-8")
        db_path = sidecar_index_db(vault)
        asyncio.run(_create_empty_index(db_path))

        # Roll the index back to the shape a release predating the context column wrote.
        connection = sqlite3.connect(db_path)
        try:
            connection.execute("DROP TABLE chunks_fts;")
            connection.execute(
                "CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "chunk_id UNINDEXED, note_id UNINDEXED, note_rel_path UNINDEXED,"
                " header_path UNINDEXED, section_title UNINDEXED, chunk_type UNINDEXED,"
                " content, ordinal UNINDEXED, content_hash UNINDEXED, token_count UNINDEXED,"
                " line_start UNINDEXED, line_end UNINDEXED, wikilinks_out_json UNINDEXED,"
                " lang UNINDEXED, tokenize = 'unicode61 remove_diacritics 2');"
            )
            connection.execute("DROP TABLE note_frontmatter;")
            connection.commit()
        finally:
            connection.close()

        before = self._schema(db_path)
        digest_before = hashlib.sha256(db_path.read_bytes()).hexdigest()

        result = runner.invoke(app, ["status", "--vault", str(vault)])

        assert result.exit_code == 0, result.stdout
        assert "index:      empty" in result.stdout
        assert self._schema(db_path) == before
        assert "context" not in before[0]
        assert hashlib.sha256(db_path.read_bytes()).hexdigest() == digest_before
        assert not db_path.with_name(f"{db_path.name}-wal").exists()

    def test_status_names_a_rebuild_only_for_a_corrupt_index(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The stderr handler binds the stream at configure time, and CliRunner closes its
        # captured stream when the command returns, so a warning drained afterwards by the
        # background listener hits a closed file. That race is a property of the harness,
        # not of the command; this test is about the label the operator reads.
        monkeypatch.setenv("DATACRON_LOG_LEVEL", "ERROR")
        vault = tmp_path / "vault"
        runner.invoke(app, ["init", str(vault)])
        db_path = sidecar_index_db(vault)
        asyncio.run(_create_empty_index(db_path))
        payload = bytearray(db_path.read_bytes())
        payload[4096:20480] = b"\x00" * (20480 - 4096)
        db_path.write_bytes(bytes(payload))

        result = runner.invoke(app, ["status", "--vault", str(vault)])

        assert result.exit_code == 0, result.stdout
        assert "unreadable -- run `datacron reindex`" in result.stdout

    def test_status_does_not_blame_the_index_when_it_cannot_be_opened(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("DATACRON_LOG_LEVEL", "ERROR")
        vault = tmp_path / "vault"
        runner.invoke(app, ["init", str(vault)])
        db_path = sidecar_index_db(vault)
        # A directory at the index path is openable by neither reader nor rebuild, so the
        # remedy must not be `datacron reindex`.
        db_path.mkdir(parents=True, exist_ok=True)

        result = runner.invoke(app, ["status", "--vault", str(vault)])

        assert result.exit_code == 0, result.stdout
        assert "cannot be opened" in result.stdout
        assert "datacron reindex" not in result.stdout


def test_a_walked_relative_path_equals_the_resolved_one(tmp_path: Path) -> None:
    """Computing the relative path must answer exactly what resolving it answered.

    Three sweeps over the vault use this, including the one `reconcile` keys its
    index by. A different spelling there would not look like a bug: the index would
    simply stop recognising notes it already holds and reindex the vault, or worse,
    hold two rows for one file. The shapes below are the ones where a resolve and a
    join can legitimately differ.
    """
    vault = tmp_path / "vault"
    (vault / "notes" / "deep" / "nested").mkdir(parents=True)
    (vault / "notes" / "space in name").mkdir()
    (vault / "UPPER").mkdir()
    candidates = [
        vault / "top.md",
        vault / "notes" / "one.md",
        vault / "notes" / "deep" / "nested" / "two.md",
        vault / "notes" / "space in name" / "three.md",
        vault / "UPPER" / "Four.MD",
        vault / "notes" / "accentue-cle.md",
    ]
    for path in candidates:
        path.write_text("# Note\n", encoding="utf-8")

    resolved_root = vault.expanduser().resolve()
    for path in candidates:
        assert _walked_rel_path(path, resolved_root) == _normalize_rel_path(path, resolved_root)


class TestStatusCountsWithoutReading:
    """`datacron status` prints a number; it must not read the vault to get it."""

    @staticmethod
    def _make_vault(tmp_path: Path, note_count: int) -> Path:
        vault = tmp_path / "vault"
        (vault / "notes").mkdir(parents=True)
        (vault / ".datacron").mkdir(exist_ok=True)
        (vault / ".datacron" / "VAULT.yaml").write_text(
            "vault_id: status-bench\nencoding: utf-8\nline_endings: lf\n", encoding="utf-8"
        )
        for index in range(note_count):
            (vault / "notes" / f"note-{index:03d}.md").write_text(
                f"# Note {index}\n\nbody\n", encoding="utf-8"
            )
        return vault

    def test_status_reads_no_note_and_still_counts_them_all(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The count needs names, not contents.

        Counting through `list_notes` read the bytes of every note, decoded them,
        parsed the YAML, extracted tags and aliases and hashed the file, then threw
        all of it away but the length. On a large vault that turned an operator's
        health check into a full read of the vault.
        """
        vault = self._make_vault(tmp_path, 7)
        reads: list[str] = []
        original_read_note = FilesystemVaultReader.read_note

        async def recording_read_note(self: FilesystemVaultReader, path: Path) -> Note:
            reads.append(path.name)
            return await original_read_note(self, path)

        monkeypatch.setattr(FilesystemVaultReader, "read_note", recording_read_note)

        result = runner.invoke(app, ["status", "--vault", str(vault)])

        assert result.exit_code == 0
        assert "notes:      7" in result.stdout
        assert reads == [], f"status read {len(reads)} notes to print a count"

    def test_status_writes_nothing_to_the_vault(self, runner: CliRunner, tmp_path: Path) -> None:
        """A health check must not mutate what it reports on.

        A writable reader resolves and persists an identity for every note with
        neither a frontmatter id nor a sidecar entry, rewriting the whole sidecar
        each time, so `status` on a fresh vault wrote it once per note.
        """
        vault = self._make_vault(tmp_path, 5)
        sidecar = vault / ".datacron" / ULID_SIDECAR_FILENAME
        assert not sidecar.exists()

        result = runner.invoke(app, ["status", "--vault", str(vault)])

        assert result.exit_code == 0
        assert not sidecar.exists()

    def test_status_counts_notes_without_vault_yaml_and_writes_nothing(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        vault = tmp_path / "plain"
        vault.mkdir()
        (vault / "alpha.md").write_text("# Alpha\n", encoding="utf-8")
        (vault / "sub").mkdir()
        (vault / "sub" / "beta.md").write_text("# Beta\n", encoding="utf-8")

        result = runner.invoke(app, ["status", "--vault", str(vault)])

        assert result.exit_code == 0, result.stdout
        assert "no (run `datacron init`)" in result.stdout
        assert "notes:      2" in result.stdout
        assert not (vault / ".datacron").exists()


@pytest.mark.parametrize("command", ["status", "index", "reindex"])
@pytest.mark.parametrize(
    "document",
    [
        "vault_id: [unclosed\nsecret_value: hunter2\n",
        "history_mode: hunter2\n",
        "- hunter2\n",
    ],
    ids=["yaml-syntax", "schema", "not-a-mapping"],
)
def test_a_malformed_vault_yaml_is_a_configuration_error(
    runner: CliRunner, tmp_path: Path, command: str, document: str
) -> None:
    """status and index ended in a raw parser or pydantic traceback on a bad VAULT.yaml."""
    vault = tmp_path / "vault"
    runner.invoke(app, ["init", str(vault)])
    sidecar_vault_config(vault).write_text(document, encoding="utf-8")

    result = runner.invoke(app, [command, "--vault", str(vault)])

    assert result.exit_code == 2, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "does not load" in result.output
    assert "hunter2" not in result.output
