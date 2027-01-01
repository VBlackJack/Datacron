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

import contextlib
import dataclasses
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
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
        "scenario_quote_in_vault_path",
        "scenario_user_path_entry_is_preserved",
        "scenario_silent_without_vault",
        "scenario_wizard_default_choices",
        "scenario_wizard_unticked_memory_box",
        "scenario_wizard_keep_after_resetconfig",
        "scenario_wizard_update_reaches_the_folder_probe",
        "scenario_wizard_update_keeps_the_folder_of_the_assistants",
        "scenario_wizard_unrecorded_memory_box_is_a_choice",
        "scenario_wizard_runbooks_outside_the_notes_refused",
        "scenario_wizard_write_request_waits_for_an_assistant",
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

    # A stand-in profile: some scenarios create an assistant folder in it.
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(module, "_install", install)
    # The silent refusal starts its installer itself, and a wizard may be first.
    monkeypatch.setattr(module, "_run_command", install)
    monkeypatch.setattr(module, "_click_through", install)
    monkeypatch.setattr(module, "_registry_value", lambda _key, _name: None)
    monkeypatch.setattr(module, "_set_user_path", lambda _value: None)
    monkeypatch.setattr(module, "_uninstall", uninstall)
    monkeypatch.setattr(module, "_footprint", lambda _destination: {})
    context = module.Context(installer=tmp_path / "s.exe", root=tmp_path, env={}, timeout=5)

    with pytest.raises(module.ScenarioError, match="did not finish"):
        getattr(module, scenario)(context)

    assert len(removed) == 1


def test_the_validator_ends_before_its_step_and_the_step_before_the_job() -> None:
    job = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["windows-install"]
    steps = [step for step in job["steps"] if "verify_windows_install.py --" in step.get("run", "")]

    assert len(steps) == 3
    assert sum(step["timeout-minutes"] for step in steps) < job["timeout-minutes"]
    margin = _module()._HARD_EXIT_MARGIN_SECONDS
    for step in steps:
        total = re.search(r"--total-timeout (\d+)", step["run"])
        assert total is not None
        assert int(total.group(1)) < step["timeout-minutes"] * 60
        # The interpreter ends a stuck validator before the step limit does.
        assert int(total.group(1)) + margin < step["timeout-minutes"] * 60


def _context(
    module: ModuleType, root: Path, *, timeout: int = _LIMIT_SECONDS, **fields: Any
) -> Any:
    return module.Context(
        installer=root / "s.exe",
        root=root,
        env=dict(os.environ),
        timeout=timeout,
        scenario="stand_in",
        **fields,
    )


def test_the_log_of_a_running_program_is_printed_and_reported_before_it_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A machine that dies with the program keeps only what was already printed."""
    module = _module()
    monkeypatch.setattr(module, "_FOLLOW_SECONDS", 0.05)
    log = tmp_path / "setup.log"
    seen = tmp_path / "seen"
    printed: list[str] = []
    running: list[dict[str, Any]] = []

    def say(line: str) -> None:
        printed.append(line)
        if "log the step that hangs" in line:
            seen.write_text("yes", encoding="utf-8")

    monkeypatch.setattr(module, "_say", say)
    program = tmp_path / "program.py"
    # Ends only once the test has seen the line: an echo after its end is too late.
    program.write_text(
        "import pathlib, sys, time\n"
        "pathlib.Path(sys.argv[1]).write_bytes(b'the step that hangs\\r\\n')\n"
        f"for _ in range({_STAND_IN_SECONDS * 20}):\n"
        "    if pathlib.Path(sys.argv[2]).exists(): break\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )
    # This program is expected to end: a slow Python start must not fail the test.
    context = _context(module, tmp_path, timeout=_STAND_IN_SECONDS, progress=running.append)

    completed = module._run_command(
        context, [sys.executable, str(program), str(log), str(seen)], log=log
    )

    assert completed.returncode == 0
    assert "scenario stand_in: running " in printed[0]
    assert "program.py" in printed[0]
    assert "scenario stand_in: log the step that hangs" in printed
    assert running[-1]["log_tail"] == ["the step that hangs"]
    assert "program.py" in running[-1]["command"]


def test_a_hung_program_is_printed_before_it_is_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _module()
    monkeypatch.setattr(module, "_desktop", _BoxDesktop)
    monkeypatch.setattr(
        module,
        "_process_tree",
        lambda root: [{"ProcessId": root, "CommandLine": "datacron.exe setup --yes"}],
    )
    stop = module._stop_tree
    printed: list[str] = []

    def stopping(process: Any) -> None:
        printed.append(capsys.readouterr().out)
        stop(process)

    monkeypatch.setattr(module, "_stop_tree", stopping)
    log = tmp_path / "setup.log"
    log.write_text("the last thing setup did\n", encoding="utf-8")
    context = _context(module, tmp_path)
    process = subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({_STAND_IN_SECONDS})"]
    )

    module._describe_and_stop(context, process, "setup.exe /X", log, "did not finish")

    assert "scenario stand_in: did not finish: setup.exe /X" in printed[0]
    assert "scenario stand_in: last log line: the last thing setup did" in printed[0]
    assert "datacron.exe setup --yes" in printed[0]
    assert process.poll() is not None


def test_a_log_that_cannot_be_read_does_not_leave_the_program_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    monkeypatch.setattr(module, "_desktop", _BoxDesktop)
    monkeypatch.setattr(module, "_process_tree", lambda _root: [])

    def locked(_log: Path) -> list[str]:
        raise PermissionError("held by setup")

    monkeypatch.setattr(module, "_log_tail", locked)
    process = subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({_STAND_IN_SECONDS})"]
    )

    record = module._describe_and_stop(
        _context(module, tmp_path), process, "setup.exe", tmp_path / "setup.log", "stuck"
    )

    assert "held by setup" in record["log_error"]
    assert process.poll() is not None


def test_a_character_the_output_cannot_hold_does_not_stop_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _module()
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", newline="\n"))

    module._say("vault \u03b1 caf\u00e9")

    assert raw.getvalue() == b"vault \\u03b1 caf\xe9\n"


def test_an_installation_drops_the_log_of_the_one_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    old = (tmp_path / "app").with_suffix(".log")
    old.write_text("the first installation\n", encoding="utf-8")
    present: list[bool] = []
    monkeypatch.setattr(module, "_run_command", lambda *_a, **_k: present.append(old.exists()))

    module._install(_context(module, tmp_path), destination=tmp_path / "app", vault_argument="")

    assert present == [False]


def test_a_failed_scenario_keeps_the_tail_of_its_logs_and_the_uninstaller_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _module()
    removal = "Datacron protocol removal returned exit code 1 during uninstall."

    def scenario(code: int) -> Callable[[Any], dict[str, Any]]:
        def run(context: Any) -> dict[str, Any]:
            (context.root / "app.log").write_text("datacron: no room left\n", encoding="utf-8")
            (context.root / "app.uninstall.log").write_text(
                f"Deleting file\n{removal}\n", encoding="utf-8"
            )
            if code:
                raise module.ScenarioError(f"the installation failed with exit code {code}")
            return {}

        return run

    _code, report = _run_main(
        module, monkeypatch, tmp_path, [("fails", scenario(20)), ("passes", scenario(0))]
    )

    content = json.loads(report.read_text(encoding="utf-8"))["scenarios"]
    assert content["fails"]["logs"]["app.log"] == ["datacron: no room left"]
    assert content["fails"]["uninstaller_log_lines"] == [removal]
    assert content["passes"]["uninstaller_log_lines"] == [removal]
    assert "logs" not in content["passes"]
    assert f"scenario passes: uninstaller: {removal}" in capsys.readouterr().out


def test_an_uninstall_that_fails_too_does_not_hide_the_first_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()

    def both(_context: Any) -> dict[str, Any]:
        try:
            raise module.ScenarioError("the shortcut is wrong", evidence={"seen": "x"})
        finally:
            try:
                raise subprocess.TimeoutExpired("unins000.exe", 1)
            except subprocess.TimeoutExpired:
                raise module.ScenarioError("did not finish: unins000.exe") from None

    _code, report = _run_main(module, monkeypatch, tmp_path, [("both", both)])

    result = json.loads(report.read_text(encoding="utf-8"))["scenarios"]["both"]
    assert result["error"] == "ScenarioError: did not finish: unins000.exe"
    assert result["earlier_errors"] == [
        {"error": "ScenarioError: the shortcut is wrong", "evidence": {"seen": "x"}}
    ]


def test_the_report_names_the_program_that_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    seen: list[dict[str, Any]] = []

    def running(context: Any) -> dict[str, Any]:
        context.note_progress("Datacron-Setup.exe /VERYSILENT", ["last line"])
        seen.append(json.loads((tmp_path / "evidence.json").read_text(encoding="utf-8")))
        return {}

    code, _report = _run_main(module, monkeypatch, tmp_path, [("only", running)])

    assert code == 0
    entry = seen[0]["scenarios"]["only"]
    assert entry["passed"] is False
    assert "stopped during this scenario" in entry["error"]
    assert entry["running"] == {
        "command": "Datacron-Setup.exe /VERYSILENT",
        "log_tail": ["last line"],
    }


def test_a_validator_stuck_inside_python_ends_by_itself_with_its_report(tmp_path: Path) -> None:
    """No limit of a program covers a wait of the interpreter itself."""
    driver = tmp_path / "driver.py"
    driver.write_text(
        "import importlib.util, sys, time\n"
        f"spec = importlib.util.spec_from_file_location('v', {str(_VALIDATOR)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "sys.modules['v'] = module\n"
        "spec.loader.exec_module(module)\n"
        "def stuck(context):\n"
        "    context.note_progress('setup.exe', [])\n"
        f"    time.sleep({_STAND_IN_SECONDS})\n"
        "module.installation_guard = lambda allow: None\n"
        "module._clean_environment = lambda: {'PATH': ''}\n"
        "module._forget_installer_state = dict\n"
        "module._select_scenarios = lambda arguments: ([('stuck', stuck)], {})\n"
        "module._HARD_EXIT_MARGIN_SECONDS = 1\n"
        "raise SystemExit(module.main())\n",
        encoding="utf-8",
    )
    installer = tmp_path / "setup.exe"
    installer.write_bytes(b"stand-in")
    report = tmp_path / "evidence.json"

    completed = subprocess.run(
        [
            sys.executable,
            str(driver),
            "--installer",
            str(installer),
            "--sha256",
            hashlib.sha256(b"stand-in").hexdigest(),
            "--report",
            str(report),
            "--total-timeout",
            "1",
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=_STAND_IN_SECONDS - 5,
    )

    assert completed.returncode != 0
    assert "Timeout" in completed.stderr
    assert "in stuck" in completed.stderr
    assert "scenario stuck: start" in completed.stdout
    content = json.loads(report.read_text(encoding="utf-8"))
    assert content["scenarios"]["stuck"]["running"]["command"] == "setup.exe"


def test_setup_never_runs_datacron_with_a_console_it_could_read() -> None:
    source = _INSTALLER.read_text(encoding="utf-8")

    assert not re.search(r"(?<![A-Za-z])Exec\(\s*ExecutablePath", source)
    assert source.count("RunDatacronLogged(ExecutablePath, Parameters, ResultCode)") == 4


def test_the_report_holds_copies_of_the_stopped_programs(tmp_path: Path) -> None:
    """The follower thread writes the report while the main thread adds keys."""
    module = _module()
    running: list[dict[str, Any]] = []
    context = _context(module, tmp_path, progress=running.append)
    record = {"command": "setup.exe"}
    context.stopped.append(record)

    context.note_progress("setup.exe", [])
    record["windows"] = "added after the hand-over"

    assert running[0]["stopped_programs"] == [{"command": "setup.exe"}]


def test_a_report_held_by_another_program_is_replaced_at_a_later_attempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    monkeypatch.setattr(module, "_REPLACE_RETRY_SECONDS", 0)
    attempts: list[Path] = []

    class Held:
        def replace(self, target: Path) -> None:
            attempts.append(target)
            if len(attempts) < module._REPLACE_ATTEMPTS:
                raise PermissionError("held")

    module._replace_with_retry(Held(), tmp_path / "evidence.json")

    assert len(attempts) == module._REPLACE_ATTEMPTS


def test_a_report_that_cannot_be_written_does_not_stop_the_scenarios(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _module()
    replace = module._replace_with_retry
    writes: list[int] = []

    def held_once(source: Path, target: Path) -> None:
        writes.append(1)
        if len(writes) == 2:  # the write that follows the first scenario
            raise PermissionError("held")
        replace(source, target)

    monkeypatch.setattr(module, "_replace_with_retry", held_once)

    code, report = _run_main(
        module, monkeypatch, tmp_path, [("first", lambda _c: {}), ("second", lambda _c: {})]
    )

    assert code == 0
    content = json.loads(report.read_text(encoding="utf-8"))["scenarios"]
    assert content["first"]["passed"]
    assert content["second"]["passed"]
    assert "could not be written yet" in capsys.readouterr().out


@contextlib.contextmanager
def _parent_and_child() -> Iterator[tuple[subprocess.Popen[str], int, Callable[[], bool]]]:
    """Start a parent and its child, both asleep, and stop both whatever happens.

    Yields the parent, the id of the child and whether the child has ended. The
    base interpreter is used: a virtual environment's launcher would add a
    process of its own, which ends its children by itself.
    """
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        python = getattr(sys, "_base_executable", sys.executable)
        sleeping = f"import time; time.sleep({_STAND_IN_SECONDS})"
        starting = (
            "import subprocess, sys, time\n"
            f"child = subprocess.Popen([sys.executable, '-I', '-c', {sleeping!r}],"
            " stdout=subprocess.DEVNULL)\n"
            "print(child.pid, flush=True)\n"
            f"time.sleep({_STAND_IN_SECONDS})\n"
        )
        parent = subprocess.Popen([python, "-I", "-c", starting], stdout=subprocess.PIPE, text=True)
        handle = None
        try:
            assert parent.stdout is not None
            child = int(parent.stdout.readline())
            # SYNCHRONIZE and PROCESS_TERMINATE: the handle also serves the clean-up.
            handle = kernel32.OpenProcess(0x00100001, False, child)
            assert handle

            def ended() -> bool:
                return bool(kernel32.WaitForSingleObject(handle, 0) == 0)

            yield parent, child, ended
        finally:
            if handle:
                kernel32.TerminateProcess(handle, 1)
                kernel32.WaitForSingleObject(handle, _LIMIT_SECONDS * 1000)
                kernel32.CloseHandle(handle)
            parent.kill()
            parent.communicate(timeout=_LIMIT_SECONDS)
    else:
        raise RuntimeError("Windows only")


def _stop_only_the_root(
    module: ModuleType, monkeypatch: pytest.MonkeyPatch, parent: int, child: int
) -> None:
    """Stand in for the tree listing, and for a stop that reaches the root alone."""

    def root_alone(process: subprocess.Popen[bytes]) -> None:
        process.kill()
        process.wait(timeout=_LIMIT_SECONDS)

    monkeypatch.setattr(module, "_desktop", _BoxDesktop)
    monkeypatch.setattr(
        module,
        "_process_tree",
        lambda _root: [{"ProcessId": item, "CommandLine": "python"} for item in (parent, child)],
    )
    monkeypatch.setattr(module, "_stop_tree", root_alone)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ends a process asynchronously")
def test_a_stop_does_not_return_while_a_descendant_is_alive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    real_kill = os.kill
    timers: list[threading.Timer] = []

    def later(process: int, number: int) -> None:
        timers.append(threading.Timer(1.0, real_kill, (process, number)))
        timers[-1].start()

    with _parent_and_child() as (parent, child, ended):
        _stop_only_the_root(module, monkeypatch, parent.pid, child)
        monkeypatch.setattr(module.os, "kill", later)
        try:
            record = module._describe_and_stop(
                _context(module, tmp_path), parent, "setup.exe", None, "stuck"
            )
            assert ended(), "the child is still running"
            assert "still_running" not in record
        finally:
            for timer in timers:
                timer.cancel()
                timer.join()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ends a process asynchronously")
def test_a_descendant_that_outlives_the_deadline_is_recorded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _module()
    monkeypatch.setattr(module, "_DIAGNOSTIC_SECONDS", 1)

    with _parent_and_child() as (parent, child, ended):
        _stop_only_the_root(module, monkeypatch, parent.pid, child)
        monkeypatch.setattr(module.os, "kill", lambda _process, _number: None)

        record = module._describe_and_stop(
            _context(module, tmp_path), parent, "setup.exe", None, "stuck"
        )

        assert record["still_running"] == [child]
        assert not ended()
        assert f"still running after 1 s: processes [{child}]" in capsys.readouterr().out


def _program_writing(tmp_path: Path, body: str) -> Path:
    program = tmp_path / "writer.py"
    program.write_text(f"import os, pathlib, sys, time\n{body}", encoding="utf-8")
    return program


_WRITES_ARGUMENT: Final[str] = (
    "pathlib.Path(sys.argv[1]).write_bytes(sys.argv[2].encode() + b'\\r\\nno newline')\n"
)


def test_every_program_log_is_kept_under_a_number_of_its_own(tmp_path: Path) -> None:
    module = _module()
    logs = tmp_path / "evidence-logs"
    logs.mkdir()
    (logs / "007-earlier-run-setup.log").write_bytes(b"left as it was")
    program = _program_writing(tmp_path, _WRITES_ARGUMENT)
    log = tmp_path / "setup.log"
    context = _context(module, tmp_path, timeout=_STAND_IN_SECONDS, logs=logs)

    for used, text in ((context, "first"), (dataclasses.replace(context, scenario="next"), "two")):
        module._discard_log(log)
        module._run_command(used, [sys.executable, str(program), str(log), text], log=log)

    assert {path.name: path.read_bytes() for path in logs.iterdir()} == {
        "007-earlier-run-setup.log": b"left as it was",
        "008-stand_in-setup.log": b"first\r\nno newline",
        "009-next-setup.log": b"two\r\nno newline",
    }


def test_the_kept_copy_is_current_while_the_program_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    monkeypatch.setattr(module, "_FOLLOW_SECONDS", 0.05)
    logs = tmp_path / "evidence-logs"
    log = tmp_path / "setup.log"
    copy = logs / "001-stand_in-setup.log"
    program = _program_writing(
        tmp_path,
        "pathlib.Path(sys.argv[1]).write_bytes(b'the step that hangs')\n"
        f"for _ in range({_STAND_IN_SECONDS * 10}):\n"
        "    copy = pathlib.Path(sys.argv[2])\n"
        "    if copy.exists() and copy.read_bytes() == b'the step that hangs': sys.exit(0)\n"
        "    time.sleep(0.05)\n"
        "sys.exit(1)\n",
    )
    context = _context(module, tmp_path, timeout=_STAND_IN_SECONDS, logs=logs)

    completed = module._run_command(
        context, [sys.executable, str(program), str(log), str(copy)], log=log
    )

    assert completed.returncode == 0


@pytest.mark.parametrize("broken", ["folder", "copy"])
def test_a_copy_that_cannot_be_written_never_fails_the_program(tmp_path: Path, broken: str) -> None:
    module = _module()
    logs = tmp_path / "evidence-logs"
    copy = logs / "001-stand_in-setup.log"
    log = tmp_path / "setup.log"
    if broken == "folder":
        logs.write_text("a file where the folder should be", encoding="utf-8")
        body = _WRITES_ARGUMENT
    else:
        # The copy turns into a folder while the program runs.
        body = "os.remove(sys.argv[3])\nos.mkdir(sys.argv[3])\n" + _WRITES_ARGUMENT
    program = _program_writing(tmp_path, body)
    context = _context(module, tmp_path, timeout=_STAND_IN_SECONDS, logs=logs)

    completed = module._run_command(
        context, [sys.executable, str(program), str(log), "done", str(copy)], log=log
    )

    assert completed.returncode == 0


class _EndedProgram:
    """Stand in for a started program: it writes its log and has already ended."""

    pid = 4
    returncode = 0

    def __init__(self, command: str, **_kwargs: object) -> None:
        named = re.search(r'/LOG="([^"]+)"', command)
        assert named is not None
        Path(named.group(1)).write_bytes(b"written by the program")

    def wait(self, timeout: float) -> int:
        return 0

    def poll(self) -> int:
        return 0


def test_the_logs_of_the_wizard_and_of_the_uninstaller_are_kept_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()

    class Opened:
        pages: Final[list[str]] = []

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def open(self) -> None:
            pass

    monkeypatch.setattr(module.subprocess, "Popen", _EndedProgram)
    monkeypatch.setattr(module, "Wizard", Opened)
    monkeypatch.setattr(module, "_desktop", _BoxDesktop)
    monkeypatch.setattr(module, "_wait_until_removed", lambda _destination, _seconds: True)
    logs = tmp_path / "evidence-logs"
    destination = tmp_path / "app"
    destination.mkdir()
    (destination / "unins000.exe").write_bytes(b"stand-in")
    context = _context(module, tmp_path, logs=logs)

    module._click_through(context, destination, lambda _wizard: None, extra=())
    module._uninstall_settled(context, destination)

    assert {path.name: path.read_bytes() for path in logs.iterdir()} == {
        "001-stand_in-app.interactive.log": b"written by the program",
        "002-stand_in-app.uninstall.log": b"written by the program",
    }


@pytest.mark.parametrize("options", [(), ("--interactive",)])
def test_the_run_keeps_the_logs_beside_the_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, options: tuple[str, ...]
) -> None:
    module = _module()
    seen: list[Path | None] = []

    def only(context: Any) -> dict[str, Any]:
        seen.append(context.logs)
        return {}

    _run_main(module, monkeypatch, tmp_path, [("only", only)], *options)

    assert seen == [(tmp_path / "evidence-logs").resolve()]


def _upgrade_stand_in(
    module: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[Any, list[tuple[str, ...]]]:
    """Leave the machine alone and record what each installation asks for."""
    asked: list[tuple[str, ...]] = []
    runtimes = iter(["_internal-2000.0101.00"])

    def install(
        _context: object, *, destination: Path, extra: tuple[str, ...] = (), **_k: Any
    ) -> Any:
        destination.mkdir(exist_ok=True)
        asked.append(extra)
        return subprocess.CompletedProcess("setup", 0, "", "")

    class Server:
        def __init__(self, *_args: object) -> None:
            pass

        def ended(self, _seconds: float) -> bool:
            return True

        def kill(self) -> None:
            pass

    monkeypatch.setattr(module, "_install", install)
    monkeypatch.setattr(module, "_uninstall", lambda _context, _destination: 0)
    monkeypatch.setattr(module, "_unpacked_by_a_killed_server", lambda *_a: ["_MEI1"])
    monkeypatch.setattr(
        module, "_relaunching_client", lambda *_a: contextlib.nullcontext(list[int]())
    )
    monkeypatch.setattr(
        module,
        "_require_one_runtime_folder",
        lambda _destination: next(runtimes, "_internal-2000.0102.00"),
    )
    monkeypatch.setattr(module, "_require_no_unpacked_folder", lambda *_a: [])
    monkeypatch.setattr(module, "_require_served_version", lambda *_a: None)
    monkeypatch.setattr(module, "_rehearse_an_aborted_update", lambda *_a: None)
    monkeypatch.setattr(module, "_rehearse_a_rejected_update", lambda *_a: None)
    monkeypatch.setattr(module, "_Server", Server)
    context = _context(
        module,
        tmp_path,
        previous_installer=tmp_path / "previous.exe",
        older_installer=tmp_path / "older.exe",
        failing_installer=tmp_path / "failing.exe",
        rejecting_installer=tmp_path / "rejecting.exe",
    )
    return context, asked


@pytest.mark.parametrize(
    "scenario",
    ["scenario_upgrade_from_previous_installer", "scenario_upgrade_between_runtime_folders"],
)
def test_only_the_first_install_of_an_update_scenario_asks_for_the_index(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scenario: str
) -> None:
    module = _module()
    context, asked = _upgrade_stand_in(module, monkeypatch, tmp_path)
    monkeypatch.setattr(module, "_serve", lambda *_a: {})

    getattr(module, scenario)(context)

    assert asked[0] == ("/INDEX",)
    assert len(asked) > 2
    assert not any("/INDEX" in extra for extra in asked[1:])


def test_an_error_of_the_mcp_client_is_named_and_keeps_the_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()
    context, _asked = _upgrade_stand_in(module, monkeypatch, tmp_path)
    group = ExceptionGroup(
        "unhandled errors in a TaskGroup",
        [ExceptionGroup("inner", [RuntimeError("index not consistent")]), ValueError("closed")],
    )

    async def fail(*_args: object) -> dict[str, Any]:
        raise group

    monkeypatch.setattr(module, "bounded_smoke", fail)

    with pytest.raises(module.ScenarioError) as caught:
        module.scenario_upgrade_from_previous_installer(context)

    assert "RuntimeError: index not consistent; ValueError: closed" in str(caught.value)
    assert caught.value.evidence["old_program_left_in_temp"] == ["_MEI1"]
    assert caught.value.evidence["uninstall_exit_code"] == 0
    assert caught.value.__cause__ is not None
    assert caught.value.__cause__.__cause__ is group


def test_an_interruption_inside_the_mcp_client_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _module()

    async def interrupted(*_args: object) -> dict[str, Any]:
        raise BaseExceptionGroup("client", [KeyboardInterrupt()])

    monkeypatch.setattr(module, "bounded_smoke", interrupted)

    with pytest.raises(BaseExceptionGroup):
        module._serve(_context(module, tmp_path), tmp_path / "datacron.exe", tmp_path)


def _workflow_steps() -> list[dict[str, Any]]:
    job = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["windows-install"]
    steps: list[dict[str, Any]] = job["steps"]
    return steps


def _silent_arguments(module: ModuleType, step: dict[str, Any]) -> Any:
    """Parse the command of a step as the validator would, variables filled in."""
    (line,) = [line for line in step["run"].splitlines() if "verify_windows_install.py --" in line]
    command = line.split("verify_windows_install.py", 1)[1]
    words = shlex.split(re.sub(r"\$\w+", "0" * 64, command))
    parser = module._build_parser()
    arguments = parser.parse_args(words)
    module._validate_arguments(parser, arguments)
    return arguments


def _silent_steps() -> list[tuple[int, dict[str, Any]]]:
    return [
        (index, step)
        for index, step in enumerate(_workflow_steps())
        if "verify_windows_install.py --" in step.get("run", "")
        and "--interactive" not in step["run"]
    ]


def test_the_silent_steps_together_run_every_silent_scenario() -> None:
    module = _module()
    run: list[str] = []

    for _index, step in _silent_steps():
        selected, _unavailable = module._select_scenarios(_silent_arguments(module, step))
        run.extend(name for name, _run in selected)

    every = [name for name, _run in module._SCENARIOS]
    every += [name for name, _run, _required in module._OPTIONAL_SCENARIOS]
    assert sorted(run) == sorted(every)


def test_each_silent_step_is_followed_by_the_upload_of_what_it_kept() -> None:
    module = _module()
    steps = _workflow_steps()
    silent = _silent_steps()

    assert len(silent) == 2
    for index, step in silent:
        report = _silent_arguments(module, step).report
        upload = steps[index + 1]
        assert upload["uses"].startswith("actions/upload-artifact@")
        assert upload["if"] == "always()"
        assert upload["with"]["name"] == report.stem
        assert upload["with"]["path"].split() == [report.name, f"{report.stem}-logs/"]
        assert upload["with"]["retention-days"] == 7
    assert steps[silent[0][0]]["id"] == "silent"
    assert steps[silent[1][0]]["if"] == "${{ !cancelled() && steps.silent.outcome != 'skipped' }}"
