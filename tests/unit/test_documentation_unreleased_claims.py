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

"""The changelog keeps the condition of each promise it makes about data and scripts.

Each pair is a sentence that was wider than the program, and the words that limit
it. The whole file is read, so the check survives the release that renames the
section.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


def _flat(relative: str) -> str:
    return " ".join((_ROOT / relative).read_text(encoding="utf-8").split())


@pytest.mark.parametrize(
    ("too_wide", "limited"),
    [
        (
            "changes nothing until you touch it",
            "that you configure in read-only mode, can no longer write",
        ),
        (
            "An update asks before it moves your assistants to another notes",
            "asks which one to keep, instead of moving the assistants back",
        ),
        (
            "and before it moves your AI assistants to another folder",
            "when all the assistants it configures use another folder today, before it moves",
        ),
        (
            "**No empty vault is created in place of a missing one**",
            "The Windows installer still creates the folders shown on its pages",
        ),
        (
            'no longer says "Datacron is ready"',
            "The last page of the installer says when setup did not finish",
        ),
        (
            "They no longer call an archive valid",
            "`valid` stays true for an incomplete archive",
        ),
        (
            'shows a backup that is not configured as "TO DO"',
            "**Upgrade**: a script that reads this text must be updated; the `status` values",
        ),
        (
            "the remembered write permission no longer points to the previous one",
            "is removed when the installer had created it",
        ),
        (
            "in step** with your assistants; Start menu",
            "with your assistants when all of them use the same folders",
        ),
        (
            "(the memory box is ticked when your assistants",
            "a silent installation still compares the text of `/VAULT=`",
        ),
        (
            "`search` says where searching happens (exit code `2`)",
            "(both exit with code `2`)",
        ),
        (
            "and asks again for your user folder itself or a file",
            "asks the question again when you type your user folder itself or a file",
        ),
        (
            "and when an assistant changes a note's properties",
            "keep the comments between its lines when notes are archived",
        ),
        (
            "Diagnostics lists a backup that is not configured or has not run yet first",
            "**Diagnostics lists the errors first**",
        ),
        (
            "Changes that your own restore took back are no longer to review",
            "A restore made by an assistant never hides a change",
        ),
        (
            "A note is marked as archived only when its digest really holds its text.",
            "`compact-memory --apply` now exits `3` (done in part) when an old journal note "
            "or a monthly digest cannot be read; an unreadable note used to be ignored "
            "with exit code `0`",
        ),
        (
            "other `status` labels are translated in French",
            "(translated with `DATACRON_LANG=fr`, where `vault_id` and `regex` are also now "
            "`id vault` and `recherche`)",
        ),
        (
            "names the note and moves on, or offers",
            "when the change leaves the list, the inbox moves to the next one and offers",
        ),
        (
            "load when you open them",
            "ask for the current list each time you open them",
        ),
        (
            "The folders are looked at only when you ask.",
            "The Home page itself only looks in the folders of the newest backup and of the "
            "newest complete one; the other folders are looked at when you open or refresh the "
            "list.",
        ),
        (
            "It also says when the settings of an assistant cannot be read",
            "The Home page also says when the settings of an assistant cannot be read",
        ),
        (
            "the result names the copy read",
            "when the check passes, the result says which copy was read",
        ),
        (
            "appears under its buttons",
            "appears under the two index buttons of the Vaults & Index page",
        ),
    ],
)
def test_a_changelog_promise_keeps_its_limit(too_wide: str, limited: str) -> None:
    changelog = _flat("CHANGELOG.md")
    # Booleans first: pytest takes minutes to explain a miss in a text of this size.
    still_there, said = too_wide in changelog, limited in changelog
    assert not still_there
    assert said


@pytest.mark.parametrize(
    "said",
    [
        "It shows the state of `VAULT.yaml` only when something blocks saving",
        "now says whether a folder name or a file name is expected",
    ],
)
def test_the_changelog_says_what_changed_in_the_settings(said: str) -> None:
    found = said in _flat("CHANGELOG.md")
    assert found


@pytest.mark.parametrize("name", ["scope_user", "scope_project", "scope_both"])
def test_the_changelog_names_the_renamed_scope(name: str) -> None:
    catalog = json.loads((_ROOT / "src/datacron/i18n/locales/en.json").read_text(encoding="utf-8"))
    said = f'"{catalog["companion"]["choices"][name]}"' in _flat("CHANGELOG.md")
    assert said


@pytest.mark.parametrize(
    ("language", "label_then"),
    [
        ("en", "Reset configuration and rebuild the generated index"),
        ("fr", "le choix de réinitialisation (aujourd'hui"),
    ],
)
def test_a_dated_check_does_not_quote_a_label_of_later_as_seen(
    language: str, label_then: str
) -> None:
    said = label_then in _flat(f"docs/{language}/daily-workflows.md")
    assert said
