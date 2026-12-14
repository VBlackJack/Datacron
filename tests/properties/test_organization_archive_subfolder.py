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
"""Property proof for the archive subfolder placement of the organization planner."""

from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from datacron.core.config import (
    OrganizationConfig,
    OrganizationRule,
    OrganizationSubject,
    OrganizationTagPolicy,
    Settings,
    VaultConfig,
)
from datacron.organization.planner import DeviationKind, OrganizationPlan, plan_organization

pytestmark = pytest.mark.invariants

_RULE_FOLDERS: Final[dict[str, str]] = {
    "memory/fact": "memory/facts",
    "memory/decision": "memory/decisions",
}
_LOCATIONS: Final[tuple[str, ...]] = ("flat", "right", "wrong-year", "other")
_WRONG_YEAR: Final[int] = 2001
_OTHER_FOLDER: Final[str] = "memory/misc"
_NoteCase = tuple[str, bool, int | None, str]
_NOTE_CASE = st.tuples(
    st.sampled_from(sorted(_RULE_FOLDERS)),
    st.booleans(),
    st.sampled_from((2024, 2025, 2026, None)),
    st.sampled_from(_LOCATIONS),
)


def _config(archive_subfolder: str | None) -> VaultConfig:
    return VaultConfig(
        organization=OrganizationConfig(
            scope="memory",
            rules=(
                OrganizationRule(tag="memory/fact", folder="memory/facts", naming="{slug}"),
                OrganizationRule(tag="memory/decision", folder="memory/decisions", naming="{slug}"),
            ),
            archive_subfolder=archive_subfolder,
        )
    )


def _subject_config() -> VaultConfig:
    return VaultConfig(
        organization=OrganizationConfig(
            scope="memory",
            rules=(
                OrganizationRule(
                    tag="project/alpha", folder="memory/alpha", naming="{date}-{slug}"
                ),
                OrganizationRule(tag="memory/fact", folder="memory/facts", naming="{date}-{slug}"),
            ),
            tags=OrganizationTagPolicy(
                placement_namespace="memory",
                subject_namespace="project",
                subjects=(OrganizationSubject(tag="project/alpha"),),
                allowed_namespaces=("kind",),
            ),
            state_note_min_notes=2,
            linking_since=date(2026, 1, 1),
            archive_subfolder="archive/{year}",
        )
    )


def _write_note(
    root: Path, rel_path: str, tags: list[str], *, created_year: int | None, archived: bool
) -> None:
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata: dict[str, object] = {"title": path.stem, "tags": tags}
    if created_year is not None:
        metadata["created"] = f"{created_year}-03-01"
    if archived:
        metadata["archived"] = True
    header = yaml.safe_dump(metadata, sort_keys=False).strip()
    path.write_text(f"---\n{header}\n---\n\ncontent\n", encoding="utf-8")


def _plan(root: Path, config: VaultConfig) -> OrganizationPlan:
    plan_settings = Settings(vault_root=root, read_paths=[root], write_paths=[root])
    return plan_organization(root, config, settings=plan_settings, today=date(2026, 12, 14))


def _location_folder(rule_folder: str, location: str, created_year: int | None) -> str:
    if location == "flat":
        return rule_folder
    if location == "right":
        return f"{rule_folder}/archive/{created_year if created_year is not None else 2026}"
    if location == "wrong-year":
        return f"{rule_folder}/archive/{_WRONG_YEAR}"
    return _OTHER_FOLDER


def _oracle(rule_folder: str, archived: bool, created_year: int | None, folder: str) -> str | None:
    """Return the expected folder when the note is misplaced, else ``None``."""
    if folder == rule_folder:
        return None
    if archived and created_year is not None:
        target = f"{rule_folder}/archive/{created_year}"
        return None if folder == target else target
    return rule_folder


@settings(max_examples=40, deadline=None)
@given(cases=st.lists(_NOTE_CASE, min_size=1, max_size=14))
def test_planner_verdict_matches_a_simple_oracle(cases: list[_NoteCase]) -> None:
    with TemporaryDirectory(prefix="datacron-archive-property-") as temporary:
        root = Path(temporary).resolve()
        expected: dict[str, str] = {}
        for index, (tag, archived, created_year, location) in enumerate(cases):
            rule_folder = _RULE_FOLDERS[tag]
            folder = _location_folder(rule_folder, location, created_year)
            rel_path = f"{folder}/note-{index}.md"
            _write_note(root, rel_path, [tag], created_year=created_year, archived=archived)
            verdict = _oracle(rule_folder, archived, created_year, folder)
            if verdict is not None:
                expected[rel_path] = verdict

        plan = _plan(root, _config("archive/{year}"))

        actual = {
            item.rel_path: item.expected or ""
            for item in plan.deviations
            if item.kind is DeviationKind.WRONG_FOLDER
        }
        assert actual == expected


@settings(max_examples=25, deadline=None)
@given(cases=st.lists(_NOTE_CASE, min_size=1, max_size=14))
def test_key_absent_matches_the_flat_only_rule(cases: list[_NoteCase]) -> None:
    with TemporaryDirectory(prefix="datacron-archive-property-") as temporary:
        root = Path(temporary).resolve()
        expected: set[str] = set()
        for index, (tag, archived, created_year, location) in enumerate(cases):
            rule_folder = _RULE_FOLDERS[tag]
            folder = _location_folder(rule_folder, location, created_year)
            rel_path = f"{folder}/note-{index}.md"
            _write_note(root, rel_path, [tag], created_year=created_year, archived=archived)
            if folder != rule_folder:
                expected.add(rel_path)

        plan = _plan(root, _config(None))

        assert {
            item.rel_path for item in plan.deviations if item.kind is DeviationKind.WRONG_FOLDER
        } == expected


_SubjectCase = tuple[str, bool, int | None]
_SUBJECT_CASE = st.tuples(
    st.sampled_from(("subject", "fact")),
    st.booleans(),
    st.sampled_from((2025, 2026, None)),
)


@settings(max_examples=30, deadline=None)
@given(cases=st.lists(_SUBJECT_CASE, min_size=1, max_size=12), state=st.booleans())
def test_moving_archived_notes_to_their_archive_folder_keeps_every_measurement(
    cases: list[_SubjectCase], state: bool
) -> None:
    with TemporaryDirectory(prefix="datacron-archive-property-") as temporary:
        base = Path(temporary).resolve()
        counters: list[Counter[tuple[str, str]]] = []
        for variant in ("flat", "archived"):
            root = base / variant
            root.mkdir()
            if state:
                _write_note(
                    root,
                    "memory/alpha/2026-04-01-state.md",
                    ["project/alpha", "memory/fact", "kind/state"],
                    created_year=2026,
                    archived=False,
                )
            for index, (kind, archived, created_year) in enumerate(cases):
                tags = ["project/alpha", "memory/fact"] if kind == "subject" else ["memory/fact"]
                rule_folder = "memory/alpha" if kind == "subject" else "memory/facts"
                move = variant == "archived" and archived and created_year is not None
                folder = f"{rule_folder}/archive/{created_year}" if move else rule_folder
                _write_note(
                    root,
                    f"{folder}/2026-04-02-note-{index}.md",
                    tags,
                    created_year=created_year,
                    archived=archived,
                )
            plan = _plan(root, _subject_config())
            counters.append(Counter((str(item.kind), item.tag) for item in plan.deviations))

        assert counters[0] == counters[1]
