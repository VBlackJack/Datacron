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
"""VAULT.yaml size cap and duplicate keys, and absolute policy write roots."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from datacron.bootstrap import initialize_vault
from datacron.config_contract import (
    VAULT_CONFIG_MAX_BYTES,
    ConfigValidationError,
    read_vault_config_snapshot,
    write_vault_config_cas,
)
from datacron.core import config as core_config
from datacron.core.paths import sidecar_vault_config
from datacron.core.policy import EnterprisePolicy
from datacron.glossary import import_glossary

_TERMS_OVER_CAP = 40_000


def test_write_cap_matches_the_server_read_cap() -> None:
    assert VAULT_CONFIG_MAX_BYTES == core_config._VAULT_CONFIG_MAX_BYTES


def _vault(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    return vault, sidecar_vault_config(vault)


def test_snapshot_refuses_duplicate_keys_like_the_server(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    cfg.write_text(
        cfg.read_text(encoding="utf-8") + "excluded_folders: [a]\nexcluded_folders: [b]\n",
        encoding="utf-8",
    )

    snapshot = read_vault_config_snapshot(vault)

    assert snapshot.present is True
    assert snapshot.valid is False
    with pytest.raises(ConfigValidationError):
        write_vault_config_cas(
            vault, {"excluded_folders": ["c"]}, expected_hash=snapshot.content_hash
        )


def test_snapshot_of_an_oversize_file_is_invalid_and_hashes_every_byte(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    prefix = b"# " + b"x" * (VAULT_CONFIG_MAX_BYTES + 10) + b"\n"
    cfg.write_bytes(prefix + b"vault_id: one\n")
    first = read_vault_config_snapshot(vault)
    cfg.write_bytes(prefix + b"vault_id: two\n")
    second = read_vault_config_snapshot(vault)

    assert first.valid is False
    assert str(VAULT_CONFIG_MAX_BYTES) in first.errors[0]
    assert first.content_hash != second.content_hash


def _oversize_term_map() -> dict[str, list[str]]:
    return {
        f"term{index:05d}": [f"equivalent number {index:05d}"] for index in range(_TERMS_OVER_CAP)
    }


def test_write_refuses_a_result_above_the_cap_and_keeps_the_file(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    before = cfg.read_bytes()
    snapshot = read_vault_config_snapshot(vault)

    with pytest.raises(ConfigValidationError, match=str(VAULT_CONFIG_MAX_BYTES)):
        write_vault_config_cas(
            vault, {"query_expansion": _oversize_term_map()}, expected_hash=snapshot.content_hash
        )

    assert cfg.read_bytes() == before


@pytest.mark.parametrize("dry_run", [True, False])
def test_glossary_import_hits_the_cap_in_dry_run_too(dry_run: bool, tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    before = cfg.read_bytes()
    source = tmp_path / "glossary.csv"
    source.write_text(
        "\n".join(f"{term},{eq[0]}" for term, eq in _oversize_term_map().items()) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigValidationError, match=str(VAULT_CONFIG_MAX_BYTES)):
        import_glossary(vault, source, dry_run=dry_run)

    assert cfg.read_bytes() == before


def test_glossary_dry_run_writes_nothing_and_reports_the_current_hash(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    before = cfg.read_bytes()
    snapshot = read_vault_config_snapshot(vault)
    source = tmp_path / "glossary.csv"
    source.write_text("slo,service level objective\n", encoding="utf-8")

    result = import_glossary(vault, source, dry_run=True)

    assert result.dry_run is True
    assert result.added_terms == 1
    assert result.content_hash == snapshot.content_hash
    assert cfg.read_bytes() == before


@pytest.mark.parametrize("entry", ["relative/dir", "./here", "..", "rel"])
def test_policy_refuses_relative_write_roots(entry: str) -> None:
    with pytest.raises(ValidationError, match="absolute"):
        EnterprisePolicy.model_validate({"policy_version": 1, "allowed_write_roots": [entry]})


def test_policy_accepts_absolute_and_home_relative_write_roots(tmp_path: Path) -> None:
    policy = EnterprisePolicy.model_validate(
        {"policy_version": 1, "allowed_write_roots": [str(tmp_path), "~/vault"]}
    )

    assert policy.allowed_write_roots[0] == tmp_path.resolve()
    assert policy.allowed_write_roots[1].is_absolute()
