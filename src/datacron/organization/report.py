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
"""Rendering of an organization plan.

Every operator-facing string in this feature lives here and nowhere else. The
JSON form is the contract other tools read; the text form is for the eye and is
rendered in the catalog locale the caller passes (English by default).
"""

from __future__ import annotations

import json
from typing import Final

from datacron.i18n import DEFAULT_LOCALE, t
from datacron.organization.planner import (
    DeviationKind,
    OrganizationPlan,
    organization_plan_mapping,
)

__all__ = [
    "render_json",
    "render_text",
]

_KIND_COLUMN_WIDTH: Final[int] = max(len(kind.value) for kind in DeviationKind)


def render_json(plan: OrganizationPlan) -> str:
    """Render a plan as deterministic JSON.

    The document is the same mapping the manifest binding hashes, so a CLI
    report and a bundle projection never disagree on shape.
    """
    return json.dumps(
        organization_plan_mapping(plan),
        indent=2,
        sort_keys=True,
        ensure_ascii=False,
    )


def _freshness_lines(plan: OrganizationPlan, locale: str) -> list[str]:
    """Render the informative freshness block, when the plan carries one."""
    if plan.freshness is None or plan.freshness_days is None:
        return []
    lines = [
        t(
            "cli.reorganize.report.freshness_heading",
            locale=locale,
            days=plan.freshness_days,
            count=len(plan.freshness),
        )
    ]
    for item in plan.freshness:
        age = (
            t("cli.reorganize.report.freshness_missing", locale=locale)
            if item.age_days is None
            else t("cli.reorganize.report.freshness_age", locale=locale, age=item.age_days)
        )
        lines.append(f"  {item.rel_path} ({item.tag}, {age})")
    return lines


def _type_freshness_lines(plan: OrganizationPlan, locale: str) -> list[str]:
    """Render the by-type freshness block, when the plan carries one."""
    if plan.type_freshness is None:
        return []
    lines = [
        t(
            "cli.reorganize.report.type_freshness_heading",
            locale=locale,
            count=len(plan.type_freshness),
        )
    ]
    for item in plan.type_freshness:
        detail = (
            t(
                "cli.reorganize.report.type_freshness_other",
                locale=locale,
                status=item.status,
                window=item.review_after_days,
            )
            if item.age_days is None
            else t(
                "cli.reorganize.report.type_freshness_stale",
                locale=locale,
                status=item.status,
                age=item.age_days,
                window=item.review_after_days,
            )
        )
        lines.append(f"  {item.rel_path} ({item.tag}, {detail})")
    return lines


def _series_lines(plan: OrganizationPlan, locale: str) -> list[str]:
    """Render the informative series block, when the plan carries one."""
    if plan.series is None or plan.series_min is None:
        return []
    lines = [
        t(
            "cli.reorganize.report.series_heading",
            locale=locale,
            minimum=plan.series_min,
            count=len(plan.series),
        )
    ]
    for item in plan.series:
        lines.append(
            "  "
            + t(
                "cli.reorganize.report.series_entry",
                locale=locale,
                folder=item.folder or t("cli.reorganize.report.root_folder", locale=locale),
                name=item.key,
                count=item.count,
            )
        )
    return lines


def _name_cluster_lines(plan: OrganizationPlan, locale: str) -> list[str]:
    """Render the informative name-cluster block, when the plan carries one."""
    if plan.name_clusters is None or plan.cluster_min is None:
        return []
    lines = [
        t(
            "cli.reorganize.report.cluster_heading",
            locale=locale,
            minimum=plan.cluster_min,
            count=len(plan.name_clusters),
        )
    ]
    for item in plan.name_clusters:
        lines.append(
            "  "
            + t(
                "cli.reorganize.report.cluster_entry"
                if item.subject is None
                else "cli.reorganize.report.cluster_entry_subject",
                locale=locale,
                folder=item.folder or t("cli.reorganize.report.root_folder", locale=locale),
                name=item.key,
                count=item.count,
                subject=item.subject,
            )
        )
    return lines


def render_text(plan: OrganizationPlan, *, locale: str = DEFAULT_LOCALE) -> str:
    """Render a plan as a compact operator-facing report in ``locale``."""
    if plan.scope is None:
        return "\n".join(
            [
                t("cli.reorganize.report.no_rules", locale=locale),
                *_freshness_lines(plan, locale),
                *_type_freshness_lines(plan, locale),
                *_series_lines(plan, locale),
                *_name_cluster_lines(plan, locale),
            ]
        )

    lines: list[str] = [
        t("cli.reorganize.report.heading", locale=locale, vault_root=plan.vault_root),
        "  "
        + t(
            "cli.reorganize.report.scanned",
            locale=locale,
            scanned=plan.scanned,
            governed=plan.governed,
            unmatched=plan.unmatched,
        ),
    ]
    counts = plan.counts_by_kind()
    for kind in DeviationKind:
        lines.append(f"  {kind.value:<{_KIND_COLUMN_WIDTH}} {counts[kind.value]}")
    if plan.skipped:
        skipped_label = t("cli.reorganize.report.skipped", locale=locale)
        lines.append(f"  {skipped_label:<{_KIND_COLUMN_WIDTH}} {len(plan.skipped)}")
    lines.extend(_freshness_lines(plan, locale))
    lines.extend(_type_freshness_lines(plan, locale))
    lines.extend(_series_lines(plan, locale))
    lines.extend(_name_cluster_lines(plan, locale))

    if not plan.deviations:
        lines.append(t("cli.reorganize.report.clean", locale=locale))
        return "\n".join(lines)

    lines.append("")
    for item in plan.deviations:
        target = f" -> {item.expected}" if item.expected is not None else ""
        lines.append(
            f"  {item.kind.value:<{_KIND_COLUMN_WIDTH}} {item.rel_path} ({item.detail}){target}"
        )
    return "\n".join(lines)
