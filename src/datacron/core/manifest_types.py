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
"""Pure schema, hash, and preflight bundle models for organization transactions."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Annotated, Final, Literal, TypeAlias, final

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from datacron.core.archive_pattern import (
    SAMPLE_YEAR,
    normalize_archive_subfolder,
    render_archive_subfolder,
)
from datacron.core.config import (
    CANONICAL_ULID_PATTERN,
    LEGACY_NOTE_ID_PATTERN,
    VaultConfig,
)
from datacron.core.error_text import describe_validation_error, describe_yaml_error
from datacron.core.frontmatter import (
    FrontmatterError,
    assert_finite_yaml_values,
    assert_unique_yaml_mapping_keys,
    parse,
    strict_frontmatter_block,
)
from datacron.core.paths import ASCII_CONTROL_CHAR_BOUNDARY, WINDOWS_RESERVED_NAMES

if TYPE_CHECKING:
    from datacron.organization.planner import OrganizationNoteSnapshot

__all__ = [
    "MARKDOWN_SUFFIX",
    "MAX_INVENTORY_NOTE_BYTES",
    "MAX_MANIFEST_BYTES",
    "MAX_OPERATION_COUNT",
    "MAX_PAYLOAD_BYTES",
    "MAX_TOTAL_PAYLOAD_BYTES",
    "ORGANIZATION_MANIFEST_SCHEMA",
    "CreateExactOperation",
    "ExistingNoteIdentity",
    "IdentitySidecarCaseCanonicalization",
    "MoveReplaceExactOperation",
    "NoteIdentity",
    "OperationKind",
    "OrganizationBundle",
    "OrganizationManifest",
    "OrganizationManifestError",
    "OrganizationOperation",
    "OrganizationPayload",
    "OrganizationScopeNotePrecondition",
    "PayloadSuffix",
    "ReplaceExactOperation",
    "ResolvedOrganizationOperation",
    "ValidatedOrganizationBundle",
    "VaultConfigReplaceExact",
    "canonical_json_bytes",
    "canonicalize_identity_sidecar_case_collisions",
    "hash_identity_sidecar_case_canonicalizations",
    "normalize_vault_rel_path",
    "parse_organization_config_document",
    "parse_organization_note_strict",
    "sha256_bytes",
    "validate_note_rel_path",
    "validate_organization_directory_rel_path",
]

ORGANIZATION_MANIFEST_SCHEMA: Final[str] = "organization-apply-v1"
MAX_MANIFEST_BYTES: Final[int] = 1024 * 1024
MAX_OPERATION_COUNT: Final[int] = 512
MAX_PAYLOAD_BYTES: Final[int] = 2 * 1024 * 1024
MAX_INVENTORY_NOTE_BYTES: Final[int] = 64 * 1024 * 1024
"""Ceiling for a live note the identity inventory reads but no operation touches."""
MAX_TOTAL_PAYLOAD_BYTES: Final[int] = 16 * 1024 * 1024

MARKDOWN_SUFFIX: Final[Literal[".md"]] = ".md"
_SHA256_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_ULID_PATTERN: Final[re.Pattern[str]] = CANONICAL_ULID_PATTERN
_LEGACY_ID_PATTERN: Final[re.Pattern[str]] = LEGACY_NOTE_ID_PATTERN
_WINDOWS_INVALID_PATH_CHARACTERS: Final[frozenset[str]] = frozenset('<>"|?*')
_WINDOWS_RESERVED_NAMES: Final[frozenset[str]] = WINDOWS_RESERVED_NAMES
_JSON_SEPARATORS: Final[tuple[str, str]] = (",", ":")
_ORGANIZATION_PATH_SENTINEL: Final[str] = "__datacron_organization_path__.md"

_IDENTITY_CASE_CANONICALIZATION_SCHEMA: Final[str] = "identity-sidecar-case-canonicalizations-v1"
_CASE_COLLISION_PAIR_SIZE: Final[int] = 2

PayloadSuffix = Literal[".md", ".yaml"]
OperationKind = Literal["create_exact", "replace_exact", "move_replace_exact"]


@final
class OrganizationManifestError(ValueError):
    """Raised when a bundle cannot be authenticated against the live vault."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def _validate_sha256(value: str) -> str:
    if _SHA256_PATTERN.fullmatch(value) is None:
        raise ValueError("value must be a lowercase 64-character SHA-256 digest")
    return value


def _validate_aliases(value: tuple[str, ...]) -> tuple[str, ...]:
    seen: set[str] = set()
    for alias in value:
        if not alias or alias != alias.strip():
            raise ValueError("aliases must be non-empty and must not have surrounding whitespace")
        if any(ord(character) < ASCII_CONTROL_CHAR_BOUNDARY for character in alias):
            raise ValueError("aliases must not contain control characters")
        normalized = alias.casefold()
        if normalized in seen:
            raise ValueError(f"duplicate alias under case-insensitive comparison: {alias!r}")
        seen.add(normalized)
    return value


def validate_note_rel_path(value: str) -> str:
    """Validate a canonical POSIX vault-relative Markdown path."""
    if not value:
        raise ValueError("vault-relative note path must not be empty")
    if any(ord(character) < ASCII_CONTROL_CHAR_BOUNDARY for character in value):
        raise ValueError("vault-relative note path must not contain control characters")
    if "\\" in value:
        raise ValueError("vault-relative note path must use POSIX separators")
    if ":" in value:
        raise ValueError("vault-relative note path must not contain an alternate data stream")
    if any(character in _WINDOWS_INVALID_PATH_CHARACTERS for character in value):
        raise ValueError("vault-relative note path contains a Windows-invalid character")
    windows_path = PureWindowsPath(value)
    posix_path = PurePosixPath(value)
    if windows_path.drive or windows_path.is_absolute() or posix_path.is_absolute():
        raise ValueError("vault-relative note path must not be absolute or UNC")
    if not posix_path.parts or any(part in {"", ".", ".."} for part in posix_path.parts):
        raise ValueError("vault-relative note path must not traverse directories")
    if posix_path.as_posix() != value:
        raise ValueError("vault-relative note path must be canonical POSIX")
    for part in posix_path.parts:
        if part.endswith((" ", ".")):
            raise ValueError("vault-relative path components must not end with a dot or space")
        if part.split(".", maxsplit=1)[0].casefold() in _WINDOWS_RESERVED_NAMES:
            raise ValueError(f"vault-relative path contains reserved Windows name: {part!r}")
    if not value.endswith(MARKDOWN_SUFFIX):
        raise ValueError("organization note paths must end with '.md'")
    return value


def normalize_vault_rel_path(rel_path: str) -> str:
    """Return the deterministic collision key for one validated vault path."""
    return PurePosixPath(validate_note_rel_path(rel_path)).as_posix().casefold()


def sha256_bytes(content: bytes) -> str:
    """Return the lowercase SHA-256 digest of exact bytes."""
    return hashlib.sha256(content).hexdigest()


def canonical_json_bytes(value: object) -> bytes:
    """Serialize ``value`` deterministically into canonical compact UTF-8 JSON."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=_JSON_SEPARATORS,
    ).encode("utf-8")


class ExistingNoteIdentity(_StrictModel):
    """Identity preserved from an existing note, including bounded legacy IDs."""

    id: str
    aliases: tuple[str, ...] = ()

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if _LEGACY_ID_PATTERN.fullmatch(value) is None:
            raise ValueError("existing id must be 26 uppercase alphanumeric characters")
        return value

    @field_validator("aliases")
    @classmethod
    def _validate_identity_aliases(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _validate_aliases(value)


@final
class NoteIdentity(ExistingNoteIdentity):
    """Canonical Crockford identity required for every newly created note."""

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if _ULID_PATTERN.fullmatch(value) is None:
            raise ValueError("id must be a canonical 26-character Crockford ULID")
        return value


@final
class CreateExactOperation(_StrictModel):
    """Create one absent Markdown target from authenticated payload bytes."""

    kind: Literal["create_exact"]
    target: str
    payload_sha256: str
    result: NoteIdentity

    @field_validator("target")
    @classmethod
    def _validate_target(cls, value: str) -> str:
        return validate_note_rel_path(value)

    @field_validator("payload_sha256")
    @classmethod
    def _validate_payload_sha256(cls, value: str) -> str:
        return _validate_sha256(value)


@final
class ReplaceExactOperation(_StrictModel):
    """Replace one existing Markdown target under byte and identity CAS."""

    kind: Literal["replace_exact"]
    target: str
    expected_sha256: str
    expected: ExistingNoteIdentity
    payload_sha256: str
    result: ExistingNoteIdentity

    @field_validator("target")
    @classmethod
    def _validate_target(cls, value: str) -> str:
        return validate_note_rel_path(value)

    @field_validator("expected_sha256", "payload_sha256")
    @classmethod
    def _validate_hashes(cls, value: str) -> str:
        return _validate_sha256(value)

    @model_validator(mode="after")
    def _preserve_id(self) -> ReplaceExactOperation:
        if self.expected.id != self.result.id:
            raise ValueError("replace_exact must preserve the source note id")
        return self


@final
class MoveReplaceExactOperation(_StrictModel):
    """Delete one exact source and create one absent target from payload bytes."""

    kind: Literal["move_replace_exact"]
    source: str
    target: str
    expected_sha256: str
    expected: ExistingNoteIdentity
    payload_sha256: str
    result: ExistingNoteIdentity

    @field_validator("source", "target")
    @classmethod
    def _validate_paths(cls, value: str) -> str:
        return validate_note_rel_path(value)

    @field_validator("expected_sha256", "payload_sha256")
    @classmethod
    def _validate_hashes(cls, value: str) -> str:
        return _validate_sha256(value)

    @model_validator(mode="after")
    def _preserve_id_and_reject_case_only(self) -> MoveReplaceExactOperation:
        if self.expected.id != self.result.id:
            raise ValueError("move_replace_exact must preserve the source note id")
        if normalize_vault_rel_path(self.source) == normalize_vault_rel_path(self.target):
            raise ValueError("move_replace_exact must not be a case-only rename")
        return self


OrganizationOperation: TypeAlias = Annotated[
    CreateExactOperation | ReplaceExactOperation | MoveReplaceExactOperation,
    Field(discriminator="kind"),
]


@final
class VaultConfigReplaceExact(_StrictModel):
    """Replace the sole supported vault configuration file under byte CAS."""

    kind: Literal["replace_exact"]
    target: Literal[".datacron/VAULT.yaml"]
    expected_sha256: str
    payload_sha256: str

    @field_validator("expected_sha256", "payload_sha256")
    @classmethod
    def _validate_hashes(cls, value: str) -> str:
        return _validate_sha256(value)


def _check_unique_graph_identities(
    operations: tuple[OrganizationOperation, ...],
) -> None:
    write_targets: dict[str, str] = {}
    move_sources: dict[str, str] = {}
    result_ids: dict[str, str] = {}
    result_aliases: dict[str, str] = {}
    for operation in operations:
        normalized_target = normalize_vault_rel_path(operation.target)
        previous_target = write_targets.get(normalized_target)
        if previous_target is not None:
            raise ValueError(
                f"duplicate write target under normcase: {previous_target!r}, {operation.target!r}"
            )
        write_targets[normalized_target] = operation.target

        if isinstance(operation, MoveReplaceExactOperation):
            normalized_source = normalize_vault_rel_path(operation.source)
            previous_source = move_sources.get(normalized_source)
            if previous_source is not None:
                raise ValueError(
                    f"duplicate move source under normcase: {previous_source!r}, "
                    f"{operation.source!r}"
                )
            move_sources[normalized_source] = operation.source

        normalized_id = operation.result.id.casefold()
        previous_id_path = result_ids.get(normalized_id)
        if previous_id_path is not None:
            raise ValueError(
                f"duplicate result note id for {previous_id_path!r} and {operation.target!r}"
            )
        result_ids[normalized_id] = operation.target
        for alias in operation.result.aliases:
            normalized_alias = alias.casefold()
            previous_alias_path = result_aliases.get(normalized_alias)
            if previous_alias_path is not None:
                raise ValueError(
                    f"duplicate result alias {alias!r} for {previous_alias_path!r} "
                    f"and {operation.target!r}"
                )
            result_aliases[normalized_alias] = operation.target

    overlap = sorted(set(write_targets).intersection(move_sources))
    if overlap:
        source = move_sources[overlap[0]]
        target = write_targets[overlap[0]]
        raise ValueError(
            f"operation chains and cycles are forbidden; {source!r} is also target {target!r}"
        )


@final
class OrganizationManifest(_StrictModel):
    """Schema ``organization-apply-v1`` with bounded exact operations."""

    schema_: Literal["organization-apply-v1"] = Field(
        alias="schema",
        serialization_alias="schema",
    )
    operations: tuple[OrganizationOperation, ...] = Field(max_length=MAX_OPERATION_COUNT)
    config: VaultConfigReplaceExact | None = None

    @model_validator(mode="after")
    def _validate_graph(self) -> OrganizationManifest:
        operation_count = len(self.operations) + int(self.config is not None)
        if operation_count == 0:
            raise ValueError("manifest must contain at least one operation")
        if operation_count > MAX_OPERATION_COUNT:
            raise ValueError(f"manifest exceeds the {MAX_OPERATION_COUNT} operation limit")
        _check_unique_graph_identities(self.operations)
        return self


@final
@dataclass(frozen=True, slots=True)
class OrganizationPayload:
    """One authenticated UTF-8 payload from the external bundle."""

    sha256: str
    path: Path
    raw_bytes: bytes
    text: str
    suffix: PayloadSuffix


@final
@dataclass(frozen=True, slots=True)
class OrganizationBundle:
    """Authenticated manifest and payload set, independent of live vault state."""

    manifest_path: Path
    bundle_root: Path
    manifest_bytes: bytes
    manifest_sha256: str
    payload_set_sha256: str
    manifest: OrganizationManifest
    payloads: Mapping[tuple[str, PayloadSuffix], OrganizationPayload]
    total_payload_bytes: int

    def get_payload(self, sha256: str, suffix: PayloadSuffix) -> OrganizationPayload:
        """Return one referenced payload or fail closed if the key is absent."""
        try:
            return self.payloads[(sha256, suffix)]
        except KeyError as exc:
            raise OrganizationManifestError(
                "payload_missing",
                f"authenticated payload is absent: {sha256}{suffix}",
            ) from exc


@final
@dataclass(frozen=True, slots=True)
class ResolvedOrganizationOperation:
    """One exact operation bound to absolute paths and authenticated bytes."""

    operation: OrganizationOperation
    source_path: Path | None
    target_path: Path
    payload: OrganizationPayload

    @property
    def kind(self) -> OperationKind:
        """Return the discriminated operation kind."""
        return self.operation.kind

    @property
    def before_sha256(self) -> str | None:
        """Return the live source hash required by CAS, if any."""
        if isinstance(self.operation, CreateExactOperation):
            return None
        return self.operation.expected_sha256

    @property
    def after_sha256(self) -> str:
        """Return the exact hash of bytes that the transaction must write."""
        return self.payload.sha256

    @property
    def expected_identity(self) -> ExistingNoteIdentity | None:
        """Return the required live identity, if the operation has a source."""
        if isinstance(self.operation, CreateExactOperation):
            return None
        return self.operation.expected

    @property
    def result_identity(self) -> ExistingNoteIdentity:
        """Return the identity authenticated in the result payload."""
        return self.operation.result


@final
@dataclass(frozen=True, slots=True)
class OrganizationScopeNotePrecondition:
    """Content-free exact pre-state used to authenticate crash recovery."""

    rel_path: str
    sha256: str


@final
@dataclass(frozen=True, slots=True)
class IdentitySidecarCaseCanonicalization:
    """One mechanically proven obsolete case alias removed from ``ulids.json``."""

    stale_path: str
    stale_id: str
    live_path: str
    live_id: str


def hash_identity_sidecar_case_canonicalizations(
    canonicalizations: tuple[IdentitySidecarCaseCanonicalization, ...],
) -> str:
    """Hash a stable, content-free description of derived case cleanup."""
    items = [
        {
            "live_id": item.live_id,
            "live_path": item.live_path,
            "stale_id": item.stale_id,
            "stale_path": item.stale_path,
        }
        for item in sorted(
            canonicalizations,
            key=lambda item: (item.stale_path.casefold(), item.stale_path),
        )
    ]
    return sha256_bytes(
        canonical_json_bytes(
            {
                "canonicalizations": items,
                "schema": _IDENTITY_CASE_CANONICALIZATION_SCHEMA,
            }
        )
    )


@final
@dataclass(frozen=True, slots=True)
class ValidatedOrganizationBundle:
    """Bundle bound to one exact, non-mutated live vault state."""

    manifest_path: Path
    bundle_root: Path
    manifest_bytes: bytes
    manifest_sha256: str
    payload_set_sha256: str
    manifest: OrganizationManifest
    payloads: Mapping[tuple[str, PayloadSuffix], OrganizationPayload]
    total_payload_bytes: int
    operations: tuple[ResolvedOrganizationOperation, ...]
    config_path: Path | None
    config_payload: OrganizationPayload | None
    config_before_sha256: str
    target_config: VaultConfig
    projected_notes: tuple[OrganizationNoteSnapshot, ...]
    identity_sidecar_path: Path
    identity_sidecar_before_sha256: str | None
    identity_sidecar_after_bytes: bytes | None
    identity_sidecar_after_sha256: str | None
    migrated_identity_sidecar_path: Path
    migrated_identity_sidecar_before_sha256: str | None
    scope_note_preconditions: tuple[OrganizationScopeNotePrecondition, ...]
    scope_note_count: int
    scope_digest: str
    identity_sidecar_case_canonicalizations: tuple[IdentitySidecarCaseCanonicalization, ...] = ()
    config_before_bytes: bytes | None = None
    """The ``VAULT.yaml`` bytes ``config_before_sha256`` was computed from."""

    @property
    def identity_sidecar_case_canonicalization_count(self) -> int:
        """Return the number of proven obsolete mappings in the after-image."""
        return len(self.identity_sidecar_case_canonicalizations)

    @property
    def identity_sidecar_case_canonicalization_sha256(self) -> str:
        """Return the stable content-free digest shown and signed at preview."""
        return hash_identity_sidecar_case_canonicalizations(
            self.identity_sidecar_case_canonicalizations
        )


def parse_organization_note_strict(text: str) -> tuple[dict[str, object], str]:
    """Parse one note after rejecting duplicate YAML frontmatter keys."""
    block = strict_frontmatter_block(text)
    if block is not None:
        try:
            assert_unique_yaml_mapping_keys(block)
        except yaml.YAMLError as exc:
            raise FrontmatterError(describe_yaml_error(exc)) from exc
    metadata, body = parse(text)
    return dict(metadata), body


def validate_organization_directory_rel_path(value: str, *, label: str) -> str:
    """Validate one organization directory with the note-path lexical policy."""
    if value != value.strip():
        raise ValueError(f"{label} must not have surrounding whitespace")
    try:
        validate_note_rel_path(f"{value}/{_ORGANIZATION_PATH_SENTINEL}")
    except ValueError as exc:
        raise ValueError(f"{label} is not a canonical vault-relative path: {exc}") from exc
    return value


def _validate_raw_organization_paths(document: Mapping[str, object]) -> None:
    """Reject dangerous organization paths before config models normalize them."""
    organization = document.get("organization")
    if not isinstance(organization, dict):
        return
    raw_scope = organization.get("scope")
    if isinstance(raw_scope, str) and raw_scope:
        validate_organization_directory_rel_path(
            raw_scope,
            label="organization.scope",
        )
    raw_archive = organization.get("archive_subfolder")
    if isinstance(raw_archive, str) and raw_archive.strip():
        validate_organization_directory_rel_path(
            render_archive_subfolder(normalize_archive_subfolder(raw_archive), SAMPLE_YEAR) or "",
            label="organization.archive_subfolder",
        )
    raw_rules = organization.get("rules")
    if not isinstance(raw_rules, list):
        return
    for index, raw_rule in enumerate(raw_rules):
        if not isinstance(raw_rule, dict):
            continue
        raw_folder = raw_rule.get("folder")
        if isinstance(raw_folder, str):
            validate_organization_directory_rel_path(
                raw_folder,
                label=f"organization.rules[{index}].folder",
            )


def parse_organization_config_document(
    text: str,
    *,
    label: str,
) -> tuple[dict[str, object], VaultConfig]:
    """Parse and validate a candidate ``VAULT.yaml`` payload document."""
    try:
        assert_unique_yaml_mapping_keys(text)
        parsed = yaml.safe_load(text)
        assert_finite_yaml_values(parsed)
        if not isinstance(parsed, dict):
            raise ValueError("vault configuration payload must be a YAML mapping")
        if any(not isinstance(key, str) for key in parsed):
            raise ValueError("vault configuration keys must be strings")
        document = {key: value for key, value in parsed.items() if isinstance(key, str)}
        _validate_raw_organization_paths(document)
        return document, VaultConfig.model_validate(document)
    except ValidationError as exc:
        raise OrganizationManifestError(
            "config_payload_invalid",
            f"Invalid {label}: {describe_validation_error(exc)}",
        ) from exc
    except yaml.YAMLError as exc:
        raise OrganizationManifestError(
            "config_payload_invalid",
            f"Invalid {label}: {describe_yaml_error(exc)}",
        ) from exc
    except ValueError as exc:
        raise OrganizationManifestError(
            "config_payload_invalid",
            f"Invalid {label}: {exc}",
        ) from exc


def canonicalize_identity_sidecar_case_collisions(
    primary: Mapping[str, str],
    migrated: Mapping[str, str],
    *,
    live_frontmatter_ids: Mapping[str, str | None],
    live_aliases: Mapping[str, tuple[str, ...]],
    operation_paths: tuple[str, ...],
    operation_result_ids: tuple[str, ...],
    operation_result_aliases: tuple[str, ...],
) -> tuple[dict[str, str], tuple[IdentitySidecarCaseCanonicalization, ...]]:
    """Derive only mechanically provable obsolete case aliases.

    This helper is pure so crash recovery can re-derive and authenticate the
    exact same primary-sidecar after-image. Any ambiguous topology fails
    closed; callers must journal the returned mapping before publishing it.
    """
    if live_frontmatter_ids.keys() != live_aliases.keys():
        raise OrganizationManifestError(
            "identity_inventory_invalid",
            "Live identity evidence paths differ between frontmatter ids and aliases",
        )

    primary_groups: dict[str, list[tuple[str, str]]] = {}
    primary_id_counts: dict[str, int] = {}
    for rel_path, note_id in primary.items():
        primary_groups.setdefault(rel_path.casefold(), []).append((rel_path, note_id))
        normalized_id = note_id.casefold()
        primary_id_counts[normalized_id] = primary_id_counts.get(normalized_id, 0) + 1

    live_groups: dict[str, list[str]] = {}
    for rel_path in live_frontmatter_ids:
        live_groups.setdefault(rel_path.casefold(), []).append(rel_path)
    migrated_path_keys = {rel_path.casefold() for rel_path in migrated}
    migrated_ids = {note_id.casefold() for note_id in migrated.values()}
    frontmatter_ids = {
        note_id.casefold() for note_id in live_frontmatter_ids.values() if isinstance(note_id, str)
    }
    aliases = {
        alias.strip().casefold()
        for values in live_aliases.values()
        for alias in values
        if alias.strip()
    }
    aliases.update(alias.strip().casefold() for alias in operation_result_aliases if alias.strip())
    operation_path_keys = {rel_path.casefold() for rel_path in operation_paths}
    result_ids = {note_id.casefold() for note_id in operation_result_ids}

    updated = dict(primary)
    repairs: list[IdentitySidecarCaseCanonicalization] = []
    for path_key, entries in sorted(primary_groups.items()):
        if len(entries) == 1:
            continue
        if len(entries) != _CASE_COLLISION_PAIR_SIZE:
            raise OrganizationManifestError(
                "identity_inventory_invalid",
                f"ULID sidecar case collision does not contain exactly two keys: {path_key!r}",
            )
        if path_key in migrated_path_keys:
            raise OrganizationManifestError(
                "identity_inventory_invalid",
                f"ULID sidecar case collision is also claimed by migrated mappings: {path_key!r}",
            )
        physical_paths = live_groups.get(path_key, [])
        if len(physical_paths) != 1:
            raise OrganizationManifestError(
                "identity_inventory_invalid",
                f"ULID sidecar case collision does not resolve to one admitted note: {path_key!r}",
            )
        live_path = physical_paths[0]
        exact_entries = [entry for entry in entries if entry[0] == live_path]
        if len(exact_entries) != 1:
            raise OrganizationManifestError(
                "identity_inventory_invalid",
                f"ULID sidecar case collision has no unique exact-cased live key: {live_path!r}",
            )
        if live_frontmatter_ids[live_path] is not None:
            raise OrganizationManifestError(
                "identity_inventory_invalid",
                f"ULID sidecar case collision note has a frontmatter id: {live_path!r}",
            )
        if path_key in operation_path_keys:
            raise OrganizationManifestError(
                "identity_inventory_invalid",
                f"ULID sidecar case collision intersects a manifest operation: {live_path!r}",
            )

        live_entry = exact_entries[0]
        stale_entry = next(entry for entry in entries if entry != live_entry)
        stale_path, stale_id = stale_entry
        normalized_stale_id = stale_id.casefold()
        if (
            primary_id_counts.get(normalized_stale_id) != 1
            or normalized_stale_id in migrated_ids
            or normalized_stale_id in frontmatter_ids
            or normalized_stale_id in aliases
            or stale_path.casefold() in aliases
            or normalized_stale_id in result_ids
        ):
            raise OrganizationManifestError(
                "identity_inventory_invalid",
                f"Obsolete case-alias id is still claimed elsewhere: {stale_id!r}",
            )
        del updated[stale_path]
        repairs.append(
            IdentitySidecarCaseCanonicalization(
                stale_path=stale_path,
                stale_id=stale_id,
                live_path=live_entry[0],
                live_id=live_entry[1],
            )
        )

    return updated, tuple(repairs)
