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
"""Hard-bounded execution of regular expressions that are not built into Datacron.

Static shape checks (see ``regex_safety``) cannot prove a pattern linear: shapes such as
``(?:a+a+)?a+b`` slip through. This module adds the guarantee the static check lacks, a
wall-clock limit on every match, by running the pattern on the third-party ``regex``
engine with a per-call ``timeout`` and ``concurrent=True`` (which releases the GIL, so
other threads keep running while a match is in progress).

The bound is per call: a runaway match ends after at most the timeout. A caller that runs
this synchronously inside an async handler still blocks its event loop for up to that
timeout per timed-out string; only a caller that runs it in a worker thread keeps the
loop free.

``re`` stays the validity gate: a pattern is accepted only if ``re.compile`` accepts it,
and constructs that ``regex`` reads differently from ``re`` (fuzzy matching, POSIX
classes inside a character set) are refused. ``regex`` is used for execution only, in
VERSION0 mode, which keeps ``re`` semantics. Built-in Datacron patterns stay on ``re``.
"""

from __future__ import annotations

import math
import re
import threading
import warnings
from collections.abc import Callable
from typing import Final

import regex

__all__ = [
    "DEFAULT_UNTRUSTED_REGEX_TIMEOUT_SECONDS",
    "RegexTimeoutError",
    "UntrustedPattern",
    "UntrustedRegexError",
    "compile_untrusted",
]

DEFAULT_UNTRUSTED_REGEX_TIMEOUT_SECONDS: Final[float] = 1.0
UNNAMED_PATTERN_IDENTITY: Final[str] = "<unnamed pattern>"

# re flag -> regex flag. The numeric values differ for ASCII (256 vs 128), so the
# translation is explicit. UNICODE is the default for str patterns and is a no-op.
_FLAG_MAP: Final[dict[int, int]] = {
    int(re.IGNORECASE): int(regex.IGNORECASE),
    int(re.MULTILINE): int(regex.MULTILINE),
    int(re.DOTALL): int(regex.DOTALL),
    int(re.VERBOSE): int(regex.VERBOSE),
    int(re.ASCII): int(regex.ASCII),
}
_SUPPORTED_FLAGS: Final[int] = sum(_FLAG_MAP) | int(re.UNICODE)

# The body of a ``{...}`` that regex reads as a fuzzy-matching constraint (``{e<=1}``,
# ``{1<=i<=2,s<=1}``) while re reads the same text as literal characters.
# The optional ``:charset`` suffix (``{e<=1:[a-z]}``) follows the constraint list.
_FUZZY_BRACE_BODY: Final[re.Pattern[str]] = re.compile(r"[\s\d<>=+,ides]*[ides][\s\d<>=+,ides]*")
_FUZZY_BODY_CHARS: Final[frozenset[str]] = frozenset(" \t\r\n0123456789<>=+,ides")
# Global inline flag groups at the very start of a pattern: ``(?x)``, ``(?ix)(?m)``.
_LEADING_GLOBAL_FLAGS: Final[re.Pattern[str]] = re.compile(r"(?:\(\?[aiLmsux]+\))+")
# Any group that turns flags off (``(?-x:...)``, ``(?i-x:...)``).
_SCOPED_FLAG_OFF: Final[re.Pattern[str]] = re.compile(r"\(\?[a-zA-Z]*-[a-zA-Z]*x")
# Serialises the FutureWarning suppression: ``warnings.catch_warnings`` saves and restores
# the global filter list, and overlapping threads leave a stuck filter behind.
WARNINGS_SUPPRESSION_LOCK: Final[threading.Lock] = threading.Lock()


def _is_verbose(pattern: str, flags: int) -> bool:
    """Whether ``#`` starts a comment for the whole pattern.

    Only the VERBOSE flag or a leading global flag group counts. A pattern that switches
    flags off somewhere (``(?-x:...)``) is read as non-verbose, which only makes the
    engine-only check stricter.
    """
    if _SCOPED_FLAG_OFF.search(pattern) is not None:
        return False
    if int(flags) & int(re.VERBOSE):
        return True
    leading = _LEADING_GLOBAL_FLAGS.match(pattern)
    return leading is not None and "x" in leading.group(0)


class UntrustedRegexError(ValueError):
    """The pattern is invalid, or uses syntax only the ``regex`` engine understands."""


class RegexTimeoutError(TimeoutError):
    """A match exceeded its time limit.

    Carries the pattern identity chosen by the caller, never the subject text, so it is
    safe to log and to return to a client.
    """

    def __init__(self, identity: str, timeout: float) -> None:
        super().__init__(f"regex {identity} exceeded its {timeout:g}s time limit")
        self.identity = identity
        self.timeout = timeout


def _engine_only_construct(pattern: str, flags: int = 0) -> str | None:
    """Name a construct ``regex`` reads differently from ``re``, or None.

    ``re`` accepts both as literal text, so ``re.compile`` alone would not refuse them.
    A ``[:`` is only special inside an open character set (``[[:alpha:]]``); at the top
    level ``[:=]`` is an ordinary set and both engines read it alike. Braces inside a
    set, after an escape or in a verbose-mode comment are literal for both engines.
    """
    verbose = _is_verbose(pattern, flags)
    index = 0
    length = len(pattern)
    in_set = False
    while index < length:
        char = pattern[index]
        if char == "\\":
            index += 2
            continue
        if in_set:
            if char == "[" and pattern.startswith("[:", index):
                return "POSIX character class"
            if char == "]":
                in_set = False
            index += 1
            continue
        if char == "[":
            in_set = True
            index += 1
            if pattern.startswith("^", index):
                index += 1
            if pattern.startswith("]", index):
                index += 1
            continue
        if verbose and char == "#":
            newline = pattern.find("\n", index)
            index = length if newline == -1 else newline + 1
            continue
        if char == "{" and _is_fuzzy_brace(pattern, index):
            return "fuzzy matching constraint"
        index += 1
    return None


def _is_fuzzy_brace(pattern: str, start: int) -> bool:
    """Whether the ``{`` at ``start`` opens a fuzzy constraint, with or without ``:set``."""
    for end in range(start + 1, len(pattern)):
        char = pattern[end]
        if char == "}":
            return _FUZZY_BRACE_BODY.fullmatch(pattern, start + 1, end) is not None
        if char == ":":
            return (
                _FUZZY_BRACE_BODY.fullmatch(pattern, start + 1, end) is not None
                and pattern.find("}", end) != -1
            )
        if char not in _FUZZY_BODY_CHARS:
            return False
    return False


def compile_untrusted(
    pattern: str,
    flags: int = 0,
    *,
    identity: str = UNNAMED_PATTERN_IDENTITY,
) -> UntrustedPattern:
    """Validate ``pattern`` with ``re``, then compile it for time-limited execution.

    ``identity`` labels the pattern in ``RegexTimeoutError`` (for example its index in a
    settings list). The static shape check is the caller's and runs after this compile.

    Raises:
        UntrustedRegexError: ``re`` rejects the pattern, a flag is unsupported, or the
            pattern uses a construct only ``regex`` understands.
    """
    unsupported = int(flags) & ~_SUPPORTED_FLAGS
    if unsupported:
        raise UntrustedRegexError(f"unsupported regex flags: {unsupported:#x}")
    try:
        # re warns about a nested-set look-alike such as "[[:alpha:]]"; that case is
        # decided by the engine-only check below, whatever the warning filters say.
        with WARNINGS_SUPPRESSION_LOCK, warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            reference = re.compile(pattern, int(flags))
    except re.error as exc:
        raise UntrustedRegexError(str(exc)) from exc
    construct = _engine_only_construct(pattern, int(flags))
    if construct is not None:
        raise UntrustedRegexError(
            f"unsupported regex syntax ({construct}); escape it to match literally"
        )
    engine_flags = int(regex.VERSION0)
    for re_flag, regex_flag in _FLAG_MAP.items():
        if int(flags) & re_flag:
            engine_flags |= regex_flag
    try:
        compiled = regex.compile(pattern, engine_flags)
    except regex.error as exc:
        raise UntrustedRegexError(str(exc)) from exc
    if compiled.groups != reference.groups or compiled.groupindex != reference.groupindex:
        raise UntrustedRegexError("regex engines disagree on the group structure of the pattern")
    return UntrustedPattern(compiled, identity)


class UntrustedPattern:
    """A compiled pattern whose every match call is time-limited and GIL-releasing."""

    __slots__ = ("_compiled", "_identity")

    def __init__(self, compiled: regex.Pattern[str], identity: str) -> None:
        self._compiled = compiled
        self._identity = identity

    @property
    def identity(self) -> str:
        return self._identity

    @property
    def pattern(self) -> str:
        return self._compiled.pattern

    @property
    def groups(self) -> int:
        return self._compiled.groups

    def search(
        self, text: str, *, timeout: float = DEFAULT_UNTRUSTED_REGEX_TIMEOUT_SECONDS
    ) -> regex.Match[str] | None:
        """Return the first match anywhere in ``text``, or None."""
        limit = self._limit(timeout)
        try:
            return self._compiled.search(text, concurrent=True, timeout=limit)
        except TimeoutError:
            raise self._timeout(timeout) from None

    def match(
        self, text: str, *, timeout: float = DEFAULT_UNTRUSTED_REGEX_TIMEOUT_SECONDS
    ) -> regex.Match[str] | None:
        """Return a match anchored at the start of ``text``, or None."""
        limit = self._limit(timeout)
        try:
            return self._compiled.match(text, concurrent=True, timeout=limit)
        except TimeoutError:
            raise self._timeout(timeout) from None

    def fullmatch(
        self, text: str, *, timeout: float = DEFAULT_UNTRUSTED_REGEX_TIMEOUT_SECONDS
    ) -> regex.Match[str] | None:
        """Return a match covering all of ``text``, or None."""
        limit = self._limit(timeout)
        try:
            return self._compiled.fullmatch(text, concurrent=True, timeout=limit)
        except TimeoutError:
            raise self._timeout(timeout) from None

    def finditer(
        self, text: str, *, timeout: float = DEFAULT_UNTRUSTED_REGEX_TIMEOUT_SECONDS
    ) -> list[regex.Match[str]]:
        """Return every non-overlapping match, materialized under one shared limit.

        A lazy iterator would run its matching after this call returned, outside the
        limit, so the list is built here.
        """
        limit = self._limit(timeout)
        try:
            return list(self._compiled.finditer(text, concurrent=True, timeout=limit))
        except TimeoutError:
            raise self._timeout(timeout) from None

    def sub(
        self,
        replacement: str | Callable[[regex.Match[str]], str],
        text: str,
        *,
        timeout: float = DEFAULT_UNTRUSTED_REGEX_TIMEOUT_SECONDS,
    ) -> str:
        """Replace every match, as ``re.Pattern.sub`` does, under one shared limit."""
        limit = self._limit(timeout)
        try:
            return self._compiled.sub(replacement, text, concurrent=True, timeout=limit)
        except TimeoutError:
            raise self._timeout(timeout) from None

    def _limit(self, timeout: float) -> float:
        if math.isnan(timeout) or timeout <= 0:
            raise self._timeout(timeout)
        return timeout

    def _timeout(self, timeout: float) -> RegexTimeoutError:
        return RegexTimeoutError(self._identity, timeout)
