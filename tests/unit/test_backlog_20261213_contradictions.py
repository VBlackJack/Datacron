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
"""The subsection refusal of the contradiction scan is localized, not hardcoded."""

from __future__ import annotations

from datacron.i18n import t

_KEY = "contradiction.manual_action.target_has_subsections"


def test_subsection_refusal_renders_in_both_locales() -> None:
    english = t(_KEY, locale="en")
    french = t(_KEY, locale="fr")
    assert english == (
        "Target section contains subsections that patch_note_section cannot replace; "
        "edit a subsection manually."
    )
    assert french.startswith("La section cible contient des sous-sections")
    assert french != english
    assert t(_KEY) == english


def test_subsection_refusal_key_exists_in_every_locale() -> None:
    from datacron.i18n import load_locale

    assert load_locale("en")["contradiction"]["manual_action"].keys() == (
        load_locale("fr")["contradiction"]["manual_action"].keys()
    )
