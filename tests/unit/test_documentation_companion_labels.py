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

"""The guides name the buttons of the Companion as the panel shows them.

Each label is looked for in the section that explains it, so that the same words
elsewhere in the page do not stand in for it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]

_INBOX_GUIDE = "user-guide.md"
_BACKUP_GUIDE = "backup-and-transfer.md"
_SETUP_GUIDE = "setup.md"
_ADOPTION_GUIDE = "enterprise-adoption.md"

_SECTIONS = {
    (_INBOX_GUIDE, "en"): "### Review what was written: the Companion memory inbox",
    (_INBOX_GUIDE, "fr"): (
        "### Relire ce qui a été écrit : la boîte de réception mémoire du Companion"
    ),
    (_BACKUP_GUIDE, "en"): "### 5. See them in the Companion",
    (_BACKUP_GUIDE, "fr"): "### 5. Les voir dans le Companion",
    (_SETUP_GUIDE, "en"): "## 12. Datacron Companion, Dual-Vault migration & maintenance CLI",
    (_SETUP_GUIDE, "fr"): "## 12. Datacron Companion, migration Dual-Vault et maintenance CLI",
    (_ADOPTION_GUIDE, "en"): "## Fast evaluation and fleet diagnostics",
    (_ADOPTION_GUIDE, "fr"): "## Évaluation rapide et diagnostic de parc",
}

_INBOX_LABELS = (
    "nav.inbox",
    "nav.mcp",
    "nav.graph",
    "home.review_open",
    "inbox.row_unreviewed",
    "inbox.row_reviewed",
    "inbox.row_undone",
    "inbox.row_undone_unreviewed",
    "inbox.row_own",
    "inbox.op_create",
    "inbox.op_append",
    "inbox.op_edit",
    "inbox.op_restore",
    "inbox.op_summary",
    "inbox.op_archive_mark",
    "inbox.actor_compaction",
    "inbox.filter_unreviewed",
    "inbox.load_more",
    "inbox.technical_detail",
    "inbox.copy_path",
    "inbox.mark_reviewed",
    "inbox.mark_unreviewed",
    "inbox.review_all_other",
    "inbox.revert_button",
    "inbox.see_restore",
    "inbox.filters_more",
    "inbox.filter_note",
    "inbox.filter_tool",
    "inbox.filter_actor",
    "inbox.filter_since",
    "inbox.since_all",
    "inbox.since_24h",
    "inbox.since_7d",
    "inbox.since_30d",
    "inbox.clear_filters",
)

_BACKUP_LABELS = (
    "home.backup_run",
    "home.backup_copy",
    "backups.show",
    "backups.show_all",
    "backups.refresh",
    "backups.verify",
    "backups.verify_offered",
    "backups.verify_row",
    "backups.offered",
    "backups.details",
    "backups.verify_dated",
)

_SETUP_LABELS = (
    "doctor.remediation_label",
    "doctor.stats_title",
    "doctor.problems_title",
    "settings.advanced",
    "settings.excluded_folders_label",
    "vaults.migrate_title",
    "vaults.cleanup_only_button",
)

_ADOPTION_LABELS = (
    "doctor.remediation_label",
    "doctor.stats_title",
    "doctor.problems_title",
)

# A field label whose bracket says how to fill it: the guide quotes its name only.
_NAME_ONLY = ("settings.excluded_folders_label", "doctor.problems_title")

# The bulk button is quoted with a number, as an example.
_EXAMPLE_COUNT = 50

_CASES = [(_INBOX_GUIDE, key) for key in _INBOX_LABELS] + [
    (_BACKUP_GUIDE, key) for key in _BACKUP_LABELS
]
_CASES += [(_SETUP_GUIDE, key) for key in _SETUP_LABELS]
_CASES += [(_ADOPTION_GUIDE, key) for key in _ADOPTION_LABELS]


def _section(guide: str, language: str) -> str:
    """Return the text under the heading, up to the next one of its level or above."""
    text = (_ROOT / "docs" / language / guide).read_text(encoding="utf-8")
    heading = _SECTIONS[guide, language]
    body = text.split(f"\n{heading}\n", 1)[1]
    # A comment in a command block starts with "#" too, and does not end the section.
    body = re.sub(r"^ *```.*?^ *```", "", body, flags=re.MULTILINE | re.DOTALL)
    return " ".join(re.split(r"^#{1,3} ", body, maxsplit=1, flags=re.MULTILINE)[0].split())


def _label(language: str, key: str) -> str:
    path = _ROOT / "src/datacron/i18n/locales" / f"{language}.json"
    entry = json.loads(path.read_text(encoding="utf-8"))["companion"]
    for part in key.split("."):
        entry = entry[part]
    text = str(entry).replace("{count}", str(_EXAMPLE_COUNT)).replace("{date}", "date")
    return text.partition(" (")[0] if key in _NAME_ONLY else text


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize(("guide", "key"), _CASES)
def test_the_guide_quotes_the_panel_label(guide: str, key: str, language: str) -> None:
    said = f"**{_label(language, key)}**" in _section(guide, language)
    assert said


@pytest.mark.parametrize(
    ("page", "said"),
    [
        # The question gives no number when the other changes are not loaded.
        ("en/user-guide.md", "or that the changes not loaded are not marked"),
        ("fr/user-guide.md", "ou que les changements non chargés ne sont pas marqués"),
        # The command quotes its paths for PowerShell: Command Prompt cuts them.
        ("en/backup-and-transfer.md", "(on Windows: PowerShell, from the Start menu)"),
        ("fr/backup-and-transfer.md", "(sous Windows : PowerShell, depuis le menu Démarrer)"),
        # One sentence, one meaning of "journal".
        ("en/user-guide.md", "also changes notes, so its writes appear in this list"),
        ("fr/user-guide.md", "modifie aussi des notes : ses écritures apparaissent donc"),
        ("fr/user-guide.md", "la case **Afficher seulement les changements non relus** est cochée"),
        # Bold inside bold hides the label of the panel in the title around it.
        (
            "en/setup.md",
            "(`datacron compact-memory`)**, called **Archive old journal notes** in the Companion",
        ),
        (
            "fr/setup.md",
            "(`datacron compact-memory`)**, appelée **Archiver les anciennes notes de journal**",
        ),
        # A failed check of the newest copy does not name it: the list does.
        (
            "en/backup-and-transfer.md",
            "When the check passes, the result says which copy was read.",
        ),
        ("en/backup-and-transfer.md", "marked in the list as having failed its last check"),
        (
            "fr/backup-and-transfer.md",
            "Quand la vérification réussit, le résultat dit quelle copie a été lue.",
        ),
        (
            "fr/backup-and-transfer.md",
            "marquée dans la liste comme ayant échoué à sa dernière vérification",
        ),
        # The dated button shows only when no copy is offered.
        (
            "en/backup-and-transfer.md",
            "When no copy is offered, it may name an older one by its date: "
            "**Check the copy (date)**.",
        ),
        (
            "fr/backup-and-transfer.md",
            "Quand aucune copie n'est proposée, il peut en nommer une plus ancienne par sa date : "
            "**Vérifier la copie (date)**.",
        ),
        # The README names the page as the menu does.
        ("../README.md", "Diagnostics with the figures of the vault (`GET /api/stats`)"),
        ("../README.fr.md", "Diagnostics avec les chiffres du vault (`GET /api/stats`)"),
    ],
)
def test_the_guide_says_it_in_full(page: str, said: str) -> None:
    text = " ".join((_ROOT / "docs" / page).read_text(encoding="utf-8").split())
    found = said in text
    assert found


@pytest.mark.parametrize("guide", [_BACKUP_GUIDE, _SETUP_GUIDE, _ADOPTION_GUIDE])
def test_the_french_text_keeps_one_form_of_address(guide: str) -> None:
    # A label of the panel keeps its "vous"; the guide itself says "tu".
    body = re.sub(r"\*\*[^*]+\*\*", "", _section(guide, "fr"))
    other_form = re.findall(r"\b(?:vous|votre|vos)\b", body, flags=re.IGNORECASE)
    assert not other_form
