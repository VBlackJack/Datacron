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
"""Custom secret redaction patterns run under a hard time limit and fail closed."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import pytest

from datacron.core import security
from datacron.core.config import Settings
from datacron.core.logger import _RedactingFormatter
from datacron.core.operation_log import OperationContext
from datacron.core.regex_runtime import UntrustedPattern
from datacron.core.regex_safety import validate_secret_redaction_patterns
from datacron.core.security import REDACTED, REDACTION_TIMEOUT_WITHHELD, SecretRedactor
from datacron.core.vault_writer import FilesystemVaultWriter, SecretWriteBlockedError

# Passes the static shape check yet backtracks catastrophically on a long run of "a".
SLOW_PATTERN = "(?:a+a+)?a+b"
SLOW_TEXT = "a" * 5000
TEST_TIMEOUT_SECONDS = 0.2
SLOW_BUDGET_SECONDS = TEST_TIMEOUT_SECONDS + 2.0
LABELLED_LINE = "password: correct-horse-battery"
LABELLED_LINE_REDACTED = "password: [REDACTED]"


@pytest.fixture(autouse=True)
def short_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "CUSTOM_REDACTION_TIMEOUT_SECONDS", TEST_TIMEOUT_SECONDS)


def test_read_redaction_withholds_whole_text_on_timeout(
    caplog: pytest.LogCaptureFixture,
) -> None:
    redactor = SecretRedactor((SLOW_PATTERN,))
    text = f"password: hunter2-secret-value\n{SLOW_TEXT}"
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="datacron.security"):
        result = redactor.redact_text(text)
    assert time.monotonic() - started < SLOW_BUDGET_SECONDS
    assert result == REDACTION_TIMEOUT_WITHHELD
    assert "hunter2" not in result
    assert "custom[0]" in caplog.text
    assert "hunter2" not in caplog.text


def test_redact_value_and_fragment_withhold_on_timeout() -> None:
    redactor = SecretRedactor((SLOW_PATTERN,))
    assert redactor.redact_value({"k": [SLOW_TEXT]}) == {"k": [REDACTION_TIMEOUT_WITHHELD]}
    fragment = redactor.redact_fragment(SLOW_TEXT, SLOW_TEXT, 1, 1)
    assert fragment == REDACTION_TIMEOUT_WITHHELD


def test_contains_helpers_fail_closed_on_timeout() -> None:
    redactor = SecretRedactor((SLOW_PATTERN,))
    assert redactor.contains_secret(SLOW_TEXT)
    assert redactor.contains_write_secret(SLOW_TEXT)
    assert redactor.pop_write_timeout_identity() == "custom[0]"
    assert redactor.pop_write_timeout_identity() is None
    assert redactor.contains_write_secret_change("clean", SLOW_TEXT)
    assert redactor.pop_write_timeout_identity() == "custom[0]"


def test_scan_text_reports_timeout_without_subject_text() -> None:
    matches = SecretRedactor((SLOW_PATTERN,)).scan_text(SLOW_TEXT)
    assert [(m.rule, m.snippet) for m in matches] == [
        ("custom_pattern_0", REDACTION_TIMEOUT_WITHHELD)
    ]


def test_logger_formatter_withholds_message_on_timeout() -> None:
    formatter = _RedactingFormatter(SecretRedactor((SLOW_PATTERN,)))
    record = logging.LogRecord("datacron.x", logging.INFO, __file__, 1, SLOW_TEXT, None, None)
    rendered = formatter.format(record)
    assert REDACTION_TIMEOUT_WITHHELD in rendered
    assert "aaaa" not in rendered
    assert "[INFO]" in rendered


def test_timeout_warning_is_emitted_once_and_does_not_loop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    redactor = SecretRedactor((SLOW_PATTERN,))
    with caplog.at_level(logging.WARNING, logger="datacron.security"):
        redactor.redact_text(SLOW_TEXT)
        redactor.redact_text(SLOW_TEXT)
    assert len(caplog.records) == 1


def test_benign_custom_pattern_still_redacts() -> None:
    redactor = SecretRedactor((r"ACME-[0-9]{4}", r"corp-(?P<secret>[a-z]+)"))
    assert redactor.redact_text("id ACME-1234 and corp-hunter") == (
        f"id {REDACTED} and corp-{REDACTED}"
    )
    assert redactor.contains_write_secret("ACME-9999")
    assert redactor.pop_write_timeout_identity() is None
    assert not redactor.contains_write_secret("nothing here")


def test_builtin_patterns_unaffected_by_slow_custom_pattern() -> None:
    assert SecretRedactor().redact_text(LABELLED_LINE) == LABELLED_LINE_REDACTED
    # With a slow custom pattern configured, a text it handles quickly redacts as before.
    redactor = SecretRedactor((SLOW_PATTERN,))
    assert redactor.redact_text(LABELLED_LINE) == LABELLED_LINE_REDACTED


async def test_write_guard_refuses_on_timeout_and_names_pattern(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    writer = FilesystemVaultWriter(
        vault,
        Settings(
            write_paths=[vault],
            block_secret_writes=True,
            secret_redaction_patterns=[SLOW_PATTERN],
        ),
    )
    started = time.monotonic()
    with pytest.raises(SecretWriteBlockedError, match=r"redaction timeout.*custom\[0\]"):
        await writer.write_note_atomic(
            "note.md",
            f"# Note\n\n{SLOW_TEXT}\n",
            overwrite=False,
            operation=OperationContext(
                op="create", tool="create_note_ai", actor="test", parameters={}
            ),
        )
    assert time.monotonic() - started < SLOW_BUDGET_SECONDS + 2.0
    assert not (vault / "note.md").exists()


COLON_SET_PATTERN = r"password[:=]\s*(?P<secret>\S+)"


def test_validator_accepts_a_colon_set_and_the_redactor_runs_it() -> None:
    assert validate_secret_redaction_patterns([COLON_SET_PATTERN]) == [COLON_SET_PATTERN]
    redactor = SecretRedactor((COLON_SET_PATTERN,))
    assert redactor.redact_text("password=hunter2 end") == f"password={REDACTED} end"
    assert redactor.redact_text("password: hunter2") == f"password: {REDACTED}"


def test_validator_refuses_a_posix_class_inside_a_set() -> None:
    with pytest.raises(ValueError, match="unsupported regex syntax"):
        validate_secret_redaction_patterns(["[[:digit:]]+"])


def test_after_text_timeout_refuses_even_when_before_text_also_times_out() -> None:
    redactor = SecretRedactor((rf"ZQX\d{{6}}|{SLOW_PATTERN}",))
    before = "a" * 5000 + "\n"
    after = before + "ZQX123456\n"
    assert redactor.contains_write_secret_change(before, after) is True
    assert redactor.pop_write_timeout_identity() == "custom[0]"


def test_a_read_timeout_does_not_taint_a_later_genuine_write_refusal(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    writer = FilesystemVaultWriter(
        vault,
        Settings(
            write_paths=[vault],
            block_secret_writes=True,
            secret_redaction_patterns=[SLOW_PATTERN],
        ),
    )
    redactor = writer._secret_redactor
    assert redactor.redact_text(SLOW_TEXT) == REDACTION_TIMEOUT_WITHHELD
    with pytest.raises(SecretWriteBlockedError) as raised:
        writer._guard_secret_write(b"token: ghp_" + b"a1B2c3D4e5F6g7H8i9J0" * 2)
    assert "timeout" not in str(raised.value)
    assert "secret redaction rule" in str(raised.value)


def test_known_slow_text_is_not_rerun_within_the_redactor_lifetime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Counting the calls proves the skip; a wall-clock bound only suggests it.
    runs: list[str] = []
    real_sub = UntrustedPattern.sub

    def counting_sub(pattern: UntrustedPattern, *args: Any, **kwargs: Any) -> str:
        runs.append(pattern.identity)
        return real_sub(pattern, *args, **kwargs)

    monkeypatch.setattr(UntrustedPattern, "sub", counting_sub)
    redactor = SecretRedactor((SLOW_PATTERN,))
    assert redactor.redact_text(SLOW_TEXT) == REDACTION_TIMEOUT_WITHHELD
    assert redactor.redact_text(SLOW_TEXT) == REDACTION_TIMEOUT_WITHHELD
    assert runs == ["custom[0]"]


def test_timeout_memo_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "TIMEOUT_MEMO_MAX_ENTRIES", 2)
    redactor = SecretRedactor((SLOW_PATTERN,))
    for size in (5000, 5001, 5002):
        redactor.redact_text("a" * size)
    assert len(redactor._timed_out) == 2


def test_timeout_memo_entry_expires_after_the_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "TIMEOUT_MEMO_TTL_SECONDS", 0.3)
    redactor = SecretRedactor((SLOW_PATTERN,))
    assert redactor.redact_text(SLOW_TEXT) == REDACTION_TIMEOUT_WITHHELD
    time.sleep(0.4)
    started = time.monotonic()
    assert redactor.redact_text(SLOW_TEXT) == REDACTION_TIMEOUT_WITHHELD
    assert time.monotonic() - started >= TEST_TIMEOUT_SECONDS / 2


def test_raising_the_timeout_reruns_the_pattern(monkeypatch: pytest.MonkeyPatch) -> None:
    redactor = SecretRedactor((SLOW_PATTERN,))
    assert redactor.redact_text(SLOW_TEXT) == REDACTION_TIMEOUT_WITHHELD
    monkeypatch.setattr(security, "CUSTOM_REDACTION_TIMEOUT_SECONDS", TEST_TIMEOUT_SECONDS * 2)
    started = time.monotonic()
    assert redactor.redact_text(SLOW_TEXT) == REDACTION_TIMEOUT_WITHHELD
    assert time.monotonic() - started >= TEST_TIMEOUT_SECONDS


def test_identical_call_within_the_ttl_returns_immediately() -> None:
    redactor = SecretRedactor((SLOW_PATTERN,))
    redactor.redact_text(SLOW_TEXT)
    started = time.monotonic()
    assert redactor.redact_text(SLOW_TEXT) == REDACTION_TIMEOUT_WITHHELD
    assert time.monotonic() - started < TEST_TIMEOUT_SECONDS / 4
