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
"""Unit and CLI tests for the self-contained ``datacron demo`` walkthrough."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.cli import app


def test_demo_cli_runs_four_steps_and_cleans_sandbox() -> None:
    runner = CliRunner()

    result = runner.invoke(app, ["demo", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["cleaned_up"] is True
    assert not Path(payload["sandbox_path"]).exists()
    steps = {step["step"]: step for step in payload["steps"]}
    assert list(steps) == ["confined_write", "grounded_recall", "audit_tracking", "inbox_revert"]
    assert all(step["ok"] is True for step in steps.values())
    assert steps["grounded_recall"]["highlights"]["freshness_status"] == "stale"
    assert steps["grounded_recall"]["highlights"]["secret_redacted"] is True
    assert steps["inbox_revert"]["highlights"]["restored_matches_original"] is True


def test_demo_keep_dir_preserves_sandbox_and_ignores_caller_env(tmp_path: Path) -> None:
    keep_dir = tmp_path / "demo-kept"
    old_ro = os.environ.get("DATACRON_READ_ONLY")
    os.environ["DATACRON_READ_ONLY"] = "true"
    try:
        runner = CliRunner()
        result = runner.invoke(app, ["demo", "--keep-dir", str(keep_dir)])
    finally:
        if old_ro is None:
            os.environ.pop("DATACRON_READ_ONLY", None)
        else:
            os.environ["DATACRON_READ_ONLY"] = old_ro

    assert result.exit_code == 0, result.output
    assert keep_dir.is_dir()
    assert (keep_dir / "vault" / ".datacron" / "VAULT.yaml").is_file()
    assert "[OK] confined_write:" in result.stdout

    # Reusing a non-empty --keep-dir fails cleanly instead of ConfigCasConflictError traceback.
    runner = CliRunner()
    reuse_res = runner.invoke(app, ["demo", "--keep-dir", str(keep_dir)])
    assert reuse_res.exit_code != 0
    assert "Traceback" not in reuse_res.output


def test_demo_reports_clean_error_when_system_policy_blocks_demo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import datacron.core.policy as policy_mod
    from datacron.core.config import reset_settings_cache

    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text("policy_version: 1\nblock_secret_writes: true\n", encoding="utf-8")
    monkeypatch.setattr(policy_mod, "default_system_policy_path", lambda: policy_file)
    reset_settings_cache()
    try:
        runner = CliRunner()
        res = runner.invoke(app, ["demo"])
        assert res.exit_code != 0
        assert "Traceback" not in res.output
        assert "policy" in res.output.lower()
    finally:
        reset_settings_cache()
