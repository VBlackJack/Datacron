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
"""The installer check cannot be silenced, and setup never hands datacron a console.

Run 51219638158 was cut by the job limit after 27 minutes in one step, with no
report and no log. These tests replace the installer by stand-ins: nothing is
installed.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import pytest
import yaml

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_VALIDATOR: Final[Path] = _REPO_ROOT / "scripts" / "verify_windows_install.py"
_WORKFLOW: Final[Path] = _REPO_ROOT / ".github" / "workflows" / "runtime-validation.yml"
_INSTALLER: Final[Path] = _REPO_ROOT / "packaging" / "windows" / "datacron-installer.iss"
_STAND_IN_SECONDS: Final[int] = 60
_LIMIT_SECONDS: Final[int] = 5


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_windows_limits", _VALIDATOR)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run_main(
    module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scenarios: list[tuple[str, Callable[[Any], dict[str, Any]]]],
    *options: str,
) -> tuple[int, Path]:
    """Run ``main`` over stand-in scenarios, with the machine left alone."""
    installer = tmp_path / "setup.exe"
    installer.write_bytes(b"stand-in")
    report = tmp_path / "evidence.json"
    monkeypatch.setattr(module, "installation_guard", lambda _allow: None)
    monkeypatch.setattr(module, "_clean_environment", lambda: {"PATH": ""})
    monkeypatch.setattr(module, "_forget_installer_state", dict)
    monkeypatch.setattr(module, "_select_scenarios", lambda _arguments: (scenarios, {}))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "verify",
            "--installer",
            str(installer),
            "--sha256",
            hashlib.sha256(b"stand-in").hexdigest(),
            "--report",
            str(report),
            *options,
        ],
    )
    return module.main(), report


def test_a_run_that_is_cut_leaves_every_unrun_scenario_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    seen: list[dict[str, Any]] = []

    def cut(_context: Any) -> dict[str, Any]:
        seen.append(json.loads((tmp_path / "evidence.json").read_text(encoding="utf-8")))
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _run_main(
            module,
            monkeypatch,
            tmp_path,
            [("first", lambda _c: {}), ("second", cut), ("third", lambda _c: {})],
        )

    (report,) = seen
    assert report["scenarios"]["first"]["passed"] is True
    assert report["failed"] == ["second", "third"]
    assert "not run" in report["scenarios"]["third"]["error"]


def test_each_scenario_prints_its_start_and_its_duration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _module()

    code, _report = _run_main(module, monkeypatch, tmp_path, [("only", lambda _c: {})])

    printed = capsys.readouterr().out
    assert code == 0
    assert "scenario only: start" in printed
    assert re.search(r"scenario only: end after \d+\.\d s, passed", printed)


def test_the_total_limit_fails_every_scenario_it_does_not_reach(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    ran: list[str] = []

    def slow(_context: Any) -> dict[str, Any]:
        time.sleep(1.2)
        return {}

    def later(_context: Any) -> dict[str, Any]:
        ran.append("later")
        return {}

    code, report = _run_main(
        module, monkeypatch, tmp_path, [("slow", slow), ("later", later)], "--total-timeout", "1"
    )

    content = json.loads(report.read_text(encoding="utf-8"))
    assert code == 1
    assert not ran
    assert content["failed"] == ["later"]
    assert "total limit of 1 s" in content["scenarios"]["later"]["error"]


def test_an_exception_of_another_type_fails_its_scenario_and_no_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The MCP client raises exception groups, which used to lose the whole report."""
    module = _module()

    def group(_context: Any) -> dict[str, Any]:
        raise ExceptionGroup("client", [ValueError("boom")])

    code, report = _run_main(
        module, monkeypatch, tmp_path, [("group", group), ("after", lambda _c: {})]
    )

    content = json.loads(report.read_text(encoding="utf-8"))
    assert code == 1
    assert content["failed"] == ["group"]
    assert content["scenarios"]["after"]["passed"] is True


def test_a_scenario_that_had_to_stop_a_program_never_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()

    def swallowed(context: Any) -> dict[str, Any]:
        context.stopped.append({"command": "setup.exe"})
        return {}

    code, report = _run_main(module, monkeypatch, tmp_path, [("swallowed", swallowed)])

    content = json.loads(report.read_text(encoding="utf-8"))
    assert code == 1
    assert content["scenarios"]["swallowed"]["stopped_programs"] == [{"command": "setup.exe"}]


class _BoxDesktop:
    def top_windows(self) -> list[tuple[Any, int]]:
        return [(_module().Control(1, "#32770", "Setup"), 7)]

    def children(self, _handle: int) -> list[Any]:
        return [_module().Control(2, "Static", "Waiting for an answer")]


def test_a_hung_program_is_described_and_stopped_with_what_it_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    monkeypatch.setattr(module, "_desktop", _BoxDesktop)
    beat = tmp_path / "beat.txt"
    child = tmp_path / "child.py"
    child.write_text(
        "import pathlib, sys, time\n"
        f"for turn in range({_STAND_IN_SECONDS * 10}):\n"
        "    pathlib.Path(sys.argv[1]).write_text(str(turn))\n"
        "    time.sleep(0.1)\n",
        encoding="utf-8",
    )
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, sys.argv[1], sys.argv[2]], check=False)\n",
        encoding="utf-8",
    )
    log = tmp_path / "setup.log"
    log.write_text("first line\nthe last thing setup did\n", encoding="utf-8")
    context = module.Context(
        installer=tmp_path / "s.exe", root=tmp_path, env=dict(os.environ), timeout=_LIMIT_SECONDS
    )
    started = time.monotonic()

    with pytest.raises(module.ScenarioError, match="did not finish"):
        module._run_command(context, [sys.executable, str(parent), str(child), str(beat)], log=log)

    assert time.monotonic() - started < _STAND_IN_SECONDS
    (record,) = context.stopped
    assert record["log_tail"][-1] == "the last thing setup did"
    assert record["windows"][0]["texts"] == ["Static: Waiting for an answer"]
    if sys.platform == "win32":
        assert any("child.py" in item["CommandLine"] for item in record["processes"])
        left = beat.read_text()
        time.sleep(1)
        assert beat.read_text() == left, "the grandchild is still running"


def test_only_processes_created_after_their_parent_are_taken_as_its_children() -> None:
    module = _module()
    processes = [
        {"ProcessId": 1, "ParentProcessId": 0, "Created": 100},
        {"ProcessId": 10, "ParentProcessId": 1, "Created": 200},
        {"ProcessId": 11, "ParentProcessId": 10, "Created": 300},
        {"ProcessId": 12, "ParentProcessId": 10, "Created": 50},
    ]

    assert [item["ProcessId"] for item in module._descendants(processes, 10, 1)] == [10, 11]
    # The parent has exited: nothing older than this script can be its child.
    gone = [item for item in processes if item["ProcessId"] != 10]
    assert [item["ProcessId"] for item in module._descendants(gone, 10, 1)] == [11]


@pytest.mark.parametrize(
    "scenario",
    [
        "scenario_ampersand_vault",
        "scenario_trailing_backslash",
        "scenario_superseded_unregistration_warns",
        "scenario_install_reinstall_and_serve",
    ],
)
def test_a_failed_first_installation_is_still_uninstalled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scenario: str
) -> None:
    module = _module()
    removed: list[Path] = []

    def install(*_args: object, **_kwargs: object) -> Any:
        raise module.ScenarioError("did not finish")

    def uninstall(_context: object, destination: Path) -> int:
        removed.append(destination)
        return 0

    monkeypatch.setattr(module, "_install", install)
    monkeypatch.setattr(module, "_uninstall", uninstall)
    monkeypatch.setattr(module, "_footprint", lambda _destination: {})
    context = module.Context(installer=tmp_path / "s.exe", root=tmp_path, env={}, timeout=5)

    with pytest.raises(module.ScenarioError, match="did not finish"):
        getattr(module, scenario)(context)

    assert len(removed) == 1


def test_the_validator_ends_before_its_step_and_the_step_before_the_job() -> None:
    job = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["windows-install"]
    steps = [step for step in job["steps"] if "verify_windows_install.py --" in step.get("run", "")]

    assert len(steps) == 2
    assert sum(step["timeout-minutes"] for step in steps) < job["timeout-minutes"]
    for step in steps:
        total = re.search(r"--total-timeout (\d+)", step["run"])
        assert total is not None
        assert int(total.group(1)) < step["timeout-minutes"] * 60


def test_setup_never_runs_datacron_with_a_console_it_could_read() -> None:
    source = _INSTALLER.read_text(encoding="utf-8")

    assert not re.search(r"(?<![A-Za-z])Exec\(\s*ExecutablePath", source)
    assert source.count("RunDatacronLogged(ExecutablePath, Parameters, ResultCode)") == 4
