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
"""Unit and contract tests for Graph Health, Memory Compaction, Config CAS, and Companion GUI."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from datetime import date
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from typer.testing import CliRunner

from datacron.bootstrap import initialize_vault
from datacron.cli import app as cli_app
from datacron.companion import (
    DARK_THEME_COLORS,
    TOKEN_HEADER_NAME,
    WCAG_AA_NON_TEXT_RATIO,
    WCAG_AA_TEXT_RATIO,
    create_companion_server,
    verify_theme_wcag_aa,
)
from datacron.companion.api import companion_i18n_bundle
from datacron.companion.ui import render_companion_html
from datacron.config_contract import (
    EXIT_CAS_CONFLICT,
    EXIT_VALIDATION_ERROR,
    HASH_ABSENT,
    ConfigCasConflictError,
    ConfigValidationError,
    read_vault_config_snapshot,
    write_vault_config_cas,
)
from datacron.core.config import Settings
from datacron.core.durability import ReadOnlyModeError
from datacron.graph_health import analyze_vault_graph
from datacron.memory_compaction import compact_vault_memory


def test_companion_theme_wcag_aa_contrast_and_design_tokens() -> None:
    """All Dracula theme pairs satisfy WCAG 2.1 AA and HTML uses CSS custom properties."""
    ratios = verify_theme_wcag_aa()
    assert ratios["text_primary_on_background"] >= WCAG_AA_TEXT_RATIO
    assert ratios["text_secondary_on_background"] >= WCAG_AA_TEXT_RATIO
    assert ratios["text_secondary_on_card"] >= WCAG_AA_TEXT_RATIO
    assert ratios["border_on_background"] >= WCAG_AA_NON_TEXT_RATIO
    assert ratios["focus_on_background"] >= WCAG_AA_NON_TEXT_RATIO

    html = render_companion_html("test-session-token")
    for color_hex in DARK_THEME_COLORS.values():
        assert color_hex in html
    # Strip the :root CSS block and verify no raw hex colors exist in the rest of the document
    without_root = re.sub(r":root\s*\{[^}]*\}", "", html, count=1)
    assert re.findall(r"#[0-9A-Fa-f]{6}\b", without_root) == []


def test_companion_i18n_en_fr_parity() -> None:
    """Every Companion UI translation key is populated in both English and French."""
    en_bundle = companion_i18n_bundle("en")
    fr_bundle = companion_i18n_bundle("fr")
    assert set(en_bundle.keys()) == set(fr_bundle.keys())
    for section, en_keys in en_bundle.items():
        fr_keys = fr_bundle[section]
        assert set(en_keys.keys()) == set(fr_keys.keys())
        for key in en_keys:
            assert en_keys[key].strip() != ""
            assert fr_keys[key].strip() != ""


def test_config_contract_cas_and_cli(tmp_path: Path) -> None:
    """VAULT.yaml Compare-And-Swap contract enforces expected_hash and deterministic exit codes."""
    vault = tmp_path / "vault"
    vault.mkdir(parents=True)

    initial = read_vault_config_snapshot(vault)
    assert initial.present is False
    assert initial.content_hash == HASH_ABSENT

    written = write_vault_config_cas(
        vault,
        {"excluded_folders": [".git", "_private"], "archive_tags": ["archive/old"]},
        expect_absent=True,
    )
    assert written.present is True
    assert written.content_hash.startswith("sha256:")
    assert ".git" in written.values["excluded_folders"]

    with pytest.raises(ConfigCasConflictError):
        write_vault_config_cas(
            vault,
            {"excluded_folders": [".git"]},
            expected_hash="sha256:0000000000000000000000000000000000000000000000000000000000000000",
        )

    with pytest.raises(ConfigValidationError):
        write_vault_config_cas(
            vault,
            {"unknown_field": 123},
            expected_hash=written.content_hash,
        )

    runner = CliRunner()
    get_res = runner.invoke(cli_app, ["config", "get", str(vault), "--json"])
    assert get_res.exit_code == 0
    get_payload = json.loads(get_res.stdout)
    assert get_payload["content_hash"] == written.content_hash

    conflict_res = runner.invoke(
        cli_app,
        [
            "config",
            "set",
            str(vault),
            "--expected-hash",
            "sha256:deadbeef",
            "--values-json",
            json.dumps({"excluded_folders": ["drafts"]}),
        ],
    )
    assert conflict_res.exit_code == EXIT_CAS_CONFLICT

    invalid_res = runner.invoke(
        cli_app,
        [
            "config",
            "set",
            str(vault),
            "--values-json",
            "not-json",
        ],
    )
    assert invalid_res.exit_code == EXIT_VALIDATION_ERROR

    ok_res = runner.invoke(
        cli_app,
        [
            "config",
            "set",
            str(vault),
            "--expected-hash",
            written.content_hash,
            "--values-json",
            json.dumps({"excluded_folders": [".git", "temp"]}),
            "--json",
        ],
    )
    assert ok_res.exit_code == 0
    ok_payload = json.loads(ok_res.stdout)
    assert "temp" in ok_payload["values"]["excluded_folders"]


def test_graph_health_broken_links_orphans_hubs_and_cross_vault(tmp_path: Path) -> None:
    """Graph health analyzer detects broken links, orphans, hubs, and cross-vault links."""
    docs_vault = tmp_path / "docs-vault"
    memory_vault = tmp_path / "memory-vault"
    (docs_vault / "Architecture").mkdir(parents=True)
    (docs_vault / "Architecture" / "core.md").write_text(
        "---\nid: 01J00000000000000000000101\ntitle: Core Architecture\n---\n"
        "# Core Architecture\n\nCentral hub note.\n",
        encoding="utf-8",
    )
    (docs_vault / "Architecture" / "api.md").write_text(
        "---\nid: 01J00000000000000000000102\ntitle: API Layer\n---\n"
        "# API Layer\n\nDepends on [[Core Architecture]] and [[Missing Spec]].\n",
        encoding="utf-8",
    )
    (docs_vault / "Architecture" / "orphan.md").write_text(
        "---\nid: 01J00000000000000000000103\ntitle: Isolated Note\n---\n"
        "# Isolated Note\n\nNo incoming or outgoing links.\n",
        encoding="utf-8",
    )
    initialize_vault(memory_vault)
    (memory_vault / "_memory" / "decisions").mkdir(parents=True, exist_ok=True)
    (memory_vault / "_memory" / "decisions" / "adr1.md").write_text(
        "---\nid: 01J00000000000000000000104\ntitle: ADR 1\n---\n"
        "# ADR 1\n\nReferences [[Core Architecture]] from memory vault.\n",
        encoding="utf-8",
    )

    settings = Settings(
        vault_root=docs_vault,
        memory_root=memory_vault,
        read_paths=[docs_vault, memory_vault],
        write_paths=[memory_vault / "_memory"],
    )
    report = asyncio.run(analyze_vault_graph(docs_vault, settings=settings))
    assert report.broken_link_count == 1
    assert report.broken_links[0].target_alias == "Missing Spec"
    assert report.broken_links[0].source_rel_path == "Architecture/api.md"

    orphan_paths = [o.rel_path for o in report.orphan_notes]
    assert "Architecture/orphan.md" in orphan_paths

    assert report.cross_vault_link_count == 1
    assert report.cross_vault_links[0].source_vault == "memory"
    assert report.cross_vault_links[0].target_vault == "docs"
    assert report.cross_vault_links[0].target_rel_path == "Architecture/core.md"

    assert report.hub_notes[0].rel_path == "Architecture/core.md"
    assert report.hub_notes[0].incoming_count == 2

    runner = CliRunner()
    cli_res = runner.invoke(
        cli_app,
        [
            "graph-health",
            str(docs_vault),
            "--memory-vault",
            str(memory_vault),
            "--json",
        ],
    )
    assert cli_res.exit_code == 0
    cli_payload = json.loads(cli_res.stdout)
    assert cli_payload["broken_link_count"] == 1
    assert cli_payload["cross_vault_link_count"] == 1


def test_memory_compaction_dry_run_and_apply_monthly_digest(tmp_path: Path) -> None:
    """Memory compaction groups older journals into monthly digests and tags sources."""
    docs_vault = tmp_path / "docs-vault"
    memory_vault = tmp_path / "memory-vault"
    docs_vault.mkdir(parents=True)
    initialize_vault(memory_vault)
    journal_dir = memory_vault / "_memory" / "journal"
    journal_dir.mkdir(parents=True, exist_ok=True)

    (journal_dir / "2026-01-10.md").write_text(
        "---\nid: 01J00000000000000000000201\ntitle: 2026-01-10\n---\n"
        "# 2026-01-10\n\nFirst January entry.\n",
        encoding="utf-8",
    )
    (journal_dir / "2026-01-22.md").write_text(
        "---\nid: 01J00000000000000000000202\ntitle: 2026-01-22\n---\n"
        "# 2026-01-22\n\nSecond January entry.\n",
        encoding="utf-8",
    )
    (journal_dir / "2026-03-10.md").write_text(
        "---\nid: 01J00000000000000000000203\ntitle: 2026-03-10\n---\n"
        "# 2026-03-10\n\nRecent March entry kept uncompacted.\n",
        encoding="utf-8",
    )

    settings = Settings(
        vault_root=docs_vault,
        memory_root=memory_vault,
        read_paths=[docs_vault, memory_vault],
        write_paths=[memory_vault / "_memory"],
    )
    ref_date = date(2026, 3, 15)

    preview = asyncio.run(
        compact_vault_memory(
            docs_vault,
            settings=settings,
            older_than_days=30,
            dry_run=True,
            reference_date=ref_date,
        )
    )
    assert preview.dry_run is True
    assert len(preview.candidate_journals) == 2
    assert len(preview.digests_planned) == 1
    assert preview.digests_planned[0].digest_rel_path == "_memory/archive/journal-2026-01.md"
    assert not (memory_vault / "_memory" / "archive" / "journal-2026-01.md").exists()

    applied = asyncio.run(
        compact_vault_memory(
            docs_vault,
            settings=settings,
            older_than_days=30,
            dry_run=False,
            reference_date=ref_date,
        )
    )
    assert applied.dry_run is False
    assert applied.compacted_count == 2
    assert applied.digests_written == 1

    digest_file = memory_vault / "_memory" / "archive" / "journal-2026-01.md"
    assert digest_file.is_file()
    digest_text = digest_file.read_text(encoding="utf-8")
    assert "First January entry." in digest_text
    assert "Second January entry." in digest_text
    assert "01J00000000000000000000201" in digest_text

    src_text = (journal_dir / "2026-01-10.md").read_text(encoding="utf-8")
    assert "archive/compacted" in src_text
    assert "_memory/archive/journal-2026-01.md" in src_text

    # Running compaction again skips already-compacted notes
    second_pass = asyncio.run(
        compact_vault_memory(
            docs_vault,
            settings=settings,
            older_than_days=30,
            dry_run=True,
            reference_date=ref_date,
        )
    )
    assert second_pass.candidate_journals == []


def _http_json(
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers: dict[str, str] = {}
    if token is not None:
        headers[TOKEN_HEADER_NAME] = token
    data: bytes | None = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = Request(url, data=data, headers=headers, method=method)  # noqa: S310
    try:
        with urlopen(req, timeout=15) as resp:  # noqa: S310
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_companion_http_server_endpoints_and_csrf_protection(tmp_path: Path) -> None:
    """Companion HTTP server enforces session token and serves all 7 tab workflows."""
    docs_vault = tmp_path / "docs-vault"
    memory_vault = tmp_path / "memory-vault"
    profile_file = tmp_path / "companion.json"
    docs_vault.mkdir(parents=True)
    (docs_vault / "guide.md").write_text(
        "---\nid: 01J00000000000000000000301\ntitle: Guide\n---\n"
        "# Guide\n\nCompanion search target.\n",
        encoding="utf-8",
    )

    server, base_url, token = create_companion_server(
        port=0,
        profile_path=profile_file,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(base_url, timeout=10) as html_resp:  # noqa: S310
            assert html_resp.status == int(HTTPStatus.OK)
            html_body = html_resp.read().decode("utf-8")
            assert token in html_body

        # Missing token is rejected with 403 Forbidden
        status_no_tok, _ = _http_json(f"{base_url}api/state", token=None)
        assert status_no_tok == int(HTTPStatus.FORBIDDEN)

        # Initial state load
        status_init, state_init = _http_json(f"{base_url}api/state", token=token)
        assert status_init == int(HTTPStatus.OK)
        assert state_init["profile_snapshot"]["content_hash"] == HASH_ABSENT

        # Save Dual-Vault topology: a memory folder that does not exist is asked about first
        save_body: dict[str, object] = {
            "expected_hash": HASH_ABSENT,
            "profile": {
                "vault_path": str(docs_vault),
                "memory_vault_path": str(memory_vault),
                "extra_read_vaults": {},
                "ui_language": "fr",
                "cli_timeout_seconds": 30,
                "enable_write": True,
                "durability": "best-effort",
            },
        }
        status_ask, question = _http_json(
            f"{base_url}api/topology", method="POST", token=token, body=save_body
        )
        assert status_ask == int(HTTPStatus.CONFLICT)
        assert question["code"] == "folder_missing"
        assert question["path"] == str(memory_vault.resolve())
        assert not memory_vault.exists()
        assert not profile_file.exists()

        status_top, state_after_top = _http_json(
            f"{base_url}api/topology",
            method="POST",
            token=token,
            body={**save_body, "create_missing": [question["path"]]},
        )
        assert status_top == int(HTTPStatus.OK)
        assert state_after_top["readiness"]["vault_mode"] == "dual"
        assert (memory_vault / ".datacron" / "VAULT.yaml").is_file()

        # Synchronize index
        status_sync, sync_data = _http_json(
            f"{base_url}api/sync",
            method="POST",
            token=token,
            body={"rebuild": False},
        )
        assert status_sync == int(HTTPStatus.OK)
        assert sync_data["stats"]["reindexed_notes"] >= 1

        # Search via Companion API
        status_search, search_data = _http_json(
            f"{base_url}api/search",
            method="POST",
            token=token,
            body={"query": "Companion", "folder": "", "mode": "fts"},
        )
        assert status_search == int(HTTPStatus.OK)
        assert len(search_data["results"]) == 1
        assert search_data["results"][0]["source_vault"] == "docs"

        # Graph health via Companion API
        status_graph, graph_data = _http_json(
            f"{base_url}api/graph-health",
            method="POST",
            token=token,
            body={},
        )
        assert status_graph == int(HTTPStatus.OK)
        assert graph_data["total_notes"] >= 1

        # Doctor diagnostics via Companion GET endpoint
        status_no_tok_doc, _ = _http_json(f"{base_url}api/doctor", token=None)
        assert status_no_tok_doc == int(HTTPStatus.FORBIDDEN)
        status_doc, doc_data = _http_json(f"{base_url}api/doctor", token=token)
        assert status_doc == int(HTTPStatus.OK)
        doc_checks = {item["name"]: item for item in doc_data["checks"]}
        assert doc_checks["vault_directory"]["status"] == "ok"
        assert doc_checks["system_policy"]["status"] == "ok"

        # Local stats telemetry via Companion GET endpoint
        status_no_tok_stats, _ = _http_json(f"{base_url}api/stats", token=None)
        assert status_no_tok_stats == int(HTTPStatus.FORBIDDEN)
        status_stats, stats_data = _http_json(f"{base_url}api/stats", token=token)
        assert status_stats == int(HTTPStatus.OK)
        assert stats_data["total_notes"] >= 1
        assert stats_data["dual_vault"] is True

        # Audit export via Companion GET endpoint (JSON and CSV)
        status_no_tok_exp, _ = _http_json(f"{base_url}api/audit/export?format=json", token=None)
        assert status_no_tok_exp == int(HTTPStatus.FORBIDDEN)
        status_exp_json, exp_json = _http_json(
            f"{base_url}api/audit/export?format=json", token=token
        )
        assert status_exp_json == int(HTTPStatus.OK)
        assert exp_json["format"] == "json"
        assert exp_json["chain_verified"] is True
        json_envelope = json.loads(exp_json["content"])
        assert json_envelope["chain_verified"] is True

        status_exp_csv, exp_csv = _http_json(f"{base_url}api/audit/export?format=csv", token=token)
        assert status_exp_csv == int(HTTPStatus.OK)
        assert exp_csv["format"] == "csv"
        assert exp_csv["content"].startswith("operation_id,")

        status_exp_bad, _ = _http_json(f"{base_url}api/audit/export?format=xml", token=token)
        assert status_exp_bad == int(HTTPStatus.BAD_REQUEST)

        # Save VAULT.yaml with CAS conflict test
        status_conflict, _ = _http_json(
            f"{base_url}api/vault-config",
            method="POST",
            token=token,
            body={
                "expected_hash": "sha256:bad",
                "values": {"excluded_folders": [".git"], "archive_tags": [], "query_expansion": {}},
            },
        )
        assert status_conflict == int(HTTPStatus.CONFLICT)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_companion_wcag_aa_i18n_stats_and_force_read_only_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datacron.bootstrap import initialize_vault
    from datacron.companion.api import save_vault_config
    from datacron.companion.theme import WCAG_AA_TEXT_RATIO, verify_theme_wcag_aa
    from datacron.companion.ui import render_companion_html
    from datacron.config_contract import write_companion_profile_cas
    from datacron.core.config import reset_settings_cache
    from datacron.core.policy import ENV_POLICY_FILE

    ratios = verify_theme_wcag_aa()
    assert ratios["badge_err_on_highlight"] >= WCAG_AA_TEXT_RATIO
    assert ratios["badge_err_on_card"] >= WCAG_AA_TEXT_RATIO

    html = render_companion_html("test-session-token")
    assert '["doctor.stats_field_docs", stats.docs_notes]' in html
    assert '["doctor.stats_field_policy", policyLabel]' in html

    vault = tmp_path / "ro-vault"
    initialize_vault(vault)
    profile_path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(vault), "memory_vault_path": "", "enable_write": True},
        path=profile_path,
        expect_absent=True,
    )
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text("policy_version: 1\nforce_read_only: true\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()
    try:
        with pytest.raises(ReadOnlyModeError):
            asyncio.run(
                save_vault_config(
                    {"values": {"archive_tags": ["old/tag"]}},
                    profile_path=profile_path,
                )
            )
    finally:
        reset_settings_cache()


def test_companion_ui_i18n_export_wcag_headings_and_home_root_refusal(
    tmp_path: Path,
) -> None:
    import http.client
    import re
    import threading
    from urllib.parse import urlparse

    from datacron.bootstrap import initialize_vault
    from datacron.companion.api import companion_i18n_bundle, save_companion_topology
    from datacron.companion.server import create_companion_server
    from datacron.companion.theme import WCAG_AA_NON_TEXT_RATIO, verify_theme_wcag_aa
    from datacron.companion.ui import render_companion_html

    ratios = verify_theme_wcag_aa()
    assert ratios["border_on_card"] >= WCAG_AA_NON_TEXT_RATIO
    assert ratios["border_on_surface"] >= WCAG_AA_NON_TEXT_RATIO
    assert ratios["border_on_highlight"] >= WCAG_AA_NON_TEXT_RATIO

    ui_source = Path("src/datacron/companion/ui.py").read_text(encoding="utf-8")
    referenced = {
        key
        for key in (
            set(re.findall(r'i18nText\("([^"]+)"\)', ui_source))
            | set(re.findall(r'data-i18n(?:-placeholder|-aria)?="([^"]+)"', ui_source))
        )
        if re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", key)
    }
    for locale in ("en", "fr"):
        bundle = companion_i18n_bundle(locale)
        for dotted in sorted(referenced):
            section, key = dotted.split(".", 1)
            assert section in bundle, f"Missing section {section!r} in {locale} bundle"
            assert key in bundle[section], f"Missing key {dotted!r} in {locale} bundle"

    html = render_companion_html("test-session-token")
    assert 'id="doctor-output" class="mono-box panel" aria-live="polite"></div>' in html
    assert '<h3 data-i18n="search.preview_title">' not in html
    assert '<h3 data-i18n="settings.errors_title">' not in html
    assert 'data-i18n-aria="nav.primary_aria"' in html
    assert ".btn {\n  min-height:" in ui_source
    assert "border: 1px solid var(--border);" in ui_source

    profile_path = tmp_path / "companion.json"
    home_refusal = "C'est votre dossier personnel entier. Choisissez ou créez un dossier dedans"
    with pytest.raises(ValueError, match=re.escape(home_refusal)):
        asyncio.run(
            save_companion_topology(
                {"profile": {"vault_path": str(Path.home())}},
                profile_path=profile_path,
            )
        )

    vault = tmp_path / "origin-vault"
    initialize_vault(vault)
    server, url, token = create_companion_server(profile_path=profile_path, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        parsed_url = urlparse(url)
        conn = http.client.HTTPConnection(
            parsed_url.hostname or "127.0.0.1", parsed_url.port or 80, timeout=5
        )
        conn.request(
            "GET",
            "/api/state",
            headers={"X-Datacron-Token": token, "Origin": "https://evil.example"},
        )
        resp = conn.getresponse()
        assert resp.status == int(HTTPStatus.FORBIDDEN)
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_companion_preferences_readonly_and_strict_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client
    import threading
    from urllib.parse import urlparse

    from datacron.bootstrap import initialize_vault
    from datacron.companion.api import save_companion_preferences
    from datacron.companion.server import create_companion_server
    from datacron.companion.theme import WCAG_AA_TEXT_RATIO, verify_theme_wcag_aa
    from datacron.core.config import reset_settings_cache
    from datacron.core.durability import ReadOnlyModeError
    from datacron.core.policy import ENV_POLICY_FILE

    ratios = verify_theme_wcag_aa()
    assert ratios["btn_primary_text_on_accent"] >= WCAG_AA_TEXT_RATIO
    assert ratios["diff_add_on_surface"] >= WCAG_AA_TEXT_RATIO

    vault = tmp_path / "vault"
    initialize_vault(vault)
    profile_path = tmp_path / "companion.json"
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text("policy_version: 1\nforce_read_only: true\n", encoding="utf-8")
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(vault))
    monkeypatch.setenv("DATACRON_READ_PATHS", str(vault))
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()
    try:
        with pytest.raises(ReadOnlyModeError):
            asyncio.run(save_companion_preferences({"locale": "fr"}, profile_path=profile_path))

        server, url, token = create_companion_server(profile_path=profile_path, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            parsed_url = urlparse(url)
            conn = http.client.HTTPConnection(
                parsed_url.hostname or "127.0.0.1", parsed_url.port or 80, timeout=5
            )
            conn.request("GET", "/", headers={"X-Datacron-Token": token})
            home = conn.getresponse()
            home.read()
            csp = home.getheader("Content-Security-Policy") or ""
            assert "'unsafe-inline'" not in csp
            assert "style-src 'nonce-" in csp
            assert home.getheader("Referrer-Policy") == "no-referrer"

            payload = json.dumps({"locale": "fr"}).encode("utf-8")
            conn.request(
                "POST",
                "/api/preferences",
                body=payload,
                headers={"X-Datacron-Token": token, "Content-Type": "application/json"},
            )
            pref_resp = conn.getresponse()
            assert pref_resp.status == int(HTTPStatus.FORBIDDEN)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
    finally:
        reset_settings_cache()
