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
"""The French the product speaks, and the one name of the previous versions of notes."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest

_LOCALES: Final[Path] = Path(__file__).parents[2] / "src" / "datacron" / "i18n" / "locales"

# Second person singular, as whole words. A verb such as "lance" is also the third
# person of a help line, so it counts only where an order is given: after a comma.
# "choisis" is also a past participle ("les assistants choisis"): it counts only where
# it opens an order.
_FAMILIAR: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w'-])(?:(?:tu|toi|ton|ta|tes|te|prends|vois|peux|veux|dois|fais|mets)(?![\w-])"
    r"|t'(?=\w))|, (?:lance|vérifie|ferme|relance)\b"
    r"|(?:^|(?<=[.!?:;,] )|(?<=\bet )|(?<=\bou )|(?<=\bpuis )|(?<=\btu ))choisis(?![\w-])",
    re.IGNORECASE | re.MULTILINE,
)
# An order given in the infinitive: at the start of a sentence or of its next step.
_INFINITIVE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[.:;] |\bou |, puis )"
    r"(?:passer|supprimer|définir|utiliser|écrire|démarrer|exécuter|redémarrer|"
    r"lancer|retirer|mettre|réparer|réessayer)\b",
    re.IGNORECASE,
)


# The infinitive is right here: a question, a title, and "pour ajouter ou mettre à jour".
_INFINITIVE_IS_RIGHT: Final[frozenset[str]] = frozenset(
    {
        "cli.app.help",
        "cli.command_group.start",
        "cli.setup.protocol_explain_3",
        "cli.unregister.confirm",
    }
)


def _texts(node: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _texts(value, f"{path}.{key}" if path else key)
    else:
        yield path, str(node)


def _catalog(language: str) -> dict[str, str]:
    return dict(_texts(json.loads((_LOCALES / f"{language}.json").read_bytes())))


@pytest.mark.parametrize(
    "sentence",
    [
        "Choisis un dossier.",
        "Pour accepter, lance 'x'.",
        "Prends moins de fichiers.",
        "ton vault",
        "Ouvre la page, puis choisis un dossier.",
        "Clique et choisis un dossier.",
    ],
)
def test_the_familiar_form_is_recognised(sentence: str) -> None:
    assert _FAMILIAR.search(sentence)


@pytest.mark.parametrize(
    "sentence",
    [
        "Lance le panneau.",
        "Vérifie l'intégrité.",
        "le texte",
        "tous les fichiers",
        "statut",
        "les assistants choisis",
        "Cocher la case donne l'écriture à tous les assistants choisis.",
    ],
)
def test_the_third_person_and_ordinary_words_are_not(sentence: str) -> None:
    assert not _FAMILIAR.search(sentence)


def test_french_says_vous_everywhere() -> None:
    found = [key for key, value in _catalog("fr").items() if _FAMILIAR.search(value)]

    assert not found


def test_command_line_and_backup_orders_are_not_in_the_infinitive() -> None:
    prefixes = ("cli.", "backup.", "config_contract.")
    found = [
        key
        for key, value in _catalog("fr").items()
        if key.startswith(prefixes)
        and key not in _INFINITIVE_IS_RIGHT
        and _INFINITIVE.search(value)
    ]

    assert not found


@pytest.mark.parametrize(
    ("language", "banned"),
    [
        ("en", r"stored (note )?version|previous note version|note versions"),
        ("fr", r"versions? (conservées?|stockées?)"),
    ],
)
def test_previous_versions_of_notes_have_one_name(language: str, banned: str) -> None:
    found = [
        key
        for key, value in _catalog(language).items()
        if key.startswith(("cli.backup.", "backup.")) and re.search(banned, value, re.IGNORECASE)
    ]

    assert not found


def test_no_french_command_line_sentence_names_a_writer_nobody_knows() -> None:
    found = [
        key
        for key, value in _catalog("fr").items()
        if key.startswith(("cli.", "backup.")) and re.search("écrivain", value, re.IGNORECASE)
    ]

    assert not found


def test_no_french_sentence_has_a_verb_broken_by_a_vous_replacement() -> None:
    broken = re.compile(r"\w+ez(?:ait|aient|a|ont)\b")
    found = [key for key, value in _catalog("fr").items() if broken.search(value)]

    assert not found


def test_the_french_glossary_line_speaks_of_synonyms_not_of_mistakes() -> None:
    assert "confond" not in _catalog("fr")["cli.command_line.glossary"]


def test_setup_explanations_name_the_default_in_full() -> None:
    found = [
        key
        for key, value in _catalog("fr").items()
        if key.startswith("cli.setup.") and value.startswith("Défaut")
    ]

    assert not found
