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
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from datacron.core.regex_runtime import (
    WARNINGS_SUPPRESSION_LOCK,
    UntrustedRegexError,
    compile_untrusted,
)

__all__ = [
    "DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH",
    "has_catastrophic_regex_shape",
    "validate_secret_redaction_patterns",
]

DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH: Final[int] = 512
_CONSECUTIVE_UNBOUNDED_LIMIT: Final[int] = 3
_SAMPLE_CODEPOINTS: Final[int] = 512
_IGNORECASE_FLAG: Final[int] = int(re.IGNORECASE)
_ASCII_LIMIT: Final[int] = 128
# Flags that change what a character class matches: sets under them are not modelled.
_UNKNOWN_SET_FLAGS: Final[int] = int(re.ASCII) | int(re.LOCALE) | int(re.DOTALL)
_BENIGN_SCOPED_FLAGS: Final[int] = int(re.IGNORECASE) | int(re.VERBOSE) | int(re.MULTILINE)
# Letters whose case folding reaches non-ASCII codepoints (dotless i, long s, Kelvin sign).
_FOLD_PRONE: Final[frozenset[int]] = frozenset(ord(ch) for ch in "iIkKsS")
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


@dataclass(frozen=True)
class _Ctx:
    """Flag scope a node is parsed under."""

    ignorecase: bool
    unknown: bool


@dataclass(frozen=True)
class _Info:
    """Characters a node may match (None when unknown) and its repetition behaviour."""

    chars: frozenset[int] | None
    unbounded: bool
    nullable: bool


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

_EMPTY_INFO: Final[_Info] = _Info(frozenset(), unbounded=False, nullable=True)
_ATOM_OPCODES: Final[frozenset[Any]] = frozenset(
    {
        _RE_PARSER.LITERAL,
        _RE_PARSER.NOT_LITERAL,
        _RE_PARSER.IN,
        _RE_PARSER.CATEGORY,
        _RE_PARSER.ANY,
    }
)


def _category_codepoints(category: Any) -> frozenset[int] | None:
    name = str(category).replace("CATEGORY_", "").lower()
    pattern = _CATEGORY_CLASSES.get(name)
    if pattern is None:
        return None
    compiled = re.compile(pattern)
    low = frozenset(cp for cp in range(_SAMPLE_CODEPOINTS) if compiled.fullmatch(chr(cp)))
    return low | _CATEGORY_HIGH[name]


def _expand_ignorecase(members: set[int]) -> set[int]:
    """Add the swapped case of ASCII letters, and the word sentinel for fold-prone letters."""
    expanded = set(members)
    for cp in members:
        if cp < _ASCII_LIMIT and chr(cp).isalpha():
            expanded.add(ord(chr(cp).swapcase()))
    if members & _FOLD_PRONE:
        expanded.add(_HIGH_WORD)
    return expanded


def _in_codepoints(items: Any, ctx: _Ctx) -> frozenset[int] | None:
    members: set[int] = set()
    negate = False
    for opcode, value in items:
        if opcode == _RE_PARSER.NEGATE:
            negate = True
        elif opcode == _RE_PARSER.LITERAL:
            if value >= _ASCII_LIMIT:
                return None
            members.add(value)
        elif opcode == _RE_PARSER.RANGE:
            if value[1] >= _ASCII_LIMIT:
                return None
            members.update(range(value[0], value[1] + 1))
        elif opcode == _RE_PARSER.CATEGORY:
            cat = _category_codepoints(value)
            if cat is None:
                return None
            members |= cat
        else:
            return None
    if ctx.ignorecase:
        members = _expand_ignorecase(members)
    return _UNIVERSE - members if negate else frozenset(members)


def _atom_codepoints(opcode: Any, value: Any, ctx: _Ctx) -> frozenset[int] | None:
    """Return the modelled codepoints a single-character node can match, or None if unknown."""
    result: frozenset[int] | None = None
    if opcode == _RE_PARSER.LITERAL and value < _ASCII_LIMIT:
        members = {value}
        result = frozenset(_expand_ignorecase(members) if ctx.ignorecase else members)
    elif opcode == _RE_PARSER.NOT_LITERAL and value < _ASCII_LIMIT:
        members = {value}
        result = _UNIVERSE - (_expand_ignorecase(members) if ctx.ignorecase else members)
    elif opcode == _RE_PARSER.IN:
        result = _in_codepoints(value, ctx)
    elif opcode == _RE_PARSER.CATEGORY:
        result = _category_codepoints(value)
    return result


def _union(left: frozenset[int] | None, right: frozenset[int] | None) -> frozenset[int] | None:
    if left is None or right is None:
        return None
    return left | right


def _overlaps(left: frozenset[int] | None, right: frozenset[int] | None) -> bool:
    return left is None or right is None or not left.isdisjoint(right)


def _scoped_ctx(ctx: _Ctx, add_flags: int, del_flags: int) -> _Ctx:
    unknown = ctx.unknown or bool((add_flags | del_flags) & ~_BENIGN_SCOPED_FLAGS)
    ignorecase = (ctx.ignorecase or bool(add_flags & _IGNORECASE_FLAG)) and not (
        del_flags & _IGNORECASE_FLAG
    )
    return _Ctx(ignorecase=ignorecase, unknown=unknown)


def _node_info(opcode: Any, av: Any, ctx: _Ctx) -> _Info:
    """Summarise one parsed node: the characters it may match, and whether it is unbounded."""
    if opcode in {_RE_PARSER.AT, _RE_PARSER.ASSERT, _RE_PARSER.ASSERT_NOT}:
        return _Info(frozenset(), unbounded=False, nullable=True)
    if opcode in _REPEAT_OPCODES:
        inner = _sequence_info(av[2], ctx)
        return _Info(
            inner.chars,
            unbounded=av[1] == _RE_PARSER.MAXREPEAT or inner.unbounded,
            nullable=av[0] == 0 or inner.nullable,
        )
    if opcode in _ATOM_OPCODES:
        chars = None if ctx.unknown else _atom_codepoints(opcode, av, ctx)
        return _Info(chars, unbounded=False, nullable=False)
    return _group_info(opcode, av, ctx)


def _group_info(opcode: Any, av: Any, ctx: _Ctx) -> _Info:
    if opcode == _RE_PARSER.SUBPATTERN:
        return _sequence_info(av[-1], _scoped_ctx(ctx, av[1], av[2]))
    if opcode == _RE_PARSER.ATOMIC_GROUP:
        return _sequence_info(av, ctx)
    if opcode == _RE_PARSER.BRANCH:
        return _merge_alternatives([_sequence_info(branch, ctx) for branch in av[1]])
    if opcode == _RE_PARSER.GROUPREF_EXISTS:
        yes_info = _sequence_info(av[1], ctx)
        no_info = _sequence_info(av[2], ctx) if av[2] is not None else _EMPTY_INFO
        merged = _merge_alternatives([yes_info, no_info])
        return _Info(merged.chars, unbounded=merged.unbounded, nullable=True)
    return _Info(None, unbounded=True, nullable=True)


def _merge_alternatives(infos: list[_Info]) -> _Info:
    chars: frozenset[int] | None = frozenset()
    for info in infos:
        chars = _union(chars, info.chars)
    return _Info(
        chars,
        unbounded=any(info.unbounded for info in infos),
        nullable=any(info.nullable for info in infos),
    )


def _sequence_info(nodes: Any, ctx: _Ctx) -> _Info:
    chars: frozenset[int] | None = frozenset()
    unbounded = False
    nullable = True
    for opcode, av in nodes:
        info = _node_info(opcode, av, ctx)
        chars = _union(chars, info.chars)
        unbounded = unbounded or info.unbounded
        nullable = nullable and info.nullable
    return _Info(chars, unbounded=unbounded, nullable=nullable)


class _Chain:
    """Adjacent unbounded repeats whose character sets overlap, tracked across a sequence."""

    def __init__(self) -> None:
        self.count = 0
        self.chars: frozenset[int] | None = None

    def feed(self, info: _Info) -> bool:
        """Account for the next item; return True when the chain reaches the limit."""
        if info.unbounded:
            if self.count == 0:
                self.count, self.chars = 1, info.chars
            elif _overlaps(self.chars, info.chars):
                self.count, self.chars = self.count + 1, info.chars
            elif info.nullable:
                self.chars = _union(self.chars, info.chars)
            else:
                self.count, self.chars = 1, info.chars
            return self.count >= _CONSECUTIVE_UNBOUNDED_LIMIT
        if self.count == 0:
            return False
        if info.nullable or _overlaps(self.chars, info.chars):
            self.chars = _union(self.chars, info.chars)
        else:
            self.count, self.chars = 0, None
        return False


def _check_repeat_node(av: Any, *, in_repeat: bool, ctx: _Ctx) -> bool:
    min_count, max_count, inner = av
    is_variable = (min_count != max_count) or (max_count == _RE_PARSER.MAXREPEAT)
    is_multi = (max_count == _RE_PARSER.MAXREPEAT) or (max_count > 1)
    if in_repeat and is_variable:
        return True
    return _walk(inner, in_repeat=in_repeat or is_multi, ctx=ctx, chain=_Chain())


def _check_non_repeat_node(opcode: Any, av: Any, *, in_repeat: bool, ctx: _Ctx) -> bool:
    result = False
    if opcode == _RE_PARSER.BRANCH:
        result = in_repeat or any(
            _walk(branch, in_repeat=False, ctx=ctx, chain=_Chain()) for branch in av[1]
        )
    elif opcode in {_RE_PARSER.ASSERT, _RE_PARSER.ASSERT_NOT}:
        result = _walk(av[1], in_repeat=in_repeat, ctx=ctx, chain=_Chain())
    elif opcode == _RE_PARSER.GROUPREF:
        result = in_repeat
    elif opcode == _RE_PARSER.GROUPREF_EXISTS:
        yes_pat, no_pat = av[1], av[2]
        result = (
            in_repeat
            or _walk(yes_pat, in_repeat=in_repeat, ctx=ctx, chain=_Chain())
            or (no_pat is not None and _walk(no_pat, in_repeat=in_repeat, ctx=ctx, chain=_Chain()))
        )
    return result


def _walk(nodes: Any, *, in_repeat: bool, ctx: _Ctx, chain: _Chain) -> bool:
    for opcode, av in nodes:
        if opcode == _RE_PARSER.SUBPATTERN:
            scoped = _scoped_ctx(ctx, av[1], av[2])
            if _walk(av[-1], in_repeat=in_repeat, ctx=scoped, chain=chain):
                return True
            continue
        if opcode == _RE_PARSER.ATOMIC_GROUP:
            if _walk(av, in_repeat=in_repeat, ctx=ctx, chain=chain):
                return True
            continue
        if opcode in _REPEAT_OPCODES:
            if _check_repeat_node(av, in_repeat=in_repeat, ctx=ctx):
                return True
        elif _check_non_repeat_node(opcode, av, in_repeat=in_repeat, ctx=ctx):
            return True
        if opcode == _RE_PARSER.AT:
            continue
        if chain.feed(_node_info(opcode, av, ctx)):
            return True
    return False


def has_catastrophic_regex_shape(pattern: str, flags: int = 0) -> bool:
    """Return True if ``pattern`` has nested repetition, quantified alternation, or backrefs.

    Chains of three or more adjacent unbounded repeats are rejected unless a character set
    modelled exactly (ASCII literals, ranges and the digit, space and word categories)
    proves two neighbours disjoint. Anything not modelled exactly is treated as overlapping.

    ``flags`` are the ``re`` flags the caller will compile with; inline flags are read
    from the pattern itself.
    """
    try:
        with WARNINGS_SUPPRESSION_LOCK, warnings.catch_warnings():
            # The nested-set look-alike warning is not this check's to raise.
            warnings.simplefilter("ignore", FutureWarning)
            parsed = _RE_PARSER.parse(pattern, int(flags))
    except re.error:
        return False
    effective = int(flags) | parsed.state.flags
    ctx = _Ctx(
        ignorecase=bool(effective & _IGNORECASE_FLAG),
        unknown=bool(effective & _UNKNOWN_SET_FLAGS),
    )
    return _walk(parsed, in_repeat=False, ctx=ctx, chain=_Chain())


def validate_secret_redaction_patterns(patterns: Sequence[str]) -> list[str]:
    """Validate and compile-check secret redaction regex strings."""
    cleaned = [item for item in patterns if item]
    for pattern in cleaned:
        if len(pattern) > DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH:
            raise ValueError(f"secret redaction regex exceeds max length: {pattern!r}")
        # The same gate the runtime uses, so a pattern the engine cannot run safely fails
        # here with a clear error instead of crashing the redactor at startup. It runs
        # before the shape check, which parses with ``re`` and would warn on "[[:alpha:]]".
        try:
            compile_untrusted(pattern)
        except UntrustedRegexError as exc:
            raise ValueError(f"invalid secret redaction regex: {pattern!r}: {exc}") from exc
        if has_catastrophic_regex_shape(pattern):
            raise ValueError(
                f"secret redaction regex rejected as potentially catastrophic: {pattern!r}"
            )
    return cleaned
