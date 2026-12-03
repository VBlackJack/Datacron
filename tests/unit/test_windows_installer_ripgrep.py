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
import http.client
import io
import os
import re
import runpy
import subprocess
import sys
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
_WINDOWS_DIR = _ROOT / "packaging" / "windows"
_BUILD_SCRIPT = _WINDOWS_DIR / "build_installer.py"
_LOCK = _WINDOWS_DIR / "ripgrep.lock"
_NOTICES = _WINDOWS_DIR / "ripgrep-notices.txt"
_INSTALLER_SCRIPT = _WINDOWS_DIR / "datacron-installer.iss"
_RELEASE_WORKFLOW = _ROOT / ".github" / "workflows" / "release.yml"
_FETCH_SCRIPT = _WINDOWS_DIR / "fetch_ripgrep.py"
_RUNTIME_WORKFLOW = _ROOT / ".github" / "workflows" / "runtime-validation.yml"
_CI_WORKFLOW = _ROOT / ".github" / "workflows" / "ci.yml"
_SCRIPT_GLOBALS = runpy.run_path(str(_BUILD_SCRIPT), run_name="installer_ripgrep_test")
_BUILD_ERROR = cast("type[RuntimeError]", _SCRIPT_GLOBALS["InstallerBuildError"])
_VALIDATE_RIPGREP = cast("Callable[[Path, str, str], str]", _SCRIPT_GLOBALS["validate_ripgrep"])
_READ_LOCK = cast("Callable[[Path], dict[str, str]]", _SCRIPT_GLOBALS["read_ripgrep_lock"])
_FETCH_PINNED = cast("Callable[..., Path]", _SCRIPT_GLOBALS["fetch_pinned_ripgrep"])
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


def _workflow_steps(text: str) -> list[str]:
    return re.split(r"(?m)^      - name: ", text)[1:]


def test_the_release_workflow_verifies_the_hash_before_building() -> None:
    workflow = _RELEASE_WORKFLOW.read_text(encoding="utf-8")
    fetch_call = (
        "packaging/windows/fetch_ripgrep.py --dest "
        '"$env:RUNNER_TEMP\\ripgrep-download" --github-env DATACRON_BUNDLED_RG_EXE'
    )
    fetch_steps = [step for step in _workflow_steps(workflow) if fetch_call in step]

    assert len(fetch_steps) == 1
    step = fetch_steps[0]
    assert step.startswith("Fetch and verify the pinned ripgrep")
    assert "if: runner.os == 'Windows'" in step
    assert "continue-on-error" not in step
    assert "shell: pwsh" in step
    assert step.index(fetch_call) < step.index("$LASTEXITCODE -ne 0")
    assert '"--ripgrep-path=$env:DATACRON_BUNDLED_RG_EXE"' in workflow
    assert "DATACRON_RIPGREP_PATH=" not in workflow
    assert workflow.index(fetch_call) < workflow.index("Build Windows installer")
    assert workflow.index(fetch_call) < workflow.index("Prepare optional Windows signing")


def test_every_other_installer_build_declares_its_ripgrep_choice() -> None:
    text = _RUNTIME_WORKFLOW.read_text(encoding="utf-8")
    assert "--no-ripgrep" in text
    assert '"--ripgrep-path=$env:DATACRON_BUNDLED_RG_EXE"' in text


def test_runtime_validation_installs_the_pinned_ripgrep_and_requires_its_scenarios() -> None:
    text = _RUNTIME_WORKFLOW.read_text(encoding="utf-8")
    workflow = yaml.load(text, Loader=yaml.BaseLoader)  # noqa: S506
    steps = workflow["jobs"]["windows-install"]["steps"]
    names = [step.get("name") for step in steps]

    fetch = next(i for i, s in enumerate(steps) if "fetch_ripgrep.py" in s.get("run", ""))
    assert "--github-env DATACRON_BUNDLED_RG_EXE" in steps[fetch]["run"]
    assert fetch < names.index("Build installer")

    verify = steps[names.index("Verify install and reinstall with runtime PATH restricted")]["run"]
    for option in (
        "--require-ripgrep-scenarios",
        "--ripgrep-sha256",
        "--ripgrep-notices-sha256",
        "--no-ripgrep-installer",
        "--no-ripgrep-sha256",
    ):
        assert option in verify

    assert "DATACRON_RIPGREP_PATH=" not in text
    paths = workflow["on"]["pull_request"]["paths"]
    assert "packaging/**" in paths
    assert "scripts/verify_windows_install.py" in paths


def test_a_build_without_ripgrep_removes_a_stale_bundled_copy() -> None:
    installer = _INSTALLER_SCRIPT.read_text(encoding="utf-8")
    section = installer[installer.index("#ifndef RipgrepPath\n[InstallDelete]") :]
    section = section[: section.index("#endif")]

    assert r'Name: "{app}\ripgrep\rg.exe"' in section
    assert r'Name: "{app}\ripgrep\THIRD-PARTY-NOTICES.txt"' in section


def test_a_hash_mismatch_never_executes_the_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def must_not_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("an unverified binary must never be executed")

    monkeypatch.setattr(subprocess, "run", must_not_run)

    with pytest.raises(_BUILD_ERROR, match="hash mismatch"):
        _VALIDATE_RIPGREP(_fake_rg(tmp_path), "15.2.0", "0" * 64)


_FETCH_VERSION = "15.2.0"
_FETCH_URL = "https://example.test/ripgrep.zip"
_FETCH_EXE = b"fake-rg-binary"


def _zip_bytes(members: dict[str, bytes] | Sequence[tuple[str, bytes]]) -> bytes:
    items = members.items() if isinstance(members, dict) else members
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, content in items:
            bundle.writestr(name, content)
    return buffer.getvalue()


def _write_lock(
    tmp_path: Path,
    archive: bytes,
    *,
    url: str = _FETCH_URL,
    exe: bytes = _FETCH_EXE,
    archive_sha256: str | None = None,
    exe_sha256: str | None = None,
) -> Path:
    lock = tmp_path / "ripgrep.lock"
    lock.write_text(
        "\n".join(
            [
                f"version={_FETCH_VERSION}",
                f"url={url}",
                f"sha256={archive_sha256 or hashlib.sha256(archive).hexdigest()}",
                f"exe_sha256={exe_sha256 or hashlib.sha256(exe).hexdigest()}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return lock


def _opener(payload: bytes, calls: list[str] | None = None) -> Callable[..., Any]:
    def opener(url: str, **_kwargs: object) -> io.BytesIO:
        if calls is not None:
            calls.append(url)
        return io.BytesIO(payload)

    return opener


def _must_not_open_zip(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("the archive must not be opened before its hash matches")


def _fetch(
    tmp_path: Path,
    archive: bytes,
    *,
    lock: Path | None = None,
    destination: Path | None = None,
) -> Path:
    return _FETCH_PINNED(
        destination if destination is not None else tmp_path / "area" / "download",
        lock_path=lock if lock is not None else _write_lock(tmp_path, archive),
        opener=_opener(archive),
    )


def test_fetch_pinned_ripgrep_writes_only_the_verified_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"ripgrep-15.2.0/rg.exe": _FETCH_EXE, "ripgrep-15.2.0/doc/README": b"x"})
    monkeypatch.setattr(subprocess, "run", _fake_run(f"ripgrep {_FETCH_VERSION}\n"))
    destination = tmp_path / "area" / "download"

    result = _fetch(tmp_path, archive, destination=destination)

    assert result == (destination / "rg.exe").resolve()
    assert result.is_absolute()
    assert result.read_bytes() == _FETCH_EXE
    assert [entry.name for entry in destination.iterdir()] == ["rg.exe"]


def test_fetch_pinned_ripgrep_accepts_an_existing_empty_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"rg.exe": _FETCH_EXE})
    monkeypatch.setattr(subprocess, "run", _fake_run(f"ripgrep {_FETCH_VERSION}\n"))
    destination = tmp_path / "empty"
    destination.mkdir()

    assert _fetch(tmp_path, archive, destination=destination).read_bytes() == _FETCH_EXE


def test_fetch_pinned_ripgrep_refuses_an_archive_hash_mismatch_before_opening_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"rg.exe": _FETCH_EXE})
    lock = _write_lock(tmp_path, archive, archive_sha256="0" * 64)
    monkeypatch.setattr(zipfile, "ZipFile", _must_not_open_zip)
    destination = tmp_path / "area" / "download"

    with pytest.raises(_BUILD_ERROR, match="archive SHA-256 mismatch"):
        _fetch(tmp_path, archive, lock=lock, destination=destination)

    assert list(destination.iterdir()) == []


def test_fetch_pinned_ripgrep_refuses_an_exe_hash_mismatch_before_writing_or_executing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"rg.exe": _FETCH_EXE})
    lock = _write_lock(tmp_path, archive, exe_sha256="0" * 64)

    def must_not_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("an unverified binary must never be executed")

    monkeypatch.setattr(subprocess, "run", must_not_run)
    destination = tmp_path / "area" / "download"

    with pytest.raises(_BUILD_ERROR, match=r"rg\.exe SHA-256 mismatch"):
        _fetch(tmp_path, archive, lock=lock, destination=destination)

    assert list(destination.iterdir()) == []


@pytest.mark.parametrize(
    "members",
    [
        [("ripgrep/readme.txt", b"x")],
        [("a/rg.exe", _FETCH_EXE), ("b/RG.EXE", _FETCH_EXE)],
        [("ripgrep/rg.exe.sig", _FETCH_EXE)],
    ],
)
def test_fetch_pinned_ripgrep_requires_exactly_one_rg_exe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, members: list[tuple[str, bytes]]
) -> None:
    archive = _zip_bytes(members)
    monkeypatch.setattr(subprocess, "run", _fake_run(f"ripgrep {_FETCH_VERSION}\n"))
    destination = tmp_path / "area" / "download"

    with pytest.raises(_BUILD_ERROR, match=r"exactly one rg\.exe"):
        _fetch(tmp_path, archive, destination=destination)

    assert list(destination.iterdir()) == []


@pytest.mark.parametrize(
    "member_name", ["../evil/rg.exe", "ripgrep-15\\rg.exe", "..\\evil\\rg.exe"]
)
def test_fetch_pinned_ripgrep_never_lets_the_member_name_form_the_output_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, member_name: str
) -> None:
    archive = _zip_bytes([(member_name, _FETCH_EXE)])
    monkeypatch.setattr(subprocess, "run", _fake_run(f"ripgrep {_FETCH_VERSION}\n"))
    destination = tmp_path / "area" / "download"

    result = _fetch(tmp_path, archive, destination=destination)

    assert result == (destination / "rg.exe").resolve()
    assert [entry.name for entry in destination.iterdir()] == ["rg.exe"]
    assert [entry.name for entry in (tmp_path / "area").iterdir()] == ["download"]
    assert not (tmp_path / "evil").exists()


def test_fetch_pinned_ripgrep_refuses_a_non_https_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"rg.exe": _FETCH_EXE})
    lock = _write_lock(tmp_path, archive, url="http://example.test/ripgrep.zip")
    calls: list[str] = []

    with pytest.raises(_BUILD_ERROR, match="https://"):
        _FETCH_PINNED(
            tmp_path / "area" / "download", lock_path=lock, opener=_opener(archive, calls)
        )

    assert calls == []
    assert not (tmp_path / "area").exists()


def test_fetch_pinned_ripgrep_enforces_the_size_cap_while_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"rg.exe": _FETCH_EXE})
    lock = _write_lock(tmp_path, archive)
    monkeypatch.setitem(_FETCH_PINNED.__globals__, "_RIPGREP_DOWNLOAD_MAX_BYTES", len(archive) - 1)
    monkeypatch.setattr(zipfile, "ZipFile", _must_not_open_zip)

    with pytest.raises(_BUILD_ERROR, match="byte limit"):
        _fetch(tmp_path, archive, lock=lock)


def test_fetch_pinned_ripgrep_refuses_a_non_empty_destination(tmp_path: Path) -> None:
    archive = _zip_bytes({"rg.exe": _FETCH_EXE})
    destination = tmp_path / "busy"
    destination.mkdir()
    (destination / "keep.txt").write_text("keep", encoding="utf-8")
    calls: list[str] = []

    with pytest.raises(_BUILD_ERROR, match="empty or absent"):
        _FETCH_PINNED(
            destination,
            lock_path=_write_lock(tmp_path, archive),
            opener=_opener(archive, calls),
        )

    assert calls == []
    assert [entry.name for entry in destination.iterdir()] == ["keep.txt"]


class _IncompleteStream:
    """A response whose body is cut short, as a dropped connection does."""

    def __enter__(self) -> _IncompleteStream:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self, _size: int = -1) -> bytes:
        raise http.client.IncompleteRead(b"partial", 10)


def test_fetch_pinned_ripgrep_turns_an_incomplete_read_into_a_build_error(
    tmp_path: Path,
) -> None:
    archive = _zip_bytes({"rg.exe": _FETCH_EXE})

    def opener(_url: str, **_kwargs: object) -> _IncompleteStream:
        return _IncompleteStream()

    with pytest.raises(_BUILD_ERROR, match="Could not download ripgrep"):
        _FETCH_PINNED(
            tmp_path / "download", lock_path=_write_lock(tmp_path, archive), opener=opener
        )


def test_fetch_pinned_ripgrep_removes_the_written_binary_when_validation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"rg.exe": _FETCH_EXE})
    monkeypatch.setattr(subprocess, "run", _fake_run("ripgrep 1.0.0\n"))
    destination = tmp_path / "download"

    with pytest.raises(_BUILD_ERROR):
        _fetch(tmp_path, archive, destination=destination)

    assert not (destination / "rg.exe").exists()


def _cli_environment() -> dict[str, str]:
    removed = {"DATACRON_MEMORY_ROOT", "DATACRON_WRITE_PATHS", "GITHUB_ENV"}
    return {name: value for name, value in os.environ.items() if name not in removed}


def test_the_fetch_cli_refuses_to_export_the_runtime_override_variable(tmp_path: Path) -> None:
    destination = tmp_path / "download"
    environment = _cli_environment()
    environment["GITHUB_ENV"] = str(tmp_path / "github_env")

    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            str(_FETCH_SCRIPT),
            "--dest",
            str(destination),
            "--github-env",
            "DATACRON_RIPGREP_PATH",
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )

    assert completed.returncode == 1
    assert completed.stdout == ""
    assert "[ripgrep] ERROR:" in completed.stderr
    assert "DATACRON_RIPGREP_PATH" in completed.stderr
    assert not destination.exists()
    assert not (tmp_path / "github_env").exists()


def test_the_fetch_cli_refuses_github_env_when_the_variable_is_unset(tmp_path: Path) -> None:
    destination = tmp_path / "download"

    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            str(_FETCH_SCRIPT),
            "--dest",
            str(destination),
            "--github-env",
            "DATACRON_BUNDLED_RG_EXE",
        ],
        capture_output=True,
        text=True,
        env=_cli_environment(),
        check=False,
    )

    assert completed.returncode == 1
    assert "[ripgrep] ERROR:" in completed.stderr
    assert "GITHUB_ENV" in completed.stderr
    assert not destination.exists()


@pytest.mark.parametrize(
    "name", ["bad-name", "lower", "1ABC", "PATH", "GITHUB_PATH", "RUNNER_TEMP"]
)
def test_the_fetch_cli_refuses_an_unsafe_github_env_name_before_any_download(
    tmp_path: Path, name: str
) -> None:
    destination = tmp_path / "download"
    environment = _cli_environment()
    environment["GITHUB_ENV"] = str(tmp_path / "github_env")

    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            str(_FETCH_SCRIPT),
            "--dest",
            str(destination),
            "--github-env",
            name,
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )

    assert completed.returncode == 1
    assert completed.stdout == ""
    assert "[ripgrep] ERROR:" in completed.stderr
    assert not destination.exists()
    assert not (tmp_path / "github_env").exists()
