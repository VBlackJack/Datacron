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
"""Thin wrapper around ``python-frontmatter`` for the Datacron core.

The vault reader uses :func:`parse` to split a Markdown file into its YAML
header (as a ``dict``) and body. Tag handling is centralized in
:func:`extract_tags` so the vault reader and any future indexer share the
same normalization rules.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, Final, TypeVar

import frontmatter
import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

__all__ = [
    "FRONTMATTER_BOUNDARY_PATTERN",
    "FrontmatterError",
    "assert_finite_yaml_values",
    "assert_unique_yaml_mapping_keys",
    "build_tiered_alias_index",
    "coerce_string_list",
    "extract_tags",
    "has_ambiguous_leading_delimiter_block",
    "is_frontmatter_fence_line",
    "matches_frontmatter_filter",
    "normalize_tag_filter",
    "parse",
    "parse_preserving_bom",
    "parse_preserving_bom_and_body_eols",
    "resolve_note_title",
    "serialize",
    "serialize_preserving_bom",
    "strict_frontmatter_block",
]

_ItemT = TypeVar("_ItemT")
_IdentityT = TypeVar("_IdentityT")

_BOM: Final[str] = "\ufeff"

_AMBIGUOUS_BLOCK: Final[int] = -1

_NON_STRING_KEY_MESSAGE: Final[str] = "frontmatter mapping keys must be strings"

_FENCED_CODE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?ms)^[ \t]*(?P<fence>`{3,}|~{3,})[^\n]*\n.*?^[ \t]*(?P=fence)[ \t]*(?=\n|$)"
)
_INLINE_CODE_PATTERN: Final[re.Pattern[str]] = re.compile(r"`[^`\n]*`")
_INLINE_TAG_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?<!\S)#([A-Za-z_][A-Za-z0-9_\-/]*)")
_HEX_COLOR_TAG_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?i)^(?:[0-9a-f]{3}|[0-9a-f]{6})$")
_FRONTMATTER_KEY_ORDER: Final[tuple[str, ...]] = (
    "id",
    "title",
    "created",
    "updated",
    "valid_from",
    "invalid_at",
    "invalidated_by",
    "origin",
    "confidence",
    "last_verified",
    "supersedes",
    "rejected",
    "tags",
)


class FrontmatterError(Exception):
    """Raised when a note's YAML frontmatter cannot be parsed."""


def parse(raw: str, *, strict_keys: bool = False) -> tuple[dict[str, Any], str]:
    """Split ``raw`` into a YAML frontmatter mapping and body.

    Returns a tuple ``(metadata, body)``. If the file has no frontmatter
    delimiters the metadata dict is empty and the body is the original text,
    byte for byte.

    When frontmatter IS present the body is **not** byte-exact: the underlying
    parser strips surrounding whitespace, so the blank line after the closing
    delimiter and the trailing newline are both dropped, and CRLF is normalized
    to LF. Callers that must round-trip a note without rewriting bytes they did
    not intend to touch use ``parse_preserving_bom_and_body_eols`` instead.

    A leading UTF-8 BOM is tolerated. ``str.lstrip`` does not treat U+FEFF as
    whitespace and the YAML parser does not skip it either, so without this a
    note saved by a BOM-emitting editor parsed as having no frontmatter at all:
    no title, no tags, and no frontmatter ``id``. The BOM belongs to the file
    rather than to the note, so it is dropped from the body when frontmatter is
    present; the no-frontmatter branch still returns ``raw`` untouched, keeping
    that body byte-exact.

    A top-level key that YAML reads as anything but a string is left out of the
    returned mapping, and the other keys are kept. With ``strict_keys`` such a key
    raises :class:`FrontmatterError` instead, for a caller that rewrites the note.
    """
    parseable = raw[1:] if raw.startswith(_BOM) else raw
    if not parseable.lstrip().startswith("---"):
        return {}, raw
    metadata: dict[str, Any]
    try:
        post = frontmatter.loads(parseable)
    except (yaml.YAMLError, ValueError) as exc:
        # PyYAML builds dates itself and lets the constructor's ValueError out
        # for an impossible one such as ``2024-02-30``. It is malformed
        # frontmatter like any other, and must degrade the same way.
        raise FrontmatterError(str(exc)) from exc
    except TypeError as exc:
        # ``python-frontmatter`` passes the loaded mapping on as keyword
        # arguments, so a top-level key that YAML reads as anything but a string
        # (``2026:``, a date, ``true``, ``null``, ``1.5``) raises TypeError. It
        # escaped every caller, and one such note failed search and listing for
        # the whole vault.
        if strict_keys:
            # A rewrite would serialize the mapping back without those keys, so a
            # caller that writes the note refuses it instead of losing data.
            raise FrontmatterError(f"{_NON_STRING_KEY_MESSAGE}: {exc}") from exc
        # A reader keeps every string key. Degrading to empty metadata dropped
        # the note's frontmatter id as well, and the reader then derived and
        # stored a second identity that the writer, which finds the id by its
        # own pattern, never agreed with.
        loaded, content = frontmatter.parse(parseable)
        metadata = {key: value for key, value in loaded.items() if isinstance(key, str)}
        _normalize_lifecycle_scalars(metadata)
        return metadata, content
    metadata = dict(post.metadata)
    _normalize_lifecycle_scalars(metadata)
    return metadata, post.content


def _normalize_lifecycle_scalars(metadata: dict[str, Any]) -> None:
    """Represent YAML date objects for lifecycle fields as ISO strings."""
    for key in ("valid_from", "invalid_at"):
        value = metadata.get(key)
        if isinstance(value, date):
            metadata[key] = value.isoformat()


def serialize(metadata: Mapping[str, Any], body: str) -> str:
    """Return Markdown text with deterministic YAML frontmatter."""
    ordered: dict[str, Any] = {}
    for key in _FRONTMATTER_KEY_ORDER:
        if key in metadata:
            ordered[key] = metadata[key]
    for key in sorted(key for key in metadata if key not in ordered):
        ordered[key] = metadata[key]

    dumped = yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n{body}"


def coerce_string_list(
    value: object,
    *,
    split_delimited: bool = True,
    keep_empty_scalar: bool = False,
) -> list[str]:
    """Coerce a scalar or collection to stripped strings.

    Comma and semicolon splitting can be disabled for consumers whose stored
    scalar format is intentionally opaque. ``keep_empty_scalar`` preserves the
    legacy distinction between an empty scalar and an empty collection.
    """
    if value is None:
        return []
    if isinstance(value, str):
        if split_delimited:
            parts = [part.strip() for part in value.replace(";", ",").split(",")]
            return [part for part in parts if part]
        stripped = value.strip()
        return [stripped] if stripped or keep_empty_scalar else []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    stripped = str(value).strip()
    return [stripped] if stripped or keep_empty_scalar else []


def frontmatter_filter_pairs(metadata: Mapping[str, object]) -> list[tuple[str, str]]:
    """Flatten top-level frontmatter into the casefolded key/value pairs a filter can match.

    Scalar values contribute their string representation; list values contribute one pair
    per element. The rule is the one :func:`matches_frontmatter_filter` applies, so an
    index built from these pairs answers a filter exactly like the in-memory comparison.
    """
    pairs: list[tuple[str, str]] = []
    for key, value in metadata.items():
        normalized_key = str(key).casefold()
        if not normalized_key:
            continue
        candidates = value if isinstance(value, list) else [value]
        pairs.extend((normalized_key, str(candidate).casefold()) for candidate in candidates)
    return pairs


def matches_frontmatter_filter(
    metadata: Mapping[str, object],
    filters: Mapping[str, str] | None,
) -> bool:
    """Return whether top-level frontmatter matches every requested key/value pair.

    Keys and values are compared case-insensitively. Scalar values use their
    string representation; list values match when any element does.
    """
    if not filters:
        return True

    for raw_key, expected in filters.items():
        normalized_key = raw_key.casefold()
        if not normalized_key:
            return False
        actual_values = [
            value for key, value in metadata.items() if str(key).casefold() == normalized_key
        ]
        if not actual_values:
            return False
        normalized_expected = expected.casefold()
        if not any(
            str(candidate).casefold() == normalized_expected
            for value in actual_values
            for candidate in (value if isinstance(value, list) else [value])
        ):
            return False
    return True


# A frontmatter block opens and closes on a line of three or more hyphens.
FRONTMATTER_BOUNDARY_PATTERN: Final[re.Pattern[str]] = re.compile(r"-{3,}[ \t]*(?:\r\n|[\r\n])?")


def parse_preserving_bom(raw: str) -> tuple[dict[str, Any], str, bool]:
    """Parse ``raw`` and report whether it started with a byte order mark."""
    has_bom = raw.startswith("\ufeff")
    parseable = raw[1:] if has_bom else raw
    # Every caller rewrites the note from this mapping: a key it cannot carry back
    # must refuse the rewrite rather than vanish from the file.
    metadata, body = parse(parseable, strict_keys=True)
    return metadata, body, has_bom


def parse_preserving_bom_and_body_eols(raw: str) -> tuple[dict[str, Any], str, bool]:
    """Parse frontmatter while keeping the body's exact bytes and line endings.

    The plain parser normalizes line endings and strips surrounding whitespace, which
    is fine for reading and wrong for an exact rewrite. When a frontmatter block is
    present, the body returned here is the raw text after its closing boundary.

    A note that opens with ``---`` and never closes it has no frontmatter: its
    whole text is the body, unchanged. The stripped text of the plain parser was
    returned there, so every section edit dropped the note's leading and
    trailing whitespace and its final newline.
    """
    metadata, parsed_body, has_bom = parse_preserving_bom(raw)
    parseable = raw[1:] if has_bom else raw
    lines = parseable.splitlines(keepends=True)
    closing = _frontmatter_block_end(lines)
    if closing is None:
        return metadata, parsed_body if metadata else parseable, has_bom
    if closing < 0:
        return metadata, parseable, has_bom
    return metadata, "".join(lines[closing + 1 :]), has_bom


def has_ambiguous_leading_delimiter_block(raw: str) -> bool:
    """Return whether ``raw`` opens with a ``---`` block that is not a mapping.

    ``python-frontmatter`` reports empty metadata both for a block it parsed to a
    mapping and for one whose YAML is a list, a scalar, or a stray thematic
    break. Only the first may have its block cut off the body; for the second
    there is no way to tell a note's frontmatter from its content, so a mutation
    tool has to refuse rather than guess and write back the wrong span.

    A block whose delimiter lines end in anything but ``\\n`` is ambiguous too.
    ``python-frontmatter`` only recognises a delimiter followed by ``\\n``, while
    the span finder here splits on every line break Python knows, a bare ``\\r``
    included. On a note saved with classic Mac line endings the first saw no
    frontmatter and the second cut the block off the body, so the next edit
    wrote the note back without its id, title and tags.
    """
    parseable = raw[1:] if raw.startswith(_BOM) else raw
    lines = parseable.splitlines(keepends=True)
    closing = _frontmatter_block_end(lines)
    if closing == _AMBIGUOUS_BLOCK:
        return True
    if closing is None:
        return False
    opening = next(index for index, line in enumerate(lines) if line.strip())
    return any(
        not lines[index].endswith("\n") for index in (opening, closing) if index < len(lines) - 1
    )


def _frontmatter_block_end(lines: Sequence[str]) -> int | None:
    """Return the index of the closing delimiter of a leading frontmatter block.

    ``None`` means the text carries no delimited leading block at all, and
    :data:`_AMBIGUOUS_BLOCK` means it carries one whose YAML is not a mapping.
    """
    opening = next((index for index, line in enumerate(lines) if line.strip()), None)
    if opening is None or FRONTMATTER_BOUNDARY_PATTERN.fullmatch(lines[opening]) is None:
        return None
    closing = next(
        (
            index
            for index, line in enumerate(lines[opening + 1 :], start=opening + 1)
            if FRONTMATTER_BOUNDARY_PATTERN.fullmatch(line) is not None
        ),
        None,
    )
    if closing is None:
        return None
    try:
        loaded = yaml.safe_load("".join(lines[opening + 1 : closing]))
    except (yaml.YAMLError, ValueError):
        # The constructor's plain ValueError for an impossible date such as
        # ``2024-02-30`` means the block cannot be loaded, exactly as a syntax
        # error does, and this check answers rather than raises.
        return _AMBIGUOUS_BLOCK
    if loaded is None or isinstance(loaded, dict):
        return closing
    return _AMBIGUOUS_BLOCK


def serialize_preserving_bom(
    metadata: dict[str, Any],
    body: str,
    *,
    has_bom: bool,
) -> str:
    """Serialize ``metadata`` and ``body``, restoring the byte order mark if there was one."""
    prefix = "\ufeff" if has_bom else ""
    return f"{prefix}{serialize(metadata, body)}"


def resolve_note_title(
    metadata: Mapping[str, object],
    body: str,
    path: Path,
    *,
    h1_pattern: re.Pattern[str],
    empty_h1_falls_back: bool = False,
) -> str:
    """Resolve a note title from frontmatter, first H1, then filename stem."""
    title = metadata.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    heading = h1_pattern.search(body)
    if heading:
        resolved = heading.group(1).strip()
        if resolved or not empty_h1_falls_back:
            return resolved
    return path.stem


def build_tiered_alias_index(
    items: Sequence[_ItemT],
    *,
    identity: Callable[[_ItemT], _IdentityT],
    title: Callable[[_ItemT], Iterable[str]],
    stem: Callable[[_ItemT], Iterable[str]],
    aliases: Callable[[_ItemT], Iterable[str]],
    normalize: Callable[[str], str],
) -> dict[str, _IdentityT | None]:
    """Build a pure title-to-stem-to-alias index with tiered precedence."""
    index: dict[str, _IdentityT | None] = {}
    tiers: tuple[Callable[[_ItemT], Iterable[str]], ...] = (title, stem, aliases)
    for extract in tiers:
        tier: dict[str, _IdentityT | None] = {}
        for item in items:
            item_identity = identity(item)
            for raw in extract(item):
                key = normalize(raw)
                if not key or key in index:
                    continue
                if key in tier and tier[key] != item_identity:
                    tier[key] = None
                else:
                    tier[key] = item_identity
        index.update(tier)
    return index


def _strip_code_spans(body: str) -> str:
    """Blank Markdown code regions before heuristic inline-tag scanning.

    This preserves line breaks and character positions enough for the
    whitespace lookbehind in ``_INLINE_TAG_PATTERN`` while avoiding a full
    Markdown parser.
    """
    without_fences = _FENCED_CODE_PATTERN.sub(_blank_match, body)
    return _INLINE_CODE_PATTERN.sub(_blank_match, without_fences)


def _blank_match(match: re.Match[str]) -> str:
    return "".join("\n" if char == "\n" else " " for char in match.group(0))


def normalize_tag_filter(tags: Iterable[str] | None) -> list[str]:
    """Return the sorted, lowercased tags a filter requires, without a leading ``#``.

    Four callers normalized a tag filter each on their own, and none stripped the
    ``#`` a caller naturally copies from a note: ``tags=["#kafka"]`` matched no note
    at all and returned a clean empty result.
    """
    cleaned = (tag.strip().lstrip("#").strip().lower() for tag in (tags or ()))
    return sorted({tag for tag in cleaned if tag})


def extract_tags(metadata: dict[str, Any], body: str) -> list[str]:
    """Return the deduplicated, lowercase tag set for a note.

    Sources, in order:
      1. The ``tags`` frontmatter key (list, comma-separated string, or scalar).
      2. Inline ``#tag`` occurrences in ``body``.

    Tags keep their original ``foo/bar`` slash separators, are lowercased, and
    preserve first-seen order.
    """
    candidates: list[str] = []
    candidates.extend(coerce_string_list(metadata.get("tags"), keep_empty_scalar=True))
    scrubbed_body = _strip_code_spans(body)
    candidates.extend(
        match.group(1)
        for match in _INLINE_TAG_PATTERN.finditer(scrubbed_body)
        # Prose tags exactly shaped like CSS hex colors are dropped; frontmatter
        # tags remain authoritative and are never filtered.
        if not _HEX_COLOR_TAG_PATTERN.fullmatch(match.group(1))
    )

    seen: set[str] = set()
    ordered: list[str] = []
    for tag in candidates:
        normalized = tag.lstrip("#").strip().lower()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        ordered.append(normalized)
    return ordered


def assert_unique_yaml_mapping_keys(text: str) -> None:
    """Reject aliases, non-string keys, and duplicate keys in safe YAML."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    pending: list[Node] = [] if root is None else [root]
    visited: set[int] = set()
    while pending:
        node = pending.pop()
        node_identity = id(node)
        if node_identity in visited:
            raise yaml.YAMLError("YAML aliases are forbidden")
        visited.add(node_identity)
        if isinstance(node, MappingNode):
            seen: set[tuple[str, str]] = set()
            for key_node, value_node in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    raise yaml.YAMLError("YAML merge keys are forbidden")
                if not isinstance(key_node, ScalarNode) or key_node.tag != (
                    "tag:yaml.org,2002:str"
                ):
                    raise yaml.YAMLError("YAML mapping keys must be strings")
                key = (key_node.tag, key_node.value)
                if key in seen:
                    raise yaml.YAMLError(f"found duplicate mapping key {key_node.value!r}")
                seen.add(key)
                pending.extend((key_node, value_node))
        elif isinstance(node, SequenceNode):
            pending.extend(node.value)


def assert_finite_yaml_values(value: object) -> None:
    """Reject non-finite YAML float values recursively."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError("YAML non-finite floats are forbidden")
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


_MIN_FRONTMATTER_FENCE_HYPHENS: Final[int] = 3


def is_frontmatter_fence_line(line: str) -> bool:
    """Return whether ``line`` is a YAML frontmatter delimiter of 3+ hyphens."""
    stripped = line.strip(" \t\r\n")
    return len(stripped) >= _MIN_FRONTMATTER_FENCE_HYPHENS and stripped.strip("-") == ""


def strict_frontmatter_block(text: str) -> str | None:
    """Return frontmatter YAML for duplicate-key validation, when present."""
    parseable = text[1:] if text.startswith(_BOM) else text
    lines = parseable.lstrip().splitlines()
    if not lines or not is_frontmatter_fence_line(lines[0]):
        return None
    for index, line in enumerate(lines[1:], start=1):
        if is_frontmatter_fence_line(line):
            return "\n".join(lines[1:index])
    return None
