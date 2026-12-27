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
"""A secret cut by a fragment edge withholds the fragment, however often it repeats."""

from __future__ import annotations

import base64
import secrets

import pytest

from datacron.core.security import REDACTED, SecretRedactor

_BODY_LINES = 8
_BYTES_PER_LINE = 48


def _invented_key() -> list[str]:
    body = [
        base64.b64encode(secrets.token_bytes(_BYTES_PER_LINE)).decode("ascii")
        for _ in range(_BODY_LINES)
    ]
    label = " ".join(("RSA", "PRIVATE", "KEY"))
    return [f"-----BEGIN {label}-----", *body, f"-----END {label}-----"]


@pytest.mark.parametrize("cut", ["start", "end"])
def test_a_cut_copy_withholds_the_fragment_that_also_holds_the_key_whole(cut: str) -> None:
    key = _invented_key()
    lines = [*key, "between the two hosts", *key]
    source = "".join(f"{line}\n" for line in lines)
    half = len(key) // 2
    # One copy is cut in two by the edge, the other lies whole inside the fragment.
    first, last = (half + 1, len(lines)) if cut == "start" else (1, len(lines) - half)
    value = "".join(f"{line}\n" for line in lines[first - 1 : last])

    assert SecretRedactor().redact_fragment(value, source, first, last) == REDACTED
