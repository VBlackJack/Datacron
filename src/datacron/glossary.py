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
"""Import curated internal acronyms and synonym maps into ``VAULT.yaml``."""

from __future__ import annotations

import csv
import io
import json
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from datacron.config_contract import read_vault_config_snapshot, write_vault_config_cas
from datacron.core.bounded_io import read_at_most
from datacron.core.config import Settings, enforce_system_policy, get_settings
from datacron.core.frontmatter import assert_unique_yaml_mapping_keys
from datacron.core.link_guards import inspect_unlinked_host_path
from datacron.core.paths import sidecar_vault_config, strict_json_loads
from datacron.core.policy import is_surely_within, load_system_policy
from datacron.core.query_expansion import normalize_term_map
from datacron.i18n import DEFAULT_LOCALE, t

__all__ = [
    "GLOSSARY_FORMATS",
    "GlossaryImportError",
    "GlossaryImportResult",
    "import_glossary",
    "parse_glossary_file",
]

GLOSSARY_FORMATS: Final[frozenset[str]] = frozenset({"csv", "yaml", "json"})
_GLOSSARY_MAX_BYTES: Final[int] = 5 * 1024 * 1024
# A first CSV row is a header only when its first cell names the term column AND its
# second cell names the equivalents column. One word set alone dropped a real first entry
# such as "key,..." and kept headers such as "Sigle,Signification" as entries.
_TERM_HEADER_WORDS: Final[frozenset[str]] = frozenset(
    {
        "term",
        "terms",
        "acronym",
        "acronyms",
        "abbreviation",
        "source",
        "key",
        "word",
        "terme",
        "termes",
        "acronyme",
        "acronymes",
        "sigle",
        "sigles",
        "abréviation",
        "abréviations",
        "abreviation",
        "abreviations",
        "mot",
        "clé",
        "cle",
    }
)
_EQUIVALENT_HEADER_WORDS: Final[frozenset[str]] = frozenset(
    {
        "equivalent",
        "equivalents",
        "synonym",
        "synonyms",
        "expansion",
        "expansions",
        "meaning",
        "meanings",
        "definition",
        "definitions",
        "alias",
        "aliases",
        "target",
        "value",
        "values",
        "description",
        "descriptions",
        "full",
        "form",
        "long",
        "name",
        "équivalent",
        "équivalents",
        "synonyme",
        "synonymes",
        "signification",
        "significations",
        "définition",
        "définitions",
        "développement",
        "developpement",
        "valeur",
        "valeurs",
        "cible",
        "libellé",
        "libelle",
        "libellés",
        "nom",
        "complet",
    }
)
_HEADER_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[^\W\d_]+")
_SYNONYM_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[;|]")
_MIN_CSV_COLUMNS: Final[int] = 2


class GlossaryImportError(ValueError):
    """Raised when a glossary input file or target config cannot be imported safely."""


@dataclass(frozen=True, slots=True)
class GlossaryImportResult:
    """Summary of one glossary import run into ``VAULT.yaml`` ``query_expansion``."""

    vault_root: str
    source_path: str
    format: str
    imported_terms: int
    added_terms: int
    updated_terms: int
    total_terms: int
    dry_run: bool
    content_hash: str
    previous_copy: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the result into a JSON-compatible dictionary."""
        payload = asdict(self)
        if self.previous_copy is None:
            del payload["previous_copy"]
        return payload


def _detect_format(path: Path, fmt: str | None, locale: str) -> str:
    if fmt is not None:
        cleaned = fmt.strip().lower()
        if cleaned == "yml":
            cleaned = "yaml"
        if cleaned not in GLOSSARY_FORMATS:
            allowed = ", ".join(sorted(GLOSSARY_FORMATS))
            raise GlossaryImportError(
                t("glossary.unsupported_format", locale=locale, fmt=fmt, allowed=allowed)
            )
        return cleaned
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return "csv"
    if suffix in {".yaml", ".yml"}:
        return "yaml"
    if suffix == ".json":
        return "json"
    raise GlossaryImportError(t("glossary.cannot_infer_format", locale=locale, name=path.name))


def _split_equivalents(raw_value: object, locale: str) -> list[str]:
    if isinstance(raw_value, str):
        return [part.strip().lower() for part in _SYNONYM_SPLIT_RE.split(raw_value) if part.strip()]
    if isinstance(raw_value, (list, tuple)):
        items: list[str] = []
        for entry in raw_value:
            if not isinstance(entry, str):
                raise GlossaryImportError(
                    t("glossary.equiv_element_str", locale=locale, type_name=type(entry).__name__)
                )
            items.extend(_split_equivalents(entry, locale))
        return [item for item in items if item]
    raise GlossaryImportError(
        t("glossary.equiv_type", locale=locale, type_name=type(raw_value).__name__)
    )


def _cell_names_column(cell: str, words: frozenset[str]) -> bool:
    """Return whether a header cell such as "Term (EN)" names a column from ``words``."""
    return any(token in words for token in _HEADER_TOKEN_RE.findall(cell.casefold()))


def _is_csv_header(row: Sequence[str]) -> bool:
    return (
        len(row) >= _MIN_CSV_COLUMNS
        and _cell_names_column(row[0], _TERM_HEADER_WORDS)
        and _cell_names_column(row[1], _EQUIVALENT_HEADER_WORDS)
    )


def _parse_csv_glossary(raw_text: str, locale: str) -> dict[str, list[str]]:
    entries: dict[str, list[str]] = {}
    reader = csv.reader(io.StringIO(raw_text))
    first_data_row = True
    for index, row in enumerate(reader):
        if not row:
            continue
        first = row[0].strip()
        if not first or first.startswith("#"):
            continue
        is_header = first_data_row and _is_csv_header(row)
        first_data_row = False
        if is_header:
            continue
        if len(row) < _MIN_CSV_COLUMNS:
            raise GlossaryImportError(t("glossary.csv_min_cols", locale=locale, row=index + 1))
        term = first.lower()
        equivalents: list[str] = []
        for cell in row[1:]:
            equivalents.extend(_split_equivalents(cell, locale))
        _record_glossary_entry(entries, term, equivalents)
    return entries


def _parse_structured_glossary(decoded: object, locale: str) -> dict[str, list[str]]:
    entries: dict[str, list[str]] = {}
    if isinstance(decoded, Mapping):
        for raw_term, raw_eq in decoded.items():
            if not isinstance(raw_term, str):
                raise GlossaryImportError(
                    t("glossary.key_type", locale=locale, type_name=type(raw_term).__name__)
                )
            term = raw_term.strip().lower()
            if not term:
                continue
            _record_glossary_entry(entries, term, _split_equivalents(raw_eq, locale))
        return entries
    if isinstance(decoded, list):
        for idx, item in enumerate(decoded):
            if not isinstance(item, Mapping):
                raise GlossaryImportError(
                    t("glossary.list_item_object", locale=locale, index=idx + 1)
                )
            raw_term = item.get("term")
            if not isinstance(raw_term, str) or not raw_term.strip():
                raise GlossaryImportError(
                    t("glossary.list_item_term", locale=locale, index=idx + 1)
                )
            term = raw_term.strip().lower()
            raw_eq = item.get("equivalents")
            if raw_eq is None:
                raise GlossaryImportError(
                    t("glossary.missing_equivalents", locale=locale, term=term)
                )
            _record_glossary_entry(entries, term, _split_equivalents(raw_eq, locale))
        return entries
    raise GlossaryImportError(t("glossary.invalid_root", locale=locale))


def _record_glossary_entry(
    target: dict[str, list[str]],
    term: str,
    equivalents: Sequence[str],
) -> None:
    if not term:
        return
    bucket = target.setdefault(term, [])
    for candidate in equivalents:
        cleaned = candidate.strip().lower()
        if not cleaned or cleaned == term:
            continue
        if cleaned not in bucket:
            bucket.append(cleaned)
    if not bucket:
        target.pop(term, None)


def _read_bounded_glossary_text(path: Path, locale: str) -> tuple[Path, str]:
    try:
        safe_path, leaf_stat = inspect_unlinked_host_path(path, allow_missing=False)
    except FileNotFoundError as exc:
        raise GlossaryImportError(t("glossary.not_found", locale=locale, path=path)) from exc
    except (OSError, ValueError) as exc:
        raise GlossaryImportError(
            t("glossary.refused", locale=locale, path=path, detail=exc)
        ) from exc
    if leaf_stat is None or not stat.S_ISREG(leaf_stat.st_mode):
        raise GlossaryImportError(t("glossary.not_regular", locale=locale, path=safe_path))
    if leaf_stat.st_size > _GLOSSARY_MAX_BYTES:
        raise GlossaryImportError(
            t("glossary.exceeds_limit", locale=locale, path=safe_path, limit=_GLOSSARY_MAX_BYTES)
        )
    resolved = safe_path.resolve()
    try:
        with safe_path.open("rb") as fh:
            raw_bytes = read_at_most(fh, _GLOSSARY_MAX_BYTES + 1)
        if len(raw_bytes) > _GLOSSARY_MAX_BYTES:
            raise GlossaryImportError(
                t(
                    "glossary.exceeds_limit",
                    locale=locale,
                    path=safe_path,
                    limit=_GLOSSARY_MAX_BYTES,
                )
            )
        return resolved, raw_bytes.decode("utf-8-sig")
    except GlossaryImportError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise GlossaryImportError(
            t("glossary.cannot_read", locale=locale, path=resolved, detail=exc)
        ) from exc


def parse_glossary_file(
    path: Path, *, fmt: str | None = None, locale: str = DEFAULT_LOCALE
) -> tuple[str, dict[str, list[str]]]:
    """Parse a CSV, YAML, or JSON glossary file into ``term -> [equivalents]``."""
    resolved, raw_text = _read_bounded_glossary_text(path, locale)
    resolved_fmt = _detect_format(resolved, fmt, locale)

    if resolved_fmt == "csv":
        parsed = _parse_csv_glossary(raw_text, locale)
    elif resolved_fmt == "yaml":
        try:
            assert_unique_yaml_mapping_keys(raw_text)
            decoded = yaml.safe_load(raw_text)
        except (yaml.YAMLError, ValueError) as exc:
            raise GlossaryImportError(
                t("glossary.invalid_yaml", locale=locale, path=resolved, detail=exc)
            ) from exc
        parsed = _parse_structured_glossary(decoded, locale)
    else:
        try:
            decoded = strict_json_loads(raw_text)
        except (json.JSONDecodeError, ValueError) as exc:
            raise GlossaryImportError(
                t("glossary.invalid_json", locale=locale, path=resolved, detail=exc)
            ) from exc
        parsed = _parse_structured_glossary(decoded, locale)

    if not parsed:
        raise GlossaryImportError(t("glossary.empty", locale=locale, path=resolved))
    return resolved_fmt, parsed


def _merge_term_maps(
    base: Mapping[str, Sequence[str]],
    incoming: Mapping[str, Sequence[str]],
) -> tuple[dict[str, list[str]], int, int]:
    merged: dict[str, list[str]] = {
        str(term).strip().lower(): [str(item).strip().lower() for item in eq if str(item).strip()]
        for term, eq in base.items()
        if str(term).strip()
    }
    added = 0
    updated = 0
    for term, equivalents in incoming.items():
        if term not in merged:
            added += 1
            merged[term] = list(equivalents)
            continue
        existing = merged[term]
        changed = False
        for eq in equivalents:
            if eq not in existing:
                existing.append(eq)
                changed = True
        if changed:
            updated += 1
    return normalize_term_map(merged), added, updated


def import_glossary(
    vault_root: Path,
    source_path: Path,
    *,
    fmt: str | None = None,
    replace: bool = False,
    dry_run: bool = False,
    settings: Settings | None = None,
    locale: str = DEFAULT_LOCALE,
) -> GlossaryImportResult:
    """Import internal acronyms/synonyms into ``VAULT.yaml`` ``query_expansion`` under CAS."""
    resolved_vault = vault_root.expanduser().resolve()
    active = enforce_system_policy(settings or get_settings())
    if not dry_run and active.read_only:
        raise GlossaryImportError(t("glossary.read_only_blocked", locale=locale))
    if not dry_run:
        _, active_policy = load_system_policy()
        if active_policy is not None and active_policy.allowed_write_roots:
            cfg_path = sidecar_vault_config(resolved_vault, settings=active)
            if not any(
                is_surely_within(cfg_path, root) for root in active_policy.allowed_write_roots
            ):
                raise GlossaryImportError(t("glossary.outside_allowed_write_roots", locale=locale))
    resolved_fmt, incoming = parse_glossary_file(source_path, fmt=fmt, locale=locale)

    snapshot = read_vault_config_snapshot(resolved_vault, settings=active)
    if snapshot.present and not snapshot.valid:
        raise GlossaryImportError(t("glossary.vault_yaml_invalid", locale=locale))

    existing_map_raw = snapshot.values.get("query_expansion")
    existing_map: Mapping[str, Sequence[str]] = (
        existing_map_raw if isinstance(existing_map_raw, Mapping) else {}
    )
    if replace:
        normalized_existing = normalize_term_map(existing_map)
        final_map = normalize_term_map(incoming)
        added = sum(1 for term in final_map if term not in normalized_existing)
        updated = sum(
            1
            for term, eq in final_map.items()
            if term in normalized_existing and normalized_existing[term] != eq
        )
    else:
        final_map, added, updated = _merge_term_maps(existing_map, incoming)

    # A dry run goes through the same writer, size cap included, without writing:
    # it used to pass where the real import would have been refused.
    written = write_vault_config_cas(
        resolved_vault,
        {"query_expansion": final_map},
        settings=active,
        expected_hash=snapshot.content_hash if snapshot.present else None,
        expect_absent=not snapshot.present,
        dry_run=dry_run,
    )
    content_hash = snapshot.content_hash if dry_run else written.content_hash

    return GlossaryImportResult(
        vault_root=str(resolved_vault),
        source_path=str(source_path.expanduser().resolve()),
        format=resolved_fmt,
        imported_terms=len(incoming),
        added_terms=added,
        updated_terms=updated,
        total_terms=len(final_map),
        dry_run=dry_run,
        content_hash=content_hash,
        previous_copy=None if dry_run else written.previous_copy,
    )
