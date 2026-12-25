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
"""Unit tests for the words of a locked copy and for their two lists."""

from __future__ import annotations

import hashlib
import re
import traceback
from importlib import resources

import pytest

from datacron.backup.phrase import Phrase
from datacron.backup.words import (
    LIST_SIZE,
    WORDS,
    WordsError,
    new_words,
    read_words,
    sheet_number,
)

LANGUAGES = ("fr", "en")

# The lists can never change after a release: the words are on paper.
PINNED = {
    "fr": "7faf94f4bcffd3af471b5770825236eda6761405a14551f2513134c402385f03",
    "en": "cd8540afd98a603b6aae2a76b5d6cd7f3c2a9d8ed74500a4e555a02d794d27fe",
}

VECTORS = [
    (
        "fr",
        "00010203040506070809",
        "abeille alpaga lavande alpaga escabeau adresse brocante calcul",
        3504,
    ),
    (
        "fr",
        "f6f7f8f9fafbfcfdfeff",
        "variable rabattre couscous valoir rabattre lampion visage tailleur",
        3937,
    ),
    (
        "en",
        "00010203040506070809",
        "acorn bracket outcome bracket keyhole barrel digest edge",
        8808,
    ),
    (
        "en",
        "f6f7f8f9fafbfcfdfeff",
        "wealth rivet gravity walrus rivet orchid woodland textbook",
        9408,
    ),
]


def _list(language: str) -> list[str]:
    resource = resources.files("datacron.backup").joinpath("wordlists", f"{language}.txt")
    return resource.read_text(encoding="ascii").splitlines()


def _one_edit_apart(first: str, second: str) -> bool:
    if len(first) == len(second):
        return sum(a != b for a, b in zip(first, second, strict=True)) == 1
    short, long = sorted((first, second), key=len)
    if len(long) - len(short) != 1:
        return False
    return any(long[:place] + long[place + 1 :] == short for place in range(len(long)))


def _refused(text: str) -> WordsError:
    with pytest.raises(WordsError) as caught:
        read_words(text)
    return caught.value


def _drawn(monkeypatch: pytest.MonkeyPatch, language: str, raw: str) -> Phrase:
    monkeypatch.setattr("secrets.token_bytes", lambda size: bytes.fromhex(raw)[:size])
    return new_words(language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_list_follows_the_rules(language: str) -> None:
    listed = _list(language)

    assert len(listed) == LIST_SIZE
    assert listed == sorted(set(listed))
    assert [word for word in listed if not re.fullmatch("[a-z]{4,8}", word)] == []


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_two_words_of_a_list_are_one_edit_apart(language: str) -> None:
    listed = _list(language)
    by_gap: dict[str, list[str]] = {}
    # Two words one edit apart share a form with one letter removed (or one is that form).
    for word in listed:
        for key in {word, *(word[:i] + word[i + 1 :] for i in range(len(word)))}:
            by_gap.setdefault(key, []).append(word)

    close = {
        (first, second)
        for group in by_gap.values()
        for first in group
        for second in group
        if first < second and _one_edit_apart(first, second)
    }

    assert close == set()


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_two_words_of_a_list_differ_by_two_swapped_letters(language: str) -> None:
    listed = set(_list(language))
    swapped = {
        (word, other)
        for word in listed
        for i in range(len(word) - 1)
        if (other := word[:i] + word[i + 1] + word[i] + word[i + 2 :]) != word and other in listed
    }

    assert swapped == set()


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_word_of_a_list_is_two_others_stuck_together(language: str) -> None:
    listed = set(_list(language))
    stuck = [w for w in listed if any(w[:i] in listed and w[i:] in listed for i in range(len(w)))]

    assert stuck == []


@pytest.mark.parametrize(
    ("language", "refused"),
    [
        # Typed as digits, a number would be lost: digits are dropped. "four" is an oven in French.
        ("fr", "zero deux trois cinq sept huit neuf onze douze seize vingt cent mille million"),
        ("en", "zero four five seven eight nine eleven twenty forty ninety hundred million three"),
        # Labels printed on the sheet.
        ("fr", "feuille"),
        ("en", "sheet word password"),
    ],
)
def test_no_list_holds_a_number_or_a_label_of_the_sheet(language: str, refused: str) -> None:
    assert set(_list(language)) & set(refused.split()) == set()


@pytest.mark.parametrize("language", LANGUAGES)
def test_list_is_frozen(language: str) -> None:
    joined = "\n".join(_list(language)).encode("ascii")

    assert hashlib.sha256(joined).hexdigest() == PINNED[language]


@pytest.mark.parametrize(("language", "raw", "text", "sheet"), VECTORS)
def test_pinned_vectors(
    monkeypatch: pytest.MonkeyPatch, language: str, raw: str, text: str, sheet: int
) -> None:
    phrase = _drawn(monkeypatch, language, raw)

    assert phrase.text == text
    assert sheet_number(phrase) == sheet
    assert read_words(text).text == text


def test_other_languages_take_the_english_list(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _drawn(monkeypatch, "de", VECTORS[2][1]).text == VECTORS[2][2]


@pytest.mark.parametrize("language", LANGUAGES)
def test_new_words_are_read_back(language: str) -> None:
    for _ in range(200):
        phrase = new_words(language)
        assert len(phrase.text.split()) == WORDS
        assert set(phrase.text.split()) <= set(_list(language))
        assert read_words(phrase.text).text == phrase.text


@pytest.mark.parametrize(
    "typed",
    [
        "ACORN Bracket outcome bracket keyhole barrel digest edge",
        "  acorn,bracket,outcome, bracket-keyhole-barrel\tdigest\r\nedge  ",
        "1. acorn\n2. bracket\n3. outcome\n4. bracket\n5. keyhole\n6. barrel\n7. digest\n8.edge",
        "1acorn 2bracket 3outcome 4bracket 5keyhole 6barrel 7digest 8edge",
        "ácorn bràcket outcome bracket keyhole barrel digest édge",
    ],
)
def test_typed_forms_are_accepted(typed: str) -> None:
    assert read_words(typed).text == VECTORS[2][2]


@pytest.mark.parametrize("typed", ["", "   \n ", "1. 2. 3. - ,"])
def test_nothing_typed(typed: str) -> None:
    refused = _refused(typed)

    assert (refused.problem, refused.position, refused.count) == ("empty", 0, 0)


def test_unknown_word_is_told_first_with_its_place_and_a_close_word() -> None:
    refused = _refused("abeille alpaga lavandes alpaga escabeau adresse")

    assert (refused.problem, refused.position, refused.word) == ("unknown", 3, "lavandes")
    assert refused.near == "lavande"


def test_unknown_word_without_a_close_one() -> None:
    refused = _refused("qqqqqqqq " + VECTORS[0][2])

    assert (refused.problem, refused.position, refused.near) == ("unknown", 1, "")


def test_two_words_stuck_together_are_an_unknown_word() -> None:
    refused = _refused(VECTORS[0][2].replace("escabeau adresse", "escabeauadresse"))

    assert (refused.problem, refused.position) == ("unknown", 5)
    assert refused.near == "escabeau adresse"


@pytest.mark.parametrize(
    ("typed", "problem", "count"),
    [
        (VECTORS[0][2].rsplit(" ", 1)[0], "missing", 7),
        (VECTORS[0][2] + " caillou", "extra", 9),
    ],
)
def test_wrong_number_of_words(typed: str, problem: str, count: int) -> None:
    refused = _refused(typed)

    assert (refused.problem, refused.position, refused.count) == (problem, 0, count)


def test_words_in_the_wrong_order() -> None:
    swapped = VECTORS[0][2].split()
    swapped[0], swapped[1] = swapped[1], swapped[0]

    refused = _refused(" ".join(swapped))

    assert (refused.problem, refused.position, refused.count) == ("order", 0, WORDS)


def test_the_list_that_knows_the_most_words_is_used() -> None:
    typed = VECTORS[2][2].split()
    typed[4] = "knuckel"

    refused = _refused(" ".join(typed))

    assert (refused.word, refused.near) == ("knuckel", "knuckle")


def test_french_wins_a_tie() -> None:
    # "abeille" is in the French list only and "acorn" in the English one only.
    assert _refused("abeille acorn").position == 2
    assert _refused("acorn abeille").position == 1


def test_a_check_right_in_either_list_is_accepted() -> None:
    # Eight words of both lists whose check is right in the English one only: the lists tie, which
    # would name the French one.
    text = "bagel biscuit bison bonnet bouquet bracelet canyon mission"
    assert set(text.split()) <= set(_list("fr")) & set(_list("en"))

    assert read_words(text).text == text


@pytest.mark.parametrize(
    ("typed", "count"),
    [
        (VECTORS[0][2] + " " * 1000, 9),
        ("abeille " * 200, 125),
        ("\u00e9" * 2_000_000, 9),
    ],
    ids=["padded", "many-words", "huge"],
)
def test_a_very_long_text_is_not_read_to_its_end(typed: str, count: int) -> None:
    refused = _refused(typed)

    assert (refused.problem, refused.count, refused.word) == ("extra", count, "")


def test_a_very_long_unknown_word_is_cut() -> None:
    refused = _refused("q" * 900)

    assert (refused.problem, refused.word) == ("unknown", "q" * 40)


def test_sheet_number_has_four_digits() -> None:
    assert all(1000 <= sheet_number(new_words("fr")) <= 9999 for _ in range(20))


@pytest.mark.parametrize(
    "typed",
    [
        VECTORS[0][2].replace("lavande", "lavandes"),
        VECTORS[0][2].rsplit(" ", 1)[0],
        " ".join(reversed(VECTORS[0][2].split())),
    ],
)
def test_no_typed_word_shows_in_an_error(typed: str) -> None:
    refused = _refused(typed)
    shown = "".join(traceback.format_exception(refused)) + repr(refused) + str(refused)

    assert refused.args == ()
    assert refused.__cause__ is None
    assert refused.__context__ is None
    assert [word for word in typed.split() if word in shown] == []
