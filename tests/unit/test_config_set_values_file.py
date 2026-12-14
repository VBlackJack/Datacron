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
"""`datacron config set --values-file`: reading, decoding and refusing a values file."""

from __future__ import annotations

import codecs
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
import yaml
from typer.testing import CliRunner, Result

from datacron.cli import app
from datacron.cli_locale import ENV_CLI_LANG
from datacron.config_contract import (
    EXIT_VALIDATION_ERROR,
    VAULT_CONFIG_MAX_BYTES,
    ConfigValuesFileError,
    read_companion_profile,
    read_values_file_text,
)
from datacron.core.config import reset_settings_cache

_EXIT_USAGE: Final[int] = 2
_RETENTION_DAYS: Final[int] = 45
_TIMEOUT_SECONDS: Final[int] = 60
_CONTENT_MARKER: Final[str] = "TOPSECRETMARKER"
# Stable fragments of the English catalog messages (the tests run in the default locale).
_UTF32_FRAGMENT: Final[str] = "UTF-32"
_ENCODING_FRAGMENT: Final[str] = "not valid UTF-8"
_TOO_LARGE_FRAGMENT: Final[str] = "byte limit"
_NOT_FOUND_FRAGMENT: Final[str] = "Values file not found"
_NOT_REGULAR_FRAGMENT: Final[str] = "not a regular file"
_REFUSED_FRAGMENT: Final[str] = "Values file refused"
_EXCLUSIVE_FRAGMENT: Final[str] = "Give exactly one of"
_COMPANION_READ_ONLY_FRAGMENT: Final[str] = "Refusing to change the Companion profile"
_VALUES_FILE_NAME: Final[str] = "values.json"
_VAULT_PAYLOAD: Final[str] = json.dumps({"history_retention_days": _RETENTION_DAYS})
_HOME_VARIABLES: Final[tuple[str, ...]] = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
)
_ENV_TO_CLEAR: Final[tuple[str, ...]] = (
    "DATACRON_WRITE_PATHS",
    "DATACRON_MEMORY_ROOT",
    "DATACRON_VAULT_ROOT",
    "DATACRON_READ_ONLY",
    "DATACRON_EXTRA_READ_VAULTS",
    ENV_CLI_LANG,
)

_RUNNER = CliRunner()


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep every command away from the real environment, home and Companion profile."""
    home = tmp_path / "home"
    home.mkdir()
    for name in _HOME_VARIABLES:
        monkeypatch.setenv(name, str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    for name in _ENV_TO_CLEAR:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(tmp_path / "companion.json"))
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    config = root / ".datacron" / "VAULT.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(
        yaml.safe_dump({"schema_version": 1, "vault_id": "VID-FILE"}), encoding="utf-8"
    )
    return root


def _vault_values(vault: Path) -> dict[str, object]:
    loaded = yaml.safe_load((vault / ".datacron" / "VAULT.yaml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _set(vault: Path, *extra: str) -> Result:
    return _RUNNER.invoke(app, ["config", "set", "--vault", str(vault), *extra])


def _companion_set(*extra: str) -> Result:
    return _RUNNER.invoke(app, ["config", "set", "--target", "companion", *extra])


def _payload_file(tmp_path: Path, raw: bytes) -> Path:
    path = tmp_path / _VALUES_FILE_NAME
    path.write_bytes(raw)
    return path


def test_values_file_updates_the_vault_config(tmp_path: Path, vault: Path) -> None:
    path = _payload_file(tmp_path, _VAULT_PAYLOAD.encode("utf-8"))

    result = _set(vault, "--values-file", str(path))

    assert result.exit_code == 0, result.output
    assert _vault_values(vault)["history_retention_days"] == _RETENTION_DAYS


def test_values_file_updates_the_companion_profile(tmp_path: Path) -> None:
    path = _payload_file(tmp_path, json.dumps({"cli_timeout_seconds": _TIMEOUT_SECONDS}).encode())

    result = _companion_set("--values-file", str(path))

    assert result.exit_code == 0, result.output
    profile = read_companion_profile().profile
    assert profile is not None
    assert profile.cli_timeout_seconds == _TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "raw",
    [
        _VAULT_PAYLOAD.encode("utf-8"),
        codecs.BOM_UTF8 + _VAULT_PAYLOAD.encode("utf-8"),
        codecs.BOM_UTF16_LE + _VAULT_PAYLOAD.encode("utf-16-le"),
        codecs.BOM_UTF16_BE + _VAULT_PAYLOAD.encode("utf-16-be"),
    ],
    ids=["utf8", "utf8-bom", "utf16-le-bom", "utf16-be-bom"],
)
def test_values_file_accepts_the_supported_encodings(
    tmp_path: Path, vault: Path, raw: bytes
) -> None:
    path = _payload_file(tmp_path, raw)

    result = _set(vault, "--values-file", str(path))

    assert result.exit_code == 0, result.output
    assert _vault_values(vault)["history_retention_days"] == _RETENTION_DAYS


def test_values_file_reads_non_ascii_text(tmp_path: Path) -> None:
    path = _payload_file(tmp_path, '{"vault_path": "café"}'.encode())

    result = _companion_set("--values-file", str(path))

    assert result.exit_code == 0, result.output
    profile = read_companion_profile().profile
    assert profile is not None
    assert profile.vault_path == "café"


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        (codecs.BOM_UTF32_LE + _VAULT_PAYLOAD.encode("utf-32-le"), _UTF32_FRAGMENT),
        (codecs.BOM_UTF32_BE + _VAULT_PAYLOAD.encode("utf-32-be"), _UTF32_FRAGMENT),
        (_VAULT_PAYLOAD.encode("utf-16-le"), _ENCODING_FRAGMENT),
        (b"\xff\xfe\xfa", _ENCODING_FRAGMENT),
        (b'{"a": "\xff\xfe"}', _ENCODING_FRAGMENT),
        (b"{\x00}", _ENCODING_FRAGMENT),
    ],
    ids=["utf32-le", "utf32-be", "utf16-no-bom", "odd-utf16", "bad-utf8", "nul"],
)
def test_values_file_refuses_unsupported_or_undecodable_bytes(
    tmp_path: Path, vault: Path, raw: bytes, fragment: str
) -> None:
    path = _payload_file(tmp_path, raw)
    before = (vault / ".datacron" / "VAULT.yaml").read_bytes()

    result = _set(vault, "--values-file", str(path))

    assert result.exit_code == EXIT_VALIDATION_ERROR, result.output
    assert fragment in result.output
    assert (vault / ".datacron" / "VAULT.yaml").read_bytes() == before


def test_values_file_refuses_an_oversized_file(tmp_path: Path, vault: Path) -> None:
    # Valid JSON object padded with whitespace: only the size check can reject it.
    padded = _VAULT_PAYLOAD.encode("utf-8") + b" " * VAULT_CONFIG_MAX_BYTES
    path = _payload_file(tmp_path, padded)

    result = _set(vault, "--values-file", str(path))

    assert result.exit_code == EXIT_VALIDATION_ERROR, result.output
    assert _TOO_LARGE_FRAGMENT in result.output
    assert "history_retention_days" not in _vault_values(vault)


def test_values_file_refuses_invalid_and_non_object_json(tmp_path: Path, vault: Path) -> None:
    invalid = _payload_file(tmp_path, f"{_CONTENT_MARKER} not json".encode())
    listing = tmp_path / "list.json"
    listing.write_text(f'["{_CONTENT_MARKER}"]', encoding="utf-8")

    bad = _set(vault, "--values-file", str(invalid))
    non_object = _set(vault, "--values-file", str(listing))

    assert bad.exit_code == EXIT_VALIDATION_ERROR
    assert non_object.exit_code == EXIT_VALIDATION_ERROR
    assert "--values-file" in non_object.output
    assert _CONTENT_MARKER not in non_object.output


def test_values_json_non_object_names_its_own_option(vault: Path) -> None:
    result = _set(vault, "--values-json", "[1]")

    assert result.exit_code == EXIT_VALIDATION_ERROR
    assert "--values-json" in result.output


def test_empty_values_json_reaches_the_json_error(vault: Path) -> None:
    result = _set(vault, "--values-json", "")

    assert result.exit_code == EXIT_VALIDATION_ERROR


def test_missing_file_and_directory_are_refused(tmp_path: Path, vault: Path) -> None:
    missing = _set(vault, "--values-file", str(tmp_path / "absent.json"))
    directory = _set(vault, "--values-file", str(tmp_path))

    assert missing.exit_code == EXIT_VALIDATION_ERROR
    assert _NOT_FOUND_FRAGMENT in missing.output
    assert directory.exit_code == EXIT_VALIDATION_ERROR
    assert _NOT_REGULAR_FRAGMENT in directory.output


@pytest.mark.skipif(sys.platform != "win32", reason="Windows device names")
def test_windows_device_name_is_refused(vault: Path) -> None:
    result = _set(vault, "--values-file", "CON")

    assert result.exit_code == EXIT_VALIDATION_ERROR
    # Depending on the host, the path inspection refuses the device name first, or it
    # resolves to \\.\CON and the regular-file check refuses it: both are refusals.
    assert _REFUSED_FRAGMENT in result.output or _NOT_REGULAR_FRAGMENT in result.output


def test_symlinked_values_file_is_refused(tmp_path: Path, vault: Path) -> None:
    real = _payload_file(tmp_path, _VAULT_PAYLOAD.encode("utf-8"))
    link = tmp_path / "link.json"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")

    result = _set(vault, "--values-file", str(link))

    assert result.exit_code == EXIT_VALIDATION_ERROR
    assert _REFUSED_FRAGMENT in result.output


def test_values_file_under_a_linked_directory_is_refused(tmp_path: Path, vault: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    (real_dir / _VALUES_FILE_NAME).write_bytes(_VAULT_PAYLOAD.encode("utf-8"))
    link_dir = tmp_path / "linked"
    try:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(real_dir), str(link_dir))
        else:
            os.symlink(real_dir, link_dir, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory link creation unavailable: {exc}")

    result = _set(vault, "--values-file", str(link_dir / _VALUES_FILE_NAME))

    assert result.exit_code == EXIT_VALIDATION_ERROR
    assert _REFUSED_FRAGMENT in result.output
    assert "history_retention_days" not in _vault_values(vault)


def test_values_file_swapped_after_inspection_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _payload_file(tmp_path, _VAULT_PAYLOAD.encode("utf-8"))
    monkeypatch.setattr(os.path, "samestat", lambda first, second: False)

    with pytest.raises(ConfigValuesFileError) as raised:
        read_values_file_text(path)

    assert raised.value.key == "cli.config.values_file_refused"


def test_both_sources_are_a_usage_error(tmp_path: Path, vault: Path) -> None:
    path = _payload_file(tmp_path, _VAULT_PAYLOAD.encode("utf-8"))

    both = _set(vault, "--values-json", _VAULT_PAYLOAD, "--values-file", str(path))
    both_companion = _companion_set("--values-json", _VAULT_PAYLOAD, "--values-file", str(path))

    assert both.exit_code == _EXIT_USAGE
    assert _EXCLUSIVE_FRAGMENT in both.output
    assert both_companion.exit_code == _EXIT_USAGE
    assert _EXCLUSIVE_FRAGMENT in both_companion.output


def test_neither_source_is_a_usage_error(vault: Path) -> None:
    neither = _set(vault)
    neither_companion = _companion_set()

    assert neither.exit_code == _EXIT_USAGE
    assert _EXCLUSIVE_FRAGMENT in neither.output
    assert neither_companion.exit_code == _EXIT_USAGE
    assert _EXCLUSIVE_FRAGMENT in neither_companion.output


def test_companion_read_only_refuses_a_values_file_outside_ui_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _payload_file(tmp_path, json.dumps({"durability": "strict"}).encode("utf-8"))
    monkeypatch.setenv("DATACRON_READ_ONLY", "true")
    reset_settings_cache()

    result = _companion_set("--values-file", str(path))

    assert result.exit_code == EXIT_VALIDATION_ERROR, result.output
    assert _COMPANION_READ_ONLY_FRAGMENT in result.output
    assert not (tmp_path / "companion.json").exists()


def test_read_errors_never_echo_file_content(tmp_path: Path, vault: Path) -> None:
    undecodable = _payload_file(tmp_path, b'{"k": "' + _CONTENT_MARKER.encode() + b'\xff"}')
    utf32 = tmp_path / "utf32.json"
    utf32.write_bytes(codecs.BOM_UTF32_LE + _CONTENT_MARKER.encode("utf-32-le"))

    first = _set(vault, "--values-file", str(undecodable))
    second = _set(vault, "--values-file", str(utf32))

    for result in (first, second):
        assert result.exit_code == EXIT_VALIDATION_ERROR
        assert _CONTENT_MARKER not in result.output
        assert "codec can't decode" not in result.output
        assert "position" not in result.output


def test_json_mode_errors_stay_in_english_under_a_french_locale(
    tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    missing = tmp_path / "absent.json"

    machine = _set(vault, "--values-file", str(missing), "--json")
    human = _set(vault, "--values-file", str(missing))

    assert "Values file not found" in machine.output
    assert "Fichier de valeurs introuvable" in human.output
