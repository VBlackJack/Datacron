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
"""Static tests for the ripgrep binary shipped with the Windows installer."""

from __future__ import annotations

import argparse
import hashlib
import re
import runpy
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_WINDOWS_DIR = _ROOT / "packaging" / "windows"
_BUILD_SCRIPT = _WINDOWS_DIR / "build_installer.py"
_LOCK = _WINDOWS_DIR / "ripgrep.lock"
_NOTICES = _WINDOWS_DIR / "ripgrep-notices.txt"
_INSTALLER_SCRIPT = _WINDOWS_DIR / "datacron-installer.iss"
_RELEASE_WORKFLOW = _ROOT / ".github" / "workflows" / "release.yml"
_RUNTIME_WORKFLOW = _ROOT / ".github" / "workflows" / "runtime-validation.yml"
_CI_WORKFLOW = _ROOT / ".github" / "workflows" / "ci.yml"
_SCRIPT_GLOBALS = runpy.run_path(str(_BUILD_SCRIPT), run_name="installer_ripgrep_test")
_BUILD_ERROR = cast("type[RuntimeError]", _SCRIPT_GLOBALS["InstallerBuildError"])
_VALIDATE_RIPGREP = cast("Callable[[Path, str, str], str]", _SCRIPT_GLOBALS["validate_ripgrep"])
_READ_LOCK = cast("Callable[[Path], dict[str, str]]", _SCRIPT_GLOBALS["read_ripgrep_lock"])
_RESERVED = cast("tuple[str, ...]", _SCRIPT_GLOBALS["_RESERVED_ISCC_DEFINES"])
_BUILD_PARSER = cast("Callable[[], argparse.ArgumentParser]", _SCRIPT_GLOBALS["_build_parser"])
_VALIDATE_ISCC_ARGUMENTS = cast(
    "Callable[[Sequence[str]], None]",
    _SCRIPT_GLOBALS["_validate_additional_iscc_arguments"],
)


def _lock() -> dict[str, str]:
    return _READ_LOCK(_LOCK)


def test_the_lock_pins_the_version_the_ci_tests_with() -> None:
    ci = _CI_WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"choco install ripgrep --version (\d+\.\d+\.\d+)", ci)

    assert match is not None
    assert _lock()["version"] == match.group(1)


def test_the_lock_names_a_verifiable_archive() -> None:
    lock = _lock()

    assert re.fullmatch(r"[0-9a-f]{64}", lock["sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", lock["exe_sha256"])
    assert lock["url"].startswith("https://github.com/BurntSushi/ripgrep/releases/download/")
    assert f"/{lock['version']}/" in lock["url"]
    assert lock["url"].endswith("-x86_64-pc-windows-msvc.zip")


def test_the_notices_header_names_the_locked_version() -> None:
    header = _NOTICES.read_text(encoding="utf-8").splitlines()[0]

    assert f"ripgrep {_lock()['version']}" in header


def test_the_notices_carry_the_licences_of_the_binary() -> None:
    text = _NOTICES.read_text(encoding="utf-8")

    assert "PCRE2" in text
    assert "University of Cambridge" in text
    assert "Philip Hazel" in text
    assert "Zoltan Herczeg" in text
    assert "Redistribution and use in source and binary forms" in text
    assert "Permission is hereby granted" in text
    assert "This is free and unencumbered software" in text


def test_the_notices_have_no_mojibake() -> None:
    text = _NOTICES.read_bytes().decode("utf-8")

    assert "\u00c2\u00a9" not in text
    assert "\u00e2\u20ac" not in text


_FAKE_SHA = hashlib.sha256(b"placeholder").hexdigest()


def _fake_rg(tmp_path: Path) -> Path:
    executable = tmp_path / "rg.exe"
    executable.write_bytes(b"placeholder")
    return executable


def _fake_run(stdout: str, returncode: int = 0) -> Callable[..., subprocess.CompletedProcess[str]]:
    def fake_run(command: Sequence[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert list(command)[1:] == ["--version"]
        return subprocess.CompletedProcess(
            args=list(command), returncode=returncode, stdout=stdout, stderr=""
        )

    return fake_run


def test_ripgrep_version_accepts_the_locked_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        subprocess, "run", _fake_run("ripgrep 15.2.0 (rev abc)\n\nfeatures:+pcre2\n")
    )

    assert _VALIDATE_RIPGREP(_fake_rg(tmp_path), "15.2.0", _FAKE_SHA) == "ripgrep 15.2.0 (rev abc)"


@pytest.mark.parametrize("stdout", ["ripgrep 15.1.0\n", "ripgrep 15.2.01\n", "", "rg 15.2.0\n"])
def test_ripgrep_version_rejects_another_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str
) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run(stdout))

    with pytest.raises(_BUILD_ERROR, match="version mismatch"):
        _VALIDATE_RIPGREP(_fake_rg(tmp_path), "15.2.0", _FAKE_SHA)


def test_ripgrep_with_the_right_version_but_another_hash_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run("ripgrep 15.2.0 (rev abc)\n"))

    with pytest.raises(_BUILD_ERROR, match="hash mismatch"):
        _VALIDATE_RIPGREP(_fake_rg(tmp_path), "15.2.0", "0" * 64)


def test_the_hash_comparison_ignores_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run("ripgrep 15.2.0\n"))

    result = _VALIDATE_RIPGREP(_fake_rg(tmp_path), "15.2.0", _FAKE_SHA.upper())

    assert result == "ripgrep 15.2.0"


def test_ripgrep_version_rejects_a_failing_or_missing_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run("", returncode=3))
    with pytest.raises(_BUILD_ERROR, match="exit code 3"):
        _VALIDATE_RIPGREP(_fake_rg(tmp_path), "15.2.0", _FAKE_SHA)

    with pytest.raises(_BUILD_ERROR, match="missing"):
        _VALIDATE_RIPGREP(tmp_path / "absent.exe", "15.2.0", _FAKE_SHA)


def test_the_cli_requires_exactly_one_ripgrep_choice(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = _BUILD_PARSER()
    base = ["--app-version=2026.0721.01"]

    with pytest.raises(SystemExit):
        parser.parse_args(base)
    assert "one of the arguments --ripgrep-path --no-ripgrep is required" in (
        capsys.readouterr().err
    )

    with pytest.raises(SystemExit):
        parser.parse_args([*base, "--no-ripgrep", "--ripgrep-path=rg.exe"])
    assert "not allowed with argument" in capsys.readouterr().err

    namespace = parser.parse_args([*base, "--no-ripgrep"])
    assert namespace.no_ripgrep is True
    assert namespace.ripgrep_path is None


@pytest.mark.parametrize(
    "argument",
    [
        "/DRipgrepPath=C:/evil/rg.exe",
        "/dripgreppath=C:/evil/rg.exe",
        "-DRipgrepVersionVerified=0.0.0",
        "/DRIPGREPNOTICESPATH=C:/evil.txt",
    ],
)
def test_ripgrep_defines_cannot_be_forged(argument: str) -> None:
    with pytest.raises(_BUILD_ERROR, match="reserved version define"):
        _VALIDATE_ISCC_ARGUMENTS([argument])


def test_the_reserved_defines_list_the_ripgrep_symbols() -> None:
    assert "/dripgreppath" in _RESERVED
    assert "/dripgrepversionverified" in _RESERVED


def test_the_installer_places_ripgrep_outside_the_path_entry() -> None:
    installer = _INSTALLER_SCRIPT.read_text(encoding="utf-8")

    assert "#ifdef RipgrepPath" in installer
    assert "#ifndef RipgrepVersionVerified" in installer
    assert "#error Compile through build_installer.py to validate rg.exe first" in installer
    sources = [line for line in installer.splitlines() if line.startswith("Source:")]
    ripgrep_sources = [line for line in sources if "Ripgrep" in line]
    assert len(ripgrep_sources) == 2
    assert all(r'DestDir: "{app}\ripgrep"' in line for line in ripgrep_sources)
    assert all("ignoreversion" in line for line in ripgrep_sources)
    assert any('DestName: "rg.exe"' in line for line in ripgrep_sources)
    assert any("THIRD-PARTY-NOTICES.txt" in line for line in ripgrep_sources)
    assert "CloseApplicationsFilter=datacron.exe,rg.exe" in installer


def test_the_release_workflow_verifies_the_hash_before_building() -> None:
    workflow = _RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert "Get-FileHash" in workflow
    assert "packaging\\windows\\ripgrep.lock" in workflow
    assert '"--ripgrep-path=$env:DATACRON_BUNDLED_RG_EXE"' in workflow
    assert "DATACRON_RIPGREP_PATH=" not in workflow
    assert "exe_sha256" in workflow
    assert "rg.exe SHA-256 mismatch" in workflow
    assert "$versionOutput = @(& $rg --version)" in workflow
    assert "$versionLine -ne $expectedPrefix -and" in workflow
    assert workflow.index("Get-FileHash") < workflow.index("Build Windows installer")
    assert workflow.index("Get-FileHash") < workflow.index("Prepare optional Windows signing")


def test_every_other_installer_build_declares_its_ripgrep_choice() -> None:
    assert "--no-ripgrep" in _RUNTIME_WORKFLOW.read_text(encoding="utf-8")


def test_a_build_without_ripgrep_removes_a_stale_bundled_copy() -> None:
    installer = _INSTALLER_SCRIPT.read_text(encoding="utf-8")
    section = installer[installer.index("#ifndef RipgrepPath\n[InstallDelete]") :]
    section = section[: section.index("#endif")]

    assert r'Name: "{app}\ripgrep\rg.exe"' in section
    assert r'Name: "{app}\ripgrep\THIRD-PARTY-NOTICES.txt"' in section
