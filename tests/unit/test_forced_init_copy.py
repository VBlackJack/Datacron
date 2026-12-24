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
"""A forced or reset VAULT.yaml is copied first, and the copy is always named."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

import pytest
from typer.testing import CliRunner

from datacron import bootstrap, setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.core.paths import sidecar_vault_config
from datacron.i18n import t

_runner = CliRunner()

_HAND_WRITTEN: Final[bytes] = b"# my rules\nvault_id: old\nquery_expansion:\n  old: [setting]\n"
_COPY_NAME: Final[str] = "VAULT.yaml.datacron-backup"


def _hand_written(vault: Path) -> Path:
    initialize_vault(vault)
    config = sidecar_vault_config(vault)
    config.write_bytes(_HAND_WRITTEN)
    return config


def _init(vault: Path) -> list[str]:
    return ["init", str(vault), "--force"]


def _setup(vault: Path, *extra: str) -> list[str]:
    return ["setup", "--vault", str(vault), "--yes", "--client", "none", "--no-index", *extra]


def _said(output: str) -> str:
    return " ".join(output.split())


def _named() -> str:
    return t("cli.config.previous_copy", locale="en", name=_COPY_NAME)


@pytest.mark.parametrize("command", ["init", "setup"])
def test_force_copies_the_file_first_and_names_the_copy(tmp_path: Path, command: str) -> None:
    config = _hand_written(tmp_path)
    arguments = _init(tmp_path) if command == "init" else _setup(tmp_path, "--force")

    result = _runner.invoke(app, arguments)

    assert result.exit_code == 0, result.output
    assert config.read_bytes() != _HAND_WRITTEN
    assert config.with_name(_COPY_NAME).read_bytes() == _HAND_WRITTEN
    assert _said(result.output).count(_named()) == 1


@pytest.mark.parametrize("command", ["init", "setup"])
def test_force_writes_nothing_when_the_file_cannot_be_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    config = _hand_written(tmp_path)

    def refuse(_path: Path) -> Path:
        raise PermissionError("no room")

    monkeypatch.setattr(bootstrap, "keep_backup", refuse)
    arguments = _init(tmp_path) if command == "init" else _setup(tmp_path, "--force")

    result = _runner.invoke(app, arguments)

    assert result.exit_code == 1, result.output
    assert config.read_bytes() == _HAND_WRITTEN
    reason = t("config_contract.copy_failed", locale="en", path=config.resolve(), detail="no room")
    assert _said(reason) in _said(result.output + result.stderr)


def test_force_on_an_empty_file_makes_no_copy(tmp_path: Path) -> None:
    config = _hand_written(tmp_path)
    config.write_bytes(b"")

    result = initialize_vault(tmp_path, force=True)

    assert result.previous_copy is None
    assert not config.with_name(_COPY_NAME).exists()


def test_reset_then_force_names_one_copy_holding_the_first_content(tmp_path: Path) -> None:
    config = _hand_written(tmp_path)

    result = _runner.invoke(app, _setup(tmp_path, "--reset", "--force"))

    assert result.exit_code == 0, result.output
    assert sorted(path.name for path in config.parent.glob(f"{config.name}.*")) == [_COPY_NAME]
    assert config.with_name(_COPY_NAME).read_bytes() == _HAND_WRITTEN
    assert _said(result.output).count(_named()) == 1


@pytest.mark.parametrize(
    ("flag", "step"),
    [
        ("--reset", "_apply_vault_overrides"),
        ("--force", "_apply_vault_overrides"),
        # The template rewrites the file itself: the step that fails comes after it.
        ("--from-template", "_prepare_write_setup"),
    ],
    ids=["reset", "force", "template"],
)
def test_the_copy_is_named_when_a_later_step_of_setup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str, step: str
) -> None:
    config = _hand_written(tmp_path)
    extra = [flag]
    if flag == "--from-template":
        template = tmp_path / "team.yaml"
        template.write_text("template_version: 1\nexcluded_folders: [private]\n", "utf-8")
        extra.append(str(template))

    def fail(*_args: Any) -> str | None:
        raise ValueError("later step")

    monkeypatch.setattr(setup_wizard, step, fail)

    result = _runner.invoke(app, _setup(tmp_path, *extra))

    assert result.exit_code == 1, result.output
    assert config.with_name(_COPY_NAME).read_bytes() == _HAND_WRITTEN
    assert _said(result.output).count(_named()) == 1


def test_the_log_line_of_a_reset_holds_the_path_of_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _hand_written(tmp_path)
    lines: list[str] = []
    monkeypatch.setattr(
        setup_wizard._LOGGER, "info", lambda message, *args: lines.append(message % args)
    )

    setup_wizard.reset_user_state(tmp_path)

    assert f"previous_copy={config.with_name(_COPY_NAME)}" in lines[-1]
