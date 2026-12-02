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
