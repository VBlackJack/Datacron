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
"""Path confinement primitives.

All filesystem access performed by Datacron MCP tools must route through
:func:`assert_within_read_paths` (or :func:`assert_within_write_paths` once
write tools land post-Phase-0). The Phase-0 invariant: any path outside the
configured roots is rejected before it reaches the filesystem.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Final, Literal, NoReturn

from datacron.core.bounded_io import read_at_most
from datacron.core.config import (
    INDEX_DB_FILENAME,
    INDEX_DIR_NAME,
    MEMORY_ROOT_SUBFOLDERS,
    MEMORY_SUBFOLDER_NAME,
    SIDECAR_DIR_NAME,
    VAULT_CONFIG_FILENAME,
    Settings,
    get_settings,
)
from datacron.core.link_guards import (
    FILE_ATTRIBUTE_REPARSE_POINT,
    IO_REPARSE_TAG_MOUNT_POINT,
    IO_REPARSE_TAG_SYMLINK,
    LINK_REPARSE_TAGS,
    assert_unlinked_host_path,
    inspect_unlinked_host_path,
    is_link_stat,
    is_within,
)
from datacron.core.policy import resolve_or_keep_spelling

__all__ = [
    "ASCII_CONTROL_CHAR_BOUNDARY",
    "FILE_ATTRIBUTE_REPARSE_POINT",
    "IO_REPARSE_TAG_MOUNT_POINT",
    "IO_REPARSE_TAG_SYMLINK",
    "LINK_REPARSE_TAGS",
    "WINDOWS_RESERVED_NAMES",
    "PathConfinementError",
    "assert_creatable_vault_rel_path",
    "assert_unlinked_host_path",
    "assert_vault_rel_path",
    "assert_within_paths",
    "assert_within_read_paths",
    "assert_within_resolved_roots",
    "assert_within_write_paths",
    "canonical_memory_rel_path",
    "canonical_memory_root_rel_path",
    "effective_extra_read_vaults",
    "effective_memory_root",
    "extended_length_path",
    "inspect_unlinked_host_path",
    "is_link_stat",
    "is_memory_rel_path",
    "is_memory_root_folder",
    "is_memory_root_rel_path",
    "is_over_path_limit",
    "is_within",
    "long_paths_off",
    "normalize_rel_path_key",
    "note_source_vault",
    "openable_path",
    "read_ulid_mappings",
    "read_ulid_sidecar_strict",
    "reject_duplicate_json_keys",
    "reject_nonfinite_json_constant",
    "resolve_sidecar_root",
    "resolve_vault_rel_target",
    "sidecar_dir",
    "sidecar_index_db",
    "sidecar_index_dir",
    "sidecar_vault_config",
    "strict_json_loads",
    "strip_extended_length_prefix",
    "strip_prefix_from_error",
    "strip_prefix_from_text",
]

AccessKind = Literal["read", "write"]
VaultSourceKind = Literal["docs", "memory"]


class PathConfinementError(PermissionError):
    """Raised when a path falls outside the configured allowed roots."""


_EXTENDED_LENGTH_PREFIX: Final = "\\\\?\\"
_EXTENDED_LENGTH_UNC_PREFIX: Final = "\\\\?\\UNC\\"
_DEVICE_PREFIX: Final = "\\\\.\\"
# The prefix in a message, where a plain path follows it: as it is, or with each
# backslash doubled by the quotes of repr, which the text of an OSError uses.
_PREFIX_IN_TEXT: Final = re.compile(r"(\\{1,2})\1\?\1(?:(?=[A-Za-z]:)|((?i:UNC))\1)")
# The longest full path a program without long paths opens, in UTF-16 units.
_MAX_PLAIN_PATH_UNITS: Final[int] = 259
# The shortest path a Windows with long paths off may refuse: a new folder must
# leave room in it for a file name of the old eight-and-three form.
_SHORT_PATH_UNITS: Final[int] = 248
ASCII_CONTROL_CHAR_BOUNDARY: Final[int] = 32
WINDOWS_RESERVED_NAMES: Final[frozenset[str]] = frozenset(
    {
        "aux",
        "clock$",
        "con",
        "conin$",
        "conout$",
        "nul",
        "prn",
        *(f"com{number}" for number in range(1, 10)),
        *(f"com{number}" for number in "¹²³"),
        *(f"lpt{number}" for number in range(1, 10)),
        *(f"lpt{number}" for number in "¹²³"),
    }
)


def normalize_rel_path_key(rel_path: str, *, fold_case: bool) -> str:
    """Return the comparison key for a vault-relative path.

    Separators are unified and the outer slashes dropped; the case is folded
    only on a case-insensitive filesystem, where two spellings name one file.
    This is a pure string function: it never touches the filesystem.
    """
    cleaned = rel_path.replace("\\", "/").strip("/")
    return cleaned.casefold() if fold_case else cleaned


def assert_vault_rel_path(rel_path: str) -> str:
    """Refuse a vault-relative path while it is still only a string.

    :func:`assert_within_paths` resolves its argument before comparing it to the
    allowed roots. On Windows that resolution is a ``CreateFileW`` call, so a
    caller-supplied UNC path reaches the network before confinement rejects it.
    Callers screen the raw string here so the escape never becomes I/O.

    The component rules also keep Win32 from silently rewriting a path: a
    directory component ending in a space or a dot is created without it, which
    leaves a journal record naming a path that can never be resolved again.

    Args:
        rel_path: Candidate vault-relative path. The empty string denotes the
            vault root and is accepted.

    Returns:
        ``rel_path`` unchanged, so callers can wrap an argument in place.

    Raises:
        PathConfinementError: If the path names a drive, a UNC share or an absolute
            location, traverses out of the vault, carries a control character,
            or, on Windows, ends a component with a dot or a space or carries a
            colon.
    """
    if not rel_path:
        return rel_path
    if any(ord(character) < ASCII_CONTROL_CHAR_BOUNDARY for character in rel_path):
        raise PathConfinementError("Vault-relative path must not contain control characters.")
    normalized = rel_path.replace("\\", "/")
    if normalized.startswith("//"):
        raise PathConfinementError(f"Vault-relative path must not name a UNC share: {rel_path!r}")
    windows_path = PureWindowsPath(normalized)
    if windows_path.drive or windows_path.is_absolute():
        raise PathConfinementError(
            f"Vault-relative path must not be absolute or name a drive: {rel_path!r}"
        )
    posix_path = PurePosixPath(normalized)
    if posix_path.is_absolute():
        raise PathConfinementError(f"Vault-relative path must not be absolute: {rel_path!r}")
    for part in posix_path.parts:
        if part in {"", ".", ".."}:
            raise PathConfinementError(
                f"Vault-relative path must not traverse directories: {rel_path!r}"
            )
        # A Win32 rule, and only there: Linux and macOS store "Acme Inc." as
        # written, and applying the rule everywhere silently dropped the notes
        # of such a folder from every listing and search.
        if sys.platform == "win32" and part.endswith((" ", ".")):
            raise PathConfinementError(
                f"Vault-relative path components must not end with a dot or a space: {rel_path!r}"
            )
        # Also Win32 only: a colon names an NTFS alternate data stream, so
        # "a.md:x.md" opened a hidden stream of a.md, and "blocked.md:x.md" read a
        # stream of a file the admission policy excludes under a name it admits.
        if sys.platform == "win32" and ":" in part:
            raise PathConfinementError(
                f"Vault-relative path components must not contain a colon: {rel_path!r}"
            )
    return rel_path


def assert_creatable_vault_rel_path(rel_path: str) -> str:
    """Refuse a path a new note may not be created at, on top of the read rules.

    A reserved Win32 device name (``con``, ``nul``, ``com1``... with or without an
    extension) cannot be created as a file. A note that already carries such a name
    is still listed and readable, so the rule is a creation rule and does not belong
    in :func:`assert_vault_rel_path`, which every read goes through.

    Raises:
        PathConfinementError: If :func:`assert_vault_rel_path` refuses the path, or,
            on Windows, a component is a reserved device name.
    """
    assert_vault_rel_path(rel_path)
    if sys.platform == "win32":
        for part in PurePosixPath(rel_path.replace("\\", "/")).parts:
            if part.split(".", 1)[0].rstrip(" ").casefold() in WINDOWS_RESERVED_NAMES:
                raise PathConfinementError(
                    f"Vault-relative path must not use the reserved device name {part!r}"
                )
    return rel_path


def strip_extended_length_prefix(path: Path) -> Path:
    """Return ``path`` without the Windows extended-length prefix.

    ``Path.resolve`` returns the ``\\\\?\\`` form whenever an intermediate
    component exists but the leaf does not. Comparing that form against a plain
    vault root fails, so a single unresolvable journal record would otherwise
    wedge recovery for the whole vault.
    """
    text = str(path)
    found = _PREFIX_IN_TEXT.match(text)
    return path if found is None else Path(_plain_start(found) + text[found.end() :])


def _plain_start(found: re.Match[str]) -> str:
    """Return what takes the place of a prefix found before a plain path."""
    return found.group(1) * 2 if found.group(2) else ""


def strip_prefix_from_error(failure: BaseException) -> str:
    """Name the files of a failure the way the person knows them, and return its words.

    Every failure that becomes a message goes through here.
    """
    if isinstance(failure, OSError):
        for attribute in ("filename", "filename2"):
            name = getattr(failure, attribute)
            if name is not None:
                setattr(failure, attribute, str(strip_extended_length_prefix(Path(name))))
    # A refusal of Datacron's own holds its path inside its text.
    failure.args = tuple(
        strip_prefix_from_text(part) if isinstance(part, str) else part for part in failure.args
    )
    return strip_prefix_from_text(str(failure))


def strip_prefix_from_text(text: str) -> str:
    """Return ``text`` with every path it names written without the extended-length prefix."""
    return _PREFIX_IN_TEXT.sub(_plain_start, text)


def is_over_path_limit(path: str) -> bool:
    """Whether a full path is too long for a program on a Windows with long paths off."""
    return _path_units(path) > _MAX_PLAIN_PATH_UNITS


def _path_units(path: str) -> int:
    """Length of ``path`` as Windows counts it: two units for some characters, as an emoji."""
    return len(path.encode("utf-16-le", "surrogatepass")) // 2


def long_paths_off() -> bool:
    """Whether Windows refuses this process a path over its limit; False when it cannot be told."""
    # Only Windows has the loader, and the question came after its first releases.
    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        return False
    enabled = getattr(loader("ntdll"), "RtlAreLongPathsEnabled", None)
    if enabled is None:
        return False
    enabled.restype = ctypes.c_ubyte
    return not enabled()


def extended_length_path(path: Path) -> Path:
    """Return ``path`` in the form Windows opens whatever its length, long paths on or off.

    For a folder under which files are reached. Elsewhere, ``path`` unchanged. Never
    show the result to a person: see :func:`strip_extended_length_prefix`.
    """
    # Not sys.platform, which mypy narrows: one branch would be unreachable to it.
    if os.name != "nt":
        return path
    text = os.path.abspath(path)
    if text.startswith((_EXTENDED_LENGTH_PREFIX, _DEVICE_PREFIX)):
        return Path(text)
    if text.startswith("\\\\"):
        return Path(_EXTENDED_LENGTH_UNC_PREFIX + text[2:])
    return Path(_EXTENDED_LENGTH_PREFIX + text)


def openable_path(path: Path) -> Path:
    """Return ``path`` as it can be handed to one file operation, however long it is.

    A short path stays as it is; a long one takes the form of :func:`extended_length_path`.
    """
    if os.name == "nt" and _path_units(os.path.abspath(path)) >= _SHORT_PATH_UNITS:
        return extended_length_path(path)
    return path


def read_ulid_mappings(
    path: Path,
    *,
    require_string_pairs: bool = False,
    invalid_object_is_empty: bool = False,
) -> dict[str, str]:
    """Read a ULID sidecar while preserving the caller's validation policy."""
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        if invalid_object_is_empty:
            return {}
        raise ValueError(f"ULID sidecar {path} is not a JSON object (found {type(data).__name__}).")
    if require_string_pairs:
        return {
            rel_path: note_id
            for rel_path, note_id in data.items()
            if isinstance(rel_path, str) and isinstance(note_id, str)
        }
    return {str(rel_path): str(note_id) for rel_path, note_id in data.items()}


def reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build one JSON object while refusing ambiguous duplicate keys."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def reject_nonfinite_json_constant(value: str) -> NoReturn:
    """Reject Python's non-standard NaN and infinity JSON extensions."""
    raise ValueError(f"non-finite JSON constant is forbidden: {value}")


def strict_json_loads(
    raw: str,
    *,
    duplicate_message: str = "duplicate JSON object key: {key!r}",
    constant_message: str = "non-finite JSON constant is forbidden: {value}",
    error_factory: Callable[[str], Exception] = ValueError,
) -> object:
    """Parse JSON while rejecting duplicate object keys and non-finite constants."""

    def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise error_factory(duplicate_message.format(key=key))
            result[key] = value
        return result

    def _reject_constant(value: str) -> NoReturn:
        raise error_factory(constant_message.format(value=value))

    return json.loads(
        raw,
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )


def read_ulid_sidecar_strict(path: Path, *, max_bytes: int) -> tuple[bytes, dict[str, str]]:
    """Read a ULID sidecar for compare-and-set: its exact bytes and its string pairs.

    Stricter than :func:`read_ulid_mappings`: the sidecar must be a regular file of at
    most ``max_bytes``, nonempty, strict UTF-8, and one JSON object of string pairs
    without duplicate keys or non-finite constants. The caller resolves the path chain
    (symlink refusal) before calling, and maps ``OSError`` and ``ValueError`` to its own
    error class.
    """
    if not path.is_file():
        raise ValueError(f"ULID sidecar is not a regular file: {path.name}")
    size = path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"ULID sidecar {path.name} is {size} bytes; limit is {max_bytes}")
    with path.open("rb") as stream:
        raw_bytes = read_at_most(stream, max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise ValueError(
            f"ULID sidecar {path.name} exceeds the {max_bytes}-byte bounded-read limit"
        )
    if not raw_bytes:
        raise ValueError(f"ULID sidecar must not be empty: {path.name}")
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError(f"ULID sidecar {path.name} is not strict UTF-8: {exc}") from exc
    parsed = json.loads(
        text,
        object_pairs_hook=reject_duplicate_json_keys,
        parse_constant=reject_nonfinite_json_constant,
    )
    if not isinstance(parsed, dict) or any(
        not isinstance(key, str) or not isinstance(value, str) for key, value in parsed.items()
    ):
        raise ValueError(f"ULID sidecar must contain only string pairs: {path.name}")
    return raw_bytes, {
        key: value
        for key, value in parsed.items()
        if isinstance(key, str) and isinstance(value, str)
    }


def _resolve(path: Path) -> Path:
    return Path(path).expanduser().resolve()


def _named(path: Path) -> Path:
    """``_resolve`` for a folder only compared: a locked disk keeps its spelling."""
    return resolve_or_keep_spelling(Path(path).expanduser())


def assert_within_resolved_roots(
    path: Path,
    resolved_roots: Sequence[Path],
    *,
    kind: AccessKind = "read",
) -> Path:
    """Resolve ``path`` and confirm it lies within one of the already-resolved roots.

    :func:`assert_within_paths` resolves its roots on every call. A scope whose root
    was resolved when it was built then paid a second realpath per authorized path,
    for an answer it already had: resolving an absolute resolved path returns it
    unchanged. That doubled the cost of every path this product authorizes, and a
    sweep over an indexed vault pays it once per note.

    Callers must pass roots they have already resolved. Passing an unresolved root
    here would compare a resolved path against an unresolved one and refuse
    legitimate paths, so the roots that reach this are the ones a constructor
    resolved, never a raw setting.
    """
    resolved = _resolve(path)
    if not resolved_roots:
        raise PathConfinementError(
            f"No {kind} paths are configured; access to {resolved} is denied."
        )
    for root in resolved_roots:
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        else:
            return resolved
    pretty_roots = ", ".join(str(root) for root in resolved_roots)
    raise PathConfinementError(
        f"Path {resolved} is outside the allowed {kind} roots [{pretty_roots}]."
    )


def assert_within_paths(
    path: Path,
    allowed_roots: Iterable[Path],
    *,
    kind: AccessKind = "read",
) -> Path:
    """Resolve ``path`` and confirm it lies within one of ``allowed_roots``.

    Args:
        path: Candidate filesystem path.
        allowed_roots: Iterable of roots that bound legitimate access.
        kind: Used only in the error message (``"read"`` or ``"write"``).

    Returns:
        The resolved absolute :class:`Path`.

    Raises:
        PathConfinementError: If ``path`` is outside every root, or if the
            ``allowed_roots`` iterable is empty.
    """
    resolved = _resolve(path)
    roots = [_resolve(r) for r in allowed_roots]
    if not roots:
        raise PathConfinementError(
            f"No {kind} paths are configured; access to {resolved} is denied."
        )
    for root in roots:
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        else:
            return resolved
    pretty_roots = ", ".join(str(r) for r in roots)
    raise PathConfinementError(
        f"Path {resolved} is outside the allowed {kind} roots [{pretty_roots}]."
    )


def assert_within_read_paths(path: Path, settings: Settings | None = None) -> Path:
    """Validate ``path`` against ``DATACRON_READ_PATHS``."""
    resolved_settings = settings or get_settings()
    return assert_within_paths(path, resolved_settings.read_paths, kind="read")


def assert_within_write_paths(path: Path, settings: Settings | None = None) -> Path:
    """Validate ``path`` against ``DATACRON_WRITE_PATHS``."""
    resolved_settings = settings or get_settings()
    return assert_within_paths(path, resolved_settings.write_paths, kind="write")


def is_memory_rel_path(rel_path: str) -> bool:
    """Return whether ``rel_path`` lies under the ``_memory`` namespace."""
    normalized = rel_path.strip().replace("\\", "/").lstrip("/")
    if not normalized:
        return False
    first_part = normalized.split("/", 1)[0]
    return first_part.casefold() == MEMORY_SUBFOLDER_NAME.casefold()


def canonical_memory_rel_path(rel_path: str) -> str:
    """Return ``rel_path`` with its first component spelled as the memory subfolder.

    The namespace test folds case, so ``_Memory/x.md`` is a memory path. The
    writer journals it as ``_memory/x.md`` and the reader serves the subfolder
    under that exact name, so the bytes have to land there too. Writing them to
    ``memory_root/_Memory/x.md`` made the note invisible on a case-sensitive
    filesystem, and pointed recovery at a file the journal does not name.

    Only a first component that equals the subfolder name once case is folded is
    rewritten. Any other spelling, a padded one included, is returned unchanged
    for confinement to refuse.
    """
    normalized = rel_path.replace("\\", "/")
    first, separator, rest = normalized.partition("/")
    if first.casefold() != MEMORY_SUBFOLDER_NAME.casefold():
        return rel_path
    return f"{MEMORY_SUBFOLDER_NAME}{separator}{rest}"


def _memory_root_folder_spelling(name: str) -> str | None:
    folded = name.casefold()
    return next((item for item in MEMORY_ROOT_SUBFOLDERS if item.casefold() == folded), None)


def is_memory_root_folder(name: str) -> bool:
    """Return whether a top folder name is one a memory vault serves, case folded."""
    return _memory_root_folder_spelling(name) is not None


def is_memory_root_rel_path(rel_path: str) -> bool:
    """Return whether ``rel_path`` lies in a folder the memory vault holds.

    That is ``_memory`` and ``_runbooks``. This is where a path lives, not what it
    means: the memory semantics (organization scope, compaction, the protocol
    notes) stay with :func:`is_memory_rel_path`, which only ``_memory`` passes.
    """
    normalized = rel_path.strip().replace("\\", "/").lstrip("/")
    return bool(normalized) and is_memory_root_folder(normalized.split("/", 1)[0])


def canonical_memory_root_rel_path(rel_path: str) -> str:
    """Return ``rel_path`` with its memory-vault folder spelled canonically.

    The same rule as :func:`canonical_memory_rel_path`, for every folder the
    memory vault holds. Any other path is returned unchanged.
    """
    normalized = rel_path.replace("\\", "/")
    first, separator, rest = normalized.partition("/")
    spelling = _memory_root_folder_spelling(first)
    if spelling is None:
        return rel_path
    return f"{spelling}{separator}{rest}"


def note_source_vault(rel_path: str) -> VaultSourceKind:
    """Return the physical source vault (``"memory"`` or ``"docs"``) for ``rel_path``."""
    return "memory" if is_memory_root_rel_path(rel_path) else "docs"


def effective_memory_root(
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    settings: Settings | None = None,
) -> Path | None:
    """Return the resolved distinct memory vault root when dual-vault mode is active."""
    resolved_vault = _resolve(vault_root)
    if memory_root is not None:
        resolved_memory = _resolve(memory_root)
        return None if resolved_memory == resolved_vault else resolved_memory
    resolved_settings = settings or get_settings()
    if resolved_settings.memory_root is None:
        return None
    if (
        resolved_settings.vault_root is None
        or _named(resolved_settings.vault_root) != resolved_vault
    ):
        return None
    resolved_memory = _resolve(resolved_settings.memory_root)
    return None if resolved_memory == resolved_vault else resolved_memory


def effective_extra_read_vaults(
    vault_root: Path,
    *,
    extra_read_vaults: Mapping[str, Path] | None = None,
    settings: Settings | None = None,
) -> dict[str, Path]:
    """Return the resolved prefix-to-root mapping for mounted read-only doc vaults."""
    resolved_vault = _resolve(vault_root)
    source: Mapping[str, Path]
    if extra_read_vaults is not None:
        source = extra_read_vaults
    else:
        resolved_settings = settings or get_settings()
        if not resolved_settings.extra_read_vaults:
            return {}
        if (
            resolved_settings.vault_root is None
            or _named(resolved_settings.vault_root) != resolved_vault
        ):
            return {}
        source = resolved_settings.extra_read_vaults
    return {
        prefix: _resolve(root)
        for prefix, root in source.items()
        if _resolve(root) != resolved_vault
    }


def resolve_sidecar_root(
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Return the physical root directory that hosts ``.datacron/``."""
    return effective_memory_root(
        vault_root,
        memory_root=memory_root,
        settings=settings,
    ) or _resolve(vault_root)


def resolve_vault_rel_target(
    vault_root: Path,
    rel_path: str,
    *,
    memory_root: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Map a vault-relative path to its physical root (``memory_root`` or mounted vault)."""
    mem_root = effective_memory_root(
        vault_root,
        memory_root=memory_root,
        settings=settings,
    )
    if mem_root is not None and is_memory_root_rel_path(rel_path):
        return mem_root / canonical_memory_root_rel_path(rel_path)
    extras = effective_extra_read_vaults(vault_root, settings=settings)
    if extras:
        normalized = rel_path.strip().replace("\\", "/").lstrip("/")
        if normalized:
            parts = normalized.split("/", 1)
            first_folded = parts[0].casefold()
            for prefix, extra_root in extras.items():
                if prefix.casefold() == first_folded:
                    return extra_root / parts[1] if len(parts) > 1 and parts[1] else extra_root
    return _resolve(vault_root) / rel_path


def sidecar_dir(
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Return the ``.datacron/`` sidecar directory for ``vault_root`` (or its ``memory_root``)."""
    return (
        resolve_sidecar_root(vault_root, memory_root=memory_root, settings=settings)
        / SIDECAR_DIR_NAME
    )


def sidecar_index_dir(
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Return the ``.datacron/index/`` directory for ``vault_root``."""
    return sidecar_dir(vault_root, memory_root=memory_root, settings=settings) / INDEX_DIR_NAME


def sidecar_index_db(
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Return the canonical SQLite index path for ``vault_root``."""
    return (
        sidecar_index_dir(vault_root, memory_root=memory_root, settings=settings)
        / INDEX_DB_FILENAME
    )


def sidecar_vault_config(
    vault_root: Path,
    *,
    memory_root: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Return the ``.datacron/VAULT.yaml`` path for ``vault_root``."""
    return (
        sidecar_dir(vault_root, memory_root=memory_root, settings=settings) / VAULT_CONFIG_FILENAME
    )
