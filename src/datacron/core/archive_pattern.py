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
"""Pure helpers for the ``organization.archive_subfolder`` pattern.

The pattern is a relative folder such as ``archive/{year}``. The only token is
``{year}``. This module has no dependency on the configuration models so both
the models and the planner can use it without an import cycle.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Final

__all__ = [
    "ARCHIVE_YEAR_PLACEHOLDER",
    "SAMPLE_YEAR",
    "YEAR_DIGITS",
    "archive_pattern_hits_excluded",
    "archive_pattern_needs_year",
    "fold_folder_name",
    "normalize_archive_subfolder",
    "render_archive_subfolder",
]

ARCHIVE_YEAR_PLACEHOLDER: Final[str] = "{year}"
SAMPLE_YEAR: Final[int] = 2026
YEAR_DIGITS: Final[int] = 4
_YEAR_REGEX: Final[str] = rf"\d{{{YEAR_DIGITS}}}"
_SEPARATOR: Final[str] = "/"
_WINDOWS_SEPARATOR: Final[str] = "\\"
_DRIVE_MARK: Final[str] = ":"
_HIDDEN_PREFIX: Final[str] = "."
_SPECIAL_SEGMENTS: Final[frozenset[str]] = frozenset({"", ".", ".."})
_INVALID_CHARACTERS: Final[frozenset[str]] = frozenset('<>"|?*')
_CONTROL_BOUNDARY: Final[int] = 32
_BRACES: Final[tuple[str, str]] = ("{", "}")
_SUPERSCRIPT_DIGITS: Final[str] = "\u00b9\u00b2\u00b3"
# Mirror of ``datacron.core.paths.WINDOWS_RESERVED_NAMES``: that module imports the
# configuration models, so it cannot be imported from here. A unit test pins the
# two sets together.
RESERVED_WINDOWS_NAMES: Final[frozenset[str]] = frozenset(
    {
        "aux",
        "clock$",
        "con",
        "conin$",
        "conout$",
        "nul",
        "prn",
        *(f"com{number}" for number in range(1, 10)),
        *(f"com{number}" for number in _SUPERSCRIPT_DIGITS),
        *(f"lpt{number}" for number in range(1, 10)),
        *(f"lpt{number}" for number in _SUPERSCRIPT_DIGITS),
    }
)


def fold_folder_name(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def archive_pattern_needs_year(pattern: str) -> bool:
    """True when the pattern names the year of the note's created date."""
    return ARCHIVE_YEAR_PLACEHOLDER in pattern


def render_archive_subfolder(pattern: str, year: int | None) -> str | None:
    """Render the pattern for one year; ``None`` when a year is needed and absent."""
    if not archive_pattern_needs_year(pattern):
        return pattern
    if year is None:
        return None
    return pattern.replace(ARCHIVE_YEAR_PLACEHOLDER, f"{year:0{YEAR_DIGITS}d}")


def normalize_archive_subfolder(value: object) -> str:
    """Normalize and validate one archive pattern; raise ``ValueError`` when unsafe."""
    if not isinstance(value, str):
        raise ValueError("organization archive_subfolder must be a string")
    spelled = value.strip().replace(_WINDOWS_SEPARATOR, _SEPARATOR)
    if spelled.startswith(_SEPARATOR) or _DRIVE_MARK in spelled:
        raise ValueError(f"organization archive_subfolder must be vault-relative; got {value!r}")
    trimmed = spelled.strip(_SEPARATOR)
    if not trimmed:
        raise ValueError("organization archive_subfolder must not be empty")
    for segment in trimmed.split(_SEPARATOR):
        _validate_segment(segment, value)
    return trimmed


def _validate_segment(segment: str, original: str) -> None:
    if segment in _SPECIAL_SEGMENTS:
        raise ValueError(
            f"organization archive_subfolder must not traverse directories: {original!r}"
        )
    if segment.startswith(_HIDDEN_PREFIX):
        raise ValueError(
            f"organization archive_subfolder must not use a hidden segment: {segment!r}"
        )
    bare = segment.replace(ARCHIVE_YEAR_PLACEHOLDER, "")
    if any(brace in bare for brace in _BRACES):
        raise ValueError(
            f"organization archive_subfolder allows only the year placeholder, found {original!r}"
        )
    rendered = segment.replace(ARCHIVE_YEAR_PLACEHOLDER, f"{SAMPLE_YEAR:0{YEAR_DIGITS}d}")
    if any(
        ord(character) < _CONTROL_BOUNDARY or character in _INVALID_CHARACTERS
        for character in rendered
    ):
        raise ValueError(
            f"organization archive_subfolder contains an invalid character: {segment!r}"
        )
    if rendered.endswith((" ", ".")):
        raise ValueError(
            f"organization archive_subfolder segments must not end with a dot or space: {segment!r}"
        )
    if rendered.split(".", maxsplit=1)[0].casefold() in RESERVED_WINDOWS_NAMES:
        raise ValueError(
            f"organization archive_subfolder uses a reserved Windows name: {segment!r}"
        )


def archive_pattern_hits_excluded(pattern: str, excluded: Iterable[str]) -> str | None:
    """Return the first excluded folder a segment of the pattern can equal, if any.

    ``excluded`` holds raw folder names; both sides are compared NFC then casefold,
    like the admission policy. A segment with the year token is matched as a regex
    where the token stands for four digits.
    """
    keys = {fold_folder_name(item): item for item in excluded}
    for segment in pattern.split(_SEPARATOR):
        if not archive_pattern_needs_year(segment):
            hit = keys.get(fold_folder_name(segment))
            if hit is not None:
                return hit
            continue
        regex = re.compile(
            _YEAR_REGEX.join(
                re.escape(part)
                for part in fold_folder_name(segment).split(ARCHIVE_YEAR_PLACEHOLDER)
            )
        )
        for key, original in keys.items():
            if regex.fullmatch(key) is not None:
                return original
    return None
