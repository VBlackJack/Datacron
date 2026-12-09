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
"""Pure grouping keys derived from note filename stems.

Two informative measures of a folder that grows without ever breaking a rule
share this vocabulary: a *series* is a run of notes that differ only by a
version or a counter (``epoxy-release-v2-32-0``, ``epoxy-release-2-40-0``), and a
*name cluster* is a run of notes that share a leading name (``media-harvest-*``).

This module performs no I/O and reads no clock. Every key is casefolded, so the
result never depends on the spelling of a filename.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, final

from datacron.core.config import OrganizationConfig
from datacron.organization.rules import strip_iso_date_prefix
from datacron.organization.subject_state import note_subject_tags

__all__ = [
    "ClusterAssignment",
    "RegisteredSubject",
    "cluster_assignments",
    "is_number_token",
    "match_registered_subject",
    "registered_subject",
    "registered_subjects",
    "series_key",
    "stem_tokens",
    "untagged_name_subject",
]

_STEM_SEPARATOR: Final[str] = "-"
_NAMESPACE_SEPARATOR: Final[str] = "/"
# A version or a counter: ``7``, ``v2``, ``1.11.0``. A token that merely contains
# digits (``cc2``, ``3e``, ``0x80070228``, ``pr532``) names something, it does
# not count anything.
_NUMBER_TOKEN: Final[re.Pattern[str]] = re.compile(r"v?[0-9]+(\.[0-9]+)*", re.IGNORECASE)
_FIRST_TOKEN_DEPTH: Final[int] = 1


def stem_tokens(stem: str) -> tuple[str, ...]:
    """Split a stem into casefolded tokens, after a valid ``YYYY-MM-DD-`` prefix."""
    remainder = strip_iso_date_prefix(stem).casefold()
    return tuple(token for token in remainder.split(_STEM_SEPARATOR) if token)


def is_number_token(token: str) -> bool:
    """Return whether a token is a bare version or counter."""
    return _NUMBER_TOKEN.fullmatch(token) is not None


def series_key(stem: str) -> str | None:
    """Return the tokens before the first number token, or ``None`` for no series.

    A stem with no number token, or whose first token is already a number, is in
    no series.
    """
    tokens = stem_tokens(stem)
    for position, token in enumerate(tokens):
        if is_number_token(token):
            if position == 0:
                return None
            return _STEM_SEPARATOR.join(tokens[:position])
    return None


@final
@dataclass(frozen=True, slots=True)
class RegisteredSubject:
    """A registered subject and the names a stem may start with to belong to it."""

    tag: str
    key: str
    names: tuple[tuple[str, ...], ...]


def _leaf(tag: str) -> str:
    return tag.rsplit(_NAMESPACE_SEPARATOR, 1)[-1].casefold()


def _name_tokens(name: str) -> tuple[str, ...]:
    return tuple(token for token in name.split(_STEM_SEPARATOR) if token)


def registered_subject(tag: str, aliases: Sequence[str] = ()) -> RegisteredSubject:
    """Build a registered subject from its tag and aliases.

    The candidate names are the leaf of the tag and the leaf of each alias, each
    split on hyphens. This is deliberately wider than the subject resolver, which
    accepts the leaf of the tag or the whole casefolded alias: a stem is matched
    on a leading run of tokens, so the alias leaf is the useful spelling.
    """
    key = _leaf(tag)
    names = dict.fromkeys(
        tokens
        for tokens in (_name_tokens(key), *(_name_tokens(_leaf(alias)) for alias in aliases))
        if tokens
    )
    return RegisteredSubject(tag=tag, key=key, names=tuple(names))


def registered_subjects(organization: OrganizationConfig | None) -> tuple[RegisteredSubject, ...]:
    """Return the registered subjects of a vault, none without a tag policy."""
    if organization is None or organization.tags is None:
        return ()
    return tuple(
        registered_subject(subject.tag, subject.aliases) for subject in organization.tags.subjects
    )


def match_registered_subject(
    tokens: Sequence[str],
    subjects: Sequence[RegisteredSubject],
) -> RegisteredSubject | None:
    """Return the subject whose longest name is a prefix of ``tokens``.

    The longest name wins. Two different subjects matching at the same longest
    length is an ambiguity, and an ambiguity is no match: picking one would
    attach the note to a subject by guess.
    """
    best_length = 0
    winners: dict[str, RegisteredSubject] = {}
    for subject in subjects:
        for name in subject.names:
            length = len(name)
            if length > len(tokens) or tuple(tokens[:length]) != name:
                continue
            if length > best_length:
                best_length = length
                winners = {subject.tag: subject}
            elif length == best_length:
                winners[subject.tag] = subject
    if len(winners) != 1:
        return None
    return next(iter(winners.values()))


def untagged_name_subject(
    stem: str,
    tags: Iterable[str],
    organization: OrganizationConfig | None,
) -> str | None:
    """Return the registered subject a stem starts with when the note is not tagged with one.

    The answer is advisory: it is ``None`` without a tag policy, when the note
    already carries a registered subject tag or any tag of the subject namespace,
    when the stem has no leading name (empty, or starting with a number), and when
    no single registered subject matches the stem.

    Args:
        stem: The note's file stem.
        tags: The note's effective tags.
        organization: The loaded organization configuration, if any.

    Returns:
        The canonical subject tag the stem starts with, or ``None``.
    """
    if organization is None or organization.tags is None:
        return None
    note_tags = list(tags)
    if note_subject_tags(note_tags, organization):
        return None
    namespace = organization.tags.subject_namespace
    if namespace is not None:
        prefix = namespace.casefold() + _NAMESPACE_SEPARATOR
        if any(tag.casefold().startswith(prefix) for tag in note_tags):
            return None
    tokens = stem_tokens(stem)
    if not tokens or is_number_token(tokens[0]):
        return None
    matched = match_registered_subject(tokens, registered_subjects(organization))
    return None if matched is None else matched.tag


@final
@dataclass(frozen=True, slots=True)
class ClusterAssignment:
    """The cluster one stem belongs to, and the subject tag when it is registered."""

    key: str
    subject: str | None


def _common_prefix_key(members: Sequence[tuple[str, ...]]) -> str:
    """Extend a shared first token one token at a time while every member agrees."""
    depth = _FIRST_TOKEN_DEPTH
    first = members[0]
    while all(len(member) > depth for member in members) and all(
        member[depth] == first[depth] for member in members
    ):
        depth += 1
    return _STEM_SEPARATOR.join(first[:depth])


def cluster_assignments(
    stems: Sequence[str],
    subjects: Sequence[RegisteredSubject] = (),
) -> tuple[ClusterAssignment | None, ...]:
    """Assign each stem of one folder to a name cluster, in the order given.

    A stem whose leading tokens match a registered subject joins that subject's
    cluster. Every other stem joins the cluster of its first token, whose key is
    then extended while all members of that group share the next token. A stem
    with no token, or whose first token is a number (a bare date, a stem whose date prefix
    is invalid), is in no cluster and yields ``None``, as in no series.
    """
    tokenized = [stem_tokens(stem) for stem in stems]
    assignments: list[ClusterAssignment | None] = [None] * len(tokenized)
    free_groups: dict[str, list[int]] = {}
    for index, tokens in enumerate(tokenized):
        if not tokens or is_number_token(tokens[0]):
            continue
        matched = match_registered_subject(tokens, subjects)
        if matched is not None:
            assignments[index] = ClusterAssignment(key=matched.key, subject=matched.tag)
            continue
        free_groups.setdefault(tokens[0], []).append(index)
    for indexes in free_groups.values():
        key = _common_prefix_key([tokenized[index] for index in indexes])
        for index in indexes:
            assignments[index] = ClusterAssignment(key=key, subject=None)
    return tuple(assignments)
