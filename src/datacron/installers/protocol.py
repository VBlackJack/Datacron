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
"""Install Datacron's memory protocol into supported client instructions."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, TypeAlias

from datacron.core.logger import get_logger
from datacron.core.memory_protocol import (
    PROTOCOL_BLOCK,
    PROTOCOL_MARKER_BEGIN,
    PROTOCOL_MARKER_END,
    SESSION_START_INSTRUCTION,
    WINDSURF_PROTOCOL_BLOCK,
)
from datacron.i18n import DEFAULT_LOCALE, t
from datacron.installers.foreign_files import foreign_file_check, replace_foreign_file
from datacron.installers.mcp_clients import (
    ALL_CLIENT_IDS,
    ANTIGRAVITY,
    CLAUDE_CODE,
    CLAUDE_DESKTOP,
    CODEX_CLI,
    CURSOR,
    GEMINI_CLI,
    LMSTUDIO,
    SCOPE_PROJECT,
    SCOPE_USER,
    VS_CODE,
    WINDSURF,
    client_display_name,
    detect_clients,
)

__all__ = [
    "DETAIL_ALREADY_ABSENT",
    "DETAIL_ALREADY_INSTALLED",
    "DETAIL_FOREIGN_FILE_UNCHANGED",
    "DETAIL_INSTALLED",
    "DETAIL_MANUAL_SETUP_REQUIRED",
    "DETAIL_NO_PROJECT_TARGET_PREFIX",
    "DETAIL_NO_USER_TARGET",
    "DETAIL_OBSOLETE_BLOCK_REMOVED",
    "DETAIL_REMOVED",
    "PROTOCOL_ALL",
    "PROTOCOL_BLOCK",
    "PROTOCOL_CLIENT_IDS",
    "PROTOCOL_MARKER_BEGIN",
    "PROTOCOL_MARKER_END",
    "WINDSURF_PROTOCOL_BLOCK",
    "ProtocolInstallOutcome",
    "claude_desktop_manual_install",
    "claude_desktop_manual_uninstall",
    "cursor_manual_instructions",
    "install_memory_protocol",
    "protocol_block_for_client",
    "uninstall_memory_protocol",
]


def protocol_block_for_client(client_id: str) -> str:
    """Return the protocol block variant tailored for ``client_id``."""
    return WINDSURF_PROTOCOL_BLOCK if client_id == WINDSURF else PROTOCOL_BLOCK


_LOGGER = get_logger(__name__)

PROTOCOL_ALL: Final[str] = "all"
_PROTOCOL_EXCLUDED_CLIENT_IDS: Final[tuple[str, ...]] = (LMSTUDIO,)
PROTOCOL_CLIENT_IDS: Final[tuple[str, ...]] = tuple(
    client_id for client_id in ALL_CLIENT_IDS if client_id not in _PROTOCOL_EXCLUDED_CLIENT_IDS
)


# Fixed ``ProtocolInstallOutcome.detail`` values. They stay English here: the outcome
# is also read by the JSON ``protocol status`` output and by library callers. The CLI
# recognises these exact values and renders them in its own locale.
DETAIL_INSTALLED: Final[str] = "installed"
DETAIL_ALREADY_INSTALLED: Final[str] = "already installed"
DETAIL_REMOVED: Final[str] = "removed"
DETAIL_ALREADY_ABSENT: Final[str] = "already absent"
DETAIL_FOREIGN_FILE_UNCHANGED: Final[str] = (
    "foreign file left unchanged; no Datacron protocol markers"
)
DETAIL_NO_USER_TARGET: Final[str] = "no validated user-scope instruction target; use project scope"
DETAIL_NO_PROJECT_TARGET_PREFIX: Final[str] = "no project-scope protocol target for "
DETAIL_OBSOLETE_BLOCK_REMOVED: Final[str] = (
    "obsolete global-rule block removed; manual setup required"
)
DETAIL_MANUAL_SETUP_REQUIRED: Final[str] = "manual setup required; no user-global rules file"


def cursor_manual_instructions(locale: str = DEFAULT_LOCALE) -> str:
    """Return the text that tells the operator to paste the block into Cursor settings."""
    return t("protocol.cursor_manual", locale=locale, block=PROTOCOL_BLOCK)


def claude_desktop_manual_install(locale: str = DEFAULT_LOCALE) -> str:
    """Return the Claude Desktop install note (no rules file exists for this client)."""
    return t(
        "protocol.claude_desktop_install",
        locale=locale,
        instruction=SESSION_START_INSTRUCTION,
    )


def claude_desktop_manual_uninstall(locale: str = DEFAULT_LOCALE) -> str:
    """Return the Claude Desktop uninstall note (no rules file exists for this client)."""
    return t("protocol.claude_desktop_uninstall", locale=locale)


_CURSOR_RULE_FRONTMATTER: Final[str] = (
    "---\ndescription: Datacron memory protocol\nalwaysApply: true\n---"
)
_CURSOR_RULE_CONTENT: Final[str] = f"{_CURSOR_RULE_FRONTMATTER}\n{PROTOCOL_BLOCK}\n"
_CURSOR_RULE_RELATIVE_PATH: Final[Path] = Path(".cursor") / "rules" / "datacron.mdc"
_VSCODE_RULE_FRONTMATTER: Final[str] = "\n".join(
    (
        "---",
        "name: Datacron memory protocol",
        "description: Load Datacron memory before answering",
        'applyTo: "**"',
        "---",
    )
)
_VSCODE_RULE_CONTENT: Final[str] = f"{_VSCODE_RULE_FRONTMATTER}\n{PROTOCOL_BLOCK}\n"
_VSCODE_USER_RULE_RELATIVE_PATH: Final[Path] = (
    Path(".copilot") / "instructions" / "datacron.instructions.md"
)
_ANTIGRAVITY_PROJECT_INSTRUCTION_RELATIVE_PATH: Final[Path] = Path("GEMINI.md")
_PROJECT_PROTOCOL_CLIENT_IDS: Final[tuple[str, ...]] = (CURSOR, ANTIGRAVITY)
_WINDSURF_GLOBAL_RULE_MAX_CHARS: Final[int] = 6000

_Operation: TypeAlias = Literal["install", "uninstall"]
_Scope: TypeAlias = Literal["user", "project"]


class ProtocolInstallError(RuntimeError):
    """Raised when an instruction file cannot be edited safely."""


@dataclass(frozen=True)
class ProtocolInstallOutcome:
    """Result of one protocol instruction-file operation.

    Attributes:
        manual_instructions: Optional text that the operator must install through
            the client UI when no supported user-global instruction file exists.
    """

    client_id: str
    display_name: str
    instruction_path: Path | None
    successful: bool
    changed: bool
    skipped: bool
    detail: str
    manual_instructions: str | None = None


def install_memory_protocol(
    client: str = PROTOCOL_ALL,
    *,
    project_dir: Path | None = None,
    scope: str = SCOPE_USER,
    locale: str = DEFAULT_LOCALE,
) -> list[ProtocolInstallOutcome]:
    """Install or refresh the protocol for one client in one concrete scope."""
    concrete_scope = _validate_scope(scope)
    selected = _select_install_clients(client, scope=concrete_scope)
    _validate_project_dir(selected, project_dir=project_dir, scope=concrete_scope)
    return _apply_to_clients(
        selected,
        operation="install",
        project_dir=project_dir,
        scope=concrete_scope,
        locale=locale,
    )


def uninstall_memory_protocol(
    client: str = PROTOCOL_ALL,
    *,
    project_dir: Path | None = None,
    scope: str = SCOPE_USER,
    locale: str = DEFAULT_LOCALE,
) -> list[ProtocolInstallOutcome]:
    """Remove the protocol for one client in one concrete scope."""
    concrete_scope = _validate_scope(scope)
    selected = _select_uninstall_clients(client, scope=concrete_scope)
    _validate_project_dir(selected, project_dir=project_dir, scope=concrete_scope)
    return _apply_to_clients(
        selected,
        operation="uninstall",
        project_dir=project_dir,
        scope=concrete_scope,
        locale=locale,
    )


def _select_install_clients(client: str, *, scope: _Scope) -> tuple[str, ...]:
    _validate_client(client)
    if scope == SCOPE_PROJECT:
        if client != PROTOCOL_ALL:
            return (client,)
        detected = set(detect_clients(include=(ANTIGRAVITY,)))
        return tuple(
            client_id
            for client_id in _PROJECT_PROTOCOL_CLIENT_IDS
            if client_id == CURSOR or client_id in detected
        )
    if client != PROTOCOL_ALL:
        return (client,)
    return detect_clients(include=PROTOCOL_CLIENT_IDS)


def _select_uninstall_clients(client: str, *, scope: _Scope) -> tuple[str, ...]:
    _validate_client(client)
    if scope == SCOPE_PROJECT:
        return _PROJECT_PROTOCOL_CLIENT_IDS if client == PROTOCOL_ALL else (client,)
    if client != PROTOCOL_ALL:
        return (client,)
    detected = set(detect_clients(include=PROTOCOL_CLIENT_IDS))
    return tuple(
        client_id
        for client_id in PROTOCOL_CLIENT_IDS
        if client_id in detected or any(path.is_file() for path in _uninstall_paths(client_id))
    )


def _validate_client(client: str) -> None:
    if client != PROTOCOL_ALL and client not in PROTOCOL_CLIENT_IDS:
        raise ValueError(
            f"Unknown protocol client {client!r}. Expected 'all' or one of "
            f"{list(PROTOCOL_CLIENT_IDS)}."
        )


def _validate_scope(scope: str) -> _Scope:
    if scope == SCOPE_USER:
        return "user"
    if scope == SCOPE_PROJECT:
        return "project"
    raise ValueError(
        f"Unknown protocol scope {scope!r}. Expected {SCOPE_USER!r} or {SCOPE_PROJECT!r}."
    )


def _validate_project_dir(
    clients: tuple[str, ...],
    *,
    project_dir: Path | None,
    scope: _Scope,
) -> None:
    if (
        scope == SCOPE_PROJECT
        and any(client_id in _PROJECT_PROTOCOL_CLIENT_IDS for client_id in clients)
        and project_dir is None
    ):
        raise ValueError("A project directory is required for the project protocol target.")


def _apply_to_clients(
    clients: tuple[str, ...],
    *,
    operation: _Operation,
    project_dir: Path | None,
    scope: _Scope,
    locale: str = DEFAULT_LOCALE,
) -> list[ProtocolInstallOutcome]:
    outcomes: list[ProtocolInstallOutcome] = []
    for client_id in clients:
        display_name = client_display_name(client_id)
        if scope == SCOPE_PROJECT:
            if client_id not in _PROJECT_PROTOCOL_CLIENT_IDS:
                outcomes.append(_project_scope_skip(client_id, display_name))
                continue
            if project_dir is None:  # pragma: no cover - validated before dispatch
                raise ValueError("A project directory is required for the project protocol target.")
            if client_id == CURSOR:
                outcome = (
                    _install_cursor_project_rule(project_dir, display_name, locale=locale)
                    if operation == "install"
                    else _uninstall_cursor_project_rule(project_dir, display_name)
                )
            else:
                outcome = _apply_to_path(
                    client_id,
                    display_name,
                    _antigravity_project_instruction_path(project_dir),
                    operation=operation,
                    locale=locale,
                )
            outcomes.append(outcome)
            continue
        if client_id == ANTIGRAVITY:
            outcomes.append(
                ProtocolInstallOutcome(
                    client_id=client_id,
                    display_name=display_name,
                    instruction_path=None,
                    successful=True,
                    changed=False,
                    skipped=True,
                    detail=DETAIL_NO_USER_TARGET,
                )
            )
            continue
        if client_id == CLAUDE_DESKTOP:
            outcomes.append(
                ProtocolInstallOutcome(
                    client_id=client_id,
                    display_name=display_name,
                    instruction_path=None,
                    successful=True,
                    changed=False,
                    skipped=True,
                    detail=(
                        claude_desktop_manual_install()
                        if operation == "install"
                        else claude_desktop_manual_uninstall()
                    ),
                )
            )
            continue
        if client_id == CURSOR and operation == "install":
            outcomes.append(_install_cursor_protocol(display_name, locale=locale))
            continue
        if client_id == VS_CODE:
            outcomes.append(
                _apply_owned_rule_file(
                    client_id,
                    display_name,
                    _vscode_user_rule_path(),
                    _VSCODE_RULE_CONTENT,
                    operation=operation,
                    locale=locale,
                )
            )
            continue
        paths = (
            (_install_path(client_id),) if operation == "install" else _uninstall_paths(client_id)
        )
        for path in paths:
            outcomes.append(
                _apply_to_path(client_id, display_name, path, operation=operation, locale=locale)
            )
    return outcomes


def _project_scope_skip(client_id: str, display_name: str) -> ProtocolInstallOutcome:
    return ProtocolInstallOutcome(
        client_id=client_id,
        display_name=display_name,
        instruction_path=None,
        successful=True,
        changed=False,
        skipped=True,
        detail=f"{DETAIL_NO_PROJECT_TARGET_PREFIX}{client_id}",
    )


def _is_project_rule_installed_at_home(path: Path) -> bool:
    """Report a project-scope Cursor rule sitting where a user-scope block would."""
    if path != Path.home() / _CURSOR_RULE_RELATIVE_PATH or not path.is_file():
        return False
    try:
        text, _has_bom = _read_text(path)
    except (OSError, UnicodeError):
        return False
    return text == _CURSOR_RULE_CONTENT


def _install_cursor_protocol(
    display_name: str, *, locale: str = DEFAULT_LOCALE
) -> ProtocolInstallOutcome:
    """Remove obsolete Cursor blocks and return manual global-rule instructions."""
    paths = _cursor_instruction_paths()
    current_path: Path | None = None
    changed = False
    # Validate every existing file, and that each rewrite would be accepted,
    # before changing either one. A malformed or linked legacy file must not
    # leave the migration half-applied.
    defect = _cursor_legacy_defect(locale=locale)
    if defect is not None:
        _LOGGER.warning("Protocol install failed for %s: %s", display_name, defect.detail)
        return ProtocolInstallOutcome(
            client_id=CURSOR,
            display_name=display_name,
            instruction_path=defect.path,
            successful=False,
            changed=False,
            skipped=False,
            detail=defect.detail,
            manual_instructions=cursor_manual_instructions(),
        )
    try:
        for current_path in paths:
            if _is_project_rule_installed_at_home(current_path):
                # A project-scope rule that landed in the home directory, because
                # --project defaults to the working directory and nothing requires
                # that directory to be a project. It occupies the exact path a
                # legacy user-scope block used, so stripping it leaves an orphan
                # frontmatter file that is non-blank and therefore not deleted -
                # and Cursor then applies an empty rule with alwaysApply: true. It
                # is left alone: it is a rule this product wrote, not a leftover.
                continue
            removed = _remove_protocol_block(current_path, delete_if_empty=True, locale=locale)
            changed = removed or changed
    except (OSError, UnicodeError, ProtocolInstallError) as exc:
        _LOGGER.warning("Protocol install failed for %s: %s", display_name, exc)
        return ProtocolInstallOutcome(
            client_id=CURSOR,
            display_name=display_name,
            instruction_path=current_path,
            successful=False,
            changed=changed,
            skipped=False,
            detail=str(exc),
            manual_instructions=cursor_manual_instructions(),
        )

    detail = DETAIL_OBSOLETE_BLOCK_REMOVED if changed else DETAIL_MANUAL_SETUP_REQUIRED
    return ProtocolInstallOutcome(
        client_id=CURSOR,
        display_name=display_name,
        instruction_path=None,
        successful=True,
        changed=changed,
        skipped=True,
        detail=detail,
        manual_instructions=cursor_manual_instructions(),
    )


def _cursor_project_rule_path(project_dir: Path) -> Path:
    """Return the dedicated Cursor project-rule path for ``project_dir``."""
    return project_dir / _CURSOR_RULE_RELATIVE_PATH


def _antigravity_project_instruction_path(project_dir: Path) -> Path:
    """Return Antigravity's workspace instruction path for ``project_dir``."""
    return project_dir / _ANTIGRAVITY_PROJECT_INSTRUCTION_RELATIVE_PATH


def _install_cursor_project_rule(
    project_dir: Path,
    display_name: str,
    *,
    locale: str = DEFAULT_LOCALE,
) -> ProtocolInstallOutcome:
    """Create or canonically refresh Datacron's dedicated Cursor project rule."""
    path = _cursor_project_rule_path(project_dir)
    try:
        text, has_bom = _read_text(path)
        if path.exists() and text.strip() and _find_protocol_span(text) is None:
            raise ProtocolInstallError(
                f"{path} has no Datacron protocol markers; refusing to overwrite"
            )
        changed = has_bom or text != _CURSOR_RULE_CONTENT
        if changed:
            _atomic_write_text(path, _CURSOR_RULE_CONTENT, has_bom=False, locale=locale)
    except (OSError, UnicodeError, ProtocolInstallError) as exc:
        _LOGGER.warning("Cursor project protocol install failed for %s: %s", display_name, exc)
        return ProtocolInstallOutcome(
            client_id=CURSOR,
            display_name=display_name,
            instruction_path=path,
            successful=False,
            changed=False,
            skipped=False,
            detail=str(exc),
        )
    return ProtocolInstallOutcome(
        client_id=CURSOR,
        display_name=display_name,
        instruction_path=path,
        successful=True,
        changed=changed,
        skipped=False,
        detail=DETAIL_INSTALLED if changed else DETAIL_ALREADY_INSTALLED,
    )


def _uninstall_cursor_project_rule(
    project_dir: Path,
    display_name: str,
) -> ProtocolInstallOutcome:
    """Delete Datacron's dedicated Cursor project rule when its markers prove ownership."""
    path = _cursor_project_rule_path(project_dir)
    try:
        if not path.exists():
            return ProtocolInstallOutcome(
                client_id=CURSOR,
                display_name=display_name,
                instruction_path=path,
                successful=True,
                changed=False,
                skipped=False,
                detail=DETAIL_ALREADY_ABSENT,
            )
        text, _has_bom = _read_text(path)
        if _find_protocol_span(text) is None:
            return ProtocolInstallOutcome(
                client_id=CURSOR,
                display_name=display_name,
                instruction_path=path,
                successful=True,
                changed=False,
                skipped=True,
                detail=DETAIL_FOREIGN_FILE_UNCHANGED,
            )
        path.unlink()
    except (OSError, UnicodeError, ProtocolInstallError) as exc:
        _LOGGER.warning("Cursor project protocol uninstall failed for %s: %s", display_name, exc)
        return ProtocolInstallOutcome(
            client_id=CURSOR,
            display_name=display_name,
            instruction_path=path,
            successful=False,
            changed=False,
            skipped=False,
            detail=str(exc),
        )
    return ProtocolInstallOutcome(
        client_id=CURSOR,
        display_name=display_name,
        instruction_path=path,
        successful=True,
        changed=True,
        skipped=False,
        detail=DETAIL_REMOVED,
    )


def _apply_to_path(
    client_id: str,
    display_name: str,
    path: Path,
    *,
    operation: _Operation,
    locale: str = DEFAULT_LOCALE,
) -> ProtocolInstallOutcome:
    try:
        changed = (
            _install_block(
                path,
                block=protocol_block_for_client(client_id),
                max_chars=(_WINDSURF_GLOBAL_RULE_MAX_CHARS if client_id == WINDSURF else None),
                locale=locale,
            )
            if operation == "install"
            else _remove_protocol_block(path, delete_if_empty=client_id == CURSOR, locale=locale)
        )
    except (OSError, UnicodeError, ProtocolInstallError) as exc:
        _LOGGER.warning("Protocol %s failed for %s: %s", operation, display_name, exc)
        return ProtocolInstallOutcome(
            client_id=client_id,
            display_name=display_name,
            instruction_path=path,
            successful=False,
            changed=False,
            skipped=False,
            detail=str(exc),
        )
    if operation == "install":
        detail = DETAIL_INSTALLED if changed else DETAIL_ALREADY_INSTALLED
    else:
        detail = DETAIL_REMOVED if changed else DETAIL_ALREADY_ABSENT
    return ProtocolInstallOutcome(
        client_id=client_id,
        display_name=display_name,
        instruction_path=path,
        successful=True,
        changed=changed,
        skipped=False,
        detail=detail,
    )


def _install_path(client_id: str) -> Path:
    home = Path.home()
    if client_id == CLAUDE_CODE:
        return home / ".claude" / "CLAUDE.md"
    if client_id == GEMINI_CLI:
        return home / ".gemini" / "GEMINI.md"
    if client_id == CODEX_CLI:
        return home / ".codex" / "AGENTS.md"
    if client_id == WINDSURF:
        return home / ".codeium" / "windsurf" / "memories" / "global_rules.md"
    raise ValueError(f"Client {client_id!r} has no protocol instruction path.")


def _uninstall_paths(client_id: str) -> tuple[Path, ...]:
    if client_id in {CLAUDE_DESKTOP, ANTIGRAVITY}:
        return ()
    if client_id == VS_CODE:
        return (_vscode_user_rule_path(),)
    if client_id != CURSOR:
        return (_install_path(client_id),)
    paths = _cursor_instruction_paths()
    existing = tuple(path for path in paths if path.is_file())
    modern = paths[0]
    return existing or (modern,)


def _cursor_instruction_paths() -> tuple[Path, Path]:
    """Return obsolete Cursor paths used by earlier Datacron releases."""
    home = Path.home()
    return (
        home / ".cursor" / "rules" / "datacron.mdc",
        home / ".cursorrules",
    )


def _vscode_user_rule_path() -> Path:
    """Return VS Code's cross-workspace user instruction file for Datacron."""
    return Path.home() / _VSCODE_USER_RULE_RELATIVE_PATH


def _apply_owned_rule_file(
    client_id: str,
    display_name: str,
    path: Path,
    content: str,
    *,
    operation: _Operation,
    locale: str = DEFAULT_LOCALE,
) -> ProtocolInstallOutcome:
    """Install or remove a dedicated rule file without touching foreign bytes."""
    try:
        if operation == "install":
            text, has_bom, raw_bytes = _read_text_with_bytes(path)
            # An empty file has no foreign content to protect, and refusing it
            # left the install permanently stuck on nothing: a killed run, a
            # crash between metadata and data, a New-Item or a placeholder
            # committed to a repository all produce zero bytes, and the message
            # spoke of content the file does not have.
            if raw_bytes is not None and text.strip() and _find_protocol_span(text) is None:
                raise ProtocolInstallError(
                    f"{path} has no Datacron protocol markers; refusing to overwrite"
                )
            changed = has_bom or text != content
            if changed:
                _atomic_write_text(
                    path,
                    content,
                    has_bom=False,
                    expected_bytes=raw_bytes,
                    expect_absent=raw_bytes is None,
                    locale=locale,
                )
            detail = DETAIL_INSTALLED if changed else DETAIL_ALREADY_INSTALLED
            skipped = False
        elif not path.exists():
            changed = False
            detail = DETAIL_ALREADY_ABSENT
            skipped = False
        else:
            text, _has_bom = _read_text(path)
            if _find_protocol_span(text) is None:
                return ProtocolInstallOutcome(
                    client_id=client_id,
                    display_name=display_name,
                    instruction_path=path,
                    successful=True,
                    changed=False,
                    skipped=True,
                    detail=DETAIL_FOREIGN_FILE_UNCHANGED,
                )
            path.unlink()
            changed = True
            detail = DETAIL_REMOVED
            skipped = False
    except (OSError, UnicodeError, ProtocolInstallError) as exc:
        _LOGGER.warning("Protocol %s failed for %s: %s", operation, display_name, exc)
        return ProtocolInstallOutcome(
            client_id=client_id,
            display_name=display_name,
            instruction_path=path,
            successful=False,
            changed=False,
            skipped=False,
            detail=str(exc),
        )
    return ProtocolInstallOutcome(
        client_id=client_id,
        display_name=display_name,
        instruction_path=path,
        successful=True,
        changed=changed,
        skipped=skipped,
        detail=detail,
    )


def _install_block(
    path: Path,
    *,
    block: str = PROTOCOL_BLOCK,
    max_chars: int | None = None,
    locale: str = DEFAULT_LOCALE,
) -> bool:
    text, has_bom, raw_bytes = _read_text_with_bytes(path)
    newline = _detect_newline(text)
    rendered = block.replace("\n", newline)
    span = _find_protocol_span(text)
    if span is None:
        updated = f"{text}{newline if text else ''}{rendered}{newline}"
    else:
        start, end = span
        updated = f"{text[:start]}{rendered}{text[end:]}"
    if max_chars is not None and len(updated) > max_chars:
        # Say how far over, and by whose bytes. The protocol block alone takes most
        # of this client's whole budget, so for most users the
        # answer is not "shorten your rules" but "this client cannot hold both",
        # and a bare limit message sent them looking for their own text to cut.
        raise ProtocolInstallError(
            f"{path} would be {len(updated)} characters against a client limit of "
            f"{max_chars}. The Datacron block is {len(rendered)} of them, and your "
            f"existing rules are {len(text)}. This client's budget cannot hold both; "
            "keep the protocol in a project-scope rule file, or shorten the global "
            "rules by at least "
            f"{len(updated) - max_chars} characters."
        )
    if updated == text:
        return False
    _atomic_write_text(
        path,
        updated,
        has_bom=has_bom,
        expected_bytes=raw_bytes,
        expect_absent=raw_bytes is None,
        locale=locale,
    )
    return True


def _block_removal_text(text: str, span: tuple[int, int]) -> str:
    """Return ``text`` without the marked block and the newline that followed it."""
    start, end = span
    prefix = text[:start]
    suffix = text[end:]
    newline = _detect_newline(text)
    if suffix in ("", newline):
        suffix = ""
        if prefix.endswith(newline):
            prefix = prefix[: -len(newline)]
    return f"{prefix}{suffix}"


def _remove_protocol_block(
    path: Path, *, delete_if_empty: bool, locale: str = DEFAULT_LOCALE
) -> bool:
    """Remove only the marked block, optionally deleting an emptied file.

    Deleting a link with ``path.unlink()`` removes the link and leaves its target
    untouched, which is intended: a link that held only the block carries nothing
    else to preserve. A link that would be rewritten is refused by the writer.
    """
    if not path.is_file():
        return False
    text, has_bom, raw_bytes = _read_text_with_bytes(path)
    span = _find_protocol_span(text)
    if span is None:
        return False
    updated = _block_removal_text(text, span)
    if delete_if_empty and not updated.strip():
        path.unlink()
        return True
    _atomic_write_text(
        path,
        updated,
        has_bom=has_bom,
        expected_bytes=raw_bytes,
        expect_absent=raw_bytes is None,
        locale=locale,
    )
    return True


@dataclass(frozen=True)
class _LegacyDefect:
    """A legacy Cursor file the installer would refuse to migrate."""

    path: Path
    reason: Literal["defect", "linked"]
    detail: str


def _cursor_legacy_defect(*, locale: str = DEFAULT_LOCALE) -> _LegacyDefect | None:
    """Return the first legacy Cursor file the installer would refuse, in install order.

    A file is refused when it cannot be read as UTF-8, carries broken markers, or
    holds a block that would be rewritten (other content stays) through a link or
    beside a linked backup. A link with no block, and a block-only file that would
    be deleted, are not refused. Permission and read-only failures are not
    predicted: they can still stop the migration at write time.
    """
    for path in _cursor_instruction_paths():
        try:
            if not path.is_file():
                continue
            text, _has_bom = _read_text(path)
            span = _find_protocol_span(text)
        except (OSError, UnicodeError, ProtocolInstallError) as exc:
            return _LegacyDefect(path=path, reason="defect", detail=str(exc))
        if span is None or _is_project_rule_installed_at_home(path):
            continue
        if not _block_removal_text(text, span).strip():
            continue
        refusal = foreign_file_check(path, locale=locale)
        if refusal is not None:
            reason: Literal["defect", "linked"] = "linked" if refusal.kind == "linked" else "defect"
            return _LegacyDefect(path=path, reason=reason, detail=refusal.message)
    return None


def _find_protocol_span(text: str) -> tuple[int, int] | None:
    begin_count = text.count(PROTOCOL_MARKER_BEGIN)
    end_count = text.count(PROTOCOL_MARKER_END)
    if begin_count == 0 and end_count == 0:
        return None
    if begin_count != 1 or end_count != 1:
        raise ProtocolInstallError("protocol markers are missing or duplicated; refusing to edit")
    start = text.index(PROTOCOL_MARKER_BEGIN)
    end = text.index(PROTOCOL_MARKER_END)
    if end < start:
        raise ProtocolInstallError("protocol markers are out of order; refusing to edit")
    return start, end + len(PROTOCOL_MARKER_END)


def _read_text_with_bytes(path: Path) -> tuple[str, bool, bytes | None]:
    if not path.exists():
        return "", False, None
    payload = path.read_bytes()
    has_bom = payload.startswith(codecs.BOM_UTF8)
    raw = payload[len(codecs.BOM_UTF8) :] if has_bom else payload
    return raw.decode("utf-8"), has_bom, payload


def _read_text(path: Path) -> tuple[str, bool]:
    text, has_bom, _raw = _read_text_with_bytes(path)
    return text, has_bom


def _detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _atomic_write_text(
    path: Path,
    text: str,
    *,
    has_bom: bool,
    expected_bytes: bytes | None = None,
    expect_absent: bool = False,
    locale: str = DEFAULT_LOCALE,
) -> None:
    """Replace an instruction file durably, keeping the bytes it had.

    These files belong to the user's editor, not to Datacron: the shared writer
    refuses a link, keeps a copy of a file it really changes, and leaves an
    unchanged file alone.
    """
    payload = text.encode("utf-8")
    if has_bom:
        payload = codecs.BOM_UTF8 + payload
    replace_foreign_file(
        path,
        payload,
        error=ProtocolInstallError,
        expected_bytes=expected_bytes,
        expect_absent=expect_absent,
        locale=locale,
    )
