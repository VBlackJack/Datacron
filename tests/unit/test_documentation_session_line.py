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

"""The line a person copies into Claude Desktop is the one the product defines.

The installer runs setup hidden, so these pages are the only place where a person
who installed that way can read the line. A copy that drifts from the constant
would give their assistant instructions the server no longer expects.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from datacron.core.memory_protocol import SESSION_START_INSTRUCTION

_ROOT = Path(__file__).resolve().parents[2]
_PAGES = (
    "README.md",
    "README.fr.md",
    "docs/en/installation-windows.md",
    "docs/fr/installation-windows.md",
)
_TEXT_BLOCK = re.compile(r"^([ \t]*)```text\n(.*?)\n\1```$", re.MULTILINE | re.DOTALL)


@pytest.mark.parametrize("page", _PAGES)
def test_the_page_gives_the_session_start_line_in_a_block_to_copy(page: str) -> None:
    text = (_ROOT / page).read_text(encoding="utf-8")
    blocks = [match.group(2).strip() for match in _TEXT_BLOCK.finditer(text)]
    assert SESSION_START_INSTRUCTION in blocks
