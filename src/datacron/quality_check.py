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
"""Unified pure read-only vault CI quality gate (secrets, broken links, freshness)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any, Final, Literal

import yaml
from pydantic import ValidationError

from datacron import __version__
from datacron.core.case_folding import filesystem_folds_case
from datacron.core.config import (
    DEFAULT_EXCLUDED_FILES,
    DEFAULT_EXCLUDED_FOLDERS,
    OrganizationConfig,
    Settings,
    VaultConfig,
    get_settings,
    load_vault_config,
)
from datacron.core.error_text import describe_config_error
from datacron.core.frontmatter import FrontmatterError
from datacron.core.logger import get_logger
from datacron.core.models import Note
from datacron.core.paths import sidecar_vault_config
from datacron.core.scope import NoteAdmissionPolicy
from datacron.core.security import SecretRedactor
from datacron.core.vault import SKIPPED_FOLDERS, build_configured_reader
from datacron.graph_health import analyze_vault_graph
from datacron.i18n import DEFAULT_LOCALE, t
from datacron.organization.freshness import (
    FreshnessStatus,
    assess_freshness,
    declares_review_windows,
    utc_today,
)
from datacron.secret_scan import (
    SARIF_SCHEMA_URL,
    read_bounded_note_bytes,
    sarif_uri,
    scan_note_bytes_for_secrets,
)

__all__ = [
    "QualityCheckReport",
    "QualityFinding",
    "run_quality_check",
    "run_quality_check_async",
]

_SARIF_VERSION: Final[str] = "2.1.0"
_RULE_SECRET: Final[str] = "datacron/secret-detected"  # noqa: S105
_RULE_BROKEN_LINK: Final[str] = "datacron/broken-wikilink"
_RULE_STALE: Final[str] = "datacron/note-stale"
_RULE_INVALID_FRESHNESS: Final[str] = "datacron/note-freshness-invalid"
_RULE_SCAN_ERROR: Final[str] = "datacron/scan-error"
_LOGGER = get_logger(__name__)

_RULE_DESCRIPTIONS: Final[dict[str, tuple[str, str]]] = {
    _RULE_SECRET: ("Exposed Secret", "error"),
    _RULE_BROKEN_LINK: ("Broken Wikilink", "warning"),
    _RULE_STALE: ("Stale Note", "warning"),
    _RULE_INVALID_FRESHNESS: ("Invalid Verification Date", "error"),
    _RULE_SCAN_ERROR: ("Scan Error", "error"),
}


@dataclass(frozen=True, slots=True)
class QualityFinding:
    """Single quality gate finding mapped to a vault-relative file and line."""

    rule_id: str
    level: Literal["error", "warning"]
    rel_path: str
    line: int
    message: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize the finding into a JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True, slots=True)
class QualityCheckReport:
    """Structured outcome of running :func:`run_quality_check` on one vault."""

    version: str
    vault_root: str
    passed: bool
    failed_gates: tuple[str, ...]
    finding_count: int
    secret_count: int
    broken_link_count: int
    stale_count: int
    invalid_freshness_count: int
    findings: tuple[QualityFinding, ...]
    scan_error_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report into a JSON-compatible dictionary."""
        return {
            "version": self.version,
            "vault_root": self.vault_root,
            "passed": self.passed,
            "failed_gates": list(self.failed_gates),
            "finding_count": self.finding_count,
            "secret_count": self.secret_count,
            "broken_link_count": self.broken_link_count,
            "stale_count": self.stale_count,
            "invalid_freshness_count": self.invalid_freshness_count,
            "scan_error_count": self.scan_error_count,
            "findings": [item.to_dict() for item in self.findings],
        }

    def to_sarif(self) -> dict[str, Any]:
        """Serialize the quality findings as a SARIF 2.1.0 report."""
        present_rules = sorted({item.rule_id for item in self.findings})
        rules = [
            {
                "id": rule_id,
                "name": _RULE_DESCRIPTIONS.get(rule_id, (rule_id, "warning"))[0],
                "shortDescription": {
                    "text": _RULE_DESCRIPTIONS.get(rule_id, (rule_id, "warning"))[0]
                },
                "defaultConfiguration": {
                    "level": _RULE_DESCRIPTIONS.get(rule_id, (rule_id, "warning"))[1]
                },
            }
            for rule_id in present_rules
        ]
        results = [
            {
                "ruleId": item.rule_id,
                "level": item.level,
                "message": {"text": item.message},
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
        return {
            "$schema": SARIF_SCHEMA_URL,
            "version": _SARIF_VERSION,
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


def _safe_error_detail(exc: Exception, *, redactor: SecretRedactor | None) -> str:
    detail = (
        describe_config_error(exc) if isinstance(exc, (ValueError, yaml.YAMLError)) else str(exc)
    )
    return redactor.redact_text(detail) if redactor is not None else detail


def _default_quality_admission_policy() -> NoteAdmissionPolicy:
    return NoteAdmissionPolicy(
        excluded_folders=SKIPPED_FOLDERS | frozenset(DEFAULT_EXCLUDED_FOLDERS),
        excluded_files=frozenset(DEFAULT_EXCLUDED_FILES),
    )


def _load_quality_vault_config(
    vault_root: Path,
    settings: Settings,
    *,
    redactor: SecretRedactor | None,
    locale: str,
) -> tuple[VaultConfig | None, NoteAdmissionPolicy, list[QualityFinding]]:
    cfg_path = sidecar_vault_config(vault_root, settings=settings)
    if not cfg_path.is_file():
        return None, _default_quality_admission_policy(), []
    try:
        vault_cfg = load_vault_config(cfg_path)
    except (OSError, TypeError, ValueError, ValidationError, yaml.YAMLError) as exc:
        detail = _safe_error_detail(exc, redactor=redactor)
        return (
            None,
            _default_quality_admission_policy(),
            [
                QualityFinding(
                    rule_id=_RULE_SCAN_ERROR,
                    level="error",
                    rel_path=".datacron/VAULT.yaml",
                    line=1,
                    message=t("quality_check.vault_yaml_failed", locale=locale, detail=detail),
                )
            ],
        )
    if vault_cfg is None:
        return None, _default_quality_admission_policy(), []
    policy = NoteAdmissionPolicy(
        excluded_folders=SKIPPED_FOLDERS | frozenset(vault_cfg.excluded_folders),
        excluded_files=frozenset(vault_cfg.excluded_files),
    )
    return vault_cfg, policy, []


def _collect_secret_findings_list(secret_hits: Sequence[Any], locale: str) -> list[QualityFinding]:
    return [
        QualityFinding(
            rule_id=_RULE_SECRET,
            level="error",
            rel_path=secret_hit.rel_path,
            line=secret_hit.line,
            message=t(
                "quality_check.secret_detected",
                locale=locale,
                rule=secret_hit.rule,
                snippet=secret_hit.snippet,
            ),
        )
        for secret_hit in secret_hits
    ]


async def _collect_broken_link_findings(
    resolved_vault: Path,
    *,
    settings: Settings,
    redactor: SecretRedactor | None,
    admission_policy: NoteAdmissionPolicy,
    notes: Sequence[Note],
    locale: str,
) -> tuple[int, list[QualityFinding]]:
    if not resolved_vault.is_dir():
        return 0, []
    graph_report = await analyze_vault_graph(
        resolved_vault,
        settings=settings,
        admission_policy=admission_policy,
        notes=notes,
    )
    findings: list[QualityFinding] = []
    for broken in graph_report.broken_links:
        source_norm = broken.source_rel_path.replace("\\", "/")
        source_out = redactor.redact_text(source_norm) if redactor is not None else source_norm
        alias_out = (
            redactor.redact_text(broken.target_alias)
            if redactor is not None
            else broken.target_alias
        )
        findings.append(
            QualityFinding(
                rule_id=_RULE_BROKEN_LINK,
                level="warning",
                rel_path=source_out,
                line=1,
                message=t("quality_check.broken_wikilink", locale=locale, alias=alias_out),
            )
        )
    return graph_report.broken_link_count, findings


def _freshness_finding(
    note: Note,
    *,
    normalized_rel: str,
    emitted_rel: str,
    org_cfg: OrganizationConfig | None,
    ref_day: date,
    fold_case: bool,
    locale: str,
) -> tuple[int, int, QualityFinding | None]:
    verdict = assess_freshness(
        note.tags,
        note.frontmatter,
        org_cfg,
        today=ref_day,
        rel_path=normalized_rel,
        fold_case=fold_case,
    )
    if verdict.status is FreshnessStatus.STALE:
        return (
            1,
            0,
            QualityFinding(
                rule_id=_RULE_STALE,
                level="warning",
                rel_path=emitted_rel,
                line=1,
                message=t(
                    "quality_check.stale_note",
                    locale=locale,
                    age=verdict.age_days,
                    window=verdict.review_after_days,
                    rule=verdict.rule_tag,
                ),
            ),
        )
    if verdict.status is FreshnessStatus.INVALID:
        return (
            0,
            1,
            QualityFinding(
                rule_id=_RULE_INVALID_FRESHNESS,
                level="error",
                rel_path=emitted_rel,
                line=1,
                message=t("quality_check.invalid_freshness", locale=locale),
            ),
        )
    return 0, 0, None


async def _scan_vault_notes_once(
    resolved_vault: Path,
    *,
    settings: Settings,
    admission_policy: NoteAdmissionPolicy,
    org_cfg: OrganizationConfig | None,
    secret_redactor: SecretRedactor,
    redactor: SecretRedactor | None,
    ref_day: date,
    locale: str,
) -> tuple[list[Note], int, int, int, int, list[QualityFinding]]:
    if not resolved_vault.is_dir():
        return [], 0, 0, 0, 0, []
    reader = build_configured_reader(
        resolved_vault,
        read_only=True,
        settings=settings,
        admission_policy=admission_policy,
    )
    note_entries = await reader.stat_notes()
    review_windows = declares_review_windows(org_cfg)
    fold_case = filesystem_folds_case(resolved_vault)

    parsed_notes: list[Note] = []
    findings: list[QualityFinding] = []
    secret_count = 0
    stale_count = 0
    invalid_count = 0
    scan_error_count = 0

    for rel_path, (abs_path, _mtime_ns) in sorted(note_entries.items()):
        normalized_rel = rel_path.replace("\\", "/")
        emitted_rel = (
            redactor.redact_text(normalized_rel) if redactor is not None else normalized_rel
        )
        try:
            raw_bytes = await asyncio.to_thread(read_bounded_note_bytes, abs_path)
        except OSError:
            raw_bytes = None
        if raw_bytes is None:
            scan_error_count += 1
            findings.append(
                QualityFinding(
                    rule_id=_RULE_SCAN_ERROR,
                    level="error",
                    rel_path=emitted_rel,
                    line=1,
                    message=t(
                        "quality_check.secret_scan_read_failed", locale=locale, rel_path=emitted_rel
                    ),
                )
            )
            continue

        secret_hits = await asyncio.to_thread(
            scan_note_bytes_for_secrets,
            raw_bytes,
            emitted_rel=emitted_rel,
            redactor=secret_redactor,
        )
        secret_count += len(secret_hits)
        findings.extend(_collect_secret_findings_list(secret_hits, locale))

        try:
            note = await reader.parse_note_bytes(abs_path, raw_bytes)
        except (OSError, UnicodeDecodeError, FrontmatterError, ValueError) as exc:
            if review_windows:
                scan_error_count += 1
                findings.append(
                    QualityFinding(
                        rule_id=_RULE_SCAN_ERROR,
                        level="error",
                        rel_path=emitted_rel,
                        line=1,
                        message=t(
                            "quality_check.note_read_failed",
                            locale=locale,
                            detail=_safe_error_detail(exc, redactor=redactor),
                        ),
                    )
                )
            else:
                _LOGGER.warning("Skipping unreadable note %s: %s", abs_path, exc)
            continue

        parsed_notes.append(note)
        if review_windows:
            stale_delta, invalid_delta, finding = _freshness_finding(
                note,
                normalized_rel=normalized_rel,
                emitted_rel=emitted_rel,
                org_cfg=org_cfg,
                ref_day=ref_day,
                fold_case=fold_case,
                locale=locale,
            )
            stale_count += stale_delta
            invalid_count += invalid_delta
            if finding is not None:
                findings.append(finding)

    return parsed_notes, secret_count, stale_count, invalid_count, scan_error_count, findings


async def run_quality_check_async(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    fail_on_secrets: bool = True,
    fail_on_stale: bool = False,
    fail_on_broken_links: bool = False,
    today: date | None = None,
    locale: str = DEFAULT_LOCALE,
) -> QualityCheckReport:
    """Run unified read-only CI checks across secrets, wikilinks, and freshness."""
    resolved_vault = vault_root.expanduser().resolve()
    active = settings or get_settings()
    secret_redactor = SecretRedactor.from_settings(active)
    redactor = secret_redactor if SecretRedactor.retrieval_enabled(active) else None

    vault_cfg, admission_policy, cfg_findings = _load_quality_vault_config(
        resolved_vault, active, redactor=redactor, locale=locale
    )
    if cfg_findings:
        return QualityCheckReport(
            version=__version__,
            vault_root=str(resolved_vault),
            passed=False,
            failed_gates=("scan_errors",),
            finding_count=len(cfg_findings),
            secret_count=0,
            broken_link_count=0,
            stale_count=0,
            invalid_freshness_count=0,
            findings=tuple(cfg_findings),
            scan_error_count=len(cfg_findings),
        )
    org_cfg = vault_cfg.organization if vault_cfg is not None else None
    (
        parsed_notes,
        secret_count,
        stale_count,
        invalid_count,
        note_scan_errors,
        note_findings,
    ) = await _scan_vault_notes_once(
        resolved_vault,
        settings=active,
        admission_policy=admission_policy,
        org_cfg=org_cfg,
        secret_redactor=secret_redactor,
        redactor=redactor,
        ref_day=today or utc_today(),
        locale=locale,
    )

    findings: list[QualityFinding] = [*cfg_findings, *note_findings]
    scan_error_count = len(cfg_findings) + note_scan_errors

    broken_link_count, link_findings = await _collect_broken_link_findings(
        resolved_vault,
        settings=active,
        redactor=redactor,
        admission_policy=admission_policy,
        notes=parsed_notes,
        locale=locale,
    )
    findings.extend(link_findings)

    failed_gates: list[str] = []
    if fail_on_secrets and secret_count > 0:
        failed_gates.append("secrets")
    if fail_on_broken_links and broken_link_count > 0:
        failed_gates.append("broken_links")
    if fail_on_stale and (stale_count > 0 or invalid_count > 0):
        failed_gates.append("stale")
    if scan_error_count > 0:
        failed_gates.append("scan_errors")

    return QualityCheckReport(
        version=__version__,
        vault_root=str(resolved_vault),
        passed=not failed_gates,
        failed_gates=tuple(failed_gates),
        finding_count=len(findings),
        secret_count=secret_count,
        broken_link_count=broken_link_count,
        stale_count=stale_count,
        invalid_freshness_count=invalid_count,
        findings=tuple(findings),
        scan_error_count=scan_error_count,
    )


def run_quality_check(
    vault_root: Path,
    *,
    settings: Settings | None = None,
    fail_on_secrets: bool = True,
    fail_on_stale: bool = False,
    fail_on_broken_links: bool = False,
    today: date | None = None,
    locale: str = DEFAULT_LOCALE,
) -> QualityCheckReport:
    """Synchronous wrapper around :func:`run_quality_check_async`."""
    return asyncio.run(
        run_quality_check_async(
            vault_root,
            settings=settings,
            fail_on_secrets=fail_on_secrets,
            fail_on_stale=fail_on_stale,
            fail_on_broken_links=fail_on_broken_links,
            today=today,
            locale=locale,
        )
    )
