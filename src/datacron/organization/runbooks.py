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
"""Where a runbook capture goes: subject to runbook, kind to role, role to file.

Every step refuses rather than guesses, with the candidates the caller can pick
from, the same contract as ``remember``. Nothing here touches the filesystem: the
caller lists the runbook folders and file stems that exist and passes them in, so
the routing is decided on data the caller has already confined and admitted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, final

from datacron.core.config import (
    RUNBOOK_DEFAULT_DOMAIN,
    RUNBOOK_MARKDOWN_SUFFIX,
    RUNBOOK_NAMING_SERVICE,
    RUNBOOK_SLUG_PATTERN,
    OrganizationConfig,
    RunbookDomainSpec,
    RunbooksConfig,
    RunbookTemplate,
)
from datacron.organization.subject_state import matching_subject_tags

__all__ = [
    "RUNBOOK_MAX_CANDIDATES",
    "DomainScope",
    "RunbookFile",
    "RunbookLocation",
    "RunbookNotFoundError",
    "RunbookRoutingError",
    "quickref_rel_path",
    "resolve_across_domains",
    "resolve_role",
    "resolve_role_file",
    "resolve_runbook",
]

RUNBOOK_MAX_CANDIDATES: Final[int] = 10
_NAMESPACE_SEPARATOR: Final[str] = "/"
_DOMAIN_SEPARATOR: Final[str] = ":"
_CREATE_HINT: Final[str] = (
    "To start the runbook of a project named in the conversation, repeat with create_runbook=true"
)
_CREATE_HINT_DOMAINS: Final[str] = (
    "To start the runbook of a project named in the conversation, repeat with "
    "create_runbook=true and domain set to one of the domains"
)


class RunbookRoutingError(ValueError):
    """A capture whose destination cannot be decided without a guess."""


class RunbookNotFoundError(RunbookRoutingError):
    """The subject names no runbook in the searched domain; another domain may hold it."""


@final
@dataclass(frozen=True, slots=True)
class RunbookLocation:
    """One runbook folder, existing or to be created from its template."""

    template: RunbookTemplate
    directory: str
    slug: str
    exists: bool
    domain: str = RUNBOOK_DEFAULT_DOMAIN


@final
@dataclass(frozen=True, slots=True)
class RunbookFile:
    """The file that plays a role in a runbook, existing or to be created."""

    role: str
    rel_path: str
    exists: bool


@final
@dataclass(frozen=True, slots=True)
class DomainScope:
    """One domain as the routing sees it: its rules and the folders the caller listed.

    ``vault_folder`` is the domain root, vault-relative; ``children`` are the names
    of the folders directly inside it.
    """

    spec: RunbookDomainSpec
    vault_folder: str
    children: Sequence[str]
    fold_case: bool


def _candidates(values: Sequence[str]) -> str:
    shown = list(values[:RUNBOOK_MAX_CANDIDATES])
    omitted = len(values) - len(shown)
    suffix = f" (and {omitted} more)" if omitted else ""
    return (", ".join(shown) or "none") + suffix


def _fold(value: str, *, fold_case: bool) -> str:
    return value.casefold() if fold_case else value


def _join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def _spec(runbooks: RunbooksConfig | RunbookDomainSpec) -> RunbookDomainSpec:
    return runbooks.implicit_domain() if isinstance(runbooks, RunbooksConfig) else runbooks


def _location(
    spec: RunbookDomainSpec, folder: str, name: str, slug: str, *, exists: bool
) -> RunbookLocation:
    return RunbookLocation(
        template=spec.template_for(slug),
        directory=_join(folder, name),
        slug=slug,
        exists=exists,
        domain=spec.name,
    )


def _not_member(spec: RunbookDomainSpec, reference: str) -> RunbookRoutingError:
    return RunbookRoutingError(
        f"{reference!r} is not a member of the runbook domain {spec.name!r}: add the name "
        f"to the members of the domain {spec.name!r} in .datacron/VAULT.yaml first"
    )


def _new_location(
    spec: RunbookDomainSpec,
    folder: str,
    slug: str,
    *,
    create: bool,
    reference: str,
    hint: str,
) -> RunbookLocation:
    if not create:
        raise RunbookNotFoundError(f"subject {reference!r} has no runbook yet. {hint}")
    if spec.members is not None:
        member = spec.directory_slug(slug, fold_case=True)
        if member is None:
            raise _not_member(spec, reference)
        return _location(spec, folder, member, member, exists=False)
    if not RUNBOOK_SLUG_PATTERN.match(slug):
        raise RunbookRoutingError(
            f"subject {reference!r} does not give a usable runbook name ({slug!r}); use "
            f"lowercase letters, digits and hyphens ({RUNBOOK_SLUG_PATTERN.pattern})"
        )
    return _location(spec, folder, spec.directory_name(slug), slug, exists=False)


def resolve_runbook(
    subject: str,
    runbooks: RunbooksConfig | RunbookDomainSpec,
    organization: OrganizationConfig | None,
    *,
    vault_folder: str,
    children: Sequence[str],
    fold_case: bool,
    create: bool = False,
    hint: str = _CREATE_HINT,
) -> RunbookLocation:
    """Return the runbook ``subject`` names, or refuse with the candidates.

    ``subject`` is a project name, a registered subject (tag, last segment or
    alias), or a runbook folder path inside the runbook vault. ``vault_folder`` is
    the runbook vault, vault-relative (the domain root when ``runbooks`` is one
    domain); ``children`` are the names of its folders.

    A runbook that does not exist yet is returned with ``exists=False`` only when
    ``create`` is true: the name of a new runbook comes from the project named in
    the conversation, and asking for it explicitly is what keeps a typo from
    starting one. In a domain that lists its members, only a listed name can start.
    """
    spec = _spec(runbooks)
    reference = subject.strip() if isinstance(subject, str) else ""
    if not reference:
        raise RunbookRoutingError("subject must not be empty")
    known = [
        (name, slug)
        for name in children
        if (slug := spec.directory_slug(name, fold_case=fold_case)) is not None
    ]
    tags = matching_subject_tags(reference, organization)
    path = reference.replace("\\", _NAMESPACE_SEPARATOR).strip(_NAMESPACE_SEPARATOR)
    if _NAMESPACE_SEPARATOR in path and not tags:
        return _by_path(
            path, spec, vault_folder, known, fold_case=fold_case, create=create, hint=hint
        )
    if len(tags) > 1:
        raise RunbookRoutingError(
            f"subject {reference!r} is ambiguous; it matches the subjects {_candidates(tags)}"
        )
    slugs = [reference]
    if tags:
        registered = next(
            item
            for item in (organization.tags.subjects if organization and organization.tags else ())
            if item.tag == tags[0]
        )
        slugs = [tags[0].rsplit(_NAMESPACE_SEPARATOR, 1)[-1], *registered.aliases]
    wanted = {slug.casefold() for slug in slugs}
    matches = [(name, slug) for name, slug in known if slug.casefold() in wanted]
    if len(matches) > 1:
        raise RunbookRoutingError(
            f"subject {reference!r} matches several runbooks: "
            f"{_candidates([_join(vault_folder, name) for name, _ in matches])}. "
            "Repeat with the runbook folder path"
        )
    if matches:
        name, slug = matches[0]
        return _location(spec, vault_folder, name, slug, exists=True)
    if not create:
        raise RunbookNotFoundError(
            f"subject {reference!r} names no existing runbook; runbooks: "
            f"{_candidates([_join(vault_folder, name) for name, _ in known])}. {hint}"
        )
    return _new_location(
        spec, vault_folder, slugs[0].casefold(), create=create, reference=reference, hint=hint
    )


def _by_path(
    path: str,
    spec: RunbookDomainSpec,
    vault_folder: str,
    known: list[tuple[str, str]],
    *,
    fold_case: bool,
    create: bool,
    hint: str,
) -> RunbookLocation:
    prefix = f"{vault_folder}{_NAMESPACE_SEPARATOR}" if vault_folder else ""
    inside = _fold(path, fold_case=fold_case).startswith(_fold(prefix, fold_case=fold_case))
    name = path[len(prefix) :] if inside else ""
    if not inside or not name or _NAMESPACE_SEPARATOR in name:
        raise RunbookNotFoundError(
            f"subject {path!r} is not a runbook folder of the runbook vault "
            f"({vault_folder or 'the vault root'})"
        )
    for known_name, known_slug in known:
        if _fold(known_name, fold_case=fold_case) == _fold(name, fold_case=fold_case):
            return _location(spec, vault_folder, known_name, known_slug, exists=True)
    slug = spec.directory_slug(name, fold_case=fold_case)
    if slug is None:
        if spec.members is not None:
            raise _not_member(spec, path)
        raise RunbookNotFoundError(
            f"subject {path!r} is not named like a runbook ({spec.directory_naming!r})"
        )
    if not create:
        raise RunbookNotFoundError(f"runbook {path!r} does not exist yet. {hint}")
    if spec.members is None and not RUNBOOK_SLUG_PATTERN.match(slug):
        raise RunbookRoutingError(
            f"subject {path!r} does not give a usable runbook name ({slug!r}); use "
            f"lowercase letters, digits and hyphens ({RUNBOOK_SLUG_PATTERN.pattern})"
        )
    return _location(spec, vault_folder, name if spec.members is None else slug, slug, exists=False)


def _domain_names(domains: Mapping[str, DomainScope]) -> str:
    return _candidates(sorted(domains))


def resolve_across_domains(
    subject: str,
    domains: Mapping[str, DomainScope],
    organization: OrganizationConfig | None,
    *,
    domain: str | None = None,
    create: bool = False,
) -> RunbookLocation:
    """Return the runbook ``subject`` names across ``domains``, or refuse with candidates.

    With ``domain`` only that domain is searched (an unknown name is refused, listing
    the domains). Without it every domain is searched: one match is used, matches in
    several domains are refused as ``domain:folder`` candidates. A new runbook is
    started only inside a named domain when there are several: the domain is never
    defaulted or inferred, because domains must never mix. A single domain is the
    default of a vault that declares one, or none.
    """
    if domain is not None:
        scope = domains.get(domain)
        if scope is None:
            raise RunbookRoutingError(
                f"unknown runbook domain {domain!r}; domains: {_domain_names(domains)}"
            )
        return _resolve_in(subject, scope, organization, create=create, hint=_CREATE_HINT)
    if len(domains) == 1:
        only = next(iter(domains.values()))
        return _resolve_in(subject, only, organization, create=create, hint=_CREATE_HINT)
    found: list[RunbookLocation] = []
    for scope in domains.values():
        try:
            found.append(
                _resolve_in(subject, scope, organization, create=False, hint=_CREATE_HINT_DOMAINS)
            )
        except RunbookNotFoundError:
            continue
    if len(found) > 1:
        candidates = [f"{item.domain}{_DOMAIN_SEPARATOR}{item.directory}" for item in found]
        raise RunbookRoutingError(
            f"subject {subject!r} matches runbooks in several domains: "
            f"{_candidates(candidates)}. Repeat with domain"
        )
    if found:
        return found[0]
    if create:
        raise RunbookRoutingError(
            f"subject {subject!r} names no existing runbook and the vault has several domains; "
            f"repeat with create_runbook=true and domain set to one of: {_domain_names(domains)}"
        )
    listing = [
        f"{scope.spec.name}{_DOMAIN_SEPARATOR}{_join(scope.vault_folder, name)}"
        for scope in domains.values()
        for name in scope.children
        if scope.spec.directory_slug(name, fold_case=scope.fold_case) is not None
    ]
    raise RunbookNotFoundError(
        f"subject {subject!r} names no existing runbook; runbooks: {_candidates(listing)}. "
        f"{_CREATE_HINT_DOMAINS}"
    )


def _resolve_in(
    subject: str,
    scope: DomainScope,
    organization: OrganizationConfig | None,
    *,
    create: bool,
    hint: str,
) -> RunbookLocation:
    return resolve_runbook(
        subject,
        scope.spec,
        organization,
        vault_folder=scope.vault_folder,
        children=scope.children,
        fold_case=scope.fold_case,
        create=create,
        hint=hint,
    )


def resolve_role(kind: str, target_role: str | None, template: RunbookTemplate) -> str:
    """Return the role a capture of ``kind`` goes to, explicit role first."""
    declared = sorted(template.roles)
    if target_role is not None and target_role.strip():
        role = target_role.strip()
        if role not in template.roles:
            raise RunbookRoutingError(
                f"role {role!r} is not declared by the template; roles: {_candidates(declared)}"
            )
        return role
    routed = template.routing.get(kind)
    if routed is None:
        raise RunbookRoutingError(
            f"the template routes no role for kind {kind!r}; repeat with target_role, one of "
            f"{_candidates(declared)}"
        )
    return routed


def resolve_role_file(location: RunbookLocation, role: str, stems: Sequence[str]) -> RunbookFile:
    """Return the file of ``role``: the one existing stem its pattern matches, or a new one.

    ``stems`` are the Markdown file stems at the top of the runbook folder.
    """
    declared = location.template.roles[role]
    matching = sorted(stem for stem in stems if declared.matches(stem))
    if len(matching) > 1:
        raise RunbookRoutingError(
            f"several files of {location.directory} play the role {role!r}: "
            f"{_candidates(matching)}. Repeat with target_role naming a role whose pattern "
            "matches one file"
        )
    # The template guarantees a role's own stem matches its pattern, so a file
    # already named like the stem was found above: no match means no file.
    stem = matching[0] if matching else declared.stem
    return RunbookFile(
        role=role,
        rel_path=f"{location.directory}/{stem}{RUNBOOK_MARKDOWN_SUFFIX}",
        exists=bool(matching),
    )


def quickref_rel_path(location: RunbookLocation, service: str) -> str:
    """Return the quickref sheet of ``service``, or refuse when the template has none."""
    quickref = location.template.quickref
    if quickref is None:
        raise RunbookRoutingError(f"the template of {location.directory} declares no quickref")
    name = service.strip().casefold() if isinstance(service, str) else ""
    if not RUNBOOK_SLUG_PATTERN.match(name):
        raise RunbookRoutingError(
            "quickref service must be a lowercase name "
            f"({RUNBOOK_SLUG_PATTERN.pattern}); got {service!r}"
        )
    stem = quickref.naming.replace(f"{{{RUNBOOK_NAMING_SERVICE}}}", name)
    return f"{location.directory}/{quickref.folder}/{stem}{RUNBOOK_MARKDOWN_SUFFIX}"
