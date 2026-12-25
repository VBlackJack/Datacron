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
"""The language of the panel before anybody has chosen one."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from typer.testing import CliRunner

from datacron import cli as cli_module
from datacron import cli_locale, config_contract
from datacron import companion as companion_module
from datacron.cli import app
from datacron.companion.server import TOKEN_HEADER_NAME, create_companion_server
from datacron.core.config import reset_settings_cache
from datacron.i18n import t

_INSTALLER: Final[Path] = (
    Path(__file__).resolve().parents[2] / "packaging" / "windows" / "datacron-installer.iss"
)
_REAL_SYSTEM_LANGUAGE: Final[Callable[[], str] | None] = getattr(
    cli_locale, "_system_language", None
)
_runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test depends on the language, the home or the settings of this computer."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("DATACRON_LANG", "DATACRON_VAULT_ROOT", "DATACRON_READ_ONLY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(tmp_path / "companion.json"))
    monkeypatch.chdir(home)
    monkeypatch.setattr(cli_locale, "_system_language", lambda: "", raising=False)
    reset_settings_cache()
    yield
    reset_settings_cache()


def _system(monkeypatch: pytest.MonkeyPatch, language: str) -> None:
    monkeypatch.setattr(cli_locale, "_system_language", lambda: language)


def _file(tmp_path: Path) -> Path:
    return tmp_path / "companion.json"


def _stored(tmp_path: Path) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(_file(tmp_path).read_text("utf-8"))
    return result


def _write(tmp_path: Path, content: str) -> bytes:
    _file(tmp_path).write_text(content, encoding="utf-8")
    return _file(tmp_path).read_bytes()


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "notes"
    vault.mkdir(exist_ok=True)
    return vault


# --- which language ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("variable", "preset", "system", "expected"),
    [
        ("fr_FR", "en", "en_US", "fr"),
        ("en", "fr", "fr", "en"),
        (None, "en", "fr_FR", "en"),
        (None, "fr", "en_US", "fr"),
        ("xx", "fr", "fr", "en"),
        (None, "xx", "fr", "en"),
        ("  ", " fr ", "en", "fr"),
        ("", "  ", " fr_FR ", "fr"),
        (None, None, "", "en"),
    ],
)
def test_the_first_source_that_says_a_language_wins(
    monkeypatch: pytest.MonkeyPatch,
    variable: str | None,
    preset: str | None,
    system: str,
    expected: str,
) -> None:
    if variable is not None:
        monkeypatch.setenv("DATACRON_LANG", variable)
    _system(monkeypatch, system)

    assert cli_locale.person_locale(preset) == expected


def _read_system(monkeypatch: pytest.MonkeyPatch, platform: str) -> str:
    assert _REAL_SYSTEM_LANGUAGE is not None
    monkeypatch.setattr("sys.platform", platform)
    return cli_locale.resolve_cli_locale(_REAL_SYSTEM_LANGUAGE())[0]


class _Windows:
    """The one call read on Windows, answering a chosen language identifier."""

    def __init__(self, identifier: int) -> None:
        self.kernel32 = self
        self._identifier = identifier

    def GetUserDefaultUILanguage(self) -> int:  # noqa: N802
        return self._identifier


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [(0x040C, "fr"), (0x0C0C, "fr"), (0x0409, "en"), (0x0407, "en")],
)
def test_windows_is_read_from_the_language_of_its_interface(
    monkeypatch: pytest.MonkeyPatch, identifier: int, expected: str
) -> None:
    monkeypatch.setattr("ctypes.windll", _Windows(identifier), raising=False)
    monkeypatch.setenv("LANG", "fr_FR.UTF-8" if expected == "en" else "en_US.UTF-8")

    assert _read_system(monkeypatch, "win32") == expected


@pytest.mark.parametrize(
    ("variables", "expected"),
    [
        ({"LANG": "fr_FR.UTF-8"}, "fr"),
        ({"LANG": "fr_CA"}, "fr"),
        ({"LANG": "fr_FR@euro"}, "fr"),
        ({"LANG": "fr@euro"}, "fr"),
        ({"LANG": "C.UTF-8"}, "en"),
        ({"LC_ALL": "en_US.UTF-8", "LANG": "fr_FR.UTF-8"}, "en"),
        ({"LC_MESSAGES": "fr_BE.UTF-8", "LANG": "en_US.UTF-8"}, "fr"),
        ({"LC_ALL": "", "LANG": "fr_FR.UTF-8"}, "fr"),
        ({}, "en"),
    ],
)
def test_other_systems_are_read_from_the_variables_of_the_terminal(
    monkeypatch: pytest.MonkeyPatch, variables: dict[str, str], expected: str
) -> None:
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(name, raising=False)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)

    assert _read_system(monkeypatch, "linux") == expected


# --- the command -------------------------------------------------------------------


class _IdleServer:
    def serve_forever(self) -> None:
        return None

    def server_close(self) -> None:
        return None


@pytest.fixture
def titles(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No server and no window: keep what would have named the console."""
    seen: list[str] = []
    monkeypatch.setattr(
        companion_module,
        "create_companion_server",
        lambda *, port: (_IdleServer(), "http://127.0.0.1:0/", "token"),
    )
    monkeypatch.setattr(cli_module, "_set_console_title", seen.append)
    return seen


def _launch(*args: str) -> str:
    result = _runner.invoke(app, ["companion", *args, "--no-browser"], terminal_width=400)
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


@pytest.mark.parametrize("flags", [(), ("--switch-to-preset",)])
@pytest.mark.parametrize(("language", "system"), [("en", "fr"), ("fr", "en")])
def test_the_first_launch_by_the_installer_speaks_its_language(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    titles: list[str],
    language: str,
    system: str,
    flags: tuple[str, ...],
) -> None:
    _system(monkeypatch, system)

    output = _launch("--preset-vault", str(_vault(tmp_path)), "--preset-language", language, *flags)

    assert _stored(tmp_path)["ui_language"] == language
    assert titles == [t("cli.companion.window_title", locale=language)]
    assert " ".join(t("cli.companion.keep_open", locale=language).split()) in output
    assert " ".join(t("cli.companion.press_ctrl_c", locale=language).split()) in output


def test_a_vault_given_by_hand_records_the_language_of_the_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, titles: list[str]
) -> None:
    _system(monkeypatch, "en_GB")

    _launch("--vault", str(_vault(tmp_path)))

    assert _stored(tmp_path)["ui_language"] == "en"


def test_opening_the_panel_alone_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, titles: list[str]
) -> None:
    _system(monkeypatch, "en_US")

    _launch()

    assert titles == [t("cli.companion.window_title", locale="en")]
    assert not _file(tmp_path).exists()


@pytest.mark.parametrize(("stored", "other"), [("fr", "en"), ("en", "fr")])
def test_a_stored_language_is_left_as_it_is(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    titles: list[str],
    stored: str,
    other: str,
) -> None:
    _system(monkeypatch, other)
    vault = _vault(tmp_path)
    before = _write(tmp_path, json.dumps({"vault_path": str(vault), "ui_language": stored}))

    _launch("--preset-vault", str(vault), "--preset-language", other)

    assert titles == [t("cli.companion.window_title", locale=stored)]
    assert _file(tmp_path).read_bytes() == before


def test_a_profile_without_a_language_speaks_the_person_s_and_is_not_rewritten(
    tmp_path: Path, titles: list[str]
) -> None:
    vault = _vault(tmp_path)
    before = _write(tmp_path, json.dumps({"vault_path": str(vault)}))

    _launch("--preset-vault", str(vault), "--preset-language", "en")

    assert titles == [t("cli.companion.window_title", locale="en")]
    assert _file(tmp_path).read_bytes() == before


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("{damaged", "en"),
        ('{"ui_language": "fr", "cli_timeout_seconds": 7}', "fr"),
        ('{"ui_language": "de"}', "en"),
        ('["fr"]', "en"),
    ],
)
def test_a_damaged_profile_keeps_the_language_it_can_still_say(
    tmp_path: Path, titles: list[str], content: str, expected: str
) -> None:
    before = _write(tmp_path, content)

    _launch("--preset-vault", str(_vault(tmp_path)), "--preset-language", "en")

    assert titles == [t("cli.companion.window_title", locale=expected)]
    assert _file(tmp_path).read_bytes() == before


def test_an_unknown_preset_language_opens_the_panel_in_english(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, titles: list[str]
) -> None:
    _system(monkeypatch, "fr")

    _launch("--preset-language", "tlh")

    assert titles == [t("cli.companion.window_title", locale="en")]


def test_the_language_is_held_only_while_the_command_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[str] = []

    def refuse(*, port: int) -> Any:
        held.append(config_contract.read_companion_profile().profile.ui_language)
        raise RuntimeError("no port")

    monkeypatch.setattr(companion_module, "create_companion_server", refuse)

    result = _runner.invoke(app, ["companion", "--preset-language", "en", "--no-browser"])

    assert result.exit_code != 0
    assert held == ["en"]
    assert config_contract.read_companion_profile().profile.ui_language == "fr"


# --- the page and the sentences of the server --------------------------------------


@contextmanager
def _panel() -> Iterator[tuple[str, str]]:
    server, url, token = create_companion_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield url, token
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _ask(url: str, token: str, body: dict[str, Any] | None = None) -> tuple[int, str]:
    request = Request(  # noqa: S310
        url,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={TOKEN_HEADER_NAME: token, "Content-Type": "application/json"},
        method="GET" if body is None else "POST",
    )
    try:
        with urlopen(request, timeout=15) as response:  # noqa: S310
            return int(response.status), response.read().decode("utf-8")
    except HTTPError as exc:
        return int(exc.code), exc.read().decode("utf-8")


def _assert_panel_speaks(url: str, token: str, language: str, *, read_only: bool) -> None:
    status, page = _ask(url, token)
    assert status == 200
    assert f'<html lang="{language}">' in page

    status, raw = _ask(f"{url}api/state", token)
    assert status == 200, raw
    assert json.loads(raw)["profile_snapshot"]["profile"]["ui_language"] == language

    status, raw = _ask(f"{url}api/state", "wrong")
    assert status == 403
    assert json.loads(raw)["error"] == t("companion.errors.invalid_token", locale=language)

    status, raw = _ask(f"{url}api/topology", token, {})
    key = "read_only_policy" if read_only else "profile_mapping_missing"
    assert status == (403 if read_only else 400), raw
    assert json.loads(raw)["error"] == t(f"companion.errors.{key}", locale=language)

    status, raw = _ask(f"{url}api/emergency/disks", token, {})
    assert status == 200, raw
    key = "read_only_policy" if read_only else "emergency_no_vault"
    assert json.loads(raw)["message"] == t(f"companion.errors.{key}", locale=language)


@pytest.mark.parametrize("read_only", [False, True])
@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_page_and_the_server_speak_the_same_language_without_a_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, read_only: bool
) -> None:
    if read_only:
        monkeypatch.setenv("DATACRON_READ_ONLY", "true")
        reset_settings_cache()

    with config_contract.unstored_ui_language(language), _panel() as (url, token):
        _assert_panel_speaks(url, token, language, read_only=read_only)

    assert not _file(tmp_path).exists()


@pytest.mark.parametrize("read_only", [False, True])
def test_a_choice_in_the_list_is_stored_and_wins_at_the_next_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, titles: list[str], read_only: bool
) -> None:
    if read_only:
        monkeypatch.setenv("DATACRON_READ_ONLY", "true")
        reset_settings_cache()

    with config_contract.unstored_ui_language("en"), _panel() as (url, token):
        status, raw = _ask(f"{url}api/preferences", token, {"preferences": {"ui_language": "fr"}})
        assert status == 200, raw
    assert _stored(tmp_path)["ui_language"] == "fr"

    _launch("--preset-language", "en")

    assert titles == [t("cli.companion.window_title", locale="fr")]


# --- config set and the installer --------------------------------------------------


def _config_set(values: dict[str, Any]) -> None:
    result = _runner.invoke(
        app,
        ["config", "set", "--target", "companion", "--values-json", json.dumps(values)],
    )
    assert result.exit_code == 0, result.output


def test_config_set_of_another_field_records_the_person_s_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _system(monkeypatch, "en_US")

    _config_set({"cli_timeout_seconds": 60})

    assert _stored(tmp_path)["ui_language"] == "en"


def test_config_set_of_another_field_keeps_a_stored_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _system(monkeypatch, "en_US")
    _write(tmp_path, json.dumps({"ui_language": "fr"}))

    _config_set({"cli_timeout_seconds": 60})

    assert _stored(tmp_path)["ui_language"] == "fr"


def test_config_set_reset_of_a_damaged_profile_keeps_its_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _system(monkeypatch, "en_US")
    _write(tmp_path, json.dumps({"ui_language": "fr", "cli_timeout_seconds": 7}))

    result = _runner.invoke(
        app,
        [
            "config",
            "set",
            "--target",
            "companion",
            "--reset-invalid",
            "--values-json",
            json.dumps({"cli_timeout_seconds": 60}),
        ],
    )

    assert result.exit_code == 0, result.output
    assert _stored(tmp_path)["ui_language"] == "fr"


def test_the_companion_shortcut_passes_the_language_of_the_installer() -> None:
    text = _INSTALLER.read_text(encoding="utf-8")
    start = text.index("function CompanionShortcutParameters")
    routine = text[start : text.index("\nend;", start)]

    assert re.search(
        r"if ActiveLanguage = 'french' then\s+"
        r"Result := Result \+ ' --preset-language fr'\s+"
        r"else\s+Result := Result \+ ' --preset-language en';",
        routine,
    )
