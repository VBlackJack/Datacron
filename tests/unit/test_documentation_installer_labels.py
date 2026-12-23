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

"""The guides name what a person sees in the installer, and promise no more than it does.

A label quoted from memory, or left behind by a renaming, sends a beginner looking
for a field that does not exist.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = "packaging/windows/datacron-installer.iss"
_FRENCH = "packaging/windows/datacron-french.isl"

# Labels replaced by the installer change that follows this one: the guides carry
# the new words already. An entry goes once the installer ships them.
_RENAMED: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    "PrimaryVaultLabel": (
        ("Documentation vault folder:", "Your notes folder:"),
        ("Dossier du vault de documentation :", "Dossier de vos notes :"),
    ),
    "MemoryVaultLabel": (
        ("Memory vault folder:", "Memory folder:"),
        ("Dossier du vault mémoire :", "Dossier de la mémoire :"),
    ),
    "IndexNow": (
        ("Index this vault now", "Index my notes now (recommended)"),
        ("Indexer ce vault maintenant", "Indexer mes notes maintenant (recommandé)"),
    ),
}
_QUOTED = (
    "PrimaryVaultLabel",
    "MemoryCheck",
    "MemoryVaultLabel",
    "RunbookCheck",
    "RunbookVaultLabel",
    "IndexNow",
    "KeepConfig",
    "PresetCustom",
    "EnableWriteTools",
    "MachineWideWrite",
    "ReadyNotes",
    "ReadyWriteNotAllowedYet",
    "OpenCompanion",
)


def _flat(page: str) -> str:
    return " ".join((_ROOT / page).read_text(encoding="utf-8").split())


def _label(name: str, language: str) -> str:
    path, prefix = (_SCRIPT, "english.") if language == "en" else (_FRENCH, "")
    found = re.search(
        rf"^{re.escape(prefix + name)}=(.*)$",
        (_ROOT / path).read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert found is not None, name
    shipped = found.group(1).strip()
    if name not in _RENAMED:
        return shipped
    old, new = _RENAMED[name][0 if language == "en" else 1]
    assert shipped in (old, new), name
    return new


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("name", _QUOTED)
def test_the_installation_guide_quotes_the_installer_label(name: str, language: str) -> None:
    page = _flat(f"docs/{language}/installation-windows.md")
    assert f"**{_label(name, language)}**" in page


@pytest.mark.parametrize(("page", "language"), [("README.md", "en"), ("README.fr.md", "fr")])
def test_the_readme_quotes_the_index_box(page: str, language: str) -> None:
    assert f"**{_label('IndexNow', language)}**" in _flat(page)


@pytest.mark.parametrize(
    ("page", "said", "unsaid"),
    [
        # Only project entries are removed from the previous folder.
        ("docs/en/installation-windows.md", "nothing is deleted", "removes the old Datacron files"),
        ("docs/fr/installation-windows.md", "rien n'est supprimé", "anciens fichiers Datacron"),
        # A partial failure has already moved some assistants.
        (
            "docs/en/installation-windows.md",
            "the others already use the new folder",
            "A setup that fails leaves",
        ),
        (
            "docs/fr/installation-windows.md",
            "les autres utilisent déjà le nouveau dossier",
            "Une configuration qui échoue laisse",
        ),
        # Writing puts _drafts and _journal among the notes, whatever the memory.
        (
            "docs/en/installation-windows.md",
            "`_drafts` and `_journal` are still created in your notes folder",
            "stays completely untouched",
        ),
        (
            "docs/fr/installation-windows.md",
            "`_drafts` et `_journal` sont quand même créés dans ton dossier de notes",
            "100 % intact",
        ),
        # An unticked box keeps a permission given earlier.
        (
            "docs/en/installation-windows.md",
            "unless you had already allowed writing in this folder",
            "Unticked, they can read your notes only",
        ),
        (
            "docs/fr/installation-windows.md",
            "sauf si tu avais déjà autorisé l'écriture dans ce dossier",
            "Case décochée, ils peuvent seulement lire",
        ),
        # A window opened before the installation has the old PATH.
        ("docs/en/installation-windows.md", "Open a new PowerShell window", "Open PowerShell, run"),
        (
            "docs/fr/installation-windows.md",
            "nouvelle fenêtre PowerShell",
            "Ouvre PowerShell, lance",
        ),
        # The update meets this page when an assistant is left open.
        (
            "docs/en/installation-windows.md",
            "**Automatically close the applications**",
            "Do not close",
        ),
        (
            "docs/fr/installation-windows.md",
            "**Arrêter les applications automatiquement**",
            "Ne pas arrêter",
        ),
        ("docs/en/faq.md", "1. Close your AI assistants and", "1. Rerun the latest"),
        ("docs/fr/faq.md", "1. Ferme tes assistants IA et", "1. Relance le dernier"),
        # An emptied folder shows in the verdict of the new archive.
        (
            "docs/en/backup-and-transfer.md",
            "For the new archive, `backup verify` and `import --dry-run` then say",
            "Index this vault now",
        ),
        (
            "docs/fr/backup-and-transfer.md",
            "Pour la nouvelle archive, `backup verify` et `import --dry-run`",
            "Indexer ce vault maintenant",
        ),
        # The overview of a move names the steps people forget.
        ("docs/en/backup-and-transfer.md", "check the archive with `--dry-run`", "AI clients at"),
        ("docs/fr/backup-and-transfer.md", "contrôle l'archive avec `--dry-run`", "clients IA sur"),
        # The advice for an installer setup belongs to its own bullet.
        (
            "docs/en/backup-and-transfer.md",
            "Prefer this to the `datacron setup` command",
            "With the installed program, this command also",
        ),
        (
            "docs/fr/backup-and-transfer.md",
            "Préfère cela à la commande `datacron setup`",
            "Avec le programme installé, cette commande",
        ),
    ],
)
def test_the_guide_says_what_happens(page: str, said: str, unsaid: str) -> None:
    text = _flat(page)
    assert said in text
    assert unsaid not in text
