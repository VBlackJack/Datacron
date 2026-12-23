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
"""Wording and i18n fixes of the 2026-12-08 fix pass (lot E)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Final

import pytest
from typer.testing import CliRunner

from datacron.cli import app
from datacron.core.config import Settings, VaultConfig
from datacron.core.hashing import sha256_bytes
from datacron.core.operation_log import OperationRecord
from datacron.core.scope import LinkedPathError
from datacron.core.vault_writer import FilesystemVaultWriter

_LOCALES_DIR: Final[Path] = Path(__file__).resolve().parents[2] / "src/datacron/i18n/locales"
_PLACEHOLDER: Final[re.Pattern[str]] = re.compile(r"\{(\w+)\}")
_TIMESTAMP: Final[str] = "2026-12-08T00:00:00+00:00"
_OPERATION_ID: Final[str] = "blocked-operation"

_CHANGED_KEYS: Final[tuple[str, ...]] = (
    "guidance.errors.recovery_required",
    "guidance.health.identity_mismatch",
    "guidance.health.writes_disabled",
    "doctor_check.health_issues_fix",
    "companion.inbox.revert_unavailable_creation",
    "companion.errors.inbox_revert_creation",
    "companion.home.cta_search",
    "cli.setup.verify_hint",
    "companion.mcp.configure_done_one",
    "companion.mcp.configure_done_other",
    "cli.app.help",
    "cli.ops.restore_before_meaning",
    "cli.ops.adopt_disk_meaning",
    "cli.ops.repair_command",
)
_FORBIDDEN_CODE_POINTS: Final[tuple[int, ...]] = (
    0x2014,  # em dash
    0x2013,  # en dash
    0x2018,  # left single quotation mark
    0x2019,  # right single quotation mark
    0x201C,  # left double quotation mark
    0x201D,  # right double quotation mark
    0x2026,  # ellipsis character
    0x00A0,  # no-break space
    0x0153,  # oe ligature
    0x00E6,  # ae ligature
)
_FORBIDDEN_CHARS: Final[tuple[str, ...]] = tuple(chr(point) for point in _FORBIDDEN_CODE_POINTS)


def _catalog(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((_LOCALES_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return loaded


def _dig(catalog: dict[str, Any], dotted: str) -> str:
    node: Any = catalog
    for part in dotted.split("."):
        node = node[part]
    assert isinstance(node, str)
    return node


@pytest.mark.parametrize("key", _CHANGED_KEYS)
def test_changed_keys_keep_placeholders_and_differ_between_languages(key: str) -> None:
    english = _dig(_catalog("en"), key)
    french = _dig(_catalog("fr"), key)

    assert set(_PLACEHOLDER.findall(english)) == set(_PLACEHOLDER.findall(french))
    assert english != french
    for text in (english, french):
        assert not any(char in text for char in _FORBIDDEN_CHARS)
        text.encode("cp1252")


def test_guidance_names_the_real_recovery_commands() -> None:
    for name in ("en", "fr"):
        catalog = _catalog(name)
        recovery = _dig(catalog, "guidance.errors.recovery_required")
        assert "datacron ops inspect" in recovery
        assert recovery.index("datacron ops inspect") < recovery.index("datacron ops repair")
        assert "datacron ops inspect-id" in _dig(catalog, "guidance.health.identity_mismatch")


def test_writes_disabled_guidance_names_the_user_route() -> None:
    english = _dig(_catalog("en"), "guidance.health.writes_disabled")
    french = _dig(_catalog("fr"), "guidance.health.writes_disabled")

    for locale, guidance in (("en", english), ("fr", french)):
        catalog = _catalog(locale)
        for key in ("nav.mcp", "mcp.enable_write_label", "mcp.configure_button"):
            assert _dig(catalog, f"companion.{key}") in guidance
    assert "installer" in english


def test_doctor_health_fix_points_at_the_cli_and_the_companion() -> None:
    assert "datacron graph-health" in _dig(_catalog("en"), "doctor_check.health_issues_fix")
    assert "Graph & Memory" in _dig(_catalog("en"), "doctor_check.health_issues_fix")
    assert "Graphe & Mémoire" in _dig(_catalog("fr"), "doctor_check.health_issues_fix")


def test_app_help_leads_with_the_benefit_and_the_first_commands() -> None:
    english = _dig(_catalog("en"), "cli.app.help")

    assert "lasting memory" in english
    assert "datacron setup" in english
    assert "datacron demo" in english


def test_setup_verify_hint_asks_for_a_restart_first() -> None:
    assert _dig(_catalog("en"), "cli.setup.verify_hint").startswith("Restart the clients")
    assert _dig(_catalog("fr"), "cli.setup.verify_hint").startswith("Redémarrez")


def _blocked_operation(tmp_path: Path, *, folder: str = "vault") -> tuple[Path, str]:
    vault = tmp_path / folder
    vault.mkdir()
    (vault / "note.md").write_bytes(b"external\n")
    writer = FilesystemVaultWriter(vault, Settings(write_paths=[vault]), VaultConfig())
    before_hash = writer._operation_journal.store_history(b"before\n")
    record = OperationRecord(
        operation_id=_OPERATION_ID,
        timestamp=_TIMESTAMP,
        op="append",
        tool="append_journal",
        note_id=None,
        rel_path="note.md",
        before_hash=before_hash,
        after_hash=sha256_bytes(b"after\n"),
        actor="test-actor",
        parameters={"heading": "Journal"},
        history_stored=True,
    )
    writer._operation_journal.write_pending(record)
    return vault, sha256_bytes(b"external\n")


def test_ops_inspect_prints_the_exact_repair_command(tmp_path: Path) -> None:
    vault, disk_hash = _blocked_operation(tmp_path)

    result = CliRunner().invoke(app, ["ops", "inspect", "--vault", str(vault)])

    assert result.exit_code == 0, result.stdout + result.stderr
    for action in ("restore-before", "adopt-disk"):
        expected = (
            f"datacron ops repair --operation-id {_OPERATION_ID} --action {action} "
            f'--expected-disk-hash {disk_hash} --confirm {_OPERATION_ID} --vault "{vault}"'
        )
        assert expected in result.stdout
    assert "restore-before puts back the exact bytes" in result.stdout
    assert "adopt-disk keeps the bytes now on disk" in result.stdout
    assert "restore-before: available" in result.stdout
    assert result.stdout.rstrip().endswith("No changes made.")


def test_ops_inspect_repeats_the_memory_vault_option(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "note.md").write_bytes(b"external\n")
    memory, disk_hash = _blocked_operation(tmp_path, folder="memory")

    result = CliRunner().invoke(
        app,
        ["ops", "inspect", "--vault", str(docs), "--memory-vault", str(memory)],
    )

    assert result.exit_code == 0, result.stdout + result.stderr
    assert f"--expected-disk-hash {disk_hash}" in result.stdout
    assert f'--vault "{docs}" --memory-vault "{memory}"' in result.stdout


def test_init_reports_a_linked_sidecar_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = "sidecar crosses a link"

    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise LinkedPathError(message)

    monkeypatch.setattr("datacron.cli.initialize_vault", _refuse)
    vault = tmp_path / "vault"
    vault.mkdir()

    result = CliRunner().invoke(app, ["init", str(vault)])

    assert result.exit_code != 0
    assert message in result.stdout + result.stderr
    assert "Traceback" not in result.stdout + result.stderr
    assert not isinstance(result.exception, LinkedPathError)
