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
"""Regression tests for 2026-12-12 audit Lot 3 (MCP redaction, contradictions, doctor)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from datacron.bootstrap import initialize_vault
from datacron.contradictions import (
    Candidate,
    CandidateClass,
    SectionAssertion,
    _resolve_addressability,
    format_update_block,
)
from datacron.core.config import Settings
from datacron.core.frontmatter_edit import FrontmatterEditRefusedError as CoreFrontmatterRefused
from datacron.core.models import Note
from datacron.core.sandbox import (
    sanitize_metadata_value,
    unwrap_vault_content,
    wrap_vault_content,
)
from datacron.doctor import build_support_bundle_async, run_doctor
from datacron.mcp.resources import _build_vault_info, _build_vault_map
from datacron.mcp.server import build_app
from datacron.mcp.tools.session import _full_source, _orientation_source
from datacron.mcp.tools.write_validation import _frontmatter_header_span

_SAMPLE_CREDENTIAL = "ghp_ABCDEF1234567890abcdef1234567890abcd"


def test_mcp_resources_omit_parent_host_paths_in_vault_info_and_map_fallback(
    tmp_path: Path,
) -> None:
    """P2-08: vault/info and vault/map unavailable fallback omit parent host paths."""
    secret_parent = tmp_path / "private-host-username-dir"
    vault = secret_parent / "vault"
    vault.mkdir(parents=True)
    initialize_vault(vault)

    app = build_app(settings=Settings(vault_root=vault, read_paths=[vault]), vault_root=vault)
    info = json.loads(asyncio.run(_build_vault_info(app)))
    assert info["vault_root"] == "vault"
    assert info["vault_config"] == ".datacron/VAULT.yaml"
    assert "private-host-username-dir" not in info["vault_root"]
    assert "private-host-username-dir" not in str(info["vault_config"])

    missing_vault = secret_parent / "missing-vault"
    missing_app = build_app(
        settings=Settings(vault_root=missing_vault, read_paths=[missing_vault]),
        vault_root=missing_vault,
    )
    rendered_map = asyncio.run(_build_vault_map(missing_app))
    assert "private-host-username-dir" not in rendered_map
    assert "# missing-vault" in rendered_map


def test_session_tools_sanitize_missing_headings_and_use_id_when_rel_path_redacted(
    tmp_path: Path,
) -> None:
    """P2-08: session orientation sanitizes missing-heading errors and falls back to note.id."""
    vault = tmp_path / "vault"
    vault.mkdir()
    rel = f"notes/{_SAMPLE_CREDENTIAL}.md"
    note_file = vault / rel
    note_file.parent.mkdir(parents=True)
    raw = "# Overview\n\nBody text.\n"
    note_file.write_text(raw, encoding="utf-8")

    settings = Settings(
        vault_root=vault,
        read_paths=[vault],
        redact_secrets="all",
        session_context_sections={rel: [[f"Missing {_SAMPLE_CREDENTIAL}"]]},
    )
    app = build_app(settings=settings, vault_root=vault)
    now = datetime.now(tz=UTC)
    note = Note(
        id="01J5S0C0000000000000000010",
        path=note_file,
        rel_path=rel,
        title="Overview",
        frontmatter={},
        content=raw,
        raw_content=raw,
        created=now,
        updated=now,
        content_hash="a" * 64,
        tags=[],
        aliases=[],
    )

    full = _full_source(app, note)
    assert _SAMPLE_CREDENTIAL not in full["rel_path"]
    assert full["next_read"]["id_or_path"] == note.id

    oriented = _orientation_source(app, note)
    unavailable = oriented["section_selection"]["unavailable_sections"]
    assert unavailable
    assert _SAMPLE_CREDENTIAL not in unavailable[0]["reason"]


def test_contradiction_subsection_section_is_not_addressable_and_locale_formats_english(
    tmp_path: Path,
) -> None:
    """P2-12: parent section with H3 subsections is non-addressable; locale='en' renders English."""
    vault = tmp_path / "vault"
    vault.mkdir()
    target_path = vault / "target.md"
    source_path = vault / "source.md"
    target_text = "# Doc\n\n## Parent\n\nIntro text.\n\n### Child\n\nChild body.\n"
    source_text = "# Source\n\n## Fact\n\nNewer claim.\n"
    target_path.write_text(target_text, encoding="utf-8")
    source_path.write_text(source_text, encoding="utf-8")

    app = build_app(settings=Settings(vault_root=vault, read_paths=[vault]), vault_root=vault)
    target_note = asyncio.run(app.vault_reader.read_note(target_path))
    source_note = asyncio.run(app.vault_reader.read_note(source_path))

    candidate = Candidate(
        target=SectionAssertion(
            note_id=target_note.id,
            note_rel_path=target_note.rel_path,
            header_path="Doc / Parent",
            section_title="Parent",
            chunk_id="c1",
            line_start=3,
            line_end=9,
            content="Intro text.",
        ),
        source=SectionAssertion(
            note_id=source_note.id,
            note_rel_path=source_note.rel_path,
            header_path="Source / Fact",
            section_title="Fact",
            chunk_id="c2",
            line_start=3,
            line_end=5,
            content="Newer claim.",
        ),
        score=0.9,
        classification=CandidateClass.CONTRADICTION,
        rationale="test",
    )
    indexed = {
        target_note.rel_path: (target_note.id, target_note.content_hash),
        source_note.rel_path: (source_note.id, source_note.content_hash),
    }
    resolved = asyncio.run(_resolve_addressability(app, candidate, indexed, {}))
    assert resolved.addressable is False
    assert resolved.manual_action is not None
    assert "subsections" in resolved.manual_action

    en_block = format_update_block(
        CandidateClass.CONTRADICTION,
        "Newer claim",
        "source.md",
        today=date(2026, 12, 12),
        locale="en",
    )
    assert en_block.startswith("> CORRECTION 2026-12-12 :")
    assert "See source.md." in en_block

    wrapped = wrap_vault_content("a.md", "plain text")
    assert unwrap_vault_content(wrapped) == "plain text"
    assert sanitize_metadata_value("ok") == "ok"


def test_frontmatter_edit_refused_error_unified_across_core_and_mcp() -> None:
    """P2-15: write_validation shares core FrontmatterEditRefusedError on span errors."""
    with pytest.raises(CoreFrontmatterRefused, match="explicit YAML frontmatter"):
        _frontmatter_header_span("# No frontmatter\n")
    with pytest.raises(CoreFrontmatterRefused, match="closed YAML frontmatter"):
        _frontmatter_header_span("---\ntitle: Unclosed\n")


def test_doctor_recovery_check_read_only_and_support_bundle_scrubs_extra_roots(
    tmp_path: Path,
) -> None:
    """P2-08 / P2-18: doctor surfaces recovery blockers read-only and scrubs write/log roots."""
    plain = tmp_path / "plain"
    plain.mkdir()
    plain_report = run_doctor(
        plain,
        settings=Settings(vault_root=plain, read_paths=[plain]),
        clients=(),
    )
    plain_checks = {check.name: check for check in plain_report.checks}
    assert plain_checks["recovery"].status == "ok"
    assert not (plain / ".datacron").exists()

    vault = tmp_path / "vault"
    initialize_vault(vault)
    pending_dir = vault / ".datacron" / "oplog" / "pending"
    pending_dir.mkdir(parents=True, exist_ok=True)
    (pending_dir / "01J5S0C0000000000000000099.json").write_text("{}", encoding="utf-8")

    custom_write = tmp_path / "corp-secret-write-root"
    custom_logs = tmp_path / "corp-secret-logs-dir"
    custom_write.mkdir()
    custom_logs.mkdir()
    settings = Settings(
        vault_root=vault,
        read_paths=[vault],
        write_paths=[custom_write],
        log_dir=custom_logs,
    )
    blocked_report = run_doctor(vault, settings=settings, clients=())
    blocked_checks = {check.name: check for check in blocked_report.checks}
    assert blocked_checks["recovery"].status == "error"
    assert blocked_checks["recovery"].details["pending_count"] == 1

    bundle = asyncio.run(build_support_bundle_async(vault, settings=settings, clients=()))
    serialized = json.dumps(bundle)
    assert "corp-secret-write-root" not in serialized
    assert "corp-secret-logs-dir" not in serialized
