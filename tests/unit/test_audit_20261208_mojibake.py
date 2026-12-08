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
"""Guard against mojibake in every tracked text file.

Mojibake is UTF-8 text that was decoded as a legacy code page and saved again: an
accented letter becomes two or three unrelated characters. Every sequence is built
from code points so that this file never contains one itself.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Final

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_GIT_SAFE_DIRECTORY: Final[str] = f"safe.directory={_REPO_ROOT.as_posix()}"
_GIT_TIMEOUT_SECONDS: Final[int] = 60
_NUL: Final[bytes] = b"\x00"

# Code points of the damaged forms. 0xC3 0xA9 is "e acute" read as a legacy code page;
# 0xE2 0x20AC opens the damaged form of a dash, a quote or an ellipsis; 0xC2 followed by
# a symbol in 0xA0..0xBF is the damaged form of a non-breaking space or of a symbol.
_A_TILDE: Final[int] = 0xC3
_COPYRIGHT_SIGN: Final[int] = 0xA9
_A_CIRCUMFLEX: Final[int] = 0xE2
_EURO_SIGN: Final[int] = 0x20AC
_CAPITAL_A_CIRCUMFLEX: Final[int] = 0xC2
_SYMBOL_FIRST: Final[int] = 0xA0
_SYMBOL_LAST: Final[int] = 0xBF
_RIGHT_QUOTE: Final[int] = 0x2019
_RIGHT_GUILLEMET: Final[int] = 0xBB
_NO_BREAK_SPACE: Final[int] = 0xA0


def _chars(*points: int) -> str:
    """The text made of the given code points."""
    return "".join(chr(point) for point in points)


_MOJIBAKE: Final[re.Pattern[str]] = re.compile(
    "|".join(
        (
            re.escape(_chars(_A_TILDE, _COPYRIGHT_SIGN)),
            re.escape(_chars(_A_CIRCUMFLEX, _EURO_SIGN)),
            re.escape(chr(_CAPITAL_A_CIRCUMFLEX))
            + f"[{_chars(_SYMBOL_FIRST)}-{_chars(_SYMBOL_LAST)}]",
        )
    )
)

_FRENCH_PAGES_PREFIX: Final[str] = "docs/fr/"
_NESTED_PATH_DEPTH: Final[int] = 2


def _tracked_text_files() -> dict[str, str]:
    """Every tracked file that is UTF-8 text, keyed by repository-relative path."""
    git = shutil.which("git")
    assert git is not None, "the mojibake guard needs Git to list the tracked files"
    listing = subprocess.run(
        [git, "-c", _GIT_SAFE_DIRECTORY, "ls-files", "-z"],
        cwd=_REPO_ROOT,
        capture_output=True,
        check=True,
        timeout=_GIT_TIMEOUT_SECONDS,
    ).stdout.decode("utf-8")
    contents: dict[str, str] = {}
    for name in sorted(filter(None, listing.split("\0"))):
        path = _REPO_ROOT / name
        if not path.is_file():
            continue
        raw = path.read_bytes()
        if _NUL in raw:
            continue
        try:
            contents[name] = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return contents


def mojibake_findings(contents: dict[str, str]) -> list[str]:
    """One ``path:line`` entry per line that holds a mojibake sequence."""
    findings: list[str] = []
    for name, text in contents.items():
        for number, line in enumerate(text.split("\n"), start=1):
            match = _MOJIBAKE.search(line)
            if match is not None:
                findings.append(f"{name}:{number}: code point U+{ord(match.group()[0]):04X}")
    return findings


def test_scan_reaches_french_docs_and_a_nested_folder() -> None:
    """A scan that never opened a sub-directory is a green that proves nothing."""
    scanned = _tracked_text_files()

    assert scanned, "no tracked text file was scanned"
    assert any(name.startswith(_FRENCH_PAGES_PREFIX) for name in scanned), (
        "the scan never reached docs/fr"
    )
    assert any(name.count("/") >= _NESTED_PATH_DEPTH for name in scanned), (
        "the scan never reached a nested folder"
    )


def test_pattern_flags_damaged_text_and_spares_real_accents() -> None:
    """The detector fires on each documented sequence and ignores correct French."""
    damaged = (
        "caf" + _chars(_A_TILDE, _COPYRIGHT_SIGN),
        "it" + _chars(_A_CIRCUMFLEX, _EURO_SIGN, _RIGHT_QUOTE) + "s",
        "a" + _chars(_CAPITAL_A_CIRCUMFLEX, _NO_BREAK_SPACE) + "b",
        _chars(_CAPITAL_A_CIRCUMFLEX, _RIGHT_GUILLEMET),
    )
    clean = "caf" + chr(0xE9) + " " + chr(0xE0) + " " + chr(0xC2) + "ge " + chr(0xC9) + "mile"

    for text in damaged:
        assert mojibake_findings({"sample.md": text}), text
    assert mojibake_findings({"sample.md": clean}) == []


def test_tracked_files_hold_no_mojibake() -> None:
    """No tracked text file carries a damaged accent, dash or quote."""
    findings = mojibake_findings(_tracked_text_files())

    assert not findings, "\n".join(findings)
