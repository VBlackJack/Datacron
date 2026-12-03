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
"""Source-bound fragment redaction matches redact_fragment and scans each pattern once."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from datacron.core import security
from datacron.core.markdown_headings import split_markdown_lines
from datacron.core.regex_runtime import RegexTimeoutError, UntrustedPattern
from datacron.core.security import REDACTED, REDACTION_TIMEOUT_WITHHELD, SecretRedactor

SLOW_PATTERN = "(?:a+a+)?a+b"
SLOW_TEXT = "a" * 5000
TEST_TIMEOUT_SECONDS = 0.2
CUSTOM_PATTERN = r"ACME-[0-9]{4}"
FRAGMENT_COUNT = 10
RANGE_MARGIN = 5
MAX_LINE_INDEX = 14
PEM_BLOCK = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gun\n"
    "VTLw7onLRnrq0/IzW7yWR7QkrmBL7jTKEn5u+qKhbwKfBstIs+bMY2Zkp18gnTxK\n"
    "-----END RSA PRIVATE KEY-----\n"
)
PEM_FIRST_HALF = PEM_BLOCK.splitlines(keepends=True)[0] + PEM_BLOCK.splitlines(keepends=True)[1]
SOURCE = (
    "# Title\n"
    "password: hunter2-secret-value\n"
    "plain prose line\n"
    f"{PEM_BLOCK}"
    "token ghp_abcdefghijklmnopqrstuvwxyz0123456789\n"
    "see https://user:s3cretpass@example.com/path\n"
    "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345\n"
    "ticket ACME-1234 closed\n"
    "last line\n"
)
PEM_FIRST_LINE = 4
LAST_LINE = 12


@pytest.fixture(autouse=True)
def short_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "CUSTOM_REDACTION_TIMEOUT_SECONDS", TEST_TIMEOUT_SECONDS)


def oracle(
    redactor: SecretRedactor, value: str, source: str, line_start: int, line_end: int
) -> str:
    """Private copy of the historical redact_fragment algorithm."""
    lines = split_markdown_lines(source)
    start = sum(map(len, lines[: line_start - 1]))
    end = start + sum(map(len, lines[line_start - 1 : line_end]))
    protected = value
    all_patterns: tuple[re.Pattern[str] | UntrustedPattern, ...] = (
        *redactor._patterns,
        *redactor._custom_patterns,
    )
    try:
        for pattern in all_patterns:
            for match in redactor._finditer(pattern, source):
                left, right = redactor._secret_span(match)
                if left < 0 or right < 0 or left >= end or right <= start:
                    continue
                secret = source[left:right]
                if not secret or secret not in value:
                    return REDACTED
                protected = protected.replace(secret, REDACTED)
    except RegexTimeoutError:
        return REDACTION_TIMEOUT_WITHHELD
    return redactor.redact_text(protected)


def fragment_text(source: str, line_start: int, line_end: int) -> str:
    lines = split_markdown_lines(source)
    return "".join(lines[max(line_start - 1, 0) : max(line_end, 0)])


def line_pairs(source: str) -> list[tuple[int, int]]:
    count = len(split_markdown_lines(source))
    return [(a, b) for a in range(count + 2) for b in range(a - 1, count + 2)]


@pytest.mark.parametrize("custom", [(), (CUSTOM_PATTERN,)])
def test_bound_redactor_matches_the_historical_algorithm(custom: tuple[str, ...]) -> None:
    redactor = SecretRedactor(custom)
    bound = redactor.fragment_redactor(SOURCE)
    outcomes: set[str] = set()
    for line_start, line_end in line_pairs(SOURCE):
        for value in (
            fragment_text(SOURCE, line_start, line_end),
            "unrelated fragment",
            "hunter2-secret-value",
        ):
            expected = oracle(redactor, value, SOURCE, line_start, line_end)
            outcomes.add(expected)
            assert bound.redact(value, line_start, line_end) == expected
            assert redactor.redact_fragment(value, SOURCE, line_start, line_end) == expected
    assert REDACTED in outcomes
    assert any(REDACTED in outcome and outcome != REDACTED for outcome in outcomes)


def test_secret_crossing_fragment_boundary_conceals_the_fragment() -> None:
    bound = SecretRedactor().fragment_redactor(SOURCE)
    assert bound.redact(PEM_FIRST_HALF, PEM_FIRST_LINE, PEM_FIRST_LINE + 1) == REDACTED


@given(
    lines=st.lists(st.text(alphabet="ab \t", max_size=6), max_size=8),
    first=st.integers(min_value=-RANGE_MARGIN, max_value=MAX_LINE_INDEX),
    last=st.integers(min_value=-RANGE_MARGIN, max_value=MAX_LINE_INDEX),
)
def test_slice_lengths_follow_python_slice_semantics(
    lines: list[str], first: int, last: int
) -> None:
    source = "".join(f"{line}\n" for line in lines)
    parts = split_markdown_lines(source)
    bound = SecretRedactor().fragment_redactor(source)
    assert bound._slice_length(slice(None, first - 1)) == sum(map(len, parts[: first - 1]))
    assert bound._slice_length(slice(first - 1, last)) == sum(map(len, parts[first - 1 : last]))


def counting_scans(redactor: SecretRedactor, monkeypatch: pytest.MonkeyPatch) -> Counter[int]:
    scans: Counter[int] = Counter()
    original: Callable[..., Any] = redactor._finditer

    def counted(pattern: Any, text: str, *args: Any) -> Any:
        scans[id(pattern)] += 1
        return original(pattern, text, *args)

    monkeypatch.setattr(redactor, "_finditer", counted)
    return scans


def test_bound_redactor_scans_each_pattern_once(monkeypatch: pytest.MonkeyPatch) -> None:
    redactor = SecretRedactor((CUSTOM_PATTERN,))
    scans = counting_scans(redactor, monkeypatch)
    bound = redactor.fragment_redactor(SOURCE)
    for _ in range(FRAGMENT_COUNT):
        bound.redact("harmless fragment text", LAST_LINE, LAST_LINE)
    everything = (*redactor._patterns, *redactor._custom_patterns)
    assert {scans[id(p)] for p in everything} == {1}


def test_unbound_redact_fragment_scans_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    redactor = SecretRedactor((CUSTOM_PATTERN,))
    scans = counting_scans(redactor, monkeypatch)
    for _ in range(FRAGMENT_COUNT):
        redactor.redact_fragment("harmless fragment text", SOURCE, LAST_LINE, LAST_LINE)
    everything = (*redactor._patterns, *redactor._custom_patterns)
    assert {scans[id(p)] for p in everything} == {FRAGMENT_COUNT}


def test_timeout_withholds_every_fragment_reaching_the_pattern(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redactor = SecretRedactor((SLOW_PATTERN,))
    scans = counting_scans(redactor, monkeypatch)
    slow = redactor._custom_patterns[0]
    source = f"password: hunter2-secret-value\n{SLOW_TEXT}\n"
    bound = redactor.fragment_redactor(source)

    # An earlier built-in pattern conceals this fragment before the custom one runs.
    assert bound.redact("unrelated", 1, 1) == REDACTED
    assert scans[id(slow)] == 0

    for _ in range(FRAGMENT_COUNT):
        assert bound.redact(SLOW_TEXT, 2, 2) == REDACTION_TIMEOUT_WITHHELD
    assert bound.redact("password: hunter2-secret-value\n", 1, 1) == REDACTION_TIMEOUT_WITHHELD
    assert scans[id(slow)] == 1
    # Earlier patterns still win over the stored timeout.
    assert bound.redact("unrelated", 1, 1) == REDACTED
