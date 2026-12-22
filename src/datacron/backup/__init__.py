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

__all__ = ["BackupError", "Notice", "printable"]


def printable(text: str) -> str:
    """Escape what a terminal would act on rather than show."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


class BackupError(ValueError):
    """A refusal or failure, carried as a catalog key so the caller picks the language."""

    def __init__(self, key: str, **params: object) -> None:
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
