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
"""Regressions for the 2026-12-21 audit, small core fixes (lot 6)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import frontmatter
import pytest
from typer.testing import CliRunner

from datacron import bootstrap
from datacron.cli import app
from datacron.core.config import OrganizationConfig, Settings, VaultConfig
from datacron.core.durability import (
    VAULT_CONFIG_LOCK_KEY,
    DurabilityStatus,
    WritePolicy,
    hold_advisory_lock,
)
from datacron.core.frontmatter import (
    FrontmatterError,
    parse,
    serialize,
    strict_frontmatter_block,
)
from datacron.core.frontmatter_edit import serialize_preserving_frontmatter
from datacron.core.hashing import sha256_bytes
from datacron.core.scope import SingleTenantVaultScope
from datacron.i18n import t
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.indexing.rebuild import rebuild_index_atomic
from datacron.memory_compaction import compact_vault_memory
from datacron.organization.planner import plan_organization
from datacron.scrubber import ScrubState, run_integrity_scrub

# --- integrity scrub: a write that lands during the pass ---


class _LiveIndex:
    """The real index, plus the rows a concurrent writer changes during the pass."""

    def __init__(self, store: SQLiteFTS5Store) -> None:
        self.store = store
        self.rewritten: dict[str, str] = {}
        self.removed: set[str] = set()

    async def stats(self) -> Any:
        return await self.store.stats()

    async def list_indexed_notes(self) -> dict[str, tuple[str, str]]:
        rows = await self.store.list_indexed_notes()
        for rel_path, content_hash in self.rewritten.items():
            rows[rel_path] = (rows[rel_path][0], content_hash)
        return {key: value for key, value in rows.items() if key not in self.removed}


async def _scrub_with_concurrent_write(tmp_path: Path, change: str) -> ScrubState:
    vault = tmp_path / "vault"
    vault.mkdir()
    for name, note_id in (("a.md", "1"), ("b.md", "2")):
        (vault / name).write_text(
            serialize({"id": f"01J0000000000000000000000{note_id}", "title": name}, "old\n"),
            encoding="utf-8",
            newline="\n",
        )
    settings = Settings(
        read_paths=[vault],
        write_paths=[vault],
        vault_root=vault,
        log_dir=tmp_path / "logs",
        scrub_notes_per_second=1_000_000.0,
        scrub_mebibytes_per_second=1_000_000.0,
    )
    await rebuild_index_atomic(vault, settings, VaultConfig())
    store = SQLiteFTS5Store()
    await store.open(vault / ".datacron" / "index" / "datacron.db", read_only=True)
    index = _LiveIndex(store)

    def write_during_pass(rel_path: str) -> None:
        if rel_path != "a.md":
            return
        target = vault / "b.md"
        if change == "delete":
            target.unlink()
            index.removed.add("b.md")
            return
        data = target.read_bytes().replace(b"old", b"new")
        target.write_bytes(data)
        if change == "journaled":
            index.rewritten["b.md"] = sha256_bytes(data)

    try:
        return await run_integrity_scrub(
            vault,
            settings,
            SingleTenantVaultScope(vault, settings),
            WritePolicy(
                settings,
                DurabilityStatus(backend="test", directory_flush_supported=True),
            ),
            index,  # type: ignore[arg-type]
            note_observer=write_during_pass,
        )
    finally:
        await store.close()


@pytest.mark.parametrize("change", ["journaled", "delete"])
async def test_scrub_judges_a_mismatch_against_the_current_index(
    tmp_path: Path, change: str
) -> None:
    state = await _scrub_with_concurrent_write(tmp_path, change)
    assert state.completed
    assert [item for item in state.anomalies if item.source == "note"] == []


async def test_scrub_still_reports_a_change_the_index_does_not_know(tmp_path: Path) -> None:
    state = await _scrub_with_concurrent_write(tmp_path, "corrupt")
    notes = [item for item in state.anomalies if item.source == "note"]
    assert [(item.rel_path, item.kind) for item in notes] == [("b.md", "content_hash_mismatch")]


# --- memory compaction: a secret in one month ---


async def test_a_month_holding_a_secret_is_skipped_and_the_next_one_compacts(
    tmp_path: Path,
) -> None:
    docs = tmp_path / "docs"
    memory = tmp_path / "memory"
    docs.mkdir()
    bootstrap.initialize_vault(memory)
    journal = memory / "_memory" / "journal"
    journal.mkdir(parents=True, exist_ok=True)
    secret = "token: ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2
    for stem, note_id, body in (
        ("2026-01-10", "01J00000000000000000000601", secret),
        ("2026-02-10", "01J00000000000000000000602", "Nothing private."),
    ):
        (journal / f"{stem}.md").write_text(
            f"---\nid: {note_id}\ntitle: {stem}\n---\n{body}\n", encoding="utf-8"
        )
    settings = Settings(
        vault_root=docs,
        memory_root=memory,
        read_paths=[docs, memory],
        write_paths=[memory / "_memory"],
        block_secret_writes=True,
    )

    report = await compact_vault_memory(
        docs, settings=settings, dry_run=False, reference_date=date(2026, 6, 1)
    )

    assert report.digests_written == 1
    assert report.compacted_count == 1
    assert (memory / "_memory" / "archive" / "journal-2026-02.md").is_file()
    assert not (memory / "_memory" / "archive" / "journal-2026-01.md").exists()
    skipped = {item.rel_path for item in report.skipped_notes}
    assert skipped == {
        "_memory/archive/journal-2026-01.md",
        "_memory/journal/2026-01-10.md",
    }
    assert all("ghp_" not in item.reason for item in report.skipped_notes)


# --- frontmatter ---


@pytest.mark.parametrize("key", ["content", "handler"])
@pytest.mark.parametrize("strict_keys", [False, True])
def test_a_key_named_like_a_parser_argument_is_ordinary(key: str, strict_keys: bool) -> None:
    raw = f"---\ntitle: a\n{key}: value\n---\nbody\n"
    metadata, body = parse(raw, strict_keys=strict_keys)
    assert metadata == {"title": "a", key: "value"}
    assert body == "body"
    metadata["title"] = "b"
    edited = serialize_preserving_frontmatter(raw, metadata, "body\n", has_bom=False)
    assert edited == f"---\ntitle: b\n{key}: value\n---\nbody\n"


@pytest.mark.parametrize(
    "raw",
    [
        "---\nid: 01J\ntitle: a\ntags: [x, y]\nvalid_from: 2026-01-01\n---\n\n# H\n\ntext\n\n",
        "---\r\ntitle: a\r\nn: 14:30\r\n---\r\nbody\r\n",
        "---\n- a list\n---\nbody\n",
        "---\n---\nbody\n",
        "---\nunclosed\n",
    ],
)
def test_ordinary_notes_parse_as_the_previous_parser_read_them(raw: str) -> None:
    post = frontmatter.loads(raw)
    expected: dict[str, Any] = dict(post.metadata)
    if "valid_from" in expected:
        expected["valid_from"] = expected["valid_from"].isoformat()
    assert parse(raw) == (expected, post.content)


def test_a_non_string_key_still_refuses_a_rewrite() -> None:
    raw = "---\ntitle: a\n2026: year\n---\nbody\n"
    assert parse(raw)[0] == {"title": "a"}
    with pytest.raises(FrontmatterError, match="keys must be strings"):
        parse(raw, strict_keys=True)


@pytest.mark.parametrize(
    ("before", "after"),
    [("1", True), ("0", False), ("true", 1), ("1", 1.0), ("[1, 0]", [True, False])],
)
def test_a_change_between_equal_python_values_is_written(before: str, after: object) -> None:
    raw = f"---\ntitle: a\nflag: {before}\n---\nbody\n"
    metadata, _ = parse(raw)
    metadata["flag"] = after
    edited = serialize_preserving_frontmatter(raw, metadata, "body\n", has_bom=False)
    written = parse(edited)[0]["flag"]
    assert repr(written) == repr(after)


def test_an_unchanged_note_keeps_its_bytes() -> None:
    raw = "---\ntitle: a  # kept\nflag: 1\nratio: .nan\nlist: [.nan, 1.0, true]\n---\nbody\n"
    metadata, _ = parse(raw)
    assert serialize_preserving_frontmatter(raw, metadata, "body\n", has_bom=False) == raw


def test_an_indented_rule_in_a_block_scalar_does_not_close_the_frontmatter() -> None:
    text = "---\nnote: |\n  above\n  ---\nother: b\n---\nbody\n"
    assert strict_frontmatter_block(text) == "note: |\n  above\n  ---\nother: b"


# --- organization planner ---


def test_an_unreadable_folder_is_reported_as_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "_memory" / "locked").mkdir(parents=True)
    real_iterdir = Path.iterdir

    def iterdir(path: Path) -> Any:
        if path.name == "locked":
            raise PermissionError("denied")
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    organization = OrganizationConfig.model_validate(
        {"scope": "_memory", "rules": [{"tag": "memory/fact", "folder": "_memory/facts"}]}
    )

    plan = plan_organization(tmp_path, VaultConfig(organization=organization))

    assert [(item.rel_path, item.reason) for item in plan.skipped] == [
        ("_memory/locked/", "PermissionError")
    ]
    assert plan.scanned == plan.governed + plan.unmatched + len(plan.skipped)
    assert not plan.has_deviations


@pytest.mark.parametrize(
    ("locale", "expected"), [("en", "at\nleast one deviation"), ("fr", "au moins un écart")]
)
def test_reorganize_help_describes_exit_code_one(locale: str, expected: str) -> None:
    assert expected in t("cli.reorganize.help", locale=locale)


# --- init --force under a held configuration lock ---


def test_init_force_reports_a_busy_lock_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    bootstrap.initialize_vault(vault)
    monkeypatch.setattr(bootstrap, "DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS", 0.2)
    with hold_advisory_lock(vault / ".datacron", key=VAULT_CONFIG_LOCK_KEY, timeout_seconds=1.0):
        result = CliRunner().invoke(app, ["init", str(vault), "--force"])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
