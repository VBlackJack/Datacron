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
"""Every addressability refusal of the contradiction scan comes from the catalog."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from datacron import contradictions
from datacron.contradictions import (
    Candidate,
    CandidateClass,
    SectionAssertion,
    _resolve_addressability,
)
from datacron.i18n import SUPPORTED_LOCALES, t

_PREFIX = "contradiction.manual_action."
_ENGLISH = {
    "index_authority_unavailable": "Indexed note authority is unavailable; rerun scan.",
    "note_unreadable": "A candidate note is unreadable; inspect manually.",
    "index_stale": "The index is stale; rerun scan before proposing.",
    "content_redacted": "Sensitive content was redacted; review this candidate manually.",
    "target_heading_unaddressable": (
        "Target heading is missing or ambiguous for patch_note_section; edit manually."
    ),
    "indexed_heading_mismatch": "Indexed heading no longer matches the note.",
}
_TITLE = "Status"


def _section(rel_path: str) -> SectionAssertion:
    return SectionAssertion(
        note_id=rel_path,
        note_rel_path=rel_path,
        header_path=_TITLE,
        section_title=_TITLE,
        chunk_id=rel_path,
        line_start=1,
        line_end=2,
        content="body",
    )


def _resolve(
    monkeypatch: pytest.MonkeyPatch,
    *,
    indexed: bool = True,
    unreadable: bool = False,
    note_hash: str = "hash",
    redacted: bool = False,
    selector: tuple[str, int] | None = (_TITLE, 2),
    content: str = "## Status\n\nbody\n",
) -> str | None:
    async def cached_note(*_args: Any) -> Any:
        if unreadable:
            raise OSError("unreadable")
        return SimpleNamespace(content=content, content_hash=note_hash)

    monkeypatch.setattr(contradictions, "_cached_note", cached_note)
    monkeypatch.setattr(contradictions, "_contains_redacted_material", lambda *_: redacted)
    monkeypatch.setattr(
        contradictions, "_guard_cross_project_contradiction", lambda candidate, *_: candidate
    )
    monkeypatch.setattr(contradictions, "_addressable_selector", lambda *_: selector)
    candidate = Candidate(
        target=_section("target.md"),
        source=_section("source.md"),
        score=1.0,
        classification=CandidateClass.REFINEMENT,
        rationale="rationale",
    )
    notes = {name: (name, "hash") for name in ("target.md", "source.md")} if indexed else {}
    app: Any = SimpleNamespace()
    return asyncio.run(_resolve_addressability(app, candidate, notes, {})).manual_action


@pytest.mark.parametrize(
    ("key", "case"),
    [
        ("index_authority_unavailable", {"indexed": False}),
        ("note_unreadable", {"unreadable": True}),
        ("index_stale", {"note_hash": "other"}),
        ("content_redacted", {"redacted": True}),
        ("target_heading_unaddressable", {"selector": None}),
        ("target_heading_unaddressable", {"content": "no heading\n"}),
        ("indexed_heading_mismatch", {"selector": ("Other", 2)}),
    ],
)
def test_refusal_carries_its_catalog_text(
    monkeypatch: pytest.MonkeyPatch, key: str, case: dict[str, Any]
) -> None:
    assert _resolve(monkeypatch, **case) == t(_PREFIX + key)


@pytest.mark.parametrize("key", sorted(_ENGLISH))
def test_key_is_translated_in_every_language(key: str) -> None:
    texts = {locale: t(_PREFIX + key, locale=locale) for locale in SUPPORTED_LOCALES}
    assert texts["en"] == _ENGLISH[key]
    assert texts["fr"] != texts["en"]


def test_no_literal_manual_action_text_remains() -> None:
    source = Path(contradictions.__file__).read_text(encoding="utf-8")
    assert 'manual_action="' not in source
    assert "manual_action=(" not in source
