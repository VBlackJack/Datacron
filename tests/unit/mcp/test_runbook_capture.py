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
"""runbook_capture files a fact in its runbook, inside its own write boundary only."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from datacron.core.config import RunbooksConfig, Settings
from datacron.core.runbook_scope import RunbookScopeError, runbook_vault_folder
from datacron.core.vault_writer import WriteConflictError
from datacron.core.write_request import ReplayedWriteError
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.reconcile import reconcile
from datacron.mcp.server import DatacronApp, build_app, create_server
from datacron.mcp.tools import _append_journal_impl
from datacron.mcp.tools.runbook import _runbook_capture_impl
from datacron.mcp.tools.session import session_context
from datacron.organization.runbook_entries import render_entry
from datacron.organization.runbooks import RunbookRoutingError, resolve_runbook

_DAY = "2026-10-20"
_RUNBOOK = "Ops/mail-runbook"
_TROUBLESHOOTING = f"{_RUNBOOK}/50-troubleshooting.md"
_VARIABLES = f"{_RUNBOOK}/90-variables.md"
_ARCHITECTURE = f"{_RUNBOOK}/00-architecture.md"
# Pinned so session_context has sources to fit; measured: 1800 tokens hold one
# truncated source and no room for the pointer, 3000 hold both sources and it.
_PINNED = [_TROUBLESHOOTING, _VARIABLES]
_TROUBLESHOOTING_TEXT = (
    "# Troubleshooting\n\nState: written.\n\n## Symptom: A client stops receiving mail\n\n"
    "**Cause.** Relay allow list.\n\n**Fix.** Add the host name.\n\nmeasured 2026-09-01\n"
)
_VARIABLES_TEXT = (
    "# Variables\n\n## Servers\n\n| Placeholder | Meaning | On site |\n|---|---|---|\n"
    "| `<UPSTREAM>` | Primary mail server | `srv-a01` |\n"
)
_ARCHITECTURE_TEXT = (
    "---\ntitle: Architecture\nupdated: 2026-09-01T00:00:00+00:00\n---\n# Architecture\n"
)
_RUNBOOKS: dict[str, Any] = {
    "templates": {
        "infra": {
            "language": "en",
            "readme": "README",
            "observation_label": "On site",
            "roles": {
                "architecture": {"stem": "00-architecture", "match": r"^\d{2}-architecture$"},
                "troubleshooting": {
                    "stem": "50-troubleshooting",
                    "match": r"^\d{2}-troubleshooting$",
                    "title": "Troubleshooting",
                },
                "escalation": {
                    "stem": "60-escalation",
                    "match": r"^\d{2}-.*escalation$",
                    "title": "Escalation",
                },
                "variables": {"stem": "90-variables", "match": r"^\d{2}-variables$"},
            },
            "labels": {
                "symptom": "Symptom",
                "cause": "Cause",
                "fix": "Fix",
                "not_captured": "Not captured",
                "update": "Update",
                "placeholder": "Placeholder",
                "meaning": "Meaning",
                "value": "On site",
                "skeleton": "Not captured yet.",
                "readme_title": "{slug} runbook",
                "documents": "Documents",
            },
            "routing": {
                "error_fix": "troubleshooting",
                "server": "variables",
                "contact": "escalation",
                "fact": "architecture",
            },
        }
    },
}
_ORGANIZATION: dict[str, Any] = {
    "scope": "_memory",
    "rules": [{"tag": "type/fact", "folder": "_memory/facts"}],
    "tags": {
        "placement_namespace": "type",
        "subject_namespace": "project",
        "subjects": ["project/mail", "project/dns"],
    },
}
_TRACE = re.compile(r"(?i)\b(?:origin|confidence|ai|assistant|claude|session)\b")


def _write(vault: Path, rel_path: str, text: str) -> None:
    path = vault / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


async def _open(
    vault: Path,
    *,
    runbook_write: bool = True,
    runbooks: dict[str, Any] | None = None,
    runbook_vault: Path | None = None,
    **overrides: Any,
) -> AsyncIterator[DatacronApp]:
    config_path = vault / ".datacron" / "VAULT.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    document: dict[str, Any] = (
        yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if config_path.exists()
        else {}
    )
    document.update(runbooks=runbooks or _RUNBOOKS, organization=_ORGANIZATION)
    config_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    _write(vault, _TROUBLESHOOTING, _TROUBLESHOOTING_TEXT)
    _write(vault, _VARIABLES, _VARIABLES_TEXT)
    _write(vault, _ARCHITECTURE, _ARCHITECTURE_TEXT)
    (vault / _RUNBOOK / "confluence-source").mkdir()
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault / "_memory"],
        runbook_vault=(runbook_vault or vault / "Ops") if runbook_write else None,
        vault_root=vault,
        **overrides,
    )
    store = SQLiteFTS5Store()
    await store.open(vault / ".datacron" / "index" / "datacron.db")
    try:
        yield build_app(settings=settings, vault_root=vault, chunker=MarkdownChunker(), store=store)
    finally:
        await store.close()


@pytest.fixture
async def app(tmp_vault: Path) -> AsyncIterator[DatacronApp]:
    async for opened in _open(tmp_vault):
        yield opened


async def _capture(app: DatacronApp, kind: str, evidence: str = "measured", **kwargs: Any) -> Any:
    subject = kwargs.pop("subject", "mail")
    return await _runbook_capture_impl(
        app,
        subject=subject,
        kind=kind,
        evidence=evidence,
        source=kwargs.pop("source", "incident 2026-10-20"),
        fields=kwargs.pop("fields"),
        observed_on=kwargs.pop("observed_on", _DAY),
        **kwargs,
    )


def _read(app: DatacronApp, rel_path: str) -> str:
    return (app.vault_root / rel_path).read_bytes().decode("utf-8")


# --- registration -------------------------------------------------------------


async def test_the_tool_is_offered_only_when_runbooks_and_their_write_paths_exist(
    tmp_vault: Path, tmp_path: Path
) -> None:
    async for configured in _open(tmp_vault):
        assert "runbook_capture" in {
            tool.name for tool in await create_server(configured).list_tools()
        }
    bare = tmp_path / "bare"
    bare.mkdir()
    plain = build_app(settings=Settings(read_paths=[bare], vault_root=bare), vault_root=bare)
    assert "runbook_capture" not in {tool.name for tool in await create_server(plain).list_tools()}


@pytest.mark.parametrize(
    ("runbook_write", "overrides"),
    [(True, {"read_only": True}), (True, {"tool_profile": "essential"})],
)
async def test_the_tool_is_absent_on_a_read_only_server_and_in_essential(
    tmp_vault: Path, runbook_write: bool, overrides: dict[str, Any]
) -> None:
    async for opened in _open(tmp_vault, runbook_write=runbook_write, **overrides):
        names = {tool.name for tool in await create_server(opened).list_tools()}
        assert "runbook_capture" not in names


# --- writes --------------------------------------------------------------------


async def test_a_new_symptom_is_appended_without_adding_frontmatter(app: DatacronApp) -> None:
    receipt = await _capture(
        app,
        "error_fix",
        fields={
            "symptom": "Queue stalls with error 451",
            "cause": "Relay service stopped",
            "fix": "Start the relay service",
        },
    )

    assert receipt["action"] == "appended", receipt
    assert receipt["written"] is True
    assert receipt["indexed"] is True
    assert receipt["operation_id"]
    text = _read(app, _TROUBLESHOOTING)
    assert text.startswith("# Troubleshooting\n")
    assert text.endswith(
        "## Symptom: Queue stalls with error 451\n\n**Cause.** Relay service stopped\n\n"
        "**Fix.** Start the relay service\n\nmeasured 2026-10-20\n"
    )
    assert not _TRACE.search(text)


async def test_the_same_fact_on_another_day_is_skipped_and_nothing_is_written(
    app: DatacronApp,
) -> None:
    before = _read(app, _TROUBLESHOOTING)

    receipt = await _capture(
        app,
        "error_fix",
        "said",
        fields={
            "symptom": "A client stops receiving mail",
            "cause": "Relay allow list.",
            "fix": "Add the host name.",
        },
    )

    assert (receipt["action"], receipt["written"]) == ("duplicate_skipped", False)
    assert _read(app, _TROUBLESHOOTING) == before


async def test_a_known_symptom_with_a_new_fix_is_updated_not_duplicated(app: DatacronApp) -> None:
    receipt = await _capture(
        app,
        "error_fix",
        fields={"symptom": "a client stops receiving mail", "fix": "Also flush the relay queue"},
    )

    text = _read(app, _TROUBLESHOOTING)
    assert receipt["action"] == "updated", receipt
    assert text.count("## Symptom:") == 1
    assert "**Fix.** Add the host name." in text
    assert (
        "**Update, 2026-10-20.** **Cause.** Not captured **Fix.** Also flush the relay queue "
        "(measured 2026-10-20)" in text
    )


async def test_a_variable_row_is_replaced_in_place(app: DatacronApp) -> None:
    receipt = await _capture(
        app,
        "server",
        fields={
            "placeholder": "<UPSTREAM>",
            "meaning": "Primary mail server",
            "value": "srv-a02",
            "heading": "Servers",
        },
    )

    text = _read(app, _VARIABLES)
    assert receipt["action"] == "updated", receipt
    assert "| `<UPSTREAM>` | Primary mail server | `srv-a02` (measured 2026-10-20) |\n" in text
    assert "srv-a01" not in text


async def test_a_variable_row_wider_than_its_table_is_refused_and_the_file_is_untouched(
    app: DatacronApp,
) -> None:
    narrow = (
        "# Variables\n\n## Servers\n\n| Placeholder | Meaning |\n|---|---|\n"
        "| `<UPSTREAM>` | Primary |\n"
    )
    _write(app.vault_root, _VARIABLES, narrow)

    fields = {
        "placeholder": "<UPSTREAM>",
        "meaning": "Primary mail server",
        "value": "srv-a02",
        "heading": "Servers",
    }
    before = (app.vault_root / _VARIABLES).read_bytes()

    receipt = await _capture(app, "server", fields=fields)

    assert "2-column table" in receipt["error"]["message"], receipt
    assert receipt["error"]["type"] == "TableShapeError"
    assert receipt["error"].get("code") == "table_shape_mismatch"
    assert _read(app, _VARIABLES) == narrow

    planned = await _capture(app, "server", fields=fields, dry_run=True)

    assert planned["error"]["type"] == "TableShapeError", planned
    assert (app.vault_root / _VARIABLES).read_bytes() == before


async def test_a_new_file_is_created_with_its_title_and_no_frontmatter(app: DatacronApp) -> None:
    receipt = await _capture(
        app,
        "contact",
        "said",
        fields={
            "name": "Network team",
            "role": "firewall",
            "channel": "ticket queue",
            "heading": "Contacts",
        },
    )

    assert receipt["action"] == "created", receipt
    assert receipt["rel_path"] == f"{_RUNBOOK}/60-escalation.md"
    assert _read(app, receipt["rel_path"]) == (
        "# Escalation\n\n## Contacts\n\n"
        "- **Network team**, firewall: ticket queue. said 2026-10-20\n"
    )


async def test_a_project_without_runbook_is_refused_unless_creation_is_asked(
    app: DatacronApp,
) -> None:
    receipt = await _capture(
        app, "error_fix", subject="billing", fields={"symptom": "s", "fix": "f"}
    )

    assert "create_runbook=true" in receipt["error"]["message"], receipt
    assert not (app.vault_root / "Ops/billing-runbook").exists()


async def test_creating_a_runbook_scaffolds_it_from_the_template(app: DatacronApp) -> None:
    """The project named in the conversation gets its folder, files and README."""
    receipt = await _capture(
        app,
        "error_fix",
        "unverified",
        subject="Billing",
        create_runbook=True,
        fields={"symptom": "Invoices are late", "fix": "Restart the batch"},
    )

    runbook = "Ops/billing-runbook"
    assert receipt["rel_path"] == f"{runbook}/50-troubleshooting.md", receipt
    assert (receipt["action"], receipt["runbook_created"]) == ("created", True)
    assert sorted(receipt["scaffold"]) == [f"{runbook}/60-escalation.md", f"{runbook}/README.md"]
    assert _read(app, receipt["rel_path"]) == (
        "# Troubleshooting\n\n## Symptom: Invoices are late\n\n**Cause.** Not captured\n\n"
        "**Fix.** Restart the batch\n\nunverified 2026-10-20\n"
    )
    assert _read(app, f"{runbook}/60-escalation.md") == "# Escalation\n\nNot captured yet.\n"
    assert _read(app, f"{runbook}/README.md") == (
        "# billing runbook\n\n## Documents\n\n"
        "- [50-troubleshooting.md](50-troubleshooting.md): Troubleshooting\n"
        "- [60-escalation.md](60-escalation.md): Escalation\n"
    )
    for name in ("README.md", "50-troubleshooting.md", "60-escalation.md"):
        text = _read(app, f"{runbook}/{name}")
        assert not text.startswith("---")
        assert not _TRACE.search(text)


async def test_a_dry_run_of_a_creation_lists_the_scaffold_and_writes_nothing(
    app: DatacronApp,
) -> None:
    plan = await _capture(
        app,
        "error_fix",
        subject="billing",
        create_runbook=True,
        dry_run=True,
        fields={"symptom": "s", "fix": "f"},
    )

    assert (plan["action"], plan["written"], plan["runbook_created"]) == ("created", False, True)
    assert "Ops/billing-runbook/README.md" in plan["scaffold"]
    assert not (app.vault_root / "Ops/billing-runbook").exists()


async def test_a_new_runbook_needs_its_scaffold_labels(tmp_vault: Path) -> None:
    template = dict(_RUNBOOKS["templates"]["infra"])
    template["labels"] = {
        key: value
        for key, value in template["labels"].items()
        if key not in {"skeleton", "readme_title", "documents"}
    }
    async for opened in _open(tmp_vault, runbooks={"templates": {"infra": template}}):
        receipt = await _capture(
            opened,
            "error_fix",
            subject="billing",
            create_runbook=True,
            fields={"symptom": "s", "fix": "f"},
        )

        assert "declares no label 'skeleton'" in receipt["error"]["message"], receipt
        assert not (tmp_vault / "Ops/billing-runbook").exists()


async def test_a_role_without_title_cannot_create_its_file(app: DatacronApp) -> None:
    (app.vault_root / _VARIABLES).unlink()

    receipt = await _capture(
        app,
        "server",
        fields={"placeholder": "<X>", "meaning": "m", "value": "v", "heading": "Servers"},
    )

    assert "declares no title" in receipt["error"]["message"]
    assert not (app.vault_root / _VARIABLES).exists()


async def test_a_measured_capture_refreshes_last_verified_of_a_file_that_has_frontmatter(
    app: DatacronApp,
) -> None:
    receipt = await _capture(app, "fact", fields={"heading": "Forest", "fact": "Schema version 88"})

    text = _read(app, _ARCHITECTURE)
    assert receipt["action"] == "appended", receipt
    assert "last_verified: '2026-10-20'" in text or "last_verified: 2026-10-20" in text
    assert "origin" not in text
    assert "confidence" not in text
    assert "> **On site, 2026-10-20.** Schema version 88 (measured 2026-10-20)" in text


async def test_an_unverified_capture_leaves_last_verified_alone(app: DatacronApp) -> None:
    await _capture(app, "fact", "unverified", fields={"heading": "Forest", "fact": "Two sites"})

    assert "last_verified" not in _read(app, _ARCHITECTURE)


async def test_dry_run_returns_the_plan_and_writes_nothing(app: DatacronApp) -> None:
    before = _read(app, _TROUBLESHOOTING)

    plan = await _capture(app, "error_fix", fields={"symptom": "New one", "fix": "x"}, dry_run=True)

    assert plan["dry_run"] is True
    assert (plan["action"], plan["written"], plan["role"]) == ("appended", False, "troubleshooting")
    assert _read(app, _TROUBLESHOOTING) == before


async def test_a_secret_is_refused_and_the_file_is_untouched(app: DatacronApp) -> None:
    before = _read(app, _TROUBLESHOOTING)

    receipt = await _capture(
        app, "error_fix", fields={"symptom": "Login fails", "fix": "Use password=Hunter2Hunter2"}
    )

    assert "looks like a secret" in receipt["error"]["message"]
    assert "Hunter2" not in str(receipt)
    assert _read(app, _TROUBLESHOOTING) == before


async def test_a_retry_with_the_same_request_id_replays_the_receipt(app: DatacronApp) -> None:
    fields = {"symptom": "Disk full", "fix": "Run the cleanup"}
    first = await _capture(app, "error_fix", fields=fields, request_id="rb-1")
    second = await _capture(app, "error_fix", fields=fields, request_id="rb-1")

    assert second["replayed"] is True
    assert second["operation_id"] == first["operation_id"]
    assert _read(app, _TROUBLESHOOTING).count("## Symptom: Disk full") == 1


# --- boundaries -----------------------------------------------------------------


async def test_the_generic_writers_still_cannot_write_a_runbook(app: DatacronApp) -> None:
    refused = await _append_journal_impl(
        app, rel_path=_TROUBLESHOOTING, heading="Notes", entry="- x"
    )

    assert "error" in refused
    assert "Notes" not in _read(app, _TROUBLESHOOTING)


async def test_a_runbook_vault_outside_the_served_vault_disables_the_capture(
    tmp_vault: Path, tmp_path: Path
) -> None:
    async for opened in _open(tmp_vault, runbook_vault=tmp_path / "elsewhere"):
        assert opened.runbook_writer is None
        names = {tool.name for tool in await create_server(opened).list_tools()}
        assert "runbook_capture" not in names


async def test_a_protected_path_inside_the_runbook_vault_is_refused_by_the_writer(
    tmp_vault: Path,
) -> None:
    protected = {**_RUNBOOKS, "protected_paths": ["mail-runbook/50-troubleshooting.md"]}
    async for opened in _open(tmp_vault, runbooks=protected):
        before = _read(opened, _TROUBLESHOOTING)

        receipt = await _capture(opened, "error_fix", fields={"symptom": "s", "fix": "f"})

        assert "in a protected path" in receipt["error"]["message"], receipt
        assert _read(opened, _TROUBLESHOOTING) == before


@pytest.mark.parametrize(
    ("kwargs", "fragment"),
    [
        ({"subject": "mai"}, "names no existing runbook"),
        ({"target_role": "build"}, "not declared"),
        ({"observed_on": "2999-01-01"}, "must not be in the future"),
        ({"source": "  "}, "source must not be empty"),
    ],
)
async def test_refusals_say_what_to_send_instead(
    app: DatacronApp, kwargs: dict[str, Any], fragment: str
) -> None:
    receipt = await _capture(app, "error_fix", fields={"symptom": "s", "fix": "f"}, **kwargs)

    assert fragment in receipt["error"]["message"], receipt


async def test_observed_on_accepts_the_day_after_the_utc_date(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("datacron.mcp.tools.runbook._today", lambda: date(2026, 10, 20))

    receipt = await _capture(
        app, "error_fix", fields={"symptom": "s", "fix": "f"}, observed_on="2026-10-21"
    )

    assert "error" not in receipt, receipt
    assert receipt["written"] is True, receipt
    assert "2026-10-21" in _read(app, _TROUBLESHOOTING)


async def test_observed_on_two_days_ahead_is_refused(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("datacron.mcp.tools.runbook._today", lambda: date(2026, 10, 20))
    before = (app.vault_root / _TROUBLESHOOTING).read_bytes()

    receipt = await _capture(
        app, "error_fix", fields={"symptom": "s", "fix": "f"}, observed_on="2026-10-22"
    )

    assert "must not be in the future" in receipt["error"]["message"], receipt
    assert (app.vault_root / _TROUBLESHOOTING).read_bytes() == before


async def test_observed_on_defaults_to_the_utc_date(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("datacron.mcp.tools.runbook._today", lambda: date(2026, 10, 20))

    receipt = await _capture(
        app, "error_fix", fields={"symptom": "s", "fix": "f"}, observed_on=None
    )

    assert receipt["written"] is True, receipt
    assert "2026-10-20" in _read(app, _TROUBLESHOOTING)


# --- session_context ------------------------------------------------------------


async def test_session_context_points_at_an_existing_runbook(app: DatacronApp) -> None:
    result = await session_context(app, subject="mail")

    assert result["runbook"] == {"path": _RUNBOOK, "language": "en"}


async def test_session_context_adds_no_pointer_for_a_subject_without_runbook(
    app: DatacronApp,
) -> None:
    assert "runbook" not in await session_context(app, subject="project/dns")
    assert "runbook" not in await session_context(app, subject="nothing-like-it")


@pytest.mark.parametrize("budget", [1650, 1800, 2000, 3000, 8000])
async def test_the_pointer_never_costs_a_source(app: DatacronApp, budget: int) -> None:
    """Sources are fitted first; the pointer only takes room that is left."""
    with_pointer = await session_context(app, subject="mail", max_tokens=budget, note_paths=_PINNED)
    object.__setattr__(app, "runbooks", None)
    without = await session_context(app, subject="mail", max_tokens=budget, note_paths=_PINNED)

    assert "error" not in with_pointer
    assert with_pointer["sources"] == without["sources"]
    assert with_pointer["omitted"] == without["omitted"]


async def test_a_budget_that_only_holds_the_sources_drops_the_pointer(app: DatacronApp) -> None:
    tight = await session_context(app, subject="mail", max_tokens=1800, note_paths=_PINNED)

    assert "error" not in tight
    assert tight["sources"]
    assert "runbook" not in tight


# --- default runbook vault: _runbooks beside _memory -------------------------------


async def test_without_a_setting_runbooks_go_to_runbooks_beside_memory(tmp_vault: Path) -> None:
    async for opened in _open(tmp_vault, runbook_write=False):
        receipt = await _capture(
            opened,
            "error_fix",
            "unverified",
            subject="billing",
            create_runbook=True,
            fields={"symptom": "Invoices are late", "fix": "Restart the batch"},
        )

        assert opened.runbook_vault == (tmp_vault / "_runbooks").resolve()
        assert receipt["rel_path"] == "_runbooks/billing-runbook/50-troubleshooting.md", receipt
        assert (tmp_vault / "_runbooks/billing-runbook/50-troubleshooting.md").is_file()


async def _dual_vault_app(tmp_path: Path) -> AsyncIterator[DatacronApp]:
    docs = tmp_path / "docs"
    memory = tmp_path / "memory"
    (docs / "_runbooks" / "billing-runbook").mkdir(parents=True)
    # Masked by the memory vault: neither read, indexed nor written.
    (docs / "_runbooks" / "billing-runbook" / "old.md").write_text(
        "# Old\n\nInvoices from the docs vault.\n", encoding="utf-8"
    )
    (memory / "_memory").mkdir(parents=True)
    (memory / ".datacron").mkdir()
    (memory / ".datacron" / "VAULT.yaml").write_text(
        yaml.safe_dump({"runbooks": _RUNBOOKS}, sort_keys=False), encoding="utf-8"
    )
    settings = Settings(
        vault_root=docs,
        memory_root=memory,
        read_paths=[docs, memory],
        write_paths=[memory / "_memory"],
    )
    store = SQLiteFTS5Store()
    await store.open(memory / ".datacron" / "index" / "datacron.db")
    try:
        yield build_app(settings=settings, vault_root=docs, chunker=MarkdownChunker(), store=store)
    finally:
        await store.close()


async def test_with_a_memory_vault_runbooks_live_beside_its_memory(tmp_path: Path) -> None:
    """The default _runbooks is in the memory vault, and a docs folder of that name is masked."""
    async for opened in _dual_vault_app(tmp_path):
        receipt = await _capture(
            opened,
            "error_fix",
            "unverified",
            subject="billing",
            create_runbook=True,
            fields={"symptom": "Invoices are late", "fix": "Restart the batch"},
        )

        assert opened.runbook_vault == (tmp_path / "memory" / "_runbooks").resolve()
        assert receipt["rel_path"] == "_runbooks/billing-runbook/50-troubleshooting.md", receipt
        assert receipt["indexed"] is True
        written = tmp_path / "memory" / "_runbooks" / "billing-runbook" / "50-troubleshooting.md"
        assert written.is_file()
        assert not (
            tmp_path / "docs" / "_runbooks" / "billing-runbook" / "50-troubleshooting.md"
        ).exists()
        await reconcile(opened.store, opened.vault_reader, opened.chunker, mtime_gate=False)
        hits = await opened.store.search("Invoices", limit=5)
        assert {hit.chunk.note_rel_path for hit in hits} == {
            "_runbooks/billing-runbook/50-troubleshooting.md"
        }


async def test_a_memory_vault_folder_other_than_runbooks_is_refused(tmp_path: Path) -> None:
    async for opened in _dual_vault_app(tmp_path):
        assert opened.runbook_writer is not None
    other = Settings(
        vault_root=tmp_path / "docs",
        memory_root=tmp_path / "memory",
        read_paths=[tmp_path / "docs", tmp_path / "memory"],
        runbook_vault=tmp_path / "memory" / "notes",
    )
    app = build_app(settings=other, vault_root=tmp_path / "docs")

    assert app.runbook_writer is None
    assert "runbook_capture" not in {tool.name for tool in await create_server(app).list_tools()}


async def test_runbook_capture_uses_current_disk_bytes_and_retries_cas_conflict(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = app.vault_root / _TROUBLESHOOTING
    disk_text = target.read_text(encoding="utf-8") + "\nHuman note before capture.\n"
    target.write_text(disk_text, encoding="utf-8")

    writer = app.runbook_writer
    assert writer is not None
    original_mutate = writer.mutate_note_atomic
    calls = 0

    async def flaky_mutate(*args: Any, **kwargs: Any) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise WriteConflictError("note changed since read (hash mismatch)")
        result: str = await original_mutate(*args, **kwargs)
        return result

    monkeypatch.setattr(writer, "mutate_note_atomic", flaky_mutate)

    receipt = await _capture(
        app,
        "fact",
        fields={"heading": "State", "fact": "Disk edit tolerated cleanly"},
        target_role="troubleshooting",
    )

    assert calls == 2
    assert receipt["action"] == "appended"
    updated = _read(app, _TROUBLESHOOTING)
    assert "Human note before capture." in updated
    assert "Disk edit tolerated cleanly" in updated


async def test_runbook_capture_create_runbook_scaffolds_and_replays_cleanly(
    app: DatacronApp,
) -> None:
    req_id = "runbook-create-scaffold-1"
    first = await _runbook_capture_impl(
        app,
        subject="dns",
        kind="error_fix",
        evidence="measured",
        source="incident 2026-10-20",
        fields={"symptom": "Primary zone fails over", "fix": "Promote secondary"},
        observed_on=_DAY,
        create_runbook=True,
        request_id=req_id,
    )
    second = await _runbook_capture_impl(
        app,
        subject="dns",
        kind="error_fix",
        evidence="measured",
        source="incident 2026-10-20",
        fields={"symptom": "Primary zone fails over", "fix": "Promote secondary"},
        observed_on=_DAY,
        create_runbook=True,
        request_id=req_id,
    )

    assert first["runbook_created"] is True
    assert first["action"] == "created"
    assert (app.vault_root / "Ops" / "dns-runbook" / "README.md").is_file()
    assert (app.vault_root / "Ops" / "dns-runbook" / "50-troubleshooting.md").is_file()
    assert second["replayed"] is True
    assert second["operation_id"] == first["operation_id"]
    assert second["rel_path"] == first["rel_path"]


async def test_runbook_capture_concurrent_replay_preserves_action(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry that raced the first commit is answered by the writer, not the early lookup.

    Two identical captures in flight both miss the early journal lookup and both read the
    runbook before the first commit, so the second one still plans to add the entry and
    reaches the writer, whose own request check raises ``ReplayedWriteError``. The receipt
    must carry the action the first capture recorded. Patching the lookup to miss and the
    read to return the pre-commit text is the race; the writer that raises is the real one.
    """
    import datacron.mcp.tools.runbook as runbook_module

    await _capture(app, "fact", fields={"heading": "Nodes", "fact": "Node A joined cluster"})
    writer = app.runbook_writer
    assert writer is not None
    seeded = await _capture(
        app, "fact", fields={"heading": "Nodes", "fact": "Node A joined cluster"}, dry_run=True
    )
    runbook_file = app.vault_root / seeded["rel_path"]
    before_first: str = runbook_file.read_bytes().decode("utf-8")

    first = await _capture(
        app,
        "fact",
        fields={"heading": "Nodes", "fact": "Node B joined cluster"},
        request_id="runbook-concurrent-replay-1",
    )
    assert first["rel_path"] == seeded["rel_path"]
    after_first = runbook_file.read_bytes()
    records_before = await writer.list_operations()
    real_mutate = writer.mutate_note_atomic
    raised: list[ReplayedWriteError] = []

    async def lookup_missed(_app: DatacronApp) -> None:
        return None

    def stale_read(_path: Path) -> str:
        return before_first

    async def observing_mutate(*args: Any, **kwargs: Any) -> str:
        try:
            written: str = await real_mutate(*args, **kwargs)
            return written
        except ReplayedWriteError as exc:
            raised.append(exc)
            raise

    monkeypatch.setattr(runbook_module, "_journal_replay", lookup_missed)
    monkeypatch.setattr(runbook_module, "_read_exact", stale_read)
    monkeypatch.setattr(writer, "mutate_note_atomic", observing_mutate)

    replay = await _capture(
        app,
        "fact",
        fields={"heading": "Nodes", "fact": "Node B joined cluster"},
        request_id="runbook-concurrent-replay-1",
    )

    assert len(raised) == 1, "the writer's own replay check was never reached"
    assert raised[0].record.operation_id == first["operation_id"]
    assert replay["replayed"] is True
    assert replay["action"] == first["action"]
    assert replay["operation_id"] == first["operation_id"]
    assert replay["rel_path"] == first["rel_path"]
    assert runbook_file.read_bytes() == after_first
    assert len(await writer.list_operations()) == len(records_before)


def test_runbooks_by_path_rejects_invalid_slug_and_resolves_mixed_case_assignments() -> None:
    config = RunbooksConfig.model_validate(
        {
            **_RUNBOOKS,
            "assignments": {"dns": "infra"},
        }
    )
    assert config.template_for("Dns") is config.templates["infra"]
    with pytest.raises(RunbookRoutingError):
        resolve_runbook(
            "Ops/Bad Slug!-runbook",
            config,
            None,
            vault_folder="Ops",
            children=[],
            fold_case=False,
            create=True,
        )


async def test_fenced_markdown_and_monotonic_last_verified_in_runbooks(
    app: DatacronApp,
) -> None:
    config = RunbooksConfig.model_validate(_RUNBOOKS)
    entry = render_entry(
        "fact",
        {"heading": "Notes", "fact": "Script:\n```bash\n# comment\n---\n```"},
        evidence="measured",
        observed_on=date(2026, 10, 20),
        template=config.templates["infra"],
        redactor=app.secret_redactor,
    )
    assert "# comment" in entry.body
    assert "---" in entry.body

    future = await _capture(
        app,
        "error_fix",
        observed_on="2026-10-25",
        fields={
            "symptom": "queue stalled",
            "cause": "Trace:\n```bash\n# root cause\n```",
            "fix": "Restart worker",
        },
    )
    assert future["action"] == "appended"
    older = await _capture(
        app,
        "error_fix",
        observed_on="2026-10-20",
        fields={
            "symptom": "queue stalled",
            "cause": "Trace:\n```bash\n# new cause\n```",
            "fix": "Drain queue",
        },
    )
    assert older["action"] == "updated"

    # Monotonic last_verified applies to files that already carry frontmatter
    await _capture(
        app,
        "fact",
        observed_on="2026-10-25",
        fields={"heading": "Architecture", "fact": "Cluster active"},
    )
    await _capture(
        app,
        "fact",
        observed_on="2026-10-20",
        fields={"heading": "Architecture", "fact": "Older observation"},
    )
    arch = _read(app, _ARCHITECTURE)
    assert "last_verified: '2026-10-25'" in arch or "last_verified: 2026-10-25" in arch


def test_runbook_vault_folder_rejects_extra_read_vault_prefix_collision(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    other = tmp_path / "other"
    (vault / "Ops").mkdir(parents=True)
    other.mkdir()
    with pytest.raises(RunbookScopeError, match="extra read vault"):
        runbook_vault_folder(vault, vault / "Ops", extra_read_vaults={"ops": other})


async def test_runbook_capture_uses_separate_runbook_writer_instance(
    app: DatacronApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    assert app.runbook_writer is not None
    original_mutate = app.runbook_writer.mutate_note_atomic
    original_latest = app.runbook_writer.latest_record_for_path

    async def spy_mutate(*args: object, **kwargs: object) -> object:
        calls.append("mutate")
        return await original_mutate(*args, **kwargs)  # type: ignore[arg-type]

    async def spy_latest(*args: object, **kwargs: object) -> object:
        calls.append("latest_record_for_path")
        return await original_latest(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(app.runbook_writer, "mutate_note_atomic", spy_mutate)
    monkeypatch.setattr(app.runbook_writer, "latest_record_for_path", spy_latest)

    res = await _capture(
        app,
        "fact",
        observed_on="2026-10-25",
        fields={"heading": "Architecture", "fact": "Separated writer route verified."},
    )
    assert res["action"] in {"appended", "created", "updated"}
    assert calls == ["mutate", "latest_record_for_path"]
