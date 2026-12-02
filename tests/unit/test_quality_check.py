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
"""Unit and CLI tests for the unified CI quality gate (``datacron check``)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from typer.testing import CliRunner

from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.config_contract import write_vault_config_cas
from datacron.quality_check import run_quality_check
from datacron.secret_scan import SARIF_SCHEMA_URL

_FAKE_PYPI = "pypi-" + "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6"


def test_quality_check_gates_and_sarif(tmp_path: Path) -> None:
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
    mem_dir = vault / "_memory" / "facts"
    mem_dir.mkdir(parents=True)
    (mem_dir / "stale.md").write_text(
        "---\nid: 01J6Q000000000000000000001\ntags: [kind/fact]\n"
        "last_verified: 2026-01-01\n---\n# Stale\n\nSee [[Missing Target]].\n",
        encoding="utf-8",
    )

    # Without secrets and without --fail-on-stale / --fail-on-broken-links, gate passes.
    warn_only = run_quality_check(vault, today=date(2026, 10, 1))
    assert warn_only.passed is True
    assert warn_only.secret_count == 0
    assert warn_only.broken_link_count == 1
    assert warn_only.stale_count == 1

    strict_report = run_quality_check(
        vault,
        fail_on_stale=True,
        fail_on_broken_links=True,
        today=date(2026, 10, 1),
    )
    assert strict_report.passed is False
    assert set(strict_report.failed_gates) == {"broken_links", "stale"}

    (vault / "leak.md").write_text(
        f"---\nid: 01J6Q000000000000000000002\n---\n# Leak\n\npublish = {_FAKE_PYPI}\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    sarif_res = runner.invoke(app, ["check", "--vault", str(vault), "--format", "sarif"])
    assert sarif_res.exit_code == 1
    sarif = json.loads(sarif_res.stdout)
    assert sarif["$schema"] == SARIF_SCHEMA_URL
    rule_ids = {item["ruleId"] for item in sarif["runs"][0]["results"]}
    assert {
        "datacron/secret-detected",
        "datacron/broken-wikilink",
        "datacron/note-stale",
    } <= rule_ids

    strict_res = runner.invoke(
        app, ["check", "--vault", str(vault), "--strict", "--format", "json"]
    )
    assert strict_res.exit_code == 1
    strict_payload = json.loads(strict_res.stdout)
    assert set(strict_payload["failed_gates"]) == {"secrets", "broken_links", "stale"}


def test_quality_check_is_read_only_on_clean_bare_vault(tmp_path: Path) -> None:
    vault = tmp_path / "plain"
    vault.mkdir()
    (vault / "ok.md").write_text("# Clean\n\nEverything ok.\n", encoding="utf-8")

    runner = CliRunner()
    res = runner.invoke(app, ["check", "--vault", str(vault), "--strict", "--format", "json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["passed"] is True
    assert payload["finding_count"] == 0
    assert not (vault / ".datacron").exists()
