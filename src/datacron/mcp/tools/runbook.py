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
"""The runbook capture: file one durable fact in the right runbook and section.

The capture is composed from parts that already exist or are pure: routing
(``organization.runbooks``), rendering (``organization.runbook_entries``), the
write boundary (``core.runbook_scope``) and, per runbook domain, a writer
confined to that domain's root that shares the ordinary writer's locks,
operation journal and recovery. It never adds a frontmatter block to a file
that has none, never writes ``origin`` or ``confidence``, and never runs git: it
only reads files to refuse a write while git is busy (``core.runbook_git``).
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import ToolAnnotations
from pydantic import Field

from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import (
    RUNBOOK_CAPTURE_KINDS,
    RUNBOOK_EXCLUDED_DIRECTORIES,
    RUNBOOK_MARKDOWN_SUFFIX,
    RUNBOOK_NAMING_SLUG,
    TOOL_PROFILE_ESSENTIAL,
    RunbookTemplate,
)
from datacron.core.durability import (
    DurabilityUnavailableError,
    ReadOnlyModeError,
    RecoveryRequiredError,
    VaultLockBusyError,
    read_bytes_with_windows_retry,
)
from datacron.core.frontmatter import (
    FrontmatterError,
    has_ambiguous_leading_delimiter_block,
    parse_preserving_bom_and_body_eols,
)
from datacron.core.hashing import sha256_bytes
from datacron.core.logger import get_logger
from datacron.core.markdown_headings import markdown_headings, split_markdown_lines
from datacron.core.markdown_sections import SectionStructureError, append_entry_to_heading
from datacron.core.markdown_tables import section_own_text, upsert_table_row
from datacron.core.operation_log import OperationContext, OperationRecord
from datacron.core.paths import (
    PathConfinementError,
    assert_within_paths,
    effective_extra_read_vaults,
    effective_memory_root,
    is_within,
    resolve_vault_rel_target,
)
from datacron.core.runbook_git import (
    assert_git_idle,
    assert_no_conflict_markers,
    find_git_dir,
)
from datacron.core.runbook_scope import (
    RunbookDomainRoot,
    RunbookDomainRuntime,
    RunbookScopeError,
    admit_runbook_write,
)
from datacron.core.vault_writer import WriteConflictError
from datacron.core.write_request import ACTIVE_WRITE_REQUEST, ReplayedWriteError
from datacron.mcp.tools.payloads import _audit, _error_response, _internal_error_response
from datacron.mcp.tools.write import (
    CommittedIndexError,
    _execute_write_tool,
    _reconcile_committed_write,
)
from datacron.mcp.tools.write_requests import (
    journal_replay,
    latest_operation_id,
    replayable_write,
)
from datacron.mcp.tools.write_validation import _serialize_preserving_frontmatter
from datacron.organization.runbook_entries import (
    RUNBOOK_EVIDENCE,
    RUNBOOK_EVIDENCE_MEASURED,
    RUNBOOK_LINE_FIELD_MAX_CHARS,
    RunbookEntry,
    RunbookEntryError,
    capture_fields_summary,
    entry_key,
    render_entry,
    render_update,
)
from datacron.organization.runbooks import (
    DomainScope,
    RunbookFile,
    RunbookLocation,
    RunbookRoutingError,
    resolve_across_domains,
    resolve_role,
    resolve_role_file,
)
from datacron.organization.subject_state import frontmatter_day

if TYPE_CHECKING:
    from datacron.core.protocols import VaultWriter
    from datacron.mcp.server import DatacronApp

__all__ = [
    "RUNBOOK_SERVER_INSTRUCTIONS",
    "RUNBOOK_TOOL_NAME",
    "_runbook_capture_impl",
    "register_runbook_tools",
    "runbook_capture_offered",
]

RUNBOOK_TOOL_NAME: Final[str] = "runbook_capture"

ACTION_CREATED: Final[str] = "created"
ACTION_APPENDED: Final[str] = "appended"
ACTION_UPDATED: Final[str] = "updated"
ACTION_SKIPPED: Final[str] = "duplicate_skipped"
ACTION_SCAFFOLDED: Final[str] = "scaffolded"

# Labels a new runbook needs, in the template language.
_LABEL_SKELETON: Final[str] = "skeleton"
_LABEL_README_TITLE: Final[str] = "readme_title"
_LABEL_DOCUMENTS: Final[str] = "documents"

_OP_CREATE: Final[str] = "create"
_OP_APPEND: Final[str] = "append"
_BOM: Final[str] = "\ufeff"
_PHASE_FIELD: Final[str] = "phase"
_COMMAND_KIND: Final[str] = "command"
_LAST_VERIFIED: Final[str] = "last_verified"
_UPDATED: Final[str] = "updated"
_CAS_CONFLICT_MARKER: Final[str] = "hash mismatch"
_RUNBOOK_CAS_RETRIES: Final[int] = 1
# How far past today (UTC) observed_on may lie. An observation is something that
# already happened; one day absorbs the gap between the server's UTC date and a
# caller whose local date is already tomorrow.
RUNBOOK_OBSERVED_ON_FUTURE_MARGIN: Final[timedelta] = timedelta(days=1)
_LOGGER = get_logger(__name__)
# Operation-journal parameters a replayed receipt is rebuilt from.
_DOMAIN_PARAMETER: Final[str] = "domain"
_GIT_PARAMETER: Final[str] = "git_worktree"
GIT_UNCOMMITTED_NOTE: Final[str] = (
    "The change is written in a git working tree and is not committed: commit it "
    "(one commit per change)."
)
_REFUSAL_NOT_CONFIGURED: Final[str] = (
    "runbook capture is not configured: declare 'runbooks' in .datacron/VAULT.yaml and "
    "set DATACRON_RUNBOOK_VAULT to a folder inside the served vault"
)
_PROVENANCE: Final[re.Pattern[str]] = re.compile(
    r"\(?\b(?:" + "|".join(RUNBOOK_EVIDENCE) + r") \d{4}-\d{2}-\d{2}\b\)?"
)
_TABLE_OUTCOMES: Final[dict[str, str]] = {
    "created": ACTION_APPENDED,
    "appended": ACTION_APPENDED,
    "replaced": ACTION_UPDATED,
    "unchanged": ACTION_SKIPPED,
}

RUNBOOK_CAPTURE_DESCRIPTION: Final[str] = (
    "File one durable fact in the subject's runbook as soon as work establishes it: a "
    "command that ran, an error and its fix, a server name, an escalation contact, a "
    "decision. Say how it is known: measured (a command actually run and its real "
    "output), said (a dated meeting or a named person) or unverified; never capture a "
    "guess, a plausible step or a value you did not see. 'subject' is the project the "
    "conversation is about (its name, a registered subject or a runbook folder path). A "
    "project without a runbook gets one only with create_runbook=true: it is created in "
    "the runbook vault from the vault's template, named after the project. The vault may "
    "keep separate runbook domains that never mix: 'domain' names one to search or to "
    "create in. Without it every domain is searched, and a runbook found in several is "
    "refused with the candidates; with several domains, create_runbook=true needs "
    "'domain' (never guessed) unless the subject already names exactly one existing "
    "runbook. The kind routes the entry to its file and section, and a "
    "refusal lists the candidates instead of guessing. A known entry is updated or "
    "skipped, never added twice. A field that looks like a secret is refused. Writes are "
    "confined to the domain's folder, journaled, refused while git is busy or the file "
    "holds a conflict, and never committed to git: commit the change yourself. dry_run "
    "returns the plan without writing. A preference, a person or a decision that is not "
    "about the project's runbook goes to create_note_ai or append_journal instead."
)


# Appended to the standard server instructions only when the capture is offered.
# It lives here and not in the memory contract: the contract is what clients
# install into their rule files, and Windsurf's 6000-character budget leaves it
# no room. Server instructions are delivered by the server and cost no rule file.
RUNBOOK_SERVER_INSTRUCTIONS: Final[str] = (
    "Runbooks: this vault keeps one runbook per project. As soon as work establishes a "
    "durable fact (a command that ran, an error and its fix, a server name, an escalation "
    "contact, a decision), call runbook_capture in the same turn with the project the "
    "conversation is about: do not wait for the end of the session or for a request. A "
    "project that has no runbook yet gets one with create_runbook=true. Say how it is "
    "known: measured (a command actually run and its real output), said (a dated meeting "
    "or a named person), or unverified. Never capture a guess, a plausible step, a secret "
    "or a value you did not see. A known entry is updated, not added again. The runbook "
    "vault may hold separate domains (work, personal) that never mix: pass 'domain' to "
    "search one, and to start a runbook when there are several (an existing one is "
    "simply used). A refusal "
    "lists the candidates: pick one, never guess a section or a domain."
)


def runbook_capture_offered(app: DatacronApp) -> bool:
    """Return whether this server registers ``runbook_capture``."""
    return (
        app.settings.tool_profile != TOOL_PROFILE_ESSENTIAL
        and not app.settings.read_only
        and app.runbooks is not None
        and app.runbook_writer is not None
    )


class _NothingToWriteError(Exception):
    """The entry is already present: the locked mutation must not write."""


def _today() -> date:
    return datetime.now(tz=UTC).date()


def _observed(value: str | None) -> date:
    if value is None or not value.strip():
        return _today()
    try:
        parsed = date.fromisoformat(value.strip())
    except ValueError as exc:
        raise RunbookEntryError(f"observed_on must be a YYYY-MM-DD date; got {value!r}") from exc
    if parsed > _today() + RUNBOOK_OBSERVED_ON_FUTURE_MARGIN:
        raise RunbookEntryError(f"observed_on must not be in the future; got {value!r}")
    return parsed


def _source(value: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise RunbookEntryError("source must not be empty")
    if "\n" in text or "\r" in text:
        raise RunbookEntryError("source must be a single line")
    if len(text) > RUNBOOK_LINE_FIELD_MAX_CHARS:
        raise RunbookEntryError(f"source must be at most {RUNBOOK_LINE_FIELD_MAX_CHARS} characters")
    return text


def _readable_directory(app: DatacronApp, path: Path) -> bool:
    if not path.is_dir():
        return False
    if not app.settings.read_paths:
        return True
    try:
        assert_within_paths(path, app.settings.read_paths, kind="read")
    except PathConfinementError:
        return False
    return True


def _memory_root(app: DatacronApp) -> Path | None:
    return effective_memory_root(app.vault_root, settings=app.settings)


def _physical(app: DatacronApp, rel_path: str) -> Path:
    """Return where a vault-relative runbook path lives: memory vault or docs vault."""
    return resolve_vault_rel_target(app.vault_root, rel_path, settings=app.settings)


def _child_folders(app: DatacronApp, root: RunbookDomainRoot) -> list[str]:
    """Return the folder names directly inside a domain root."""
    if not _readable_directory(app, root.path):
        return []
    with os.scandir(root.path) as entries:
        return sorted(
            entry.name
            for entry in entries
            if entry.is_dir(follow_symlinks=False)
            and entry.name.casefold() not in RUNBOOK_EXCLUDED_DIRECTORIES
        )


def _domain_scopes(app: DatacronApp) -> dict[str, DomainScope]:
    """Return every enabled domain as the routing sees it, or refuse when there is none."""
    if app.runbooks is None or not app.runbook_domains:
        raise RunbookRoutingError(_REFUSAL_NOT_CONFIGURED)
    return {
        name: DomainScope(
            spec=runtime.root.spec,
            vault_folder=runtime.root.folder,
            children=_child_folders(app, runtime.root),
            fold_case=filesystem_folds_case(runtime.root.path),
        )
        for name, runtime in app.runbook_domains.items()
    }


def _domain_runtime(app: DatacronApp, name: str) -> RunbookDomainRuntime:
    runtime = app.runbook_domains.get(name)
    if runtime is None:
        raise RunbookRoutingError(_REFUSAL_NOT_CONFIGURED)
    return runtime


def locate_runbook(
    app: DatacronApp, subject: str, *, create: bool = False, domain: str | None = None
) -> RunbookLocation:
    """Resolve ``subject`` to a runbook of one runbook domain, or refuse."""
    return resolve_across_domains(
        subject, _domain_scopes(app), app.organization, domain=domain, create=create
    )


def _enclosing_git_dir(app: DatacronApp, rel_path: str) -> Path | None:
    """Return the git directory enclosing ``rel_path``, or None when no repo does."""
    physical = _physical(app, rel_path)
    memory = _memory_root(app)
    stop = memory if memory is not None and is_within(physical, memory) else app.vault_root
    return find_git_dir(physical.parent, stop)


def _assert_idle_when_in_git(git_dir: Path | None) -> None:
    """Refuse while git is busy in ``git_dir``; do nothing when no repository encloses the file."""
    if git_dir is not None:
        assert_git_idle(git_dir)


def _git_guard(app: DatacronApp, rel_path: str) -> bool:
    """Refuse a write while git is busy around ``rel_path``; return whether a repo encloses it."""
    git_dir = _enclosing_git_dir(app, rel_path)
    if git_dir is None:
        return False
    assert_git_idle(git_dir)
    return True


def _file_stems(app: DatacronApp, location: RunbookLocation) -> list[str]:
    folder = _physical(app, location.directory)
    if not location.exists or not _readable_directory(app, folder):
        return []
    suffix = RUNBOOK_MARKDOWN_SUFFIX
    with os.scandir(folder) as entries:
        return sorted(
            entry.name[: -len(suffix)]
            for entry in entries
            if entry.is_file(follow_symlinks=False) and entry.name.casefold().endswith(suffix)
        )


def _without_provenance(text: str) -> str:
    """Drop every provenance mark, so the same fact seen on another day still matches."""
    return " ".join(_PROVENANCE.sub(" ", text).split())


def _strip_provenance_lines(text: str) -> str:
    """Drop provenance markers while keeping fenced multi-line blocks intact."""
    cleaned = _PROVENANCE.sub("", text)
    if "```" in cleaned or "~~~" in cleaned:
        return "\n".join(line.rstrip() for line in split_markdown_lines(cleaned)).strip()
    return " ".join(cleaned.split())


def _already_present(entry_body: str, section: str) -> bool:
    """Return whether the entry's text, provenance aside, is already in the section."""
    wanted = entry_key(_without_provenance(entry_body))
    return bool(wanted) and wanted in entry_key(_without_provenance(section))


def _known_heading(body: str, heading: str) -> str:
    """Return the existing heading the entry's heading names, spelled as the file spells it.

    Headings compare like entry keys, so ``a client stops updating`` finds
    ``A client stops updating`` instead of starting a second section for it.
    """
    wanted = entry_key(heading)
    for item in markdown_headings(split_markdown_lines(body)):
        if entry_key(item.text) == wanted:
            return item.text
    return heading


def _apply_body(
    body: str,
    entry: RunbookEntry,
    *,
    evidence: str,
    observed_on: date,
    template: RunbookTemplate,
    app: DatacronApp,
) -> tuple[str, str]:
    entry = replace(entry, heading=_known_heading(body, entry.heading))
    if entry.row is not None and entry.header is not None:
        rendered, outcome = upsert_table_row(body, entry.heading, entry.row, entry.header)
        return rendered, _TABLE_OUTCOMES[outcome]
    section = section_own_text(body, entry.heading)
    if section is not None and _already_present(entry.body, section):
        return body, ACTION_SKIPPED
    if entry.owns_heading and section is not None:
        update = render_update(
            _strip_provenance_lines(entry.body),
            evidence=evidence,
            observed_on=observed_on,
            template=template,
            redactor=app.secret_redactor,
        )
        return append_entry_to_heading(body, entry.heading, update), ACTION_UPDATED
    return append_entry_to_heading(body, entry.heading, entry.body), ACTION_APPENDED


def _apply(
    raw: str,
    entry: RunbookEntry,
    *,
    evidence: str,
    observed_on: date,
    template: RunbookTemplate,
    app: DatacronApp,
) -> tuple[str, str]:
    """Return the file after the capture and what the capture did to it.

    A file without frontmatter keeps none. A file with one gets ``last_verified``
    only from a measured capture, and ``updated`` only when it already has the key.
    """
    if has_ambiguous_leading_delimiter_block(raw):
        raise RunbookEntryError(
            "the file opens with a --- block that is not frontmatter; it cannot be edited safely"
        )
    metadata, body, has_bom = parse_preserving_bom_and_body_eols(raw)
    new_body, action = _apply_body(
        body, entry, evidence=evidence, observed_on=observed_on, template=template, app=app
    )
    if action == ACTION_SKIPPED:
        return raw, action
    head = raw[: len(raw) - len(body)] if raw.endswith(body) else raw
    if not head.removeprefix(_BOM):
        return (_BOM if has_bom else "") + new_body, action
    changed = dict(metadata)
    if evidence == RUNBOOK_EVIDENCE_MEASURED:
        existing_verified = frontmatter_day(metadata.get(_LAST_VERIFIED))
        observed_iso = observed_on.isoformat()
        if existing_verified is None or observed_iso >= existing_verified:
            changed[_LAST_VERIFIED] = observed_iso
    if _UPDATED in metadata:
        changed[_UPDATED] = datetime.now(tz=UTC).isoformat()
    return _serialize_preserving_frontmatter(raw, changed, new_body, has_bom=has_bom), action


def _read_exact(path: Path) -> str:
    """Read a file with its line ends untouched, as the writer's mutation sees it."""
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def _new_file(template: RunbookTemplate, role: str) -> str:
    title = template.roles[role].title
    if title is None:
        raise RunbookRoutingError(
            f"role {role!r} declares no title, so its file cannot be created; add 'title' to "
            "the role in VAULT.yaml or create the file first"
        )
    return f"# {title}\n"


def _scaffold_label(template: RunbookTemplate, name: str) -> str:
    try:
        return template.labels[name]
    except KeyError:
        raise RunbookEntryError(
            f"the template declares no label {name!r}, which a new runbook needs"
        ) from None


def _scaffold(location: RunbookLocation, target_role: str) -> list[tuple[str, str]]:
    """Return the files a new runbook starts with, other than the captured one.

    Every role with a title gets its file, holding only its title and the
    template's skeleton line; the README lists them. Nothing else is written: the
    files are empty and say so until work produces their content.
    """
    template = location.template
    skeleton = _scaffold_label(template, _LABEL_SKELETON)
    title = _scaffold_label(template, _LABEL_README_TITLE).replace(
        f"{{{RUNBOOK_NAMING_SLUG}}}", location.slug
    )
    documents = _scaffold_label(template, _LABEL_DOCUMENTS)
    files: list[tuple[str, str]] = []
    listing: list[str] = []
    for name, role in sorted(template.roles.items(), key=lambda item: item[1].stem):
        if role.title is None:
            continue
        file_name = f"{role.stem}{RUNBOOK_MARKDOWN_SUFFIX}"
        listing.append(f"- [{file_name}]({file_name}): {role.title}")
        if name != target_role:
            files.append((f"{location.directory}/{file_name}", f"# {role.title}\n\n{skeleton}\n"))
    readme = f"# {title}\n\n## {documents}\n\n" + "\n".join(listing) + "\n"
    files.append((f"{location.directory}/{template.readme}{RUNBOOK_MARKDOWN_SUFFIX}", readme))
    return files


def _format_runbook_replay(record: OperationRecord) -> dict[str, Any]:
    """Return the replay receipt: the action, the domain and the git flags a fresh receipt has."""
    receipt: dict[str, Any] = {"action": str(record.parameters.get("action", ""))}
    domain = record.parameters.get(_DOMAIN_PARAMETER)
    if domain is not None:
        receipt["domain"] = str(domain)
    if record.parameters.get(_GIT_PARAMETER) is True:
        receipt.update(git_worktree=True, git_note=GIT_UNCOMMITTED_NOTE)
    return receipt


async def _journal_replay(app: DatacronApp, domain: str | None = None) -> dict[str, Any] | None:
    """Answer a retried request from its journal record before anything is resolved.

    The retry names its domain when it had one, so that domain's writer reads the
    journal; without one the first writer does, since they all share the journal.
    """
    runtime = app.runbook_domains.get(domain) if domain is not None else None
    writer = runtime.writer if runtime is not None else app.runbook_writer
    if writer is None:
        return None
    return await journal_replay(writer, _format_runbook_replay)


async def _latest_operation_id(writer: VaultWriter, rel_path: str, content_hash: str) -> str | None:
    return await latest_operation_id(writer, rel_path, content_hash)


def _plan(
    app: DatacronApp,
    *,
    subject: str,
    kind: str,
    target_role: str | None,
    fields: Mapping[str, object],
    create: bool,
    domain: str | None,
) -> tuple[RunbookLocation, RunbookFile]:
    location = locate_runbook(app, subject, create=create, domain=domain)
    explicit = target_role
    if explicit is None and kind == _COMMAND_KIND and isinstance(fields.get(_PHASE_FIELD), str):
        explicit = str(fields[_PHASE_FIELD])
    role = resolve_role(kind, explicit, location.template)
    return location, resolve_role_file(location, role, _file_stems(app, location))


@replayable_write(format_replay=_format_runbook_replay)
async def _runbook_capture_impl(
    app: DatacronApp,
    *,
    subject: str,
    kind: str,
    evidence: str,
    source: str,
    fields: dict[str, str],
    observed_on: str | None = None,
    target_role: str | None = None,
    create_runbook: bool = False,
    dry_run: bool = False,
    actor: str = "direct-call",
    request_id: str | None = None,
    domain: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        runbooks = app.runbooks
        if runbooks is None or not app.runbook_domains:
            raise RunbookRoutingError(_REFUSAL_NOT_CONFIGURED)
        if not isinstance(fields, Mapping):
            raise RunbookEntryError("fields must be an object of strings")
        cleaned_source = _source(source)
        if (
            app.settings.block_secret_writes
            and app.secret_redactor.redact_text(cleaned_source) != cleaned_source
        ):
            raise RunbookEntryError(
                "field 'source' holds what looks like a secret; nothing was written. "
                "Capture the step without the value, or with a placeholder"
            )
        observed = _observed(observed_on)
        if not dry_run:
            replayed = await (
                _journal_replay(app) if domain is None else _journal_replay(app, domain)
            )
            if replayed is not None:
                return replayed
        location, target_file = await asyncio.to_thread(
            _plan,
            app,
            subject=subject,
            kind=kind,
            target_role=target_role,
            fields=fields,
            create=create_runbook,
            domain=domain,
        )
        runtime = _domain_runtime(app, location.domain)
        writer = runtime.writer
        scaffold = [] if location.exists else _scaffold(location, target_file.role)
        for rel_path, _content in [(target_file.rel_path, ""), *scaffold]:
            admit_runbook_write(
                rel_path,
                vault_root=app.vault_root,
                runbook_vault=app.runbook_vault,
                runbooks=runbooks,
                memory_root=_memory_root(app),
                extra_read_vaults=effective_extra_read_vaults(
                    app.vault_root, settings=app.settings
                ),
                domain=location.domain,
            )
        await asyncio.to_thread(_git_guard, app, target_file.rel_path)
        entry = render_entry(
            kind,
            fields,
            evidence=evidence,
            observed_on=observed,
            template=location.template,
            redactor=app.secret_redactor,
        )
        current = (
            await asyncio.to_thread(_read_exact, _physical(app, target_file.rel_path))
            if target_file.exists
            else _new_file(location.template, target_file.role)
        )
        assert_no_conflict_markers(current, rel_path=target_file.rel_path)
        _preview, action = _apply(
            current,
            entry,
            evidence=evidence,
            observed_on=observed,
            template=location.template,
            app=app,
        )
        if not target_file.exists and action != ACTION_SKIPPED:
            action = ACTION_CREATED
        plan: dict[str, Any] = {
            "domain": location.domain,
            "runbook": location.directory,
            "rel_path": target_file.rel_path,
            "role": target_file.role,
            "heading": entry.heading,
            "action": action,
            "language": location.template.language,
            "runbook_created": not location.exists and action != ACTION_SKIPPED,
            "scaffold": [rel_path for rel_path, _content in scaffold],
        }
        if action == ACTION_SKIPPED and not dry_run:
            # A retry under another key, or none, finds its entry on disk while the
            # write that put it there may still be unfinished.
            await writer.settle_pending_path(target_file.rel_path)
        if dry_run or action == ACTION_SKIPPED:
            plan.update(dry_run=dry_run, written=False)
            _audit(RUNBOOK_TOOL_NAME, started, rel_path=target_file.rel_path, action=action)
            return plan
    except ReplayedWriteError:
        raise
    except (
        RunbookRoutingError,
        RunbookEntryError,
        RunbookScopeError,
        WriteConflictError,
        FrontmatterError,
        SectionStructureError,
        ValueError,
        RecoveryRequiredError,
        VaultLockBusyError,
    ) as exc:
        return _error_response(RUNBOOK_TOOL_NAME, exc, started)
    except Exception:
        return _internal_error_response(RUNBOOK_TOOL_NAME, started)
    return await _write(
        app,
        writer=writer,
        plan=plan,
        entry=entry,
        target_file=target_file,
        scaffold=scaffold,
        template=location.template,
        evidence=evidence,
        observed=observed,
        kind=kind,
        source=cleaned_source,
        actor=actor,
        started=started,
    )


async def _write_scaffold_files(
    app: DatacronApp,
    *,
    writer: Any,
    scaffold: list[tuple[str, str]],
    target_role: str,
    actor: str,
) -> list[str]:
    """Create sibling scaffold files with ACTIVE_WRITE_REQUEST cleared."""
    scaffolded: list[str] = []
    request_token = ACTIVE_WRITE_REQUEST.set(None)
    try:
        for scaffold_path, scaffold_content in scaffold:
            try:
                written = await writer.write_note_atomic(
                    scaffold_path,
                    scaffold_content,
                    overwrite=False,
                    operation=OperationContext(
                        op=_OP_CREATE,
                        tool=RUNBOOK_TOOL_NAME,
                        actor=actor,
                        parameters={"action": ACTION_SCAFFOLDED, "role": target_role},
                    ),
                )
            except (FileExistsError, PathConfinementError):
                continue
            scaffolded.append(scaffold_path)
            try:
                await _reconcile_committed_write(app, written, scaffold_path)
            except CommittedIndexError as exc:
                _LOGGER.warning(
                    "runbook scaffold indexing incomplete for %s: %s", scaffold_path, exc
                )
    finally:
        ACTIVE_WRITE_REQUEST.reset(request_token)
    return scaffolded


async def _write(
    app: DatacronApp,
    *,
    writer: VaultWriter,
    plan: dict[str, Any],
    entry: RunbookEntry,
    target_file: RunbookFile,
    scaffold: list[tuple[str, str]],
    template: RunbookTemplate,
    evidence: str,
    observed: date,
    kind: str,
    source: str,
    actor: str,
    started: float,
) -> dict[str, Any]:
    rel_path = target_file.rel_path
    parameters: dict[str, str | int | float | bool | None] = {
        "kind": kind,
        "evidence": evidence,
        "role": target_file.role,
        "observed_on": observed.isoformat(),
        "source": source,
        "entry_chars": len(entry.body),
        _DOMAIN_PARAMETER: str(plan["domain"]),
    }

    locked_outcome: list[str] = []
    git_dir: Path | None = None

    def mutation(raw: str) -> str:
        _assert_idle_when_in_git(git_dir)
        assert_no_conflict_markers(raw, rel_path=rel_path)
        rendered, outcome = _apply(
            raw, entry, evidence=evidence, observed_on=observed, template=template, app=app
        )
        if outcome == ACTION_SKIPPED:
            raise _NothingToWriteError
        locked_outcome.clear()
        locked_outcome.append(outcome)
        parameters["action"] = outcome
        return rendered

    async def _mutate_with_cas() -> str:
        physical = _physical(app, rel_path)
        for attempt in range(_RUNBOOK_CAS_RETRIES + 1):
            current_bytes = await asyncio.to_thread(read_bytes_with_windows_retry, physical)
            expected_hash = sha256_bytes(current_bytes)
            try:
                return await writer.mutate_note_atomic(
                    rel_path,
                    mutation,
                    expected_hash=expected_hash,
                    operation=OperationContext(
                        op=_OP_APPEND, tool=RUNBOOK_TOOL_NAME, actor=actor, parameters=parameters
                    ),
                )
            except WriteConflictError as exc:
                if _CAS_CONFLICT_MARKER not in str(exc) or attempt == _RUNBOOK_CAS_RETRIES:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    async def action() -> dict[str, Any]:
        app.write_policy.ensure_writable()
        nonlocal git_dir
        git_dir = await asyncio.to_thread(_enclosing_git_dir, app, rel_path)
        _assert_idle_when_in_git(git_dir)
        if git_dir is not None:
            parameters[_GIT_PARAMETER] = True
        try:
            if target_file.exists:
                parameters["action"] = plan["action"]
                content_hash = await _mutate_with_cas()
                if locked_outcome:
                    plan["action"] = locked_outcome[-1]
            else:
                parameters["action"] = ACTION_CREATED
                content, _outcome = _apply(
                    _new_file(template, target_file.role),
                    entry,
                    evidence=evidence,
                    observed_on=observed,
                    template=template,
                    app=app,
                )
                content_hash = await writer.write_note_atomic(
                    rel_path,
                    content,
                    overwrite=False,
                    operation=OperationContext(
                        op=_OP_CREATE, tool=RUNBOOK_TOOL_NAME, actor=actor, parameters=parameters
                    ),
                )
        except _NothingToWriteError:
            plan.update(action=ACTION_SKIPPED, dry_run=False, written=False)
            return plan
        except PathConfinementError as exc:
            raise RunbookScopeError(
                f"runbook write refused: {rel_path!r} crosses a link or leaves the runbook vault"
            ) from exc
        await _reconcile_committed_write(app, content_hash, rel_path)
        plan.update(
            dry_run=False,
            written=True,
            content_hash=content_hash,
            operation_id=await _latest_operation_id(writer, rel_path, content_hash),
            indexed=True,
        )
        if git_dir is not None:
            plan.update(git_worktree=True, git_note=GIT_UNCOMMITTED_NOTE)
        # The captured fact is committed first, so a failure below loses no fact. A
        # scaffold file left unwritten is reported; the next capture on its role
        # creates it from its title like any missing file. Clear ACTIVE_WRITE_REQUEST
        # so sibling scaffold writes do not collide with the primary request_id.
        plan["scaffold"] = await _write_scaffold_files(
            app,
            writer=writer,
            scaffold=scaffold,
            target_role=target_file.role,
            actor=actor,
        )
        _audit(RUNBOOK_TOOL_NAME, started, rel_path=rel_path, action=plan["action"])
        return plan

    return await _execute_write_tool(
        RUNBOOK_TOOL_NAME,
        started,
        action,
        app=app,
        audit_fields={"rel_path": rel_path},
        expected=(
            DurabilityUnavailableError,
            ReadOnlyModeError,
            FileExistsError,
            FileNotFoundError,
            FrontmatterError,
            RunbookScopeError,
            RunbookEntryError,
            ValueError,
        ),
    )


# The enum is published only: the capture keeps refusing an unknown kind itself,
# with its own message.
_CaptureKind = Annotated[str, Field(json_schema_extra={"enum": [*RUNBOOK_CAPTURE_KINDS]})]
_CaptureFields = Annotated[
    dict[str, str],
    Field(
        description=(
            f"Fields per kind, optional in brackets. {capture_fields_summary()}. "
            "A measured command needs its output."
        )
    ),
]


def register_runbook_tools(
    server: MCPServer[Any], app: DatacronApp, *, annotations: ToolAnnotations
) -> None:
    """Register ``runbook_capture``; the caller decides whether the server offers it."""

    @server.tool(
        name=RUNBOOK_TOOL_NAME,
        title="Capture a runbook fact",
        description=RUNBOOK_CAPTURE_DESCRIPTION,
        annotations=annotations,
    )
    async def runbook_capture(
        subject: str,
        kind: _CaptureKind,
        evidence: str,
        source: str,
        fields: _CaptureFields,
        ctx: Context[Any, Any],
        observed_on: str | None = None,
        target_role: str | None = None,
        create_runbook: bool = False,
        dry_run: bool = False,
        request_id: str | None = None,
        domain: str | None = None,
    ) -> dict[str, Any]:
        return await _runbook_capture_impl(
            app,
            subject=subject,
            kind=kind,
            evidence=evidence,
            source=source,
            fields=fields,
            observed_on=observed_on,
            target_role=target_role,
            create_runbook=create_runbook,
            dry_run=dry_run,
            actor=app.identity_provider.identify(ctx).actor,
            request_id=request_id,
            domain=domain,
        )
