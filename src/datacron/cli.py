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
"""Datacron command-line entry point.

The :data:`app` Typer instance is the ``datacron`` console script declared in
``pyproject.toml``. It exposes vault lifecycle, indexing, integrity, evaluation,
and MCP server management commands.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, NoReturn, TypeVar, cast

import click
import typer
import yaml
from pydantic import ValidationError
from rich.console import Console
from rich.progress import Progress, TaskID, TextColumn

from datacron import __version__, cli_support
from datacron.backup import printable
from datacron.backup_health import moved_notice
from datacron.bootstrap import ConfigCopyError, initialize_vault
from datacron.cli_backup import refuse_backup_run, register_backup_commands
from datacron.cli_enterprise import naming_a_refused_note, register_enterprise_commands
from datacron.cli_help import (
    MEMORY_VAULT_HELP,
    REMAINING_WORDS,
    VAULT_ROOT_HELP,
    apply_help_layout,
)
from datacron.cli_library import app as library_app
from datacron.cli_locale import ENV_CLI_LANG, cli_locale, person_locale, resolve_cli_locale
from datacron.cli_locale import ct as t
from datacron.companion.restore import note_files
from datacron.config_contract import unstored_ui_language
from datacron.core.config import (
    DEFAULT_DURABILITY_MODE,
    LOG_FILENAME_PATTERN,
    VALID_DURABILITY_MODES,
    VALID_TOOL_PROFILES,
    RootTopologyError,
    Settings,
    VaultConfig,
    configuration_error_detail,
    enforce_system_policy,
    get_settings,
    load_vault_config,
    unresolved_home_setting,
)
from datacron.core.durability import (
    WritePolicy,
    atomic_durable_write,
    probe_directory_durability,
)
from datacron.core.error_text import describe_config_error
from datacron.core.frontmatter import FrontmatterError
from datacron.core.logger import configure_logging, get_logger
from datacron.core.models import EvalPipeline, EvalReport, EvalTransport
from datacron.core.operation_log import (
    HistoryUnavailableError,
    OperationContext,
    OperationLogError,
)
from datacron.core.paths import (
    read_ulid_mappings,
    resolve_sidecar_root,
    sidecar_dir,
    sidecar_index_db,
    sidecar_vault_config,
)
from datacron.core.policy import (
    SystemPolicyError,
    is_surely_within,
    load_system_policy,
    resolve_or_keep_spelling,
)
from datacron.core.scope import LinkedPathError, SingleTenantVaultScope
from datacron.core.security import SecretRedactor
from datacron.core.vault import (
    MIGRATED_ULID_SIDECAR_FILENAME,
    ULID_SIDECAR_FILENAME,
    DuplicateNoteIdentityError,
    IdentitySidecarError,
    build_configured_reader,
    has_pending_batch_receipt,
)
from datacron.core.vault_writer import (
    EXPECTED_ABSENT,
    FilesystemVaultWriter,
    VaultLockBusyError,
    WriteConflictError,
)
from datacron.i18n import DEFAULT_LOCALE
from datacron.i18n import t as catalog_t
from datacron.installer_state import (
    MARKER_ENTRIES_WRITTEN,
    MARKER_INDEX_NOT_BUILT,
    MARKER_MEMORY_HIDDEN,
    MARKER_NO_CLIENTS,
    MARKER_READ_ONLY_KEPT,
    MOVED_VAULT,
    AssistantEntries,
    AssistantEntry,
    same_folder,
    shared_state_lines,
)
from datacron.installers.mcp_clients import (
    ALL_CLIENT_IDS,
    SCOPE_PROJECT,
    SCOPE_USER,
    ClientTarget,
    MCPClientError,
    discover_unregistration_targets,
    read_datacron_env,
    unregister_targets,
)
from datacron.installers.protocol import (
    DETAIL_ALREADY_ABSENT,
    DETAIL_ALREADY_INSTALLED,
    DETAIL_FOREIGN_FILE_UNCHANGED,
    DETAIL_INSTALLED,
    DETAIL_MANUAL_SETUP_REQUIRED,
    DETAIL_NO_PROJECT_TARGET_PREFIX,
    DETAIL_NO_USER_TARGET,
    DETAIL_OBSOLETE_BLOCK_REMOVED,
    DETAIL_REMOVED,
    PROTOCOL_ALL,
    PROTOCOL_CLIENT_IDS,
    ProtocolInstallOutcome,
    claude_desktop_manual_install,
    claude_desktop_manual_uninstall,
    cursor_manual_instructions,
    install_memory_protocol,
    uninstall_memory_protocol,
)
from datacron.installers.protocol_status import protocol_status
from datacron.scrubber import CanaryInitializationError, ScrubState, initialize_canaries
from datacron.setup_wizard import (
    CLIENT_ALL,
    CLIENT_CHOICES,
    CLIENT_CLAUDE_CODE,
    CLIENT_NONE,
    DEFAULT_WRITE_SUBFOLDERS,
    DURABILITY_MIXED,
    FOLDER_MEMORY,
    FOLDER_VAULT,
    INSTALL_SCOPE_BOTH,
    INSTALL_SCOPE_CHOICES,
    INSTALL_SCOPE_USER,
    SETUP_PRESET_ENTERPRISE_READONLY,
    ResetExecutionError,
    ResetGuardError,
    SetupPlan,
    SetupResult,
    _scopes_for,
    apply_setup_preset,
    assistant_entries,
    default_write_paths,
    existing_client_durabilities,
    existing_client_settings,
    folders_to_create,
    get_user_write_env,
    resolve_policy_tool_profile,
    run_setup,
    vaults_being_left,
)

if TYPE_CHECKING:
    from datacron.config_contract import CompanionProfileSnapshot, ConfigValuesFileError
    from datacron.eval.baseline import BaselineComparison
    from datacron.memory_compaction import MemoryCompactionReport
    from datacron.migration import MigrationResult
    from datacron.reliability import ReliabilityScan, ReliabilityViolation
    from datacron.team_template import TeamTemplate

_OptT = TypeVar("_OptT")
_ProtocolWriterT = TypeVar("_ProtocolWriterT", bound=Callable[..., Any])

# Prompt answer that leaves each client entry's own durability mode untouched.
_DURABILITY_KEEP: Final[str] = "keep"

__all__ = ["app", "mcp_entry"]

_LOGGER = get_logger(__name__)
# Former private helpers, now shared with the enterprise commands (datacron.cli_support).
# Plain assignments keep them module attributes: tests and cli_library patch or import them.
_EXIT_USAGE_ERROR = cli_support.EXIT_USAGE_ERROR
_bind_cli_vault = cli_support.bind_cli_vault
_print = cli_support.echo_line
_error = cli_support.fail
_is_system_policy_error = cli_support.is_system_policy_error
_log_completion = cli_support.log_completion
_log_invocation = cli_support.log_invocation
_resolve_vault_root = cli_support.resolve_vault_root
_settings_for_cli_vault = cli_support.settings_for_cli_vault

# Index states reported by `datacron status` live in the catalog (`cli.status.index_*`) and are
# looked up when reported, because the CLI language is read on every call. Each names the remedy
# that applies to it and only to it: a rebuild repairs damaged bytes, and nothing about a rebuild
# frees a lock.


class _SetupPrompt(StrEnum):
    """Stable identifiers for setup's centralized interactive guidance."""

    VAULT = "vault"
    MEMORY_VAULT = "memory-vault"
    RUNBOOK_VAULT = "runbook-vault"
    RESET = "reset"
    CLIENT = "client"
    SCOPE = "scope"
    DURABILITY = "durability"
    WRITE = "write"
    WRITE_PATHS = "write-paths"
    MACHINE_WIDE_WRITE = "machine-wide-write"
    REPLACE_WRITE_ENV = "replace-write-env"
    READ_ONLY = "read-only"
    PROTOCOL = "protocol"


class _OpsRepairAction(StrEnum):
    """Explicit operator choices for one blocked operation."""

    RESTORE_BEFORE = "restore-before"
    ADOPT_DISK = "adopt-disk"


class _OpsRepairIdAction(StrEnum):
    """Explicit operator choices for one divergent note identity."""

    ADOPT_INDEX = "adopt-index"
    ADOPT_FRONTMATTER = "adopt-frontmatter"


_SETUP_PROMPT_EXPLANATIONS: Final[dict[_SetupPrompt, tuple[str, ...]]] = {
    _SetupPrompt.VAULT: (
        "cli.setup.vault_explain_1",
        "cli.setup.vault_explain_2",
        "cli.setup.vault_explain_3",
    ),
    _SetupPrompt.MEMORY_VAULT: (
        "cli.setup.memory_vault_explain_1",
        "cli.setup.memory_vault_explain_2",
        "cli.setup.memory_vault_explain_3",
    ),
    _SetupPrompt.RUNBOOK_VAULT: (
        "cli.setup.runbook_vault_explain_1",
        "cli.setup.runbook_vault_explain_2",
    ),
    _SetupPrompt.RESET: (
        "cli.setup.reset_explain_1",
        "cli.setup.reset_explain_2",
        "cli.setup.reset_explain_3",
    ),
    _SetupPrompt.CLIENT: (
        "cli.setup.client_explain_1",
        "cli.setup.client_explain_2",
        "cli.setup.client_explain_3",
    ),
    _SetupPrompt.SCOPE: (
        "cli.setup.scope_explain_1",
        "cli.setup.scope_explain_2",
        "cli.setup.scope_explain_3",
    ),
    _SetupPrompt.DURABILITY: (
        "cli.setup.durability_explain_1",
        "cli.setup.durability_explain_2",
        "cli.setup.durability_explain_3",
    ),
    _SetupPrompt.WRITE: (
        "cli.setup.write_explain_1",
        "cli.setup.write_explain_2",
        "cli.setup.write_explain_3",
    ),
    _SetupPrompt.WRITE_PATHS: (
        "cli.setup.write_paths_explain_1",
        "cli.setup.write_paths_explain_2",
        "cli.setup.write_paths_explain_3",
    ),
    _SetupPrompt.MACHINE_WIDE_WRITE: (
        "cli.setup.machine_wide_write_explain_1",
        "cli.setup.machine_wide_write_explain_2",
        "cli.setup.machine_wide_write_explain_3",
    ),
    _SetupPrompt.REPLACE_WRITE_ENV: (
        "cli.setup.replace_write_env_explain_1",
        "cli.setup.replace_write_env_explain_2",
        "cli.setup.replace_write_env_explain_3",
    ),
    _SetupPrompt.READ_ONLY: (
        "cli.setup.read_only_explain_1",
        "cli.setup.read_only_explain_2",
        "cli.setup.read_only_explain_3",
    ),
    _SetupPrompt.PROTOCOL: (
        "cli.setup.protocol_explain_1",
        "cli.setup.protocol_explain_2",
        "cli.setup.protocol_explain_3",
    ),
}

app = typer.Typer(
    name="datacron",
    help=t("cli.app.help"),
    no_args_is_help=True,
    add_completion=False,
)
mcp_app = typer.Typer(
    name="mcp",
    help=t("cli.mcp.help"),
    no_args_is_help=True,
    add_completion=False,
)
protocol_app = typer.Typer(
    name="protocol",
    help=t("cli.protocol.help"),
    no_args_is_help=True,
    add_completion=False,
)
ops_app = typer.Typer(
    name="ops",
    help=t("cli.ops.help"),
    no_args_is_help=True,
    add_completion=False,
)
app.add_typer(mcp_app, name="mcp")
app.add_typer(protocol_app, name="protocol")
app.add_typer(ops_app, name="ops")
app.add_typer(library_app, name="library")
register_enterprise_commands(app)
register_backup_commands(app)
# A word typed by habit gets its answer, whatever follows it.
_ANSWER_ONLY: Final[dict[str, bool]] = {"allow_extra_args": True, "ignore_unknown_options": True}
_QUIET_COMMANDS: Final[frozenset[str]] = frozenset({"reorganize", "library", "installer-probe"})
# The folder proposed, under Documents, when setup is started from the user folder.
_PROPOSED_VAULT_FOLDER: Final[str] = "Datacron"
# Command words, not prose: they are typed, so they are never translated.
_INIT_COMMAND: Final[tuple[str, ...]] = ("datacron", "init")
_SETUP_COMMAND: Final[tuple[str, ...]] = ("datacron", "setup")
_INDEX_COMMAND: Final[tuple[str, ...]] = ("datacron", "index")
_REINDEX_COMMAND: Final[tuple[str, ...]] = ("datacron", "reindex")
_STATUS_COMMAND: Final[tuple[str, ...]] = ("datacron", "status")
_UNREGISTER_COMMAND: Final[tuple[str, ...]] = ("datacron", "unregister")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"datacron {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    _version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help=t("cli.app.version_help"),
    ),
) -> None:
    """Configure process logging except for the strictly read-only planner."""
    cli_support.tolerate_unwritable_output()
    raw_lang = os.environ.get(ENV_CLI_LANG)
    if not resolve_cli_locale(raw_lang)[1]:
        typer.echo(
            t("cli.app.lang_unrecognised", env_var=ENV_CLI_LANG, value=repr(raw_lang)),
            err=True,
        )
    if ctx.invoked_subcommand not in _QUIET_COMMANDS:
        try:
            configure_logging()
        except (ValueError, OSError, RuntimeError) as exc:
            # A scheduled backup stopped here would leave its owner with no trace of it,
            # whatever the configuration fault is. Other commands answer as before.
            refused_run = _is_backup_run(ctx)
            home = None if refused_run else unresolved_home_setting(exc)
            if home is not None:
                # The bare RuntimeError of an unresolved '~' names no setting.
                detail = t("cli.config.home_unresolved", variable=home[0], value=home[1])
                _error(t("cli.config.invalid", detail=detail))
            if not refused_run and not isinstance(exc, (ValidationError, SystemPolicyError)):
                raise
            if refused_run:
                refuse_backup_run(exc)
            if ctx.invoked_subcommand not in {
                "doctor",
                "policy",
                "template",
            } or not _is_system_policy_error(exc):
                detail = (
                    configuration_error_detail(exc)
                    if isinstance(exc, ValidationError)
                    else str(exc)
                )
                _error(t("cli.config.invalid", detail=detail))


def _is_backup_run(ctx: typer.Context) -> bool:
    """Return whether the command line asks for a backup to be made, not for its help."""
    words = ctx.meta.get(REMAINING_WORDS, [])
    return ctx.invoked_subcommand == "backup" and words[:1] == ["run"] and "--help" not in words


def _unknown_client_text(client: str) -> str:
    return t("cli.setup.unknown_client", client=repr(client), choices=list(CLIENT_CHOICES))


def _unknown_scope_text(scope: str) -> str:
    return t("cli.setup.unknown_scope", scope=repr(scope), choices=list(INSTALL_SCOPE_CHOICES))


def _machine_text(key: str, **values: object) -> str:
    """Return catalog text in the default locale, for output a program may parse."""
    return catalog_t(key, locale=DEFAULT_LOCALE, **values)


def _mark(succeeded: bool) -> str:
    """Say in a word what became of one client file."""
    return t("cli.common.mark_ok") if succeeded else t("cli.common.mark_failed")


def _yes_no(value: bool) -> str:
    """Display a boolean as the localized yes or no."""
    return t("cli.setup.answer_yes") if value else t("cli.setup.answer_no")


_OPS_VAULT_OPTION: Final[str] = "--vault"
_OPS_MEMORY_VAULT_OPTION: Final[str] = "--memory-vault"


def _ops_vault_args(vault: Path | None, memory_vault: Path | None) -> str:
    """Repeat the vault options the user passed, so a printed command targets the same vault."""
    parts: list[str] = []
    if vault is not None:
        parts.append(f'{_OPS_VAULT_OPTION} "{vault}"')
    if memory_vault is not None:
        parts.append(f'{_OPS_MEMORY_VAULT_OPTION} "{memory_vault}"')
    return "".join(f" {part}" for part in parts)


def _availability(value: bool) -> str:
    """Display whether a repair action is available, in the CLI language."""
    return t("cli.common.available") if value else t("cli.common.unavailable")


def _explain(prompt: _SetupPrompt, **values: str) -> None:
    """Render centralized guidance immediately before one interactive setup prompt."""
    for key in _SETUP_PROMPT_EXPLANATIONS[prompt]:
        _print(f"  {t(key, **values)}")


def _explain_current(current: bool | None) -> None:
    """Say which setting this vault already holds, when there is one."""
    if current is not None:
        _print(
            "  "
            + t(
                "cli.setup.current_setting",
                value=t("cli.setup.answer_yes") if current else t("cli.setup.answer_no"),
            )
        )


@contextmanager
def _index_progress() -> Iterator[Callable[[int, int], None]]:
    """Render a plain note counter without a decorative progress bar."""
    console = Console()
    with Progress(
        # Fetched without arguments on purpose: the braces are Rich template fields.
        TextColumn(t("cli.index.progress")),
        console=console,
        auto_refresh=False,
    ) as display:
        task_id: TaskID = display.add_task("index", total=0)

        def update(completed: int, total: int) -> None:
            display.update(task_id, completed=completed, total=total, refresh=True)

        yield update


def _load_vault_yaml(
    vault_root: Path,
    settings: Settings | None = None,
) -> VaultConfig | None:
    return load_vault_config(sidecar_vault_config(vault_root, settings=settings))


def _failure_detail(exc: Exception) -> str:
    """Describe a failure without quoting the content of a configuration file."""
    if isinstance(exc, (ValueError, yaml.YAMLError)):
        return describe_config_error(exc)
    return str(exc)


def _load_vault_yaml_or_exit(
    vault_root: Path,
    settings: Settings | None = None,
    *,
    say: Callable[..., str] = t,
    exit_code: int | None = None,
) -> VaultConfig | None:
    """Load VAULT.yaml, or exit with a configuration error naming what is wrong.

    A malformed file used to end ``status`` and ``index`` in a raw parser or
    pydantic traceback. The description keeps the location and the rule and drops
    the offending value, which may be a secret pasted into the wrong key.
    """
    try:
        return _load_vault_yaml(vault_root, settings=settings)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        # The system reason alone: the path is already named.
        reason = exc.strerror if isinstance(exc, OSError) else None
        _error(
            say(
                "cli.config.not_loadable",
                path=sidecar_vault_config(vault_root, settings=settings),
                detail=reason or _failure_detail(exc),
            ),
            exit_code=_EXIT_CONFIGURATION_ERROR if exit_code is None else exit_code,
        )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@app.command(help=t("cli.init.help"))
def init(
    vault_path: Path = typer.Argument(
        ...,
        exists=False,
        file_okay=False,
        resolve_path=True,
        help=t("cli.init.vault_help"),
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help=t("cli.help.force"),
    ),
) -> None:
    """Initialize the ``.datacron/`` sidecar in a Markdown vault."""
    started = _log_invocation("init", vault_path=str(vault_path), force=force)
    settings = get_settings()
    sidecar_memory_root: Path | None = None
    if settings.memory_root is not None:
        env_memory = settings.memory_root.expanduser().resolve()
        if settings.vault_root is None:
            if env_memory != vault_path.expanduser().resolve():
                _error(
                    t("cli.error.init_with_unbound_env_memory", memory_root=env_memory),
                    exit_code=_EXIT_USAGE_ERROR,
                )
        elif settings.vault_root.expanduser().resolve() == vault_path.expanduser().resolve():
            sidecar_memory_root = env_memory

    from datacron.config_contract import ConfigPendingBatchError  # noqa: PLC0415

    creating = not vault_path.exists()
    try:
        result = initialize_vault(vault_path, force=force, memory_root=sidecar_memory_root)
    except ConfigPendingBatchError as exc:
        _error(t("config_contract.pending_batch"), exit_code=exc.exit_code)
    except (NotADirectoryError, LinkedPathError, VaultLockBusyError, ConfigCopyError) as exc:
        _error(str(exc))

    if not result.created:
        _print(t("cli.init.already_present", config_path=result.config_path))
        _log_completion("init", started)
        return

    if creating:
        _print(t("cli.setup.created_vault", path=result.vault_path))
    _print(t("cli.init.initialized", vault_path=result.vault_path))
    _print(t("cli.init.sidecar_line", path=result.sidecar_path))
    _print(t("cli.init.config_line", path=result.config_path))
    _print(t("cli.init.vault_id_line", vault_id=result.vault_id))
    if result.previous_copy is not None:
        _print(t("cli.config.previous_copy", name=result.previous_copy.name))
    _log_completion("init", started)


@app.command(help=t("cli.status.help"))
def status(
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
) -> None:
    """Print vault metadata, note count, and index freshness."""
    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    started = _log_invocation("status", vault=str(vault_root))
    if not vault_root.is_dir():
        _error(
            f"{t('cli.error.vault_not_found', path=vault_root)}\n"
            f"{t('cli.status.vault_missing_hint')}",
            exit_code=_EXIT_USAGE_ERROR,
        )

    config = _load_vault_yaml_or_exit(vault_root, settings=settings)
    reader = build_configured_reader(vault_root, read_only=True, settings=settings)
    with naming_a_refused_note():
        note_count = len(asyncio.run(reader.stat_notes()))
    memory = settings.memory_root
    dedicated = memory if memory is not None and memory != vault_root else None
    assistants = cli_support.assistant_memory(vault_root) if dedicated is None else None

    db_path = sidecar_index_db(vault_root, settings=settings)
    index_status = asyncio.run(_index_status_label(db_path))
    log_dir = settings.log_dir
    today_log = LOG_FILENAME_PATTERN.format(date=datetime.now().strftime("%Y%m%d"))

    _print(f"Datacron {__version__}")
    _print(f"  vault_root: {vault_root}")
    if settings.memory_root is not None and settings.memory_root != vault_root:
        _print(t("cli.status.memory_root", memory_root=settings.memory_root))
    if settings.extra_read_vaults:
        extra_str = ", ".join(
            f"{prefix}={path}" for prefix, path in sorted(settings.extra_read_vaults.items())
        )
        _print(t("cli.status.extra_vaults", extra_vaults=extra_str))
    _print_initialized(vault_root, dedicated, assistants, initialized=config is not None)
    if config is not None:
        _print(t("cli.status.vault_id_line", vault_id=config.vault_id or t("cli.common.unknown")))
        _print(t("cli.status.created_line", created=config.created or t("cli.common.unknown")))
    _print(t("cli.status.notes_line", count=note_count))
    _print(t("cli.status.index_line", state=index_status, path=db_path))
    repair = {
        t("cli.status.index_empty"): _INDEX_COMMAND,
        t("cli.status.index_corrupt"): _REINDEX_COMMAND,
    }.get(index_status)
    if repair is not None:
        _print_command(repair, _vault_options(vault_root, dedicated))
    _print(t("cli.status.search_line", state=_regex_backend_label(settings)))
    _print(t("cli.status.log_line", path=log_dir / today_log))
    _log_completion("status", started)


def _vault_options(vault: Path, memory: Path | None) -> list[tuple[str, Path | str]]:
    """Return the vault options a printed command needs to reach the same vault."""
    options: list[tuple[str, Path | str]] = [("--vault", vault)]
    if memory is not None and memory != vault:
        options.append(("--memory-vault", memory))
    return options


def _print_command(command: Sequence[str], options: Sequence[tuple[str, Path | str]]) -> None:
    for line in cli_support.command_lines(command, options):
        _print(line)


def _print_initialized(
    vault_root: Path,
    dedicated: Path | None,
    assistants: cli_support.AssistantMemory | None,
    *,
    initialized: bool,
) -> None:
    """Say whether the vault is set up, and what to run only when running it is safe.

    A memory folder that cannot be reached, or that the assistants keep elsewhere,
    gets no command: ``init`` would start an empty one beside the notes. So does a
    client file that cannot be read, which may name one.
    """
    elsewhere = [] if assistants is None else assistants.roots
    uncertain = assistants is not None and assistants.uncertain
    unreachable = dedicated is not None and not dedicated.is_dir()
    lost = any(not root.is_dir() for root in elsewhere)
    if initialized:
        state = t("cli.setup.answer_yes")
    elif unreachable or lost:
        state = t("cli.status.memory_unreachable")
    elif elsewhere:
        state = t("cli.status.memory_elsewhere")
    elif dedicated is not None or uncertain:
        state = t("cli.setup.answer_no")
    else:
        state = t("cli.status.not_initialized")
    _print(t("cli.status.initialized_line", state=state))
    if not initialized and assistants is not None and assistants.unreadable:
        files = ", ".join(str(path) for path in assistants.unreadable)
        _print(t("cli.status.settings_unreadable", files=files))
    if not initialized and not unreachable and not elsewhere and not uncertain:
        if dedicated is None:
            _print_command(_INIT_COMMAND, [("", vault_root)])
        else:
            _print_command(_SETUP_COMMAND, _vault_options(vault_root, dedicated))
    for root in elsewhere:
        _print(t("cli.status.assistant_memory", path=root))
        if not root.is_dir():
            _print(t("cli.status.assistant_memory_missing"))


def _maintenance_settings(vault_root: Path, settings: Settings) -> Settings:
    """Widen the write scope to the vault root (and memory root) for explicit local maintenance."""
    roots: list[Path] = [vault_root]
    if settings.memory_root is not None and settings.memory_root != vault_root:
        roots.append(settings.memory_root)
    return enforce_system_policy(settings.model_copy(update={"write_paths": roots}))


def _ops_writer(vault_root: Path, settings: Settings) -> FilesystemVaultWriter:
    """Build a vault-confined writer for explicit local maintenance."""
    return FilesystemVaultWriter(
        vault_root,
        _maintenance_settings(vault_root, settings),
        _load_vault_yaml_or_exit(vault_root, settings=settings) or VaultConfig(),
    )


@ops_app.command(name="inspect", help=t("cli.ops.inspect_help"))
def ops_inspect(
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
) -> None:
    """Inspect blocked operation manifests without changing durable state."""
    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    started = _log_invocation("ops.inspect", vault=str(vault_root))
    try:
        writer = _ops_writer(vault_root, settings)
        blocked = asyncio.run(writer.inspect_recovery())
    except (OSError, OperationLogError, ValueError, VaultLockBusyError) as exc:
        _error(t("cli.ops.inspect_failed", detail=exc))
    unexpected = writer.recovery_unexpected_entries
    if unexpected:
        unexpected_key = (
            "cli.ops.unexpected_one" if len(unexpected) == 1 else "cli.ops.unexpected_many"
        )
        _print(t(unexpected_key, count=len(unexpected)))
        for entry in unexpected:
            _print(t("cli.ops.entry_line", entry=entry))
    if not blocked:
        _print(t("cli.ops.no_blocked"))
        _print(t("cli.ops.no_changes"))
        _log_completion("ops.inspect", started)
        return
    blocked_key = "cli.ops.blocked_one" if len(blocked) == 1 else "cli.ops.blocked_many"
    _print(t(blocked_key, count=len(blocked)))
    absent = t("cli.common.absent")
    for item in blocked:
        _print(f"  operation_id: {item.operation_id}")
        _print(f"  rel_path: {item.rel_path}")
        _print(t("cli.ops.reason_line", reason=item.reason))
        _print(f"  expected_before_hash: {item.expected_before_hash or absent}")
        _print(f"  expected_after_hash: {item.expected_after_hash}")
        _print(f"  disk_hash: {item.disk_hash or absent}")
        restore_status = _availability(item.restore_before_available)
        adopt_status = _availability(item.adopt_disk_available)
        _print(f"  restore-before: {restore_status}")
        _print(f"  adopt-disk: {adopt_status}")
        # A renamed or deleted note has no hash to confirm; only a restore
        # can act on it, against the explicit absent state.
        if item.disk_hash or item.restore_before_available:
            vault_args = _ops_vault_args(vault, memory_vault)
            offered = (
                (
                    item.restore_before_available,
                    "cli.ops.restore_before_meaning",
                    _OpsRepairAction.RESTORE_BEFORE,
                ),
                (
                    item.adopt_disk_available,
                    "cli.ops.adopt_disk_meaning",
                    _OpsRepairAction.ADOPT_DISK,
                ),
            )
            for is_available, meaning_key, repair_action in offered:
                if not is_available:
                    continue
                _print(t(meaning_key))
                _print(
                    t(
                        "cli.ops.repair_command",
                        operation_id=item.operation_id,
                        action=repair_action.value,
                        disk_hash=item.disk_hash or EXPECTED_ABSENT,
                        vault_args=vault_args,
                    )
                )
    _print(t("cli.ops.no_changes"))
    _log_completion("ops.inspect", started)


@ops_app.command(name="repair", help=t("cli.ops.repair_help"))
def ops_repair(
    operation_id: str = typer.Option(..., "--operation-id", help=t("cli.ops.operation_id_help")),
    action: _OpsRepairAction = typer.Option(..., "--action", help=t("cli.ops.action_help")),
    expected_disk_hash: str = typer.Option(
        ...,
        "--expected-disk-hash",
        help=t("cli.ops.expected_hash_help"),
    ),
    confirm: str | None = typer.Option(
        None,
        "--confirm",
        help=t("cli.ops.confirm_help"),
    ),
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
) -> None:
    """Repair one blocked operation under exact ID and disk-hash confirmation."""
    if confirm != operation_id:
        _error(t("cli.ops.repair_not_confirmed", value=operation_id))
    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    started = _log_invocation(
        "ops.repair",
        vault=str(vault_root),
        operation_id=operation_id,
        action=action.value,
    )
    try:
        repaired = asyncio.run(
            _ops_writer(vault_root, settings).repair_recovery(
                operation_id,
                action.value,
                expected_disk_hash=expected_disk_hash,
                actor="cli:local-operator",
            )
        )
    except (
        FileNotFoundError,
        HistoryUnavailableError,
        OSError,
        OperationLogError,
        ValueError,
        VaultLockBusyError,
        WriteConflictError,
    ) as exc:
        _error(t("cli.ops.repair_refused", detail=exc))
    if repaired.action == "restore-before":
        _print(t("cli.ops.repair_restored"))
    else:
        _print(t("cli.ops.repair_adopted"))
    _print(f"  operation_id: {repaired.operation_id}")
    _print(f"  repair_operation_id: {repaired.repair_operation_id}")
    _print(f"  rel_path: {repaired.rel_path}")
    _print(f"  before_hash: {repaired.before_hash or t('cli.common.absent')}")
    _print(f"  after_hash: {repaired.after_hash}")
    if repaired.shared_id_paths:
        _print(t("cli.ops.restored_id_shared", paths=", ".join(repaired.shared_id_paths)))
    _log_completion("ops.repair", started)


_ID_SOURCES: Final[tuple[str, ...]] = ("frontmatter", "sidecar", "sqlite")


@dataclass(frozen=True)
class _IdRepairOutcome:
    """Durable evidence of one applied note-identity repair."""

    rel_path: str
    action: str
    note_id: str
    previous: tuple[tuple[str, str], ...]
    content_hash: str
    note_rewritten: bool
    sidecar_realigned: bool
    index_before: str | None
    index_after: str | None
    mismatches_before: int
    mismatches_after: int


def _id_claimants(scan: ReliabilityScan, rel_path: str, note_id: str) -> tuple[str, ...]:
    """Return other divergent paths whose recorded sources carry ``note_id``."""
    return tuple(
        sorted(
            other.rel_path
            for other in scan.id_violations
            if other.rel_path != rel_path and note_id in dict(other.details).values()
        )
    )


def _recommended_id_action(
    vault_root: Path,
    scan: ReliabilityScan,
    violation: ReliabilityViolation,
    *,
    settings: Settings | None = None,
) -> str:
    """Return the safest identity-source action the repair preflight accepts.

    The canonical-ULID check is replayed here on purpose. Without it the command
    recommends `adopt-index` for an index that holds a malformed 26-character ID,
    and then refuses that exact action -- the reader accepts any 26-character
    string, so a malformed canonical ID is reachable in practice.
    """
    from datacron.mcp.tools.write_validation import is_canonical_ulid  # noqa: PLC0415

    if violation.classification != "mismatch":
        return t("cli.ops.reco_duplicate")
    sources = dict(violation.details)
    canonical = sources.get("sqlite") or sources.get("sidecar")
    frontmatter_id = sources.get("frontmatter")
    candidates: list[tuple[str, str]] = []
    if canonical and is_canonical_ulid(canonical):
        candidates.append(("adopt-index", canonical))
    if frontmatter_id and is_canonical_ulid(frontmatter_id):
        candidates.append(("adopt-frontmatter", frontmatter_id))
    if not candidates:
        return t("cli.ops.reco_no_ulid")

    refusals: list[str] = []
    for action, note_id in candidates:
        claimants = _id_claimants(scan, violation.rel_path, note_id)
        if claimants:
            refusals.append(
                t("cli.ops.id_already_carried", note_id=note_id, claimants=", ".join(claimants))
            )
            continue
        try:
            _assert_migrated_sidecar_agrees(
                vault_root,
                violation.rel_path,
                note_id,
                settings=settings,
            )
        except ValueError as exc:
            refusals.append(str(exc))
            continue
        return action
    return t("cli.ops.reco_refused", reasons="; ".join(refusals))


@ops_app.command(name="inspect-id", help=t("cli.ops.inspect_id_help"))
def ops_inspect_id(
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
) -> None:
    """Inspect note-identity divergences without changing durable state."""
    from datacron.reliability import scan_vault_read_only  # noqa: PLC0415

    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    started = _log_invocation("ops.inspect-id", vault=str(vault_root))
    _load_vault_yaml_or_exit(vault_root, settings=settings)
    try:
        scan = scan_vault_read_only(
            vault_root,
            memory_root=settings.memory_root,
            extra_read_vaults=settings.extra_read_vaults,
        )
    except OSError as exc:
        _error(t("cli.ops.inspect_id_failed", detail=exc))
    if not scan.id_violations:
        _print(t("cli.ops.no_id_divergences"))
        _print(t("cli.ops.no_changes"))
        _log_completion("ops.inspect-id", started)
        return
    content_hashes = dict(scan.content_hashes)
    divergences_key = (
        "cli.ops.id_divergences_one"
        if len(scan.id_violations) == 1
        else "cli.ops.id_divergences_many"
    )
    _print(t(divergences_key, count=len(scan.id_violations)))
    absent = t("cli.common.absent")
    for item in scan.id_violations:
        sources = dict(item.details)
        _print(f"  rel_path: {item.rel_path}")
        for source in _ID_SOURCES:
            _print(f"  {source}: {sources.get(source, absent)}")
        _print(f"  classification: {item.classification}")
        _print(f"  content_hash: {content_hashes.get(item.rel_path, absent)}")
        _print(
            t(
                "cli.ops.recommended_action_line",
                action=_recommended_id_action(vault_root, scan, item, settings=settings),
            )
        )
    _print(t("cli.ops.no_changes"))
    _log_completion("ops.inspect-id", started)


@ops_app.command(name="repair-id", help=t("cli.ops.repair_id_help"))
def ops_repair_id(
    rel_path: str = typer.Option(..., "--rel-path", help=t("cli.ops.rel_path_help")),
    action: _OpsRepairIdAction = typer.Option(..., "--action", help=t("cli.ops.action_help")),
    expected_hash: str = typer.Option(
        ...,
        "--expected-hash",
        help=t("cli.ops.expected_note_hash_help"),
    ),
    confirm: str | None = typer.Option(
        None,
        "--confirm",
        help=t("cli.ops.confirm_path_help"),
    ),
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
) -> None:
    """Repair one divergent note identity under exact path and hash confirmation."""
    if confirm != rel_path:
        _error(t("cli.ops.repair_not_confirmed", value=rel_path))
    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    started = _log_invocation(
        "ops.repair-id",
        vault=str(vault_root),
        rel_path=rel_path,
        action=action.value,
    )
    _load_vault_yaml_or_exit(vault_root, settings=settings)
    try:
        outcome = asyncio.run(
            _repair_note_id(vault_root, settings, rel_path, action, expected_hash)
        )
    except _PartialIdRepairError as exc:
        # Reached only after durable state has already changed. Calling this a
        # refusal would send the operator away believing the vault is untouched.
        _error(t("cli.ops.id_repair_partial", detail=exc))
    except (
        FrontmatterError,
        HistoryUnavailableError,
        OSError,
        OperationLogError,
        ValueError,
        VaultLockBusyError,
        WriteConflictError,
        sqlite3.Error,
    ) as exc:
        _error(t("cli.ops.id_repair_refused", detail=exc))
    absent = t("cli.common.absent")
    _print(t("cli.ops.id_repair_complete", source=outcome.action.removeprefix("adopt-")))
    _print(f"  rel_path: {outcome.rel_path}")
    _print(f"  note_id: {outcome.note_id}")
    for source, value in outcome.previous:
        _print(t("cli.ops.previous_line", source=source, value=value))
    _print(f"  content_hash: {outcome.content_hash}")
    _print(t("cli.ops.note_rewritten_line", state=_yes_no(outcome.note_rewritten)))
    _print(t("cli.ops.sidecar_realigned_line", state=_yes_no(outcome.sidecar_realigned)))
    _print(
        t(
            "cli.ops.indexed_id_line",
            before=outcome.index_before or absent,
            after=outcome.index_after or absent,
        )
    )
    _print(f"  id_mismatches: {outcome.mismatches_before} -> {outcome.mismatches_after}")
    if outcome.mismatches_after >= outcome.mismatches_before:
        _error(t("cli.ops.id_repair_not_cleared"))
    _log_completion("ops.repair-id", started)


def _resolve_id_violation(
    scan: ReliabilityScan,
    rel_path: str,
) -> tuple[ReliabilityViolation, dict[str, str]]:
    """Return the divergence recorded for ``rel_path`` or refuse explicitly."""
    for violation in scan.id_violations:
        if violation.rel_path == rel_path:
            if violation.classification != "mismatch":
                raise ValueError(t("cli.ops.id_duplicate_not_mismatch", rel_path=rel_path))
            return violation, dict(violation.details)
    raise ValueError(t("cli.ops.id_no_divergence", rel_path=rel_path))


def _canonical_id_for_action(
    action: _OpsRepairIdAction,
    sources: dict[str, str],
) -> tuple[str, str]:
    """Return the source label and the ID the requested action adopts."""
    if action is _OpsRepairIdAction.ADOPT_FRONTMATTER:
        target = sources.get("frontmatter")
        if target is None:
            raise ValueError(t("cli.ops.id_no_frontmatter"))
        return "frontmatter", target
    target = sources.get("sqlite") or sources.get("sidecar")
    if target is None:
        raise ValueError(t("cli.ops.id_no_canonical"))
    return "canonical", target


def _assert_id_is_unclaimed(
    scan: ReliabilityScan,
    rel_path: str,
    note_id: str,
) -> None:
    """Refuse to adopt an ID another note already carries.

    A note that is both a duplicate and a mismatch is classified ``mismatch``, so
    the duplicate refusal alone does not catch this. Adopting the ID anyway makes
    the index upsert overwrite the other note's row by ``note_id``: the collided
    note stays on disk but vanishes from search, listing and backlinks.
    """
    claimants = _id_claimants(scan, rel_path, note_id)
    if claimants:
        raise ValueError(
            t("cli.ops.id_would_evict", note_id=note_id, claimants=", ".join(claimants))
        )


def _assert_migrated_sidecar_agrees(
    vault_root: Path,
    rel_path: str,
    note_id: str,
    *,
    settings: Settings | None = None,
) -> None:
    """Refuse when the migrated sidecar would re-impose the old ID after repair.

    ``JsonIdStore`` merges ``ulids.json.migrated`` over ``ulids.json`` and writes
    the result back, so a stale entry there can resurface as the effective mapping.
    The reliability scan and the index migration resolve the other way round, which
    is exactly why a disagreement between the two files must be settled by a human
    rather than guessed at here.
    """
    migrated = sidecar_dir(vault_root, settings=settings) / MIGRATED_ULID_SIDECAR_FILENAME
    if not migrated.is_file():
        return
    try:
        payload = read_ulid_mappings(
            migrated,
            require_string_pairs=True,
            invalid_object_is_empty=True,
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(t("cli.ops.id_sidecar_unreadable", path=migrated, detail=exc)) from exc
    recorded = payload.get(rel_path)
    if recorded is not None and recorded != note_id:
        raise ValueError(
            t(
                "cli.ops.id_sidecar_disagrees",
                path=migrated,
                rel_path=rel_path,
                recorded=recorded,
            )
        )


class _PartialIdRepairError(Exception):
    """Raised when a step fails after the note or the sidecar was already written."""


def _realign_sidecar_entry(
    vault_root: Path,
    rel_path: str,
    note_id: str,
    *,
    settings: Settings | None = None,
) -> None:
    """Rewrite one mapping in ``ulids.json`` and nothing else.

    ``JsonIdStore`` cannot be used here: loading it merges ``ulids.json.migrated``
    over the primary file and writes the merged result back, so repairing one note
    would silently stamp every stale migrated mapping onto unrelated notes.
    """
    path = sidecar_dir(vault_root, settings=settings) / ULID_SIDECAR_FILENAME
    payload: dict[str, str] = {}
    if path.is_file():
        payload = dict(
            read_ulid_mappings(path, require_string_pairs=True, invalid_object_is_empty=True)
        )
    payload[rel_path] = note_id
    serialized = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_durable_write(path, serialized.encode("utf-8"))


async def _realign_index_identity(
    vault_root: Path,
    rel_path: str,
    note_id: str,
    *,
    settings: Settings | None = None,
) -> tuple[str | None, str | None]:
    """Realign the live index and report the indexed ID before and after.

    The stale row is dropped first on purpose: reconcile skips a note whose content
    hash is unchanged, so ``adopt-frontmatter`` -- which never rewrites the note --
    would otherwise leave the old ``note_id`` indexed forever. Both identity tables
    are consulted, because ``notes`` gates reconcile while ``ulid_paths`` can hold a
    mapping of its own, and dropping only one leaves the other stale.

    Reconcile scans the whole vault and drops vanished paths, but its mtime gate
    trusts other unchanged-mtime rows without rereading or hashing them. Unrelated
    index-only drift can therefore remain after this targeted identity repair.
    """
    from datacron.indexing.chunker import MarkdownChunker  # noqa: PLC0415
    from datacron.indexing.fts5_store import SQLiteFTS5Store  # noqa: PLC0415
    from datacron.indexing.reconcile import reconcile  # noqa: PLC0415

    active_settings = settings or get_settings()
    db_path = sidecar_index_db(vault_root, settings=active_settings)
    if not db_path.exists():
        return None, None
    config = _load_vault_yaml(vault_root, settings=active_settings) or VaultConfig()
    # Caller already holds writer.lock_note_identity and updated the sidecar directly;
    # keeping reader read-only and sidecar_writeback=False avoids re-acquiring the
    # non-reentrant IDENTITY_LOCK_KEY during index realignment.
    reader = build_configured_reader(vault_root, read_only=True, settings=active_settings)
    chunker = MarkdownChunker(max_tokens=active_settings.chunk_max_tokens)
    store = SQLiteFTS5Store(term_map=config.query_expansion, archive_tags=config.archive_tags)
    await store.open(db_path, sidecar_writeback=False)
    try:
        indexed = await store.list_indexed_notes_with_mtime()
        entry = indexed.get(rel_path)
        before = entry[0] if entry is not None else await store.get_note_id(rel_path)
        for stale in {entry[0] if entry is not None else None, await store.get_note_id(rel_path)}:
            if stale is not None and stale != note_id:
                await store.delete_note(stale)
        await reconcile(store, reader, chunker, mtime_gate=True)
        refreshed = await store.list_indexed_notes_with_mtime()
        after_entry = refreshed.get(rel_path)
        after = after_entry[0] if after_entry is not None else await store.get_note_id(rel_path)
    finally:
        await store.close()
    return before, after


async def _apply_id_source_realignments(
    vault_root: Path,
    rel_path: str,
    note_id: str,
    sources: dict[str, str],
    *,
    settings: Settings | None = None,
) -> tuple[bool, str | None, str | None]:
    """Realign sidecar and index sources after the note plan is validated."""
    sidecar_realigned = "sidecar" in sources and sources["sidecar"] != note_id
    if sidecar_realigned:
        try:
            _realign_sidecar_entry(vault_root, rel_path, note_id, settings=settings)
        except OSError as exc:
            raise _PartialIdRepairError(
                t("cli.ops.id_partial_sidecar", note_id=note_id, detail=exc)
            ) from exc

    try:
        index_before, index_after = await _realign_index_identity(
            vault_root,
            rel_path,
            note_id,
            settings=settings,
        )
    except (OSError, sqlite3.Error) as exc:
        raise _PartialIdRepairError(
            t("cli.ops.id_partial_index", note_id=note_id, detail=exc)
        ) from exc
    return sidecar_realigned, index_before, index_after


async def _repair_note_id(
    vault_root: Path,
    settings: Settings,
    rel_path: str,
    action: _OpsRepairIdAction,
    expected_hash: str,
) -> _IdRepairOutcome:
    """Apply one identity repair and report the divergence count it cleared."""
    from datacron.mcp.tools.write_validation import (  # noqa: PLC0415
        is_canonical_ulid,
        replace_frontmatter_id,
        validate_expected_hash,
    )
    from datacron.reliability import scan_vault_read_only  # noqa: PLC0415

    cleaned_hash = validate_expected_hash(expected_hash)
    if cleaned_hash is None:
        raise ValueError(t("cli.ops.expected_hash_required"))
    rel_path = rel_path.strip().replace("\\", "/")
    # The repair writes the identity sidecar, which a pending batch compares.
    if has_pending_batch_receipt(sidecar_dir(vault_root, settings=settings)):
        raise ValueError(t("cli.ops.id_repair_pending_batch"))
    scan = scan_vault_read_only(
        vault_root,
        memory_root=settings.memory_root,
        extra_read_vaults=settings.extra_read_vaults,
    )
    mismatches_before = len(scan.id_violations)
    _violation, sources = _resolve_id_violation(scan, rel_path)
    label, note_id = _canonical_id_for_action(action, sources)
    if not is_canonical_ulid(note_id):
        label_text = t(
            "cli.ops.id_label_frontmatter"
            if label == "frontmatter"
            else "cli.ops.id_label_canonical"
        )
        raise ValueError(t("cli.ops.id_not_canonical", label=label_text, note_id=note_id))
    _assert_id_is_unclaimed(scan, rel_path, note_id)
    _assert_migrated_sidecar_agrees(vault_root, rel_path, note_id, settings=settings)

    content_hash = dict(scan.content_hashes).get(rel_path)
    if content_hash != cleaned_hash:
        raise WriteConflictError(t("cli.ops.note_changed"))

    writer = _ops_writer(vault_root, settings)
    note_rewritten = sources.get("frontmatter") != note_id
    if note_rewritten:
        content_hash = await writer.mutate_note_atomic(
            rel_path,
            lambda raw: replace_frontmatter_id(raw, note_id),
            expected_hash=cleaned_hash,
            operation=OperationContext(
                op="repair_id",
                tool="datacron_ops_repair_id",
                actor="cli:local-operator",
                parameters={"action": action.value, "note_id": note_id},
            ),
        )
        try:
            with writer.lock_note_identity(rel_path, expected_hash=content_hash):
                locked_scan = scan_vault_read_only(
                    vault_root,
                    memory_root=settings.memory_root,
                    extra_read_vaults=settings.extra_read_vaults,
                )
                _assert_id_is_unclaimed(locked_scan, rel_path, note_id)
                _assert_migrated_sidecar_agrees(vault_root, rel_path, note_id, settings=settings)
                sidecar_realigned, index_before, index_after = await _apply_id_source_realignments(
                    vault_root,
                    rel_path,
                    note_id,
                    sources,
                    settings=settings,
                )
                mismatches_after = len(
                    scan_vault_read_only(
                        vault_root,
                        memory_root=settings.memory_root,
                        extra_read_vaults=settings.extra_read_vaults,
                    ).id_violations
                )
        except _PartialIdRepairError:
            raise
        except (
            HistoryUnavailableError,
            OSError,
            OperationLogError,
            ValueError,
            VaultLockBusyError,
            sqlite3.Error,
        ) as exc:
            raise _PartialIdRepairError(t("cli.ops.id_partial_realign", detail=exc)) from exc
    else:
        with writer.lock_note_identity(rel_path, expected_hash=cleaned_hash):
            locked_scan = scan_vault_read_only(
                vault_root,
                memory_root=settings.memory_root,
                extra_read_vaults=settings.extra_read_vaults,
            )
            _locked_violation, locked_sources = _resolve_id_violation(locked_scan, rel_path)
            locked_label, locked_note_id = _canonical_id_for_action(action, locked_sources)
            if locked_sources != sources or locked_label != label or locked_note_id != note_id:
                raise WriteConflictError(t("cli.ops.id_sources_changed"))
            _assert_id_is_unclaimed(locked_scan, rel_path, note_id)
            _assert_migrated_sidecar_agrees(vault_root, rel_path, note_id, settings=settings)
            sources = locked_sources
            sidecar_realigned, index_before, index_after = await _apply_id_source_realignments(
                vault_root,
                rel_path,
                note_id,
                sources,
                settings=settings,
            )
            mismatches_after = len(
                scan_vault_read_only(
                    vault_root,
                    memory_root=settings.memory_root,
                    extra_read_vaults=settings.extra_read_vaults,
                ).id_violations
            )

    return _IdRepairOutcome(
        rel_path=rel_path,
        action=action.value,
        note_id=note_id,
        previous=tuple(sorted(sources.items())),
        content_hash=content_hash,
        note_rewritten=note_rewritten,
        sidecar_realigned=sidecar_realigned,
        index_before=index_before,
        index_after=index_after,
        mismatches_before=mismatches_before,
        mismatches_after=mismatches_after,
    )


def _regex_backend_label(settings: Settings) -> str:
    """Describe which backend `search_regex` will actually use.

    A missing binary is otherwise invisible until a query fails, and the failure
    names a timeout rather than the absent prerequisite that caused it.
    """
    from datacron.indexing.ripgrep import (  # noqa: PLC0415
        effective_ripgrep_path,
        ripgrep_available,
    )

    resolution = effective_ripgrep_path(settings)
    if ripgrep_available(resolution.path):
        return t(
            "cli.status.regex_ripgrep",
            path=resolution.path,
            source=resolution.source.value,
        )
    return t("cli.status.regex_fallback", path=resolution.path)


def _unusable_index_label(db_path: Path, exc: Exception) -> str:
    """Name what stopped the read, and so which command, if any, repairs it."""
    from datacron.indexing.fts5_store import (  # noqa: PLC0415
        is_index_unreadable,
        is_index_without_tables,
    )

    # An empty file holds no table at all: "Update the index" fills it.
    if is_index_without_tables(exc):
        return t("cli.status.index_empty")
    # A busy or unauthorized file is not a corrupt one (OperationalError is a subclass of
    # DatabaseError). Sending the operator to `datacron reindex` for a lock points at the
    # one remedy that cannot help.
    if isinstance(exc, OSError) or (
        isinstance(exc, sqlite3.DatabaseError) and not is_index_unreadable(exc)
    ):
        _LOGGER.warning("Cannot open the index at %s: %s", db_path, exc)
        return t("cli.status.index_unavailable")
    _LOGGER.warning("Index at %s is not readable as SQLite: %s", db_path, exc)
    return t("cli.status.index_corrupt")


async def _index_page_problem(db_path: Path) -> str | None:
    """Return the status label of what is wrong in the pages of the index, or ``None``.

    Counting the notes reads one table, so the pages are checked too, in the fast form:
    it does not see damage inside the full-text index, which `datacron doctor` does.
    """
    from datacron import doctor  # noqa: PLC0415

    try:
        finding = await asyncio.to_thread(doctor.quick_check_index, db_path)
    except (OSError, sqlite3.DatabaseError) as exc:
        return _unusable_index_label(db_path, exc)
    if finding is None:
        return None
    _LOGGER.warning("Index at %s did not pass its page check: %s", db_path, finding)
    # A page that could not be read proves nothing about what the file holds.
    if doctor.finding_is_damage(finding):
        return t("cli.status.index_corrupt")
    return t("cli.status.index_unavailable")


async def _index_status_label(db_path: Path) -> str:
    """Describe the index without touching it.

    The open is read-only on purpose. A writable open runs the schema migrations, so
    printing a note count would rename and refill the chunk table and rebuild the
    frontmatter pairs, under a write lock that a running `datacron mcp serve` contends
    with. Reporting state must not change it.
    """
    if not db_path.exists():
        return t("cli.status.index_not_built")

    from datacron.indexing.fts5_store import SQLiteFTS5Store  # noqa: PLC0415

    store = SQLiteFTS5Store()
    try:
        await store.open(db_path, read_only=True)
        stats = await store.stats()
    except (OSError, ValueError, sqlite3.DatabaseError) as exc:
        return _unusable_index_label(db_path, exc)
    finally:
        await store.close()

    problem = await _index_page_problem(db_path)
    if problem is not None:
        return problem

    if stats.note_count > 0:
        return t("cli.status.index_built", notes=stats.note_count, chunks=stats.chunk_count)
    return t("cli.status.index_empty")


def _refuse_identity(
    vault_root: Path, exc: DuplicateNoteIdentityError | IdentitySidecarError
) -> NoReturn:
    """Say which notes or which identity file stopped the index, which is not at fault."""
    _LOGGER.error("cli index refused a note identity (vault=%s): %s", vault_root, exc)
    if isinstance(exc, DuplicateNoteIdentityError):
        first, second = exc.paths
        _error(t("cli.index.duplicate_id", note_id=exc.note_id, first=first, second=second))
    _error(t("cli.index.identity_damaged", detail=exc))


def _refuse_busy_index(
    vault_root: Path, exc: BaseException, *, say: Callable[..., str] = t
) -> NoReturn:
    _LOGGER.error("cli index found the index busy (vault=%s): %s", vault_root, exc)
    _error(say("cli.index.busy"))


def _refuse_unavailable_index(
    vault_root: Path, exc: BaseException, *, say: Callable[..., str] = t
) -> NoReturn:
    """Report a lock-free refusal, such as a full disk, that no rebuild would cure."""
    _LOGGER.error("cli could not open the index (vault=%s): %s", vault_root, exc)
    # The system reason alone: the raw text holds an error number and a doubled path.
    reason = exc.strerror if isinstance(exc, OSError) else None
    _error(say("cli.index.unavailable", detail=reason or exc))


def _refuse_refused_file(vault_root: Path, exc: OSError) -> NoReturn:
    """Name what the system refused: an identity file is not the search index."""
    from datacron.graph_health import (  # noqa: PLC0415
        describe_identity_failure,
        is_identity_file_failure,
    )

    if is_identity_file_failure(exc):
        _LOGGER.error("cli index was refused an identity file (vault=%s): %s", vault_root, exc)
        detail = describe_identity_failure(exc, Path(str(exc.filename)))
        _error(t("cli.index.identity_damaged", detail=detail))
    _refuse_unavailable_index(vault_root, exc)


def _refuse_damaged_index(
    vault_root: Path,
    settings: Settings,
    exc: BaseException,
    *,
    say: Callable[..., str] = t,
) -> NoReturn:
    _LOGGER.error("cli refused a damaged index (vault=%s): %s", vault_root, exc)
    typer.secho(say("cli.index.damaged"), fg=typer.colors.RED, err=True)
    for line in cli_support.command_lines(
        _REINDEX_COMMAND, _vault_options(vault_root, settings.memory_root)
    ):
        typer.echo(line, err=True)
    raise typer.Exit(code=1) from exc


def _refuse_index_error(
    vault_root: Path,
    settings: Settings,
    exc: sqlite3.Error,
    *,
    say: Callable[..., str] = t,
) -> NoReturn:
    """Say what SQLite refused, and name a rebuild only when the file is damaged."""
    from datacron.indexing.fts5_store import is_index_busy, is_index_damaged  # noqa: PLC0415

    if is_index_busy(exc):
        _refuse_busy_index(vault_root, exc, say=say)
    if is_index_damaged(exc):
        _refuse_damaged_index(vault_root, settings, exc, say=say)
    _refuse_unavailable_index(vault_root, exc, say=say)


def _refuse_index_behind(
    vault_root: Path,
    settings: Settings,
    failure: sqlite3.Error | None,
    *,
    say: Callable[..., str],
) -> None:
    """After the report of an archiving, say that the index did not follow, and why."""
    if failure is None:
        return
    typer.secho(say("cli.compact_memory.index_behind"), fg=typer.colors.RED, err=True)
    _refuse_index_error(vault_root, settings, failure, say=say)


def _run_stdio_or_refuse_index(vault_root: Path, settings: Settings) -> None:
    """Run the stdio server; an index it cannot open ends in a sentence on stderr."""
    from datacron.mcp.server import run_stdio  # noqa: PLC0415

    failure: BaseException | None = None
    try:
        asyncio.run(run_stdio(settings=settings, vault_root=vault_root))
    except* sqlite3.Error as group:
        # The server's task group wraps what its startup raises, possibly more than once.
        failure = group
        while isinstance(failure, BaseExceptionGroup):
            failure = failure.exceptions[0]
    if isinstance(failure, sqlite3.Error):
        _refuse_index_error(vault_root, settings, failure)


@app.command(help=t("cli.index.help"))
def index(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
) -> None:
    """Build or refresh the FTS5 index for the vault."""
    from datacron.indexing.fts5_store import (  # noqa: PLC0415
        IndexMetaError,
        is_index_busy,
        is_index_damaged,
    )

    vault_root, settings = _bind_cli_vault(vault, memory_vault, require_existing=True)
    try:
        with naming_a_refused_note():
            asyncio.run(_run_index(vault_root, drop_first=False, settings=settings))
    except (DuplicateNoteIdentityError, IdentitySidecarError) as exc:
        _refuse_identity(vault_root, exc)
    except (sqlite3.DatabaseError, IndexMetaError) as exc:
        if is_index_busy(exc):
            _refuse_busy_index(vault_root, exc)
        if isinstance(exc, sqlite3.DatabaseError) and not is_index_damaged(exc):
            if isinstance(exc, sqlite3.OperationalError):
                _refuse_unavailable_index(vault_root, exc)
            raise
        _refuse_damaged_index(vault_root, settings, exc)
    except OSError as exc:
        _refuse_refused_file(vault_root, exc)


@app.command(help=t("cli.reindex.help"))
def reindex(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
) -> None:
    """Build, validate, and atomically publish a complete FTS5 replacement."""
    from datacron.indexing.fts5_store import is_index_busy  # noqa: PLC0415
    from datacron.indexing.rebuild import IndexRebuildError  # noqa: PLC0415

    vault_root, settings = _bind_cli_vault(vault, memory_vault, require_existing=True)
    try:
        with naming_a_refused_note():
            asyncio.run(_run_index(vault_root, drop_first=True, settings=settings))
    except (DuplicateNoteIdentityError, IdentitySidecarError) as exc:
        _refuse_identity(vault_root, exc)
    except sqlite3.OperationalError as exc:
        if is_index_busy(exc):
            _refuse_busy_index(vault_root, exc)
        _refuse_unavailable_index(vault_root, exc)
    except OSError as exc:
        _refuse_refused_file(vault_root, exc)
    except IndexRebuildError as exc:
        _LOGGER.error("cli.reindex failed (vault=%s): %s", vault_root, exc)
        _error(t("cli.reindex.failed", detail=exc))


_REORGANIZE_DRY_RUN_HELP: Final[str] = t("cli.reorganize.dry_run_help")
_REORGANIZE_JSON_HELP: Final[str] = t("cli.reorganize.json_help")
_REORGANIZE_KIND_HELP: Final[str] = t("cli.reorganize.kind_help")
_REORGANIZE_FRESHNESS_HELP: Final[str] = t("cli.reorganize.freshness_help")
_REORGANIZE_FRESHNESS_BY_TYPE_HELP: Final[str] = t("cli.reorganize.freshness_by_type_help")
_REORGANIZE_SERIES_MIN_HELP: Final[str] = t("cli.reorganize.series_min_help")
_REORGANIZE_CLUSTER_MIN_HELP: Final[str] = t("cli.reorganize.cluster_min_help")
_REORGANIZE_ACCUMULATION_FOLDER_HELP: Final[str] = t("cli.reorganize.accumulation_folder_help")
_REORGANIZE_ACCUMULATION_MIN: Final[int] = 2
_EXIT_DEVIATIONS_FOUND: Final[int] = 1
_EXIT_CONFIGURATION_ERROR: Final[int] = 2
_PARAMETER_SOURCE_COMMAND_LINE: Final[str] = "COMMANDLINE"
_EXIT_SCRUB_ANOMALIES: Final[int] = 2
# Enough to recognize the notes that were left out, without filling the terminal.
_LEFT_OUT_NOTES_NAMED: Final[int] = 5
# Not the configuration code: for the scrubber that one already means "anomalies found".
_EXIT_SCRUB_FAILED: Final[int] = 1
# compact-memory --apply ran to the end but left notes uncompacted; 1 stays "failed".
_EXIT_COMPACTION_INCOMPLETE: Final[int] = 3


def _check_accumulation_folders(
    folders: Sequence[str],
    normalize: Callable[[str], str],
) -> None:
    """Refuse an accumulation folder that names nothing inside the vault.

    ``normalize`` is the planner's own spelling rule, which raises a ``ValueError``
    subclass for an absolute path, a drive letter or a ``..`` segment.
    """
    for spelled in folders:
        try:
            normalize(spelled)
        except ValueError:
            typer.secho(
                t("cli.reorganize.bad_accumulation_folder", value=spelled),
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=_EXIT_CONFIGURATION_ERROR) from None


@app.command(help=t("cli.reorganize.help"))
def reorganize(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
    dry_run: bool = typer.Option(False, "--dry-run", help=_REORGANIZE_DRY_RUN_HELP),
    as_json: bool = typer.Option(False, "--json", help=_REORGANIZE_JSON_HELP),
    kind: str | None = typer.Option(None, "--kind", help=_REORGANIZE_KIND_HELP),
    freshness_days: int | None = typer.Option(
        None,
        "--freshness-days",
        min=1,
        help=_REORGANIZE_FRESHNESS_HELP,
    ),
    freshness_by_type: bool = typer.Option(
        False,
        "--freshness-by-type",
        help=_REORGANIZE_FRESHNESS_BY_TYPE_HELP,
    ),
    series_min: int | None = typer.Option(
        None,
        "--series-min",
        min=_REORGANIZE_ACCUMULATION_MIN,
        help=_REORGANIZE_SERIES_MIN_HELP,
    ),
    cluster_min: int | None = typer.Option(
        None,
        "--cluster-min",
        min=_REORGANIZE_ACCUMULATION_MIN,
        help=_REORGANIZE_CLUSTER_MIN_HELP,
    ),
    accumulation_folder: list[str] | None = typer.Option(
        None,
        "--accumulation-folder",
        help=_REORGANIZE_ACCUMULATION_FOLDER_HELP,
    ),
) -> None:
    """Measure how far the vault has drifted from the organization it declares.

    Read-only by construction. Exit code 0 means no deviation, 1 means at
    least one deviation, and 2 means the vault or its configuration could not
    be read -- so a deviation is detectable in CI without being an error.
    """
    from datacron.organization.planner import (  # noqa: PLC0415
        DeviationKind,
        OrganizationConfigurationError,
        normalize_accumulation_folder,
        plan_organization,
    )
    from datacron.organization.report import render_json, render_text  # noqa: PLC0415

    if not dry_run:
        typer.secho(t("cli.reorganize.requires_dry_run"), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=_EXIT_CONFIGURATION_ERROR)

    if accumulation_folder and series_min is None and cluster_min is None:
        typer.secho(
            t("cli.reorganize.accumulation_folder_needs_min"), fg=typer.colors.RED, err=True
        )
        raise typer.Exit(code=_EXIT_CONFIGURATION_ERROR)

    _check_accumulation_folders(accumulation_folder or (), normalize_accumulation_folder)

    selected: DeviationKind | None = None
    if kind is not None:
        try:
            selected = DeviationKind(kind.strip().upper())
        except ValueError:
            allowed = ", ".join(item.value for item in DeviationKind)
            typer.secho(
                t("cli.reorganize.bad_kind", value=kind, allowed=allowed),
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=_EXIT_CONFIGURATION_ERROR) from None

    try:
        vault_root, settings = _bind_cli_vault(
            vault,
            memory_vault,
            error_exit_code=_EXIT_CONFIGURATION_ERROR,
        )
    except (OSError, RuntimeError, TypeError, ValueError, yaml.YAMLError) as exc:
        _error(
            t("cli.reorganize.bad_config", detail=_failure_detail(exc)),
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )
    if not vault_root.is_dir():
        _error(
            t("cli.reorganize.bad_vault", vault_root=vault_root),
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )

    config = _load_vault_yaml_or_exit(
        vault_root, settings=settings, say=_machine_text if as_json else t
    )
    if config is None:
        if freshness_days is None and not freshness_by_type:
            _error(
                t("cli.reorganize.no_config", vault_root=vault_root),
                exit_code=_EXIT_CONFIGURATION_ERROR,
            )
        config = VaultConfig()

    try:
        plan = plan_organization(
            vault_root,
            config,
            settings=settings,
            freshness_days=freshness_days,
            freshness_by_type=freshness_by_type,
            series_min=series_min,
            cluster_min=cluster_min,
            accumulation_folders=accumulation_folder or None,
        )
    except (OrganizationConfigurationError, OSError) as exc:
        _error(
            t("cli.reorganize.bad_config", detail=_failure_detail(exc)),
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )
    if selected is not None:
        plan = replace(
            plan,
            deviations=tuple(item for item in plan.deviations if item.kind is selected),
        )

    _print(render_json(plan) if as_json else render_text(plan, locale=cli_locale()))
    if plan.has_deviations:
        raise typer.Exit(code=_EXIT_DEVIATIONS_FOUND)


@app.command(name="scrub-init", help=t("cli.scrub.init_help"))
def scrub_init(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
) -> None:
    """Explicitly create configured integrity canaries without overwriting any."""
    vault_root, bound_settings = _bind_cli_vault(vault, memory_vault)
    settings = _maintenance_settings(vault_root, bound_settings)
    _load_vault_yaml_or_exit(vault_root, settings=settings, exit_code=_EXIT_SCRUB_FAILED)
    scope = SingleTenantVaultScope(vault_root, settings)
    sidecar_root = resolve_sidecar_root(vault_root, settings=settings)
    write_policy = WritePolicy(settings, probe_directory_durability(sidecar_root))
    try:
        result = initialize_canaries(vault_root, settings, scope, write_policy)
    except CanaryInitializationError as exc:
        _error(str(exc))
    _print(
        t(
            "cli.scrub.init_ready",
            vault_root=vault_root,
            created=result["created"],
            existing=result["existing"],
        )
    )


@app.command(help=t("cli.scrub.help"))
def scrub(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
) -> None:
    """Run one configured, resumable, alert-only integrity scrub window."""
    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    _load_vault_yaml_or_exit(vault_root, settings=settings, exit_code=_EXIT_SCRUB_FAILED)
    try:
        state = asyncio.run(_run_scrub(vault_root, settings))
    except (OSError, ValueError) as exc:
        _error(t("cli.scrub.failed", detail=str(exc)))
    except sqlite3.Error as exc:
        _refuse_index_error(vault_root, settings, exc)
    if state.anomalies:
        status = t("cli.scrub.state_critical")
    elif state.completed:
        status = t("cli.scrub.state_complete")
    else:
        status = t("cli.scrub.state_running")
    _print(
        t(
            "cli.scrub.summary",
            status=status,
            checked=state.checked_notes,
            total=state.total_notes,
            anomalies=len(state.anomalies),
            pass_id=state.pass_id,
        )
    )
    if state.anomalies:
        raise typer.Exit(code=_EXIT_SCRUB_ANOMALIES)


async def _run_scrub(vault_root: Path, settings: Settings) -> ScrubState:
    """Open the completed index immutably and run one scrub window."""
    from datacron.indexing.fts5_store import SQLiteFTS5Store  # noqa: PLC0415
    from datacron.scrubber import run_integrity_scrub  # noqa: PLC0415

    maintenance = _maintenance_settings(vault_root, settings)
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(vault_root, settings=maintenance), read_only=True)
    try:
        scope = SingleTenantVaultScope(vault_root, maintenance)
        sidecar_root = resolve_sidecar_root(vault_root, settings=maintenance)
        write_policy = WritePolicy(maintenance, probe_directory_durability(sidecar_root))
        return await run_integrity_scrub(
            vault_root,
            maintenance,
            scope,
            write_policy,
            store,
        )
    finally:
        await store.close()


def _named_notes(paths: set[str], settings: Settings) -> str:
    """Name the first of ``paths``, redacted and safe to show, and count the others."""
    shown = sorted(paths)[:_LEFT_OUT_NOTES_NAMED]
    if SecretRedactor.retrieval_enabled(settings):
        shown = SecretRedactor.from_settings(settings).redact_value(shown)
    names = ", ".join(printable(name) for name in shown)
    others = len(paths) - len(shown)
    if not others:
        return names
    form = "one" if others == 1 else "other"
    return t(f"cli.index.names_and_others_{form}", names=names, count=others)


def _report_left_out_notes(unreadable: set[str], undecodable: set[str], settings: Settings) -> None:
    """Warn about the notes an index pass could not take, one line for each cause."""
    for cause, paths in (("unreadable", unreadable), ("undecodable", undecodable)):
        if not paths:
            continue
        form = "one" if len(paths) == 1 else "other"
        typer.secho(
            t(
                f"cli.index.{cause}_{form}",
                count=len(paths),
                names=_named_notes(paths, settings),
            ),
            fg=typer.colors.YELLOW,
            err=True,
        )


async def _run_index(
    vault_root: Path,
    *,
    drop_first: bool,
    settings: Settings | None = None,
) -> None:
    """Reconcile the FTS5 index with the vault (incremental unless ``drop_first``)."""
    from datacron.core.paths import sidecar_index_db  # noqa: PLC0415
    from datacron.indexing.chunker import MarkdownChunker  # noqa: PLC0415
    from datacron.indexing.fts5_store import SQLiteFTS5Store  # noqa: PLC0415
    from datacron.indexing.rebuild import (  # noqa: PLC0415
        rebuild_index_atomic,
        remove_rebuild_leftovers,
    )
    from datacron.indexing.reconcile import reconcile  # noqa: PLC0415

    active_settings = settings or _settings_for_cli_vault(get_settings(), vault_root)
    db_path = sidecar_index_db(vault_root, settings=active_settings)
    config = _load_vault_yaml_or_exit(vault_root, settings=active_settings) or VaultConfig()
    unreadable: set[str] = set()
    undecodable: set[str] = set()
    if drop_first:
        started = time.perf_counter()
        with _index_progress() as progress:
            rebuilt = await rebuild_index_atomic(
                vault_root,
                active_settings,
                config,
                progress=progress,
                unreadable_paths=unreadable,
                undecodable_paths=undecodable,
            )
        duration_ms = (time.perf_counter() - started) * 1000.0
        _print(
            t(
                "cli.reindex.done",
                reindexed=rebuilt["reindexed_notes"],
                generation=rebuilt["generation"],
                db_path=db_path,
                duration_ms=duration_ms,
            )
        )
        _report_left_out_notes(unreadable, undecodable, active_settings)
        _LOGGER.info(
            "cli.reindex completed (vault=%s notes=%d chunks=%d generation=%d duration_ms=%.1f)",
            vault_root,
            rebuilt["reindexed_notes"],
            rebuilt["chunk_count"],
            rebuilt["generation"],
            duration_ms,
        )
        return

    reader = build_configured_reader(vault_root, settings=active_settings)
    chunker = MarkdownChunker(max_tokens=active_settings.chunk_max_tokens)
    store = SQLiteFTS5Store(term_map=config.query_expansion, archive_tags=config.archive_tags)
    remove_rebuild_leftovers(db_path, active_settings)
    await store.open(db_path)
    started = time.perf_counter()
    try:
        with _index_progress() as progress:
            stats = await reconcile(
                store,
                reader,
                chunker,
                mtime_gate=True,
                progress=progress,
                unreadable_paths=unreadable,
                undecodable_paths=undecodable,
            )
        words_forgotten = await store.purge_deleted_words()
    finally:
        await store.close()

    duration_ms = (time.perf_counter() - started) * 1000.0
    _print(
        t(
            "cli.index.done",
            reindexed=stats["reindexed_notes"],
            # The pass counts a note it could not read among the ones it skipped.
            skipped=stats["skipped_notes"] - len(unreadable),
            deleted=stats["deleted_notes"],
            db_path=db_path,
            duration_ms=duration_ms,
        )
    )
    _report_left_out_notes(unreadable, undecodable, active_settings)
    if not words_forgotten:
        typer.secho(t("cli.index.words_left"), fg=typer.colors.YELLOW, err=True)
    _LOGGER.info(
        "cli.index completed (vault=%s reindexed=%d skipped=%d deleted=%d "
        "drop_first=%s duration_ms=%.1f)",
        vault_root,
        stats["reindexed_notes"],
        stats["skipped_notes"],
        stats["deleted_notes"],
        drop_first,
        duration_ms,
    )


@app.command(name="eval", help=t("cli.eval.help"))
def eval_(
    questions: Path = typer.Option(
        ...,
        "--questions",
        exists=True,
        help=t("cli.eval.questions_help"),
    ),
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
    pipeline: EvalPipeline = typer.Option(
        EvalPipeline.TOOL,
        "--pipeline",
        help=t("cli.eval.pipeline_help"),
        case_sensitive=False,
    ),
    transport: EvalTransport = typer.Option(
        EvalTransport.IMPL,
        "--transport",
        help=t("cli.eval.transport_help"),
        case_sensitive=False,
    ),
    save_baseline: bool = typer.Option(
        False,
        "--save-baseline",
        help=t("cli.eval.save_baseline_help"),
    ),
    compare: bool = typer.Option(
        False,
        "--compare",
        help=t("cli.eval.compare_help"),
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help=t("cli.eval.json_help"),
    ),
) -> None:
    """Evaluate retrieval quality against the real MCP search pipeline."""
    if pipeline is EvalPipeline.STORE and transport is EvalTransport.E2E:
        raise typer.BadParameter(t("cli.eval.e2e_requires_tool"))
    if save_baseline and compare:
        raise typer.BadParameter(t("cli.eval.baseline_exclusive"))
    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    try:
        exit_code = asyncio.run(
            _run_eval(
                vault_root,
                questions,
                settings,
                pipeline,
                transport,
                save_baseline_requested=save_baseline,
                compare=compare,
                json_output=json_output,
            )
        )
    except (ValueError, yaml.YAMLError) as exc:
        _error(t("cli.eval.failed", detail=describe_config_error(exc)))
    except OSError as exc:
        _error(t("cli.eval.failed", detail=str(exc)))
    except sqlite3.Error as exc:
        _refuse_index_error(vault_root, settings, exc, say=_machine_text if json_output else t)
    if exit_code:
        raise typer.Exit(code=exit_code)


async def _run_eval(
    vault_root: Path,
    questions_path: Path,
    settings: Settings,
    pipeline: EvalPipeline,
    transport: EvalTransport,
    *,
    save_baseline_requested: bool,
    compare: bool,
    json_output: bool,
) -> int:
    """Open the existing index and run the local eval harness."""
    from datacron.core.paths import sidecar_index_db  # noqa: PLC0415
    from datacron.eval.baseline import (  # noqa: PLC0415
        baseline_path,
        compare_with_baseline,
        eval_config_hash,
        load_baseline,
    )
    from datacron.eval.harness import LocalEvalHarness, load_eval_questions  # noqa: PLC0415
    from datacron.eval.transport import e2e_search_transport  # noqa: PLC0415
    from datacron.indexing.fts5_store import SQLiteFTS5Store  # noqa: PLC0415
    from datacron.indexing.ripgrep import RipgrepWrapper  # noqa: PLC0415
    from datacron.mcp.server import build_app  # noqa: PLC0415

    db_path = sidecar_index_db(vault_root, settings=settings)
    if not db_path.exists():
        _print(_machine_text("cli.eval.no_index") if json_output else t("cli.eval.no_index"))
        return 1

    questions = load_eval_questions(
        questions_path, locale=DEFAULT_LOCALE if json_output else cli_locale()
    )
    config = _load_vault_yaml(vault_root, settings=settings) or VaultConfig()
    baseline = None
    if compare:
        try:
            baseline = load_baseline(vault_root, settings=settings)
        except FileNotFoundError:
            missing_path = baseline_path(vault_root, settings=settings)
            if json_output:
                _print(
                    json.dumps({"error": _machine_text("cli.eval.no_baseline", path=missing_path)})
                )
            else:
                _print(t("cli.eval.no_baseline", path=missing_path))
            return 1
    harness_locale = DEFAULT_LOCALE if json_output else cli_locale()
    store = SQLiteFTS5Store(term_map=config.query_expansion, archive_tags=config.archive_tags)
    ripgrep = RipgrepWrapper()
    datacron_app = build_app(
        settings=settings,
        vault_root=vault_root,
        store=store,
        ripgrep=ripgrep,
    )

    if transport is EvalTransport.E2E:
        async with e2e_search_transport(vault_root, settings) as search:
            report = await LocalEvalHarness(tool_search=search, locale=harness_locale).run(
                questions,
                datacron_app,
                pipeline=pipeline,
                transport=transport,
                render=not json_output,
            )
    else:
        await store.open(db_path, read_only=not datacron_app.write_policy.writes_allowed)
        try:
            report = await LocalEvalHarness(locale=harness_locale).run(
                questions,
                datacron_app,
                pipeline=pipeline,
                transport=transport,
                render=not json_output,
            )
        finally:
            await store.close()

    comparison = (
        compare_with_baseline(
            report,
            baseline,
            tolerance=settings.eval_regression_tolerance,
            config_hash=eval_config_hash(settings, config),
        )
        if baseline is not None
        else None
    )
    return _finalize_eval_report(
        report,
        vault_root=vault_root,
        settings=settings,
        config=config,
        comparison=comparison,
        save_baseline_requested=save_baseline_requested,
        json_output=json_output,
    )


def _finalize_eval_report(
    report: EvalReport,
    *,
    vault_root: Path,
    settings: Settings,
    config: VaultConfig,
    comparison: BaselineComparison | None,
    save_baseline_requested: bool,
    json_output: bool,
) -> int:
    """Validate completed eval results, optionally persist baseline, and print output."""
    from datacron.eval.baseline import baseline_path, save_baseline  # noqa: PLC0415

    if report.failures:
        # Keeping the completed measurements is not the same as passing: a run
        # with a question the search layer could not answer is not a clean
        # evaluation, and saving it as a baseline would gate every later run
        # against a partial one.
        say = _machine_text if json_output else t
        for failure in report.failures:
            _print(say("cli.eval.question_failed", failure=failure))
        _print(
            say(
                "cli.eval.questions_failed",
                failed=len(report.failures),
                measured=len(report.results),
            )
        )
        return 1
    if report.summary.question_count == 0:
        # An empty question set is not a passing run. Saved as a baseline it is
        # worse than useless: every metric is zero, so no later run can regress
        # against it and --compare reports PASS for good. The run itself also
        # exited zero, so a question file that failed to load looked like a clean
        # evaluation.
        _print(
            _machine_text("cli.eval.no_questions") if json_output else t("cli.eval.no_questions")
        )
        return 1
    saved_path = None
    if save_baseline_requested:
        save_baseline(report, vault_root, settings, config)
        saved_path = baseline_path(vault_root, settings=settings)

    if json_output:
        output = report.model_dump(mode="json")
        if comparison is not None:
            output["baseline_comparison"] = comparison.model_dump(mode="json")
        if saved_path is not None:
            output["baseline_saved_to"] = str(saved_path)
        _print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        if comparison is not None:
            _print_baseline_comparison(comparison)
        if saved_path is not None:
            _print(t("cli.eval.baseline_saved", path=saved_path))
    return 1 if comparison is not None and not comparison.passed else 0


def _print_baseline_comparison(comparison: BaselineComparison) -> None:
    """Print baseline deltas without importing eval models at CLI startup."""
    _print(t("cli.eval.deltas_header"))
    for metric, delta in comparison.deltas.items():
        _print(f"  {metric}: {delta:+.4f}")
    if not comparison.config_hash_matches:
        _print(t("cli.eval.warn_config_hash"))
    if not comparison.mode_matches:
        _print(t("cli.eval.warn_modes"))
    if comparison.passed:
        _print(t("cli.eval.regression_pass", tolerance=comparison.tolerance))
    else:
        _print(
            t(
                "cli.eval.regression_fail",
                regressions=", ".join(comparison.regressions),
                tolerance=comparison.tolerance,
            )
        )


def _apply_cli_setup_preset(
    preset: str | None,
    plan: SetupPlan,
    *,
    durability: str | None,
    tool_profile: str | None,
    enable_write: bool | None,
    write_path: Path | None,
    read_only: bool | None,
    runbook_vault: Path | None,
) -> SetupPlan:
    if preset is None:
        return plan
    explicit_fields: set[str] = set()
    if durability is not None:
        explicit_fields.add("durability")
    if tool_profile is not None:
        explicit_fields.add("tool_profile")
    if enable_write is not None or write_path is not None:
        explicit_fields.add("enable_write")
    if read_only is not None:
        explicit_fields.add("read_only")
    if runbook_vault is not None:
        explicit_fields.add("runbook_vault_path")
    try:
        return apply_setup_preset(
            preset, plan, explicit_fields=explicit_fields, locale=cli_locale()
        )
    except ValueError as exc:
        _error(str(exc))


def _prefill_cli_preset_options(
    eff_preset: str | None,
    *,
    durability: str | None,
    tool_profile: str | None,
    enable_write: bool | None,
    write_path: Path | None,
    read_only: bool | None,
    runbook_vault: Path | None,
) -> tuple[str | None, str | None, bool | None, bool | None]:
    if eff_preset is None:
        return durability, tool_profile, read_only, enable_write
    preset_defaults = _apply_cli_setup_preset(
        eff_preset,
        SetupPlan(
            vault_path=Path("."),
            enable_write=enable_write,
            write_paths=[] if write_path is None else [write_path],
            read_only=read_only,
            runbook_vault_path=runbook_vault,
            durability=durability or DEFAULT_DURABILITY_MODE,
            tool_profile=None if tool_profile is None else tool_profile.strip().lower(),
        ),
        durability=durability,
        tool_profile=tool_profile,
        enable_write=enable_write,
        write_path=write_path,
        read_only=read_only,
        runbook_vault=runbook_vault,
    )
    resolved_durability = durability or preset_defaults.durability
    resolved_tool_profile = tool_profile or preset_defaults.tool_profile
    resolved_read_only = read_only if read_only is not None else preset_defaults.read_only
    resolved_enable_write = (
        enable_write
        if (enable_write is not None or write_path is not None)
        else preset_defaults.enable_write
    )
    return resolved_durability, resolved_tool_profile, resolved_read_only, resolved_enable_write


def _load_cli_team_template(from_template: Path | None) -> TeamTemplate | None:
    if from_template is None:
        return None
    from datacron.team_template import TeamTemplateError, load_team_template  # noqa: PLC0415

    try:
        return load_team_template(from_template, locale=cli_locale())
    except TeamTemplateError as exc:
        _error(str(exc))


def _coalesce_option(cli_value: _OptT | None, template_value: _OptT | None) -> _OptT | None:
    return cli_value if cli_value is not None else template_value


def _prompt_read_only_and_protocol(
    *,
    read_only: bool | None,
    protocol_enabled: bool,
    assume_yes: bool,
    current: tuple[bool, bool] | None,
) -> tuple[bool | None, bool]:
    if read_only is not None or assume_yes:
        resolved_read_only = read_only
    else:
        _explain(_SetupPrompt.READ_ONLY)
        current_read_only = None if current is None else current[1]
        _explain_current(current_read_only)
        answer = cli_support.confirm(
            t("cli.setup.read_only_prompt"), default=bool(current_read_only)
        )
        resolved_read_only = _kept_or_answer(answer, current_read_only)
    if protocol_enabled or assume_yes:
        resolved_protocol = protocol_enabled
    else:
        _explain(_SetupPrompt.PROTOCOL)
        resolved_protocol = cli_support.confirm(
            t("cli.setup.protocol_prompt"),
            default=False,
        )
    return resolved_read_only, resolved_protocol


@app.command(help=t("cli.setup.help"))
def setup(
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=t("cli.setup.vault_help"),
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
    dual_vault: bool = typer.Option(
        False,
        "--dual-vault",
        help=t("cli.help.dual_vault"),
    ),
    single_vault: bool = typer.Option(
        False,
        "--single-vault",
        help=t("cli.help.single_vault"),
    ),
    client: str | None = typer.Option(
        None,
        "--client",
        help=t("cli.setup.client_help", choices=", ".join(CLIENT_CHOICES)),
    ),
    scope: str | None = typer.Option(
        None,
        "--scope",
        help=t("cli.help.scope_choices", choices=", ".join(INSTALL_SCOPE_CHOICES)),
    ),
    enable_write: bool | None = typer.Option(
        None,
        "--enable-write/--no-write",
        help=(t("cli.setup.write_help")),
    ),
    write_path: Path | None = typer.Option(
        None,
        "--write-path",
        help=t("cli.setup.write_path_help"),
    ),
    machine_wide_write: bool = typer.Option(
        False,
        "--machine-wide-write",
        help=t("cli.setup.machine_wide_help"),
    ),
    durability: str | None = typer.Option(
        None,
        "--durability",
        help=t("cli.setup.durability_help"),
    ),
    runbook_vault: Path | None = typer.Option(
        None,
        "--runbook-vault",
        help=(t("cli.setup.runbook_vault_help")),
    ),
    tool_profile: str | None = typer.Option(
        None,
        "--tool-profile",
        help=(t("cli.setup.tool_profile_help", profiles=", ".join(sorted(VALID_TOOL_PROFILES)))),
    ),
    read_only: bool | None = typer.Option(
        None,
        "--read-only/--no-read-only",
        help=(t("cli.setup.read_only_help")),
    ),
    build_index: bool = typer.Option(
        True,
        "--index/--no-index",
        help=t("cli.setup.index_help"),
    ),
    reset: bool = typer.Option(
        False,
        "--reset",
        help=(t("cli.setup.reset_help")),
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help=t("cli.help.force"),
    ),
    assume_yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help=t("cli.setup.yes_help"),
    ),
    protocol_enabled: bool = typer.Option(
        False,
        "--protocol",
        help=t("cli.setup.protocol_help"),
    ),
    preset: str | None = typer.Option(
        None,
        "--preset",
        help=t("cli.setup.preset_help"),
    ),
    from_template: Path | None = typer.Option(
        None,
        "--from-template",
        help=t("cli.setup.from_template_help"),
    ),
    installer_markers: bool = typer.Option(
        False,
        "--installer-markers",
        hidden=True,
        help=t("cli.setup.installer_markers_help"),
    ),
) -> None:
    """Guided end-to-end setup: initialize, wire an MCP client, and index.

    Runs interactively by default, asking for the vault location and each
    option not supplied as a flag. With ``--reset``, the generated index and
    all custom ``VAULT.yaml`` settings are removed, then setup recreates them.
    The previous ``VAULT.yaml`` is first copied beside itself.
    The index is rebuilt unless ``--no-index`` leaves its recreated directory
    empty. Note identities, audit data, sidecar logs, and Markdown files remain
    unchanged. Pass ``--yes`` for an unattended run that accepts the defaults,
    or provide flags to script the whole setup.
    """
    started = _log_invocation("setup", assume_yes=assume_yes)
    template = _load_cli_team_template(from_template)
    raw_preset = _coalesce_option(preset, None if template is None else template.preset)
    # Presets are matched case-insensitively downstream; the runbook prompt below compared
    # the raw value, so "Enterprise-ReadOnly" asked for a runbook vault the preset refuses.
    eff_preset = None if raw_preset is None else raw_preset.strip().lower()
    eff_durability = _coalesce_option(durability, None if template is None else template.durability)
    eff_tool_profile = _coalesce_option(
        tool_profile, None if template is None else template.tool_profile
    )
    eff_read_only = _coalesce_option(read_only, None if template is None else template.read_only)
    eff_enable_write = _coalesce_option(
        enable_write, None if template is None else template.enable_write
    )
    eff_durability, eff_tool_profile, eff_read_only, eff_enable_write = _prefill_cli_preset_options(
        eff_preset,
        durability=eff_durability,
        tool_profile=eff_tool_profile,
        enable_write=eff_enable_write,
        write_path=write_path,
        read_only=eff_read_only,
        runbook_vault=runbook_vault,
    )

    with cli_support.stopping_on_abort(t("cli.setup.stopped")):
        resolved_vault = _prompt_vault(vault, assume_yes)
        _ask_before_creating_vault(resolved_vault, assume_yes=assume_yes)
        resolved_memory_vault = _prompt_memory_vault(
            memory_vault,
            vault_root=resolved_vault,
            dual_vault=dual_vault,
            assume_yes=assume_yes,
            single_vault=single_vault,
            destructive=force or reset,
        )
        resolved_runbook_vault = (
            None
            if eff_preset == SETUP_PRESET_ENTERPRISE_READONLY and runbook_vault is None
            else _prompt_runbook_vault(runbook_vault, assume_yes=assume_yes)
        )
        if reset and not assume_yes:
            _explain(_SetupPrompt.RESET)
            if not cli_support.confirm(
                t("cli.setup.reset_prompt"),
                default=False,
            ):
                _print(t("cli.setup.reset_cancelled"))
                _log_completion("setup", started)
                return
        resolved_client = _prompt_client(client, assume_yes)
        resolved_scope = _prompt_scope(scope, resolved_client, assume_yes)
        resolved_durability = _prompt_held_durability(
            eff_durability,
            assume_yes,
            vault_root=resolved_vault,
            client=resolved_client,
            scope=resolved_scope,
        )
        # Interactive prompts default to what this vault's client entry already holds,
        # so Enter on a rerun keeps it. They defaulted to "no", and a "no" now removes
        # the setting, so Enter silently took write access away.
        current: tuple[bool, bool] | None = None
        if not assume_yes and (
            (eff_enable_write is None and write_path is None) or eff_read_only is None
        ):
            current = existing_client_settings(resolved_vault, resolved_client, resolved_scope)
        resolved_enable_write, resolved_write_paths = _prompt_write(
            eff_enable_write,
            write_path,
            resolved_vault,
            assume_yes,
            current_write=None if current is None else current[0],
            memory_root=resolved_memory_vault,
        )
        resolved_machine_wide_write, replace_existing_write_env = _prompt_machine_wide_write(
            machine_wide_write,
            resolved_enable_write,
            resolved_write_paths or default_write_paths(resolved_vault, resolved_memory_vault),
            assume_yes,
        )
        resolved_read_only, resolved_protocol = _prompt_read_only_and_protocol(
            read_only=eff_read_only,
            protocol_enabled=protocol_enabled,
            assume_yes=assume_yes,
            current=current,
        )

    plan = SetupPlan(
        vault_path=resolved_vault,
        memory_vault_path=resolved_memory_vault,
        single_vault=single_vault,
        build_index=build_index,
        enable_write=resolved_enable_write,
        write_paths=resolved_write_paths,
        machine_wide_write=resolved_machine_wide_write,
        replace_existing_write_env=replace_existing_write_env,
        client=resolved_client,
        install_scope=resolved_scope,
        durability=resolved_durability,
        tool_profile=None if eff_tool_profile is None else eff_tool_profile.strip().lower(),
        read_only=resolved_read_only,
        runbook_vault_path=resolved_runbook_vault,
        force=force,
        reset=reset,
        vault_config_overrides={} if template is None else template.vault_config_values(),
        locale=cli_locale(),
    )
    plan = _apply_cli_setup_preset(
        eff_preset,
        plan,
        durability=eff_durability,
        tool_profile=eff_tool_profile,
        enable_write=eff_enable_write,
        write_path=write_path,
        read_only=eff_read_only,
        runbook_vault=resolved_runbook_vault,
    )
    _confirm_before_writing(plan, assume_yes=assume_yes)

    from datacron.installers.claude_desktop import ClaudeDesktopConfigError  # noqa: PLC0415

    try:
        result = _run_setup_naming_copies(plan)
    except (
        ResetGuardError,
        ResetExecutionError,
        ValueError,
        NotADirectoryError,
        LinkedPathError,
        SystemPolicyError,
        ConfigCopyError,
    ) as exc:
        # A pending batch is refused with the exit code `config set` uses.
        _error(str(exc), exit_code=getattr(exc, "exit_code", 1))
    except OSError as exc:
        _error(t("cli.setup.os_error", detail=exc))
    except ClaudeDesktopConfigError as exc:
        # Raised when datacron-mcp cannot be located for the claude-code snippet,
        # after the vault was already initialized; it used to end in a traceback.
        _error(t("cli.setup.mcp_command_unresolved", detail=exc))

    clients_failed = bool(result.client_errors) or any(
        not outcome.installed for outcome in result.client_installs
    )
    _print_installer_markers(result, wanted=installer_markers)
    _render_setup_result(result, failed=clients_failed)
    protocol_failed = resolved_protocol and _run_setup_protocol(resolved_client, resolved_scope)
    _print_backup_moved(plan.vault_path, plan.memory_vault_path)
    _log_completion("setup", started)
    if protocol_failed or clients_failed:
        raise typer.Exit(code=1)


def _run_setup_naming_copies(plan: SetupPlan) -> SetupResult:
    """Run setup; when it fails, still name the copies of VAULT.yaml it had made."""
    copies: list[Path] = []
    try:
        return asyncio.run(run_setup(replace(plan, on_copy_kept=copies.append)))
    except BaseException:
        for copy in copies:
            _print(t("cli.config.previous_copy", name=copy.name))
        raise


def _run_setup_protocol(client: str, scope: str) -> bool:
    """Install the memory protocol after setup; return whether it failed."""
    outcomes = _install_setup_protocol(client, scope, project_dir=Path.cwd().resolve())
    return _render_protocol_outcomes(outcomes, operation="install")


def _ask_before_creating_vault(vault: Path, *, assume_yes: bool) -> None:
    """Ask before a folder that does not exist, often a mistyped one, becomes a vault."""
    if not assume_yes and not vault.exists():
        _confirm_or_stop(t("cli.setup.create_vault_prompt", path=vault))


def _confirm_before_writing(plan: SetupPlan, *, assume_yes: bool) -> None:
    """Ask what only the whole plan can tell, while nothing is written yet."""
    with cli_support.stopping_on_abort(t("cli.setup.stopped")):
        _announce_switch(plan, assume_yes=assume_yes)
        if assume_yes:
            return
        for kind, folder in folders_to_create(plan):
            # The vault itself was asked about before the other questions.
            if kind == FOLDER_MEMORY:
                _confirm_or_stop(t("cli.setup.create_memory_prompt", path=folder))
            elif kind != FOLDER_VAULT:
                _confirm_or_stop(t("cli.setup.create_folder_prompt", path=folder))


def _confirm_or_stop(question: str) -> None:
    """Ask before writing anything; anything but yes ends the run."""
    if not cli_support.confirm(question, default=False):
        _error(t("cli.setup.stopped"))


def _announce_switch(plan: SetupPlan, *, assume_yes: bool) -> None:
    """Name both folders before the assistants are moved to another vault."""
    left = vaults_being_left(plan)
    if not left:
        return
    named: list[Path] = []
    for entry in left:
        if not any(same_folder(entry.vault, vault) for vault in named):
            named.append(entry.vault)
            _print(t("cli.setup.switch_notice", old=entry.vault, new=plan.vault_path))
    _print_switch_back(left, plan.client)
    if not assume_yes:
        _confirm_or_stop(t("cli.setup.switch_prompt"))


def _print_switch_back(left: Sequence[AssistantEntry], client: str) -> None:
    """Print the commands that give each assistant its folders and write right again.

    One command moves every assistant only when the run does and they all held the
    same settings. A folder that cannot be reached gets no command.
    """
    reachable = [
        entry
        for entry in left
        if entry.vault.is_dir() and (entry.memory is None or entry.memory.is_dir())
    ]
    if not reachable:
        return
    settings = {(e.vault, e.memory, e.runbook, e.can_write, e.write_paths) for e in left}
    together = client == CLIENT_ALL and len(settings) == 1
    printable_commands: list[tuple[AssistantEntry, list[str]]] = []
    for entry in reachable[:1] if together else reachable:
        command = [*_SETUP_COMMAND, "--client", CLIENT_ALL if together else entry.client_id]
        command += ["--scope", INSTALL_SCOPE_USER]
        if entry.can_write:
            command.append("--enable-write")
        options = _vault_options(entry.vault, entry.memory)
        if entry.runbook is not None:
            options.append(("--runbook-vault", entry.runbook))
        lines = cli_support.command_lines(command, options)
        # A folder a terminal cannot show as it is gets no command, so no sentence about one.
        if lines:
            printable_commands.append((entry, lines))
    if not printable_commands:
        return
    _print(t("cli.setup.switch_back"))
    for entry, lines in printable_commands:
        # Setup only prints a snippet for Claude Code alone: running it moves nothing.
        if entry.client_id == CLIENT_CLAUDE_CODE and not together:
            _print(t("cli.setup.switch_back_snippet", old=entry.vault))
        for line in lines:
            _print(line)
        if entry.can_write:
            _print_write_differences(entry)


def _print_write_differences(entry: AssistantEntry) -> None:
    """Say where ``--enable-write`` does not give back the folders ``entry`` could write in.

    It always opens the three default folders, which is more than an entry held
    that wrote in fewer or other folders, and it opens no folder of the person's own.
    """
    defaults = default_write_paths(entry.vault, entry.memory)
    held = [path.resolve() for path in entry.write_paths]
    if not all(any(d.resolve().is_relative_to(h) for h in held) for d in defaults):
        _print(
            t(
                "cli.setup.switch_back_more_rights",
                defaults=", ".join(str(path) for path in defaults),
                held=", ".join(str(path) for path in entry.write_paths),
            )
        )
    custom = [p for p in entry.write_paths if not any(same_folder(p, d) for d in defaults)]
    if custom:
        paths = ", ".join(str(path) for path in custom)
        _print(t("cli.setup.switch_back_write_paths", paths=paths))


def _print_installer_markers(result: SetupResult, *, wanted: bool) -> None:
    """Print the fixed lines the Windows installer reads, only the true ones.

    They come before the summary, so they never push an error out of the lines the
    installer keeps.
    """
    if not wanted:
        return
    facts = (
        (result.no_client_found, MARKER_NO_CLIENTS),
        (result.memory_hidden, MARKER_MEMORY_HIDDEN),
        (result.index_error is not None, MARKER_INDEX_NOT_BUILT),
        (result.entries_written, MARKER_ENTRIES_WRITTEN),
        (result.read_only_kept, MARKER_READ_ONLY_KEPT),
    )
    for true, marker in facts:
        if true:
            _print(marker)


@app.command(name="migrate-memory", help=t("cli.migrate_memory.help"))
def migrate_memory(
    ctx: typer.Context,
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path = typer.Option(..., "--memory-vault", help=MEMORY_VAULT_HELP),
    keep_source: bool = typer.Option(
        True,
        "--keep-source/--cleanup-source",
        help=t("cli.help.keep_source"),
    ),
    client: str = typer.Option(
        CLIENT_ALL,
        "--client",
        help=t("cli.help.migrate_client", choices=", ".join(CLIENT_CHOICES)),
    ),
    scope: str = typer.Option(
        INSTALL_SCOPE_USER,
        "--scope",
        help=t("cli.help.scope_choices", choices=", ".join(INSTALL_SCOPE_CHOICES)),
    ),
    enable_write: bool | None = typer.Option(
        None,
        "--enable-write/--no-write",
        help=t("cli.help.migrate_enable_write"),
    ),
    cleanup_only: bool = typer.Option(
        False,
        "--cleanup-only",
        help=t("cli.help.migrate_cleanup_only"),
    ),
) -> None:
    """Split an existing single vault into a clean Docs Vault and a Memory Vault."""
    from datacron.migration import (  # noqa: PLC0415
        MigrationError,
        client_reconfiguration_failed,
        migrate_vault_to_dual,
    )

    settings = get_settings()
    vault_root = _resolve_vault_root(vault, settings)
    target_memory = _guard_vault_target(memory_vault.expanduser().resolve())
    if cleanup_only:
        explicit = [
            f"--{name.replace('_', '-')}"
            for name in ("keep_source", "client", "scope", "enable_write")
            if _given_on_command_line(ctx, name)
        ]
        if explicit:
            _error(
                t("cli.migrate_memory.cleanup_only_conflict", options=", ".join(explicit)),
                exit_code=_EXIT_USAGE_ERROR,
            )
        _run_migration_cleanup_only(vault_root, target_memory, settings)
        return
    if client not in CLIENT_CHOICES:
        _error(_unknown_client_text(client))
    if scope not in INSTALL_SCOPE_CHOICES:
        _error(_unknown_scope_text(scope))
    # Omitted, the write choice keeps what the client entry for this vault holds: the
    # migration rewrites that entry, and a default of "enable" granted write access to
    # a client that never had it.
    resolved_enable_write = enable_write
    if resolved_enable_write is None:
        current = existing_client_settings(vault_root, client, scope)
        resolved_enable_write = bool(current[0]) if current is not None else False
    # The migration reads the source VAULT.yaml itself and would not name it.
    _load_vault_yaml_or_exit(
        vault_root, settings=settings.model_copy(update={"memory_root": None}), exit_code=1
    )
    started = _log_invocation(
        "migrate_memory",
        vault=str(vault_root),
        memory_vault=str(target_memory),
        keep_source=keep_source,
    )
    try:
        outcome = asyncio.run(
            migrate_vault_to_dual(
                vault_root,
                target_memory,
                keep_source=keep_source,
                client=client,
                install_scope=scope,
                # The engine ignores this value when it keeps each client's own setting.
                enable_write=resolved_enable_write,
                keep_client_write=enable_write is None,
                settings=settings,
                locale=cli_locale(),
            )
        )
    except (yaml.YAMLError, ValidationError) as exc:
        # The migration loads several of them, so none is singled out.
        detail = describe_config_error(exc)
        _error(t("cli.config.not_loadable", path="VAULT.yaml", detail=detail))
    except (MigrationError, NotADirectoryError, OSError, ValueError) as exc:
        _error(str(exc))

    state_label = _migration_source_state(outcome, keep_source=keep_source)
    _print(t("cli.migrate_memory.completed"))
    _print(t("cli.migrate_memory.vault_line", vault=outcome.vault_path))
    _print(t("cli.migrate_memory.memory_line", memory_vault=outcome.memory_vault_path))
    _print(
        t(
            "cli.migrate_memory.copied_line",
            verified=outcome.verified_files,
            memory_files=outcome.copied_memory_files,
            sidecar_files=outcome.copied_sidecar_files,
        )
    )
    _print(
        t(
            "cli.migrate_memory.indexed_line",
            notes=outcome.indexed_notes,
            chunks=outcome.indexed_chunks,
        )
    )
    _print(t("cli.migrate_memory.source_cleaned_line", state=state_label))
    if client == CLIENT_NONE:
        _print(t("cli.migrate_memory.follow_up_clients"))
    else:
        _print(t("cli.migrate_memory.follow_up_restart"))
    if not outcome.source_cleaned and not outcome.cleanup_blocked_by_clients:
        _print(t("cli.migrate_memory.follow_up_source"))
    _log_completion("migrate_memory", started)
    _render_migration_clients(outcome)
    _print_backup_moved(outcome.vault_path, outcome.memory_vault_path)
    cleanup_failed = not keep_source and not outcome.source_cleaned
    if (
        cleanup_failed
        or outcome.cleanup_blocked_by_clients
        or client_reconfiguration_failed(outcome.client_installs, outcome.client_errors)
    ):
        raise typer.Exit(code=1)


def _print_backup_moved(vault: Path, memory_vault: Path | None) -> None:
    """Say that the regular backup still saves the former memory vault; change nothing."""
    line = moved_notice(vault, memory_vault)
    if line is not None:
        _print(line)


def _migration_source_state(outcome: MigrationResult, *, keep_source: bool) -> str:
    """Return the state text of the source: cleaned, kept as asked, or kept despite a request."""
    if outcome.source_cleaned:
        return t("cli.migrate_memory.state_cleaned")
    if keep_source:
        return t("cli.migrate_memory.state_kept")
    # Cleanup was requested but refused (clients, client errors or a blocked move).
    return t("cli.migrate_memory.state_kept_refused")


def _render_migration_clients(outcome: MigrationResult) -> None:
    """Print the client registrations of a migration, then its errors and warnings."""
    if outcome.client_installs:
        _print("")
        _print(t("cli.setup.clients_registered"))
        for install in outcome.client_installs:
            mark = _mark(install.installed)
            detail = "" if install.installed else f" - {install.detail}"
            _print(
                f"  [{mark}] {install.display_name} ({install.scope}): "
                f"{install.config_path}{detail}"
            )
    for err_msg in outcome.client_errors:
        typer.secho(t("cli.common.error_line", detail=err_msg), fg=typer.colors.RED, err=True)
    for warning in outcome.warnings:
        typer.secho(t("cli.common.warning_line", detail=warning), fg=typer.colors.YELLOW, err=True)


def _given_on_command_line(ctx: typer.Context, name: str) -> bool:
    """Tell whether an option was typed, not defaulted.

    Typer may run on its own copy of Click, whose ``ParameterSource`` is a different
    enum class from ``click.core``'s, so the member is compared by name.
    """
    source = ctx.get_parameter_source(name)
    return source is not None and source.name == _PARAMETER_SOURCE_COMMAND_LINE


def _run_migration_cleanup_only(vault_root: Path, memory_root: Path, settings: Settings) -> None:
    """Verify an earlier copy, then remove the source ``.datacron/`` and ``_memory/``."""
    from datacron.migration import MigrationError, migrate_vault_to_dual  # noqa: PLC0415

    started = _log_invocation(
        "migrate_memory.cleanup_only",
        vault=str(vault_root),
        memory_vault=str(memory_root),
    )
    try:
        # A migration engine without the cleanup-only mode rejects the keyword when the
        # coroutine is created, before anything runs.
        pending = migrate_vault_to_dual(  # type: ignore[call-arg,unused-ignore]
            vault_root,
            memory_root,
            cleanup_only=True,
            settings=settings,
            locale=cli_locale(),
        )
    except TypeError:
        _error(t("cli.migrate_memory.cleanup_only_unsupported"))
    try:
        outcome = asyncio.run(pending)
    except (yaml.YAMLError, ValidationError) as exc:
        detail = describe_config_error(exc)
        _error(t("cli.config.not_loadable", path="VAULT.yaml", detail=detail))
    except (MigrationError, NotADirectoryError, OSError, ValueError) as exc:
        _error(str(exc))
    for err_msg in outcome.client_errors:
        typer.secho(t("cli.common.error_line", detail=err_msg), fg=typer.colors.RED, err=True)
    for warning in outcome.warnings:
        typer.secho(t("cli.common.warning_line", detail=warning), fg=typer.colors.YELLOW, err=True)
    if not outcome.source_cleaned:
        _print(
            t(
                "cli.migrate_memory.source_cleaned_line",
                state=t("cli.migrate_memory.state_kept_refused"),
            )
        )
        _log_completion("migrate_memory.cleanup_only", started)
        raise typer.Exit(code=1)
    _print(
        t(
            "cli.migrate_memory.cleanup_only_completed",
            vault=outcome.vault_path,
            memory_vault=outcome.memory_vault_path,
        )
    )
    _log_completion("migrate_memory.cleanup_only", started)


# Installer reset invocation:
# datacron.exe setup --reset --yes --client all --scope user --vault "<vault>"


def _guard_vault_target(vault_root: Path) -> Path:
    """Reject the user profile root as a vault target, regardless of how it was chosen.

    A vault rooted at the profile directory would put every client config, the
    sidecar index, and the write allowlist on top of the user's entire home
    tree. There is no legitimate setup for it, so this fails closed even when
    the path was passed explicitly.
    """
    if vault_root == Path.home().resolve():
        _error(t("cli.setup.profile_root_refused", vault_root=vault_root))
    return vault_root


def _prompt_memory_vault(
    memory_vault: Path | None,
    *,
    vault_root: Path,
    dual_vault: bool,
    assume_yes: bool,
    single_vault: bool = False,
    destructive: bool = False,
) -> Path | None:
    """Resolve an explicit, environment-configured, or interactively prompted memory vault root.

    The environment memory root follows the MCP server's rule: it is adopted unless
    DATACRON_VAULT_ROOT names another vault. ``single_vault`` is an explicit opt-out.
    A memory root inherited while DATACRON_VAULT_ROOT is unset is bound with the warning (or
    the self-contained refusal) an explicit ``--vault`` gets, and ``destructive`` runs
    (``--force``, ``--reset``) refuse it: they would overwrite or delete that memory vault.
    """
    if single_vault:
        if memory_vault is not None or dual_vault:
            _error(t("cli.setup.single_vault_conflict"))
        return None
    if memory_vault is not None:
        return _guard_vault_target(memory_vault.expanduser().resolve())
    settings = get_settings()
    env_memory = _settings_for_cli_vault(settings, vault_root, explicit_vault=True).memory_root
    if env_memory is not None:
        if destructive and settings.vault_root is None:
            _error(
                t("cli.error.setup_force_with_unbound_env_memory", memory_root=env_memory),
                exit_code=_EXIT_USAGE_ERROR,
            )
        return _guard_vault_target(env_memory.expanduser().resolve())
    if not dual_vault or assume_yes:
        return None
    _explain(_SetupPrompt.MEMORY_VAULT)
    while True:
        answer = typer.prompt(t("cli.setup.memory_vault_prompt"), default="").strip()
        if not answer:
            return None
        chosen = Path(answer).expanduser().resolve()
        if _accepted_folder(chosen):
            return chosen


def _accepted_folder(folder: Path) -> bool:
    """Say why a typed folder cannot be a vault, so that the question is asked again."""
    if folder == Path.home().resolve():
        _print(t("cli.setup.folder_is_profile", path=folder))
    elif folder.is_file():
        _print(t("cli.setup.folder_is_file", path=folder))
    else:
        return True
    return False


def _prompt_runbook_vault(runbook_vault: Path | None, *, assume_yes: bool) -> Path | None:
    """Resolve an explicit or interactively chosen runbook folder; ``None`` keeps the default.

    The folder is optional. Left empty, the client entry keeps what it holds, and
    without any the server files runbooks in ``_runbooks`` beside ``_memory``.
    """
    if runbook_vault is not None:
        return runbook_vault.expanduser().resolve()
    if assume_yes:
        return None
    _explain(_SetupPrompt.RUNBOOK_VAULT)
    answer = typer.prompt(t("cli.setup.runbook_vault_prompt"), default="").strip()
    return Path(answer).expanduser().resolve() if answer else None


def _prompt_vault(vault: Path | None, assume_yes: bool) -> Path:
    """Resolve the setup vault root without ever adopting a directory silently.

    Non-interactive runs (``--yes``) require an explicit source: the ``--vault``
    flag, ``DATACRON_VAULT_ROOT``, or an existing ``.datacron/VAULT.yaml`` in
    the current directory. A bare cwd/home fallback is never accepted.
    """
    if vault is not None:
        return _guard_vault_target(vault.expanduser().resolve())
    if assume_yes:
        settings = get_settings()
        if settings.vault_root is not None:
            return _guard_vault_target(settings.vault_root.expanduser().resolve())
        cwd = Path.cwd().resolve()
        if sidecar_vault_config(cwd, memory_root=settings.memory_root).exists():
            return _guard_vault_target(cwd)
        _error(t("cli.setup.vault_required_non_interactive"))
    proposed = Path.cwd()
    explanations = list(_SETUP_PROMPT_EXPLANATIONS[_SetupPrompt.VAULT])
    # A new terminal opens in the user folder, which cannot be a vault itself.
    if proposed.resolve() == Path.home().resolve():
        proposed = cli_support.documents_folder() / _PROPOSED_VAULT_FOLDER
        explanations[1] = "cli.setup.vault_explain_2_profile"
    for key in explanations:
        _print(f"  {t(key)}")
    while True:
        answer = typer.prompt(t("cli.setup.vault_prompt"), default=str(proposed))
        chosen = Path(answer).expanduser().resolve()
        if _accepted_folder(chosen):
            return chosen


def _prompt_client(client: str | None, assume_yes: bool) -> str:
    if client is not None:
        if client not in CLIENT_CHOICES:
            _error(_unknown_client_text(client))
        return client
    if assume_yes:
        return CLIENT_ALL
    _explain(_SetupPrompt.CLIENT)
    answer: str = typer.prompt(
        t("cli.setup.client_prompt"),
        default=CLIENT_ALL,
        type=click.Choice(list(CLIENT_CHOICES)),
    )
    return answer


def _prompt_scope(scope: str | None, client: str, assume_yes: bool) -> str:
    if scope is not None:
        if scope not in INSTALL_SCOPE_CHOICES:
            _error(_unknown_scope_text(scope))
        return scope
    if client != CLIENT_ALL or assume_yes:
        return INSTALL_SCOPE_BOTH
    _explain(_SetupPrompt.SCOPE)
    answer: str = typer.prompt(
        t("cli.setup.scope_prompt"),
        default=INSTALL_SCOPE_BOTH,
        type=click.Choice(list(INSTALL_SCOPE_CHOICES)),
    )
    return answer


def _prompt_durability(
    durability: str | None,
    assume_yes: bool,
    *,
    current_durability: str | None = None,
    entries_differ: bool = False,
) -> str | None:
    """Resolve the durability choice; ``None`` keeps what each client entry holds.

    When the existing entries hold different modes, Enter keeps each entry as it
    is; a mode typed explicitly applies to all of them.
    """
    if durability is not None:
        return durability
    if assume_yes:
        return None
    _explain(_SetupPrompt.DURABILITY)
    if entries_differ:
        chosen: str = typer.prompt(
            t("cli.setup.durability_prompt_differ", keep=_DURABILITY_KEEP),
            default=_DURABILITY_KEEP,
            type=click.Choice([*sorted(VALID_DURABILITY_MODES), _DURABILITY_KEEP]),
        )
        return None if chosen == _DURABILITY_KEEP else chosen
    default_choice = (
        current_durability
        if current_durability in VALID_DURABILITY_MODES
        else DEFAULT_DURABILITY_MODE
    )
    answer: str = typer.prompt(
        t("cli.setup.durability_prompt"),
        default=default_choice,
        type=click.Choice(sorted(VALID_DURABILITY_MODES)),
    )
    return answer


def _prompt_held_durability(
    durability: str | None,
    assume_yes: bool,
    *,
    vault_root: Path,
    client: str,
    scope: str,
) -> str | None:
    """Ask for the durability, offering what the client entries of this vault hold."""
    held = (
        existing_client_durabilities(vault_root, client, scope)
        if not assume_yes and durability is None
        else frozenset[str]()
    )
    return _prompt_durability(
        durability,
        assume_yes,
        current_durability=next(iter(held)) if len(held) == 1 else None,
        entries_differ=len(held) > 1,
    )


def _prompt_write(
    enable_write: bool | None,
    write_path: Path | None,
    vault_root: Path,
    assume_yes: bool,
    *,
    current_write: bool | None = None,
    memory_root: Path | None = None,
) -> tuple[bool | None, list[Path]]:
    """Resolve the write choice: ``None`` keeps what the client config holds.

    ``current_write`` is the setting an existing entry holds for this vault, or
    ``None`` without one; it is the prompt default, and answering it keeps the
    entry as it is, write paths included.
    """
    if write_path is not None:
        if enable_write is False:
            _error(t("cli.setup.write_path_no_write"))
        return True, [write_path.expanduser().resolve()]
    if enable_write is not None:
        if not enable_write:
            return False, []
        return True, _prompt_write_paths(vault_root, assume_yes, memory_root=memory_root)
    if assume_yes:
        return None, []
    _explain(_SetupPrompt.WRITE)
    _explain_current(current_write)
    answer = cli_support.confirm(
        t("cli.setup.write_prompt"),
        default=bool(current_write),
    )
    decision = _kept_or_answer(answer, current_write)
    if not decision:
        return decision, []
    return True, _prompt_write_paths(vault_root, assume_yes, memory_root=memory_root)


def _kept_or_answer(answer: bool, current: bool | None) -> bool | None:
    """Return ``None`` (keep) when the answer repeats an existing setting."""
    if current is not None and answer == current:
        return None
    return answer


def _prompt_write_paths(
    vault_root: Path,
    assume_yes: bool,
    *,
    memory_root: Path | None = None,
) -> list[Path]:
    default_paths = default_write_paths(vault_root, memory_root)
    if assume_yes:
        return []
    default_value = os.pathsep.join(str(path) for path in default_paths)
    _explain(
        _SetupPrompt.WRITE_PATHS,
        default_paths=", ".join(DEFAULT_WRITE_SUBFOLDERS),
    )
    answer = typer.prompt(
        t("cli.setup.write_paths_prompt", separator=repr(os.pathsep)),
        default=default_value,
    )
    paths = [part.strip() for part in answer.split(os.pathsep) if part.strip()]
    if not paths:
        _error(t("cli.setup.write_paths_required"))
    return [Path(path).expanduser().resolve() for path in paths]


def _prompt_machine_wide_write(
    requested: bool,
    enable_write: bool | None,
    write_paths: list[Path],
    assume_yes: bool,
) -> tuple[bool, bool]:
    """Collect the explicit user-environment opt-in and replacement choice."""
    if not enable_write:
        if requested:
            _error(t("cli.setup.machine_wide_requires_write"))
        return False, False
    if not requested:
        if assume_yes:
            return False, False
        _explain(_SetupPrompt.MACHINE_WIDE_WRITE)
        requested = cli_support.confirm(
            t("cli.setup.machine_wide_prompt"),
            default=False,
        )
    if not requested:
        return False, False

    current = get_user_write_env()
    requested_value = os.pathsep.join(str(path) for path in write_paths)
    replace = False
    if current is not None:
        _print(t("cli.setup.current_user_allowlist", value=current))
        if current != requested_value:
            if assume_yes:
                _print(t("cli.setup.user_allowlist_differs"))
            else:
                _explain(_SetupPrompt.REPLACE_WRITE_ENV)
                replace = cli_support.confirm(
                    t("cli.setup.replace_allowlist_prompt"),
                    default=False,
                )
    return True, replace


def _render_machine_write_env(result: SetupResult) -> None:
    """Render the user-environment outcome without obscuring setup's main summary."""
    env_result = result.machine_write_env
    if env_result is None:
        return
    value = env_result.effective_value
    if env_result.action == "preserved":
        _print(t("cli.setup.user_env_kept", value=value))
        if env_result.export_command is not None:
            _print(t("cli.setup.user_env_add_line"))
            _print(env_result.export_command)
    elif env_result.action == "unchanged":
        _print(t("cli.setup.user_env_already_set", value=value))
    elif env_result.action == "manual-export":
        _print(t("cli.setup.user_env_add_line"))
        _print(env_result.export_command or "")
    elif env_result.action == "created":
        _print(t("cli.setup.user_env_created", value=value))
    else:
        # The remaining action of the closed set: "replaced".
        _print(t("cli.setup.user_env_replaced", value=value))


def _unapplied_suffix(result: SetupResult) -> str:
    """Mark the settings a run chose and then had nowhere to put.

    Write paths, read-only and durability reach the server through a client's env
    block. With no client config written, `datacron setup --client none` chose
    them and discarded them, while reporting them as configured: the operator left
    believing a writable vault was set up, and the first write was refused with
    nothing connecting the two.
    """
    applied = (
        result.client_config_path is not None
        or result.stdio_config is not None
        or any(outcome.installed for outcome in result.client_installs)
    )
    return "" if applied else t("cli.setup.unapplied_suffix")


def _render_tool_profile(result: SetupResult, suffix: str) -> None:
    """Report the tool profile and runbook vault the written configs hold, preserved ones too."""
    if result.tool_profile is not None:
        _print(t("cli.setup.summary_tools", profile=result.tool_profile, suffix=suffix))
    if result.runbook_vault_path is not None:
        _print(t("cli.setup.summary_runbooks", path=result.runbook_vault_path, suffix=suffix))


def _render_unapplied_action(result: SetupResult, suffix: str) -> None:
    """Say what to do when the run had nowhere to put the settings it chose."""
    if not suffix or not (result.write_paths or result.read_only):
        return
    _print(t("cli.setup.summary_unapplied_action"))


def _render_setup_problems(result: SetupResult) -> None:
    """Print client configurations that failed, then non-fatal warnings."""
    for client_error in result.client_errors:
        typer.secho(t("cli.common.error_line", detail=client_error), fg=typer.colors.RED, err=True)
    for warning in result.warnings:
        typer.secho(t("cli.common.warning_line", detail=warning), fg=typer.colors.YELLOW, err=True)


def _render_created_folders(result: SetupResult) -> None:
    """Name every folder the person chose and the run created."""
    if result.created_vault is not None:
        _print(t("cli.setup.created_vault", path=result.created_vault))
    if result.created_memory_vault is not None:
        _print(t("cli.setup.created_memory", path=result.created_memory_vault))
    for folder in result.created_folders:
        _print(t("cli.setup.created_folder", path=folder))


def _render_setup_index(result: SetupResult) -> None:
    """Say what the index step did."""
    if result.indexed_notes is not None:
        _print(t("cli.setup.summary_indexed", count=result.indexed_notes))
        # A first setup that finds nothing: the installer creates the folder itself,
        # so "created" above cannot be the only sign of a wrong one.
        if result.indexed_notes == 0 and result.bootstrap.created and result.created_vault is None:
            typer.secho(
                t("cli.setup.no_note_found", path=result.bootstrap.vault_path),
                fg=typer.colors.YELLOW,
            )
    elif result.index_error is not None:
        _print(t("cli.setup.summary_index_deferred", error=result.index_error))
        action = "summary_index_damaged" if result.index_damaged else "summary_index_action"
        _print(t(f"cli.setup.{action}"))
        _print_command(
            _REINDEX_COMMAND if result.index_damaged else _INDEX_COMMAND,
            _vault_options(result.bootstrap.vault_path, result.memory_vault_path),
        )
    else:
        _print(t("cli.setup.summary_index_skipped"))


def _render_setup_closing(result: SetupResult, *, failed: bool) -> None:
    """Print the problems, then what to do next."""
    if result.installer_record_moved is not None:
        vault_moved = result.installer_record_moved == MOVED_VAULT
        key = "shortcuts_note" if vault_moved else "shortcuts_note_memory"
        _print(t(f"cli.setup.{key}"))
    _render_setup_problems(result)
    if result.machine_write_env is not None:
        _print(t("cli.setup.restart_clients"))
    _print(t("cli.setup.verify_hint"))
    # On a failure the last lines are the errors, which the installer shows.
    if not failed:
        _print_command(
            _STATUS_COMMAND,
            _vault_options(result.bootstrap.vault_path, result.memory_vault_path),
        )


def _render_setup_result(result: SetupResult, *, failed: bool = False) -> None:
    _print("")
    _print(t("cli.setup.finished_errors") if failed else t("cli.setup.finished"))
    _print(t("cli.setup.summary_vault", path=result.bootstrap.vault_path))
    if result.memory_vault_path is not None:
        _print(t("cli.setup.summary_memory", path=result.memory_vault_path))
    _render_created_folders(result)
    if result.reset_result is not None:
        config_status = (
            t("cli.setup.reset_config_removed")
            if result.reset_result.config_removed
            else t("cli.setup.reset_config_absent")
        )
        index_status = (
            t("cli.setup.reset_index_removed")
            if result.reset_result.index_removed
            else t("cli.setup.reset_index_absent")
        )
        _print(t("cli.setup.summary_reset", config=config_status, index=index_status))
        if result.reset_result.previous_copy is not None:
            _print(t("cli.config.previous_copy", name=result.reset_result.previous_copy.name))
    if result.previous_copy is not None:
        name = Path(result.previous_copy).name
        _print(t("cli.config.previous_copy_comments", name=name))
    if result.bootstrap.previous_copy is not None:
        _print(t("cli.config.previous_copy", name=result.bootstrap.previous_copy.name))
    _render_setup_index(result)
    suffix = _unapplied_suffix(result)
    if result.write_paths:
        _print(
            t(
                "cli.setup.summary_writing_enabled",
                paths=os.pathsep.join(str(path) for path in result.write_paths),
                suffix=suffix,
            )
        )
    else:
        _print(t("cli.setup.summary_writing_disabled"))
    _render_machine_write_env(result)
    durability_value = (
        t("cli.setup.summary_durability_mixed")
        if result.durability == DURABILITY_MIXED
        else result.durability
    )
    _print(t("cli.setup.summary_durability", value=durability_value, suffix=suffix))
    _render_tool_profile(result, suffix)
    _print(t("cli.setup.summary_read_only", state=_yes_no(bool(result.read_only)), suffix=suffix))
    _render_unapplied_action(result, suffix)
    if result.client_config_path is not None:
        _print(t("cli.setup.summary_client", path=result.client_config_path))
        _print(t("cli.setup.restart_desktop"))
    if result.stdio_config is not None:
        _print("")
        _print(t("cli.setup.stdio_intro"))
        _print(result.stdio_config)
    if result.client_installs:
        _print("")
        _print(t("cli.setup.clients_registered"))
        for outcome in result.client_installs:
            mark = _mark(outcome.installed)
            detail = "" if outcome.installed else f" - {outcome.detail}"
            _print(
                f"  [{mark}] {outcome.display_name} ({outcome.scope}): "
                f"{outcome.config_path}{detail}"
            )
    _render_setup_closing(result, failed=failed)


def _list_unregistration(targets: Sequence[ClientTarget], *, one_client_hint: bool) -> int:
    """Name the files that hold a Datacron entry, or cannot be read; return how many."""
    lines: list[str] = []
    for target in targets:
        key = "cli.unregister.listing_item"
        try:
            if read_datacron_env(target) is None:
                continue
        except (MCPClientError, OSError, ValueError, RuntimeError) as exc:
            _LOGGER.warning("cli.unregister could not read %s: %s", target.config_path, exc)
            key = "cli.unregister.listing_unreadable"
        lines.append(
            t(
                key,
                client=target.display_name,
                name=target.client_id,
                scope=target.scope,
                path=target.config_path,
            )
        )
    if not lines:
        return 0
    _print(t("cli.unregister.listing"))
    for line in lines:
        _print(line)
    _print(t("cli.unregister.notes_untouched"))
    if one_client_hint:
        _print(t("cli.unregister.one_client"))
    return len(lines)


@app.command(help=t("cli.unregister.help"))
def unregister(
    client: str | None = typer.Option(
        CLIENT_ALL,
        "--client",
        help=t("cli.unregister.client_help"),
    ),
    scope: str | None = typer.Option(
        INSTALL_SCOPE_BOTH,
        "--scope",
        help=t("cli.unregister.scope_help", choices=", ".join(INSTALL_SCOPE_CHOICES)),
    ),
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    assume_yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help=t("cli.unregister.yes_help"),
    ),
) -> None:
    """Remove Datacron's MCP entry from existing client configs."""
    resolved_client = client or CLIENT_ALL
    resolved_scope = scope or INSTALL_SCOPE_BOTH
    started = _log_invocation(
        "unregister",
        client=resolved_client,
        scope=resolved_scope,
        assume_yes=assume_yes,
    )

    if resolved_client != CLIENT_ALL and resolved_client not in ALL_CLIENT_IDS:
        _error(
            t(
                "cli.unregister.unknown_client",
                client=repr(resolved_client),
                choices=list(ALL_CLIENT_IDS),
            )
        )
    if resolved_scope not in INSTALL_SCOPE_CHOICES:
        _error(_unknown_scope_text(resolved_scope))

    scopes = _scopes_for(resolved_scope)
    project_dir: Path | None = None
    if SCOPE_PROJECT in scopes:
        only = [] if resolved_client == CLIENT_ALL else ["--client", resolved_client]
        command = " ".join([*_UNREGISTER_COMMAND, *only, "--scope", "user"])
        project_dir = _resolve_vault_root(
            vault,
            get_settings(),
            hint=[
                t("cli.unregister.user_scope_hint"),
                f"    {command}",
            ],
        )

    include = None if resolved_client == CLIENT_ALL else (resolved_client,)
    targets = discover_unregistration_targets(
        scopes=scopes,
        project_dir=project_dir,
        include=include,
    )
    if not targets:
        _print(t("cli.unregister.nothing"))
        _log_completion("unregister", started)
        return

    confirmed = assume_yes
    if not assume_yes:
        holding = _list_unregistration(targets, one_client_hint=resolved_client == CLIENT_ALL)
        if not holding:
            _print(t("cli.unregister.no_entry"))
            _log_completion("unregister", started)
            return
        with cli_support.stopping_on_abort(t("cli.setup.stopped")):
            confirmed = cli_support.confirm(
                t("cli.unregister.confirm", count=holding), default=False
            )
    if not confirmed:
        _print(t("cli.unregister.aborted"))
        _log_completion("unregister", started)
        return

    outcomes = _with_cli_locale(unregister_targets)(targets)
    _print(t("cli.unregister.header"))
    for outcome in outcomes:
        mark = _mark(outcome.successful)
        state = (
            t("cli.unregister.state_removed")
            if outcome.changed
            else t("cli.unregister.state_already")
            if outcome.successful
            else outcome.detail
        )
        message = (
            f"  [{mark}] {outcome.display_name} ({outcome.scope}): {outcome.config_path} - {state}"
        )
        if outcome.successful:
            _print(message)
        else:
            typer.secho(message, fg=typer.colors.YELLOW, err=True)

    failed = any(not outcome.successful for outcome in outcomes)
    _log_completion("unregister", started)
    if failed:
        raise typer.Exit(code=1)


# The Windows uninstaller will invoke this before deleting datacron.exe:
# datacron.exe unregister --yes --client all --scope both --vault "<vault>"


# ---------------------------------------------------------------------------
# `datacron protocol ...`
# ---------------------------------------------------------------------------


@protocol_app.command("status", help=t("cli.protocol.status_help"))
def protocol_status_command(
    client: str = typer.Option(PROTOCOL_ALL, "--client", help=t("cli.protocol.status_client_help")),
    scope: str = typer.Option(SCOPE_USER, "--scope", help=t("cli.protocol.status_scope_help")),
    project: Path | None = typer.Option(
        None, "--project", help=t("cli.protocol.status_project_help")
    ),
) -> None:
    """Inspect protocol distribution as JSON without modifying client files."""

    try:
        result = protocol_status(
            client,
            scope=scope,
            project_dir=(project or Path.cwd()) if scope == SCOPE_PROJECT else None,
        )
    except ValueError as exc:
        _error(str(exc))
    typer.echo(json.dumps(result, indent=2))


def _with_cli_locale(writer: _ProtocolWriterT) -> _ProtocolWriterT:
    """Bind the CLI locale to ``writer``; the default locale keeps the plain call."""
    locale = cli_locale()
    if locale == DEFAULT_LOCALE:
        return writer
    return cast("_ProtocolWriterT", functools.partial(writer, locale=locale))


@protocol_app.command("install", help=t("cli.protocol.install_help"))
def protocol_install(
    client: str = typer.Option(
        PROTOCOL_ALL,
        "--client",
        help=(t("cli.protocol.install_client_help", ids=", ".join(PROTOCOL_CLIENT_IDS))),
    ),
    scope: str = typer.Option(
        SCOPE_USER,
        "--scope",
        help=t("cli.protocol.scope_help", choices=", ".join(INSTALL_SCOPE_CHOICES)),
    ),
    project: Path | None = typer.Option(
        None,
        "--project",
        help=t("cli.protocol.project_help"),
    ),
) -> None:
    """Install or refresh the marked Datacron memory protocol block."""
    started = _log_invocation("protocol.install", client=client, scope=scope, project=project)
    try:
        scopes, project_dir = _resolve_protocol_scopes(scope, project)
        outcomes: list[ProtocolInstallOutcome] = []
        for concrete_scope in scopes:
            outcomes.extend(
                _with_cli_locale(install_memory_protocol)(
                    client,
                    project_dir=project_dir if concrete_scope == SCOPE_PROJECT else None,
                    scope=concrete_scope,
                )
            )
    except ValueError as exc:
        _error(str(exc))
    failed = _render_protocol_outcomes(outcomes, operation="install")
    _log_completion("protocol.install", started)
    if failed:
        raise typer.Exit(code=1)


@protocol_app.command("uninstall", help=t("cli.protocol.uninstall_help"))
def protocol_uninstall(
    client: str = typer.Option(
        PROTOCOL_ALL,
        "--client",
        help=(t("cli.protocol.uninstall_client_help", ids=", ".join(PROTOCOL_CLIENT_IDS))),
    ),
    scope: str = typer.Option(
        SCOPE_USER,
        "--scope",
        help=t("cli.protocol.scope_help", choices=", ".join(INSTALL_SCOPE_CHOICES)),
    ),
    project: Path | None = typer.Option(
        None,
        "--project",
        help=t("cli.protocol.project_help"),
    ),
) -> None:
    """Remove only the marked Datacron memory protocol block."""
    started = _log_invocation("protocol.uninstall", client=client, scope=scope, project=project)
    try:
        scopes, project_dir = _resolve_protocol_scopes(scope, project)
        outcomes: list[ProtocolInstallOutcome] = []
        for concrete_scope in scopes:
            outcomes.extend(
                _with_cli_locale(uninstall_memory_protocol)(
                    client,
                    project_dir=project_dir if concrete_scope == SCOPE_PROJECT else None,
                    scope=concrete_scope,
                )
            )
    except ValueError as exc:
        _error(str(exc))
    failed = _render_protocol_outcomes(outcomes, operation="uninstall")
    _log_completion("protocol.uninstall", started)
    if failed:
        raise typer.Exit(code=1)


def _resolve_protocol_scopes(
    scope: str,
    project: Path | None,
) -> tuple[tuple[str, ...], Path | None]:
    """Validate a CLI scope selector and resolve its optional code-project root."""
    if scope not in INSTALL_SCOPE_CHOICES:
        raise ValueError(
            t(
                "cli.protocol.unknown_scope",
                scope=repr(scope),
                choices=list(INSTALL_SCOPE_CHOICES),
            )
        )
    scopes = _scopes_for(scope)
    project_dir = None
    if SCOPE_PROJECT in scopes:
        project_dir = (project or Path.cwd()).expanduser().resolve()
        if project_dir == Path.home().expanduser().resolve():
            # --project defaults to the working directory and nothing requires it
            # to be a project, so running this from the home directory writes a
            # project rule to the exact path a user-scope rule uses. Cursor then
            # has one file playing both parts, and the next user-scope install
            # treats it as a leftover to strip.
            _print(t("cli.protocol.home_scope_warning"))
    return scopes, project_dir


def _install_setup_protocol(
    client: str,
    install_scope: str,
    *,
    project_dir: Path,
) -> list[ProtocolInstallOutcome]:
    """Install opted-in setup protocol targets without conflating project and vault roots."""
    outcomes: list[ProtocolInstallOutcome] = []
    for concrete_scope in _scopes_for(install_scope):
        if concrete_scope == SCOPE_USER or client == CLIENT_ALL:
            protocol_client = PROTOCOL_ALL
        elif client in PROTOCOL_CLIENT_IDS:
            protocol_client = client
        else:
            continue
        outcomes.extend(
            _with_cli_locale(install_memory_protocol)(
                protocol_client,
                project_dir=project_dir if concrete_scope == SCOPE_PROJECT else None,
                scope=concrete_scope,
            )
        )
    return outcomes


_PROTOCOL_DETAIL_KEYS: Final[dict[str, str]] = {
    DETAIL_INSTALLED: "cli.protocol.detail_installed",
    DETAIL_ALREADY_INSTALLED: "cli.protocol.detail_already_installed",
    DETAIL_REMOVED: "cli.protocol.detail_removed",
    DETAIL_ALREADY_ABSENT: "cli.protocol.detail_already_absent",
    DETAIL_FOREIGN_FILE_UNCHANGED: "cli.protocol.detail_foreign_file",
    DETAIL_NO_USER_TARGET: "cli.protocol.detail_no_user_target",
    DETAIL_OBSOLETE_BLOCK_REMOVED: "cli.protocol.detail_obsolete_block_removed",
    DETAIL_MANUAL_SETUP_REQUIRED: "cli.protocol.detail_manual_setup_required",
}


def _protocol_detail_text(detail: str) -> str:
    """Render a fixed installer detail in the CLI locale; pass any other text through.

    The installer names its fixed details as English constants and builds the Claude
    Desktop and Cursor manual notes from its own catalog. Anything else (an exception
    message) is not ours to translate and is returned unchanged.
    """
    key = _PROTOCOL_DETAIL_KEYS.get(detail)
    if key is not None:
        return t(key)
    if detail.startswith(DETAIL_NO_PROJECT_TARGET_PREFIX):
        client_id = detail[len(DETAIL_NO_PROJECT_TARGET_PREFIX) :]
        return t("cli.protocol.detail_no_project_target", client_id=client_id)
    if detail == claude_desktop_manual_install():
        return claude_desktop_manual_install(cli_locale())
    if detail == claude_desktop_manual_uninstall():
        return claude_desktop_manual_uninstall(cli_locale())
    return detail


def _print_protocol_manual_instructions(outcome: ProtocolInstallOutcome) -> None:
    if not outcome.manual_instructions:
        return
    manual = (
        cursor_manual_instructions(cli_locale())
        if outcome.manual_instructions == cursor_manual_instructions()
        else outcome.manual_instructions
    )
    for line in manual.splitlines():
        _print(f"         {line}" if line else "")


def _render_protocol_outcomes(
    outcomes: list[ProtocolInstallOutcome],
    *,
    operation: str,
) -> bool:
    """Render protocol instruction outcomes and return whether any failed."""
    if not outcomes:
        if operation == "install":
            _print(t("cli.protocol.none_install"))
        else:
            _print(t("cli.protocol.none_uninstall"))
        return False

    _print(t("cli.protocol.header"))
    for outcome in outcomes:
        if outcome.skipped:
            target = f"{outcome.instruction_path} - " if outcome.instruction_path else ""
            _print(
                f"  [skip] {outcome.display_name}: {target}{_protocol_detail_text(outcome.detail)}"
            )
            _print_protocol_manual_instructions(outcome)
            continue
        mark = _mark(outcome.successful)
        path = outcome.instruction_path or t("cli.common.not_applicable")
        message = (
            f"  [{mark}] {outcome.display_name}: {path} - {_protocol_detail_text(outcome.detail)}"
        )
        if outcome.successful:
            _print(message)
        else:
            typer.secho(message, fg=typer.colors.YELLOW, err=True)
            _print_protocol_manual_instructions(outcome)
    return any(not outcome.successful for outcome in outcomes)


# ---------------------------------------------------------------------------
# `datacron mcp ...`
# ---------------------------------------------------------------------------


@mcp_app.command("serve", help=t("cli.mcp.serve_help"))
def mcp_serve(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
) -> None:
    """Run the MCPServer stdio server.

    Reads MCP JSON-RPC messages from stdin and replies on stdout. The
    server exposes the registered read, write, and operational tools plus
    the three vault resources. Logs go to the configured FileLogger;
    stdout is reserved for the MCP framing protocol.
    """
    # The server keeps its own write-path policy, so an empty list is not defaulted here.
    vault_root, settings = _bind_cli_vault(vault, None, default_empty_write_paths=False)
    if not vault_root.is_dir():
        typer.echo(f"Vault not found: {vault_root}", err=True)
        raise typer.Exit(code=1)
    # Before the protocol starts: one sentence on stderr, nothing on stdout.
    _load_vault_yaml_or_exit(vault_root, settings=settings)
    _LOGGER.info("cli.mcp_serve starting (vault=%s)", vault_root)
    try:
        _run_stdio_or_refuse_index(vault_root, settings)
    except RootTopologyError as exc:
        _LOGGER.error("cli.mcp_serve refused overlapping roots: %s", exc)
        _error(t("cli.config.invalid", detail=str(exc)))
    except FileNotFoundError as exc:
        _LOGGER.error("cli.mcp_serve vault unavailable: %s", exc)
        typer.echo(f"Vault not found: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    except KeyboardInterrupt:
        _LOGGER.info("cli.mcp_serve received KeyboardInterrupt; exiting cleanly")


@mcp_app.command("install", help=t("cli.mcp.install_help"))
def mcp_install(
    client: str = typer.Option(
        ...,
        "--client",
        help=t("cli.mcp.install_client_help"),
    ),
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    config_path: Path | None = typer.Option(
        None,
        "--config-path",
        help=t("cli.mcp.install_config_path_help"),
    ),
) -> None:
    """Write the Datacron MCP server entry into a target client's config."""
    settings = enforce_system_policy(get_settings())
    _, active_policy = load_system_policy()
    # Before the vault is looked for: the advice given then is about Claude Desktop.
    if client != "claude-desktop":
        _error(t("cli.mcp.unknown_client", client=repr(client)))
    vault_root = _resolve_vault_root(vault, settings)

    from datacron.installers.claude_desktop import (  # noqa: PLC0415
        ClaudeDesktopConfigError,
        config_path_for_platform,
        datacron_env_in_config,
        install_claude_desktop_config,
    )
    from datacron.installers.env_merge import (  # noqa: PLC0415
        ENV_DURABILITY,
        ENV_READ_ONLY,
        ENV_TOOL_PROFILE,
        ENV_WRITE_PATHS,
        split_env_paths,
    )

    extra_env: dict[str, str] = {}
    removed_env: list[str] = []
    if settings.read_only or (active_policy is not None and active_policy.force_read_only):
        extra_env[ENV_READ_ONLY] = "true"
        removed_env.append(ENV_WRITE_PATHS)
    if active_policy is not None and active_policy.require_strict_durability:
        extra_env[ENV_DURABILITY] = "strict"
    existing_env: dict[str, str] = {}
    try:
        probe_path = (config_path or config_path_for_platform()).expanduser()
        existing_env = datacron_env_in_config(probe_path)
    except (ClaudeDesktopConfigError, OSError, ValueError):
        existing_env = {}
    if active_policy is not None and active_policy.allowed_tool_profiles:
        selected_profile = resolve_policy_tool_profile(
            active_policy.allowed_tool_profiles,
            held=existing_env.get(ENV_TOOL_PROFILE),
        )
        if selected_profile is not None:
            extra_env[ENV_TOOL_PROFILE] = selected_profile
    if (
        active_policy is not None
        and active_policy.allowed_write_roots
        and ENV_WRITE_PATHS not in removed_env
        and ENV_WRITE_PATHS in existing_env
    ):
        allowed_written = [
            part
            for part in split_env_paths(existing_env[ENV_WRITE_PATHS])
            if Path(part).expanduser().is_absolute()
            and any(
                is_surely_within(resolve_or_keep_spelling(Path(part).expanduser()), root)
                for root in active_policy.allowed_write_roots
            )
        ]
        if allowed_written:
            extra_env[ENV_WRITE_PATHS] = os.pathsep.join(allowed_written)
        else:
            removed_env.append(ENV_WRITE_PATHS)

    try:
        target = _with_cli_locale(install_claude_desktop_config)(
            vault_root,
            config_path=config_path,
            extra_env=extra_env or None,
            removed_env=removed_env,
        )
    except ClaudeDesktopConfigError as exc:
        _error(t("cli.mcp.install_failed", detail=exc))

    _print(t("cli.mcp.wrote_entry", target=target))
    _print(t("cli.setup.restart_desktop"))
    _LOGGER.info(
        "cli.mcp_install completed (client=%s vault=%s config=%s)",
        client,
        vault_root,
        target,
    )


@app.command("graph-health", help=t("cli.graph_health.help"))
def graph_health_cmd(
    vault_arg: Path | None = typer.Argument(
        None,
        help=VAULT_ROOT_HELP,
    ),
    vault_opt: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
    hub_limit: int = typer.Option(
        10,
        "--hub-limit",
        min=1,
        max=100,
        help=t("cli.graph_health.top_help"),
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help=t("cli.help.json_output"),
    ),
) -> None:
    """Analyze wikilink integrity, orphan notes, hub notes, and cross-vault links."""
    from datacron.graph_health import analyze_vault_graph  # noqa: PLC0415

    vault_root, settings = _bind_cli_vault(vault_opt or vault_arg, memory_vault)
    say = _machine_text if as_json else t
    _load_vault_yaml_or_exit(vault_root, settings=settings, say=say)
    try:
        report = asyncio.run(
            analyze_vault_graph(vault_root, settings=settings, hub_limit=hub_limit)
        )
    except (yaml.YAMLError, ValidationError) as exc:
        # The analysis reads VAULT.yaml again, and it may have changed in between.
        _error(
            say("cli.config.not_loadable", path="VAULT.yaml", detail=describe_config_error(exc)),
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )
    except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
        _error(str(exc))

    if as_json:
        _print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
        return

    _print(
        t(
            "cli.graph_health.summary",
            total_notes=report.total_notes,
            total_links=report.total_links,
            resolved_links=report.resolved_links,
            broken_links=report.broken_link_count,
            orphan_notes=report.orphan_note_count,
            cross_vault_links=report.cross_vault_link_count,
        )
    )
    if report.unreadable_note_count:
        plural = "one" if report.unreadable_note_count == 1 else "other"
        _print(t(f"cli.graph_health.unreadable_{plural}", count=report.unreadable_note_count))
    if report.identity_error is not None:
        _print(t("cli.index.identity_damaged", detail=report.identity_error))
    for broken in report.broken_links:
        _print(
            t(
                "cli.graph_health.broken_item",
                source_rel_path=broken.source_rel_path,
                target_alias=broken.target_alias,
            )
        )
    for orphan in report.orphan_notes:
        _print(
            t(
                "cli.graph_health.orphan_item",
                rel_path=orphan.rel_path,
                title=orphan.title,
            )
        )
    for hub in report.hub_notes:
        _print(
            t(
                "cli.graph_health.hub_item",
                rel_path=hub.rel_path,
                incoming_count=hub.incoming_count,
                outgoing_count=hub.outgoing_count,
            )
        )


def _print_compaction_items(report: MemoryCompactionReport) -> None:
    """List the digests of an archiving, then what it left aside."""
    for digest in report.digests_planned:
        _print(
            t(
                "cli.compact_memory.digest_item",
                digest_rel_path=digest.digest_rel_path,
                source_note_count=digest.source_note_count,
            )
        )
    for skipped in report.skipped_notes:
        _print(
            t(
                "cli.compact_memory.skipped_item",
                rel_path=skipped.rel_path,
                reason=skipped.reason,
            )
        )


@app.command("compact-memory", help=t("cli.compact_memory.help"))
def compact_memory_cmd(
    vault_arg: Path | None = typer.Argument(
        None,
        help=VAULT_ROOT_HELP,
    ),
    vault_opt: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
    older_than_days: int = typer.Option(
        30,
        "--older-than-days",
        min=0,
        help=t("cli.compact_memory.older_than_help"),
    ),
    apply: bool = typer.Option(
        False,
        "--apply/--dry-run",
        help=t("cli.compact_memory.apply_help"),
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help=t("cli.help.json_output"),
    ),
) -> None:
    """Consolidate historical _memory/journal/ notes into monthly archive digests."""
    from datacron.memory_compaction import (  # noqa: PLC0415
        CompactionIndexError,
        compact_vault_memory,
    )

    try:
        vault_root, settings = _bind_cli_vault(vault_opt or vault_arg, memory_vault)
    except (SystemPolicyError, ValidationError) as exc:
        _error(str(exc))
    say = _machine_text if as_json else t
    _load_vault_yaml_or_exit(vault_root, settings=settings, say=say)
    index_failure: sqlite3.Error | None = None
    try:
        report = asyncio.run(
            compact_vault_memory(
                vault_root,
                settings=settings,
                older_than_days=older_than_days,
                dry_run=not apply,
                # JSON output is for programs and stays in English.
                locale=DEFAULT_LOCALE if as_json else cli_locale(),
            )
        )
    except (yaml.YAMLError, ValidationError) as exc:
        _error(
            say("cli.config.not_loadable", path="VAULT.yaml", detail=describe_config_error(exc)),
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )
    except (OSError, ValueError) as exc:
        _error(str(exc))
    except CompactionIndexError as exc:
        report, index_failure = exc.report, exc.cause
    except sqlite3.Error as exc:
        _refuse_index_error(vault_root, settings, exc, say=say)

    incomplete = not report.dry_run and bool(report.skipped_notes)
    if as_json:
        _print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
        _refuse_index_behind(vault_root, settings, index_failure, say=say)
        if incomplete:
            raise typer.Exit(code=_EXIT_COMPACTION_INCOMPLETE)
        return

    if report.dry_run:
        _print(
            t(
                "cli.compact_memory.dry_run_summary",
                cutoff_date=report.cutoff_date,
                candidate_count=len(report.candidate_journals),
                digest_count=len(report.digests_planned),
                superseded_count=len(report.superseded_notes),
            )
        )
        if report.left_aside_count:
            _print(t("cli.compact_memory.left_aside", skipped_count=report.left_aside_count))
    else:
        summary = "applied_summary"
        if incomplete:
            # Only a digest can be listed with every note archived: no "0 left aside".
            summary = "incomplete_summary" if report.left_aside_count else "digest_summary"
        _print(
            t(
                f"cli.compact_memory.{summary}",
                skipped_count=report.left_aside_count,
                digest_count=len(report.skipped_notes) - report.left_aside_count,
                compacted_count=report.compacted_count,
                digests_written=report.digests_written,
            )
        )
    _print_compaction_items(report)
    _refuse_index_behind(vault_root, settings, index_failure, say=say)
    if incomplete:
        raise typer.Exit(code=_EXIT_COMPACTION_INCOMPLETE)


config_app = typer.Typer(
    name="config",
    help=t("cli.config.help"),
    no_args_is_help=True,
)
app.add_typer(config_app, name="config")


@config_app.command("get", help=t("cli.config.get_help"))
def config_get_cmd(
    vault_arg: Path | None = typer.Argument(
        None,
        help=VAULT_ROOT_HELP,
    ),
    vault_opt: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    target: str = typer.Option(
        "vault",
        "--target",
        help=t("cli.help.config_target"),
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
    as_json: bool = typer.Option(
        False,
        "--json/--text",
        help=t("cli.help.config_snapshot"),
    ),
) -> None:
    """Read `.datacron/VAULT.yaml` or Companion profile and its SHA-256 CAS hash."""
    from datacron.config_contract import (  # noqa: PLC0415
        EXIT_VALIDATION_ERROR,
        read_companion_profile,
        read_vault_config_snapshot,
    )

    clean_target = target.strip().lower()
    if clean_target not in {"vault", "companion"}:
        say = _machine_text if as_json else t
        typer.echo(say("cli.config.unknown_target", target=repr(target)), err=True)
        raise typer.Exit(code=EXIT_VALIDATION_ERROR)
    if clean_target == "companion":
        comp_snap = read_companion_profile()
        if as_json:
            _print(json.dumps(comp_snap.to_dict(), indent=2, sort_keys=True))
            return
        _print(f"config_path: {comp_snap.config_path}")
        _print(f"present: {comp_snap.present}")
        _print(f"content_hash: {comp_snap.content_hash}")
        _print(f"valid: {comp_snap.valid}")
        return

    vault_root, settings = _bind_cli_vault(vault_opt or vault_arg, memory_vault)
    snap = read_vault_config_snapshot(vault_root, settings=settings)
    if as_json:
        _print(json.dumps(snap.to_dict(), indent=2, sort_keys=True))
        return
    _print(f"config_path: {snap.config_path}")
    _print(f"present: {snap.present}")
    _print(f"content_hash: {snap.content_hash}")
    _print(f"valid: {snap.valid}")


_VALUES_JSON_OPTION: Final[str] = "--values-json"
_VALUES_FILE_OPTION: Final[str] = "--values-file"


def _decode_config_set_values(
    values_json: str | None,
    values_file: Path | None,
    say: Callable[..., str],
    read_file: Callable[[Path], str],
    file_error: type[ConfigValuesFileError],
    validation_exit_code: int,
) -> dict[str, Any]:
    """Return the JSON object given to `config set`, or exit with the matching code.

    Exactly one source must be given (usage error otherwise); a file is read and
    decoded by ``read_file`` (the contract reader, passed in because the contract
    module is imported lazily), then both sources share the same JSON path.
    """
    if (values_json is None) == (values_file is None):
        typer.echo(
            say(
                "cli.config.error_line",
                detail=say(
                    "cli.config.values_source_exclusive",
                    json_option=_VALUES_JSON_OPTION,
                    file_option=_VALUES_FILE_OPTION,
                ),
            ),
            err=True,
        )
        raise typer.Exit(code=_EXIT_USAGE_ERROR)

    used_option = _VALUES_JSON_OPTION if values_file is None else _VALUES_FILE_OPTION
    try:
        values_text = values_json or ""
        if values_file is not None:
            values_text = read_file(values_file)
    except file_error as exc:
        typer.echo(say("cli.config.error_line", detail=say(exc.key, **exc.params)), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    try:
        decoded = json.loads(values_text)
        if not isinstance(decoded, dict):
            raise ValueError(say("cli.config.values_object", option=used_option))
    except (json.JSONDecodeError, ValueError) as exc:
        typer.echo(say("cli.config.error_line", detail=exc), err=True)
        raise typer.Exit(code=validation_exit_code) from exc
    return cast("dict[str, Any]", decoded)


def _read_person_companion_profile() -> CompanionProfileSnapshot:
    """Read the profile, one that says no language in the language of the person."""
    from datacron.config_contract import read_companion_profile  # noqa: PLC0415

    with unstored_ui_language(person_locale()):
        return read_companion_profile()


@config_app.command("set", help=t("cli.config.set_help"))
def config_set_cmd(
    values_json: str | None = typer.Option(
        None,
        _VALUES_JSON_OPTION,
        help=t("cli.config.set_payload_help"),
    ),
    values_file: Path | None = typer.Option(
        None,
        _VALUES_FILE_OPTION,
        help=t("cli.config.set_values_file_help"),
    ),
    vault_arg: Path | None = typer.Argument(
        None,
        help=VAULT_ROOT_HELP,
    ),
    vault_opt: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=VAULT_ROOT_HELP,
    ),
    target: str = typer.Option(
        "vault",
        "--target",
        help=t("cli.help.config_target"),
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
    expected_hash: str | None = typer.Option(
        None,
        "--expected-hash",
        help=t("cli.config.set_expected_hash_help"),
    ),
    expect_absent: bool = typer.Option(
        False,
        "--expect-absent",
        help=t("cli.config.set_create_only_help"),
    ),
    reset_invalid: bool = typer.Option(
        False,
        "--reset-invalid",
        help=t("cli.help.reset_invalid"),
    ),
    as_json: bool = typer.Option(
        False,
        "--json/--text",
        help=t("cli.help.config_snapshot"),
    ),
) -> None:
    """Atomically write `.datacron/VAULT.yaml` or Companion profile with CAS verification."""
    from datacron.config_contract import (  # noqa: PLC0415
        EXIT_VALIDATION_ERROR,
        ConfigContractError,
        ConfigPendingBatchError,
        ConfigReadOnlyError,
        ConfigReadOnlyKeyError,
        ConfigValuesFileError,
        merge_companion_profile_values,
        read_values_file_text,
        read_vault_config_snapshot,
        write_companion_profile_cas,
        write_vault_config_cas,
    )

    # Under --json a program reads the result, so the texts stay in the default language.
    say = _machine_text if as_json else t
    clean_target = target.strip().lower()
    if clean_target not in {"vault", "companion"}:
        typer.echo(say("cli.config.unknown_target", target=repr(target)), err=True)
        raise typer.Exit(code=EXIT_VALIDATION_ERROR)

    decoded = _decode_config_set_values(
        values_json,
        values_file,
        say,
        read_values_file_text,
        ConfigValuesFileError,
        EXIT_VALIDATION_ERROR,
    )

    if clean_target == "companion":
        # Same rule as the Companion preferences API: under read-only mode or the
        # policy force_read_only, only the UI language may change.
        try:
            companion_read_only = enforce_system_policy(get_settings()).read_only
        except (SystemPolicyError, ValidationError) as exc:
            _error(str(exc), exit_code=EXIT_VALIDATION_ERROR)
        if companion_read_only and not (decoded and set(decoded) <= {"ui_language"}):
            typer.echo(
                say(
                    "cli.config.error_line",
                    detail=say("cli.config.companion_read_only_refused"),
                ),
                err=True,
            )
            raise typer.Exit(code=ConfigReadOnlyError.exit_code)
        current_comp = _read_person_companion_profile()
        # Without an explicit precondition, guard against an edit made between this
        # read and the write: the merge is based on the content just read.
        comp_expected_hash = (
            expected_hash
            if expected_hash is not None or expect_absent
            else current_comp.content_hash
        )
        try:
            merged_comp = merge_companion_profile_values(
                current_comp,
                decoded,
                allow_reset=reset_invalid,
            )
            # Otherwise the write would record a language that nobody chose.
            merged_comp.setdefault("ui_language", current_comp.profile.ui_language)
            comp_snap = write_companion_profile_cas(
                merged_comp,
                expected_hash=comp_expected_hash,
                expect_absent=expect_absent,
            )
        except ConfigContractError as exc:
            typer.echo(say("cli.config.error_line", detail=exc), err=True)
            raise typer.Exit(code=exc.exit_code) from exc
        if as_json:
            _print(json.dumps(comp_snap.to_dict(), indent=2, sort_keys=True))
            return
        _print(
            t(
                "cli.config.saved",
                config_path=comp_snap.config_path,
                content_hash=comp_snap.content_hash,
            )
        )
        return

    vault_root, settings = _bind_cli_vault(
        vault_opt or vault_arg,
        memory_vault,
        error_exit_code=_EXIT_USAGE_ERROR,
        require_existing=True,
    )
    # The core merges the change onto the file's raw content and persists only what
    # differs. Merging the snapshot here used to send every default along, and on an
    # invalid file the snapshot carries nothing but defaults.
    # A reset is what happened only if the file could not be used before the write.
    was_invalid = reset_invalid and not (
        read_vault_config_snapshot(vault_root, settings=settings).valid
    )
    try:
        # Bound settings already carry the policy's force_read_only; `glossary import`
        # refuses in the same case. VAULT.yaml's own read_only key has no effect; false
        # stays accepted so that an old true can be cleared.
        if settings.read_only:
            raise ConfigReadOnlyError(say("cli.config.read_only_refused"))
        snap = write_vault_config_cas(
            vault_root,
            decoded,
            settings=settings,
            expected_hash=expected_hash,
            expect_absent=expect_absent,
            allow_reset=reset_invalid,
        )
    except ConfigPendingBatchError as exc:
        detail = say("config_contract.pending_batch")
        typer.echo(say("cli.config.error_line", detail=detail), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    except ConfigContractError as exc:
        typer.echo(
            say("cli.config.vault_read_only_refused")
            if isinstance(exc, ConfigReadOnlyKeyError)
            else say("cli.config.error_line", detail=exc),
            err=True,
        )
        raise typer.Exit(code=exc.exit_code) from exc
    except OSError as exc:
        # A full disk or a refused folder, met while the file or its copy is written.
        _LOGGER.error("cli.config set could not write (vault=%s): %s", vault_root, exc)
        typer.echo(say("cli.config.error_line", detail=exc), err=True)
        raise typer.Exit(code=1) from exc

    if as_json:
        _print(json.dumps(snap.to_dict(), indent=2, sort_keys=True))
        return
    _print(
        t(
            "cli.config.saved",
            config_path=snap.config_path,
            content_hash=snap.content_hash,
        )
    )
    _print_previous_copy(snap.previous_copy, reset=was_invalid)


def _print_previous_copy(previous_copy: str | None, *, reset: bool) -> None:
    """Name the copy kept of VAULT.yaml, when one was made."""
    if previous_copy is None:
        return
    # A reset says by itself that the content goes; an ordinary write does not.
    key = "previous_copy" if reset else "previous_copy_comments"
    _print(t(f"cli.config.{key}", name=Path(previous_copy).name))


def _leaves_notes_for_none(
    stored: tuple[str, str | None], preset: tuple[Path, Path | None]
) -> bool:
    """Whether switching would leave folders that hold notes for folders that hold none.

    The installer remembers the folder it prepared on the first day: notes brought back by
    the panel since are elsewhere, and an update must not move the panel off them.
    """
    memory = Path(stored[1]).expanduser() if stored[1] else None
    if note_files(Path(stored[0]).expanduser(), memory) is not True:
        return False
    chosen = preset[1].expanduser() if preset[1] is not None else None
    return note_files(preset[0].expanduser(), chosen) is not True


def _save_launch_vaults(
    vault: Path | None,
    memory_vault: Path | None,
    preset_vault: Path | None,
    switch_to_preset: bool,
) -> None:
    """Save the vaults given on the ``companion`` command line into its profile."""
    from datacron.config_contract import (  # noqa: PLC0415
        ConfigContractError,
        merge_companion_profile_values,
        read_companion_profile,
        write_companion_profile_cas,
    )

    current = read_companion_profile()
    # A preset is what a shortcut passes at every launch: it only fills a profile
    # that names no vault yet, so it never undoes a choice made in the Companion.
    # --switch-to-preset is for a vault the user has just chosen: it replaces another
    # stored vault, and leaves a profile already on that one as it is. Notes are never
    # left for folders that hold none.
    # A damaged profile is left for the page to report.
    if preset_vault is not None:
        stored = current.profile.vault_path
        keep = bool(stored) and (
            not switch_to_preset
            or Path(stored).expanduser().resolve() == preset_vault.expanduser().resolve()
            or _leaves_notes_for_none(
                (stored, current.profile.memory_vault_path), (preset_vault, memory_vault)
            )
        )
        if keep or not current.valid:
            vault = memory_vault = preset_vault = None
    stored_memory = current.profile.memory_vault_path
    changes: dict[str, str] = {}
    if preset_vault is not None:
        vault = preset_vault
    if vault is not None:
        changes["vault_path"] = str(_guard_vault_target(vault.expanduser().resolve()))
        # An explicit vault without --memory-vault is a single-vault choice: keeping
        # the stored memory vault would go on syncing into it.
        changes["memory_vault_path"] = ""
    if memory_vault is not None:
        changes["memory_vault_path"] = str(_guard_vault_target(memory_vault.expanduser().resolve()))
    try:
        if changes:
            write_companion_profile_cas(
                merge_companion_profile_values(current, changes),
                expected_hash=current.content_hash,
            )
    except ConfigContractError as exc:
        _error(t("cli.companion.profile_not_saved", detail=str(exc)), exit_code=exc.exit_code)
    except OSError as exc:
        _error(t("cli.companion.profile_not_saved", detail=str(exc)), exit_code=1)
    if (
        stored_memory
        and changes.get("memory_vault_path") == ""
        and not same_folder(stored_memory, changes["vault_path"])
    ):
        typer.echo(t("cli.companion.memory_dropped", path=stored_memory), err=True)


def _panel_locale() -> str:
    """Return the language of the panel's window: the shortcut sets no language."""
    if os.environ.get(ENV_CLI_LANG, "").strip():
        return cli_locale()
    from datacron.config_contract import read_companion_profile  # noqa: PLC0415

    return read_companion_profile().profile.ui_language


def _set_console_title(title: str) -> None:
    """Name the console window of the installed program, which must stay open."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return
    import ctypes  # noqa: PLC0415

    windll_attribute = "windll"
    getattr(ctypes, windll_attribute).kernel32.SetConsoleTitleW(title)


@app.command("companion", help=t("cli.companion.help"))
def companion_cmd(
    ctx: typer.Context,
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help=t("cli.companion.vault_help"),
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
    preset_vault: Path | None = typer.Option(
        None,
        "--preset-vault",
        help=t("cli.companion.preset_vault_help"),
    ),
    switch_to_preset: bool = typer.Option(
        False,
        "--switch-to-preset",
        help=t("cli.companion.switch_to_preset_help"),
    ),
    preset_language: str | None = typer.Option(
        None,
        "--preset-language",
        help=t("cli.companion.preset_language_help"),
    ),
    port: int = typer.Option(
        0,
        "--port",
        min=0,
        max=65535,
        help=t("cli.companion.port_help"),
    ),
    no_browser: bool = typer.Option(
        False,
        "--no-browser",
        help=t("cli.companion.no_window_help"),
    ),
) -> None:
    """Launch the Datacron Companion graphical control panel on 127.0.0.1."""
    from datacron.companion import (  # noqa: PLC0415
        create_companion_server,
        launch_companion_window,
    )

    if vault is not None and preset_vault is not None:
        _error(t("cli.companion.preset_conflict"), exit_code=2)
    if switch_to_preset and preset_vault is None:
        _error(t("cli.companion.switch_requires_preset"), exit_code=2)
    # A folder typed here must exist. A shortcut's preset may not: the panel opens
    # and says which folder is missing.
    if preset_vault is None:
        for folder in (vault, memory_vault):
            if folder is not None and not folder.expanduser().is_dir():
                _error(
                    t("cli.error.vault_not_found", path=folder.expanduser().resolve()),
                    exit_code=_EXIT_USAGE_ERROR,
                )
    # Before the first profile write, and until the command ends.
    ctx.with_resource(unstored_ui_language(person_locale(preset_language)))
    if vault is not None or memory_vault is not None or preset_vault is not None:
        _save_launch_vaults(vault, memory_vault, preset_vault, switch_to_preset)

    server, url, _token = create_companion_server(port=port)
    locale = _panel_locale()
    _set_console_title(catalog_t("cli.companion.window_title", locale=locale))
    _print(catalog_t("cli.companion.launching", locale=locale, url=url))
    _print(catalog_t("cli.companion.keep_open", locale=locale))
    _print(catalog_t("cli.companion.press_ctrl_c", locale=locale))
    if not no_browser:
        launch_companion_window(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _answer_only(key: str) -> NoReturn:
    """Answer a word that is no command, without letting a script believe it ran."""
    typer.echo(t(key), err=True)
    raise typer.Exit(code=_EXIT_USAGE_ERROR)


@app.command("search", hidden=True, help=t("cli.search.help"), context_settings=_ANSWER_ONLY)
def search_hint() -> None:
    """Point at the assistants and the panel."""
    _answer_only("cli.search.answer")


@app.command("installer-probe", hidden=True, help=t("cli.probe.help"))
def installer_probe() -> None:
    """Answer the Windows installer in four UTF-8 lines; read only, always exit 0."""
    try:
        found = assistant_entries(Path.home())
    except Exception as exc:  # whatever a client file holds, the installer gets an answer
        _LOGGER.warning("cli.installer-probe could not read the client entries: %s", exc)
        found = AssistantEntries((), uncertain=False)
    # Bytes: the console code page would damage a folder name with accents.
    sys.stdout.buffer.write(("\n".join(shared_state_lines(found)) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def mcp_entry() -> None:
    """``datacron-mcp`` script entry -- direct stdio MCP server.

    Used by ``installers/claude_desktop.py`` (Sem 3) so the Claude Desktop
    config can launch the server without going through the ``datacron mcp
    serve`` subcommand. Reads the vault root from ``DATACRON_VAULT_ROOT``
    (set by the installer), or uses the current directory only when it contains
    ``.datacron/VAULT.yaml``.
    """
    try:
        settings = get_settings()
    except ValidationError as exc:
        typer.echo(t("cli.config.invalid", detail=configuration_error_detail(exc)), err=True)
        raise SystemExit(1) from None
    try:
        # Same binding as `mcp serve`; the server keeps its own write-path policy.
        # This program reads no argument, so no hint may tell to add one to its command.
        vault_root, settings = _bind_cli_vault(None, None, default_empty_write_paths=False, hint=[])
        _load_vault_yaml_or_exit(vault_root, settings=settings)
        _LOGGER.info("datacron-mcp script entry starting (vault=%s)", vault_root)
        _run_stdio_or_refuse_index(vault_root, settings)
    except typer.Exit as exc:
        # No command runner stands above this entry to turn it into an exit code.
        raise SystemExit(exc.exit_code) from None
    except RootTopologyError as exc:
        _LOGGER.error("datacron-mcp refused overlapping roots: %s", exc)
        typer.echo(t("cli.config.invalid", detail=str(exc)), err=True)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        _LOGGER.info("datacron-mcp received KeyboardInterrupt; exiting cleanly")


apply_help_layout(app)


if __name__ == "__main__":  # pragma: no cover
    app()
