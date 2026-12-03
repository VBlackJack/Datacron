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
"""The secret detectors stay linear on long runs of name characters."""

from __future__ import annotations

import time
from typing import Final

import pytest

from datacron.core.security import REDACTED, SecretRedactor

# 96 KB of one repeated unit took 45 s in the key-name detector; a linear scan
# takes milliseconds. The bound is generous so a loaded machine cannot flake it.
_INPUT_BYTES: Final[int] = 96_000
_MAX_SECONDS: Final[float] = 1.0


@pytest.mark.parametrize("unit", ["token_", "a_", "a-", "password-", "x.y+"])
def test_redaction_of_a_long_run_is_linear(unit: str) -> None:
    text = unit * (_INPUT_BYTES // len(unit))
    started = time.perf_counter()
    SecretRedactor().redact_text(text)
    assert time.perf_counter() - started < _MAX_SECONDS


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("--token=abcdef123", "abcdef123"),
        ("DB__PASSWORD: hunter22", "hunter22"),
        ("_secret_key = s3cr3tvalue", "s3cr3tvalue"),
        ('"github_token": "ghx-value"', "ghx-value"),
        ("1-https://user:pa55word@example.invalid", "pa55word"),
    ],
)
def test_keys_starting_inside_a_run_are_still_detected(text: str, secret: str) -> None:
    redacted = SecretRedactor().redact_text(text)
    assert secret not in redacted
    assert REDACTED in redacted


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?#[)(a+)+$",
        "(?x)#[\n(a+)+$",
        r"(a?a)+$",
        r"(?P<x>a+)(?P=x)+$",
        r"a+a+a+a+a+a+$",
        r"(?>a+)+$",
        r"(a++)+$",
    ],
)
def test_catastrophic_regex_shape_catches_parser_bypasses(pattern: str) -> None:
    from datacron.core.regex_safety import has_catastrophic_regex_shape

    assert has_catastrophic_regex_shape(pattern) is True


def test_catastrophic_regex_shape_allows_benign_patterns() -> None:
    from datacron.core.regex_safety import has_catastrophic_regex_shape

    assert has_catastrophic_regex_shape(r"^FOO-[0-9]{4,8}$") is False
    assert has_catastrophic_regex_shape("[unclosed") is False


_SHAPE_REJECTED: Final[tuple[str, ...]] = (
    r"(?a)\W+\xe9+\W+!",
    r"(?a:\W+\xe9+\W+)!",
    r"\W+\xe9+\W+!",
    r"(?a)\S+\xa0+\S+!",
    r"(?a)\d+\xb2*\d+\xb2*\d+!",
    r"(?s).+\n+.+!",
    r"(?s:.+\n+.+)!",
    r".+.+.+",
    r".+,.+,.+!",
    r"a+b*a+b*a+c",
    r"a+(?:b|)a+(?:b|)a+c",
    r"a+b?a+b?a+c",
    r"(a+)(a+)(a+)b",
    r"(?:a+)(?:a+)(?:a+)b",
    r"\w+x?\w+x?\w+!",
    r"a+(?=a)a+(?=a)a+b",
    r"a+\Ba+\Ba+b",
    r"a+\ba+\ba+b",
    r"(?i)a+A+a+b",
    r"(?i:a+A+a+)b",
    r"[\u0400-\u04ff]+[\u0400-\u04ff]+[\u0400-\u04ff]+",
    r"\w+[\u0400-\u04ff]+\w+",
    r"(?a)[a-z]+[a-z]+[a-z]+",
    r"[a-z]+[a-z]+[a-z]+",
    r"\w+\d+\w+",
    r"a+(?:b|a+)a+",
    r"(a+)\1\1",
    r"[a-z-]+-[a-z-]+-[a-z-]+!",
    r"(a+)+$",
    r"(a*)*",
    r"(a|a)*",
)
_SHAPE_ACCEPTED: Final[tuple[str, ...]] = (
    r"[A-Z]+\d+[a-z]+",
    r"\d+\s+\d+\s+\d+",
    r"\w+\s+\d+\S+",
    r"\D+\d+\w+",
    r"(?i)\d+\s+\d+\s+\d+",
    r"(?i)[A-Z]+\d+[a-z]+",
    r"^[a-z]+-\d+\s*[a-z]+$",
    r"(?i)a+b",
    r"a+ba+ba+c",
    r"\d+-\d+-\d+",
    r"[^,]+,[^,]+,[^,]+",
    r"^FOO-[0-9]{4,8}$",
)
_ADVERSARIAL_INPUTS: Final[tuple[str, ...]] = ("a" * 400 + "!", "1 " * 200 + "!", "A1a" * 150 + "!")
_MAX_SEARCH_SECONDS: Final[float] = 0.5


@pytest.mark.parametrize("pattern", _SHAPE_REJECTED)
def test_regex_shape_rejects_overlapping_unbounded_chains(pattern: str) -> None:
    from datacron.core.regex_safety import has_catastrophic_regex_shape

    assert has_catastrophic_regex_shape(pattern) is True


@pytest.mark.parametrize("pattern", _SHAPE_ACCEPTED)
def test_regex_shape_accepts_provably_disjoint_chains(pattern: str) -> None:
    from datacron.core.regex_safety import has_catastrophic_regex_shape

    assert has_catastrophic_regex_shape(pattern) is False


@pytest.mark.parametrize("pattern", _SHAPE_ACCEPTED)
def test_accepted_shapes_stay_fast_on_adversarial_input(pattern: str) -> None:
    import re

    for text in _ADVERSARIAL_INPUTS:
        started = time.perf_counter()
        re.search(pattern, text)
        assert time.perf_counter() - started < _MAX_SEARCH_SECONDS, (pattern, text[:8])


def test_regex_shape_flags_argument_and_scoped_flags() -> None:
    import re

    from datacron.core.regex_safety import has_catastrophic_regex_shape

    assert has_catastrophic_regex_shape(r"\W+\xe9+\W+!", int(re.ASCII)) is True
    assert has_catastrophic_regex_shape(r"\d+-\d+-\d+", int(re.DOTALL)) is True
    assert has_catastrophic_regex_shape(r"\d+\s+\d+\s+\d+", int(re.IGNORECASE)) is False
    assert has_catastrophic_regex_shape(r"(?i:\d+\s+\d+\s+\d+)") is False
    assert has_catastrophic_regex_shape(r"(?i:a+)a+a+") is True
