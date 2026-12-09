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
"""Rerun a workflow run whose only failure is a hosted macOS runner never acquired.

GitHub sometimes never hands a hosted macOS runner to a job: the job is cancelled
about fifteen minutes later with no runner and no step. Everything else in the run
is fine, so a rerun of the failed jobs is safe. This script decides, from the jobs
API only, whether that is the only thing that went wrong, and reruns the failed
jobs when it is. It fails closed: any real failure, any unexpected shape, a fork
run, a run that is no longer the newest of its branch, or an attempt at the cap
means no rerun.

Standard library only. The token is read from ``GH_TOKEN`` and is never printed.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

API_HOST = "api.github.com"
API_VERSION = "2022-11-28"
HTTP_TIMEOUT_SECONDS = 30
PAGE_SIZE = 100
DEFAULT_MAX_ATTEMPT = 3
EXIT_API_ERROR = 1
EXIT_USAGE_ERROR = 2
MACOS_LABEL_PREFIX = "macos-"
GATE_JOB_SUFFIX = "Quality gate"
CONCLUSION_SUCCESS = "success"
CONCLUSION_SKIPPED = "skipped"
CONCLUSION_FAILURE = "failure"
CONCLUSION_CANCELLED = "cancelled"
OK_CONCLUSIONS = frozenset({CONCLUSION_SUCCESS, CONCLUSION_SKIPPED})
NEWEST_RUN_PER_PAGE = 1
HTTP_SUCCESS_FLOOR = 200
HTTP_SUCCESS_CEILING = 300
# Concurrency groups are keyed on the ref: push and workflow_dispatch runs of one ref share a
# group and can cancel each other, while pull_request runs have a ref of their own.
_CONCURRENCY_EVENTS: Mapping[str, tuple[str, ...]] = {
    "push": ("push", "workflow_dispatch"),
    "workflow_dispatch": ("push", "workflow_dispatch"),
    "pull_request": ("pull_request",),
}

Job = Mapping[str, Any]
Getter = Callable[[str], Any]


@dataclass(frozen=True)
class Decision:
    """Outcome of an analysis: rerun or skip, with the reason."""

    rerun: bool
    reason: str


class ApiError(RuntimeError):
    """A GitHub API call failed."""


def is_never_acquired(job: Job) -> bool:
    """True for a job that was cancelled without ever getting a hosted macOS runner."""
    labels = job.get("labels")
    if not isinstance(labels, list) or not labels:
        return False
    if not all(isinstance(label, str) and label.startswith(MACOS_LABEL_PREFIX) for label in labels):
        return False
    steps = job.get("steps")
    return (
        job.get("conclusion") == CONCLUSION_CANCELLED
        and job.get("runner_id") in (0, None)
        and job.get("runner_name") in ("", None)
        and isinstance(steps, list)
        and not steps
    )


def _is_failed_gate(job: Job) -> bool:
    name = job.get("name")
    return (
        isinstance(name, str)
        and name.endswith(GATE_JOB_SUFFIX)
        and job.get("conclusion") == CONCLUSION_FAILURE
    )


def eligible(
    jobs: Sequence[Job], attempt: int, max_attempt: int = DEFAULT_MAX_ATTEMPT
) -> tuple[bool, str]:
    """Decide from the jobs of one attempt whether a rerun of the failed jobs is safe."""
    if attempt >= max_attempt:
        return False, f"attempt {attempt} reached the cap of {max_attempt}"
    never_acquired = [job for job in jobs if is_never_acquired(job)]
    if not never_acquired:
        return False, "no job was a never-acquired hosted macOS runner"
    for job in jobs:
        if (
            job.get("conclusion") in OK_CONCLUSIONS
            or is_never_acquired(job)
            or _is_failed_gate(job)
        ):
            continue
        return False, (
            f"job {job.get('name')!r} has conclusion {job.get('conclusion')!r} "
            "and is not a never-acquired runner"
        )
    names = ", ".join(str(job.get("name")) for job in never_acquired)
    return True, f"only never-acquired macOS runners failed: {names}"


def _same_repository(run: Mapping[str, Any], repository: str) -> bool:
    head = run.get("head_repository")
    full_name = head.get("full_name") if isinstance(head, Mapping) else None
    return isinstance(full_name, str) and full_name.lower() == repository.lower()


def check_run(get: Getter, repository: str, run_id: int, attempt: int) -> Decision | None:
    """Run-level guards. Return a skip decision, or None when the run may be retried."""
    run = get(f"/repos/{repository}/actions/runs/{run_id}")
    if not _same_repository(run, repository):
        return Decision(False, "run comes from a fork or an unknown head repository")
    if run.get("run_attempt") != attempt:
        return Decision(False, f"attempt {attempt} is not the latest attempt of the run")
    workflow_id = run.get("workflow_id")
    event = run.get("event")
    branch = run.get("head_branch")
    if not workflow_id or not event or not branch:
        return Decision(False, "run lacks a workflow, an event or a branch to compare")
    events = _CONCURRENCY_EVENTS.get(event)
    if events is None:
        return Decision(False, f"event {event!r} is not retried")
    for queried in events:
        reason = _stale_reason(get, repository, workflow_id, branch, queried, event, run_id)
        if reason is not None:
            return Decision(False, reason)
    return None


def _stale_reason(
    get: Getter,
    repository: str,
    workflow_id: int,
    branch: str,
    queried: str,
    own_event: str,
    run_id: int,
) -> str | None:
    """Why the newest run of ``queried`` events on this branch rules out a rerun, if it does."""
    query = urllib.parse.urlencode(
        {"branch": branch, "event": queried, "per_page": NEWEST_RUN_PER_PAGE}
    )
    newest = get(f"/repos/{repository}/actions/workflows/{workflow_id}/runs?{query}")
    runs = newest.get("workflow_runs") if isinstance(newest, Mapping) else None
    newest_id = runs[0].get("id") if runs else None
    if queried == own_event and newest_id is None:
        return "the run is missing from the newest runs of its branch"
    if isinstance(newest_id, int) and newest_id > run_id:
        return f"a newer {queried} run exists for this branch ({newest_id})"
    return None


def fetch_jobs(get: Getter, repository: str, run_id: int, attempt: int) -> list[Job]:
    """All jobs of one attempt, following pagination."""
    jobs: list[Job] = []
    page = 1
    while True:
        query = urllib.parse.urlencode({"per_page": PAGE_SIZE, "page": page})
        base = f"/repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs"
        payload = get(f"{base}?{query}")
        batch = payload.get("jobs", [])
        jobs.extend(batch)
        total = payload.get("total_count", len(jobs))
        if not batch or len(jobs) >= total:
            return jobs
        page += 1


def decide(get: Getter, repository: str, run_id: int, attempt: int, max_attempt: int) -> Decision:
    """Full decision: cheap cap check, run-level guards, then the jobs analysis."""
    if attempt >= max_attempt:
        return Decision(False, f"attempt {attempt} reached the cap of {max_attempt}")
    skipped = check_run(get, repository, run_id, attempt)
    if skipped is not None:
        return skipped
    ok, reason = eligible(fetch_jobs(get, repository, run_id, attempt), attempt, max_attempt)
    return Decision(ok, reason)


def _request(method: str, path: str, token: str) -> Any:
    connection = http.client.HTTPSConnection(API_HOST, timeout=HTTP_TIMEOUT_SECONDS)
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": "datacron-retry-unacquired",
    }
    try:
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        body = response.read()
    except (OSError, http.client.HTTPException) as exc:
        raise ApiError(f"{method} {path.partition('?')[0]} failed: {type(exc).__name__}") from exc
    finally:
        connection.close()
    if not HTTP_SUCCESS_FLOOR <= response.status < HTTP_SUCCESS_CEILING:
        raise ApiError(f"{method} {path.partition('?')[0]} returned HTTP {response.status}")
    return json.loads(body) if body else {}


def _emit(lines: Sequence[str]) -> None:
    """Write lines to stdout and, when set, to the GitHub step summary."""
    print("\n".join(lines))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("### Retry of unacquired runners\n\n- " + "\n- ".join(lines) + "\n")


def _env_int(value: int | None, name: str) -> int | None:
    if value is not None:
        return value
    raw = os.environ.get(name)
    return int(raw) if raw and raw.isdigit() else None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, help="falls back to RUN_ID")
    parser.add_argument("--attempt", type=int, help="falls back to RUN_ATTEMPT")
    parser.add_argument("--repository", help="owner/name, falls back to REPOSITORY")
    parser.add_argument("--max-attempt", type=int, default=DEFAULT_MAX_ATTEMPT)
    parser.add_argument("--dry-run", action="store_true", help="decide but never rerun")
    args = parser.parse_args(argv)
    run_id = _env_int(args.run_id, "RUN_ID")
    attempt = _env_int(args.attempt, "RUN_ATTEMPT")
    repository = args.repository or os.environ.get("REPOSITORY", "")
    token = os.environ.get("GH_TOKEN", "")
    if run_id is None or attempt is None or "/" not in repository or not token:
        print("usage error: run id, attempt, repository and GH_TOKEN are required", file=sys.stderr)
        return EXIT_USAGE_ERROR
    try:
        decision = decide(
            lambda path: _request("GET", path, token),
            repository,
            run_id,
            attempt,
            args.max_attempt,
        )
        action = "rerun" if decision.rerun else "skip"
        if decision.rerun and args.dry_run:
            action = "rerun (dry run, nothing sent)"
        # The decision is recorded before the POST so it survives a failed request.
        _emit([f"decision: {action}", f"reason: {decision.reason}"])
        if decision.rerun and not args.dry_run:
            _request("POST", f"/repos/{repository}/actions/runs/{run_id}/rerun-failed-jobs", token)
            _emit(["outcome: rerun of the failed jobs requested"])
    except (ApiError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_API_ERROR
    return 0


if __name__ == "__main__":
    sys.exit(main())
