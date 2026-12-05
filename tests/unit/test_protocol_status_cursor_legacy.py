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
"""Cursor user-scope status must agree with the installer's legacy-file pre-check.

A legacy file that passes the pre-check but cannot be rewritten (a symlink, for example)
is not covered: status only mirrors the pre-check.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datacron.doctor import _check_client_protocols
from datacron.installers.mcp_clients import CLAUDE_DESKTOP, CURSOR, SCOPE_PROJECT
from datacron.installers.protocol import install_memory_protocol, protocol_block_for_client
from datacron.installers.protocol_status import protocol_status

_BEGIN = "<!-- datacron:protocol:begin -->"
_END = "<!-- datacron:protocol:end -->"
_MDC = Path(".cursor") / "rules" / "datacron.mdc"
_RULES = Path(".cursorrules")
_LEGACY_PATHS = (_MDC, _RULES)
_BOM = b"\xef\xbb\xbf"
_DEFECTS = {
    "unterminated": f"{_BEGIN}\nbody\n",
    "duplicated": f"{_BEGIN}\na\n{_END}\n{_BEGIN}\nb\n{_END}\n",
    "end_before_begin": f"{_END}\nbody\n{_BEGIN}\n",
}
_DIR = object()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake = tmp_path / "home"
    fake.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake))
    monkeypatch.setenv("HOME", str(fake))
    monkeypatch.setenv("USERPROFILE", str(fake))
    return fake


def _row(client: str = CURSOR, **kwargs: Any) -> dict[str, Any]:
    rows = protocol_status(client, **kwargs)["clients"]
    assert len(rows) == 1
    row: dict[str, Any] = rows[0]
    return row


def _write(home: Path, relative: Path, data: bytes) -> Path:
    target = home / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def _valid_block() -> bytes:
    return (protocol_block_for_client("") + "\n").encode()


@pytest.mark.parametrize("relative", _LEGACY_PATHS, ids=lambda p: p.name)
@pytest.mark.parametrize("defect", sorted(_DEFECTS))
def test_broken_markers_are_invalid_with_path(home: Path, relative: Path, defect: str) -> None:
    data = _DEFECTS[defect].encode()
    target = _write(home, relative, data)
    row = _row()
    assert row["distribution"] == "invalid"
    assert row["path"] == str(target)
    assert target.read_bytes() == data


def test_non_utf8_cursorrules_is_invalid(home: Path) -> None:
    target = _write(home, _RULES, b"caf\xe9\n")
    row = _row()
    assert row["distribution"] == "invalid"
    assert row["path"] == str(target)


_PARITY_CASES: dict[str, dict[Path, Any]] = {
    "non_utf8": {_RULES: b"caf\xe9\n"},
    "valid_rules": {_RULES: _valid_block()},
    "valid_mdc": {_MDC: _valid_block()},
    "user_content_only": {_RULES: b"user rules only\n"},
    "bom_valid": {_RULES: _BOM + _valid_block()},
    "bom_broken": {_RULES: _BOM + _DEFECTS["unterminated"].encode()},
    "directory_at_legacy_path": {_RULES: _DIR},
    "valid_mdc_and_broken_rules": {
        _MDC: _valid_block(),
        _RULES: _DEFECTS["duplicated"].encode(),
    },
    **{
        f"{relative.name}_{defect}": {relative: _DEFECTS[defect].encode()}
        for relative in _LEGACY_PATHS
        for defect in _DEFECTS
    },
}


@pytest.mark.parametrize("case", sorted(_PARITY_CASES))
def test_status_agrees_with_installer_precheck(home: Path, case: str) -> None:
    for relative, data in _PARITY_CASES[case].items():
        if data is _DIR:
            (home / relative).mkdir(parents=True)
        else:
            _write(home, relative, data)
    row = _row()
    outcome = install_memory_protocol(CURSOR)[0]
    assert (row["distribution"] == "invalid") == (not outcome.successful), case
    if not outcome.successful:
        assert row["path"] == str(outcome.instruction_path)


@pytest.mark.parametrize("relative", _LEGACY_PATHS, ids=lambda p: p.name)
def test_valid_legacy_block_stays_manual(home: Path, relative: Path) -> None:
    _write(home, relative, _valid_block())
    row = _row()
    assert row["distribution"] == "manual"
    assert "path" not in row


def test_absent_files_stay_manual(home: Path) -> None:
    row = _row()
    assert row["distribution"] == "manual"
    assert "path" not in row


def test_project_rule_at_home_stays_manual(home: Path) -> None:
    written = install_memory_protocol(CURSOR, scope=SCOPE_PROJECT, project_dir=home)[0]
    assert written.successful
    assert (home / _MDC).is_file()
    row = _row()
    assert row["distribution"] == "manual"
    assert "path" not in row


def test_other_clients_and_project_scope_ignore_home_file(home: Path, tmp_path: Path) -> None:
    _write(home, _RULES, _DEFECTS["unterminated"].encode())
    assert _row(CLAUDE_DESKTOP)["distribution"] == "manual"
    project = tmp_path / "project"
    project.mkdir()
    row = _row(CURSOR, scope=SCOPE_PROJECT, project_dir=project)
    assert row["distribution"] == "missing"
    assert row["path"].startswith(str(project))


def test_doctor_warns_on_malformed_legacy_cursor_file(home: Path) -> None:
    _write(home, _RULES, _DEFECTS["duplicated"].encode())
    check = _check_client_protocols([CURSOR])
    assert check.status == "warn"
    assert check.details["invalid"] == [CURSOR]
    assert CURSOR not in check.details["manual"]
    parsed = json.loads(json.dumps(check.details))
    values = [check.summary, *(str(item) for group in parsed.values() for item in group)]
    assert all(str(home) not in value for value in values)


def test_status_creates_no_file(home: Path) -> None:
    _row()
    protocol_status()
    assert list(home.rglob("*")) == []
