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
"""Regression tests for 2026-12-12 audit Lot 6 (CI workflows and bilingual docs)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def _load_workflow(name: str) -> dict[Any, Any]:
    loaded = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _workflow_triggers(wf: dict[Any, Any]) -> dict[str, Any]:
    triggers = wf.get("on", wf.get(True))
    assert isinstance(triggers, dict)
    return triggers


def test_all_ci_release_and_publish_jobs_declare_timeouts_and_controls() -> None:
    """P2-25 / P2-26: every workflow job has timeout-minutes, wheel smoke, schedule, wide paths."""
    for name in ("ci.yml", "release.yml", "publish-pypi.yml", "runtime-validation.yml"):
        wf = _load_workflow(name)
        for job_name, job in wf["jobs"].items():
            if "uses" in job:
                continue
            assert "timeout-minutes" in job, f"{name}:{job_name} missing timeout-minutes"

    ci = _load_workflow("ci.yml")
    assert "schedule" in _workflow_triggers(ci)

    publish_text = (WORKFLOWS / "publish-pypi.yml").read_text(encoding="utf-8")
    assert "Smoke-test built wheel in clean environment" in publish_text
    assert "datacron-mcp" in publish_text

    runtime = _load_workflow("runtime-validation.yml")
    assert "src/datacron/**" in _workflow_triggers(runtime)["pull_request"]["paths"]

    release_text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "cp LICENSE dist-artifacts/LICENSE" in release_text
    assert "cp packaging/THIRD-PARTY-NOTICES.txt dist-artifacts/THIRD-PARTY-NOTICES.txt" in (
        release_text
    )


def test_bilingual_docs_accuracy_mcp_version_and_french_accents() -> None:
    """P2-24 / P3-19: setup ripgrep note, mcp 2.3.0 metadata, and French AZERTY accents."""
    en_setup = (ROOT / "docs" / "en" / "setup.md").read_text(encoding="utf-8")
    fr_setup = (ROOT / "docs" / "fr" / "setup.md").read_text(encoding="utf-8")
    assert "does not include ripgrep" not in en_setup
    assert "n'inclut pas ripgrep" not in fr_setup

    for lang in ("en", "fr"):
        for doc in ("architecture.md", "operational-health.md", "spec.md", "user-guide.md"):
            header = (ROOT / "docs" / lang / doc).read_text(encoding="utf-8")[:300]
            assert "mcp 2.3.0" in header

    fr_fresh = (ROOT / "docs" / "fr" / "freshness-contract-v1.md").read_text(encoding="utf-8")
    assert "Contrat de fraîcheur v1" in fr_fresh
    assert "Fenêtre de fraîcheur" in fr_fresh
