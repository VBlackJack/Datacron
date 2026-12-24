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
"""The ``datacron export``, ``import`` and ``backup`` commands."""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import sqlite3
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Final, NoReturn, TextIO

import typer

from datacron.backup import (
    BackupError,
    Notice,
    powershell_quoted,
    printable,
    shows_as_is,
)
from datacron.backup import schedule as scheduler
from datacron.backup.archive import (
    MAX_TOTAL_BYTES,
    Manifest,
    Problem,
    archive_readable,
    git_repositories,
    holds_git,
    refused_for_length_alone,
)
from datacron.backup.destinations import (
    ONEDRIVE_SHORTCUT,
    Suggestion,
    check_destination,
    is_network_path,
    is_synced,
    mark_destination,
    require_marked,
    resolve_destination,
    same_volume,
    suggestions,
)
from datacron.backup.layout import (
    REASON_UNSAFE_NAME,
    VaultSources,
    discover_sources,
    ensure_writable,
    iter_history,
    iter_left_out,
    iter_taken_files,
    measure_files,
    memories_that_replaced,
    read_client_environments,
)
from datacron.backup.restore import ImportResult, import_archive, role_path
from datacron.backup.rotation import DAILY_KEPT, LOCAL_KEPT, WEEKLY_KEPT
from datacron.backup.runner import (
    KIND_DESTINATION,
    KIND_LOCAL,
    STATUS_BUSY,
    STATUS_NOT_DUE,
    RunOutcome,
    export_archive,
    export_target,
    record_failure,
    run_backup,
    verify_named_archive,
)
from datacron.backup.settings import (
    DEFAULT_INTERVAL_HOURS,
    MAX_INTERVAL_HOURS,
    ArchiveRecord,
    BackupProfile,
    local_backups_dir,
    profile_key,
    read_profiles,
    remove_profile,
    set_aside_unreadable_settings,
    update_profile,
)
from datacron.backup.status import (
    BEFORE_START_PARAM,
    BackupStatus,
    describe_emptied,
    describe_last_error,
    failure_of,
    forget_refusal,
    late_after_hours,
    status_of,
)
from datacron.backup_health import configure_command as configure_backup_command
from datacron.backup_health import former_backups, remove_command
from datacron.cli_help import MEMORY_VAULT_HELP, VAULT_ROOT_HELP
from datacron.cli_locale import cli_locale
from datacron.cli_locale import ct as t
from datacron.cli_support import (
    EXIT_FAILURE,
    EXIT_USAGE_ERROR,
    bind_cli_vault,
    command_lines,
    confirm,
    fail,
    stopping_on_abort,
)
from datacron.config_contract import HASH_ABSENT
from datacron.core.config import (
    SIDECAR_DIR_NAME,
    Settings,
    VaultConfig,
    enforce_system_policy,
    get_settings,
    load_vault_config,
    named_configuration_error_detail,
    unresolved_home_setting,
)
from datacron.core.logger import get_logger
from datacron.core.paths import (
    is_over_path_limit,
    is_within,
    long_paths_off,
    openable_path,
    sidecar_index_db,
    sidecar_vault_config,
    strip_extended_length_prefix,
    strip_prefix_from_error,
)
from datacron.core.security import SecretRedactor
from datacron.core.vault_writer import VaultLockBusyError
from datacron.indexing.rebuild import longest_rebuild_path, rebuild_index_atomic
from datacron.installers.env_merge import ENV_MEMORY_ROOT, ENV_VAULT_ROOT
from datacron.secret_scan import read_bounded_note_bytes, scan_note_bytes_for_secrets
from datacron.setup_wizard import (
    CLIENT_CHOICES,
    CLIENT_NONE,
    INSTALL_SCOPE_BOTH,
    SetupPlan,
    default_write_paths,
    run_setup,
)

if sys.platform == "win32":
    import msvcrt

__all__ = ["refuse_backup_run", "register_backup_commands"]

# Replaced by tests so that no command ever reaches the real task scheduler.
_SCHEDULE_RUNNER: scheduler.Runner | None = None
_CONFIGURE_COMMAND: Final[tuple[str, ...]] = ("datacron", "backup", "configure", "--destination")
_INCLUDE_DOCS_COMMAND: Final[tuple[str, ...]] = (
    "datacron",
    "backup",
    "configure",
    "--include-docs",
)
# Distinct from a failure: an archive exists, and something is missing from it.
_LOGGER = get_logger("cli.backup")
EXIT_BACKUP_INCOMPLETE: Final[int] = 3
# Another run held the vault: nothing was written, and nothing failed.
EXIT_BACKUP_BUSY: Final[int] = 4
_INDEX_PATH_TOO_LONG: Final[str] = "backup.notice.index_path_too_long"
_PRINTED_CLIENT: Final[str] = "all"
_PRINTED_SCOPE: Final[str] = "user"
_SIZE_UNITS: Final[tuple[str, ...]] = ("bytes", "kilobytes", "megabytes", "gigabytes")
_SIZE_STEP: Final[int] = 1024
_NOTE_SUFFIX: Final[str] = ".md"
# Markdown found in these folders is the tooling's, not a note.
_NOT_NOTE_FOLDERS: Final[frozenset[str]] = frozenset({SIDECAR_DIR_NAME, ".git"})
_SCAN_COMMAND: Final[tuple[str, ...]] = ("datacron", "scan-secrets")
_RUN_COMMAND: Final[tuple[str, ...]] = ("datacron", "backup", "run")
# The steps of a run that get a line; the others are moments tests and locks need.
_PROGRESS_KEYS: Final[dict[str, str]] = {
    "reading": "cli.backup.progress.reading",
    "writing": "cli.backup.progress.writing",
    "checking": "cli.backup.progress.checking",
    "restoring": "cli.backup.progress.restoring",
    "rebuilding": "cli.backup.progress.rebuilding",
}
# Said first by the run a scheduler starts, in a window nobody expected.
_KEEP_OPEN_KEY: Final[str] = "cli.backup.progress.keep_open"

backup_app = typer.Typer(help=t("cli.backup.app_help"), no_args_is_help=True)

VaultOption = Annotated[Path | None, typer.Option("--vault", "-v", help=VAULT_ROOT_HELP)]
MemoryOption = Annotated[Path | None, typer.Option("--memory-vault", help=MEMORY_VAULT_HELP)]
JsonOption = Annotated[bool, typer.Option("--json", help=t("cli.backup.json_help"))]


def _is_console(stream: TextIO) -> bool:
    """Whether somebody sits at ``stream``: Windows calls the null device a terminal too."""
    answers = stream.isatty()
    if answers and sys.platform == "win32":
        try:
            handle = msvcrt.get_osfhandle(stream.fileno())
        except (OSError, ValueError):
            return False
        mode = ctypes.c_uint32()
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        answers = bool(kernel32.GetConsoleMode(ctypes.c_void_p(handle), ctypes.byref(mode)))
    return answers


def _interactive() -> bool:
    """Whether somebody can answer."""
    return _is_console(sys.stdin)


def _watched() -> bool:
    """Whether somebody reads the error stream, where progress goes."""
    return _is_console(sys.stderr)


def _progress(*, quiet: bool, first: str | None = None) -> Callable[[str], None]:
    """Return a hook that says each step once, on the error stream of a real terminal.

    ``quiet`` is set for ``--json``. The hook swallows every failure: a closed or
    narrow console must never stop a backup.
    """
    said: set[str] = set()

    def report(phase: str) -> None:
        key = _PROGRESS_KEYS.get(phase)
        if quiet or key is None or key in said:
            return
        try:
            if not _watched():
                return
            if not said and first is not None:
                typer.echo(t(first), err=True)
            said.add(key)
            typer.echo(t(key), err=True)
        except Exception:
            _LOGGER.debug("A progress line could not be written", exc_info=True)

    return report


def _local_moment(stamp: str) -> str:
    """Show a stored timestamp as the local day and time; keep what cannot be read."""
    try:
        moment = datetime.fromisoformat(stamp).astimezone()
    except (ValueError, OverflowError, OSError):
        return stamp
    day = moment.strftime(t("cli.date.day"))
    return t("cli.date.moment", day=day, time=moment.strftime("%H:%M"))


def _schedule_state() -> bool | None:
    """Return whether a daily run is scheduled; only Windows can be asked."""
    if _platform() != "win32":
        return None
    return scheduler.is_scheduled(runner=_SCHEDULE_RUNNER)


def _show_schedule(state: bool | None) -> None:
    name = "unknown" if state is None else ("on" if state else "off")
    typer.echo(t(f"cli.backup.daily_{name}"))


def _platform() -> str:
    return sys.platform


def _shown(value: object) -> object:
    """Escape what a terminal would act on, keeping the line breaks of a message."""
    if not isinstance(value, str | Path):
        return value
    return "\n".join(printable(line) for line in str(value).split("\n"))


def _text(key: str, params: dict[str, object]) -> str:
    return t(key, **{name: _shown(value) for name, value in params.items()})


def _warn(notices: Sequence[Notice]) -> None:
    for notice in notices:
        typer.secho(_text(notice.key, notice.params), fg=typer.colors.YELLOW, err=True)


def _notice_rows(notices: Sequence[Notice]) -> list[dict[str, str]]:
    return [{"key": n.key, "message": _text(n.key, n.params)} for n in notices]


def _problem_rows(problems: Sequence[Problem]) -> list[dict[str, str]]:
    return [{"path": f"{p.role}/{p.path}", "reason": p.reason} for p in problems]


def _vault_args(vault: Path | str, memory: Path | str | None) -> list[tuple[str, Path | str]]:
    options: list[tuple[str, Path | str]] = [("--vault", vault)]
    if memory is not None and str(memory) not in ("", str(vault)):
        options.append(("--memory-vault", memory))
    return options


def _show_command(
    words: Sequence[str], vault: Path | str, memory: Path | str | None, *, err: bool = True
) -> None:
    """Print, under a message that names a command, that command for this vault."""
    for line in command_lines(words, _vault_args(vault, memory)):
        typer.echo(line, err=err)


def _show_problems(problems: Sequence[Problem]) -> None:
    if not problems:
        return
    typer.secho(t("cli.backup.incomplete", count=len(problems)), fg=typer.colors.RED, err=True)
    _show_problem_rows(problems)


def _show_problem_rows(problems: Sequence[Problem]) -> None:
    for problem in problems:
        key = problem.reason
        # The manifest keeps the reason older releases know; only the words differ.
        if key == REASON_UNSAFE_NAME and refused_for_length_alone(problem.path):
            key = "name_too_long"
        reason = t(f"cli.backup.reason.{key}")
        typer.secho(f"  {printable(f'{problem.role}/{problem.path}')}: {reason}", err=True)


def _size(total: int) -> str:
    """Render a number of bytes with the largest unit that keeps it above one."""
    value = float(total)
    unit = 0
    while value >= _SIZE_STEP and unit < len(_SIZE_UNITS) - 1:
        value /= _SIZE_STEP
        unit += 1
    number = f"{value:.1f}" if unit else f"{value:.0f}"
    return t(f"cli.backup.size.{_SIZE_UNITS[unit]}", value=number)


def _unreported(_role: str, _path: str, _reason: str) -> None:
    """The listing that only measures or scans: the run itself reports what it cannot take."""


def _echo_json(payload: object) -> None:
    typer.echo(json.dumps(payload, indent=2, sort_keys=True))


@contextmanager
def _reported() -> Iterator[None]:
    """Turn a refusal or a filesystem failure into one localized message and exit code 1."""
    try:
        yield
    except BackupError as exc:
        fail(_text(exc.key, exc.params))
    except OSError as exc:
        fail(t("backup.error.io", detail=strip_prefix_from_error(exc)))
    except ValueError as exc:  # settings or the enterprise policy that do not load
        detail = printable(strip_prefix_from_error(exc))
        fail(t("backup.error.configuration", detail=detail))


def _bound_sources(
    vault: Path | None, memory_vault: Path | None
) -> tuple[VaultSources, list[Notice], Settings]:
    vault_root, settings = bind_cli_vault(
        vault,
        memory_vault,
        error_exit_code=EXIT_USAGE_ERROR,
        require_existing=True,
        default_empty_write_paths=False,
    )
    ensure_writable(settings)
    sources, notices = discover_sources(vault_root, settings.memory_root, settings)
    return sources, notices, settings


def export_command(
    output: Annotated[Path, typer.Argument(help=t("cli.backup.output_help"))],
    vault: VaultOption = None,
    memory_vault: MemoryOption = None,
    no_history: Annotated[
        bool, typer.Option("--no-history", help=t("cli.backup.no_history_help"))
    ] = False,
    include_docs: Annotated[
        bool | None,
        typer.Option("--include-docs/--without-docs", help=t("cli.backup.include_docs_help")),
    ] = None,
    as_json: JsonOption = False,
) -> None:
    """Write one verified archive holding everything Datacron needs on another computer."""
    with _reported(), stopping_on_abort(t("cli.backup.export_cancelled")):
        sources, notices, settings = _bound_sources(vault, memory_vault)
        _check_documents_option(include_docs, sources)
        # A typed extended-length prefix is dropped: the file is judged like the plain one.
        output = strip_extended_length_prefix(output)
        # Refused before the question, or it would have to be answered again.
        export_target(output, sources)
        if include_docs is None and not as_json and _interactive():
            include_docs = _ask_export_documents(sources)
        try:
            manifest, more, left_out = export_archive(
                output,
                sources,
                settings,
                include_history=not no_history,
                include_documents=bool(include_docs),
                on_phase=_progress(quiet=as_json),
            )
        except VaultLockBusyError:
            typer.secho(t("cli.backup.export_busy"), fg=typer.colors.YELLOW, err=True)
            raise typer.Exit(EXIT_BACKUP_BUSY) from None
        notices = [*notices, *more]
        target = output.expanduser().resolve()
        if as_json:
            _echo_json(
                {
                    "archive": str(target),
                    "files": len(manifest.files),
                    "layout": manifest.layout,
                    "history_included": manifest.history_included,
                    "pending_operation": manifest.pending_operation,
                    "missing_history": manifest.missing_history,
                    "documents_left_out": left_out,
                    "incomplete": manifest.incomplete,
                    "problems": _problem_rows(manifest.problems),
                    "notices": _notice_rows(notices),
                }
            )
            if manifest.incomplete:
                raise typer.Exit(EXIT_BACKUP_INCOMPLETE)
            return
        _warn(notices)
        # Before the success line: a person who stops reading there must have seen it.
        if left_out:
            message = t("cli.backup.export_left_out", count=left_out)
            typer.secho(message, fg=typer.colors.YELLOW, err=True)
        _show_problems(manifest.problems)
        _show_missing_history(manifest)
        typer.echo(t("cli.backup.exported", path=str(target), count=len(manifest.files)))
        if no_history:
            typer.echo(t("cli.backup.exported_without_history"))
        if manifest.incomplete:
            raise typer.Exit(EXIT_BACKUP_INCOMPLETE)


def _show_verdict(manifest: Manifest, path: Path) -> None:
    """Say once, and first, what a checked archive holds; the details follow."""
    count = len(manifest.files)
    path = strip_extended_length_prefix(path)
    if manifest.incomplete:
        missing = len(manifest.problems)
        message = t(
            "cli.backup.verdict_incomplete", missing=missing, count=count, path=_shown(path)
        )
        typer.secho(message, fg=typer.colors.RED, err=True)
        _show_problem_rows(manifest.problems)
    elif manifest.missing_history or manifest.emptied or not manifest.history_included:
        message = t("cli.backup.verdict_partial", count=count, path=_shown(path))
        typer.secho(message, fg=typer.colors.YELLOW)
    else:
        typer.echo(t("cli.backup.verified", count=count, path=_shown(path)))
    _warn([item.notice for item in manifest.emptied])
    _show_missing_history(manifest)


def _restored_settings(result: ImportResult) -> Settings:
    roots = [result.vault_root]
    if result.memory_root is not None:
        roots.append(result.memory_root)
    return enforce_system_policy(
        get_settings().model_copy(
            update={
                "vault_root": result.vault_root,
                "memory_root": result.memory_root,
                "read_paths": roots,
                "write_paths": roots,
                "runbook_vault": None,
            }
        )
    )


def _index_path_too_long(result: ImportResult) -> bool:
    """Whether this Windows leaves the index of the restored vault no room."""
    if not long_paths_off():
        return False
    database = sidecar_index_db(
        result.vault_root, memory_root=result.memory_root or result.vault_root
    )
    paths = (result.vault_root, longest_rebuild_path(database))
    return any(is_over_path_limit(str(path)) for path in paths)


def _rebuild(result: ImportResult) -> tuple[int | None, str | None]:
    """Build the index of the restored vault; a failure leaves the restored files in place."""
    try:
        settings = _restored_settings(result)
        config = load_vault_config(sidecar_vault_config(result.vault_root, settings=settings))
        stats = asyncio.run(
            rebuild_index_atomic(result.vault_root, settings, config or VaultConfig())
        )
    except Exception as exc:  # the restore succeeded; report and name the command to run
        if isinstance(exc, OSError | sqlite3.Error) and _index_path_too_long(result):
            return None, t(_INDEX_PATH_TOO_LONG)
        return None, strip_prefix_from_error(exc)
    return int(stats["reindexed_notes"]), None


def _runbooks(result: ImportResult) -> Path | None:
    folder = result.manifest.runbook_vault
    return None if folder is None else role_path(result, *folder)


def _write_folders(result: ImportResult) -> list[Path]:
    return [role_path(result, role, path) for role, path in result.manifest.write_folders]


def _setup_command(result: ImportResult, client: str) -> tuple[str, list[Path]]:
    """Return the setup command for the restored vault, and what it cannot express."""
    parts = ["datacron", "setup", "--vault", powershell_quoted(result.vault_root)]
    if result.memory_root is not None:
        parts += ["--memory-vault", powershell_quoted(result.memory_root)]
    parts.append("--enable-write")
    runbooks = _runbooks(result)
    if runbooks is not None:
        parts += ["--runbook-vault", powershell_quoted(runbooks)]
    parts += ["--client", client, "--scope", _PRINTED_SCOPE, "--yes"]
    defaults = set(default_write_paths(result.vault_root, result.memory_root))
    others = [folder for folder in _write_folders(result) if folder not in defaults]
    return " ".join(parts), others


def _configure_client(result: ImportResult, client: str) -> tuple[list[str], bool]:
    """Register the restored vault with the client asked for; say whether it failed.

    The restore has succeeded by now, so every failure becomes a message.
    """
    try:
        setup = asyncio.run(
            run_setup(
                SetupPlan(
                    vault_path=result.vault_root,
                    memory_vault_path=result.memory_root,
                    build_index=False,
                    enable_write=True,
                    write_paths=_write_folders(result)
                    or default_write_paths(result.vault_root, result.memory_root),
                    runbook_vault_path=_runbooks(result),
                    client=client,
                    install_scope=INSTALL_SCOPE_BOTH,
                    locale=cli_locale(),
                    claude_clients_as_detected=True,
                )
            )
        )
    except Exception as exc:  # whatever setup raises, the restored files stay
        return [
            t("backup.error.client_setup", client=client, detail=strip_prefix_from_error(exc))
        ], True
    failed = bool(setup.client_errors) or any(
        not outcome.installed for outcome in setup.client_installs
    )
    return [*setup.client_errors, *setup.warnings], failed


def _live_roots() -> list[Path]:
    """Return the folders of the vaults this computer is using, as far as it knows."""
    roots: list[Path] = []
    environments, _unreadable = read_client_environments(Path.cwd())
    for env in environments:
        for name in (ENV_VAULT_ROOT, ENV_MEMORY_ROOT):
            value = env.get(name)
            if isinstance(value, str) and value.strip():
                roots.append(Path(value.strip()).expanduser().resolve())
    try:
        profiles = read_profiles()[0]
    except BackupError:
        return roots
    for profile in profiles.values():
        roots.extend(Path(folder) for folder in (profile.vault_root, profile.memory_root) if folder)
    return roots


def _show_missing_history(manifest: Manifest) -> None:
    if manifest.missing_history:
        _warn([Notice("backup.notice.missing_history", {"count": manifest.missing_history})])


def _show_import_warnings(result: ImportResult) -> None:
    manifest = result.manifest
    repositories = len(git_repositories(manifest.files))
    if repositories:
        _warn([Notice("backup.notice.git_repositories", {"count": repositories})])
    for name, landed in result.renamed:
        params: dict[str, object] = {"name": printable(name), "restored": printable(landed)}
        _warn([Notice("backup.notice.renamed", params)])
    for name, other in result.merged_folders:
        params = {"name": printable(name), "other": printable(other)}
        _warn([Notice("backup.notice.folders_merged", params)])
    if result.over_path_limit:
        key = "long_paths" if result.restored else "long_paths_expected"
        _warn([Notice(f"backup.notice.{key}", {"count": result.over_path_limit})])
    if manifest.pending_operation:
        _warn([Notice("backup.notice.restored_pending")])
        if result.restored:
            _show_command(("datacron", "ops", "inspect"), result.vault_root, result.memory_root)
    if manifest.journal_torn_tail:
        _warn([Notice("backup.notice.journal_torn")])
    if not manifest.history_included:
        _warn([Notice("backup.notice.restored_without_history")])


def _show_restored(
    result: ImportResult, notes: int | None, index_error: str | None, client_messages: list[str]
) -> None:
    count = len(result.manifest.files)
    typer.echo(t("cli.backup.restored", count=count, path=result.vault_root))
    if result.memory_root is not None:
        typer.echo(t("cli.backup.restored_memory", path=result.memory_root))
    if index_error is None:
        typer.echo(t("cli.backup.indexed", count=notes))
    else:
        # The cause Datacron names itself is a whole sentence; anything else is a detail.
        named = index_error == t(_INDEX_PATH_TOO_LONG)
        failed = Notice("backup.notice.index_failed", {"detail": index_error})
        _warn([Notice(_INDEX_PATH_TOO_LONG) if named else failed])
        _show_command(("datacron", "reindex"), result.vault_root, result.memory_root)
    for message in client_messages:
        typer.secho(message, fg=typer.colors.YELLOW, err=True)


def _show_next_step(command: str, other_folders: Sequence[Path]) -> None:
    if shows_as_is(command):
        typer.echo(t("cli.backup.next_step", command=command))
    else:
        typer.echo(t("cli.backup.next_step_invisible"))
    if other_folders:
        typer.echo(t("cli.backup.other_write_folders"))
        for folder in other_folders:
            typer.echo(f"  {printable(str(folder))}")


def import_command(
    archive: Annotated[Path, typer.Argument(help=t("cli.backup.archive_help"))],
    vault: Annotated[Path, typer.Option("--vault", "-v", help=t("cli.backup.target_help"))],
    memory_vault: Annotated[
        Path | None, typer.Option("--memory-vault", help=t("cli.backup.memory_target_help"))
    ] = None,
    client: Annotated[
        str,
        typer.Option(
            "--client", help=t("cli.backup.client_help", choices=", ".join(CLIENT_CHOICES))
        ),
    ] = CLIENT_NONE,
    dry_run: Annotated[bool, typer.Option("--dry-run", help=t("cli.backup.dry_run_help"))] = False,
    as_json: JsonOption = False,
) -> None:
    """Restore an archive into empty or missing folders and rebuild the index."""
    if client not in CLIENT_CHOICES:
        fail(
            t("cli.backup.unknown_client", client=client, choices=", ".join(CLIENT_CHOICES)),
            exit_code=EXIT_USAGE_ERROR,
        )
    with _reported():
        settings = enforce_system_policy(get_settings())
        progress = _progress(quiet=as_json)
        progress("checking" if dry_run else "restoring")
        result = import_archive(
            archive, vault, memory_vault, settings, dry_run=dry_run, live_roots=_live_roots()
        )
        manifest = result.manifest
        notes: int | None = None
        index_error: str | None = None
        client_messages: list[str] = []
        client_failed = False
        if result.restored:
            progress("rebuilding")
            notes, index_error = _rebuild(result)
            if client != CLIENT_NONE:
                client_messages, client_failed = _configure_client(result, client)
        printed = _PRINTED_CLIENT if client == CLIENT_NONE else client
        command, other_folders = _setup_command(result, printed)
        code = EXIT_FAILURE if client_failed else 0
        if not code and manifest.incomplete:
            code = EXIT_BACKUP_INCOMPLETE
        if as_json:
            _echo_json(
                {
                    "restored": result.restored,
                    "files": len(manifest.files),
                    "layout": manifest.layout,
                    "history_included": manifest.history_included,
                    "pending_operation": manifest.pending_operation,
                    "git_repositories": len(git_repositories(manifest.files)),
                    "incomplete": manifest.incomplete,
                    "problems": _problem_rows(manifest.problems),
                    "renamed": [{"name": a, "restored_as": b} for a, b in result.renamed],
                    "merged_folders": [list(pair) for pair in result.merged_folders],
                    "over_path_limit": result.over_path_limit,
                    "indexed_notes": notes,
                    "index_error": index_error,
                    "client_messages": client_messages,
                    "setup_command": command,
                    "other_write_folders": [str(folder) for folder in other_folders],
                }
            )
            raise typer.Exit(code)
        if not result.restored:
            _show_verdict(manifest, archive.expanduser().resolve())
            _show_import_warnings(result)
            typer.echo(t("cli.backup.dry_run_ok"))
            raise typer.Exit(code)
        _show_problems(manifest.problems)
        _show_missing_history(manifest)
        _show_import_warnings(result)
        _show_restored(result, notes, index_error, client_messages)
        if client == CLIENT_NONE or client_failed:
            _show_next_step(command, other_folders)
        if code:
            raise typer.Exit(code)


def _suggestion_lines(found: Sequence[Suggestion]) -> list[str]:
    return [
        f"  {number}. {t(f'cli.backup.suggestion.{item.kind}')}: {item.path}"
        for number, item in enumerate(found, start=1)
    ]


def _names_a_folder(answer: str) -> bool:
    """Whether a typed destination is more than a word the current folder would absorb."""
    return (
        answer.casefold() == ONEDRIVE_SHORTCUT
        or answer.startswith("~")
        or is_network_path(answer)
        or Path(answer).is_absolute()
    )


def _ask_destination(kept: str | None) -> str:
    if kept is None:
        answer = typer.prompt(t("cli.backup.destination_prompt"))
    else:
        question = _text("cli.backup.destination_prompt_keep", {"path": kept})
        answer = typer.prompt(question, default="", show_default=False)
    return str(answer).strip().strip('"')


def _choose_destination(sources: VaultSources, kept: str | None = None) -> Path:
    """Let the owner pick a suggestion or type a folder; never choose for them.

    ``kept`` is the destination already configured, which an empty answer keeps.
    """
    found = suggestions([sources.vault_root, sources.memory_base])
    lines = _suggestion_lines(found)
    if not _interactive():
        placeholder = t("cli.backup.folder_placeholder")
        words = (*_CONFIGURE_COMMAND, f'"{placeholder}"')
        lines_to_paste = command_lines(words, _vault_args(sources.vault_root, sources.memory_base))
        command = "\n  ".join(line.strip() for line in lines_to_paste) or " ".join(words)
        listed = "\n".join(lines) or f"  {t('cli.backup.no_suggestion')}"
        fail(
            t("cli.backup.destination_required", suggestions=listed, command=command),
            exit_code=EXIT_USAGE_ERROR,
        )
    if lines:
        typer.echo(t("cli.backup.suggestions_title"))
        for line in lines:
            typer.echo(line)
    while True:
        answer = _ask_destination(kept)
        if not answer and kept is not None:
            return resolve_destination(kept)
        if answer.isdecimal():
            if 1 <= int(answer) <= len(found):
                return found[int(answer) - 1].path
        elif _names_a_folder(answer):
            return resolve_destination(answer)
        typer.echo(_text("cli.backup.destination_not_listed", {"answer": answer}))


def _count_secrets(sources: VaultSources, settings: Settings) -> int:
    """Count the possible secrets in the Markdown notes an archive of these folders takes."""
    redactor = SecretRedactor.from_settings(settings)
    total = 0
    for _role, relative, path, _status in iter_taken_files(sources, _unreported):
        parts = relative.split("/")
        if not parts[-1].casefold().endswith(_NOTE_SUFFIX) or _NOT_NOTE_FOLDERS & set(parts):
            continue
        try:
            raw = read_bounded_note_bytes(openable_path(path))
        except OSError:
            continue
        if raw is not None:
            found = scan_note_bytes_for_secrets(raw, emitted_rel=relative, redactor=redactor)
            total += len(found)
    return total


def _say_what_a_run_takes(sources: VaultSources, *, history: bool, local_copies: bool) -> None:
    """Print the size of one run and how many archives are kept, before anything is confirmed.

    What the listing cannot take, and a size no archive may hold, are said here too.
    """
    # Keyed by entry: nested folders are listed once each, and see the same link.
    problems: dict[tuple[str, str], Problem] = {}

    def report(role: str, relative: str, reason: str) -> None:
        problems[(role, relative)] = Problem(role, relative, reason)

    count, total = measure_files(iter_taken_files(sources, report))
    if history:
        for _role, _relative, blob in iter_history(sources):
            count += 1
            total += openable_path(blob).stat().st_size
    typer.echo(t("cli.backup.run_size", count=count, size=_size(total)))
    kept = DAILY_KEPT + WEEKLY_KEPT
    typer.echo(t("cli.backup.archives_kept", count=kept, days=DAILY_KEPT, weeks=WEEKLY_KEPT))
    if local_copies:
        typer.echo(t("cli.backup.local_copies_kept", count=LOCAL_KEPT))
    if problems:
        message = t("cli.backup.cannot_take", count=len(problems))
        typer.secho(message, fg=typer.colors.YELLOW, err=True)
        _show_problem_rows(list(problems.values()))
    if total > MAX_TOTAL_BYTES:
        message = t("cli.backup.size_over_limit", limit=_size(MAX_TOTAL_BYTES))
        typer.secho(message, fg=typer.colors.YELLOW, err=True)


def _left_out(sources: VaultSources) -> dict[str, object] | None:
    """Count and size what an archive without the documents would not hold."""
    restricted = replace(sources, include_documents=False)
    if restricted.takes_everything:
        return None
    count, total = measure_files(iter_left_out(restricted))
    return {"count": count, "size": _size(total)} if count else None


def _ask_export_documents(sources: VaultSources) -> bool:
    params = _left_out(sources)
    if params is None:
        return False
    question = _text("cli.backup.export_documents_question", params)
    return confirm(question, default=True, err=True)


def _ask_documents(sources: VaultSources) -> bool:
    """Offer the files a regular backup would leave out; never take them unasked."""
    params = _left_out(sources)
    if params is None:
        return False
    if _interactive():
        return confirm(_text("cli.backup.documents_question", params), default=True)
    typer.secho(_text("cli.backup.documents_not_taken", params), fg=typer.colors.YELLOW, err=True)
    _show_command(_INCLUDE_DOCS_COMMAND, sources.vault_root, sources.memory_base)
    return False


def _with_documents(sources: VaultSources, kept: bool, *, asked: bool | None) -> VaultSources:
    """Apply the option or the stored choice; offer the documents when there is neither."""
    documents = kept or (asked is None and _ask_documents(sources))
    return replace(sources, include_documents=documents)


def _holds_git(sources: VaultSources) -> bool:
    # Like the gate of a run, what cannot be taken counts too: a linked or closed ".git".
    refused: list[tuple[str, str]] = []

    def report(role: str, relative: str, _reason: str) -> None:
        refused.append((role, relative))

    listed = [(role, path) for role, path, *_rest in iter_taken_files(sources, report)]
    return holds_git([*listed, *refused])


def _accept_synced(
    folder: Path,
    sources: VaultSources,
    settings: Settings,
    held: BackupProfile | None,
    *,
    known: bool,
    given: bool,
) -> bool:
    """Require what a synced folder has not accepted yet; say if git histories are accepted.

    Asked when it was never accepted, when documents are added, and when git
    histories go there without having been accepted.
    """
    accepted = held is not None and known and held.cleartext_acknowledged
    histories = held is not None and known and held.git_acknowledged
    added = sources.include_documents and not (held is not None and held.include_documents)
    unaccepted = not histories and (sources.takes_everything or _holds_git(sources))
    # Accepting with the flag always counts: a run may see what this listing does not.
    if accepted and not added and not unaccepted and (histories or not given):
        return histories
    _acknowledge_synced(folder, sources, settings, given)
    return True


def _acknowledge_synced(
    destination: Path, sources: VaultSources, settings: Settings, given: bool
) -> None:
    """Say once what publishing to a synced folder means, and require an explicit yes."""
    findings = _count_secrets(sources, settings)
    typer.secho(t("cli.backup.cleartext", path=destination), fg=typer.colors.YELLOW, err=True)
    typer.secho(t("cli.backup.secret_count", count=findings), fg=typer.colors.YELLOW, err=True)
    if findings:
        _show_how_to_find_secrets(sources)
    if given:
        return
    if not _interactive():
        added = command_lines(
            ["--acknowledge-cleartext"], _vault_args(sources.vault_root, sources.memory_base)
        )
        refusal = t("cli.backup.nothing_saved")
        fail("\n".join([refusal, *([t("cli.command.add_this"), *added] if added else [])]))
    if not confirm(t("cli.backup.cleartext_prompt"), default=False):
        raise BackupError("backup.error.cancelled")


def _show_how_to_find_secrets(sources: VaultSources) -> None:
    """Print the commands that name the notes; the scan reads one folder at a time."""
    folders = [sources.vault_root]
    if sources.memory_root is not None and sources.memory_root != sources.vault_root:
        folders.append(sources.memory_root)
    lines = [
        line for folder in folders for line in command_lines(_SCAN_COMMAND, [("--vault", folder)])
    ]
    if lines:
        typer.echo(t("cli.backup.secret_where"), err=True)
        for line in lines:
            typer.echo(line, err=True)


@dataclass(frozen=True, slots=True)
class _Choice:
    """What ``backup configure`` was told."""

    folder: Path
    with_history: bool
    synced: bool
    acknowledged: bool
    interval_hours: int
    destination_id: str
    include_documents: bool
    git_acknowledged: bool


@dataclass(frozen=True, slots=True)
class _Options:
    """The options of ``configure``, and the names of those kept from before."""

    synced: bool
    with_history: bool
    interval_hours: int
    include_documents: bool
    names: tuple[str, ...]


def _kept_options(
    previous: BackupProfile | None,
    same_destination: bool,
    synced: bool | None,
    with_history: bool | None,
    interval_hours: int | None,
    include_documents: bool | None,
) -> _Options:
    """Fill what was not given.

    The interval and the documents follow the vault, the rest its destination.
    """
    held = previous if same_destination else None
    names: list[str] = []
    if synced is None:
        synced = held is not None and held.synced
        if synced:
            names.append("--synced")
    if with_history is None:
        with_history = held is not None and held.with_history
        if with_history:
            names.append("--with-history")
    if interval_hours is None:
        interval_hours = previous.interval_hours if previous else DEFAULT_INTERVAL_HOURS
        interval_hours = min(interval_hours, MAX_INTERVAL_HOURS)
        if interval_hours != DEFAULT_INTERVAL_HOURS:
            names.append(f"--interval-hours {interval_hours}")
    if include_documents is None:
        include_documents = previous is not None and previous.include_documents
        if include_documents:
            names.append("--include-docs")
    return _Options(synced, with_history, interval_hours, include_documents, tuple(names))


def _listed_folders(profile: BackupProfile) -> list[Path]:
    """Return the write and runbook folders a profile was configured with."""
    folders = [*profile.write_folders, profile.runbook_vault]
    return [Path(folder) for folder in dict.fromkeys(folders) if folder is not None]


def _still_expected(profile: BackupProfile, sources: VaultSources) -> list[str]:
    """Keep what is known to hold files, for the same vault and the folders still listed."""
    memory = None if sources.memory_root is None else str(sources.memory_root)
    if (profile.vault_root, profile.memory_root) != (str(sources.vault_root), memory):
        return []
    tracked = set(sources.tracked)
    taken_out = {folder for folder in _listed_folders(profile) if folder not in tracked}
    return [folder for folder in profile.held_folders if Path(folder) not in taken_out]


def _warn_dropped_folders(previous: BackupProfile | None, sources: VaultSources) -> None:
    """Name the folders the former configuration listed and nothing covers any more."""
    if previous is None:
        return
    listed = [*sources.write_folders, sources.runbook_vault]
    kept = [folder for folder in listed if folder is not None]
    _warn(
        [
            Notice("backup.notice.folder_dropped", {"path": str(folder)})
            for folder in _listed_folders(previous)
            if not any(is_within(folder, other) for other in kept)
        ]
    )


def _document_scope(profile: BackupProfile) -> tuple[object, ...]:
    """Return the settings that decide which documents a run takes."""
    return (
        profile.vault_root,
        profile.include_documents,
        sorted(profile.write_folders),
        profile.runbook_vault,
    )


def _configured(
    current: BackupProfile | None, sources: VaultSources, chosen: _Choice
) -> BackupProfile:
    profile = current or BackupProfile(vault_root="", memory_root=None, destination="")
    profile.held_folders = _still_expected(profile, sources)
    profile.emptied = [row for row in profile.emptied if row.folder in profile.held_folders]
    if profile.destination != str(chosen.folder):
        profile.last_success = None
        profile.last_complete = None
        profile.documents_left_out = None
    scope = _document_scope(profile)
    profile.vault_root = str(sources.vault_root)
    profile.memory_root = None if sources.memory_root is None else str(sources.memory_root)
    profile.destination = str(chosen.folder)
    profile.with_history = chosen.with_history
    profile.synced = chosen.synced
    profile.cleartext_acknowledged = chosen.acknowledged
    profile.interval_hours = chosen.interval_hours
    profile.destination_id = chosen.destination_id
    profile.include_documents = chosen.include_documents
    profile.git_acknowledged = chosen.git_acknowledged
    profile.configured_at = datetime.now(UTC).isoformat(timespec="seconds")
    profile.write_folders = [str(path) for path in sources.write_folders]
    profile.runbook_vault = None if sources.runbook_vault is None else str(sources.runbook_vault)
    if _document_scope(profile) != scope:
        profile.documents_left_out = None  # what the last run took no longer tells
    profile.last_error = None
    profile.last_error_params = {}
    profile.last_error_at = None
    return profile


def _local_copy_refused(key: str, roots: list[Path]) -> bool:
    """Return whether the enterprise policy leaves no folder for the local copy."""
    try:
        check_destination(local_backups_dir(key), roots)
    except BackupError as exc:
        if exc.key != "backup.error.outside_allowed_roots":
            raise
        return True
    return False


def _check_interval(hours: int | None) -> None:
    if hours is not None and hours > MAX_INTERVAL_HOURS:
        raise BackupError("backup.error.interval_too_long", maximum=MAX_INTERVAL_HOURS)


@backup_app.command("configure", help=t("cli.backup.configure_help"))
def configure_command(
    destination: Annotated[
        str | None, typer.Option("--destination", help=t("cli.backup.destination_help"))
    ] = None,
    with_history: Annotated[
        bool | None,
        typer.Option("--with-history/--without-history", help=t("cli.backup.with_history_help")),
    ] = None,
    acknowledge: Annotated[
        bool, typer.Option("--acknowledge-cleartext", help=t("cli.backup.acknowledge_help"))
    ] = False,
    assume_yes: Annotated[bool, typer.Option("--yes", help=t("cli.backup.yes_help"))] = False,
    force_synced: Annotated[
        bool | None, typer.Option("--synced/--not-synced", help=t("cli.backup.synced_help"))
    ] = None,
    interval_hours: Annotated[
        int | None,
        typer.Option("--interval-hours", min=1, help=t("cli.backup.interval_help")),
    ] = None,
    vault: VaultOption = None,
    memory_vault: MemoryOption = None,
    remove: Annotated[bool, typer.Option("--remove", help=t("cli.backup.remove_help"))] = False,
    include_docs: Annotated[
        bool | None,
        typer.Option(
            "--include-docs/--without-docs", help=t("cli.backup.regular_include_docs_help")
        ),
    ] = None,
) -> None:
    """Choose where the regular backups of this vault go."""
    with _reported(), stopping_on_abort(t("backup.error.cancelled")):
        if remove:
            docs = None if include_docs is None else "--include-docs"
            given = (acknowledge, destination, with_history, force_synced, interval_hours, docs)
            _remove_backup(vault, memory_vault, options_given=given)
            return
        _check_interval(interval_hours)
        sources, notices, settings = _bound_sources(vault, memory_vault)
        _check_documents_option(include_docs, sources)
        profiles, read_hash, unreadable = _profiles_to_configure()
        if unreadable:
            _warn([Notice("backup.notice.settings_unreadable")])
        key = profile_key(sources.memory_base)
        previous = profiles.get(key)
        replaced = _migrated_backups(profiles, sources)
        # What is not given comes from the backup this one replaces.
        held = previous or (replaced[-1][1] if replaced else None)
        roots = [sources.vault_root, sources.memory_base]
        # Somebody re-running configure with nothing to change may want another folder.
        folder, picked = _destination_folder(
            destination,
            sources,
            roots,
            held,
            offer=previous is not None
            and (include_docs, with_history, force_synced, interval_hours)
            == (None, None, None, None)
            and not acknowledge
            and not assume_yes,
        )
        known = held is not None and held.destination == str(folder)
        kept = _kept_options(held, known, force_synced, with_history, interval_hours, include_docs)
        with_history = kept.with_history
        interval_hours = kept.interval_hours
        synced = kept.synced or is_synced(folder)
        sources = _with_documents(sources, kept.include_documents, asked=include_docs)
        local_refused = synced and not with_history and _local_copy_refused(key, roots)
        _say_what_a_run_takes(
            sources,
            history=not local_refused,
            local_copies=synced and not with_history and not local_refused,
        )
        histories = held is not None and known and held.git_acknowledged
        if synced:
            histories = _accept_synced(
                folder, sources, settings, held, known=known, given=acknowledge
            )
        acknowledged = synced or (held is not None and known and held.cleartext_acknowledged)
        if local_refused:
            path = str(local_backups_dir(key))
            notices.append(Notice("backup.notice.local_copy_refused", {"path": path}))
        _warn(notices)
        _say_kind_of_folder(folder, sources, synced=synced)
        _confirm_picked(folder, picked=picked and not assume_yes)
        if unreadable:
            _set_aside_unreadable()
        marker = mark_destination(folder)
        chosen = _Choice(
            folder,
            with_history,
            synced,
            acknowledged,
            interval_hours,
            marker,
            sources.include_documents,
            histories,
        )
        profile = update_profile(
            key,
            lambda current: _configured(current, sources, chosen),
            expected_hash=read_hash,
            replacing=[old for old, _profile in replaced],
        )
        typer.echo(t("cli.backup.configured", path=folder))
        _warn_dropped_folders(previous, sources)
        _show_former_backups([former for _old, former in replaced], key, profile)
        if kept.names:
            typer.echo(t("cli.backup.kept_options", options=" ".join(kept.names)))
        if synced and not with_history and not local_refused:
            typer.echo(t("cli.backup.light_destination", path=local_backups_dir(key)))
        _show_left_behind(profile, folder)
        _show_what_comes_next()


def _show_what_comes_next() -> None:
    """Say what to run now, and whether the daily run is there already."""
    state = _schedule_state()
    # Scheduling again replaces the task and its time: advise it only when the state
    # is unknown, and once, since the line of an absent task already names it.
    typer.echo(t("cli.backup.configure_next" if state is None else "cli.backup.configure_run_now"))
    _show_schedule(state)


def _check_documents_option(include_docs: bool | None, sources: VaultSources) -> None:
    """Refuse to leave documents out when the runbooks are the documents vault itself."""
    if include_docs is False and replace(sources, include_documents=False).takes_everything:
        fail(t("backup.error.runbooks_are_documents"), exit_code=EXIT_USAGE_ERROR)


def _profiles_to_configure() -> tuple[dict[str, BackupProfile], str, bool]:
    """Read the settings; a damaged file counts as none, and the caller moves it aside.

    It is moved after the last question, so that a stopped run has changed nothing.
    """
    try:
        profiles, read_hash = read_profiles()
    except BackupError as exc:
        if exc.key != "backup.error.settings_invalid":
            raise
        return {}, HASH_ABSENT, True
    return profiles, read_hash, False


def _set_aside_unreadable() -> None:
    aside = set_aside_unreadable_settings(datetime.now(UTC))
    if aside is not None:
        _warn([Notice("backup.notice.settings_set_aside", {"path": str(aside)})])


def _marked_destination(held: BackupProfile | None) -> str | None:
    """Return the stored destination only while it carries the marker written for it.

    With a disk unplugged, or another one under the same letter, ``configure`` would
    otherwise prepare the wrong disk without a question.
    """
    if held is None:
        return None
    try:
        require_marked(Path(held.destination), held.destination_id)
    except (BackupError, OSError):
        return None
    return held.destination


def _destination_folder(
    destination: str | None,
    sources: VaultSources,
    roots: list[Path],
    held: BackupProfile | None,
    *,
    offer: bool,
) -> tuple[Path, bool]:
    """Return the folder to back up to, and whether it was picked and needs a confirmation.

    A configured folder whose marker matches is kept, or offered when ``offer`` is set.
    It was confirmed when first chosen, so keeping it asks nothing.
    """
    named = destination is not None
    kept = None if named else _marked_destination(held)
    if kept is not None and not (offer and _interactive()):
        destination = kept
    folder = _checked_folder(destination, sources, roots, kept)
    if kept is not None and str(folder) == kept:
        typer.echo(_text("cli.backup.destination_kept", {"path": folder}))
        return folder, False
    return folder, not named


def _checked_folder(
    destination: str | None, sources: VaultSources, roots: list[Path], kept: str | None
) -> Path:
    """Return the destination named or picked, refusing one that cannot receive backups."""
    folder = (
        _choose_destination(sources, kept)
        if destination is None
        else resolve_destination(destination)
    )
    check_destination(folder, roots)
    if not is_network_path(folder) and folder.exists() and not folder.is_dir():
        raise BackupError("backup.error.destination_unavailable", path=str(folder))
    return folder


def _say_kind_of_folder(folder: Path, sources: VaultSources, *, synced: bool) -> None:
    if not synced:
        typer.echo(t("cli.backup.treated_as_ordinary", path=folder))
    if same_volume(folder, sources.memory_base):
        _warn([Notice("backup.notice.same_volume", {"path": str(folder)})])


def _confirm_picked(folder: Path, *, picked: bool) -> None:
    """Ask before taking a folder that was chosen from a list rather than named."""
    if picked and not confirm(t("cli.backup.confirm_prompt", path=folder), default=True):
        raise BackupError("backup.error.cancelled")


def _migrated_backups(
    profiles: dict[str, BackupProfile], sources: VaultSources
) -> list[tuple[str, BackupProfile]]:
    """Return the backups this one replaces: those of a single vault since split in two.

    A former dedicated memory vault is kept: a client Datacron cannot see may use it.
    """
    if sources.memory_root is None:
        return []
    return [
        (key, profile)
        for key, profile in former_backups(profiles, sources.vault_root, sources.memory_base)
        if profile_key(Path(profile.memory_root or profile.vault_root))
        == profile_key(Path(profile.vault_root))
    ]


def _show_left_behind(profile: BackupProfile, folder: Path) -> None:
    """List the archives a change of destination leaves in the former folder."""
    left = [
        record
        for record in profile.archives
        if record.kind == "destination" and record.directory != str(folder)
    ]
    if left:
        typer.echo(t("cli.backup.old_archives_kept"))
        for record in left:
            typer.echo(f"  {record.path}")


def _show_kept_archives(profile: BackupProfile) -> None:
    for record in profile.archives:
        typer.echo(f"  {printable(str(record.path))}")


def _show_former_backups(
    replaced: Sequence[BackupProfile], key: str, configured: BackupProfile
) -> None:
    """Say what became of the other backups of this documents vault."""
    for former in replaced:
        saved = printable(former.memory_root or former.vault_root)
        typer.echo(t("cli.backup.replaced", vault=saved))
        _show_kept_archives(former)
    _show_other_backups(key, configured)


def _show_other_backups(key: str, configured: BackupProfile) -> None:
    """Say which other backups of this documents vault are kept, and how to remove one."""
    documents = os.path.normcase(configured.vault_root)
    for other_key, other in read_profiles()[0].items():
        if other_key == key or os.path.normcase(other.vault_root) != documents:
            continue
        saved = printable(other.memory_root or other.vault_root)
        command = remove_command(other) or t("backup.notice.invisible_name")
        typer.echo(t("cli.backup.other_kept", vault=saved, command=command))


def _remove_backup(
    vault: Path | None, memory_vault: Path | None, *, options_given: Sequence[object]
) -> None:
    """Forget the backup of the named vault; the vault need not exist any more."""
    # An option left alone is None, or False for the one plain flag.
    if any(value is not None and value is not False for value in options_given):
        fail(t("cli.backup.remove_alone"), exit_code=EXIT_USAGE_ERROR)
    named = memory_vault or vault
    if named is None:
        fail(t("cli.backup.remove_unnamed"), exit_code=EXIT_USAGE_ERROR)
    profiles, read_hash = read_profiles()
    # Exactly what the options name, or nothing: a second run must not remove another.
    key = profile_key(named)
    former = profiles.get(key)
    if former is not None and not _is_named(former, vault, memory_vault):
        former = None
    if former is None:
        _refuse_removal(profiles, vault or named)
    remove_profile(key, expected_hash=read_hash)
    saved = printable(former.memory_root or former.vault_root)
    typer.echo(t("cli.backup.removed", vault=saved))
    _show_kept_archives(former)
    # The task of a removed last backup would go on failing every day.
    if (
        not read_profiles()[0]
        and _platform() == "win32"
        and scheduler.is_scheduled(runner=_SCHEDULE_RUNNER)
    ):
        typer.echo(t("cli.backup.task_left"))


def _is_named(profile: BackupProfile, vault: Path | None, memory_vault: Path | None) -> bool:
    """Whether the options name this backup; ``--vault`` alone names a single vault."""
    documents = profile_key(Path(profile.vault_root))
    if vault is not None and profile_key(vault) != documents:
        return False
    return memory_vault is not None or (
        profile_key(Path(profile.memory_root or profile.vault_root)) == documents
    )


def _refuse_removal(profiles: dict[str, BackupProfile], documents: Path) -> NoReturn:
    """Say that nothing was removed, and how to remove the backups there are."""
    if not profiles:
        fail(t("cli.backup.remove_none_configured"), exit_code=EXIT_USAGE_ERROR)
    wanted = profile_key(documents)
    commands = [
        remove_command(profile) or t("backup.notice.invisible_name")
        for profile in profiles.values()
        if profile_key(Path(profile.vault_root)) == wanted
    ]
    if not commands:
        fail(t("cli.backup.remove_none_matching"), exit_code=EXIT_USAGE_ERROR)
    fail("\n".join((t("cli.backup.remove_none"), *commands)), exit_code=EXIT_USAGE_ERROR)


def _selected(vault: Path | None, memory_vault: Path | None) -> dict[str, BackupProfile]:
    profiles = read_profiles()[0]
    if vault is not None or memory_vault is not None:
        wanted = {
            str(path.expanduser().resolve()) for path in (memory_vault, vault) if path is not None
        }
        profiles = {
            key: profile
            for key, profile in profiles.items()
            if wanted <= {profile.vault_root, profile.memory_root}
        }
    if not profiles:
        raise BackupError("backup.error.not_configured")
    return profiles


def _selected_to_list(vault: Path | None, memory_vault: Path | None) -> dict[str, BackupProfile]:
    """Like ``_selected``; on a new computer the list is empty, so say where archives are."""
    try:
        return _selected(vault, memory_vault)
    except BackupError as exc:
        if exc.key != "backup.error.not_configured":
            raise
        fail("\n".join((_text(exc.key, exc.params), t("cli.backup.list_new_computer"))))


def _run_settings(profile: BackupProfile) -> Settings:
    roots = [Path(profile.vault_root)]
    if profile.memory_root is not None:
        roots.append(Path(profile.memory_root))
    return enforce_system_policy(
        get_settings().model_copy(
            update={
                "vault_root": roots[0],
                "memory_root": None if profile.memory_root is None else roots[1],
                "read_paths": roots,
            }
        )
    )


def _memory_change(profile: BackupProfile) -> Path | None:
    """Warn when the memory vault of a backup was abandoned by its documents vault.

    A warning only: whatever goes wrong here, the backup is still made and recorded.
    """
    try:
        vault = Path(profile.vault_root)
        saved = profile.memory_root or profile.vault_root
        declared = memories_that_replaced(vault, Path(saved))
        # A replacing memory vault with its own backup needs no warning any more.
        backed_up = read_profiles()[0]
        changed = next((path for path in declared if profile_key(path) not in backed_up), None)
        if changed is None:
            return None
        command = configure_backup_command(vault, changed)
        params: dict[str, object] = {
            "old": printable(saved),
            "command": command or t("backup.notice.invisible_name"),
        }
        _warn([Notice("backup.notice.memory_moved", params)])
    except Exception:
        _LOGGER.warning("The memory vault of a backup cannot be checked", exc_info=True)
        return None
    return changed


def _change_row(changed: Path | None) -> dict[str, str]:
    return {} if changed is None else {"memory_vault_changed": str(changed)}


def _show_outcome(name: str, outcome: RunOutcome, profile: BackupProfile) -> None:
    _warn(outcome.notices)
    _show_problems(outcome.problems)
    if outcome.status == STATUS_NOT_DUE:
        typer.echo(t("cli.backup.not_due", vault=name))
    elif outcome.status == STATUS_BUSY:
        typer.echo(t("cli.backup.busy", vault=name))
    else:
        for record in outcome.archives:
            typer.echo(t("cli.backup.written", path=record.path))
        if outcome.documents_left_out:
            typer.echo(t("cli.backup.documents_left_out", count=outcome.documents_left_out))
            _show_command(_INCLUDE_DOCS_COMMAND, profile.vault_root, profile.memory_root, err=False)


def _forget_refused_start(key: str) -> None:
    """Drop the note of a refused start once a later run finds that nothing was missed.

    Only that note: an error a backup met while it was being made stays, or comes back.
    """

    def cleared(held: BackupProfile | None) -> BackupProfile:
        if held is None:
            raise BackupError("backup.error.not_configured")
        forget_refusal(held)
        return held

    with suppress(BackupError, OSError):
        update_profile(key, cleared)


def _configuration_refusal(error: Exception) -> BackupError:
    """Describe why the configuration does not let a run begin.

    An unresolved home folder is kept as its own sentence with the setting and the
    path, so that each reader gets it in their language.
    """
    home = unresolved_home_setting(error)
    if home is not None:
        variable, value = home
        return BackupError("backup.error.home_unresolved", variable=variable, value=value)
    return BackupError("backup.error.configuration", detail=named_configuration_error_detail(error))


def refuse_backup_run(error: Exception) -> NoReturn:
    """Stop a run the configuration forbids to begin, and note it on every backup.

    A settings file of the backups that cannot be read is said and left as it is.
    """
    refusal = _configuration_refusal(error)
    try:
        profiles = read_profiles()[0]
    except BackupError as exc:
        typer.secho(_text(exc.key, exc.params), fg=typer.colors.RED, err=True)
    except OSError as exc:
        detail = strip_prefix_from_error(exc)
        typer.secho(t("backup.error.io", detail=detail), fg=typer.colors.RED, err=True)
    else:
        recorded = BackupError(refusal.key, **refusal.params, **{BEFORE_START_PARAM: "yes"})
        for key in profiles:
            record_failure(key, datetime.now(UTC), recorded)
    fail(_text(refusal.key, refusal.params))


@backup_app.command("run", help=t("cli.backup.run_help"))
def run_command(
    if_due: Annotated[bool, typer.Option("--if-due", help=t("cli.backup.if_due_help"))] = False,
    as_json: JsonOption = False,
    vault: VaultOption = None,
    memory_vault: MemoryOption = None,
) -> None:
    """Back up every configured vault, or the one named."""
    failed = False
    incomplete = False
    busy = False
    rows: list[dict[str, Any]] = []
    with _reported():
        selected = _selected(vault, memory_vault)
    for key, profile in selected.items():
        name = profile.memory_root or profile.vault_root
        changed = _memory_change(profile)
        if changed is not None:
            incomplete = True
        progress = _progress(quiet=as_json, first=_KEEP_OPEN_KEY if if_due else None)
        try:
            outcome = run_backup(key, _run_settings(profile), if_due=if_due, on_phase=progress)
        except Exception as exc:  # one vault must not stop the next ones
            failed = True
            record_failure(key, datetime.now(UTC), exc)
            error, params = failure_of(exc)
            shown = {param: printable(value) for param, value in params.items()}
            message = t(error, **shown)
            rows.append(
                {"vault": name, "status": "failed", "error": message, **_change_row(changed)}
            )
            typer.secho(message, fg=typer.colors.RED, err=True)
            if isinstance(exc, BackupError):
                _warn(exc.notices)
            continue
        if outcome.status == STATUS_NOT_DUE and BEFORE_START_PARAM in profile.last_error_params:
            _forget_refused_start(key)
        rows.append(
            {
                "vault": name,
                "status": outcome.status,
                "archives": [str(record.path) for record in outcome.archives],
                "documents_left_out": outcome.documents_left_out,
                "incomplete": bool(outcome.problems),
                "problems": _problem_rows(outcome.problems),
                "notices": _notice_rows(outcome.notices),
                **_change_row(changed),
            }
        )
        incomplete = incomplete or bool(outcome.problems)
        busy = busy or outcome.status == STATUS_BUSY
        if as_json:
            continue
        _show_outcome(name, outcome, profile)
    if as_json:
        _echo_json(rows)
    if failed:
        raise typer.Exit(EXIT_FAILURE)
    if incomplete:
        raise typer.Exit(EXIT_BACKUP_INCOMPLETE)
    if busy:
        raise typer.Exit(EXIT_BACKUP_BUSY)


def _foreign_destination(profile: BackupProfile) -> bool:
    """Whether the folder found at the destination is not the prepared one and holds none.

    An empty mount point or a reused drive letter: its archives are elsewhere, not lost.
    """
    destination = Path(profile.destination)
    if not destination.is_dir():
        return False
    try:
        require_marked(destination, profile.destination_id)
    except (BackupError, OSError):
        return not any(
            record.path.is_file()
            for record in profile.archives
            if record.kind == KIND_DESTINATION and record.directory == profile.destination
        )
    return False


def _newest(records: Sequence[ArchiveRecord]) -> ArchiveRecord | None:
    return max(records, key=lambda record: record.created, default=None)


def _archive_standing(profile: BackupProfile) -> tuple[str, str | None]:
    """Return the headline of ``backup list`` and what the disk says against it.

    The recorded date says nothing of the file. Only this command looks: the status
    that doctor, the panel and the sessions read never touches a destination.
    """
    last = profile.last_complete
    if last is None:
        return "cli.backup.status", None
    complete = [record for record in profile.archives if record.complete]
    present = [record for record in complete if record.path.is_file()]
    good = [record for record in present if record.verified]
    local = _newest([record for record in good if record.kind == KIND_LOCAL])
    best = _newest([record for record in good if record.kind == KIND_DESTINATION])
    failed = [record for record in present if not record.verified]
    damaged = _newest(failed)
    lines: list[str] = []
    if damaged is not None and (best is None or damaged.created >= best.created):
        lines.append(_text("cli.backup.failed_check", {"path": damaged.path}))
    destination = Path(profile.destination)
    absent = not destination.is_dir()
    if absent or _foreign_destination(profile):
        key = "cli.backup.destination_absent" if absent else "cli.backup.destination_other"
        lines.append(_text(key, {"path": destination}))
        if local is not None:
            lines.append(_text("cli.backup.local_copy_present", {"path": local.path}))
        return "cli.backup.status_recorded", "\n".join(lines)
    # Against the recorded date: rotation forgets the record of a file it no longer finds.
    current = best is not None and best.created >= last
    if current:
        headline = "cli.backup.status"
    elif any(r.kind == KIND_DESTINATION and r.created >= last for r in failed):
        headline = "cli.backup.status_damaged"
    elif local is not None and local.created >= last and _newer_copy(local, best) is not None:
        headline = "cli.backup.status_missing_at_destination"
    else:
        headline = "cli.backup.status_missing"
    remains = _what_remains(destination, good, current=current, failed=bool(failed))
    if remains is not None:
        lines.append(remains)
    return headline, "\n".join(lines) or None


def _newer_copy(local: ArchiveRecord | None, best: ArchiveRecord | None) -> ArchiveRecord | None:
    """Return the local copy when it is newer than what a destination folder still holds."""
    if local is None or (best is not None and local.created <= best.created):
        return None
    return local


def _what_remains(
    destination: Path,
    good: Sequence[ArchiveRecord],
    *,
    current: bool,
    failed: bool,
) -> str | None:
    """Return the sentences about the newest archive that can still be used."""
    local = _newest([record for record in good if record.kind == KIND_LOCAL])
    kept = [record for record in good if record.kind == KIND_DESTINATION]
    best = _newest(kept)
    # What the folder in use holds; an older archive elsewhere does not speak for it.
    here = _newest([record for record in kept if record.directory == str(destination)])
    nothing = "cli.backup.none_usable" if failed else "cli.backup.none_present"
    if best is not None:
        former = best.directory != str(destination)
        copy = _newer_copy(local, best)
        # A newer copy here: the older archive is not the newest one left.
        if copy is not None and not current:
            lines = [_text("cli.backup.local_copy_present", {"path": copy.path})]
            if here is not None:
                moment = _local_moment(here.created)
                lines.append(_text("cli.backup.newest_missing", {"date": moment}))
            else:
                lines.append(_text(nothing, {"path": destination}))
            return "\n".join(lines)
        # A former folder holds it: say where, so nobody looks at the destination.
        if former:
            return _text("cli.backup.in_former_folder", {"path": destination, "archive": best.path})
        if current:
            return None
        return _text("cli.backup.newest_missing", {"date": _local_moment(best.created)})
    if local is not None:
        return _text("cli.backup.only_local", {"path": destination, "copy": local.path})
    return _text(nothing, {"path": destination})


def _show_status(status: BackupStatus, profile: BackupProfile) -> None:
    never = t("cli.backup.never")
    headline, against = _archive_standing(profile)
    typer.echo(
        t(
            headline,
            vault=status.vault,
            complete=_local_moment(status.last_complete) if status.last_complete else never,
            success=_local_moment(status.last_success) if status.last_success else never,
        )
    )
    if against is not None:
        typer.secho(against, fg=typer.colors.RED)
    for sentence in describe_emptied(status, locale=cli_locale()):
        typer.secho(sentence, fg=typer.colors.YELLOW)
    detail = describe_last_error(status, locale=cli_locale())
    if detail is not None:
        failed_at = _local_moment(status.last_error_at) if status.last_error_at else never
        typer.secho(
            t("cli.backup.status_error", date=failed_at, detail=detail),
            fg=typer.colors.RED,
        )
    if status.late:
        hours = late_after_hours(profile)
        typer.secho(t("cli.backup.status_late", hours=hours), fg=typer.colors.RED)
        _show_command(_RUN_COMMAND, profile.vault_root, profile.memory_root, err=False)


@backup_app.command("list", help=t("cli.backup.list_help"))
def list_command(
    as_json: JsonOption = False,
    vault: VaultOption = None,
    memory_vault: MemoryOption = None,
) -> None:
    """List the archives this computer wrote, without opening any of them."""
    with _reported():
        now = datetime.now(UTC)
        rows: list[dict[str, Any]] = []
        health: list[BackupStatus] = []
        profiles: list[BackupProfile] = []
        # Rows whose folder exists and is not the prepared one; the JSON does not say it.
        elsewhere: set[Path] = set()
        for profile in _selected_to_list(vault, memory_vault).values():
            health.append(status_of(profile, now))
            profiles.append(profile)
            foreign = _foreign_destination(profile)
            for record in sorted(profile.archives, key=lambda r: r.created, reverse=True):
                age = now - datetime.fromisoformat(record.created)
                rows.append(
                    {
                        **asdict(record),
                        "vault": profile.memory_root or profile.vault_root,
                        "age_days": max(age.days, 0),
                        "present": record.path.is_file(),
                        "readable": archive_readable(record.path),
                    }
                )
                if foreign and record.directory == profile.destination:
                    elsewhere.add(record.path)
        if as_json:
            _echo_json({"vaults": [asdict(item) for item in health], "archives": rows})
            return
        for item, profile in zip(health, profiles, strict=True):
            _show_status(item, profile)
        if not rows:
            typer.echo(t("cli.backup.list_empty"))
        for row in rows:
            path = Path(str(row["directory"])) / str(row["name"])
            foreign = path in elsewhere
            gone = not row["present"] and not foreign
            flags = [
                t(f"cli.backup.flag.{flag}")
                for flag, shown in (
                    ("light", not row["history"]),
                    ("pending", row["pending"]),
                    ("unverified", not row["verified"]),
                    ("missing", gone and path.parent.is_dir()),
                    ("unreachable", gone and not path.parent.is_dir()),
                    ("other_folder", foreign),
                    ("unreadable", row["readable"] is False),
                )
                if shown
            ]
            if not row["complete"]:
                flags.append(t("cli.backup.flag.incomplete", count=row["problems"]))
            suffix = f" [{', '.join(flags)}]" if flags else ""
            date = _local_moment(str(row["created"]))
            typer.echo(t("cli.backup.list_row", date=date, path=path) + suffix)
        _show_schedule(_schedule_state())


@backup_app.command("verify", help=t("cli.backup.verify_help"))
def verify_command(
    archive: Annotated[str, typer.Argument(help=t("cli.backup.verify_argument_help"))],
    as_json: JsonOption = False,
) -> None:
    """Reopen one archive and prove every file in it."""
    with _reported():
        _progress(quiet=as_json)("checking")
        path, manifest = verify_named_archive(archive)
        if as_json:
            notices = [item.notice for item in manifest.emptied]
            _echo_json(
                {
                    "archive": str(strip_extended_length_prefix(path)),
                    "valid": True,
                    "files": len(manifest.files),
                    "created": manifest.created,
                    "history_included": manifest.history_included,
                    "pending_operation": manifest.pending_operation,
                    "incomplete": manifest.incomplete,
                    "problems": _problem_rows(manifest.problems),
                    "notices": _notice_rows(notices),
                }
            )
            if manifest.incomplete:
                raise typer.Exit(EXIT_BACKUP_INCOMPLETE)
            return
        _show_verdict(manifest, path)
        if not manifest.history_included:
            _warn([Notice("backup.notice.restored_without_history")])
        if manifest.incomplete:
            raise typer.Exit(EXIT_BACKUP_INCOMPLETE)


@backup_app.command("schedule", help=t("cli.backup.schedule_help"))
def schedule_command(
    at: Annotated[str, typer.Option("--at", help=t("cli.backup.at_help"))] = scheduler.DEFAULT_TIME,
    remove: Annotated[
        bool, typer.Option("--remove", help=t("cli.backup.schedule_remove_help"))
    ] = False,
) -> None:
    """Have the operating system start the backup every day."""
    with _reported():
        if not remove and not read_profiles()[0]:
            raise BackupError("backup.error.not_configured")
        if _platform() == "win32":
            if remove:
                removed = scheduler.remove_task(runner=_SCHEDULE_RUNNER)
                key_name = "unscheduled" if removed else "not_scheduled"
                typer.echo(t(f"cli.backup.{key_name}", name=scheduler.TASK_NAME))
            else:
                scheduler.register_task(at, runner=_SCHEDULE_RUNNER)
                typer.echo(t("cli.backup.scheduled", name=scheduler.TASK_NAME, at=at))
            return
        if remove:
            typer.echo(t("cli.backup.remove_manually"))
            return
        key = "cli.backup.launchd_entry" if _platform() == "darwin" else "cli.backup.cron_entry"
        typer.echo(t(key))
        typer.echo(scheduler.manual_entry(at, _platform()))


def restore_command() -> None:
    """Answer the word people type with the command that restores; restore nothing."""
    typer.secho(t("cli.backup.restore_hint"), err=True)
    raise typer.Exit(EXIT_USAGE_ERROR)


def register_backup_commands(app: typer.Typer) -> None:
    """Mount ``export``, ``import`` and the ``backup`` group on the root command."""
    app.command("export", help=t("cli.backup.export_help"))(export_command)
    app.command("import", help=t("cli.backup.import_help"))(import_command)
    app.command(
        "restore",
        help=t("cli.backup.restore_help"),
        hidden=True,
        # Whatever follows the word, the answer is the same.
        context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    )(restore_command)
    backup_app.command("status", help=t("cli.backup.list_help"), hidden=True)(list_command)
    app.add_typer(backup_app, name="backup")
