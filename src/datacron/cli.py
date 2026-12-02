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
import json
import os
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Final, NoReturn, TypeVar

import click
import typer
import yaml
from pydantic import ValidationError
from rich.console import Console
from rich.progress import Progress, TaskID, TextColumn

from datacron import __version__
from datacron.bootstrap import initialize_vault
from datacron.cli_help import MEMORY_VAULT_HELP, VAULT_ROOT_HELP
from datacron.cli_library import app as library_app
from datacron.core.config import (
    DEFAULT_DURABILITY_MODE,
    LOG_FILENAME_PATTERN,
    SIDECAR_DIR_NAME,
    VALID_DURABILITY_MODES,
    VALID_TOOL_PROFILES,
    VAULT_CONFIG_FILENAME,
    RootTopologyError,
    Settings,
    VaultConfig,
    configuration_error_detail,
    enforce_system_policy,
    get_settings,
    load_vault_config,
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
    is_link_stat,
    read_ulid_mappings,
    resolve_sidecar_root,
    sidecar_dir,
    sidecar_index_db,
    sidecar_vault_config,
)
from datacron.core.policy import SystemPolicyError
from datacron.core.regex_safety import validate_secret_redaction_patterns
from datacron.core.scope import SingleTenantVaultScope
from datacron.core.vault import (
    MIGRATED_ULID_SIDECAR_FILENAME,
    ULID_SIDECAR_FILENAME,
    build_configured_reader,
)
from datacron.core.vault_writer import (
    FilesystemVaultWriter,
    VaultLockBusyError,
    WriteConflictError,
)
from datacron.i18n import t
from datacron.installers.mcp_clients import (
    ALL_CLIENT_IDS,
    SCOPE_PROJECT,
    SCOPE_USER,
    discover_unregistration_targets,
    unregister_targets,
)
from datacron.installers.protocol import (
    PROTOCOL_ALL,
    PROTOCOL_CLIENT_IDS,
    ProtocolInstallOutcome,
    install_memory_protocol,
    uninstall_memory_protocol,
)
from datacron.installers.protocol_status import protocol_status
from datacron.scrubber import CanaryInitializationError, ScrubState, initialize_canaries
from datacron.setup_wizard import (
    CLIENT_ALL,
    CLIENT_CHOICES,
    CLIENT_NONE,
    DEFAULT_WRITE_SUBFOLDERS,
    INSTALL_SCOPE_BOTH,
    INSTALL_SCOPE_CHOICES,
    INSTALL_SCOPE_USER,
    ResetExecutionError,
    ResetGuardError,
    SetupPlan,
    SetupResult,
    _scopes_for,
    apply_setup_preset,
    default_write_paths,
    existing_client_settings,
    get_user_write_env,
    run_setup,
)

if TYPE_CHECKING:
    from datacron.eval.baseline import BaselineComparison
    from datacron.reliability import ReliabilityScan, ReliabilityViolation
    from datacron.team_template import TeamTemplate

_OptT = TypeVar("_OptT")

__all__ = ["app", "mcp_entry"]

_LOGGER = get_logger(__name__)

# Index states reported by `datacron status`. Each names the remedy that applies to it and
# only to it: a rebuild repairs damaged bytes, and nothing about a rebuild frees a lock.
_INDEX_NOT_BUILT: Final[str] = "not built"
_INDEX_EMPTY: Final[str] = "empty -- run `datacron index`"
_INDEX_CORRUPT: Final[str] = "unreadable -- run `datacron reindex`"
_INDEX_UNAVAILABLE: Final[str] = (
    "cannot be opened -- another process may hold it, or the file is not readable"
)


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
        "Choose the dedicated Markdown folder Datacron will serve as this vault.",
        "Default: the current directory, which is right when setup runs from the intended vault.",
        "A different path serves notes and stores the Datacron sidecar there instead.",
    ),
    _SetupPrompt.MEMORY_VAULT: (
        t("cli.setup.memory_vault_explain_1"),
        t("cli.setup.memory_vault_explain_2"),
        t("cli.setup.memory_vault_explain_3"),
    ),
    _SetupPrompt.RUNBOOK_VAULT: (
        t("cli.setup.runbook_vault_explain_1"),
        t("cli.setup.runbook_vault_explain_2"),
    ),
    _SetupPrompt.RESET: (
        "Reset removes this vault's Datacron configuration and generated index before setup.",
        "Default: no, which protects the current configuration and index.",
        "Choosing yes still preserves Markdown notes, identities, audit data, and logs.",
    ),
    _SetupPrompt.CLIENT: (
        "Choose which MCP client configuration receives the Datacron server entry.",
        "Default: all, which registers every supported client detected on this machine.",
        "Choose one client to limit registration, or none to leave client configs unchanged.",
    ),
    _SetupPrompt.SCOPE: (
        "Choose where detected MCP clients receive their Datacron entry.",
        "Default: both, so user-wide and project-local configurations are covered.",
        "Choose user for all projects or project to confine registration to this vault.",
    ),
    _SetupPrompt.DURABILITY: (
        "Durability controls whether writes require proof that directory metadata reached storage.",
        "Default: best-effort, which works across common filesystems and logs degraded guarantees.",
        "Choose strict to refuse writes when the filesystem cannot prove directory durability.",
    ),
    _SetupPrompt.WRITE: (
        "By default, your AI assistants can read your notes but never change them.",
        "Default: no, which leaves every note protected from AI changes.",
        "Choose yes to let them create and update notes only in _memory, _drafts, and "
        "_journal. You can enable this later by running setup again.",
    ),
    _SetupPrompt.WRITE_PATHS: (
        "Choose the only directories where Datacron write tools may change notes.",
        "Default: {default_paths} under this vault, the standard confined work areas.",
        "Changing the list moves or narrows the write boundary; other paths stay read-only.",
    ),
    _SetupPrompt.MACHINE_WIDE_WRITE: (
        "This remembers the same note-writing permission for AI assistants installed later.",
        "Default: no, which applies the permission only to assistants configured by this setup.",
        "Choose yes to reuse the same 3-subfolder permission automatically for future "
        "assistants; leave no to decide again later.",
    ),
    _SetupPrompt.REPLACE_WRITE_ENV: (
        "The existing user-wide write allowlist differs from this setup's directories.",
        "Default: no, which preserves the existing user environment unchanged.",
        "Choose yes to replace it with the allowlist selected for this vault.",
    ),
    _SetupPrompt.READ_ONLY: (
        "Certified read-only mode blocks every MCP write operation.",
        "Default: no, which keeps normal operation while writes still require a separate opt-in.",
        "Choose yes to block writes even when write directories were allowlisted.",
    ),
    _SetupPrompt.PROTOCOL: (
        "The memory protocol adds Datacron workflow instructions to supported client files.",
        "Default: no, which leaves all client instruction files unchanged.",
        "Choose yes to add or update only Datacron's marked instruction blocks.",
    ),
}

app = typer.Typer(
    name="datacron",
    help="Datacron -- local-first MCP server for Markdown vaults.",
    no_args_is_help=True,
    add_completion=False,
)
mcp_app = typer.Typer(
    name="mcp",
    help="MCP server lifecycle commands.",
    no_args_is_help=True,
    add_completion=False,
)
protocol_app = typer.Typer(
    name="protocol",
    help="Install or remove Datacron memory instructions in supported clients.",
    no_args_is_help=True,
    add_completion=False,
)
ops_app = typer.Typer(
    name="ops",
    help="Inspect or explicitly repair blocked operation recovery.",
    no_args_is_help=True,
    add_completion=False,
)
audit_app = typer.Typer(
    name="audit",
    help=t("cli.audit.help"),
    no_args_is_help=True,
    add_completion=False,
)
glossary_app = typer.Typer(
    name="glossary",
    help=t("cli.glossary.help"),
    no_args_is_help=True,
    add_completion=False,
)
policy_app = typer.Typer(
    name="policy",
    help=t("cli.policy.help"),
    no_args_is_help=True,
    add_completion=False,
)
template_app = typer.Typer(
    name="template",
    help=t("cli.template.help"),
    no_args_is_help=True,
    add_completion=False,
)
app.add_typer(mcp_app, name="mcp")
app.add_typer(protocol_app, name="protocol")
app.add_typer(ops_app, name="ops")
app.add_typer(audit_app, name="audit")
app.add_typer(glossary_app, name="glossary")
app.add_typer(policy_app, name="policy")
app.add_typer(template_app, name="template")
app.add_typer(library_app, name="library")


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
        help="Show the version and exit.",
    ),
) -> None:
    """Configure process logging except for the strictly read-only planner."""
    if ctx.invoked_subcommand not in {"reorganize", "library"}:
        try:
            configure_logging()
        except ValidationError as exc:
            _error(t("cli.config.invalid", detail=configuration_error_detail(exc)))


def _print(message: str) -> None:
    """Write to stdout via Typer (testable and stream-safe)."""
    typer.echo(message)


def _explain(prompt: _SetupPrompt, **values: str) -> None:
    """Render centralized guidance immediately before one interactive setup prompt."""
    for line in _SETUP_PROMPT_EXPLANATIONS[prompt]:
        _print(f"  {line.format_map(values)}")


def _explain_current(current: bool | None) -> None:
    """Say which setting this vault already holds, when there is one."""
    if current is not None:
        _print(
            f"  Current setting for this vault: {'yes' if current else 'no'}. "
            "Press Enter to keep it."
        )


def _error(message: str, *, exit_code: int = 1) -> NoReturn:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=exit_code)


@contextmanager
def _index_progress() -> Iterator[Callable[[int, int], None]]:
    """Render a plain note counter without a decorative progress bar."""
    console = Console()
    with Progress(
        TextColumn("indexed {task.completed:.0f}/{task.total:.0f} notes"),
        console=console,
        auto_refresh=False,
    ) as display:
        task_id: TaskID = display.add_task("index", total=0)

        def update(completed: int, total: int) -> None:
            display.update(task_id, completed=completed, total=total, refresh=True)

        yield update


def _resolve_vault_root(
    explicit: Path | None,
    settings: Settings,
    *,
    error_exit_code: int = 1,
) -> Path:
    if explicit is not None:
        return explicit.expanduser().resolve()
    if settings.vault_root is not None:
        return settings.vault_root
    cwd = Path.cwd().resolve()
    if sidecar_vault_config(cwd, settings=settings).exists():
        return cwd
    _error(
        "No vault root provided. Pass --vault or set DATACRON_VAULT_ROOT, "
        "or run from a directory containing .datacron/VAULT.yaml.",
        exit_code=error_exit_code,
    )


def _is_within_any(path: Path, roots: list[Path]) -> bool:
    resolved = path.expanduser().resolve()
    return any(resolved == root or resolved.is_relative_to(root) for root in roots)


def _settings_for_cli_vault(
    settings: Settings,
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    explicit_vault: bool = False,
) -> Settings:
    """Bind a CLI vault without widening configured non-empty scopes.

    The environment memory root follows the server's rule (``effective_memory_root``):
    it applies unless ``DATACRON_VAULT_ROOT`` names another vault. Bound to that other
    vault, it used to point the command at the environment's memory vault: indexing a
    test vault rewrote the real memory index. A distinct memory vault for another vault
    needs ``--memory-vault``.

    With ``DATACRON_VAULT_ROOT`` unset, an explicit ``--vault`` cannot be checked against
    the environment. A vault that holds its own ``.datacron/VAULT.yaml`` is self-contained
    and is refused rather than bound to the environment memory vault; any other explicit
    vault is bound with a warning that names the memory vault in use.
    """
    resolved_vault = vault_root.expanduser().resolve()
    env_vault = (
        settings.vault_root.expanduser().resolve() if settings.vault_root is not None else None
    )
    foreign_vault = env_vault is not None and env_vault != resolved_vault
    resolved_memory: Path | None
    if memory_root is not None:
        resolved_memory = memory_root.expanduser().resolve()
    elif foreign_vault:
        resolved_memory = None
        if settings.memory_root is not None:
            typer.secho(
                t(
                    "cli.warning.env_memory_root_ignored",
                    memory_root=settings.memory_root,
                    vault=resolved_vault,
                ),
                fg=typer.colors.YELLOW,
                err=True,
            )
    else:
        resolved_memory = settings.memory_root
        if resolved_memory is not None and env_vault is None and explicit_vault:
            env_memory = resolved_memory.expanduser().resolve()
            own_config = resolved_vault / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME
            if env_memory != resolved_vault and own_config.is_file():
                _error(
                    t(
                        "cli.error.self_contained_vault_with_env_memory",
                        vault=resolved_vault,
                        memory_root=env_memory,
                    ),
                    exit_code=_EXIT_USAGE_ERROR,
                )
            typer.secho(
                t("cli.warning.env_memory_root_used", memory_root=env_memory, vault=resolved_vault),
                fg=typer.colors.YELLOW,
                err=True,
            )
    updates: dict[str, object] = {"vault_root": vault_root, "memory_root": resolved_memory}
    roots: list[Path] = [resolved_vault]
    if resolved_memory is not None and resolved_memory != resolved_vault:
        roots.append(resolved_memory)
    if not settings.read_paths:
        updates["read_paths"] = list(roots)
    write_paths = list(settings.write_paths)
    if foreign_vault:
        write_paths = [path for path in write_paths if _is_within_any(path, roots)]
    if not write_paths:
        updates["write_paths"] = list(roots)
    elif write_paths != list(settings.write_paths):
        updates["write_paths"] = write_paths
    return enforce_system_policy(settings.model_copy(update=updates))


def _bind_cli_vault(
    vault: Path | None,
    memory_vault: Path | None,
    *,
    error_exit_code: int = 1,
    require_existing: bool = False,
) -> tuple[Path, Settings]:
    """Resolve one command's vault and bind its settings, the same way for every command.

    ``require_existing`` refuses a vault directory that does not exist, for the commands
    that would otherwise create a sidecar at a mistyped path.
    """
    try:
        base_settings = get_settings()
    except (SystemPolicyError, ValidationError) as exc:
        _error(str(exc), exit_code=error_exit_code)
    vault_root = _resolve_vault_root(vault, base_settings, error_exit_code=error_exit_code)
    if require_existing and not vault_root.is_dir():
        _error(t("cli.error.vault_not_found", path=vault_root), exit_code=_EXIT_USAGE_ERROR)
    return vault_root, _settings_for_cli_vault(
        base_settings,
        vault_root,
        memory_root=memory_vault,
        explicit_vault=vault is not None,
    )


def _load_vault_yaml(
    vault_root: Path,
    settings: Settings | None = None,
) -> VaultConfig | None:
    return load_vault_config(sidecar_vault_config(vault_root, settings=settings))


def _load_vault_yaml_or_exit(
    vault_root: Path,
    settings: Settings | None = None,
) -> VaultConfig | None:
    """Load VAULT.yaml, or exit with a configuration error naming what is wrong.

    A malformed file used to end ``status`` and ``index`` in a raw parser or
    pydantic traceback. The description keeps the location and the rule and drops
    the offending value, which may be a secret pasted into the wrong key.
    """
    try:
        return _load_vault_yaml(vault_root, settings=settings)
    except (ValueError, yaml.YAMLError) as exc:
        _error(
            f"{sidecar_vault_config(vault_root, settings=settings)} does not load: "
            f"{describe_config_error(exc)}",
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )


def _log_invocation(name: str, **details: object) -> float:
    started = time.perf_counter()
    _LOGGER.info("cli.%s started %s", name, details)
    return started


def _log_completion(name: str, started: float) -> None:
    duration_ms = (time.perf_counter() - started) * 1000
    _LOGGER.info("cli.%s completed in %.1fms", name, duration_ms)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@app.command()
def init(
    vault_path: Path = typer.Argument(
        ...,
        exists=False,
        file_okay=False,
        resolve_path=True,
        help="Path to the Markdown vault to initialize.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Overwrite an existing .datacron/VAULT.yaml.",
    ),
) -> None:
    """Initialize the ``.datacron/`` sidecar in a Markdown vault."""
    started = _log_invocation("init", vault_path=str(vault_path), force=force)

    try:
        result = initialize_vault(vault_path, force=force)
    except NotADirectoryError as exc:
        _error(str(exc))

    if not result.created:
        _print(f"VAULT.yaml already present at {result.config_path}; use --force to overwrite.")
        _log_completion("init", started)
        return

    _print(f"Initialized Datacron vault at {result.vault_path}")
    _print(f"  sidecar:    {result.sidecar_path}")
    _print(f"  config:     {result.config_path}")
    _print(f"  vault_id:   {result.vault_id}")
    _log_completion("init", started)


@app.command()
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

    config = _load_vault_yaml_or_exit(vault_root, settings=settings)
    initialized = config is not None

    if config is not None or vault_root.is_dir():
        reader = build_configured_reader(vault_root, read_only=True, settings=settings)
        note_count = len(asyncio.run(reader.stat_notes()))
    else:
        note_count = 0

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
    _print(f"  initialized: {'yes' if initialized else 'no (run `datacron init`)'}")
    if config is not None:
        _print(f"  vault_id:   {config.vault_id or '<unknown>'}")
        _print(f"  created:    {config.created or '<unknown>'}")
    _print(f"  notes:      {note_count}")
    _print(f"  index:      {index_status} ({db_path})")
    _print(f"  regex:      {_regex_backend_label(settings)}")
    _print(f"  log file:   {log_dir / today_log}")
    _log_completion("status", started)


def _atomic_write_cli_output(output: Path, content: str) -> Path:
    """Write a CLI export artifact atomically, refusing symlinked path components."""
    import tempfile  # noqa: PLC0415

    raw_abs = Path(os.path.abspath(os.fspath(output.expanduser())))
    temp_abs = Path(os.path.abspath(tempfile.gettempdir()))
    try:
        rel_to_temp = raw_abs.relative_to(temp_abs)
        start = temp_abs
        parts = rel_to_temp.parts
    except ValueError:
        start = Path(raw_abs.anchor) if raw_abs.anchor else Path("/")
        parts = raw_abs.relative_to(start).parts
    current = start
    for part in parts:
        current = current / part
        if current.exists() and is_link_stat(os.lstat(current)):
            raise ValueError(f"Refusing linked output path component: {current}")
    resolved_out = raw_abs.parent.resolve() / raw_abs.name
    resolved_out.parent.mkdir(parents=True, exist_ok=True)
    atomic_durable_write(resolved_out, content.encode("utf-8"))
    return resolved_out


@audit_app.command(name="export", help=t("cli.audit.export_help"))
def audit_export(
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
    output_format: str = typer.Option(
        "json",
        "--format",
        "-f",
        help="Output format (json or csv).",
    ),
    since: str | None = typer.Option(
        None,
        "--since",
        help="Only include records at or after this ISO-8601 timestamp.",
    ),
    until: str | None = typer.Option(
        None,
        "--until",
        help="Only include records at or before this ISO-8601 timestamp.",
    ),
    actor: str | None = typer.Option(
        None,
        "--actor",
        help="Filter by exact actor identifier.",
    ),
    tool: str | None = typer.Option(
        None,
        "--tool",
        help="Filter by exact tool name.",
    ),
    rel_path: str | None = typer.Option(
        None,
        "--rel-path",
        help="Filter by exact vault-relative path.",
    ),
    op: str | None = typer.Option(
        None,
        "--op",
        help="Filter by exact journal operation kind.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Write the export to a file instead of stdout.",
    ),
) -> None:
    """Export sanitized operation-journal records for compliance review."""
    from datacron.audit_export import (  # noqa: PLC0415
        audit_records_for_export,
        export_audit_csv,
        export_audit_json,
        parse_audit_timestamp,
    )

    fmt = output_format.strip().lower()
    if fmt not in {"json", "csv"}:
        _error(f"Unknown export format {output_format!r}. Expected 'json' or 'csv'.")
    try:
        since_dt = parse_audit_timestamp(since) if since is not None else None
        until_dt = parse_audit_timestamp(until) if until is not None else None
    except ValueError as exc:
        _error(str(exc))

    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    started = _log_invocation("audit_export", vault=str(vault_root), format=fmt)
    try:
        records = audit_records_for_export(
            vault_root,
            settings=settings,
            since=since_dt,
            until=until_dt,
            actor=actor,
            tool=tool,
            rel_path=rel_path,
            op=op,
        )
    except (OSError, OperationLogError, ValueError) as exc:
        _error(str(exc))
    rendered = export_audit_csv(records) if fmt == "csv" else export_audit_json(vault_root, records)
    if output is not None:
        try:
            resolved_out = _atomic_write_cli_output(output, rendered)
        except (OSError, ValueError) as exc:
            _error(str(exc))
        _print(t("cli.audit.exported", count=len(records), output=resolved_out))
    else:
        _print(rendered.rstrip("\n") if fmt == "csv" else rendered)
    _log_completion("audit_export", started)


@app.command(help=t("cli.doctor.help"))
def doctor(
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
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Emit structured JSON output instead of text.",
    ),
    support_bundle: Path | None = typer.Option(
        None,
        "--support-bundle",
        help="Write an anonymized support diagnostic JSON bundle to this path.",
    ),
) -> None:
    """Run read-only diagnostics on the vault, search index, and clients."""
    from datacron.core.policy import SystemPolicyError  # noqa: PLC0415
    from datacron.doctor import build_support_bundle, run_doctor  # noqa: PLC0415

    try:
        vault_root, settings = _bind_cli_vault(vault, memory_vault)
    except (SystemPolicyError, ValidationError) as exc:
        _error(str(exc))
    started = _log_invocation("doctor", vault=str(vault_root))
    if support_bundle is not None:
        bundle = build_support_bundle(vault_root, settings=settings)
        try:
            resolved_out = _atomic_write_cli_output(support_bundle, json.dumps(bundle, indent=2))
        except (OSError, ValueError) as exc:
            _error(str(exc))
        if as_json:
            _print(json.dumps(bundle, indent=2))
        else:
            _print(t("cli.doctor.support_bundle_written", output=resolved_out))
        _log_completion("doctor", started)
        if bundle["doctor"]["overall"] == "error":
            raise typer.Exit(code=1)
        return

    report = run_doctor(vault_root, settings=settings)
    if as_json:
        _print(json.dumps(report.to_dict(), indent=2))
    else:
        _print(t("cli.doctor.header", version=report.version, vault_root=report.vault_root))
        for check in report.checks:
            _print(f"  [{check.status.upper()}] {check.name}: {check.summary}")
            if check.remediation:
                _print(t("cli.doctor.remediation", remediation=check.remediation))
        _print(t("cli.doctor.overall", status=report.overall))
    _log_completion("doctor", started)
    if report.overall == "error":
        raise typer.Exit(code=1)


@app.command(help=t("cli.demo.help"))
def demo(
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Emit structured JSON output instead of text.",
    ),
    keep_dir: Path | None = typer.Option(
        None,
        "--keep-dir",
        help=t("cli.demo.keep_dir_help"),
    ),
) -> None:
    """Run a sandboxed 4-step walkthrough of Datacron's core guarantees."""
    from datacron.config_contract import ConfigCasConflictError  # noqa: PLC0415
    from datacron.demo import run_demo  # noqa: PLC0415

    started = _log_invocation("demo", keep_dir=None if keep_dir is None else str(keep_dir))
    try:
        report = run_demo(keep_dir=keep_dir)
    except (SystemPolicyError, ConfigCasConflictError, ValueError, OSError) as exc:
        _error(str(exc))
    if as_json:
        _print(json.dumps(report.to_dict(), indent=2))
    else:
        _print(t("cli.demo.header", sandbox_path=report.sandbox_path))
        for step in report.steps:
            label = "OK" if step.ok else "FAIL"
            _print(f"  [{label}] {step.step}: {step.title}")
        _print(t("cli.demo.cleaned_up", cleaned_up=report.cleaned_up))
    _log_completion("demo", started)
    if not all(step.ok for step in report.steps):
        raise typer.Exit(code=1)


@app.command(help=t("cli.stats.help"))
def stats(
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
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Emit structured JSON output instead of text.",
    ),
) -> None:
    """Compute local adoption, freshness, and audit activity metrics read-only."""
    from datacron.stats import compute_vault_stats  # noqa: PLC0415

    vault_root, settings = _bind_cli_vault(vault, memory_vault, require_existing=True)
    started = _log_invocation("stats", vault=str(vault_root))
    report = compute_vault_stats(vault_root, settings=settings)
    if as_json:
        _print(json.dumps(report.to_dict(), indent=2))
    else:
        _print(t("cli.stats.header", version=report.version, vault_root=report.vault_root))
        _print(
            t(
                "cli.stats.notes_line",
                total=report.total_notes,
                docs=report.docs_notes,
                memory=report.memory_notes,
                runbooks=report.runbook_notes,
            )
        )
        _print(
            t(
                "cli.stats.index_line",
                present=report.index_present,
                notes=report.indexed_notes,
                chunks=report.chunk_count,
            )
        )
        _print(
            t(
                "cli.stats.freshness_line",
                fresh=report.freshness.fresh,
                stale=report.freshness.stale,
                unverified=report.freshness.unverified,
                invalid=report.freshness.invalid,
            )
        )
        _print(
            t(
                "cli.stats.audit_line",
                ops=report.audit.total_operations,
                notes=report.audit.unique_notes_modified,
                verified=report.audit.chain_verified,
            )
        )
    _log_completion("stats", started)


@glossary_app.command(name="import", help=t("cli.glossary.import_help"))
def glossary_import(
    source: Path = typer.Argument(..., help="CSV, YAML, or JSON glossary file."),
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
    output_format: str | None = typer.Option(
        None,
        "--format",
        "-f",
        help="Input file format override (csv, yaml, or json).",
    ),
    replace: bool = typer.Option(
        False,
        "--replace",
        help="Replace existing query_expansion instead of merging.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Validate and report counts without modifying VAULT.yaml.",
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Emit structured JSON output instead of text.",
    ),
) -> None:
    """Import internal acronyms and synonyms into VAULT.yaml query_expansion."""
    from datacron.config_contract import (  # noqa: PLC0415
        ConfigCasConflictError,
        ConfigValidationError,
    )
    from datacron.glossary import GlossaryImportError, import_glossary  # noqa: PLC0415

    vault_root, settings = _bind_cli_vault(vault, memory_vault, require_existing=True)
    started = _log_invocation("glossary.import", vault=str(vault_root), dry_run=dry_run)
    try:
        result = import_glossary(
            vault_root,
            source,
            fmt=output_format,
            replace=replace,
            dry_run=dry_run,
            settings=settings,
        )
    except (GlossaryImportError, ConfigCasConflictError, ConfigValidationError, OSError) as exc:
        _error(str(exc))

    if as_json:
        _print(json.dumps(result.to_dict(), indent=2))
    else:
        key = "cli.glossary.dry_run_summary" if result.dry_run else "cli.glossary.imported_summary"
        _print(
            t(
                key,
                imported=result.imported_terms,
                added=result.added_terms,
                updated=result.updated_terms,
                total=result.total_terms,
            )
        )
    _log_completion("glossary.import", started)


@app.command(name="scan-secrets", help=t("cli.scan_secrets.help"))
def scan_secrets(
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
    output_format: str = typer.Option(
        "text",
        "--format",
        "-f",
        help="Output format (text, json, or sarif).",
    ),
) -> None:
    """Scan admitted vault notes for exposed secrets without revealing raw values."""
    from datacron.secret_scan import scan_vault_secrets  # noqa: PLC0415

    fmt = output_format.strip().lower()
    if fmt not in {"text", "json", "sarif"}:
        _error(f"Unknown format {output_format!r}. Expected 'text', 'json', or 'sarif'.")

    vault_root, settings = _bind_cli_vault(vault, memory_vault, require_existing=True)
    started = _log_invocation("scan_secrets", vault=str(vault_root), format=fmt)
    report = scan_vault_secrets(vault_root, settings=settings)
    if fmt == "json":
        _print(json.dumps(report.to_dict(), indent=2))
    elif fmt == "sarif":
        _print(json.dumps(report.to_sarif(), indent=2))
    else:
        _print(
            t(
                "cli.scan_secrets.summary",
                findings=report.finding_count,
                notes=report.scanned_notes,
            )
        )
        for item in report.findings:
            _print(f"  {item.rel_path}:{item.line} [{item.rule}] {item.snippet}")
    _log_completion("scan_secrets", started)
    if report.finding_count > 0:
        raise typer.Exit(code=1)


@app.command(help=t("cli.check.help"))
def check(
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
    output_format: str = typer.Option(
        "text",
        "--format",
        "-f",
        help="Output format (text, json, or sarif).",
    ),
    fail_on_secrets: bool = typer.Option(
        True,
        "--fail-on-secrets/--no-fail-on-secrets",
        help="Fail when exposed secrets are detected.",
    ),
    fail_on_stale: bool = typer.Option(
        False,
        "--fail-on-stale",
        help="Fail when stale or invalid-freshness notes are detected.",
    ),
    fail_on_broken_links: bool = typer.Option(
        False,
        "--fail-on-broken-links",
        help="Fail when broken wikilinks are detected.",
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Enable all failure gates (secrets, stale notes, and broken links).",
    ),
) -> None:
    """Run unified read-only CI quality checks (secrets, broken links, freshness)."""
    from datacron.quality_check import run_quality_check  # noqa: PLC0415

    fmt = output_format.strip().lower()
    if fmt not in {"text", "json", "sarif"}:
        _error(f"Unknown format {output_format!r}. Expected 'text', 'json', or 'sarif'.")

    vault_root, settings = _bind_cli_vault(vault, memory_vault, require_existing=True)
    started = _log_invocation("check", vault=str(vault_root), format=fmt, strict=strict)
    report = run_quality_check(
        vault_root,
        settings=settings,
        fail_on_secrets=fail_on_secrets or strict,
        fail_on_stale=fail_on_stale or strict,
        fail_on_broken_links=fail_on_broken_links or strict,
    )
    if fmt == "json":
        _print(json.dumps(report.to_dict(), indent=2))
    elif fmt == "sarif":
        _print(json.dumps(report.to_sarif(), indent=2))
    else:
        _print(
            t(
                "cli.check.summary",
                passed=report.passed,
                secrets=report.secret_count,
                broken=report.broken_link_count,
                stale=report.stale_count,
                invalid=report.invalid_freshness_count,
            )
        )
        for item in report.findings:
            _print(f"  [{item.level.upper()}] {item.rel_path}:{item.line} {item.message}")
    _log_completion("check", started)
    if not report.passed:
        raise typer.Exit(code=1)


@policy_app.command(name="validate", help=t("cli.policy.validate_help"))
def policy_validate(
    file_path: Path = typer.Argument(..., help="Path to an enterprise policy.yaml file."),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Emit structured JSON output instead of text.",
    ),
) -> None:
    """Validate an enterprise policy.yaml file fail-closed before deployment."""
    from datacron.core.policy import SystemPolicyError, load_system_policy  # noqa: PLC0415

    started = _log_invocation("policy.validate", path=str(file_path))
    try:
        resolved_path, loaded = load_system_policy(file_path)
        if loaded is None:
            raise SystemPolicyError(f"System policy file not found: {file_path}")
        if loaded.extra_secret_redaction_patterns:
            validate_secret_redaction_patterns(list(loaded.extra_secret_redaction_patterns))
    except (SystemPolicyError, ValueError, TypeError) as exc:
        if as_json:
            _print(json.dumps({"valid": False, "error": str(exc)}, indent=2))
            raise typer.Exit(code=1) from None
        _error(str(exc))

    payload = {
        "valid": True,
        "policy_path": str(resolved_path),
        "enforced": loaded.enforced_summary(),
    }
    if as_json:
        _print(json.dumps(payload, indent=2))
    else:
        _print(t("cli.policy.valid", path=resolved_path))
    _log_completion("policy.validate", started)


@policy_app.command(name="show", help=t("cli.policy.show_help"))
def policy_show(
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Emit structured JSON output instead of text.",
    ),
) -> None:
    """Show the currently active locked enterprise policy, if present."""
    from datacron.core.policy import SystemPolicyError, load_system_policy  # noqa: PLC0415

    started = _log_invocation("policy.show")
    try:
        policy_path, loaded = load_system_policy()
    except SystemPolicyError as exc:
        _error(str(exc))
    payload = {
        "active": loaded is not None,
        "policy_path": str(policy_path),
        "enforced": {} if loaded is None else loaded.enforced_summary(),
    }
    if as_json:
        _print(json.dumps(payload, indent=2))
    elif loaded is None:
        _print(t("cli.policy.inactive", path=policy_path))
    else:
        _print(t("cli.policy.active", path=policy_path))
        for key, value in loaded.enforced_summary().items():
            _print(f"  {key}: {value}")
    _log_completion("policy.show", started)


@policy_app.command(name="schema", help=t("cli.policy.schema_help"))
def policy_schema() -> None:
    """Emit the JSON Schema for enterprise policy.yaml files."""
    from datacron.core.policy import EnterprisePolicy  # noqa: PLC0415

    _print(json.dumps(EnterprisePolicy.model_json_schema(), indent=2))


@template_app.command(name="validate", help=t("cli.template.validate_help"))
def template_validate(
    file_path: Path = typer.Argument(..., help="Path to a YAML team setup template."),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Emit structured JSON output instead of text.",
    ),
) -> None:
    """Validate a shareable team onboarding template before versioning it."""
    from datacron.team_template import TeamTemplateError, load_team_template  # noqa: PLC0415

    started = _log_invocation("template.validate", path=str(file_path))
    try:
        loaded = load_team_template(file_path)
    except TeamTemplateError as exc:
        if as_json:
            _print(json.dumps({"valid": False, "error": str(exc)}, indent=2))
            raise typer.Exit(code=1) from None
        _error(str(exc))

    payload = {
        "valid": True,
        "template_path": str(file_path.expanduser().resolve()),
        "name": loaded.name,
        "preset": loaded.preset,
        "vault_config_keys": sorted(loaded.vault_config_values()),
    }
    if as_json:
        _print(json.dumps(payload, indent=2))
    else:
        _print(t("cli.template.valid", path=payload["template_path"]))
    _log_completion("template.validate", started)


@template_app.command(name="schema", help=t("cli.template.schema_help"))
def template_schema() -> None:
    """Emit the JSON Schema for team setup template YAML files."""
    from datacron.team_template import TeamTemplate  # noqa: PLC0415

    _print(json.dumps(TeamTemplate.model_json_schema(), indent=2))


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
        _load_vault_yaml(vault_root, settings=settings) or VaultConfig(),
    )


@ops_app.command(name="inspect")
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
        _error(f"Recovery inspection failed: {exc}")
    unexpected = writer.recovery_unexpected_entries
    if unexpected:
        noun = "entry" if len(unexpected) == 1 else "entries"
        _print(
            f"Recovery inspection: {len(unexpected)} unexpected {noun} block every write. "
            "With no Datacron writer running, inspect each one and move it out of the "
            ".datacron directory:"
        )
        for entry in unexpected:
            _print(f"  entry: {entry}")
    if not blocked:
        _print("Recovery inspection: no blocked operations.")
        _print("No changes made.")
        _log_completion("ops.inspect", started)
        return
    noun = "operation" if len(blocked) == 1 else "operations"
    _print(f"Recovery inspection: {len(blocked)} blocked {noun}")
    for item in blocked:
        _print(f"  operation_id: {item.operation_id}")
        _print(f"  rel_path: {item.rel_path}")
        _print(f"  reason: {item.reason}")
        _print(f"  expected_before_hash: {item.expected_before_hash or '<absent>'}")
        _print(f"  expected_after_hash: {item.expected_after_hash}")
        _print(f"  disk_hash: {item.disk_hash or '<absent>'}")
        restore_status = "available" if item.restore_before_available else "unavailable"
        adopt_status = "available" if item.adopt_disk_available else "unavailable"
        _print(f"  restore-before: {restore_status}")
        _print(f"  adopt-disk: {adopt_status}")
    _print("No changes made.")
    _log_completion("ops.inspect", started)


@ops_app.command(name="repair")
def ops_repair(
    operation_id: str = typer.Option(..., "--operation-id", help="Blocked operation ID."),
    action: _OpsRepairAction = typer.Option(..., "--action", help="Exact repair action."),
    expected_disk_hash: str = typer.Option(
        ...,
        "--expected-disk-hash",
        help="Exact disk SHA-256 copied from `datacron ops inspect`.",
    ),
    confirm: str | None = typer.Option(
        None,
        "--confirm",
        help="Repeat the exact operation ID to authorize the repair.",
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
        _error(f"Repair not confirmed. Pass --confirm {operation_id}")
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
        _error(f"Recovery repair refused: {exc}")
    if repaired.action == "restore-before":
        _print("Repair complete: restored exact before bytes.")
    else:
        _print("Repair complete: adopted current disk bytes.")
    _print(f"  operation_id: {repaired.operation_id}")
    _print(f"  repair_operation_id: {repaired.repair_operation_id}")
    _print(f"  rel_path: {repaired.rel_path}")
    _print(f"  before_hash: {repaired.before_hash}")
    _print(f"  after_hash: {repaired.after_hash}")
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
        return "none -- duplicate IDs are reported, never repaired automatically"
    sources = dict(violation.details)
    canonical = sources.get("sqlite") or sources.get("sidecar")
    frontmatter_id = sources.get("frontmatter")
    candidates: list[tuple[str, str]] = []
    if canonical and is_canonical_ulid(canonical):
        candidates.append(("adopt-index", canonical))
    if frontmatter_id and is_canonical_ulid(frontmatter_id):
        candidates.append(("adopt-frontmatter", frontmatter_id))
    if not candidates:
        return "none -- no source carries a canonical ULID"

    refusals: list[str] = []
    for action, note_id in candidates:
        claimants = _id_claimants(scan, violation.rel_path, note_id)
        if claimants:
            refusals.append(f"{note_id} is already carried by {', '.join(claimants)}")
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
    return f"none -- {'; '.join(refusals)}"


@ops_app.command(name="inspect-id")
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
    try:
        scan = scan_vault_read_only(
            vault_root,
            memory_root=settings.memory_root,
            extra_read_vaults=settings.extra_read_vaults,
        )
    except OSError as exc:
        _error(f"Identity inspection failed: {exc}")
    if not scan.id_violations:
        _print("Identity inspection: no ID divergences.")
        _print("No changes made.")
        _log_completion("ops.inspect-id", started)
        return
    content_hashes = dict(scan.content_hashes)
    noun = "divergence" if len(scan.id_violations) == 1 else "divergences"
    _print(f"Identity inspection: {len(scan.id_violations)} ID {noun}")
    for item in scan.id_violations:
        sources = dict(item.details)
        _print(f"  rel_path: {item.rel_path}")
        for source in _ID_SOURCES:
            _print(f"  {source}: {sources.get(source, '<absent>')}")
        _print(f"  classification: {item.classification}")
        _print(f"  content_hash: {content_hashes.get(item.rel_path, '<absent>')}")
        _print(
            f"  recommended action: "
            f"{_recommended_id_action(vault_root, scan, item, settings=settings)}"
        )
    _print("No changes made.")
    _log_completion("ops.inspect-id", started)


@ops_app.command(name="repair-id")
def ops_repair_id(
    rel_path: str = typer.Option(..., "--rel-path", help="Vault-relative note path."),
    action: _OpsRepairIdAction = typer.Option(..., "--action", help="Exact repair action."),
    expected_hash: str = typer.Option(
        ...,
        "--expected-hash",
        help="Exact note SHA-256 copied from `datacron ops inspect-id`.",
    ),
    confirm: str | None = typer.Option(
        None,
        "--confirm",
        help="Repeat the exact note path to authorize the repair.",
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
        _error(f"Repair not confirmed. Pass --confirm {rel_path}")
    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    started = _log_invocation(
        "ops.repair-id",
        vault=str(vault_root),
        rel_path=rel_path,
        action=action.value,
    )
    try:
        outcome = asyncio.run(
            _repair_note_id(vault_root, settings, rel_path, action, expected_hash)
        )
    except _PartialIdRepairError as exc:
        # Reached only after durable state has already changed. Calling this a
        # refusal would send the operator away believing the vault is untouched.
        _error(f"Identity repair applied in part: {exc}")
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
        _error(f"Identity repair refused: {exc}")
    _print(f"Identity repair complete: adopted the {outcome.action.removeprefix('adopt-')} ID.")
    _print(f"  rel_path: {outcome.rel_path}")
    _print(f"  note_id: {outcome.note_id}")
    for source, value in outcome.previous:
        _print(f"  previous {source}: {value}")
    _print(f"  content_hash: {outcome.content_hash}")
    _print(f"  note rewritten: {'yes' if outcome.note_rewritten else 'no'}")
    _print(f"  sidecar realigned: {'yes' if outcome.sidecar_realigned else 'no'}")
    _print(
        f"  indexed id: {outcome.index_before or '<absent>'} -> {outcome.index_after or '<absent>'}"
    )
    _print(f"  id_mismatches: {outcome.mismatches_before} -> {outcome.mismatches_after}")
    if outcome.mismatches_after >= outcome.mismatches_before:
        _error(
            "Identity repair did not clear the divergence; "
            "re-run `datacron ops inspect-id` before any further write."
        )
    _log_completion("ops.repair-id", started)


def _resolve_id_violation(
    scan: ReliabilityScan,
    rel_path: str,
) -> tuple[ReliabilityViolation, dict[str, str]]:
    """Return the divergence recorded for ``rel_path`` or refuse explicitly."""
    for violation in scan.id_violations:
        if violation.rel_path == rel_path:
            if violation.classification != "mismatch":
                raise ValueError(
                    f"{rel_path} carries a duplicate ID, not a mismatch; "
                    "duplicates are reported, never repaired automatically"
                )
            return violation, dict(violation.details)
    raise ValueError(f"no ID divergence recorded for {rel_path}; nothing to repair")


def _canonical_id_for_action(
    action: _OpsRepairIdAction,
    sources: dict[str, str],
) -> tuple[str, str]:
    """Return the source label and the ID the requested action adopts."""
    if action is _OpsRepairIdAction.ADOPT_FRONTMATTER:
        target = sources.get("frontmatter")
        if target is None:
            raise ValueError("the note carries no frontmatter ID to adopt")
        return "frontmatter", target
    target = sources.get("sqlite") or sources.get("sidecar")
    if target is None:
        raise ValueError("no canonical index or sidecar ID is available to adopt")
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
            f"{note_id} is already carried by {', '.join(claimants)}; adopting it here "
            "would evict that note from the index. Resolve the duplicate first."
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
        raise ValueError(f"cannot read migrated ID sidecar {migrated}: {exc}") from exc
    recorded = payload.get(rel_path)
    if recorded is not None and recorded != note_id:
        raise ValueError(
            f"migrated sidecar {migrated} still maps {rel_path} to {recorded}; "
            "resolve or remove that entry before repairing the identity"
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
    reader = build_configured_reader(vault_root, settings=active_settings)
    chunker = MarkdownChunker(max_tokens=active_settings.chunk_max_tokens)
    store = SQLiteFTS5Store(term_map=config.query_expansion, archive_tags=config.archive_tags)
    await store.open(db_path)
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
                f"the note now carries {note_id}, but the sidecar could not be "
                f"updated: {exc}. Re-run this command to finish the repair."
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
            f"the note repair and any required sidecar realignment completed for {note_id}, "
            f"but the index could not be realigned: {exc}. Re-run this command once the index "
            "is free, or run `datacron reindex` with MCP servers stopped."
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
        raise ValueError("--expected-hash is required")
    rel_path = rel_path.strip().replace("\\", "/")
    scan = scan_vault_read_only(
        vault_root,
        memory_root=settings.memory_root,
        extra_read_vaults=settings.extra_read_vaults,
    )
    mismatches_before = len(scan.id_violations)
    _violation, sources = _resolve_id_violation(scan, rel_path)
    label, note_id = _canonical_id_for_action(action, sources)
    if not is_canonical_ulid(note_id):
        raise ValueError(
            f"{label} ID {note_id} is not a canonical 26-character Crockford ULID; "
            "adopting it would propagate a malformed identity"
        )
    _assert_id_is_unclaimed(scan, rel_path, note_id)
    _assert_migrated_sidecar_agrees(vault_root, rel_path, note_id, settings=settings)

    content_hash = dict(scan.content_hashes).get(rel_path)
    if content_hash != cleaned_hash:
        raise WriteConflictError("note changed since inspection (hash mismatch); re-read and retry")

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
            raise _PartialIdRepairError(
                "the note rewrite completed, but sidecar and index realignment stopped: "
                f"{exc}. Re-run `datacron ops inspect-id` before any further repair."
            ) from exc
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
                raise WriteConflictError(
                    "identity sources changed since inspection; re-read and retry"
                )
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
    from datacron.indexing.ripgrep import ripgrep_available  # noqa: PLC0415

    if ripgrep_available(settings.ripgrep_path):
        return f"ripgrep ({settings.ripgrep_path})"
    return (
        f"indexed fallback - ripgrep not found ({settings.ripgrep_path}); "
        "install it or set DATACRON_RIPGREP_PATH to an absolute path"
    )


async def _index_status_label(db_path: Path) -> str:
    """Describe the index without touching it.

    The open is read-only on purpose. A writable open runs the schema migrations, so
    printing a note count would rename and refill the chunk table and rebuild the
    frontmatter pairs, under a write lock that a running `datacron mcp serve` contends
    with. Reporting state must not change it.
    """
    if not db_path.exists():
        return _INDEX_NOT_BUILT

    from datacron.indexing.fts5_store import SQLiteFTS5Store  # noqa: PLC0415

    store = SQLiteFTS5Store()
    try:
        await store.open(db_path, read_only=True)
        stats = await store.stats()
    except sqlite3.OperationalError as exc:
        # Raised before DatabaseError below: OperationalError is one of its subclasses,
        # and a busy or unauthorized file is not a corrupt one. Sending the operator to
        # `datacron reindex` for a lock points at the one remedy that cannot help.
        _LOGGER.warning("Cannot open the index at %s: %s", db_path, exc)
        return _INDEX_UNAVAILABLE
    except sqlite3.DatabaseError as exc:
        _LOGGER.warning("Index at %s is not readable as SQLite: %s", db_path, exc)
        return _INDEX_CORRUPT
    except OSError as exc:
        _LOGGER.warning("Cannot open the index at %s: %s", db_path, exc)
        return _INDEX_UNAVAILABLE
    finally:
        await store.close()

    if stats.note_count > 0:
        return f"built ({stats.note_count} notes, {stats.chunk_count} chunks)"
    return _INDEX_EMPTY


@app.command()
def index(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
) -> None:
    """Build or refresh the FTS5 index for the vault."""
    vault_root, settings = _bind_cli_vault(vault, memory_vault, require_existing=True)
    asyncio.run(_run_index(vault_root, drop_first=False, settings=settings))


@app.command()
def reindex(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
) -> None:
    """Build, validate, and atomically publish a complete FTS5 replacement."""
    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    asyncio.run(_run_index(vault_root, drop_first=True, settings=settings))


_REORGANIZE_DRY_RUN_HELP: Final[str] = (
    "Required. Report only: this release never moves, renames or rewrites a note."
)
_REORGANIZE_JSON_HELP: Final[str] = "Emit the stable machine-readable report instead of text."
_REORGANIZE_KIND_HELP: Final[str] = "Restrict the report to one deviation kind."
_REORGANIZE_FRESHNESS_HELP: Final[str] = (
    "Also list the state notes whose last_verified is missing or older than N days. "
    "Informative: the exit code is unchanged."
)
_REORGANIZE_FRESHNESS_BY_TYPE_HELP: Final[str] = (
    "Also list the governed notes that are stale, unverified or invalid under the "
    "review_after_days of their own rule. Informative: the exit code is unchanged."
)
_REORGANIZE_REQUIRES_DRY_RUN: Final[str] = (
    "datacron reorganize currently supports --dry-run only. Pass --dry-run explicitly: "
    "no other mode exists yet, and the flag must never become implicit."
)
_REORGANIZE_NO_CONFIG: Final[str] = "No .datacron/VAULT.yaml found under {vault_root}."
_REORGANIZE_BAD_KIND: Final[str] = "Unknown --kind {value!r}. Expected one of: {allowed}."
_REORGANIZE_BAD_VAULT: Final[str] = "Vault root is not a readable directory: {vault_root}."
_REORGANIZE_BAD_CONFIG: Final[str] = "Invalid organization configuration: {detail}"
_EXIT_DEVIATIONS_FOUND: Final[int] = 1
_EXIT_CONFIGURATION_ERROR: Final[int] = 2
_EXIT_USAGE_ERROR: Final[int] = 2
_PARAMETER_SOURCE_COMMAND_LINE: Final[str] = "COMMANDLINE"
_EXIT_SCRUB_ANOMALIES: Final[int] = 2


@app.command()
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
) -> None:
    """Measure how far the vault has drifted from the organization it declares.

    Read-only by construction. Exit code 0 means no deviation, 1 means the
    report is not empty, and 2 means the vault or its configuration could not
    be read -- so a non-empty report is detectable in CI without being an error.
    """
    from datacron.organization.planner import (  # noqa: PLC0415
        DeviationKind,
        OrganizationConfigurationError,
        plan_organization,
    )
    from datacron.organization.report import render_json, render_text  # noqa: PLC0415

    if not dry_run:
        typer.secho(_REORGANIZE_REQUIRES_DRY_RUN, fg=typer.colors.RED, err=True)
        raise typer.Exit(code=_EXIT_CONFIGURATION_ERROR)

    selected: DeviationKind | None = None
    if kind is not None:
        try:
            selected = DeviationKind(kind.strip().upper())
        except ValueError:
            allowed = ", ".join(item.value for item in DeviationKind)
            typer.secho(
                _REORGANIZE_BAD_KIND.format(value=kind, allowed=allowed),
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
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        _error(
            _REORGANIZE_BAD_CONFIG.format(detail=str(exc)),
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )
    if not vault_root.is_dir():
        _error(
            _REORGANIZE_BAD_VAULT.format(vault_root=vault_root),
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )

    try:
        config = _load_vault_yaml(vault_root, settings=settings)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        _error(
            _REORGANIZE_BAD_CONFIG.format(detail=str(exc)),
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )
    if config is None:
        if freshness_days is None and not freshness_by_type:
            _error(
                _REORGANIZE_NO_CONFIG.format(vault_root=vault_root),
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
        )
    except (OrganizationConfigurationError, OSError) as exc:
        _error(
            _REORGANIZE_BAD_CONFIG.format(detail=str(exc)),
            exit_code=_EXIT_CONFIGURATION_ERROR,
        )
    if selected is not None:
        plan = replace(
            plan,
            deviations=tuple(item for item in plan.deviations if item.kind is selected),
        )

    _print(render_json(plan) if as_json else render_text(plan))
    if plan.has_deviations:
        raise typer.Exit(code=_EXIT_DEVIATIONS_FOUND)


@app.command(name="scrub-init")
def scrub_init(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
) -> None:
    """Explicitly create configured integrity canaries without overwriting any."""
    vault_root, bound_settings = _bind_cli_vault(vault, memory_vault)
    settings = _maintenance_settings(vault_root, bound_settings)
    scope = SingleTenantVaultScope(vault_root, settings)
    sidecar_root = resolve_sidecar_root(vault_root, settings=settings)
    write_policy = WritePolicy(settings, probe_directory_durability(sidecar_root))
    try:
        result = initialize_canaries(vault_root, settings, scope, write_policy)
    except CanaryInitializationError as exc:
        _error(str(exc))
    _print(
        f"Integrity canaries ready at {vault_root}: "
        f"{result['created']} created, {result['existing']} unchanged"
    )


@app.command()
def scrub(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
) -> None:
    """Run one configured, resumable, alert-only integrity scrub window."""
    vault_root, settings = _bind_cli_vault(vault, memory_vault)
    try:
        state = asyncio.run(_run_scrub(vault_root, settings))
    except (OSError, ValueError) as exc:
        _error(t("cli.scrub.failed", detail=str(exc)))
    status = "critical" if state.anomalies else ("complete" if state.completed else "running")
    _print(
        f"Integrity scrub {status}: {state.checked_notes}/{state.total_notes} notes, "
        f"{len(state.anomalies)} anomalies, pass {state.pass_id}"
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
    from datacron.indexing.rebuild import rebuild_index_atomic  # noqa: PLC0415
    from datacron.indexing.reconcile import reconcile  # noqa: PLC0415

    active_settings = settings or _settings_for_cli_vault(get_settings(), vault_root)
    db_path = sidecar_index_db(vault_root, settings=active_settings)
    config = _load_vault_yaml_or_exit(vault_root, settings=active_settings) or VaultConfig()
    if drop_first:
        started = time.perf_counter()
        with _index_progress() as progress:
            rebuilt = await rebuild_index_atomic(
                vault_root,
                active_settings,
                config,
                progress=progress,
            )
        duration_ms = (time.perf_counter() - started) * 1000.0
        _print(
            f"Reindexed {rebuilt['reindexed_notes']} notes "
            f"into generation {rebuilt['generation']} at {db_path} ({duration_ms:.0f} ms)"
        )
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
            )
    finally:
        await store.close()

    duration_ms = (time.perf_counter() - started) * 1000.0
    _print(
        f"Indexed {stats['reindexed_notes']} notes "
        f"({stats['skipped_notes']} unchanged, {stats['deleted_notes']} removed) "
        f"into {db_path} ({duration_ms:.0f} ms)"
    )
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


@app.command(name="eval")
def eval_(
    questions: Path = typer.Option(
        ...,
        "--questions",
        exists=True,
        help="Path to an eval-questions YAML file.",
    ),
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
    memory_vault: Path | None = typer.Option(None, "--memory-vault", help=MEMORY_VAULT_HELP),
    pipeline: EvalPipeline = typer.Option(
        EvalPipeline.TOOL,
        "--pipeline",
        help="Retrieval layer to evaluate: tool or store.",
        case_sensitive=False,
    ),
    transport: EvalTransport = typer.Option(
        EvalTransport.IMPL,
        "--transport",
        help="Tool invocation transport: impl or e2e.",
        case_sensitive=False,
    ),
    save_baseline: bool = typer.Option(
        False,
        "--save-baseline",
        help="Save aggregate metrics as this vault's local baseline.",
    ),
    compare: bool = typer.Option(
        False,
        "--compare",
        help="Compare against the vault-local baseline and enforce regression gates.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit a machine-readable JSON report instead of the Rich table.",
    ),
) -> None:
    """Evaluate retrieval quality against the real MCP search pipeline."""
    if pipeline is EvalPipeline.STORE and transport is EvalTransport.E2E:
        raise typer.BadParameter("--transport e2e requires --pipeline tool")
    if save_baseline and compare:
        raise typer.BadParameter("--save-baseline and --compare are mutually exclusive")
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
        _print("No index found. Run `datacron index` first.")
        return 1

    questions = load_eval_questions(questions_path)
    config = _load_vault_yaml(vault_root, settings=settings) or VaultConfig()
    baseline = None
    if compare:
        try:
            baseline = load_baseline(vault_root)
        except FileNotFoundError:
            message = f"No eval baseline found at {baseline_path(vault_root)}."
            _print(json.dumps({"error": message}) if json_output else message)
            return 1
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
            report = await LocalEvalHarness(tool_search=search).run(
                questions,
                datacron_app,
                pipeline=pipeline,
                transport=transport,
                render=not json_output,
            )
    else:
        await store.open(db_path, read_only=not datacron_app.write_policy.writes_allowed)
        try:
            report = await LocalEvalHarness().run(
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
        for failure in report.failures:
            _print(f"Eval question failed: {failure}")
        _print(
            f"{len(report.failures)} question(s) failed; "
            f"{len(report.results)} measured. Refusing to report success."
        )
        return 1
    if report.summary.question_count == 0:
        # An empty question set is not a passing run. Saved as a baseline it is
        # worse than useless: every metric is zero, so no later run can regress
        # against it and --compare reports PASS for good. The run itself also
        # exited zero, so a question file that failed to load looked like a clean
        # evaluation.
        _print(
            "No questions were evaluated; refusing to report success or save a baseline. "
            "Check the question set path and its contents."
        )
        return 1
    saved_path = None
    if save_baseline_requested:
        save_baseline(report, vault_root, settings, config)
        saved_path = baseline_path(vault_root)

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
            _print(f"Baseline saved to {saved_path}")
    return 1 if comparison is not None and not comparison.passed else 0


def _print_baseline_comparison(comparison: BaselineComparison) -> None:
    """Print baseline deltas without importing eval models at CLI startup."""
    _print("Baseline deltas (current - baseline):")
    for metric, delta in comparison.deltas.items():
        _print(f"  {metric}: {delta:+.4f}")
    if not comparison.config_hash_matches:
        _print("Warning: baseline and current retrieval config hashes differ.")
    if not comparison.mode_matches:
        _print("Warning: baseline and current pipeline/transport modes differ.")
    if comparison.passed:
        _print(f"Regression check: PASS (tolerance {comparison.tolerance:.3f})")
    else:
        _print(
            "Regression check: FAIL - "
            f"{', '.join(comparison.regressions)} exceeded tolerance "
            f"{comparison.tolerance:.3f}"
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
        return apply_setup_preset(preset, plan, explicit_fields=explicit_fields)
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
            enable_write=bool(enable_write),
            read_only=read_only,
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
        return load_team_template(from_template)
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
        answer = typer.confirm(
            "Configure certified read-only mode?", default=bool(current_read_only)
        )
        resolved_read_only = _kept_or_answer(answer, current_read_only)
    if protocol_enabled or assume_yes:
        resolved_protocol = protocol_enabled
    else:
        _explain(_SetupPrompt.PROTOCOL)
        resolved_protocol = typer.confirm(
            "Install the Datacron memory protocol in detected client instructions?",
            default=False,
        )
    return resolved_read_only, resolved_protocol


@app.command()
def setup(
    vault: Path | None = typer.Option(
        None,
        "--vault",
        "-v",
        help="Vault root to set up. Prompted interactively if omitted.",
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
        help=f"MCP client to configure ({', '.join(CLIENT_CHOICES)}). 'all' auto-detects.",
    ),
    scope: str | None = typer.Option(
        None,
        "--scope",
        help=f"For --client all, config scope ({', '.join(INSTALL_SCOPE_CHOICES)}).",
    ),
    enable_write: bool | None = typer.Option(
        None,
        "--enable-write/--no-write",
        help=(
            "Enable the confined write tools on a subfolder, or remove an existing "
            "write allowlist. Omitted, a rerun keeps what the client config holds."
        ),
    ),
    write_path: Path | None = typer.Option(
        None,
        "--write-path",
        help="Write-allowlisted directory (implies --enable-write).",
    ),
    machine_wide_write: bool = typer.Option(
        False,
        "--machine-wide-write",
        help="Apply the write allowlist to the user environment for future clients.",
    ),
    durability: str | None = typer.Option(
        None,
        "--durability",
        help="Durability mode (best-effort or strict).",
    ),
    runbook_vault: Path | None = typer.Option(
        None,
        "--runbook-vault",
        help=(
            "Folder of the vault that holds runbooks, one sub-folder per project; "
            "runbook_capture creates and fills runbooks there and nowhere else. "
            "Omitted, a rerun keeps what the client config holds."
        ),
    ),
    tool_profile: str | None = typer.Option(
        None,
        "--tool-profile",
        help=(
            f"MCP tool profile ({', '.join(sorted(VALID_TOOL_PROFILES))}). "
            "Omitted, a rerun keeps what the client config holds."
        ),
    ),
    read_only: bool | None = typer.Option(
        None,
        "--read-only/--no-read-only",
        help=(
            "Configure the server for certified read-only mode, or remove it. "
            "Omitted, a rerun keeps what the client config holds."
        ),
    ),
    build_index: bool = typer.Option(
        True,
        "--index/--no-index",
        help="Build the search index during setup.",
    ),
    reset: bool = typer.Option(
        False,
        "--reset",
        help=(
            "Reset all VAULT.yaml settings and the generated index before setup; "
            "notes, identities, and audit data are preserved."
        ),
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Overwrite an existing .datacron/VAULT.yaml.",
    ),
    assume_yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Accept defaults for every unspecified option; no prompts.",
    ),
    protocol_enabled: bool = typer.Option(
        False,
        "--protocol",
        help="Install the Datacron memory protocol into detected client instructions.",
    ),
    preset: str | None = typer.Option(
        None,
        "--preset",
        help="Optional enterprise preset (enterprise-readonly or team-runbook).",
    ),
    from_template: Path | None = typer.Option(
        None,
        "--from-template",
        help=t("cli.setup.from_template_help"),
    ),
) -> None:
    """Guided end-to-end setup: initialize, wire an MCP client, and index.

    Runs interactively by default, asking for the vault location and each
    option not supplied as a flag. With ``--reset``, the generated index and
    all custom ``VAULT.yaml`` settings are removed, then setup recreates them.
    The index is rebuilt unless ``--no-index`` leaves its recreated directory
    empty. Note identities, audit data, sidecar logs, and Markdown files remain
    unchanged. Pass ``--yes`` for an unattended run that accepts the defaults,
    or provide flags to script the whole setup.
    """
    started = _log_invocation("setup", assume_yes=assume_yes)
    template = _load_cli_team_template(from_template)
    eff_preset = _coalesce_option(preset, None if template is None else template.preset)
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

    resolved_vault = _prompt_vault(vault, assume_yes)
    resolved_memory_vault = _prompt_memory_vault(
        memory_vault,
        vault_root=resolved_vault,
        dual_vault=dual_vault,
        assume_yes=assume_yes,
        single_vault=single_vault,
    )
    resolved_runbook_vault = _prompt_runbook_vault(runbook_vault, assume_yes=assume_yes)
    if reset and not assume_yes:
        _explain(_SetupPrompt.RESET)
        if not typer.confirm(
            "Reset Datacron configuration and generated index for this vault?",
            default=False,
        ):
            _print("Reset cancelled; nothing changed.")
            _log_completion("setup", started)
            return
    resolved_client = _prompt_client(client, assume_yes)
    resolved_scope = _prompt_scope(scope, resolved_client, assume_yes)
    resolved_durability = _prompt_durability(eff_durability, assume_yes)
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
        resolved_write_paths,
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
    )
    plan = _apply_cli_setup_preset(
        eff_preset,
        plan,
        durability=eff_durability,
        tool_profile=eff_tool_profile,
        enable_write=eff_enable_write,
        write_path=write_path,
        read_only=eff_read_only,
        runbook_vault=runbook_vault,
    )

    from datacron.installers.claude_desktop import ClaudeDesktopConfigError  # noqa: PLC0415

    try:
        result = asyncio.run(run_setup(plan))
    except (ResetGuardError, ResetExecutionError, ValueError, NotADirectoryError) as exc:
        _error(str(exc))
    except ClaudeDesktopConfigError as exc:
        # Raised when datacron-mcp cannot be located for the claude-code snippet,
        # after the vault was already initialized; it used to end in a traceback.
        _error(f"Could not resolve the datacron-mcp command: {exc}")

    clients_failed = bool(result.client_errors) or any(
        not outcome.installed for outcome in result.client_installs
    )
    _render_setup_result(result, failed=clients_failed)
    protocol_failed = False
    if resolved_protocol:
        protocol_outcomes = _install_setup_protocol(
            resolved_client,
            resolved_scope,
            project_dir=Path.cwd().resolve(),
        )
        protocol_failed = _render_protocol_outcomes(protocol_outcomes, operation="install")
    _log_completion("setup", started)
    if protocol_failed or clients_failed:
        raise typer.Exit(code=1)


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
        help=f"For --client all, config scope ({', '.join(INSTALL_SCOPE_CHOICES)}).",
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
    from datacron.migration import MigrationError, migrate_vault_to_dual  # noqa: PLC0415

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
        _error(f"Unknown client {client!r}. Expected one of {list(CLIENT_CHOICES)}.")
    if scope not in INSTALL_SCOPE_CHOICES:
        _error(f"Unknown scope {scope!r}. Expected one of {list(INSTALL_SCOPE_CHOICES)}.")
    # Omitted, the write choice keeps what the client entry for this vault holds: the
    # migration rewrites that entry, and a default of "enable" granted write access to
    # a client that never had it.
    resolved_enable_write = enable_write
    if resolved_enable_write is None:
        current = existing_client_settings(vault_root, client, scope)
        resolved_enable_write = bool(current[0]) if current is not None else False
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
                enable_write=resolved_enable_write,
                settings=settings,
            )
        )
    except (MigrationError, NotADirectoryError, OSError, ValueError) as exc:
        _error(str(exc))

    state_label = (
        t("cli.migrate_memory.state_cleaned")
        if outcome.source_cleaned
        else t("cli.migrate_memory.state_kept")
    )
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
    if not outcome.source_cleaned:
        _print(t("cli.migrate_memory.follow_up_source"))
    _log_completion("migrate_memory", started)
    if outcome.client_errors:
        for err_msg in outcome.client_errors:
            typer.secho(f"  error: {err_msg}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)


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
        )
    except TypeError:
        _error(t("cli.migrate_memory.cleanup_only_unsupported"))
    try:
        outcome = asyncio.run(pending)
    except (MigrationError, NotADirectoryError, OSError, ValueError) as exc:
        _error(str(exc))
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
        _error(
            f"Refusing to use the user profile root as a vault ({vault_root}). "
            "Create a dedicated directory and pass it with --vault."
        )
    return vault_root


def _prompt_memory_vault(
    memory_vault: Path | None,
    *,
    vault_root: Path,
    dual_vault: bool,
    assume_yes: bool,
    single_vault: bool = False,
) -> Path | None:
    """Resolve an explicit, environment-configured, or interactively prompted memory vault root.

    The environment memory root follows the MCP server's rule: it is adopted unless
    DATACRON_VAULT_ROOT names another vault. ``single_vault`` is an explicit opt-out.
    """
    if single_vault:
        if memory_vault is not None or dual_vault:
            _error(t("cli.setup.single_vault_conflict"))
        return None
    if memory_vault is not None:
        return _guard_vault_target(memory_vault.expanduser().resolve())
    settings = get_settings()
    env_memory = _settings_for_cli_vault(settings, vault_root).memory_root
    if env_memory is not None:
        return _guard_vault_target(env_memory.expanduser().resolve())
    if not dual_vault or assume_yes:
        return None
    _explain(_SetupPrompt.MEMORY_VAULT)
    answer = typer.prompt(t("cli.setup.memory_vault_prompt"), default="").strip()
    if not answer:
        return None
    return _guard_vault_target(Path(answer).expanduser().resolve())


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
        if sidecar_vault_config(cwd).exists():
            return _guard_vault_target(cwd)
        _error(
            "Non-interactive setup (--yes) needs an explicit vault. Pass --vault, "
            "set DATACRON_VAULT_ROOT, or run from a directory that already "
            "contains .datacron/VAULT.yaml."
        )
    _explain(_SetupPrompt.VAULT)
    answer = typer.prompt("Vault path", default=str(Path.cwd()))
    return _guard_vault_target(Path(answer).expanduser().resolve())


def _prompt_client(client: str | None, assume_yes: bool) -> str:
    if client is not None:
        if client not in CLIENT_CHOICES:
            _error(f"Unknown client {client!r}. Expected one of {list(CLIENT_CHOICES)}.")
        return client
    if assume_yes:
        return CLIENT_ALL
    _explain(_SetupPrompt.CLIENT)
    answer: str = typer.prompt(
        "MCP client",
        default=CLIENT_ALL,
        type=click.Choice(list(CLIENT_CHOICES)),
    )
    return answer


def _prompt_scope(scope: str | None, client: str, assume_yes: bool) -> str:
    if scope is not None:
        if scope not in INSTALL_SCOPE_CHOICES:
            _error(f"Unknown scope {scope!r}. Expected one of {list(INSTALL_SCOPE_CHOICES)}.")
        return scope
    if client != CLIENT_ALL or assume_yes:
        return INSTALL_SCOPE_BOTH
    _explain(_SetupPrompt.SCOPE)
    answer: str = typer.prompt(
        "Install scope",
        default=INSTALL_SCOPE_BOTH,
        type=click.Choice(list(INSTALL_SCOPE_CHOICES)),
    )
    return answer


def _prompt_durability(durability: str | None, assume_yes: bool) -> str:
    if durability is not None:
        return durability
    if assume_yes:
        return DEFAULT_DURABILITY_MODE
    _explain(_SetupPrompt.DURABILITY)
    answer: str = typer.prompt(
        "Durability mode",
        default=DEFAULT_DURABILITY_MODE,
        type=click.Choice(sorted(VALID_DURABILITY_MODES)),
    )
    return answer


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
            _error("--write-path cannot be combined with --no-write.")
        return True, [write_path.expanduser().resolve()]
    if enable_write is not None:
        if not enable_write:
            return False, []
        return True, _prompt_write_paths(vault_root, assume_yes, memory_root=memory_root)
    if assume_yes:
        return None, []
    _explain(_SetupPrompt.WRITE)
    _explain_current(current_write)
    answer = typer.confirm(
        "Let my AI assistants write notes (in 3 dedicated subfolders only)?",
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
        return default_paths
    default_value = os.pathsep.join(str(path) for path in default_paths)
    _explain(
        _SetupPrompt.WRITE_PATHS,
        default_paths=", ".join(DEFAULT_WRITE_SUBFOLDERS),
    )
    answer = typer.prompt(
        f"Write-allowlisted directories (separate with {os.pathsep!r})",
        default=default_value,
    )
    paths = [part.strip() for part in answer.split(os.pathsep) if part.strip()]
    if not paths:
        _error("At least one write-allowlisted directory is required.")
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
            _error("--machine-wide-write requires --enable-write or --write-path.")
        return False, False
    if not requested:
        if assume_yes:
            return False, False
        _explain(_SetupPrompt.MACHINE_WIDE_WRITE)
        requested = typer.confirm(
            "Remember this permission for AI assistants installed later?",
            default=False,
        )
    if not requested:
        return False, False

    current = get_user_write_env()
    requested_value = os.pathsep.join(str(path) for path in write_paths)
    replace = False
    if current is not None:
        _print(f"Current user write allowlist: {current}")
        if current != requested_value:
            if assume_yes:
                _print("Existing user write allowlist differs; keeping it unchanged.")
            else:
                _explain(_SetupPrompt.REPLACE_WRITE_ENV)
                replace = typer.confirm(
                    "Replace the existing user write allowlist?",
                    default=False,
                )
    return True, replace


def _render_machine_write_env(result: SetupResult) -> None:
    """Render the user-environment outcome without obscuring setup's main summary."""
    env_result = result.machine_write_env
    if env_result is None:
        return
    if env_result.action == "preserved":
        _print(f"  user env:   kept existing -> {env_result.effective_value}")
        if env_result.export_command is not None:
            _print("  user env:   add this line to your shell profile:")
            _print(env_result.export_command)
    elif env_result.action == "unchanged":
        _print(f"  user env:   already set -> {env_result.effective_value}")
    elif env_result.action == "manual-export":
        _print("  user env:   add this line to your shell profile:")
        _print(env_result.export_command or "")
    else:
        _print(f"  user env:   {env_result.action} -> {env_result.effective_value}")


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
    return "" if applied else "  (requested; no client config was written)"


def _render_tool_profile(result: SetupResult, suffix: str) -> None:
    """Report the tool profile and runbook vault the written configs hold, preserved ones too."""
    if result.tool_profile is not None:
        _print(f"  tools:      {result.tool_profile}{suffix}")
    if result.runbook_vault_path is not None:
        _print(f"  runbooks:   {result.runbook_vault_path}{suffix}")


def _render_unapplied_action(result: SetupResult, suffix: str) -> None:
    """Say what to do when the run had nowhere to put the settings it chose."""
    if not suffix or not (result.write_paths or result.read_only):
        return
    _print(
        "  action:     set DATACRON_WRITE_PATHS, DATACRON_READ_ONLY and "
        "DATACRON_DURABILITY yourself, or rerun with a client"
    )


def _render_setup_problems(result: SetupResult) -> None:
    """Print client configurations that failed, then non-fatal warnings."""
    for client_error in result.client_errors:
        typer.secho(f"  error: {client_error}", fg=typer.colors.RED, err=True)
    for warning in result.warnings:
        typer.secho(f"  warning: {warning}", fg=typer.colors.YELLOW, err=True)


def _render_setup_result(result: SetupResult, *, failed: bool = False) -> None:
    _print("")
    _print("Datacron setup finished with errors." if failed else "Datacron setup complete.")
    _print(f"  vault:      {result.bootstrap.vault_path}")
    if result.memory_vault_path is not None:
        _print(f"  memory:     {result.memory_vault_path}")
    if result.reset_result is not None:
        config_status = "removed" if result.reset_result.config_removed else "not present"
        index_status = "removed" if result.reset_result.index_removed else "not present"
        _print(f"  reset:      config {config_status} / index {index_status}")
    if result.indexed_notes is not None:
        _print(f"  indexed:    {result.indexed_notes} notes")
    elif result.index_error is not None:
        _print(f"  index:      deferred - {result.index_error}")
        _print("  action:     run `datacron index` when indexing is available")
    else:
        _print("  index:      skipped (--no-index)")
    suffix = _unapplied_suffix(result)
    if result.write_paths:
        _print(
            f"  writing:    enabled -> "
            f"{os.pathsep.join(str(path) for path in result.write_paths)}{suffix}"
        )
    else:
        _print("  writing:    disabled")
    _render_machine_write_env(result)
    _print(f"  durability: {result.durability}{suffix}")
    _render_tool_profile(result, suffix)
    _print(f"  read-only:  {'yes' if result.read_only else 'no'}{suffix}")
    _render_unapplied_action(result, suffix)
    if result.client_config_path is not None:
        _print(f"  client:     {result.client_config_path}")
        _print("Restart Claude Desktop for the change to take effect.")
    if result.stdio_config is not None:
        _print("")
        _print("Add this server to your Claude Code (stdio) MCP config:")
        _print(result.stdio_config)
    if result.client_installs:
        _print("")
        _print("MCP clients registered:")
        for outcome in result.client_installs:
            mark = "ok " if outcome.installed else "err"
            detail = "" if outcome.installed else f" - {outcome.detail}"
            _print(
                f"  [{mark}] {outcome.display_name} ({outcome.scope}): "
                f"{outcome.config_path}{detail}"
            )
    _render_setup_problems(result)
    if result.machine_write_env is not None:
        _print("Restart all already-open MCP clients to inherit the user environment.")
    _print("Verify from your client with get_health, or run `datacron status`.")


@app.command()
def unregister(
    client: str | None = typer.Option(
        CLIENT_ALL,
        "--client",
        help="Client identifier to clean, or all (default).",
    ),
    scope: str | None = typer.Option(
        INSTALL_SCOPE_BOTH,
        "--scope",
        help=f"Config scope ({', '.join(INSTALL_SCOPE_CHOICES)}); defaults to both.",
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
        help="Remove entries without confirmation.",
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
            f"Unknown client {resolved_client!r}. Expected 'all' or one of {list(ALL_CLIENT_IDS)}."
        )
    if resolved_scope not in INSTALL_SCOPE_CHOICES:
        _error(f"Unknown scope {resolved_scope!r}. Expected one of {list(INSTALL_SCOPE_CHOICES)}.")

    scopes = _scopes_for(resolved_scope)
    project_dir: Path | None = None
    if SCOPE_PROJECT in scopes:
        project_dir = _resolve_vault_root(vault, get_settings())

    include = None if resolved_client == CLIENT_ALL else (resolved_client,)
    targets = discover_unregistration_targets(
        scopes=scopes,
        project_dir=project_dir,
        include=include,
    )
    if not targets:
        _print("No client config found; nothing to unregister.")
        _log_completion("unregister", started)
        return

    if not assume_yes and not typer.confirm(
        f"Remove Datacron from {len(targets)} client config(s)?",
        default=True,
    ):
        _print("Aborted; nothing changed.")
        _log_completion("unregister", started)
        return

    outcomes = unregister_targets(targets)
    _print("MCP client configs:")
    for outcome in outcomes:
        mark = "ok " if outcome.successful else "err"
        state = (
            "removed"
            if outcome.changed
            else "already unregistered"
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


@protocol_app.command("status")
def protocol_status_command(
    client: str = typer.Option(PROTOCOL_ALL, "--client", help="Client identifier or all."),
    scope: str = typer.Option(SCOPE_USER, "--scope", help="user or project"),
    project: Path | None = typer.Option(None, "--project", help="Project root."),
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


@protocol_app.command("install")
def protocol_install(
    client: str = typer.Option(
        PROTOCOL_ALL,
        "--client",
        help=(f"Client identifier ({', '.join(PROTOCOL_CLIENT_IDS)}), or all detected clients."),
    ),
    scope: str = typer.Option(
        SCOPE_USER,
        "--scope",
        help=f"Protocol target scope ({', '.join(INSTALL_SCOPE_CHOICES)}).",
    ),
    project: Path | None = typer.Option(
        None,
        "--project",
        help="Code project root for project-scope protocol targets; defaults to cwd.",
    ),
) -> None:
    """Install or refresh the marked Datacron memory protocol block."""
    started = _log_invocation("protocol.install", client=client, scope=scope, project=project)
    try:
        scopes, project_dir = _resolve_protocol_scopes(scope, project)
        outcomes: list[ProtocolInstallOutcome] = []
        for concrete_scope in scopes:
            outcomes.extend(
                install_memory_protocol(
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


@protocol_app.command("uninstall")
def protocol_uninstall(
    client: str = typer.Option(
        PROTOCOL_ALL,
        "--client",
        help=(f"Client identifier ({', '.join(PROTOCOL_CLIENT_IDS)}), or all relevant clients."),
    ),
    scope: str = typer.Option(
        SCOPE_USER,
        "--scope",
        help=f"Protocol target scope ({', '.join(INSTALL_SCOPE_CHOICES)}).",
    ),
    project: Path | None = typer.Option(
        None,
        "--project",
        help="Code project root for project-scope protocol targets; defaults to cwd.",
    ),
) -> None:
    """Remove only the marked Datacron memory protocol block."""
    started = _log_invocation("protocol.uninstall", client=client, scope=scope, project=project)
    try:
        scopes, project_dir = _resolve_protocol_scopes(scope, project)
        outcomes: list[ProtocolInstallOutcome] = []
        for concrete_scope in scopes:
            outcomes.extend(
                uninstall_memory_protocol(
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
            f"Unknown protocol scope {scope!r}. Expected one of {list(INSTALL_SCOPE_CHOICES)}."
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
            _print(
                "  warning:    project scope resolved to your home directory; "
                "a project rule written there collides with the user-scope one. "
                "Pass --project <path> to the code project you mean."
            )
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
            install_memory_protocol(
                protocol_client,
                project_dir=project_dir if concrete_scope == SCOPE_PROJECT else None,
                scope=concrete_scope,
            )
        )
    return outcomes


def _render_protocol_outcomes(
    outcomes: list[ProtocolInstallOutcome],
    *,
    operation: str,
) -> bool:
    """Render protocol instruction outcomes and return whether any failed."""
    if not outcomes:
        if operation == "install":
            _print("No supported clients detected; protocol instructions were not installed.")
        else:
            _print("No supported client instruction files found; nothing to uninstall.")
        return False

    _print("Protocol client instructions:")
    for outcome in outcomes:
        if outcome.skipped:
            target = f"{outcome.instruction_path} - " if outcome.instruction_path else ""
            _print(f"  [skip] {outcome.display_name}: {target}{outcome.detail}")
            if outcome.manual_instructions:
                for line in outcome.manual_instructions.splitlines():
                    _print(f"         {line}" if line else "")
            continue
        mark = "ok " if outcome.successful else "err"
        path = outcome.instruction_path or "n/a"
        message = f"  [{mark}] {outcome.display_name}: {path} - {outcome.detail}"
        if outcome.successful:
            _print(message)
        else:
            typer.secho(message, fg=typer.colors.YELLOW, err=True)
    return any(not outcome.successful for outcome in outcomes)


# ---------------------------------------------------------------------------
# `datacron mcp ...`
# ---------------------------------------------------------------------------


@mcp_app.command("serve")
def mcp_serve(
    vault: Path | None = typer.Option(None, "--vault", "-v", help=VAULT_ROOT_HELP),
) -> None:
    """Run the MCPServer stdio server.

    Reads MCP JSON-RPC messages from stdin and replies on stdout. The
    server exposes the registered read, write, and operational tools plus
    the three vault resources. Logs go to the configured FileLogger;
    stdout is reserved for the MCP framing protocol.
    """
    settings = get_settings()
    vault_root = _resolve_vault_root(vault, settings)
    if not vault_root.is_dir():
        typer.echo(f"Vault not found: {vault_root}", err=True)
        raise typer.Exit(code=1)
    _LOGGER.info("cli.mcp_serve starting (vault=%s)", vault_root)
    from datacron.mcp.server import run_stdio  # noqa: PLC0415

    try:
        asyncio.run(run_stdio(settings=settings, vault_root=vault_root))
    except RootTopologyError as exc:
        _LOGGER.error("cli.mcp_serve refused overlapping roots: %s", exc)
        _error(t("cli.config.invalid", detail=str(exc)))
    except FileNotFoundError as exc:
        _LOGGER.error("cli.mcp_serve vault unavailable: %s", exc)
        typer.echo(f"Vault not found: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    except KeyboardInterrupt:
        _LOGGER.info("cli.mcp_serve received KeyboardInterrupt; exiting cleanly")


@mcp_app.command("install")
def mcp_install(
    client: str = typer.Option(
        ...,
        "--client",
        help="Client identifier (claude-desktop).",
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
        help="Override the target config file (for testing or non-standard installs).",
    ),
) -> None:
    """Write the Datacron MCP server entry into a target client's config."""
    settings = get_settings()
    vault_root = _resolve_vault_root(vault, settings)

    if client != "claude-desktop":
        _error(f"Unknown client: {client!r}. Supported: claude-desktop.")

    from datacron.installers.claude_desktop import (  # noqa: PLC0415
        ClaudeDesktopConfigError,
        install_claude_desktop_config,
    )

    try:
        target = install_claude_desktop_config(vault_root, config_path=config_path)
    except ClaudeDesktopConfigError as exc:
        _error(f"Could not write Claude Desktop config: {exc}")

    _print(f"Wrote Datacron MCP entry to {target}")
    _print("Restart Claude Desktop for the change to take effect.")
    _LOGGER.info(
        "cli.mcp_install completed (client=%s vault=%s config=%s)",
        client,
        vault_root,
        target,
    )


@app.command("graph-health")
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
        help="Maximum number of top hub notes to report.",
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON output.",
    ),
) -> None:
    """Analyze wikilink integrity, orphan notes, hub notes, and cross-vault links."""
    from datacron.graph_health import analyze_vault_graph  # noqa: PLC0415

    vault_root, settings = _bind_cli_vault(vault_opt or vault_arg, memory_vault)
    try:
        report = asyncio.run(
            analyze_vault_graph(vault_root, settings=settings, hub_limit=hub_limit)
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


@app.command("compact-memory")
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
        help="Consolidate journal notes older than this number of days.",
    ),
    apply: bool = typer.Option(
        False,
        "--apply/--dry-run",
        help="Write monthly digests and tag compacted source journals (default: --dry-run).",
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON output.",
    ),
) -> None:
    """Consolidate historical _memory/journal/ notes into monthly archive digests."""
    from datacron.memory_compaction import compact_vault_memory  # noqa: PLC0415

    vault_root, settings = _bind_cli_vault(vault_opt or vault_arg, memory_vault)
    try:
        report = asyncio.run(
            compact_vault_memory(
                vault_root,
                settings=settings,
                older_than_days=older_than_days,
                dry_run=not apply,
            )
        )
    except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
        _error(str(exc))

    if as_json:
        _print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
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
    else:
        _print(
            t(
                "cli.compact_memory.applied_summary",
                compacted_count=report.compacted_count,
                digests_written=report.digests_written,
            )
        )
    for digest in report.digests_planned:
        _print(
            t(
                "cli.compact_memory.digest_item",
                digest_rel_path=digest.digest_rel_path,
                source_note_count=digest.source_note_count,
            )
        )


config_app = typer.Typer(
    name="config",
    help="Inspect or update .datacron/VAULT.yaml under Compare-And-Swap (CAS) protection.",
    no_args_is_help=True,
)
app.add_typer(config_app, name="config")


@config_app.command("get")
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
        help="Configuration target ('vault' or 'companion').",
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
    as_json: bool = typer.Option(
        False,
        "--json/--text",
        help="Emit machine-readable CAS configuration snapshot.",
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
        typer.echo(f"Error: Unknown --target {target!r}", err=True)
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


@config_app.command("set")
def config_set_cmd(
    values_json: str = typer.Option(
        ...,
        "--values-json",
        help="JSON object containing VAULT.yaml or Companion profile fields to write.",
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
        help="Configuration target ('vault' or 'companion').",
    ),
    memory_vault: Path | None = typer.Option(
        None,
        "--memory-vault",
        help=MEMORY_VAULT_HELP,
    ),
    expected_hash: str | None = typer.Option(
        None,
        "--expected-hash",
        help="Expected SHA-256 content_hash from `datacron config get`.",
    ),
    expect_absent: bool = typer.Option(
        False,
        "--expect-absent",
        help="Require target file not to exist before writing.",
    ),
    reset_invalid: bool = typer.Option(
        False,
        "--reset-invalid",
        help=t("cli.help.reset_invalid"),
    ),
    as_json: bool = typer.Option(
        False,
        "--json/--text",
        help="Emit machine-readable CAS configuration snapshot.",
    ),
) -> None:
    """Atomically write `.datacron/VAULT.yaml` or Companion profile with CAS verification."""
    from datacron.config_contract import (  # noqa: PLC0415
        EXIT_VALIDATION_ERROR,
        ConfigContractError,
        merge_companion_profile_values,
        read_companion_profile,
        write_companion_profile_cas,
        write_vault_config_cas,
    )

    clean_target = target.strip().lower()
    if clean_target not in {"vault", "companion"}:
        typer.echo(f"Error: Unknown --target {target!r}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION_ERROR)

    try:
        decoded = json.loads(values_json)
        if not isinstance(decoded, dict):
            raise ValueError("--values-json must decode to a JSON object")
    except (json.JSONDecodeError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION_ERROR) from exc

    if clean_target == "companion":
        current_comp = read_companion_profile()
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
            comp_snap = write_companion_profile_cas(
                merged_comp,
                expected_hash=comp_expected_hash,
                expect_absent=expect_absent,
            )
        except ConfigContractError as exc:
            typer.echo(f"Error: {exc}", err=True)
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
    try:
        snap = write_vault_config_cas(
            vault_root,
            decoded,
            settings=settings,
            expected_hash=expected_hash,
            expect_absent=expect_absent,
            allow_reset=reset_invalid,
        )
    except ConfigContractError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=exc.exit_code) from exc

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


@app.command("companion")
def companion_cmd(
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
    port: int = typer.Option(
        0,
        "--port",
        min=0,
        max=65535,
        help="Localhost TCP port (0 selects an ephemeral free port).",
    ),
    no_browser: bool = typer.Option(
        False,
        "--no-browser",
        help="Start the Companion server without opening a desktop window.",
    ),
) -> None:
    """Launch the Datacron Companion graphical control panel on 127.0.0.1."""
    from datacron.companion import (  # noqa: PLC0415
        create_companion_server,
        launch_companion_window,
    )
    from datacron.config_contract import (  # noqa: PLC0415
        ConfigContractError,
        merge_companion_profile_values,
        read_companion_profile,
        write_companion_profile_cas,
    )

    if vault is not None or memory_vault is not None:
        current = read_companion_profile()
        changes: dict[str, str] = {}
        if vault is not None:
            changes["vault_path"] = str(_guard_vault_target(vault.expanduser().resolve()))
            # An explicit vault without --memory-vault is a single-vault choice: keeping
            # the stored memory vault would go on syncing into it.
            changes["memory_vault_path"] = ""
        if memory_vault is not None:
            changes["memory_vault_path"] = str(
                _guard_vault_target(memory_vault.expanduser().resolve())
            )
        try:
            write_companion_profile_cas(
                merge_companion_profile_values(current, changes),
                expected_hash=current.content_hash,
            )
        except ConfigContractError as exc:
            _error(t("cli.companion.profile_not_saved", detail=str(exc)), exit_code=exc.exit_code)

    server, url, _token = create_companion_server(port=port)
    _print(t("cli.companion.launching", url=url))
    _print(t("cli.companion.press_ctrl_c"))
    if not no_browser:
        launch_companion_window(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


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
    vault_root = _resolve_vault_root(None, settings)
    _LOGGER.info("datacron-mcp script entry starting (vault=%s)", vault_root)
    from datacron.mcp.server import run_stdio  # noqa: PLC0415

    try:
        asyncio.run(run_stdio(settings=settings, vault_root=vault_root))
    except RootTopologyError as exc:
        _LOGGER.error("datacron-mcp refused overlapping roots: %s", exc)
        typer.echo(t("cli.config.invalid", detail=str(exc)), err=True)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        _LOGGER.info("datacron-mcp received KeyboardInterrupt; exiting cleanly")


if __name__ == "__main__":  # pragma: no cover
    app()
