# Copyright 2027 Julien Bombled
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
"""OpenSSH security-key algorithm names are public and must not read as API tokens."""

from __future__ import annotations

import pytest

from datacron.core.security import REDACTED, SecretRedactor

_ALGORITHMS = (
    "sk-ecdsa-sha2-nistp256@openssh.com",
    "sk-ecdsa-sha2-nistp256-cert-v01@openssh.com",
    "sk-ssh-ed25519@openssh.com",
    "sk-ssh-ed25519-cert-v01@openssh.com",
)
_NAMES = (*_ALGORITHMS, *(f"webauthn-{name}" for name in _ALGORITHMS))
_CONTEXTS = (
    "{}",
    "{} AAAAInNrLWVjZHNhLXNoYTItbmlzdHAyNTZAb3BlbnNzaC5jb20= user@host",
    "HostKeyAlgorithms {},ssh-ed25519",
    'algorithm = "{}"',
    "Use `{}`.",
    "We use {}. Then rotate.",
    "({}): accepted; really",
)
# Each of these differs from a public name, so it stays under suspicion.
_LOOKALIKES = (
    "sk-ecdsa-sha2-nistp256@example.org",
    "sk-ecdsa-sha2-nistp256@openssh.com-abc",
    "sk-ecdsa-sha2-nistp256@openssh.comabc",
    "sk-ecdsa-sha2-nistp256@openssh.com_abc",
    "sk-ecdsa-sha2-nistp256@openssh.com.evil",
    "sk-ecdsa-sha2-nistp256abcdef@openssh.com",
    "sk-ecdsa-sha2-nistp256-cert-v01abc@openssh.com",
    "sk-ssh-ed25519-cert-v01@openssh.com.evil",
    "sk-ssh-ed25519-cert-v02@openssh.com",
    "webauthn-sk-ecdsa-sha2-nistp256@openssh.com.evil",
)


@pytest.mark.parametrize("context", _CONTEXTS)
@pytest.mark.parametrize("name", _NAMES)
def test_public_algorithm_name_is_neither_redacted_nor_refused(name: str, context: str) -> None:
    redactor = SecretRedactor()
    text = context.format(name)

    assert redactor.redact_text(text) == text
    assert not redactor.contains_secret(text)
    assert not redactor.contains_write_secret(text)
    assert redactor.scan_text(text) == []


@pytest.mark.parametrize("text", _LOOKALIKES)
def test_lookalike_of_an_algorithm_name_stays_redacted_and_refused(text: str) -> None:
    redactor = SecretRedactor()

    assert REDACTED in redactor.redact_text(text)
    assert redactor.contains_secret(text)
    assert redactor.contains_write_secret(text)


def test_token_beside_an_algorithm_name_is_still_redacted() -> None:
    redactor = SecretRedactor()
    token = "sk-" + "a1B2" * 6

    result = redactor.redact_text(f"{_ALGORITHMS[0]} {token}")

    assert result == f"{_ALGORITHMS[0]} {REDACTED}"
