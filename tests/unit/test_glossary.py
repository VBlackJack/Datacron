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
"""Unit and CLI tests for ``datacron glossary import``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.config_contract import read_vault_config_snapshot, write_vault_config_cas
from datacron.glossary import GlossaryImportError, import_glossary


def test_glossary_import_csv_merges_and_respects_dry_run(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    write_vault_config_cas(
        vault,
        {"excluded_folders": [".git", "private"]},
        expect_absent=False,
    )
    before_snap = read_vault_config_snapshot(vault)

    csv_file = tmp_path / "glossary.csv"
    csv_file.write_text(
        "\n".join(
            [
                "# Internal infrastructure glossary",
                "term,equivalents",
                "sla,service level agreement;objective",
                "k8s,kubernetes|cluster",
            ]
        ),
        encoding="utf-8",
    )

    dry = import_glossary(vault, csv_file, dry_run=True)
    assert dry.dry_run is True
    assert dry.imported_terms == 2
    assert dry.added_terms == 2
    assert read_vault_config_snapshot(vault).content_hash == before_snap.content_hash

    runner = CliRunner()
    res = runner.invoke(
        app,
        ["glossary", "import", str(csv_file), "--vault", str(vault), "--json"],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["imported_terms"] == 2
    assert payload["dry_run"] is False

    after_snap = read_vault_config_snapshot(vault)
    assert "private" in after_snap.values["excluded_folders"]
    qexp = after_snap.values["query_expansion"]
    assert "kubernetes" in qexp["k8s"]
    assert "k8s" in qexp["kubernetes"]
    assert "supervision" in qexp


def test_glossary_import_yaml_json_and_replace_mode(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)

    yaml_file = tmp_path / "terms.yaml"
    yaml_file.write_text(
        "mfa:\n  - multi factor authentication\n  - otp\n",
        encoding="utf-8",
    )
    res_yaml = import_glossary(vault, yaml_file, replace=True)
    assert res_yaml.format == "yaml"
    snap = read_vault_config_snapshot(vault)
    assert set(snap.values["query_expansion"]) == {
        "mfa",
        "multi factor authentication",
        "otp",
    }

    json_file = tmp_path / "terms.json"
    json_file.write_text(
        json.dumps([{"term": "drp", "equivalents": ["disaster recovery plan", "bcp"]}]),
        encoding="utf-8",
    )
    runner = CliRunner()
    cli_res = runner.invoke(
        app,
        ["glossary", "import", str(json_file), "--vault", str(vault), "--json"],
    )
    assert cli_res.exit_code == 0, cli_res.output
    merged_qexp = read_vault_config_snapshot(vault).values["query_expansion"]
    assert "mfa" in merged_qexp
    assert "disaster recovery plan" in merged_qexp["drp"]


def test_glossary_import_rejects_malformed_or_missing_input(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)

    with pytest.raises(GlossaryImportError, match="not found"):
        import_glossary(vault, tmp_path / "missing.csv")

    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("only_one_column\n", encoding="utf-8")
    with pytest.raises(GlossaryImportError, match="at least 2 columns"):
        import_glossary(vault, bad_csv)

    bad_ext = tmp_path / "terms.txt"
    bad_ext.write_text("a,b\n", encoding="utf-8")
    with pytest.raises(GlossaryImportError, match="Cannot infer"):
        import_glossary(vault, bad_ext)
