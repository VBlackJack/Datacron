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
"""Opt-in French CLI output selected by ``DATACRON_LANG``."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

import pytest
from typer.testing import CliRunner

from datacron.cli import app
from datacron.cli_locale import ENV_CLI_LANG, cli_locale, ct, resolve_cli_locale
from datacron.core.config import reset_settings_cache
from datacron.i18n import t

_LOCALES_DIR: Final[Path] = Path(__file__).parents[2] / "src" / "datacron" / "i18n" / "locales"
_SRC_DIR: Final[Path] = Path(__file__).parents[2] / "src"
_SUBPROCESS_TIMEOUT_SECONDS: Final[int] = 120
_FRENCH_STATS_HEADER: Final[str] = "Statistiques Datacron"
_ENGLISH_STATS_HEADER: Final[str] = "Datacron stats"
_FRENCH_DOCTOR_HELP: Final[str] = "Exécute un diagnostic en lecture seule"
_UNKNOWN_LANG_VALUE: Final[str] = "klingon"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ("en", True)),
        ("", ("en", True)),
        ("   ", ("en", True)),
        ("fr", ("fr", True)),
        ("FR", ("fr", True)),
        ("fr-FR", ("fr", True)),
        ("fr_FR", ("fr", True)),
        ("fr_FR.UTF-8", ("fr", True)),
        (" fr ", ("fr", True)),
        ("en", ("en", True)),
        ("EN", ("en", True)),
        ("en-US", ("en", True)),
        ("en_GB.UTF-8", ("en", True)),
        ("de", ("en", False)),
        (_UNKNOWN_LANG_VALUE, ("en", False)),
        ("french", ("en", False)),
    ],
)
def test_resolve_cli_locale(raw: str | None, expected: tuple[str, bool]) -> None:
    assert resolve_cli_locale(raw) == expected


def test_cli_locale_reads_the_environment_on_every_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_CLI_LANG, raising=False)
    assert cli_locale() == "en"
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    assert cli_locale() == "fr"
    assert ct("cli.stats.header", version="1", vault_root="v").startswith(_FRENCH_STATS_HEADER)
    monkeypatch.delenv(ENV_CLI_LANG)
    assert ct("cli.stats.header", version="1", vault_root="v").startswith(_ENGLISH_STATS_HEADER)


def test_shared_translator_stays_english_with_french_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP guidance and the Companion use ``t`` directly and must not follow the CLI."""
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    assert t("cli.stats.header", version="1", vault_root="v").startswith(_ENGLISH_STATS_HEADER)


def test_stats_runtime_output_follows_the_variable(
    tmp_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    reset_settings_cache()
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(tmp_vault))
    reset_settings_cache()

    english = runner.invoke(app, ["stats", "--vault", str(tmp_vault)])
    assert english.exit_code == 0, english.stdout + english.stderr
    assert _ENGLISH_STATS_HEADER in english.stdout

    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    french = runner.invoke(app, ["stats", "--vault", str(tmp_vault)])
    assert french.exit_code == 0, french.stdout + french.stderr
    assert _FRENCH_STATS_HEADER in french.stdout
    assert _ENGLISH_STATS_HEADER not in french.stdout


def test_stats_json_output_is_not_translated(
    tmp_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(tmp_vault))
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    reset_settings_cache()

    result = runner.invoke(app, ["stats", "--vault", str(tmp_vault), "--json"])

    assert result.exit_code == 0, result.stdout + result.stderr
    assert isinstance(json.loads(result.stdout), dict)


def test_doctor_human_output_follows_the_variable(
    tmp_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(tmp_vault))
    reset_settings_cache()

    english = runner.invoke(app, ["doctor", "--vault", str(tmp_vault)])
    assert "Overall status:" in english.stdout

    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    french = runner.invoke(app, ["doctor", "--vault", str(tmp_vault)])
    assert "État global :" in french.stdout
    assert "Overall status:" not in french.stdout
    overall = next(line for line in french.stdout.splitlines() if line.startswith("État global"))
    assert overall.rsplit(" ", 1)[-1] in {"OK", "ALERTE", "ERREUR"}


def _mask_tags(text: str) -> str:
    """Per-bundle pseudonym tags differ by design; compare the surrounding English text."""
    return re.sub(r"<[a-z_]+:[0-9a-f]+>", "<tag>", text)


def test_doctor_json_and_support_bundle_stay_english(
    tmp_vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(tmp_vault))
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    reset_settings_cache()

    as_json = runner.invoke(app, ["doctor", "--vault", str(tmp_vault), "--json"])
    english_json = runner.invoke(app, ["doctor", "--vault", str(tmp_vault), "--json"])
    assert json.loads(as_json.stdout)["overall"] in {"ok", "warn", "error"}
    assert "État global" not in as_json.stdout
    assert as_json.stdout == english_json.stdout

    out = tmp_path / "bundle.json"
    monkeypatch.delenv(ENV_CLI_LANG)
    reference = runner.invoke(
        app, ["doctor", "--vault", str(tmp_vault), "--support-bundle", str(out), "--json"]
    )
    reference_checks = [
        _mask_tags(c["summary"]) for c in json.loads(reference.stdout)["doctor"]["checks"]
    ]
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    french = runner.invoke(
        app, ["doctor", "--vault", str(tmp_vault), "--support-bundle", str(out), "--json"]
    )
    bundle = json.loads(french.stdout)
    assert bundle["schema"] == "datacron-support-bundle-v1"
    assert [_mask_tags(c["summary"]) for c in bundle["doctor"]["checks"]] == reference_checks


def test_unknown_value_warns_once_on_stderr_and_uses_english(
    tmp_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(tmp_vault))
    monkeypatch.setenv(ENV_CLI_LANG, _UNKNOWN_LANG_VALUE)
    reset_settings_cache()

    result = runner.invoke(app, ["stats", "--vault", str(tmp_vault)])

    assert result.exit_code == 0, result.stdout + result.stderr
    assert _ENGLISH_STATS_HEADER in result.stdout
    assert result.stderr.count(ENV_CLI_LANG) == 1
    assert _UNKNOWN_LANG_VALUE in result.stderr
    assert ENV_CLI_LANG not in result.stdout


def test_recognised_value_prints_no_warning(
    tmp_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(tmp_vault))
    monkeypatch.setenv(ENV_CLI_LANG, "fr_FR.UTF-8")
    reset_settings_cache()

    result = runner.invoke(app, ["stats", "--vault", str(tmp_vault)])

    assert result.exit_code == 0, result.stdout + result.stderr
    assert ENV_CLI_LANG not in result.stderr


def _subprocess_env(**extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("DATACRON_")}
    env["PYTHONPATH"] = str(_SRC_DIR)
    env["PYTHONIOENCODING"] = "cp1252"
    env.update(extra)
    return env


def _run_python(code: str, *args: str, **env: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        capture_output=True,
        env=_subprocess_env(**env),
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )


_CLI_ENTRY: Final[str] = "from datacron.cli import app; app(prog_name='datacron')"


def test_help_is_french_when_selected_at_import() -> None:
    result = _run_python(_CLI_ENTRY, "doctor", "--help", **{ENV_CLI_LANG: "fr"})

    assert result.returncode == 0, result.stderr.decode("cp1252", errors="replace")
    assert _FRENCH_DOCTOR_HELP in result.stdout.decode("cp1252")


def test_help_stays_english_without_the_variable() -> None:
    result = _run_python(_CLI_ENTRY, "doctor", "--help")

    assert result.returncode == 0, result.stderr.decode("cp1252", errors="replace")
    rendered = result.stdout.decode("cp1252")
    assert "diagnostics" in rendered
    assert _FRENCH_DOCTOR_HELP not in rendered


def test_mcp_guidance_stays_english_with_french_selected() -> None:
    code = (
        "import json, datacron.cli, datacron.mcp.guidance as g;"
        "from datacron.i18n import t;"
        "print(json.dumps([str(v) for v in vars(g).values() if isinstance(v, str)]))"
    )
    result = _run_python(code, **{ENV_CLI_LANG: "fr"})

    assert result.returncode == 0, result.stderr.decode("cp1252", errors="replace")
    texts: list[str] = json.loads(result.stdout.decode("cp1252"))
    assert texts
    assert _FRENCH_DOCTOR_HELP not in " ".join(texts)
    french = _locale_values("fr.json")
    assert not [text for text in texts if len(text) > 20 and text in french]


def _locale_values(name: str) -> set[str]:
    values: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for child in node.values():
                walk(child)
        elif isinstance(node, str):
            values.add(node)

    walk(json.loads((_LOCALES_DIR / name).read_text(encoding="utf-8")))
    return values


@pytest.mark.parametrize("name", ["fr.json", "en.json"])
def test_locale_values_encode_to_cp1252(name: str) -> None:
    """Redirected Windows console output uses strict cp1252."""
    values = _locale_values(name)
    assert values
    unencodable = [value for value in sorted(values) if not _encodes_cp1252(value)]
    assert not unencodable, unencodable[:5]


def _encodes_cp1252(value: str) -> bool:
    try:
        value.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return True
