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
"""Folder checks and refusals shared by the Companion routes.

The panel never creates a folder nobody asked for: each route looks at the folder
first and answers with a question or a refusal that names it.
"""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from pathlib import Path
from typing import Any, Literal

from datacron.config_contract import ConfigValidationError

__all__ = ["CompanionRefusalError", "FolderState", "check_folder", "clean_folder_text"]

FolderState = Literal["ready", "missing", "not_folder", "unreachable"]

_QUOTE = '"'
_QUOTE_PAIR = 2


def clean_folder_text(raw: str) -> str:
    """Strip spaces, then one pair of surrounding double quotes ("Copy as path")."""
    text = raw.strip()
    if len(text) >= _QUOTE_PAIR and text.startswith(_QUOTE) and text.endswith(_QUOTE):
        text = text[1:-1].strip()
    return text


def check_folder(path: Path) -> FolderState:
    """Say what is at ``path`` without creating anything.

    An absent drive or share and any other system error are ``unreachable``; a
    parent that is a file makes the path ``not_folder``, since it can never exist.
    """
    try:
        if path.stat() and path.is_dir():
            return "ready"
        return "not_folder"
    except (FileNotFoundError, NotADirectoryError):
        return _absent_state(path)
    except (OSError, ValueError):
        return "unreachable"


def _absent_state(path: Path) -> FolderState:
    try:
        for parent in path.parents:
            if parent.exists():
                return "missing" if parent.is_dir() else "not_folder"
    except (OSError, ValueError):
        return "unreachable"
    return "unreachable" if path.anchor else "missing"


class CompanionRefusalError(ConfigValidationError):
    """A refusal the HTTP layer sends with a code, the field and the folder concerned.

    The message is already localized, so an older page still shows something true.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str,
        field: str | None = None,
        path: str | None = None,
        http_status: HTTPStatus = HTTPStatus.BAD_REQUEST,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.field = field
        self.path = path
        self.http_status = http_status
        self.extra: dict[str, Any] = dict(extra or {})

    def payload(self) -> dict[str, Any]:
        return {
            "error": str(self),
            "code": self.code,
            "field": self.field,
            "path": self.path,
            **self.extra,
        }
