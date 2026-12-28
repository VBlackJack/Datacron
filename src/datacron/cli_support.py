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
"""Shared helpers for the ``datacron`` command modules.

The root CLI and the enterprise command module both bind a vault, print, fail, and
log through these helpers. They used to live in ``datacron.cli`` as private names,
which the enterprise module reached through lazy imports of the root CLI.
"""

from __future__ import annotations

import codecs
import ctypes
import importlib
import io
import os
import sys
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, NoReturn

import typer
from pydantic import ValidationError

from datacron.backup import printable, shell_quoted, shows_as_is
from datacron.cli_locale import cli_locale
from datacron.cli_locale import ct as t
from datacron.core.config import (
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    Settings,
    enforce_system_policy,
    get_settings,
)
from datacron.core.durability import atomic_durable_write
from datacron.core.logger import get_logger
from datacron.core.paths import assert_unlinked_host_path, sidecar_vault_config
from datacron.core.policy import (
    SystemPolicyError,
    env_names_an_unreadable_folder,
    resolve_or_keep_spelling,
)
from datacron.i18n import DEFAULT_LOCALE
from datacron.installer_state import same_folder
from datacron.installers.mcp_clients import (
    SCOPE_USER,
    MCPClientError,
    discover_unregistration_targets,
    read_datacron_env,
)
from datacron.setup_wizard import registered_client_entries

__all__ = [
    "EXIT_FAILURE",
    "EXIT_USAGE_ERROR",
    "AssistantMemory",
    "assistant_memory",
    "atomic_write_cli_output",
    "bind_cli_vault",
    "command_lines",
    "confirm",
    "echo_line",
    "fail",
    "fallback_policy_error_settings",
    "is_system_policy_error",
    "log_completion",
    "log_invocation",
    "resolve_vault_root",
    "settings_for_cli_vault",
    "stopping_on_abort",
]

EXIT_FAILURE: Final[int] = 1
EXIT_USAGE_ERROR: Final[int] = 2
# Inside double quotes, cmd or PowerShell still reads these. PowerShell takes the
# curly double quotes for the straight one.
_COMMAND_INDENT: Final[str] = "    "
# Typer carries its own click in recent releases and uses the external one before.
_CLICK_GLOBALS: Final[tuple[str, ...]] = ("typer._click.globals", "click.globals")
_MEMORY_VAULT_OPTION: Final[str] = "--memory-vault"
# There, --memory-vault names the new folder to fill, not the one in use.
_MEMORY_IS_DESTINATION: Final[str] = "migrate-memory"
# `mcp serve` and `mcp install`, the two commands with --vault and no memory option.
_SERVE: Final[str] = "serve"
_DESKTOP_INSTALL: Final[str] = "install"
_ENV_WRITE_PATHS: Final[str] = "DATACRON_WRITE_PATHS"
_DESKTOP_SETUP: Final[tuple[str, ...]] = (
    "datacron", "setup", "--client", "claude-desktop", "--scope", "user",
)  # fmt: skip
# The English answers stay accepted in French: scripts and habits type them.
_YES_ANSWERS: Final[frozenset[str]] = frozenset({"o", "oui", "y", "yes"})
_NO_ANSWERS: Final[frozenset[str]] = frozenset({"n", "non", "no"})
# The logger keeps the root CLI's name so existing log filters and records stay unchanged.
_LOGGER = get_logger("datacron.cli")
_ESCAPE_HANDLER = "datacron-escape"


def command_lines(
    command: Sequence[str],
    options: Sequence[tuple[str, Path | str]],
    *,
    windows: bool | None = None,
) -> list[str]:
    """Return the ``command`` words with their folders, as lines that work when pasted.

    Double quotes are read the same by cmd and PowerShell. A folder they would
    rewrite is given in the PowerShell form, and the line before says so. No line at
    all is returned for a name that cannot be shown as it is. An option named ``""``
    is a positional argument.
    """
    values = [str(value) for _option, value in options]
    if not all(shows_as_is(value) for value in values):
        return []
    on_windows = os.name == "nt" if windows is None else windows
    quoted = shell_quoted(values, windows=on_windows)
    plain = all(value.startswith('"') for value in quoted)
    parts = list(command)
    for (option, _value), value in zip(options, quoted, strict=True):
        if option:
            parts.append(option)
        parts.append(value)
    line = _COMMAND_INDENT + " ".join(parts)
    return [line] if plain or not on_windows else [t("cli.command.powershell_only"), line]


def echo_line(message: str) -> None:
    """Write to stdout via Typer (testable and stream-safe)."""
    typer.echo(message)


def fail(message: str, *, exit_code: int = EXIT_FAILURE) -> NoReturn:
    """Print ``message`` in red on stderr and exit with ``exit_code``."""
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=exit_code)


def confirm(question: str, *, default: bool, err: bool = False) -> bool:
    """Ask a yes or no question in the selected language.

    ``typer.confirm`` only takes the English words, so French has its own loop. Both
    raise ``typer.Abort`` on Ctrl+C and on a closed input. ``err`` asks on the error
    stream, which stays visible when the output of a command goes to a file.
    """
    if cli_locale() == DEFAULT_LOCALE:
        if err:
            return typer.confirm(question, default=default, err=True)
        return typer.confirm(question, default=default)
    hint = t("cli.confirm.default_yes" if default else "cli.confirm.default_no")
    while True:
        answer = typer.prompt(f"{question} {hint}", default="", show_default=False, err=err)
        word = str(answer).strip().casefold()
        if not word:
            return default
        if word in _YES_ANSWERS:
            return True
        if word in _NO_ANSWERS:
            return False
        typer.echo(t("cli.confirm.retry"), err=err)


@contextmanager
def stopping_on_abort(message: str) -> Iterator[None]:
    """Turn an unanswered question into ``message``; wrap only what writes nothing before it.

    The exit code stays the one of an abort.
    """
    try:
        yield
    except typer.Abort:
        typer.echo(err=True)
        fail(message)


def _running_context() -> Any:
    """Return the context of the command being run, or ``None`` when it cannot be told."""
    for name in _CLICK_GLOBALS:
        try:
            return importlib.import_module(name).get_current_context(silent=True)
        except (ImportError, AttributeError):
            continue
    return None


@dataclass(frozen=True, slots=True)
class AssistantMemory:
    """What the client entries of one vault say about a memory vault of its own."""

    roots: list[Path]
    unreadable: list[Path]
    uncertain: bool


def assistant_memory(vault_root: Path) -> AssistantMemory:
    """Return the dedicated memory folders the client entries of this vault name.

    ``uncertain`` is set when the entries could not all be read: one of them may
    name a memory vault, so nothing may be advised as if there were none.
    """
    entries = registered_client_entries(vault_root)
    if entries is None:
        return AssistantMemory([], [], True)
    roots: list[Path] = []
    for entry in entries:
        root = entry.memory_root
        if root is None or same_folder(root, vault_root):
            continue
        if not any(same_folder(root, known) for known in roots):
            roots.append(root)
    return AssistantMemory(roots, list(entries.unreadable), bool(entries.unreadable))


def _known_vaults() -> tuple[list[tuple[str, str | None]], list[str]]:
    """Return the ``(vault, memory)`` folders Datacron knows, and the files it could not read.

    They come from the user-scope client entries and the Companion profile. Project
    files of the current folder are left out: whoever wrote the folder wrote them.
    """
    from datacron.config_contract import read_companion_profile  # noqa: PLC0415

    known: dict[tuple[str, str | None], None] = {}
    unreadable: list[str] = []

    def add(vault: object, memory: object) -> None:
        if isinstance(vault, str) and vault and Path(vault).is_absolute():
            dedicated = memory if isinstance(memory, str) and memory != vault else None
            known[(vault, dedicated or None)] = None

    for target in discover_unregistration_targets(scopes=(SCOPE_USER,)):
        try:
            env = read_datacron_env(target) or {}
        except (MCPClientError, OSError, ValueError, RuntimeError) as exc:
            _LOGGER.warning("cli could not read %s: %s", target.config_path, exc)
            unreadable.append(str(target.config_path))
            continue
        add(env.get("DATACRON_VAULT_ROOT"), env.get("DATACRON_MEMORY_ROOT"))
    try:
        snapshot = read_companion_profile()
    except (OSError, ValueError, RuntimeError) as exc:
        _LOGGER.warning("cli could not read the Companion profile: %s", exc)
    else:
        if snapshot.valid:
            add(snapshot.profile.vault_path, snapshot.profile.memory_vault_path)
        else:
            unreadable.append(snapshot.config_path)
    return list(known), unreadable


def _vault_hint() -> list[str]:
    """Say what to add to the command for each vault Datacron knows, never choosing one."""
    try:
        known, unreadable = _known_vaults()
    except Exception as exc:  # a hint must never replace the error it follows
        _LOGGER.warning("cli could not look for known vaults: %s", exc)
        return []
    unread = []
    if unreadable:
        files = ", ".join(printable(path) for path in unreadable)
        unread.append(t("cli.error.settings_unreadable", files=files))
    if not known:
        return unread or [t("cli.error.no_vault_known")]
    context = _running_context()
    destination = context is not None and context.info_name == _MEMORY_IS_DESTINATION
    takes_memory = (
        context is not None
        and not destination
        and any(_MEMORY_VAULT_OPTION in param.opts for param in context.command.params)
    )
    command = context.info_name if context is not None else None
    answers: list[list[str]] = []
    registrations: list[str] = []
    for vault, memory in known:
        if (
            memory is None
            and command == _DESKTOP_INSTALL
            and any(other is not None and same_folder(vault, held) for held, other in known)
        ):
            # Registering this vault alone would leave its memory vault behind.
            continue
        if memory is not None and command == _DESKTOP_INSTALL:
            # `mcp install` cannot name a memory vault and reads none: setup can.
            registration = command_lines(
                _DESKTOP_SETUP, [("--vault", vault), (_MEMORY_VAULT_OPTION, memory)]
            )
            if registration:
                note = t(
                    "cli.error.memory_needs_setup",
                    vault=printable(vault),
                    memory=printable(memory),
                )
                registrations.extend([note, *registration])
            continue
        options = [("--vault", vault)]
        if memory is not None and takes_memory:
            options.append((_MEMORY_VAULT_OPTION, memory))
        answer = command_lines([], options)
        if not answer:
            continue
        # Only the server binds the memory vault the environment names.
        if memory is not None and command == _SERVE:
            answer.append(t("cli.error.memory_by_variable", memory=memory))
        # Two assistants may hold one vault differently and still give one answer here.
        # Whole answers are compared: the PowerShell notice belongs to each line after it.
        if answer not in answers:
            answers.append(answer)
    lines = [line for answer in answers for line in answer]
    if lines:
        header = "cli.error.known_vaults" if len(answers) == 1 else "cli.error.known_vaults_many"
        lines.insert(0, t(header))
    return [*lines, *registrations, *unread]


def _fail_without_vault(exit_code: int, hint: Sequence[str] | None) -> NoReturn:
    """Refuse for want of a vault, then say how to name one, on stderr only."""
    typer.secho(t("cli.error.no_vault_root"), fg=typer.colors.RED, err=True)
    for line in _vault_hint() if hint is None else hint:
        typer.echo(line, err=True)
    raise typer.Exit(code=exit_code)


def resolve_vault_root(
    explicit: Path | None,
    settings: Settings,
    *,
    error_exit_code: int = EXIT_FAILURE,
    hint: Sequence[str] | None = None,
) -> Path:
    """Return the explicit vault, the configured one, or the current directory if initialized."""
    if explicit is not None:
        return explicit.expanduser().resolve()
    if settings.vault_root is not None:
        return settings.vault_root
    cwd = Path.cwd().resolve()
    if sidecar_vault_config(cwd, memory_root=settings.memory_root, settings=settings).exists():
        env_memory = settings.memory_root
        if env_memory is not None and env_memory.expanduser().resolve() != cwd:
            typer.secho(
                t(
                    "cli.warning.env_memory_root_used",
                    memory_root=env_memory.expanduser().resolve(),
                    vault=cwd,
                ),
                fg=typer.colors.YELLOW,
                err=True,
            )
        return cwd
    _fail_without_vault(error_exit_code, hint)


def _is_within_any(path: Path, roots: list[Path]) -> bool:
    """Whether ``path`` is under a root; one whose disk cannot answer is not."""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return False
    return any(resolved == root or resolved.is_relative_to(root) for root in roots)


def _warn_env_memory_root_ignored(memory_root: Path | None, vault: Path) -> None:
    """Tell the user the environment memory root was dropped for another vault."""
    if memory_root is None:
        return
    typer.secho(
        t("cli.warning.env_memory_root_ignored", memory_root=memory_root, vault=vault),
        fg=typer.colors.YELLOW,
        err=True,
    )


def _warn_env_mounts_ignored(mounts: Mapping[str, Path], vault: Path) -> None:
    """Name the environment read-only mounts dropped for another vault."""
    if not mounts:
        return
    typer.secho(
        t(
            "cli.warning.env_extra_mounts_ignored",
            mounts=", ".join(f"{prefix}={root}" for prefix, root in mounts.items()),
            vault=vault,
        ),
        fg=typer.colors.YELLOW,
        err=True,
    )


def _check_unbound_env_memory(vault: Path, memory_root: Path) -> None:
    """Refuse a self-contained vault, or warn, when the environment memory root is unbound."""
    env_memory = resolve_or_keep_spelling(memory_root.expanduser())
    if env_memory == vault:
        return
    if (vault / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME).is_file():
        fail(
            t(
                "cli.error.self_contained_vault_with_env_memory",
                vault=vault,
                memory_root=env_memory,
            ),
            exit_code=EXIT_USAGE_ERROR,
        )
    typer.secho(
        t("cli.warning.env_memory_root_used", memory_root=env_memory, vault=vault),
        fg=typer.colors.YELLOW,
        err=True,
    )


def settings_for_cli_vault(
    settings: Settings,
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    explicit_vault: bool = False,
    default_empty_write_paths: bool = True,
    runbook_vault: Path | None = None,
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
        resolve_or_keep_spelling(settings.vault_root.expanduser())
        if settings.vault_root is not None
        else None
    )
    foreign_vault = env_vault is not None and env_vault != resolved_vault
    resolved_memory: Path | None
    if memory_root is not None:
        resolved_memory = memory_root.expanduser().resolve()
    elif foreign_vault:
        resolved_memory = None
        _warn_env_memory_root_ignored(settings.memory_root, resolved_vault)
        _warn_env_mounts_ignored(settings.extra_read_vaults, resolved_vault)
    else:
        resolved_memory = settings.memory_root
        if resolved_memory is not None and env_vault is None and explicit_vault:
            _check_unbound_env_memory(resolved_vault, resolved_memory)
    updates: dict[str, object] = {"vault_root": vault_root, "memory_root": resolved_memory}
    if foreign_vault:
        # Environment mounts belong to the vault DATACRON_VAULT_ROOT names, like its memory root.
        updates["extra_read_vaults"] = {}
    if runbook_vault is not None:
        # model_copy skips field validators, so resolve the path here.
        updates["runbook_vault"] = runbook_vault.expanduser().resolve()
    roots: list[Path] = [resolved_vault]
    if resolved_memory is not None and resolved_memory != resolved_vault:
        roots.append(resolved_memory)
    if not settings.read_paths:
        updates["read_paths"] = list(roots)
    write_paths = list(settings.write_paths)
    if foreign_vault:
        write_paths = [path for path in write_paths if _is_within_any(path, roots)]
    # A list emptied by a locked disk is not one nobody filled: it stays empty.
    if (
        not write_paths
        and default_empty_write_paths
        and not env_names_an_unreadable_folder(_ENV_WRITE_PATHS)
    ):
        updates["write_paths"] = list(roots)
    elif write_paths != list(settings.write_paths):
        updates["write_paths"] = write_paths
    return enforce_system_policy(settings.model_copy(update=updates))


def is_system_policy_error(exc: BaseException) -> bool:
    """Return whether ``exc`` is a direct or Pydantic-wrapped ``SystemPolicyError``."""
    if isinstance(exc, SystemPolicyError):
        return True
    if isinstance(exc, ValidationError):
        errors = exc.errors()
        return bool(errors) and all(
            isinstance((err.get("ctx") or {}).get("error"), SystemPolicyError) for err in errors
        )
    return False


def fallback_policy_error_settings(
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    runbook_vault: Path | None = None,
) -> Settings:
    """Build baseline Settings without policy enforcement for ``doctor`` diagnostics."""
    resolved_vault = vault_root.expanduser().resolve()
    resolved_mem = (
        resolve_or_keep_spelling(memory_root.expanduser()) if memory_root is not None else None
    )
    roots = [resolved_vault]
    if resolved_mem is not None and resolved_mem != resolved_vault:
        roots.append(resolved_mem)
    raw_write_paths = os.environ.get("DATACRON_WRITE_PATHS", "").strip()
    parsed_writes = (
        [
            resolve_or_keep_spelling(Path(part.strip()).expanduser())
            for part in raw_write_paths.split(os.pathsep)
            if part.strip()
        ]
        if raw_write_paths
        else []
    )
    raw_runbook_vault = os.environ.get("DATACRON_RUNBOOK_VAULT", "").strip()
    resolved_runbook: Path | None = None
    if runbook_vault is not None:
        resolved_runbook = runbook_vault.expanduser().resolve()
    elif raw_runbook_vault:
        resolved_runbook = Path(raw_runbook_vault).expanduser().resolve()
    return Settings.model_construct(
        vault_root=resolved_vault,
        memory_root=resolved_mem,
        runbook_vault=resolved_runbook,
        read_paths=list(roots),
        write_paths=parsed_writes,
    )


def bind_cli_vault(
    vault: Path | None,
    memory_vault: Path | None,
    *,
    error_exit_code: int = EXIT_FAILURE,
    require_existing: bool = False,
    allow_policy_error: bool = False,
    default_empty_write_paths: bool = True,
    runbook_vault: Path | None = None,
    hint: Sequence[str] | None = None,
) -> tuple[Path, Settings]:
    """Resolve one command's vault and bind its settings, the same way for every command.

    ``require_existing`` refuses a vault directory that does not exist, for the commands
    that would otherwise create a sidecar at a mistyped path.
    """
    try:
        base_settings = get_settings()
    except (SystemPolicyError, ValidationError) as exc:
        if not (allow_policy_error and is_system_policy_error(exc)):
            fail(str(exc), exit_code=error_exit_code)
        raw_env_vault = os.environ.get("DATACRON_VAULT_ROOT", "").strip()
        env_vault = (
            resolve_or_keep_spelling(Path(raw_env_vault).expanduser()) if raw_env_vault else None
        )
        if vault is not None:
            vault_root = vault.expanduser().resolve()
        elif env_vault is not None:
            vault_root = env_vault
        else:
            cwd = Path.cwd().resolve()
            if (cwd / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME).exists():
                vault_root = cwd
            else:
                _fail_without_vault(error_exit_code, hint)
        foreign_vault = env_vault is not None and env_vault != vault_root
        raw_env_mem = os.environ.get("DATACRON_MEMORY_ROOT", "").strip()
        eff_mem = (
            memory_vault
            if memory_vault is not None
            else (None if foreign_vault else (Path(raw_env_mem) if raw_env_mem else None))
        )
        return vault_root, fallback_policy_error_settings(
            vault_root, memory_root=eff_mem, runbook_vault=runbook_vault
        )
    vault_root = resolve_vault_root(
        vault, base_settings, error_exit_code=error_exit_code, hint=hint
    )
    if require_existing and not vault_root.is_dir():
        fail(t("cli.error.vault_not_found", path=vault_root), exit_code=EXIT_USAGE_ERROR)
    try:
        return vault_root, settings_for_cli_vault(
            base_settings,
            vault_root,
            memory_root=memory_vault,
            explicit_vault=vault is not None,
            default_empty_write_paths=default_empty_write_paths,
            runbook_vault=runbook_vault,
        )
    except SystemPolicyError as exc:
        if not allow_policy_error:
            fail(str(exc), exit_code=error_exit_code)
        return vault_root, fallback_policy_error_settings(
            vault_root,
            memory_root=memory_vault if memory_vault is not None else base_settings.memory_root,
            runbook_vault=(
                runbook_vault if runbook_vault is not None else base_settings.runbook_vault
            ),
        )


def log_invocation(name: str, **details: object) -> float:
    """Log the start of CLI command ``name`` and return its start time."""
    started = time.perf_counter()
    _LOGGER.info("cli.%s started %s", name, details)
    return started


def log_completion(name: str, started: float) -> None:
    """Log the completion of CLI command ``name`` with its duration."""
    duration_ms = (time.perf_counter() - started) * 1000
    _LOGGER.info("cli.%s completed in %.1fms", name, duration_ms)


def atomic_write_cli_output(output: Path, content: str) -> Path:
    """Write a CLI export artifact atomically, refusing symlinked path components."""
    raw_abs = assert_unlinked_host_path(output, allow_missing=True)
    resolved_out = raw_abs.parent.resolve() / raw_abs.name
    resolved_out.parent.mkdir(parents=True, exist_ok=True)
    atomic_durable_write(resolved_out, content.encode("utf-8"))
    return resolved_out


def _escape_unwritable(error: UnicodeError) -> tuple[str, int]:
    """Write a character the output cannot hold as a JSON escape."""
    if not isinstance(error, UnicodeEncodeError):
        raise error
    units = error.object[error.start : error.end].encode("utf-16-be", "surrogatepass")
    escaped = (f"\\u{units[i] << 8 | units[i + 1]:04x}" for i in range(0, len(units), 2))
    return "".join(escaped), error.end


codecs.register_error(_ESCAPE_HANDLER, _escape_unwritable)


def tolerate_unwritable_output() -> None:
    """Keep a print from failing on a character the output's code page lacks.

    A redirected or piped output uses the code page of the machine. A folder name outside it
    must not turn a setup or a removal that worked into a failure. The escape is the JSON one,
    so a redirected JSON answer still reads back as the same text.
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors=_ESCAPE_HANDLER)


# The identifier Windows gives the Documents folder of the current user.
_DOCUMENTS_ID: Final[str] = "FDD39AD0-238F-46AF-ADB4-6C85480369C7"
# KF_FLAG_DONT_VERIFY: the path is wanted even while the folder is missing or offline.
_DOCUMENTS_FLAGS: Final[int] = 0x4000


def _windows_documents() -> Path | None:
    """Ask Windows where Documents is: OneDrive or a company policy can move it."""
    documents: Path | None = None
    if sys.platform == "win32":
        folder_id = ctypes.create_string_buffer(uuid.UUID(_DOCUMENTS_ID).bytes_le)
        found = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32
        if (
            shell32.SHGetKnownFolderPath(folder_id, _DOCUMENTS_FLAGS, None, ctypes.byref(found))
            == 0
        ):
            documents = Path(found.value) if found.value else None
        # The caller frees the text, whether or not the folder was found.
        ctypes.windll.ole32.CoTaskMemFree(found)
    return documents


def documents_folder() -> Path:
    """Return the Documents folder of the current user."""
    return _windows_documents() or Path.home() / "Documents"
