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

"""The texts of the locked copy stay true in every case they are shown in.

Each is read by somebody who may have nothing else: a printed sheet, a note beside the copy,
or a card that says why nothing happened.
"""

from __future__ import annotations

import re

import pytest

from datacron.backup.locked import LOCKED_NAMES
from datacron.companion.api import companion_i18n_bundle
from datacron.i18n import t

_LANGUAGES = ("en", "fr")
_SEVEN_ZIP = {"en": '"Extract Here"', "fr": '"Extraire Ici"'}
_WRONG = {
    "en": ('"Wrong password"', '"Data error"'),
    "fr": ('"Mauvais mot de passe"', '"Donnée erronée"'),
}


_FOLDER = {"en": "Downloads folder", "fr": "dossier Téléchargements"}
_DOWNLOADS = {"en": "Downloads", "fr": "Téléchargements"}
_STICK = {"en": "USB stick", "fr": "clé USB"}
_CLUE = "notes"


def _said(key: str, language: str) -> str:
    return t(key, locale=language)


def _page(language: str) -> dict[str, str]:
    return companion_i18n_bundle(language)["locked"]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_sheet_stops_only_at_a_second_file_that_asks_for_nothing(language: str) -> None:
    keys = list(_page(language))

    assert keys[keys.index("sheet_second_zip") + 1] == "sheet_no_prompt"
    assert ".zip" in _page(language)["sheet_no_prompt"]


@pytest.mark.parametrize("key", ["companion.locked.sheet_windows", "backup.locked.note_without"])
@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_way_without_datacron_says_where_to_get_7zip_and_what_to_press(
    language: str, key: str
) -> None:
    said = _said(key, language)

    assert "www.7-zip.org" in said
    assert _SEVEN_ZIP[language] in said


@pytest.mark.parametrize("key", ["companion.locked.sheet_wrong", "backup.locked.note_wrong"])
@pytest.mark.parametrize("language", _LANGUAGES)
def test_both_messages_of_7zip_are_quoted(language: str, key: str) -> None:
    for message in _WRONG[language]:
        assert message in _said(key, language)


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_sheet_and_the_note_start_with_the_download(language: str) -> None:
    start = {"en": "If the copy is on the internet", "fr": "Si la copie est sur internet"}
    sheet = _page(language)["sheet_with"]

    assert sheet.startswith(start[language])
    assert _said("backup.locked.note_with", language).split("\n")[1].startswith(start[language])
    assert f'"{_said("companion.restore.use", language)}"' in sheet


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_paper_has_a_blank_for_a_place_that_is_not_known_yet(language: str) -> None:
    bundle = companion_i18n_bundle(language)

    assert "{" not in bundle["locked"]["sheet_where_blank"]
    assert "sheet_where_blank" in bundle["locked_other"]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_third_screen_says_what_to_do_at_each_moment(language: str) -> None:
    page = _page(language)

    assert f'"{page["new_words"]}"' in page["type_first"]
    assert page["type_again"]
    assert f'"{page["make"]}"' in page["sheet_other_than_new"]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_what_is_said_of_one_kind_of_place_is_said_as_a_condition(language: str) -> None:
    page = _page(language)
    condition = {"en": "If ", "fr": "Si "}[language]
    stick = {"en": "If the copy goes to a stick", "fr": "Si la copie va sur une clé"}[language]

    assert page["wait_upload_maybe"].startswith(condition)
    assert stick in page["stalled"]
    assert '"{file}"' in page["send_text"]
    assert page["no_text"].count(condition) == 1


@pytest.mark.parametrize("language", _LANGUAGES)
def test_an_unfinished_copy_does_not_read_as_lost_notes(language: str) -> None:
    assert "notes" in _page(language)["left_nothing"]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_drive_is_never_named_alone(language: str) -> None:
    page = _page(language)

    for key, text in page.items():
        bare = text.replace("Google Drive", "").replace("Proton Drive", "")
        assert not re.search(r"\bdrives?\b", bare, re.IGNORECASE), key
    for key in ("intro", "online_maybe", "online_maybe_unmeasured", "wait_upload_maybe"):
        assert "Google Drive, Proton Drive..." in page[key], key
    online = {"en": "online", "fr": "en ligne"}[language]
    assert online in page["send_now"]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_note_says_what_the_file_is_before_it_asks_for_words(language: str) -> None:
    mine = {"en": "your 8 words", "fr": "vos 8 mots"}[language]

    assert ".zip" in _said("backup.locked.note_intro", language)
    assert mine not in _said("backup.locked.note_with", language)


@pytest.mark.parametrize("language", _LANGUAGES)
def test_an_absent_folder_is_not_called_the_backup_folder(language: str) -> None:
    said = t("companion.errors.locked_folder_absent", locale=language, path="X")

    assert "X" in said
    assert "sauvegarde" not in said
    assert "backup" not in said


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_restore_card_promises_only_the_search_it_makes(language: str) -> None:
    restore = companion_i18n_bundle(language)["restore"]
    fetched = {"en": "download the copy to this computer", "fr": "téléchargez la copie"}
    folders = {"en": "usual folders", "fr": "dossiers habituels"}
    shown = {"en": "shown in the list", "fr": "affichée dans la liste"}

    assert fetched[language] not in restore["none"]
    assert folders[language] in restore["looking"]
    assert shown[language] in restore["date_differs"]
    assert '"{card}"' in restore["busy_restore"]


def test_the_words_are_plain() -> None:
    assert "un seul espace" in _page("fr")["sheet_exact"]
    assert "un seul espace" in _said("backup.locked.note_without", "fr")
    assert "dans un fichier" in _said("companion.restore.question", "fr")
    for language in _LANGUAGES:
        assert "7-Zip, Keka" in _page(language)["sheet_only_there"]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_sheet_gives_the_normal_course_before_the_failures(language: str) -> None:
    keys = list(_page(language))

    assert keys.index("sheet_second_zip") < keys.index("sheet_wrong")
    assert keys.index("sheet_no_prompt") < keys.index("sheet_wrong")


@pytest.mark.parametrize("language", _LANGUAGES)
def test_an_opened_copy_says_which_button_comes_next(language: str) -> None:
    restore = companion_i18n_bundle(language)["restore"]

    assert f'"{restore["start"]}"' in restore["unlocked"]


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_sheet_says_first_where_to_put_the_copy(language: str) -> None:
    page = _page(language)
    keys = list(page)

    assert keys[keys.index("sheet_without_title") + 1] == "sheet_copy_first"
    said = page["sheet_copy_first"]
    assert _FOLDER[language] in said
    assert "OneDrive" in said
    assert _STICK[language] in said


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_note_names_the_folder_before_the_button_of_7zip(language: str) -> None:
    said = _said("backup.locked.note_without", language)

    assert said.index(_FOLDER[language]) < said.index(_SEVEN_ZIP[language])


@pytest.mark.parametrize(
    "key", ["companion.restore.unlock_damaged", "companion.restore.damaged_locked"]
)
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_damaged_copy_is_opened_in_the_downloads_folder(language: str, key: str) -> None:
    assert _DOWNLOADS[language] in _said(key, language)


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_clue_that_names_the_second_file_is_true(language: str) -> None:
    quoted = f'"{_CLUE}"'

    assert quoted in _page(language)["sheet_second_zip"]
    assert quoted in _page(language)["sheet_wrong"]
    for key in ("note_without", "note_wrong"):
        assert quoted in _said(f"backup.locked.{key}", language)
    assert _CLUE in _said("backup.locked.inner_name", language)
    name = t("backup.locked.file_name", locale=language, date="2026-12-26-08h11", sheet=3453)
    assert re.fullmatch(LOCKED_NAMES, name)
    assert _CLUE not in name.lower()
