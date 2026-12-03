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
"""Unit and CLI tests for ``datacron stats`` local adoption and audit telemetry."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from typer.testing import CliRunner

from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.config_contract import write_vault_config_cas
from datacron.core.config import Settings
from datacron.core.operation_log import OperationJournal, OperationRecord
from datacron.stats import compute_vault_stats


def _snapshot(root: Path) -> dict[str, tuple[int, bytes]]:
    return {
        path.relative_to(root).as_posix(): (path.stat().st_mtime_ns, path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_stats_bare_vault_is_strictly_read_only(tmp_path: Path) -> None:
    vault = tmp_path / "plain"
    vault.mkdir()
    (vault / "guide.md").write_text("# Guide\n\nPlain Markdown note.\n", encoding="utf-8")
    before = _snapshot(vault)

    runner = CliRunner()
    res = runner.invoke(app, ["stats", "--vault", str(vault), "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["total_notes"] == 1
    assert payload["docs_notes"] == 1
    assert payload["vault_config_present"] is False
    assert payload["index_present"] is False
    assert payload["audit"]["total_operations"] == 0
    assert not (vault / ".datacron").exists()
    assert _snapshot(vault) == before


def test_stats_reports_freshness_index_and_journal_metrics(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    write_vault_config_cas(
        vault,
        {
            "organization": {
                "scope": "_memory",
                "tags": {"placement_namespace": "kind"},
                "rules": [
                    {
                        "tag": "kind/fact",
                        "folder": "_memory/facts",
                        "review_after_days": 30,
                    }
                ],
            }
        },
        expect_absent=False,
    )
    runbooks_dir = vault / "_runbooks" / "svc-runbook"
    runbooks_dir.mkdir(parents=True)
    mem_dir = vault / "_memory" / "facts"
    mem_dir.mkdir(parents=True)
    (mem_dir / "fresh.md").write_text(
        "---\nid: 01J5S000000000000000000001\ntags: [kind/fact]\n"
        "last_verified: 2026-10-10\n---\n# Fresh\n",
        encoding="utf-8",
    )
    (mem_dir / "stale.md").write_text(
        "---\nid: 01J5S000000000000000000002\ntags: [kind/fact]\n"
        "last_verified: 2026-01-01\n---\n# Stale\n",
        encoding="utf-8",
    )
    (mem_dir / "unverified.md").write_text(
        "---\nid: 01J5S000000000000000000003\ntags: [kind/fact]\n---\n# Unverified\n",
        encoding="utf-8",
    )
    (mem_dir / "invalid.md").write_text(
        "---\nid: 01J5S000000000000000000004\ntags: [kind/fact]\n"
        "last_verified: not-a-date\n---\n# Invalid\n",
        encoding="utf-8",
    )
    (runbooks_dir / "guide.md").write_text(
        "---\nid: 01J5S000000000000000000005\n---\n# Runbook\n",
        encoding="utf-8",
    )
    (vault / "root-doc.md").write_text(
        "---\nid: 01J5S000000000000000000006\n---\n# Docs\n",
        encoding="utf-8",
    )

    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])
    runner = CliRunner()
    index_res = runner.invoke(app, ["index", "--vault", str(vault)])
    assert index_res.exit_code == 0, index_res.output

    journal = OperationJournal(vault, retention_days=30, history_mode="full")
    journal.append_record(
        OperationRecord(
            operation_id="01J5OP00000000000000000001",
            timestamp="2026-10-10T09:00:00+00:00",
            op="create",
            tool="remember",
            note_id="01J5S000000000000000000003",
            rel_path="_memory/facts/unverified.md",
            before_hash=None,
            after_hash="a" * 64,
            actor="alice",
            parameters={},
            history_stored=True,
        )
    )
    journal.append_record(
        OperationRecord(
            operation_id="01J5OP00000000000000000002",
            timestamp="2026-10-11T09:00:00+00:00",
            op="append",
            tool="append_journal",
            note_id="01J5S000000000000000000003",
            rel_path="_memory/facts/unverified.md",
            before_hash="a" * 64,
            after_hash="b" * 64,
            actor="bob",
            parameters={},
            history_stored=True,
        )
    )

    report = compute_vault_stats(vault, settings=settings, today=date(2026, 10, 15))
    assert report.total_notes == 6
    assert report.runbook_notes == 1
    assert report.memory_notes == 4
    assert report.docs_notes == 1
    assert report.index_present is True
    assert report.indexed_notes == 6
    assert report.freshness.review_windows_configured is True
    assert report.freshness.fresh == 1
    assert report.freshness.stale == 1
    assert report.freshness.unverified == 1
    assert report.freshness.invalid == 1
    assert report.audit.total_operations == 2
    assert report.audit.unique_notes_modified == 1
    assert report.audit.operations_by_actor == {"alice": 1, "bob": 1}
    assert report.audit.operations_by_tool == {"append_journal": 1, "remember": 1}
    assert report.audit.chain_verified is True

    # Tampered journal surfaces chain_verified=False cleanly without raising.
    oplog_file = vault / ".datacron" / "oplog" / "operations.jsonl"
    raw = oplog_file.read_text(encoding="utf-8")
    oplog_file.write_text(raw.replace('"alice"', '"mallory"'), encoding="utf-8")
    tampered = compute_vault_stats(vault, settings=settings, today=date(2026, 10, 15))
    assert tampered.audit.chain_verified is False
    assert tampered.audit.journal_error is not None

    # Restore valid chain for CLI text assertion.
    oplog_file.write_text(raw, encoding="utf-8")
    text_res = runner.invoke(app, ["stats", "--vault", str(vault)])
    assert text_res.exit_code == 0, text_res.output
    assert "fresh=" in text_res.output or "à_jour=" in text_res.output


def test_stats_runbook_vault_at_root_and_non_mutating_v1_oplog(tmp_path: Path) -> None:
    vault = tmp_path / "rb-root"
    initialize_vault(vault)
    (vault / "_memory" / "facts").mkdir(parents=True, exist_ok=True)
    (vault / "_memory" / "facts" / "m.md").write_text("# M\n", encoding="utf-8")
    (vault / "ops" / "svc" / "README.md").parent.mkdir(parents=True, exist_ok=True)
    (vault / "ops" / "svc" / "README.md").write_text("# Runbook\n", encoding="utf-8")

    oplog_file = vault / ".datacron" / "oplog" / "operations.jsonl"
    v1_line = (
        json.dumps(
            {
                "operation_id": "01J5V100000000000000000088",
                "timestamp": "2026-10-01T10:00:00+00:00",
                "op": "create",
                "tool": "remember",
                "note_id": "01J5S000000000000000000088",
                "rel_path": "_memory/facts/m.md",
                "before_hash": None,
                "after_hash": "a" * 64,
                "actor": "alice",
                "parameters": {},
                "history_stored": False,
            }
        )
        + "\n"
    )
    oplog_file.write_bytes(v1_line.encode("ascii"))
    before_bytes = oplog_file.read_bytes()

    settings = Settings(vault_root=vault, read_paths=[vault], runbook_vault=vault)
    report = compute_vault_stats(vault, settings=settings, today=date(2026, 10, 15))
    assert report.memory_notes == 1
    assert report.runbook_notes == 1
    assert report.audit.total_operations == 1
    assert oplog_file.read_bytes() == before_bytes


def test_stats_surfaces_invalid_runbook_scope_error(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    outside = tmp_path / "outside-runbook"
    initialize_vault(vault)
    outside.mkdir()
    settings = Settings(vault_root=vault, read_paths=[vault], runbook_vault=outside)
    report = compute_vault_stats(vault, settings=settings, today=date(2026, 10, 15))
    assert report.runbook_scope_error is not None
    assert str(outside) not in report.runbook_scope_error
