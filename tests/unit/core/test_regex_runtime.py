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
"""Unit tests for the time-limited regex execution helper."""

from __future__ import annotations

import contextlib
import re
import time

import pytest

from datacron.core.regex_runtime import (
    RegexTimeoutError,
    UntrustedRegexError,
    compile_untrusted,
)

# (pattern, flags, subject): the helper must report the same spans and groups as re.
_PARITY_CASES: list[tuple[str, int, str]] = [
    (r"\w+", 0, "été à la plage, naïve crème"),
    (r"\b\w+\b", 0, "l'été français"),
    (r"\bété\b", 0, "été, l'été, blétés"),
    (r"(?i)été", 0, "ÉTÉ été Été"),
    ("é", re.IGNORECASE, "Éé"),
    ("straße", re.IGNORECASE, "STRASSE Straße STRAẞE"),
    (r"(?<=a)b", 0, "ab cb ab"),
    (r"(?<!a)b", 0, "ab cb ab"),
    (r"foo(?=bar)", 0, "foobar foobaz"),
    (r"foo(?!bar)", 0, "foobar foobaz"),
    (r"(?P<year>\d{4})-(?P<month>\d{2})", 0, "on 2026-12 and 1999-01"),
    (r"^\w+", re.MULTILINE, "alpha\nbeta\n\ngamma"),
    (r"\w+$", re.MULTILINE, "alpha\nbeta\n\ngamma"),
    (r"^$", re.MULTILINE, "a\n\nb\n"),
    (r"\d+", 0, "12 ٣٤ १२ x9"),
    (r"\d+", re.ASCII, "12 ٣٤ १२ x9"),
    (r"\w+", re.ASCII, "été plain"),
    (r"a.b", re.DOTALL, "a\nb a\rb a-b"),
    (r"a.b", 0, "a\nb a-b"),
    (r"a b # comment", re.VERBOSE, "ab"),
    (r"(a)|(b)", 0, "ab ba"),
    (r"(\w)\1", 0, "aa bc éé"),
    (r"\s+", 0, "a" + chr(0xA0) + "b	c  d"),
    (r"[^\W\d_]+", 0, "café_42 über"),
    (r"x*", 0, "axxb"),
    (r"(?:ab)+?", 0, "ababab"),
    (r"a++b", 0, "aaab"),
    (r"(?>a+)b", 0, "aaab"),
]


@pytest.mark.parametrize(("pattern", "flags", "subject"), _PARITY_CASES)
def test_helper_matches_re_spans_and_groups(pattern: str, flags: int, subject: str) -> None:
    reference = re.compile(pattern, flags)
    compiled = compile_untrusted(pattern, flags)

    expected = [(m.span(), m.groups()) for m in reference.finditer(subject)]
    actual = [(m.span(), m.groups()) for m in compiled.finditer(subject)]
    assert actual == expected

    first = reference.search(subject)
    helper_first = compiled.search(subject)
    assert (first is None) == (helper_first is None)
    if first is not None and helper_first is not None:
        assert helper_first.span() == first.span()
        assert helper_first.groupdict() == first.groupdict()


@pytest.mark.parametrize(("pattern", "flags", "subject"), _PARITY_CASES)
def test_helper_sub_matches_re(pattern: str, flags: int, subject: str) -> None:
    reference = re.compile(pattern, flags)
    compiled = compile_untrusted(pattern, flags)
    assert compiled.sub("<>", subject) == reference.sub("<>", subject)
    assert compiled.sub(lambda m: f"[{m.group(0)}]", subject) == reference.sub(
        lambda m: f"[{m.group(0)}]", subject
    )


def test_match_and_fullmatch_follow_re() -> None:
    compiled = compile_untrusted(r"\w+")
    assert compiled.match("été x") is not None
    assert compiled.match(" été") is None
    assert compiled.fullmatch("été") is not None
    assert compiled.fullmatch("été x") is None


@pytest.mark.parametrize(
    "pattern",
    [r"\p{L}+", r"\p{Lu}", r"\m", r"(?V1)a", r"(?|a|b)", r"(?<n>a)", r"(", r"[a-"],
)
def test_helper_refuses_syntax_that_re_refuses(pattern: str) -> None:
    with pytest.raises(UntrustedRegexError):
        compile_untrusted(pattern)


@pytest.mark.parametrize(
    "pattern",
    [r"(?:abc){e<=1}", r"abc{i<=2,d<=1}", r"(?:x){1<=e<=2}", r"[[:alpha:]]+"],
)
def test_helper_refuses_engine_only_syntax_that_re_reads_as_literal(pattern: str) -> None:
    with pytest.warns(FutureWarning) if pattern.startswith("[[") else contextlib.nullcontext():
        re.compile(pattern)  # re accepts it, as literal text
    with pytest.raises(UntrustedRegexError, match="unsupported regex syntax"):
        compile_untrusted(pattern)


@pytest.mark.parametrize(
    "pattern",
    [
        r"a\{e<=1\}",
        r"a{2,3}",
        r"a{,3}",
        r"[\[:]",
        r"x{ab}",
        r"key[:=](\w+)",
        r"\d{2}[:h]\d{2}",
        r"[:alpha:]",
        r"TODO[:]",
        r"[{d}]",
        "(?x) a  # comment {e}\n b",
    ],
)
def test_helper_accepts_escaped_or_ordinary_braces(pattern: str) -> None:
    compiled = compile_untrusted(pattern)
    subject = "a{e<=1} aaa key:val 12h30 TODO: d} ab {d} a b :alph"
    expected = re.compile(pattern).search(subject)
    actual = compiled.search(subject)
    assert (actual is None) == (expected is None)
    if actual is not None and expected is not None:
        assert actual.span() == expected.span()


@pytest.mark.parametrize(
    "pattern",
    [r"a{e<=1:[a-z]}", r"(?:ab){1<=s<=2:[0-9]}", r"[[:alpha:]]+", r"x[^[:digit:]]", r"[]a[:b:]]"],
)
def test_helper_refuses_fuzzy_charset_form_and_posix_class_inside_a_set(pattern: str) -> None:
    with pytest.raises(UntrustedRegexError, match="unsupported regex syntax"):
        compile_untrusted(pattern)


def test_top_level_posix_looking_text_matches_like_re() -> None:
    subject = "a key:val"
    actual = compile_untrusted(r"key[:=](\w+)").search(subject)
    expected = re.compile(r"key[:=](\w+)").search(subject)
    assert actual is not None
    assert expected is not None
    assert actual.span() == expected.span()


def test_helper_refuses_unsupported_flags() -> None:
    with pytest.raises(UntrustedRegexError, match="flags"):
        compile_untrusted("a", re.LOCALE)


def test_timeout_is_enforced_and_names_the_pattern_not_the_subject() -> None:
    compiled = compile_untrusted(r"(?:a+a+)?a+b", identity="custom pattern #3")
    subject = "a" * 5000 + "SECRET-SUBJECT"

    started = time.perf_counter()
    with pytest.raises(RegexTimeoutError) as raised:
        compiled.search(subject, timeout=0.3)
    elapsed = time.perf_counter() - started

    assert isinstance(raised.value, TimeoutError)
    assert raised.value.identity == "custom pattern #3"
    assert "custom pattern #3" in str(raised.value)
    assert "SECRET-SUBJECT" not in str(raised.value)
    assert elapsed < 0.3 + 2.0


def test_finditer_and_sub_are_bounded_too() -> None:
    compiled = compile_untrusted(r"a{1,9999}a{1,9999}a{1,9999}b")
    subject = "a" * 2000
    with pytest.raises(RegexTimeoutError):
        compiled.finditer(subject, timeout=0.3)
    with pytest.raises(RegexTimeoutError):
        compiled.sub("x", subject, timeout=0.3)


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan")])
def test_a_spent_budget_times_out_without_matching(timeout: float) -> None:
    compiled = compile_untrusted("a", identity="spent")
    with pytest.raises(RegexTimeoutError):
        compiled.search("a", timeout=timeout)


@pytest.mark.parametrize(
    "pattern",
    [
        r"\(?x#a{e<=1}",
        r"\(?x#[[:digit:]]",
        "(?x:a)b#c{e<=1}",
        "[(?x]#a{e<=1}",
        "(?x)(?-x:a#b{e<=1})",
        "(?x)(?-x:#[[:digit:]])",
    ],
)
def test_verbose_detection_is_not_fooled_by_look_alike_flag_text(pattern: str) -> None:
    with pytest.raises(UntrustedRegexError):
        compile_untrusted(pattern)


def test_warning_suppression_leaves_global_filters_untouched_under_threads() -> None:
    import threading
    import warnings

    from datacron.core.regex_safety import has_catastrophic_regex_shape

    before = list(warnings.filters)

    def work() -> None:
        for _ in range(200):
            with contextlib.suppress(UntrustedRegexError):
                compile_untrusted(r"[[:digit:]]")
            has_catastrophic_regex_shape(r"[[:digit:]]+")

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert warnings.filters == before
