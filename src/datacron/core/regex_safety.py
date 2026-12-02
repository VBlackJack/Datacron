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
"""Regex safety guards shared by runtime settings and enterprise system policies."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

__all__ = [
    "DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH",
    "has_catastrophic_regex_shape",
    "validate_secret_redaction_patterns",
]

DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH: Final[int] = 512
_BRACE_QUANTIFIER_RE: Final[re.Pattern[str]] = re.compile(r"^\{\d+(?:,\d*)?\}")
_BACKREF_QUANTIFIER_RE: Final[re.Pattern[str]] = re.compile(r"\\[1-9]\d*(?:[+*]|\{\d)")


def has_catastrophic_regex_shape(pattern: str) -> bool:
    """Return True if ``pattern`` has nested repetition or quantified alternation."""
    if _BACKREF_QUANTIFIER_RE.search(pattern):
        return True
    stack: list[bool] = []
    in_char_class = False
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "\\":
            index += 2
            continue
        if in_char_class:
            if char == "]":
                in_char_class = False
            index += 1
            continue
        if char == "[":
            in_char_class = True
            index += 1
            continue
        if char == "(":
            stack.append(False)
            index += 1
            continue
        if char == ")":
            has_inner = stack.pop() if stack else False
            next_slice = pattern[index + 1 :]
            is_quantified = next_slice.startswith(("+", "*")) or bool(
                _BRACE_QUANTIFIER_RE.match(next_slice)
            )
            if has_inner and is_quantified:
                return True
            if (has_inner or is_quantified) and stack:
                stack[-1] = True
            index += 1
            continue
        if stack and (
            char in {"+", "*", "|"}
            or (char == "{" and bool(_BRACE_QUANTIFIER_RE.match(pattern[index:])))
        ):
            stack[-1] = True
        index += 1
    return False


def validate_secret_redaction_patterns(patterns: Sequence[str]) -> list[str]:
    """Validate and compile-check secret redaction regex strings."""
    cleaned = [item for item in patterns if item]
    for pattern in cleaned:
        if len(pattern) > DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH:
            raise ValueError(f"secret redaction regex exceeds max length: {pattern!r}")
        if has_catastrophic_regex_shape(pattern):
            raise ValueError(
                f"secret redaction regex rejected as potentially catastrophic: {pattern!r}"
            )
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"invalid secret redaction regex: {pattern!r}") from exc
    return cleaned
