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
"""The release page carries the prepared CHANGELOG section, and it is checked before tagging."""

from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

import pytest

_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_SCRIPT: Final[Path] = _ROOT / "scripts" / "release_notes.py"
_CHANGELOG: Final[Path] = _ROOT / "CHANGELOG.md"
_GITHUB_BODY_LIMIT: Final[int] = 125_000
_SAMPLE: Final[str] = (
    "# Changelog\n\n## [Unreleased]\n\n## [2026.0102.00] - 2026-01-02\n\n"
    "### Fixed\n\n- Second.\n\n## [2026.0101.00] - 2026-01-01\n\n- First.\n"
)
_SECOND_SECTION: Final[str] = "### Fixed\n\n- Second.\n"

# The throwaway release repository of the preflight tests, loaded at run time: a static
# import would give mypy a second module name for that file.
preflight_tests = importlib.import_module(".test_release_preflight", __package__)
release_repo = preflight_tests.release_repo


def _extract(tmp_path: Path, changelog: str, tag: str) -> subprocess.CompletedProcess[str]:
    """Run the script the way the release job does: isolated, with no installed package."""
    source = tmp_path / "CHANGELOG.md"
    source.write_text(changelog, encoding="utf-8", newline="\n")
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(_SCRIPT),
            "--tag",
            tag,
            "--changelog",
            str(source),
            "--output",
            str(tmp_path / "notes.md"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )


def _written(tmp_path: Path) -> str:
    return (tmp_path / "notes.md").read_text(encoding="utf-8")


def test_the_command_writes_exactly_the_section_of_the_tagged_version(tmp_path: Path) -> None:
    result = _extract(tmp_path, _SAMPLE, "v2026.0102.00")

    assert result.returncode == 0, result.stderr
    assert _written(tmp_path) == _SECOND_SECTION


def test_the_last_section_runs_to_the_end_of_the_file(tmp_path: Path) -> None:
    result = _extract(tmp_path, _SAMPLE, "v2026.0101.00")

    assert result.returncode == 0, result.stderr
    assert _written(tmp_path) == "- First.\n"


@pytest.mark.parametrize(
    ("changelog", "tag", "message"),
    [
        (_SAMPLE, "v2026.0103.00", "has no section"),
        (
            "## [2026.0103.00] - 2026-01-03\n\n\n## [2026.0102.00]\n\n- x\n",
            "v2026.0103.00",
            "empty",
        ),
        ("## [2026.0103.00]\n\n" + "x" * _GITHUB_BODY_LIMIT + "\n", "v2026.0103.00", "too long"),
    ],
    ids=["absent", "empty", "too-long"],
)
def test_a_section_that_cannot_be_published_is_an_error(
    tmp_path: Path, changelog: str, tag: str, message: str
) -> None:
    result = _extract(tmp_path, changelog, tag)

    assert result.returncode == 1
    assert message in result.stderr
    assert not (tmp_path / "notes.md").exists()


def _real_versions() -> list[str]:
    text = _CHANGELOG.read_text(encoding="utf-8")
    return [name for name in re.findall(r"^## \[([^\]]+)\]", text, re.M) if name != "Unreleased"]


def test_every_released_version_of_the_real_changelog_has_publishable_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(_ROOT / "scripts"))
    extract_section = importlib.import_module("release_notes").extract_section

    changelog = _CHANGELOG.read_text(encoding="utf-8")
    versions = _real_versions()

    assert versions
    for version in versions:
        section = extract_section(changelog, version)
        assert section.strip(), version
        assert "\n## [" not in f"\n{section}", version


def test_a_past_version_gives_exactly_its_own_section(tmp_path: Path) -> None:
    changelog = _CHANGELOG.read_text(encoding="utf-8")
    after = changelog.split("\n## [2026.1226.00] - 2026-12-26\n", maxsplit=1)[1]
    expected = after.split("\n## [2026.1225.00]", maxsplit=1)[0].strip("\n") + "\n"

    result = _extract(tmp_path, changelog, "v2026.1226.00")

    assert result.returncode == 0, result.stderr
    assert _written(tmp_path) == expected


def _push_changelog(repo: Any, text: str) -> str:
    (repo.root / "CHANGELOG.md").write_text(text, encoding="utf-8", newline="\n")
    preflight_tests._git(repo.root, "add", "CHANGELOG.md")
    preflight_tests._git(repo.root, "commit", "-m", "docs: change the notes")
    preflight_tests._git(repo.root, "push", "origin", "main")
    head: str = preflight_tests._git(repo.root, "rev-parse", "HEAD").stdout.strip()
    return head


def test_clean_phase_refuses_a_version_without_release_notes(
    release_repo: Any,
) -> None:
    head = _push_changelog(release_repo, "## [Unreleased]\n")

    result = preflight_tests._preflight(release_repo, "clean", base_sha=head)

    assert result.returncode == 1
    assert "has no section" in result.stderr


def test_merged_phase_reads_the_notes_of_the_commit_being_tagged(
    release_repo: Any, tmp_path: Path
) -> None:
    preflight_tests._commit_release(release_repo)
    changelog = release_repo.root / "CHANGELOG.md"
    changelog.write_text("## [Unreleased]\n", encoding="utf-8", newline="\n")
    preflight_tests._git(release_repo.root, "add", "CHANGELOG.md")
    preflight_tests._git(release_repo.root, "commit", "-m", "docs: drop the notes")
    preflight_tests._merge_through_pull_request(release_repo, tmp_path)
    preflight_tests._git(release_repo.root, "fetch", "origin")
    preflight_tests._tag(release_repo, "origin/main")
    # The working tree has the section again; the commit that gets the tag does not.
    changelog.write_text(
        f"## [{preflight_tests._VERSION}]\n\n- Notes.\n", encoding="utf-8", newline="\n"
    )

    result = preflight_tests._preflight(release_repo, "merged")

    assert result.returncode == 1
    assert "has no section" in result.stderr


def test_tagged_phase_never_depends_on_the_release_notes(
    release_repo: Any,
) -> None:
    """That phase runs after the tag is public, where refusing would strand the release."""
    (release_repo.root / "CHANGELOG.md").unlink(missing_ok=True)
    preflight_tests._commit_release(release_repo)

    result = preflight_tests._preflight(release_repo, "tagged", tag=f"v{preflight_tests._VERSION}")

    assert result.returncode == 0, result.stderr
