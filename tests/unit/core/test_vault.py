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
"""Tests for :mod:`datacron.core.vault`."""

from __future__ import annotations

import errno
import json
import sys
import time
from pathlib import Path

import pytest

from datacron.core.frontmatter import build_tiered_alias_index
from datacron.core.hashing import sha256_bytes
from datacron.core.vault import FilesystemVaultReader, JsonIdStore, build_configured_reader


class _SimulatedSharingViolationError(PermissionError):
    """Windows reports a transient sharing violation while another writer replaces a path."""

    def __init__(self, winerror: int) -> None:
        super().__init__(errno.EACCES, f"simulated Windows error {winerror}")
        self.winerror = winerror


@pytest.mark.asyncio
class TestReadNote:
    async def test_with_frontmatter(self, vault_reader: FilesystemVaultReader) -> None:
        note = await vault_reader.read_note(vault_reader.vault_root / "welcome.md")
        assert note.title == "Welcome to the Demo Vault"
        assert "welcome" in note.tags
        assert "intro" in note.tags
        assert "Welcome" in note.aliases
        assert note.rel_path == "welcome.md"
        assert len(note.id) == 26
        assert note.content_hash != ""
        assert len(note.content_hash) == 64

    async def test_read_note_absorbs_a_transient_windows_sharing_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A concurrent atomic replace must not turn a committed write into an error.

        This asserts the wiring, not the retry helper: reverting ``read_note`` to a
        bare ``read_bytes`` makes this fail while the helper's own tests still pass.
        """
        raw = b"# Concurrent\n\nBody\n"
        target = tmp_path / "concurrent.md"
        target.write_bytes(raw)
        real_read_bytes = Path.read_bytes
        attempts = 0

        def flaky_read(current: Path) -> bytes:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise _SimulatedSharingViolationError(32)
            return real_read_bytes(current)

        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(time, "sleep", lambda _seconds: None)
        monkeypatch.setattr(Path, "read_bytes", flaky_read)
        reader = FilesystemVaultReader(tmp_path)

        note = await reader.read_note(target)

        assert note.raw_content == raw.decode("utf-8")
        assert attempts == 2

    async def test_content_hash_uses_exact_disk_bytes(self, tmp_path: Path) -> None:
        raw = b"\xef\xbb\xbf# Exact\r\n\r\nBody\r\n"
        target = tmp_path / "exact.md"
        target.write_bytes(raw)
        reader = FilesystemVaultReader(tmp_path)

        note = await reader.read_note(target)

        assert note.raw_content == raw.decode("utf-8")
        assert note.content_hash == sha256_bytes(raw)

    async def test_no_frontmatter_uses_h1(self, vault_reader: FilesystemVaultReader) -> None:
        note = await vault_reader.read_note(vault_reader.vault_root / "no-frontmatter.md")
        assert note.title == "No Frontmatter Here"
        assert note.frontmatter == {}
        assert "code" in note.tags

    async def test_empty_note(self, vault_reader: FilesystemVaultReader) -> None:
        note = await vault_reader.read_note(vault_reader.vault_root / "empty.md")
        assert note.title == "empty"
        assert note.content == ""
        assert note.frontmatter == {}

    async def test_subfolder_uses_posix_separator(
        self, vault_reader: FilesystemVaultReader
    ) -> None:
        note = await vault_reader.read_note(
            vault_reader.vault_root / "subfolder" / "nested-thoughts.md"
        )
        assert note.rel_path == "subfolder/nested-thoughts.md"

    async def test_important_flag_preserved(self, vault_reader: FilesystemVaultReader) -> None:
        note = await vault_reader.read_note(vault_reader.vault_root / "important-note.md")
        assert note.frontmatter.get("important") is True

    async def test_rejects_path_outside_vault(
        self,
        vault_reader: FilesystemVaultReader,
        tmp_path: Path,
    ) -> None:
        outside = tmp_path / "outside.md"
        outside.write_text("# outside", encoding="utf-8")
        with pytest.raises(ValueError, match="outside the vault root"):
            await vault_reader.read_note(outside)

    async def test_missing_file_raises(self, vault_reader: FilesystemVaultReader) -> None:
        with pytest.raises(FileNotFoundError):
            await vault_reader.read_note(vault_reader.vault_root / "does-not-exist.md")

    async def test_invalid_frontmatter_keeps_note_with_empty_metadata(
        self,
        tmp_path: Path,
    ) -> None:
        target = tmp_path / "broken.md"
        target.write_text("---\ntags: [broken\n---\n# Broken\nBody text\n", encoding="utf-8")
        reader = FilesystemVaultReader(tmp_path)

        note = await reader.read_note(target)

        assert note.frontmatter == {}
        assert note.rel_path == "broken.md"
        assert "# Broken" in note.content
        assert "Body text" in note.content


@pytest.mark.asyncio
class TestListNotes:
    async def test_lists_all_markdown(self, vault_reader: FilesystemVaultReader) -> None:
        notes = await vault_reader.list_notes()
        rel_paths = {n.rel_path for n in notes}
        assert {
            "welcome.md",
            "no-frontmatter.md",
            "important-note.md",
            "empty.md",
            "code-snippets.md",
            "subfolder/nested-thoughts.md",
        } <= rel_paths

    async def test_skips_hidden_and_node_modules(
        self,
        vault_reader: FilesystemVaultReader,
    ) -> None:
        vault_root = vault_reader.vault_root
        hidden = vault_root / ".obsidian"
        hidden.mkdir()
        (hidden / "ignored.md").write_text("# nope", encoding="utf-8")
        node_modules = vault_root / "node_modules"
        node_modules.mkdir()
        (node_modules / "ignored.md").write_text("# nope", encoding="utf-8")

        notes = await vault_reader.list_notes()
        rel_paths = {note.rel_path for note in notes}
        assert {"welcome.md", "subfolder/nested-thoughts.md"} <= rel_paths
        assert not [path for path in rel_paths if ".obsidian" in path or "node_modules" in path]

    async def test_skips_configured_excluded_folders(self, tmp_vault: Path) -> None:
        attachments = tmp_vault / "_attachments"
        attachments.mkdir()
        (attachments / "ignored.md").write_text("# ignored", encoding="utf-8")
        nested = tmp_vault / "nested" / "_attachments"
        nested.mkdir(parents=True)
        (nested / "also-ignored.md").write_text("# ignored", encoding="utf-8")
        kept = tmp_vault / "nested" / "kept.md"
        kept.write_text("# kept", encoding="utf-8")
        reader = FilesystemVaultReader(
            tmp_vault,
            excluded_folders=frozenset({"_attachments"}),
        )

        notes = await reader.list_notes()
        rel_paths = {note.rel_path for note in notes}

        assert "nested/kept.md" in rel_paths
        assert "_attachments/ignored.md" not in rel_paths
        assert "nested/_attachments/also-ignored.md" not in rel_paths

    async def test_skips_configured_excluded_files(self, tmp_vault: Path) -> None:
        root_index = tmp_vault / "00_INDEX.md"
        root_index.write_text("# ignored", encoding="utf-8")
        nested = tmp_vault / "nested"
        nested.mkdir()
        nested_index = nested / "00_INDEX.md"
        nested_index.write_text("# also ignored", encoding="utf-8")
        kept = nested / "kept.md"
        kept.write_text("# kept", encoding="utf-8")
        reader = FilesystemVaultReader(
            tmp_vault,
            excluded_files=frozenset({"00_INDEX.md"}),
        )

        notes = await reader.list_notes()
        rel_paths = {note.rel_path for note in notes}

        assert "nested/kept.md" in rel_paths
        assert "00_INDEX.md" not in rel_paths
        assert "nested/00_INDEX.md" not in rel_paths

    async def test_folder_scope(self, vault_reader: FilesystemVaultReader) -> None:
        notes = await vault_reader.list_notes(folder="subfolder")
        assert {n.rel_path for n in notes} == {"subfolder/nested-thoughts.md"}

    async def test_limit_truncates(self, vault_reader: FilesystemVaultReader) -> None:
        notes = await vault_reader.list_notes(limit=2)
        assert len(notes) == 2

    async def test_folder_escape_rejected(self, vault_reader: FilesystemVaultReader) -> None:
        with pytest.raises(ValueError, match="escapes vault root"):
            await vault_reader.list_notes(folder="..")

    async def test_invalid_frontmatter_note_is_included(
        self,
        tmp_vault: Path,
    ) -> None:
        reader = FilesystemVaultReader(tmp_vault)
        baseline_count = len(await reader.list_notes())
        (tmp_vault / "broken-frontmatter.md").write_text(
            "---\ntags: [broken\n---\n# Broken\nBody text\n",
            encoding="utf-8",
        )

        notes = await reader.list_notes()
        by_path = {note.rel_path: note for note in notes}

        assert len(notes) == baseline_count + 1
        assert "broken-frontmatter.md" in by_path
        assert by_path["broken-frontmatter.md"].frontmatter == {}
        assert "Body text" in by_path["broken-frontmatter.md"].content


@pytest.mark.asyncio
class TestResolveAlias:
    async def test_resolves_title(self, vault_reader: FilesystemVaultReader) -> None:
        target = await vault_reader.resolve_alias("Important Note")
        assert target is not None
        assert len(target) == 26

    async def test_resolves_alias_field(self, vault_reader: FilesystemVaultReader) -> None:
        target = await vault_reader.resolve_alias("Hello")
        assert target is not None

    async def test_resolves_filename_stem(self, vault_reader: FilesystemVaultReader) -> None:
        target = await vault_reader.resolve_alias("no-frontmatter")
        assert target is not None

    async def test_missing_alias_returns_none(self, vault_reader: FilesystemVaultReader) -> None:
        assert await vault_reader.resolve_alias("Phantom Note") is None

    async def test_empty_alias_returns_none(self, vault_reader: FilesystemVaultReader) -> None:
        assert await vault_reader.resolve_alias("   ") is None

    async def test_title_wins_over_alias_global_priority(self, tmp_path: Path) -> None:
        """Strict global priority per contracts section 2.6: a title match on ANY note wins
        over an alias match on ANY other note, regardless of file iteration order.
        """
        # Note A: title "shared-key" (filename ordered AFTER B alphabetically)
        (tmp_path / "z-note.md").write_text(
            "---\ntitle: shared-key\n---\n# Body A\n", encoding="utf-8"
        )
        # Note B: alias "shared-key" (filename ordered BEFORE A -> iterated first)
        (tmp_path / "a-note.md").write_text(
            "---\ntitle: Note B\naliases: [shared-key]\n---\n# Body B\n",
            encoding="utf-8",
        )
        reader = FilesystemVaultReader(tmp_path)
        target = await reader.resolve_alias("shared-key")
        assert target is not None
        # Resolves to Note A (title-tier match), not Note B (alias-tier match)
        note_a = await reader.read_note(tmp_path / "z-note.md")
        assert target == note_a.id

    async def test_ambiguous_titles_return_none(self, tmp_path: Path) -> None:
        """Two notes claiming the same title at tier 1 -> unresolved, do not fall
        through to lower tiers."""
        (tmp_path / "one.md").write_text("---\ntitle: dup\n---\n# Body\n", encoding="utf-8")
        (tmp_path / "two.md").write_text("---\ntitle: dup\n---\n# Body\n", encoding="utf-8")
        reader = FilesystemVaultReader(tmp_path)
        assert await reader.resolve_alias("dup") is None

    async def test_invalidate_alias_cache_rebuilds_after_repeated_calls(
        self, tmp_path: Path
    ) -> None:
        reader = FilesystemVaultReader(tmp_path)
        assert await reader.resolve_alias("fresh-title") is None

        (tmp_path / "fresh.md").write_text(
            "---\ntitle: fresh-title\n---\n# Fresh\n",
            encoding="utf-8",
        )

        await reader.invalidate_alias_cache()
        await reader.invalidate_alias_cache()

        assert await reader.resolve_alias("fresh-title") is not None


@pytest.mark.asyncio
class TestIdPersistence:
    async def test_id_is_stable_across_reads(self, vault_reader: FilesystemVaultReader) -> None:
        note_a = await vault_reader.read_note(vault_reader.vault_root / "welcome.md")
        note_b = await vault_reader.read_note(vault_reader.vault_root / "welcome.md")
        assert note_a.id == note_b.id

    async def test_id_persisted_to_sidecar(self, tmp_vault: Path) -> None:
        reader = FilesystemVaultReader(tmp_vault)
        note = await reader.read_note(tmp_vault / "welcome.md")
        sidecar = tmp_vault / ".datacron" / "ulids.json"
        assert sidecar.exists()
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        assert data["welcome.md"] == note.id

    async def test_read_only_missing_id_is_stable_without_sidecar_write(
        self,
        tmp_vault: Path,
    ) -> None:
        sidecar = tmp_vault / ".datacron" / "ulids.json"
        sidecar.unlink(missing_ok=True)
        reader = FilesystemVaultReader(tmp_vault, read_only=True)

        first = await reader.read_note(tmp_vault / "welcome.md")
        second = await reader.read_note(tmp_vault / "welcome.md")

        assert first.id == second.id
        assert len(first.id) == 26
        assert not sidecar.exists()

    async def test_default_configured_reader_preserves_writable_indexing_contract(
        self,
        tmp_vault: Path,
    ) -> None:
        sidecar = tmp_vault / ".datacron" / "ulids.json"
        sidecar.unlink(missing_ok=True)
        read_only_reader = FilesystemVaultReader(tmp_vault, read_only=True)
        expected = await read_only_reader.read_note(tmp_vault / "welcome.md")

        writable_reader = build_configured_reader(tmp_vault)
        persisted = await writable_reader.read_note(tmp_vault / "welcome.md")

        assert persisted.id == expected.id
        assert json.loads(sidecar.read_text(encoding="utf-8")) == {"welcome.md": expected.id}

    async def test_frontmatter_id_honored(self, tmp_vault: Path) -> None:
        fixed_id = "01HQXR7K9YZ8M2N3PQRSTV4WX5"
        target = tmp_vault / "welcome.md"
        new_content = target.read_text(encoding="utf-8").replace(
            "title: Welcome to the Demo Vault",
            f"title: Welcome to the Demo Vault\nid: {fixed_id}",
        )
        target.write_text(new_content, encoding="utf-8")

        reader = FilesystemVaultReader(tmp_vault)
        note = await reader.read_note(target)
        assert note.id == fixed_id

    async def test_id_store_round_trip(self, tmp_path: Path) -> None:
        path = tmp_path / "ulids.json"
        store = JsonIdStore(path)
        assert await store.get("a.md") is None
        await store.set("a.md", "01HQXR7K9YZ8M2N3PQRSTV4WX5")
        snapshot = await store.snapshot()
        assert snapshot == {"a.md": "01HQXR7K9YZ8M2N3PQRSTV4WX5"}

        reloaded = JsonIdStore(path)
        assert await reloaded.get("a.md") == "01HQXR7K9YZ8M2N3PQRSTV4WX5"

    async def test_id_store_repairs_from_migrated_sidecar(self, tmp_path: Path) -> None:
        path = tmp_path / "ulids.json"
        migrated = tmp_path / "ulids.json.migrated"
        migrated.write_text(json.dumps({"a.md": "01HQXR7K9YZ8M2N3PQRSTV4WX5"}), encoding="utf-8")

        store = JsonIdStore(path)

        assert await store.get("a.md") == "01HQXR7K9YZ8M2N3PQRSTV4WX5"
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "a.md": "01HQXR7K9YZ8M2N3PQRSTV4WX5"
        }

    async def test_read_only_id_store_uses_migrated_mapping_without_repair(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "ulids.json"
        migrated = tmp_path / "ulids.json.migrated"
        migrated.write_text(
            json.dumps({"a.md": "01HQXR7K9YZ8M2N3PQRSTV4WX5"}),
            encoding="utf-8",
        )

        store = JsonIdStore(path, read_only=True)

        assert await store.get("a.md") == "01HQXR7K9YZ8M2N3PQRSTV4WX5"
        assert not path.exists()

    async def test_migrated_sidecar_wins_over_generated_duplicate(self, tmp_path: Path) -> None:
        path = tmp_path / "ulids.json"
        migrated = tmp_path / "ulids.json.migrated"
        path.write_text(json.dumps({"a.md": "01HQXR7K9YZ8M2N3PQRSTV4WX6"}), encoding="utf-8")
        migrated.write_text(json.dumps({"a.md": "01HQXR7K9YZ8M2N3PQRSTV4WX5"}), encoding="utf-8")

        store = JsonIdStore(path)

        assert await store.get("a.md") == "01HQXR7K9YZ8M2N3PQRSTV4WX5"


class TestAliasIndexRebuildCost:
    """The alias index is dropped after every write, so its rebuild is a hot path."""

    @staticmethod
    def _write_varied_vault(vault: Path) -> None:
        """Write notes covering every shape the alias tiers resolve differently."""
        (vault / "plain.md").write_text(
            "---\ntitle: Plain Title\naliases:\n  - plain-one\n  - plain-two\n---\n\nBody.\n",
            encoding="utf-8",
        )
        (vault / "from-h1.md").write_text("# Heading Title\n\nBody.\n", encoding="utf-8")
        (vault / "no-title.md").write_text("Body with no heading.\n", encoding="utf-8")
        (vault / "empty-h1.md").write_text("#\n\nBody.\n", encoding="utf-8")
        (vault / "scalar-alias.md").write_text(
            "---\naliases: single\n---\n\n# Scalar\n\nBody.\n", encoding="utf-8"
        )
        (vault / "empty-alias.md").write_text(
            "---\naliases: []\n---\n\n# Empty\n\nBody.\n", encoding="utf-8"
        )
        (vault / "accents.md").write_text(
            "---\ntitle: Reunion Equipe\naliases:\n  - reunion\n---\n\nBody.\n",
            encoding="utf-8",
        )
        (vault / "clash-a.md").write_text(
            "---\ntitle: Shared Title\n---\n\nBody.\n", encoding="utf-8"
        )
        (vault / "clash-b.md").write_text(
            "---\ntitle: Shared Title\n---\n\nBody.\n", encoding="utf-8"
        )
        (vault / "shadowing.md").write_text(
            "---\ntitle: plain-one\n---\n\nBody.\n", encoding="utf-8"
        )

    @staticmethod
    async def _index_from_full_notes(
        reader: FilesystemVaultReader, vault: Path
    ) -> dict[str, str | None]:
        """Build the alias index the way it was built before records existed."""
        notes = [await reader.read_note(path) for path in sorted(vault.rglob("*.md"))]
        return build_tiered_alias_index(
            notes,
            identity=lambda note: note.id,
            title=lambda note: (note.title,),
            stem=lambda note: (Path(note.rel_path).stem,),
            aliases=lambda note: note.aliases,
            normalize=lambda value: value.strip().lower(),
        )

    async def test_records_resolve_exactly_like_whole_notes(self, tmp_path: Path) -> None:
        """Reading four fields instead of the whole note must not move one answer.

        The alias index decides which note a wikilink points at, so a build that is
        cheaper but not identical would silently reroute backlinks. The cases cover
        every tier and every shape of the two inputs that are not stored verbatim:
        a title resolved from frontmatter, from an H1, from an empty H1 and from the
        filename, and aliases given as a list, as a scalar and as an empty list.
        """
        vault = tmp_path / "vault"
        vault.mkdir()
        self._write_varied_vault(vault)
        reader = FilesystemVaultReader(vault)

        from_records = await reader._build_alias_index()
        from_notes = await self._index_from_full_notes(reader, vault)

        assert from_records == from_notes
        # Guard the guard: comparing two empty mappings would also pass.
        assert len(from_records) > 10
        assert from_records["plain-two"] is not None
        assert from_records["shared title"] is None

    async def test_a_rebuild_rereads_only_the_notes_whose_file_moved(self, tmp_path: Path) -> None:
        """Dropping the resolved index must not re-read notes that cannot have changed.

        The index is dropped after every write, so this rebuild runs once per write in
        the loop of writing a note and then asking for its backlinks. Re-reading every
        note to rebuild it made that loop cost the whole vault.
        """
        vault = tmp_path / "vault"
        vault.mkdir()
        self._write_varied_vault(vault)
        reader = FilesystemVaultReader(vault)
        await reader.resolve_alias("plain-one")

        read_paths: list[Path] = []
        original = FilesystemVaultReader._read_alias_record

        async def _recording(
            self: FilesystemVaultReader, path: Path, fingerprint: tuple[int, int]
        ) -> object:
            read_paths.append(path)
            return await original(self, path, fingerprint)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(FilesystemVaultReader, "_read_alias_record", _recording)
            await reader.invalidate_alias_cache()
            assert await reader.resolve_alias("plain-one") is not None
            assert read_paths == []

            (vault / "plain.md").write_text(
                "---\ntitle: Plain Title\naliases:\n  - renamed-alias\n---\n\nBody.\n",
                encoding="utf-8",
            )
            await reader.invalidate_alias_cache()
            assert await reader.resolve_alias("renamed-alias") is not None

        assert [path.name for path in read_paths] == ["plain.md"]
        # "plain-one" survives as the title of another note, which is the tier order
        # working; "plain-two" existed only as an alias of the note just rewritten.
        assert await reader.resolve_alias("plain-two") is None

    async def test_a_rebuild_forgets_a_note_that_was_deleted(self, tmp_path: Path) -> None:
        """A remembered record must not outlive the file it was read from."""
        vault = tmp_path / "vault"
        vault.mkdir()
        self._write_varied_vault(vault)
        reader = FilesystemVaultReader(vault)
        assert await reader.resolve_alias("plain-two") is not None

        (vault / "plain.md").unlink()
        await reader.invalidate_alias_cache()

        assert await reader.resolve_alias("plain-two") is None


async def test_a_symlinked_note_is_walked_once_under_its_real_path(tmp_path: Path) -> None:
    """Keyed under the link and the target, one identity had two paths.

    reconcile then raised DuplicateNoteIdentityError, which failed every
    index-backed tool for the whole vault.
    """
    vault = tmp_path / "vault"
    (vault / "Projects").mkdir(parents=True)
    real = vault / "Projects" / "real.md"
    real.write_text("---\nid: 01J00000000000000000000161\n---\n# Real\n", encoding="utf-8")
    try:
        (vault / "alias.md").symlink_to(real)
    except OSError:
        pytest.skip("creating a symlink needs a privilege this host does not grant")
    reader = FilesystemVaultReader(vault)

    walked = await reader.stat_notes()

    assert set(walked) == {"Projects/real.md"}


async def test_the_walk_keeps_os_walk_order_and_exclusions(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    for rel_path in ("b.md", "a.md", "z/y.md", "z/x.md", "c/w.md", ".hidden/v.md", "n.txt"):
        path = vault / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# T\n", encoding="utf-8")
    reader = FilesystemVaultReader(vault)

    assert list(await reader.stat_notes()) == ["a.md", "b.md", "c/w.md", "z/x.md", "z/y.md"]
