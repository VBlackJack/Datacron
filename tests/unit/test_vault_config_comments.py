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
"""No comment of VAULT.yaml is lost without a copy beside it whose name is said."""

from __future__ import annotations

import codecs
import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from datacron import cli, config_contract
from datacron.backup import layout
from datacron.config_contract import (
    ConfigCasConflictError,
    VaultConfigSnapshot,
    write_vault_config_cas,
)
from datacron.core.paths import sidecar_vault_config
from datacron.glossary import import_glossary
from datacron.i18n import t

_COPY = "VAULT.yaml.datacron-backup"


def _invoke(*arguments: str | Path) -> Result:
    return CliRunner().invoke(cli.app, [str(argument) for argument in arguments])


def _vault(tmp_path: Path, content: bytes | None = None) -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    result = _invoke("init", vault)
    assert result.exit_code == 0, result.output
    cfg = sidecar_vault_config(vault)
    if content is not None:
        cfg.write_bytes(content)
    return vault, cfg


def _commented(cfg: Path) -> bytes:
    """Give the file of ``init`` a comment, with a BOM and CRLF line ends."""
    text = "# kept by hand\n" + cfg.read_text(encoding="utf-8")
    content = codecs.BOM_UTF8 + text.replace("\n", "\r\n").encode("utf-8")
    cfg.write_bytes(content)
    return content


def _copies(cfg: Path) -> list[Path]:
    return sorted(cfg.parent.glob(f"{cfg.name}.*"))


def _save(
    vault: Path, folder: str, *, allow_reset: bool = False, dry_run: bool = False
) -> VaultConfigSnapshot:
    return write_vault_config_cas(
        vault, {"excluded_folders": [folder]}, allow_reset=allow_reset, dry_run=dry_run
    )


def test_a_commented_file_is_copied_byte_for_byte_before_a_save(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    content = _commented(cfg)

    snapshot = _save(vault, "private")

    assert snapshot.previous_copy == str(cfg.parent / _COPY)
    assert snapshot.to_dict()["previous_copy"] == snapshot.previous_copy
    assert Path(snapshot.previous_copy).read_bytes() == content


def test_ten_saves_keep_one_copy(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    _commented(cfg)

    snapshots = [_save(vault, f"folder-{number}") for number in range(10)]

    assert _copies(cfg) == [cfg.parent / _COPY]
    assert all("previous_copy" not in snapshot.to_dict() for snapshot in snapshots[1:])


@pytest.mark.parametrize(
    "extra",
    ['vault_id: "a # b"\n', "vault_id: a#b\n", "vault_id: |\n  # text of the block\n"],
    ids=["quoted", "plain", "block"],
)
def test_a_hash_inside_a_value_is_no_comment(tmp_path: Path, extra: str) -> None:
    vault, cfg = _vault(tmp_path, extra.encode("utf-8"))

    assert _save(vault, "private").previous_copy is None
    assert _copies(cfg) == []


@pytest.mark.parametrize(
    "content",
    ["vault_id: a # note\n", "vault_id: | # note\n  a\n", "vault_id: |\n  a\n# note\n"],
    ids=["after-value", "block-header", "after-block"],
)
def test_a_comment_is_found_wherever_yaml_allows_one(tmp_path: Path, content: str) -> None:
    vault, cfg = _vault(tmp_path, content.encode("utf-8"))

    assert _save(vault, "private").previous_copy is not None
    assert (cfg.parent / _COPY).read_bytes() == content.encode("utf-8")


def test_a_save_that_changes_nothing_leaves_the_bytes(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    _save(vault, "private")
    content = _commented(cfg)

    snapshot = _save(vault, "private")

    assert cfg.read_bytes() == content
    assert snapshot.previous_copy is None
    assert _copies(cfg) == []


def test_two_resets_keep_two_copies(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path, b"broken: [\n")

    first = _save(vault, "private", allow_reset=True)
    cfg.write_bytes(b"also: broken: [\n")
    second = _save(vault, "private", allow_reset=True)

    assert first.previous_copy is not None
    assert second.previous_copy is not None
    assert Path(first.previous_copy).read_bytes() == b"broken: [\n"
    assert Path(second.previous_copy).read_bytes() == b"also: broken: [\n"


def test_a_dry_run_keeps_no_copy(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    content = _commented(cfg)

    assert _save(vault, "private", dry_run=True).previous_copy is None
    assert cfg.read_bytes() == content
    assert _copies(cfg) == []


def test_a_file_an_editor_changed_meanwhile_is_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, cfg = _vault(tmp_path)
    _commented(cfg)
    edited = b"# typed in an editor\nvault_id: other\n"
    load = config_contract._load_existing_vault_yaml_dict

    def load_then_edit(path: Path) -> dict[str, object]:
        loaded = load(path)
        cfg.write_bytes(edited)
        return loaded

    monkeypatch.setattr(config_contract, "_load_existing_vault_yaml_dict", load_then_edit)

    with pytest.raises(ConfigCasConflictError):
        _save(vault, "private")
    assert cfg.read_bytes() == edited


def test_the_copy_is_taken_by_a_backup(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    _commented(cfg)
    _save(vault, "private")

    assert not layout._skip_sidecar(cfg.parent)(cfg.parent / _COPY, False)


def _set(vault: Path, folder: str, *options: str) -> Result:
    values = json.dumps({"excluded_folders": [folder]})
    result = _invoke("config", "set", "--vault", vault, "--values-json", values, *options)
    assert result.exit_code == 0, result.output
    return result


def test_config_set_names_the_copy(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    _commented(cfg)

    result = _set(vault, "private")

    assert t("cli.config.previous_copy_comments", name=_COPY) in result.stdout
    assert _COPY not in _set(vault, "other").stdout


def test_config_set_names_the_copy_of_a_reset(tmp_path: Path) -> None:
    vault, _cfg = _vault(tmp_path, b"broken: [\n")

    result = _set(vault, "private", "--reset-invalid")

    assert t("cli.config.previous_copy", name=_COPY) in result.stdout
    assert t("cli.config.previous_copy_comments", name=_COPY) not in result.stdout


def test_config_set_json_gives_the_full_path_of_the_copy(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    _commented(cfg)

    first = json.loads(_set(vault, "private", "--json").stdout)
    second = json.loads(_set(vault, "other", "--json").stdout)

    assert Path(first["previous_copy"]) == cfg.resolve().parent / _COPY
    assert "previous_copy" not in second


def test_glossary_import_names_the_copy(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    _commented(cfg)
    source = tmp_path / "terms.csv"
    source.write_text("term,equivalent\nsla,service level agreement\n", encoding="utf-8")

    dry = import_glossary(vault, source, dry_run=True)
    result = _invoke("glossary", "import", source, "--vault", vault)

    assert "previous_copy" not in dry.to_dict()
    assert result.exit_code == 0, result.output
    assert t("cli.config.previous_copy_comments", name=_COPY) in result.stdout


def test_setup_names_the_copy(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    _commented(cfg)
    template = tmp_path / "team.yaml"
    template.write_text("template_version: 1\nexcluded_folders: [private]\n", encoding="utf-8")

    result = _invoke(
        "setup", "--vault", vault, "--from-template", template,
        "--client", "none", "--yes", "--no-index",
    )  # fmt: skip

    assert result.exit_code == 0, result.output
    assert t("cli.config.previous_copy_comments", name=_COPY) in result.stdout


def test_an_edit_without_a_comment_made_meanwhile_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, cfg = _vault(tmp_path)
    edited = b"vault_id: typed-by-hand\n"
    load = config_contract._load_existing_vault_yaml_dict

    def load_then_edit(path: Path) -> dict[str, object]:
        loaded = load(path)
        cfg.write_bytes(edited)
        return loaded

    monkeypatch.setattr(config_contract, "_load_existing_vault_yaml_dict", load_then_edit)

    with pytest.raises(ConfigCasConflictError):
        _save(vault, "private")
    assert cfg.read_bytes() == edited
    assert _copies(cfg) == []


def test_a_copy_that_fails_half_way_leaves_nothing_and_no_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, cfg = _vault(tmp_path)
    content = _commented(cfg)

    def cut(_source: Path, target: Path) -> None:
        Path(target).write_bytes(b"# ke")
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copy2", cut)
    values = json.dumps({"excluded_folders": ["private"]})

    result = _invoke("config", "set", "--vault", vault, "--values-json", values)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "disk full" in result.stderr
    assert cfg.read_bytes() == content
    assert _copies(cfg) == []


def test_reset_invalid_on_a_valid_file_still_says_that_the_comments_go(tmp_path: Path) -> None:
    vault, cfg = _vault(tmp_path)
    _commented(cfg)

    result = _set(vault, "private", "--reset-invalid")

    assert t("cli.config.previous_copy_comments", name=_COPY) in result.stdout
