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
"""Informative series and name-cluster blocks of the organization plan."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import VaultConfig
from datacron.core.frontmatter import parse
from datacron.organization.planner import (
    NameClusterEntry,
    OrganizationConfigurationError,
    SeriesEntry,
    hash_organization_plan,
    normalize_accumulation_folder,
    organization_plan_mapping,
    plan_organization,
    plan_organization_snapshot,
    snapshot_note,
)
from datacron.organization.report import render_json, render_text

_FACTS = "_memory/facts"
_DECISIONS = "_memory/decisions"


def _config(*, with_policy: bool = False) -> VaultConfig:
    organization: dict[str, object] = {
        "scope": "_memory",
        "rules": [
            {"tag": "project/heimdall", "folder": "_memory/projects", "naming": "{slug}"},
            {"tag": "memory/fact", "folder": _FACTS, "naming": "{slug}"},
            {"tag": "memory/decision", "folder": _DECISIONS, "naming": "{slug}"},
        ],
    }
    if with_policy:
        organization["tags"] = {
            "placement_namespace": "memory",
            "subject_namespace": "project",
            "subjects": ["project/heimdall"],
            "allowed_namespaces": ["kind"],
        }
    return VaultConfig.model_validate({"organization": organization})


def _write(
    root: Path,
    folder: str,
    stem: str,
    tags: list[str] | None = None,
    **extra: object,
) -> None:
    path = root / folder / f"{stem}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    default_tag = "memory/decision" if folder == _DECISIONS else "memory/fact"
    metadata: dict[str, object] = {"title": stem, "tags": tags or [default_tag], **extra}
    rendered = yaml.safe_dump(metadata, sort_keys=False).strip()
    path.write_text(f"---\n{rendered}\n---\n\nbody\n", encoding="utf-8")


def _populate(root: Path) -> None:
    for stem in (
        "2026-11-12-epoxy-release-v2-32-0",
        "2026-11-23-epoxy-release-2-40-0",
        "epoxy-release-v2-50-0",
        "2026-12-05-epoxy-mechanics-round-2",
        "2026-12-07-media-harvest-v1.9.3-release",
        "media-harvest-v1.9.4-release",
    ):
        _write(root, _FACTS, stem)
    _write(root, _DECISIONS, "lonely-decision-7")


def _series(plan_series: tuple[SeriesEntry, ...] | None) -> list[tuple[str, str, int]]:
    assert plan_series is not None
    return [(item.folder, item.key, item.count) for item in plan_series]


def _clusters(
    plan_clusters: tuple[NameClusterEntry, ...] | None,
) -> list[tuple[str, str, int, str | None]]:
    assert plan_clusters is not None
    return [(item.folder, item.key, item.count, item.subject) for item in plan_clusters]


def test_blocks_are_absent_and_the_plan_hash_is_unchanged_without_the_options(
    tmp_path: Path,
) -> None:
    _populate(tmp_path)

    plan = plan_organization(tmp_path, _config())
    snapshots = [
        snapshot_note(
            path.relative_to(tmp_path).as_posix(),
            path.stat().st_size,
            *parse(path.read_text(encoding="utf-8")),
        )
        for path in sorted(tmp_path.rglob("*.md"))
    ]
    projected = plan_organization_snapshot(tmp_path, _config(), snapshots)

    assert plan.series is None
    assert plan.name_clusters is None
    mapping = organization_plan_mapping(plan)
    assert "series" not in mapping
    assert "name_clusters" not in mapping
    assert hash_organization_plan(plan) == hash_organization_plan(projected)
    assert projected.series is None
    assert projected.name_clusters is None


def test_requesting_the_blocks_changes_only_the_mapping_of_that_plan(tmp_path: Path) -> None:
    _populate(tmp_path)

    plain = plan_organization(tmp_path, _config())
    measured = plan_organization(tmp_path, _config(), series_min=2, cluster_min=2)

    assert hash_organization_plan(plain) != hash_organization_plan(measured)
    assert measured.deviations == plain.deviations
    assert measured.has_deviations is False


def test_series_are_counted_per_folder_and_sorted(tmp_path: Path) -> None:
    _populate(tmp_path)
    _write(tmp_path, _DECISIONS, "lonely-decision-8")

    plan = plan_organization(tmp_path, _config(), series_min=2)

    assert plan.series_min == 2
    assert plan.name_clusters is None
    assert _series(plan.series) == [
        (_DECISIONS, "lonely-decision", 2),
        (_FACTS, "epoxy-release", 3),
        (_FACTS, "media-harvest", 2),
    ]


def test_the_minimum_filters_small_groups(tmp_path: Path) -> None:
    _populate(tmp_path)

    plan = plan_organization(tmp_path, _config(), series_min=3, cluster_min=5)

    assert _series(plan.series) == [(_FACTS, "epoxy-release", 3)]
    assert _clusters(plan.name_clusters) == []


def test_name_clusters_group_by_the_longest_shared_leading_name(tmp_path: Path) -> None:
    _populate(tmp_path)

    plan = plan_organization(tmp_path, _config(), cluster_min=2)

    assert plan.series is None
    assert plan.cluster_min == 2
    assert _clusters(plan.name_clusters) == [
        (_FACTS, "epoxy", 4, None),
        (_FACTS, "media-harvest", 2, None),
    ]


def test_registered_subject_names_group_notes_and_carry_the_subject(tmp_path: Path) -> None:
    _write(tmp_path, _FACTS, "heimdall-audit-1")
    _write(tmp_path, _FACTS, "2026-11-02-heimdall-report")
    _write(tmp_path, _FACTS, "heimdall-other")
    _write(tmp_path, _FACTS, "unrelated-a")

    plan = plan_organization(tmp_path, _config(with_policy=True), cluster_min=2)

    assert _clusters(plan.name_clusters) == [(_FACTS, "heimdall", 3, "project/heimdall")]


def test_accumulation_folder_restricts_both_blocks_to_exact_parent_folders(
    tmp_path: Path,
) -> None:
    _populate(tmp_path)
    _write(tmp_path, _DECISIONS, "lonely-decision-8")
    _write(tmp_path, f"{_FACTS}/nested", "epoxy-release-v3-0-0")
    _write(tmp_path, f"{_FACTS}/nested", "epoxy-release-v3-1-0")

    everywhere = plan_organization(tmp_path, _config(), series_min=2, cluster_min=2)
    only_facts = plan_organization(
        tmp_path,
        _config(),
        series_min=2,
        cluster_min=2,
        accumulation_folders=[f"./{_FACTS}/"],
    )
    two_folders = plan_organization(
        tmp_path,
        _config(),
        series_min=2,
        accumulation_folders=[_DECISIONS, f"{_FACTS}/nested"],
    )

    assert (f"{_FACTS}/nested", "epoxy-release", 2) in _series(everywhere.series)
    assert _series(only_facts.series) == [
        (_FACTS, "epoxy-release", 3),
        (_FACTS, "media-harvest", 2),
    ]
    assert [item[0] for item in _clusters(only_facts.name_clusters)] == [_FACTS, _FACTS]
    assert _series(two_folders.series) == [
        (_DECISIONS, "lonely-decision", 2),
        (f"{_FACTS}/nested", "epoxy-release", 2),
    ]


def test_state_history_generated_and_skipped_notes_are_not_counted(tmp_path: Path) -> None:
    _write(tmp_path, _FACTS, "epoxy-release-v1")
    _write(tmp_path, _FACTS, "epoxy-release-v2")
    _write(tmp_path, _FACTS, "epoxy-release-v3", ["memory/fact", "kind/platform"])
    _write(tmp_path, _FACTS, "epoxy-release-history-v4")
    _write(tmp_path, _FACTS, "epoxy-release-v5", library_generated=True)
    (tmp_path / _FACTS / "epoxy-release-v6.md").write_text("---\n: : [\n---\n", encoding="utf-8")

    plan = plan_organization(tmp_path, _config(), series_min=2, cluster_min=2)

    assert plan.skipped
    assert _series(plan.series) == [(_FACTS, "epoxy-release", 2)]
    assert _clusters(plan.name_clusters) == [(_FACTS, "epoxy-release", 2, None)]


def test_library_generated_flag_is_read_but_never_part_of_the_mapping(tmp_path: Path) -> None:
    _write(tmp_path, _FACTS, "generated", library_generated=True)
    _write(tmp_path, _FACTS, "written", library_generated=False)
    path = tmp_path / _FACTS / "generated.md"
    other = tmp_path / _FACTS / "written.md"

    generated = snapshot_note(
        "_memory/facts/generated.md", 1, *parse(path.read_text(encoding="utf-8"))
    )
    written = snapshot_note(
        "_memory/facts/written.md", 1, *parse(other.read_text(encoding="utf-8"))
    )

    assert generated.library_generated is True
    assert written.library_generated is False
    truthy = snapshot_note("_memory/facts/x.md", 1, {"library_generated": "yes"}, "")
    assert truthy.library_generated is True
    mapping = organization_plan_mapping(plan_organization(tmp_path, _config(), series_min=2))
    assert "library_generated" not in mapping


def test_subject_tagged_notes_leave_the_cluster_block_but_stay_in_the_series_block(
    tmp_path: Path,
) -> None:
    _write(tmp_path, _FACTS, "heimdall-run-1", ["memory/fact", "project/heimdall"])
    _write(tmp_path, _FACTS, "heimdall-run-2", ["memory/fact", "project/heimdall"])
    _write(tmp_path, _FACTS, "other-run-1")
    _write(tmp_path, _FACTS, "other-run-2")

    with_policy = plan_organization(
        tmp_path, _config(with_policy=True), series_min=2, cluster_min=2
    )
    without_policy = plan_organization(tmp_path, _config(), series_min=2, cluster_min=2)

    assert _series(with_policy.series) == [
        (_FACTS, "heimdall-run", 2),
        (_FACTS, "other-run", 2),
    ]
    assert _clusters(with_policy.name_clusters) == [(_FACTS, "other-run", 2, None)]
    assert _clusters(without_policy.name_clusters) == [
        (_FACTS, "heimdall-run", 2, None),
        (_FACTS, "other-run", 2, None),
    ]


def test_vault_without_rules_answers_with_empty_blocks_only_when_requested(
    tmp_path: Path,
) -> None:
    _write(tmp_path, _FACTS, "epoxy-release-v1")

    requested = plan_organization(tmp_path, VaultConfig(), series_min=2)
    plain = plan_organization(tmp_path, VaultConfig())

    assert requested.series == ()
    assert requested.name_clusters is None
    assert plain.series is None


def test_json_and_text_rendering_of_the_blocks(tmp_path: Path) -> None:
    _populate(tmp_path)

    plan = plan_organization(tmp_path, _config(with_policy=True), series_min=3, cluster_min=4)
    payload = json.loads(render_json(plan))
    text = render_text(plan)

    assert payload["series"] == [{"folder": _FACTS, "key": "epoxy-release", "count": 3}]
    assert payload["name_clusters"] == [
        {"folder": _FACTS, "key": "epoxy", "count": 4, "subject": None}
    ]
    assert "Series (at least 3 notes): 1" in text
    assert f"  {_FACTS}: epoxy-release (3 notes)" in text
    assert "Name clusters (at least 4 notes): 1" in text
    assert f"  {_FACTS}: epoxy (4 notes)" in text


def test_text_names_the_subject_of_a_registered_cluster(tmp_path: Path) -> None:
    _write(tmp_path, _FACTS, "heimdall-a")
    _write(tmp_path, _FACTS, "heimdall-b")

    plan = plan_organization(tmp_path, _config(with_policy=True), cluster_min=2)

    assert f"  {_FACTS}: heimdall (2 notes, subject project/heimdall)" in render_text(plan)


def test_blocks_are_rendered_when_no_rules_are_declared(tmp_path: Path) -> None:
    plan = plan_organization(tmp_path, VaultConfig(), series_min=2, cluster_min=2)

    text = render_text(plan)

    assert "Series (at least 2 notes): 0" in text
    assert "Name clusters (at least 2 notes): 0" in text


def test_golden_mapping_without_the_new_options(tmp_path: Path) -> None:
    _write(tmp_path, _FACTS, "epoxy-release-v1")
    _write(tmp_path, _FACTS, "epoxy-release-v2")
    _write(tmp_path, _DECISIONS, "choice-1", ["memory/fact"])

    mapping = organization_plan_mapping(plan_organization(tmp_path, _config()))
    mapping.pop("vault_root")

    assert mapping == {
        "schema": "organization-plan-v2",
        "scope": "_memory",
        "scanned": 3,
        "governed": 3,
        "unmatched": 0,
        "counts": {
            "WRONG_FOLDER": 1,
            "NAMING": 0,
            "OVER_SIZE": 0,
            "UNGOVERNED": 0,
            "UNKNOWN_TAG": 0,
            "TAG_CARDINALITY": 0,
            "NO_STATE_NOTE": 0,
            "UNLINKED": 0,
            "UNBALANCED_FENCE": 0,
        },
        "deviations": [
            {
                "rel_path": "_memory/decisions/choice-1.md",
                "kind": "WRONG_FOLDER",
                "tag": "memory/fact",
                "detail": "in _memory/decisions",
                "expected": "_memory/facts",
            }
        ],
        "skipped": [],
    }


def test_folder_spellings_are_normalized() -> None:
    assert normalize_accumulation_folder(".") == ""
    assert normalize_accumulation_folder("./") == ""
    assert normalize_accumulation_folder("a//b") == "a/b"
    assert normalize_accumulation_folder("a/./b/") == "a/b"
    assert normalize_accumulation_folder(r".\a\b") == "a/b"


@pytest.mark.parametrize(
    "spelling",
    ["/abs", r"\abs", r"G:\vault\x", "G:/vault/x", "c:x", "a/../b", "..", "../a", "a/.."],
)
def test_unsafe_folder_spellings_are_refused(spelling: str) -> None:
    with pytest.raises(OrganizationConfigurationError):
        normalize_accumulation_folder(spelling)


def test_collapsed_folder_spellings_match(tmp_path: Path) -> None:
    _write(tmp_path, _FACTS, "epoxy-release-v1")
    _write(tmp_path, _FACTS, "epoxy-release-v2")

    collapsed = plan_organization(
        tmp_path, _config(), series_min=2, accumulation_folders=["_memory//./facts"]
    )

    assert _series(collapsed.series) == [(_FACTS, "epoxy-release", 2)]


def test_folder_case_follows_the_filesystem(tmp_path: Path) -> None:
    _write(tmp_path, _FACTS, "epoxy-release-v1")
    _write(tmp_path, _FACTS, "epoxy-release-v2")

    plan = plan_organization(
        tmp_path, _config(), series_min=2, accumulation_folders=["_memory/Facts"]
    )

    expected = [(_FACTS, "epoxy-release", 2)] if filesystem_folds_case(tmp_path) else []
    assert _series(plan.series) == expected


def test_dot_and_current_folder_name_the_vault_root() -> None:
    assert normalize_accumulation_folder(".") == ""
    assert normalize_accumulation_folder("./") == ""


@pytest.mark.parametrize("blank", ["", "   ", "\t"])
def test_blank_folder_is_refused(blank: str) -> None:
    with pytest.raises(OrganizationConfigurationError):
        normalize_accumulation_folder(blank)


def test_filesystem_probe_runs_only_when_folders_are_requested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []

    def probe(path: Path) -> bool:
        calls.append(path)
        return False

    monkeypatch.setattr("datacron.organization.planner.filesystem_folds_case", probe)
    _write(tmp_path, _FACTS, "epoxy-release-v1")

    plan_organization(tmp_path, _config())
    plan_organization(tmp_path, _config(), series_min=2)
    assert calls == []

    plan_organization(tmp_path, _config(), series_min=2, accumulation_folders=[_FACTS])
    assert len(calls) == 1
