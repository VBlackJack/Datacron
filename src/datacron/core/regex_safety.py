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

import importlib
import re
from collections.abc import Sequence
from typing import Any, Final

__all__ = [
    "DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH",
    "has_catastrophic_regex_shape",
    "validate_secret_redaction_patterns",
]

DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH: Final[int] = 512
_CONSECUTIVE_UNBOUNDED_LIMIT: Final[int] = 3
_SAMPLE_CODEPOINTS: Final[int] = 512
_IGNORECASE_FLAG: Final[int] = int(re.IGNORECASE)
_CATEGORY_CLASSES: Final[dict[str, str]] = {
    "digit": r"\d",
    "not_digit": r"\D",
    "space": r"\s",
    "not_space": r"\S",
    "word": r"\w",
    "not_word": r"\W",
}
_RE_PARSER: Any = importlib.import_module("re._parser")
_REPEAT_OPCODES: Final[frozenset[Any]] = frozenset(
    {
        _RE_PARSER.MAX_REPEAT,
        _RE_PARSER.MIN_REPEAT,
        _RE_PARSER.POSSESSIVE_REPEAT,
    }
)


# Codepoints at or above the bound are not enumerated. Each class of them is modelled by
# one sentinel so categories and negations stay comparable, and any explicit literal or
# range reaching the bound makes the set unknown (treated as overlapping).
_HIGH_DIGIT: Final[int] = _SAMPLE_CODEPOINTS
_HIGH_SPACE: Final[int] = _SAMPLE_CODEPOINTS + 1
_HIGH_WORD: Final[int] = _SAMPLE_CODEPOINTS + 2
_HIGH_OTHER: Final[int] = _SAMPLE_CODEPOINTS + 3
_ALL_HIGH: Final[frozenset[int]] = frozenset({_HIGH_DIGIT, _HIGH_SPACE, _HIGH_WORD, _HIGH_OTHER})
_UNIVERSE: Final[frozenset[int]] = frozenset(range(_SAMPLE_CODEPOINTS)) | _ALL_HIGH
_CATEGORY_HIGH: Final[dict[str, frozenset[int]]] = {
    "digit": frozenset({_HIGH_DIGIT}),
    "not_digit": _ALL_HIGH - {_HIGH_DIGIT},
    "space": frozenset({_HIGH_SPACE}),
    "not_space": _ALL_HIGH - {_HIGH_SPACE},
    "word": frozenset({_HIGH_DIGIT, _HIGH_WORD}),
    "not_word": frozenset({_HIGH_SPACE, _HIGH_OTHER}),
}


def _category_codepoints(category: Any) -> frozenset[int] | None:
    name = str(category).replace("CATEGORY_", "").lower()
    pattern = _CATEGORY_CLASSES.get(name)
    if pattern is None:
        return None
    compiled = re.compile(pattern)
    low = frozenset(cp for cp in range(_SAMPLE_CODEPOINTS) if compiled.fullmatch(chr(cp)))
    return low | _CATEGORY_HIGH[name]


def _in_codepoints(items: Any) -> frozenset[int] | None:
    members: set[int] = set()
    negate = False
    for opcode, value in items:
        if opcode == _RE_PARSER.NEGATE:
            negate = True
        elif opcode == _RE_PARSER.LITERAL:
            if value >= _SAMPLE_CODEPOINTS:
                return None
            members.add(value)
        elif opcode == _RE_PARSER.RANGE:
            if value[1] >= _SAMPLE_CODEPOINTS:
                return None
            members.update(range(value[0], value[1] + 1))
        elif opcode == _RE_PARSER.CATEGORY:
            cat = _category_codepoints(value)
            if cat is None:
                return None
            members |= cat
        else:
            return None
    return _UNIVERSE - members if negate else frozenset(members)


def _repeat_codepoints(inner: Any, *, ignorecase: bool) -> frozenset[int] | None:
    """Return the modelled codepoints a single-atom repeat body can match, or None if unknown.

    Unknown means "may overlap anything": case folding is not modelled, so any
    IGNORECASE scope makes every set unknown.
    """
    if ignorecase or len(inner) != 1:
        return None
    opcode, value = inner[0]
    result: frozenset[int] | None = None
    if opcode == _RE_PARSER.LITERAL:
        result = frozenset({value}) if value < _SAMPLE_CODEPOINTS else None
    elif opcode == _RE_PARSER.NOT_LITERAL:
        result = _UNIVERSE - {value} if value < _SAMPLE_CODEPOINTS else None
    elif opcode == _RE_PARSER.ANY:
        result = _UNIVERSE - {ord("\n")}
    elif opcode == _RE_PARSER.IN:
        result = _in_codepoints(value)
    elif opcode == _RE_PARSER.CATEGORY:
        result = _category_codepoints(value)
    return result


def _check_repeat_node(av: Any, *, in_repeat: bool, ignorecase: bool) -> tuple[bool, bool]:
    min_count, max_count, inner = av
    is_variable = (min_count != max_count) or (max_count == _RE_PARSER.MAXREPEAT)
    is_multi = (max_count == _RE_PARSER.MAXREPEAT) or (max_count > 1)
    if in_repeat and is_variable:
        return True, False
    if _subpattern_has_catastrophic_node(
        inner, in_repeat=in_repeat or is_multi, ignorecase=ignorecase
    ):
        return True, False
    return False, max_count == _RE_PARSER.MAXREPEAT


def _check_non_repeat_node(opcode: Any, av: Any, *, in_repeat: bool, ignorecase: bool) -> bool:
    result = False
    if opcode in {_RE_PARSER.SUBPATTERN, _RE_PARSER.ATOMIC_GROUP}:
        inner = av[-1] if opcode == _RE_PARSER.SUBPATTERN else av
        scoped = ignorecase
        if opcode == _RE_PARSER.SUBPATTERN:
            scoped = (ignorecase or bool(av[1] & _IGNORECASE_FLAG)) and not av[2] & _IGNORECASE_FLAG
        result = _subpattern_has_catastrophic_node(inner, in_repeat=in_repeat, ignorecase=scoped)
    elif opcode == _RE_PARSER.BRANCH:
        result = in_repeat or any(
            _subpattern_has_catastrophic_node(branch, in_repeat=False, ignorecase=ignorecase)
            for branch in av[1]
        )
    elif opcode in {_RE_PARSER.ASSERT, _RE_PARSER.ASSERT_NOT}:
        result = _subpattern_has_catastrophic_node(
            av[1], in_repeat=in_repeat, ignorecase=ignorecase
        )
    elif opcode == _RE_PARSER.GROUPREF:
        result = in_repeat
    elif opcode == _RE_PARSER.GROUPREF_EXISTS:
        yes_pat, no_pat = av[1], av[2]
        result = (
            in_repeat
            or _subpattern_has_catastrophic_node(
                yes_pat, in_repeat=in_repeat, ignorecase=ignorecase
            )
            or (
                no_pat is not None
                and _subpattern_has_catastrophic_node(
                    no_pat, in_repeat=in_repeat, ignorecase=ignorecase
                )
            )
        )
    return result


def _subpattern_has_catastrophic_node(nodes: Any, *, in_repeat: bool, ignorecase: bool) -> bool:
    consecutive_unbounded = 0
    previous_set: frozenset[int] | None = None
    for opcode, av in nodes:
        if opcode in _REPEAT_OPCODES:
            catastrophic, unbounded = _check_repeat_node(
                av, in_repeat=in_repeat, ignorecase=ignorecase
            )
            if catastrophic:
                return True
            current_set = _repeat_codepoints(av[2], ignorecase=ignorecase) if unbounded else None
            disjoint = (
                consecutive_unbounded > 0
                and previous_set is not None
                and current_set is not None
                and previous_set.isdisjoint(current_set)
            )
            if not unbounded:
                consecutive_unbounded = 0
            elif disjoint:
                consecutive_unbounded = 1
            else:
                consecutive_unbounded += 1
            previous_set = current_set
            if consecutive_unbounded >= _CONSECUTIVE_UNBOUNDED_LIMIT:
                return True
            continue
        consecutive_unbounded = 0
        previous_set = None
        if _check_non_repeat_node(opcode, av, in_repeat=in_repeat, ignorecase=ignorecase):
            return True
    return False


def has_catastrophic_regex_shape(pattern: str, flags: int = 0) -> bool:
    """Return True if ``pattern`` has nested repetition, quantified alternation, or backrefs.

    ``flags`` are the ``re`` flags the caller will compile with; inline flags are read
    from the pattern itself.
    """
    try:
        parsed = _RE_PARSER.parse(pattern, int(flags))
    except re.error:
        return False
    ignorecase = bool((int(flags) | parsed.state.flags) & _IGNORECASE_FLAG)
    return _subpattern_has_catastrophic_node(parsed, in_repeat=False, ignorecase=ignorecase)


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
