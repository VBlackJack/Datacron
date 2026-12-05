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
"""Doctor protocol check: every distribution state is handled explicitly."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datacron.doctor import _check_client_protocols

_LOCALES = Path(__file__).resolve().parents[2] / "src" / "datacron" / "i18n" / "locales"
_BEGIN = "<!-- datacron:protocol:begin -->"
_END = "<!-- datacron:protocol:end -->"


def _catalog(locale: str) -> dict[str, str]:
    data = json.loads((_LOCALES / f"{locale}.json").read_text(encoding="utf-8"))
    section: dict[str, str] = data["doctor_check"]
    return section


def _rows(**states: str) -> Any:
    rows = [{"client": client, "distribution": state} for client, state in states.items()]
    return lambda _target: {"clients": rows}


@pytest.fixture(params=["en", "fr"])
def locale(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def test_invalid_alone_warns(monkeypatch: pytest.MonkeyPatch, locale: str) -> None:
    monkeypatch.setattr("datacron.doctor.protocol_status", _rows(**{"codex-cli": "invalid"}))
    cat = _catalog(locale)
    check = _check_client_protocols(None, locale=locale)
    assert check.status == "warn"
    assert check.summary == cat["protocols_invalid_summary"].format(clients="codex-cli")
    assert check.remediation == cat["protocols_invalid_fix"]
    assert check.details["invalid"] == ["codex-cli"]


def test_invalid_with_current_still_warns(monkeypatch: pytest.MonkeyPatch, locale: str) -> None:
    monkeypatch.setattr(
        "datacron.doctor.protocol_status",
        _rows(**{"codex-cli": "invalid", "claude-code": "current"}),
    )
    check = _check_client_protocols(None, locale=locale)
    assert check.status == "warn"
    assert check.details["current"] == ["claude-code"]
    assert check.details["invalid"] == ["codex-cli"]


def test_invalid_and_outdated_report_both_invalid_first(
    monkeypatch: pytest.MonkeyPatch, locale: str
) -> None:
    monkeypatch.setattr(
        "datacron.doctor.protocol_status",
        _rows(**{"codex-cli": "invalid", "claude-code": "outdated"}),
    )
    cat = _catalog(locale)
    check = _check_client_protocols(None, locale=locale)
    assert check.status == "warn"
    assert check.summary == (
        cat["protocols_invalid_summary"].format(clients="codex-cli")
        + " "
        + cat["protocols_outdated_summary"].format(clients="claude-code")
    )
    assert check.remediation == cat["protocols_invalid_fix"] + " " + cat["protocols_outdated_fix"]
    assert check.details["invalid"] == ["codex-cli"]
    assert check.details["outdated"] == ["claude-code"]


def test_manual_rows_alone_do_not_claim_absence(
    monkeypatch: pytest.MonkeyPatch, locale: str
) -> None:
    monkeypatch.setattr(
        "datacron.doctor.protocol_status",
        _rows(cursor="manual", **{"claude-desktop": "manual", "codex-cli": "missing"}),
    )
    cat = _catalog(locale)
    check = _check_client_protocols(None, locale=locale)
    assert check.status == "ok"
    assert check.summary == cat["protocols_none_manual_summary"].format(
        clients="cursor, claude-desktop"
    )
    assert check.summary != cat["protocols_none_summary"]
    assert check.details["manual"] == ["cursor", "claude-desktop"]


def test_manual_with_current_is_ok(monkeypatch: pytest.MonkeyPatch, locale: str) -> None:
    monkeypatch.setattr(
        "datacron.doctor.protocol_status",
        _rows(cursor="manual", **{"codex-cli": "current"}),
    )
    check = _check_client_protocols(None, locale=locale)
    assert check.status == "ok"
    assert check.summary == _catalog(locale)["protocols_ok_summary"].format(count=1)


@pytest.mark.parametrize("payload", ["two_begins", "bad_utf8"])
def test_real_status_flags_unreadable_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: str
) -> None:
    target = tmp_path / "instructions.md"
    if payload == "two_begins":
        target.write_text(f"{_BEGIN}\nx\n{_BEGIN}\ny\n{_END}\n", encoding="utf-8")
    else:
        target.write_bytes(b"\xff\xfe\xfa invalid \x80\x81")
    monkeypatch.setattr("datacron.installers.protocol_status._install_path", lambda _c: target)
    check = _check_client_protocols(["codex-cli"])
    assert check.status == "warn"
    assert check.details["invalid"] == ["codex-cli"]
    assert str(tmp_path) not in check.summary
    for value in check.details.values():
        assert all(tmp_path.name not in item for item in value)


def test_no_rows_keeps_none_summary(monkeypatch: pytest.MonkeyPatch, locale: str) -> None:
    monkeypatch.setattr("datacron.doctor.protocol_status", lambda _target: {"clients": []})
    check = _check_client_protocols(None, locale=locale)
    assert check.status == "ok"
    assert check.summary == _catalog(locale)["protocols_none_summary"]


def test_outdated_alone_keeps_existing_wording(
    monkeypatch: pytest.MonkeyPatch, locale: str
) -> None:
    monkeypatch.setattr("datacron.doctor.protocol_status", _rows(**{"claude-code": "outdated"}))
    cat = _catalog(locale)
    check = _check_client_protocols(None, locale=locale)
    assert check.status == "warn"
    assert check.summary == cat["protocols_outdated_summary"].format(clients="claude-code")
    assert check.remediation == cat["protocols_outdated_fix"]


def test_outdated_with_manual_warns_without_naming_manual(
    monkeypatch: pytest.MonkeyPatch, locale: str
) -> None:
    monkeypatch.setattr(
        "datacron.doctor.protocol_status",
        _rows(**{"claude-code": "outdated", "cursor": "manual"}),
    )
    check = _check_client_protocols(None, locale=locale)
    assert check.status == "warn"
    assert "cursor" not in check.summary
    assert check.details["manual"] == ["cursor"]
    assert check.details["outdated"] == ["claude-code"]
