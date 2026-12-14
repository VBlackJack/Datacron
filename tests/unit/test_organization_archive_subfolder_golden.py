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
"""Back-compat golden hashes: a vault without ``archive_subfolder`` plans as before.

The digests below were computed at the commit that precedes the feature. They
freeze the whole plan mapping (deviations, counts, skipped) of fixture vaults that
hold archived notes flat, in ``<folder>/archive/2026``, in other folders, plus
non-archived notes inside an archive folder, so that any behaviour change of the
planner for a configuration that does not declare the key is caught.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final

import pytest
import yaml

from datacron.core.config import (
    OrganizationConfig,
    OrganizationRule,
    OrganizationSubject,
    OrganizationTagPolicy,
    Settings,
    VaultConfig,
)
from datacron.organization.planner import organization_plan_mapping, plan_organization

_ROOT_PLACEHOLDER: Final[str] = "<vault-root>"
_TODAY: Final[date] = date(2026, 12, 14)


@dataclass(frozen=True, slots=True)
class _Spec:
    rel_path: str
    tags: tuple[str, ...]
    created: str | None = "2026-03-01"
    archived: bool = False
    status: str | None = None
    body: str = "content\n"


def _write(root: Path, spec: _Spec) -> None:
    path = root / spec.rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata: dict[str, object] = {"title": path.stem, "tags": list(spec.tags)}
    if spec.created is not None:
        metadata["created"] = spec.created
    if spec.archived:
        metadata["archived"] = True
    if spec.status is not None:
        metadata["status"] = spec.status
    header = yaml.safe_dump(metadata, sort_keys=False).strip()
    path.write_text(f"---\n{header}\n---\n\n{spec.body}", encoding="utf-8")


def _digest(root: Path, config: VaultConfig) -> str:
    settings = Settings(vault_root=root, read_paths=[root], write_paths=[root])
    plan = plan_organization(root, config, settings=settings, today=_TODAY)
    mapping = organization_plan_mapping(plan)
    mapping["vault_root"] = _ROOT_PLACEHOLDER
    payload = json.dumps(mapping, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(payload).hexdigest()


_FACT: Final[tuple[str, ...]] = ("memory/fact",)
_DECISION: Final[tuple[str, ...]] = ("memory/decision",)
_ALPHA: Final[tuple[str, ...]] = ("project/alpha", "memory/fact")

_FLAT_AND_ARCHIVE: Final[tuple[_Spec, ...]] = (
    _Spec("memory/facts/2026-03-01-live.md", _FACT),
    _Spec("memory/facts/2026-03-02-flat-archived.md", _FACT, archived=True),
    _Spec("memory/facts/archive/2026/2026-02-01-in-archive.md", _FACT, archived=True),
    _Spec("memory/facts/archive/2026/2026-02-02-live-in-archive.md", _FACT),
    _Spec(
        "memory/facts/archive/2025/2025-02-02-old-year.md",
        _FACT,
        created="2025-02-02",
        archived=True,
    ),
    _Spec("memory/facts/2026-03-03-historical.md", _FACT, status="historical"),
    _Spec("memory/decisions/archive/2026/decided.md", _DECISION, status="superseded"),
    _Spec("memory/decisions/decided-flat.md", _DECISION, status="archived"),
    _Spec("memory/misc/2026-01-01-elsewhere-archived.md", _FACT, archived=True),
    _Spec("memory/misc/2026-01-02-elsewhere-live.md", _FACT),
    _Spec("memory/facts/archive/2026/no-date-archived.md", _FACT, created=None, archived=True),
    _Spec("memory/facts/archive/2026/tagged.md", ("memory/fact", "meta/archive")),
)

_SUBJECT_NOTES: Final[tuple[_Spec, ...]] = (
    _Spec("memory/projects/alpha/2026-04-01-one.md", _ALPHA),
    _Spec("memory/projects/alpha/2026-04-02-two.md", _ALPHA, archived=True),
    _Spec("memory/projects/alpha/archive/2026/2026-01-05-three.md", _ALPHA, archived=True),
    _Spec("memory/projects/alpha/archive/2026/2026-01-06-four.md", _ALPHA),
    _Spec("memory/projects/beta/2026-04-03-five.md", ("project/beta", "memory/fact")),
    _Spec(
        "memory/projects/beta/2026-04-04-six.md",
        ("project/beta", "memory/fact", "kind/state"),
        body="[[2026-04-03-five]]\n",
    ),
    _Spec(
        "memory/projects/beta/archive/2026/2026-01-07-seven.md",
        ("project/beta", "memory/fact"),
        archived=True,
    ),
)


def _plain_config() -> VaultConfig:
    return VaultConfig(
        organization=OrganizationConfig(
            scope="memory",
            rules=(
                OrganizationRule(tag="memory/fact", folder="memory/facts", naming="{date}-{slug}"),
                OrganizationRule(tag="memory/decision", folder="memory/decisions", naming="{slug}"),
            ),
        )
    )


def _subject_config() -> VaultConfig:
    return VaultConfig(
        organization=OrganizationConfig(
            scope="memory",
            rules=(
                OrganizationRule(
                    tag="project/alpha", folder="memory/projects/alpha", naming="{date}-{slug}"
                ),
                OrganizationRule(
                    tag="project/beta", folder="memory/projects/beta", naming="{date}-{slug}"
                ),
                OrganizationRule(tag="memory/fact", folder="memory/facts", naming="{date}-{slug}"),
                OrganizationRule(tag="memory/decision", folder="memory/decisions", naming="{slug}"),
            ),
            tags=OrganizationTagPolicy(
                placement_namespace="memory",
                subject_namespace="project",
                subjects=(
                    OrganizationSubject(tag="project/alpha"),
                    OrganizationSubject(tag="project/beta"),
                ),
                allowed_namespaces=("meta", "kind"),
            ),
            state_note_min_notes=2,
            linking_since=date(2026, 1, 1),
        )
    )


_GOLDEN_FLAT_AND_ARCHIVE: Final[str] = (
    "fd8cb6142ea6d641626a06011d26c776b79990d5e399b069f651d5a0c5730ae4"
)
_GOLDEN_SUBJECTS: Final[str] = "232ede55332044bd5f4d4383bc04e99844668ef4941d01d53e7aafc80b5424e3"
_GOLDEN_COMBINED: Final[str] = "80f88359d638ffc75d83fe8ac63dc498861ae42665c2e03aa7ad78e01995ec67"
_GOLDEN_EMPTY_SCOPE: Final[str] = "9ff5d248acf78ad3fc91f7336b3d06ea2420c29b05488bb959c24ab4e9186c87"


@pytest.mark.parametrize(
    ("name", "specs", "config_factory", "expected"),
    [
        ("flat-and-archive", _FLAT_AND_ARCHIVE, _plain_config, _GOLDEN_FLAT_AND_ARCHIVE),
        ("subjects", _SUBJECT_NOTES, _subject_config, _GOLDEN_SUBJECTS),
        (
            "combined",
            _FLAT_AND_ARCHIVE + _SUBJECT_NOTES,
            _subject_config,
            _GOLDEN_COMBINED,
        ),
        (
            "empty-scope",
            (_Spec("memory/facts/2026-03-01-only.md", _FACT),),
            _plain_config,
            _GOLDEN_EMPTY_SCOPE,
        ),
    ],
    ids=lambda value: value if isinstance(value, str) and len(value) < 20 else "",
)
def test_plan_without_archive_subfolder_matches_the_frozen_golden_hash(
    tmp_path: Path,
    name: str,
    specs: tuple[_Spec, ...],
    config_factory: object,
    expected: str,
) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    for spec in specs:
        _write(root, spec)
    assert callable(config_factory)
    digest = _digest(root, config_factory())

    assert digest == expected, f"{name}: {digest}"
