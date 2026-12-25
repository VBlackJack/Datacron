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

"""The written steps of a restore name the buttons and files that exist.

The text on the stick of an emergency copy, the last page of the installer and the guides
are read by somebody who has nothing else: what they quote comes from the catalog and from
the installer.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from datacron.backup import emergency
from datacron.i18n import t

_ROOT = Path(__file__).resolve().parents[2]
_WINDOWS = _ROOT / "packaging" / "windows"
_CAPTIONS = ("restore.open", "restore.start", "restore.use")
_GUIDE_SECTIONS = {
    "en": "## Get your notes back from a copy",
    "fr": "## Retrouver tes notes depuis une copie",
}


def _label(language: str, key: str) -> str:
    path = _ROOT / "src/datacron/i18n/locales" / f"{language}.json"
    entry = json.loads(path.read_text(encoding="utf-8"))["companion"]
    for part in key.split("."):
        entry = entry[part]
    return str(entry)


def _installer_message(language: str, name: str) -> str:
    if language == "en":
        source = (_WINDOWS / "datacron-installer.iss").read_text(encoding="utf-8-sig")
        pattern = rf"^english\.{name}=(.+)$"
    else:
        source = (_WINDOWS / "datacron-french.isl").read_text(encoding="utf-8-sig")
        pattern = rf"^{name}=(.+)$"
    (said,) = re.findall(pattern, source, re.MULTILINE)
    return str(said).rstrip()


def _stick_text(language: str, *, installer: bool = True, dual: bool = False) -> str:
    result = emergency.CopyResult(Path("stick") / "Datacron 2026-01-01 10h00")
    result.installer = installer
    result.roles = ["docs", "memory"] if dual else ["docs"]
    text = emergency.readme(
        locale=language,
        created=datetime(2026, 1, 1, 10, 0).astimezone(),
        result=result,
        folders=["notes"],
        dual=dual,
        not_copied=[],
    ).decode("utf-8-sig")
    # The language asked for comes first, up to the line between the two.
    return text.split("=" * 70)[0].replace("\r\n", "\n")


@pytest.mark.parametrize("installer", [True, False])
@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_text_on_the_stick_gives_the_steps_of_the_panel(language: str, installer: bool) -> None:
    text = _stick_text(language, installer=installer)
    numbered = [line for line in text.split("\n") if re.match(r"[1-9]\. ", line)]

    assert [line[0] for line in numbered] == ["1", "2", "3", "4", "5", "6"]
    for line, key in zip(numbered[3:], _CAPTIONS, strict=True):
        assert f'"{_label(language, key)}"' in line
    assert f'"{_label(language, "nav.home")}"' in numbered[3]
    third = text.split("\n3. ", 1)[1].split("\n4. ", 1)[0]
    assert f'"{_installer_message(language, "OpenCompanion")}"' in third
    assert emergency.INSTALLER_NAME in numbered[1]
    assert "https://github.com/VBlackJack/datacron/releases/latest" in text


@pytest.mark.parametrize("dual", [True, False])
@pytest.mark.parametrize("language", ["en", "fr"])
def test_only_the_lines_for_a_mac_or_linux_give_a_command(language: str, dual: bool) -> None:
    other = t("backup.emergency.readme_other_system", locale=language)

    before, after = _stick_text(language, dual=dual).split(other)

    assert "datacron import" not in before
    assert "PowerShell" not in before
    (command,) = [line.strip() for line in after.split("\n") if "datacron import" in line]
    assert command.startswith(f"datacron import {emergency.ARCHIVE_NAME} --vault ~/")
    assert ("--memory-vault ~/" in command) is dual
    assert "\\" not in command


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_installer_sends_to_the_page_that_connects_an_assistant(language: str) -> None:
    said = _installer_message(language, "FinishedNoAssistant")

    assert "Datacron Companion" in said
    assert _label(language, "nav.mcp") in said


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_guide_quotes_the_buttons_of_a_restore(language: str) -> None:
    page = (_ROOT / "docs" / language / "backup-and-transfer.md").read_text(encoding="utf-8")
    section = page.split(f"\n{_GUIDE_SECTIONS[language]}\n", 1)[1].split("\n## ", 1)[0]
    said = " ".join(section.split())

    for key in (*_CAPTIONS, "nav.home", "nav.mcp", "nav.vaults"):
        assert f"**{_label(language, key)}**" in said, key
    assert f"**{_installer_message(language, 'OpenCompanion')}**" in said


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("key", ["cli.backup.list_new_computer", "cli.backup.restore_hint"])
def test_the_command_line_names_the_way_without_a_command(key: str, language: str) -> None:
    button = t("companion.restore.open", locale=language)

    assert f'"{button}"' in t(key, locale=language)
