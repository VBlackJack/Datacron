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
"""Query-time term and phrase expansion for curated bilingual and domain vocabulary."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

__all__ = [
    "DEFAULT_QUERY_EXPANSION",
    "CompiledTermExpansion",
    "compile_term_map",
    "default_query_expansion",
    "expand_terms",
    "normalize_term_map",
    "query_expansion_seed",
]

_TOKEN_EXTRACT_RE: Final[re.Pattern[str]] = re.compile(r"[^\W_]+", re.UNICODE)

# Token and phrase expansion: entries are indexed both by exact string and by
# extracted alphanumeric token sequence so multi-word and hyphenated phrases such
# as "service level objective" or "pare-feu" match FTS5 queries seamlessly.
DEFAULT_QUERY_EXPANSION: Final[dict[str, tuple[str, ...]]] = {
    "supervision": ("monitoring",),
    "sauvegarde": ("backup",),
    "restauration": ("restore",),
    "chiffrement": ("encryption",),
    "chiffré": ("encrypted",),
    "durcissement": ("hardening",),
    "journalisation": ("logging",),
    "pare-feu": ("firewall",),
    "ordonnancement": ("scheduling",),
    "glossaire": ("glossary",),
    "disponibilité": ("availability",),
    "sécurité": ("security",),
    "validité": ("validity",),
    "certificat": ("certificate",),
}


def default_query_expansion() -> dict[str, list[str]]:
    """Return the default expansion map, normalized and bidirectional."""
    return normalize_term_map(DEFAULT_QUERY_EXPANSION)


def query_expansion_seed() -> dict[str, list[str]]:
    """Return the human-authored default map for new vault config files."""
    return {term: list(equivalents) for term, equivalents in DEFAULT_QUERY_EXPANSION.items()}


def normalize_term_map(term_map: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    """Normalize and close a one-way term map into a bidirectional lookup."""
    normalized: dict[str, list[str]] = {}
    for raw_term, raw_equivalents in term_map.items():
        term = _normalize_term(raw_term)
        if not term:
            continue
        for raw_equivalent in raw_equivalents:
            equivalent = _normalize_term(raw_equivalent)
            if not equivalent:
                continue
            _append_equivalent(normalized, term, equivalent)
            _append_equivalent(normalized, equivalent, term)
    return normalized


@dataclass(frozen=True, slots=True)
class CompiledTermExpansion:
    """Pre-normalized and phrase-indexed query expansion table."""

    normalized_map: dict[str, list[str]]
    phrase_lookup: dict[tuple[str, ...], list[str]]
    max_span: int


def _fold_diacritics(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.strip())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def _phrase_tokens(text: str) -> tuple[str, ...]:
    return tuple(_TOKEN_EXTRACT_RE.findall(_fold_diacritics(text)))


def _build_phrase_lookup(
    normalized: Mapping[str, Sequence[str]],
) -> dict[tuple[str, ...], list[str]]:
    phrase_lookup: dict[tuple[str, ...], list[str]] = {}
    for key, equivalents in normalized.items():
        folded_key = _fold_diacritics(key)
        token_seq = _phrase_tokens(key)
        candidates: list[tuple[str, ...]] = [(folded_key,)] if folded_key else []
        if token_seq and token_seq != (folded_key,):
            candidates.append(token_seq)
        for candidate in candidates:
            bucket = phrase_lookup.setdefault(candidate, [])
            for eq in equivalents:
                if eq not in bucket:
                    bucket.append(eq)
    return phrase_lookup


def compile_term_map(term_map: Mapping[str, Sequence[str]]) -> CompiledTermExpansion:
    """Pre-compile a raw or normalized term map for repeated query expansions."""
    lookup = normalize_term_map(term_map)
    phrase_lookup = _build_phrase_lookup(lookup)
    max_span = max((len(key) for key in phrase_lookup), default=1)
    return CompiledTermExpansion(
        normalized_map=lookup,
        phrase_lookup=phrase_lookup,
        max_span=max_span,
    )


def _match_phrase_span(
    normalized_terms: Sequence[str],
    index: int,
    max_span: int,
    phrase_lookup: Mapping[tuple[str, ...], Sequence[str]],
) -> tuple[int, Sequence[str]] | None:
    limit = min(max_span, len(normalized_terms) - index)
    for span in range(limit, 0, -1):
        candidate = tuple(normalized_terms[index : index + span])
        equivalents = phrase_lookup.get(candidate)
        if equivalents is not None:
            return span, equivalents
    sub_tokens = _phrase_tokens(normalized_terms[index])
    if len(sub_tokens) > 1:
        equivalents = phrase_lookup.get(sub_tokens)
        if equivalents is not None:
            return 1, equivalents
    return None


def expand_terms(
    terms: Sequence[str],
    term_map: Mapping[str, Sequence[str]] | CompiledTermExpansion,
) -> list[list[str]]:
    """Expand single tokens and multi-word phrases into ``[term_or_phrase, *equivalents]``.

    Lookup is case-insensitive, diacritic-insensitive, and token-aware so hyphenated
    entries and multi-word equivalents (e.g. ``pare-feu`` or ``service level objective``)
    expand both forward and in reverse. The matched token or joined phrase keeps
    its original spelling first in its group.
    """
    cleaned_terms = [str(raw_term).strip() for raw_term in terms if str(raw_term).strip()]
    if not cleaned_terms:
        return []
    compiled = (
        term_map if isinstance(term_map, CompiledTermExpansion) else compile_term_map(term_map)
    )
    phrase_lookup = compiled.phrase_lookup
    max_span = compiled.max_span
    folded_terms = [_fold_diacritics(item) for item in cleaned_terms]

    groups: list[list[str]] = []
    index = 0
    while index < len(cleaned_terms):
        matched = _match_phrase_span(folded_terms, index, max_span, phrase_lookup)
        if matched is None:
            groups.append([cleaned_terms[index]])
            index += 1
            continue
        span, equivalents = matched
        head = " ".join(cleaned_terms[index : index + span])
        seen = {_fold_diacritics(head)}
        group = [head]
        for equivalent in equivalents:
            eq_key = _fold_diacritics(equivalent)
            if eq_key in seen:
                continue
            group.append(equivalent)
            seen.add(eq_key)
        groups.append(group)
        index += span
    return groups


def _normalize_term(term: object) -> str:
    return str(term).strip().lower()


def _append_equivalent(term_map: dict[str, list[str]], term: str, equivalent: str) -> None:
    if term == equivalent:
        return
    equivalents = term_map.setdefault(term, [])
    if equivalent not in equivalents:
        equivalents.append(equivalent)
