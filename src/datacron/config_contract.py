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
"""Versioned Compare-And-Swap (CAS) configuration contract for CLI and Companion."""

from __future__ import annotations

import codecs
import hashlib
import json
import os
import stat
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import yaml
from pydantic import ValidationError

from datacron.core.config import (
    DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
    VALID_DURABILITY_MODES,
    Settings,
    VaultConfig,
    get_settings,
    validate_extra_vault_prefix,
)
from datacron.core.durability import (
    VAULT_CONFIG_LOCK_KEY,
    atomic_durable_write,
    make_private,
)
from datacron.core.error_text import describe_config_error
from datacron.core.frontmatter import assert_unique_yaml_mapping_keys
from datacron.core.link_guards import inspect_unlinked_host_path
from datacron.core.logger import get_logger
from datacron.core.paths import (
    is_link_stat,
    resolve_sidecar_root,
    sidecar_vault_config,
)
from datacron.core.policy import SystemPolicyError, is_surely_within, load_system_policy
from datacron.core.scope import LinkedPathError, assert_path_chain_without_links
from datacron.core.vault import has_pending_batch_receipt
from datacron.core.vault_writer import VaultLockBusyError, hold_sidecar_lock
from datacron.i18n import DEFAULT_LOCALE, SUPPORTED_LOCALES, t
from datacron.installers.foreign_files import replace_foreign_file

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_LOGGER = get_logger(__name__)

SymlinkDetectedError = LinkedPathError

__all__ = [
    "ALLOWED_CLI_TIMEOUTS",
    "CONFIG_CONTRACT_VERSION",
    "EXIT_CAS_CONFLICT",
    "EXIT_INTERNAL_ERROR",
    "EXIT_LOCK_TIMEOUT",
    "EXIT_OK",
    "EXIT_VALIDATION_ERROR",
    "HASH_ABSENT",
    "VAULT_CONFIG_LOCK_KEY",
    "VAULT_CONFIG_MAX_BYTES",
    "CompanionProfile",
    "CompanionProfileSnapshot",
    "ConfigCasConflictError",
    "ConfigContractError",
    "ConfigPendingBatchError",
    "ConfigReadOnlyError",
    "ConfigReadOnlyKeyError",
    "ConfigValidationError",
    "ConfigValuesFileError",
    "LinkedPathError",
    "SymlinkDetectedError",
    "VaultConfigSnapshot",
    "companion_config_path",
    "holds_ineffective_read_only",
    "merge_companion_profile_values",
    "read_companion_profile",
    "read_values_file_text",
    "read_vault_config_snapshot",
    "unstored_ui_language",
    "write_companion_profile_cas",
    "write_vault_config_cas",
]

CONFIG_CONTRACT_VERSION: Final[int] = 1
HASH_ABSENT: Final[str] = "absent"
# The server refuses a VAULT.yaml above this size at startup (core.config.load_vault_config);
# writes are capped to the same limit so an import cannot produce a file it then refuses.
VAULT_CONFIG_MAX_BYTES: Final[int] = 1024 * 1024
COMPANION_PROFILE_LOCK_KEY: Final[str] = "companion-profile"
_HASH_CHUNK_BYTES: Final[int] = 64 * 1024

EXIT_OK: Final[int] = 0
EXIT_INTERNAL_ERROR: Final[int] = 1
EXIT_LOCK_TIMEOUT: Final[int] = 2
EXIT_VALIDATION_ERROR: Final[int] = 6
EXIT_CAS_CONFLICT: Final[int] = 9

ALLOWED_CLI_TIMEOUTS: Final[tuple[int, ...]] = (15, 30, 60, 120)
DEFAULT_CLI_TIMEOUT_SECONDS: Final[int] = 30
ENV_COMPANION_CONFIG: Final[str] = "DATACRON_COMPANION_CONFIG"
_APP_DIR_NAME: Final[str] = "Datacron"
_COMPANION_FILENAME: Final[str] = "companion.json"
# Language of a profile that says none. The companion command puts the person's here
# while its panel runs. Not a ContextVar: the request threads must read it too.
_UNSTORED_LANGUAGE: Final[dict[str, str]] = {"ui_language": "fr"}
_UTF8_BOM: Final[bytes] = codecs.BOM_UTF8
_UTF16_BOMS: Final[tuple[bytes, ...]] = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
_UTF32_BOMS: Final[tuple[bytes, ...]] = (codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)
_NUL_CHARACTER: Final[str] = "\x00"


class ConfigContractError(ValueError):
    """Base error for versioned configuration contract operations."""

    exit_code: int = EXIT_INTERNAL_ERROR


class ConfigValidationError(ConfigContractError):
    """Raised when configuration values fail schema validation."""

    exit_code: int = EXIT_VALIDATION_ERROR


class ConfigReadOnlyKeyError(ConfigValidationError):
    """Raised when a write would add ``read_only: true``, which protects nothing."""


class ConfigValuesFileError(ConfigValidationError):
    """Raised when a ``--values-file`` cannot be read or decoded.

    Carries a catalog key and its parameters instead of a rendered message, so the
    caller picks the language (machine output stays in the default locale). Neither
    the key nor the parameters ever hold content read from the file.
    """

    def __init__(self, key: str, **params: object) -> None:
        super().__init__(key)
        self.key = key
        self.params = params


class ConfigReadOnlyError(ConfigContractError):
    """Raised when a configuration write is refused because read-only mode is active."""

    exit_code: int = EXIT_VALIDATION_ERROR


class ConfigPendingBatchError(ConfigContractError):
    """Raised when VAULT.yaml must stay as it is until a batch is recovered."""

    exit_code: int = EXIT_CAS_CONFLICT


class ConfigCasConflictError(ConfigContractError):
    """Raised when Compare-And-Swap hash verification detects an external edit."""

    exit_code: int = EXIT_CAS_CONFLICT


@dataclass(frozen=True, slots=True)
class VaultConfigSnapshot:
    """Versioned CAS snapshot of a vault's `.datacron/VAULT.yaml`."""

    contract_version: int
    config_path: str
    present: bool
    content_hash: str
    valid: bool
    values: dict[str, Any]
    errors: list[str] = field(default_factory=list)
    previous_copy: str | None = None
    """Full path of the copy a write kept of the previous file, when it made one."""

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot to a JSON-compatible dictionary."""
        payload = asdict(self)
        if self.previous_copy is None:
            del payload["previous_copy"]
        return payload


@dataclass(frozen=True, slots=True)
class CompanionProfile:
    """Persistent user profile for Datacron Companion."""

    vault_path: str = ""
    memory_vault_path: str = ""
    extra_read_vaults: dict[str, str] = field(default_factory=dict)
    ui_language: str = "fr"
    cli_timeout_seconds: int = DEFAULT_CLI_TIMEOUT_SECONDS
    enable_write: bool = True
    durability: str = "best-effort"


@dataclass(frozen=True, slots=True)
class CompanionProfileSnapshot:
    """Versioned CAS snapshot of the Companion user profile."""

    contract_version: int
    config_path: str
    present: bool
    content_hash: str
    valid: bool
    profile: CompanionProfile
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot to a JSON-compatible dictionary."""
        return asdict(self)


def _sha256_prefixed(raw: bytes) -> str:
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _read_config_bytes(cfg_path: Path) -> tuple[bytes, str, bool]:
    """Return at most the cap plus one byte, the whole-file hash, and whether it is oversize.

    The hash covers every byte, so two oversize files sharing a capped prefix never
    share a CAS hash.
    """
    digest = hashlib.sha256()
    kept = bytearray()
    with cfg_path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
            room = VAULT_CONFIG_MAX_BYTES + 1 - len(kept)
            if room > 0:
                kept.extend(chunk[:room])
    return bytes(kept), f"sha256:{digest.hexdigest()}", len(kept) > VAULT_CONFIG_MAX_BYTES


def _verify_cas_precondition(
    current_hash: str,
    *,
    present: bool,
    expected_hash: str | None,
    expect_absent: bool,
) -> None:
    if expect_absent and present:
        raise ConfigCasConflictError(f"CAS conflict: expected absent file, found {current_hash}")
    if expected_hash is not None and expected_hash != current_hash:
        raise ConfigCasConflictError(
            f"CAS conflict: expected {expected_hash}, found {current_hash}"
        )


_ALLOWED_VAULT_CONFIG_KEYS: Final[frozenset[str]] = frozenset(
    set(VaultConfig.model_fields) | {"archive_tags", "schema_version", "read_only"}
)


_HAND_WRITTEN_TRUE: Final[frozenset[str]] = frozenset({"true", "yes", "on", "1"})


def holds_ineffective_read_only(values: Mapping[str, Any]) -> bool:
    """Say whether VAULT.yaml asks for a read-only mode that nothing applies.

    ``values`` is the ``values`` of a snapshot. An invalid file has default values
    there, so the answer is False for it, whatever the file says.
    """
    raw = values.get("read_only")
    if isinstance(raw, str):
        return raw.strip().casefold() in _HAND_WRITTEN_TRUE
    # YAML reads a bare 1 as a number; a boolean is a number too, and False is not 1.
    return raw is True or (isinstance(raw, int) and raw == 1)


def _extract_raw_archive_tags(payload: Mapping[str, Any]) -> list[str] | None:
    raw_archive = payload.get("archive_tags")
    if not isinstance(raw_archive, list):
        org_raw = payload.get("organization")
        if isinstance(org_raw, dict):
            tags_raw = org_raw.get("tags")
            if isinstance(tags_raw, dict):
                raw_archive = tags_raw.get("archive_tags")
    if isinstance(raw_archive, list):
        return [str(t).strip() for t in raw_archive if str(t).strip()]
    return None


def _dump_vault_config_values(
    cfg: VaultConfig,
    override_archive_tags: list[str] | None = None,
    *,
    preserved_raw: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    dumped: dict[str, Any] = dict(preserved_raw) if preserved_raw is not None else {}
    model_dumped = cfg.model_dump(mode="json")
    dumped.update(model_dumped)
    effective_archive = (
        override_archive_tags if override_archive_tags is not None else sorted(cfg.archive_tags)
    )
    dumped["archive_tags"] = effective_archive
    if isinstance(dumped.get("organization"), dict) and isinstance(
        dumped["organization"].get("tags"), dict
    ):
        org_copy = dict(dumped["organization"])
        tags_copy = dict(org_copy["tags"])
        tags_copy["archive_tags"] = list(effective_archive)
        org_copy["tags"] = tags_copy
        dumped["organization"] = org_copy
    elif (
        preserved_raw is not None
        and isinstance(preserved_raw.get("organization"), dict)
        and dumped.get("organization") is None
    ):
        org_copy = dict(preserved_raw["organization"])
        if isinstance(org_copy.get("tags"), dict):
            tags_copy = dict(org_copy["tags"])
            tags_copy["archive_tags"] = list(effective_archive)
            org_copy["tags"] = tags_copy
        dumped["organization"] = org_copy
    return dumped


def _verify_config_path_without_links(
    resolved_root: Path,
    cfg_path: Path,
    settings: Settings,
) -> None:
    sidecar_anchor = resolve_sidecar_root(resolved_root, settings=settings)
    assert_path_chain_without_links(cfg_path, anchor=sidecar_anchor, allow_missing=True)
    try:
        st = os.lstat(cfg_path)
    except FileNotFoundError:
        return
    if is_link_stat(st):
        raise SymlinkDetectedError(f"Refusing linked VAULT.yaml path: {cfg_path}")


def read_vault_config_snapshot(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    locale: str = DEFAULT_LOCALE,
) -> VaultConfigSnapshot:
    """Read `.datacron/VAULT.yaml` and return its content hash and validated values.

    ``locale`` words the refusals of an empty or oversized file for a screen; the
    other errors stay as the parser and the validator give them.
    """
    resolved_root = vault_root.expanduser().resolve()
    active_settings = settings or get_settings()
    cfg_path = sidecar_vault_config(resolved_root, settings=active_settings)
    if not cfg_path.is_file():
        default_cfg = VaultConfig()
        return VaultConfigSnapshot(
            contract_version=CONFIG_CONTRACT_VERSION,
            config_path=str(cfg_path),
            present=False,
            content_hash=HASH_ABSENT,
            valid=True,
            values=_dump_vault_config_values(default_cfg),
            errors=[],
        )
    raw_bytes, content_hash, oversize = _read_config_bytes(cfg_path)
    if oversize:
        return VaultConfigSnapshot(
            contract_version=CONFIG_CONTRACT_VERSION,
            config_path=str(cfg_path),
            present=True,
            content_hash=content_hash,
            valid=False,
            values=_dump_vault_config_values(VaultConfig()),
            errors=[
                t(
                    "config_contract.vault_yaml_too_large",
                    locale=locale,
                    limit=VAULT_CONFIG_MAX_BYTES,
                )
            ],
        )
    try:
        text = raw_bytes.decode("utf-8")
        # Same refusals as the server loader: duplicate keys, aliases, non-string keys.
        assert_unique_yaml_mapping_keys(text)
        # An empty file is refused like any non-mapping: the server does not start on it.
        payload = yaml.safe_load(text)
        if not isinstance(payload, dict):
            reason = (
                t("config_contract.vault_yaml_empty", locale=locale)
                if payload is None
                else "VAULT.yaml top-level value must be a mapping"
            )
            return VaultConfigSnapshot(
                contract_version=CONFIG_CONTRACT_VERSION,
                config_path=str(cfg_path),
                present=True,
                content_hash=content_hash,
                valid=False,
                values=_dump_vault_config_values(VaultConfig()),
                errors=[reason],
            )
        custom_archive = _extract_raw_archive_tags(payload)
        validated = VaultConfig.model_validate(payload)
        return VaultConfigSnapshot(
            contract_version=CONFIG_CONTRACT_VERSION,
            config_path=str(cfg_path),
            present=True,
            content_hash=content_hash,
            valid=True,
            values=_dump_vault_config_values(
                validated,
                custom_archive,
                preserved_raw=payload,
            ),
            errors=[],
        )
    except (UnicodeDecodeError, yaml.YAMLError, ValidationError, ValueError, TypeError) as exc:
        detail = (
            describe_config_error(exc)
            if isinstance(exc, (ValueError, yaml.YAMLError))
            else str(exc)
        )
        return VaultConfigSnapshot(
            contract_version=CONFIG_CONTRACT_VERSION,
            config_path=str(cfg_path),
            present=True,
            content_hash=content_hash,
            valid=False,
            values=_dump_vault_config_values(VaultConfig()),
            errors=[detail],
        )


def _load_existing_vault_yaml_dict(cfg_path: Path) -> dict[str, Any]:
    if not cfg_path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(cfg_path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError):
        return {}
    return dict(loaded) if isinstance(loaded, dict) else {}


def _holds_comment(raw: bytes) -> bool:
    """Say whether the YAML text holds a comment, which a rewrite would drop.

    A ``#`` counts only between tokens, or on the header line of a block scalar; inside
    a quoted or plain value it is part of the value. A text that cannot be scanned is
    taken to hold one.
    """
    try:
        text = raw.decode("utf-8-sig")
        tokens = list(yaml.scan(text, Loader=yaml.SafeLoader))
    except (UnicodeDecodeError, yaml.YAMLError):
        return True
    end = 0
    for token in tokens:
        start = token.start_mark.index
        if "#" in text[end:start]:
            return True
        block = isinstance(token, yaml.ScalarToken) and token.style in ("|", ">")
        if block and "#" in text[start:].split("\n", 1)[0]:
            return True
        end = max(end, token.end_mark.index)
    return "#" in text[end:]


def _replace_config(cfg_path: Path, payload: bytes, current: VaultConfigSnapshot) -> str | None:
    """Write VAULT.yaml, keeping the previous file aside when something in it goes.

    Comments are lost by any rewrite, and a reset drops the whole content.

    Returns:
        The full path of the copy, or ``None`` when none was needed.
    """
    raw = cfg_path.read_bytes() if current.present else b""
    # Whatever is written, and copied, must replace the file it was prepared from.
    if current.present and _sha256_prefixed(raw) != current.content_hash:
        raise ConfigCasConflictError(t("installers.foreign_files.changed", path=cfg_path))
    if not raw or (current.valid and not _holds_comment(raw)):
        atomic_durable_write(cfg_path, payload)
        return None
    copies: list[Path] = []
    replace_foreign_file(
        cfg_path,
        payload,
        error=ConfigValidationError,
        expected_bytes=raw,
        on_backup=copies.append,
    )
    if not copies:
        return None
    _LOGGER.info("VAULT.yaml replaced; the previous file is kept as %s", copies[0])
    return str(copies[0])


def _sync_archive_tags_into_organization(
    merged_raw: dict[str, Any],
    custom_archive: list[str] | None,
) -> None:
    if (
        custom_archive is not None
        and isinstance(merged_raw.get("organization"), dict)
        and isinstance(merged_raw["organization"].get("tags"), dict)
        and "placement_namespace" in merged_raw["organization"]["tags"]
    ):
        org_copy = dict(merged_raw["organization"])
        tags_copy = dict(org_copy["tags"])
        tags_copy["archive_tags"] = list(custom_archive)
        org_copy["tags"] = tags_copy
        merged_raw["organization"] = org_copy


def _archive_tags_changed(requested: list[str], effective: Mapping[str, Any]) -> bool:
    """Persist a top-level archive_tags only when the caller changes the effective list.

    The Companion sends back the list it displays. Writing that list unchanged would freeze
    the current defaults into VAULT.yaml, where a top-level key overrides later defaults. A
    list the vault already declares stays as stored when it is not changed.
    """
    current = effective.get("archive_tags")
    current_tags = current if isinstance(current, list) else []
    return {tag.casefold() for tag in requested} != {str(tag).casefold() for tag in current_tags}


def _changed_values(requested: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """Return the part of ``requested`` that differs from the effective ``current`` values.

    Callers send either one key (the CLI) or the whole displayed configuration (the
    Companion). Persisting the echoed values would freeze every model default into
    VAULT.yaml, so only what actually changed is kept. A nested mapping is compared
    key by key; one that drops a key the current value holds is a replacement, marked
    with :class:`_MappingReplacement` so the merge removes the key instead of merging
    the stored one back.
    """
    changed: dict[str, Any] = {}
    for key, value in requested.items():
        if key in current and current[key] == value:
            continue
        existing = current.get(key)
        if isinstance(value, dict) and isinstance(existing, dict):
            if set(existing).issubset(value):
                nested = _changed_values(value, existing)
                if nested:
                    changed[key] = nested
            else:
                changed[key] = _MappingReplacement(dict(value), dict(existing))
            continue
        changed[key] = value
    return changed


@dataclass(frozen=True, slots=True)
class _MappingReplacement:
    """A requested mapping that removes keys from the effective one it replaces."""

    requested: dict[str, Any]
    current: dict[str, Any]


def _requested_key_for(raw_key: object, requested: Mapping[str, Any]) -> str | None:
    """Find the requested key a stored key stands for (exact, then case-insensitive)."""
    text = str(raw_key)
    if text in requested:
        return text
    folded = text.strip().casefold()
    return next((key for key in requested if str(key).strip().casefold() == folded), None)


def _replace_mapping(stored: object, replacement: _MappingReplacement) -> dict[str, Any]:
    """Build the stored mapping a replacement leaves, without persisting derived entries.

    A stored mapping keeps the entries the caller kept, in their stored spelling, and
    gains only the entries that are new or changed against the effective value. The
    effective value can hold entries derived from the stored ones (the reverse pairs of
    ``query_expansion``), which must not be written out. Without a stored mapping, the
    effective one comes from defaults, and the requested mapping is written whole to
    override them.
    """
    requested = replacement.requested
    if not isinstance(stored, dict):
        return dict(requested)
    result: dict[str, Any] = {}
    claimed: set[str] = set()
    for raw_key, raw_value in stored.items():
        match = _requested_key_for(raw_key, requested)
        if match is None:
            continue
        claimed.add(match)
        unchanged = requested[match] == replacement.current.get(match)
        result[raw_key] = raw_value if unchanged else requested[match]
    for key, value in requested.items():
        if key in claimed:
            continue
        if key not in replacement.current or replacement.current[key] != value:
            result[key] = value
    return result


def _merge_changed_into_raw(raw: Mapping[str, Any], changed: Mapping[str, Any]) -> dict[str, Any]:
    """Apply a delta from :func:`_changed_values` onto the stored raw mapping."""
    merged: dict[str, Any] = dict(raw)
    for key, value in changed.items():
        existing = merged.get(key)
        if isinstance(value, _MappingReplacement):
            merged[key] = _replace_mapping(existing, value)
        elif isinstance(value, dict):
            merged[key] = _merge_changed_into_raw(
                existing if isinstance(existing, dict) else {}, value
            )
        else:
            merged[key] = value
    return merged


def _write_vault_config_locked(
    vault_root: Path,
    resolved_root: Path,
    active_settings: Settings,
    requested: Mapping[str, Any],
    requested_archive: list[str] | None,
    *,
    expected_hash: str | None,
    expect_absent: bool,
    allow_reset: bool,
    dry_run: bool,
) -> VaultConfigSnapshot:
    """Run the read-check-write of ``write_vault_config_cas``; the caller holds the lock."""
    current = read_vault_config_snapshot(vault_root, settings=active_settings)
    _verify_cas_precondition(
        current.content_hash,
        present=current.present,
        expected_hash=expected_hash,
        expect_absent=expect_absent,
    )
    if current.present and not current.valid and not allow_reset:
        raise ConfigValidationError(
            f"Refusing to overwrite invalid VAULT.yaml ({current.config_path}): "
            f"{'; '.join(current.errors)}. Fix the file, or reset it to defaults explicitly."
        )

    changed = _changed_values(requested, current.values)
    unknown_keys = sorted(set(changed) - _ALLOWED_VAULT_CONFIG_KEYS)
    if unknown_keys:
        raise ConfigValidationError(f"Unknown VAULT.yaml fields: {unknown_keys}")
    if "schema_version" in changed:
        sv = changed["schema_version"]
        if isinstance(sv, bool) or not isinstance(sv, int) or sv < 1:
            raise ConfigValidationError("schema_version must be a positive integer")
    if "read_only" in changed and not isinstance(changed["read_only"], bool):
        raise ConfigValidationError("read_only must be a boolean")
    # Only a changed value: a file that already holds true stays editable.
    if changed.get("read_only") is True:
        raise ConfigReadOnlyKeyError(t("cli.config.vault_read_only_refused"))

    cfg_path = Path(current.config_path)
    _verify_config_path_without_links(resolved_root, cfg_path, active_settings)
    existing_raw = {} if not current.valid else _load_existing_vault_yaml_dict(cfg_path)
    merged_raw = _merge_changed_into_raw(existing_raw, changed)
    if requested_archive is not None and _archive_tags_changed(requested_archive, current.values):
        merged_raw["archive_tags"] = requested_archive
        _sync_archive_tags_into_organization(merged_raw, requested_archive)

    try:
        validated = VaultConfig.model_validate(merged_raw)
    except (ValidationError, ValueError, TypeError) as exc:
        detail = describe_config_error(exc) if isinstance(exc, ValueError) else str(exc)
        raise ConfigValidationError(detail) from exc

    # Rewriting a file that already says this would only strip its comments.
    if current.present and current.valid and merged_raw == existing_raw:
        return current

    rendered = yaml.safe_dump(
        merged_raw,
        sort_keys=False,
        allow_unicode=True,
    )
    raw_bytes = rendered.encode("utf-8")
    if len(raw_bytes) > VAULT_CONFIG_MAX_BYTES:
        raise ConfigValidationError(
            t(
                "config_contract.vault_yaml_write_too_large",
                size=len(raw_bytes),
                limit=VAULT_CONFIG_MAX_BYTES,
            )
        )
    previous_copy: str | None = None
    if not dry_run:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        previous_copy = _replace_config(cfg_path, raw_bytes, current)
    return VaultConfigSnapshot(
        contract_version=CONFIG_CONTRACT_VERSION,
        config_path=str(cfg_path),
        present=True,
        content_hash=_sha256_prefixed(raw_bytes),
        valid=True,
        values=_dump_vault_config_values(
            validated,
            _extract_raw_archive_tags(merged_raw),
            preserved_raw=merged_raw,
        ),
        errors=[],
        previous_copy=previous_copy,
    )


def write_vault_config_cas(
    vault_root: Path,
    values: Mapping[str, Any],
    *,
    settings: Settings | None = None,
    expected_hash: str | None = None,
    expect_absent: bool = False,
    allow_reset: bool = False,
    dry_run: bool = False,
) -> VaultConfigSnapshot:
    """Validate and atomically write `.datacron/VAULT.yaml` under CAS protection.

    Only the keys whose value differs from the current effective configuration are
    written, on top of the file's existing raw content; when nothing differs, nothing is
    written. A file with comments, or one being reset, is copied beside itself first
    (``previous_copy``). A present file that does not
    parse or validate is refused: its snapshot carries defaults, and writing them back
    would silently replace the vault identity and settings. ``allow_reset`` is the
    explicit opt-in that discards the stored content and starts again from defaults.
    ``dry_run`` runs every check, size cap included, and returns the snapshot that would
    be written without writing it; the policy write-root check applies to writes only.
    """
    resolved_root = vault_root.expanduser().resolve()
    active_settings = settings or get_settings()
    raw_cfg_path = sidecar_vault_config(resolved_root, settings=active_settings)
    _, active_policy = load_system_policy()
    if (
        not dry_run
        and active_policy is not None
        and active_policy.allowed_write_roots
        and not any(
            is_surely_within(raw_cfg_path, root) for root in active_policy.allowed_write_roots
        )
    ):
        raise SystemPolicyError(t("config_contract.outside_allowed_write_roots"))
    _verify_config_path_without_links(resolved_root, raw_cfg_path, active_settings)

    requested = dict(values)
    requested_archive: list[str] | None = None
    if "archive_tags" in requested:
        raw_arch = requested.pop("archive_tags")
        if not isinstance(raw_arch, list) or not all(isinstance(x, str) for x in raw_arch):
            raise ConfigValidationError("archive_tags must be a list of strings")
        requested_archive = [x.strip() for x in raw_arch if x.strip()]

    lock = (
        nullcontext()
        if dry_run
        else hold_sidecar_lock(
            raw_cfg_path.parent,
            anchor=resolve_sidecar_root(resolved_root, settings=active_settings),
            key=VAULT_CONFIG_LOCK_KEY,
            timeout_seconds=active_settings.vault_lock_timeout_seconds,
        )
    )
    try:
        with lock:
            # Recovery compares the file with the pending receipt.
            if not dry_run and has_pending_batch_receipt(raw_cfg_path.parent):
                raise ConfigPendingBatchError(t("config_contract.pending_batch"))
            return _write_vault_config_locked(
                vault_root,
                resolved_root,
                active_settings,
                requested,
                requested_archive,
                expected_hash=expected_hash,
                expect_absent=expect_absent,
                allow_reset=allow_reset,
                dry_run=dry_run,
            )
    except VaultLockBusyError as exc:
        raise ConfigCasConflictError(str(exc)) from exc


def _raw_companion_config_path() -> Path:
    override = os.environ.get(ENV_COMPANION_CONFIG, "").strip()
    if override:
        return Path(override).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / _APP_DIR_NAME / _COMPANION_FILENAME
    return Path.home() / ".config" / "datacron" / _COMPANION_FILENAME


def _verify_companion_profile_without_links(raw_target: Path) -> Path:
    try:
        raw_abs, leaf_stat = inspect_unlinked_host_path(raw_target, allow_missing=True)
    except ValueError as exc:
        raise SymlinkDetectedError(str(exc)) from exc
    if leaf_stat is not None and is_link_stat(leaf_stat):
        raise SymlinkDetectedError(f"Refusing linked Companion profile path: {raw_abs}")
    return raw_abs.resolve()


def companion_config_path() -> Path:
    """Resolve the persistent user profile path for Datacron Companion."""
    return _raw_companion_config_path().resolve()


@contextmanager
def unstored_ui_language(language: str) -> Iterator[None]:
    """Read a profile that says no language in ``language``; nothing is written."""
    previous = _UNSTORED_LANGUAGE["ui_language"]
    _UNSTORED_LANGUAGE["ui_language"] = language
    try:
        yield
    finally:
        _UNSTORED_LANGUAGE["ui_language"] = previous


def _readable_language(decoded: object) -> str:
    """Return the language a refused profile still says, else the unstored one."""
    if isinstance(decoded, dict):
        lang = str(decoded.get("ui_language", "")).strip().lower()
        if lang in SUPPORTED_LOCALES:
            return lang
    return _UNSTORED_LANGUAGE["ui_language"]


def _validate_companion_profile(raw: Mapping[str, Any]) -> CompanionProfile:
    lang = str(raw.get("ui_language", _UNSTORED_LANGUAGE["ui_language"])).strip().lower()
    if lang not in SUPPORTED_LOCALES:
        raise ConfigValidationError(f"Unsupported ui_language: {lang!r}")
    timeout_raw = raw.get("cli_timeout_seconds", DEFAULT_CLI_TIMEOUT_SECONDS)
    if not isinstance(timeout_raw, int) or isinstance(timeout_raw, bool):
        raise ConfigValidationError("cli_timeout_seconds must be an integer")
    if timeout_raw not in ALLOWED_CLI_TIMEOUTS:
        raise ConfigValidationError(
            f"cli_timeout_seconds must be one of {ALLOWED_CLI_TIMEOUTS}; got {timeout_raw}"
        )
    durability = str(raw.get("durability", "best-effort")).strip()
    if durability not in VALID_DURABILITY_MODES:
        raise ConfigValidationError(f"Unsupported durability mode: {durability!r}")
    extra_raw = raw.get("extra_read_vaults") or {}
    if not isinstance(extra_raw, dict):
        raise ConfigValidationError("extra_read_vaults must be a mapping")
    extra_clean: dict[str, str] = {}
    for k, v in extra_raw.items():
        prefix_str = str(k).strip()
        target_str = str(v).strip()
        if not prefix_str and not target_str:
            continue
        try:
            validated_prefix = validate_extra_vault_prefix(prefix_str)
        except (ValueError, TypeError) as exc:
            raise ConfigValidationError(str(exc)) from exc
        if not target_str:
            raise ConfigValidationError(
                f"extra_read_vaults[{validated_prefix!r}] path must not be empty"
            )
        extra_clean[validated_prefix] = target_str
    return CompanionProfile(
        vault_path=str(raw.get("vault_path", "")).strip(),
        memory_vault_path=str(raw.get("memory_vault_path", "")).strip(),
        extra_read_vaults=extra_clean,
        ui_language=lang,
        cli_timeout_seconds=timeout_raw,
        enable_write=bool(raw.get("enable_write", True)),
        durability=durability,
    )


def read_companion_profile(path: Path | None = None) -> CompanionProfileSnapshot:
    """Read the persistent Companion user profile and compute its CAS hash."""
    raw_target = path.expanduser() if path is not None else _raw_companion_config_path()
    target = _verify_companion_profile_without_links(raw_target)
    if not target.is_file():
        return CompanionProfileSnapshot(
            contract_version=CONFIG_CONTRACT_VERSION,
            config_path=str(target),
            present=False,
            content_hash=HASH_ABSENT,
            valid=True,
            profile=CompanionProfile(ui_language=_UNSTORED_LANGUAGE["ui_language"]),
            errors=[],
        )
    raw_bytes = target.read_bytes()
    content_hash = _sha256_prefixed(raw_bytes)
    decoded: object = None
    try:
        decoded = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(decoded, dict):
            raise ConfigValidationError("Companion profile root must be a JSON object")
        profile = _validate_companion_profile(decoded)
        return CompanionProfileSnapshot(
            contract_version=CONFIG_CONTRACT_VERSION,
            config_path=str(target),
            present=True,
            content_hash=content_hash,
            valid=True,
            profile=profile,
            errors=[],
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ConfigValidationError) as exc:
        return CompanionProfileSnapshot(
            contract_version=CONFIG_CONTRACT_VERSION,
            config_path=str(target),
            present=True,
            content_hash=content_hash,
            valid=False,
            profile=CompanionProfile(ui_language=_readable_language(decoded)),
            errors=[str(exc)],
        )


def merge_companion_profile_values(
    current: CompanionProfileSnapshot,
    changes: Mapping[str, Any],
    *,
    allow_reset: bool = False,
) -> dict[str, Any]:
    """Merge partial changes onto the stored Companion profile, never onto defaults.

    An invalid profile's snapshot carries the defaults, so merging onto it would
    rewrite every stored field, ``enable_write`` included, while reporting success.
    Such a profile is refused unless ``allow_reset`` explicitly discards it.
    """
    if current.present and not current.valid:
        if not allow_reset:
            raise ConfigValidationError(
                f"Refusing to overwrite invalid Companion profile ({current.config_path}): "
                f"{'; '.join(current.errors)}. Fix the file, or reset it to defaults explicitly."
            )
        return dict(changes)
    stored: dict[str, Any] = {}
    if current.present:
        try:
            decoded = json.loads(Path(current.config_path).read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConfigValidationError(f"Companion profile does not load: {exc}") from exc
        if isinstance(decoded, dict):
            stored = decoded
    return {**stored, **changes}


def write_companion_profile_cas(
    values: Mapping[str, Any],
    *,
    path: Path | None = None,
    expected_hash: str | None = None,
    expect_absent: bool = False,
) -> CompanionProfileSnapshot:
    """Validate and atomically write the Companion user profile under CAS protection."""
    profile = _validate_companion_profile(values)
    raw_target = path.expanduser() if path is not None else _raw_companion_config_path()
    target = _verify_companion_profile_without_links(raw_target)
    try:
        with hold_sidecar_lock(
            target.parent,
            anchor=target.parent,
            key=COMPANION_PROFILE_LOCK_KEY,
            timeout_seconds=DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS,
        ):
            current = read_companion_profile(path)
            _verify_cas_precondition(
                current.content_hash,
                present=current.present,
                expected_hash=expected_hash,
                expect_absent=expect_absent,
            )
            target = Path(current.config_path)
            rendered = json.dumps(asdict(profile), indent=2, sort_keys=True) + "\n"
            raw_bytes = rendered.encode("utf-8")
            atomic_durable_write(target, raw_bytes)
            # Only a new file: one the person already has keeps the rights it was given.
            if not current.present:
                make_private(target)
    except VaultLockBusyError as exc:
        raise ConfigCasConflictError(str(exc)) from exc
    return CompanionProfileSnapshot(
        contract_version=CONFIG_CONTRACT_VERSION,
        config_path=str(target),
        present=True,
        content_hash=_sha256_prefixed(raw_bytes),
        valid=True,
        profile=profile,
        errors=[],
    )


def _decode_values_file_bytes(raw: bytes, path: Path) -> str:
    """Decode the bytes of a values file chosen by its byte order mark.

    UTF-32 is refused by name (its little-endian mark starts like UTF-16's), UTF-8
    with a mark and UTF-16 with a mark are accepted, and anything without a mark
    must be strict UTF-8. Text holding a NUL is an encoding error: it is what
    UTF-16 without a mark looks like once read as UTF-8.
    """
    if raw.startswith(_UTF32_BOMS):
        raise ConfigValuesFileError("cli.config.values_file_utf32", path=path)
    if raw.startswith(_UTF8_BOM):
        codec = "utf-8-sig"
    elif raw.startswith(_UTF16_BOMS):
        codec = "utf-16"
    else:
        codec = "utf-8"
    try:
        text = raw.decode(codec)
    except UnicodeDecodeError as exc:
        raise ConfigValuesFileError("cli.config.values_file_encoding", path=path) from exc
    if _NUL_CHARACTER in text:
        raise ConfigValuesFileError("cli.config.values_file_encoding", path=path)
    return text


def read_values_file_text(path: Path) -> str:
    """Read a ``--values-file`` as text, bounded by ``VAULT_CONFIG_MAX_BYTES``.

    The path is expanded (``~``) but not resolved against any vault. A missing,
    linked, non-regular (directory, device), oversized, unreadable or undecodable
    file raises ``ConfigValuesFileError`` (exit code 6) whose parameters never
    include file content.
    """
    try:
        safe_path, leaf_stat = inspect_unlinked_host_path(path, allow_missing=False)
    except FileNotFoundError as exc:
        raise ConfigValuesFileError("cli.config.values_file_not_found", path=path) from exc
    except (OSError, ValueError) as exc:
        raise ConfigValuesFileError("cli.config.values_file_refused", path=path) from exc
    if leaf_stat is None or not stat.S_ISREG(leaf_stat.st_mode):
        raise ConfigValuesFileError("cli.config.values_file_not_regular", path=safe_path)
    if leaf_stat.st_size > VAULT_CONFIG_MAX_BYTES:
        raise ConfigValuesFileError(
            "cli.config.values_file_too_large", path=safe_path, limit=VAULT_CONFIG_MAX_BYTES
        )
    try:
        with safe_path.open("rb") as handle:
            opened_stat = os.fstat(handle.fileno())
            # The leaf may have been swapped between the inspection and the open.
            if not stat.S_ISREG(opened_stat.st_mode) or not os.path.samestat(
                leaf_stat, opened_stat
            ):
                raise ConfigValuesFileError("cli.config.values_file_refused", path=safe_path)
            raw = handle.read(VAULT_CONFIG_MAX_BYTES + 1)
    except OSError as exc:
        raise ConfigValuesFileError("cli.config.values_file_unreadable", path=safe_path) from exc
    if len(raw) > VAULT_CONFIG_MAX_BYTES:
        raise ConfigValuesFileError(
            "cli.config.values_file_too_large", path=safe_path, limit=VAULT_CONFIG_MAX_BYTES
        )
    return _decode_values_file_bytes(raw, safe_path)
