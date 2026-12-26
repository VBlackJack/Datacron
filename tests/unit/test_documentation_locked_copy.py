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
"""What the guides must say about the locked copy, where a wrong sentence costs the notes."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from datacron.backup import leftovers

_ROOT = Path(__file__).resolve().parents[2]

_SAID = {
    "en": {
        "retry": "delete the `.zip` file that has just come out (not the copy), then start again. "
        "If it fails again, take another copy.",
        "last_resort": "If you have no other copy, do not delete the file that came out",
        "warning": "It does not see everything: look yourself.",
        "download": "download it to this computer first",
        "newer": "if a locked copy in the list is newer, choose it yourself",
        "installer": "the Datacron installer is not put beside it",
        "disks": "a second disk of the computer",
        "window": "the 7-Zip window",
        "read_only": "the page names them, before the copy and at the end",
        "tried_command": 'tar -xf "copy.zip" --passphrase "the 8 words"',
        "history": "The terminal can keep this line, with your words",
        "onedrive": "your OneDrive accounts (on Windows)",
        "downloads_step": "1. Put the copy in the **Downloads** folder of the computer",
        "tar_folder": "Open the **Downloads** folder, where you put the copy",
    },
    "fr": {
        "retry": "supprime le fichier `.zip` qui vient de sortir (pas la copie), puis recommence. "
        "Si cela échoue encore, prends une autre copie.",
        "last_resort": "Si tu n'as pas d'autre copie, ne supprime pas le fichier sorti",
        "warning": "Elle ne voit pas tout : regarde toi-même.",
        "download": "télécharge-la d'abord sur cet ordinateur",
        "newer": "si une copie verrouillée de la liste est plus récente, choisis-la toi-même",
        "installer": "l'installeur de Datacron n'est pas posé à côté",
        "disks": "second disque de l'ordinateur",
        "window": "la fenêtre de 7-Zip",
        "read_only": "la page les nomme, avant la copie et à la fin",
        "tried_command": 'tar -xf "copy.zip" --passphrase "les 8 mots"',
        "history": "Le terminal peut garder cette ligne, avec tes mots",
        "onedrive": "tes comptes OneDrive (sous Windows)",
        "downloads_step": "1. Mets la copie dans le dossier **Téléchargements** de l'ordinateur",
        "tar_folder": "Ouvre le dossier **Téléchargements**, où tu as mis la copie",
    },
}


def _page(language: str, name: str) -> str:
    """Return one page with its line breaks folded, so that a sentence may wrap."""
    return " ".join((_ROOT / "docs" / language / name).read_text(encoding="utf-8").split())


def _label(language: str, section: str, key: str) -> str:
    path = _ROOT / "src" / "datacron" / "i18n" / "locales" / f"{language}.json"
    return str(json.loads(path.read_text(encoding="utf-8"))["companion"][section][key])


@pytest.mark.parametrize("language", sorted(_SAID))
def test_the_backup_guide_states_what_the_code_does(language: str) -> None:
    guide = _page(language, "backup-and-transfer.md")
    for name, sentence in _SAID[language].items():
        assert sentence in guide, name


@pytest.mark.parametrize("language", sorted(_SAID))
def test_the_seven_zip_window_is_reserved_on_both_pages_or_on_neither(language: str) -> None:
    window = _SAID[language]["window"]
    assert (window in _page(language, "backup-and-transfer.md")) == (
        window in _page(language, "security-boundary.md")
    )


@pytest.mark.parametrize("language", sorted(_SAID))
def test_the_security_page_names_what_a_dead_process_leaves(language: str) -> None:
    page = _page(language, "security-boundary.md")
    assert f"`{leftovers._TEMPORARY_PREFIX}...`" in page
    assert "scrypt" in page


@pytest.mark.parametrize("language", sorted(_SAID))
def test_the_other_pages_lead_to_the_locked_copy(language: str) -> None:
    title = _label(language, "locked", "title").lower()
    assert f"**{_label(language, 'restore', 'unlock')}**" in _page(language, "faq.md")
    for name in ("setup.md", "index.md"):
        assert title[: len("locked")] in _page(language, name).lower(), name


def test_the_french_guide_puts_the_installer_remark_beside_the_installer() -> None:
    assert (
        "ou installe la dernière version (une copie verrouillée n'a pas d'installeur à côté "
        "d'elle). Ne coche pas" in _page("fr", "backup-and-transfer.md")
    )


@pytest.mark.parametrize(
    ("language", "one_copy", "many_copies"),
    [
        (
            "en",
            "For one copy, testing a guess against it costs more than trying the lock itself.",
            "sort the same guess among all of them at once by the sheet number, "
            "a gain of about 13 bits on 80.",
        ),
        (
            "fr",
            "Pour une seule copie, tester un mot de passe contre ce numéro coûte plus cher "
            "qu'essayer le verrou lui-même.",
            "trier un même essai parmi toutes d'un seul coup grâce au numéro de feuille, "
            "soit un gain d'environ 13 bits sur 80.",
        ),
    ],
)
def test_the_security_page_limits_the_cost_of_the_sheet_number_to_one_copy(
    language: str, one_copy: str, many_copies: str
) -> None:
    page = _page(language, "security-boundary.md")
    assert one_copy in page
    assert many_copies in page


def test_the_comment_on_the_aes_library_states_the_wheels_that_were_looked_up() -> None:
    text = (_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    comment = text[text.index("# Locked copies (backup/locked.py)") : text.index('"cryptography>=')]
    assert "not checked" not in comment
    assert "none for Windows on ARM" in " ".join(comment.replace("#", " ").split())


def test_the_wheel_smoke_test_reads_the_word_lists_and_the_lock() -> None:
    workflow = (_ROOT / ".github" / "workflows" / "publish-pypi.yml").read_text(encoding="utf-8")
    commands = re.findall(r'bin/python" -I -c "([^"]+)"', workflow)
    checks = [command for command in commands if "datacron.backup" in command]
    assert len(checks) == 1
    assert "datacron.backup.locked" in checks[0]
    assert "words._word_list(code)" in checks[0]
    assert "('fr', 'en')" in checks[0]
    # The very line of the release, run against this source tree.
    completed = subprocess.run(
        [sys.executable, "-c", checks[0]],
        env={**os.environ, "PYTHONPATH": str(_ROOT / "src")},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
