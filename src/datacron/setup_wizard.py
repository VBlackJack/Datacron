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
"""Guided end-to-end setup for a Datacron vault.

:func:`run_setup` is the non-interactive orchestration behind the
``datacron setup`` command: it initializes the sidecar, builds the search
index, and (optionally) wires the vault into an MCP client. Keeping the logic
here - as a pure function over a :class:`SetupPlan` - makes the whole flow unit
testable without simulating terminal prompts; the CLI layer only gathers the
plan (from flags or interactive questions) and renders the result.
"""

from __future__ import annotations

import functools
import importlib
import os
import re
import shlex
import stat
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final, Literal, TypeVar, cast

import yaml

from datacron.backup.drive_names import KNOWN_DRIVE_FOLDERS
from datacron.bootstrap import BootstrapResult, initialize_vault
from datacron.config_contract import (
    ConfigPendingBatchError,
    read_vault_config_snapshot,
    write_vault_config_cas,
)
from datacron.core.config import (
    DEFAULT_DURABILITY_MODE,
    DEFAULT_TOOL_PROFILE,
    INDEX_DIR_NAME,
    MEMORY_ROOT_SUBFOLDERS,
    MEMORY_SUBFOLDER_NAME,
    RUNBOOKS_SUBFOLDER_NAME,
    SIDECAR_DIR_NAME,
    VALID_DURABILITY_MODES,
    VALID_TOOL_PROFILES,
    VAULT_CONFIG_FILENAME,
    RootTopologyError,
    Settings,
    VaultConfig,
    enforce_system_policy,
    get_settings,
    load_vault_config,
    parse_extra_read_vaults,
    parse_extra_read_vaults_raw,
    validate_root_topology,
)
from datacron.core.error_text import describe_config_error
from datacron.core.logger import get_logger
from datacron.core.paths import (
    LINK_REPARSE_TAGS,
    effective_extra_read_vaults,
    is_link_stat,
    sidecar_index_db,
    sidecar_index_dir,
    sidecar_vault_config,
)
from datacron.core.policy import (
    EnterprisePolicy,
    SystemPolicyError,
    is_surely_within,
    load_system_policy,
    resolve_or_keep_spelling,
)
from datacron.core.runbook_scope import RunbookScopeError, runbook_vault_folder
from datacron.core.vault import build_configured_reader, has_pending_batch_receipt
from datacron.i18n import DEFAULT_LOCALE, t
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store, is_index_damaged
from datacron.indexing.reconcile import reconcile
from datacron.installer_state import (
    AssistantEntries,
    AssistantEntry,
    RegistryModule,
    read_assistant_entries,
    record_folders,
    same_folder,
)
from datacron.installers.claude_desktop import (
    ClaudeDesktopConfigError,
    MCPServerInvocation,
    config_path_for_platform,
    datacron_env_in_config,
    encode_json_config,
    install_claude_desktop_config,
    resolve_mcp_invocation,
)
from datacron.installers.env_merge import (
    ENV_MEMORY_ROOT,
    ENV_READ_ONLY,
    ENV_READ_PATHS,
    ENV_RUNBOOK_VAULT,
    ENV_VAULT_ROOT,
    ENV_WRITE_PATHS,
    env_flag_enabled,
    env_names_vault,
    merge_server_env,
    relocate_memory_write_paths,
    roots_overlap,
    spell_as_held,
    split_env_paths,
)
from datacron.installers.foreign_files import keep_backup
from datacron.installers.mcp_clients import (
    ALL_CLIENT_IDS,
    CURSOR,
    SCOPE_PROJECT,
    SCOPE_USER,
    SERVER_NAME,
    ClientTarget,
    InstallOutcome,
    MCPClientError,
    detect_clients,
    discover_targets,
    discover_unregistration_targets,
    install_targets,
    read_datacron_env,
    read_datacron_like_servers,
)

__all__ = [
    "CLIENT_ALL",
    "CLIENT_CHOICES",
    "CLIENT_CLAUDE_CODE",
    "CLIENT_CLAUDE_DESKTOP",
    "CLIENT_NONE",
    "DEFAULT_WRITE_SUBFOLDERS",
    "DURABILITY_MIXED",
    "FOLDER_MEMORY",
    "FOLDER_RUNBOOK",
    "FOLDER_VAULT",
    "FOLDER_WRITE",
    "INSTALL_SCOPE_CHOICES",
    "SETUP_PRESET_CHOICES",
    "SETUP_PRESET_ENTERPRISE_READONLY",
    "SETUP_PRESET_TEAM_RUNBOOK",
    "SOURCE_USE_SOURCE",
    "SOURCE_USE_UNDETERMINED",
    "SOURCE_USE_UNREADABLE",
    "MachineWriteEnvResult",
    "RegisteredClientEntries",
    "RegisteredClientEntry",
    "ResetExecutionError",
    "ResetGuardError",
    "ResetResult",
    "SetupPlan",
    "SetupResult",
    "SourceClientUse",
    "apply_setup_preset",
    "assistant_entries",
    "claude_code_stdio_config",
    "clients_using_source",
    "configure_user_write_env",
    "default_write_paths",
    "existing_client_durabilities",
    "existing_client_durability",
    "existing_client_settings",
    "folders_to_create",
    "get_user_write_env",
    "no_target_warning",
    "record_installer_folders",
    "registered_client_entries",
    "reset_user_state",
    "resolve_policy_tool_profile",
    "run_setup",
    "vaults_being_left",
]

_LOGGER = get_logger(__name__)

CLIENT_ALL: Final[str] = "all"
CLIENT_CLAUDE_DESKTOP: Final[str] = "claude-desktop"
CLIENT_CLAUDE_CODE: Final[str] = "claude-code"
CLIENT_NONE: Final[str] = "none"
CLIENT_CHOICES: Final[tuple[str, ...]] = (
    CLIENT_ALL,
    *ALL_CLIENT_IDS,
    CLIENT_NONE,
)

INSTALL_SCOPE_USER: Final[str] = "user"
INSTALL_SCOPE_PROJECT: Final[str] = "project"
INSTALL_SCOPE_BOTH: Final[str] = "both"
INSTALL_SCOPE_CHOICES: Final[tuple[str, ...]] = (
    INSTALL_SCOPE_BOTH,
    INSTALL_SCOPE_USER,
    INSTALL_SCOPE_PROJECT,
)

SETUP_PRESET_ENTERPRISE_READONLY: Final[str] = "enterprise-readonly"
SETUP_PRESET_TEAM_RUNBOOK: Final[str] = "team-runbook"
SETUP_PRESET_CHOICES: Final[tuple[str, ...]] = (
    SETUP_PRESET_ENTERPRISE_READONLY,
    SETUP_PRESET_TEAM_RUNBOOK,
)

# Default write-enabled subfolders. The vault root itself is deliberately never
# allowlisted by setup.
DEFAULT_WRITE_SUBFOLDERS: Final[tuple[str, ...]] = ("_memory", "_drafts", "_journal")

# Runtime environment keys embedded into the MCP client config. Datacron's
# Settings derive these from the ``DATACRON_`` prefix; they are named
# explicitly here because the client config is plain JSON, not a Settings load.
_ENV_VAULT_ROOT: Final[str] = ENV_VAULT_ROOT
_ENV_MEMORY_ROOT: Final[str] = ENV_MEMORY_ROOT
_ENV_READ_PATHS: Final[str] = ENV_READ_PATHS
_ENV_WRITE_PATHS: Final[str] = ENV_WRITE_PATHS
_ENV_DURABILITY: Final[str] = "DATACRON_DURABILITY"
_ENV_TOOL_PROFILE: Final[str] = "DATACRON_TOOL_PROFILE"

_WriterT = TypeVar("_WriterT", bound=Callable[..., Any])

# Reported by the setup summary when the written targets hold different durability modes.
DURABILITY_MIXED: Final[str] = "mixed"
_ENV_RUNBOOK_VAULT: Final[str] = "DATACRON_RUNBOOK_VAULT"
_ENV_EXTRA_READ_VAULTS: Final[str] = "DATACRON_EXTRA_READ_VAULTS"
_ENV_READ_ONLY: Final[str] = ENV_READ_ONLY
FOLDER_VAULT: Final[str] = "vault"
FOLDER_MEMORY: Final[str] = "memory"
FOLDER_RUNBOOK: Final[str] = "runbook"
FOLDER_WRITE: Final[str] = "write"
_ENV_TRUE: Final[str] = "true"

_WINDOWS_ENVIRONMENT_KEY: Final[str] = "Environment"
_WINDOWS_ENVIRONMENT_BROADCAST: Final[str] = "Environment"
_HWND_BROADCAST: Final[int] = 0xFFFF
_WM_SETTINGCHANGE: Final[int] = 0x001A
_SMTO_ABORTIFHUNG: Final[int] = 0x0002
_BROADCAST_TIMEOUT_MS: Final[int] = 5000

_KNOWN_SYNC_PATH_PARTS: Final[frozenset[str]] = KNOWN_DRIVE_FOLDERS | {"onedrive", "syncthing"}

_MCP_SERVER_KEY: Final[str] = "datacron"

# Win32 FILE_ATTRIBUTE_REPARSE_POINT. The stdlib exposes the stat constant only
# on Windows, so cross-platform type checking uses the portable numeric value.
_FILE_ATTRIBUTE_REPARSE_POINT: Final[int] = 0x0400


class ResetGuardError(RuntimeError):
    """Raised when a reset target fails validation before any deletion."""


class ResetExecutionError(RuntimeError):
    """Raised when deletion of a validated reset target fails."""


@dataclass(frozen=True)
class ResetResult:
    """Files removed by one surgical reset."""

    config_removed: bool
    index_removed: bool
    previous_copy: Path | None = None


@dataclass(frozen=True)
class MachineWriteEnvResult:
    """Outcome of the explicit user-wide write-allowlist step."""

    requested_value: str
    effective_value: str
    previous_value: str | None
    action: Literal["created", "replaced", "unchanged", "preserved", "manual-export"]
    export_command: str | None = None


@dataclass(frozen=True)
class SetupPlan:
    """Fully-resolved choices for a setup run.

    All paths are taken as-is; :func:`run_setup` resolves them. This object is
    what the CLI produces from flags and/or interactive answers.

    Attributes:
        vault_path: Markdown vault root to initialize and serve.
        memory_vault_path: Optional dedicated memory vault root. When set,
            ``.datacron/`` and ``_memory/`` live under this directory while
            ``vault_path`` remains untouched by Datacron sidecars. When unset,
            a memory vault the existing client entry for ``vault_path`` names
            is kept, unless ``single_vault`` is set.
        single_vault: Return a Dual-Vault install to Single-Vault: the client
            entry loses ``DATACRON_MEMORY_ROOT`` instead of keeping it.
        build_index: Whether to build the FTS5 index during setup.
        enable_write: ``True`` enables the confined write tools, ``False``
            removes an existing write allowlist from the client config, and
            ``None`` leaves whatever the config already holds.
        write_paths: Write-allowlisted directories when ``enable_write`` is set.
            An empty list falls back to the three default vault subfolders.
        machine_wide_write: Apply the allowlist to the user environment after
            explicit opt-in.
        replace_existing_write_env: Replace a different existing user value.
            False preserves it; setup never merges values silently.
        client: Target MCP client (:data:`CLIENT_CHOICES`). ``all`` auto-detects
            every installed client and registers Datacron with each.
        install_scope: Which config scopes to write for detected clients
            (:data:`INSTALL_SCOPE_CHOICES`).
        durability: Durability mode (:data:`VALID_DURABILITY_MODES`).
        tool_profile: Tool profile written to the client entry
            (:data:`VALID_TOOL_PROFILES`), or ``None`` to leave whatever the
            client config already holds.
        read_only: ``True`` selects certified read-only mode, ``False``
            removes it from the client config, and ``None`` leaves whatever
            the config already holds.
        runbook_vault_path: The folder of the vault that holds runbooks, written
            to the client entry, or ``None`` to leave whatever it already holds.
            It must lie inside ``vault_path``.
        force: Overwrite an existing ``VAULT.yaml``.
        reset: Remove the generated config and index before setup.
        locale: Catalog locale for the messages setup produces (errors and
            warnings). The CLI and the Companion set it; other callers keep
            English.
        claude_clients_as_detected: Register ``claude-desktop`` and
            ``claude-code`` like any detected client (per-scope config files
            and outcomes) instead of the direct Claude Desktop writer and the
            Claude Code paste snippet. The Companion and the migration engine
            set it; the setup command keeps the snippet.
        keep_client_write: Each detected client entry keeps its own write
            allowlist and read-only mode, whatever the setting of the others:
            ``enable_write``, ``write_paths`` and ``read_only`` are ignored for
            those entries. Only the folders that moved to the memory vault are
            rewritten; an entry without write access gains none and an entry
            that cannot be read is left untouched and reported as failed. It
            requires ``claude_clients_as_detected`` and is dropped by an active
            read-only policy.
        default_durability: Durability mode given to an entry that holds none
            and when ``durability`` is ``None``; ``None`` means
            :data:`DEFAULT_DURABILITY_MODE`. An existing entry keeps its value.
        keep_own_memory_vaults: Set by setup itself when the existing entries
            disagree on the memory vault: each entry keeps its own, and a
            client with no entry for this vault is not registered.
        on_copy_kept: Told each copy of ``VAULT.yaml`` made by the reset, the
            forced initialization or a team template, as soon as it is made.
    """

    vault_path: Path
    memory_vault_path: Path | None = None
    single_vault: bool = False
    build_index: bool = True
    enable_write: bool | None = None
    write_paths: list[Path] = field(default_factory=list)
    machine_wide_write: bool = False
    replace_existing_write_env: bool = False
    client: str = CLIENT_ALL
    install_scope: str = INSTALL_SCOPE_BOTH
    durability: str | None = None
    tool_profile: str | None = None
    read_only: bool | None = None
    runbook_vault_path: Path | None = None
    force: bool = False
    reset: bool = False
    vault_config_overrides: dict[str, Any] = field(default_factory=dict)
    locale: str = DEFAULT_LOCALE
    claude_clients_as_detected: bool = False
    keep_client_write: bool = False
    default_durability: str | None = None
    keep_own_memory_vaults: bool = False
    on_copy_kept: Callable[[Path], None] | None = None


@dataclass(frozen=True)
class SetupResult:
    """Outcome of :func:`run_setup`, for rendering a summary.

    Attributes:
        bootstrap: The vault initialization result.
        indexed_notes: Notes indexed during setup, or ``None`` if skipped.
        index_error: Index failure details, or ``None`` when built or intentionally skipped.
        index_damaged: Whether that failure is a damaged index file, which only a
            rebuild repairs.
        client_config_path: Written MCP client config, or ``None`` when no
            file was written (``claude-code`` and ``none``).
        stdio_config: A ready-to-paste stdio MCP config snippet for clients that
            Datacron does not write directly (``claude-code``), else ``None``.
        write_paths: The write-allowlisted directories the written client
            config holds, preserved entries included; empty when writing is
            disabled. With no config written, the directories requested.
        machine_write_env: Result of the explicit user-wide environment step.
        read_only: Whether the written client config selects certified
            read-only mode, or whether it was requested when none was written.
        durability: The selected durability mode.
        tool_profile: The tool profile this run wrote, or ``None`` when it left
            the client config's profile as it was.
        memory_vault_path: Resolved dedicated memory vault root, when configured.
        runbook_vault_path: The runbook vault the written configs hold, a
            preserved one included, or ``None`` when there is none.
        client_installs: Per-client registration outcomes, one per config
            scope, for every client except the direct Claude Desktop writer
            and the Claude Code snippet (unless the plan registers them like
            detected clients).
        reset_result: Surgical reset outcome, when reset was requested.
        warnings: Non-fatal messages surfaced to the operator.
        client_errors: Client configurations that were requested and could
            not be written; any entry makes the setup a failure.
        created_vault: The vault folder this run created, or ``None``.
        created_memory_vault: The memory folder this run created, or ``None``.
        memory_hidden: Whether existing memory notes stop being shown.
        no_client_found: Whether clients were wanted and none was found.
        entries_written: Whether at least one user-scope client entry was written.
        read_only_kept: Whether a written entry stays read-only although the run
            did not ask for it.
        installer_record_moved: Which folder the Windows installer remembered
            was replaced (``"vault"`` or ``"memory"``), or ``None``.
        created_folders: The runbooks and write folders this run created.
        previous_copy: Full path of the copy kept of VAULT.yaml before this run
            changed it, or ``None``.
    """

    bootstrap: BootstrapResult
    indexed_notes: int | None
    index_error: str | None
    client_config_path: Path | None
    write_paths: list[Path]
    read_only: bool
    durability: str
    index_damaged: bool = False
    previous_copy: str | None = None
    memory_vault_path: Path | None = None
    tool_profile: str | None = None
    runbook_vault_path: Path | None = None
    machine_write_env: MachineWriteEnvResult | None = None
    stdio_config: str | None = None
    client_installs: list[InstallOutcome] = field(default_factory=list)
    reset_result: ResetResult | None = None
    warnings: list[str] = field(default_factory=list)
    client_errors: list[str] = field(default_factory=list)
    created_vault: Path | None = None
    created_memory_vault: Path | None = None
    memory_hidden: bool = False
    no_client_found: bool = False
    entries_written: bool = False
    read_only_kept: bool = False
    installer_record_moved: str | None = None
    created_folders: tuple[Path, ...] = ()


def apply_setup_preset(
    preset: str,
    plan: SetupPlan,
    *,
    explicit_fields: set[str] | None = None,
    locale: str = DEFAULT_LOCALE,
) -> SetupPlan:
    """Apply enterprise configuration defaults to ``plan`` for ``preset``."""
    explicit = explicit_fields or set()
    cleaned = preset.strip().lower()
    if cleaned not in SETUP_PRESET_CHOICES:
        raise ValueError(
            t(
                "cli.setup.unknown_preset",
                locale=locale,
                preset=preset,
                choices=", ".join(SETUP_PRESET_CHOICES),
            )
        )
    if cleaned == SETUP_PRESET_ENTERPRISE_READONLY:
        if "enable_write" in explicit and plan.enable_write:
            raise ValueError(t("cli.setup.preset_ro_no_write", locale=locale))
        if "write_paths" in explicit and plan.write_paths:
            raise ValueError(t("cli.setup.preset_ro_no_write_paths", locale=locale))
        if "runbook_vault_path" in explicit and plan.runbook_vault_path is not None:
            raise ValueError(t("cli.setup.preset_ro_no_runbook", locale=locale))
        if "read_only" in explicit and plan.read_only is False:
            raise ValueError(t("cli.setup.preset_ro_no_mutable", locale=locale))
        return replace(
            plan,
            read_only=True,
            enable_write=False,
            write_paths=[],
            durability=plan.durability if "durability" in explicit else "strict",
            tool_profile=plan.tool_profile if "tool_profile" in explicit else "essential",
        )
    if "read_only" in explicit and plan.read_only:
        raise ValueError(t("cli.setup.preset_team_no_ro", locale=locale))
    if "enable_write" in explicit and plan.enable_write is False:
        raise ValueError(t("cli.setup.preset_team_no_disable_write", locale=locale))
    default_runbook = (
        plan.vault_path.expanduser().resolve() / RUNBOOKS_SUBFOLDER_NAME
        if plan.memory_vault_path is None
        else plan.memory_vault_path.expanduser().resolve() / RUNBOOKS_SUBFOLDER_NAME
    )
    return replace(
        plan,
        read_only=False,
        enable_write=plan.enable_write if "enable_write" in explicit else True,
        durability=plan.durability if "durability" in explicit else "strict",
        tool_profile=plan.tool_profile if "tool_profile" in explicit else "standard",
        runbook_vault_path=(
            plan.runbook_vault_path if "runbook_vault_path" in explicit else default_runbook
        ),
    )


def _validate_plan(plan: SetupPlan) -> None:
    """Reject a plan with out-of-range enumerated values before any I/O."""
    locale = plan.locale
    if plan.client not in CLIENT_CHOICES:
        raise ValueError(
            t(
                "cli.setup.unknown_client",
                locale=locale,
                client=repr(plan.client),
                choices=list(CLIENT_CHOICES),
            )
        )
    if plan.install_scope not in INSTALL_SCOPE_CHOICES:
        raise ValueError(
            t(
                "cli.setup.unknown_install_scope",
                locale=locale,
                scope=repr(plan.install_scope),
                choices=list(INSTALL_SCOPE_CHOICES),
            )
        )
    if plan.durability is not None and plan.durability not in VALID_DURABILITY_MODES:
        raise ValueError(
            t(
                "cli.setup.unknown_durability",
                locale=locale,
                durability=repr(plan.durability),
                choices=sorted(VALID_DURABILITY_MODES),
            )
        )
    if plan.tool_profile is not None and plan.tool_profile not in VALID_TOOL_PROFILES:
        raise ValueError(
            t(
                "cli.setup.unknown_tool_profile",
                locale=locale,
                profile=repr(plan.tool_profile),
                choices=sorted(VALID_TOOL_PROFILES),
            )
        )
    if plan.keep_client_write and not plan.claude_clients_as_detected:
        raise ValueError(t("cli.setup.keep_client_write_requires_detected", locale=locale))
    if plan.machine_wide_write and not plan.enable_write:
        raise ValueError(t("cli.setup.plan_machine_wide_requires_write", locale=locale))
    if plan.enable_write is False and plan.write_paths:
        raise ValueError(t("cli.setup.write_paths_with_opt_out", locale=locale))
    if plan.single_vault and plan.memory_vault_path is not None:
        raise ValueError(t("cli.setup.single_vault_conflict", locale=locale))
    if plan.runbook_vault_path is not None and not _runbook_vault_inside(plan):
        # Its files share the vault's paths, locks and operation journal; a folder
        # outside the vault would have neither.
        raise ValueError(
            t(
                "cli.setup.runbook_vault_outside",
                locale=locale,
                runbook=plan.runbook_vault_path,
                vault=plan.vault_path,
                subfolder=RUNBOOKS_SUBFOLDER_NAME,
            )
        )


def _runbook_vault_inside(plan: SetupPlan) -> bool:
    """Return whether the plan's runbook folder lies where the server can serve it."""
    if plan.runbook_vault_path is None:
        return True
    try:
        runbook_vault_folder(
            plan.vault_path,
            plan.runbook_vault_path,
            memory_root=plan.memory_vault_path,
        )
    except RunbookScopeError:
        return False
    return True


def _scopes_for(install_scope: str) -> tuple[str, ...]:
    """Map an install-scope selection to concrete client config scopes."""
    if install_scope == INSTALL_SCOPE_USER:
        return (SCOPE_USER,)
    if install_scope == INSTALL_SCOPE_PROJECT:
        return (SCOPE_PROJECT,)
    return (SCOPE_USER, SCOPE_PROJECT)


def _is_linked_path(path: Path, *, locale: str = DEFAULT_LOCALE) -> bool:
    """Return whether ``path`` is a symlink or Windows link reparse point.

    Inspection is deliberately fail-closed: only a missing path is considered
    safe. Any other inspection failure prevents the reset. Cloud placeholders
    (OneDrive Files-On-Demand) carry their own reparse tag and are not links.
    """
    try:
        path_stat = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ResetGuardError(
            t("cli.setup.reset_cannot_inspect", locale=locale, path=path, detail=exc)
        ) from exc

    if stat.S_ISLNK(path_stat.st_mode):
        return True
    if sys.platform.casefold() == "win32":
        attributes = getattr(path_stat, "st_file_attributes", None)
        if attributes is None:
            raise ResetGuardError(
                t("cli.setup.reset_cannot_read_attributes", locale=locale, path=path)
            )
        if not bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT):
            return False
        reparse_tag = getattr(path_stat, "st_reparse_tag", None)
        if reparse_tag is None:
            return True
        return reparse_tag in LINK_REPARSE_TAGS
    return is_link_stat(path_stat)


def _guard_reset_paths(
    vault_root: Path,
    config_path: Path,
    index_dir: Path,
    *,
    locale: str = DEFAULT_LOCALE,
) -> tuple[Path, Path]:
    """Validate the two allowlisted reset targets without following links."""
    vault = Path(os.path.abspath(vault_root))
    sidecar = Path(os.path.abspath(vault / SIDECAR_DIR_NAME))
    config = Path(os.path.abspath(config_path))
    index = Path(os.path.abspath(index_dir))

    if sidecar.name != SIDECAR_DIR_NAME or sidecar.parent != vault:
        raise ResetGuardError(t("cli.setup.reset_invalid_sidecar", locale=locale, path=sidecar))
    if config.name != VAULT_CONFIG_FILENAME or config.parent != sidecar:
        raise ResetGuardError(t("cli.setup.reset_invalid_config", locale=locale, path=config))
    if index.name != INDEX_DIR_NAME or index.parent != sidecar or index == index.parent:
        raise ResetGuardError(t("cli.setup.reset_invalid_index", locale=locale, path=index))

    inspected_paths = (
        ("vault", vault),
        ("sidecar", sidecar),
        ("config", config),
        ("index", index),
    )
    for label, path in inspected_paths:
        if _is_linked_path(path, locale=locale):
            raise ResetGuardError(
                t(
                    "cli.setup.reset_target_linked",
                    locale=locale,
                    label=t(f"cli.setup.reset_label_{label}", locale=locale),
                    path=path,
                )
            )

    directory_paths = (("vault", vault), ("sidecar", sidecar), ("index", index))
    for label, path in directory_paths:
        if path.exists() and not path.is_dir():
            raise ResetGuardError(
                t(
                    "cli.setup.reset_target_not_directory",
                    locale=locale,
                    label=t(f"cli.setup.reset_label_{label}", locale=locale),
                    path=path,
                )
            )
    if config.exists() and not config.is_file():
        raise ResetGuardError(t("cli.setup.reset_config_not_file", locale=locale, path=config))

    return config, index


def _safe_rmtree_no_links(root: Path, *, locale: str = DEFAULT_LOCALE) -> None:
    """Recursively remove ``root``, refusing any symlink or NTFS junction inside."""
    if _is_linked_path(root, locale=locale):
        raise ResetGuardError(t("cli.setup.reset_link_refused", locale=locale, path=root))
    with os.scandir(root) as it:
        entries = list(it)
    for entry in entries:
        entry_path = Path(entry.path)
        if _is_linked_path(entry_path, locale=locale):
            raise ResetGuardError(t("cli.setup.reset_link_refused", locale=locale, path=entry_path))
        if entry.is_dir(follow_symlinks=False):
            _safe_rmtree_no_links(entry_path, locale=locale)
        else:
            entry_path.unlink()
    root.rmdir()


def reset_user_state(
    vault_root: Path,
    *,
    config_path: Path | None = None,
    index_dir: Path | None = None,
    locale: str = DEFAULT_LOCALE,
) -> ResetResult:
    """Remove only the allowlisted Datacron config and generated index."""
    # The folder reset is the sidecar host itself: never resolve it through the environment.
    config_candidate = (
        sidecar_vault_config(vault_root, memory_root=vault_root)
        if config_path is None
        else config_path
    )
    index_candidate = (
        sidecar_index_dir(vault_root, memory_root=vault_root) if index_dir is None else index_dir
    )
    config, index = _guard_reset_paths(vault_root, config_candidate, index_candidate, locale=locale)
    _require_no_pending_batch(config.parent, locale)

    # Before anything is removed: a configuration that cannot be copied stays.
    previous_copy: Path | None = None
    if config.is_file() and config.stat().st_size:
        try:
            previous_copy = keep_backup(config)
        except OSError as exc:
            raise ResetExecutionError(
                t("cli.setup.reset_failed", locale=locale, path=config)
            ) from exc

    index_removed = False
    if index.exists():
        try:
            _safe_rmtree_no_links(index, locale=locale)
        except OSError as exc:
            raise ResetExecutionError(
                t("cli.setup.reset_failed", locale=locale, path=index)
            ) from exc
        index_removed = True

    config_removed = False
    if config.exists() or config.is_symlink():
        try:
            config.unlink()
        except OSError as exc:
            raise ResetExecutionError(
                t("cli.setup.reset_failed", locale=locale, path=config)
            ) from exc
        config_removed = True

    _LOGGER.info(
        "cli.setup reset completed (vault=%s, config_removed=%s, index_removed=%s, "
        "previous_copy=%s)",
        vault_root,
        config_removed,
        index_removed,
        previous_copy,
    )
    return ResetResult(
        config_removed=config_removed,
        index_removed=index_removed,
        previous_copy=previous_copy,
    )


async def _build_index(
    vault_root: Path,
    settings: Settings,
    *,
    memory_root: Path | None = None,
) -> int:
    """Reconcile the FTS5 index for ``vault_root`` and return notes indexed.

    Mirrors the incremental path of ``datacron index``: unchanged notes are
    skipped, changed ones re-chunked, vanished ones deleted.
    """
    index_settings = settings.model_copy(
        update={"vault_root": vault_root, "memory_root": memory_root}
    )
    config = (
        load_vault_config(
            sidecar_vault_config(vault_root, settings=index_settings, memory_root=memory_root)
        )
        or VaultConfig()
    )
    reader = build_configured_reader(vault_root, settings=index_settings, memory_root=memory_root)
    chunker = MarkdownChunker(max_tokens=index_settings.chunk_max_tokens)
    store = SQLiteFTS5Store(
        term_map=config.query_expansion,
        archive_tags=config.archive_tags,
    )
    await store.open(sidecar_index_db(vault_root, settings=index_settings, memory_root=memory_root))
    try:
        stats = await reconcile(store, reader, chunker, mtime_gate=True)
    finally:
        await store.close()
    return int(stats["reindexed_notes"])


def default_write_paths(
    vault_root: Path,
    memory_root: Path | None = None,
) -> list[Path]:
    """Return the three confined default write subfolders for single- or dual-vault setups."""
    return [
        (memory_root if memory_root is not None and name == MEMORY_SUBFOLDER_NAME else vault_root)
        / name
        for name in DEFAULT_WRITE_SUBFOLDERS
    ]


def _resolve_write_paths(
    plan: SetupPlan,
    vault_root: Path,
    memory_root: Path | None = None,
) -> list[Path]:
    """Resolve explicit write roots or the three confined defaults."""
    candidates = plan.write_paths or default_write_paths(vault_root, memory_root)
    resolved: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        path = candidate.expanduser().resolve()
        if path not in seen:
            resolved.append(path)
            seen.add(path)
    return resolved


def _serialize_write_paths(write_paths: list[Path]) -> str:
    """Serialize a write allowlist with the current platform's path separator."""
    return os.pathsep.join(str(path) for path in write_paths)


def _load_winreg() -> RegistryModule:
    """Load the Windows-only registry module without breaking Unix imports."""
    return cast("RegistryModule", importlib.import_module("winreg"))


def _is_windows() -> bool:
    """Return whether user environment persistence uses the Windows registry."""
    return os.name == "nt"


def _read_windows_user_write_env(winreg: RegistryModule) -> tuple[str | None, int | None]:
    """Read the current HKCU write allowlist and its registry value type."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _WINDOWS_ENVIRONMENT_KEY,
            0,
            winreg.KEY_READ,
        ) as key:
            raw_value, value_type = winreg.QueryValueEx(key, _ENV_WRITE_PATHS)
    except FileNotFoundError:
        return None, None
    return str(raw_value), value_type


def get_user_write_env() -> str | None:
    """Return the current user-level write allowlist, if one is visible."""
    if not _is_windows():
        return os.environ.get(_ENV_WRITE_PATHS)
    value, _value_type = _read_windows_user_write_env(_load_winreg())
    return value


def _write_windows_user_write_env(
    winreg: RegistryModule,
    value: str,
    existing_type: int | None,
) -> None:
    """Write ``DATACRON_WRITE_PATHS`` under ``HKCU\\Environment``."""
    value_type = (
        existing_type if existing_type in {winreg.REG_SZ, winreg.REG_EXPAND_SZ} else winreg.REG_SZ
    )
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        _WINDOWS_ENVIRONMENT_KEY,
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        winreg.SetValueEx(key, _ENV_WRITE_PATHS, 0, value_type, value)


def _broadcast_environment_change() -> None:
    """Notify Windows applications that the user environment changed."""
    import ctypes  # noqa: PLC0415

    result = ctypes.c_size_t()
    windll_attribute = "windll"
    windll = getattr(ctypes, windll_attribute)
    sent = windll.user32.SendMessageTimeoutW(
        _HWND_BROADCAST,
        _WM_SETTINGCHANGE,
        0,
        ctypes.c_wchar_p(_WINDOWS_ENVIRONMENT_BROADCAST),
        _SMTO_ABORTIFHUNG,
        _BROADCAST_TIMEOUT_MS,
        ctypes.byref(result),
    )
    if sent == 0:
        get_last_error_attribute = "get_last_error"
        last_error = getattr(ctypes, get_last_error_attribute)()
        raise OSError(last_error, "Could not broadcast the user environment change")


def configure_user_write_env(
    write_paths: list[Path],
    *,
    replace_existing: bool = False,
) -> MachineWriteEnvResult:
    """Apply or render the explicit user-wide write allowlist without silent merges."""
    requested = _serialize_write_paths(write_paths)
    if _is_windows():
        winreg = _load_winreg()
        previous, existing_type = _read_windows_user_write_env(winreg)
        if previous == requested:
            return MachineWriteEnvResult(requested, requested, previous, "unchanged")
        if previous is not None and not replace_existing:
            return MachineWriteEnvResult(requested, previous, previous, "preserved")
        _write_windows_user_write_env(winreg, requested, existing_type)
        _broadcast_environment_change()
        action: Literal["created", "replaced"] = "created" if previous is None else "replaced"
        return MachineWriteEnvResult(requested, requested, previous, action)

    previous = os.environ.get(_ENV_WRITE_PATHS)
    if previous is not None and previous != requested and not replace_existing:
        export = f"export {_ENV_WRITE_PATHS}={shlex.quote(previous)}"
        return MachineWriteEnvResult(requested, previous, previous, "preserved", export)
    export = f"export {_ENV_WRITE_PATHS}={shlex.quote(requested)}"
    return MachineWriteEnvResult(requested, requested, previous, "manual-export", export)


def _single_writer_warning(vault_root: Path, *, locale: str = DEFAULT_LOCALE) -> str | None:
    """Warn heuristically for network and well-known synchronized vault paths."""
    path_text = str(vault_root)
    is_unc = path_text.startswith("\\\\")
    parts = {part.casefold() for part in vault_root.parts}
    is_synced = any(part.startswith(known) for part in parts for known in _KNOWN_SYNC_PATH_PARTS)
    if not is_unc and not is_synced:
        return None
    return t("cli.setup.single_writer_warning", locale=locale)


def _prepare_write_setup(
    plan: SetupPlan,
    vault_root: Path,
    memory_root: Path | None,
    warnings: list[str],
) -> tuple[list[Path], MachineWriteEnvResult | None]:
    """Create opted-in write roots and optionally configure the user environment."""
    if not plan.enable_write:
        return [], None

    write_paths = (
        _resolve_write_paths(plan, vault_root)
        if memory_root is None
        else _resolve_write_paths(plan, vault_root, memory_root)
    )
    for write_path in write_paths:
        write_path.mkdir(parents=True, exist_ok=True)
    if plan.runbook_vault_path is not None:
        plan.runbook_vault_path.expanduser().resolve().mkdir(parents=True, exist_ok=True)
    single_writer_warning = _single_writer_warning(memory_root or vault_root, locale=plan.locale)
    if single_writer_warning is not None:
        warnings.append(single_writer_warning)
    if not plan.machine_wide_write:
        return write_paths, None

    try:
        machine_write_env = configure_user_write_env(
            write_paths,
            replace_existing=plan.replace_existing_write_env,
        )
    except OSError as exc:
        warnings.append(t("cli.setup.user_env_not_updated", locale=plan.locale, detail=exc))
        _LOGGER.warning("cli.setup user environment update failed: %s", exc)
        return write_paths, None
    _LOGGER.info("cli.setup user environment action=%s", machine_write_env.action)
    return write_paths, machine_write_env


def _ensure_docs_vault_dir(vault_path: Path, *, locale: str = DEFAULT_LOCALE) -> Path:
    """Resolve and create the docs vault directory without initializing a sidecar."""
    resolved = vault_path.expanduser().resolve()
    if resolved.exists() and not resolved.is_dir():
        raise NotADirectoryError(t("cli.setup.not_a_directory", locale=locale, path=resolved))
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _require_no_pending_batch(sidecar: Path, locale: str) -> None:
    """Refuse to delete or rewrite VAULT.yaml while a batch waits to be recovered.

    Recovery compares the file with the pending receipt: losing it loses the batch.
    """
    if has_pending_batch_receipt(sidecar):
        raise ConfigPendingBatchError(t("config_contract.pending_batch", locale=locale))


def _reset_for_setup(vault_root: Path, locale: str) -> ResetResult:
    """Reset ``vault_root``, reporting reset failures in ``locale``."""
    return reset_user_state(vault_root, locale=locale)


def _bootstrap_setup_vaults(
    plan: SetupPlan,
) -> tuple[Path, Path | None, BootstrapResult, ResetResult | None]:
    """Initialize single or dual vaults and optional reset state for ``plan``."""
    reset_result: ResetResult | None = None

    def kept(copy: Path | None) -> None:
        # Told at once: a later step can fail, and the summary would never name it.
        if copy is not None and plan.on_copy_kept is not None:
            plan.on_copy_kept(copy)

    if plan.memory_vault_path is not None:
        vault_root = _ensure_docs_vault_dir(plan.vault_path, locale=plan.locale)
        if plan.reset:
            reset_result = _reset_for_setup(plan.memory_vault_path, plan.locale)
            kept(reset_result.previous_copy)
        mem_bootstrap = initialize_vault(plan.memory_vault_path, force=plan.force)
        kept(mem_bootstrap.previous_copy)
        memory_root = mem_bootstrap.vault_path
        (memory_root / MEMORY_SUBFOLDER_NAME).mkdir(parents=True, exist_ok=True)
        bootstrap = BootstrapResult(
            vault_path=vault_root,
            sidecar_path=mem_bootstrap.sidecar_path,
            config_path=mem_bootstrap.config_path,
            vault_id=mem_bootstrap.vault_id,
            created=mem_bootstrap.created,
            previous_copy=mem_bootstrap.previous_copy,
        )
        return vault_root, memory_root, bootstrap, reset_result

    if plan.reset:
        reset_result = _reset_for_setup(plan.vault_path, plan.locale)
        kept(reset_result.previous_copy)
    bootstrap = initialize_vault(plan.vault_path, force=plan.force)
    kept(bootstrap.previous_copy)
    return bootstrap.vault_path, None, bootstrap, reset_result


def _enforce_setup_write_roots(plan: SetupPlan, allowed_roots: tuple[Path, ...]) -> SetupPlan:
    if plan.runbook_vault_path is not None and not any(
        is_surely_within(plan.runbook_vault_path.expanduser().resolve(), root)
        for root in allowed_roots
    ):
        raise ValueError(t("cli.setup.runbook_outside_allowed_write_roots", locale=plan.locale))
    resolved_vault = plan.vault_path.expanduser().resolve()
    resolved_memory = (
        None if plan.memory_vault_path is None else plan.memory_vault_path.expanduser().resolve()
    )
    default_roots = (
        default_write_paths(resolved_vault)
        if resolved_memory is None
        else default_write_paths(resolved_vault, resolved_memory)
    )
    if plan.write_paths:
        resolved_candidates = [candidate.expanduser().resolve() for candidate in plan.write_paths]
        if resolved_candidates != default_roots:
            for resolved in resolved_candidates:
                if not any(is_surely_within(resolved, root) for root in allowed_roots):
                    raise ValueError(
                        t(
                            "cli.setup.write_path_outside_allowed_roots",
                            locale=plan.locale,
                            path=resolved,
                        )
                    )
            return plan
        allowed_selected = [
            path
            for path in resolved_candidates
            if any(is_surely_within(path, root) for root in allowed_roots)
        ]
        if not allowed_selected:
            raise ValueError(
                t("cli.setup.defaults_outside_allowed_write_roots", locale=plan.locale)
            )
        return replace(plan, write_paths=allowed_selected)
    if not plan.enable_write:
        return plan
    allowed_defaults = [
        path
        for path in default_roots
        if any(is_surely_within(path, root) for root in allowed_roots)
    ]
    if not allowed_defaults:
        raise ValueError(t("cli.setup.defaults_outside_allowed_write_roots", locale=plan.locale))
    return replace(plan, write_paths=allowed_defaults)


def _enforce_read_only_setup(plan: SetupPlan, *, read_only_enforced: bool) -> SetupPlan:
    if not read_only_enforced:
        return plan
    if (
        plan.enable_write
        or plan.write_paths
        or plan.machine_wide_write
        or plan.force
        or plan.reset
        or plan.vault_config_overrides
        or plan.runbook_vault_path is not None
        or plan.read_only is False
    ):
        raise ValueError(t("cli.setup.policy_read_only_refused", locale=plan.locale))
    return replace(
        plan,
        read_only=True,
        enable_write=False,
        write_paths=[],
        runbook_vault_path=None,
        keep_client_write=False,
    )


def resolve_policy_tool_profile(
    allowed: Sequence[str],
    *,
    held: str | None = None,
    requested: str | None = None,
) -> str | None:
    """Return the tool profile to write under an ``allowed_tool_profiles`` ceiling.

    The one rule shared by setup, ``mcp install`` and the Companion. Precedence:
    the profile the entry already ``held`` when allowed; else the ``requested``
    one when allowed; else the default profile when allowed; else the first
    allowed profile. ``None`` means nothing has to be written: the held profile
    stays, or the entry holds no profile and the default is allowed (the key is
    not added). A held profile that is not allowed is always replaced.
    """
    if not allowed:
        return None
    held_name = held.strip().lower() if held is not None and held.strip() else None
    if held_name is not None and held_name in allowed:
        return None
    if requested is not None and requested.strip().lower() in allowed:
        return requested.strip().lower()
    if DEFAULT_TOOL_PROFILE in allowed:
        return None if held_name is None else DEFAULT_TOOL_PROFILE
    return allowed[0]


def _apply_policy_ceilings(
    plan: SetupPlan,
    policy: EnterprisePolicy,
    warnings: list[str],
) -> SetupPlan:
    updated = plan
    if policy.require_strict_durability and updated.durability != "strict":
        warnings.append(t("cli.setup.policy_strict_durability_override", locale=plan.locale))
        updated = replace(updated, durability="strict")
    if policy.allowed_tool_profiles:
        selected_profile = resolve_policy_tool_profile(
            policy.allowed_tool_profiles, held=updated.tool_profile
        )
        if selected_profile is not None:
            warnings.append(
                t(
                    "cli.setup.policy_tool_profile_restricted",
                    locale=updated.locale,
                    allowed=", ".join(policy.allowed_tool_profiles),
                    selected=selected_profile,
                )
            )
            updated = replace(updated, tool_profile=selected_profile)
    if policy.allowed_write_roots:
        updated = _enforce_setup_write_roots(updated, policy.allowed_write_roots)
    return updated


def _enforce_setup_policy(
    plan: SetupPlan,
    settings: Settings,
    policy: EnterprisePolicy | None,
    warnings: list[str],
) -> SetupPlan:
    """Enforce active read-only and enterprise policy ceilings on ``SetupPlan``."""
    if plan.keep_client_write:
        # Each entry keeps its own settings, so the plan's global write choice is moot:
        # leaving it would create folders and check roots no entry is given.
        plan = replace(plan, enable_write=None, write_paths=[], read_only=None)
    read_only_enforced = settings.read_only or (policy is not None and policy.force_read_only)
    updated = _enforce_read_only_setup(plan, read_only_enforced=read_only_enforced)
    if policy is None:
        return updated
    return _apply_policy_ceilings(updated, policy, warnings)


def _wanted_write_folders(plan: SetupPlan) -> list[tuple[str, Path]]:
    """Return the folders writing would use that a person named, by kind.

    Datacron's own default subfolders are not among them.
    """
    if not plan.enable_write:
        return []
    vault = plan.vault_path.expanduser().resolve()
    memory = plan.memory_vault_path
    own = set(default_write_paths(vault))
    roots = [vault]
    if memory is not None:
        roots.append(memory.expanduser().resolve())
        own.update(default_write_paths(vault, roots[-1]))
    # A preset fills in this one: nobody typed it, so nobody is asked about it.
    own.update(root / RUNBOOKS_SUBFOLDER_NAME for root in roots)
    wanted: list[tuple[str, Path]] = []
    runbook = plan.runbook_vault_path
    if runbook is not None and runbook.expanduser().resolve() not in own:
        wanted.append((FOLDER_RUNBOOK, runbook))
    wanted.extend(
        (FOLDER_WRITE, path) for path in plan.write_paths if path.expanduser().resolve() not in own
    )
    return wanted


def _missing_folders(plan: SetupPlan) -> list[tuple[str, Path]]:
    """Return the folders of ``plan`` that do not exist yet, by kind."""
    wanted: list[tuple[str, Path | None]] = [
        (FOLDER_VAULT, plan.vault_path),
        (FOLDER_MEMORY, plan.memory_vault_path),
        *_wanted_write_folders(plan),
    ]
    missing: dict[Path, str] = {}
    for kind, folder in wanted:
        if folder is None:
            continue
        resolved = folder.expanduser().resolve()
        if not resolved.exists():
            missing.setdefault(resolved, kind)
    return [(kind, folder) for folder, kind in missing.items()]


def folders_to_create(plan: SetupPlan) -> list[tuple[str, Path]]:
    """Return the folders :func:`run_setup` would create for ``plan``, before it runs.

    A memory folder the client entries name is included, so that one that has
    disappeared is named instead of recreated empty without a word.
    """
    try:
        # A memory folder on a locked disk is named by the entry but cannot be looked at.
        return _missing_folders(_inherit_memory_vault(plan, []))
    except (SystemPolicyError, ValueError, OSError) as exc:
        _LOGGER.warning("cli.setup could not read the memory vault in use: %s", exc)
    return _missing_folders(plan)


def _user_targets(vault_root: Path, include: tuple[str, ...] | None = None) -> list[ClientTarget]:
    try:
        return discover_targets(scopes=(SCOPE_USER,), project_dir=vault_root, include=include)
    except (ClaudeDesktopConfigError, MCPClientError, OSError, RuntimeError, ValueError) as exc:
        _LOGGER.warning("cli.setup could not list the client configurations: %s", exc)
        return []


def assistant_entries(vault_root: Path) -> AssistantEntries:
    """Read the user-scope Datacron entries of the detected clients, read only."""
    return read_assistant_entries(_user_targets(vault_root))


def vaults_being_left(plan: SetupPlan) -> list[AssistantEntry]:
    """Return the user entries a run would move away from their vault.

    Empty unless every user-scope entry this run writes names another vault.
    """
    if plan.client == CLIENT_NONE or SCOPE_USER not in _scopes_for(plan.install_scope):
        return []
    # Setup only prints a snippet for Claude Code then: nothing is moved.
    if plan.client == CLIENT_CLAUDE_CODE and not plan.claude_clients_as_detected:
        return []
    include = None if plan.client == CLIENT_ALL else (plan.client,)
    found = read_assistant_entries(_user_targets(plan.vault_path, include))
    if any(same_folder(entry.vault, plan.vault_path) for entry in found.entries):
        return []
    return list(found.entries)


def record_installer_folders(vault_root: Path) -> str | None:
    """Keep the Windows installer's remembered folders in step with the assistants.

    Only the installed program writes, and only when every user-scope entry agrees.
    Return which remembered folder was replaced, see :func:`record_folders`.

    Raises:
        OSError: If the registry refuses a read or a write.
    """
    if not (_is_windows() and getattr(sys, "frozen", False)):
        return None
    return record_folders(_load_winreg, Path(sys.executable), assistant_entries(vault_root))


def _apply_vault_overrides(
    plan: SetupPlan, settings: Settings, vault_root: Path, memory_root: Path | None
) -> str | None:
    """Write the template's ``VAULT.yaml`` values and return the path of any copy kept."""
    if not plan.vault_config_overrides:
        return None
    override_settings = settings.model_copy(
        update={"vault_root": vault_root, "memory_root": memory_root}
    )
    snap = read_vault_config_snapshot(vault_root, settings=override_settings)
    return write_vault_config_cas(
        vault_root,
        plan.vault_config_overrides,
        settings=override_settings,
        expected_hash=snap.content_hash if snap.present else None,
        expect_absent=not snap.present,
    ).previous_copy


async def run_setup(plan: SetupPlan) -> SetupResult:
    """Run the full setup sequence for ``plan`` and return a summary.

    Steps: reset the generated config and index (optional), initialize the
    sidecar, resolve write settings, configure the selected MCP client, then build
    the index (optional). Index failures are deferred so they never roll back a
    successful client configuration. Client configuration failures are captured as
    warnings rather than aborting an otherwise-successful vault initialization.

    Args:
        plan: The resolved setup choices.

    Returns:
        A :class:`SetupResult` describing everything that was done.

    Raises:
        ValueError: If the plan carries an invalid enumerated value.
        NotADirectoryError: If the vault path exists but is not a directory.
        ResetGuardError: If a reset target fails safety validation.
        ResetExecutionError: If a validated reset target cannot be removed.
    """
    _validate_plan(plan)
    warnings: list[str] = []
    asked_read_only = plan.read_only is True
    settings = enforce_system_policy(get_settings())
    _, active_policy = load_system_policy()
    plan = _inherit_memory_vault(plan, warnings)
    _validate_plan(plan)
    plan = _enforce_setup_policy(plan, settings, active_policy, warnings)
    _require_separate_roots(plan)
    before_memory_check = len(warnings)
    _warn_hidden_memory(plan, warnings)
    memory_hidden = len(warnings) > before_memory_check

    _LOGGER.info(
        "cli.setup started (vault=%s, memory_vault=%s, client=%s)",
        plan.vault_path,
        plan.memory_vault_path,
        plan.client,
    )
    missing = _missing_folders(plan)
    vault_folders = dict(missing)
    vault_root, memory_root, bootstrap, reset_result = _bootstrap_setup_vaults(plan)
    _require_loadable_vault_config(
        vault_root, memory_root=memory_root or vault_root, locale=plan.locale
    )
    previous_copy = _apply_vault_overrides(plan, settings, vault_root, memory_root)
    if previous_copy is not None and plan.on_copy_kept is not None:
        plan.on_copy_kept(Path(previous_copy))

    write_paths, machine_write_env = _prepare_write_setup(plan, vault_root, memory_root, warnings)

    extra_env = (
        _build_extra_env(plan, write_paths)
        if memory_root is None
        else _build_extra_env(plan, write_paths, memory_root, vault_root)
    )
    removed_env = _removed_env_keys(plan)
    client_errors: list[str] = []
    written_envs: list[tuple[str, Mapping[str, object]]] = []
    client_config_path, stdio_config, client_installs = _register_setup_clients(
        plan,
        vault_root=vault_root,
        memory_root=memory_root,
        extra_env=extra_env,
        removed_env=removed_env,
        active_policy=active_policy,
        warnings=warnings,
        client_errors=client_errors,
        written_envs=written_envs,
    )
    written_envs.extend(
        (f"{outcome.display_name} ({outcome.scope})", outcome.env)
        for outcome in client_installs
        if outcome.installed and outcome.env is not None
    )
    effective_write_paths, effective_read_only = _effective_settings(
        written_envs,
        requested_write_paths=write_paths,
        requested_read_only=plan.read_only is True,
        warnings=warnings,
        locale=plan.locale,
    )

    indexed_notes: int | None = None
    index_error: str | None = None
    index_damaged = False
    if plan.build_index:
        try:
            indexed_notes = await (
                _build_index(vault_root, settings)
                if memory_root is None
                else _build_index(vault_root, settings, memory_root=memory_root)
            )
            _LOGGER.info("cli.setup indexed %d notes for %s", indexed_notes, vault_root)
        except Exception as exc:
            _LOGGER.warning("cli.setup indexing failed for %s: %s", vault_root, exc)
            index_damaged = is_index_damaged(exc)
            index_error = f"{type(exc).__name__}: {exc}"

    entries_written = client_config_path is not None or any(
        outcome.installed and outcome.scope == SCOPE_USER for outcome in client_installs
    )
    moved: str | None = None
    if (
        entries_written
        and not client_errors
        and all(outcome.installed for outcome in client_installs)
        and not plan.keep_own_memory_vaults
    ):
        try:
            moved = record_installer_folders(vault_root)
        except OSError as exc:
            warnings.append(t("cli.setup.installer_record_failed", locale=plan.locale, detail=exc))
            _LOGGER.warning("cli.setup could not update the installer's folders: %s", exc)

    _LOGGER.info("cli.setup completed for %s", vault_root)
    return SetupResult(
        created_vault=vault_folders.get(FOLDER_VAULT),
        created_memory_vault=vault_folders.get(FOLDER_MEMORY),
        created_folders=tuple(
            folder for kind, folder in missing if kind in {FOLDER_RUNBOOK, FOLDER_WRITE}
        ),
        memory_hidden=memory_hidden,
        no_client_found=(
            plan.client != CLIENT_NONE
            and not client_installs
            and client_config_path is None
            and stdio_config is None
            and not client_errors
            and not plan.keep_own_memory_vaults
        ),
        entries_written=entries_written,
        read_only_kept=not asked_read_only
        and any(env_flag_enabled(env.get(_ENV_READ_ONLY)) for _label, env in written_envs),
        installer_record_moved=moved,
        bootstrap=bootstrap,
        indexed_notes=indexed_notes,
        index_error=index_error,
        index_damaged=index_damaged,
        previous_copy=previous_copy,
        client_config_path=client_config_path,
        write_paths=effective_write_paths,
        read_only=effective_read_only,
        durability=_effective_durability(written_envs, plan.durability),
        tool_profile=_effective_tool_profile(written_envs, plan.tool_profile),
        runbook_vault_path=_effective_runbook_vault(written_envs, plan.runbook_vault_path),
        memory_vault_path=None if plan.keep_own_memory_vaults else memory_root,
        machine_write_env=machine_write_env,
        stdio_config=stdio_config,
        client_installs=client_installs,
        reset_result=reset_result,
        warnings=warnings,
        client_errors=client_errors,
    )


def _register_setup_clients(
    plan: SetupPlan,
    *,
    vault_root: Path,
    memory_root: Path | None,
    extra_env: dict[str, str],
    removed_env: tuple[str, ...],
    active_policy: EnterprisePolicy | None,
    warnings: list[str],
    client_errors: list[str],
    written_envs: list[tuple[str, Mapping[str, object]]],
) -> tuple[Path | None, str | None, list[InstallOutcome]]:
    """Register Datacron in the client target(s) chosen by ``plan``."""
    client_config_path: Path | None = None
    stdio_config: str | None = None
    client_installs: list[InstallOutcome] = []
    if plan.client == CLIENT_ALL:
        client_installs = _install_detected_clients(
            plan,
            vault_root,
            extra_env,
            removed_env,
            warnings,
            client_errors,
            include=None,
            memory_root=memory_root,
            policy=active_policy,
        )
    elif plan.client == CLIENT_CLAUDE_DESKTOP and not plan.claude_clients_as_detected:
        client_config_path = _register_desktop_direct(
            plan,
            vault_root=vault_root,
            memory_root=memory_root,
            extra_env=extra_env,
            removed_env=removed_env,
            policy=active_policy,
            warnings=warnings,
            client_errors=client_errors,
            written_envs=written_envs,
        )
    elif plan.client == CLIENT_CLAUDE_CODE and not plan.claude_clients_as_detected:
        stdio_config = _register_code_snippet(
            plan,
            vault_root=vault_root,
            memory_root=memory_root,
            extra_env=extra_env,
            removed_env=removed_env,
            policy=active_policy,
            warnings=warnings,
            client_errors=client_errors,
            written_envs=written_envs,
        )
    elif plan.client != CLIENT_NONE:
        client_installs = _install_detected_clients(
            plan,
            vault_root,
            extra_env,
            removed_env,
            warnings,
            client_errors,
            include=(plan.client,),
            memory_root=memory_root,
            policy=active_policy,
        )
        if (
            plan.client == CURSOR
            and client_installs
            and not any(outcome.installed for outcome in client_installs)
        ):
            try:
                cursor_env = _snippet_env(
                    plan,
                    CURSOR,
                    vault_root=vault_root,
                    memory_root=memory_root,
                    extra_env=extra_env,
                    removed_env=removed_env,
                    policy=active_policy,
                    warnings=warnings,
                )
                if cursor_env is not None and not _topology_refusal(cursor_env, locale=plan.locale):
                    stdio_config = claude_code_stdio_config(vault_root, cursor_env)
            except ClaudeDesktopConfigError:
                stdio_config = None
    return client_config_path, stdio_config, client_installs


def _register_desktop_direct(
    plan: SetupPlan,
    *,
    vault_root: Path,
    memory_root: Path | None,
    extra_env: dict[str, str],
    removed_env: tuple[str, ...],
    policy: EnterprisePolicy | None,
    warnings: list[str],
    client_errors: list[str],
    written_envs: list[tuple[str, Mapping[str, object]]],
) -> Path | None:
    """Write the Claude Desktop config directly; return its path when written."""
    try:
        desktop_env: Mapping[str, str] | None = extra_env
        if plan.keep_own_memory_vaults:
            desktop_env = _env_for_own_memory(
                extra_env,
                _existing_vault_envs(vault_root, plan.client, plan.install_scope),
                vault_root,
                memory_root,
            )
        if desktop_env is None:
            warnings.append(_not_registered_warning(plan, ["Claude Desktop"]))
            return None
        refusal = _merged_env_refusal(
            _held_desktop_env(),
            _client_env(vault_root, desktop_env),
            removed_env,
            locale=plan.locale,
        )
        if refusal is not None:
            raise ClaudeDesktopConfigError(refusal)
        config_path = _localized(install_claude_desktop_config, plan.locale)(
            vault_root,
            extra_env=_clamp_claude_desktop_tool_profile(
                dict(desktop_env), policy, warnings, locale=plan.locale
            ),
            removed_env=removed_env,
            default_env={_ENV_DURABILITY: plan.default_durability or DEFAULT_DURABILITY_MODE},
        )
        written_envs.append(("Claude Desktop", datacron_env_in_config(config_path)))
    except ClaudeDesktopConfigError as exc:
        client_errors.append(
            t("cli.setup.claude_desktop_not_written", locale=plan.locale, detail=exc)
        )
        _LOGGER.warning("cli.setup client config failed: %s", exc)
        return None
    return config_path


def _register_code_snippet(
    plan: SetupPlan,
    *,
    vault_root: Path,
    memory_root: Path | None,
    extra_env: dict[str, str],
    removed_env: tuple[str, ...],
    policy: EnterprisePolicy | None,
    warnings: list[str],
    client_errors: list[str],
    written_envs: list[tuple[str, Mapping[str, object]]],
) -> str | None:
    """Return the Claude Code paste snippet, or ``None`` when none can be offered."""
    env = _snippet_env(
        plan,
        CLIENT_CLAUDE_CODE,
        vault_root=vault_root,
        memory_root=memory_root,
        extra_env=extra_env,
        removed_env=removed_env,
        policy=policy,
        warnings=warnings,
    )
    if env is None:
        warnings.append(_not_registered_warning(plan, ["Claude Code"]))
        return None
    refusal = _topology_refusal(env, locale=plan.locale)
    if refusal is not None:
        client_errors.append(
            t("cli.setup.snippet_refused", locale=plan.locale, client="Claude Code", detail=refusal)
        )
        return None
    written_envs.append(("Claude Code", env))
    return claude_code_stdio_config(vault_root, env)


def _require_loadable_vault_config(
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    locale: str = DEFAULT_LOCALE,
) -> None:
    """Refuse to wire clients to a vault whose ``VAULT.yaml`` does not load.

    An existing, malformed config is kept by setup without ``--force``, and the
    index step then failed on it and was reported as merely deferred: setup
    exited 0 with "setup complete" on a vault that ``status`` and ``index``
    could not open.
    """
    config_path = sidecar_vault_config(vault_root, memory_root=memory_root)
    try:
        load_vault_config(config_path)
    except (ValueError, yaml.YAMLError) as exc:
        raise ValueError(
            t(
                "cli.setup.config_does_not_load",
                locale=locale,
                path=config_path,
                detail=describe_config_error(exc),
            )
        ) from exc


def _client_env(vault_root: Path, extra_env: Mapping[str, str]) -> dict[str, str]:
    """Return the environment a fresh client entry for ``vault_root`` holds."""
    return {
        _ENV_VAULT_ROOT: str(vault_root),
        _ENV_READ_PATHS: str(vault_root),
        **extra_env,
    }


def _effective_durability(
    written_envs: list[tuple[str, Mapping[str, object]]],
    requested: str | None,
) -> str:
    """Return the durability mode the written configs hold, preserved values included.

    ``written_envs`` only lists the targets that were written. When they hold
    different modes the result is :data:`DURABILITY_MIXED`.
    """
    fallback = requested or DEFAULT_DURABILITY_MODE
    held_modes: list[str] = []
    for _label, env in written_envs:
        held = env.get(_ENV_DURABILITY)
        held_modes.append(
            held if isinstance(held, str) and held in VALID_DURABILITY_MODES else fallback
        )
    if not held_modes:
        return fallback
    if len(set(held_modes)) > 1:
        return DURABILITY_MIXED
    return held_modes[0]


def _effective_tool_profile(
    written_envs: list[tuple[str, Mapping[str, object]]],
    requested: str | None,
) -> str | None:
    """Return the tool profile the written configs hold, preserved values included.

    With no config written the requested profile is all there is to report.
    """
    if not written_envs:
        return requested
    held = written_envs[0][1].get(_ENV_TOOL_PROFILE)
    return held if isinstance(held, str) else None


def _effective_runbook_vault(
    written_envs: list[tuple[str, Mapping[str, object]]],
    requested: Path | None,
) -> Path | None:
    """Return the runbook vault the written configs hold, preserved values included."""
    if not written_envs:
        return None if requested is None else requested.expanduser().resolve()
    held = written_envs[0][1].get(_ENV_RUNBOOK_VAULT)
    return Path(held) if isinstance(held, str) and held else None


def _env_settings(env: Mapping[str, object]) -> tuple[list[Path], bool]:
    write_value = env.get(_ENV_WRITE_PATHS)
    write_paths = (
        [Path(part) for part in split_env_paths(write_value)]
        if isinstance(write_value, str)
        else []
    )
    return write_paths, env_flag_enabled(env.get(_ENV_READ_ONLY))


def _effective_settings(
    written_envs: list[tuple[str, Mapping[str, object]]],
    *,
    requested_write_paths: list[Path],
    requested_read_only: bool,
    warnings: list[str],
    locale: str = DEFAULT_LOCALE,
) -> tuple[list[Path], bool]:
    """Return the write allowlist and read-only mode the written configs hold.

    The summary used to print what the run asked for. Preserved settings are
    part of what the server runs with, so a rerun without --read-only printed
    "read-only: no" over a config that still said true. When clients were
    written with different preserved values, each is named in a warning.
    """
    if not written_envs:
        return requested_write_paths, requested_read_only
    settings = [(label, _env_settings(env)) for label, env in written_envs]
    first = settings[0][1]
    if any(values != first for _label, values in settings[1:]):
        details = "; ".join(
            t(
                "cli.setup.settings_differ_item",
                locale=locale,
                label=label,
                paths=(
                    os.pathsep.join(str(path) for path in paths)
                    if paths
                    else t("cli.setup.write_disabled", locale=locale)
                ),
                read_only=t(
                    "cli.setup.answer_yes" if read_only else "cli.setup.answer_no", locale=locale
                ),
            )
            for label, (paths, read_only) in settings
        )
        warnings.append(t("cli.setup.settings_differ", locale=locale, details=details))
    return first


def _existing_vault_envs(
    vault_root: Path,
    client: str,
    install_scope: str,
) -> list[Mapping[str, object]] | None:
    """Return the Datacron entries written for ``vault_root`` this run would touch.

    The clients and scopes are the ones setup would configure. Unreadable
    configs are isolated per target so one broken client file never hides
    healthy entries; ``None`` is returned only when no matching entry could be
    read and at least one config read failed.
    """
    envs: list[Mapping[str, object]] = []
    failed = 0
    if client == CLIENT_CLAUDE_DESKTOP:
        try:
            envs.append(datacron_env_in_config(config_path_for_platform()))
        except (ClaudeDesktopConfigError, OSError, ValueError) as exc:
            _LOGGER.warning("cli.setup could not read existing client settings: %s", exc)
            return None
    elif client != CLIENT_NONE:
        try:
            targets = discover_targets(
                scopes=_scopes_for(install_scope),
                project_dir=vault_root,
                include=None if client == CLIENT_ALL else (client,),
            )
        except (ClaudeDesktopConfigError, MCPClientError, OSError, ValueError) as exc:
            _LOGGER.warning("cli.setup could not discover existing client targets: %s", exc)
            return None
        for target in targets:
            try:
                found = read_datacron_env(target)
            except (ClaudeDesktopConfigError, MCPClientError, OSError, ValueError) as exc:
                failed += 1
                _LOGGER.warning(
                    "cli.setup could not read existing client settings from %s: %s",
                    target.config_path,
                    exc,
                )
                continue
            if found:
                envs.append(found)
    matching = [env for env in envs if env_names_vault(env, vault_root)]
    if not matching and failed > 0:
        return None
    return matching


def existing_client_durability(
    vault_root: Path,
    client: str,
    install_scope: str,
) -> str | None:
    """Return the durability mode every existing entry for ``vault_root`` holds, or ``None``.

    ``None`` also means the entries hold different modes: no single value
    describes them, and callers must not write one client's value to another.
    """
    modes = existing_client_durabilities(vault_root, client, install_scope)
    return next(iter(modes)) if len(modes) == 1 else None


def existing_client_durabilities(
    vault_root: Path,
    client: str,
    install_scope: str,
) -> frozenset[str]:
    """Return the distinct durability modes the existing entries for ``vault_root`` hold."""
    envs = _existing_vault_envs(vault_root, client, install_scope)
    if not envs:
        return frozenset()
    held_modes: set[str] = set()
    for env in envs:
        held = env.get(_ENV_DURABILITY)
        if isinstance(held, str) and held in VALID_DURABILITY_MODES:
            held_modes.add(held)
    return frozenset(held_modes)


def existing_client_settings(
    vault_root: Path,
    client: str,
    install_scope: str,
) -> tuple[bool, bool] | None:
    """Return ``(writing, read_only)`` held by an existing entry for this vault.

    Interactive setup offers these as the prompt defaults, so pressing Enter on
    a rerun keeps the current setting instead of answering "no". The first
    Datacron entry written for ``vault_root`` among the clients this run would
    configure decides; ``None`` means there is none, or none could be read.
    """
    envs = _existing_vault_envs(vault_root, client, install_scope)
    if not envs:
        return None
    write_paths, read_only = _env_settings(envs[0])
    return bool(write_paths), read_only


@dataclass(frozen=True, slots=True)
class RegisteredClientEntry:
    """Write settings held by one MCP client entry registered for a vault."""

    client_id: str
    display_name: str
    scope: str
    write_paths: tuple[Path, ...]
    read_only: bool
    memory_root: Path | None = None
    runbook_vault: Path | None = None
    extra_read_vaults: tuple[tuple[str, Path], ...] | None = None
    extra_read_vaults_invalid: bool = False


def _entry_extra_read_vaults(
    env: Mapping[str, object], vault_root: Path
) -> tuple[tuple[tuple[str, Path], ...] | None, bool]:
    """Return ``(mounts, invalid)`` for the extra read vaults an entry env holds.

    ``mounts`` is ``None`` when the entry sets none. A value that cannot be parsed,
    or that holds a relative path (the server would resolve it against a working
    directory ``doctor`` cannot know), is reported as invalid instead of guessed.
    """
    raw = env.get(_ENV_EXTRA_READ_VAULTS)
    if not isinstance(raw, str):
        return None, False
    if not raw.strip():
        # The server parses a blank value to no mounts, which is not the same as unset.
        return (), False
    try:
        raw_mapping = parse_extra_read_vaults_raw(raw)
        if any(
            not Path(str(target).strip()).expanduser().is_absolute()
            for target in raw_mapping.values()
        ):
            return None, True
        parsed = parse_extra_read_vaults(raw)
        effective = effective_extra_read_vaults(vault_root, extra_read_vaults=parsed)
    except (ValueError, TypeError, OSError):
        return None, True
    return tuple(sorted(effective.items())), False


def _entry_absolute_path(env: Mapping[str, object], key: str) -> Path | None:
    """Return the absolute path an env value names, or ``None`` when unset or relative.

    The server resolves a relative value against a working directory ``doctor``
    cannot know, so such a value is dropped instead of guessed.
    """
    raw = env.get(key)
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw.strip()).expanduser()
    return candidate if candidate.is_absolute() else None


class RegisteredClientEntries(list[RegisteredClientEntry]):
    """The readable client entries, plus the configuration files that could not be read."""

    def __init__(self) -> None:
        super().__init__()
        self.unreadable: list[Path] = []


def registered_client_entries(vault_root: Path) -> RegisteredClientEntries | None:
    """Return the Datacron entries every detected MCP client holds for ``vault_root``.

    Read-only: nothing is created or rewritten. ``doctor`` uses it because the MCP
    server takes its write boundary from the client entry, not from the shell that
    runs the diagnostic. One unreadable config file is listed in ``unreadable``
    and the others are still read; ``None`` means the configs could not be listed.
    """
    entries = RegisteredClientEntries()
    try:
        targets = discover_targets(
            scopes=_scopes_for(INSTALL_SCOPE_BOTH),
            project_dir=vault_root,
        )
        for target in targets:
            try:
                env = read_datacron_env(target)
            except (MCPClientError, OSError, ValueError, RuntimeError) as exc:
                _LOGGER.warning("doctor could not read %s: %s", target.config_path, exc)
                if target.config_path not in entries.unreadable:
                    entries.unreadable.append(target.config_path)
                continue
            if not env or not env_names_vault(env, vault_root):
                continue
            write_paths, read_only = _env_settings(env)
            extra_mounts, extra_invalid = _entry_extra_read_vaults(env, vault_root)
            if extra_invalid:
                _LOGGER.warning(
                    "doctor ignores the client entry %s: its DATACRON_EXTRA_READ_VAULTS "
                    "cannot be read or holds a relative path",
                    target.client_id,
                )
            entries.append(
                RegisteredClientEntry(
                    client_id=target.client_id,
                    display_name=target.display_name,
                    scope=target.scope,
                    write_paths=tuple(write_paths),
                    read_only=read_only,
                    memory_root=_entry_absolute_path(env, _ENV_MEMORY_ROOT),
                    runbook_vault=_entry_absolute_path(env, _ENV_RUNBOOK_VAULT),
                    extra_read_vaults=extra_mounts,
                    extra_read_vaults_invalid=extra_invalid,
                )
            )
    # RuntimeError: Path.home() cannot be resolved (service accounts, stripped env).
    except (ClaudeDesktopConfigError, MCPClientError, OSError, ValueError, RuntimeError) as exc:
        _LOGGER.warning("doctor could not read registered client entries: %s", exc)
        return None
    return entries


# Why a client entry keeps a migrated source in place (see SourceClientUse.reason).
SOURCE_USE_SOURCE: Final[str] = "source"
SOURCE_USE_UNDETERMINED: Final[str] = "undetermined"
SOURCE_USE_UNREADABLE: Final[str] = "unreadable"
# A path that still holds an unexpanded variable: ${NAME}, $NAME or %NAME%.
_UNEXPANDED_VARIABLE: Final[re.Pattern[str]] = re.compile(
    r"\$\{[^}]*\}|\$[A-Za-z_]|%[A-Za-z_][^%]*%"
)
_SOURCE_USE_ERRORS: Final[tuple[type[BaseException], ...]] = (
    MCPClientError,
    OSError,
    ValueError,
    RuntimeError,
    RecursionError,
)
# The folders a migration removes from the docs vault.
_SOURCE_FOLDERS: Final[frozenset[str]] = frozenset(
    os.path.normcase(name) for name in (SIDECAR_DIR_NAME, *MEMORY_ROOT_SUBFOLDERS)
)
# The subcommand whose --vault option the server honors; `datacron-mcp` ignores its arguments.
_SERVE_COMMAND: Final[str] = "serve"


@dataclass(frozen=True, slots=True)
class SourceClientUse:
    """One MCP client entry that still depends on a docs vault's own memory folders.

    ``config_path`` is ``None`` for the single generic row returned when the client
    configurations could not even be listed. ``server_name`` is the key of the entry in
    the client file.
    """

    display_name: str
    scope: str
    config_path: Path | None
    reason: str
    server_name: str = SERVER_NAME


def _unresolved_path(value: str) -> bool:
    """Tell whether a configured path cannot be turned into one absolute location."""
    if _UNEXPANDED_VARIABLE.search(value):
        return True
    return not Path(value.strip()).expanduser().is_absolute()


def _parts_below(path: Path, root: Path) -> tuple[str, ...] | None:
    """Return the path parts of ``path`` below ``root``, or ``None`` when it is not below.

    The platform's own comparison runs first; then every existing ancestor of ``path``
    is compared to ``root`` with ``os.path.samefile``, so a link, an extended-length
    prefix, an administrative share, a short 8.3 name or a differently cased path still match. An
    ``OSError`` is left to the caller, which must not treat it as a pass.
    """
    # Strict: a lexical match on a locked disk could turn a block into a pass.
    path_key, root_key = (
        Path(os.path.normcase(str(item.expanduser().resolve()))) for item in (path, root)
    )
    if path_key.is_relative_to(root_key):
        return path_key.relative_to(root_key).parts
    if not root.exists():
        return None
    tail: list[str] = []
    current = path.expanduser().resolve(strict=False)
    while True:
        if current.exists() and os.path.samefile(current, root):
            return tuple(reversed(tail))
        parent = current.parent
        if parent == current:
            return None
        tail.append(os.path.normcase(current.name))
        current = parent


def _memory_use_reason(memory_value: object, vault_root: Path) -> str:
    """Relate a configured memory root to ``vault_root``: ``source`` or no block (``""``)."""
    if not isinstance(memory_value, str) or _unresolved_path(memory_value):
        return SOURCE_USE_UNDETERMINED
    below = _parts_below(Path(memory_value.strip()), vault_root)
    return SOURCE_USE_SOURCE if below is not None else ""


def _vault_use_reason(vault_value: object, vault_root: Path) -> str:
    """Relate the vault of an entry without a memory root to ``vault_root``."""
    if not isinstance(vault_value, str) or _unresolved_path(vault_value):
        return SOURCE_USE_UNDETERMINED
    below = _parts_below(Path(vault_value.strip()), vault_root)
    if below is not None and (not below or below[0] in _SOURCE_FOLDERS):
        return SOURCE_USE_SOURCE
    return ""


def _env_value(env: Mapping[str, object], name: str) -> object | None:
    """Return the value of ``name`` in ``env``, comparing the key names case-insensitively.

    ``None`` stands for absent, blank or whitespace only.
    """
    value: object | None = env.get(name)
    if value is None:
        folded = name.casefold()
        value = next(
            (
                item
                for key, item in env.items()
                if isinstance(key, str) and key.casefold() == folded
            ),
            None,
        )
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _vault_from_args(args: Sequence[str]) -> str | None:
    """Return the vault a ``--vault X``, ``--vault=X``, ``-v X`` or ``-vX`` argument names.

    Only the options after a ``serve`` token count: ``datacron mcp serve`` takes its vault
    from them, while ``datacron-mcp`` (``mcp_entry``) ignores its arguments and a launcher's
    own ``-v`` (``docker run -v``, ``uvx -v``) is something else. The last occurrence wins.
    """
    if _SERVE_COMMAND not in args:
        return None
    rest = args[args.index(_SERVE_COMMAND) + 1 :]
    found: str | None = None
    for index, arg in enumerate(rest):
        value: str | None = None
        if arg in ("--vault", "-v"):
            value = rest[index + 1] if index + 1 < len(rest) else None
        elif arg.startswith("--vault="):
            value = arg[len("--vault=") :]
        elif arg.startswith("-v") and not arg.startswith("--"):
            value = arg[2:]
        if value is not None and value.strip():
            found = value
    return found


def _same_vault(first: object, second: str) -> bool:
    """Tell whether two vault values name the same folder; ``ValueError`` when unknowable."""
    if not isinstance(first, str) or _unresolved_path(first) or _unresolved_path(second):
        raise ValueError("unresolved vault")
    return _parts_below(Path(first.strip()), Path(second.strip())) == ()


def _readings(
    env: Mapping[str, object], args: Sequence[str]
) -> list[tuple[object | None, object | None]]:
    """Return the ``(vault, memory)`` pairs the server started from this entry may resolve.

    The shell may cause a block, never a pass: a client started from a launcher does not
    inherit the variables of the terminal that runs the migration. So the readings without
    the shell and with it are both returned, and the caller keeps the blocking one.

    The ``--vault`` option replaces the vault, and the memory root then applies unless
    ``DATACRON_VAULT_ROOT`` names another vault (``settings_for_cli_vault`` in
    cli_support.py). The shell memory root is read only when neither the entry nor a
    ``--vault`` option names a vault.
    """
    entry_vault = _env_value(env, _ENV_VAULT_ROOT)
    entry_memory = _env_value(env, _ENV_MEMORY_ROOT)
    arg_vault = _vault_from_args(args)
    shell_vault = _env_value(os.environ, _ENV_VAULT_ROOT)
    if arg_vault is not None:
        if _unresolved_path(arg_vault):
            raise ValueError("unresolved --vault")
        env_vaults = [entry_vault] if entry_vault is not None else [None, shell_vault]
        readings: list[tuple[object | None, object | None]] = []
        for env_vault in env_vaults:
            foreign = env_vault is not None and not _same_vault(env_vault, arg_vault)
            readings.append((arg_vault, None if foreign else entry_memory))
        return readings
    if entry_vault is not None:
        return [(entry_vault, entry_memory)]
    shell_memory = _env_value(os.environ, _ENV_MEMORY_ROOT)
    return [
        (None, entry_memory),
        (shell_vault, entry_memory if entry_memory is not None else shell_memory),
    ]


_SEVERITY: Final[dict[str | None, int]] = {
    None: 0,
    SOURCE_USE_UNDETERMINED: 1,
    SOURCE_USE_SOURCE: 2,
}


def _reading_reason(
    vault_value: object | None, memory_value: object | None, scope: str, vault_root: Path
) -> str | None:
    """Decide one reading: the memory root first, then the vault, then the fallback."""
    try:
        if memory_value is not None:
            reason = _memory_use_reason(memory_value, vault_root)
        elif vault_value is not None:
            reason = _vault_use_reason(vault_value, vault_root)
        else:
            reason = SOURCE_USE_SOURCE if scope == SCOPE_PROJECT else SOURCE_USE_UNDETERMINED
    except (OSError, ValueError, RuntimeError):
        return SOURCE_USE_UNDETERMINED
    return reason or None


def _source_use_reason(
    env: Mapping[str, object], args: Sequence[str], scope: str, vault_root: Path
) -> str | None:
    """Return why the entry keeps ``vault_root``'s own memory in use, or ``None``.

    The memory root decides first. Without one, the vault decides; with neither, a project
    entry falls back to the working directory. Where the readings with and without the
    shell differ, the blocking one wins.
    """
    try:
        readings = _readings(env, args)
    except (OSError, ValueError, RuntimeError):
        return SOURCE_USE_UNDETERMINED
    reasons = [_reading_reason(vault, memory, scope, vault_root) for vault, memory in readings]
    return max(reasons, key=lambda reason: _SEVERITY[reason])


def _config_mentions_datacron(path: Path) -> bool:
    """Return whether the raw bytes of an unparsable config could hold a Datacron entry.

    NUL bytes are dropped first, so a UTF-16 file is searched like any other.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return True
    return b"datacron" in raw.replace(b"\x00", b"").lower()


def clients_using_source(vault_root: Path) -> list[SourceClientUse]:
    """Return the MCP client entries that still use ``vault_root``'s own memory folders.

    Read-only. A migration must not remove ``.datacron/``, ``_memory/`` and
    ``_runbooks/`` from the docs vault while an entry binds a client to them: the
    client would silently lose its memory. Every client configuration found on this
    computer is read, also those of clients that are no longer detected, and every server
    entry that is Datacron under any name. An entry that names this vault without a memory
    vault, or whose memory vault lies inside it, uses the source; an entry whose vault or
    memory vault cannot be determined, or a file that cannot be read but may hold a
    Datacron entry, is reported too, because the safe answer is to keep the source. The
    runbook vault and the write paths never count.
    """
    try:
        targets = discover_unregistration_targets(
            scopes=_scopes_for(INSTALL_SCOPE_BOTH),
            project_dir=vault_root,
        )
    except _SOURCE_USE_ERRORS:
        return [SourceClientUse("", "", None, SOURCE_USE_UNREADABLE)]
    uses: list[SourceClientUse] = []
    seen: set[tuple[str, str, Path, str]] = set()
    for target in targets:
        try:
            servers = read_datacron_like_servers(target)
        except _SOURCE_USE_ERRORS:
            if not _config_mentions_datacron(target.config_path):
                continue
            rows = [(SERVER_NAME, SOURCE_USE_UNREADABLE)]
        else:
            rows = []
            for server in servers:
                reason = _source_use_reason(server.env, server.args, target.scope, vault_root)
                if reason is not None:
                    rows.append((server.name, reason))
        for name, reason in rows:
            key = (target.display_name, target.scope, _path_key(target.config_path), name)
            if key in seen:
                continue
            seen.add(key)
            uses.append(
                SourceClientUse(target.display_name, target.scope, target.config_path, reason, name)
            )
    return uses


def _keep_own_memory_vaults(
    plan: SetupPlan,
    memory_roots: Sequence[Path],
    warnings: list[str],
) -> SetupPlan:
    """Flag the plan so that every entry keeps the memory vault it uses.

    Picking the first one rewrote the other clients to it and hid their memory.
    The first root still serves as the sidecar and index of this run, so a
    sidecar is not created in the docs vault; anything that would change that
    memory vault is refused.
    """
    paths = ", ".join(str(root) for root in memory_roots)
    # One named root means the other entries are Single-Vault.
    kind = "memory_vaults_differ" if len(memory_roots) > 1 else "memory_layouts_differ"
    if plan.reset or plan.force or plan.vault_config_overrides:
        raise ValueError(t(f"cli.setup.{kind}_destructive", locale=plan.locale, paths=paths))
    warnings.append(t(f"cli.setup.{kind}", locale=plan.locale, paths=paths))
    return replace(plan, keep_own_memory_vaults=True)


def _memory_notes(root: Path) -> list[Path]:
    """Return the notes under the memory folders of ``root``, relative to it."""
    notes: list[Path] = []
    for name in MEMORY_ROOT_SUBFOLDERS:
        try:
            notes.extend(
                path.relative_to(root) for path in (root / name).rglob("*.md") if path.is_file()
            )
        except OSError as exc:
            _LOGGER.warning("cli.setup could not list %s: %s", root / name, exc)
    return notes


def _warn_hidden_memory(plan: SetupPlan, warnings: list[str]) -> None:
    """Warn when the layout this run writes stops showing existing memory notes."""
    if plan.keep_own_memory_vaults:
        return  # every entry keeps the layout it has
    vault = plan.vault_path.expanduser().resolve()
    memory = (
        None if plan.memory_vault_path is None else plan.memory_vault_path.expanduser().resolve()
    )
    if memory is not None and _path_key(memory) != _path_key(vault):
        hidden = [note for note in _memory_notes(vault) if not (memory / note).is_file()]
        if hidden:
            warnings.append(
                t(
                    "cli.setup.docs_memory_hidden",
                    locale=plan.locale,
                    count=len(hidden),
                    vault=vault,
                    memory_vault=memory,
                )
            )
        return
    if not plan.single_vault:
        return
    held = [_entry_memory_root(env, vault) for env in _known_vault_envs(vault)]
    for old_root in _distinct_roots(held):
        if old_root is None:
            continue
        count = sum(1 for note in _memory_notes(old_root) if not (vault / note).is_file())
        if count:
            warnings.append(
                t(
                    "cli.setup.memory_vault_hidden",
                    locale=plan.locale,
                    count=count,
                    memory_vault=old_root,
                )
            )


def _inherit_memory_vault(plan: SetupPlan, warnings: list[str]) -> SetupPlan:
    """Keep the memory vault of a Dual-Vault install a rerun did not name.

    Re-running setup, or a silent installer upgrade, without --memory-vault
    kept DATACRON_MEMORY_ROOT in every merged entry but rewrote
    DATACRON_READ_PATHS to the docs vault alone, so the server refused to
    start, and the bootstrap created a fresh .datacron in the docs vault the
    Dual-Vault layout promises to leave untouched. The rerun now carries on in
    Dual-Vault mode; --single-vault is the explicit way back.
    """
    if plan.memory_vault_path is not None or plan.single_vault:
        return plan
    resolved_docs_vault = plan.vault_path.expanduser().resolve()
    envs = _existing_vault_envs(plan.vault_path, plan.client, plan.install_scope) or []
    roots = _distinct_roots([_entry_memory_root(env, resolved_docs_vault) for env in envs])
    named = [root for root in roots if root is not None]
    message = "cli.setup.memory_vault_kept"
    if not envs:
        others = _known_vault_envs(resolved_docs_vault, installed_only=True) or _known_vault_envs(
            resolved_docs_vault
        )
        roots = _distinct_roots([_entry_memory_root(env, resolved_docs_vault) for env in others])
        named = [root for root in roots if root is not None]
        message = "cli.setup.memory_vault_from_other_client"
    # A Single-Vault entry beside a Dual-Vault one is a disagreement too.
    differ = len(roots) > 1
    if not named:
        return plan
    inherited = named[0]
    if differ:
        plan = _keep_own_memory_vaults(plan, named, warnings)
    else:
        warnings.append(t(message, locale=plan.locale, path=str(inherited)))
        _LOGGER.info("cli.setup kept the memory vault of the existing entry: %s", inherited)
    # The caller derived its default allowlist before the memory vault was
    # known, so it names the docs vault's _memory. The defaults are derived
    # again for the layout setup now keeps; an explicit allowlist is left as is.
    resolved_docs_vault = plan.vault_path.expanduser().resolve()
    single_vault_defaults = default_write_paths(resolved_docs_vault)
    write_paths = (
        []
        if [path.expanduser().resolve() for path in plan.write_paths] == single_vault_defaults
        else plan.write_paths
    )
    runbook_vault_path = plan.runbook_vault_path
    if (
        runbook_vault_path is not None
        and runbook_vault_path.expanduser().resolve()
        == resolved_docs_vault / RUNBOOKS_SUBFOLDER_NAME
    ):
        runbook_vault_path = inherited / RUNBOOKS_SUBFOLDER_NAME
    return replace(
        plan,
        memory_vault_path=inherited,
        write_paths=write_paths,
        runbook_vault_path=runbook_vault_path,
    )


def _removed_env_keys(plan: SetupPlan) -> tuple[str, ...]:
    """Return the client env keys this run explicitly turns off."""
    removed: list[str] = []
    if plan.single_vault:
        removed.append(_ENV_MEMORY_ROOT)
    if plan.enable_write is False:
        removed.append(_ENV_WRITE_PATHS)
    if plan.read_only is False:
        removed.append(_ENV_READ_ONLY)
    return tuple(removed)


def no_target_warning(client: str, install_scope: str, *, locale: str = DEFAULT_LOCALE) -> str:
    """Explain why a setup run found no client configuration to write.

    A client can be installed yet have no configuration for the requested scope
    (for example Claude Desktop has no project configuration), which is not the
    same as being absent.

    Args:
        client: The requested client id, or ``CLIENT_ALL``.
        install_scope: The requested install scope.
        locale: Catalog locale for the message.

    Returns:
        The localized warning text.
    """
    include = None if client == CLIENT_ALL else (client,)
    if install_scope == INSTALL_SCOPE_PROJECT:
        detected = detect_clients(include=include)
        if detected:
            return t(
                "cli.setup.client_scope_unsupported",
                locale=locale,
                clients=", ".join(detected),
                scope=repr(install_scope),
            )
    if client == CLIENT_ALL:
        return t("cli.setup.no_clients_detected", locale=locale)
    return t(
        "cli.setup.client_not_detected",
        locale=locale,
        client=repr(client),
        scope=repr(install_scope),
    )


def _clamp_tool_profile_for_existing(
    existing_env: Mapping[str, object] | None,
    supplied_env: dict[str, str],
    policy: EnterprisePolicy | None,
    warnings: list[str],
    *,
    locale: str,
) -> dict[str, str]:
    """Clamp a preserved ``DATACRON_TOOL_PROFILE`` that violates ``policy``."""
    if (
        policy is None
        or not policy.allowed_tool_profiles
        or _ENV_TOOL_PROFILE in supplied_env
        or existing_env is None
    ):
        return supplied_env
    held = existing_env.get(_ENV_TOOL_PROFILE)
    if not isinstance(held, str) or not held.strip():
        return supplied_env
    selected = resolve_policy_tool_profile(policy.allowed_tool_profiles, held=held)
    if selected is None:
        return supplied_env
    warning = t(
        "cli.setup.policy_tool_profile_restricted",
        locale=locale,
        allowed=", ".join(policy.allowed_tool_profiles),
        selected=selected,
    )
    if warning not in warnings:
        warnings.append(warning)
    return {**supplied_env, _ENV_TOOL_PROFILE: selected}


def _clamp_claude_desktop_tool_profile(
    extra_env: dict[str, str],
    policy: EnterprisePolicy | None,
    warnings: list[str],
    *,
    locale: str,
) -> dict[str, str]:
    if policy is None or not policy.allowed_tool_profiles or _ENV_TOOL_PROFILE in extra_env:
        return extra_env
    try:
        existing = datacron_env_in_config(config_path_for_platform())
    except (ClaudeDesktopConfigError, OSError, ValueError):
        return extra_env
    return _clamp_tool_profile_for_existing(existing, extra_env, policy, warnings, locale=locale)


def _localized(writer: _WriterT, locale: str) -> _WriterT:
    """Return ``writer`` bound to ``locale``; the default locale leaves it untouched.

    The installers accept a ``locale`` for the messages they raise. Binding it
    only when it differs keeps the call as before for the default locale.
    """
    if locale == DEFAULT_LOCALE:
        return writer
    return cast("_WriterT", functools.partial(writer, locale=locale))


def _with_default_durability_if_absent(
    existing_env: Mapping[str, object] | None,
    supplied_env: dict[str, str],
    default: str | None = None,
) -> dict[str, str]:
    """Supply a default mode only when neither ``supplied_env`` nor ``existing_env`` sets it.

    The default is ``best-effort`` unless the caller names another mode.
    """
    if _ENV_DURABILITY in supplied_env:
        return supplied_env
    if existing_env is not None:
        held = existing_env.get(_ENV_DURABILITY)
        if isinstance(held, str) and held.strip():
            return supplied_env
    return {**supplied_env, _ENV_DURABILITY: default or DEFAULT_DURABILITY_MODE}


def _install_detected_clients(
    plan: SetupPlan,
    vault_root: Path,
    extra_env: dict[str, str],
    removed_env: tuple[str, ...],
    warnings: list[str],
    client_errors: list[str],
    *,
    include: tuple[str, ...] | None,
    memory_root: Path | None = None,
    policy: EnterprisePolicy | None = None,
) -> list[InstallOutcome]:
    """Register Datacron with detected MCP clients in the requested scope.

    The vault root doubles as the project directory for project-scope config, so
    opening the vault as a project in an editor picks up Datacron automatically.
    ``memory_root`` and ``policy`` only matter when the plan keeps each client's
    own write setting or clamps an existing tool profile to enterprise policy.
    """
    try:
        invocation = resolve_mcp_invocation()
    except ClaudeDesktopConfigError as exc:
        client_errors.append(
            t("cli.setup.client_autoinstall_skipped", locale=plan.locale, detail=exc)
        )
        _LOGGER.warning("cli.setup could not resolve MCP command: %s", exc)
        return []

    env = _client_env(vault_root, extra_env)
    targets = discover_targets(
        scopes=_scopes_for(plan.install_scope),
        project_dir=vault_root,
        include=include,
    )
    if not targets:
        warnings.append(
            no_target_warning(
                CLIENT_ALL if include is None else include[0],
                plan.install_scope,
                locale=plan.locale,
            )
        )
        return []
    if not plan.keep_own_memory_vaults:
        return _install_on_targets(
            plan,
            targets,
            invocation=invocation,
            env=env,
            removed_env=removed_env,
            vault_root=vault_root,
            memory_root=memory_root,
            policy=policy,
            warnings=warnings,
        )
    results: list[InstallOutcome] = []
    unregistered: list[str] = []
    for target in targets:
        try:
            current = read_datacron_env(target)
        except (MCPClientError, OSError, RuntimeError, ValueError) as exc:
            results.append(_failed_outcome(target, str(exc)))
            continue
        # An entry bound to another vault is not this vault's: rewriting it would
        # move that client here, with another vault's memory.
        if current is not None and not env_names_vault(current, vault_root):
            current = None
        own_env = _env_for_own_memory(env, [current] if current else [], vault_root, memory_root)
        if current is None or own_env is None:
            unregistered.append(f"{target.display_name} ({target.scope})")
            continue
        own_memory = _entry_memory_root(current, vault_root)
        results.extend(
            _install_on_targets(
                plan,
                [target],
                invocation=invocation,
                env=own_env,
                removed_env=removed_env,
                vault_root=vault_root,
                memory_root=own_memory,
                policy=policy,
                warnings=warnings,
            )
        )
    if unregistered:
        warnings.append(_not_registered_warning(plan, unregistered))
    return results


def _install_on_targets(
    plan: SetupPlan,
    targets: list[ClientTarget],
    *,
    invocation: MCPServerInvocation,
    env: dict[str, str],
    removed_env: tuple[str, ...],
    vault_root: Path,
    memory_root: Path | None,
    policy: EnterprisePolicy | None,
    warnings: list[str],
) -> list[InstallOutcome]:
    """Write ``env`` to ``targets``, keeping what each entry holds beyond it.

    A target whose entry would no longer start the server is not written and is
    returned as failed.
    """
    accepted: list[ClientTarget] = []
    refused: list[InstallOutcome] = []
    for target in targets:
        try:
            current = read_datacron_env(target)
        except (MCPClientError, OSError, RuntimeError, ValueError):
            current = None  # the writer reports the unreadable file
        refusal = _merged_env_refusal(current, env, removed_env, locale=plan.locale)
        if refusal is None:
            accepted.append(target)
        else:
            refused.append(_failed_outcome(target, refusal))
    if not accepted:
        return refused
    return refused + _write_entries(
        plan,
        accepted,
        invocation=invocation,
        env=env,
        removed_env=removed_env,
        vault_root=vault_root,
        memory_root=memory_root,
        policy=policy,
        warnings=warnings,
    )


def _write_entries(
    plan: SetupPlan,
    targets: list[ClientTarget],
    *,
    invocation: MCPServerInvocation,
    env: dict[str, str],
    removed_env: tuple[str, ...],
    vault_root: Path,
    memory_root: Path | None,
    policy: EnterprisePolicy | None,
    warnings: list[str],
) -> list[InstallOutcome]:
    install_clients = _localized(install_targets, plan.locale)
    if plan.keep_client_write:
        return _install_keeping_write(
            plan,
            targets,
            invocation=invocation,
            env=env,
            removed_env=removed_env,
            vault_root=vault_root,
            memory_root=memory_root,
            policy=policy,
            warnings=warnings,
        )
    need_per_target_inspect = _ENV_DURABILITY not in env or (
        policy is not None and bool(policy.allowed_tool_profiles) and _ENV_TOOL_PROFILE not in env
    )
    if need_per_target_inspect:
        per_target_envs: list[dict[str, str]] = []
        for target in targets:
            try:
                existing = read_datacron_env(target)
            except (MCPClientError, OSError, ValueError):
                existing = None
            target_env = _with_default_durability_if_absent(existing, env, plan.default_durability)
            target_env = _clamp_tool_profile_for_existing(
                existing, target_env, policy, warnings, locale=plan.locale
            )
            per_target_envs.append(target_env)
        if all(item == per_target_envs[0] for item in per_target_envs[1:]):
            return install_clients(
                targets,
                command=invocation.command,
                args=list(invocation.args),
                env=per_target_envs[0],
                removed_env=removed_env,
            )
        outcomes: list[InstallOutcome] = []
        for target, target_env in zip(targets, per_target_envs, strict=True):
            outcomes.extend(
                install_clients(
                    [target],
                    command=invocation.command,
                    args=list(invocation.args),
                    env=target_env,
                    removed_env=removed_env,
                )
            )
        return outcomes
    return install_clients(
        targets,
        command=invocation.command,
        args=list(invocation.args),
        env=env,
        removed_env=removed_env,
    )


def _path_key(path: Path) -> Path:
    """Return ``path`` resolved and case-folded the way the platform compares paths.

    A folder whose disk cannot answer is compared by its spelling.
    """
    return Path(os.path.normcase(str(resolve_or_keep_spelling(path.expanduser()))))


def _relocated_write_paths(
    paths: Sequence[str],
    vault_root: Path,
    memory_root: Path,
) -> list[str]:
    """Return a write allowlist with the folders that moved to ``memory_root`` rewritten.

    A path at or under ``vault_root/<name>`` for a memory-root folder (``_memory``,
    ``_runbooks``) becomes the same path under ``memory_root``. A path that is, or
    contains, ``vault_root`` stays and gains ``memory_root/<name>`` for each of those
    folders, so it still reaches what moved. Everything else, relative values
    included, stays verbatim. The result is deduplicated in order and a second pass
    over it changes nothing.
    """
    vault = resolve_or_keep_spelling(vault_root.expanduser())
    memory = resolve_or_keep_spelling(memory_root.expanduser())
    relocated: list[str] = []
    for text in paths:
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            relocated.append(text)
            continue
        resolved = resolve_or_keep_spelling(candidate)
        resolved_key = _path_key(resolved)
        moved = next(
            (
                (old, memory / name)
                for name in MEMORY_ROOT_SUBFOLDERS
                for old in (vault / spell_as_held(resolved, vault, name),)
                if resolved_key.is_relative_to(_path_key(old))
            ),
            None,
        )
        if moved is not None:
            old, new = moved
            relocated.append(str(new.joinpath(*resolved.parts[len(_path_key(old).parts) :])))
            continue
        relocated.append(text)
        if _path_key(vault).is_relative_to(resolved_key):
            relocated.extend(str(memory / name) for name in MEMORY_ROOT_SUBFOLDERS)
    unique: dict[Path | str, str] = {}
    for text in relocated:
        key: Path | str = _path_key(Path(text)) if Path(text).expanduser().is_absolute() else text
        unique.setdefault(key, text)
    return list(unique.values())


def _repaired_dual_write_paths(
    held: list[str],
    vault_root: Path,
    memory_root: Path | None,
    old_memory: str,
) -> list[str]:
    """Move the masked ``_memory``/``_runbooks`` subpaths of a Dual-Vault entry, adding nothing."""
    if memory_root is None or roots_overlap(str(memory_root), str(vault_root)):
        return held
    repaired = relocate_memory_write_paths(held, str(vault_root), str(memory_root))
    if not roots_overlap(old_memory, str(memory_root)):
        repaired = relocate_memory_write_paths(repaired, old_memory, str(memory_root))
    return repaired


def _kept_write_paths(
    current: Mapping[str, object] | None,
    vault_root: Path,
    memory_root: Path | None,
) -> list[str]:
    """Return the write folders an entry for this vault keeps in the new layout.

    An entry that already names a memory vault is Dual-Vault: its folders are kept
    as they are and never extended. Only the folders the memory vault masks
    (``_memory`` and ``_runbooks`` under the docs vault or under a previous memory
    vault) are moved under the effective memory vault. A Single-Vault entry has the
    folders that moved rewritten.
    """
    if current is None or not env_names_vault(current, vault_root):
        return []
    value = current.get(_ENV_WRITE_PATHS)
    held = split_env_paths(value) if isinstance(value, str) else []
    old_memory = current.get(ENV_MEMORY_ROOT)
    already_dual = (
        isinstance(old_memory, str)
        and bool(old_memory.strip())
        and _path_key(Path(old_memory.strip())) != _path_key(vault_root)
    )
    if already_dual:
        return _repaired_dual_write_paths(held, vault_root, memory_root, str(old_memory).strip())
    if memory_root is None:
        return held
    return _relocated_write_paths(held, vault_root, memory_root)


def _write_paths_within_policy(
    paths: list[str],
    policy: EnterprisePolicy | None,
    warnings: list[str],
    *,
    locale: str,
) -> list[str]:
    """Drop the paths outside the policy's allowed write roots, one warning each.

    A relative value cannot be placed against the roots, so it is dropped as well
    while a policy limits the roots.
    """
    if policy is None or not policy.allowed_write_roots:
        return paths
    kept: list[str] = []
    for text in paths:
        candidate = Path(text).expanduser()
        if candidate.is_absolute() and any(
            is_surely_within(candidate, root) for root in policy.allowed_write_roots
        ):
            kept.append(text)
            continue
        warnings.append(t("cli.setup.write_path_outside_allowed_roots", locale=locale, path=text))
    return kept


def _install_keeping_write(
    plan: SetupPlan,
    targets: list[ClientTarget],
    *,
    invocation: MCPServerInvocation,
    env: dict[str, str],
    removed_env: tuple[str, ...],
    vault_root: Path,
    memory_root: Path | None,
    policy: EnterprisePolicy | None,
    warnings: list[str],
) -> list[InstallOutcome]:
    """Register Datacron with each target, keeping what that target's entry allows.

    One config file is one client in one scope, so each is resolved alone: an
    entry for this vault keeps its own write folders (those that moved to the
    memory vault are rewritten) and its read-only mode; an entry without write
    access, without a Datacron entry or bound to another vault is given no write folders. A
    file that cannot be read is not written and is reported as failed.
    """
    shared_env = {
        key: value for key, value in env.items() if key not in (_ENV_WRITE_PATHS, _ENV_READ_ONLY)
    }
    install_clients = _localized(install_targets, plan.locale)
    outcomes: list[InstallOutcome] = []
    for target in targets:
        try:
            current = read_datacron_env(target)
            kept = _write_paths_within_policy(
                _kept_write_paths(current, vault_root, memory_root),
                policy,
                warnings,
                locale=plan.locale,
            )
        except (MCPClientError, OSError, RuntimeError, ValueError) as exc:
            outcomes.append(_failed_outcome(target, str(exc)))
            continue
        supplied = _with_default_durability_if_absent(
            current, dict(shared_env), plan.default_durability
        )
        supplied = _clamp_tool_profile_for_existing(
            current, supplied, policy, warnings, locale=plan.locale
        )
        # A blank allowlist disables writing, while a removed key would let a
        # machine-level variable apply: the key is never removed from an entry that has it.
        if kept or (current is not None and _ENV_WRITE_PATHS in current):
            supplied[_ENV_WRITE_PATHS] = os.pathsep.join(kept)
        outcomes.extend(
            install_clients(
                [target],
                command=invocation.command,
                args=list(invocation.args),
                env=supplied,
                removed_env=removed_env,
            )
        )
    if any(
        outcome.installed and outcome.env is not None and _env_settings(outcome.env)[0]
        for outcome in outcomes
    ):
        single_writer_warning = _single_writer_warning(
            memory_root or vault_root, locale=plan.locale
        )
        if single_writer_warning is not None:
            warnings.append(single_writer_warning)
    return outcomes


def _failed_outcome(target: ClientTarget, detail: str) -> InstallOutcome:
    _LOGGER.warning("cli.setup could not resolve %s: %s", target.config_path, detail)
    return InstallOutcome(
        target.client_id,
        target.display_name,
        target.scope,
        target.config_path,
        installed=False,
        detail=detail,
    )


def _topology_refusal(env: Mapping[str, object], *, locale: str) -> str | None:
    """Return why the server would refuse to start from ``env``, or ``None``.

    The merged environment is what gets judged: a mount the entry already held
    can overlap a root this run introduces, and writing it registered a client
    whose server exits at startup while setup reported success.
    """
    vault = _entry_absolute_path(env, _ENV_VAULT_ROOT)
    if vault is None:
        return None
    vault = resolve_or_keep_spelling(vault)
    memory = _entry_absolute_path(env, _ENV_MEMORY_ROOT)
    memory = None if memory is None else resolve_or_keep_spelling(memory)
    try:
        validate_root_topology(vault, memory, {})
    except RootTopologyError:
        return t("cli.setup.overlapping_roots", locale=locale, vault=vault, memory_vault=memory)
    mounts = dict(_entry_extra_read_vaults(env, vault)[0] or ())
    for prefix, root in mounts.items():
        try:
            validate_root_topology(vault, memory, {prefix: root})
        except RootTopologyError:
            return t("cli.setup.mount_overlaps_vault", locale=locale, prefix=prefix, path=root)
    try:
        validate_root_topology(vault, memory, mounts)
    except RootTopologyError as exc:
        return t("cli.setup.mounts_overlap", locale=locale, detail=exc)
    return None


def _merged_env_refusal(
    current: Mapping[str, object] | None,
    supplied: Mapping[str, str],
    removed_env: tuple[str, ...],
    *,
    locale: str,
) -> str | None:
    """Judge the environment the writer would produce, before it writes it."""
    merged = merge_server_env(current or {}, supplied, removed=removed_env)
    return _topology_refusal(merged, locale=locale)


def _held_desktop_env() -> Mapping[str, object] | None:
    try:
        return datacron_env_in_config(config_path_for_platform())
    except (ClaudeDesktopConfigError, OSError, ValueError):
        return None  # the writer reports the unreadable file


def _require_separate_roots(plan: SetupPlan) -> None:
    """Refuse nested vault and memory roots before any folder is created."""
    if plan.memory_vault_path is None:
        return
    vault = plan.vault_path.expanduser().resolve()
    memory = plan.memory_vault_path.expanduser().resolve()
    try:
        validate_root_topology(vault, memory, {})
    except RootTopologyError as exc:
        raise ValueError(
            t("cli.setup.overlapping_roots", locale=plan.locale, vault=vault, memory_vault=memory)
        ) from exc


def _entry_memory_root(env: Mapping[str, object], vault_root: Path) -> Path | None:
    """Return the dedicated memory vault an entry names, ``None`` for Single-Vault."""
    value = env.get(_ENV_MEMORY_ROOT)
    if not isinstance(value, str) or not value.strip():
        return None
    memory_root = resolve_or_keep_spelling(Path(value.strip()).expanduser())
    return None if _path_key(memory_root) == _path_key(vault_root) else memory_root


def _distinct_roots(roots: Sequence[Path | None]) -> list[Path | None]:
    unique: dict[Path | None, Path | None] = {}
    for root in roots:
        unique.setdefault(None if root is None else _path_key(root), root)
    return list(unique.values())


def _known_vault_envs(
    vault_root: Path, *, installed_only: bool = False
) -> list[Mapping[str, object]]:
    """Return the entries every client configuration found here holds for ``vault_root``.

    Wider than the clients being configured: a client added to a Dual-Vault
    install has no entry yet, and only the others say where the memory lives.
    ``installed_only`` leaves out what uninstalled clients left behind.
    """
    discover = discover_targets if installed_only else discover_unregistration_targets
    try:
        targets = discover(scopes=_scopes_for(INSTALL_SCOPE_BOTH), project_dir=vault_root)
    except (ClaudeDesktopConfigError, MCPClientError, OSError, RuntimeError, ValueError) as exc:
        _LOGGER.warning("cli.setup could not list the client configurations: %s", exc)
        return []
    envs: list[Mapping[str, object]] = []
    for target in targets:
        try:
            env = read_datacron_env(target)
        except (MCPClientError, OSError, RuntimeError, ValueError) as exc:
            _LOGGER.warning("cli.setup could not read %s: %s", target.config_path, exc)
            continue
        if env and env_names_vault(env, vault_root):
            envs.append(env)
    return envs


def _env_for_own_memory(
    env: Mapping[str, str],
    held: Sequence[Mapping[str, object]] | None,
    vault_root: Path,
    memory_root: Path | None,
) -> dict[str, str] | None:
    """Return ``env`` rewritten for the memory vault the entry already uses.

    ``None`` when there is no entry: choosing a memory vault for a new client
    would be a guess. ``memory_root`` is the root ``env`` was built for.
    """
    if not held:
        return None
    own = _entry_memory_root(held[0], vault_root)
    result = {
        key: value for key, value in env.items() if key not in (_ENV_MEMORY_ROOT, _ENV_READ_PATHS)
    }
    roots = [vault_root] if own is None else [vault_root, own]
    if _ENV_VAULT_ROOT in env or own is not None:
        result[_ENV_READ_PATHS] = _serialize_write_paths(roots)
    if own is not None:
        result[_ENV_MEMORY_ROOT] = str(own)
    if memory_root is not None:
        for key in (_ENV_WRITE_PATHS, ENV_RUNBOOK_VAULT):
            if key in result:
                result[key] = os.pathsep.join(
                    relocate_memory_write_paths(
                        split_env_paths(result[key]), str(memory_root), str(own or vault_root)
                    )
                )
    return result


def _not_registered_warning(plan: SetupPlan, clients: Sequence[str]) -> str:
    return t(
        "cli.setup.client_not_registered_memory_differs",
        locale=plan.locale,
        clients=", ".join(clients),
    )


def _snippet_env(
    plan: SetupPlan,
    client: str,
    *,
    vault_root: Path,
    memory_root: Path | None,
    extra_env: Mapping[str, str],
    removed_env: tuple[str, ...],
    policy: EnterprisePolicy | None,
    warnings: list[str],
) -> dict[str, str] | None:
    """Return the environment of a paste snippet, laid over the entry already held.

    The snippet replaces that entry when pasted. Built from the plan alone it
    dropped the write folders, tool profile and read-only mode the entry held,
    so "press Enter to keep it" removed them. ``None`` means there is no entry
    and no memory vault can be chosen for it.
    """
    envs = _existing_vault_envs(vault_root, client, plan.install_scope) or []
    supplied = _client_env(vault_root, extra_env)
    if plan.keep_own_memory_vaults:
        own_env = _env_for_own_memory(supplied, envs, vault_root, memory_root)
        if own_env is None:
            return None
        supplied = own_env
    held = dict(envs[0]) if envs else {}
    supplied = _clamp_tool_profile_for_existing(
        held or None, supplied, policy, warnings, locale=plan.locale
    )
    if _ENV_DURABILITY not in supplied:
        # The mode every entry of this client holds; differing ones fall back to the default.
        supplied = {
            **supplied,
            _ENV_DURABILITY: existing_client_durability(vault_root, client, plan.install_scope)
            or plan.default_durability
            or DEFAULT_DURABILITY_MODE,
        }
    merged = merge_server_env(held, supplied, removed=removed_env)
    # Filtered after the merge, which moves held folders to the memory vault: an allowed
    # destination was dropped for where the folder used to be.
    held_write = merged.get(_ENV_WRITE_PATHS)
    if isinstance(held_write, str) and _ENV_WRITE_PATHS not in supplied:
        merged[_ENV_WRITE_PATHS] = os.pathsep.join(
            _write_paths_within_policy(
                split_env_paths(held_write), policy, warnings, locale=plan.locale
            )
        )
    return {key: value for key, value in merged.items() if isinstance(value, str)}


def claude_code_stdio_config(vault_root: Path, extra_env: dict[str, str]) -> str:
    """Return a ready-to-paste stdio MCP config snippet for Claude Code.

    Datacron does not write Claude Code's configuration directly; instead the
    operator pastes this JSON into their MCP client settings. The snippet uses
    the launch form for the current installation and embeds the vault root, the
    read allowlist, and any write/durability/read-only options selected during setup.

    Args:
        vault_root: The resolved vault root to serve.
        extra_env: Additional environment produced by :func:`_build_extra_env`.

    Returns:
        A pretty-printed JSON string.
    """
    env = _client_env(vault_root, extra_env)
    invocation = resolve_mcp_invocation()
    snippet = {
        "mcpServers": {
            _MCP_SERVER_KEY: {
                "command": invocation.command,
                "args": list(invocation.args),
                "env": env,
            }
        }
    }
    return encode_json_config(snippet).decode("utf-8").rstrip("\n")


def _build_extra_env(
    plan: SetupPlan,
    write_paths: list[Path],
    memory_root: Path | None = None,
    vault_root: Path | None = None,
) -> dict[str, str]:
    """Build the extra client-config environment from the plan's options."""
    env: dict[str, str] = {}
    if plan.durability is not None:
        env[_ENV_DURABILITY] = plan.durability
    if plan.tool_profile is not None:
        env[_ENV_TOOL_PROFILE] = plan.tool_profile
    if plan.runbook_vault_path is not None:
        env[_ENV_RUNBOOK_VAULT] = str(plan.runbook_vault_path.expanduser().resolve())
    if memory_root is not None:
        env[_ENV_MEMORY_ROOT] = str(memory_root)
        if vault_root is not None and memory_root != vault_root:
            env[_ENV_READ_PATHS] = _serialize_write_paths([vault_root, memory_root])
    if write_paths:
        env[_ENV_WRITE_PATHS] = _serialize_write_paths(write_paths)
    if plan.read_only:
        env[_ENV_READ_ONLY] = _ENV_TRUE
    return env
