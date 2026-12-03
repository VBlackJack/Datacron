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
"""Resolution of the effective ripgrep binary: bundled, configured, PATH or missing."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.core.config import Settings
from datacron.doctor import run_doctor
from datacron.indexing.ripgrep import RipgrepSource, effective_ripgrep_path

_PATH_RG = "C:/tools/rg.exe"


@pytest.fixture
def frozen_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Pretend to be a frozen Windows build with a bundled rg.exe beside the exe."""
    install = tmp_path / "app"
    (install / "ripgrep").mkdir(parents=True)
    bundled = install / "ripgrep" / "rg.exe"
    bundled.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", str(install / "datacron.exe"))
    monkeypatch.setattr(shutil, "which", lambda name: _PATH_RG if name == "rg" else None)
    return bundled


def test_frozen_windows_uses_bundled_copy(frozen_install: Path) -> None:
    resolution = effective_ripgrep_path(Settings())
    assert resolution.source is RipgrepSource.BUNDLED
    assert resolution.path == str(frozen_install)


def test_explicit_setting_wins_over_bundled(frozen_install: Path) -> None:
    resolution = effective_ripgrep_path(Settings(ripgrep_path="D:/mine/rg.exe"))
    assert resolution.source is RipgrepSource.CONFIGURED
    assert resolution.path == "D:/mine/rg.exe"


def test_environment_value_wins_over_bundled(
    frozen_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_RIPGREP_PATH", "E:/env/rg.exe")
    resolution = effective_ripgrep_path(Settings())
    assert resolution.source is RipgrepSource.CONFIGURED
    assert resolution.path == "E:/env/rg.exe"


def test_non_frozen_ignores_bundled(frozen_install: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(sys, "frozen")
    resolution = effective_ripgrep_path(Settings())
    assert resolution.source is RipgrepSource.PATH
    assert resolution.path == _PATH_RG


def test_non_windows_ignores_bundled(frozen_install: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    resolution = effective_ripgrep_path(Settings())
    assert resolution.source is RipgrepSource.PATH


def test_frozen_without_bundled_file_falls_back_to_path(frozen_install: Path) -> None:
    frozen_install.unlink()
    resolution = effective_ripgrep_path(Settings())
    assert resolution.source is RipgrepSource.PATH


def test_path_lookup_returns_resolved_absolute_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: _PATH_RG)
    resolution = effective_ripgrep_path(Settings())
    assert (resolution.path, resolution.source) == (_PATH_RG, RipgrepSource.PATH)


def test_missing_keeps_configured_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    resolution = effective_ripgrep_path(Settings())
    assert (resolution.path, resolution.source) == ("rg", RipgrepSource.MISSING)


def test_doctor_reports_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])

    monkeypatch.setattr(shutil, "which", lambda _name: _PATH_RG)
    report = run_doctor(vault, settings=settings, clients=())
    checks = {row["name"]: row for row in report.to_dict()["checks"]}
    assert checks["durability_and_regex"]["details"]["ripgrep_source"] == "path"

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    report = run_doctor(vault, settings=settings, clients=())
    checks = {row["name"]: row for row in report.to_dict()["checks"]}
    assert checks["durability_and_regex"]["details"]["ripgrep_source"] == "missing"


def test_status_label_reports_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    vault = tmp_path / "vault"
    runner.invoke(app, ["init", str(vault)])
    monkeypatch.setattr(shutil, "which", lambda _name: _PATH_RG)
    result = runner.invoke(app, ["status", "--vault", str(vault)])
    assert result.exit_code == 0, result.stdout
    assert f"ripgrep ({_PATH_RG}, path)" in result.stdout


@pytest.mark.parametrize("blank", ["", " ", " \t "])
def test_blank_configured_value_counts_as_auto(blank: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: _PATH_RG)
    resolution = effective_ripgrep_path(Settings(ripgrep_path=blank))
    assert (resolution.path, resolution.source) == (_PATH_RG, RipgrepSource.PATH)


def test_blank_configured_value_does_not_shadow_bundled(frozen_install: Path) -> None:
    resolution = effective_ripgrep_path(Settings(ripgrep_path="   "))
    assert resolution.source is RipgrepSource.BUNDLED
    assert resolution.path == str(frozen_install)


def test_blank_configured_value_missing_names_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    resolution = effective_ripgrep_path(Settings(ripgrep_path="  "))
    assert (resolution.path, resolution.source) == ("rg", RipgrepSource.MISSING)


def test_explicit_default_name_stays_auto(frozen_install: Path) -> None:
    resolution = effective_ripgrep_path(Settings(ripgrep_path="rg"))
    assert resolution.source is RipgrepSource.BUNDLED


def test_configured_value_is_stripped(frozen_install: Path) -> None:
    resolution = effective_ripgrep_path(Settings(ripgrep_path="  D:/mine/rg.exe "))
    assert (resolution.path, resolution.source) == ("D:/mine/rg.exe", RipgrepSource.CONFIGURED)


def test_doctor_reports_configured_source_when_binary_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    settings = Settings(
        vault_root=vault, read_paths=[vault], write_paths=[vault], ripgrep_path="D:/gone/rg.exe"
    )
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    report = run_doctor(vault, settings=settings, clients=())
    checks = {row["name"]: row for row in report.to_dict()["checks"]}
    details = checks["durability_and_regex"]["details"]
    assert details["ripgrep_source"] == "configured"
    assert details["ripgrep_path"] is None
