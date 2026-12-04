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
"""Write boundary of the runbook capture.

A runbook file is writable only when every one of these holds, once its path is
resolved: it lies inside the runbook vault (``DATACRON_RUNBOOK_VAULT``, else
``_runbooks`` beside ``_memory``), which itself lies inside the served vault;
it lies inside one runbook domain (the whole runbook vault when the vault declares
no domains) and its first folder under that domain root belongs to the domain
(named like a runbook, or listed as a member); it is outside the protected paths
the vault declares and outside every excluded directory; and it is a Markdown
file. Domains subdivide the runbook vault, are pairwise disjoint and never extend
it. The generic write
tools never consult this module, and the runbook capture never consults
``DATACRON_WRITE_PATHS``: each boundary is audited on its own.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final, final

from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import (
    RUNBOOK_DEFAULT_DOMAIN,
    RUNBOOK_EXCLUDED_DIRECTORIES,
    RUNBOOK_MARKDOWN_SUFFIX,
    RUNBOOKS_SUBFOLDER_NAME,
    RunbookDomainSpec,
    RunbooksConfig,
)
from datacron.core.paths import (
    ASCII_CONTROL_CHAR_BOUNDARY,
    PathConfinementError,
    assert_unlinked_host_path,
    assert_vault_rel_path,
    canonical_memory_root_rel_path,
    is_memory_root_folder,
    is_memory_root_rel_path,
    is_within,
)

if TYPE_CHECKING:
    from datacron.core.protocols import VaultWriter

__all__ = [
    "RunbookDomainRoot",
    "RunbookDomainRuntime",
    "RunbookScopeError",
    "RunbookTarget",
    "admit_runbook_write",
    "default_runbook_vault",
    "resolve_runbook_domains",
    "runbook_vault_folder",
]

# Smallest path under the runbook vault that can be a runbook file: <runbook>/<file>.
_MIN_PARTS_UNDER_VAULT: Final[int] = 2


class RunbookScopeError(ValueError):
    """A runbook write outside the runbook boundary.

    Deliberately not a ``PathConfinementError``: the write tools map that one to a
    message about ``DATACRON_WRITE_PATHS``, which the runbook capture never reads.
    """


@final
@dataclass(frozen=True, slots=True)
class RunbookTarget:
    """Where an admitted runbook write lands."""

    directory: str
    slug: str
    relative: str
    resolved: Path
    domain: str = RUNBOOK_DEFAULT_DOMAIN


@final
@dataclass(frozen=True, slots=True)
class RunbookDomainRoot:
    """A validated domain: its rules, its vault-relative folder and its resolved path."""

    spec: RunbookDomainSpec
    folder: str
    path: Path


@final
@dataclass(frozen=True, slots=True)
class RunbookDomainRuntime:
    """A validated domain and the one writer confined to its root."""

    root: RunbookDomainRoot
    writer: VaultWriter


def default_runbook_vault(vault_root: Path, memory_root: Path | None) -> Path:
    """Return the runbook vault used when none is configured: ``_runbooks`` beside ``_memory``.

    ``_memory`` lives in the memory vault when one is configured, at the vault root
    otherwise, and ``_runbooks`` sits next to it either way.
    """
    return (memory_root or vault_root).expanduser().resolve() / RUNBOOKS_SUBFOLDER_NAME


def runbook_vault_folder(
    vault_root: Path,
    runbook_vault: Path,
    *,
    memory_root: Path | None = None,
    extra_read_vaults: Mapping[str, Path] | None = None,
) -> str:
    """Return the runbook vault as a vault-relative folder, or refuse it.

    The runbook vault must lie inside the served vault: its files then share the
    vault's paths, locks and operation journal, and a recovery after a crash
    resolves them where they were written. In the memory vault only
    ``_runbooks`` (or a folder under it) is served; in the docs vault any folder
    is, the vault root itself included, except the ones the memory vault or an
    extra read mount masks.
    """
    root = vault_root.expanduser().resolve()
    folder = runbook_vault.expanduser().resolve()
    memory = memory_root.expanduser().resolve() if memory_root is not None else None
    if memory is not None and is_within(folder, memory):
        parts = folder.relative_to(memory).parts
        if not parts or parts[0].casefold() != RUNBOOKS_SUBFOLDER_NAME.casefold():
            raise RunbookScopeError(
                f"DATACRON_RUNBOOK_VAULT in the memory vault must be {RUNBOOKS_SUBFOLDER_NAME} "
                "or a folder under it"
            )
        _refuse_excluded_vault(parts)
        return PurePosixPath(RUNBOOKS_SUBFOLDER_NAME, *parts[1:]).as_posix()
    if not is_within(folder, root):
        raise RunbookScopeError("DATACRON_RUNBOOK_VAULT must be a folder inside the served vault")
    parts = folder.relative_to(root).parts
    if memory is not None and parts and is_memory_root_folder(parts[0]):
        raise RunbookScopeError("DATACRON_RUNBOOK_VAULT is masked by the memory vault")
    if extra_read_vaults and parts:
        extra_prefixes = {prefix.casefold() for prefix in extra_read_vaults}
        if parts[0].casefold() in extra_prefixes:
            raise RunbookScopeError(
                f"DATACRON_RUNBOOK_VAULT is masked by extra read vault {parts[0]!r}"
            )
    _refuse_excluded_vault(parts)
    # The vault root itself is the empty folder, not ".", so paths join without a dot.
    return PurePosixPath(*parts).as_posix() if parts else ""


def _refuse_excluded_vault(parts: Sequence[str]) -> None:
    """Refuse a runbook vault that is, or lies inside, a directory runbooks never write into."""
    if any(part.casefold() in RUNBOOK_EXCLUDED_DIRECTORIES for part in parts):
        raise RunbookScopeError(
            "DATACRON_RUNBOOK_VAULT is, or lies inside, a directory runbooks never write into"
        )


def _path_key(path: Path, *, fold_case: bool) -> tuple[str, ...]:
    return _path_key_parts(path.parts, fold_case=fold_case)


def _is_prefix(shorter: tuple[str, ...], longer: tuple[str, ...]) -> bool:
    return longer[: len(shorter)] == shorter


def _domain_root(
    spec: RunbookDomainSpec,
    *,
    vault_root: Path,
    base: Path,
    memory_root: Path | None,
    extra_read_vaults: Mapping[str, Path] | None,
) -> RunbookDomainRoot:
    """Validate one domain root against the vault, or refuse it naming the domain."""
    label = f"runbook domain {spec.name!r}"
    try:
        assert_vault_rel_path(spec.root)
    except PathConfinementError as exc:
        raise RunbookScopeError(f"{label}: root {spec.root!r} is refused ({exc})") from exc
    if any(part.casefold() in RUNBOOK_EXCLUDED_DIRECTORIES for part in spec.root_parts):
        raise RunbookScopeError(
            f"{label}: root {spec.root!r} is, or lies inside, a directory runbooks never write into"
        )
    candidate = base.joinpath(*spec.root_parts)
    resolved = candidate.resolve()
    if not is_within(resolved, base):
        raise RunbookScopeError(f"{label}: root {spec.root!r} leaves the runbook vault")
    if not candidate.is_dir():
        raise RunbookScopeError(f"{label}: root {spec.root!r} is not an existing folder")
    try:
        assert_unlinked_host_path(candidate)
    except (OSError, ValueError) as exc:
        raise RunbookScopeError(
            f"{label}: root {spec.root!r} traverses a symlink or unreadable path"
        ) from exc
    try:
        folder = runbook_vault_folder(
            vault_root, resolved, memory_root=memory_root, extra_read_vaults=extra_read_vaults
        )
    except RunbookScopeError as exc:
        raise RunbookScopeError(f"{label}: root {spec.root!r} is refused ({exc})") from exc
    return RunbookDomainRoot(spec=spec, folder=folder, path=resolved)


def resolve_runbook_domains(
    vault_root: Path,
    runbook_vault: Path,
    runbooks: RunbooksConfig,
    *,
    memory_root: Path | None = None,
    extra_read_vaults: Mapping[str, Path] | None = None,
) -> dict[str, RunbookDomainRoot]:
    """Return the validated domains of ``runbooks`` by name, or refuse the whole block.

    Fails closed: the first violation raises :class:`RunbookScopeError`, so a vault
    with one bad domain offers no runbook capture at all. Without declared domains
    the one implicit domain is the runbook vault itself, which is not required to
    exist yet (the first capture creates it), exactly as before domains existed.
    Declared roots must exist, lie inside the runbook vault and the served vault,
    avoid every masked or excluded folder and every link, and be pairwise disjoint,
    compared after resolution and, on a filesystem that folds case, without case.
    """
    base = runbook_vault.expanduser().resolve()
    folder = runbook_vault_folder(
        vault_root, base, memory_root=memory_root, extra_read_vaults=extra_read_vaults
    )
    specs = runbooks.domain_specs()
    if runbooks.domains is None:
        spec = specs[RUNBOOK_DEFAULT_DOMAIN]
        return {spec.name: RunbookDomainRoot(spec=spec, folder=folder, path=base)}
    roots = {
        name: _domain_root(
            spec,
            vault_root=vault_root,
            base=base,
            memory_root=memory_root,
            extra_read_vaults=extra_read_vaults,
        )
        for name, spec in specs.items()
    }
    fold_case = filesystem_folds_case(base)
    keyed = [(name, _path_key(root.path, fold_case=fold_case)) for name, root in roots.items()]
    for index, (first, first_key) in enumerate(keyed):
        for second, second_key in keyed[index + 1 :]:
            if _is_prefix(first_key, second_key) or _is_prefix(second_key, first_key):
                raise RunbookScopeError(
                    f"runbook domains {first!r} and {second!r} overlap: domain roots must be "
                    "separate folders, none equal to, inside or containing another"
                )
    return roots


def _physical(rel_path: str, *, vault_root: Path, memory_root: Path | None) -> Path:
    """Map a vault-relative path to the root that holds it, as the writer maps it."""
    if memory_root is not None and is_memory_root_rel_path(rel_path):
        return memory_root / canonical_memory_root_rel_path(rel_path)
    return vault_root / rel_path


def _resolve_runbook_lexical_target(
    path: Path | str,
    given: str,
    *,
    vault_root: Path,
    runbook_vault: Path,
    memory_root: Path | None,
) -> Path:
    if any(ord(character) < ASCII_CONTROL_CHAR_BOUNDARY for character in given) or (
        given.replace("\\", "/").startswith("//")
    ):
        raise RunbookScopeError(f"runbook write refused: {given!r}")
    candidate = Path(path)
    if not candidate.is_absolute():
        try:
            assert_vault_rel_path(given)
        except PathConfinementError as exc:
            raise RunbookScopeError(
                f"runbook write refused: {given!r} is outside DATACRON_RUNBOOK_VAULT ({exc})"
            ) from exc
        resolved_vault = vault_root.expanduser().resolve()
        resolved_memory = memory_root.expanduser().resolve() if memory_root is not None else None
        lexical = _physical(given, vault_root=resolved_vault, memory_root=resolved_memory)
    else:
        lexical = candidate
    try:
        assert_unlinked_host_path(lexical, allow_missing=True)
        assert_unlinked_host_path(runbook_vault, allow_missing=True)
    except (OSError, ValueError) as exc:
        raise RunbookScopeError(
            f"runbook write refused: {given!r} traverses a symlink or unreadable path"
        ) from exc
    return lexical


def _locate_domain(
    specs: Mapping[str, RunbookDomainSpec],
    root_parts: Mapping[str, tuple[str, ...]],
    parts: tuple[str, ...],
    *,
    wanted: str | None,
    fold_case: bool,
    given: str,
) -> RunbookDomainSpec:
    """Return the one domain ``parts`` (relative to the runbook vault) lie in, or refuse."""
    folded = _path_key_parts(parts, fold_case=fold_case)
    if wanted is not None:
        spec = specs.get(wanted)
        if spec is None:
            raise RunbookScopeError(
                f"runbook write refused: unknown runbook domain {wanted!r}; "
                f"domains: {', '.join(sorted(specs))}"
            )
        root = _path_key_parts(root_parts[spec.name], fold_case=fold_case)
        if not _is_prefix(root, folded):
            raise RunbookScopeError(
                f"runbook write refused: {given!r} is outside the runbook domain {wanted!r}"
            )
        return spec
    inside = [
        spec
        for spec in specs.values()
        if _is_prefix(_path_key_parts(root_parts[spec.name], fold_case=fold_case), folded)
    ]
    if not inside:
        raise RunbookScopeError(f"runbook write refused: {given!r} is outside every runbook domain")
    # Roots are disjoint, so at most one matches; the longest is the safe pick if not.
    return max(inside, key=lambda spec: len(root_parts[spec.name]))


def _path_key_parts(parts: Sequence[str], *, fold_case: bool) -> tuple[str, ...]:
    return tuple(part.casefold() if fold_case else part for part in parts)


def admit_runbook_write(
    path: Path | str,
    *,
    vault_root: Path,
    runbook_vault: Path | None,
    runbooks: RunbooksConfig,
    memory_root: Path | None = None,
    extra_read_vaults: Mapping[str, Path] | None = None,
    domain: str | None = None,
) -> RunbookTarget:
    """Return the runbook target of ``path`` or raise :class:`RunbookScopeError`.

    ``path`` is vault-relative or absolute. A missing ``runbook_vault`` refuses
    every write. With ``domain`` the path must lie in that domain; without it, in
    whichever single domain holds it.
    """
    # Refusals name the path as the caller sent it: the resolved host path is
    # never returned, as for every other write refusal.
    given = str(path)
    if runbook_vault is None:
        raise RunbookScopeError(
            f"runbook write refused: {given!r}; DATACRON_RUNBOOK_VAULT is unset"
        )
    folder = runbook_vault_folder(
        vault_root,
        runbook_vault,
        memory_root=memory_root,
        extra_read_vaults=extra_read_vaults,
    )
    lexical = _resolve_runbook_lexical_target(
        path,
        given,
        vault_root=vault_root,
        runbook_vault=runbook_vault,
        memory_root=memory_root,
    )
    resolved = lexical.expanduser().resolve()
    base = runbook_vault.expanduser().resolve()
    if not is_within(resolved, base) or resolved == base:
        raise RunbookScopeError(
            f"runbook write refused: {given!r} is outside DATACRON_RUNBOOK_VAULT"
        )
    parts = resolved.relative_to(base).parts
    relative = PurePosixPath(*parts).as_posix()
    try:
        assert_vault_rel_path(relative)
    except PathConfinementError as exc:
        raise RunbookScopeError(
            f"runbook write refused: {relative!r} is outside DATACRON_RUNBOOK_VAULT ({exc})"
        ) from exc
    fold_case = filesystem_folds_case(base)
    # The roots are the validated, resolved ones, so a root spelled differently in the
    # configuration from its folder on disk is still found.
    roots = resolve_runbook_domains(
        vault_root,
        runbook_vault,
        runbooks,
        memory_root=memory_root,
        extra_read_vaults=extra_read_vaults,
    )
    root_parts = {name: root.path.relative_to(base).parts for name, root in roots.items()}
    spec = _locate_domain(
        runbooks.domain_specs(),
        root_parts,
        parts,
        wanted=domain,
        fold_case=fold_case,
        given=given,
    )
    inner = parts[len(root_parts[spec.name]) :]
    if not parts[-1].casefold().endswith(RUNBOOK_MARKDOWN_SUFFIX):
        raise RunbookScopeError(f"runbook write refused: {relative!r} is not a Markdown file")
    if spec.protects(inner):
        raise RunbookScopeError(f"runbook write refused: {relative!r} is in a protected path")
    if any(part.casefold() in RUNBOOK_EXCLUDED_DIRECTORIES for part in parts[:-1]):
        raise RunbookScopeError(
            f"runbook write refused: {relative!r} is in a directory runbooks never write into"
        )
    if len(inner) < _MIN_PARTS_UNDER_VAULT:
        raise RunbookScopeError(
            f"runbook write refused: {relative!r} is not inside a runbook folder"
        )
    slug = spec.directory_slug(inner[0], fold_case=fold_case)
    if slug is None:
        if spec.members is not None:
            raise RunbookScopeError(
                f"runbook write refused: {inner[0]!r} is not a member of the runbook domain "
                f"{spec.name!r}"
            )
        raise RunbookScopeError(
            f"runbook write refused: {inner[0]!r} is not named like a runbook "
            f"({spec.directory_naming!r})"
        )
    return RunbookTarget(
        directory=PurePosixPath(
            *(part for part in (folder, *root_parts[spec.name], inner[0]) if part)
        ).as_posix(),
        slug=slug,
        relative=PurePosixPath(*inner[1:]).as_posix(),
        resolved=resolved,
        domain=spec.name,
    )
