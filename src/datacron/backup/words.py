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
"""The 8 words of a locked copy: drawing them, reading them back, numbering their sheet.

The lists, the cut of the random number into words and the sheet number are frozen: the words are
on paper, and a later version must read them the same way.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import secrets
import unicodedata
from functools import cache
from importlib import resources
from typing import Final, Literal

from datacron.backup.phrase import Phrase

__all__ = [
    "LIST_SIZE",
    "WORDS",
    "WordsError",
    "new_words",
    "read_words",
    "sheet_number",
]

WORDS: Final[int] = 8
LIST_SIZE: Final[int] = 2048

_PACKAGE: Final[str] = "datacron.backup"
_LISTS_FOLDER: Final[str] = "wordlists"
# Order of preference: French wins a tie.
_LANGUAGES: Final[tuple[str, str]] = ("fr", "en")

# Far above 8 words with their numbers and separators: a longer text is not read further, so that
# normalizing it stays fast. The word sent back to the person is cut as well.
_TEXT_LIMIT: Final[int] = 1000
_SHOWN_LIMIT: Final[int] = 40

_WORD_BITS: Final[int] = 11
_RANDOM_BYTES: Final[int] = 10
_CHECK_BYTES: Final[int] = 1
_CHECK_DOMAIN: Final[bytes] = b"datacron-words-v1"

_SHEET_SALT: Final[bytes] = b"datacron-sheet-v1"
_SHEET_COST: Final[int] = 2**14
_SHEET_BLOCK: Final[int] = 8
_SHEET_LANES: Final[int] = 1
_SHEET_BYTES: Final[int] = 8
_SHEET_FIRST: Final[int] = 1000
_SHEET_COUNT: Final[int] = 9000

# Anything that is not a letter separates two words: spaces, the digits and dots of a numbered
# list, hyphens, commas, line breaks.
_WORD: Final[re.Pattern[str]] = re.compile(r"[^\W\d_]+")

Problem = Literal["empty", "unknown", "missing", "extra", "order"]


class WordsError(Exception):
    """Typed words that cannot be the words of a copy.

    What was typed is in the attributes only, so that no message or traceback shows it.
    """

    def __init__(
        self,
        *,
        problem: Problem,
        position: int = 0,
        count: int = 0,
        word: str = "",
        near: str = "",
    ) -> None:
        super().__init__()
        self.problem: Problem = problem
        self.position = position
        self.count = count
        self.word = word
        self.near = near


@cache
def _word_list(language: str) -> tuple[str, ...]:
    resource = resources.files(_PACKAGE).joinpath(_LISTS_FOLDER, f"{language}.txt")
    return tuple(resource.read_text(encoding="ascii").split())


@cache
def _places(language: str) -> dict[str, int]:
    return {word: place for place, word in enumerate(_word_list(language))}


def _number(raw: bytes) -> int:
    """The random bytes followed by their check byte, as one number."""
    check = hashlib.sha256(_CHECK_DOMAIN + raw).digest()[:_CHECK_BYTES]
    return int.from_bytes(raw + check, "big")


def _checks(places: list[int]) -> bool:
    number = 0
    for place in places:
        number = (number << _WORD_BITS) | place
    packed = number.to_bytes(_RANDOM_BYTES + _CHECK_BYTES, "big")
    return _number(packed[:_RANDOM_BYTES]) == number


def new_words(language: str) -> Phrase:
    """Draw new words, in French for "fr" and in English for any other language."""
    words = _word_list("fr" if language == "fr" else "en")
    number = _number(secrets.token_bytes(_RANDOM_BYTES))
    return Phrase(
        " ".join(
            words[(number >> (_WORD_BITS * (WORDS - 1 - index))) & (LIST_SIZE - 1)]
            for index in range(WORDS)
        )
    )


def _typed_words(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return _WORD.findall(plain.lower())


def _near(word: str, language: str) -> str:
    """The listed words that were probably meant, "" when none is close."""
    places = _places(language)
    # No listed word is made of two others, so this never hides a word of the list.
    for cut in range(1, len(word)):
        if word[:cut] in places and word[cut:] in places:
            return f"{word[:cut]} {word[cut:]}"
    close = difflib.get_close_matches(word, _word_list(language), n=1)
    return close[0] if close else ""


def read_words(text: str) -> Phrase:
    """The normal form of typed words.

    Raises:
        WordsError: the text is empty, holds an unknown word, has not 8 words, or its words do not
            go together.
    """
    typed = _typed_words(text[:_TEXT_LIMIT])
    count = len(typed)
    if len(text) > _TEXT_LIMIT:
        raise WordsError(problem="extra", count=max(count, WORDS + 1))
    if not typed:
        raise WordsError(problem="empty")
    for language in _LANGUAGES:
        places = _places(language)
        known = count == WORDS and all(word in places for word in typed)
        if known and _checks([places[word] for word in typed]):
            return Phrase(" ".join(typed))
    # max() keeps the first of equals, so French on a tie.
    language = max(_LANGUAGES, key=lambda name: sum(word in _places(name) for word in typed))
    places = _places(language)
    for position, word in enumerate(typed, start=1):
        if word not in places:
            raise WordsError(
                problem="unknown",
                position=position,
                count=count,
                word=word[:_SHOWN_LIMIT],
                near=_near(word, language),
            )
    if count != WORDS:
        raise WordsError(problem="missing" if count < WORDS else "extra", count=count)
    raise WordsError(problem="order", count=count)


def sheet_number(phrase: Phrase) -> int:
    """The 4-digit number printed on the sheet of these words, from 1000 to 9999."""
    digest = hashlib.scrypt(
        phrase.text.encode("ascii"),
        salt=_SHEET_SALT,
        n=_SHEET_COST,
        r=_SHEET_BLOCK,
        p=_SHEET_LANES,
        dklen=_SHEET_BYTES,
    )
    return _SHEET_FIRST + int.from_bytes(digest, "big") % _SHEET_COUNT
