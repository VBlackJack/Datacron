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
"""Extract the CHANGELOG section published on a release page.

The release job runs this file alone, with no installed package: it must import
the standard library only.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Final

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_TAG_PREFIX: Final[str] = "v"
_SECTION_PREFIX: Final[str] = "## ["
# GitHub refuses a longer release body. The margin is left for the generated notes
# that the publishing action appends after the section.
_GITHUB_BODY_LIMIT: Final[int] = 125_000
_GENERATED_NOTES_MARGIN: Final[int] = 25_000
_MAX_SECTION_CHARS: Final[int] = _GITHUB_BODY_LIMIT - _GENERATED_NOTES_MARGIN


class ReleaseNotesError(RuntimeError):
    """Raised when a version has no section that can be published."""


def extract_section(changelog: str, version: str) -> str:
    """Return the body of the ``## [version]`` section, without its heading."""
    lines = changelog.splitlines()
    heading = f"{_SECTION_PREFIX}{version}]"
    start = next((i for i, line in enumerate(lines) if line.startswith(heading)), None)
    if start is None:
        raise ReleaseNotesError(f"CHANGELOG.md has no section for {version}.")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith(_SECTION_PREFIX)),
        len(lines),
    )
    section = "\n".join(lines[start + 1 : end]).strip("\n")
    if not section.strip():
        raise ReleaseNotesError(f"The CHANGELOG.md section for {version} is empty.")
    if len(section) > _MAX_SECTION_CHARS:
        raise ReleaseNotesError(
            f"The CHANGELOG.md section for {version} is too long for a release page: "
            f"{len(section)} characters, at most {_MAX_SECTION_CHARS}."
        )
    return f"{section}\n"


def main(argv: list[str] | None = None) -> int:
    """Write the section of one release tag to a file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="release tag or version")
    parser.add_argument("--changelog", type=Path, default=_REPO_ROOT / "CHANGELOG.md")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        section = extract_section(
            args.changelog.read_text(encoding="utf-8"), args.tag.removeprefix(_TAG_PREFIX)
        )
        args.output.write_text(section, encoding="utf-8", newline="\n")
    except (OSError, ValueError, ReleaseNotesError) as exc:
        sys.stderr.write(f"Release notes failed: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
