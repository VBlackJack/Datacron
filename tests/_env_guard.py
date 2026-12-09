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
"""Protection of the real Datacron environment against the test suite.

Two independent layers live here, both imported by the test packages and by
``tests/conftest.py`` (this file is deliberately a plain module, not part of a package):

* :func:`scrub_datacron_env` drops every ``DATACRON_*`` variable. On 2026-12-06 a helper
  imported outside pytest (``from tests.unit.test_x import _dual_vault``) kept the shell's
  ``DATACRON_MEMORY_ROOT`` and rewrote the real ``.datacron/VAULT.yaml``. ``conftest.py``
  only runs under pytest, so the unit, integration and properties packages call the scrub when
  they are imported, whoever imports them.
* :func:`snapshot_vault_configs` and :func:`diff_vault_configs` let the session notice that
  a real vault configuration file named by the environment changed anyway.
"""

from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Iterable, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

ENV_PREFIX: Final[str] = "DATACRON_"
# Variables the scrub keeps: read by tests/properties/test_reliability_invariants.py.
ENV_ALLOW_LIST: Final[frozenset[str]] = frozenset({"DATACRON_RELIABILITY_VAULT"})
# Variables whose value is a folder that may hold a real ``.datacron/VAULT.yaml``.
WATCHED_ENV_VARS: Final[tuple[str, ...]] = (
    "DATACRON_MEMORY_ROOT",
    "DATACRON_VAULT_ROOT",
    "DATACRON_RUNBOOK_VAULT",
)
VAULT_CONFIG_RELATIVE: Final[tuple[str, ...]] = (".datacron", "VAULT.yaml")
_CONFIG_MODULE: Final[str] = "datacron.core.config"

ChangeKind = Literal["changed", "created", "deleted", "unreadable", "unverified"]


def scrub_datacron_env(environ: MutableMapping[str, str] | None = None) -> tuple[str, ...]:
    """Remove every ``DATACRON_*`` key except the allow-list and return the removed keys.

    The comparison ignores case because ``Settings`` is not case sensitive. When
    ``datacron.core.config`` is already imported, its settings cache is cleared so a
    ``Settings`` built from the real environment is not reused.

    Every test folder is a package whose top level loads this guard
    (``tests/unit``, ``tests/integration`` and ``tests/properties``; nested folders such
    as ``tests/unit/eval`` run their parent's guard first), and
    ``test_env_guard_coverage.py`` enforces it. Not covered: a test folder put directly
    on ``sys.path`` (``PYTHONPATH=tests/unit``, running from inside a test folder, or
    ``python tests/unit/test_x.py``), which bypasses the packages. Outside pytest
    nothing catches it, because ``conftest.py`` never loads: only running probes
    through pytest avoids it. Under pytest, the session safety net in ``conftest.py``
    still detects a changed real config.
    """
    target = os.environ if environ is None else environ
    removed = tuple(
        key
        for key in list(target)
        if key.upper().startswith(ENV_PREFIX) and key.upper() not in ENV_ALLOW_LIST
    )
    for key in removed:
        target.pop(key, None)
    config_module = sys.modules.get(_CONFIG_MODULE)
    if config_module is not None:
        config_module.reset_settings_cache()
    return removed


@dataclass(frozen=True)
class VaultConfigSnapshot:
    """State of one ``VAULT.yaml`` before the run."""

    path: Path
    exists: bool
    digest: str | None
    content: bytes | None
    readable: bool = True


@dataclass(frozen=True)
class VaultConfigChange:
    """One ``VAULT.yaml`` that differs from its snapshot."""

    path: Path
    kind: ChangeKind
    original: bytes | None


def _watched_roots(environ: Iterable[tuple[str, str]]) -> list[Path]:
    wanted = {name.upper() for name in WATCHED_ENV_VARS}
    roots: list[Path] = []
    seen: set[str] = set()
    for key, value in environ:
        if key.upper() not in wanted or not value.strip():
            continue
        config = Path(os.path.abspath(value)).joinpath(*VAULT_CONFIG_RELATIVE)
        identity = os.path.normcase(config)
        if identity not in seen:
            seen.add(identity)
            roots.append(config)
    return roots


def _read(path: Path) -> VaultConfigSnapshot:
    """Read one file; a file that exists but cannot be read is recorded as unreadable."""
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return VaultConfigSnapshot(path, False, None, None)
    except OSError:
        return VaultConfigSnapshot(path, True, None, None, readable=False)
    return VaultConfigSnapshot(path, True, hashlib.sha256(content).hexdigest(), content)


def snapshot_vault_configs(
    environ: Iterable[tuple[str, str]] | None = None,
) -> tuple[VaultConfigSnapshot, ...]:
    """Record the vault configuration files named by the raw environment (read only)."""
    pairs = tuple(os.environ.items()) if environ is None else tuple(environ)
    return tuple(_read(path) for path in _watched_roots(pairs))


def _classify(snap: VaultConfigSnapshot, now: VaultConfigSnapshot) -> ChangeKind | None:
    if not snap.exists:
        return "created" if now.exists else None
    if not now.exists:
        return "deleted"
    if not snap.readable:
        return "unverified"  # no baseline to compare with, whatever the state now
    if not now.readable:
        return "unreadable"
    return "changed" if now.digest != snap.digest else None


def diff_vault_configs(
    before: Iterable[VaultConfigSnapshot],
) -> tuple[VaultConfigChange, ...]:
    """Compare the files with their snapshots and list every difference.

    A file unreadable at both ends is reported as ``unverified``: it could not be checked,
    which :func:`is_failure` does not count as a change.
    """
    changes: list[VaultConfigChange] = []
    for snap in before:
        kind = _classify(snap, _read(snap.path))
        if kind is not None:
            changes.append(VaultConfigChange(snap.path, kind, snap.content))
    return tuple(changes)


def is_failure(change: VaultConfigChange) -> bool:
    """Whether a difference must fail the run (everything but ``unverified``)."""
    return change.kind != "unverified"


def write_backup(change: VaultConfigChange, directory: Path, index: int) -> Path | None:
    """Write the pre-run bytes of one file; ``None`` when there is nothing to save."""
    if change.original is None:
        return None
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{index}-VAULT.yaml.before-run"
    target.write_bytes(change.original)
    return target


def write_backups(changes: Iterable[VaultConfigChange], directory: Path) -> dict[Path, Path]:
    """Write the pre-run bytes of each changed file; never restores anything."""
    backups: dict[Path, Path] = {}
    for index, change in enumerate(changes):
        target = write_backup(change, directory, index)
        if target is not None:
            backups[change.path] = target
    return backups
