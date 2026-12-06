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
"""``datacron doctor`` uses the memory root of the client entries for every check."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.companion.api import get_companion_doctor
from datacron.config_contract import write_companion_profile_cas
from datacron.core.config import Settings
from datacron.core.paths import sidecar_index_db, sidecar_vault_config
from datacron.doctor import build_support_bundle, run_doctor
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.installers.mcp_clients import ClientTarget

_OPS_DOMAIN: dict[str, Any] = {"ops": {"root": "ops", "directory_naming": "{slug}-runbook"}}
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
    "routing": {"error_fix": "troubleshooting"},
}
_NOTE = "---\nid: {ident}\ntitle: {title}\n---\n# {title}\n"


async def _touch_index(db_path: Path) -> None:
    store = SQLiteFTS5Store()
    await store.open(db_path)
    await store.close()


def _write_note(path: Path, ident: str, title: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_NOTE.format(ident=ident, title=title), encoding="utf-8")


def _dual(tmp_path: Path, memory_name: str = "memory") -> tuple[Path, Path]:
    """A docs vault with no sidecar and a memory vault holding the sidecar and one fact."""
    vault = tmp_path / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    _write_note(vault / "hello.md", "01J00000000000000000000011", "Hello")
    memory = tmp_path / memory_name
    initialize_vault(memory)
    _write_note(memory / "_memory" / "fact.md", "01J00000000000000000000012", "Fact")
    asyncio.run(_touch_index(sidecar_index_db(memory)))
    return vault.resolve(), memory.resolve()


def _set_domains(memory: Path, domains: dict[str, Any]) -> None:
    config_path = sidecar_vault_config(memory)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    config["runbooks"] = {"templates": {"infra": _TEMPLATE}, "domains": domains}
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def _register(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clients: Sequence[tuple[str, str, dict[str, str]]],
) -> None:
    """Route client discovery to temp configs, one per ``(id, display name, env)``."""
    targets: list[ClientTarget] = []
    for client_id, display_name, env in clients:
        config = tmp_path / "clients" / client_id / "mcp.json"
        config.parent.mkdir(parents=True)
        config.write_text(
            json.dumps({"mcpServers": {"datacron": {"command": "x", "args": [], "env": env}}}),
            encoding="utf-8",
        )
        targets.append(ClientTarget(client_id, display_name, "user", config, "json-mcpservers"))
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: targets)


def _env(vault: Path, memory: Path | None = None) -> dict[str, str]:
    env = {"DATACRON_VAULT_ROOT": str(vault)}
    if memory is not None:
        env["DATACRON_MEMORY_ROOT"] = str(memory)
    return env


def _terminal(vault: Path, **extra: Any) -> Settings:
    return Settings(vault_root=vault, read_paths=[vault], write_paths=[], **extra)


def _rows(vault: Path, settings: Settings | None = None, **kwargs: Any) -> dict[str, Any]:
    report = run_doctor(vault, settings=settings or _terminal(vault), **kwargs)
    return {row.name: row.to_dict() for row in report.checks}


def test_one_agreeing_entry_makes_every_check_use_the_memory_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path)
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, memory))])

    rows = _rows(vault)

    assert rows["vault_config"]["status"] == "ok"
    assert rows["vault_config"]["details"]["config_path"] == str(sidecar_vault_config(memory))
    assert rows["search_index"]["status"] == "ok"
    assert rows["search_index"]["details"]["db_path"] == str(sidecar_index_db(memory))
    assert rows["vault_directory"]["details"]["note_count"] == 2
    assert rows["health_scan"]["details"]["notes_count"] == 2
    row = rows["memory_root"]
    assert row["status"] == "ok"
    assert "Cursor" in row["summary"]
    assert row["details"]["source"] == "client_config"
    assert row["details"]["memory_root"] == str(memory)
    assert row["details"]["client_memory_roots"] == [
        {"clients": ["Cursor"], "memory_root": str(memory)}
    ]
    assert next(iter(rows)) == "memory_root"


def test_runbook_domains_of_the_memory_config_reach_the_write_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path)
    _set_domains(memory, _OPS_DOMAIN)
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, memory))])

    check = _rows(vault)["write_boundary"]

    assert check["status"] == "error"
    assert "Cursor" in check["remediation"]


def test_runbook_domains_validate_once_the_folder_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path)
    _set_domains(memory, _OPS_DOMAIN)
    (memory / "_runbooks" / "ops").mkdir(parents=True)
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, memory))])

    assert _rows(vault)["write_boundary"]["status"] != "error"


def test_terminal_memory_root_wins_and_adds_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path)
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, memory))])

    rows = _rows(vault, _terminal(vault, memory_root=memory))

    assert "memory_root" not in rows
    assert rows["vault_config"]["status"] == "ok"


def test_terminal_memory_root_for_another_folder_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path)
    other = (tmp_path / "other-memory").resolve()
    other.mkdir()
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, memory))])

    rows = _rows(vault, _terminal(vault, memory_root=other))

    assert "memory_root" not in rows
    assert rows["vault_config"]["status"] == "warn"
    assert rows["vault_config"]["details"]["config_path"] == str(sidecar_vault_config(other))


def test_entries_with_different_roots_warn_and_keep_terminal_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path)
    second = tmp_path / "second-memory"
    second.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [
            ("cursor", "Cursor", _env(vault, memory)),
            ("windsurf", "Windsurf", _env(vault, second.resolve())),
        ],
    )

    rows = _rows(vault)

    row = rows["memory_root"]
    assert row["status"] == "warn"
    assert "Cursor" in row["summary"]
    assert "Windsurf" in row["summary"]
    assert "--memory-vault" in row["remediation"]
    assert rows["vault_config"]["status"] == "warn"
    assert rows["search_index"]["status"] == "warn"


def test_one_entry_without_a_root_among_entries_with_one_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path)
    _register(
        tmp_path,
        monkeypatch,
        [
            ("cursor", "Cursor", _env(vault, memory)),
            ("windsurf", "Windsurf", _env(vault)),
        ],
    )

    rows = _rows(vault)

    assert rows["memory_root"]["status"] == "warn"
    assert "Windsurf" in rows["memory_root"]["summary"]
    assert rows["vault_config"]["status"] == "warn"


def test_entry_root_that_is_not_a_folder_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, _ = _dual(tmp_path)
    ghost = (tmp_path / "ghost").resolve()
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, ghost))])

    rows = _rows(vault)

    assert rows["memory_root"]["status"] == "warn"
    assert "Cursor" in rows["memory_root"]["summary"]
    assert rows["vault_config"]["status"] == "warn"


def test_entry_root_inside_the_vault_is_refused_as_a_topology(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, _ = _dual(tmp_path)
    inner = vault / "inner-memory"
    inner.mkdir()
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, inner.resolve()))])

    rows = _rows(vault)

    assert rows["memory_root"]["status"] == "warn"
    assert rows["vault_config"]["status"] == "warn"


def test_vault_with_its_own_config_is_not_given_a_borrowed_memory_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path)
    initialize_vault(vault)
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, memory))])

    rows = _rows(vault)

    assert rows["memory_root"]["status"] == "warn"
    assert rows["vault_config"]["details"]["config_path"] == str(sidecar_vault_config(vault))
    assert rows["health_scan"]["details"]["notes_count"] == 1


def test_no_client_inspection_adds_no_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault, memory = _dual(tmp_path)
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, memory))])

    rows = _rows(vault, clients=())

    assert "memory_root" not in rows
    assert rows["vault_config"]["status"] == "warn"


def test_unreadable_client_configs_add_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, _ = _dual(tmp_path)

    def broken(**_kwargs: object) -> list[object]:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(setup_wizard, "discover_targets", broken)

    assert "memory_root" not in _rows(vault)


def test_entries_without_any_memory_root_change_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, _ = _dual(tmp_path)
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault))])
    with_entry = _rows(vault)
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: [])
    without_entry = _rows(vault)

    assert "memory_root" not in with_entry
    assert list(with_entry) == list(without_entry)
    for name, row in with_entry.items():
        assert row == without_entry[name], name


def test_support_bundle_hides_the_borrowed_root_and_counts_its_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path, "zz-borrowed-memory")
    # The client name is free text in the summary: naming it after the root puts the raw
    # path into the bundle, where only the scrub can hide it.
    _register(tmp_path, monkeypatch, [("cursor", f"Cursor at {memory}", _env(vault, memory))])

    bundle = build_support_bundle(vault, settings=_terminal(vault))

    dump = json.dumps(bundle)
    assert "zz-borrowed-memory" not in dump
    assert bundle["stats"]["memory_notes"] == 1
    rows = {row["name"]: row for row in bundle["doctor"]["checks"]}
    assert rows["memory_root"]["status"] == "ok"
    assert rows["search_index"]["status"] == "ok"
    assert "Cursor at <memory>" in rows["memory_root"]["summary"]


def rows_summary(bundle: dict[str, Any]) -> str:
    """Return the summary of the ``memory_root`` row of a support bundle."""
    rows = {row["name"]: row for row in bundle["doctor"]["checks"]}
    return str(rows["memory_root"]["summary"])


def test_support_bundle_hides_every_conflicting_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path, "zz-first-memory")
    second = tmp_path / "zz-second-memory"
    second.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [
            ("cursor", "Cursor", _env(vault, memory)),
            ("windsurf", "Windsurf", _env(vault, second.resolve())),
        ],
    )

    bundle = build_support_bundle(vault, settings=_terminal(vault))

    dump = json.dumps(bundle)
    assert "zz-first-memory" not in dump
    assert "zz-second-memory" not in dump
    assert "<path:" in rows_summary(bundle)
    rows = {row["name"]: row for row in bundle["doctor"]["checks"]}
    assert rows["memory_root"]["status"] == "warn"


def test_french_summary_names_the_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault, memory = _dual(tmp_path)
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, memory))])

    french = _rows(vault, locale="fr")["memory_root"]["summary"]
    english = _rows(vault, locale="en")["memory_root"]["summary"]

    assert french != english
    assert "Cursor" in french
    assert "entrée" in french


def test_companion_doctor_returns_the_memory_root_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _dual(tmp_path)
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, memory))])
    profile = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"vault_path": str(vault), "memory_vault_path": "", "ui_language": "en"},
        path=profile,
        expect_absent=True,
    )

    payload = asyncio.run(get_companion_doctor(profile_path=profile))

    rows = {row["name"]: row for row in payload["checks"]}
    assert rows["memory_root"]["status"] == "ok"
    assert rows["vault_config"]["status"] == "ok"
