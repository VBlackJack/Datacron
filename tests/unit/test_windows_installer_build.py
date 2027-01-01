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
"""Tests for the fail-closed Windows installer build contract."""

from __future__ import annotations

import runpy
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_BUILD_SCRIPT = _ROOT / "packaging" / "windows" / "build_installer.py"
_INSTALLER_SCRIPT = _ROOT / "packaging" / "windows" / "datacron-installer.iss"
_RELEASE_WORKFLOW = _ROOT / ".github" / "workflows" / "release.yml"
_SCRIPT_GLOBALS = runpy.run_path(str(_BUILD_SCRIPT), run_name="installer_build_test")
_BUILD_ERROR = cast("type[RuntimeError]", _SCRIPT_GLOBALS["InstallerBuildError"])
_VALIDATE_PAYLOAD = cast(
    "Callable[[Path, str], str]",
    _SCRIPT_GLOBALS["validate_payload"],
)
_VALIDATE_ISCC_ARGUMENTS = cast(
    "Callable[[Sequence[str]], None]",
    _SCRIPT_GLOBALS["_validate_additional_iscc_arguments"],
)
_DEFAULT_ISCC_PATH = cast("Callable[[], Path]", _SCRIPT_GLOBALS["_default_iscc_path"])


def _payload(tmp_path: Path) -> Path:
    executable = tmp_path / "datacron.exe"
    executable.write_bytes(b"placeholder")
    runtime = tmp_path / "_internal-2026.0721.01"
    runtime.mkdir()
    (runtime / "python312.dll").write_bytes(b"placeholder")
    return executable


def test_payload_version_accepts_an_exact_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = _payload(tmp_path)

    def fake_run(command: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert command == [str(executable), "--version"]
        assert kwargs["check"] is False
        return subprocess.CompletedProcess(
            args=list(command),
            returncode=0,
            stdout="datacron 2026.0721.01\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert _VALIDATE_PAYLOAD(executable, "2026.0721.01") == "datacron 2026.0721.01"


def test_payload_version_rejects_a_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = _payload(tmp_path)

    def fake_run(command: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=list(command),
            returncode=0,
            stdout="datacron 2026.0715.00\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(_BUILD_ERROR, match="payload version mismatch") as error:
        _VALIDATE_PAYLOAD(executable, "2026.0721.01")
    assert "expected 'datacron 2026.0721.01'" in str(error.value)
    assert "got 'datacron 2026.0715.00'" in str(error.value)
    assert "Rebuild dist/datacron/datacron.exe" in str(error.value)


def test_payload_version_rejects_an_old_cli_without_version_option(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = _payload(tmp_path)

    def fake_run(command: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=list(command),
            returncode=2,
            stdout="",
            stderr="No such option: --version",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(_BUILD_ERROR, match="version check failed with exit code 2") as error:
        _VALIDATE_PAYLOAD(executable, "2026.0721.01")
    assert "No such option: --version" in str(error.value)
    assert "Rebuild dist/datacron/datacron.exe" in str(error.value)


def test_payload_version_rejects_a_missing_executable(tmp_path: Path) -> None:
    missing = tmp_path / "missing.exe"

    with pytest.raises(_BUILD_ERROR, match="Installer payload is missing") as error:
        _VALIDATE_PAYLOAD(missing, "2026.0721.01")
    assert "Rebuild dist/datacron/datacron.exe" in str(error.value)


@pytest.mark.parametrize(
    "argument",
    [
        "/DAppVersion=2026.0721.99",
        "/DPayloadPath=dist/fake.exe",
        "/dpayloadpath=C:/evil.exe",
        "/DPayloadVersionVerified=2026.0721.99",
        "/DRuntimePath=C:/evil",
        "-druntimepath=C:/evil",
        "/DRuntimeFileCount=0",
        "/DRehearseRejection",
        "-drehearserejection=1",
    ],
)
def test_reserved_version_defines_cannot_be_overridden(argument: str) -> None:
    with pytest.raises(_BUILD_ERROR, match="reserved version define"):
        _VALIDATE_ISCC_ARGUMENTS([argument])


def test_ci_and_iss_require_the_shared_version_guard() -> None:
    installer = _INSTALLER_SCRIPT.read_text(encoding="utf-8")
    workflow = _RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert "#ifndef PayloadVersionVerified" in installer
    assert "#if !SameStr(AppVersion, PayloadVersionVerified)" in installer
    assert "packaging\\windows\\build_installer.py @arguments" in workflow
    assert "& $iscc @arguments" not in workflow


def test_iscc_discovery_falls_through_to_path_when_the_convention_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-default Inno Setup install must still be found.

    PROGRAMFILES(X86) is set on every 64-bit Windows, so returning the
    conventional path whenever the variable exists made the PATH lookup
    unreachable there: an installation anywhere else failed with a path the user
    never chose, while ISCC.exe sat on their PATH.
    """
    elsewhere = tmp_path / "tools" / "ISCC.exe"
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_bytes(b"placeholder")
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "no-inno-here"))
    monkeypatch.setattr(
        _SCRIPT_GLOBALS["shutil"], "which", lambda name: str(elsewhere) if "ISCC" in name else None
    )

    assert _DEFAULT_ISCC_PATH() == elsewhere


def test_iscc_discovery_prefers_the_conventional_path_when_it_is_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guard the guard: the convention still wins when the compiler is where it belongs."""
    conventional = tmp_path / "Inno Setup 6" / "ISCC.exe"
    conventional.parent.mkdir(parents=True)
    conventional.write_bytes(b"placeholder")
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path))
    monkeypatch.setattr(_SCRIPT_GLOBALS["shutil"], "which", lambda _name: "C:/elsewhere/ISCC.exe")

    assert _DEFAULT_ISCC_PATH() == conventional


def _version_answers(monkeypatch: pytest.MonkeyPatch, stdout: str) -> None:
    def fake_run(command: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=list(command), returncode=0, stdout=stdout, stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)


@pytest.mark.parametrize("state", ["missing", "empty", "other_version"])
def test_a_payload_without_its_runtime_folder_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """A one-file executable, or a copy of the exe alone, must not be packaged."""
    executable = tmp_path / "datacron.exe"
    executable.write_bytes(b"placeholder")
    if state == "empty":
        (tmp_path / "_internal-2026.0721.01").mkdir()
    if state == "other_version":
        (tmp_path / "_internal-2026.0721.00").mkdir()
        (tmp_path / "_internal-2026.0721.00" / "python312.dll").write_bytes(b"x")
    _version_answers(monkeypatch, "datacron 2026.0721.01")

    with pytest.raises(_BUILD_ERROR, match="runtime folder"):
        _VALIDATE_PAYLOAD(executable, "2026.0721.01")


def test_the_compiler_is_given_the_runtime_folder_beside_the_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = _payload(tmp_path)
    nested = tmp_path / "_internal-2026.0721.01" / "datacron"
    nested.mkdir()
    (nested / "data.json").write_bytes(b"{}")
    compiler = tmp_path / "ISCC.exe"
    compiler.write_bytes(b"placeholder")
    output = tmp_path / "Datacron-Setup.exe"
    output.write_bytes(b"placeholder")
    commands: list[list[str]] = []

    def fake_run(command: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(list(command))
        return subprocess.CompletedProcess(
            args=list(command), returncode=0, stdout="datacron 2026.0721.01", stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    build = _SCRIPT_GLOBALS["build_installer"]
    monkeypatch.setitem(build.__globals__, "_INSTALLER_OUTPUT", output)

    build(
        app_version="2026.0721.01",
        executable=executable,
        iscc=compiler,
        additional_iscc_arguments=[],
    )

    runtime = executable.resolve().parent / "_internal-2026.0721.01"
    assert f"/DRuntimePath={runtime}" in commands[-1]
    # Every file of the runtime folder, subfolders included: setup counts them.
    assert "/DRuntimeFileCount=2" in commands[-1]


@pytest.mark.parametrize("rehearse", [False, True])
def test_the_rejection_rehearsal_is_defined_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rehearse: bool
) -> None:
    executable = _payload(tmp_path)
    compiler = tmp_path / "ISCC.exe"
    compiler.write_bytes(b"placeholder")
    output = tmp_path / "Datacron-Setup.exe"
    output.write_bytes(b"placeholder")
    commands: list[list[str]] = []

    def fake_run(command: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(list(command))
        return subprocess.CompletedProcess(
            args=list(command), returncode=0, stdout="datacron 2026.0721.01", stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    build = _SCRIPT_GLOBALS["build_installer"]
    monkeypatch.setitem(build.__globals__, "_INSTALLER_OUTPUT", output)

    build(
        app_version="2026.0721.01",
        executable=executable,
        iscc=compiler,
        additional_iscc_arguments=[],
        **({"rehearse_rejection": True} if rehearse else {}),
    )

    assert ("/DRehearseRejection" in commands[-1]) is rehearse


@pytest.mark.parametrize("rehearse", [False, True])
def test_the_rejection_flag_reaches_the_build(
    monkeypatch: pytest.MonkeyPatch, rehearse: bool
) -> None:
    calls: list[dict[str, object]] = []

    def fake_build(**kwargs: object) -> Path:
        calls.append(kwargs)
        return Path("Datacron-Setup.exe")

    main = _SCRIPT_GLOBALS["main"]
    monkeypatch.setitem(main.__globals__, "build_installer", fake_build)
    flag = ["--rehearse-rejection"] if rehearse else []

    assert main(["--app-version=2026.0721.01", "--no-ripgrep", *flag]) == 0
    assert calls[0]["rehearse_rejection"] is rehearse
