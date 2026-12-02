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
"""Unit and CLI tests for compliance audit export (``datacron audit export``)."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.audit_export import (
    AUDIT_EXPORT_FIELDS,
    AUDIT_EXPORT_SCHEMA,
    audit_export_result,
    audit_records_for_export,
    export_audit_csv,
    export_audit_json,
    parse_audit_timestamp,
)
from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.config_contract import write_vault_config_cas
from datacron.core.operation_log import OperationJournal, OperationRecord


def _seed_journal(vault: Path) -> None:
    initialize_vault(vault)
    journal = OperationJournal(vault, retention_days=30, history_mode="full")
    journal.append_record(
        OperationRecord(
            operation_id="01J5A000000000000000000001",
            timestamp="2026-10-01T10:00:00+00:00",
            op="create",
            tool="create_note_ai",
            note_id="01J5N000000000000000000001",
            rel_path="_memory/facts/a.md",
            before_hash=None,
            after_hash="a" * 64,
            actor="alice",
            parameters={"request_id": "req-1", "title_chars": 5},
            history_stored=True,
        )
    )
    journal.append_record(
        OperationRecord(
            operation_id="01J5A000000000000000000002",
            timestamp="2026-10-05T14:00:00+00:00",
            op="append",
            tool="append_journal",
            note_id="01J5N000000000000000000001",
            rel_path="_memory/facts/a.md",
            before_hash="a" * 64,
            after_hash="b" * 64,
            actor="bob",
            parameters={"heading": "Journal"},
            history_stored=True,
        )
    )


def test_audit_export_json_and_filters(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _seed_journal(vault)
    runner = CliRunner()

    all_res = runner.invoke(app, ["audit", "export", "--vault", str(vault), "--format", "json"])
    assert all_res.exit_code == 0, all_res.output
    payload = json.loads(all_res.stdout)
    assert payload["schema"] == AUDIT_EXPORT_SCHEMA
    assert payload["chain_verified"] is True
    assert payload["count"] == 2
    assert [row["actor"] for row in payload["records"]] == ["alice", "bob"]

    filtered = runner.invoke(
        app,
        [
            "audit",
            "export",
            "--vault",
            str(vault),
            "--format",
            "json",
            "--since",
            "2026-10-03T00:00:00+00:00",
            "--actor",
            "bob",
            "--tool",
            "append_journal",
        ],
    )
    assert filtered.exit_code == 0, filtered.output
    f_payload = json.loads(filtered.stdout)
    assert f_payload["count"] == 1
    assert f_payload["records"][0]["operation_id"] == "01J5A000000000000000000002"


def test_audit_export_csv_and_output_file(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _seed_journal(vault)
    out_file = tmp_path / "exports" / "audit.csv"
    runner = CliRunner()

    res = runner.invoke(
        app,
        [
            "audit",
            "export",
            "--vault",
            str(vault),
            "--format",
            "csv",
            "--until",
            "2026-10-02T00:00:00+00:00",
            "--output",
            str(out_file),
        ],
    )
    assert res.exit_code == 0, res.output
    assert out_file.is_file()
    rows = list(csv.DictReader(io.StringIO(out_file.read_text(encoding="utf-8"))))
    assert list(rows[0].keys()) == list(AUDIT_EXPORT_FIELDS)
    assert len(rows) == 1
    assert rows[0]["actor"] == "alice"
    assert rows[0]["request_id"] == "req-1"


def test_audit_export_empty_uninitialized_vault_writes_nothing(tmp_path: Path) -> None:
    vault = tmp_path / "plain"
    vault.mkdir()
    runner = CliRunner()

    res = runner.invoke(app, ["audit", "export", "--vault", str(vault)])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["chain_verified"] is True
    assert payload["count"] == 0
    assert payload["records"] == []
    assert not (vault / ".datacron").exists()


def test_audit_export_csv_neutralizes_formula_injection() -> None:
    records = [
        {
            "operation_id": "01J5A000000000000000000001",
            "timestamp": "2026-10-01T10:00:00+00:00",
            "op": "create",
            "tool": "create_note_ai",
            "actor": "=CMD|'/C calc'!A0",
            "rel_path": "_memory/facts/+evil.md",
            "note_id": "@SUM(1+1)",
            "before_hash": "-1+1",
            "after_hash": "  =HYPERLINK()",
            "history_stored": True,
            "request_id": "\t@cmd",
        },
        {
            "operation_id": "01J5A000000000000000000002",
            "timestamp": "2026-10-02T10:00:00+00:00",
            "op": "append",
            "tool": "append_journal",
            "actor": "alice",
            "rel_path": "_memory/facts/normal-note.md",
            "note_id": "01J5N000000000000000000002",
            "before_hash": "a" * 64,
            "after_hash": "b" * 64,
            "history_stored": True,
            "request_id": None,
        },
    ]
    rendered = export_audit_csv(records)
    rows = list(csv.DictReader(io.StringIO(rendered)))
    assert len(rows) == 2
    assert rows[0]["actor"] == "'=CMD|'/C calc'!A0"
    assert rows[0]["rel_path"] == "_memory/facts/+evil.md"
    assert rows[0]["note_id"] == "'@SUM(1+1)"
    assert rows[0]["before_hash"] == "'-1+1"
    assert rows[0]["after_hash"] == "'  =HYPERLINK()"
    assert rows[0]["request_id"] == "'\t@cmd"
    assert rows[1]["actor"] == "alice"
    assert rows[1]["rel_path"] == "_memory/facts/normal-note.md"
    assert rows[1]["request_id"] == ""


def test_audit_export_fails_closed_on_tampered_journal(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _seed_journal(vault)
    oplog_file = vault / ".datacron" / "oplog" / "operations.jsonl"
    raw = oplog_file.read_text(encoding="utf-8")
    oplog_file.write_text(raw.replace('"alice"', '"mallory"'), encoding="utf-8")

    runner = CliRunner()
    res = runner.invoke(app, ["audit", "export", "--vault", str(vault)])
    assert res.exit_code != 0


def test_audit_export_does_not_mutate_v1_journal_and_filters_admission_redacts_secrets(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "v1vault"
    initialize_vault(vault)
    write_vault_config_cas(vault, {"excluded_folders": ["Private"]}, expect_absent=False)
    oplog_file = vault / ".datacron" / "oplog" / "operations.jsonl"
    v1_lines = (
        "\n".join(
            [
                json.dumps(
                    {
                        "operation_id": "01J5V100000000000000000001",
                        "timestamp": "2026-10-01T10:00:00+00:00",
                        "op": "create",
                        "tool": "create_note_ai",
                        "note_id": "01J5N000000000000000000010",
                        "rel_path": "_memory/facts/tok-ghp_123456789012345678901234.md",
                        "before_hash": None,
                        "after_hash": "a" * 64,
                        "actor": "alice",
                        "parameters": {},
                        "history_stored": False,
                    }
                ),
                json.dumps(
                    {
                        "operation_id": "01J5V100000000000000000002",
                        "timestamp": "2026-10-01T11:00:00+00:00",
                        "op": "append",
                        "tool": "append_journal",
                        "note_id": "01J5N000000000000000000011",
                        "rel_path": "Private/hidden.md",
                        "before_hash": "a" * 64,
                        "after_hash": "b" * 64,
                        "actor": "bob",
                        "parameters": {},
                        "history_stored": False,
                    }
                ),
            ]
        )
        + "\n"
    )
    oplog_file.write_bytes(v1_lines.encode("ascii"))
    before_bytes = oplog_file.read_bytes()

    records = audit_records_for_export(vault)
    assert oplog_file.read_bytes() == before_bytes
    assert len(records) == 1
    assert "ghp_123456789012345678901234" not in records[0]["rel_path"]

    # CSV leading newline formula trigger neutralized
    csv_out = export_audit_csv([{"actor": "\n=CMD()", "rel_path": "a.md"}])
    assert "'\n=CMD()" in csv_out

    # CLI --rel-path / --op filters and symlink refusal on --output
    runner = CliRunner()
    v2_vault = tmp_path / "v2vault"
    _seed_journal(v2_vault)
    filtered = runner.invoke(
        app,
        [
            "audit",
            "export",
            "--vault",
            str(v2_vault),
            "--rel-path",
            "_memory/facts/a.md",
            "--op",
            "append",
        ],
    )
    assert filtered.exit_code == 0, filtered.output
    assert json.loads(filtered.stdout)["count"] == 1

    real_out = tmp_path / "real.json"
    real_out.write_text("{}", encoding="utf-8")
    link_out = tmp_path / "link.json"
    try:
        link_out.symlink_to(real_out)
    except OSError:
        pytest.skip("symlinks require elevated privileges on this Windows host")
    sym_res = runner.invoke(
        app,
        ["audit", "export", "--vault", str(v2_vault), "--output", str(link_out)],
    )
    assert sym_res.exit_code != 0


def test_audit_export_v1_reports_chain_unverified_and_until_includes_full_day(
    tmp_path: Path,
) -> None:
    from datacron.audit_export import (
        audit_records_with_chain_status,
        export_audit_json,
        parse_audit_timestamp,
    )

    assert parse_audit_timestamp("2026-10-02", end_of_day=True).hour == 23

    vault = tmp_path / "v1check"
    initialize_vault(vault)
    oplog_file = vault / ".datacron" / "oplog" / "operations.jsonl"
    oplog_file.write_text(
        json.dumps(
            {
                "operation_id": "01J5V100000000000000000009",
                "timestamp": "2026-10-02T15:30:00+00:00",
                "op": "create",
                "tool": "create_note_ai",
                "note_id": "01J5N000000000000000000099",
                "rel_path": "_memory/facts/day.md",
                "before_hash": None,
                "after_hash": "c" * 64,
                "actor": "alice",
                "parameters": {"request_id": "ghp_123456789012345678901234"},
                "history_stored": False,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    records, verified = audit_records_with_chain_status(
        vault, until=parse_audit_timestamp("2026-10-02", end_of_day=True)
    )
    assert verified is False
    assert len(records) == 1
    assert "ghp_123456789012345678901234" not in str(records[0]["request_id"])
    exported = json.loads(export_audit_json(vault, records, chain_verified=verified))
    assert exported["chain_verified"] is False


def test_audit_export_rejects_symlinked_oplog_dir(tmp_path: Path) -> None:
    import os
    import shutil

    from datacron.audit_export import audit_records_with_chain_status
    from datacron.core.paths import PathConfinementError

    vault = tmp_path / "vault-sym"
    initialize_vault(vault)
    oplog = vault / ".datacron" / "oplog"
    shutil.rmtree(oplog)
    outside = tmp_path / "outside-oplog"
    outside.mkdir()
    try:
        os.symlink(outside, oplog, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks require elevated privileges on this Windows host")

    with pytest.raises(PathConfinementError):
        audit_records_with_chain_status(vault)


def _journal_with_excluded_note(vault: Path) -> None:
    initialize_vault(vault)
    write_vault_config_cas(vault, {"excluded_folders": ["Private"]}, expect_absent=False)
    journal = OperationJournal(vault, retention_days=30, history_mode="full")
    for index, rel_path in enumerate(("_memory/a.md", "Private/hidden.md", "Private/other.md")):
        journal.append_record(
            OperationRecord(
                operation_id=f"01J5A00000000000000000010{index}",
                timestamp=f"2026-10-0{index + 1}T10:00:00+00:00",
                op="create",
                tool="create_note_ai",
                note_id=f"01J5N00000000000000000010{index}",
                rel_path=rel_path,
                before_hash=None,
                after_hash="a" * 64,
                actor="alice",
                parameters={},
                history_stored=False,
            )
        )


def test_audit_export_counts_records_withheld_by_the_admission_scope(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _journal_with_excluded_note(vault)

    everything = audit_export_result(vault)
    since_second = audit_export_result(vault, since=datetime(2026, 10, 3, tzinfo=UTC))
    one_path = audit_export_result(vault, rel_path="Private/hidden.md")

    assert [row["rel_path"] for row in everything.records] == ["_memory/a.md"]
    assert everything.omitted_count == 2
    assert since_second.omitted_count == 1
    assert one_path.records == []
    assert one_path.omitted_count is None


def test_audit_export_json_and_cli_report_the_omitted_count(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _journal_with_excluded_note(vault)

    as_json = CliRunner().invoke(app, ["audit", "export", "--vault", str(vault)])
    as_csv = CliRunner().invoke(app, ["audit", "export", "--vault", str(vault), "--format", "csv"])

    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.stdout)["omitted_count"] == 2
    assert as_csv.exit_code == 0, as_csv.output
    assert "2" in as_csv.stderr
    assert "Private" not in as_csv.stdout
    envelope = json.loads(export_audit_json(vault, []))
    assert envelope["omitted_count"] is None


def test_date_only_audit_filters_are_utc_day_bounds() -> None:
    assert parse_audit_timestamp("2026-12-01") == datetime(2026, 12, 1, tzinfo=UTC)
    assert parse_audit_timestamp("2026-12-01", end_of_day=True) == datetime(
        2026, 12, 1, 23, 59, 59, 999999, tzinfo=UTC
    )
    with pytest.raises(ValueError, match="empty"):
        parse_audit_timestamp("  ")
