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
"""The read_only key of VAULT.yaml protects nothing, so a new true is refused."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from datacron import cli
from datacron.config_contract import (
    ConfigReadOnlyKeyError,
    ConfigValidationError,
    holds_ineffective_read_only,
    read_vault_config_snapshot,
    write_vault_config_cas,
)
from datacron.core.config import Settings
from datacron.i18n import t

_KEY = "cli.config.vault_read_only_refused"


def _vault(tmp_path: Path, extra: str = "") -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    result = CliRunner().invoke(cli.app, ["init", str(vault)])
    assert result.exit_code == 0, result.output
    config = vault / ".datacron" / "VAULT.yaml"
    config.write_text(config.read_text(encoding="utf-8") + extra, encoding="utf-8")
    return vault, config


def _set(vault: Path, values: dict[str, object], *extra: str) -> Result:
    return CliRunner().invoke(
        cli.app,
        ["config", "set", "--values-json", json.dumps(values), "--vault", str(vault), *extra],
    )


def test_config_set_refuses_a_new_read_only_true(tmp_path: Path) -> None:
    vault, config = _vault(tmp_path)
    before = config.read_bytes()

    result = _set(vault, {"read_only": True})

    assert result.exit_code != 0, result.output
    assert t(_KEY) in result.stderr
    assert config.read_bytes() == before


@pytest.mark.parametrize(("flags", "locale"), [((), "fr"), (("--json",), "en")])
def test_the_refusal_follows_the_person_and_stays_english_for_programs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...], locale: str
) -> None:
    vault, _config = _vault(tmp_path)
    monkeypatch.setenv("DATACRON_LANG", "fr")

    result = _set(vault, {"read_only": True}, *flags)

    assert result.exit_code != 0, result.output
    assert t(_KEY, locale=locale) in result.stderr
    assert t(_KEY, locale="fr") != t(_KEY, locale="en")


def test_the_core_writer_refuses_with_a_dedicated_error(tmp_path: Path) -> None:
    vault, _config = _vault(tmp_path)

    with pytest.raises(ConfigReadOnlyKeyError) as raised:
        write_vault_config_cas(vault, {"read_only": True}, settings=Settings(vault_root=vault))

    assert isinstance(raised.value, ConfigValidationError)


def test_false_is_accepted_and_clears_an_old_true(tmp_path: Path) -> None:
    vault, _config = _vault(tmp_path, "read_only: true\n")

    result = _set(vault, {"read_only": False})

    assert result.exit_code == 0, result.output
    assert read_vault_config_snapshot(vault).values["read_only"] is False


def test_a_file_that_already_holds_true_can_still_be_edited(tmp_path: Path) -> None:
    vault, _config = _vault(tmp_path, "read_only: true\n")

    result = _set(vault, {"read_only": True, "excluded_folders": ["drafts"]})

    assert result.exit_code == 0, result.output
    values = read_vault_config_snapshot(vault).values
    assert values["read_only"] is True
    assert values["excluded_folders"] == ["drafts"]


@pytest.mark.parametrize("written", ["true", '"true"', '"Yes"', '"ON"', '"1"', "1"])
def test_a_hand_written_true_is_seen_in_the_snapshot(tmp_path: Path, written: str) -> None:
    vault, _config = _vault(tmp_path, f"read_only: {written}\n")
    snapshot = read_vault_config_snapshot(vault)

    assert snapshot.valid
    assert holds_ineffective_read_only(snapshot.values)


@pytest.mark.parametrize("written", ["false", '"false"', '"no"', '"0"', "null", "0", "2"])
def test_anything_else_is_not_taken_for_true(tmp_path: Path, written: str) -> None:
    vault, _config = _vault(tmp_path, f"read_only: {written}\n")

    assert not holds_ineffective_read_only(read_vault_config_snapshot(vault).values)


@pytest.mark.parametrize(
    ("locale", "sentence"),
    [
        ("en", "read_only in VAULT.yaml does not protect your notes, so nothing was saved."),
        (
            "fr",
            "La ligne read_only de VAULT.yaml ne prot\u00e8ge pas vos notes : "
            "rien n'a \u00e9t\u00e9 enregistr\u00e9.",
        ),
    ],
)
def test_the_refusal_says_that_nothing_was_saved(locale: str, sentence: str) -> None:
    assert t(_KEY, locale=locale).startswith(sentence)
