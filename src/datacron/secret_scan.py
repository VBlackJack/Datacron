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

from datacron import __version__
from datacron.core.config import Settings, get_settings
from datacron.core.security import SecretRedactor
from datacron.core.vault import build_configured_reader

__all__ = [
    "SARIF_SCHEMA_URL",
    "SecretFinding",
    "SecretScanReport",
    "sarif_uri",
    "scan_vault_secrets",
    "scan_vault_secrets_async",
]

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


async def scan_vault_secrets_async(
    vault_root: Path,
    *,
    settings: Settings | None = None,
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

    reader = build_configured_reader(resolved_vault, read_only=True, settings=active)
    note_entries = await reader.stat_notes()
    redactor = SecretRedactor.from_settings(active)
    redact_paths = SecretRedactor.retrieval_enabled(active)
    findings: list[SecretFinding] = []
    scan_errors: list[str] = []

    for rel_path, (abs_path, _mtime_ns) in sorted(note_entries.items()):
        normalized_rel = rel_path.replace("\\", "/")
        emitted_rel = redactor.redact_text(normalized_rel) if redact_paths else normalized_rel
        try:
            raw_bytes = await asyncio.to_thread(abs_path.read_bytes)
            raw_text = raw_bytes.decode("utf-8", errors="replace")
        except OSError:
            scan_errors.append(emitted_rel)
            continue
        found_matches = await asyncio.to_thread(redactor.scan_text, raw_text)
        for match in found_matches:
            findings.append(
                SecretFinding(
                    rel_path=emitted_rel,
                    line=match.line,
                    rule=match.rule,
                    snippet=match.snippet,
                )
            )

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
