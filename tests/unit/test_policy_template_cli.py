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
"""CLI tests for ``datacron policy`` and ``datacron template`` validation/schema commands."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.cli import app
from datacron.core.config import reset_settings_cache
from datacron.core.policy import ENV_POLICY_FILE


def test_policy_validate_show_and_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()

    schema_res = runner.invoke(app, ["policy", "schema"])
    assert schema_res.exit_code == 0, schema_res.output
    schema = json.loads(schema_res.stdout)
    assert "force_read_only" in schema["properties"]
    assert "block_secret_writes" in schema["properties"]

    good_policy = tmp_path / "policy.yaml"
    good_policy.write_text(
        "policy_version: 1\nforce_read_only: true\nblock_secret_writes: true\n",
        encoding="utf-8",
    )
    ok_res = runner.invoke(app, ["policy", "validate", str(good_policy), "--json"])
    assert ok_res.exit_code == 0, ok_res.output
    ok_payload = json.loads(ok_res.stdout)
    assert ok_payload["valid"] is True
    assert ok_payload["enforced"]["force_read_only"] is True
    assert ok_payload["enforced"]["block_secret_writes"] is True

    redos_policy = tmp_path / "redos.yaml"
    redos_policy.write_text(
        'policy_version: 1\nextra_secret_redaction_patterns:\n  - "(a+)+"\n',
        encoding="utf-8",
    )
    bad_res = runner.invoke(app, ["policy", "validate", str(redos_policy), "--json"])
    assert bad_res.exit_code == 1
    assert json.loads(bad_res.stdout)["valid"] is False

    monkeypatch.setenv(ENV_POLICY_FILE, str(good_policy))
    reset_settings_cache()
    try:
        show_res = runner.invoke(app, ["policy", "show", "--json"])
        assert show_res.exit_code == 0, show_res.output
        show_payload = json.loads(show_res.stdout)
        assert show_payload["active"] is True
        assert show_payload["enforced"]["force_read_only"] is True
    finally:
        reset_settings_cache()


def test_template_validate_and_schema(tmp_path: Path) -> None:
    runner = CliRunner()

    schema_res = runner.invoke(app, ["template", "schema"])
    assert schema_res.exit_code == 0, schema_res.output
    schema = json.loads(schema_res.stdout)
    assert "template_version" in schema["properties"]
    assert "organization" in schema["properties"]

    good_template = tmp_path / "team.yaml"
    good_template.write_text(
        "\n".join(
            [
                "template_version: 1",
                "name: Core Team",
                "preset: enterprise-readonly",
                "excluded_folders:",
                "  - .git",
                "  - _scratch",
            ]
        ),
        encoding="utf-8",
    )
    ok_res = runner.invoke(app, ["template", "validate", str(good_template), "--json"])
    assert ok_res.exit_code == 0, ok_res.output
    ok_payload = json.loads(ok_res.stdout)
    assert ok_payload["valid"] is True
    assert ok_payload["preset"] == "enterprise-readonly"
    assert ok_payload["vault_config_keys"] == ["excluded_folders"]

    bad_template = tmp_path / "bad.yaml"
    bad_template.write_text("template_version: 99\n", encoding="utf-8")
    bad_res = runner.invoke(app, ["template", "validate", str(bad_template), "--json"])
    assert bad_res.exit_code == 1
    assert json.loads(bad_res.stdout)["valid"] is False
