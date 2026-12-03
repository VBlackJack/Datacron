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
"""Regression tests covering all verified findings from the 2026-12-02 dev audit."""

from __future__ import annotations

import asyncio
import http.client
import importlib.util
import json
import re
import subprocess
import threading
from html.parser import HTMLParser
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from typer.testing import CliRunner

from datacron import secret_scan as scan_mod
from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.companion import ui as companion_ui
from datacron.companion.api import (
    companion_i18n_bundle,
    get_companion_history,
    run_companion_compaction,
    save_companion_topology,
)
from datacron.companion.inbox import (
    InboxError,
    list_companion_inbox,
    revert_companion_inbox,
    review_companion_inbox,
)
from datacron.companion.server import create_companion_server
from datacron.companion.ui import render_companion_html
from datacron.config_contract import (
    ConfigValidationError,
    write_companion_profile_cas,
    write_vault_config_cas,
)
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.durability import ReadOnlyModeError
from datacron.core.operation_log import OperationContext
from datacron.core.paths import PathConfinementError, sidecar_index_dir, sidecar_vault_config
from datacron.core.policy import ENV_POLICY_FILE, SystemPolicyError
from datacron.core.vault_writer import FilesystemVaultWriter
from datacron.demo import run_demo
from datacron.doctor import _new_pseudonymizer, _scrub_roots, build_support_bundle
from datacron.glossary import GlossaryImportError, import_glossary
from datacron.i18n import get_section
from datacron.mcp.security_manifest import MUTATING_TOOL_NAMES
from datacron.quality_check import run_quality_check
from datacron.secret_scan import scan_vault_secrets
from datacron.setup_wizard import ResetGuardError, SetupPlan, reset_user_state, run_setup
from datacron.stats import compute_vault_stats
from datacron.team_template import TeamTemplate, TeamTemplateError, load_team_template

_RUNNER = CliRunner()
_FAKE_SECRET = "hvs." + "A1B2C3D4E5F6G7H8I9J0K1L2"


def _seed_journaled_note(vault: Path, *, actor: str = "tester") -> tuple[str, str]:
    initialize_vault(vault)
    (vault / "_memory" / "facts").mkdir(parents=True, exist_ok=True)
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])
    writer = FilesystemVaultWriter(vault, settings)
    rel_path = "_memory/facts/sample.md"
    first = "# Title\n\nInitial text.\n"
    second = "# Title\n\nUpdated text.\n"
    asyncio.run(
        writer.write_note_atomic(
            rel_path,
            first,
            overwrite=False,
            operation=OperationContext(
                op="create",
                tool="create_note_ai",
                actor=actor,
                parameters={},
            ),
        )
    )
    asyncio.run(
        writer.write_note_atomic(
            rel_path,
            second,
            overwrite=True,
            operation=OperationContext(
                op="patch",
                tool="patch_note_section",
                actor=actor,
                parameters={},
            ),
        )
    )
    records = asyncio.run(writer.list_operations())
    return records[-1].operation_id, second


def _write_policy(tmp_path: Path, body: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_text(body, encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_path))
    reset_settings_cache()
    return policy_path


# --- F-01: POST /api/inbox/review enforces read_only / force_read_only ---


def test_f01_inbox_review_refused_under_read_only_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    op_id, _ = _seed_journaled_note(vault)
    profile = tmp_path / "companion.json"
    write_companion_profile_cas({"vault_path": str(vault), "enable_write": False}, path=profile)
    _write_policy(tmp_path, "policy_version: 1\nforce_read_only: true\n", monkeypatch)
    try:
        with pytest.raises(InboxError) as exc_info:
            asyncio.run(
                review_companion_inbox(
                    {"operation_id": op_id, "reviewed": True},
                    profile_path=profile,
                )
            )
        assert exc_info.value.http_status == HTTPStatus.FORBIDDEN
        assert not (vault / ".datacron" / "companion" / "review-state.json").exists()
    finally:
        reset_settings_cache()


# --- F-02: allowed_write_roots in config_contract/glossary/companion + setup --force ---


def test_f02_allowed_write_roots_and_force_read_only_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    approved_root = tmp_path / "approved"
    outside_vault = tmp_path / "outside"
    approved_root.mkdir()
    initialize_vault(outside_vault)

    csv_file = tmp_path / "terms.csv"
    csv_file.write_text("slo,service level objective\n", encoding="utf-8")

    _write_policy(
        tmp_path,
        f"policy_version: 1\nallowed_write_roots:\n  - {approved_root}\n",
        monkeypatch,
    )
    try:
        with pytest.raises(SystemPolicyError):
            write_vault_config_cas(
                outside_vault, {"excluded_folders": ["Tmp"]}, expect_absent=False
            )
        with pytest.raises(GlossaryImportError, match="allowed_write_roots"):
            import_glossary(outside_vault, csv_file)

        profile = tmp_path / "companion.json"
        new_outside = tmp_path / "new-outside"
        with pytest.raises(SystemPolicyError):
            asyncio.run(
                save_companion_topology(
                    {"profile": {"vault_path": str(new_outside)}},
                    profile_path=profile,
                )
            )
        assert not new_outside.exists()
    finally:
        reset_settings_cache()

    _write_policy(tmp_path, "policy_version: 1\nforce_read_only: true\n", monkeypatch)
    try:
        with pytest.raises(ValueError, match=r"read-only|système|entreprise"):
            asyncio.run(
                run_setup(
                    SetupPlan(
                        vault_path=outside_vault,
                        force=True,
                        read_only=True,
                        client="none",
                        build_index=False,
                    )
                )
            )
    finally:
        reset_settings_cache()


# --- F-03: Dual-Vault + --preset team-runbook ---


def test_f03_dual_vault_team_runbook_relocates_default_and_blocks_masked_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".cursor").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    docs = tmp_path / "docs"
    memory = tmp_path / "memory"
    docs.mkdir()
    memory.mkdir()
    # Pretend a previous run configured Dual-Vault in Cursor project scope at `docs`.
    cursor_dir = docs / ".cursor"
    cursor_dir.mkdir()
    (cursor_dir / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "datacron": {
                        "command": "datacron-mcp",
                        "args": [],
                        "env": {
                            "DATACRON_VAULT_ROOT": str(docs),
                            "DATACRON_MEMORY_ROOT": str(memory),
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    res = _RUNNER.invoke(
        app,
        [
            "setup",
            "--vault",
            str(docs),
            "--client",
            "cursor",
            "--scope",
            "project",
            "--preset",
            "team-runbook",
            "--no-index",
            "--yes",
        ],
    )
    assert res.exit_code == 0, res.output
    assert (memory / "_runbooks").is_dir()
    assert not (docs / "_runbooks").exists()

    with pytest.raises(ValueError, match=r"DATACRON_RUNBOOK_VAULT|runbook vault|memory vault"):
        asyncio.run(
            run_setup(
                SetupPlan(
                    vault_path=docs,
                    memory_vault_path=memory,
                    runbook_vault_path=docs / "_memory" / "nested",
                    client="none",
                    build_index=False,
                )
            )
        )


# --- F-04: Invalid VAULT.yaml resilience across stats/bundle/check/scan-secrets ---


def test_f04_invalid_vault_yaml_handled_cleanly_in_diagnostics(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    (vault / "note.md").write_text("# Hello\n\nSafe body.\n", encoding="utf-8")
    sidecar_vault_config(vault).write_text("vault_id: [broken\n", encoding="utf-8")

    stats = compute_vault_stats(vault)
    assert stats.vault_config_valid is False
    assert stats.total_notes == 1

    bundle = build_support_bundle(vault, clients=())
    assert bundle["stats"]["vault_config_valid"] is False

    scan = scan_vault_secrets(vault)
    assert ".datacron/VAULT.yaml" in scan.scan_errors

    check_res = _RUNNER.invoke(app, ["check", "--vault", str(vault), "--format", "json"])
    assert check_res.exit_code == 1
    payload = json.loads(check_res.stdout)
    assert "scan_errors" in payload["failed_gates"]
    assert "Traceback" not in check_res.output


# --- F-05, F-14, F-15, F-16, F-17, F-22: Companion UI / A11Y / i18n ---


class _HtmlElement:
    """One start tag of the rendered page, with the (tag, class) pairs that enclose it."""

    def __init__(
        self, tag: str, attrs: dict[str, str], ancestors: tuple[tuple[str, str], ...]
    ) -> None:
        self.tag = tag
        self.attrs = attrs
        self.ancestors = ancestors


class _HtmlCollector(HTMLParser):
    _VOID: frozenset[str] = frozenset(
        {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[_HtmlElement] = []
        self._open: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        self.elements.append(_HtmlElement(tag, values, tuple(self._open)))
        if tag not in self._VOID:
            self._open.append((tag, values.get("class", "")))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index][0] == tag:
                del self._open[index:]
                return


def _html_element_list(html: str) -> list[_HtmlElement]:
    collector = _HtmlCollector()
    collector.feed(html)
    collector.close()
    return collector.elements


def _html_elements(html: str) -> dict[str, _HtmlElement]:
    """Elements by id; a duplicated id is itself a defect, so it fails here."""
    by_id: dict[str, _HtmlElement] = {}
    for element in _html_element_list(html):
        element_id = element.attrs.get("id")
        if element_id is None:
            continue
        assert element_id not in by_id, f"duplicate id {element_id!r}"
        by_id[element_id] = element
    return by_id


def _css_rules(css: str) -> dict[str, dict[str, str]]:
    """Declarations of the innermost rule blocks, keyed by each single selector."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    rules: dict[str, dict[str, str]] = {}
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        for single in selector.split(","):
            declarations = rules.setdefault(" ".join(single.split()), {})
            for declaration in body.split(";"):
                name, separator, value = declaration.partition(":")
                if separator:
                    declarations[name.strip()] = value.strip()
    return rules


def _js_balanced_block(source: str, opening: int) -> str:
    """The text from the brace at ``opening`` to its match, skipping strings and comments."""
    assert source[opening] == "{"
    depth = 0
    quote: str | None = None
    index = opening
    while index < len(source):
        char = source[index]
        if quote is not None:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = None
        elif source.startswith("//", index):
            # An apostrophe in a comment must not open a string that runs past the block.
            newline = source.find("\n", index)
            index = len(source) if newline < 0 else newline
            continue
        elif source.startswith("/*", index):
            index = source.index("*/", index + 2) + 2
            continue
        elif char in "\"'`":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[opening : index + 1]
        index += 1
    raise AssertionError("unbalanced braces in the companion script")


def _js_function_body(source: str, name: str) -> str:
    match = re.search(rf"(?:async\s+)?function\s+{name}\s*\([^)]*\)\s*\{{", source)
    assert match is not None, f"function {name} is missing from the companion script"
    body = _js_balanced_block(source, match.end() - 1)
    # A body that ran past its own end would reach the next top-level declaration,
    # and a guard moved into that function would then still be found here.
    assert re.search(r"^(?:async\s+)?function\s", body, flags=re.MULTILINE) is None, name
    return body


def _js_block_after(source: str, header: str) -> str:
    start = source.find(header)
    assert start >= 0, f"{header!r} is missing"
    return _js_balanced_block(source, source.index("{", start + len(header) - 1))


def test_f05_f14_f15_f16_f17_f22_companion_ui_and_a11y_guarantees() -> None:
    html_en = render_companion_html("tok", i18n=companion_i18n_bundle("en"), lang="en")
    html_fr = render_companion_html("tok", i18n=companion_i18n_bundle("fr"), lang="fr")

    elements_en = _html_elements(html_en)
    elements_fr = _html_elements(html_fr)
    css = companion_ui._render_css()
    assert css in html_en
    css_rules = _css_rules(css)

    # F-15: Dark color-scheme and accessible placeholder contrast rule.
    assert css_rules[":root"]["color-scheme"] == "dark"
    for placeholder in ("input::placeholder", "textarea::placeholder"):
        assert css_rules[placeholder]["opacity"] == "1", placeholder

    # F-16: Live status on #status-message (not <footer>), focusable panels, min-width: 0.
    for elements in (elements_en, elements_fr):
        status = elements["status-message"]
        assert status.tag == "span"
        assert status.attrs.get("role") == "status"
        assert status.attrs.get("aria-live") == "polite"
        assert ("footer", "status-bar") in status.ancestors
    footers = [element for element in _html_element_list(html_en) if element.tag == "footer"]
    assert len(footers) == 1
    assert "role" not in footers[0].attrs
    assert "aria-live" not in footers[0].attrs
    for focusable in (".mono-box:focus-visible", ".diff-box:focus-visible"):
        assert css_rules[focusable]["outline"].startswith("2px solid"), focusable
    for grid_child in (".grid-4 > *", ".grid-2 > *"):
        assert css_rules[grid_child]["min-width"] == "0", grid_child
    for panel_id in (
        "vaults-output",
        "search-preview-box",
        "graph-output",
        "compact-output",
        "mcp-targets-box",
        "history-output",
        "doctor-output",
        "doctor-stats-output",
        "vault-cfg-errors",
    ):
        for elements in (elements_en, elements_fr):
            assert elements[panel_id].attrs.get("tabindex") == "0", panel_id

    # F-14: Label-in-Name for search inputs (via <label for>) and inbox buttons (EN & FR).
    for html, elements in ((html_en, elements_en), (html_fr, elements_fr)):
        element_list = _html_element_list(html)
        labelled = {element.attrs.get("for") for element in element_list if element.tag == "label"}
        for input_id in ("inp-search-query", "inp-search-folder"):
            assert input_id in labelled, input_id
            assert elements[input_id].tag == "input", input_id
        aria_keys = {element.attrs.get("data-i18n-aria") for element in element_list}
        assert "search.query_placeholder" not in aria_keys
        assert "search.folder_placeholder" not in aria_keys
    for bundle in (companion_i18n_bundle("en"), companion_i18n_bundle("fr")):
        inbox = bundle["inbox"]
        assert inbox["mark_reviewed"] in inbox["mark_reviewed_aria"]
        assert inbox["mark_unreviewed"] in inbox["mark_unreviewed_aria"]
        assert inbox["revert_button"] in inbox["revert_aria"]
        # F-17: Localized choices & compaction keys present in both bundles.
        assert "choices" in bundle
        assert bundle["choices"]["durability_best_effort"]
        assert bundle["vaults"]["sync_mode_incremental"]
        assert bundle["search"]["preview_source"]
        assert bundle["graph"]["compact_field_compacted_count"]

    # Check FR UI renders translated aria attributes cleanly.
    assert companion_i18n_bundle("fr")["inbox"]["revert_button"] in html_fr

    # F-05, F-16 focus restore & F-22 JS state guards. No JavaScript engine is available
    # to the suite, so each guard is pinned inside the function that must hold it, in the
    # script the page actually ships.
    script = companion_ui._JS_APP
    assert script in html_en
    run_action = _js_function_body(script, "runAction")
    assert 'const pendingText = origText ? origText + "..." : null;' in run_action
    assert "btn.textContent === pendingText" in run_action
    assert "activeEl.focus({ preventScroll: true })" in run_action
    vault_switch = _js_block_after(
        _js_function_body(script, "renderState"),
        "if (LAST_VAULT_KEY && vaultKey !== LAST_VAULT_KEY)",
    )
    for cache in ("STATS_CACHE", "GRAPH_CACHE", "HISTORY_CACHE"):
        assert f"{cache} = null;" in vault_switch, cache
    clear_search = _js_function_body(script, "clearSearch")
    assert 'document.getElementById("inp-search-folder").value = "";' in clear_search
    assert "selectEl.value = prevLang" in _js_function_body(script, "saveLanguage")
    download = _js_function_body(script, "downloadAuditExport")
    assert "window.setTimeout(() => URL.revokeObjectURL(url), 1000);" in download


# --- F-06: doctor reports warn when DATACRON_WRITE_PATHS is unset ---


def test_f06_doctor_warns_when_write_paths_unset(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    res = _RUNNER.invoke(app, ["doctor", "--vault", str(vault), "--json"])
    payload = json.loads(res.stdout)
    checks = {row["name"]: row for row in payload["checks"]}
    assert checks["write_boundary"]["status"] == "warn"
    assert checks["write_boundary"]["details"]["write_paths"] == []
    # The exit code follows the overall verdict, and a warning alone never fails it:
    # an "error" overall must come from a check that is itself in error.
    errors = sorted(name for name, row in checks.items() if row["status"] == "error")
    assert (payload["overall"] == "error") == bool(errors)
    assert res.exit_code == (1 if errors else 0), (res.exit_code, errors)


# --- F-07: broken policy.yaml does not block policy / template diagnostics ---


def test_f07_broken_policy_does_not_block_policy_or_template_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_policy(tmp_path, "policy_version: 999\n", monkeypatch)
    try:
        show_res = _RUNNER.invoke(app, ["policy", "show"])
        assert show_res.exit_code != 0
        assert "Invalid system policy" in show_res.output
        assert "Unsupported policy_version 999" in show_res.output
        assert "Traceback" not in show_res.output

        schema_res = _RUNNER.invoke(app, ["policy", "schema"])
        assert schema_res.exit_code == 0, schema_res.output
        assert "policy_version" in json.loads(schema_res.stdout)["properties"]

        tmpl_schema_res = _RUNNER.invoke(app, ["template", "schema"])
        assert tmpl_schema_res.exit_code == 0, tmpl_schema_res.output
        assert "template_version" in json.loads(tmpl_schema_res.stdout)["properties"]

        other_policy = tmp_path / "other-valid.yaml"
        other_policy.write_text("policy_version: 1\n", encoding="utf-8")
        val_res = _RUNNER.invoke(app, ["policy", "validate", str(other_policy), "--json"])
        assert val_res.exit_code == 0, val_res.output
        assert json.loads(val_res.stdout)["valid"] is True
    finally:
        reset_settings_cache()


# --- F-08: support bundle anonymization scrubs <home> and whitespace path tails ---


def test_f08_scrub_roots_hashes_home_and_whitespace_tails() -> None:
    sample = (
        "Failed at 'C:\\Users\\alice\\My Docs\\My Notes' and "
        "<home>/My Secret Dir/sub folder/creds.md while checking "
        "<vault>/Team Files/report.md failed."
    )
    scrubbed = _scrub_roots(sample, [("C:\\Users\\alice", "<home>")], _new_pseudonymizer())
    assert "My Docs" not in scrubbed
    assert "My Notes" not in scrubbed
    assert "My Secret Dir" not in scrubbed
    assert "creds.md" not in scrubbed
    assert "Team Files" not in scrubbed
    assert "report.md" not in scrubbed
    assert scrubbed.endswith(" failed.")


# --- F-09 & F-23: Companion HTTP errors, strict durability, state 403 & actor redaction ---


def test_f09_f23_companion_policy_errors_and_post_redaction_filtering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    secret_actor = f"bot-{_FAKE_SECRET}"
    op_id, _ = _seed_journaled_note(vault, actor=secret_actor)

    # Pre-create a historical revision holding a token so reverting hits SecretWriteBlockedError.
    hist_rel_path = "_memory/facts/secret-history.md"
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])
    writer = FilesystemVaultWriter(vault, settings)
    asyncio.run(
        writer.write_note_atomic(
            hist_rel_path,
            f"# Note\n\n{_FAKE_SECRET}\n",
            overwrite=False,
            operation=OperationContext(
                op="create", tool="create_note_ai", actor="tester", parameters={}
            ),
        )
    )
    asyncio.run(
        writer.write_note_atomic(
            hist_rel_path,
            "# Note\n\nCleaned.\n",
            overwrite=True,
            operation=OperationContext(
                op="patch", tool="patch_note_section", actor="tester", parameters={}
            ),
        )
    )
    sec_ops = [r for r in asyncio.run(writer.list_operations()) if r.rel_path == hist_rel_path]
    clean_hash = sec_ops[-1].after_hash

    profile = tmp_path / "companion.json"
    write_companion_profile_cas({"vault_path": str(vault), "enable_write": False}, path=profile)

    with pytest.raises(ReadOnlyModeError):
        asyncio.run(run_companion_compaction({"dry_run": False}, profile_path=profile))

    write_companion_profile_cas({"vault_path": str(vault), "enable_write": True}, path=profile)
    # Force DATACRON_WRITE_PATHS to another subfolder so _memory sits outside allowed writes.
    monkeypatch.setenv("DATACRON_WRITE_PATHS", str(vault / "_drafts"))
    reset_settings_cache()
    try:
        with pytest.raises(PathConfinementError):
            asyncio.run(run_companion_compaction({"dry_run": False}, profile_path=profile))
    finally:
        monkeypatch.delenv("DATACRON_WRITE_PATHS", raising=False)
        reset_settings_cache()

    # F-23: actor redaction in /api/history and post-redaction filtering in /api/inbox.
    history = asyncio.run(get_companion_history(profile_path=profile))
    assert all(_FAKE_SECRET not in str(row["actor"]) for row in history["operations"])

    inbox_probe = asyncio.run(
        list_companion_inbox({"unreviewed": False, "actor": secret_actor}, profile_path=profile)
    )
    assert inbox_probe["total"] == 0
    inbox_all = asyncio.run(list_companion_inbox({"unreviewed": False}, profile_path=profile))
    assert all(_FAKE_SECRET not in str(row["actor"]) for row in inbox_all["operations"])
    assert any(row["operation_id"] == op_id for row in inbox_all["operations"])

    policy_file = _write_policy(
        tmp_path,
        "policy_version: 1\nblock_secret_writes: true\nrequire_strict_durability: true\n",
        monkeypatch,
    )
    try:
        # F-09: save_companion_topology rejects non-strict durability under strict policy.
        with pytest.raises(ConfigValidationError):
            asyncio.run(
                save_companion_topology(
                    {"profile": {"vault_path": str(vault), "durability": "best-effort"}},
                    profile_path=profile,
                )
            )
        # F-09: revert of secret revision returns HTTP 403 instead of 500.
        with pytest.raises(InboxError) as revert_exc:
            asyncio.run(
                revert_companion_inbox(
                    {"operation_id": sec_ops[-1].operation_id, "expected_hash": clean_hash},
                    profile_path=profile,
                )
            )
        assert revert_exc.value.http_status == HTTPStatus.FORBIDDEN

        # F-23: GET /api/state returns HTTP 403 when system policy fails to load.
        policy_file.write_text("policy_version: 999\n", encoding="utf-8")
        reset_settings_cache()
        server, url, token = create_companion_server(profile_path=profile, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            parsed = urlparse(url)
            conn = http.client.HTTPConnection(
                parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=5
            )
            conn.request("GET", "/api/state", headers={"X-Datacron-Token": token})
            resp = conn.getresponse()
            assert resp.status == int(HTTPStatus.FORBIDDEN)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
    finally:
        reset_settings_cache()


# --- F-10, F-11, F-12: setup subset allowed_write_roots, preset conflicts & error capture ---


def test_f10_f11_f12_setup_subset_write_roots_preset_conflicts_and_os_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _write_policy(
        tmp_path,
        f"policy_version: 1\nallowed_write_roots:\n  - {vault / '_memory'}\n",
        monkeypatch,
    )
    try:
        res = _RUNNER.invoke(
            app,
            [
                "setup",
                "--vault",
                str(vault),
                "--client",
                "none",
                "--no-index",
                "--enable-write",
                "--yes",
            ],
        )
        assert res.exit_code == 0, res.output
    finally:
        reset_settings_cache()

    # F-11: Conflicting preset options fail eagerly and in TeamTemplate.
    bad_ro = _RUNNER.invoke(
        app,
        [
            "setup",
            "--vault",
            str(vault),
            "--preset",
            "enterprise-readonly",
            "--write-path",
            str(vault),
        ],
    )
    assert bad_ro.exit_code != 0
    bad_team = _RUNNER.invoke(
        app,
        ["setup", "--vault", str(vault), "--preset", "team-runbook", "--no-write"],
    )
    assert bad_team.exit_code != 0

    with pytest.raises(ValueError, match="enterprise-readonly"):
        TeamTemplate(name="bad", preset="enterprise-readonly", read_only=False)
    with pytest.raises(ValueError, match="team-runbook"):
        TeamTemplate(name="bad", preset="team-runbook", enable_write=False)

    # F-12: OSError during run_setup prints clean error without traceback.
    def _boom(_plan: SetupPlan) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr("datacron.cli.run_setup", _boom)
    err_res = _RUNNER.invoke(
        app,
        ["setup", "--vault", str(vault), "--client", "none", "--no-index", "--yes"],
    )
    assert err_res.exit_code != 0
    assert "Traceback" not in err_res.output


# --- F-13: bounded read_bytes, single-pass quality_check & detail redaction ---


def test_f13_bounded_secret_scan_and_redacted_quality_error_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    big_note = vault / "huge.md"
    big_note.write_bytes(b"# Big\n" + b"a" * 2048)

    monkeypatch.setattr(scan_mod, "MAX_SECRET_SCAN_BYTES", 256)
    scan_rep = scan_vault_secrets(vault)
    assert "huge.md" in scan_rep.scan_errors

    bad_note = vault / "broken.bin.md"
    bad_note.write_bytes(b"\xff\xfe\xfd")
    cfg = sidecar_vault_config(vault)
    cfg.write_text(f"secret_hint: '{_FAKE_SECRET}'\n", encoding="utf-8")
    read_calls = 0
    orig_read = scan_mod.read_bounded_note_bytes

    def _counting_read(path: Path, max_bytes: int | None = None) -> bytes | None:
        nonlocal read_calls
        read_calls += 1
        return orig_read(path, max_bytes)

    monkeypatch.setattr("datacron.quality_check.read_bounded_note_bytes", _counting_read)
    qc = run_quality_check(vault)
    assert read_calls == 2
    serialized = json.dumps(qc.to_dict())
    assert _FAKE_SECRET not in serialized


# --- F-18, F-26: Installer build scripts & payload validation ---


def test_f18_f26_installer_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location(
        "dc_win_build_installer", Path("packaging/windows/build_installer.py")
    )
    assert spec is not None
    assert spec.loader is not None
    win_builder: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(win_builder)

    ps1 = Path("scripts/build_installer.ps1").read_text(encoding="utf-8")
    assert '[string]$Python = ""' in ps1
    assert 'Join-Path $RepoRoot ".venv\\Scripts\\python.exe"' in ps1
    assert '$ErrorActionPreference = "Continue"' in ps1
    assert "[Console]::Error.WriteLine(" in ps1

    with pytest.raises(win_builder.InstallerBuildError, match="reserved version define"):
        win_builder._validate_additional_iscc_arguments(["-DAppVersion=2026.0101.00"])

    fake_exe = tmp_path / "datacron.exe"
    fake_exe.write_bytes(b"MZ")

    def _timeout(*_args: object, **_kwargs: object) -> Any:
        raise subprocess.TimeoutExpired(cmd="datacron.exe", timeout=30)

    monkeypatch.setattr(win_builder.subprocess, "run", _timeout)
    with pytest.raises(win_builder.InstallerBuildError, match="Could not execute"):
        win_builder.validate_payload(fake_exe, "2026.1202.00")


# --- F-19 & F-28: Documentation parity & accuracy ---


def test_f19_f28_security_faq_and_operational_docs_match_runtime() -> None:
    sec_en = Path("docs/en/security-boundary.md").read_text(encoding="utf-8")
    sec_fr = Path("docs/fr/security-boundary.md").read_text(encoding="utf-8")
    assert "`revert_note` inspect target" in sec_en
    assert "`revert_note` inspectent le contenu cible" in sec_fr
    assert "per-response Content Security Policy nonce" in sec_en
    assert "nonce CSP par réponse" in sec_fr

    faq_en = Path("docs/en/faq.md").read_text(encoding="utf-8")
    faq_fr = Path("docs/fr/faq.md").read_text(encoding="utf-8")
    assert "/PRESET=team-runbook" in faq_en
    assert "/PRESET=team-runbook" in faq_fr

    ops_en = Path("docs/en/operational-health.md").read_text(encoding="utf-8")
    ops_fr = Path("docs/fr/operational-health.md").read_text(encoding="utf-8")
    for tool_name in sorted(MUTATING_TOOL_NAMES):
        assert tool_name in ops_en
        assert tool_name in ops_fr


# --- F-20, F-21, F-24, F-25, F-27: P3 fixes ---


def test_f20_f21_f24_f25_f27_p3_remediations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # F-20: protocol.py avoids import-time t() constants and resolves localized strings dynamically.
    from datacron.installers import protocol as proto_mod

    assert not hasattr(proto_mod, "_CURSOR_MANUAL_INSTRUCTIONS")
    assert not hasattr(proto_mod, "_CLAUDE_DESKTOP_MANUAL_INSTALL")
    assert get_section("cli", locale="en")

    # F-21: glossary strict YAML/JSON duplicate keys and accurate --replace added/updated counts.
    vault = tmp_path / "vault"
    initialize_vault(vault)
    dup_json = tmp_path / "dup.json"
    dup_json.write_text('{"api": ["one"], "api": ["two"]}', encoding="utf-8")
    with pytest.raises(GlossaryImportError, match="duplicate JSON"):
        import_glossary(vault, dup_json)

    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text("api:\n  - one\napi:\n  - two\n", encoding="utf-8")
    with pytest.raises(GlossaryImportError, match="duplicate"):
        import_glossary(vault, dup_yaml)

    base_csv = tmp_path / "base.csv"
    base_csv.write_text(
        "slo,service level objective\nsli,service level indicator\n", encoding="utf-8"
    )
    import_glossary(vault, base_csv)

    same_and_new_csv = tmp_path / "replace.csv"
    same_and_new_csv.write_text(
        "slo,service level objective\nmttr,mean time to recover\n", encoding="utf-8"
    )
    rep_res = import_glossary(vault, same_and_new_csv, replace=True)
    # Bidirectional normalization adds "mttr" and "mean time to recover"; unchanged "slo" stays 0.
    assert rep_res.added_terms == 2
    assert rep_res.updated_terms == 0

    # F-24: demo --keep-dir leaves dir absent when policy blocks demo.
    keep_target = tmp_path / "demo-keep"
    _write_policy(tmp_path, "policy_version: 1\nforce_read_only: true\n", monkeypatch)
    try:
        with pytest.raises(ValueError, match="datacron demo"):
            run_demo(keep_dir=keep_target)
        assert not keep_target.exists()
    finally:
        reset_settings_cache()

    # F-25: reset_user_state refuses links inside .datacron/index without traversing them.
    idx_dir = sidecar_index_dir(vault)
    nested_link = idx_dir / "nested-link"
    idx_dir.mkdir(parents=True, exist_ok=True)
    nested_link.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "datacron.setup_wizard._is_linked_path",
        lambda candidate, **_kwargs: Path(candidate) == nested_link,
    )
    with pytest.raises(ResetGuardError, match="symlink or reparse point"):
        reset_user_state(vault)
    assert nested_link.exists()

    # F-27: team_template UTF-8 BOM, ValidationError redaction & doctor foreign root isolation.
    bom_tmpl = tmp_path / "bom-template.yaml"
    bom_tmpl.write_bytes(b"\xef\xbb\xbf" + b"template_version: 1\nname: Team\n")
    loaded = load_team_template(bom_tmpl)
    assert loaded.name == "Team"

    bad_tmpl = tmp_path / "bad-template.yaml"
    bad_tmpl.write_text(
        f"template_version: 1\nname: Team\npreset: {_FAKE_SECRET}\n", encoding="utf-8"
    )
    with pytest.raises(TeamTemplateError) as tmpl_exc:
        load_team_template(bad_tmpl)
    assert _FAKE_SECRET not in str(tmpl_exc.value)

    env_vault = tmp_path / "env-vault"
    env_mem = tmp_path / "env-memory"
    other_vault = tmp_path / "other-vault"
    initialize_vault(other_vault)
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(env_vault))
    monkeypatch.setenv("DATACRON_MEMORY_ROOT", str(env_mem))
    _write_policy(tmp_path, "policy_version: 99\n", monkeypatch)
    try:
        from datacron.cli import _bind_cli_vault

        bound_root, fallback_settings = _bind_cli_vault(
            other_vault, None, allow_policy_error=True, default_empty_write_paths=False
        )
        assert bound_root == other_vault.resolve()
        assert fallback_settings.memory_root is None
    finally:
        reset_settings_cache()
