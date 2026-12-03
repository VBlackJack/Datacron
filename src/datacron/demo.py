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
"""Self-contained sandbox walkthrough for ``datacron demo``."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from datacron.bootstrap import initialize_vault
from datacron.companion.inbox import (
    get_companion_inbox_diff,
    list_companion_inbox,
    revert_companion_inbox,
)
from datacron.config_contract import (
    read_vault_config_snapshot,
    write_companion_profile_cas,
    write_vault_config_cas,
)
from datacron.core.config import Settings, enforce_system_policy, reset_settings_cache
from datacron.core.hashing import sha256_bytes
from datacron.core.link_guards import assert_unlinked_host_path
from datacron.core.logger import shutdown_logging
from datacron.core.paths import sidecar_index_db
from datacron.core.security import REDACTED
from datacron.i18n import DEFAULT_LOCALE, t
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.mcp.server import build_app
from datacron.mcp.tools.essential import recall_impl, remember_impl, what_changed_impl
from datacron.mcp.tools.read import get_note_impl
from datacron.mcp.tools.write import append_journal_impl, create_note_ai_impl

__all__ = [
    "DemoReport",
    "DemoStepResult",
    "run_demo",
]

_REVIEW_WINDOW_DAYS: Final[int] = 30
_MIN_INBOX_OPERATIONS: Final[int] = 2
_DEMO_SECRET_TEXT: Final[str] = "Staging endpoint check password=demo-secret-value-001"  # noqa: S105
_DEMO_SECRET_VALUE: Final[str] = "demo-secret-value-001"  # noqa: S105
_DEMO_STALE_DATE: Final[str] = "2020-01-01"


@dataclass(frozen=True, slots=True)
class DemoStepResult:
    """Outcome of one step in the sandbox demo."""

    step: str
    title: str
    ok: bool
    highlights: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "title": self.title,
            "ok": self.ok,
            "highlights": dict(self.highlights),
        }


@dataclass(frozen=True, slots=True)
class DemoReport:
    """Full summary of a ``datacron demo`` walkthrough."""

    sandbox_path: str
    cleaned_up: bool
    steps: tuple[DemoStepResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sandbox_path": self.sandbox_path,
            "cleaned_up": self.cleaned_up,
            "steps": [step.to_dict() for step in self.steps],
        }


def _configure_sandbox(sandbox: Path) -> tuple[Path, Path]:
    vault = sandbox / "vault"
    profile_path = sandbox / "companion.json"
    initialize_vault(vault)
    (vault / "_memory" / "facts").mkdir(parents=True, exist_ok=True)
    (vault / "_memory" / "decisions").mkdir(parents=True, exist_ok=True)
    vault_snap = read_vault_config_snapshot(vault)
    write_vault_config_cas(
        vault,
        {
            "excluded_folders": ["Private"],
            "archive_tags": [],
            "query_expansion": {},
            "organization": {
                "scope": "_memory",
                "rules": [
                    {
                        "tag": "memory/fact",
                        "folder": "_memory/facts",
                        "naming": "{iso_date}-{slug}",
                        "review_after_days": _REVIEW_WINDOW_DAYS,
                    },
                    {
                        "tag": "memory/decision",
                        "folder": "_memory/decisions",
                        "naming": "{iso_date}-{slug}",
                        "review_after_days": _REVIEW_WINDOW_DAYS,
                    },
                ],
                "tags": {"placement_namespace": "memory"},
            },
        },
        expected_hash=vault_snap.content_hash,
    )
    write_companion_profile_cas(
        {
            "vault_path": str(vault),
            "memory_vault_path": "",
            "enable_write": True,
            "ui_language": "en",
        },
        path=profile_path,
        expect_absent=True,
    )
    return vault, profile_path


async def _demo_confined_write(app: Any, locale: str) -> DemoStepResult:
    remembered = await remember_impl(
        app,
        content="Adopt TLS 1.3 across all internal services.",
        kind="decision",
        source="security-review",
        actor="demo-agent",
    )
    return DemoStepResult(
        step="confined_write",
        title=t("demo.step_confined_write", locale=locale),
        ok=("error" not in remembered and bool(remembered.get("indexed"))),
        highlights={
            "rel_path": remembered.get("rel_path"),
            "operation_id": remembered.get("operation_id"),
            "indexed": remembered.get("indexed"),
        },
    )


async def _demo_grounded_recall(
    app: Any, stale_rel: str, locale: str
) -> tuple[DemoStepResult, str]:
    created_stale = await create_note_ai_impl(
        app,
        rel_path=stale_rel,
        title="Staging endpoint",
        body=f"# Staging endpoint\n\n{_DEMO_SECRET_TEXT}\n\n## Remembered\n\nInitial state.\n",
        origin="human",
        confidence="high",
        tags=["memory/fact"],
        last_verified=_DEMO_STALE_DATE,
        actor="demo-setup",
    )
    pre_hash_raw = created_stale.get("content_hash")
    if not isinstance(pre_hash_raw, str) or not pre_hash_raw:
        detail = created_stale.get("error", created_stale)
        raise ValueError(t("demo.err_create_failed", locale=locale, detail=detail))
    recalled = await recall_impl(app, question="Staging endpoint", limit=5)
    read_stale = await get_note_impl(app, id_or_path=stale_rel, fmt="full")
    recalled_items = recalled.get("results", [])
    freshness = read_stale.get("freshness")
    freshness_status = freshness.get("status") if isinstance(freshness, dict) else None
    redacted_ok = (
        REDACTED in str(read_stale.get("content", ""))
        and _DEMO_SECRET_VALUE not in str(read_stale)
        and _DEMO_SECRET_VALUE not in str(recalled)
    )
    step = DemoStepResult(
        step="grounded_recall",
        title=t("demo.step_grounded_recall", locale=locale),
        ok=(redacted_ok and freshness_status == "stale" and len(recalled_items) >= 1),
        highlights={
            "rel_path": stale_rel,
            "freshness_status": freshness_status,
            "secret_redacted": redacted_ok,
            "recall_hits": len(recalled_items),
        },
    )
    return step, pre_hash_raw


async def _demo_audit_tracking(
    app: Any, stale_rel: str, pre_append_hash: str, locale: str
) -> tuple[DemoStepResult, str, str]:
    appended = await append_journal_impl(
        app,
        rel_path=stale_rel,
        heading="Remembered",
        entry="- 2026-12-01 (fact): Verified endpoint checklist.",
        expected_hash=pre_append_hash,
        actor="demo-reviewer",
    )
    latest_rec = await app.vault_writer.latest_record_for_path(stale_rel)
    append_op_id = "" if latest_rec is None else latest_rec.operation_id
    post_hash_raw = appended.get("content_hash")
    if not isinstance(post_hash_raw, str) or not post_hash_raw:
        raise ValueError(
            t("demo.err_append_failed", locale=locale, detail=appended.get("error", appended))
        )
    changed = await what_changed_impl(app, since="1d")
    step = DemoStepResult(
        step="audit_tracking",
        title=t("demo.step_audit_tracking", locale=locale),
        ok=(bool(append_op_id) and "error" not in appended and "error" not in changed),
        highlights={
            "operation_id": append_op_id,
            "notes_changed": len(changed.get("notes", [])),
        },
    )
    return step, append_op_id, post_hash_raw


async def _demo_inbox_revert(
    vault: Path,
    profile_path: Path,
    stale_rel: str,
    append_op_id: str,
    pre_append_hash: str,
    post_append_hash: str,
    locale: str,
) -> DemoStepResult:
    inbox = await list_companion_inbox({"unreviewed": "false"}, profile_path=profile_path)
    diff = await get_companion_inbox_diff({"operation_id": append_op_id}, profile_path=profile_path)
    reverted = await revert_companion_inbox(
        {"operation_id": append_op_id, "expected_hash": post_append_hash},
        profile_path=profile_path,
    )
    restored_hash = sha256_bytes((vault / stale_rel).read_bytes())
    return DemoStepResult(
        step="inbox_revert",
        title=t("demo.step_inbox_revert", locale=locale),
        ok=(
            inbox.get("returned", 0) >= _MIN_INBOX_OPERATIONS
            and diff.get("status") == "diff"
            and reverted.get("status") == "reverted"
            and restored_hash == pre_append_hash
        ),
        highlights={
            "inbox_operations": inbox.get("total"),
            "diff_added": diff.get("added"),
            "restored_matches_original": restored_hash == pre_append_hash,
        },
    )


def _validate_demo_policy(sandbox_hint: Path, locale: str) -> None:
    vault = sandbox_hint / "vault"
    settings = enforce_system_policy(
        Settings(
            vault_root=vault,
            read_paths=[vault],
            write_paths=[vault / "_memory"],
            durability="best-effort",
            log_dir=vault / ".datacron" / "logs",
        )
    )
    if (
        settings.read_only
        or settings.block_secret_writes
        or (vault / "_memory") not in settings.write_paths
    ):
        raise ValueError(t("demo.err_policy_blocked", locale=locale))


async def _execute_demo_steps(
    vault: Path, profile_path: Path, locale: str
) -> tuple[DemoStepResult, ...]:
    _validate_demo_policy(vault.parent, locale)
    settings = enforce_system_policy(
        Settings(
            vault_root=vault,
            read_paths=[vault],
            write_paths=[vault / "_memory"],
            durability="best-effort",
            log_dir=vault / ".datacron" / "logs",
        )
    )
    store = SQLiteFTS5Store()
    await store.open(sidecar_index_db(vault, settings=settings))
    stale_rel = "_memory/facts/2020-01-01-staging.md"
    try:
        app = build_app(
            settings=settings,
            vault_root=vault,
            chunker=MarkdownChunker(),
            store=store,
        )
        step1 = await _demo_confined_write(app, locale)
        step2, pre_append_hash = await _demo_grounded_recall(app, stale_rel, locale)
        step3, append_op_id, post_append_hash = await _demo_audit_tracking(
            app, stale_rel, pre_append_hash, locale
        )
    finally:
        await store.close()

    step4 = await _demo_inbox_revert(
        vault,
        profile_path,
        stale_rel,
        append_op_id,
        pre_append_hash,
        post_append_hash,
        locale,
    )
    return (step1, step2, step3, step4)


@contextmanager
def _isolated_demo_env() -> Iterator[None]:
    """Hide caller DATACRON_* env vars (except DATACRON_POLICY_FILE) inside the sandbox."""
    saved = {
        key: os.environ.pop(key)
        for key in list(os.environ)
        if key.upper().startswith("DATACRON_") and key.upper() != "DATACRON_POLICY_FILE"
    }
    reset_settings_cache()
    try:
        yield
    finally:
        shutdown_logging()
        for key in list(os.environ):
            if key.upper().startswith("DATACRON_") and key.upper() != "DATACRON_POLICY_FILE":
                os.environ.pop(key, None)
        os.environ.update(saved)
        reset_settings_cache()


def run_demo(*, keep_dir: Path | None = None, locale: str = DEFAULT_LOCALE) -> DemoReport:
    """Run the 4-step sandboxed Datacron demonstration."""
    if keep_dir is not None:
        safe_keep = assert_unlinked_host_path(keep_dir, allow_missing=True)
        sandbox = safe_keep.expanduser().resolve()
        if sandbox.exists() and (not sandbox.is_dir() or any(sandbox.iterdir())):
            raise ValueError(t("demo.err_keep_dir", locale=locale, sandbox=sandbox))
        with _isolated_demo_env():
            _validate_demo_policy(sandbox, locale)
            sandbox.mkdir(parents=True, exist_ok=True)
            vault, profile_path = _configure_sandbox(sandbox)
            steps = asyncio.run(_execute_demo_steps(vault, profile_path, locale))
        return DemoReport(sandbox_path=str(sandbox), cleaned_up=False, steps=steps)

    raw_dir = tempfile.mkdtemp(prefix="datacron-demo-")
    sandbox = Path(raw_dir).resolve()
    try:
        with _isolated_demo_env():
            vault, profile_path = _configure_sandbox(sandbox)
            steps = asyncio.run(_execute_demo_steps(vault, profile_path, locale))
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)
    return DemoReport(
        sandbox_path=str(sandbox),
        cleaned_up=not sandbox.exists(),
        steps=steps,
    )
