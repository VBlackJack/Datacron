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
"""Fail-closed validation for content-addressed organization bundles.

The module performs no mutation. Loading authenticates an external bundle and
its payload set. Validation then binds that immutable bundle to one exact live
vault state so a transaction layer can re-run the same preflight under its
writer lock before committing any bytes.
"""

from __future__ import annotations

import json
import os
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Final, Literal, final

from pydantic import ValidationError

from datacron.core.bounded_io import read_at_most
from datacron.core.case_folding import case_folding_for, fold_path_key
from datacron.core.config import (
    MEMORY_ROOT_SUBFOLDERS,
    SIDECAR_DIR_NAME,
    OrganizationConfig,
    VaultConfig,
)
from datacron.core.durability import with_windows_retry
from datacron.core.error_text import describe_validation_error
from datacron.core.frontmatter import (
    FrontmatterError,
    build_tiered_alias_index,
    coerce_string_list,
    resolve_note_title,
)
from datacron.core.hashing import NOTE_ID_LENGTH, derive_note_id
from datacron.core.logger import get_logger
from datacron.core.manifest_types import (
    MARKDOWN_SUFFIX,
    MAX_INVENTORY_NOTE_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_OPERATION_COUNT,
    MAX_PAYLOAD_BYTES,
    MAX_TOTAL_PAYLOAD_BYTES,
    ORGANIZATION_MANIFEST_SCHEMA,
    CreateExactOperation,
    ExistingNoteIdentity,
    IdentitySidecarCaseCanonicalization,
    MoveReplaceExactOperation,
    NoteIdentity,
    OrganizationBundle,
    OrganizationManifest,
    OrganizationManifestError,
    OrganizationOperation,
    OrganizationPayload,
    OrganizationScopeNotePrecondition,
    PayloadSuffix,
    ReplaceExactOperation,
    ResolvedOrganizationOperation,
    ValidatedOrganizationBundle,
    VaultConfigReplaceExact,
    canonical_json_bytes,
    canonicalize_identity_sidecar_case_collisions,
    hash_identity_sidecar_case_canonicalizations,
    normalize_vault_rel_path,
    parse_organization_config_document,
    parse_organization_note_strict,
    sha256_bytes,
    validate_organization_directory_rel_path,
)
from datacron.core.paths import (
    PathConfinementError,
    assert_within_paths,
    is_memory_root_folder,
    is_memory_root_rel_path,
    is_within,
    read_ulid_sidecar_strict,
    reject_duplicate_json_keys,
    reject_nonfinite_json_constant,
)
from datacron.core.scope import (
    LinkedPathError,
    NoteAdmissionError,
    NoteAdmissionPolicy,
    VaultScope,
    assert_path_chain_without_links,
)
from datacron.core.vault import (
    H1_PATTERN,
    MIGRATED_ULID_SIDECAR_FILENAME,
    ULID_SIDECAR_FILENAME,
)
from datacron.organization.planner import OrganizationNoteSnapshot, snapshot_note
from datacron.organization.tags import (
    TAG_POLICY_ERROR_CODE,
    evaluate_tag_policy,
    format_violations,
)

__all__ = [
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
    "OrganizationBundle",
    "OrganizationManifest",
    "OrganizationManifestError",
    "OrganizationOperation",
    "OrganizationPayload",
    "OrganizationScopeNotePrecondition",
    "ReplaceExactOperation",
    "ResolvedOrganizationOperation",
    "ValidatedOrganizationBundle",
    "VaultConfigReplaceExact",
    "canonicalize_identity_sidecar_case_collisions",
    "hash_identity_sidecar_case_canonicalizations",
    "load_and_validate_organization_bundle",
    "load_organization_bundle",
    "normalize_vault_rel_path",
    "parse_organization_config_document",
    "parse_organization_note_strict",
    "sha256_bytes",
    "validate_organization_bundle",
]

_LOGGER = get_logger(__name__)

_MANIFEST_SUFFIX: Final[str] = ".json"
_YAML_SUFFIX: Final[Literal[".yaml"]] = ".yaml"
_PAYLOAD_DIRECTORY_NAME: Final[str] = "payloads"
_VAULT_CONFIG_REL_PATH: Final[str] = ".datacron/VAULT.yaml"


def _filesystem_path_key(value: str) -> str:
    """Normalize case only on filesystems whose path contract is case-insensitive.

    The answer is probed on the vault's volume (see :mod:`datacron.core.case_folding`):
    testing ``os.name`` missed case-insensitive macOS volumes.
    """
    return fold_path_key(value)


@final
@dataclass(frozen=True, slots=True)
class _ProjectedIdentity:
    rel_path: str
    note_id: str
    frontmatter_id: str | None
    title: str
    aliases: tuple[str, ...]
    snapshot: OrganizationNoteSnapshot
    sha256: str
    mounted: bool = False
    """True for a note served from a read-only mount: read for the title, stem and
    alias takeover check only, never for inventory digests or sidecar repair."""

    @property
    def stem(self) -> str:
        return PurePosixPath(self.rel_path).stem

    @property
    def tags(self) -> tuple[str, ...]:
        return self.snapshot.tags

    @property
    def size(self) -> int:
        return self.snapshot.size_bytes


def _read_head(path: Path, size: int) -> bytes:
    with path.open("rb") as stream:
        return read_at_most(stream, size)


def _read_bounded_bytes(path: Path, *, limit: int, label: str) -> bytes:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise OrganizationManifestError(
            "bundle_path_invalid",
            f"Cannot stat {label}: {exc}",
        ) from exc
    if size > limit:
        raise OrganizationManifestError(
            "bundle_limit_exceeded",
            f"{label} is {size} bytes; limit is {limit}",
        )
    try:
        content = with_windows_retry(
            lambda: _read_head(path, limit + 1), path=path, action="bounded read"
        )
    except OSError as exc:
        raise OrganizationManifestError(
            "bundle_path_invalid",
            f"Cannot read {label}: {exc}",
        ) from exc
    if len(content) > limit:
        raise OrganizationManifestError(
            "bundle_limit_exceeded",
            f"{label} exceeds the {limit}-byte bounded-read limit",
        )
    return content


def _decode_utf8(content: bytes, *, label: str) -> str:
    try:
        return content.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise OrganizationManifestError(
            "invalid_utf8",
            f"{label} is not strict UTF-8: {exc}",
        ) from exc


def _reject_external_ads_or_unc(path: Path) -> None:
    raw = os.fspath(path)
    if raw.startswith(("\\\\", "//")):
        raise OrganizationManifestError("bundle_path_invalid", "UNC bundle paths are forbidden")
    if ".." in path.parts:
        raise OrganizationManifestError(
            "bundle_path_invalid",
            "Parent traversal is forbidden in bundle paths",
        )
    drive = path.drive
    remainder = raw[len(drive) :] if drive else raw
    if ":" in remainder:
        raise OrganizationManifestError(
            "bundle_path_invalid",
            f"Alternate data streams are forbidden in bundle path: {path}",
        )


def _resolve_plain_vault_root(vault_root: Path) -> Path:
    if not vault_root.is_absolute():
        raise OrganizationManifestError("vault_path_invalid", "vault_root must be absolute")
    try:
        resolved = assert_path_chain_without_links(vault_root).resolve()
    except (FileNotFoundError, LinkedPathError, OSError) as exc:
        raise OrganizationManifestError(
            "vault_path_invalid",
            f"Vault root is missing, linked, or unreadable: {exc}",
        ) from exc
    if not resolved.is_dir():
        raise OrganizationManifestError("vault_path_invalid", "vault_root is not a directory")
    return resolved


def _validate_payload_identity(
    payload: OrganizationPayload,
    expected: ExistingNoteIdentity,
) -> None:
    try:
        metadata, _body = parse_organization_note_strict(payload.text)
    except (FrontmatterError, ValueError) as exc:
        raise OrganizationManifestError(
            "payload_identity_invalid",
            f"Cannot parse note payload identity {payload.path.name}: {exc}",
        ) from exc
    note_id = metadata.get("id")
    aliases = tuple(coerce_string_list(metadata.get("aliases")))
    if note_id != expected.id or aliases != expected.aliases:
        raise OrganizationManifestError(
            "payload_identity_mismatch",
            f"Payload identity does not match manifest for {payload.path.name}",
        )


def _validate_config_payload(payload: OrganizationPayload) -> None:
    parse_organization_config_document(
        payload.text,
        label=f"VAULT.yaml payload {payload.path.name}",
    )


def _referenced_payload_keys(
    manifest: OrganizationManifest,
) -> set[tuple[str, PayloadSuffix]]:
    keys: set[tuple[str, PayloadSuffix]] = {
        (operation.payload_sha256, MARKDOWN_SUFFIX) for operation in manifest.operations
    }
    if manifest.config is not None:
        keys.add((manifest.config.payload_sha256, _YAML_SUFFIX))
    return keys


def _resolve_external_manifest(manifest_path: Path, vault_root: Path) -> tuple[Path, Path]:
    if not manifest_path.is_absolute():
        raise OrganizationManifestError("bundle_path_invalid", "manifest_path must be absolute")
    _reject_external_ads_or_unc(manifest_path)
    if manifest_path.suffix != _MANIFEST_SUFFIX:
        raise OrganizationManifestError(
            "bundle_path_invalid",
            "manifest_path must end with '.json'",
        )
    try:
        resolved_manifest = assert_path_chain_without_links(manifest_path).resolve()
    except (FileNotFoundError, LinkedPathError, OSError) as exc:
        raise OrganizationManifestError(
            "bundle_path_invalid",
            f"Manifest path is missing, linked, or unreadable: {exc}",
        ) from exc
    if not resolved_manifest.is_file():
        raise OrganizationManifestError(
            "bundle_path_invalid",
            "manifest_path is not a regular file",
        )
    resolved_vault = _resolve_plain_vault_root(vault_root)
    bundle_root = resolved_manifest.parent
    if (
        is_within(resolved_manifest, resolved_vault)
        or is_within(bundle_root, resolved_vault)
        or is_within(resolved_vault, bundle_root)
    ):
        raise OrganizationManifestError(
            "bundle_path_invalid",
            "organization bundle must be outside vault",
        )
    return resolved_manifest, bundle_root


def _parse_manifest(manifest_bytes: bytes) -> OrganizationManifest:
    manifest_text = _decode_utf8(manifest_bytes, label="organization manifest")
    try:
        json.loads(
            manifest_text,
            object_pairs_hook=reject_duplicate_json_keys,
            parse_constant=reject_nonfinite_json_constant,
        )
        return OrganizationManifest.model_validate_json(manifest_text)
    except ValidationError as exc:
        raise OrganizationManifestError(
            "manifest_invalid",
            f"Manifest does not satisfy {ORGANIZATION_MANIFEST_SCHEMA}: "
            f"{describe_validation_error(exc)}",
        ) from exc
    except (json.JSONDecodeError, ValueError) as exc:
        raise OrganizationManifestError(
            "manifest_invalid",
            f"Manifest does not satisfy {ORGANIZATION_MANIFEST_SCHEMA}: {exc}",
        ) from exc


def _resolve_payload_root(bundle_root: Path) -> Path:
    payload_root = bundle_root / _PAYLOAD_DIRECTORY_NAME
    try:
        payload_root = assert_path_chain_without_links(payload_root)
    except (FileNotFoundError, LinkedPathError, OSError) as exc:
        raise OrganizationManifestError(
            "bundle_path_invalid",
            f"Payload directory is missing, linked, or unreadable: {exc}",
        ) from exc
    if not payload_root.is_dir():
        raise OrganizationManifestError(
            "bundle_path_invalid",
            "payloads sibling is not a directory",
        )
    return payload_root


def _assert_exact_payload_set(
    payload_root: Path,
    referenced: set[tuple[str, PayloadSuffix]],
) -> None:
    expected_names = {f"{digest}{suffix}" for digest, suffix in referenced}
    try:
        actual_names = {entry.name for entry in payload_root.iterdir()}
    except OSError as exc:
        raise OrganizationManifestError(
            "bundle_path_invalid",
            f"Cannot enumerate payload directory: {exc}",
        ) from exc
    if actual_names != expected_names:
        missing = sorted(expected_names - actual_names)
        unreferenced = sorted(actual_names - expected_names)
        raise OrganizationManifestError(
            "payload_set_mismatch",
            f"Payload set mismatch; missing={missing}, unreferenced={unreferenced}",
        )


def _load_payload_set(
    payload_root: Path,
    referenced: set[tuple[str, PayloadSuffix]],
) -> tuple[dict[tuple[str, PayloadSuffix], OrganizationPayload], int]:
    payloads: dict[tuple[str, PayloadSuffix], OrganizationPayload] = {}
    total_payload_bytes = 0
    for digest, suffix in sorted(referenced):
        payload_path = payload_root / f"{digest}{suffix}"
        try:
            payload_path = assert_path_chain_without_links(payload_path, anchor=payload_root)
        except (FileNotFoundError, LinkedPathError, OSError) as exc:
            raise OrganizationManifestError(
                "bundle_path_invalid",
                f"Payload path is missing, linked, or unreadable: {exc}",
            ) from exc
        if not payload_path.is_file():
            raise OrganizationManifestError(
                "bundle_path_invalid",
                f"Payload is not a regular file: {payload_path.name}",
            )
        raw_bytes = _read_bounded_bytes(
            payload_path,
            limit=MAX_PAYLOAD_BYTES,
            label=f"payload {payload_path.name}",
        )
        total_payload_bytes += len(raw_bytes)
        if total_payload_bytes > MAX_TOTAL_PAYLOAD_BYTES:
            raise OrganizationManifestError(
                "bundle_limit_exceeded",
                f"Payload set exceeds {MAX_TOTAL_PAYLOAD_BYTES} bytes",
            )
        actual_digest = sha256_bytes(raw_bytes)
        if actual_digest != digest:
            raise OrganizationManifestError(
                "payload_hash_mismatch",
                f"Payload hash mismatch for {payload_path.name}; got {actual_digest}",
            )
        payloads[(digest, suffix)] = OrganizationPayload(
            sha256=digest,
            path=payload_path,
            raw_bytes=raw_bytes,
            text=_decode_utf8(raw_bytes, label=f"payload {payload_path.name}"),
            suffix=suffix,
        )
    return payloads, total_payload_bytes


def load_organization_bundle(manifest_path: Path, *, vault_root: Path) -> OrganizationBundle:
    """Authenticate one external manifest and every referenced payload.

    This phase deliberately does not inspect operation source or target state.
    A transaction layer can therefore check its committed marker by
    ``manifest_sha256`` before deciding whether live preconditions still need
    validation on an idempotent retry.

    Args:
        manifest_path: Absolute path to the JSON manifest outside the vault.
        vault_root: Vault that must not contain the bundle.

    Returns:
        The immutable authenticated bundle.

    Raises:
        OrganizationManifestError: If any path, size, schema, encoding, hash,
            reference, payload identity, or configuration constraint fails.
    """
    resolved_manifest, bundle_root = _resolve_external_manifest(manifest_path, vault_root)
    manifest_bytes = _read_bounded_bytes(
        resolved_manifest,
        limit=MAX_MANIFEST_BYTES,
        label="organization manifest",
    )
    manifest = _parse_manifest(manifest_bytes)
    payload_root = _resolve_payload_root(bundle_root)
    referenced = _referenced_payload_keys(manifest)
    _assert_exact_payload_set(payload_root, referenced)
    payloads, total_payload_bytes = _load_payload_set(payload_root, referenced)

    for operation in manifest.operations:
        _validate_payload_identity(
            payloads[(operation.payload_sha256, MARKDOWN_SUFFIX)],
            operation.result,
        )
    if manifest.config is not None:
        _validate_config_payload(payloads[(manifest.config.payload_sha256, _YAML_SUFFIX)])

    payload_signature = [
        {"sha256": digest, "size": len(payloads[(digest, suffix)].raw_bytes), "suffix": suffix}
        for digest, suffix in sorted(payloads)
    ]
    return OrganizationBundle(
        manifest_path=resolved_manifest,
        bundle_root=bundle_root,
        manifest_bytes=manifest_bytes,
        manifest_sha256=sha256_bytes(manifest_bytes),
        payload_set_sha256=sha256_bytes(canonical_json_bytes(payload_signature)),
        manifest=manifest,
        payloads=MappingProxyType(payloads),
        total_payload_bytes=total_payload_bytes,
    )


def _effective_scope_memory_root(
    scope: VaultScope | None,
    memory_root: Path | None = None,
) -> Path | None:
    if memory_root is not None:
        return memory_root.expanduser().resolve()
    raw = getattr(scope, "memory_root", None)
    if isinstance(raw, Path):
        return raw.expanduser().resolve()
    return None


def _root_for_rel_path(
    vault_root: Path,
    rel_path: str,
    scope: VaultScope | None = None,
    *,
    memory_root: Path | None = None,
) -> Path:
    effective_mem = _effective_scope_memory_root(scope, memory_root)
    if effective_mem is None:
        return vault_root
    normalized = rel_path.strip().replace("\\", "/").lstrip("/")
    if (
        normalized.casefold() == SIDECAR_DIR_NAME.casefold()
        or normalized.casefold().startswith(f"{SIDECAR_DIR_NAME.casefold()}/")
        or is_memory_root_rel_path(normalized)
    ):
        return effective_mem
    return vault_root


def _resolve_scoped_path(
    vault_root: Path,
    rel_path: str,
    scope: VaultScope,
    *,
    access: Literal["read", "write"],
    allow_missing: bool,
    memory_root: Path | None = None,
) -> Path:
    target_root = _root_for_rel_path(vault_root, rel_path, scope, memory_root=memory_root)
    lexical = target_root / PurePosixPath(rel_path)
    try:
        unlinked = assert_path_chain_without_links(
            lexical,
            anchor=target_root,
            allow_missing=allow_missing,
        )
        scoped = scope.authorize_rel_path(rel_path, access)
        confined = assert_within_paths(scoped, [target_root], kind=access)
    except (FileNotFoundError, LinkedPathError, OSError, PathConfinementError, RuntimeError) as exc:
        raise OrganizationManifestError(
            "vault_path_invalid",
            f"Vault path is linked, inaccessible, or outside scope: {rel_path!r}: {exc}",
        ) from exc
    resolved_lexical = unlinked.resolve(strict=False)
    if confined != resolved_lexical:
        raise OrganizationManifestError(
            "vault_path_invalid",
            f"Scope redirected vault path {rel_path!r}",
        )
    return confined


def _assert_target_spelling_matches_disk(
    vault_root: Path,
    rel_path: str,
    *,
    scope: VaultScope | None = None,
    include_leaf: bool = False,
) -> None:
    """Refuse a path whose existing folders (and file) are spelled differently on disk.

    On a case-insensitive filesystem ``memory/sub/moved.md`` lands in the folder
    that exists as ``memory/Sub``. The projected report was built from the
    manifest's spelling and the live report from the disk's, so the two never
    matched: the batch committed and then answered ``committed_report_mismatch``
    on every retry. Folders that do not exist yet are created as written.

    ``include_leaf`` also compares the file name, for paths that must already
    exist (a replace target, a move source): ``Item.md`` opens ``item.md`` on
    such a filesystem and the same report divergence follows.
    """
    parts = PurePosixPath(rel_path).parts
    checked = parts if include_leaf else parts[:-1]
    current = _root_for_rel_path(vault_root, rel_path, scope)
    for index, part in enumerate(checked):
        candidate = current / part
        is_leaf = index == len(parts) - 1
        if not (candidate.exists() if is_leaf else candidate.is_dir()):
            return
        try:
            names = [entry.name for entry in current.iterdir()]
        except OSError as exc:
            raise OrganizationManifestError(
                "vault_path_invalid", f"Cannot inspect folder {current}: {exc}"
            ) from exc
        if part not in names:
            on_disk = next((name for name in names if name.casefold() == part.casefold()), part)
            kind = "file" if is_leaf else "folder"
            raise OrganizationManifestError(
                "target_case_mismatch",
                f"Path {rel_path!r} names {kind} {part!r}, which exists on disk as "
                f"{on_disk!r}; spell it as on disk",
            )
        current = candidate


def _resolve_move_source(vault_root: Path, rel_path: str, scope: VaultScope) -> Path:
    """Resolve a move source that must be an admitted note spelled as on disk."""
    source_path = _resolve_scoped_path(
        vault_root,
        rel_path,
        scope,
        access="write",
        allow_missing=False,
    )
    try:
        admitted = scope.authorize_note_rel_path(rel_path)
    except (NoteAdmissionError, PathConfinementError, RuntimeError) as exc:
        raise OrganizationManifestError(
            "source_not_admitted",
            f"Move source is not an admitted note: {rel_path!r}: {exc}",
        ) from exc
    if admitted != source_path:
        raise OrganizationManifestError(
            "vault_path_invalid",
            f"Scope resolved two paths for move source {rel_path!r}",
        )
    _assert_target_spelling_matches_disk(vault_root, rel_path, scope=scope, include_leaf=True)
    return source_path


def _assert_no_target_folder_case_conflict(
    resolved_operations: Sequence[ResolvedOrganizationOperation],
) -> None:
    """Refuse two targets whose new parent folders differ only by case or Unicode form.

    A folder that does not exist yet is created as spelled, so two spellings in one
    bundle would create two folders on a case-sensitive filesystem and one, under the
    first spelling to land, on a folding one: the projected report and the live one
    could not agree. Folders that already exist are checked against the disk
    elsewhere, so only the not-yet-existing prefixes are compared here.
    """
    seen: dict[str, str] = {}
    for resolved in resolved_operations:
        parts = PurePosixPath(resolved.operation.target).parts
        for depth in range(1, len(parts)):
            folder = resolved.target_path.parents[len(parts) - 1 - depth]
            if folder.exists():
                continue
            spelling = PurePosixPath(*parts[:depth]).as_posix()
            key = unicodedata.normalize("NFC", spelling).casefold()
            previous = seen.setdefault(key, spelling)
            if previous != spelling:
                raise OrganizationManifestError(
                    "target_folder_case_conflict",
                    f"New target folders {previous!r} and {spelling!r} differ only by case "
                    "or Unicode form; spell them the same way",
                )


def _assert_absent_case_insensitive(path: Path) -> None:
    if path.exists() or path.is_symlink():
        raise OrganizationManifestError(
            "target_not_absent",
            f"Exact-create target already exists: {path}",
        )
    parent = path.parent
    if not parent.is_dir():
        return
    try:
        collision = next(
            (entry for entry in parent.iterdir() if entry.name.casefold() == path.name.casefold()),
            None,
        )
    except OSError as exc:
        raise OrganizationManifestError(
            "vault_path_invalid",
            f"Cannot inspect target parent {parent}: {exc}",
        ) from exc
    if collision is not None:
        raise OrganizationManifestError(
            "target_not_absent",
            f"Case-insensitive target collision: {collision}",
        )


def _sidecar_identity_for(
    rel_path: str,
    target_path: Path,
    vault_root: Path,
    sidecar_ids: Mapping[str, str],
    *,
    scope: VaultScope | None = None,
) -> str | None:
    """Return the sidecar identity the reader resolves for this note, or ``None``.

    The reader looks the sidecar up by the exact key of the physical path, and
    the batch records that same physical path in its receipt. Adoption is
    therefore offered only when the manifest spells the target exactly as the
    file exists on disk (a case-insensitive filesystem would otherwise resolve
    ``Replace.md`` to ``replace.md`` and the commit would find no identity),
    and only for the exact sidecar key: a case or spelling variant (``./``,
    ``//``) never gave the note its identity and must not give it one now.
    """
    target_root = _root_for_rel_path(vault_root, rel_path, scope)
    try:
        physical = target_path.resolve(strict=True).relative_to(target_root).as_posix()
    except (OSError, ValueError):
        return None
    if physical != rel_path:
        return None
    return sidecar_ids.get(rel_path)


def _read_expected_note(
    path: Path,
    *,
    expected_sha256: str,
    expected_identity: ExistingNoteIdentity,
    sidecar_identity: str | None = None,
) -> None:
    if not path.is_file():
        raise OrganizationManifestError("source_missing", f"Exact source is not a file: {path}")
    raw_bytes = _read_bounded_bytes(
        path,
        limit=MAX_PAYLOAD_BYTES,
        label=f"source note {path}",
    )
    actual_sha256 = sha256_bytes(raw_bytes)
    if actual_sha256 != expected_sha256:
        raise OrganizationManifestError(
            "source_hash_mismatch",
            f"Source hash mismatch for {path}; expected {expected_sha256}, got {actual_sha256}",
        )
    text = _decode_utf8(raw_bytes, label=f"source {path}")
    try:
        metadata, _body = parse_organization_note_strict(text)
    except (FrontmatterError, ValueError) as exc:
        raise OrganizationManifestError(
            "source_identity_invalid",
            f"Cannot parse source identity {path}: {exc}",
        ) from exc
    source_id = metadata.get("id")
    if (
        source_id is None
        and sidecar_identity is not None
        and sidecar_identity == expected_identity.id
    ):
        # Identity adoption: the vault knows this note only through its sidecar
        # mapping. The manifest names that identity, the payload carries it in
        # frontmatter, and the note keeps the id it always had in the index.
        source_id = sidecar_identity
    if not isinstance(source_id, str):
        # Absent without a matching sidecar identity, or present but not a
        # string: the batch would refuse either at commit, so refuse here.
        raise OrganizationManifestError(
            "source_identity_invalid",
            f"Source note has no frontmatter id: {path}",
        )
    actual_identity = ExistingNoteIdentity(
        id=source_id,
        aliases=tuple(coerce_string_list(metadata.get("aliases"))),
    )
    if actual_identity != expected_identity:
        raise OrganizationManifestError(
            "source_identity_mismatch",
            f"Source identity mismatch for {path}",
        )


def _read_live_config(
    path: Path,
) -> tuple[bytes, dict[str, object], VaultConfig]:
    if not path.is_file():
        raise OrganizationManifestError("source_missing", f"VAULT.yaml is not a file: {path}")
    raw_bytes = _read_bounded_bytes(
        path,
        limit=MAX_PAYLOAD_BYTES,
        label="live VAULT.yaml",
    )
    text = _decode_utf8(raw_bytes, label="live VAULT.yaml")
    document, config = parse_organization_config_document(text, label="live VAULT.yaml")
    return raw_bytes, document, config


def _active_organization_scope(config: VaultConfig, *, label: str) -> str:
    organization = config.organization
    if organization is None or not organization.rules or organization.scope is None:
        raise OrganizationManifestError(
            "organization_scope_missing",
            f"{label} must declare active organization rules and a scope",
        )
    scope = organization.scope
    try:
        validate_organization_directory_rel_path(
            scope,
            label=f"{label} organization.scope",
        )
    except ValueError as exc:
        raise OrganizationManifestError(
            "organization_scope_invalid",
            str(exc),
        ) from exc
    return scope


def _compare_config_scope(
    before: Mapping[str, object],
    after: Mapping[str, object],
) -> None:
    before_without_organization = {
        key: value for key, value in before.items() if key != "organization"
    }
    after_without_organization = {
        key: value for key, value in after.items() if key != "organization"
    }
    if not _yaml_values_equal_exact(
        before_without_organization,
        after_without_organization,
    ):
        raise OrganizationManifestError(
            "config_scope_violation",
            "VAULT.yaml payload may change only the top-level organization field",
        )


def _yaml_values_equal_exact(before: object, after: object) -> bool:
    """Compare parsed YAML without Python's cross-type scalar equality."""
    if type(before) is not type(after):
        return False
    if isinstance(before, dict) and isinstance(after, dict):
        return before.keys() == after.keys() and all(
            _yaml_values_equal_exact(value, after[key]) for key, value in before.items()
        )
    if isinstance(before, list) and isinstance(after, list):
        return len(before) == len(after) and all(
            _yaml_values_equal_exact(left, right) for left, right in zip(before, after, strict=True)
        )
    return bool(before == after)


def _read_vault_id_mapping(path: Path, *, vault_root: Path) -> tuple[bytes, dict[str, str]]:
    """Read one sidecar through the shared strict reader; a missing file is an empty mapping."""
    if not path.exists() and not path.is_symlink():
        return b"", {}
    safe_path = assert_path_chain_without_links(path, anchor=vault_root)
    return read_ulid_sidecar_strict(safe_path, max_bytes=MAX_PAYLOAD_BYTES)


def _load_vault_id_state(
    vault_root: Path,
    *,
    scope: VaultScope | None = None,
) -> tuple[bytes, dict[str, str], bytes, dict[str, str], dict[str, str]]:
    sidecar_root = _effective_scope_memory_root(scope) or vault_root
    sidecar = sidecar_root / ".datacron" / ULID_SIDECAR_FILENAME
    migrated = sidecar_root / ".datacron" / MIGRATED_ULID_SIDECAR_FILENAME
    try:
        primary_bytes, primary = _read_vault_id_mapping(sidecar, vault_root=sidecar_root)
        migrated_bytes, migrated_values = _read_vault_id_mapping(
            migrated,
            vault_root=sidecar_root,
        )
    except (LinkedPathError, OSError, ValueError, json.JSONDecodeError) as exc:
        raise OrganizationManifestError(
            "identity_inventory_invalid",
            f"Cannot read vault ULID identity mappings: {exc}",
        ) from exc
    merged = dict(primary)
    merged.update(migrated_values)
    return primary_bytes, primary, migrated_bytes, migrated_values, merged


def _scope_excludes_folder(scope: VaultScope) -> Callable[[str], bool]:
    policy = getattr(scope, "admission_policy", None)
    if isinstance(policy, NoteAdmissionPolicy):
        return policy.excludes_folder
    return lambda _name: False


def _assert_target_admitted_as_spelled(scope: VaultScope, vault_root: Path, rel_path: str) -> None:
    """Reject a target the note policy excludes or whose folders differ from disk."""
    _assert_target_note_admitted(scope, rel_path)
    _assert_target_spelling_matches_disk(vault_root, rel_path, scope=scope)


def _assert_target_note_admitted(scope: VaultScope, rel_path: str) -> None:
    """Reject exact-create targets excluded by the canonical note policy."""
    policy = getattr(scope, "admission_policy", None)
    if not isinstance(policy, NoteAdmissionPolicy):
        return
    parts = PurePosixPath(rel_path).parts
    if any(
        part.startswith(".") or policy.excludes_folder(part) for part in parts[:-1]
    ) or policy.excludes_file(parts[-1]):
        raise OrganizationManifestError(
            "target_not_admitted",
            f"Operation target is not admitted by note admission policy: {rel_path!r}",
        )


def _effective_scope_extra_read_vaults(scope: VaultScope | None) -> dict[str, Path]:
    if scope is None:
        return {}
    extra = getattr(scope, "extra_read_vaults", None)
    if isinstance(extra, Mapping):
        return {
            str(prefix): Path(root)
            for prefix, root in extra.items()
            if isinstance(prefix, str) and isinstance(root, Path)
        }
    return {}


def _rel_path_for_admitted_path(
    path: Path,
    *,
    vault_root: Path,
    scope: VaultScope | None = None,
) -> str:
    for prefix, extra_root in _effective_scope_extra_read_vaults(scope).items():
        if path.is_relative_to(extra_root):
            return PurePosixPath(prefix, *path.relative_to(extra_root).parts).as_posix()
    mem_root = _effective_scope_memory_root(scope)
    if mem_root is not None and path.is_relative_to(mem_root):
        return path.relative_to(mem_root).as_posix()
    return path.relative_to(vault_root).as_posix()


def _initial_admitted_roots(
    vault_root: Path,
    mem_root: Path | None,
    extra_read_vaults: Mapping[str, Path],
) -> list[tuple[Path, Path]]:
    roots: list[tuple[Path, Path]] = [(vault_root, vault_root)]
    if mem_root is not None:
        for subfolder in MEMORY_ROOT_SUBFOLDERS:
            mem_subdir = mem_root / subfolder
            try:
                unlinked_mem = assert_path_chain_without_links(
                    mem_subdir,
                    anchor=mem_root,
                    allow_missing=True,
                )
            except (FileNotFoundError, LinkedPathError, OSError) as exc:
                raise OrganizationManifestError(
                    "vault_path_invalid",
                    f"Linked or unreadable memory directory: {exc}",
                ) from exc
            if unlinked_mem.is_dir():
                roots.append((mem_root, unlinked_mem))
    for extra_root in extra_read_vaults.values():
        # A mount is somebody else's tree, read the way the reader reads it: a link
        # or an unreadable root is skipped, not a reason to refuse every manifest.
        try:
            unlinked_extra = assert_path_chain_without_links(
                extra_root,
                anchor=extra_root,
                allow_missing=True,
            )
        except (FileNotFoundError, LinkedPathError, OSError) as exc:
            _LOGGER.info("Skipping mounted vault %s in the identity inventory: %s", extra_root, exc)
            continue
        if unlinked_extra.is_dir():
            roots.append((extra_root, unlinked_extra))
    return roots


def _is_masked_docs_root_entry(
    entry_name: str,
    *,
    anchor_root: Path,
    directory: Path,
    vault_root: Path,
    mem_root: Path | None,
    extra_folded: set[str],
) -> bool:
    if anchor_root != vault_root or directory != vault_root:
        return False
    if mem_root is not None and is_memory_root_folder(entry_name):
        return True
    return unicodedata.normalize("NFC", entry_name).casefold() in extra_folded


def _unlinked_inventory_entry(entry: Path, *, anchor_root: Path, lenient: bool) -> Path | None:
    """Return the entry without links, or ``None`` when a mount entry is to be skipped."""
    try:
        return assert_path_chain_without_links(entry, anchor=anchor_root)
    except (FileNotFoundError, LinkedPathError, OSError) as exc:
        if lenient:
            _LOGGER.debug("Skipping mounted entry %s: %s", entry, exc)
            return None
        raise OrganizationManifestError(
            "vault_path_invalid",
            f"Linked or unreadable vault entry: {exc}",
        ) from exc


def _admitted_inventory_note(
    unlinked: Path,
    *,
    vault_root: Path,
    scope: VaultScope,
    lenient: bool,
) -> Path | None:
    """Return the note when the scope admits it, ``None`` when it is not a note to keep."""
    rel_path = _rel_path_for_admitted_path(unlinked, vault_root=vault_root, scope=scope)
    try:
        admitted = scope.authorize_note_rel_path(rel_path)
    except NoteAdmissionError:
        return None
    except (PathConfinementError, RuntimeError, OSError) as exc:
        if lenient:
            _LOGGER.debug("Skipping mounted note %s: %s", rel_path, exc)
            return None
        raise OrganizationManifestError(
            "source_not_admitted",
            f"Cannot authorize admitted note {rel_path!r}: {exc}",
        ) from exc
    if admitted != unlinked.resolve():
        if lenient:
            return None
        raise OrganizationManifestError(
            "vault_path_invalid",
            f"Scope redirected admitted note {rel_path!r}",
        )
    return unlinked


def _collect_admitted_note_paths(vault_root: Path, scope: VaultScope) -> tuple[Path, ...]:
    mem_root = _effective_scope_memory_root(scope)
    extra_read_vaults = _effective_scope_extra_read_vaults(scope)
    mount_roots = frozenset(extra_read_vaults.values())
    extra_folded = {unicodedata.normalize("NFC", prefix).casefold() for prefix in extra_read_vaults}
    pending = _initial_admitted_roots(vault_root, mem_root, extra_read_vaults)

    discovered: list[Path] = []
    excludes_folder = _scope_excludes_folder(scope)
    while pending:
        anchor_root, directory = pending.pop()
        # A mount is read the way the reader reads it: whatever cannot be read is
        # skipped. Only the vault's own tree refuses a manifest.
        lenient = anchor_root in mount_roots
        try:
            entries = tuple(directory.iterdir())
        except OSError as exc:
            if lenient:
                _LOGGER.info("Skipping unreadable mounted directory %s: %s", directory, exc)
                continue
            raise OrganizationManifestError(
                "source_unreadable",
                f"Cannot enumerate vault directory {directory}: {exc}",
            ) from exc
        for entry in entries:
            if _is_masked_docs_root_entry(
                entry.name,
                anchor_root=anchor_root,
                directory=directory,
                vault_root=vault_root,
                mem_root=mem_root,
                extra_folded=extra_folded,
            ):
                continue
            unlinked = _unlinked_inventory_entry(entry, anchor_root=anchor_root, lenient=lenient)
            if unlinked is None:
                continue
            if unlinked.is_dir():
                if entry.name.startswith(".") or excludes_folder(entry.name):
                    continue
                pending.append((anchor_root, unlinked))
                continue
            if not unlinked.is_file() or unlinked.suffix.casefold() != MARKDOWN_SUFFIX:
                continue
            note = _admitted_inventory_note(
                unlinked, vault_root=vault_root, scope=scope, lenient=lenient
            )
            if note is not None:
                discovered.append(note)
    return tuple(
        sorted(
            discovered,
            key=lambda path: _rel_path_for_admitted_path(path, vault_root=vault_root, scope=scope),
        )
    )


def _read_projected_identity(
    path: Path,
    *,
    vault_root: Path,
    scope: VaultScope | None = None,
    id_mappings: Mapping[str, str],
    mounted: bool = False,
) -> _ProjectedIdentity:
    rel_path = _rel_path_for_admitted_path(path, vault_root=vault_root, scope=scope)
    try:
        raw_bytes = _read_bounded_bytes(
            path,
            limit=MAX_INVENTORY_NOTE_BYTES,
            label=f"admitted note {rel_path}",
        )
        text = raw_bytes.decode("utf-8", errors="strict")
        metadata, body = parse_organization_note_strict(text)
    except OrganizationManifestError as exc:
        if exc.code != "bundle_limit_exceeded":
            raise
        # Say which note and which rule. Folded into identity_inventory_invalid,
        # a size refusal read as a corrupt inventory and sent the operator looking
        # for the wrong thing.
        raise OrganizationManifestError(
            "admitted_note_too_large",
            f"Admitted note {rel_path!r} exceeds the identity-inventory size limit "
            f"of {MAX_INVENTORY_NOTE_BYTES} bytes: {exc}",
        ) from exc
    except (OSError, UnicodeDecodeError, FrontmatterError, ValueError) as exc:
        raise OrganizationManifestError(
            "identity_inventory_invalid",
            f"Cannot read projected identity for {rel_path!r}: {exc}",
        ) from exc
    frontmatter_id = metadata.get("id")
    note_id = (
        frontmatter_id
        if isinstance(frontmatter_id, str) and len(frontmatter_id) == NOTE_ID_LENGTH
        else id_mappings.get(rel_path, derive_note_id(rel_path))
    )
    return _ProjectedIdentity(
        rel_path=rel_path,
        note_id=note_id,
        frontmatter_id=frontmatter_id if isinstance(frontmatter_id, str) else None,
        title=resolve_note_title(
            metadata,
            body,
            path,
            h1_pattern=H1_PATTERN,
            empty_h1_falls_back=True,
        ),
        aliases=tuple(coerce_string_list(metadata.get("aliases"), keep_empty_scalar=True)),
        snapshot=snapshot_note(rel_path, len(raw_bytes), metadata, body),
        sha256=sha256_bytes(raw_bytes),
        mounted=mounted,
    )


def _inventory_admitted_identities(
    vault_root: Path,
    scope: VaultScope,
    id_mappings: Mapping[str, str],
) -> dict[str, _ProjectedIdentity]:
    identities: dict[str, _ProjectedIdentity] = {}
    mount_roots = tuple(_effective_scope_extra_read_vaults(scope).values())
    for path in _collect_admitted_note_paths(vault_root, scope):
        mounted = any(path.is_relative_to(root) for root in mount_roots)
        try:
            identity = _read_projected_identity(
                path,
                vault_root=vault_root,
                scope=scope,
                id_mappings=id_mappings,
                mounted=mounted,
            )
        except OrganizationManifestError as exc:
            if not mounted:
                raise
            # Mount content is not under this vault's locks and not this vault's
            # to repair: a note the reader would tolerate must not block a manifest.
            _LOGGER.info("Skipping unreadable mounted note %s: %s", path, exc)
            continue
        normalized = PurePosixPath(identity.rel_path).as_posix().casefold()
        existing = identities.get(normalized)
        if existing is not None:
            if mounted or existing.mounted:
                # The vault's own note always survives a collision with a mount's.
                kept, dropped = (existing, identity) if mounted else (identity, existing)
                identities[normalized] = kept
                _LOGGER.info(
                    "Skipping mounted note %s: case-colliding with %s",
                    dropped.rel_path,
                    kept.rel_path,
                )
                continue
            raise OrganizationManifestError(
                "vault_path_collision",
                f"Case-insensitive admitted note collision: "
                f"{existing.rel_path!r}, {identity.rel_path!r}",
            )
        identities[normalized] = identity
    return identities


def _identity_from_payload(
    operation: OrganizationOperation,
    payload: OrganizationPayload,
) -> _ProjectedIdentity:
    try:
        metadata, body = parse_organization_note_strict(payload.text)
    except (FrontmatterError, ValueError) as exc:
        raise OrganizationManifestError(
            "payload_identity_invalid",
            f"Cannot parse result identity for {operation.target!r}: {exc}",
        ) from exc
    raw_frontmatter_id = metadata.get("id")
    frontmatter_id = raw_frontmatter_id if isinstance(raw_frontmatter_id, str) else None
    return _ProjectedIdentity(
        rel_path=operation.target,
        note_id=operation.result.id,
        frontmatter_id=frontmatter_id,
        title=resolve_note_title(
            metadata,
            body,
            Path(operation.target),
            h1_pattern=H1_PATTERN,
            empty_h1_falls_back=True,
        ),
        aliases=operation.result.aliases,
        snapshot=snapshot_note(operation.target, len(payload.raw_bytes), metadata, body),
        sha256=payload.sha256,
    )


def _normalized_sidecar_mappings(
    mappings: Mapping[str, str],
) -> dict[str, tuple[str, str]]:
    normalized: dict[str, tuple[str, str]] = {}
    for path, note_id in mappings.items():
        key = _filesystem_path_key(PurePosixPath(path).as_posix())
        if key in normalized:
            raise OrganizationManifestError(
                "identity_inventory_invalid",
                f"ULID sidecar has a case-colliding path: {path!r}",
            )
        normalized[key] = (path, note_id)
    return normalized


def _derive_identity_sidecar_update(
    *,
    vault_root: Path,
    operations: tuple[ResolvedOrganizationOperation, ...],
    primary_bytes: bytes,
    primary: Mapping[str, str],
    migrated: Mapping[str, str],
    external_payload_bytes: int,
    primary_was_canonicalized: bool = False,
) -> tuple[Path, str | None, bytes | None, str | None]:
    """Derive one exact journaled after-image for canonicalization and moves."""
    updated = dict(primary)
    normalized_primary = _normalized_sidecar_mappings(primary)
    normalized_migrated = _normalized_sidecar_mappings(migrated)
    changed = primary_was_canonicalized
    for resolved in operations:
        operation = resolved.operation
        if not isinstance(operation, MoveReplaceExactOperation):
            continue
        source_key = _filesystem_path_key(PurePosixPath(operation.source).as_posix())
        target_key = _filesystem_path_key(PurePosixPath(operation.target).as_posix())
        if source_key in normalized_migrated:
            raise OrganizationManifestError(
                "sidecar_migrated_move_unsupported",
                f"move source is reserved by migrated ULID sidecar: {operation.source!r}",
            )
        source_mapping = normalized_primary.get(source_key)
        if source_mapping is None:
            continue
        source_path, mapped_id = source_mapping
        if mapped_id != operation.expected.id:
            raise OrganizationManifestError(
                "sidecar_identity_mismatch",
                f"move source sidecar identity differs from manifest: {operation.source!r}",
            )
        if target_key in normalized_primary or target_key in normalized_migrated:
            raise OrganizationManifestError(
                "sidecar_identity_conflict",
                f"move target already has a sidecar identity: {operation.target!r}",
            )
        del updated[source_path]
        updated[operation.target] = mapped_id
        normalized_primary.pop(source_key)
        normalized_primary[target_key] = (operation.target, mapped_id)
        changed = True
    sidecar_path = vault_root / ".datacron" / ULID_SIDECAR_FILENAME
    before_sha256 = sha256_bytes(primary_bytes) if primary_bytes else None
    if not changed:
        return sidecar_path, before_sha256, None, None
    if before_sha256 is None:
        raise OrganizationManifestError(
            "identity_inventory_invalid",
            "derived ULID sidecar migration has no exact baseline",
        )
    after_bytes = (json.dumps(updated, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode(
        "utf-8"
    )
    if len(after_bytes) > MAX_PAYLOAD_BYTES:
        raise OrganizationManifestError(
            "bundle_limit_exceeded",
            "derived ULID sidecar payload exceeds the per-payload limit",
        )
    if external_payload_bytes + len(after_bytes) > MAX_TOTAL_PAYLOAD_BYTES:
        raise OrganizationManifestError(
            "bundle_limit_exceeded",
            "external and derived payloads exceed the total payload limit",
        )
    return (
        sidecar_path,
        before_sha256,
        after_bytes,
        sha256_bytes(after_bytes),
    )


def _sidecar_ids_by_note_id(
    normalized: Mapping[str, tuple[str, str]],
) -> dict[str, tuple[str, str]]:
    """Index the sidecar by note id so a collision is a lookup, not a scan.

    Two entries can carry the same id only if the sidecar is already
    inconsistent; the first wins here, and the caller reports the path it
    names, which is what the scan it replaces also did.
    """
    index: dict[str, tuple[str, str]] = {}
    for mapped_key, (mapped_path, mapped_id) in normalized.items():
        index.setdefault(mapped_id.casefold(), (mapped_key, mapped_path))
    return index


def _validate_sidecar_operation_identity(
    operation: OrganizationOperation,
    normalized: Mapping[str, tuple[str, str]],
    by_note_id: Mapping[str, tuple[str, str]],
) -> None:
    """Prevent stale sidecar moves and vault-wide sidecar ID reuse.

    The normalized mapping is built once for the whole bundle and the id index
    with it. Each call used to rebuild the mapping from the sidecar and then
    scan it end to end looking for a colliding id, so a bundle at the schema
    maximum of 512 operations did both 512 times over every entry of the
    vault's sidecar, for work whose inputs never change during the loop.
    """
    target_key = _filesystem_path_key(PurePosixPath(operation.target).as_posix())
    if isinstance(operation, (CreateExactOperation, MoveReplaceExactOperation)) and (
        target_key in normalized
    ):
        raise OrganizationManifestError(
            "sidecar_identity_conflict",
            f"Exact-create target has a reserved sidecar identity: {operation.target!r}",
        )
    source_key = (
        _filesystem_path_key(PurePosixPath(operation.source).as_posix())
        if isinstance(operation, MoveReplaceExactOperation)
        else None
    )
    reserved = by_note_id.get(operation.result.id.casefold())
    if reserved is not None:
        mapped_key, mapped_path = reserved
        replaced_in_place = (
            isinstance(operation, ReplaceExactOperation) and mapped_key == target_key
        ) or (isinstance(operation, MoveReplaceExactOperation) and mapped_key == source_key)
        if not replaced_in_place:
            raise OrganizationManifestError(
                "result_id_collision",
                f"Projected note id {operation.result.id!r} is reserved by sidecar path "
                f"{mapped_path!r}",
            )


def _assert_no_projected_id_collision(
    projected: Mapping[str, _ProjectedIdentity],
    result_items: list[_ProjectedIdentity],
) -> None:
    """Refuse two projected notes sharing one id, unless only a mount is involved.

    A mount's own duplicates are not this manifest's to refuse. A result taking a
    mount note's id still is: the reader would serve two notes under one identity.
    """
    result_note_ids = {item.note_id.casefold() for item in result_items}
    ids: dict[str, _ProjectedIdentity] = {}
    for item in projected.values():
        normalized_id = item.note_id.casefold()
        previous = ids.get(normalized_id)
        if previous is not None and previous.rel_path != item.rel_path:
            if (previous.mounted or item.mounted) and normalized_id not in result_note_ids:
                if previous.mounted and not item.mounted:
                    # Keep the vault's own note: two of them sharing the id are
                    # still refused when the next one shows up.
                    ids[normalized_id] = item
                continue
            raise OrganizationManifestError(
                "result_id_collision",
                f"Projected note id {item.note_id!r} collides between "
                f"{previous.rel_path!r} and {item.rel_path!r}",
            )
        ids[normalized_id] = item


def _validate_projected_identities(
    live: Mapping[str, _ProjectedIdentity],
    operations: tuple[ResolvedOrganizationOperation, ...],
    sidecar_ids: Mapping[str, str],
) -> dict[str, _ProjectedIdentity]:
    projected = dict(live)
    normalized = _normalized_sidecar_mappings(sidecar_ids)
    by_note_id = _sidecar_ids_by_note_id(normalized)
    result_items: list[_ProjectedIdentity] = []
    for resolved in operations:
        operation = resolved.operation
        _validate_sidecar_operation_identity(operation, normalized, by_note_id)
        normalized_target = normalize_vault_rel_path(operation.target)
        if isinstance(operation, (CreateExactOperation, MoveReplaceExactOperation)) and (
            normalized_target in projected
        ):
            raise OrganizationManifestError(
                "target_not_absent",
                f"Projected exact-create target collides with admitted note: {operation.target!r}",
            )
        if isinstance(operation, MoveReplaceExactOperation):
            projected.pop(normalize_vault_rel_path(operation.source), None)
        result = _identity_from_payload(operation, resolved.payload)
        projected[normalized_target] = result
        result_items.append(result)

    _assert_no_projected_id_collision(projected, result_items)

    live_items = tuple(live.values())
    live_alias_index = build_tiered_alias_index(
        live_items,
        identity=lambda item: item.note_id,
        title=lambda item: (item.title,),
        stem=lambda item: (item.stem,),
        aliases=lambda item: item.aliases,
        normalize=lambda value: value.strip().lower(),
    )
    projected_items = tuple(projected.values())
    alias_index = build_tiered_alias_index(
        projected_items,
        identity=lambda item: item.note_id,
        title=lambda item: (item.title,),
        stem=lambda item: (item.stem,),
        aliases=lambda item: item.aliases,
        normalize=lambda value: value.strip().lower(),
    )
    result_paths = {item.rel_path.casefold() for item in result_items}
    result_ids = {item.note_id for item in result_items}
    projected_ids = {item.note_id for item in projected_items}
    # The alias check below only covered aliases. Titles and stems outrank them
    # in the reader's index, so a created note titled "target" silently took over
    # [[target]] from an untouched target.md and moved its backlinks, while the
    # same takeover through an alias was refused.
    for key, owner in live_alias_index.items():
        if owner is None or owner in result_ids or owner not in projected_ids:
            continue
        if alias_index.get(key) != owner:
            raise OrganizationManifestError(
                "result_steals_link",
                f"Link [[{key}]] resolves to {owner} today and would resolve elsewhere "
                "after this manifest; give the new note a distinct title",
            )
    for item in projected_items:
        for alias in item.aliases:
            normalized_alias = alias.strip().lower()
            is_result = item.rel_path.casefold() in result_paths
            owned_before = live_alias_index.get(normalized_alias) == item.note_id
            if not is_result and not owned_before:
                continue
            if alias_index.get(normalized_alias) != item.note_id:
                raise OrganizationManifestError(
                    "result_alias_unresolved",
                    f"Projected alias {alias!r} does not resolve to {item.note_id} "
                    f"for {item.rel_path!r}",
                )
    return projected


def _scope_note_rows(
    identities: Mapping[str, _ProjectedIdentity],
    scope_rel_paths: set[str],
) -> list[dict[str, object]]:
    prefixes = tuple(
        f"{_filesystem_path_key(scope_path.rstrip('/'))}/" for scope_path in scope_rel_paths
    )
    selected = [
        item
        for item in identities.values()
        if not item.mounted and _filesystem_path_key(item.rel_path).startswith(prefixes)
    ]
    return [
        {
            "aliases": list(item.aliases),
            "note_id": item.note_id,
            "rel_path": item.rel_path,
            "sha256": item.sha256,
            "size": item.size,
            "title": item.title,
        }
        for item in sorted(selected, key=lambda item: item.rel_path.casefold())
    ]


def _validate_config_precondition(
    bundle: OrganizationBundle,
    *,
    vault_root: Path,
    scope: VaultScope,
) -> tuple[
    Path | None,
    OrganizationPayload | None,
    str,
    set[str],
    dict[str, object] | None,
    VaultConfig,
    bytes,
]:
    live_path = _resolve_scoped_path(
        vault_root,
        _VAULT_CONFIG_REL_PATH,
        scope,
        access="read",
        allow_missing=False,
    )
    live_bytes, live_document, live_config = _read_live_config(live_path)
    before_sha256 = sha256_bytes(live_bytes)
    organization_scope = _active_organization_scope(live_config, label="live VAULT.yaml")
    config = bundle.manifest.config
    if config is None:
        _validate_organization_topology(
            vault_root,
            scope,
            live_config,
            organization_scope,
        )
        return None, None, before_sha256, {organization_scope}, None, live_config, live_bytes
    if config.expected_sha256 != before_sha256:
        raise OrganizationManifestError(
            "source_hash_mismatch",
            "VAULT.yaml hash does not match config expected_sha256",
        )
    payload = bundle.get_payload(config.payload_sha256, _YAML_SUFFIX)
    target_document, target_config = parse_organization_config_document(
        payload.text,
        label=f"VAULT.yaml payload {payload.path.name}",
    )
    _compare_config_scope(live_document, target_document)
    target_scope = _active_organization_scope(target_config, label="target VAULT.yaml")
    if _filesystem_path_key(target_scope) != _filesystem_path_key(organization_scope):
        raise OrganizationManifestError(
            "organization_scope_change_unsupported",
            "organization-apply-v1 does not permit organization.scope changes",
        )
    _validate_organization_topology(vault_root, scope, target_config, target_scope)
    precondition: dict[str, object] = {
        "after_sha256": payload.sha256,
        "before_sha256": config.expected_sha256,
        "kind": "config_replace_exact",
        "target": config.target,
    }
    return (
        live_path,
        payload,
        before_sha256,
        {organization_scope},
        precondition,
        target_config,
        live_bytes,
    )


def _validate_organization_topology(
    vault_root: Path,
    scope: VaultScope,
    config: VaultConfig,
    organization_scope: str,
) -> None:
    scope_path = _resolve_scoped_path(
        vault_root,
        organization_scope,
        scope,
        access="read",
        allow_missing=False,
    )
    if not scope_path.is_dir():
        raise OrganizationManifestError(
            "organization_scope_path_invalid",
            f"organization.scope is not an existing directory: {organization_scope!r}",
        )
    scope_prefix = f"{_filesystem_path_key(organization_scope.rstrip('/'))}/"
    organization = config.organization
    for rule in () if organization is None else organization.rules:
        try:
            validate_organization_directory_rel_path(
                rule.folder,
                label=f"organization rule folder {rule.folder!r}",
            )
        except ValueError as exc:
            raise OrganizationManifestError(
                "organization_rule_path_invalid",
                str(exc),
            ) from exc
        folder_key = _filesystem_path_key(PurePosixPath(rule.folder).as_posix())
        if folder_key != _filesystem_path_key(organization_scope) and not folder_key.startswith(
            scope_prefix
        ):
            raise OrganizationManifestError(
                "organization_rule_outside_scope",
                f"Organization rule folder is outside organization.scope: {rule.folder!r}",
            )
        folder_path = _resolve_scoped_path(
            vault_root,
            rule.folder,
            scope,
            access="read",
            allow_missing=True,
        )
        if folder_path.exists() and not folder_path.is_dir():
            raise OrganizationManifestError(
                "organization_rule_path_invalid",
                f"Organization rule folder is an existing non-directory: {rule.folder!r}",
            )


def _project_scope_notes(
    operations: tuple[OrganizationOperation, ...],
    projected_identities: Mapping[str, _ProjectedIdentity],
    organization: OrganizationConfig | None,
    organization_scope: str,
) -> tuple[OrganizationNoteSnapshot, ...]:
    """Snapshot every projected note inside the scope, after the tag policy gate."""
    _assert_results_satisfy_tag_policy(
        operations,
        projected_identities,
        organization,
        organization_scope,
    )
    return tuple(
        item.snapshot
        for item in sorted(projected_identities.values(), key=lambda value: value.rel_path)
        if not item.mounted
        and _path_belongs_to_organization_scope(item.rel_path, organization_scope)
    )


def _assert_results_satisfy_tag_policy(
    operations: tuple[OrganizationOperation, ...],
    projected_identities: Mapping[str, _ProjectedIdentity],
    organization: OrganizationConfig | None,
    organization_scope: str,
) -> None:
    """Refuse a bundle whose result notes would break the target tag policy.

    Only the manifest's own results are judged: a bundle is not blocked by
    pre-existing notes it does not touch, so an incremental cleanup stays
    possible. Effective tags include inline body tags, exactly as the planner
    aggregates them.
    """
    if organization is None or organization.tags is None:
        return
    failures: list[str] = []
    for operation in operations:
        if not _path_belongs_to_organization_scope(operation.target, organization_scope):
            continue
        item = projected_identities.get(normalize_vault_rel_path(operation.target))
        if item is None:
            continue
        violations = evaluate_tag_policy(item.tags, organization)
        if violations:
            failures.append(f"{operation.target}: {format_violations(violations)}")
    if failures:
        raise OrganizationManifestError(
            TAG_POLICY_ERROR_CODE,
            "Projected result notes break the declared tag policy: " + " | ".join(failures),
        )


def _path_belongs_to_organization_scope(rel_path: str, organization_scope: str) -> bool:
    normalized_path = _filesystem_path_key(PurePosixPath(rel_path).as_posix())
    normalized_scope = _filesystem_path_key(
        PurePosixPath(organization_scope).as_posix().rstrip("/")
    )
    return normalized_path.startswith(f"{normalized_scope}/")


def _assert_operation_organization_scope(
    operation: OrganizationOperation,
    organization_scope: str,
) -> None:
    if not _path_belongs_to_organization_scope(operation.target, organization_scope):
        raise OrganizationManifestError(
            "operation_outside_organization_scope",
            f"Operation target is outside organization.scope: {operation.target!r}",
        )
    if isinstance(operation, MoveReplaceExactOperation) and not _path_belongs_to_organization_scope(
        operation.source,
        organization_scope,
    ):
        raise OrganizationManifestError(
            "operation_outside_organization_scope",
            f"Move source is outside organization.scope: {operation.source!r}",
        )


def _canonicalize_and_project_live_identities(
    live_identities: Mapping[str, _ProjectedIdentity],
    operations: tuple[ResolvedOrganizationOperation, ...],
    primary: Mapping[str, str],
    migrated: Mapping[str, str],
) -> tuple[
    dict[str, str],
    tuple[IdentitySidecarCaseCanonicalization, ...],
    dict[str, _ProjectedIdentity],
]:
    operation_paths = tuple(
        rel_path
        for resolved in operations
        for rel_path in (
            resolved.operation.target,
            *(
                (resolved.operation.source,)
                if isinstance(resolved.operation, MoveReplaceExactOperation)
                else ()
            ),
        )
    )
    canonical_primary, canonicalizations = canonicalize_identity_sidecar_case_collisions(
        primary,
        migrated,
        live_frontmatter_ids={
            item.rel_path: item.frontmatter_id
            for item in live_identities.values()
            if not item.mounted
        },
        live_aliases={
            item.rel_path: item.aliases for item in live_identities.values() if not item.mounted
        },
        operation_paths=operation_paths,
        operation_result_ids=tuple(resolved.operation.result.id for resolved in operations),
        operation_result_aliases=tuple(
            alias for resolved in operations for alias in resolved.operation.result.aliases
        ),
    )
    canonical_merged = dict(canonical_primary)
    canonical_merged.update(migrated)
    projected = _validate_projected_identities(live_identities, operations, canonical_merged)
    return canonical_primary, canonicalizations, projected


def validate_organization_bundle(
    bundle: OrganizationBundle,
    *,
    vault_root: Path,
    scope: VaultScope,
) -> ValidatedOrganizationBundle:
    """Bind an authenticated bundle to one exact live vault state without writes.

    Args:
        bundle: Result of :func:`load_organization_bundle`.
        vault_root: Live vault root.
        scope: Canonical served scope used to authorize every read and write.

    Returns:
        Resolved operations and a deterministic digest of all live
        preconditions.

    Raises:
        OrganizationManifestError: If any source, target, hash, identity,
            scope, link, or configuration precondition differs.
    """
    resolved_vault = _resolve_plain_vault_root(vault_root)
    with case_folding_for(resolved_vault):
        return _validate_organization_bundle(bundle, resolved_vault=resolved_vault, scope=scope)


def _validate_organization_bundle(
    bundle: OrganizationBundle,
    *,
    resolved_vault: Path,
    scope: VaultScope,
) -> ValidatedOrganizationBundle:
    sidecar_root = _effective_scope_memory_root(scope) or resolved_vault
    for check_root in {resolved_vault, sidecar_root}:
        if is_within(bundle.bundle_root, check_root) or is_within(
            check_root,
            bundle.bundle_root,
        ):
            raise OrganizationManifestError(
                "bundle_path_invalid",
                "organization bundle and validation vault must not overlap",
            )
    resolved_operations: list[ResolvedOrganizationOperation] = []
    preconditions: list[dict[str, object]] = []
    (
        config_path,
        config_payload,
        config_before_sha256,
        scope_rel_paths,
        config_precondition,
        target_config,
        config_before_bytes,
    ) = _validate_config_precondition(bundle, vault_root=resolved_vault, scope=scope)
    if config_precondition is not None:
        preconditions.append(config_precondition)
    organization_scope = next(iter(scope_rel_paths))
    (
        primary_bytes,
        primary_ids,
        migrated_bytes,
        migrated_ids,
        sidecar_ids,
    ) = _load_vault_id_state(resolved_vault, scope=scope)

    for operation in bundle.manifest.operations:
        _assert_operation_organization_scope(operation, organization_scope)
        payload = bundle.get_payload(operation.payload_sha256, MARKDOWN_SUFFIX)
        target_path = _resolve_scoped_path(
            resolved_vault,
            operation.target,
            scope,
            access="write",
            allow_missing=isinstance(operation, (CreateExactOperation, MoveReplaceExactOperation)),
        )
        _assert_target_admitted_as_spelled(scope, resolved_vault, operation.target)
        if isinstance(operation, CreateExactOperation):
            _assert_absent_case_insensitive(target_path)
            source_path = None
            preconditions.append(
                {
                    "after_sha256": payload.sha256,
                    "kind": operation.kind,
                    "result": operation.result.model_dump(mode="json"),
                    "target": operation.target,
                    "target_state": "absent",
                }
            )
        elif isinstance(operation, ReplaceExactOperation):
            try:
                admitted = scope.authorize_note_rel_path(operation.target)
            except (NoteAdmissionError, PathConfinementError, RuntimeError) as exc:
                raise OrganizationManifestError(
                    "source_not_admitted",
                    f"Replace source is not an admitted note: {operation.target!r}: {exc}",
                ) from exc
            if admitted != target_path:
                raise OrganizationManifestError(
                    "vault_path_invalid",
                    f"Scope resolved two paths for replace target {operation.target!r}",
                )
            _assert_target_spelling_matches_disk(
                resolved_vault,
                operation.target,
                scope=scope,
                include_leaf=True,
            )
            _read_expected_note(
                target_path,
                expected_sha256=operation.expected_sha256,
                expected_identity=operation.expected,
                sidecar_identity=_sidecar_identity_for(
                    operation.target,
                    target_path,
                    resolved_vault,
                    sidecar_ids,
                    scope=scope,
                ),
            )
            source_path = target_path
            preconditions.append(
                {
                    "after_sha256": payload.sha256,
                    "before_sha256": operation.expected_sha256,
                    "expected": operation.expected.model_dump(mode="json"),
                    "kind": operation.kind,
                    "result": operation.result.model_dump(mode="json"),
                    "target": operation.target,
                }
            )
        else:
            source_path = _resolve_move_source(resolved_vault, operation.source, scope)
            _read_expected_note(
                source_path,
                expected_sha256=operation.expected_sha256,
                expected_identity=operation.expected,
            )
            _assert_absent_case_insensitive(target_path)
            preconditions.append(
                {
                    "after_sha256": payload.sha256,
                    "before_sha256": operation.expected_sha256,
                    "expected": operation.expected.model_dump(mode="json"),
                    "kind": operation.kind,
                    "result": operation.result.model_dump(mode="json"),
                    "source": operation.source,
                    "target": operation.target,
                    "target_state": "absent",
                }
            )
        resolved_operations.append(
            ResolvedOrganizationOperation(
                operation=operation,
                source_path=source_path,
                target_path=target_path,
                payload=payload,
            )
        )

    _assert_no_target_folder_case_conflict(resolved_operations)
    live_identities = _inventory_admitted_identities(
        resolved_vault,
        scope,
        sidecar_ids,
    )
    canonical_primary_ids, case_canonicalizations, projected_identities = (
        _canonicalize_and_project_live_identities(
            live_identities,
            tuple(resolved_operations),
            primary_ids,
            migrated_ids,
        )
    )
    (
        identity_sidecar_path,
        identity_sidecar_before_sha256,
        identity_sidecar_after_bytes,
        identity_sidecar_after_sha256,
    ) = _derive_identity_sidecar_update(
        vault_root=sidecar_root,
        operations=tuple(resolved_operations),
        primary_bytes=primary_bytes,
        primary=canonical_primary_ids,
        migrated=migrated_ids,
        external_payload_bytes=bundle.total_payload_bytes,
        primary_was_canonicalized=bool(case_canonicalizations),
    )
    if identity_sidecar_after_sha256 is not None:
        preconditions.append(
            {
                "after_sha256": identity_sidecar_after_sha256,
                "before_sha256": identity_sidecar_before_sha256,
                "kind": "identity_sidecar_replace_exact",
                "target": f".datacron/{ULID_SIDECAR_FILENAME}",
            }
        )
    scope_notes = _scope_note_rows(live_identities, scope_rel_paths)
    scope_note_preconditions = tuple(
        OrganizationScopeNotePrecondition(
            rel_path=str(row["rel_path"]),
            sha256=str(row["sha256"]),
        )
        for row in scope_notes
    )
    projected_notes = _project_scope_notes(
        bundle.manifest.operations,
        projected_identities,
        target_config.organization,
        organization_scope,
    )
    scope_document = {
        "config_before_sha256": config_before_sha256,
        "identity_sidecars": {
            "case_canonicalization_count": len(case_canonicalizations),
            "case_canonicalization_sha256": (
                hash_identity_sidecar_case_canonicalizations(case_canonicalizations)
            ),
            "primary_before_sha256": identity_sidecar_before_sha256,
            "migrated_before_sha256": (sha256_bytes(migrated_bytes) if migrated_bytes else None),
        },
        "manifest_sha256": bundle.manifest_sha256,
        "notes": scope_notes,
        "preconditions": preconditions,
        "schema": "organization-scope-v1",
        "scopes": sorted(scope_rel_paths, key=str.casefold),
    }
    return ValidatedOrganizationBundle(
        manifest_path=bundle.manifest_path,
        bundle_root=bundle.bundle_root,
        manifest_bytes=bundle.manifest_bytes,
        manifest_sha256=bundle.manifest_sha256,
        payload_set_sha256=bundle.payload_set_sha256,
        manifest=bundle.manifest,
        payloads=bundle.payloads,
        total_payload_bytes=bundle.total_payload_bytes,
        operations=tuple(resolved_operations),
        config_path=config_path,
        config_payload=config_payload,
        config_before_sha256=config_before_sha256,
        target_config=target_config,
        projected_notes=projected_notes,
        identity_sidecar_path=identity_sidecar_path,
        identity_sidecar_before_sha256=identity_sidecar_before_sha256,
        identity_sidecar_after_bytes=identity_sidecar_after_bytes,
        identity_sidecar_after_sha256=identity_sidecar_after_sha256,
        migrated_identity_sidecar_path=(
            sidecar_root / ".datacron" / MIGRATED_ULID_SIDECAR_FILENAME
        ),
        migrated_identity_sidecar_before_sha256=(
            sha256_bytes(migrated_bytes) if migrated_bytes else None
        ),
        scope_note_preconditions=scope_note_preconditions,
        scope_note_count=len(scope_notes),
        scope_digest=sha256_bytes(canonical_json_bytes(scope_document)),
        identity_sidecar_case_canonicalizations=case_canonicalizations,
        config_before_bytes=config_before_bytes,
    )


def load_and_validate_organization_bundle(
    manifest_path: Path,
    *,
    vault_root: Path,
    scope: VaultScope,
) -> ValidatedOrganizationBundle:
    """Load an external bundle and bind it to the exact live vault state."""
    bundle = load_organization_bundle(manifest_path, vault_root=vault_root)
    return validate_organization_bundle(bundle, vault_root=vault_root, scope=scope)
