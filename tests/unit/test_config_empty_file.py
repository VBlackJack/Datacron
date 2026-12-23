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
"""A VAULT.yaml that holds nothing is refused by the panel as by the server."""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pytest

from datacron.config_contract import (
    VAULT_CONFIG_MAX_BYTES,
    ConfigValidationError,
    read_vault_config_snapshot,
    write_vault_config_cas,
)
from datacron.core.config import load_vault_config
from datacron.core.paths import sidecar_vault_config
from datacron.i18n import t

_HOLDS_NOTHING: Final[tuple[str, ...]] = (
    "",
    "\n\n",
    "# settings to come\n# none yet\n",
    "---\n",
    "null\n",
)


def _written(vault: Path, content: str) -> Path:
    path = sidecar_vault_config(vault.resolve())
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.mark.parametrize("content", _HOLDS_NOTHING)
def test_the_server_loader_and_the_panel_snapshot_both_refuse(tmp_path: Path, content: str) -> None:
    path = _written(tmp_path, content)

    with pytest.raises(ValueError, match="must be a YAML mapping"):
        load_vault_config(path)
    snapshot = read_vault_config_snapshot(tmp_path)

    assert snapshot.present
    assert not snapshot.valid
    assert snapshot.errors == [t("config_contract.vault_yaml_empty")]
    assert "empty" in snapshot.errors[0]


@pytest.mark.parametrize("content", _HOLDS_NOTHING)
def test_a_file_that_holds_nothing_is_replaced_only_on_request(
    tmp_path: Path, content: str
) -> None:
    path = _written(tmp_path, content)
    before = path.read_bytes()

    with pytest.raises(ConfigValidationError):
        write_vault_config_cas(tmp_path, {"history_retention_days": 30})
    assert path.read_bytes() == before

    write_vault_config_cas(tmp_path, {"history_retention_days": 30}, allow_reset=True)
    assert read_vault_config_snapshot(tmp_path).valid


def test_a_missing_file_stays_valid_for_both(tmp_path: Path) -> None:
    assert load_vault_config(sidecar_vault_config(tmp_path.resolve())) is None
    assert read_vault_config_snapshot(tmp_path).valid


@pytest.mark.parametrize(
    ("content", "key"),
    [
        ("", "config_contract.vault_yaml_empty"),
        ("#" * (VAULT_CONFIG_MAX_BYTES + 1), "config_contract.vault_yaml_too_large"),
    ],
    ids=["empty", "oversized"],
)
@pytest.mark.parametrize("locale", ["en", "fr"])
def test_the_snapshot_words_its_refusal_in_the_asked_language(
    tmp_path: Path, locale: str, content: str, key: str
) -> None:
    _written(tmp_path, content)

    snapshot = read_vault_config_snapshot(tmp_path, locale=locale)

    wanted = t(key, locale=locale, limit=VAULT_CONFIG_MAX_BYTES)
    assert snapshot.errors == [wanted]
    assert (wanted == t(key, limit=VAULT_CONFIG_MAX_BYTES)) == (locale == "en")
