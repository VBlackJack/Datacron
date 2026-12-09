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
_CREDENTIAL = "fixture-secret-value"
_SHARED_GROUP = {
    "push": ("push", "workflow_dispatch"),
    "workflow_dispatch": ("push", "workflow_dispatch"),
}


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


def _skipped(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "conclusion": "skipped",
        "runner_id": None,
        "runner_name": None,
        "labels": ["ubuntu-latest"],
        "steps": [],
    }


def _run_48089779922_attempt_1() -> list[dict[str, Any]]:
    """Job names, conclusions and runner shape of run 48089779922 attempt 1 (a tag push)."""
    return [
        _ok("Release quality / Select validation scope"),
        _ok("Release quality / Dependency vulnerability scan"),
        _ok("Release quality / ShellCheck"),
        _ok("Release quality / Declared dependency floors"),
        _ok("Release quality / Invariant gate (Py3.12 / ubuntu-latest)"),
        _ok("Release quality / Invariant gate (Py3.11 / windows-latest)", ["windows-latest"]),
        _ok("Release quality / Invariant gate (Py3.12 / windows-latest)", ["windows-latest"]),
        _ok("Release quality / Invariant gate (Py3.13 / ubuntu-latest)"),
        _ok("Release quality / Invariant gate (Py3.13 / windows-latest)", ["windows-latest"]),
        _never("Release quality / Invariant gate (Py3.12 / macos-latest)"),
        _ok("Release quality / Invariant gate (Py3.11 / ubuntu-latest)"),
        {**_ok("Release quality / Quality gate"), "conclusion": "failure"},
        _skipped("Build Python distributions"),
        _skipped("Publish to PyPI"),
        _skipped("Publish server metadata to the MCP Registry"),
    ]


def test_run_48089779922_attempt_1_is_eligible() -> None:
    ok, reason = retry.eligible(_run_48089779922_attempt_1(), 1)
    assert ok, reason


def test_release_gate_failure_from_a_never_acquired_job_is_eligible() -> None:
    jobs = [
        _ok("Release quality / ShellCheck"),
        _never("Release quality / Invariant gate (Py3.12 / macos-latest)"),
        _gate(),
        _skipped("Build Python distributions"),
    ]
    assert retry.eligible(jobs, 1)[0]


def test_real_shape_with_a_real_failure_is_not_eligible() -> None:
    jobs = _run_48089779922_attempt_1()
    jobs[4] = _failed("Release quality / Invariant gate (Py3.12 / ubuntu-latest)", "ubuntu-latest")
    assert retry.eligible(jobs, 1)[0] is False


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
        # Other conclusions fail closed.
        [_never("Invariant gate"), {**_ok("ShellCheck"), "conclusion": "neutral"}],
        [_never("Invariant gate"), {**_ok("ShellCheck"), "conclusion": "action_required"}],
        [_never("Invariant gate"), {**_ok("ShellCheck"), "conclusion": "stale"}],
        # A cancelled gate means the run was cancelled, not that a runner was missing.
        [_never("Invariant gate"), _gate("cancelled")],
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
    assert retry.eligible(jobs, 3)[0]
    assert retry.eligible(jobs, 4)[0] is False
    assert retry.eligible(jobs, 2, max_attempt=2)[0] is False


class _FakeApi:
    """Answers the three GET endpoints the script uses and checks the query; no network.

    ``newest`` maps an event name to the id of the newest run of that event. A query for an
    event that is not a key is a test failure, as is any other branch or page size.
    """

    def __init__(
        self,
        run: dict[str, Any],
        newest: int | dict[str, int],
        jobs: list[dict[str, Any]],
    ) -> None:
        self.run = run
        group = _SHARED_GROUP.get(run["event"], (run["event"],))
        self.newest = newest if isinstance(newest, dict) else dict.fromkeys(group, newest)
        self.jobs = jobs
        self.calls: list[str] = []
        self.events_queried: list[str] = []

    def __call__(self, path: str) -> Any:
        self.calls.append(path)
        if "/attempts/" in path:
            return {"total_count": len(self.jobs), "jobs": self.jobs}
        if "/workflows/" in path:
            assert path.startswith(
                f"/repos/{_REPO}/actions/workflows/{self.run['workflow_id']}/runs?"
            )
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            assert query["branch"] == [self.run["head_branch"]]
            assert query["per_page"] == [str(retry.NEWEST_RUN_PER_PAGE)]
            (event,) = query["event"]
            self.events_queried.append(event)
            assert event in self.newest, f"unexpected event query {event!r}"
            return {"workflow_runs": [{"id": self.newest[event]}]}
        assert path == f"/repos/{_REPO}/actions/runs/{self.run['id']}"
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
    assert "a newer push run exists" in decision.reason


def test_decide_queries_push_and_dispatch_for_a_push_run() -> None:
    api = _FakeApi(_run(), 100, _JOBS)
    assert retry.decide(api, _REPO, 100, 1, 3).rerun
    assert sorted(api.events_queried) == ["push", "workflow_dispatch"]


def test_decide_skips_when_a_dispatch_run_is_newer_than_a_failed_push_run() -> None:
    run = _run(head_branch="v2026.1208.01")
    api = _FakeApi(run, {"push": 100, "workflow_dispatch": 101}, _JOBS)
    decision = retry.decide(api, _REPO, 100, 1, 3)
    assert decision.rerun is False
    assert "workflow_dispatch" in decision.reason
    assert not any("/attempts/" in call for call in api.calls)


def test_decide_skips_when_a_push_run_is_newer_than_a_failed_dispatch_run() -> None:
    api = _FakeApi(_run(event="workflow_dispatch"), {"push": 101, "workflow_dispatch": 100}, _JOBS)
    assert retry.decide(api, _REPO, 100, 1, 3).rerun is False


def test_decide_ignores_an_older_run_of_the_other_event() -> None:
    api = _FakeApi(_run(), {"push": 100, "workflow_dispatch": 99}, _JOBS)
    assert retry.decide(api, _REPO, 100, 1, 3).rerun


def test_decide_queries_only_pull_request_for_a_pull_request_run() -> None:
    api = _FakeApi(_run(event="pull_request", head_branch="fix/x"), 100, _JOBS)
    assert retry.decide(api, _REPO, 100, 1, 3).rerun
    assert api.events_queried == ["pull_request"]


@pytest.mark.parametrize("event", ["schedule", "release", "workflow_run", "issues"])
def test_decide_skips_any_other_event(event: str) -> None:
    api = _FakeApi(_run(event=event), 100, _JOBS)
    decision = retry.decide(api, _REPO, 100, 1, 3)
    assert decision.rerun is False
    assert api.events_queried == []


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
    condition = str(job["if"])
    assert "github.event.workflow_run.conclusion == 'failure'" in condition
    assert "cancelled" not in condition
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in condition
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
            assert step["with"]["persist-credentials"] is False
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


class _Http:
    """Stands in for the HTTP layer of the script and records every request."""

    def __init__(self, run: dict[str, Any], newest_id: int, jobs: list[dict[str, Any]]) -> None:
        self.get = _FakeApi(run, newest_id, jobs)
        self.posts: list[str] = []

    def __call__(self, method: str, path: str, auth: str) -> Any:
        assert auth == _CREDENTIAL
        if method == "POST":
            self.posts.append(path)
            return {}
        assert method == "GET"
        return self.get(path)


def _main(
    monkeypatch: pytest.MonkeyPatch,
    http: _Http,
    argv: list[str],
    env: dict[str, str] | None = None,
) -> int:
    for name in ("RUN_ID", "RUN_ATTEMPT", "REPOSITORY", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GH_TOKEN", _CREDENTIAL)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(retry, "_request", http)
    return int(retry.main(argv))


_ARGS = ["--repository", _REPO, "--run-id", "100", "--attempt", "1"]
_RERUN_PATH = f"/repos/{_REPO}/actions/runs/100/rerun-failed-jobs"


def test_main_posts_exactly_one_rerun(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    http = _Http(_run(), 100, _JOBS)
    assert _main(monkeypatch, http, _ARGS) == 0
    assert http.posts == [_RERUN_PATH]
    out = capsys.readouterr().out
    assert out.index("decision: rerun") < out.index("outcome:")
    assert _CREDENTIAL not in out


def test_main_reads_the_run_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    http = _Http(_run(), 100, _JOBS)
    env = {"RUN_ID": "100", "RUN_ATTEMPT": "1", "REPOSITORY": _REPO}
    assert _main(monkeypatch, http, [], env) == 0
    assert http.posts == [_RERUN_PATH]


def test_main_writes_the_step_summary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    http = _Http(_run(), 100, _JOBS)
    assert _main(monkeypatch, http, _ARGS, {"GITHUB_STEP_SUMMARY": str(summary)}) == 0
    text = summary.read_text(encoding="utf-8")
    assert "decision: rerun" in text
    assert _CREDENTIAL not in text


def test_main_does_not_post_on_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    http = _Http(_run(), 101, _JOBS)
    assert _main(monkeypatch, http, _ARGS) == 0
    assert http.posts == []


def test_main_does_not_post_on_dry_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    http = _Http(_run(), 100, _JOBS)
    assert _main(monkeypatch, http, [*_ARGS, "--dry-run"]) == 0
    assert http.posts == []
    assert "dry run" in capsys.readouterr().out


def test_main_does_not_post_at_the_attempt_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    http = _Http(_run(run_attempt=4), 100, _JOBS)
    argv = ["--repository", _REPO, "--run-id", "100", "--attempt", "4"]
    assert _main(monkeypatch, http, argv) == 0
    assert http.posts == []


@pytest.mark.parametrize("missing", ["RUN_ID", "RUN_ATTEMPT", "REPOSITORY"])
def test_main_exits_2_when_the_environment_is_incomplete(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    env = {"RUN_ID": "100", "RUN_ATTEMPT": "1", "REPOSITORY": _REPO}
    del env[missing]
    http = _Http(_run(), 100, _JOBS)
    assert _main(monkeypatch, http, [], env) == 2
    assert http.posts == []
    assert http.get.calls == []


def test_main_reports_the_decision_before_a_failed_post(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    http = _Http(_run(), 100, _JOBS)

    def failing(method: str, path: str, auth: str) -> Any:
        if method == "POST":
            raise retry.ApiError("POST failed")
        return http(method, path, auth)

    monkeypatch.setattr(retry, "_request", failing)
    for name in ("RUN_ID", "RUN_ATTEMPT", "REPOSITORY", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GH_TOKEN", _CREDENTIAL)
    assert retry.main(_ARGS) == 1
    captured = capsys.readouterr()
    assert "decision: rerun" in captured.out
    assert "outcome:" not in captured.out
    assert "POST failed" in captured.err
