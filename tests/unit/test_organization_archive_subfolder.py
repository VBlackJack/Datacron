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
"""The opt-in ``organization.archive_subfolder`` key: config, planner, manifest, CLI."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Final

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from datacron.cli import app
from datacron.core.archive_pattern import (
    RESERVED_WINDOWS_NAMES,
    SAMPLE_YEAR,
    render_archive_subfolder,
)
from datacron.core.config import (
    _VISIBLE_SKIPPED_FOLDERS,
    OrganizationConfig,
    OrganizationRule,
    OrganizationSubject,
    OrganizationTagPolicy,
    Settings,
    VaultConfig,
    reset_settings_cache,
)
from datacron.core.frontmatter import parse
from datacron.core.manifest_types import validate_organization_directory_rel_path
from datacron.core.paths import WINDOWS_RESERVED_NAMES, sidecar_index_db
from datacron.core.scope import SingleTenantVaultScope
from datacron.core.vault import SKIPPED_FOLDERS
from datacron.mcp.server import build_app
from datacron.mcp.tools.organization import _apply_organization_manifest_impl
from datacron.organization.manifest import (
    OrganizationManifestError,
    load_organization_bundle,
    parse_organization_config_document,
    sha256_bytes,
    validate_organization_bundle,
)
from datacron.organization.planner import (
    Deviation,
    DeviationKind,
    OrganizationPlan,
    hash_organization_plan,
    plan_organization,
    plan_organization_snapshot,
    snapshot_note,
)

_PATTERN: Final[str] = "archive/{year}"
_FACTS: Final[str] = "memory/facts"
_FACT_TAG: Final[tuple[str, ...]] = ("memory/fact",)
_RUNNER = CliRunner()


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    reset_settings_cache()
    yield
    reset_settings_cache()


def _write(
    root: Path,
    rel_path: str,
    *,
    tags: tuple[str, ...] = _FACT_TAG,
    created: str | None = "2026-03-01",
    updated: str | None = None,
    archived: bool = False,
    status: str | None = None,
    body: str = "content\n",
) -> None:
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata: dict[str, object] = {"title": path.stem, "tags": list(tags)}
    if created is not None:
        metadata["created"] = created
    if updated is not None:
        metadata["updated"] = updated
    if archived:
        metadata["archived"] = True
    if status is not None:
        metadata["status"] = status
    header = yaml.safe_dump(metadata, sort_keys=False).strip()
    path.write_text(f"---\n{header}\n---\n\n{body}", encoding="utf-8")


def _organization(archive_subfolder: str | None = _PATTERN) -> OrganizationConfig:
    return OrganizationConfig(
        scope="memory",
        rules=(OrganizationRule(tag="memory/fact", folder=_FACTS, naming="{slug}"),),
        archive_subfolder=archive_subfolder,
    )


def _config(archive_subfolder: str | None = _PATTERN) -> VaultConfig:
    return VaultConfig(organization=_organization(archive_subfolder))


def _plan(root: Path, config: VaultConfig) -> OrganizationPlan:
    settings = Settings(vault_root=root, read_paths=[root], write_paths=[root])
    return plan_organization(root, config, settings=settings, today=date(2026, 12, 14))


def _wrong(plan: OrganizationPlan) -> dict[str, Deviation]:
    return {
        item.rel_path: item for item in plan.deviations if item.kind is DeviationKind.WRONG_FOLDER
    }


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    return root


# --------------------------------------------------------------------------- config


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("archive/{year}", "archive/{year}"),
        ("  archive\\{year}/ ", "archive/{year}"),
        ("archive/{year}/", "archive/{year}"),
        ("archive-{year}", "archive-{year}"),
        ("archive", "archive"),
        ("old/{year}/done", "old/{year}/done"),
    ],
)
def test_archive_subfolder_accepted_forms(raw: str, normalized: str) -> None:
    config = OrganizationConfig(archive_subfolder=raw)

    assert config.archive_subfolder == normalized


def test_archive_subfolder_defaults_to_none() -> None:
    assert OrganizationConfig().archive_subfolder is None
    assert OrganizationConfig(archive_subfolder=None).archive_subfolder is None


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "archive/{month}",
        "archive/{year",
        "archive/year}",
        "archive/{{year}}",
        "archive/{}",
        "/archive/{year}",
        "../archive",
        "archive/../x",
        "archive/./x",
        "archive//x",
        "archive:2026",
        "archive/.hidden",
        ".archive/{year}",
        "con/{year}",
        "archive/nul",
        "archive./{year}",
        "archive /{year}",
        "archive/a?b",
        "archive/a\tb",
    ],
)
def test_archive_subfolder_refused_forms(raw: str) -> None:
    with pytest.raises(ValidationError):
        OrganizationConfig(archive_subfolder=raw)


def test_archive_subfolder_must_be_a_string() -> None:
    with pytest.raises(ValidationError):
        OrganizationConfig.model_validate({"archive_subfolder": 2026})


def test_archive_subfolder_naming_an_excluded_folder_is_refused_case_insensitively() -> None:
    with pytest.raises(ValidationError, match="excluded"):
        VaultConfig(organization=OrganizationConfig(archive_subfolder="_Archive/{year}"))
    with pytest.raises(ValidationError, match="excluded"):
        VaultConfig.model_validate(
            {
                "excluded_folders": ["_scratch"],
                "organization": {"archive_subfolder": "Deep/_SCRATCH"},
            }
        )
    with pytest.raises(ValidationError, match="excluded"):
        VaultConfig(organization=OrganizationConfig(archive_subfolder="node_modules"))


def test_archive_subfolder_with_the_default_name_without_underscore_is_accepted() -> None:
    assert _config("archive/{year}").organization is not None


def test_archive_year_segment_matching_a_four_digit_excluded_entry_is_refused() -> None:
    with pytest.raises(ValidationError, match="excluded"):
        VaultConfig.model_validate(
            {"excluded_folders": ["2026"], "organization": {"archive_subfolder": _PATTERN}}
        )
    with pytest.raises(ValidationError, match="excluded"):
        VaultConfig.model_validate(
            {
                "excluded_folders": ["Archive-2026"],
                "organization": {"archive_subfolder": "archive-{year}"},
            }
        )
    accepted = VaultConfig.model_validate(
        {"excluded_folders": ["20260"], "organization": {"archive_subfolder": _PATTERN}}
    )
    assert accepted.organization is not None


def test_mirrored_constants_stay_in_step_with_their_sources() -> None:
    assert RESERVED_WINDOWS_NAMES == WINDOWS_RESERVED_NAMES
    assert {name for name in SKIPPED_FOLDERS if not name.startswith(".")} == (
        _VISIBLE_SKIPPED_FOLDERS
    )


def test_raw_config_document_validates_the_pattern_like_a_path() -> None:
    document = (
        "organization:\n  scope: memory\n  archive_subfolder: 'archive/{year}'\n"
        "  rules:\n    - tag: memory/fact\n      folder: memory/facts\n      naming: '{slug}'\n"
    )
    raw, config = parse_organization_config_document(document, label="test VAULT.yaml")

    assert config.organization is not None
    assert config.organization.archive_subfolder == _PATTERN
    assert raw["organization"] is not None
    for bad in ("archive/{month}", "../x", "con/{year}"):
        with pytest.raises(OrganizationManifestError) as error:
            parse_organization_config_document(
                document.replace("archive/{year}", bad), label="test VAULT.yaml"
            )
        assert error.value.code == "config_payload_invalid"


# -------------------------------------------------------------------------- planner


def test_archived_note_flat_or_in_its_archive_folder_is_in_place(vault: Path) -> None:
    _write(vault, f"{_FACTS}/flat.md", archived=True)
    _write(vault, f"{_FACTS}/archive/2026/dated.md", archived=True)

    plan = _plan(vault, _config())

    assert plan.governed == 2
    assert plan.deviations == ()


def test_non_archived_note_in_the_archive_folder_is_wrong_folder(vault: Path) -> None:
    _write(vault, f"{_FACTS}/archive/2026/live.md")

    plan = _plan(vault, _config())

    item = _wrong(plan)[f"{_FACTS}/archive/2026/live.md"]
    assert item.expected == _FACTS
    assert item.detail == f"in {_FACTS}/archive/2026"


def test_without_the_key_an_archived_note_in_the_archive_folder_stays_wrong(vault: Path) -> None:
    _write(vault, f"{_FACTS}/archive/2026/dated.md", archived=True)

    plan = _plan(vault, _config(None))

    item = _wrong(plan)[f"{_FACTS}/archive/2026/dated.md"]
    assert item.expected == _FACTS
    assert item.detail == f"in {_FACTS}/archive/2026"


def test_archived_note_in_the_wrong_year_folder_expects_the_right_one(vault: Path) -> None:
    _write(vault, f"{_FACTS}/archive/2025/late.md", archived=True, created="2026-01-15")

    item = _wrong(_plan(vault, _config()))[f"{_FACTS}/archive/2025/late.md"]

    assert item.expected == f"{_FACTS}/archive/2026"


def test_archived_note_in_a_deeper_folder_expects_the_year_folder(vault: Path) -> None:
    _write(vault, f"{_FACTS}/archive/2026/deeper/x.md", archived=True)

    item = _wrong(_plan(vault, _config()))[f"{_FACTS}/archive/2026/deeper/x.md"]

    assert item.expected == f"{_FACTS}/archive/2026"


def test_archived_note_in_another_folder_expects_the_archive_folder(vault: Path) -> None:
    _write(vault, "memory/misc/x.md", archived=True)

    item = _wrong(_plan(vault, _config()))["memory/misc/x.md"]

    assert item.expected == f"{_FACTS}/archive/2026"
    assert item.detail == "in memory/misc"


def test_missing_created_has_no_archive_location(vault: Path) -> None:
    _write(vault, f"{_FACTS}/flat.md", archived=True, created=None, updated="2026-05-01")
    _write(vault, f"{_FACTS}/archive/2026/x.md", archived=True, created=None, updated="2026-05-01")
    _write(vault, f"{_FACTS}/archive/2026/bad.md", archived=True, created="not-a-date")

    wrong = _wrong(_plan(vault, _config()))

    assert f"{_FACTS}/flat.md" not in wrong
    for name in ("x", "bad"):
        item = wrong[f"{_FACTS}/archive/2026/{name}.md"]
        assert item.expected == _FACTS
        assert item.detail == f"in {_FACTS}/archive/2026 (archived, no created date)"


def test_year_comes_from_created_only(vault: Path) -> None:
    _write(
        vault,
        f"{_FACTS}/archive/2024/x.md",
        archived=True,
        created="2024-02-02",
        updated="2026-01-01",
    )

    assert _wrong(_plan(vault, _config())) == {}


def test_pattern_without_year_needs_no_date(vault: Path) -> None:
    _write(vault, f"{_FACTS}/archive/nodate.md", archived=True, created=None)
    _write(vault, f"{_FACTS}/archive/dated.md", archived=True)
    _write(vault, f"{_FACTS}/archive/live.md")

    wrong = _wrong(_plan(vault, _config("archive")))

    assert set(wrong) == {f"{_FACTS}/archive/live.md"}


def test_dash_pattern_renders_the_year_in_one_segment(vault: Path) -> None:
    _write(vault, f"{_FACTS}/archive-2026/x.md", archived=True)
    _write(vault, f"{_FACTS}/archive-2025/y.md", archived=True)

    wrong = _wrong(_plan(vault, _config("archive-{year}")))

    assert set(wrong) == {f"{_FACTS}/archive-2025/y.md"}
    assert wrong[f"{_FACTS}/archive-2025/y.md"].expected == f"{_FACTS}/archive-2026"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"archived": True},
        {"status": "Historical"},
        {"status": "superseded"},
        {"status": "archived"},
        {"tags": ("memory/fact", "meta/archive")},
        {"tags": ("memory/fact", "Memory/Archive")},
    ],
    ids=["flag", "historical", "superseded", "status-archived", "tag", "tag-case"],
)
def test_every_archived_signal_places_a_note_in_the_archive_folder(
    vault: Path, kwargs: dict[str, object]
) -> None:
    _write(vault, f"{_FACTS}/archive/2026/x.md", **kwargs)  # type: ignore[arg-type]

    assert _wrong(_plan(vault, _config())) == {}


def test_non_archive_status_and_false_flag_are_not_archived(vault: Path) -> None:
    _write(vault, f"{_FACTS}/archive/2026/x.md", status="active")

    assert set(_wrong(_plan(vault, _config()))) == {f"{_FACTS}/archive/2026/x.md"}


def test_custom_archive_tags_are_honoured(vault: Path) -> None:
    config = VaultConfig.model_validate(
        {
            "archive_tags": ["old/stuff"],
            "organization": _organization().model_dump(mode="json"),
        }
    )
    _write(vault, f"{_FACTS}/archive/2026/a.md", tags=("memory/fact", "old/stuff"))
    _write(vault, f"{_FACTS}/archive/2026/b.md", tags=("memory/fact", "meta/archive"))

    assert set(_wrong(_plan(vault, config))) == {f"{_FACTS}/archive/2026/b.md"}


def _subject_config(archive_subfolder: str | None) -> VaultConfig:
    return VaultConfig(
        organization=OrganizationConfig(
            scope="memory",
            rules=(
                OrganizationRule(tag="project/alpha", folder="memory/alpha", naming="{slug}"),
                OrganizationRule(tag="project/beta", folder="memory/beta", naming="{slug}"),
                OrganizationRule(tag="memory/fact", folder=_FACTS, naming="{slug}"),
            ),
            tags=OrganizationTagPolicy(
                placement_namespace="memory",
                subject_namespace="project",
                subjects=(
                    OrganizationSubject(tag="project/alpha"),
                    OrganizationSubject(tag="project/beta"),
                ),
                allowed_namespaces=("kind",),
            ),
            state_note_min_notes=2,
            linking_since=date(2026, 1, 1),
            archive_subfolder=archive_subfolder,
        )
    )


def _subject_measures(plan: OrganizationPlan) -> Counter[tuple[str, str, str, str | None]]:
    return Counter(
        (str(item.kind), item.tag, item.detail, item.expected)
        for item in plan.deviations
        if item.kind in {DeviationKind.NO_STATE_NOTE, DeviationKind.UNLINKED}
    )


def test_subject_measurements_ignore_moving_an_archived_note_into_its_archive_folder(
    tmp_path: Path,
) -> None:
    def build(root: Path, archived_location: str) -> None:
        root.mkdir()
        alpha = ("project/alpha", "memory/fact")
        beta = ("project/beta", "memory/fact")
        _write(root, "memory/alpha/one.md", tags=alpha)
        _write(root, "memory/alpha/two.md", tags=alpha)
        _write(root, f"memory/alpha{archived_location}/three.md", tags=alpha, archived=True)
        _write(root, "memory/beta/state.md", tags=(*beta, "kind/state"), body="[[one]]\n")
        _write(root, "memory/beta/one.md", tags=beta, body="[[state]]\n")
        _write(root, f"memory/beta{archived_location}/old.md", tags=beta, archived=True)

    flat = tmp_path / "flat"
    moved = tmp_path / "moved"
    build(flat, "")
    build(moved, "/archive/2026")

    before = _plan(flat, _subject_config(_PATTERN))
    after = _plan(moved, _subject_config(_PATTERN))
    without_key = _plan(flat, _subject_config(None))

    assert _subject_measures(before) == _subject_measures(after) == _subject_measures(without_key)
    assert sum(_subject_measures(before).values()) == 2
    assert _wrong(after) == {}
    assert hash_organization_plan(before) != hash_organization_plan(after)


def test_plan_without_key_is_unchanged_by_archive_notes_semantics(vault: Path) -> None:
    _write(vault, f"{_FACTS}/flat.md", archived=True)
    _write(vault, f"{_FACTS}/archive/2026/x.md")

    plan = _plan(vault, _config(None))

    assert set(_wrong(plan)) == {f"{_FACTS}/archive/2026/x.md"}


@pytest.mark.parametrize("folds", [True, False], ids=["folding", "case-sensitive"])
def test_archive_suffix_comparison_follows_the_filesystem_case_policy(
    vault: Path, monkeypatch: pytest.MonkeyPatch, folds: bool
) -> None:
    monkeypatch.setattr("datacron.organization.planner.filesystem_folds_case", lambda _root: folds)
    on_disk = f"{_FACTS}/Archive/2026/x.md"
    _write(vault, on_disk, archived=True)
    config = _config()

    live = _plan(vault, config)
    raw = (vault / on_disk).read_text(encoding="utf-8")
    metadata, body = parse(raw)
    projected = plan_organization_snapshot(
        vault, config, [snapshot_note(on_disk, len(raw), metadata, body)]
    )

    assert hash_organization_plan(projected) == hash_organization_plan(live)
    for plan in (live, projected):
        wrong = _wrong(plan)
        if folds:
            assert wrong == {}
        else:
            assert wrong[on_disk].expected == f"{_FACTS}/archive/2026"


def test_unlinked_names_the_live_state_note_before_and_after_archiving_the_other(
    tmp_path: Path,
) -> None:
    def build(root: Path, archived_location: str) -> None:
        root.mkdir()
        alpha = ("project/alpha", "memory/fact")
        _write(
            root,
            f"memory/alpha{archived_location}/a-state.md",
            tags=(*alpha, "kind/state"),
            archived=True,
        )
        _write(root, "memory/alpha/b-state.md", tags=(*alpha, "kind/state"))
        _write(root, "memory/alpha/plain.md", tags=alpha)

    flat = tmp_path / "flat"
    moved = tmp_path / "moved"
    build(flat, "")
    build(moved, "/archive/2026")

    def unlinked(plan: OrganizationPlan) -> set[tuple[str, str | None]]:
        return {
            (item.detail, item.expected)
            for item in plan.deviations
            if item.kind is DeviationKind.UNLINKED
        }

    before = unlinked(_plan(flat, _subject_config(_PATTERN)))
    after = unlinked(_plan(moved, _subject_config(_PATTERN)))
    absent = unlinked(_plan(flat, _subject_config(None)))

    assert before == after == {("no wikilink to b-state", "[[b-state]]")}
    assert absent == {("no wikilink to a-state", "[[a-state]]")}


def test_an_archived_state_note_in_the_archive_folder_still_satisfies_no_state_note(
    vault: Path,
) -> None:
    alpha = ("project/alpha", "memory/fact")
    _write(vault, "memory/alpha/one.md", tags=alpha)
    _write(vault, "memory/alpha/two.md", tags=alpha)
    _write(vault, "memory/alpha/archive/2026/state.md", tags=(*alpha, "kind/state"), archived=True)

    plan = _plan(vault, _subject_config(_PATTERN))

    assert not [item for item in plan.deviations if item.kind is DeviationKind.NO_STATE_NOTE]


@pytest.mark.parametrize(
    "pattern",
    [
        "archive/{year}",
        "archive-{year}",
        "archive",
        "a/b/{year}/c",
        "",
        "/archive",
        "../archive",
        "archive/..",
        "archive/./x",
        "archive//x",
        "C:/archive",
        "archive:2026",
        "con/{year}",
        "archive/NUL",
        "archive/lpt1",
        "archive./{year}",
        "archive/{year}.",
        "archive /{year}",
        "archive/a?b",
        'archive/a"b',
        "archive/a<b",
        "archive/a|b",
        "archive/a*b",
    ],
)
def test_the_model_validator_and_the_path_validator_agree(pattern: str) -> None:
    try:
        OrganizationConfig(archive_subfolder=pattern)
    except ValidationError:
        model_accepts = False
    else:
        model_accepts = True
    rendered = render_archive_subfolder(pattern, SAMPLE_YEAR)
    assert rendered is not None
    try:
        validate_organization_directory_rel_path(rendered, label="archive_subfolder")
    except ValueError:
        path_accepts = False
    else:
        path_accepts = True

    assert model_accepts == path_accepts


# ------------------------------------------------------------------------- manifest

_NOTE_ID: Final[str] = "01J00000000000000000000011"
_OTHER_ID: Final[str] = "01J00000000000000000000012"
_THIRD_ID: Final[str] = "01J00000000000000000000013"


def _note_bytes(note_id: str, body: str, *, archived: bool = True) -> bytes:
    flag = "archived: true\n" if archived else ""
    return (
        f"---\nid: {note_id}\ntitle: t-{body}\naliases:\ntags:\n  - memory/fact\n"
        f"created: 2026-03-01\n{flag}---\n# t\n\n{body}\n"
    ).encode()


def _manifest_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / ".datacron").mkdir(parents=True)
    (vault / ".datacron" / "VAULT.yaml").write_text(
        "history_mode: full\norganization:\n  scope: memory\n"
        "  archive_subfolder: 'archive/{year}'\n"
        "  rules:\n    - tag: memory/fact\n      folder: memory/facts\n      naming: '{slug}'\n",
        encoding="utf-8",
    )
    (vault / "memory" / "facts").mkdir(parents=True)
    return vault


def _write_manifest(
    tmp_path: Path, operations: list[dict[str, object]], payloads: dict[str, bytes]
) -> Path:
    bundle = tmp_path / "bundle"
    (bundle / "payloads").mkdir(parents=True)
    for name, content in payloads.items():
        (bundle / "payloads" / name).write_bytes(content)
    manifest = bundle / "manifest.json"
    manifest.write_text(
        json.dumps({"schema": "organization-apply-v1", "operations": operations}),
        encoding="utf-8",
    )
    return manifest


def _scope(vault: Path) -> SingleTenantVaultScope:
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault / "memory"])
    return SingleTenantVaultScope(vault, settings)


def test_move_into_a_new_archive_folder_projects_exactly_the_applied_plan(
    tmp_path: Path,
) -> None:
    vault = _manifest_vault(tmp_path)
    before = _note_bytes(_NOTE_ID, "before")
    after = _note_bytes(_NOTE_ID, "after")
    (vault / "memory" / "facts" / "x.md").write_bytes(before)
    digest = sha256_bytes(after)
    manifest = _write_manifest(
        tmp_path,
        [
            {
                "kind": "move_replace_exact",
                "source": "memory/facts/x.md",
                "target": "memory/facts/archive/2026/x.md",
                "expected_sha256": sha256_bytes(before),
                "expected": {"id": _NOTE_ID, "aliases": []},
                "payload_sha256": digest,
                "result": {"id": _NOTE_ID, "aliases": []},
            }
        ],
        {f"{digest}.md": after},
    )
    assert not (vault / "memory" / "facts" / "archive").exists()

    bundle = load_organization_bundle(manifest, vault_root=vault)
    validated = validate_organization_bundle(bundle, vault_root=vault, scope=_scope(vault))
    projected = plan_organization_snapshot(
        vault, validated.target_config, validated.projected_notes
    )

    for resolved in validated.operations:
        target = vault / resolved.operation.target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(resolved.payload.raw_bytes)
        if resolved.source_path is not None:
            resolved.source_path.unlink()
    applied = plan_organization(
        vault,
        validated.target_config,
        settings=Settings(vault_root=vault, read_paths=[vault], write_paths=[vault]),
    )

    assert _wrong(projected) == {}
    assert _wrong(applied) == {}
    assert hash_organization_plan(projected) == hash_organization_plan(applied)


def test_new_target_folders_differing_only_by_case_are_refused(tmp_path: Path) -> None:
    vault = _manifest_vault(tmp_path)
    first = _note_bytes(_NOTE_ID, "first")
    second = _note_bytes(_OTHER_ID, "second")
    payloads = {f"{sha256_bytes(first)}.md": first, f"{sha256_bytes(second)}.md": second}
    manifest = _write_manifest(
        tmp_path,
        [
            {
                "kind": "create_exact",
                "target": "memory/facts/Archive/2026/a.md",
                "payload_sha256": sha256_bytes(first),
                "result": {"id": _NOTE_ID, "aliases": []},
            },
            {
                "kind": "create_exact",
                "target": "memory/facts/archive/2026/b.md",
                "payload_sha256": sha256_bytes(second),
                "result": {"id": _OTHER_ID, "aliases": []},
            },
        ],
        payloads,
    )
    bundle = load_organization_bundle(manifest, vault_root=vault)

    with pytest.raises(OrganizationManifestError) as error:
        validate_organization_bundle(bundle, vault_root=vault, scope=_scope(vault))

    assert error.value.code == "target_folder_case_conflict"


def test_new_target_folders_with_the_same_spelling_are_accepted(tmp_path: Path) -> None:
    vault = _manifest_vault(tmp_path)
    first = _note_bytes(_NOTE_ID, "first")
    second = _note_bytes(_OTHER_ID, "second")
    payloads = {f"{sha256_bytes(first)}.md": first, f"{sha256_bytes(second)}.md": second}
    manifest = _write_manifest(
        tmp_path,
        [
            {
                "kind": "create_exact",
                "target": "memory/facts/archive/2026/a.md",
                "payload_sha256": sha256_bytes(first),
                "result": {"id": _NOTE_ID, "aliases": []},
            },
            {
                "kind": "create_exact",
                "target": "memory/facts/archive/2025/b.md",
                "payload_sha256": sha256_bytes(second),
                "result": {"id": _OTHER_ID, "aliases": []},
            },
        ],
        payloads,
    )
    bundle = load_organization_bundle(manifest, vault_root=vault)

    validated = validate_organization_bundle(bundle, vault_root=vault, scope=_scope(vault))

    assert len(validated.operations) == 2


# ------------------------------------------------------------------------------ CLI


def test_config_set_round_trips_the_archive_subfolder(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "ok.md").write_text("# Clean\n", encoding="utf-8")
    payload = json.dumps({"organization": {"archive_subfolder": _PATTERN}})

    result = _RUNNER.invoke(app, ["config", "set", "--vault", str(vault), "--values-json", payload])

    assert result.exit_code == 0, result.output
    written = yaml.safe_load((vault / ".datacron" / "VAULT.yaml").read_text(encoding="utf-8"))
    assert written["organization"]["archive_subfolder"] == _PATTERN
    assert VaultConfig.model_validate(written).organization is not None


async def test_move_into_a_new_archive_folder_applies_through_the_mcp_path(
    tmp_path: Path,
) -> None:
    vault = _manifest_vault(tmp_path)
    before = _note_bytes(_NOTE_ID, "before")
    after = _note_bytes(_NOTE_ID, "after")
    source = vault / "memory" / "facts" / "x.md"
    source.write_bytes(before)
    digest = sha256_bytes(after)
    manifest = _write_manifest(
        tmp_path,
        [
            {
                "kind": "move_replace_exact",
                "source": "memory/facts/x.md",
                "target": "memory/facts/archive/2026/x.md",
                "expected_sha256": sha256_bytes(before),
                "expected": {"id": _NOTE_ID, "aliases": []},
                "payload_sha256": digest,
                "result": {"id": _NOTE_ID, "aliases": []},
            }
        ],
        {f"{digest}.md": after},
    )
    manifest_sha256 = sha256_bytes(manifest.read_bytes())
    settings = Settings(read_paths=[vault], write_paths=[vault], vault_root=vault)
    app = build_app(settings=settings, vault_root=vault)
    await app.store.open(sidecar_index_db(vault))
    try:
        validated = await _apply_organization_manifest_impl(
            app,
            manifest_path=str(manifest.resolve()),
            expected_manifest_sha256=manifest_sha256,
            mode="validate",
        )
        applied = await _apply_organization_manifest_impl(
            app,
            manifest_path=str(manifest.resolve()),
            expected_manifest_sha256=manifest_sha256,
            mode="apply",
            confirmation_token=validated["confirmation_token"],
        )
    finally:
        await app.store.close()

    assert applied["status"] == "applied"
    assert applied["committed_error_code"] is None
    assert applied["projected_report_sha256"] == applied["final_report_sha256"]
    assert not source.exists()
    assert (vault / "memory" / "facts" / "archive" / "2026" / "x.md").read_bytes() == after
