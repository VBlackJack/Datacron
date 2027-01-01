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
"""Publication must depend on the complete reusable quality workflow."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

_WORKFLOWS = Path(__file__).parents[2] / ".github" / "workflows"


def _leg_count(matrix: dict[str, Any]) -> int:
    """The jobs GitHub starts: the cross product, plus each ``include`` leg.

    Every ``include`` entry names an operating system outside the product, so
    GitHub adds it as a new combination instead of extending an existing one.
    """
    return len(matrix["os"]) * len(matrix["python-version"]) + len(matrix.get("include", []))


def _workflow(name: str) -> dict[str, Any]:
    # BaseLoader produces strings only and preserves the YAML 1.2 "on" key.
    return dict(
        yaml.load((_WORKFLOWS / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)  # noqa: S506
    )


def test_publication_reuses_entire_ci() -> None:
    ci = _workflow("ci.yml")
    assert "workflow_call" in ci["on"]
    gate = ci["jobs"]["quality-gate"]
    assert gate["if"] == "always()"
    assert set(gate["needs"]) == {
        "scope",
        "lint-type-test",
        "shellcheck",
        "dependency-audit",
        "lowest-direct",
    }
    for name, consumer in [("release.yml", "build"), ("publish-pypi.yml", "build-dist")]:
        workflow = _workflow(name)
        assert workflow["jobs"]["verify"]["uses"] == "./.github/workflows/ci.yml"
        assert workflow["jobs"][consumer]["needs"] == "verify"


@pytest.mark.parametrize(
    "job", ["scope", "lint-type-test", "shellcheck", "dependency-audit", "lowest-direct"]
)
@pytest.mark.parametrize("result", ["success", "failure", "cancelled", "skipped"])
def test_aggregate_gate_executes_fail_closed(job: str, result: str) -> None:
    gate = _workflow("ci.yml")["jobs"]["quality-gate"]
    command = shlex.split(gate["steps"][0]["run"])
    needs = {name: {"result": "success"} for name in gate["needs"]}
    needs[job]["result"] = result
    process = subprocess.run(
        [sys.executable, *command[1:]],
        env={**os.environ, "RESULTS": json.dumps(needs)},
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert (process.returncode == 0) is (result == "success")


@pytest.mark.parametrize(
    ("paths", "event_name", "force_full", "expected_count"),
    [
        (["README.md", "docs/fr/setup.md"], "push", "", 1),
        (["README.fr.md"], "pull_request", "", 1),
        (["README.md", "src/code.py"], "push", "", 7),
        (["docs/fr/example.py"], "push", "", 7),
        ([".github/workflows/ci.yml"], "push", "", 7),
        (["README.md"], "push", "true", 7),
        (["README.md"], "workflow_dispatch", "", 7),
        ([], "push", "", 7),
        (["README.md"], "tag", "", 7),
        (["README.md"], "new_branch", "", 7),
        (["README.md"], "missing_base", "", 7),
        (["README.md"], "rename_code", "", 7),
    ],
)
def test_scope_uses_actual_git_diff(
    tmp_path: Path, paths: list[str], event_name: str, force_full: str, expected_count: int
) -> None:
    # Ignore the developer's global and system git configuration (hooks, signing,
    # identity guards) so the throwaway repository behaves the same on every machine.
    isolated_env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=tmp_path, text=True, env=isolated_env
        ).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    if event_name == "rename_code":
        (tmp_path / "code.py").write_text("Documentation or code", encoding="utf-8")
        git("add", "code.py")
    git("commit", "--allow-empty", "-qm", "base")
    base = git("rev-parse", "HEAD")
    if event_name == "rename_code":
        git("rm", "code.py")
    if event_name == "new_branch":
        base = "0" * 40
    elif event_name == "missing_base":
        base = "1" * 40
    for name in paths:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("Documentation or code", encoding="utf-8")
    git("add", ".")
    git("commit", "--allow-empty", "-qm", "change")
    matrix = _run_scope(tmp_path, event_name, base, git("rev-parse", "HEAD"), force_full)
    assert _leg_count(matrix) == expected_count


def _run_scope(
    tmp_path: Path, event_name: str, base: str, head: str, force_full: str
) -> dict[str, Any]:
    """Run scripts/ci_scope.py against a throwaway repository and return its matrix."""
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps({"before": base, "pull_request": {"base": {"sha": base}}}),
        encoding="utf-8",
    )
    output = tmp_path / "output.txt"
    subprocess.run(
        [sys.executable, str(_WORKFLOWS.parents[1] / "scripts" / "ci_scope.py")],
        cwd=tmp_path,
        env={
            **os.environ,
            "GITHUB_EVENT_PATH": str(event),
            "GITHUB_EVENT_NAME": event_name
            if event_name in {"pull_request", "workflow_dispatch"}
            else "push",
            "GITHUB_REF": "refs/tags/v1" if event_name == "tag" else "refs/heads/test",
            "GITHUB_SHA": head,
            "GITHUB_OUTPUT": str(output),
            "FORCE_FULL": force_full,
        },
        check=True,
        timeout=30,
    )
    matrix: dict[str, Any] = json.loads(output.read_text(encoding="utf-8").removeprefix("matrix="))
    return matrix


_BASE_VERSION = "2026.1208.01"
_NEW_VERSION = "2026.1209.00"
_INIT_PATH = "src/datacron/__init__.py"
_INIT_TEMPLATE = (
    '"""Datacron."""\n\nfrom __future__ import annotations\n\n__version__ = "{version}"\n'
)


def _server_json(version: str, description: str = "Memory server") -> str:
    return json.dumps(
        {
            "name": "datacron",
            "description": description,
            "version": version,
            "packages": [{"registryType": "pypi", "identifier": "datacron", "version": version}],
        },
        indent=2,
    )


def _bump_case(
    tmp_path: Path,
    event_name: str,
    changes: dict[str, str],
    force_full: str = "",
) -> dict[str, Any]:
    """Commit a realistic base, apply ``changes`` on top, and run the scope script."""
    isolated_env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=tmp_path, text=True, env=isolated_env
        ).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    files = {
        _INIT_PATH: _INIT_TEMPLATE.format(version=_BASE_VERSION),
        "server.json": _server_json(_BASE_VERSION),
        "src/datacron/cli.py": "VALUE = 1\n",
        "README.md": "Readme\n",
    }
    for name, text in files.items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    for name, text in changes.items():
        (tmp_path / name).write_text(text, encoding="utf-8", newline="\n")
    git("add", ".")
    git("commit", "-qm", "change")
    return _run_scope(tmp_path, event_name, base, git("rev-parse", "HEAD"), force_full)


_BUMPED_INIT = _INIT_TEMPLATE.format(version=_NEW_VERSION)
_BUMPED_SERVER = _server_json(_NEW_VERSION)


@pytest.mark.parametrize(
    "changes",
    [
        {_INIT_PATH: _BUMPED_INIT, "server.json": _BUMPED_SERVER},
        {_INIT_PATH: _BUMPED_INIT},
    ],
)
def test_scope_drops_only_macos_for_a_pull_request_version_bump(
    tmp_path: Path, changes: dict[str, str]
) -> None:
    matrix = _bump_case(tmp_path, "pull_request", changes)
    assert _leg_count(matrix) == 6
    assert "include" not in matrix
    assert matrix["os"] == ["ubuntu-latest", "windows-latest"]


@pytest.mark.parametrize(
    ("event_name", "force_full", "changes"),
    [
        ("push", "", {_INIT_PATH: _BUMPED_INIT, "server.json": _BUMPED_SERVER}),
        ("pull_request", "true", {_INIT_PATH: _BUMPED_INIT, "server.json": _BUMPED_SERVER}),
        (
            "pull_request",
            "",
            {_INIT_PATH: _BUMPED_INIT + "import os\n", "server.json": _BUMPED_SERVER},
        ),
        (
            "pull_request",
            "",
            {_INIT_PATH: _BUMPED_INIT, "src/datacron/cli.py": "VALUE = 2\n"},
        ),
        (
            "pull_request",
            "",
            {_INIT_PATH: _BUMPED_INIT, "server.json": _BUMPED_SERVER, "README.md": "Changed\n"},
        ),
        (
            "pull_request",
            "",
            {"server.json": _server_json(_NEW_VERSION, description="Another description")},
        ),
        (
            "pull_request",
            "",
            {_INIT_PATH: _BUMPED_INIT + f'__version__ = "{_NEW_VERSION}"\n'},
        ),
        ("pull_request", "", {_INIT_PATH: _BUMPED_INIT, "server.json": "{not json"}),
        ("pull_request", "", {_INIT_PATH: _BUMPED_INIT, "server.json": "[]"}),
    ],
    ids=[
        "push",
        "force-full",
        "extra-import",
        "other-source-file",
        "readme-with-version-files",
        "server-description",
        "second-version-line",
        "invalid-json",
        "json-list",
    ],
)
def test_scope_keeps_the_full_matrix_unless_a_version_bump_is_proven(
    tmp_path: Path, event_name: str, force_full: str, changes: dict[str, str]
) -> None:
    matrix = _bump_case(tmp_path, event_name, changes, force_full)
    assert _leg_count(matrix) == 7
    assert matrix["include"] == [{"os": "macos-latest", "python-version": "3.12"}]


def test_version_bump_only_compares_blobs_without_their_version_literals() -> None:
    scope = _scope_module()
    blobs = {
        ("a", _INIT_PATH): _INIT_TEMPLATE.format(version=_BASE_VERSION),
        ("b", _INIT_PATH): _BUMPED_INIT,
        ("a", "server.json"): _server_json(_BASE_VERSION),
        ("b", "server.json"): _BUMPED_SERVER,
    }

    def read(rev: str, path: str) -> str:
        return blobs[(rev, path)]

    both = [_INIT_PATH, "server.json"]
    assert scope.version_bump_only(both, read, "a", "b") is True
    assert scope.version_bump_only([], read, "a", "b") is False
    assert scope.version_bump_only(["README.md"], read, "a", "b") is False
    assert scope.version_bump_only([*both, "README.md"], read, "a", "b") is False
    blobs[("b", "server.json")] = _server_json(_NEW_VERSION, description="Other")
    assert scope.version_bump_only(both, read, "a", "b") is False
    with pytest.raises(ValueError, match="__version__"):
        scope._without_version(_INIT_PATH, "no version here\n")
    with pytest.raises(ValueError, match="packages"):
        scope._without_version("server.json", '{"packages": []}')
    with pytest.raises(ValueError, match="packages"):
        scope._without_version("server.json", '{"version": "1"}')
    with pytest.raises(ValueError, match="packages"):
        scope._without_version("server.json", '{"packages": ["text"]}')
    with pytest.raises(ValueError, match="Not a version file"):
        scope._without_version("README.md", "text")


def test_reusable_ci_defaults_to_full_matrix() -> None:
    ci = _workflow("ci.yml")
    assert ci["on"]["workflow_call"]["inputs"]["force-full"]["default"] == "true"
    assert ci["jobs"]["lint-type-test"]["needs"] == "scope"


def _scope_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "ci_scope", _WORKFLOWS.parents[1] / "scripts" / "ci_scope.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_full_matrix_tests_every_platform_the_release_ships() -> None:
    """The release attaches a macOS arm64 binary, so macOS must be in the gate."""
    scope = _scope_module()
    build_matrix = _workflow("release.yml")["jobs"]["build"]["strategy"]["matrix"]
    released = {entry["os"] for entry in build_matrix["include"]}
    full = scope._FULL_MATRIX
    tested = set(full["os"]) | {leg["os"] for leg in full["include"]}
    assert released <= tested
    assert all(leg["python-version"] in full["python-version"] for leg in full["include"])
    assert "include" not in scope._DOC_MATRIX
    expected_version_matrix = {"os": full["os"], "python-version": full["python-version"]}
    assert expected_version_matrix == scope._VERSION_MATRIX


def test_dependency_floors_are_installed_and_gated() -> None:
    ci = _workflow("ci.yml")
    job = ci["jobs"]["lowest-direct"]
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "--resolution lowest-direct" in commands
    assert "datacron --help" in commands
    assert "pytest" in commands
    assert "lowest-direct" in ci["jobs"]["quality-gate"]["needs"]


_ISCC_SELECTION_END = 'Write-Host "Using $iscc"'
_PWSH_TIMEOUT_SECONDS = 60


def _iscc_selection_script() -> str:
    steps = _workflow("release.yml")["jobs"]["build"]["steps"]
    run = str(next(step["run"] for step in steps if step.get("name") == "Build Windows installer"))
    return run[: run.index(_ISCC_SELECTION_END) + len(_ISCC_SELECTION_END)]


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is not installed")
def test_installer_build_picks_the_numerically_newest_inno_setup(tmp_path: Path) -> None:
    """Sorting the folders as text ranked "Inno Setup 10" below "Inno Setup 7"."""
    for folder in ("Inno Setup 6", "Inno Setup 7", "Inno Setup 10"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "ISCC.exe").write_bytes(b"")
    pwsh = shutil.which("pwsh")
    assert pwsh is not None
    process = subprocess.run(
        [pwsh, "-NoProfile", "-NonInteractive", "-Command", _iscc_selection_script()],
        env={**os.environ, "ProgramFiles(x86)": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=_PWSH_TIMEOUT_SECONDS,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    chosen = Path(process.stdout.strip().removeprefix("Using ").strip())
    assert chosen.parent.name == "Inno Setup 10"


def _release_step(name: str) -> dict[str, Any]:
    steps = _workflow("release.yml")["jobs"]["release"]["steps"]
    return dict(next(step for step in steps if step.get("name") == name))


def _bash() -> str | None:
    """Git's bash on Windows: the one found on PATH there is usually the WSL launcher."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    if git is None:
        return None
    for parent in Path(git).resolve().parents:
        candidate = parent / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def test_the_release_page_takes_the_changelog_section_before_the_generated_notes() -> None:
    steps = _workflow("release.yml")["jobs"]["release"]["steps"]
    names = [step.get("name") for step in steps]
    notes = names.index("Prepare the release notes")
    publish = names.index("Publish release with binaries")
    assert names.index("Checkout legal notices") < notes < publish
    assert steps[notes]["id"] == "notes"
    assert steps[publish]["with"]["body_path"] == "${{ steps.notes.outputs.path }}"
    assert steps[publish]["with"]["generate_release_notes"] == "true"


@pytest.mark.skipif(_bash() is None, reason="bash is not installed")
@pytest.mark.parametrize(("tag", "extracted"), [("v2026.1226.00", True), ("v1999.0101.00", False)])
def test_the_release_notes_step_never_stops_a_publication(
    tmp_path: Path, tag: str, extracted: bool
) -> None:
    """The tag is already public here: a failed extraction warns and passes no path."""
    bash = _bash()
    assert bash is not None
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    interpreter = Path(sys.executable).as_posix()
    script = f'python3() {{ "{interpreter}" "$@"; }}\n' + str(
        _release_step("Prepare the release notes")["run"]
    )
    process = subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=_WORKFLOWS.parents[1],
        env={
            **os.environ,
            "REF_NAME": tag,
            "RUNNER_TEMP": tmp_path.as_posix(),
            "GITHUB_OUTPUT": output.as_posix(),
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    assert process.returncode == 0, process.stderr
    written = output.read_text(encoding="utf-8").strip()
    if extracted:
        assert written == f"path={tmp_path.as_posix()}/release-notes.md"
        assert (tmp_path / "release-notes.md").read_text(encoding="utf-8").strip()
    else:
        assert written == ""
        assert "::warning::" in process.stdout


_SHA_PINNED_ACTION = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}")
_CHOCO_PINNED = re.compile(r"--version \d+(?:\.\d+)+")


@pytest.mark.parametrize(
    "name", ["ci.yml", "release.yml", "publish-pypi.yml", "runtime-validation.yml"]
)
def test_every_action_and_tool_is_pinned(name: str) -> None:
    """An unpinned tool changes a build without any commit saying so."""
    for job in _workflow(name)["jobs"].values():
        for step in job.get("steps", []):
            if "uses" in step:
                assert _SHA_PINNED_ACTION.fullmatch(step["uses"]), step["uses"]
            for line in step.get("run", "").splitlines():
                if "choco install" in line:
                    assert _CHOCO_PINNED.search(line), line
                for tool in ("twine", "pip-audit"):
                    if f"--from {tool}" in line or f"--with {tool}" in line:
                        assert re.search(rf"{tool}==\d+(?:\.\d+)+", line), line


_EXECSTACK_SCRIPT = "scripts/clear_execstack.py"
_LINUX_GUARD = "runner.os == 'Linux'"


def test_linux_build_clears_and_verifies_the_executable_stack_around_pyinstaller() -> None:
    """The bundled libpython must be patched before PyInstaller and checked after it."""
    steps = _workflow("release.yml")["jobs"]["build"]["steps"]
    names = [step.get("name") for step in steps]
    build = names.index("Build standalone executable")
    smoke = names.index("Smoke-test the executable")

    clear = next(i for i, s in enumerate(steps) if "clear_execstack.py clear" in s.get("run", ""))
    check = next(i for i, s in enumerate(steps) if "check-toc" in s.get("run", ""))
    assert clear < build < check < smoke

    for index in (clear, check):
        assert steps[index]["if"] == _LINUX_GUARD
        assert steps[index]["shell"] == "bash"
        assert _EXECSTACK_SCRIPT in steps[index]["run"]
        assert "uv run --frozen --extra build python" in steps[index]["run"]
    assert "sys.base_prefix" in steps[clear]["run"]
    assert ".venv" in steps[clear]["run"]
    assert "build/datacron/PKG-00.toc" in steps[check]["run"]


_RELEASE_PYTHON = (3, 12)


@pytest.mark.parametrize(
    ("name", "job"), [("release.yml", "build"), ("runtime-validation.yml", "windows-install")]
)
def test_frozen_binaries_are_built_with_the_release_interpreter(name: str, job: str) -> None:
    """`uv run` follows .python-version unless the job pins UV_PYTHON."""
    definition = _workflow(name)["jobs"][job]
    assert definition["env"]["UV_PYTHON"] == "3.12"
    steps = definition["steps"]
    names = [step.get("name") for step in steps]
    guard = names.index("Require the release interpreter")
    build = next(i for i, step in enumerate(steps) if "-m PyInstaller" in step.get("run", ""))
    assert guard < build

    command = shlex.split(steps[guard]["run"])
    assert command[:2] == ["uv", "run"]
    process = subprocess.run(
        [sys.executable, *command[command.index("python") + 1 :]],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert (process.returncode == 0) is (sys.version_info[:2] == _RELEASE_PYTHON)


def test_vulnerability_scan_covers_every_platform_in_the_lock() -> None:
    """A scan of the runner's environment never sees pywin32 or macholib."""
    steps = _workflow("ci.yml")["jobs"]["dependency-audit"]["steps"]
    commands = "\n".join(step.get("run", "") for step in steps)
    for flag in ("uv export --frozen", "--all-extras", "--all-groups", "--no-emit-project"):
        assert flag in commands
    # pip-audit drops requirements whose marker does not match the host.
    assert "sed 's/ *;.*$//'" in commands
    assert '-r "$requirements" || status=1' in commands
    # Without this line the loop ends on success whatever an audit returned.
    assert steps[-1]["run"].rstrip().endswith('exit "$status"')
    assert "++seen[$1]" in commands
    assert "--ignore-vuln" not in commands


def test_one_ci_leg_runs_the_executable_stack_tests_with_pyinstaller() -> None:
    """Without the build extra, the table-of-contents layout test is only skipped."""
    steps = _workflow("ci.yml")["jobs"]["lint-type-test"]["steps"]
    step = next(s for s in steps if "tests/unit/test_clear_execstack.py" in s.get("run", ""))
    assert "--extra build" in step["run"]
    assert step["if"] == "runner.os == 'Linux' && matrix.python-version == '3.12'"
    scope = _scope_module()
    for matrix in (scope._FULL_MATRIX, scope._VERSION_MATRIX, scope._DOC_MATRIX):
        assert "ubuntu-latest" in matrix["os"]
        assert "3.12" in matrix["python-version"]


_FULL_SUITE_STEP = "Full regression suite with coverage"
_GATE_STEP = "Blocking invariant gate"
_FORBIDDEN_ADDOPTS = (
    "-m",
    "-k",
    "--ignore",
    "--deselect",
    "-n",
    "--dist",
    "-x",
    "--maxfail",
    "--no-cov",
)


def test_ci_runs_the_whole_suite_once_beside_the_static_gate() -> None:
    """The gate leaves out the marked tests only because an unfiltered suite follows."""
    job = _workflow("ci.yml")["jobs"]["lint-type-test"]
    steps = job["steps"]
    names = [step.get("name") for step in steps]
    gate_index = names.index(_GATE_STEP)
    suite_index = names.index(_FULL_SUITE_STEP)
    assert gate_index < suite_index

    command = shlex.split(steps[suite_index]["run"])
    assert command[command.index("pytest") + 1 :] == [
        "-n",
        "auto",
        "--dist=loadfile",
        "--cov=datacron",
        "--cov-report=term-missing",
    ]
    gate = shlex.split(steps[gate_index]["run"])
    assert gate[gate.index("python") :] == [
        "python",
        "scripts/check_invariants.py",
        "--static-only",
    ]
    # pytest reads this variable too, so a filter could hide there.
    assert "PYTEST_ADDOPTS" not in (_WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "continue-on-error" not in job
    for index in (gate_index, suite_index):
        assert "if" not in steps[index]
        assert "continue-on-error" not in steps[index]


def test_pytest_configuration_does_not_narrow_the_full_suite() -> None:
    pyproject = tomllib.loads(
        (_WORKFLOWS.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    options = pyproject["tool"]["pytest"]["ini_options"]
    assert options["testpaths"] == ["tests"]
    assert not [item for item in options["addopts"] if item.startswith(_FORBIDDEN_ADDOPTS)]
    assert pyproject["tool"]["coverage"]["report"]["fail_under"] == 85


def _invariants_module(
    monkeypatch: pytest.MonkeyPatch, return_codes: dict[str, int] | None = None
) -> tuple[ModuleType, list[tuple[str, ...]]]:
    """Load the gate script with logging and subprocesses replaced by recorders."""
    spec = importlib.util.spec_from_file_location(
        "check_invariants", _WORKFLOWS.parents[1] / "scripts" / "check_invariants.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    commands: list[tuple[str, ...]] = []

    def run(command: tuple[str, ...], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(tuple(command))
        return subprocess.CompletedProcess(command, (return_codes or {}).get(command[2], 0))

    monkeypatch.setattr(module, "configure_logging", lambda _settings: None)
    monkeypatch.setattr(module, "shutdown_logging", lambda: None)
    monkeypatch.setattr(module.subprocess, "run", run)
    return module, commands


_PATHS = ("src", "tests", "scripts", "packaging")
_STATIC_GATE = [
    (sys.executable, "-m", "ruff", "check", *_PATHS),
    (sys.executable, "-m", "ruff", "format", "--check", *_PATHS),
    (sys.executable, "-m", "mypy", "--strict", *_PATHS),
]


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([], [*_STATIC_GATE, (sys.executable, "-m", "pytest", "-m", "invariants")]),
        (["--static-only"], _STATIC_GATE),
    ],
    ids=["local", "static-only"],
)
def test_invariant_gate_runs_the_expected_commands(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: list[tuple[str, ...]]
) -> None:
    module, commands = _invariants_module(monkeypatch)
    assert module.main(argv) == 0
    assert commands == expected


def test_static_only_gate_stops_at_the_first_failing_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, commands = _invariants_module(monkeypatch, {"ruff": 3})
    assert module.main(["--static-only"]) == 3
    assert commands == _STATIC_GATE[:1]


@pytest.mark.parametrize("argv", [[], ["--static-only"]], ids=["local", "static-only"])
def test_invariant_gate_checks_the_server_version_first(
    monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    module, commands = _invariants_module(monkeypatch)
    monkeypatch.setattr(module, "_read_server_versions", lambda _path: ("0.0.0", "0.0.0"))
    assert module.main(argv) == 1
    assert commands == []


def test_windows_publishes_a_zip_of_the_folder_after_the_installer_is_built() -> None:
    job = _workflow("release.yml")["jobs"]["build"]
    artifacts = {item["os"]: item["artifact"] for item in job["strategy"]["matrix"]["include"]}
    names = [step.get("name") for step in job["steps"]]
    stage = job["steps"][names.index("Stage artifact")]["run"]

    assert artifacts["windows-latest"] == "datacron-windows-x64.zip"
    assert names.index("Build Windows installer") < names.index("Stage artifact")
    assert "-m zipfile -c" in stage
    assert "-m zipfile -e" in stage
    assert "LICENSE.txt" in stage
    assert "THIRD-PARTY-NOTICES.txt" in stage
    assert "--version" in stage
