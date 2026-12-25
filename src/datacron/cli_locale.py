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
"""Opt-in French rendering of the command line interface.

The CLI language comes from the ``DATACRON_LANG`` environment variable and
defaults to English. It is read raw from ``os.environ`` rather than through
``Settings`` because help text is built at import, before settings validation,
and an unrelated invalid variable must not break ``--help``. Only the CLI
modules use :func:`ct`; MCP messages are not affected. The Companion follows its
own ``ui_language`` setting and calls :func:`person_locale` only while its profile
says no language.
"""

from __future__ import annotations

import ctypes
import os
import sys
from typing import Final

from datacron.i18n import DEFAULT_LOCALE, t

__all__ = ["ENV_CLI_LANG", "cli_locale", "ct", "person_locale", "resolve_cli_locale"]

ENV_CLI_LANG: Final[str] = "DATACRON_LANG"
_FRENCH_LOCALE: Final[str] = "fr"
_ENGLISH_LANGUAGE: Final[str] = "en"
# The primary language part of a Windows language identifier, and French in it.
_PRIMARY_LANGUAGE_MASK: Final[int] = 0x3FF
_PRIMARY_FRENCH: Final[int] = 0x0C
# The terminal's variables, the one that overrides first.
_TERMINAL_LANGUAGE_VARIABLES: Final[tuple[str, ...]] = ("LC_ALL", "LC_MESSAGES", "LANG")


def resolve_cli_locale(raw: str | None) -> tuple[str, bool]:
    """Map a raw ``DATACRON_LANG`` value to ``(locale, recognised)``."""
    value = (raw or "").strip().lower()
    if not value:
        return DEFAULT_LOCALE, True
    language = value.replace("_", "-").split(".", 1)[0].split("-", 1)[0]
    if language == _FRENCH_LOCALE:
        return _FRENCH_LOCALE, True
    if language == _ENGLISH_LANGUAGE:
        return DEFAULT_LOCALE, True
    return DEFAULT_LOCALE, False


def _system_language() -> str:
    """Return the language of the system's interface, or an empty string."""
    platform: str = sys.platform  # a plain str: every platform checks both branches
    if platform == "win32":
        # Not the locale module: on Windows it gives the regional format.
        windll_attribute = "windll"
        kernel32 = getattr(ctypes, windll_attribute).kernel32
        primary = kernel32.GetUserDefaultUILanguage() & _PRIMARY_LANGUAGE_MASK
        return _FRENCH_LOCALE if primary == _PRIMARY_FRENCH else ""
    for name in _TERMINAL_LANGUAGE_VARIABLES:
        value = os.environ.get(name, "").strip()
        if value:
            return value.split("@", 1)[0]
    return ""


def person_locale(preset: str | None = None) -> str:
    """Return the language of a person who has chosen none in the Companion.

    ``DATACRON_LANG`` first, then ``preset`` (the language of the installer, passed
    by its shortcut), then the language of the system; English otherwise.
    """
    raw = os.environ.get(ENV_CLI_LANG, "").strip() or (preset or "").strip() or _system_language()
    return resolve_cli_locale(raw)[0]


def cli_locale() -> str:
    """Return the CLI locale for the current environment, read on every call."""
    return resolve_cli_locale(os.environ.get(ENV_CLI_LANG))[0]


def ct(key: str, **kwargs: object) -> str:
    """Translate a CLI message into the locale selected by ``DATACRON_LANG``."""
    return t(key, locale=cli_locale(), **kwargs)
