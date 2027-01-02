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

import base64
import bisect
import hashlib
import logging
import re
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Final, TypeVar, final

import regex

from datacron.core.config import Settings
from datacron.core.markdown_headings import split_markdown_lines
from datacron.core.regex_runtime import RegexTimeoutError, UntrustedPattern, compile_untrusted

__all__ = [
    "CUSTOM_REDACTION_TIMEOUT_SECONDS",
    "REDACTED",
    "REDACTION_TIMEOUT_WITHHELD",
    "SecretMatch",
    "SecretRedactor",
]

REDACTED: Final[str] = "[REDACTED]"
# Replaces a whole text when an operator-configured pattern exceeds its time limit: the
# text cannot be proven free of secrets, so none of it is returned.
REDACTION_TIMEOUT_WITHHELD: Final[str] = "[REDACTED: redaction timeout]"
# Wall-clock limit of one custom pattern on one text. Read at call time.
CUSTOM_REDACTION_TIMEOUT_SECONDS: Final[float] = 1.0
CUSTOM_PATTERN_IDENTITY_FORMAT: Final[str] = "custom[{index}]"
# Most (pattern, text) pairs remembered as timed out, so the same slow text is not run
# again right away. Oldest entries are evicted first.
TIMEOUT_MEMO_MAX_ENTRIES: Final[int] = 256
# How long a (pattern, text, timeout) triple stays remembered as timed out, in seconds
# (monotonic clock). After it, the pattern runs again, so a transient overload does not
# withhold that text for the life of the server.
TIMEOUT_MEMO_TTL_SECONDS: Final[float] = 300.0
_T = TypeVar("_T")
_LOGGER: Final[logging.Logger] = logging.getLogger("datacron.security")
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
# A value glued to a "[REDACTED]" marker without whitespace ("[REDACTED].tail",
# "\"[REDACTED]\"tail") is a leaked tail, not a finished redaction. Every retrieval
# pattern that skips an already-redacted value consumes such a tail whole, so the
# result is a lone marker. A marker followed by punctuation then whitespace or the
# end stays untouched.
_REDACTED_TAIL: Final[str] = r"[\"']?\[REDACTED\][,;.:)\]\"'!?]*+[^\s,;.:)\]\"'!?][^\s]*"
_LABELLED_SECRET: Final[str] = (
    rf"(?i)(?P<prefix>(?<![A-Za-z0-9_-])[\"'*`]*{_SECRET_KEY_NAME}[\"'*`]*+[ \t]*+"
    r"(?::|=|\bis\b)[\"'*`]*+\s*+)"
    rf"(?P<secret>{_REDACTED_TAIL}|(?![\"']?\[REDACTED\][\"']?[,;.:)\]\"'!?]*+(?:\s|$))"
    r"(?:\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|"
    r"[|>][+-]?(?:\r?\n(?:[ \t]*\r?\n)*+[ \t]+\S[^\r\n]*)+|[^\s,;]+))"
)
_BEARER_SECRET: Final[str] = (
    r"(?i)(?P<prefix>\b(?:Bearer|Basic)\s+)"
    rf"(?P<secret>{_REDACTED_TAIL}|"
    r"(?!\[REDACTED\][,;.:)\]\"'!?]*+(?:\s|$))[A-Za-z0-9._~+/-]{12,}={0,2})"
)
# OpenSSH security-key algorithm names start with "sk-" and are public. Only these
# exact names are exempt: the right boundary keeps a longer domain or suffix redacted.
_OPENSSH_SK_ALGORITHM_NAME: Final[str] = (
    r"sk-(?:ecdsa-sha2-nistp256|ssh-ed25519)(?:-cert-v01)?@openssh\.com(?![\w-]|\.[\w-])"
)
_KNOWN_TOKEN: Final[str] = (
    r"\b(?P<secret>(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    rf"(?!{_OPENSSH_SK_ALGORITHM_NAME})"
    r"sk-[A-Za-z0-9_-]{16,}|[sr]k_(?:live|test)_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|"
    r"xox[abprs]-[A-Za-z0-9-]{10,}|glpat-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}|"
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|"
    r"hv[bs]\.[A-Za-z0-9_-]{20,}|npm_[A-Za-z0-9]{20,}|pypi-[A-Za-z0-9_-]{30,}))"
    r"(?![A-Za-z0-9_])"
)
_ENTERPRISE_CREDENTIAL: Final[str] = (
    r"(?P<prefix>(?:AccountKey[ \t]*=|https://hooks\.slack\.com/services/))"
    rf"(?P<secret>{_REDACTED_TAIL}|(?!\[REDACTED\][,;.:)\]\"'!?]*+(?:\s|$))"
    r"(?:[A-Za-z0-9+/]{32,}={0,2}|T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]{12,}))"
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
    rf"(?P<secret>{_REDACTED_TAIL}|"
    r"(?!\[REDACTED\][,;.:)\]\"'!?]*+(?:\s|$))[A-Za-z0-9][A-Za-z0-9._-]{3,})"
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
    rf"(?<![A-Za-z0-9_-])[_-]*(?:[A-Za-z0-9]+[_-]+)*(?:{_WRITE_SECRET_KEYWORDS})"
    r"(?:[_-]key)?(?![A-Za-z0-9])"
)
# The value may sit on the next line ("password:" then the value), or be a YAML block
# scalar ("password: |" then indented lines of any depth). The dash form
# "password-Xk9mP2vL8q" is deliberately not a write-time signal: it is indistinguishable
# from "password-reset".
_WRITE_LABELLED_SECRET: Final[re.Pattern[str]] = re.compile(
    rf"(?i)[\"'*`]*(?P<key>{_WRITE_KEY_NAME})[\"'*`]*+[ \t]*+(?P<sep>:|=)[\"'*`]*+[ \t]*+"
    r"(?P<nl>\r?\n[ \t]*+)?"
    r"(?P<value>\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|"
    r"[|>][+-]?(?:\r?\n(?:[ \t]*\r?\n)*+[ \t]+\S[^\r\n]*)+|[^\s,;]+)"
)
# One linear pass: the scheme, then a run of token characters. Underscore is a token
# character here so that "YOUR_ACCESS_TOKEN" is judged whole rather than cut at "YOUR".
_WRITE_BEARER_SECRET: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(?P<scheme>Bearer|Basic)\s+(?P<secret>[A-Za-z0-9._~+/_-]{12,}={0,2})"
)
_WRITE_MIN_VALUE_CHARS: Final[int] = 8
_WRITE_MIN_WORD_VALUE_CHARS: Final[int] = 12
_WRITE_VALUE_TRIM: Final[str] = "\"'`*.,;)]!?"
_WRITE_QUOTE_TRIM: Final[str] = "\"'`*"
_WRITE_PLACEHOLDER_PREFIXES: Final[tuple[str, ...]] = ("[", "http://", "https://")
# A value made only of uppercase letters (or only of lowercase letters and dashes) that
# contains one of these words is documentation, never a credential.
_WRITE_PLACEHOLDER_WORDS: Final[tuple[str, ...]] = (
    "YOUR",
    "REPLACE",
    "EXAMPLE",
    "CHANGE",
    "PLACEHOLDER",
    "XXX",
    "TODO",
    "HERE",
    "CHANGEME",
)
# A placeholder word counts only as a whole token: delimited by the value edges, "_", "-"
# or ".", so "exchange2019" (CHANGE) and "somewhere42" (HERE) stay real secrets.
_WRITE_PLACEHOLDER_TOKEN_SPLIT: Final[re.Pattern[str]] = re.compile(r"[_.-]+")
_WRITE_UPPER_PLACEHOLDER: Final[re.Pattern[str]] = re.compile(r"[A-Z0-9_]+")
_WRITE_LOWER_PLACEHOLDER: Final[re.Pattern[str]] = re.compile(r"[a-z0-9_-]+")
# "%VAR%", "%(name)s" and "%s" are templating placeholders (the whole value must match:
# a value that merely starts with "%" is a real secret), as are "<...>", "${...}",
# "$(...)" and "{{...}}".
_WRITE_PERCENT_PLACEHOLDER: Final[re.Pattern[str]] = re.compile(
    r"%(?:[A-Za-z_][A-Za-z0-9_]*%|\([A-Za-z_][A-Za-z0-9_]*\)[sdr]|[sdr])"
)
_WRITE_WRAPPED_PLACEHOLDER: Final[re.Pattern[str]] = re.compile(
    r"<\S*>|\$\{\S*\}|\$\(\S*\)|\$?\{\{[^{}\r\n]*\}\}"
)
# An UPPER_SNAKE key ("DB_PASSWORD") is an environment variable, where a value made of
# letters only is a real secret; after a prose label ("Password: documentation") it is not.
_WRITE_ENV_KEY: Final[re.Pattern[str]] = re.compile(r"[A-Z0-9]+(?:_[A-Z0-9]+)+")
_WRITE_PATTERN_NAMES: Final[frozenset[str]] = frozenset(
    {"pem_private_key", "enterprise_credential", "known_token", "url_userinfo_secret"}
)
_BASIC_CREDENTIALS: Final[re.Pattern[bytes]] = re.compile(rb"[\x20-\x7e]+:[\x20-\x7e]+")
_SENSITIVE_KEY: Final[re.Pattern[str]] = re.compile(rf"(?i){_SECRET_KEY_NAME}")


def _has_placeholder_token(value: str) -> bool:
    """Return whether an upper-cased ``value`` holds a placeholder word as a whole token."""
    return any(
        token in _WRITE_PLACEHOLDER_WORDS for token in _WRITE_PLACEHOLDER_TOKEN_SPLIT.split(value)
    )


def _is_placeholder(value: str) -> bool:
    """Return whether ``value`` is documentation or a template, not a credential."""
    if value.startswith(_WRITE_PLACEHOLDER_PREFIXES) or REDACTED in value:
        return True
    if (
        _WRITE_PERCENT_PLACEHOLDER.fullmatch(value) is not None
        or _WRITE_WRAPPED_PLACEHOLDER.fullmatch(value) is not None
    ):
        return True
    if _WRITE_UPPER_PLACEHOLDER.fullmatch(value) is not None:
        return _has_placeholder_token(value)
    if _WRITE_LOWER_PLACEHOLDER.fullmatch(value) is not None:
        return _has_placeholder_token(value.upper())
    return False


def _looks_like_secret_value(raw: str, *, word_label: bool = False) -> bool:
    """Judge one assignment value; ``word_label`` accepts long letters-only values."""
    value = raw.strip(_WRITE_VALUE_TRIM)
    while value.startswith(REDACTED):
        value = value[len(REDACTED) :].strip(_WRITE_VALUE_TRIM + ":")
        if not value:
            return False
        raw = value
    if len(value) < _WRITE_MIN_VALUE_CHARS:
        return False
    if _is_placeholder(value) or _is_placeholder(raw.strip(_WRITE_QUOTE_TRIM)):
        return False
    if any(char.isdigit() for char in value) or any(
        not char.isalnum() and char not in "_-." for char in value
    ):
        return True
    return word_label and len(value) >= _WRITE_MIN_WORD_VALUE_CHARS and value.isalpha()


def _labelled_write_values(found: re.Match[str]) -> list[str]:
    """Return the normalized secret values one labelled assignment holds."""
    value = found.group("value")
    key = found.group("key").strip("_-")
    word_label = found.group("sep") == "=" or _WRITE_ENV_KEY.fullmatch(key) is not None
    if value.startswith(("|", ">")):
        lines = [line.strip() for line in split_markdown_lines(value)[1:]]
        return [
            line.strip(_WRITE_VALUE_TRIM)
            for line in lines
            if line
            and not any(ch.isspace() for ch in line)
            and _looks_like_secret_value(line, word_label=word_label)
        ]
    if found.group("nl") is not None and value.endswith(":"):
        return []
    if _looks_like_secret_value(value, word_label=word_label):
        return [value.strip(_WRITE_VALUE_TRIM)]
    return []


def _basic_credentials(value: str) -> bool:
    """Return whether ``value`` is base64 that decodes to a ``user:password`` pair."""
    try:
        decoded = base64.b64decode(value + "=" * (-len(value) % 4), validate=True)
    except ValueError:
        return False
    return _BASIC_CREDENTIALS.fullmatch(decoded) is not None


def _bearer_write_secret(found: re.Match[str]) -> bool:
    value = found.group("secret")
    if _looks_like_secret_value(value):
        return True
    if found.group("scheme").lower() != "basic" or _is_placeholder(value):
        return False
    return _basic_credentials(value)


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
        self._custom_patterns = tuple(
            compile_untrusted(pattern, identity=CUSTOM_PATTERN_IDENTITY_FORMAT.format(index=index))
            for index, pattern in enumerate(custom_patterns)
        )
        self._state = threading.local()
        self._warned: set[str] = set()
        self._timed_out: OrderedDict[tuple[str, float, bytes], float] = OrderedDict()
        self._timed_out_lock = threading.Lock()

    def pop_write_timeout_identity(self) -> str | None:
        """Return and clear the identity of the pattern that timed out in this thread.

        Set only by the ``contains_write_secret*`` checks, which treat a timeout while
        scanning the text being written as a found secret, so a caller can tell a timeout
        refusal from a genuine match. Each check resets it first, so a timeout seen on a
        read path never leaks into a later write refusal on a reused thread.
        """
        identity: str | None = getattr(self._state, "timeout_identity", None)
        self._state.timeout_identity = None
        return identity

    @staticmethod
    def _text_digest(text: str) -> bytes:
        return hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()

    def _run_custom(
        self,
        pattern: UntrustedPattern,
        text: str,
        operation: Callable[[], _T],
        digest: bytes | None = None,
    ) -> _T:
        """Run one custom-pattern call, skipping a pair that recently timed out.

        A repeat of a (pattern, text, timeout) triple that timed out within
        ``TIMEOUT_MEMO_TTL_SECONDS`` raises at once instead of blocking the caller for
        the full limit again. ``digest`` is the text hash when the caller computed it once.
        """
        timeout = CUSTOM_REDACTION_TIMEOUT_SECONDS
        key = (pattern.identity, timeout, digest if digest is not None else self._text_digest(text))
        now = time.monotonic()
        with self._timed_out_lock:
            recorded = self._timed_out.get(key)
            known = recorded is not None and now - recorded < TIMEOUT_MEMO_TTL_SECONDS
            if recorded is not None and not known:
                del self._timed_out[key]
        if known:
            raise RegexTimeoutError(pattern.identity, timeout)
        try:
            return operation()
        except RegexTimeoutError:
            with self._timed_out_lock:
                self._timed_out[key] = time.monotonic()
                self._timed_out.move_to_end(key)
                while len(self._timed_out) > TIMEOUT_MEMO_MAX_ENTRIES:
                    self._timed_out.popitem(last=False)
            raise

    def _note_timeout(self, error: RegexTimeoutError) -> None:
        if error.identity in self._warned or getattr(self._state, "reporting", False):
            return
        # Once per pattern, and never re-entrantly: the log formatter redacts the warning
        # itself with these same patterns.
        self._warned.add(error.identity)
        self._state.reporting = True
        try:
            _LOGGER.warning(
                "custom secret redaction pattern %s exceeded its %gs time limit; "
                "text withheld or write refused",
                error.identity,
                error.timeout,
            )
        finally:
            self._state.reporting = False

    def _finditer(
        self,
        pattern: re.Pattern[str] | UntrustedPattern,
        text: str,
        digest: bytes | None = None,
    ) -> list[re.Match[str]] | list[regex.Match[str]]:
        if isinstance(pattern, UntrustedPattern):
            return self._run_custom(
                pattern,
                text,
                partial(pattern.finditer, text, timeout=CUSTOM_REDACTION_TIMEOUT_SECONDS),
                digest,
            )
        return list(pattern.finditer(text))

    @classmethod
    def from_settings(cls, settings: Settings) -> SecretRedactor:
        """Build the detector from validated runtime configuration."""
        return cls(settings.secret_redaction_patterns)

    def redact_text(self, value: str) -> str:
        """Return ``value`` with detected secret values replaced.

        Fails closed: if a custom pattern exceeds its time limit the whole text is
        replaced by :data:`REDACTION_TIMEOUT_WITHHELD`.
        """
        redacted = self.try_redact_text(value)
        return REDACTION_TIMEOUT_WITHHELD if redacted is None else redacted

    def try_redact_text(self, value: str) -> str | None:
        """Like :meth:`redact_text`, but return None when a custom pattern timed out."""
        redacted = value
        for pattern in self._patterns:
            redacted = pattern.sub(self._replace_secret_group, redacted)
        try:
            for custom in self._custom_patterns:
                current = redacted
                redacted = self._run_custom(
                    custom,
                    current,
                    partial(
                        custom.sub,
                        self._replace_custom_match,
                        current,
                        timeout=CUSTOM_REDACTION_TIMEOUT_SECONDS,
                    ),
                )
        except RegexTimeoutError as error:
            self._note_timeout(error)
            return None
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
        return self.fragment_redactor(source).redact(value, line_start, line_end)

    def fragment_redactor(self, source: str) -> SourceFragmentRedactor:
        """Bind ``source`` so many fragments of it are redacted with one scan per pattern."""
        return SourceFragmentRedactor(self, source)

    def contains_secret(self, text: str) -> bool:
        """Return whether ``text`` matches any built-in or custom secret rule."""
        for pattern in self._patterns:
            if pattern.search(text) is not None:
                return True
        digest = self._text_digest(text) if self._custom_patterns else None
        try:
            for custom in self._custom_patterns:
                hit = self._run_custom(
                    custom,
                    text,
                    partial(custom.search, text, timeout=CUSTOM_REDACTION_TIMEOUT_SECONDS),
                    digest,
                )
                if hit is not None:
                    return True
        except RegexTimeoutError as error:
            self._note_timeout(error)
            return True
        return False

    def _write_findings(self, text: str) -> tuple[Counter[str], str | None]:
        """Count the normalized high-confidence secret values ``text`` holds.

        One whole-text pass per detector, so multi-line credentials (PEM blocks, a value
        on the line after its label, YAML block scalars of any depth) are seen whole.
        The second item is the identity of the first custom pattern that timed out, or
        None: such a text was not fully scanned and may hold a secret.
        """
        found: Counter[str] = Counter()
        timed_out: str | None = None
        for name, pattern in self._named_patterns:
            if name in _WRITE_PATTERN_NAMES:
                for hit in pattern.finditer(text):
                    left, right = self._secret_span(hit)
                    found[text[left:right]] += 1
        for bearer in _WRITE_BEARER_SECRET.finditer(text):
            if _bearer_write_secret(bearer):
                found[bearer.group("secret")] += 1
        for labelled in _WRITE_LABELLED_SECRET.finditer(text):
            found.update(_labelled_write_values(labelled))
        digest = self._text_digest(text) if self._custom_patterns else None
        for custom in self._custom_patterns:
            try:
                hits = self._run_custom(
                    custom,
                    text,
                    partial(custom.finditer, text, timeout=CUSTOM_REDACTION_TIMEOUT_SECONDS),
                    digest,
                )
            except RegexTimeoutError as error:
                self._note_timeout(error)
                if timed_out is None:
                    timed_out = error.identity
                continue
            for custom_hit in hits:
                left, right = self._secret_span(custom_hit)
                found[text[left:right]] += 1
        return found, timed_out

    def contains_write_secret(self, text: str) -> bool:
        """Return whether ``text`` holds a high-confidence secret worth blocking a write for.

        Unlike :meth:`contains_secret` this ignores prose mentions of secret words and only
        reports credential formats, labelled assignments with a secret-looking value, bearer
        or basic credentials, and operator-configured custom patterns. A custom pattern that
        times out counts as a finding.
        """
        self._state.timeout_identity = None
        found, timed_out = self._write_findings(text)
        if timed_out is not None:
            self._state.timeout_identity = timed_out
            return True
        return bool(found)

    def contains_write_secret_change(self, before: str | None, after: str) -> bool:
        """Return whether turning ``before`` into ``after`` adds a secret to the note.

        The findings of both texts are compared as multisets of normalized secret values:
        the write is blocked when ``after`` holds a finding more often than ``before``.
        Secrets already stored in the note therefore never block a later write, while any
        way of assembling one (appending, filling a template, deleting a breaker) does.
        A custom pattern that times out on ``after`` always blocks the write, whatever
        ``before`` did: the new text could not be scanned.
        """
        self._state.timeout_identity = None
        after_findings, after_timeout = self._write_findings(after)
        if after_timeout is not None:
            self._state.timeout_identity = after_timeout
            return True
        if not after_findings:
            return False
        if before is None:
            return True
        before_findings, _before_timeout = self._write_findings(before)
        return any(count > before_findings[value] for value, count in after_findings.items())

    def scan_text(self, text: str) -> list[SecretMatch]:
        """Return deduplicated, redacted secret findings ordered by line number."""
        lines = split_markdown_lines(text)
        line_starts: list[int] = []
        offset = 0
        for line_text in lines:
            line_starts.append(offset)
            offset += len(line_text)

        all_rules: list[tuple[str, re.Pattern[str] | UntrustedPattern]] = [
            *self._named_patterns,
            *(
                (f"custom_pattern_{index}", compiled)
                for index, compiled in enumerate(self._custom_patterns)
            ),
        ]
        seen: set[tuple[int, str]] = set()
        hits: list[tuple[int, str]] = []
        line_secrets: dict[int, list[str]] = {}
        timed_out: set[str] = set()
        for rule_name, pattern in all_rules:
            try:
                found_matches = self._finditer(pattern, text)
            except RegexTimeoutError as error:
                self._note_timeout(error)
                timeout_key = (1, rule_name)
                if timeout_key not in seen:
                    seen.add(timeout_key)
                    hits.append(timeout_key)
                timed_out.add(rule_name)
                continue
            for found in found_matches:
                line_num = bisect.bisect_right(line_starts, found.start()) if line_starts else 1
                key = (line_num, rule_name)
                if key not in seen:
                    seen.add(key)
                    hits.append(key)
                left, right = self._secret_span(found)
                if left >= 0 and right > left:
                    secret = text[left:right]
                    start_line = bisect.bisect_right(line_starts, left) if line_starts else 1
                    end_line = bisect.bisect_right(line_starts, right - 1) if line_starts else 1
                    for touched_line in range(start_line, end_line + 1):
                        line_secrets.setdefault(touched_line, []).append(secret)

        snippet_cache: dict[int, str] = {}
        matches: list[SecretMatch] = []
        for line_num, rule_name in hits:
            if rule_name in timed_out:
                matches.append(
                    SecretMatch(line=line_num, rule=rule_name, snippet=REDACTION_TIMEOUT_WITHHELD)
                )
                continue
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
    def _secret_span(match: re.Match[str] | regex.Match[str]) -> tuple[int, int]:
        group: str | int = "secret" if "secret" in match.re.groupindex else 0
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
    def _replace_secret_group(match: re.Match[str] | regex.Match[str]) -> str:
        start, end = match.span("secret")
        if start < 0 or end < 0:
            return REDACTED
        relative_start = start - match.start()
        relative_end = end - match.start()
        matched = match.group(0)
        return f"{matched[:relative_start]}{REDACTED}{matched[relative_end:]}"

    @staticmethod
    def _replace_custom_match(match: re.Match[str] | regex.Match[str]) -> str:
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


@final
class SourceFragmentRedactor:
    """Redact many fragments of one parent note, scanning the note once per pattern.

    Meant for a single call site: build it, redact the fragments of that one source,
    drop it. It is not thread-safe and must not be shared across threads or cached
    across calls. Results equal :meth:`SecretRedactor.redact_fragment` whenever pattern
    outcomes are deterministic. Custom-pattern timeouts are not, so within this
    object's lifetime the first outcome for the source is reused, and a timeout still
    withholds the fragment (fail closed). Patterns are scanned lazily, in the usual
    order, so an early whole-fragment redaction never runs the later patterns.
    """

    def __init__(self, owner: SecretRedactor, source: str) -> None:
        self._owner = owner
        self._source = source
        self._patterns: tuple[re.Pattern[str] | UntrustedPattern, ...] = (
            *owner._patterns,
            *owner._custom_patterns,
        )
        offsets = [0]
        for line in split_markdown_lines(source):
            offsets.append(offsets[-1] + len(line))
        self._offsets = offsets
        self._spans: list[list[tuple[int, int]] | RegexTimeoutError | None] = [None] * len(
            self._patterns
        )
        self._digest: bytes | None = None
        self._final_pass_timed_out = False

    @property
    def timed_out(self) -> bool:
        """Return whether a pattern scan or a final redaction pass ended in a timeout."""
        return self._final_pass_timed_out or any(
            isinstance(spans, RegexTimeoutError) for spans in self._spans
        )

    def _slice_length(self, index: slice) -> int:
        """Return ``sum(map(len, lines[index]))`` for a step-less slice, in O(1)."""
        first, last, _step = index.indices(len(self._offsets) - 1)
        return self._offsets[max(last, first)] - self._offsets[first]

    def _pattern_spans(self, position: int) -> list[tuple[int, int]]:
        cached = self._spans[position]
        if isinstance(cached, RegexTimeoutError):
            raise cached
        if cached is not None:
            return cached
        pattern = self._patterns[position]
        digest: bytes | None = None
        if isinstance(pattern, UntrustedPattern):
            if self._digest is None:
                self._digest = SecretRedactor._text_digest(self._source)
            digest = self._digest
        try:
            spans = [
                SecretRedactor._secret_span(match)
                for match in self._owner._finditer(pattern, self._source, digest)
            ]
        except RegexTimeoutError as error:
            self._spans[position] = error
            raise
        self._spans[position] = spans
        return spans

    def redact(self, value: str, line_start: int, line_end: int) -> str:
        """Redact ``value``, a fragment spanning ``line_start``..``line_end`` of the source."""
        start = self._slice_length(slice(None, line_start - 1))
        end = start + self._slice_length(slice(line_start - 1, line_end))
        source = self._source
        protected = value
        try:
            for position in range(len(self._patterns)):
                for left, right in self._pattern_spans(position):
                    if left < 0 or right < 0 or left >= end or right <= start:
                        continue
                    # A span cut by an edge is judged by where it lies: another, whole
                    # copy of the same secret in the fragment says nothing of this one.
                    if left < start or right > end:
                        return REDACTED
                    secret = source[left:right]
                    if not secret or secret not in value:
                        return REDACTED
                    protected = protected.replace(secret, REDACTED)
        except RegexTimeoutError as error:
            self._owner._note_timeout(error)
            return REDACTION_TIMEOUT_WITHHELD
        redacted = self._owner.try_redact_text(protected)
        if redacted is None:
            self._final_pass_timed_out = True
            return REDACTION_TIMEOUT_WITHHELD
        return redacted
