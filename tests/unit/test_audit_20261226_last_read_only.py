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
"""The warning about a read_only line names its file, and reads it no more than needed."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Final

import pytest

from datacron.companion.api import companion_i18n_bundle, get_companion_state
from datacron.config_contract import read_vault_config_snapshot
from datacron.core.config import Settings, reset_settings_cache
from datacron.doctor import build_support_bundle, run_doctor
from datacron.i18n import t

from .test_audit_20261221_companion import _profile, _run_page, needs_node
from .test_audit_20261226_second_read_only import _vault

_LINE: Final[str] = "read_only: true\n"
# Deeper than the YAML parser can follow: reading it raises RecursionError.
_TOO_DEEP: Final[str] = "read_only: " + "[" * 20_000 + "]" * 20_000 + "\n"


def _config_file(vault: Path) -> str:
    return str(vault.resolve() / ".datacron" / "VAULT.yaml")


def _dual(tmp_path: Path, *, docs: str | None, memory: str | None) -> tuple[Path, Path]:
    return _vault(tmp_path / "docs", docs), _vault(tmp_path / "memory", memory)


def _settings(docs: Path, memory: Path | None = None) -> Settings:
    reset_settings_cache()
    roots = [docs] if memory is None else [docs, memory]
    return Settings(vault_root=docs, memory_root=memory, read_paths=roots, write_paths=[])


def _checks(docs: Path, memory: Path | None = None) -> dict[str, Any]:
    report = run_doctor(docs, settings=_settings(docs, memory), clients=(), locale="en")
    return {row["name"]: row for row in report.to_dict()["checks"]}


def _state(tmp_path: Path, docs: Path, memory: Path | None = None) -> dict[str, Any]:
    reset_settings_cache()
    values: dict[str, Any] = {"vault_path": str(docs), "ui_language": "en"}
    if memory is not None:
        values["memory_vault_path"] = str(memory)
    return asyncio.run(get_companion_state(_profile(tmp_path, **values)))


@pytest.mark.parametrize("holder", ["docs", "memory"])
def test_doctor_and_the_state_name_the_file_that_holds_the_line(
    tmp_path: Path, holder: str
) -> None:
    docs, memory = _dual(
        tmp_path,
        docs=_LINE if holder == "docs" else None,
        memory=_LINE if holder == "memory" else "{}\n",
    )
    expected = _config_file(docs if holder == "docs" else memory)

    check = _checks(docs, memory)["vault_config"]

    assert check["details"]["ineffective_read_only"] == expected
    assert t("doctor_check.read_only_line_summary", locale="en", path=expected) in check["summary"]
    assert _state(tmp_path, docs, memory)["ineffective_read_only"] == expected


def test_the_state_holds_null_without_the_line(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault", "{}\n")

    assert _state(tmp_path, vault)["ineffective_read_only"] is None


def test_doctor_keeps_the_warning_it_already_had(tmp_path: Path) -> None:
    docs, memory = _dual(tmp_path, docs=_LINE, memory=None)

    check = _checks(docs, memory)["vault_config"]

    absent = t("doctor_check.config_absent_summary", locale="en")
    line = t("doctor_check.read_only_line_summary", locale="en", path=_config_file(docs))
    assert check["status"] == "warn"
    assert check["summary"] == f"{absent} {line}"
    assert check["remediation"] == (
        t("doctor_check.config_absent_fix", locale="en")
        + " "
        + t("doctor_check.read_only_line_fix", locale="en")
    )


@pytest.mark.parametrize("holder", ["docs", "memory"])
def test_the_support_bundle_names_no_folder_of_the_person(tmp_path: Path, holder: str) -> None:
    docs, memory = _dual(
        tmp_path,
        docs=_LINE if holder == "docs" else None,
        memory=_LINE if holder == "memory" else "{}\n",
    )

    bundle = build_support_bundle(docs, settings=_settings(docs, memory), clients=(), locale="en")

    checks = {row["name"]: row for row in bundle["doctor"]["checks"]}
    # The file is told apart by its vault, never by the folders of this computer.
    tag = "<vault>" if holder == "docs" else "<memory>"
    assert checks["vault_config"]["details"]["ineffective_read_only"].startswith(tag)
    assert tag in checks["vault_config"]["summary"]
    text = json.dumps(bundle)
    assert tmp_path.name not in text


@pytest.mark.parametrize("dual", [False, True])
def test_the_state_reads_each_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dual: bool
) -> None:
    docs, memory = _dual(tmp_path, docs=_LINE, memory="{}\n")
    read: list[str] = []

    def counting(*args: Any, **kwargs: Any) -> Any:
        snapshot = read_vault_config_snapshot(*args, **kwargs)
        read.append(snapshot.config_path)
        return snapshot

    monkeypatch.setattr("datacron.companion.api.read_vault_config_snapshot", counting)
    monkeypatch.setattr("datacron.doctor.read_vault_config_snapshot", counting)

    state = _state(tmp_path, docs, memory if dual else None)

    assert state["ineffective_read_only"] == _config_file(docs)
    expected = [_config_file(memory), _config_file(docs)] if dual else [_config_file(docs)]
    assert read == expected


@pytest.mark.parametrize("error", [OSError, ValueError, RecursionError])
def test_a_documentation_file_that_cannot_be_read_breaks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    docs, memory = _dual(tmp_path, docs=_LINE, memory="{}\n")

    def refuse(vault_root: Path, *, settings: Settings) -> Any:
        if settings.memory_root is None:
            raise error("cannot read")
        return read_vault_config_snapshot(vault_root, settings=settings)

    monkeypatch.setattr("datacron.doctor.read_vault_config_snapshot", refuse)

    assert _checks(docs, memory)["vault_config"]["status"] == "ok"
    assert _state(tmp_path, docs, memory)["ineffective_read_only"] is None


def test_a_documentation_file_too_deep_to_parse_breaks_nothing(tmp_path: Path) -> None:
    docs, memory = _dual(tmp_path, docs=_TOO_DEEP, memory="{}\n")

    assert _checks(docs, memory)["vault_config"]["status"] == "ok"
    assert _state(tmp_path, docs, memory)["ineffective_read_only"] is None


_BANNER: str = """
const line = byId("banner-read-only-ineffective");
STATE.ineffective_read_only = "C:/notes/$&/.datacron/VAULT.yaml";
await click("btn-global-refresh");
out.hidden = line.hidden;
out.english = line.textContent;
await applyLanguage({ i18n: FRENCH, profile_snapshot: APP_STATE.profile_snapshot }, "fr");
out.french = line.textContent;
"""


@needs_node
def test_the_banner_names_the_file_and_follows_the_language(tmp_path: Path) -> None:
    french = json.dumps(companion_i18n_bundle("fr"))

    out = _run_page(tmp_path, f"const FRENCH = {french};\n" + _BANNER)

    path = "C:/notes/$&/.datacron/VAULT.yaml"
    words = {
        language: companion_i18n_bundle(language)["app"]["banner_read_only_ineffective"]
        for language in ("en", "fr")
    }
    assert out == {
        "hidden": False,
        "english": words["en"].replace("{path}", path),
        "french": words["fr"].replace("{path}", path),
    }
    assert "{path}" in words["en"]
    assert "{path}" in words["fr"]
