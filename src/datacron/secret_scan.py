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
"""Pure read-only vault secret scanner with JSON and SARIF 2.1.0 reporting."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

import yaml
from pydantic import ValidationError

from datacron import __version__
from datacron.core.bounded_io import read_at_most
from datacron.core.config import Settings, get_settings, load_vault_config
from datacron.core.logger import get_logger
from datacron.core.paths import sidecar_vault_config
from datacron.core.scope import NoteAdmissionPolicy
from datacron.core.security import SecretRedactor
from datacron.core.vault import SKIPPED_FOLDERS, build_configured_reader

_LOGGER = get_logger(__name__)

__all__ = [
    "MAX_SECRET_SCAN_BYTES",
    "SARIF_SCHEMA_URL",
    "SecretFinding",
    "SecretScanReport",
    "default_scan_admission_policy",
    "read_bounded_note_bytes",
    "sarif_uri",
    "scan_note_bytes_for_secrets",
    "scan_vault_secrets",
    "scan_vault_secrets_async",
]

MAX_SECRET_SCAN_BYTES: Final[int] = 10 * 1024 * 1024
SARIF_SCHEMA_URL: Final[str] = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION: Final[str] = "2.1.0"
_SECRET_SARIF_RULE_PREFIX: Final[str] = "datacron/secret/"  # noqa: S105
_SCAN_ERROR_RULE_ID: Final[str] = "datacron/scan-error"


def sarif_uri(rel_path: str) -> str:
    """Normalize and RFC 3986 percent-encode a relative path for SARIF ``uri`` fields."""
    normalized = rel_path.replace("\\", "/").lstrip("/")
    return quote(normalized, safe="/:@!$&'()*+,;=-._~")


@dataclass(frozen=True, slots=True)
class SecretFinding:
    """One redacted secret finding localized to a vault-relative file and line."""

    rel_path: str
    line: int
    rule: str
    snippet: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize the finding into a JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True, slots=True)
class SecretScanReport:
    """Structured outcome of scanning admitted vault notes for exposed secrets."""

    version: str
    vault_root: str
    scanned_notes: int
    finding_count: int
    findings: tuple[SecretFinding, ...]
    scan_errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report into a JSON-compatible dictionary."""
        return {
            "version": self.version,
            "vault_root": self.vault_root,
            "scanned_notes": self.scanned_notes,
            "finding_count": self.finding_count,
            "findings": [item.to_dict() for item in self.findings],
            "error_count": len(self.scan_errors),
            "scan_errors": list(self.scan_errors),
        }

    def to_sarif(self) -> dict[str, Any]:
        """Serialize the findings as a SARIF 2.1.0 log object."""
        rule_ids = sorted({f"{_SECRET_SARIF_RULE_PREFIX}{item.rule}" for item in self.findings})
        rules = [
            {
                "id": rule_id,
                "name": rule_id.removeprefix(_SECRET_SARIF_RULE_PREFIX),
                "shortDescription": {"text": f"Potential secret detected ({rule_id})"},
                "defaultConfiguration": {"level": "error"},
            }
            for rule_id in rule_ids
        ]
        if self.scan_errors:
            rules.append(
                {
                    "id": _SCAN_ERROR_RULE_ID,
                    "name": "scan-error",
                    "shortDescription": {"text": "Note could not be read during scan"},
                    "defaultConfiguration": {"level": "error"},
                }
            )
        results: list[dict[str, Any]] = [
            {
                "ruleId": f"{_SECRET_SARIF_RULE_PREFIX}{item.rule}",
                "level": "error",
                "message": {
                    "text": (f"Potential secret detected by rule '{item.rule}': {item.snippet}")
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {
                                "uri": sarif_uri(item.rel_path),
                                "uriBaseId": "%SRCROOT%",
                            },
                            "region": {"startLine": item.line},
                        }
                    }
                ],
            }
            for item in self.findings
        ]
        for err_path in self.scan_errors:
            results.append(
                {
                    "ruleId": _SCAN_ERROR_RULE_ID,
                    "level": "error",
                    "message": {"text": f"Failed to read note for secret scanning: {err_path}"},
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {
                                    "uri": sarif_uri(err_path),
                                    "uriBaseId": "%SRCROOT%",
                                },
                                "region": {"startLine": 1},
                            }
                        }
                    ],
                }
            )
        return {
            "$schema": SARIF_SCHEMA_URL,
            "version": SARIF_VERSION,
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "Datacron",
                            "version": self.version,
                            "rules": rules,
                        }
                    },
                    "results": results,
                }
            ],
        }


def read_bounded_note_bytes(path: Path, max_bytes: int | None = None) -> bytes | None:
    """Read up to ``max_bytes`` from ``path``, returning ``None`` when oversized."""
    limit = MAX_SECRET_SCAN_BYTES if max_bytes is None else max_bytes
    with path.open("rb") as fh:
        raw_bytes = read_at_most(fh, limit + 1)
    if len(raw_bytes) > limit:
        return None
    return raw_bytes


def scan_note_bytes_for_secrets(
    raw_bytes: bytes,
    *,
    emitted_rel: str,
    redactor: SecretRedactor,
) -> list[SecretFinding]:
    """Scan an already-read Markdown buffer and return redacted findings."""
    raw_text = raw_bytes.decode("utf-8", errors="replace")
    return [
        SecretFinding(
            rel_path=emitted_rel,
            line=match.line,
            rule=match.rule,
            snippet=match.snippet,
        )
        for match in redactor.scan_text(raw_text)
    ]


def default_scan_admission_policy() -> NoteAdmissionPolicy:
    """Return the widest coverage: only the always-skipped folders are excluded."""
    return NoteAdmissionPolicy(excluded_folders=SKIPPED_FOLDERS, excluded_files=frozenset())


def _resolve_scan_admission_policy(
    resolved_vault: Path,
    settings: Settings,
) -> tuple[NoteAdmissionPolicy, bool]:
    cfg_path = sidecar_vault_config(resolved_vault, settings=settings)
    if not cfg_path.is_file():
        return default_scan_admission_policy(), False
    try:
        vault_cfg = load_vault_config(cfg_path)
    except (OSError, TypeError, ValueError, ValidationError, yaml.YAMLError):
        _LOGGER.warning(
            "secret scan: %s is unreadable, scanning with the default coverage",
            cfg_path.name,
        )
        return default_scan_admission_policy(), True
    if vault_cfg is None:
        return default_scan_admission_policy(), False
    return (
        NoteAdmissionPolicy(
            excluded_folders=SKIPPED_FOLDERS | frozenset(vault_cfg.excluded_folders),
            excluded_files=frozenset(vault_cfg.excluded_files),
        ),
        False,
    )


async def scan_vault_secrets_async(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    admission_policy: NoteAdmissionPolicy | None = None,
) -> SecretScanReport:
    """Scan all admitted Markdown notes in ``vault_root`` strictly read-only."""
    resolved_vault = vault_root.expanduser().resolve()
    active = settings or get_settings()
    if not resolved_vault.is_dir():
        return SecretScanReport(
            version=__version__,
            vault_root=str(resolved_vault),
            scanned_notes=0,
            finding_count=0,
            findings=(),
        )

    effective_policy = admission_policy
    scan_errors: list[str] = []
    if effective_policy is None:
        effective_policy, cfg_failed = _resolve_scan_admission_policy(resolved_vault, active)
        if cfg_failed:
            scan_errors.append(".datacron/VAULT.yaml")

    reader = build_configured_reader(
        resolved_vault,
        read_only=True,
        settings=active,
        admission_policy=effective_policy,
    )
    note_entries = await reader.stat_notes()
    redactor = SecretRedactor.from_settings(active)
    redact_paths = SecretRedactor.retrieval_enabled(active)
    findings: list[SecretFinding] = []

    for rel_path, (abs_path, _mtime_ns) in sorted(note_entries.items()):
        normalized_rel = rel_path.replace("\\", "/")
        emitted_rel = redactor.redact_text(normalized_rel) if redact_paths else normalized_rel
        try:
            raw_bytes = await asyncio.to_thread(read_bounded_note_bytes, abs_path)
        except OSError:
            scan_errors.append(emitted_rel)
            continue
        if raw_bytes is None:
            scan_errors.append(emitted_rel)
            continue
        found = await asyncio.to_thread(
            scan_note_bytes_for_secrets,
            raw_bytes,
            emitted_rel=emitted_rel,
            redactor=redactor,
        )
        findings.extend(found)

    return SecretScanReport(
        version=__version__,
        vault_root=str(resolved_vault),
        scanned_notes=len(note_entries),
        finding_count=len(findings),
        findings=tuple(findings),
        scan_errors=tuple(scan_errors),
    )


def scan_vault_secrets(
    vault_root: Path,
    *,
    settings: Settings | None = None,
) -> SecretScanReport:
    """Synchronous wrapper around :func:`scan_vault_secrets_async`."""
    return asyncio.run(scan_vault_secrets_async(vault_root, settings=settings))
