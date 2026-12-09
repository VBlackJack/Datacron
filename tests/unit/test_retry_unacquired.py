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
"""The retry of never-acquired macOS runners must fail closed."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.parse
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

_ROOT = Path(__file__).parents[2]
_WORKFLOWS = _ROOT / ".github" / "workflows"
_SHA = re.compile(r"@[0-9a-f]{40}(\s|$)")
_REPO = "VBlackJack/Datacron"
_FULL_PAGE = 100


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "retry_unacquired", _ROOT / "scripts" / "retry_unacquired.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


retry = _load_script()


def _workflow(name: str) -> dict[Any, Any]:
    loaded = yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _trigger(workflow: dict[Any, Any]) -> dict[str, Any]:
    # YAML 1.1 reads the bare key "on" as the boolean True.
    trigger = workflow["on"] if "on" in workflow else workflow[True]
    assert isinstance(trigger, dict)
    return trigger


def _ok(name: str, labels: list[str] | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "conclusion": "success",
        "runner_id": 7,
        "runner_name": "GitHub Actions 7",
        "labels": labels or ["ubuntu-latest"],
        "steps": [{"name": "Set up job", "conclusion": "success"}],
    }


def _never(name: str, label: str = "macos-latest") -> dict[str, Any]:
    return {
        "name": name,
        "conclusion": "cancelled",
        "runner_id": 0,
        "runner_name": "",
        "labels": [label],
        "steps": [],
    }


def _gate(conclusion: str = "failure") -> dict[str, Any]:
    return {**_ok("Quality gate"), "conclusion": conclusion}


def _failed(name: str, label: str = "macos-latest") -> dict[str, Any]:
    return {
        "name": name,
        "conclusion": "failure",
        "runner_id": 12,
        "runner_name": "GitHub Actions 12",
        "labels": [label],
        "steps": [{"name": "Run tests", "conclusion": "failure"}],
    }


def test_run_48089779922_attempt_1_is_eligible() -> None:
    jobs = [
        _ok("Scope"),
        _ok("Invariant gate (Py3.11 / ubuntu-latest)"),
        _never("Invariant gate (Py3.12 / macos-latest)"),
        _ok("ShellCheck"),
        _gate(),
    ]
    ok, reason = retry.eligible(jobs, 1)
    assert ok, reason


def test_release_style_never_acquired_only_is_eligible() -> None:
    jobs = [_ok("Build executable (windows-latest)"), _never("Build executable (macos-latest)")]
    assert retry.eligible(jobs, 1)[0]


@pytest.mark.parametrize(
    "jobs",
    [
        # Real failures with macOS steps present (run 47644042911 shape).
        [_failed("Invariant gate (Py3.11 / macos-latest)"), _gate()],
        # Real Windows failure (run 47792326754 shape).
        [_failed("Invariant gate (Py3.12 / windows-latest)", "windows-latest"), _gate()],
        # A never-acquired runner next to a real failure.
        [_never("Invariant gate (Py3.12 / macos-latest)"), _failed("ShellCheck", "ubuntu-latest")],
        # Cancelled, but it ran steps.
        [{**_never("Invariant gate (Py3.12 / macos-latest)"), "steps": [{"name": "Set up job"}]}],
        # Cancelled, but a runner was assigned.
        [{**_never("Invariant gate (Py3.12 / macos-latest)"), "runner_id": 9}],
        [{**_never("Invariant gate (Py3.12 / macos-latest)"), "runner_name": "GitHub Actions 9"}],
        # Never acquired, but not macOS.
        [_never("Invariant gate (Py3.12 / ubuntu-latest)", "ubuntu-latest"), _gate()],
        # Mixed labels are not on the macOS allowlist.
        [{**_never("x"), "labels": ["macos-latest", "self-hosted"]}],
        # No never-acquired job at all.
        [_ok("Scope"), _gate()],
        # Unexpected job states fail closed.
        [_never("Invariant gate"), {**_ok("ShellCheck"), "conclusion": None}],
        [_never("Invariant gate"), {**_ok("ShellCheck"), "conclusion": "timed_out"}],
        # Missing fields fail closed.
        [{"name": "Invariant gate", "conclusion": "cancelled"}],
        [],
    ],
)
def test_not_eligible(jobs: list[dict[str, Any]]) -> None:
    assert retry.eligible(jobs, 1)[0] is False


def test_attempt_cap() -> None:
    jobs = [_never("Invariant gate (Py3.12 / macos-latest)"), _gate()]
    assert retry.eligible(jobs, 2)[0]
    assert retry.eligible(jobs, 3)[0] is False
    assert retry.eligible(jobs, 2, max_attempt=2)[0] is False


class _FakeApi:
    """Answers the three GET endpoints the script uses; no network."""

    def __init__(self, run: dict[str, Any], newest_id: int, jobs: list[dict[str, Any]]) -> None:
        self.run = run
        self.newest_id = newest_id
        self.jobs = jobs
        self.calls: list[str] = []

    def __call__(self, path: str) -> Any:
        self.calls.append(path)
        if "/attempts/" in path:
            return {"total_count": len(self.jobs), "jobs": self.jobs}
        if "/workflows/" in path:
            return {"workflow_runs": [{"id": self.newest_id}]}
        return self.run


def _run(**overrides: Any) -> dict[str, Any]:
    return {
        "id": 100,
        "run_attempt": 1,
        "workflow_id": 5,
        "event": "push",
        "head_branch": "main",
        "head_repository": {"full_name": _REPO},
        **overrides,
    }


_JOBS = [_never("Invariant gate (Py3.12 / macos-latest)"), _gate()]


def test_decide_reruns_the_newest_same_repository_run() -> None:
    decision = retry.decide(_FakeApi(_run(), 100, _JOBS), _REPO, 100, 1, 3)
    assert decision.rerun, decision.reason


def test_decide_skips_a_fork_run() -> None:
    api = _FakeApi(_run(head_repository={"full_name": "someone/Datacron"}), 100, _JOBS)
    decision = retry.decide(api, _REPO, 100, 1, 3)
    assert decision.rerun is False
    assert "fork" in decision.reason
    assert not any("/attempts/" in call for call in api.calls)


def test_decide_skips_a_deleted_fork() -> None:
    api = _FakeApi(_run(head_repository=None), 100, _JOBS)
    assert retry.decide(api, _REPO, 100, 1, 3).rerun is False


def test_decide_skips_when_a_newer_run_exists() -> None:
    decision = retry.decide(_FakeApi(_run(), 101, _JOBS), _REPO, 100, 1, 3)
    assert decision.rerun is False
    assert "newer run" in decision.reason


def test_decide_skips_a_superseded_attempt() -> None:
    api = _FakeApi(_run(run_attempt=2), 100, _JOBS)
    decision = retry.decide(api, _REPO, 100, 1, 3)
    assert decision.rerun is False
    assert "latest attempt" in decision.reason
    assert not any("/attempts/" in call for call in api.calls)


def test_jobs_are_paginated() -> None:
    pages = {1: [_ok(f"job {i}") for i in range(_FULL_PAGE)], 2: [_never("Build (macos-latest)")]}

    def get(path: str) -> Any:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        return {"total_count": _FULL_PAGE + 1, "jobs": pages[int(query["page"][0])]}

    assert len(retry.fetch_jobs(get, _REPO, 100, 1)) == _FULL_PAGE + 1


def _steps_of(workflow: dict[Any, Any]) -> list[dict[str, Any]]:
    return [step for job in workflow["jobs"].values() for step in job["steps"]]


def test_workflow_listens_to_the_three_pipelines() -> None:
    trigger = _trigger(_workflow("retry-unacquired.yml"))["workflow_run"]
    expected = [_workflow(name)["name"] for name in ("ci.yml", "publish-pypi.yml", "release.yml")]
    assert trigger["workflows"] == expected
    assert trigger["types"] == ["completed"]


def test_workflow_permissions_are_minimal() -> None:
    workflow = _workflow("retry-unacquired.yml")
    assert workflow["permissions"] == {}
    assert list(workflow["jobs"]) == ["retry"]
    job = workflow["jobs"]["retry"]
    assert job["permissions"] == {"actions": "write"}
    assert job["if"] == "github.event.workflow_run.conclusion == 'failure'"
    assert job["timeout-minutes"] == 5
    assert job["concurrency"]["cancel-in-progress"] is False
    assert "workflow_run.id" in job["concurrency"]["group"]


def test_workflow_pins_every_action_and_never_checks_out_the_event() -> None:
    steps = _steps_of(_workflow("retry-unacquired.yml"))
    uses = [step["uses"] for step in steps if "uses" in step]
    assert uses
    text = (_WORKFLOWS / "retry-unacquired.yml").read_text(encoding="utf-8")
    pinned = [line for line in text.splitlines() if "uses:" in line]
    assert len(pinned) == len(uses)
    assert all(_SHA.search(line) for line in pinned), pinned
    for step in steps:
        if str(step.get("uses", "")).startswith("actions/checkout"):
            assert "ref" not in step.get("with", {})
    assert "head_sha" not in text


def test_workflow_never_interpolates_event_text_in_a_script() -> None:
    for step in _steps_of(_workflow("retry-unacquired.yml")):
        script = step.get("run", "")
        assert "${{ github.event.workflow_run.head_" not in script
        assert "${{" not in script


def test_gate_job_keeps_the_name_the_script_looks_for() -> None:
    assert _workflow("ci.yml")["jobs"]["quality-gate"]["name"] == "Quality gate"


@pytest.mark.parametrize("result", ["abandoned", "failure", "cancelled"])
def test_gate_fails_closed_on_abandoned_dependencies(result: str) -> None:
    gate = _workflow("ci.yml")["jobs"]["quality-gate"]
    command = shlex.split(gate["steps"][0]["run"])
    needs = {name: {"result": "success"} for name in gate["needs"]}
    needs["lint-type-test"]["result"] = result
    process = subprocess.run(
        [sys.executable, *command[1:]],
        env={**os.environ, "RESULTS": json.dumps(needs)},
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert process.returncode != 0
