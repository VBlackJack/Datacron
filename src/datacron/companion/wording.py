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
"""Words as a person reads and types them, shared by the pages of the panel.

Only author codes whose meaning is certain are named. Any other is shown as it is written.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from datacron.i18n import t

__all__ = ["ACTOR_CLIENT_NAMES", "ACTOR_WORD_KEYS", "actor_word", "folded_text"]

# Product names, as the programs write them in their MCP client information.
ACTOR_CLIENT_NAMES: Final[dict[str, str]] = {"claude-code": "Claude Code"}
# Exact codes written by Datacron itself, and the page key that says each one.
ACTOR_WORD_KEYS: Final[dict[str, str]] = {
    "datacron:memory_compaction": "inbox.actor_compaction",
    "mcp-client:unidentified": "inbox.actor_unidentified",
}
_CLIENT_ACTOR: Final[re.Pattern[str]] = re.compile(r"^mcp-client:([^/]+)(?:/.*)?$")


def folded_text(value: str) -> str:
    """Return the value without case nor accents, as a person types a filter."""
    split = unicodedata.normalize("NFKD", value)
    return "".join(char for char in split if not unicodedata.combining(char)).casefold()


def actor_word(actor: str, locale: str) -> str:
    """Return the name the page shows for ``actor``; the code itself when it is unknown."""
    key = ACTOR_WORD_KEYS.get(actor)
    if key is not None:
        return t(f"companion.{key}", locale=locale)
    match = _CLIENT_ACTOR.match(actor)
    return ACTOR_CLIENT_NAMES.get(match.group(1), actor) if match else actor
