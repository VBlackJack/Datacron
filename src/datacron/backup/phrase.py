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
"""The words of a locked copy, held so that they show nowhere by accident."""

from __future__ import annotations

from typing import Final, NoReturn, SupportsIndex

__all__ = ["Phrase"]

_HIDDEN: Final[str] = "Phrase(hidden)"


class Phrase:
    """The words that open a locked copy. Its text shows nowhere by accident."""

    __slots__ = ("_text",)

    def __init__(self, text: str) -> None:
        self._text = text

    @property
    def text(self) -> str:
        return self._text

    def __repr__(self) -> str:
        return _HIDDEN

    def __str__(self) -> str:
        return _HIDDEN

    def __format__(self, format_spec: str) -> str:
        return _HIDDEN

    def __reduce_ex__(self, protocol: SupportsIndex) -> NoReturn:
        # Pickling, copy and deepcopy all come through here.
        raise TypeError
