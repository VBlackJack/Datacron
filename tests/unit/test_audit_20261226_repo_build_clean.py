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
"""Cleaning a build removes what the build script made, never the folder a person named."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Final

import pytest

_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_TIMEOUT_SECONDS: Final[int] = 90
_FAKE_PWSH_PYTHON: Final[str] = """\
if ($args[0] -eq '-c') {
    if ($args[1] -like '*__version__*') { Write-Output '2026.0721.01' }
    exit 0
}
$bundle = Join-Path $args[[array]::IndexOf($args, '--distpath') + 1] 'datacron'
$null = New-Item -ItemType Directory -Force $bundle
$exe = Join-Path $bundle 'datacron.exe'
if (Test-Path $exe) { exit 3 }
Set-Content -Path $exe -Value 'new'
exit 0
"""
_FAKE_BASH_PYTHON: Final[str] = """\
#!/usr/bin/env bash
[[ "$1" == "-c" ]] && exit 0
while [[ $# -gt 0 ]]; do
  [[ "$1" == "--distpath" ]] && dist="$2"
  shift
done
mkdir -p "$dist"
[[ -f "$dist/datacron" ]] && exit 3
printf 'new' > "$dist/datacron"
"""


def _git_bash() -> str | None:
    """A bash that understands this file system: Git's on Windows, never the WSL one."""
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


def _shell_path(path: Path) -> str:
    if os.name != "nt":
        return str(path)
    return f"/{path.drive[0].lower()}{path.as_posix()[2:]}"


def _sandbox(tmp_path: Path, script: str) -> tuple[Path, Path]:
    """A copy of one build script in a throwaway repository, with stale build output."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copyfile(_ROOT / "scripts" / script, repo / "scripts" / script)
    (repo / "packaging").mkdir()
    (repo / "packaging" / "datacron_launcher.py").write_text("", encoding="utf-8")
    (repo / "build" / "pyinstaller").mkdir(parents=True)
    (repo / "build" / "pyinstaller" / "stale.toc").write_text("stale", encoding="utf-8")
    output = tmp_path / "somebody"
    (output / "photos").mkdir(parents=True)
    (output / "letter.txt").write_text("keep", encoding="utf-8")
    (output / "photos" / "cat.jpg").write_text("keep", encoding="utf-8")
    return repo, output


def _assert_only_the_build_was_removed(repo: Path, output: Path, built: str) -> None:
    assert (output / "letter.txt").read_text(encoding="utf-8") == "keep"
    assert (output / "photos" / "cat.jpg").read_text(encoding="utf-8") == "keep"
    assert (output / built).read_text(encoding="utf-8").strip() == "new"
    assert not (repo / "build" / "pyinstaller" / "stale.toc").exists()


def _powershell_build(
    tmp_path: Path, repo: Path, output: Path, *options: str
) -> subprocess.CompletedProcess[str]:
    fake = tmp_path / "fake-python.ps1"
    fake.write_text(_FAKE_PWSH_PYTHON, encoding="utf-8")
    pwsh = shutil.which("pwsh")
    assert pwsh is not None
    return subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(repo / "scripts" / "build_installer.ps1"),
            "-Python",
            str(fake),
            "-OutputDir",
            str(output),
            *options,
        ],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
        check=False,
    )


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is not installed")
def test_powershell_clean_keeps_the_other_files_of_the_output_folder(tmp_path: Path) -> None:
    repo, output = _sandbox(tmp_path, "build_installer.ps1")
    # The one-file program of an earlier version of this script.
    (output / "datacron.exe").write_text("old", encoding="utf-8")
    (output / "datacron").mkdir()
    (output / "datacron" / "datacron.exe").write_text("old", encoding="utf-8")

    process = _powershell_build(tmp_path, repo, output, "-Clean")

    assert process.returncode == 0, process.stderr
    _assert_only_the_build_was_removed(repo, output, "datacron/datacron.exe")
    assert not (output / "datacron.exe").exists()


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is not installed")
@pytest.mark.parametrize("options", [(), ("-Clean",)])
def test_powershell_refuses_a_datacron_folder_it_did_not_build(
    tmp_path: Path, options: tuple[str, ...]
) -> None:
    """PyInstaller deletes the whole output folder: it must never be a person's."""
    repo, output = _sandbox(tmp_path, "build_installer.ps1")
    (output / "datacron").mkdir()
    (output / "datacron" / "thesis.txt").write_text("keep", encoding="utf-8")

    process = _powershell_build(tmp_path, repo, output, *options)

    assert process.returncode == 1
    assert (output / "datacron" / "thesis.txt").read_text(encoding="utf-8") == "keep"
    assert not (output / "datacron" / "datacron.exe").exists()


@pytest.mark.skipif(_git_bash() is None, reason="bash is not installed")
def test_shell_clean_keeps_the_other_files_of_the_output_folder(tmp_path: Path) -> None:
    repo, output = _sandbox(tmp_path, "build_installer.sh")
    (output / "datacron").write_text("old", encoding="utf-8")
    fake = tmp_path / "fake-python"
    fake.write_text(_FAKE_BASH_PYTHON, encoding="utf-8", newline="\n")
    fake.chmod(0o755)
    bash = _git_bash()
    assert bash is not None

    process = subprocess.run(
        [
            bash,
            _shell_path(repo / "scripts" / "build_installer.sh"),
            "--python",
            _shell_path(fake),
            "--output",
            _shell_path(output),
            "--clean",
        ],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
        check=False,
    )

    assert process.returncode == 0, process.stderr
    _assert_only_the_build_was_removed(repo, output, "datacron")
