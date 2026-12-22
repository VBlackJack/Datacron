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
"""An update block is recognized whichever catalog language wrote it."""

from __future__ import annotations

from datetime import date

import pytest

from datacron.contradictions import (
    CandidateClass,
    _block_dates,
    _without_update_blocks,
    format_update_block,
)
from datacron.i18n import SUPPORTED_LOCALES


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
@pytest.mark.parametrize("classification", list(CandidateClass))
def test_a_block_of_any_locale_is_recognized(locale: str, classification: CandidateClass) -> None:
    block = format_update_block(
        classification,
        "The direction changed.",
        "_memory/source.md",
        today=date(2026, 7, 17),
        locale=locale,
    )

    assert _block_dates(block) == [date(2026, 7, 17)]
    assert _without_update_blocks(f"kept\n{block}") == "kept"
