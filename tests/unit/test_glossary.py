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
from datacron.glossary import GlossaryImportError, import_glossary, parse_glossary_file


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


def test_glossary_import_dry_run_formats_and_read_only_refusal(tmp_path: Path) -> None:
    from datacron.core.config import Settings

    vault = tmp_path / "vault"
    initialize_vault(vault)

    csv_file = tmp_path / "header.csv"
    csv_file.write_text("term,synonyms\nsre,site reliability engineering|ops\n", encoding="utf-8")
    dry_res = import_glossary(vault, csv_file, fmt="csv", dry_run=True)
    assert dry_res.dry_run is True
    assert "sre" not in read_vault_config_snapshot(vault).values.get("query_expansion", {})

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(GlossaryImportError):
        import_glossary(vault, bad_yaml)

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{broken-json", encoding="utf-8")
    with pytest.raises(GlossaryImportError):
        import_glossary(vault, bad_json)

    with pytest.raises(GlossaryImportError, match="read-only"):
        import_glossary(
            vault,
            csv_file,
            settings=Settings(vault_root=vault, read_paths=[vault], read_only=True),
        )

    # Extra parser branches to validate YAML/JSON shapes and error paths
    yaml_list = tmp_path / "terms_list.yaml"
    yaml_list.write_text("- term: zero_trust\n  equivalents: [ztna]\n", encoding="utf-8")
    res_list = import_glossary(vault, yaml_list, fmt="yaml")
    assert res_list.imported_terms == 1

    bad_yaml_dict = tmp_path / "bad_dict.yaml"
    bad_yaml_dict.write_text("bad_key: 123\n", encoding="utf-8")
    with pytest.raises(GlossaryImportError):
        import_glossary(vault, bad_yaml_dict)

    bad_yaml_item = tmp_path / "bad_item.yaml"
    bad_yaml_item.write_text("- not_a_dict\n", encoding="utf-8")
    with pytest.raises(GlossaryImportError):
        import_glossary(vault, bad_yaml_item)

    empty_yaml = tmp_path / "empty.yaml"
    empty_yaml.write_text("{}\n", encoding="utf-8")
    with pytest.raises(GlossaryImportError, match="No valid"):
        import_glossary(vault, empty_yaml)

    json_mapping = tmp_path / "map.json"
    json_mapping.write_text(json.dumps({"iam": "identity and access management"}), encoding="utf-8")
    res_json_map = import_glossary(vault, json_mapping, fmt="json")
    assert res_json_map.imported_terms == 1

    # Merge new equivalent onto existing term + reject invalid VAULT.yaml
    merge_yaml = tmp_path / "merge.yaml"
    merge_yaml.write_text("iam:\n  - idp\n", encoding="utf-8")
    res_merge = import_glossary(vault, merge_yaml)
    assert res_merge.updated_terms == 1

    bad_bytes = tmp_path / "bad_bytes.csv"
    bad_bytes.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(GlossaryImportError):
        import_glossary(vault, bad_bytes, fmt="csv")

    (vault / ".datacron" / "VAULT.yaml").write_text("vault_id: [broken", encoding="utf-8")
    with pytest.raises(GlossaryImportError, match=r"VAULT\.yaml is invalid"):
        import_glossary(vault, merge_yaml)

    # Reject non-string equivalents / keys and accept UTF-8 BOM
    vault2 = tmp_path / "vault2"
    initialize_vault(vault2)
    bad_list_yaml = tmp_path / "bad_list.yaml"
    bad_list_yaml.write_text("term: [true, 42]\n", encoding="utf-8")
    with pytest.raises(GlossaryImportError, match="must contain strings"):
        import_glossary(vault2, bad_list_yaml, fmt="yaml")

    bom_csv = tmp_path / "bom.csv"
    bom_csv.write_bytes(b"\xef\xbb\xbfk8s,kubernetes\n")
    res_bom = import_glossary(vault2, bom_csv, fmt="csv")
    assert res_bom.imported_terms == 1

    oversized = tmp_path / "huge.yaml"
    oversized.write_bytes(b"term: [a]\n" * 600_000)
    with pytest.raises(GlossaryImportError, match="limit"):
        import_glossary(vault2, oversized, fmt="yaml")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Sigle,Signification\nSLO,service level objective\n", {"slo"}),
        ("Term (EN),Expansion (FR)\nslo,service\n", {"slo"}),
        ("# exported\nAcronym,Synonyms,Notes\nslo,service,x\n", {"slo"}),
        ("Terme,Définition\nslo,service\n", {"slo"}),
        ("Term,Description\nslo,service\n", {"slo"}),
        ("Acronym,Full form\nslo,service\n", {"slo"}),
        ("Sigle,Libellé\nslo,service\n", {"slo"}),
        ("Acronyme,Nom complet\nslo,service\n", {"slo"}),
        ("key,key performance indicator\nslo,service\n", {"key", "slo"}),
        ("source,where the data comes from\nslo,service\n", {"source", "slo"}),
        ("slo,service\nterm,synonyms\n", {"slo", "term"}),
    ],
)
def test_csv_header_needs_a_term_and_an_equivalents_column(
    raw: str, expected: set[str], tmp_path: Path
) -> None:
    source = tmp_path / "glossary.csv"
    source.write_text(raw, encoding="utf-8")

    _fmt, parsed = parse_glossary_file(source)

    assert set(parsed) == expected


def test_glossary_messages_carry_no_python_reprs(tmp_path: Path) -> None:
    source = tmp_path / "glossary.csv"
    source.write_text("slo,service\n", encoding="utf-8")

    with pytest.raises(GlossaryImportError) as excinfo:
        parse_glossary_file(source, fmt="xml")

    message = str(excinfo.value)
    assert "csv, json, yaml" in message
    assert "[" not in message
