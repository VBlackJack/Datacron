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
"""A legacy Cursor file the installer cannot rewrite is refused before any change.

The installer removes obsolete blocks from two home files. The shared writer refuses
a link and a linked backup, so the pre-check must see that too: otherwise the first
file is rewritten and the second one fails, leaving the migration half-applied. Status
and doctor must report the same file the installer would refuse.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datacron.doctor import _check_client_protocols
from datacron.installers import foreign_files
from datacron.installers.foreign_files import replace_foreign_file
from datacron.installers.mcp_clients import CURSOR
from datacron.installers.protocol import (
    _CURSOR_RULE_CONTENT,
    DETAIL_MANUAL_SETUP_REQUIRED,
    ProtocolInstallError,
    install_memory_protocol,
)
from datacron.installers.protocol_status import protocol_status

_LOCALES = Path(__file__).resolve().parents[2] / "src" / "datacron" / "i18n" / "locales"
_BEGIN = "<!-- datacron:protocol:begin -->"
_END = "<!-- datacron:protocol:end -->"
_MDC = Path(".cursor") / "rules" / "datacron.mdc"
_RULES = Path(".cursorrules")
_MIXED = f"user text\n{_BEGIN}\nold\n{_END}\n".encode()
_BLOCK_ONLY = f"{_BEGIN}\nold\n{_END}\n".encode()
_DUPLICATED = f"{_BEGIN}\na\n{_END}\n{_BEGIN}\nb\n{_END}\n".encode()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake = tmp_path / "home"
    fake.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake))
    monkeypatch.setenv("HOME", str(fake))
    monkeypatch.setenv("USERPROFILE", str(fake))
    return fake


def _symlink_or_skip(link: Path, target: Path, *, directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _row() -> dict[str, Any]:
    rows = protocol_status(CURSOR)["clients"]
    assert len(rows) == 1
    row: dict[str, Any] = rows[0]
    return row


def _catalog() -> dict[str, str]:
    data = json.loads((_LOCALES / "en.json").read_text(encoding="utf-8"))
    section: dict[str, str] = data["doctor_check"]
    return section


def _listing(home: Path) -> list[str]:
    return sorted(str(p.relative_to(home)) for p in home.rglob("*"))


def _linked_rules_setup(home: Path) -> tuple[Path, Path, Path]:
    """Regular .mdc and a .cursorrules symlink, both with user text and a block."""
    mdc = _write(home / _MDC, _MIXED)
    target = _write(home / "dotfiles" / "rules", _MIXED)
    link = home / _RULES
    _symlink_or_skip(link, target)
    return mdc, link, target


def _patch_linked(monkeypatch: pytest.MonkeyPatch, linked: Path) -> None:
    real = foreign_files._link_target

    def fake(path: Path) -> str | None:
        return "elsewhere" if path == linked else real(path)

    monkeypatch.setattr(foreign_files, "_link_target", fake)


def test_linked_legacy_file_is_refused_before_any_change(home: Path) -> None:
    mdc, link, target = _linked_rules_setup(home)
    outcome = install_memory_protocol(CURSOR)[0]
    assert not outcome.successful
    assert outcome.instruction_path == link
    assert "is a link to" in outcome.detail
    assert not outcome.changed
    assert mdc.read_bytes() == _MIXED
    assert target.read_bytes() == _MIXED
    assert link.is_symlink()
    assert not list(home.rglob("*.datacron-backup"))


def test_status_reports_the_linked_file(home: Path) -> None:
    _mdc, link, _target = _linked_rules_setup(home)
    row = _row()
    outcome = install_memory_protocol(CURSOR)[0]
    assert row["distribution"] == "invalid"
    assert row["reason"] == "linked"
    assert row["path"] == str(link)
    assert row["path"] == str(outcome.instruction_path)


def test_doctor_warns_without_leaking_a_path(home: Path) -> None:
    _linked_rules_setup(home)
    catalog = _catalog()
    check = _check_client_protocols([CURSOR], locale="en")
    assert check.status == "warn"
    assert check.details is not None
    assert check.details["invalid"] == [CURSOR]
    assert check.summary == catalog["protocols_linked_summary"].format(clients=CURSOR)
    assert check.remediation is not None
    assert catalog["protocols_linked_fix"] in check.remediation
    shown = f"{check.summary}\n{check.remediation}\n{json.dumps(check.details)}"
    assert str(home) not in shown
    assert home.name not in shown


def test_linked_file_without_a_block_is_not_refused(home: Path) -> None:
    target = _write(home / "dotfiles" / "rules", b"user text only\n")
    link = home / _RULES
    _symlink_or_skip(link, target)
    assert _row()["distribution"] == "manual"
    assert "path" not in _row()
    outcome = install_memory_protocol(CURSOR)[0]
    assert outcome.successful
    assert outcome.detail == DETAIL_MANUAL_SETUP_REQUIRED
    assert link.is_symlink()
    assert target.read_bytes() == b"user text only\n"


def test_block_only_link_is_removed_and_its_target_kept(home: Path) -> None:
    target = _write(home / "dotfiles" / "rules", _BLOCK_ONLY)
    link = home / _RULES
    _symlink_or_skip(link, target)
    assert _row()["distribution"] == "manual"
    outcome = install_memory_protocol(CURSOR)[0]
    assert outcome.successful
    assert outcome.changed
    assert not link.is_symlink()
    assert not link.exists()
    assert target.read_bytes() == _BLOCK_ONLY


def test_linked_backup_refuses_up_front(home: Path) -> None:
    mdc = _write(home / _MDC, _MIXED)
    rules = _write(home / _RULES, _MIXED)
    backup_target = _write(home / "dotfiles" / "backup", b"x")
    _symlink_or_skip(home / ".cursorrules.datacron-backup", backup_target)
    outcome = install_memory_protocol(CURSOR)[0]
    assert not outcome.successful
    assert outcome.instruction_path == rules
    assert not outcome.changed
    assert mdc.read_bytes() == _MIXED
    assert rules.read_bytes() == _MIXED
    row = _row()
    assert row["distribution"] == "invalid"
    assert row["reason"] == "linked"
    assert row["path"] == str(rules)


def test_a_linked_parent_folder_is_accepted(home: Path) -> None:
    real = home / "dotfiles" / "cursor"
    _write(real / "rules" / "datacron.mdc", _MIXED)
    _symlink_or_skip(home / ".cursor", real, directory=True)
    assert _row()["distribution"] == "manual"
    outcome = install_memory_protocol(CURSOR)[0]
    assert outcome.successful
    assert outcome.changed
    assert _BEGIN not in (real / "rules" / "datacron.mdc").read_text(encoding="utf-8")


def test_project_rule_at_home_behind_a_link_is_left_alone(home: Path) -> None:
    elsewhere = _write(home / "dotfiles" / "project.mdc", _CURSOR_RULE_CONTENT.encode())
    (home / _MDC).parent.mkdir(parents=True)
    _symlink_or_skip(home / _MDC, elsewhere)
    assert _row()["distribution"] == "manual"
    outcome = install_memory_protocol(CURSOR)[0]
    assert outcome.successful
    assert not outcome.changed
    assert elsewhere.read_bytes() == _CURSOR_RULE_CONTENT.encode()
    assert (home / _MDC).is_symlink()


def test_refusal_without_real_symlinks(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mdc = _write(home / _MDC, _MIXED)
    rules = _write(home / _RULES, _MIXED)
    _patch_linked(monkeypatch, rules)
    outcome = install_memory_protocol(CURSOR)[0]
    assert not outcome.successful
    assert outcome.instruction_path == rules
    assert not outcome.changed
    assert mdc.read_bytes() == _MIXED
    row = _row()
    assert row["distribution"] == "invalid"
    assert row["reason"] == "linked"
    assert _check_client_protocols([CURSOR], locale="en").status == "warn"
    with pytest.raises(ProtocolInstallError):
        replace_foreign_file(rules, b"x", error=ProtocolInstallError)
    assert rules.read_bytes() == _MIXED


def test_status_and_installer_name_the_same_first_path(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mdc = _write(home / _MDC, _MIXED)
    _write(home / _RULES, _DUPLICATED)
    _patch_linked(monkeypatch, mdc)
    row = _row()
    outcome = install_memory_protocol(CURSOR)[0]
    assert not outcome.successful
    assert outcome.instruction_path == mdc
    assert row["path"] == str(mdc)


def test_status_writes_nothing(home: Path) -> None:
    _linked_rules_setup(home)
    before = _listing(home)
    protocol_status(CURSOR)
    assert _listing(home) == before


def test_uninspectable_path_is_a_defect_not_a_link(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = _write(home / _RULES, _MIXED)
    real = foreign_files._link_target

    def fake(path: Path) -> str | None:
        if path == rules:
            raise PermissionError("denied")
        return real(path)

    monkeypatch.setattr(foreign_files, "_link_target", fake)
    outcome = install_memory_protocol(CURSOR)[0]
    assert not outcome.successful
    assert "cannot inspect" in outcome.detail
    row = _row()
    assert row["distribution"] == "invalid"
    assert "reason" not in row


def test_unreadable_existence_check_is_a_defect(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mdc = _write(home / _MDC, _MIXED)
    rules = home / _RULES
    real = Path.is_file

    def fake(self: Path) -> bool:
        if self == rules:
            raise PermissionError("denied")
        return real(self)

    monkeypatch.setattr(Path, "is_file", fake)
    outcome = install_memory_protocol(CURSOR)[0]
    assert not outcome.successful
    assert not outcome.changed
    assert outcome.instruction_path == rules
    assert mdc.read_bytes() == _MIXED
    row = _row()
    assert row["distribution"] == "invalid"
    assert "reason" not in row
    catalog = _catalog()
    check = _check_client_protocols([CURSOR], locale="en")
    assert check.status == "warn"
    assert check.details is not None
    assert check.summary == catalog["protocols_invalid_summary"].format(clients=CURSOR)
    assert check.remediation == catalog["protocols_invalid_fix"]
    assert str(home) not in f"{check.summary}{check.remediation}{json.dumps(check.details)}"


@pytest.mark.parametrize("data", [_DUPLICATED, b"caf\xe9\n"], ids=["markers", "non_utf8"])
def test_malformed_legacy_file_has_no_reason(home: Path, data: bytes) -> None:
    _write(home / _RULES, data)
    row = _row()
    assert row["distribution"] == "invalid"
    assert "reason" not in row


def test_doctor_combines_malformed_and_linked_rows(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(home / _MDC, _MIXED)
    rules = _write(home / _RULES, _MIXED)
    _patch_linked(monkeypatch, rules)
    _write(home / ".codex" / "AGENTS.md", _DUPLICATED)
    catalog = _catalog()
    check = _check_client_protocols(["codex-cli", CURSOR], locale="en")
    assert check.status == "warn"
    assert check.details is not None
    assert sorted(check.details["invalid"]) == ["codex-cli", CURSOR]
    assert check.summary == " ".join(
        [
            catalog["protocols_invalid_summary"].format(clients="codex-cli"),
            catalog["protocols_linked_summary"].format(clients=CURSOR),
        ]
    )
    assert (
        check.remediation == f"{catalog['protocols_invalid_fix']} {catalog['protocols_linked_fix']}"
    )
