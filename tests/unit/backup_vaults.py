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
"""Disposable vaults and writers shared by the backup tests."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from datacron.backup.layout import VaultSources, discover_sources
from datacron.bootstrap import initialize_vault
from datacron.core.config import Settings, VaultConfig
from datacron.core.hashing import sha256_bytes
from datacron.core.operation_log import OperationContext
from datacron.core.vault_writer import FilesystemVaultWriter
from datacron.setup_wizard import default_write_paths


@dataclass
class Vaults:
    vault: Path
    memory: Path | None
    settings: Settings

    @property
    def base(self) -> Path:
        return self.memory or self.vault

    def sources(self) -> VaultSources:
        sources, _ = discover_sources(self.vault, self.memory, self.settings)
        return sources

    def writer(self, *, lock_timeout: float = 5.0) -> FilesystemVaultWriter:
        settings = self.settings.model_copy(update={"vault_lock_timeout_seconds": lock_timeout})
        return FilesystemVaultWriter(self.vault, settings, VaultConfig())

    def write(self, rel_path: str, text: str) -> str:
        """Write through the real writer, so journal and history are produced."""
        target = (self.base if rel_path.startswith("_memory/") else self.vault) / rel_path
        previous = sha256_bytes(target.read_bytes()) if target.is_file() else None
        return asyncio.run(
            self.writer().write_note_atomic(
                rel_path,
                text,
                overwrite=previous is not None,
                expected_hash=previous,
                operation=OperationContext("write", "test", "test", {}),
            )
        )


def make_vaults(root: Path, *, dual: bool = False) -> Vaults:
    vault = (root / "docs").resolve()
    memory = (root / "memory").resolve() if dual else None
    vault.mkdir(parents=True)
    initialize_vault(memory or vault)
    ((memory or vault) / "_memory").mkdir(exist_ok=True)
    roots = [vault] if memory is None else [vault, memory]
    settings = Settings(
        vault_root=vault,
        memory_root=memory,
        read_paths=roots,
        write_paths=default_write_paths(vault, memory),
        durability="best-effort",
    )
    return Vaults(vault, memory, settings)


def tree(root: Path, *top_names: str) -> dict[str, bytes]:
    """Return every file under the named folders of ``root``, by relative path."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for name in top_names
        for path in sorted((root / name).rglob("*"))
        if path.is_file()
    }
