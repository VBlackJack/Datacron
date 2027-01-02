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
"""Merge the environment of an MCP server entry a client config already holds.

Re-running setup keeps the settings it is not told about: an omitted option
leaves the existing value, so an upgrade does not turn a writable vault
read-only. Two things used to be missing from that rule. An explicit "off"
had no way to reach the file, so ``DATACRON_READ_ONLY`` and
``DATACRON_WRITE_PATHS`` could only ever be added; and a preserved allowlist
survived a change of vault, still pointing into the old one. Both installers
merge through :func:`merge_server_env` so they cannot drift apart again.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Final

from datacron.core.config import (
    MEMORY_ROOT_SUBFOLDERS,
    RUNBOOKS_SUBFOLDER_NAME,
    parse_extra_read_vaults_raw,
)
from datacron.core.policy import resolve_or_keep_spelling

__all__ = [
    "ENV_DURABILITY",
    "ENV_MEMORY_ROOT",
    "ENV_READ_ONLY",
    "ENV_READ_PATHS",
    "ENV_RUNBOOK_VAULT",
    "ENV_TOOL_PROFILE",
    "ENV_VAULT_ROOT",
    "ENV_WRITE_PATHS",
    "env_flag_enabled",
    "env_names_vault",
    "merge_server_entry",
    "merge_server_env",
    "split_env_paths",
]

ENV_VAULT_ROOT: Final[str] = "DATACRON_VAULT_ROOT"
ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
ENV_READ_PATHS: Final[str] = "DATACRON_READ_PATHS"
ENV_WRITE_PATHS: Final[str] = "DATACRON_WRITE_PATHS"
ENV_READ_ONLY: Final[str] = "DATACRON_READ_ONLY"
ENV_DURABILITY: Final[str] = "DATACRON_DURABILITY"
ENV_RUNBOOK_VAULT: Final[str] = "DATACRON_RUNBOOK_VAULT"
ENV_TOOL_PROFILE: Final[str] = "DATACRON_TOOL_PROFILE"
_ENV_EXTRA_READ_VAULTS: Final[str] = "DATACRON_EXTRA_READ_VAULTS"

# Allowlists that only make sense inside the vault(s) they were written for.
_VAULT_BOUND_PATH_KEYS: Final[tuple[str, ...]] = (ENV_WRITE_PATHS, ENV_READ_PATHS)
# Spellings pydantic-settings accepts as a true boolean.
_TRUE_ENV_VALUES: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on", "t", "y"})


def split_env_paths(value: str) -> list[str]:
    """Split one path-list variable with the platform separator, dropping blanks."""
    return [part.strip() for part in value.split(os.pathsep) if part.strip()]


def env_flag_enabled(value: object) -> bool:
    """Return whether an environment value reads as a true boolean."""
    return isinstance(value, str) and value.strip().casefold() in _TRUE_ENV_VALUES


def _normalized(path_text: str) -> Path:
    resolved = resolve_or_keep_spelling(Path(path_text).expanduser())
    return Path(os.path.normcase(str(resolved)))


def env_names_vault(env: Mapping[str, object], vault_root: Path) -> bool:
    """Return whether ``env`` was written for ``vault_root``."""
    value = env.get(ENV_VAULT_ROOT)
    return isinstance(value, str) and _normalized(value) == _normalized(str(vault_root))


def _paths_inside_any(value: str, vault_roots: Iterable[str]) -> list[str]:
    roots = [_normalized(root) for root in vault_roots if root]
    if not roots:
        return []
    return [
        part
        for part in split_env_paths(value)
        if any(_normalized(part).is_relative_to(root) for root in roots)
    ]


def spell_as_held(resolved: Path, root: Path, subfolder: str) -> str:
    """Return ``subfolder`` as ``resolved`` spells it right below ``root``, else unchanged.

    A Dual-Vault masks these folders whatever their case, on every system, so a grant
    on "_Memory" can never work where paths compare case-sensitively. Callers match on
    this spelling and write the canonical one, which is where the memory vault writes:
    the result gives what the canonical spelling gives, under an old memory root too,
    where nothing is masked.
    """
    depth = len(root.parts)
    first = resolved.parts[depth] if len(resolved.parts) > depth else ""
    return first if first.casefold() == subfolder.casefold() else subfolder


def _relocate_memory_subpath(
    text: str,
    old_base: str,
    new_base: str,
    subfolders: tuple[str, ...],
) -> str:
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        return text
    resolved = resolve_or_keep_spelling(candidate)
    resolved_key = _normalized(str(resolved))
    old_root = resolve_or_keep_spelling(Path(old_base).expanduser())
    new_root = resolve_or_keep_spelling(Path(new_base).expanduser())
    for subfolder in subfolders:
        old_sub = old_root / spell_as_held(resolved, old_root, subfolder)
        old_sub_key = _normalized(str(old_sub))
        if resolved_key.is_relative_to(old_sub_key):
            tail = resolved.parts[len(old_sub.parts) :]
            return str((new_root / subfolder).joinpath(*tail))
    return text


def _relocate_memory_write_paths(value: str, old_base: str, new_base: str) -> str:
    relocated = [
        _relocate_memory_subpath(part, old_base, new_base, MEMORY_ROOT_SUBFOLDERS)
        for part in split_env_paths(value)
    ]
    unique: dict[Path | str, str] = {}
    for part in relocated:
        key: Path | str = _normalized(part) if Path(part).expanduser().is_absolute() else part
        unique.setdefault(key, part)
    return os.pathsep.join(unique.values())


def _relocate_memory_bound_keys(
    merged: dict[str, object],
    supplied: Mapping[str, str],
    *,
    old_base: str,
    new_base: str,
) -> None:
    write_val = merged.get(ENV_WRITE_PATHS)
    if ENV_WRITE_PATHS not in supplied and isinstance(write_val, str) and write_val.strip():
        merged[ENV_WRITE_PATHS] = _relocate_memory_write_paths(write_val, old_base, new_base)
    runbook_val = merged.get(ENV_RUNBOOK_VAULT)
    if ENV_RUNBOOK_VAULT not in supplied and isinstance(runbook_val, str) and runbook_val.strip():
        merged[ENV_RUNBOOK_VAULT] = _relocate_memory_subpath(
            runbook_val,
            old_base,
            new_base,
            (RUNBOOKS_SUBFOLDER_NAME,),
        )


def roots_overlap(first: str, second: str) -> bool:
    """Return whether two roots are equal or one lies inside the other."""
    a = _normalized(first)
    b = _normalized(second)
    return a.is_relative_to(b) or b.is_relative_to(a)


def relocate_memory_write_paths(paths: Iterable[str], old_base: str, new_base: str) -> list[str]:
    """Move write-path entries under ``old_base/_memory`` or ``old_base/_runbooks`` to ``new_base``.

    Entries elsewhere, relative entries included, stay verbatim and no entry is
    ever added. The result is deduplicated in order and a second pass over it
    changes nothing.
    """
    joined = os.pathsep.join(paths)
    return split_env_paths(_relocate_memory_write_paths(joined, old_base, new_base))


def _repair_masked_memory_paths(
    merged: dict[str, object],
    supplied: Mapping[str, str],
    removed_keys: frozenset[str],
    new_root: str | None,
    old_root: object,
) -> None:
    """Move memory-root folders a Dual-Vault entry holds under the docs vault.

    In Dual-Vault the docs vault's ``_memory`` and ``_runbooks`` folders are
    masked by the memory vault, so a write grant or runbook vault left there can
    never work. Only the paths under those two folders move; nothing is added.
    """
    if ENV_MEMORY_ROOT in removed_keys:
        return
    vault = new_root if new_root is not None else old_root
    if not isinstance(vault, str) or not vault.strip():
        return
    memory = supplied.get(ENV_MEMORY_ROOT, merged.get(ENV_MEMORY_ROOT))
    if not isinstance(memory, str) or not memory.strip():
        return
    if roots_overlap(memory, vault):
        return
    _relocate_memory_bound_keys(merged, supplied, old_base=vault, new_base=memory)


def _apply_default_env(
    merged: dict[str, object],
    default_env: Mapping[str, str] | None,
    removed_keys: frozenset[str],
) -> None:
    if not default_env:
        return
    for key, value in default_env.items():
        if key not in merged and key not in removed_keys:
            merged[key] = value


def _filter_vault_bound_paths(
    merged: dict[str, object],
    supplied: Mapping[str, str],
    active_roots: list[str],
) -> None:
    for key in (*_VAULT_BOUND_PATH_KEYS, ENV_RUNBOOK_VAULT):
        value = merged.get(key)
        if key in supplied or not isinstance(value, str):
            continue
        kept = _paths_inside_any(value, active_roots)
        if kept:
            merged[key] = os.pathsep.join(kept)
        else:
            del merged[key]


def _drop_unreadable_mounts(merged: dict[str, object]) -> None:
    """Drop the preserved mounts whose disk cannot answer: the server would not start."""
    raw = merged.get(_ENV_EXTRA_READ_VAULTS)
    if not isinstance(raw, str) or not raw.strip():
        return
    try:
        mounts = parse_extra_read_vaults_raw(raw)
    except (ValueError, TypeError):
        return
    kept: dict[object, object] = {}
    for prefix, target in mounts.items():
        try:
            Path(str(target).strip()).expanduser().resolve()
        except OSError:
            continue
        kept[prefix] = target
    if len(kept) == len(mounts):
        return
    if kept:
        merged[_ENV_EXTRA_READ_VAULTS] = json.dumps(kept)
    else:
        del merged[_ENV_EXTRA_READ_VAULTS]


def merge_server_env(
    existing: Mapping[str, object],
    supplied: Mapping[str, str],
    *,
    removed: Iterable[str] = (),
    default_env: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Lay ``supplied`` over ``existing`` and return the environment to write.

    Args:
        existing: The environment the client config already holds.
        supplied: What this run sets; it always wins.
        removed: Keys this run explicitly turns off; they are dropped from
            ``existing`` rather than kept.
        default_env: Fallback values applied only when the key is neither
            preserved from ``existing``, set in ``supplied``, nor listed in
            ``removed``.

    When ``supplied`` names a vault root or memory root other than the one
    ``existing`` was written for, preserved allowlist entries outside the active
    vault root(s) are dropped, and the variable with them when nothing is left.
    When only the memory root changes on the same vault, memory-root subfolders
    (``_memory`` and ``_runbooks``) in preserved write/runbook paths are
    relocated before filtering. A change of vault root also drops a memory root
    this run did not supply, and each preserved mount whose disk cannot answer.
    """
    removed_keys = frozenset(removed)
    merged: dict[str, object] = {
        key: value for key, value in existing.items() if key not in removed_keys
    }
    new_root = supplied.get(ENV_VAULT_ROOT)
    old_root = existing.get(ENV_VAULT_ROOT)
    new_memory_root = supplied.get(ENV_MEMORY_ROOT)
    old_memory_root = existing.get(ENV_MEMORY_ROOT)
    vault_changed = new_root is not None and (
        not isinstance(old_root, str) or _normalized(old_root) != _normalized(new_root)
    )
    memory_changed = (
        new_memory_root is not None
        and (
            not isinstance(old_memory_root, str)
            or _normalized(old_memory_root) != _normalized(new_memory_root)
        )
    ) or (ENV_MEMORY_ROOT in removed_keys and old_memory_root is not None)
    # A memory vault belongs to the docs vault it was configured with. Keeping
    # it across a change of vault bound the new vault to the old one's memory,
    # with read and write access to it.
    memory_dropped = vault_changed and new_memory_root is None
    if memory_dropped:
        merged.pop(ENV_MEMORY_ROOT, None)
    if not vault_changed and memory_changed and new_root is not None:
        old_mem_base = (
            old_memory_root
            if isinstance(old_memory_root, str) and old_memory_root.strip()
            else (old_root if isinstance(old_root, str) else new_root)
        )
        new_mem_base = new_memory_root if new_memory_root is not None else new_root
        _relocate_memory_bound_keys(merged, supplied, old_base=old_mem_base, new_base=new_mem_base)
    if not vault_changed:
        _repair_masked_memory_paths(merged, supplied, removed_keys, new_root, old_root)
    if (vault_changed or memory_changed) and new_root is not None:
        active_roots: list[str] = [new_root]
        if new_memory_root is not None:
            active_roots.append(new_memory_root)
        elif (
            isinstance(old_memory_root, str)
            and ENV_MEMORY_ROOT not in removed_keys
            and not memory_dropped
        ):
            active_roots.append(old_memory_root)
        _filter_vault_bound_paths(merged, supplied, active_roots)
    if vault_changed and _ENV_EXTRA_READ_VAULTS not in supplied:
        _drop_unreadable_mounts(merged)
    merged.update(supplied)
    _apply_default_env(merged, default_env, removed_keys)
    if not vault_changed:
        _keep_memory_root_readable(merged, supplied)
    return merged


def _keep_memory_root_readable(merged: dict[str, object], supplied: Mapping[str, str]) -> None:
    """Add a preserved memory root to a read allowlist this run supplied.

    A rerun that did not name the memory vault kept ``DATACRON_MEMORY_ROOT``
    from the entry while laying its own docs-only ``DATACRON_READ_PATHS`` over
    it, and the server refuses to start when the memory root is outside the
    read allowlist. A read allowlist the caller did not supply is the user's and
    is left alone.
    """
    if ENV_READ_PATHS not in supplied or ENV_MEMORY_ROOT in supplied:
        return
    memory_root = merged.get(ENV_MEMORY_ROOT)
    read_value = merged.get(ENV_READ_PATHS)
    if not isinstance(memory_root, str) or not memory_root.strip():
        return
    if not isinstance(read_value, str):
        return
    if _paths_inside_any(memory_root, split_env_paths(read_value)):
        return
    merged[ENV_READ_PATHS] = os.pathsep.join([*split_env_paths(read_value), memory_root.strip()])


def merge_server_entry(
    existing: object,
    entry: dict[str, Any],
    removed_env: Iterable[str] = (),
    *,
    default_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return ``entry`` laid over the Datacron entry a client config already holds.

    The entry was replaced wholesale, so re-running setup dropped
    DATACRON_WRITE_PATHS and turned a writable vault read-only without a word,
    together with any proxy variable, ``disabled`` flag or ``autoApprove`` list
    the user had added. What this call supplies still wins; every other key and
    environment variable is kept. ``removed_env`` names what an explicit "off"
    drops; see :func:`merge_server_env`. Every client writer, Claude Desktop's
    included, goes through here.
    """
    if not isinstance(existing, dict):
        if not default_env:
            return entry
        removed_keys = frozenset(removed_env)
        supplied_env = entry.get("env")
        env_copy: dict[str, Any] = dict(supplied_env) if isinstance(supplied_env, dict) else {}
        for key, value in default_env.items():
            if key not in env_copy and key not in removed_keys:
                env_copy[key] = value
        return {**entry, "env": env_copy}
    merged: dict[str, Any] = {**existing, **{k: v for k, v in entry.items() if k != "env"}}
    existing_env = existing.get("env")
    supplied_env = entry.get("env", {})
    env = merge_server_env(
        existing_env if isinstance(existing_env, dict) else {},
        supplied_env if isinstance(supplied_env, dict) else {},
        removed=removed_env,
        default_env=default_env,
    )
    if env or isinstance(existing_env, dict):
        merged["env"] = env
    return merged
