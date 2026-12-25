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
"""Export, import and regular backups of a Datacron vault."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from datacron.core.paths import strip_extended_length_prefix, strip_prefix_from_text

__all__ = [
    "BackupError",
    "Notice",
    "powershell_quoted",
    "printable",
    "shows_as_is",
]


def printable(text: str) -> str:
    """Escape what a terminal would act on rather than show."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


# PowerShell reads each of these as a single quote.
_POWERSHELL_QUOTES: Final[str] = "'\u2018\u2019\u201a\u201b"


def shows_as_is(text: str) -> bool:
    """Whether a terminal shows ``text`` unchanged, so that a command holding it works."""
    return printable(text) == text


def powershell_quoted(path: Path | str) -> str:
    """Return ``path`` as a PowerShell single-quoted literal, where nothing runs."""
    doubled = "".join(c * 2 if c in _POWERSHELL_QUOTES else c for c in str(path))
    return f"'{doubled}'"


def _plain(value: object) -> object:
    """Return a parameter of a refusal with its paths as the person knows them."""
    if isinstance(value, Path):
        return strip_extended_length_prefix(value)
    return strip_prefix_from_text(value) if isinstance(value, str) else value


class BackupError(ValueError):
    """A refusal or failure, carried as a catalog key so the caller picks the language."""

    def __init__(self, key: str, **params: object) -> None:
        # A path typed or handed over with the extended-length prefix is shown without it.
        params = {name: _plain(value) for name, value in params.items()}
        super().__init__(f"{key} {params}" if params else key)
        self.key = key
        self.params = params
        # What was still achieved, to be said along with the failure.
        self.notices: tuple[Notice, ...] = ()


@dataclass(frozen=True, slots=True)
class Notice:
    """Something the operator should know that did not stop the run."""

    key: str
    params: dict[str, object] = field(default_factory=dict)
