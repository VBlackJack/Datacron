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
"""``migrate-memory`` copies and keeps the source: no text may say that it moves notes."""

from __future__ import annotations

import pytest

from datacron.i18n import t

# What each language must say, and the verb of a move it must not use.
_WORDS = {
    "en": ("copies the notes and keeps the originals", "move", "only copies notes out"),
    "fr": ("copie les notes et conserve les originaux", "déplac", "ne fait que copier"),
}


@pytest.mark.parametrize("locale", sorted(_WORDS))
def test_the_advice_to_migrate_says_that_the_notes_are_copied(locale: str) -> None:
    kept, moving, _ = _WORDS[locale]

    text = t("cli.setup.docs_memory_hidden", locale=locale, count=1, vault="v", memory_vault="m")

    assert kept in text
    assert moving not in text


@pytest.mark.parametrize("locale", sorted(_WORDS))
def test_the_single_vault_warning_does_not_say_that_migrating_moves_notes(locale: str) -> None:
    _, _, copies = _WORDS[locale]

    text = t("cli.setup.memory_vault_hidden", locale=locale, count=1, memory_vault="m")

    assert copies in text
    assert "moves notes" not in text
    assert "sortir les notes" not in text
