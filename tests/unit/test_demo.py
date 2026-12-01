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
