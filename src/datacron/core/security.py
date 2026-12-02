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
"""Deterministic secret detection for retrieval and logging boundaries."""

# ruff: noqa: S105 - this module contains detector regexes, never credentials

from __future__ import annotations

import bisect
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from datacron.core.config import Settings
from datacron.core.markdown_headings import split_markdown_lines

__all__ = ["REDACTED", "SecretMatch", "SecretRedactor", "introduced_text"]

REDACTED: Final[str] = "[REDACTED]"
_SNIPPET_MAX_CHARS: Final[int] = 160

# The keyword may carry a prefix joined by "_" or "-" (DB_PASSWORD, GITHUB_TOKEN,
# AWS_SECRET_ACCESS_KEY) and a "_key" suffix (secret_key), and may be quoted as a
# JSON or YAML key. A bare word boundary missed all of these, since "_" is a word
# character, and so did a quote between the key and its colon. "max_tokens" and
# "token_count" stay out: the keyword must end the key or be followed by "_key".
_SECRET_KEYWORDS: Final[str] = (
    r"password|passwd|pwd|passphrase|secret|token|api[_-]?key|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|fingerprint|thumbprint|mdp|mot\s+de\s+passe"
)
# A key name starts only where a run of name characters starts. Allowing a start
# after any "_" or "-" let every segment of "token_token_..." begin a scan to the
# end of the run, which made the detector quadratic in the run length. Leading
# separators and doubled ones ("--token", "DB__PASSWORD") stay inside the run, so
# every key the old start positions found still ends at the same place.
_SECRET_KEY_NAME: Final[str] = (
    rf"(?<![A-Za-z0-9_-])[_-]*(?:[A-Za-z0-9]+[_-]+)*(?:{_SECRET_KEYWORDS})"
    r"(?:[_-]key)?(?![A-Za-z0-9])"
)
_LABELLED_SECRET: Final[str] = (
    rf"(?i)(?P<prefix>(?<![A-Za-z0-9_-])[\"'*`]*{_SECRET_KEY_NAME}[\"'*`]*+[ \t]*+"
    r"(?::|=|\bis\b)[\"'*`]*+\s*+)"
    r"(?P<secret>(?![\"']?\[REDACTED\][\"']?[,;.:)\]\"'!?]*+(?:\s|$))"
    r"(?:\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|"
    r"[|>][+-]?(?:\r?\n(?:[ \t]*\r?\n)*+[ \t]+\S[^\r\n]*)+|[^\s,;]+))"
)
_BEARER_SECRET: Final[str] = (
    r"(?i)(?P<prefix>\b(?:Bearer|Basic)\s+)"
    r"(?P<secret>(?!\[REDACTED\][,;.:)\]\"'!?]*+(?:\s|$))[A-Za-z0-9._~+/-]{12,}={0,2})"
)
_KNOWN_TOKEN: Final[str] = (
    r"\b(?P<secret>(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{16,}|[sr]k_(?:live|test)_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|"
    r"xox[abprs]-[A-Za-z0-9-]{10,}|glpat-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}|"
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|"
    r"hv[bs]\.[A-Za-z0-9_-]{20,}|npm_[A-Za-z0-9]{20,}|pypi-[A-Za-z0-9_-]{30,}))"
    r"(?![A-Za-z0-9_])"
)
_ENTERPRISE_CREDENTIAL: Final[str] = (
    r"(?P<prefix>(?:AccountKey[ \t]*=|https://hooks\.slack\.com/services/))"
    r"(?P<secret>(?!\[REDACTED\][,;.:)\]\"'!?]*+(?:\s|$))"
    r"[A-Za-z0-9+/]{32,}={0,2}|T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]{12,})"
)
# The scheme starts where a run of scheme characters starts, for the same reason as
# the key name above: a start at every word boundary rescanned "a-a-a-..." to its end
# once per segment. Leading digits and marks stay in the (preserved) prefix.
_URL_USERINFO_SECRET: Final[str] = (
    r"(?P<prefix>(?<![A-Za-z0-9+.-])[0-9+.-]*[A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]+:)"
    r"(?P<secret>(?!\[REDACTED\]@)[^\s@/]+)(?=@)"
)
_SLUGGED_SECRET: Final[str] = (
    r"(?i)(?P<prefix>\b(?:password|passwd|pwd|token|api[_-]?key|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|fingerprint|thumbprint)-)"
    r"(?P<secret>(?!\[REDACTED\][,;.:)\]\"'!?]*+(?:\s|$))[A-Za-z0-9][A-Za-z0-9._-]{3,})"
)
_PEM_PRIVATE_KEY: Final[str] = (
    r"(?s)(?P<secret>-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"
    r"(?:[^-]|-(?!----(?:BEGIN|END) ))*?"
    r"-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----)"
)
_DEFAULT_NAMED_PATTERNS: Final[tuple[tuple[str, str], ...]] = (
    ("pem_private_key", _PEM_PRIVATE_KEY),
    ("enterprise_credential", _ENTERPRISE_CREDENTIAL),
    ("labelled_secret", _LABELLED_SECRET),
    ("slugged_secret", _SLUGGED_SECRET),
    ("bearer_secret", _BEARER_SECRET),
    ("known_token", _KNOWN_TOKEN),
    ("url_userinfo_secret", _URL_USERINFO_SECRET),
)
# Write-side detection keeps only high-confidence signals: concrete credential formats
# plus assignments with an explicit "=" or ":" separator and a secret-looking value.
# Prose such as "the token is stored in Vault", "token-based" or "[[api-key-rotation]]"
# is never a write-time secret. Fingerprints and thumbprints are public identifiers.
_WRITE_SECRET_KEYWORDS: Final[str] = (
    r"password|passwd|pwd|passphrase|secret|token|api[_-]?key|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|mdp|mot\s+de\s+passe"
)
_WRITE_KEY_NAME: Final[str] = (
    rf"(?<![A-Za-z0-9_-])[_-]*(?:[A-Za-z0-9]+[_-]+)*(?P<kw>{_WRITE_SECRET_KEYWORDS})"
    r"(?:[_-]key)?(?![A-Za-z0-9])"
)
# The value may sit on the next line ("password:" then the value), or be a YAML block
# scalar ("password: |" then an indented value). The dash form "password-Xk9mP2vL8q" is
# deliberately not a write-time signal: it is indistinguishable from "password-reset".
_WRITE_LABELLED_SECRET: Final[re.Pattern[str]] = re.compile(
    rf"(?i)[\"'*`]*{_WRITE_KEY_NAME}[\"'*`]*+[ \t]*+(?::|=)[\"'*`]*+[ \t]*+"
    r"(?P<nl>\r?\n[ \t]*+)?"
    r"(?P<value>\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|"
    r"[|>][+-]?(?:\r?\n(?:[ \t]*\r?\n)*+[ \t]+\S[^\r\n]*)+|[^\s,;]+)"
)
_WRITE_AUTHORIZATION_LINE: Final[re.Pattern[str]] = re.compile(r"(?i)\bAuthorization\b[^\r\n]*$")
_WRITE_MIN_VALUE_CHARS: Final[int] = 8
_WRITE_MIN_WORD_VALUE_CHARS: Final[int] = 12
_WRITE_VALUE_TRIM: Final[str] = "\"'`*.,;)]!?"
_WRITE_PLACEHOLDER_PREFIXES: Final[tuple[str, ...]] = (
    "[",
    "<",
    "${",
    "$(",
    "{{",
    "http://",
    "https://",
)
# "%VAR%", "%(name)s" and "%s" are templating placeholders; a value that merely starts
# with "%" is a real secret.
_WRITE_PERCENT_PLACEHOLDER: Final[re.Pattern[str]] = re.compile(
    r"%(?:[A-Za-z_][A-Za-z0-9_]*%|\([A-Za-z_][A-Za-z0-9_]*\)[sdr]|[sdr])"
)
_WRITE_PATTERN_NAMES: Final[frozenset[str]] = frozenset(
    {"pem_private_key", "enterprise_credential", "known_token", "url_userinfo_secret"}
)
_PEM_BLOCK: Final[re.Pattern[str]] = re.compile(_PEM_PRIVATE_KEY)
_WRITE_PEM_MARKER: Final[re.Pattern[str]] = re.compile(
    r"-----(?:BEGIN|END) (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"
)
_WRITE_WINDOW_MAX_EXTENSION: Final[int] = 20
_SENSITIVE_KEY: Final[re.Pattern[str]] = re.compile(rf"(?i){_SECRET_KEY_NAME}")


def _looks_like_secret_value(raw: str, *, word_label: bool = False) -> bool:
    """Judge one trimmed assignment value; ``word_label`` accepts long letters-only values."""
    value = raw.strip(_WRITE_VALUE_TRIM)
    if value.startswith(REDACTED):
        remainder = value[len(REDACTED) :].strip(_WRITE_VALUE_TRIM + ":")
        return bool(remainder) and _looks_like_secret_value(remainder, word_label=word_label)
    if len(value) < _WRITE_MIN_VALUE_CHARS or value.startswith(_WRITE_PLACEHOLDER_PREFIXES):
        return False
    if REDACTED in value or _WRITE_PERCENT_PLACEHOLDER.match(value) is not None:
        return False
    if any(char.isdigit() for char in value) or any(
        not char.isalnum() and char not in "_-." for char in value
    ):
        return True
    return word_label and len(value) >= _WRITE_MIN_WORD_VALUE_CHARS and value.isalpha()


def _block_scalar_has_secret(raw: str, *, word_label: bool) -> bool:
    lines = [line.strip() for line in raw.splitlines()[1:]]
    return any(
        line
        and not any(ch.isspace() for ch in line)
        and _looks_like_secret_value(line, word_label=word_label)
        for line in lines
    )


def _labelled_write_secret(found: re.Match[str]) -> bool:
    value = found.group("value")
    keyword = found.group("kw").lower()
    word_label = keyword not in {"fingerprint", "thumbprint"}
    if value.startswith(("|", ">")):
        return _block_scalar_has_secret(value, word_label=word_label)
    if found.group("nl") is not None and value.endswith(":"):
        return False
    return _looks_like_secret_value(value, word_label=word_label)


def _bearer_write_secret(text: str, found: re.Match[str]) -> bool:
    value = found.group("secret")
    line_start = text.rfind("\n", 0, found.start()) + 1
    in_authorization = _WRITE_AUTHORIZATION_LINE.search(text[line_start : found.end()]) is not None
    return in_authorization or _looks_like_secret_value(value)


def introduced_text(before: str | None, after: str) -> str:
    """Return the lines of ``after`` that are not already present in ``before``.

    Lines are compared as a multiset, so a duplicated line counts as introduced once more
    than ``before`` held it. Without a ``before`` the whole ``after`` text is introduced.
    """
    if before is None:
        return after
    lines, indices = _introduced_indices(before, after)
    return "".join(lines[index] for index in indices)


def _introduced_indices(before: str, after: str) -> tuple[list[str], list[int]]:
    remaining = Counter(before.splitlines(keepends=True))
    after_lines = after.splitlines(keepends=True)
    indices: list[int] = []
    for index, line in enumerate(after_lines):
        if remaining[line] > 0:
            remaining[line] -= 1
        else:
            indices.append(index)
    return after_lines, indices


def _is_indented_or_blank(line: str) -> bool:
    return not line.strip() or line[0] in " \t"


def _window_bounds(lines: Sequence[str], index: int) -> tuple[int, int]:
    """Return the line range around ``index`` that a multi-line credential could span."""
    start = index
    steps = 0
    while start > 0 and steps < _WRITE_WINDOW_MAX_EXTENSION and _is_indented_or_blank(lines[start]):
        start -= 1
        steps += 1
    start = max(start - 1, 0) if start == index else start
    end = index
    steps = 0
    while (
        end + 1 < len(lines)
        and steps < _WRITE_WINDOW_MAX_EXTENSION
        and _is_indented_or_blank(lines[end + 1])
    ):
        end += 1
        steps += 1
    return start, min(end + 1, len(lines) - 1)


def _introduced_windows(
    before: str, after: str
) -> tuple[list[str], list[int], str, list[tuple[int, int]]]:
    """Return ``after``'s lines, introduced indices, window text and introduced char spans.

    Windows hold each introduced line with its neighbouring lines, because a multi-line
    credential (a value after its label, an indented YAML block scalar) needs the
    surrounding context that pre-existing text supplies.
    """
    lines, indices = _introduced_indices(before, after)
    ranges: list[list[int]] = []
    for index in indices:
        start, end = _window_bounds(lines, index)
        if ranges and start <= ranges[-1][1] + 1:
            ranges[-1][1] = max(ranges[-1][1], end)
        else:
            ranges.append([start, end])
    introduced = set(indices)
    parts: list[str] = []
    spans: list[tuple[int, int]] = []
    offset = 0
    for start, end in ranges:
        for index in range(start, end + 1):
            line = lines[index]
            if index in introduced:
                spans.append((offset, offset + len(line)))
            parts.append(line)
            offset += len(line)
        if not parts[-1].endswith("\n"):
            parts.append("\n")
            offset += 1
        parts.append("\n")
        offset += 1
    return lines, indices, "".join(parts), spans


@dataclass(frozen=True, slots=True)
class SecretMatch:
    """One redacted secret detection hit anchored by 1-based line number."""

    line: int
    rule: str
    snippet: str


class SecretRedactor:
    """Redact likely secret values without interpreting vault content."""

    def __init__(self, custom_patterns: Sequence[str] = ()) -> None:
        self._named_patterns = tuple(
            (name, re.compile(pattern)) for name, pattern in _DEFAULT_NAMED_PATTERNS
        )
        self._patterns = tuple(compiled for _name, compiled in self._named_patterns)
        self._custom_patterns = tuple(re.compile(pattern) for pattern in custom_patterns)

    @classmethod
    def from_settings(cls, settings: Settings) -> SecretRedactor:
        """Build the detector from validated runtime configuration."""
        return cls(settings.secret_redaction_patterns)

    def redact_text(self, value: str) -> str:
        """Return ``value`` with detected secret values replaced."""
        redacted = value
        for pattern in self._patterns:
            redacted = pattern.sub(self._replace_secret_group, redacted)
        for pattern in self._custom_patterns:
            redacted = pattern.sub(self._replace_custom_match, redacted)
        return redacted

    def redact_value(self, value: Any) -> Any:
        """Recursively redact strings while preserving JSON-like structure."""
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, Mapping):
            return {
                key: REDACTED
                if isinstance(key, str) and _SENSITIVE_KEY.fullmatch(key.strip())
                else self.redact_value(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item) for item in value)
        return value

    def redact_fragment(self, value: str, source: str, line_start: int, line_end: int) -> str:
        """Redact a fragment using its physical lines in the complete parent note.

        Whole secrets present in the fragment are replaced directly. If a secret
        crosses a chunk boundary (including a synthetic code fence/table header),
        conceal that fragment rather than guessing an unsafe partial span. Source
        bytes and chunk hashes remain unchanged.
        """
        lines = split_markdown_lines(source)
        start = sum(map(len, lines[: line_start - 1]))
        end = start + sum(map(len, lines[line_start - 1 : line_end]))
        protected = value
        for pattern in (*self._patterns, *self._custom_patterns):
            for match in pattern.finditer(source):
                left, right = self._secret_span(pattern, match)
                if left < 0 or right < 0 or left >= end or right <= start:
                    continue
                secret = source[left:right]
                if not secret or secret not in value:
                    return REDACTED
                protected = protected.replace(secret, REDACTED)
        return self.redact_text(protected)

    def contains_secret(self, text: str) -> bool:
        """Return whether ``text`` matches any built-in or custom secret rule."""
        for pattern in (*self._patterns, *self._custom_patterns):
            if pattern.search(text) is not None:
                return True
        return False

    def _write_secret_spans(self, text: str) -> Iterator[tuple[int, int]]:
        for name, pattern in self._named_patterns:
            if name in _WRITE_PATTERN_NAMES:
                for found in pattern.finditer(text):
                    yield found.span()
            elif name == "bearer_secret":
                for found in pattern.finditer(text):
                    if _bearer_write_secret(text, found):
                        yield found.span()
        for found in _WRITE_LABELLED_SECRET.finditer(text):
            if _labelled_write_secret(found):
                yield found.span()
        for custom in self._custom_patterns:
            for found in custom.finditer(text):
                yield found.span()

    def contains_write_secret(self, text: str) -> bool:
        """Return whether ``text`` holds a high-confidence secret worth blocking a write for.

        Unlike :meth:`contains_secret` this ignores prose mentions of secret words and only
        reports credential formats, labelled assignments with a secret-looking value, bearer
        or basic credentials, and operator-configured custom patterns.
        """
        return next(self._write_secret_spans(text), None) is not None

    def contains_write_secret_change(self, before: str | None, after: str) -> bool:
        """Return whether turning ``before`` into ``after`` introduces a secret.

        Only text the write introduces (with its neighbouring lines) can block it; secrets
        already stored in the note do not. A PEM private key is the exception to line
        locality: any introduced PEM marker, or any introduced line inside a BEGIN..END
        private-key block of the result, blocks, so a key cannot be assembled across writes.
        """
        if before is None:
            return self.contains_write_secret(after)
        lines, indices, window_text, spans = _introduced_windows(before, after)
        for left, right in self._write_secret_spans(window_text):
            if any(left < end and right > start for start, end in spans):
                return True
        if any(_WRITE_PEM_MARKER.search(lines[index]) for index in indices):
            return True
        introduced = set(indices)
        starts: list[int] = []
        offset = 0
        for line in lines:
            starts.append(offset)
            offset += len(line)
        for block in _PEM_BLOCK.finditer(after):
            first = bisect.bisect_right(starts, block.start()) - 1
            last = bisect.bisect_right(starts, block.end() - 1) - 1
            if any(index in introduced for index in range(first, last + 1)):
                return True
        return False

    def scan_text(self, text: str) -> list[SecretMatch]:
        """Return deduplicated, redacted secret findings ordered by line number."""
        lines = split_markdown_lines(text)
        line_starts: list[int] = []
        offset = 0
        for line_text in lines:
            line_starts.append(offset)
            offset += len(line_text)

        all_rules: list[tuple[str, re.Pattern[str]]] = [
            *self._named_patterns,
            *(
                (f"custom_pattern_{index}", compiled)
                for index, compiled in enumerate(self._custom_patterns)
            ),
        ]
        seen: set[tuple[int, str]] = set()
        hits: list[tuple[int, str]] = []
        line_secrets: dict[int, list[str]] = {}
        for rule_name, pattern in all_rules:
            for found in pattern.finditer(text):
                line_num = bisect.bisect_right(line_starts, found.start()) if line_starts else 1
                key = (line_num, rule_name)
                if key not in seen:
                    seen.add(key)
                    hits.append(key)
                left, right = self._secret_span(pattern, found)
                if left >= 0 and right > left:
                    secret = text[left:right]
                    start_line = bisect.bisect_right(line_starts, left) if line_starts else 1
                    end_line = bisect.bisect_right(line_starts, right - 1) if line_starts else 1
                    for touched_line in range(start_line, end_line + 1):
                        line_secrets.setdefault(touched_line, []).append(secret)

        snippet_cache: dict[int, str] = {}
        matches: list[SecretMatch] = []
        for line_num, rule_name in hits:
            snippet = snippet_cache.get(line_num)
            if snippet is None:
                snippet = self._build_line_snippet(
                    lines[line_num - 1].rstrip("\r\n") if lines else "",
                    line_secrets.get(line_num, ()),
                )
                snippet_cache[line_num] = snippet
            matches.append(SecretMatch(line=line_num, rule=rule_name, snippet=snippet))
        matches.sort(key=lambda item: (item.line, item.rule))
        return matches

    @staticmethod
    def _secret_span(pattern: re.Pattern[str], match: re.Match[str]) -> tuple[int, int]:
        group: str | int = "secret" if "secret" in pattern.groupindex else 0
        left, right = match.span(group)
        if left < 0 or right < 0:
            return match.span(0)
        return left, right

    def _build_line_snippet(self, raw_line: str, secrets: Sequence[str]) -> str:
        protected = raw_line
        for secret in secrets:
            if not secret or secret not in raw_line:
                return REDACTED
            protected = protected.replace(secret, REDACTED)
        snippet = self.redact_text(protected)
        if len(snippet) > _SNIPPET_MAX_CHARS:
            return snippet[: _SNIPPET_MAX_CHARS - 3] + "..."
        return snippet

    @staticmethod
    def _replace_secret_group(match: re.Match[str]) -> str:
        start, end = match.span("secret")
        if start < 0 or end < 0:
            return REDACTED
        relative_start = start - match.start()
        relative_end = end - match.start()
        matched = match.group(0)
        return f"{matched[:relative_start]}{REDACTED}{matched[relative_end:]}"

    @staticmethod
    def _replace_custom_match(match: re.Match[str]) -> str:
        if "secret" not in match.re.groupindex:
            return REDACTED
        return SecretRedactor._replace_secret_group(match)

    @staticmethod
    def log_enabled(settings: Settings) -> bool:
        """Return whether runtime logs must apply optional redaction."""
        return settings.redact_secrets in {"log", "all"}

    @staticmethod
    def retrieval_enabled(settings: Settings) -> bool:
        """Return whether MCP retrieval payloads must apply redaction."""
        return settings.redact_secrets in {"retrieval", "all"}
