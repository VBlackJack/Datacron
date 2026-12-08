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
"""The informative accumulation options of ``datacron reorganize``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from datacron.cli import app
from datacron.core.config import reset_settings_cache
from datacron.core.paths import sidecar_vault_config

_FACTS = "_memory/facts"
_ORGANIZATION = {
    "organization": {
        "scope": "_memory",
        "rules": [{"tag": "memory/fact", "folder": _FACTS, "naming": "{slug}"}],
    }
}


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATACRON_VAULT_ROOT", raising=False)
    reset_settings_cache()


def _make_vault(root: Path) -> Path:
    config_path = sidecar_vault_config(root)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        yaml.safe_dump({"vault_id": "test-vault", **_ORGANIZATION}), encoding="utf-8"
    )
    for stem in (
        "epoxy-release-v2-32-0",
        "epoxy-release-2-40-0",
        "epoxy-release-v2-50-0",
        "media-harvest-a",
        "media-harvest-b",
    ):
        path = root / _FACTS / f"{stem}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\ntitle: {stem}\ntags:\n  - memory/fact\n---\n\nbody\n", encoding="utf-8"
        )
    return root


def _invoke(runner: CliRunner, vault: Path, *options: str) -> tuple[int, str, str]:
    result = runner.invoke(app, ["reorganize", "--dry-run", "--vault", str(vault), *options])
    return result.exit_code, result.stdout, result.stderr


def test_blocks_are_listed_without_changing_the_exit_code(
    runner: CliRunner, tmp_path: Path
) -> None:
    _make_vault(tmp_path)

    code, text, _ = _invoke(runner, tmp_path, "--series-min", "2", "--cluster-min", "2")
    json_code, raw, _ = _invoke(
        runner, tmp_path, "--json", "--series-min", "3", "--cluster-min", "2"
    )

    assert code == 0
    assert "Series (at least 2 notes): 1" in text
    assert f"  {_FACTS}: epoxy-release (3 notes)" in text
    assert "Name clusters (at least 2 notes): 2" in text
    assert f"  {_FACTS}: epoxy-release (3 notes)" in text
    assert f"  {_FACTS}: media-harvest (2 notes)" in text
    assert json_code == 0
    payload = json.loads(raw)
    assert payload["series"] == [{"folder": _FACTS, "key": "epoxy-release", "count": 3}]
    assert payload["name_clusters"] == [
        {"folder": _FACTS, "key": "epoxy-release", "count": 3, "subject": None},
        {"folder": _FACTS, "key": "media-harvest", "count": 2, "subject": None},
    ]


def test_blocks_are_absent_without_the_options(runner: CliRunner, tmp_path: Path) -> None:
    _make_vault(tmp_path)

    code, raw, _ = _invoke(runner, tmp_path, "--json")
    _, text, _ = _invoke(runner, tmp_path)

    assert code == 0
    payload = json.loads(raw)
    assert "series" not in payload
    assert "name_clusters" not in payload
    assert "Series" not in text
    assert "Name clusters" not in text


def test_accumulation_folder_restricts_the_blocks(runner: CliRunner, tmp_path: Path) -> None:
    _make_vault(tmp_path)

    _, elsewhere, _ = _invoke(
        runner, tmp_path, "--json", "--series-min", "2", "--accumulation-folder", "_memory/other"
    )
    _, here, _ = _invoke(
        runner,
        tmp_path,
        "--json",
        "--series-min",
        "2",
        "--accumulation-folder",
        "_memory/other",
        "--accumulation-folder",
        _FACTS,
    )

    assert json.loads(elsewhere)["series"] == []
    assert json.loads(here)["series"] == [{"folder": _FACTS, "key": "epoxy-release", "count": 3}]


def test_accumulation_folder_alone_is_a_configuration_error(
    runner: CliRunner, tmp_path: Path
) -> None:
    _make_vault(tmp_path)

    code, stdout, stderr = _invoke(runner, tmp_path, "--accumulation-folder", _FACTS)

    assert code == 2
    assert stdout == ""
    assert "--accumulation-folder" in stderr


@pytest.mark.parametrize("option", ["--series-min", "--cluster-min"])
def test_minimum_must_be_at_least_two(runner: CliRunner, tmp_path: Path, option: str) -> None:
    _make_vault(tmp_path)

    code, stdout, _ = _invoke(runner, tmp_path, option, "1")

    assert code == 2
    assert stdout == ""


def test_the_options_do_not_lift_the_missing_sidecar_error(
    runner: CliRunner, tmp_path: Path
) -> None:
    (tmp_path / "note.md").write_text("# Plain\n", encoding="utf-8")

    code, stdout, stderr = _invoke(runner, tmp_path, "--series-min", "2")

    assert code == 2
    assert stdout == ""
    assert stderr


@pytest.mark.parametrize(
    "spelling", ["", "   ", "/abs", r"G:\vault\x", "G:/vault/x", "a/../b", ".."]
)
def test_unsafe_accumulation_folder_is_a_configuration_error(
    runner: CliRunner, tmp_path: Path, spelling: str
) -> None:
    _make_vault(tmp_path)

    code, stdout, stderr = _invoke(
        runner, tmp_path, "--series-min", "2", "--accumulation-folder", spelling
    )

    assert code == 2
    assert stdout == ""
    assert "--accumulation-folder" in stderr


def test_kind_filter_keeps_the_blocks_and_the_exit_code_rule(
    runner: CliRunner, tmp_path: Path
) -> None:
    _make_vault(tmp_path)
    stray = tmp_path / "_memory" / "decisions" / "stray.md"
    stray.parent.mkdir(parents=True)
    stray.write_text("---\ntitle: stray\ntags:\n  - memory/fact\n---\n\nbody\n", encoding="utf-8")

    deviating, raw, _ = _invoke(
        runner, tmp_path, "--json", "--kind", "WRONG_FOLDER", "--series-min", "2"
    )
    filtered_out, clean_raw, _ = _invoke(
        runner, tmp_path, "--json", "--kind", "NAMING", "--series-min", "2"
    )

    assert deviating == 1
    assert json.loads(raw)["series"] == [{"folder": _FACTS, "key": "epoxy-release", "count": 3}]
    assert filtered_out == 0
    assert json.loads(clean_raw)["series"] == [
        {"folder": _FACTS, "key": "epoxy-release", "count": 3}
    ]


def test_freshness_and_accumulation_blocks_render_together(
    runner: CliRunner, tmp_path: Path
) -> None:
    _make_vault(tmp_path)

    code, text, _ = _invoke(
        runner,
        tmp_path,
        "--freshness-days",
        "30",
        "--freshness-by-type",
        "--series-min",
        "2",
        "--cluster-min",
        "2",
    )

    assert code == 0
    for heading in (
        "Freshness (older than 30 days)",
        "Freshness by type",
        "Series (at least 2 notes)",
        "Name clusters (at least 2 notes)",
    ):
        assert heading in text
