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
"""Regression tests for the dev audit lot A (audit export guard, regex shape, secret writes)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from datacron.audit_export import audit_records_with_chain_status
from datacron.bootstrap import initialize_vault
from datacron.core.config import Settings
from datacron.core.hashing import sha256_bytes
from datacron.core.operation_log import OperationContext
from datacron.core.paths import PathConfinementError
from datacron.core.regex_safety import has_catastrophic_regex_shape
from datacron.core.security import SecretRedactor, introduced_text
from datacron.core.vault_writer import FilesystemVaultWriter, SecretWriteBlockedError

_OP = OperationContext(op="overwrite", tool="write_note", actor="test", parameters={})
_FAKE_KEY_LINE = "api_key = sk-" + "A1b2C3d4E5f6G7h8I9j0"


def test_audit_export_maps_link_guard_value_error_to_confinement_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import datacron.audit_export as module

    def _refuse(*_args: object, **_kwargs: object) -> Path:
        raise ValueError("Refusing linked path component: x")

    monkeypatch.setattr(module, "_assert_unlinked_host_path", _refuse)
    vault = tmp_path / "vault"
    initialize_vault(vault)
    with pytest.raises(PathConfinementError, match="linked path component"):
        audit_records_with_chain_status(vault)


@pytest.mark.parametrize(
    "pattern",
    [r"[A-Z]+\d+[a-z]+", r"\w+\s+\d+\S+", r"\D+\d+\w+", r"^[a-z]+-\d+\s*[a-z]+$"],
)
def test_linear_patterns_with_disjoint_unbounded_runs_are_accepted(pattern: str) -> None:
    assert has_catastrophic_regex_shape(pattern) is False


@pytest.mark.parametrize(
    "pattern", [r"[a-z]+[a-z]+[a-z]+", r".+.+.+", r"\w+\d+\w+", r"(a+)+$", r"(a*)*", r"(a|a)*"]
)
def test_overlapping_or_nested_runs_stay_rejected(pattern: str) -> None:
    assert has_catastrophic_regex_shape(pattern) is True


@pytest.mark.parametrize(
    "text",
    [
        "The token is stored in Vault.",
        "A token-based flow, see [[api-key-rotation]] and password-reset.",
        "password is [REDACTED].",
        'the "password: [REDACTED]" value, (token = [REDACTED]) done!',
        "token: rotation",
        "secret: <your-secret-here>",
    ],
)
def test_write_detector_ignores_prose_and_redacted_markers(text: str) -> None:
    assert SecretRedactor().contains_write_secret(text) is False


@pytest.mark.parametrize(
    "text",
    [
        _FAKE_KEY_LINE,
        "password: Xk9#mP2$vL8q",
        "token = ghp_" + "A1B2C3D4E5F6G7H8I9J0K1L2M3",
        '"client_secret": "hunter2-secret-value"',
    ],
)
def test_write_detector_catches_real_secrets(text: str) -> None:
    assert SecretRedactor().contains_write_secret(text) is True


@pytest.mark.parametrize(
    "tail", ["password is [REDACTED].", "(password: [REDACTED])", "password: [REDACTED]!"]
)
def test_retrieval_redaction_accepts_redacted_marker_with_trailing_punctuation(tail: str) -> None:
    redactor = SecretRedactor()
    assert redactor.contains_secret(tail) is False
    assert redactor.redact_text(tail) == tail


def test_introduced_text_is_a_multiset_line_diff() -> None:
    assert introduced_text(None, "a\nb\n") == "a\nb\n"
    assert introduced_text("a\nb\n", "a\nb\nc\n") == "c\n"
    assert introduced_text("a\n", "a\na\n") == "a\n"


def _writer(vault: Path) -> FilesystemVaultWriter:
    return FilesystemVaultWriter(vault, Settings(write_paths=[vault], block_secret_writes=True))


def _write(writer: FilesystemVaultWriter, content: str, expected: str | None) -> None:
    asyncio.run(
        writer.write_note_atomic(
            "note.md",
            content,
            overwrite=expected is not None,
            expected_hash=expected,
            operation=_OP,
        )
    )


def test_guard_passes_prose_false_positives_and_blocks_real_secret(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    writer = _writer(vault)
    prose = "# N\n\nThe token is stored in Vault, token-based, [[api-key-rotation]].\n"
    _write(writer, prose, None)
    digest = sha256_bytes((vault / "note.md").read_bytes())
    with pytest.raises(SecretWriteBlockedError):
        _write(writer, prose + _FAKE_KEY_LINE + "\n", digest)
    with pytest.raises(SecretWriteBlockedError):
        _write(writer, prose + "password: Xk9#mP2$vL8q\n", digest)
    assert (vault / "note.md").read_text(encoding="utf-8") == prose


def test_note_already_holding_a_secret_accepts_a_clean_append(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    permissive = FilesystemVaultWriter(
        vault, Settings(write_paths=[vault], block_secret_writes=False)
    )
    legacy = "# N\n\n" + _FAKE_KEY_LINE + "\n"
    _write(permissive, legacy, None)
    digest = sha256_bytes((vault / "note.md").read_bytes())
    _write(_writer(vault), legacy + "A clean follow-up line.\n", digest)
    assert "clean follow-up" in (vault / "note.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?i)a+A+a+",
        r"(?i:a+A+a+)",
        r"[Ѐ-ӿ]+[Ѐ-ӿ]+[Ѐ-ӿ]+",
        r"\w+[Ѐ-ӿ]+\w+",
        r"[Ā-̀]+[Ȁ-Ѐ]+[Ā-̀]+",
        r"Ѐ+[^a]+Ѐ+",
    ],
)
def test_regex_overlap_check_is_conservative_for_flags_and_high_codepoints(pattern: str) -> None:
    assert has_catastrophic_regex_shape(pattern) is True


def test_regex_overlap_check_honours_flags_passed_separately() -> None:
    assert has_catastrophic_regex_shape("a+A+a+", 0) is False
    assert has_catastrophic_regex_shape("a+A+a+", int(re.IGNORECASE)) is True


@pytest.mark.parametrize("pattern", [r"[A-Z]+\d+[a-z]+", r"\d+\s+\d+\s+\d+", r"(?i)a+b"])
def test_regex_overlap_check_keeps_disjoint_patterns_accepted(pattern: str) -> None:
    assert has_catastrophic_regex_shape(pattern) is False


def _change(before: str | None, after: str) -> bool:
    return SecretRedactor().contains_write_secret_change(before, after)


_PEM_BEGIN = "-----BEGIN PRIVATE KEY-----"
_PEM_END = "-----END PRIVATE KEY-----"
_PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"


def test_pem_key_split_across_writes_is_blocked() -> None:
    first = f"# N\n\n{_PEM_BEGIN}\n{_PEM_BODY}\n"
    assert _change("# N\n\n", first) is True
    assert _change(first, first + _PEM_END + "\n") is True


def test_pem_body_added_inside_existing_template_is_blocked() -> None:
    template = f"# N\n\n{_PEM_BEGIN}\n{_PEM_END}\n"
    filled = f"# N\n\n{_PEM_BEGIN}\n{_PEM_BODY}\n{_PEM_END}\n"
    assert _change(template, filled) is True


def test_clean_append_after_complete_pem_block_is_allowed() -> None:
    held = f"# N\n\n{_PEM_BEGIN}\n{_PEM_BODY}\n{_PEM_END}\n"
    assert _change(held, held + "A clean line.\n") is False


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer abcdef0123456789abcdefXYZ",
        "Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==",
        "DB_PASSWORD=CorrectHorseBatteryStaple",
        "password: CorrectHorseBatteryStaple",
        "password:\nXk9mP2vL8q\n",
        "password:\n  Xk9#mP2$vL8q\n",
        "password: |\n  Xk9mP2vL8q\n",
        "pwd=%Xk9mP2vL8q",
    ],
)
def test_write_detector_keeps_formats_the_old_guard_blocked(text: str) -> None:
    assert SecretRedactor().contains_write_secret(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Basic configuration-management notes",
        "password: %PASSWORD_VAR%",
        "pwd=%(password)s",
        "password:\nusername: someone\n",
        "password-reset and password-Xk9mP2vL8q are prose-like",
    ],
)
def test_write_detector_still_passes_placeholders_and_prose(text: str) -> None:
    assert SecretRedactor().contains_write_secret(text) is False


def test_multi_line_credential_completed_by_a_write_is_blocked() -> None:
    assert _change("# N\n\npassword:\n", "# N\n\npassword:\nXk9mP2vL8q\n") is True
    assert _change("# N\n\npassword: |\n", "# N\n\npassword: |\n  Xk9mP2vL8q\n") is True
    assert _change("# N\n", "# N\npassword:\n  Xk9mP2vL8q\n") is True


def test_redacted_marker_punctuation_terminator_needs_whitespace_or_end() -> None:
    redactor = SecretRedactor()
    assert redactor.contains_secret("password is [REDACTED].") is False
    assert redactor.contains_secret("password: [REDACTED].realvalue") is True
    assert "realvalue" not in redactor.redact_text("password: [REDACTED].realvalue")
