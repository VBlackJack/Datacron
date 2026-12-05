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
"""runbook_capture across separate runbook domains: routing, boundary, git safety, policy."""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from datacron.core.config import Settings, reset_settings_cache
from datacron.core.operation_log import OperationRecord
from datacron.core.paths import PathConfinementError
from datacron.core.policy import ENV_POLICY_FILE
from datacron.doctor import run_doctor_async
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import DatacronApp, build_app, create_server
from datacron.mcp.tools.runbook import (
    GIT_UNCOMMITTED_NOTE,
    _format_runbook_replay,
    _runbook_capture_impl,
    runbook_capture_offered,
)

_DAY = "2026-10-20"
_TEMPLATE: dict[str, Any] = {
    "language": "en",
    "readme": "README",
    "observation_label": "On site",
    "roles": {
        "troubleshooting": {
            "stem": "50-troubleshooting",
            "match": r"^\d{2}-troubleshooting$",
            "title": "Troubleshooting",
        },
        "variables": {"stem": "90-variables", "match": r"^\d{2}-variables$", "title": "Variables"},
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
    "routing": {"error_fix": "troubleshooting", "server": "variables"},
}
_DOMAINS: dict[str, Any] = {
    "work": {"root": "CPDC", "directory_naming": "{slug}-runbook"},
    "personal": {"root": "projects", "members": ["datacron", "heimdall"]},
}
_TROUBLESHOOTING = "# Troubleshooting\n\nState: written.\n"
_FIELDS = {"symptom": "Queue stalls", "cause": "Relay stopped", "fix": "Start the relay"}


def _put(vault: Path, rel_path: str, text: str) -> None:
    path = vault / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _layout(vault: Path) -> None:
    _put(vault, "CPDC/mail-runbook/50-troubleshooting.md", _TROUBLESHOOTING)
    _put(vault, "projects/datacron/50-troubleshooting.md", _TROUBLESHOOTING)
    _put(vault, "projects/skills-rework/notes.md", "# Not a runbook\n")
    (vault / "_memory").mkdir(exist_ok=True)


def _write_config(vault: Path, domains: dict[str, Any] | None) -> None:
    runbooks: dict[str, Any] = {"templates": {"infra": copy.deepcopy(_TEMPLATE)}}
    if domains is not None:
        runbooks["domains"] = domains
    config = vault / ".datacron" / "VAULT.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(yaml.safe_dump({"runbooks": runbooks}, sort_keys=False), encoding="utf-8")


async def _open(
    vault: Path,
    *,
    domains: dict[str, Any] | None = None,
    runbook_vault: Path | None = None,
    layout: bool = True,
    implicit: bool = False,
) -> AsyncIterator[DatacronApp]:
    if layout:
        _layout(vault)
    _write_config(vault, None if implicit else (_DOMAINS if domains is None else domains))
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault / "_memory"],
        runbook_vault=runbook_vault or vault,
        vault_root=vault,
    )
    store = SQLiteFTS5Store()
    await store.open(vault / ".datacron" / "index" / "datacron.db")
    try:
        yield build_app(settings=settings, vault_root=vault, chunker=MarkdownChunker(), store=store)
    finally:
        await store.close()


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[DatacronApp]:
    vault = tmp_path / "vault"
    vault.mkdir()
    async for opened in _open(vault):
        yield opened


async def _capture(app: DatacronApp, subject: str, **kwargs: Any) -> Any:
    return await _runbook_capture_impl(
        app,
        subject=subject,
        kind=kwargs.pop("kind", "error_fix"),
        evidence="measured",
        source="incident 2026-10-20",
        fields=kwargs.pop("fields", dict(_FIELDS)),
        observed_on=_DAY,
        **kwargs,
    )


def _read(app: DatacronApp, rel_path: str) -> str:
    return (app.vault_root / rel_path).read_bytes().decode("utf-8")


def _message(receipt: Any) -> str:
    return str(receipt["error"]["message"])


# --- routing -----------------------------------------------------------------


async def test_a_unique_match_in_one_domain_is_used_without_naming_the_domain(
    app: DatacronApp,
) -> None:
    receipt = await _capture(app, "mail")

    assert receipt["written"] is True, receipt
    assert receipt["domain"] == "work"
    assert receipt["runbook"] == "CPDC/mail-runbook"
    assert "Queue stalls" in _read(app, "CPDC/mail-runbook/50-troubleshooting.md")


async def test_a_member_runbook_is_found_by_its_name(app: DatacronApp) -> None:
    receipt = await _capture(app, "datacron")

    assert receipt["written"] is True, receipt
    assert receipt["domain"] == "personal"
    assert receipt["runbook"] == "projects/datacron"


async def test_a_non_member_sibling_never_counts_as_an_existing_runbook(
    app: DatacronApp,
) -> None:
    receipt = await _capture(app, "skills-rework")

    assert "names no existing runbook" in _message(receipt), receipt
    assert "skills-rework" not in _message(receipt).split("runbooks:")[1]
    assert _read(app, "projects/skills-rework/notes.md") == "# Not a runbook\n"


async def test_a_runbook_found_in_several_domains_is_refused_with_domain_candidates(
    app: DatacronApp,
) -> None:
    _put(app.vault_root, "CPDC/datacron-runbook/50-troubleshooting.md", _TROUBLESHOOTING)

    receipt = await _capture(app, "datacron")

    assert "several domains" in _message(receipt), receipt
    assert "work:CPDC/datacron-runbook" in _message(receipt)
    assert "personal:projects/datacron" in _message(receipt)
    assert "Queue stalls" not in _read(app, "projects/datacron/50-troubleshooting.md")


async def test_an_explicit_domain_resolves_the_ambiguity(app: DatacronApp) -> None:
    _put(app.vault_root, "CPDC/datacron-runbook/50-troubleshooting.md", _TROUBLESHOOTING)

    receipt = await _capture(app, "datacron", domain="personal")

    assert receipt["written"] is True, receipt
    assert receipt["domain"] == "personal"
    assert "Queue stalls" not in _read(app, "CPDC/datacron-runbook/50-troubleshooting.md")


async def test_an_explicit_domain_searches_only_that_domain(app: DatacronApp) -> None:
    receipt = await _capture(app, "mail", domain="personal")

    assert "names no existing runbook" in _message(receipt), receipt
    assert "Queue stalls" not in _read(app, "CPDC/mail-runbook/50-troubleshooting.md")


async def test_an_unknown_domain_is_refused_listing_the_domains(app: DatacronApp) -> None:
    receipt = await _capture(app, "mail", domain="ghost")

    assert "unknown runbook domain 'ghost'" in _message(receipt), receipt
    assert "personal" in _message(receipt)
    assert "work" in _message(receipt)


async def test_creation_without_a_domain_is_refused_when_there_are_several(
    app: DatacronApp,
) -> None:
    receipt = await _capture(app, "billing", create_runbook=True)

    assert "domain set to one of" in _message(receipt), receipt
    assert not (app.vault_root / "CPDC" / "billing-runbook").exists()
    assert not (app.vault_root / "projects" / "billing").exists()


async def test_creation_with_create_runbook_still_uses_an_existing_runbook(
    app: DatacronApp,
) -> None:
    """Nothing is created, so nothing needs a domain."""
    receipt = await _capture(app, "mail", create_runbook=True)

    assert receipt["written"] is True, receipt
    assert receipt["runbook_created"] is False


async def test_a_naming_domain_creates_a_runbook_when_the_domain_is_named(
    app: DatacronApp,
) -> None:
    receipt = await _capture(app, "billing", create_runbook=True, domain="work")

    assert receipt["written"] is True, receipt
    assert receipt["runbook"] == "CPDC/billing-runbook"
    assert receipt["runbook_created"] is True
    assert (app.vault_root / "CPDC/billing-runbook/README.md").is_file()


async def test_a_members_domain_creates_only_a_listed_absent_name(app: DatacronApp) -> None:
    receipt = await _capture(app, "heimdall", create_runbook=True, domain="personal")

    assert receipt["written"] is True, receipt
    assert receipt["runbook"] == "projects/heimdall"
    assert receipt["runbook_created"] is True
    assert (app.vault_root / "projects/heimdall/README.md").is_file()


async def test_a_members_domain_refuses_an_unlisted_name_and_points_at_the_config(
    app: DatacronApp,
) -> None:
    receipt = await _capture(app, "billing", create_runbook=True, domain="personal")

    assert "members" in _message(receipt), receipt
    assert "VAULT.yaml" in _message(receipt)
    assert not (app.vault_root / "projects" / "billing").exists()


async def test_a_members_domain_never_creates_over_a_non_member_folder(
    app: DatacronApp,
) -> None:
    receipt = await _capture(app, "projects/skills-rework", create_runbook=True, domain="personal")

    assert "members" in _message(receipt), receipt
    assert _read(app, "projects/skills-rework/notes.md") == "# Not a runbook\n"
    assert not (app.vault_root / "projects/skills-rework/README.md").exists()


async def test_a_folder_path_subject_works_inside_a_domain(app: DatacronApp) -> None:
    receipt = await _capture(app, "projects/datacron")

    assert receipt["written"] is True, receipt
    assert receipt["domain"] == "personal"


async def test_a_single_declared_domain_needs_no_domain_argument(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    only = {"work": _DOMAINS["work"]}
    async for single in _open(vault, domains=only):
        receipt = await _capture(single, "billing", create_runbook=True)
        assert receipt["written"] is True, receipt
        assert receipt["domain"] == "work"


# --- receipts and dry run ----------------------------------------------------


async def test_a_dry_run_names_the_domain_and_writes_nothing(app: DatacronApp) -> None:
    before = _read(app, "projects/datacron/50-troubleshooting.md")

    receipt = await _capture(app, "datacron", dry_run=True)

    assert receipt["domain"] == "personal"
    assert receipt["written"] is False
    assert _read(app, "projects/datacron/50-troubleshooting.md") == before


async def test_a_vault_without_domains_behaves_as_before_with_an_implicit_domain(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _put(vault, "Ops/mail-runbook/50-troubleshooting.md", _TROUBLESHOOTING)
    (vault / "_memory").mkdir()
    _write_config(vault, None)
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault / "_memory"],
        runbook_vault=vault / "Ops",
        vault_root=vault,
    )
    store = SQLiteFTS5Store()
    await store.open(vault / ".datacron" / "index" / "datacron.db")
    try:
        legacy = build_app(
            settings=settings, vault_root=vault, chunker=MarkdownChunker(), store=store
        )
        assert runbook_capture_offered(legacy)
        assert list(legacy.runbook_domains) == ["default"]

        receipt = await _capture(legacy, "mail")
        assert receipt["written"] is True, receipt
        assert receipt["domain"] == "default"
        assert receipt["runbook"] == "Ops/mail-runbook"

        created = await _capture(legacy, "billing", create_runbook=True)
        assert created["runbook"] == "Ops/billing-runbook"
        assert (vault / "Ops/billing-runbook/README.md").is_file()
    finally:
        await store.close()


# --- write boundary ----------------------------------------------------------


async def test_each_domain_has_its_own_writer_confined_to_its_root(app: DatacronApp) -> None:
    assert set(app.runbook_domains) == {"work", "personal"}
    work = app.runbook_domains["work"]
    personal = app.runbook_domains["personal"]

    assert work.writer is not personal.writer
    assert work.root.path == (app.vault_root / "CPDC").resolve()
    assert personal.root.path == (app.vault_root / "projects").resolve()
    with pytest.raises(PathConfinementError):
        await work.writer.write_note_atomic("projects/datacron/leak.md", "# x\n", overwrite=False)
    assert not (app.vault_root / "projects/datacron/leak.md").exists()


# --- server ------------------------------------------------------------------


async def test_the_tool_exposes_the_domain_argument_and_the_texts_explain_it(
    app: DatacronApp,
) -> None:
    server = create_server(app)
    tool = next(tool for tool in await server.list_tools() if tool.name == "runbook_capture")

    assert "domain" in tool.input_schema["properties"]
    assert "domain" in (tool.description or "")
    assert "domains" in (server.instructions or "")


@pytest.mark.parametrize(
    "domains",
    [
        {
            "work": {"root": "CPDC", "directory_naming": "{slug}-runbook"},
            "again": {"root": "CPDC", "members": ["a"]},
        },
        {
            "work": {"root": "CPDC", "directory_naming": "{slug}-runbook"},
            "inner": {"root": "CPDC/mail-runbook", "members": ["a"]},
        },
        {"ghost": {"root": "no-such-folder", "members": ["a"]}},
        {"git": {"root": ".git", "members": ["a"]}},
        {"src": {"root": "confluence-source", "members": ["a"]}},
    ],
)
async def test_a_misconfigured_domain_disables_the_whole_capture(
    tmp_path: Path, domains: dict[str, Any]
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _layout(vault)
    (vault / ".git").mkdir()
    (vault / "confluence-source").mkdir()
    async for broken in _open(vault, domains=domains, layout=False):
        assert broken.runbook_writer is None
        assert broken.runbook_domains == {}
        assert not runbook_capture_offered(broken)
        names = {tool.name for tool in await create_server(broken).list_tools()}
        assert "runbook_capture" not in names


async def test_a_single_runbook_vault_inside_an_excluded_directory_disables_the_capture(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    (vault / ".git" / "wiki").mkdir(parents=True)
    (vault / "_memory").mkdir()
    async for opened in _open(
        vault, implicit=True, runbook_vault=vault / ".git" / "wiki", layout=False
    ):
        assert not runbook_capture_offered(opened)


# --- policy ------------------------------------------------------------------


async def test_the_policy_drops_only_the_domain_outside_its_allowed_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _layout(vault)
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        f"policy_version: 1\nallowed_write_roots:\n  - {vault / 'CPDC'}\n  - {vault / '_memory'}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()
    try:
        async for governed in _open(vault, layout=False):
            assert set(governed.runbook_domains) == {"work"}
            assert runbook_capture_offered(governed)
            receipt = await _capture(governed, "mail")
            assert receipt["written"] is True, receipt
            other = await _capture(governed, "datacron")
            assert "names no existing runbook" in _message(other), other
            made = await _capture(governed, "heimdall", create_runbook=True, domain="personal")
            assert "unknown runbook domain" in _message(made), made
    finally:
        reset_settings_cache()


async def test_the_policy_disabling_every_domain_offers_no_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _layout(vault)
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        f"policy_version: 1\nallowed_write_roots:\n  - {vault / '_memory'}\n", encoding="utf-8"
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()
    try:
        async for governed in _open(vault, layout=False):
            assert governed.runbook_domains == {}
            assert not runbook_capture_offered(governed)
    finally:
        reset_settings_cache()


# --- git safety --------------------------------------------------------------

_MARKERS = [
    ("index.lock", False),
    ("MERGE_HEAD", False),
    ("CHERRY_PICK_HEAD", False),
    ("REVERT_HEAD", False),
    ("rebase-merge", True),
    ("rebase-apply", True),
]


@pytest.mark.parametrize(("marker", "is_dir"), _MARKERS)
async def test_a_busy_git_repository_refuses_the_write(
    app: DatacronApp, marker: str, is_dir: bool
) -> None:
    git_dir = app.vault_root / "projects" / ".git"
    git_dir.mkdir()
    (git_dir / marker).mkdir() if is_dir else (git_dir / marker).write_text("x", encoding="utf-8")
    before = _read(app, "projects/datacron/50-troubleshooting.md")

    receipt = await _capture(app, "datacron")

    assert "git repository is busy" in _message(receipt), receipt
    assert _read(app, "projects/datacron/50-troubleshooting.md") == before
    dry = await _capture(app, "datacron", dry_run=True)
    assert "git repository is busy" in _message(dry), dry


async def test_a_git_operation_starting_after_the_first_check_still_refuses_the_write(
    app: DatacronApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_dir = app.vault_root / "projects" / ".git"
    git_dir.mkdir()
    rel_path = "projects/datacron/50-troubleshooting.md"
    before = (app.vault_root / rel_path).read_bytes()
    writer = app.runbook_domains["personal"].writer
    original_mutate = writer.mutate_note_atomic

    async def busy_mutate(*args: Any, **kwargs: Any) -> str:
        (git_dir / "index.lock").write_text("x", encoding="utf-8")
        result: str = await original_mutate(*args, **kwargs)
        return result

    monkeypatch.setattr(writer, "mutate_note_atomic", busy_mutate)

    receipt = await _capture(app, "datacron")

    assert "git repository is busy" in _message(receipt), receipt
    assert receipt.get("written") is not True
    assert "committed" not in receipt["error"]
    assert (app.vault_root / rel_path).read_bytes() == before
    assert await writer.latest_record_for_path(rel_path) is None


async def test_a_conflicted_file_refuses_the_write(app: DatacronApp) -> None:
    conflicted = "# Troubleshooting\n<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> topic\n"
    _put(app.vault_root, "projects/datacron/50-troubleshooting.md", conflicted)

    receipt = await _capture(app, "datacron")

    assert "unresolved git conflict" in _message(receipt), receipt
    assert _read(app, "projects/datacron/50-troubleshooting.md") == conflicted


async def test_a_git_file_pointer_is_followed_to_the_busy_state(
    app: DatacronApp, tmp_path: Path
) -> None:
    real = tmp_path / "real-gitdir"
    real.mkdir()
    (real / "MERGE_HEAD").write_text("x", encoding="utf-8")
    (app.vault_root / "projects" / ".git").write_text(f"gitdir: {real}\n", encoding="utf-8")

    receipt = await _capture(app, "datacron")

    assert "git repository is busy" in _message(receipt), receipt


async def test_a_write_in_a_clean_repository_flags_the_uncommitted_change(
    app: DatacronApp,
) -> None:
    (app.vault_root / "projects" / ".git").mkdir()

    receipt = await _capture(app, "datacron")

    assert receipt["written"] is True, receipt
    assert receipt["git_worktree"] is True
    assert receipt["git_note"] == GIT_UNCOMMITTED_NOTE
    assert "commit" in receipt["git_note"]


async def test_a_clean_git_file_pointer_also_flags_the_change(
    app: DatacronApp, tmp_path: Path
) -> None:
    real = tmp_path / "idle-gitdir"
    real.mkdir()
    (app.vault_root / "projects" / ".git").write_text(f"gitdir: {real}\n", encoding="utf-8")

    receipt = await _capture(app, "datacron")

    assert receipt["git_worktree"] is True, receipt


async def test_a_write_outside_any_repository_carries_no_git_flag(app: DatacronApp) -> None:
    receipt = await _capture(app, "mail")

    assert receipt["written"] is True, receipt
    assert "git_worktree" not in receipt
    assert "git_note" not in receipt


async def test_a_repository_of_another_domain_does_not_block_this_one(app: DatacronApp) -> None:
    git_dir = app.vault_root / "projects" / ".git"
    git_dir.mkdir()
    (git_dir / "index.lock").write_text("x", encoding="utf-8")

    receipt = await _capture(app, "mail")

    assert receipt["written"] is True, receipt
    assert "git_worktree" not in receipt


# --- doctor ------------------------------------------------------------------


async def _write_boundary(vault: Path) -> Any:
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault / "_memory"],
        runbook_vault=vault,
        vault_root=vault,
    )
    report = await run_doctor_async(vault, settings=settings, clients=())
    return next(check for check in report.checks if check.name == "write_boundary")


async def test_doctor_reports_a_misconfigured_domain(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _layout(vault)
    _write_config(
        vault,
        {
            "work": {"root": "CPDC", "directory_naming": "{slug}-runbook"},
            "inner": {"root": "CPDC/mail-runbook", "members": ["a"]},
        },
    )

    check = await _write_boundary(vault)

    assert check.status == "error"
    assert "overlap" in check.summary


async def test_doctor_is_quiet_about_valid_domains(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _layout(vault)
    _write_config(vault, _DOMAINS)

    check = await _write_boundary(vault)

    assert check.status == "ok"


# --- policy boundary: allowed root inside the runbook vault -------------------


def _policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, roots: list[Path]) -> None:
    policy = tmp_path / "policy.yaml"
    listing = "".join(f"  - {root}\n" for root in roots)
    policy.write_text(f"policy_version: 1\nallowed_write_roots:\n{listing}", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()


async def test_without_domains_an_allowed_root_inside_the_vault_turns_the_capture_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _put(vault, "Ops/mail-runbook/50-troubleshooting.md", _TROUBLESHOOTING)
    (vault / "Ops" / "sub").mkdir()
    (vault / "_memory").mkdir()
    _policy(tmp_path, monkeypatch, [vault / "Ops" / "sub"])
    try:
        async for governed in _open(
            vault, implicit=True, runbook_vault=vault / "Ops", layout=False
        ):
            assert governed.runbook_writer is None
            assert governed.runbook_domains == {}
            assert not runbook_capture_offered(governed)
    finally:
        reset_settings_cache()


async def test_a_domain_containing_an_allowed_root_is_dropped_and_the_others_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _layout(vault)
    _policy(tmp_path, monkeypatch, [vault / "projects", vault / "CPDC" / "mail-runbook"])
    try:
        async for governed in _open(vault, layout=False):
            assert set(governed.runbook_domains) == {"personal"}
            assert runbook_capture_offered(governed)
    finally:
        reset_settings_cache()


async def test_a_configured_vault_dropped_by_policy_does_not_fall_back_with_domains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    _layout(vault)
    # The default vault _runbooks holds the domain roots, so a fallback would find them.
    _put(vault, "_runbooks/CPDC/mail-runbook/50-troubleshooting.md", _TROUBLESHOOTING)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _policy(tmp_path, monkeypatch, [elsewhere])
    try:
        async for governed in _open(vault, layout=False):
            assert governed.runbook_domains == {}
            assert not runbook_capture_offered(governed)
    finally:
        reset_settings_cache()


# --- replay, fences, doctor ---------------------------------------------------


async def test_a_replayed_receipt_carries_the_domain_and_the_git_flags(app: DatacronApp) -> None:
    (app.vault_root / "projects" / ".git").mkdir()

    first = await _capture(app, "datacron", request_id="dom-replay-1")
    second = await _capture(app, "datacron", request_id="dom-replay-1")

    assert first["written"] is True, first
    assert second["replayed"] is True
    assert second["domain"] == "personal"
    assert second["git_worktree"] is True
    assert second["git_note"] == GIT_UNCOMMITTED_NOTE
    assert second["operation_id"] == first["operation_id"]


async def test_a_replayed_receipt_outside_git_has_the_domain_and_no_git_flag(
    app: DatacronApp,
) -> None:
    first = await _capture(app, "mail", request_id="dom-replay-2")
    second = await _capture(app, "mail", request_id="dom-replay-2")

    assert second["replayed"] is True
    assert second["domain"] == "work"
    assert "git_worktree" not in second
    assert second["operation_id"] == first["operation_id"]


async def test_a_replay_naming_its_domain_is_read_through_that_domain_writer(
    app: DatacronApp,
) -> None:
    first = await _capture(app, "datacron", request_id="dom-replay-3", domain="personal")
    second = await _capture(app, "datacron", request_id="dom-replay-3", domain="personal")

    assert second["replayed"] is True
    assert second["domain"] == first["domain"] == "personal"


async def test_a_runbook_quoting_a_conflict_in_a_fence_is_writable(app: DatacronApp) -> None:
    quoted = "# Troubleshooting\n\n```\n<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> branch\n```\n"
    _put(app.vault_root, "projects/datacron/50-troubleshooting.md", quoted)

    receipt = await _capture(app, "datacron")

    assert receipt["written"] is True, receipt
    assert "Queue stalls" in _read(app, "projects/datacron/50-troubleshooting.md")


async def test_doctor_validates_domains_against_the_default_vault_when_none_is_set(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "_memory").mkdir()
    _write_config(vault, {"ghost": {"root": "nowhere", "members": ["a"]}})
    settings = Settings(read_paths=[vault], write_paths=[vault / "_memory"], vault_root=vault)

    report = await run_doctor_async(vault, settings=settings, clients=())
    check = next(item for item in report.checks if item.name == "write_boundary")

    assert check.status == "error"
    assert "not an existing folder" in check.summary


def test_an_older_journal_record_without_a_domain_leaves_it_out_of_the_receipt() -> None:
    record = OperationRecord(
        operation_id="op-1",
        timestamp="2026-10-20T00:00:00Z",
        op="create",
        tool="runbook_capture",
        note_id=None,
        rel_path="projects/datacron/50-troubleshooting.md",
        before_hash=None,
        after_hash="a" * 64,
        actor="test",
        parameters={"action": "created"},
        history_stored=False,
    )

    receipt = _format_runbook_replay(record)

    assert receipt == {"action": "created"}
