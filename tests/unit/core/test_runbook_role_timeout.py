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
"""Runbook role patterns run under the untrusted-regex timeout."""

from __future__ import annotations

import logging
import time

import pytest
from pydantic import ValidationError

import datacron.core.config as config_module
from datacron.core.config import (
    RUNBOOK_ROLE_MAX_STEM_LENGTH,
    RunbookRole,
)
from datacron.core.regex_runtime import UntrustedPattern, compile_untrusted

# Passes the static shape check yet backtracks; the tiny limit makes the timeout certain.
_BACKTRACKING = r"(?:a+a+)?a+b"
_TEST_TIMEOUT = 1e-9
_SLACK_SECONDS = 2.0
_OWN_STEM = "a" * 200 + "b"


def test_slow_pattern_is_no_match_within_the_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    role = RunbookRole(stem=_OWN_STEM, match=_BACKTRACKING)
    monkeypatch.setattr(config_module, "RUNBOOK_ROLE_MATCH_TIMEOUT_SECONDS", _TEST_TIMEOUT)
    stem = "a" * (RUNBOOK_ROLE_MAX_STEM_LENGTH - 2) + "bc"
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger=config_module.__name__):
        result = role.matches(stem)
    assert result is False
    assert time.monotonic() - started < _TEST_TIMEOUT + _SLACK_SECONDS
    assert _OWN_STEM in caplog.text
    assert stem not in caplog.text


def test_own_stem_timeout_fails_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_module, "RUNBOOK_ROLE_MATCH_TIMEOUT_SECONDS", 1e-9)
    with pytest.raises(ValidationError, match="time limit"):
        RunbookRole(stem=_OWN_STEM, match=_BACKTRACKING)


def test_overlong_stem_never_matches() -> None:
    role = RunbookRole(stem="notes", match=".*")
    assert role.matches("n" * RUNBOOK_ROLE_MAX_STEM_LENGTH) is True
    assert role.matches("n" * (RUNBOOK_ROLE_MAX_STEM_LENGTH + 1)) is False


def test_fast_pattern_behaviour_is_unchanged() -> None:
    role = RunbookRole(stem="50-troubleshooting", match=r"^\d{2}-troubleshooting$")
    assert role.matches("10-troubleshooting") is True
    assert role.matches("10-faq") is False


def test_compiled_pattern_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    real = compile_untrusted

    def counting(pattern: str, *, identity: str) -> UntrustedPattern:
        calls.append(pattern)
        return real(pattern, identity=identity)

    config_module._runbook_role_pattern.cache_clear()
    monkeypatch.setattr(config_module, "compile_untrusted", counting)
    role = RunbookRole(stem="cache-me", match=r"^cache-\w+$")
    for _ in range(5):
        assert role.matches("cache-me") is True
    assert calls == [r"^cache-\w+$"]


def test_regex_only_syntax_is_refused() -> None:
    with pytest.raises(ValidationError, match="not a valid regex"):
        RunbookRole(stem="a", match="[a[:digit:]]+")


def test_top_level_colon_set_is_an_ordinary_role_pattern() -> None:
    role = RunbookRole(stem="a", match="[:alpha:]+")
    assert role.matches(":") is True
