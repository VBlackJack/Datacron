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
"""Regressions for the 2026-12-08 audit, integrity lot (B)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

from datacron import config_contract, reliability
from datacron.bootstrap import initialize_vault
from datacron.config_contract import (
    VAULT_CONFIG_LOCK_KEY,
    ConfigCasConflictError,
    read_vault_config_snapshot,
    write_companion_profile_cas,
    write_vault_config_cas,
)
from datacron.core.batch_transaction import _rel_path_is_admitted
from datacron.core.config import Settings
from datacron.core.paths import resolve_sidecar_root, sidecar_vault_config
from datacron.core.scope import LinkedPathError, NoteAdmissionError, SingleTenantVaultScope
from datacron.core.vault import FilesystemVaultReader, NoteAdmissionPolicy
from datacron.core.vault_writer import hold_sidecar_lock
from datacron.organization import manifest, planner

_SHORT_LOCK_TIMEOUT: Final[float] = 0.2
_NFC_FOLDER: Final[str] = "Priv\u00e9"
_NFD_FOLDER: Final[str] = "Prive\u0301"
_NFC_FILE: Final[str] = "Secret\u00e9.md"
_NFD_FILE: Final[str] = "Secrete\u0301.md"
_NOTE_BODY: Final[str] = "# Note\n\nbody\n"


def _make_dir_link(link: Path, target: Path) -> None:
    """Create a junction on Windows, a symlink elsewhere; skip when neither works."""
    try:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(target, link, target_is_directory=True)
    except OSError as exc:  # pragma: no cover - depends on the host
        pytest.skip(f"directory link creation unavailable: {exc}")


def _settings(vault: Path) -> Settings:
    return Settings(
        vault_root=vault,
        read_paths=[vault],
        write_paths=[vault],
        vault_lock_timeout_seconds=_SHORT_LOCK_TIMEOUT,
    )


# SEC-4: bootstrap refuses linked sidecars and writes VAULT.yaml atomically.


def test_initialize_vault_refuses_linked_sidecar(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    elsewhere = tmp_path / "elsewhere"
    vault.mkdir()
    elsewhere.mkdir()
    _make_dir_link(vault / ".datacron", elsewhere)

    with pytest.raises(LinkedPathError):
        initialize_vault(vault)

    assert list(elsewhere.iterdir()) == []


def test_initialize_vault_force_leaves_a_complete_file(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    first = initialize_vault(vault)
    second = initialize_vault(vault, force=True)

    assert first.vault_id != second.vault_id
    parsed = yaml.safe_load(second.config_path.read_text(encoding="utf-8"))
    assert parsed["vault_id"] == second.vault_id
    leftovers = [p.name for p in second.config_path.parent.iterdir() if p.suffix == ".tmp"]
    assert leftovers == []


# SEC-3: read-check-write of the two config files runs under an advisory lock.


def _initialized(tmp_path: Path) -> tuple[Path, Settings]:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    return vault, _settings(vault)


def test_vault_config_write_is_refused_while_the_lock_is_held(tmp_path: Path) -> None:
    vault, settings = _initialized(tmp_path)
    cfg_path = sidecar_vault_config(vault.resolve(), settings=settings)
    before = cfg_path.read_bytes()

    with (
        hold_sidecar_lock(
            cfg_path.parent,
            anchor=resolve_sidecar_root(vault.resolve(), settings=settings),
            key=VAULT_CONFIG_LOCK_KEY,
            timeout_seconds=_SHORT_LOCK_TIMEOUT,
        ),
        pytest.raises(ConfigCasConflictError),
    ):
        write_vault_config_cas(vault, {"excluded_files": ["held.md"]}, settings=settings)

    assert cfg_path.read_bytes() == before


def test_vault_config_dry_run_creates_no_locks_directory(tmp_path: Path) -> None:
    vault, settings = _initialized(tmp_path)
    cfg_path = sidecar_vault_config(vault.resolve(), settings=settings)

    snapshot = write_vault_config_cas(
        vault, {"excluded_files": ["dry.md"]}, settings=settings, dry_run=True
    )

    assert snapshot.present
    assert not (cfg_path.parent / "locks").exists()


def test_vault_config_second_write_with_stale_hash_conflicts(tmp_path: Path) -> None:
    vault, settings = _initialized(tmp_path)
    stale = read_vault_config_snapshot(vault, settings=settings).content_hash

    write_vault_config_cas(
        vault, {"excluded_files": ["one.md"]}, settings=settings, expected_hash=stale
    )
    with pytest.raises(ConfigCasConflictError):
        write_vault_config_cas(
            vault, {"excluded_files": ["two.md"]}, settings=settings, expected_hash=stale
        )


def test_companion_profile_write_is_refused_while_the_lock_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config_contract, "DEFAULT_VAULT_LOCK_TIMEOUT_SECONDS", _SHORT_LOCK_TIMEOUT)
    profile_path = tmp_path / "profile" / "companion.json"
    profile_path.parent.mkdir()

    with (
        hold_sidecar_lock(
            profile_path.parent,
            anchor=profile_path.parent,
            key=config_contract.COMPANION_PROFILE_LOCK_KEY,
            timeout_seconds=_SHORT_LOCK_TIMEOUT,
        ),
        pytest.raises(ConfigCasConflictError),
    ):
        write_companion_profile_cas({"ui_language": "en"}, path=profile_path)

    assert not profile_path.exists()
    snapshot = write_companion_profile_cas({"ui_language": "en"}, path=profile_path)
    assert snapshot.present
    assert profile_path.is_file()


# SEC-1: exclusions match across Unicode normalization forms.


@pytest.mark.parametrize(
    ("configured", "on_disk"),
    [(_NFC_FOLDER, _NFD_FOLDER), (_NFD_FOLDER, _NFC_FOLDER), ("Private", "PRIVATE")],
)
def test_policy_matches_folder_across_normalization(configured: str, on_disk: str) -> None:
    policy = NoteAdmissionPolicy(
        excluded_folders=frozenset({configured}), excluded_files=frozenset()
    )

    assert policy.excludes_folder(on_disk)
    assert not policy.excludes_folder("Other")
    assert not _rel_path_is_admitted(f"{on_disk}/note.md", policy)


@pytest.mark.parametrize(
    ("configured", "on_disk"),
    [(_NFC_FILE, _NFD_FILE), (_NFD_FILE, _NFC_FILE), ("skip.md", "SKIP.md")],
)
def test_policy_matches_file_across_normalization(configured: str, on_disk: str) -> None:
    policy = NoteAdmissionPolicy(
        excluded_folders=frozenset(), excluded_files=frozenset({configured})
    )

    assert policy.excludes_file(on_disk)
    assert not _rel_path_is_admitted(on_disk, policy)
    assert _rel_path_is_admitted("kept.md", policy)


@pytest.mark.parametrize(
    ("configured", "on_disk"),
    [(_NFC_FOLDER, _NFD_FOLDER), (_NFD_FOLDER, _NFC_FOLDER)],
)
async def test_reader_and_scope_omit_the_excluded_folder(
    tmp_path: Path, configured: str, on_disk: str
) -> None:
    vault = tmp_path / "vault"
    (vault / on_disk).mkdir(parents=True)
    (vault / on_disk / "hidden.md").write_text(_NOTE_BODY, encoding="utf-8")
    (vault / "shown.md").write_text(_NOTE_BODY, encoding="utf-8")
    policy = NoteAdmissionPolicy(
        excluded_folders=frozenset({configured}), excluded_files=frozenset()
    )

    reader = FilesystemVaultReader(vault, admission_policy=policy)
    stats = await reader.stat_notes()
    assert list(stats) == ["shown.md"]

    scope = SingleTenantVaultScope(vault, _settings(vault), admission_policy=policy)
    rel_path = f"{on_disk}/hidden.md"
    assert not scope.allows_note_rel_path(rel_path)
    with pytest.raises(NoteAdmissionError):
        scope.authorize_note_rel_path(rel_path)
    assert scope.allows_note_rel_path("shown.md")


# SEC-1 (second pass): the other admission sites agree with the NFC keys.


class _PolicyScope:
    """Minimal scope stand-in exposing only the admission policy."""

    def __init__(self, policy: NoteAdmissionPolicy) -> None:
        self.admission_policy = policy


_NORMALIZATION_PAIRS: Final = [(_NFC_FOLDER, _NFD_FOLDER), (_NFD_FOLDER, _NFC_FOLDER)]


@pytest.mark.parametrize(("configured", "on_disk"), _NORMALIZATION_PAIRS)
def test_reliability_admission_honours_normalization(configured: str, on_disk: str) -> None:
    policy = NoteAdmissionPolicy(
        excluded_folders=frozenset({configured}), excluded_files=frozenset({_NFC_FILE})
    )

    assert not reliability._is_admitted(f"{on_disk}/note.md", policy)
    assert not reliability._is_admitted(_NFD_FILE, policy)
    assert reliability._is_admitted("kept/note.md", policy)


@pytest.mark.parametrize(("configured", "on_disk"), _NORMALIZATION_PAIRS)
def test_planner_skips_the_excluded_directory(
    tmp_path: Path, configured: str, on_disk: str
) -> None:
    (tmp_path / on_disk / "inner").mkdir(parents=True)
    policy = NoteAdmissionPolicy(
        excluded_folders=frozenset({configured}), excluded_files=frozenset()
    )

    assert planner._directory_is_excluded(tmp_path / on_disk / "inner", tmp_path, policy)
    assert not planner._directory_is_excluded(tmp_path, tmp_path, policy)


@pytest.mark.parametrize(("configured", "on_disk"), _NORMALIZATION_PAIRS)
def test_manifest_admission_honours_normalization(configured: str, on_disk: str) -> None:
    policy = NoteAdmissionPolicy(
        excluded_folders=frozenset({configured}), excluded_files=frozenset({_NFC_FILE})
    )
    scope: Any = _PolicyScope(policy)

    assert manifest._scope_excludes_folder(scope)(on_disk)
    with pytest.raises(manifest.OrganizationManifestError):
        manifest._assert_target_note_admitted(scope, f"{on_disk}/note.md")
    with pytest.raises(manifest.OrganizationManifestError):
        manifest._assert_target_note_admitted(scope, _NFD_FILE)
