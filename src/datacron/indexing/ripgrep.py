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
"""Async ripgrep wrapper with a best-effort indexed Python regex fallback.

Ripgrep is the supported regex path. If its binary is absent, the fallback
rejects known catastrophic shapes before touching the index, then streams the
indexed chunks in bounded batches and stops at the first ``limit`` admitted
matches. This is not a complete ReDoS sandbox: the deadline is observed between
batches, so it cannot preempt ``re`` while it holds the GIL inside one batch, and
cancelling the await does not stop that batch's worker thread.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import errno
import fnmatch
import json
import os
import re
import shutil
import stat
import sys
import time
from asyncio.subprocess import PIPE, Process
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any, Final, final

from datacron.core.config import (
    DEFAULT_MAX_RESULT_COUNT,
    DEFAULT_REGEX_FALLBACK_TIMEOUT_SECONDS,
    DEFAULT_REGEX_MAX_FRAME_BYTES,
    DEFAULT_RIPGREP_PATH,
    MEMORY_ROOT_SUBFOLDERS,
    REGEX_FALLBACK_SCAN_BATCH_CHUNKS,
    REGEX_STREAM_READ_BYTES,
    Settings,
)
from datacron.core.logger import get_logger
from datacron.core.markdown_headings import split_markdown_lines
from datacron.core.models import Chunk, SearchResult
from datacron.core.paths import effective_extra_read_vaults, effective_memory_root
from datacron.core.protocols import FTS5Store
from datacron.core.regex_runtime import UntrustedPattern, UntrustedRegexError, compile_untrusted
from datacron.core.regex_safety import (
    DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH,
    has_catastrophic_regex_shape,
)

__all__ = [
    "RegexFallbackError",
    "RipgrepError",
    "RipgrepWrapper",
    "ripgrep_available",
    "search_vault_regex",
]

_LOGGER = get_logger(__name__)
_RIPGREP_PATH_ENV: Final[str] = "DATACRON_RIPGREP_PATH"
# The Windows installer ships upstream ripgrep in a subfolder beside the executable
# (a subfolder, because the installer appends the install directory itself to PATH).
_BUNDLED_RIPGREP_DIR: Final[str] = "ripgrep"
_BUNDLED_RIPGREP_EXE: Final[str] = "rg.exe"
_BUNDLED_RIPGREP_PLATFORM: Final[str] = "win32"
_PATH_RIPGREP_NAME: Final[str] = "rg"
_NO_MATCH_RETURN_CODE: Final[int] = 1
# Diagnostic text, not a payload: enough to name a bad pattern or a
# permission problem, and far short of one line per file in the vault.
_MAX_STDERR_BYTES: Final[int] = 8192
_STDERR_READ_CHUNK_BYTES: Final[int] = 65536
_NOTE_TYPE_NAME: Final[str] = "datacronnote"
# ripgrep globs are case-sensitive, while the vault reader admits any case of the
# extension: a note named ``Upper.MD`` was indexed and found by search_text, and
# never reached by search_regex. A character class matches every case variant.
_NOTE_TYPE_DEFINITION: Final[str] = f"{_NOTE_TYPE_NAME}:*.[mM][dD]"
# A gitignore-style negation: no slash before the trailing one, so it prunes a dot
# folder at any depth, the way the vault walk skips it.
_DOT_FOLDER_EXCLUSION_GLOB: Final[str] = "!.*/"
# Floor for the indexed fallback's share of the search deadline: a spent deadline then
# ends in the fallback's own timeout error, which names the remedies.
_MIN_FALLBACK_BUDGET_SECONDS: Final[float] = 0.001
_STDERR_TRUNCATION_MARKER: Final[str] = "\n... (ripgrep diagnostics truncated)"
# A traversal diagnostic that names what it failed on: "rg: <path>: <reason> (os error N)".
_PATH_DIAGNOSTIC_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"rg: (?P<body>\.[\\/].*: .*\(os error \d+\))"
)
# A name may hold this too, so it does not say by itself where the path ends.
_DIAGNOSTIC_SEPARATOR: Final[str] = ": "
# Operating system folders at the top of a drive or volume that no ordinary user can
# read: reporting them would mark every search of such a root as incomplete.
_SYSTEM_ROOT_FOLDERS: Final[frozenset[str]] = frozenset(
    name.casefold() for name in ("System Volume Information", "$RECYCLE.BIN", "lost+found")
)
_MARKDOWN_SUFFIX: Final[str] = ".md"
_FALLBACK_PATTERN_IDENTITY: Final[str] = "search_regex fallback pattern"
_RISKY_REPETITION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\([^)]*(?:\||[+*])[^)]*\)(?:[+*]|\{)"
)


@dataclass
class SearchGaps:
    """What one search could not look at.

    ``may_hold_notes`` answers whether a vault-relative folder can hold admitted
    notes. ``unreadable_notes`` is a minimum, since the diagnostics are capped.
    """

    may_hold_notes: Callable[[str], bool]
    unreadable_notes: set[str] = field(default_factory=set)
    incomplete: bool = False


_SEARCH_GAPS: ContextVar[SearchGaps | None] = ContextVar("datacron_search_gaps", default=None)


@contextlib.contextmanager
def collect_search_gaps(may_hold_notes: Callable[[str], bool]) -> Iterator[SearchGaps]:
    """Collect what the searches run inside this scope could not look at."""
    gaps = SearchGaps(may_hold_notes)
    token = _SEARCH_GAPS.set(gaps)
    try:
        yield gaps
    finally:
        _SEARCH_GAPS.reset(token)


class RipgrepError(RuntimeError):
    """Raised when ripgrep exits with an error status."""

    def __init__(self, returncode: int | None, stderr: str) -> None:
        self.returncode = returncode
        self.stderr = stderr
        message = stderr.strip() or "(no stderr)"
        super().__init__(f"ripgrep exited with status {returncode}: {message}")


class RegexFallbackError(RuntimeError):
    """Raised when the best-effort Python regex fallback declines or times out."""


class RegexGlobError(ValueError):
    """An invalid glob or an empty admitted file selection."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def matches_vault_glob(rel_path: str, glob: str) -> bool:
    """Match case-sensitive path segments; only a complete ** crosses directories."""
    if not glob or glob.startswith("!") or any(char in glob for char in "{}\\"):
        raise RegexGlobError(
            "regex_glob_invalid", "Use a positive vault-relative glob with / separators"
        )
    pattern = glob.removeprefix("./").removeprefix("/")
    parts = tuple(pattern.split("/"))
    if any(part in {"", ".", ".."} for part in parts):
        raise RegexGlobError(
            "regex_glob_invalid", "Glob contains an empty or relative path segment"
        )
    path = tuple(rel_path.split("/"))
    if len(parts) == 1:
        return fnmatch.fnmatchcase(path[-1], parts[0])

    @cache
    def match(i: int, j: int) -> bool:
        if j == len(parts):
            return i == len(path)
        if parts[j] == "**":
            return match(i, j + 1) or (i < len(path) and match(i + 1, j))
        return i < len(path) and fnmatch.fnmatchcase(path[i], parts[j]) and match(i + 1, j + 1)

    return match(0, 0)


def _glob_reaches_folder(folder: str, glob: str) -> bool:
    """Return whether ``matches_vault_glob`` could accept a path under ``folder``."""
    parts = glob.removeprefix("./").removeprefix("/").split("/")
    if len(parts) == 1:
        return True  # It selects by file name, at any depth.
    names = folder.split("/")
    for index, name in enumerate(names):
        if index >= len(parts):
            return False
        if parts[index] == "**":
            return True
        if not fnmatch.fnmatchcase(name, parts[index]):
            return False
    return len(parts) > len(names)


def _now() -> float:
    """Return the running event loop clock, the single time source of search deadlines."""
    return asyncio.get_running_loop().time()


def _is_shadowed_by_extra_roots(rel_path: str, shadowed_prefixes: tuple[str, ...]) -> bool:
    """Return True when `rel_path` in `vault_root` is shadowed by a mounted extra root."""
    if not shadowed_prefixes:
        return False
    normalized = rel_path.strip().replace("\\", "/").lstrip("/")
    if not normalized:
        return False
    folded = normalized.casefold()
    for mount_prefix in shadowed_prefixes:
        prefix_folded = mount_prefix.casefold()
        if folded == prefix_folded or folded.startswith(f"{prefix_folded}/"):
            return True
    return False


def _build_roots_to_search(
    vault_root: Path,
    extra_roots: Mapping[str, Path] | None,
    settings: Settings | None,
) -> tuple[list[tuple[str | None, Path]], tuple[str, ...]]:
    active_extra_roots: Mapping[str, Path] | None = extra_roots
    if active_extra_roots is None and settings is not None:
        derived_extra: dict[str, Path] = {}
        mem_root = effective_memory_root(vault_root, settings=settings)
        if mem_root is not None:
            for subfolder in MEMORY_ROOT_SUBFOLDERS:
                derived_extra[subfolder] = mem_root / subfolder
        for prefix, ext_root in effective_extra_read_vaults(vault_root, settings=settings).items():
            derived_extra[prefix] = ext_root
        if derived_extra:
            active_extra_roots = derived_extra

    roots_to_search: list[tuple[str | None, Path]] = [(None, vault_root)]
    if not active_extra_roots:
        return roots_to_search, ()

    cleaned_prefixes: list[str] = []
    for prefix, extra_root in active_extra_roots.items():
        cleaned = prefix.strip().replace("\\", "/").strip("/")
        if cleaned:
            cleaned_prefixes.append(cleaned)
        if extra_root.is_dir():
            roots_to_search.append((prefix, extra_root))
    return roots_to_search, tuple(cleaned_prefixes)


class RipgrepOutputError(RuntimeError):
    """A bounded subprocess frame was refused before JSON decoding."""

    code = "regex_frame_too_large"


class _RipgrepUnavailableError(OSError):
    """Internal signal that ripgrep could not be spawned and fallback should run."""


@final
class RipgrepWrapper:
    """Run ``rg --json`` and resolve matches to indexed chunks."""

    def __init__(self, *, per_note_limit: int | None = None) -> None:
        """Keep at most ``per_note_limit`` matches of one note; every match by default.

        A caller that shows one row per note sets it, so that one long note cannot fill
        the whole answer. The search tool does not.
        """
        self.per_note_limit = per_note_limit

    async def search(
        self,
        pattern: str,
        vault_root: Path,
        glob: str | None = None,
        limit: int = DEFAULT_MAX_RESULT_COUNT,
        store: FTS5Store | None = None,
        rg_path: str | None = None,
        fallback_max_pattern_length: int | None = None,
        fallback_timeout_seconds: float | None = None,
        admit: Callable[[str], bool] | None = None,
        max_frame_bytes: int | None = None,
        extra_roots: Mapping[str, Path] | None = None,
        settings: Settings | None = None,
    ) -> list[SearchResult]:
        """Search with ripgrep, falling back to indexed chunks if the binary is absent.

        Ripgrep is the supported path. The fallback scans indexed chunk bodies only,
        applies a best-effort ReDoS guard before any I/O, and has an advisory deadline
        observed between batches, so it cannot preempt Python ``re`` inside one batch.
        Installing ripgrep avoids this fallback entirely. Both paths return note
        bodies only: a ripgrep match inside frontmatter has no covering chunk and is
        dropped, and the indexed scan never sees frontmatter. The indexed scan also
        depends on index freshness; MCP ``search_regex`` repairs the index before
        calling this wrapper.

        Globs are case-sensitive and vault-relative on both paths. A single star
        stays within a path segment; a complete double-star segment crosses folders.
        """
        if limit <= 0:
            return []
        if store is None:
            _LOGGER.info("ripgrep search skipped: no FTS5Store supplied for chunk resolution")
            return []

        timeout_seconds = (
            DEFAULT_REGEX_FALLBACK_TIMEOUT_SECONDS
            if fallback_timeout_seconds is None
            else fallback_timeout_seconds
        )
        resolved_rg_path = _resolve_ripgrep_path(rg_path)
        roots_to_search, shadowed_prefixes = _build_roots_to_search(
            vault_root,
            extra_roots,
            settings,
        )

        combined: list[SearchResult] = []
        last_error: RipgrepError | None = None
        # One deadline for the whole search, not one per root: with a memory vault and
        # mounts, a per-root timeout let one call run for several times the setting.
        deadline = _now() + timeout_seconds
        for root_prefix, root_dir in roots_to_search:
            remaining = limit - len(combined)
            if remaining <= 0:
                break
            budget = deadline - _now()
            if budget <= 0:
                last_error = RipgrepError(
                    None, f"ripgrep search timed out after {timeout_seconds} seconds"
                )
                break
            try:
                part = await _search_single_root(
                    pattern=pattern,
                    root_dir=root_dir,
                    prefix=root_prefix,
                    glob=glob,
                    limit=remaining,
                    rank_offset=len(combined),
                    store=store,
                    resolved_rg_path=resolved_rg_path,
                    timeout_seconds=budget,
                    admit=admit,
                    max_frame_bytes=max_frame_bytes or DEFAULT_REGEX_MAX_FRAME_BYTES,
                    shadowed_prefixes=shadowed_prefixes if root_prefix is None else (),
                    per_note_limit=self.per_note_limit,
                )
            except _RipgrepUnavailableError:
                return await _fallback_indexed_regex_search(
                    pattern=pattern,
                    glob=glob,
                    limit=limit,
                    store=store,
                    max_pattern_length=(
                        DEFAULT_REGEX_FALLBACK_MAX_PATTERN_LENGTH
                        if fallback_max_pattern_length is None
                        else fallback_max_pattern_length
                    ),
                    timeout_seconds=max(deadline - _now(), _MIN_FALLBACK_BUDGET_SECONDS),
                    admit=admit,
                    per_note_limit=self.per_note_limit,
                )
            except RipgrepError as exc:
                last_error = exc
                continue
            combined.extend(part)
        if last_error is not None:
            if not combined:
                raise last_error
            gaps = _SEARCH_GAPS.get()
            if gaps is not None:
                gaps.incomplete = True
            # The caller receives what the other roots found; the log says the answer
            # is partial, since the result list itself has no place to carry that.
            _LOGGER.warning(
                "search_regex returned partial results: a searched root failed (%s)",
                last_error,
            )
        return combined


async def search_vault_regex(
    pattern: str,
    vault_root: Path,
    *,
    glob: str | None = None,
    limit: int = DEFAULT_MAX_RESULT_COUNT,
    store: FTS5Store | None = None,
    rg_path: str | None = None,
    fallback_max_pattern_length: int | None = None,
    fallback_timeout_seconds: float | None = None,
    admit: Callable[[str], bool] | None = None,
    max_frame_bytes: int | None = None,
    extra_roots: Mapping[str, Path] | None = None,
    settings: Settings | None = None,
) -> list[SearchResult]:
    """Run a Dual-Vault-aware regex search across `vault_root` and any mounted roots."""
    return await RipgrepWrapper().search(
        pattern=pattern,
        vault_root=vault_root,
        glob=glob,
        limit=limit,
        store=store,
        rg_path=rg_path,
        fallback_max_pattern_length=fallback_max_pattern_length,
        fallback_timeout_seconds=fallback_timeout_seconds,
        admit=admit,
        max_frame_bytes=max_frame_bytes,
        extra_roots=extra_roots,
        settings=settings,
    )


async def _search_single_root(
    *,
    pattern: str,
    root_dir: Path,
    prefix: str | None,
    glob: str | None,
    limit: int,
    rank_offset: int,
    store: FTS5Store,
    resolved_rg_path: str,
    timeout_seconds: float,
    admit: Callable[[str], bool] | None,
    max_frame_bytes: int,
    shadowed_prefixes: tuple[str, ...] = (),
    per_note_limit: int | None = None,
) -> list[SearchResult]:
    rg_glob = glob if prefix is None else None
    command = _build_command(resolved_rg_path, pattern, rg_glob)
    try:
        proc = await asyncio.create_subprocess_exec(
            *command, stdout=PIPE, stderr=PIPE, cwd=root_dir
        )
    except OSError as exc:
        _LOGGER.warning(
            "ripgrep is unusable (%s: errno=%s winerror=%s %s); falling back to "
            "best-effort indexed Python regex scan",
            resolved_rg_path,
            exc.errno,
            getattr(exc, "winerror", None),
            exc.strerror,
        )
        raise _RipgrepUnavailableError from exc

    if proc.stdout is None or proc.stderr is None:
        raise RuntimeError("ripgrep subprocess was not created with stdout/stderr pipes")

    stderr_task = asyncio.create_task(_drain_stderr(proc.stderr, _MAX_STDERR_BYTES))
    killed_for_limit = False
    stderr = ""

    try:
        async with asyncio.timeout(timeout_seconds):
            results, killed_for_limit = await _collect_results(
                stdout=proc.stdout,
                vault_root=root_dir,
                store=store,
                limit=limit,
                admit=admit,
                max_frame_bytes=max_frame_bytes,
                glob=glob,
                prefix=prefix,
                rank_offset=rank_offset,
                shadowed_prefixes=shadowed_prefixes,
                per_note_limit=per_note_limit,
            )
            await _finalize_ripgrep_process(proc, killed_for_limit=killed_for_limit)
            stderr = await _read_stderr(stderr_task)
    except TimeoutError:
        raise RipgrepError(
            None,
            f"ripgrep subprocess timed out after {timeout_seconds} seconds",
        ) from None
    finally:
        await _cleanup_ripgrep_resources(proc, stderr_task)
    if killed_for_limit:
        return results
    if proc.returncode not in (0, _NO_MATCH_RETURN_CODE):
        _LOGGER.warning(
            "ripgrep exited with status %s: %s",
            proc.returncode,
            stderr.strip() or "(no stderr)",
        )
        paths = _diagnostic_paths(stderr, root_dir)
        if paths is not None:
            # Every failure names its path, so the root itself was searched.
            _record_gaps(
                paths,
                root_dir=root_dir,
                prefix=prefix,
                glob=glob,
                admit=admit,
                shadowed_prefixes=shadowed_prefixes,
            )
            return results
        if results:
            gaps = _SEARCH_GAPS.get()
            if gaps is not None:
                gaps.incomplete = True
            return results
        raise RipgrepError(proc.returncode, stderr)
    return results


def _diagnostic_paths(stderr: str, root_dir: Path) -> list[str] | None:
    """Return the root-relative paths ripgrep failed on, or None if a line names none."""
    lines = stderr.removesuffix(_STDERR_TRUNCATION_MARKER).split("\n")
    if stderr.endswith(_STDERR_TRUNCATION_MARKER):
        lines = lines[:-1]  # The cap cut the last line short.
    paths: list[str] = []
    for line in filter(str.strip, lines):
        found = _PATH_DIAGNOSTIC_PATTERN.fullmatch(line.strip())
        if found is None:
            return None
        rel_path = PurePosixPath(*Path(_failed_path(found["body"], root_dir)).parts).as_posix()
        if rel_path == ".":
            return None  # The root itself could not be read.
        paths.append(rel_path)
    return paths or None


def _failed_path(body: str, root_dir: Path) -> str:
    """Cut the path off a diagnostic: the longest prefix that exists, else the shortest."""
    ends = [found.start() for found in re.finditer(_DIAGNOSTIC_SEPARATOR, body)]
    return next(
        (body[:end] for end in reversed(ends) if os.path.lexists(root_dir / body[:end])),
        body[: ends[0]],
    )


def _is_absent(path: Path) -> bool:
    """Return True only when nothing is there; a refused look is not an absence."""
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _record_gaps(
    paths: list[str],
    *,
    root_dir: Path,
    prefix: str | None,
    glob: str | None,
    admit: Callable[[str], bool] | None,
    shadowed_prefixes: tuple[str, ...],
) -> None:
    """Note which unreadable paths hide something this search would have served."""
    gaps = _SEARCH_GAPS.get()
    if gaps is None:
        return
    for path in paths:
        if prefix is None and _is_shadowed_by_extra_roots(path, shadowed_prefixes):
            continue
        if path.split("/", 1)[0].casefold() in _SYSTEM_ROOT_FOLDERS or _is_absent(root_dir / path):
            continue
        rel_path = path if prefix is None else f"{prefix}/{path}"
        # Not Path.is_dir: since Python 3.12 it answers False for a refused path.
        try:
            is_folder = stat.S_ISDIR(os.stat(root_dir / path).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            is_folder = False
        except OSError as exc:
            # A loop of links is not a folder; any other refusal may hide one.
            is_folder = exc.errno != errno.ELOOP
        if path.casefold().endswith(_MARKDOWN_SUFFIX) and not is_folder:
            if (glob is None or matches_vault_glob(rel_path, glob)) and (
                admit is None or admit(rel_path)
            ):
                gaps.unreadable_notes.add(rel_path)
        elif (
            is_folder
            and (glob is None or _glob_reaches_folder(rel_path, glob))
            and gaps.may_hold_notes(rel_path)
        ):
            gaps.incomplete = True


async def _finalize_ripgrep_process(proc: Process, *, killed_for_limit: bool) -> None:
    if killed_for_limit and proc.returncode is None:
        await _terminate_ripgrep(proc)
    else:
        await proc.wait()


async def _cleanup_ripgrep_resources(proc: Process, stderr_task: asyncio.Task[bytes]) -> None:
    if proc.returncode is None:
        await _terminate_ripgrep(proc)
    if not stderr_task.done():
        stderr_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stderr_task


async def _terminate_ripgrep(proc: Process) -> None:
    """Stop the child and let its pipes close, which is what ``wait`` waits for.

    :meth:`asyncio.subprocess.Process.wait` returns once the child has exited *and*
    every pipe transport it owns has closed. Killing a child whose stdout still holds
    output nobody has read leaves that transport open, and the wait never returns.

    That is the ordinary path here, not an error path: the search stops reading the
    moment it has enough results, so any pattern matching more than a pipe buffer of
    output beyond the limit left the tool hung. Reading the rest is bounded, because
    the child is already dead and cannot produce more.
    """
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    if proc.stdout is not None:
        with contextlib.suppress(Exception):
            await proc.stdout.read()
    await proc.wait()


async def _collect_results(
    *,
    stdout: asyncio.StreamReader,
    vault_root: Path,
    store: FTS5Store,
    limit: int,
    admit: Callable[[str], bool] | None = None,
    max_frame_bytes: int = DEFAULT_REGEX_MAX_FRAME_BYTES,
    glob: str | None = None,
    prefix: str | None = None,
    rank_offset: int = 0,
    shadowed_prefixes: tuple[str, ...] = (),
    per_note_limit: int | None = None,
) -> tuple[list[SearchResult], bool]:
    results: list[SearchResult] = []
    kept: Counter[str] = Counter()
    # One note's chunks are resolved once per search, not once per line that matched
    # in it. ``chunks_fts`` declares ``note_id`` UNINDEXED, so each of those lookups
    # scans the table, and a pattern matching twenty lines of one reference note used
    # to scan it twenty times. The caches live for this call only.
    resolver = _ChunkResolver(store)
    async for raw_line in _read_frames(stdout, max_frame_bytes):
        parsed = _parse_json_line(raw_line)
        if parsed is None or parsed.get("type") != "match":
            continue
        match = _match_fields(parsed, vault_root=vault_root, prefix=prefix)
        if match is None:
            continue
        if prefix is None and _is_shadowed_by_extra_roots(match.rel_path, shadowed_prefixes):
            continue
        # Filter on the path before resolving: the glob and the admission check need
        # nothing the index provides, and a match they reject costs a table scan.
        if glob is not None and not matches_vault_glob(match.rel_path, glob):
            continue
        if admit is not None and not admit(match.rel_path):
            continue
        if per_note_limit is not None and kept[match.rel_path] >= per_note_limit:
            continue

        chunk = await resolver.covering(match.rel_path, match.line_number)
        if chunk is not None:
            kept[match.rel_path] += 1
            results.append(
                SearchResult(
                    chunk=chunk,
                    score=1.0 / (1.0 + rank_offset + len(results)),
                    snippet=_highlight_submatches(match.line, match.submatches),
                    redaction_source=match.line,
                )
            )
        if len(results) >= limit:
            return results, True
    return results, False


@dataclass(frozen=True)
class _MatchFields:
    """The parts of one ripgrep match frame the search reads."""

    rel_path: str
    line_number: int
    line: str
    submatches: list[object]


def _match_fields(
    event: dict[str, Any],
    *,
    vault_root: Path,
    prefix: str | None = None,
) -> _MatchFields | None:
    """Read one match frame, or report why it cannot be used."""
    data = event.get("data")
    if not isinstance(data, dict):
        _LOGGER.info("Skipping ripgrep match with invalid data payload")
        return None
    rel_path = _relative_path_from_match(data.get("path"), vault_root)
    if rel_path is not None and prefix is not None:
        rel_path = f"{prefix}/{rel_path}"
    line_number = data.get("line_number")
    line = _text_from_data(data.get("lines"))
    submatches = data.get("submatches")
    if rel_path is None or not isinstance(line_number, int) or line is None:
        _LOGGER.info("Skipping ripgrep match with missing path, line number, or line text")
        return None
    if not isinstance(submatches, list):
        _LOGGER.info("Skipping ripgrep match with invalid submatches")
        return None
    return _MatchFields(
        rel_path=rel_path, line_number=line_number, line=line, submatches=submatches
    )


class _ChunkResolver:
    """Map a note path and line number to its chunk, remembering what it looked up.

    Both lookups behind this are table scans: ``chunks_fts`` declares ``note_id``
    UNINDEXED, and the note path lookup goes to the index as well. Repeating them per
    matching line made the cost of a search the number of matches times the size of
    the notes they fell in, rather than the number of distinct notes.
    """

    def __init__(self, store: FTS5Store) -> None:
        self._store = store
        self._note_ids: dict[str, str | None] = {}
        self._chunks: dict[str, list[Chunk]] = {}

    async def covering(self, rel_path: str, line_number: int) -> Chunk | None:
        """Return the chunk whose line span covers ``line_number``, if any."""
        note_id = await self._note_id(rel_path)
        if note_id is None:
            _LOGGER.info("ripgrep match dropped: no note_id mapping for %s", rel_path)
            return None
        for chunk in await self._chunks_for(note_id):
            if chunk.line_start <= line_number <= chunk.line_end:
                return chunk
        _LOGGER.info("ripgrep match dropped: no chunk covers %s:%s", rel_path, line_number)
        return None

    async def _note_id(self, rel_path: str) -> str | None:
        if rel_path not in self._note_ids:
            self._note_ids[rel_path] = await self._store.get_note_id(rel_path)
        return self._note_ids[rel_path]

    async def _chunks_for(self, note_id: str) -> list[Chunk]:
        if note_id not in self._chunks:
            self._chunks[note_id] = await self._store.list_chunks_for_note(note_id)
        return self._chunks[note_id]


async def _read_frames(stdout: asyncio.StreamReader, maximum: int) -> AsyncIterator[bytes]:
    """Read JSON frames without StreamReader.readline's implicit 64 KiB ceiling."""
    pending = bytearray()
    while block := await stdout.read(REGEX_STREAM_READ_BYTES):
        for part in block.splitlines(keepends=True):
            pending.extend(part)
            if len(pending) > maximum:
                raise RipgrepOutputError(
                    f"ripgrep JSON frame exceeds {maximum} bytes; narrow the glob or "
                    "increase DATACRON_REGEX_MAX_FRAME_BYTES"
                )
            if pending.endswith(b"\n"):
                yield bytes(pending)
                pending.clear()
    if pending:
        yield bytes(pending)


class RipgrepSource(StrEnum):
    """Where the effective ripgrep binary came from."""

    BUNDLED = "bundled"
    CONFIGURED = "configured"
    PATH = "path"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class RipgrepResolution:
    """The ripgrep command to launch and the rule that selected it.

    ``path`` is always usable as a command name: the absolute path of a binary that was
    found, or the configured value when nothing was found, so messages keep naming it.
    """

    path: str
    source: RipgrepSource


def effective_ripgrep_path(settings: Settings) -> RipgrepResolution:
    """Pick the ripgrep binary every caller (search, status, doctor, tools) must agree on.

    An explicit setting or ``DATACRON_RIPGREP_PATH`` always wins. Otherwise a frozen
    Windows build uses the copy the installer put beside the executable, then PATH.
    The configured value is stripped: blank or whitespace counts as unset, and an
    explicit ``rg`` equals the default, so both stay on the automatic lookup.
    """
    configured = settings.ripgrep_path.strip() or DEFAULT_RIPGREP_PATH
    if configured != DEFAULT_RIPGREP_PATH:
        return RipgrepResolution(configured, RipgrepSource.CONFIGURED)
    if sys.platform == _BUNDLED_RIPGREP_PLATFORM and getattr(sys, "frozen", False):
        bundled = Path(sys.executable).with_name(_BUNDLED_RIPGREP_DIR) / _BUNDLED_RIPGREP_EXE
        if bundled.is_file():
            return RipgrepResolution(str(bundled), RipgrepSource.BUNDLED)
    on_path = shutil.which(_PATH_RIPGREP_NAME)
    if on_path is not None:
        return RipgrepResolution(on_path, RipgrepSource.PATH)
    return RipgrepResolution(configured, RipgrepSource.MISSING)


def ripgrep_available(rg_path: str | None = None) -> bool:
    """Report whether the configured ripgrep binary can actually be launched.

    An interactive shell can resolve ``rg`` through an alias or a shell function
    that a spawned child process cannot see, and an MCP client does not pass its
    own PATH to the server it starts. This probes the way the subprocess launch
    will, so the answer matches what ``search_regex`` will experience.
    """
    return shutil.which(_resolve_ripgrep_path(rg_path)) is not None


def _resolve_ripgrep_path(rg_path: str | None) -> str:
    """Resolve the ripgrep binary, with an explicit argument outranking the environment.

    ``DATACRON_RIPGREP_PATH`` already reaches ``Settings.ripgrep_path`` through the
    settings env prefix, so reading it here is a second, lower-precedence chance for
    a caller that builds the wrapper without settings. An argument always wins, which
    matches pydantic-settings, where init keyword arguments outrank environment values.
    """
    if rg_path:
        return rg_path
    from_environment = os.environ.get(_RIPGREP_PATH_ENV, "").strip()
    return from_environment or DEFAULT_RIPGREP_PATH


def _build_command(rg_path: str, pattern: str, glob: str | None) -> list[str]:
    """Build the ripgrep argument list for one search.

    It took a vault root and a limit and used neither, so the signature
    promised a subprocess rooted at the vault and bounded by the caller's
    limit while the search root is the literal "." and there is no
    --max-count. Both promises are kept elsewhere and differently: the root by
    the cwd the caller passes to create_subprocess_exec, and the limit by the
    collection loop, which stops reading and kills the process. --max-count
    would not express it anyway, being per file rather than per search.
    """
    # Notes only, read as text: ripgrep treats a file holding one NUL byte as
    # binary and reports nothing in it, so a note with a stray NUL was found by
    # search_text and missed by search_regex. Restricting the walk to Markdown
    # keeps --text from ever reading a real binary file of the vault.
    command = [
        rg_path,
        "--json",
        "--crlf",
        "--text",
        "--type-add",
        _NOTE_TYPE_DEFINITION,
        "--type",
        _NOTE_TYPE_NAME,
        # The vault walk behind search_text reads no .gitignore, .ignore or .rgignore
        # and admits dot files, so ripgrep must not filter on either: a note listed
        # in a .gitignore was found by one search and silently missed by the other.
        # Dot folders stay out, as they do in the walk; the exclusion comes after the
        # caller's glob because a later glob takes precedence in ripgrep.
        "--no-ignore",
        "--hidden",
    ]
    if glob:
        normalized_glob = glob
        while normalized_glob.startswith("./"):
            normalized_glob = normalized_glob[2:]
        if normalized_glob:
            command.extend(["--glob", normalized_glob])
    command.extend(["--glob", _DOT_FOLDER_EXCLUSION_GLOB, "--", pattern, "."])
    return command


async def _fallback_indexed_regex_search(
    *,
    pattern: str,
    glob: str | None,
    limit: int,
    store: FTS5Store,
    max_pattern_length: int,
    timeout_seconds: float,
    admit: Callable[[str], bool] | None = None,
    per_note_limit: int | None = None,
) -> list[SearchResult]:
    """Run the best-effort indexed fallback when supported ripgrep is unavailable.

    The pattern is refused or compiled before the index is touched, so a rejected
    pattern costs no I/O. The scan then streams the index in bounded batches and
    stops at the first ``limit`` admitted matches, so the deadline is only reached
    by a query that matches nothing. Each batch runs in a worker thread on the
    ``regex`` engine under a per-call timeout equal to the time left before the
    deadline, so a runaway match ends at the deadline instead of outliving it, and
    the event loop stays free meanwhile. Installing ripgrep avoids this fallback
    entirely.

    Filter order is deliberate and load-bearing. ``glob`` is lexical and free, the
    regex is the selective step, and ``admit`` is a filesystem call costing
    hundreds of microseconds, so it runs last, only on chunks whose body already
    matched, and at most once per distinct note.
    """
    if len(pattern) > max_pattern_length:
        raise RegexFallbackError(
            "best-effort regex fallback pattern exceeds "
            f"{max_pattern_length} characters -- install ripgrep"
        )
    compiled = _compile_guarded_pattern(pattern)
    # One absolute deadline for the whole scan: each worker thread spends only what is
    # left of it, so a match that outlives the budget ends in its own thread instead of
    # running on after the await below was cancelled.
    deadline = time.monotonic() + timeout_seconds
    results: list[SearchResult] = []
    admissions: dict[str, bool] = {}
    scanned = 0
    batch: list[Chunk] = []
    try:
        async with asyncio.timeout(timeout_seconds):
            async for chunk in store.iter_all_chunks():
                scanned += 1
                if glob and not matches_vault_glob(chunk.note_rel_path, glob):
                    continue
                batch.append(chunk)
                if len(batch) < REGEX_FALLBACK_SCAN_BATCH_CHUNKS:
                    continue
                if await _drain_batch(
                    batch, compiled, deadline, limit, results, admissions, admit, per_note_limit
                ):
                    return results
                batch = []
            if batch:
                await _drain_batch(
                    batch, compiled, deadline, limit, results, admissions, admit, per_note_limit
                )
            return results
    except TimeoutError:
        # Also reached by RegexTimeoutError, a TimeoutError raised in a worker thread.
        raise RegexFallbackError(
            "regex fallback exceeded its advisory timeout after scanning "
            f"{scanned} indexed chunks; narrow the glob, lower the limit, raise "
            "DATACRON_REGEX_FALLBACK_TIMEOUT_SECONDS, or install ripgrep"
        ) from None


async def _drain_batch(
    batch: list[Chunk],
    compiled: UntrustedPattern,
    deadline: float,
    limit: int,
    results: list[SearchResult],
    admissions: dict[str, bool],
    admit: Callable[[str], bool] | None,
    per_note_limit: int | None = None,
) -> bool:
    """Match one batch off the event loop, then admit and rank the survivors.

    Returns whether ``limit`` results have been collected, which ends the scan.
    """
    matches = await asyncio.to_thread(_scan_indexed_chunks, batch, compiled, deadline)
    for chunk, snippet in matches:
        if admit is not None and not _is_admitted(chunk.note_rel_path, admissions, admit):
            continue
        if per_note_limit is not None:
            held = sum(1 for kept in results if kept.chunk.note_rel_path == chunk.note_rel_path)
            if held >= per_note_limit:
                continue
        rank_index = len(results)
        results.append(
            SearchResult(
                chunk=chunk,
                score=1.0 / (1.0 + rank_index),
                snippet=snippet,
            )
        )
        if len(results) >= limit:
            return True
    return False


def _is_admitted(
    rel_path: str,
    admissions: dict[str, bool],
    admit: Callable[[str], bool],
) -> bool:
    """Decide admission once per distinct note, not once per chunk."""
    admitted = admissions.get(rel_path)
    if admitted is None:
        admitted = admit(rel_path)
        admissions[rel_path] = admitted
    return admitted


def _compile_guarded_pattern(pattern: str) -> UntrustedPattern:
    """Refuse known catastrophic regex shapes, then compile, before any I/O.

    The guard is deliberately conservative and is not a complete ReDoS sandbox.
    Ripgrep remains the supported regex path. Running it ahead of the index scan
    is what makes the refusal reachable: behind a full scan it could never be
    reported, because the deadline expired first.
    """
    if _RISKY_REPETITION_PATTERN.search(pattern) or has_catastrophic_regex_shape(pattern):
        raise RegexFallbackError(
            "best-effort regex fallback rejected a potentially catastrophic pattern "
            "-- install ripgrep"
        )
    try:
        return compile_untrusted(pattern, identity=_FALLBACK_PATTERN_IDENTITY)
    except UntrustedRegexError as exc:
        raise RegexFallbackError(f"invalid regex: {exc}") from exc


def _scan_indexed_chunks(
    chunks: list[Chunk],
    compiled: UntrustedPattern,
    deadline: float,
) -> list[tuple[Chunk, str]]:
    """Return every chunk in one batch whose body matches, with its snippet.

    Ranking and admission are the caller's, so this stays a pure CPU step safe to
    hand to a worker thread. ``deadline`` is an absolute ``time.monotonic()`` value;
    every line is matched with what remains of it, and ``RegexTimeoutError`` ends the
    batch as soon as it is spent.
    """
    matches: list[tuple[Chunk, str]] = []
    for chunk in chunks:
        snippet = _first_matching_line_snippet(chunk.content, compiled, deadline)
        if snippet is not None:
            matches.append((chunk, snippet))
    return matches


def _first_matching_line_snippet(
    content: str, pattern: UntrustedPattern, deadline: float
) -> str | None:
    lines = [line.rstrip("\r\n") for line in split_markdown_lines(content)] or [content]
    for line in lines:
        match = pattern.search(line, timeout=deadline - time.monotonic())
        if match is not None:
            return _highlight_text_span(line, match.start(), match.end())
    return None


def _highlight_text_span(line: str, start: int, end: int) -> str:
    return f"{line[:start]}**{line[start:end]}**{line[end:]}".rstrip("\r\n")


def _parse_json_line(raw_line: bytes) -> dict[str, Any] | None:
    try:
        decoded = raw_line.decode("utf-8")
        parsed = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        _LOGGER.info("Skipping undecodable ripgrep JSON line: %s", exc)
        return None
    if not isinstance(parsed, dict):
        _LOGGER.info("Skipping non-object ripgrep JSON line")
        return None
    return parsed


def _relative_path_from_match(path_payload: object, vault_root: Path) -> str | None:
    raw_path = _text_from_data(path_payload)
    if raw_path is None:
        return None
    path = Path(raw_path)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(vault_root.resolve()).as_posix()
        except ValueError:
            return None
    return str(PurePosixPath(*path.parts))


def _text_from_data(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    text = payload.get("text")
    if isinstance(text, str):
        return text
    raw_bytes = payload.get("bytes")
    if not isinstance(raw_bytes, str):
        return None
    try:
        return base64.b64decode(raw_bytes).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def _highlight_submatches(line: str, submatches: list[object]) -> str:
    line_bytes = line.encode("utf-8")
    rendered = bytearray()
    cursor = 0
    for submatch in submatches:
        if not isinstance(submatch, dict):
            continue
        start = submatch.get("start")
        end = submatch.get("end")
        if not isinstance(start, int) or not isinstance(end, int):
            continue
        clamped_start = min(max(start, cursor), len(line_bytes))
        clamped_end = min(max(end, clamped_start), len(line_bytes))
        rendered.extend(line_bytes[cursor:clamped_start])
        rendered.extend(b"**")
        rendered.extend(line_bytes[clamped_start:clamped_end])
        rendered.extend(b"**")
        cursor = clamped_end
    rendered.extend(line_bytes[cursor:])
    return bytes(rendered).decode("utf-8", errors="replace").rstrip("\r\n")


async def _drain_stderr(stream: asyncio.StreamReader, limit: int) -> bytes:
    """Read ripgrep's stderr to its end, keeping only the first ``limit`` bytes.

    A single bounded ``read`` stopped consuming the pipe once it returned. When
    ripgrep reported more unreadable files than that (routine on Windows: notes
    held by an editor, placeholders that do not hydrate), it blocked writing to a
    full stderr pipe, never closed stdout, and ``search_regex`` never returned.
    The whole stream is drained; only what is kept is bounded.
    """
    kept = bytearray()
    while chunk := await stream.read(_STDERR_READ_CHUNK_BYTES):
        if len(kept) < limit:
            kept += chunk[: limit - len(kept)]
    return bytes(kept)


async def _read_stderr(stderr_task: asyncio.Task[bytes]) -> str:
    """Decode the bounded diagnostic text ripgrep wrote, and say when it was cut.

    This string is returned verbatim in the caller-visible error message, so it
    is the one payload in the server with no bound: stdout beside it is capped
    and every other payload is sized against max_result_tokens. A pattern that
    makes ripgrep complain once per file turns an error response into a
    transcript of the vault.
    """
    stderr = await stderr_task
    text = stderr.decode("utf-8", errors="replace")
    if len(stderr) >= _MAX_STDERR_BYTES:
        return text + _STDERR_TRUNCATION_MARKER
    return text


from datacron.core.protocols import RipgrepWrapper as _RipgrepWrapperProtocol  # noqa: E402


def _conformance_check(_: _RipgrepWrapperProtocol) -> None:
    """Mypy structural conformance check."""


_conformance_check(RipgrepWrapper())
