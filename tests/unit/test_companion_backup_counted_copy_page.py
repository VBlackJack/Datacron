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
"""The page side of a late backup that an emergency or locked copy covers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from datacron.companion.api import companion_i18n_bundle

from .test_audit_20261221_companion import needs_node
from .test_companion_destination_page import _page
from .test_companion_emergency_page import _page as _copy_page
from .test_companion_locked_page import _page as _locked_page

pytestmark = needs_node

_LANGUAGES = ("en", "fr")
_DATE = "2026-12-20T10:00:00+00:00"


def _speak(language: str) -> str:
    return (
        f"STATE.i18n = {json.dumps(companion_i18n_bundle(language))};\n"
        f'STATE.profile_snapshot.profile.ui_language = "{language}";\n'
        'await click("btn-global-refresh");\n'
    )


@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize("kind", ["emergency", "locked"])
def test_a_covered_backup_has_its_own_badge_and_sentence(
    tmp_path: Path, language: str, kind: str
) -> None:
    out = _page(
        tmp_path,
        _speak(language)
        + f"""
const covered = {{ kind: "{kind}", created: "{_DATE}" }};
const read = () => [said("backup-status"), said("backup-badge")];
const away = {{ normal: false, tried_at: null }};
show(card({{ covered: covered, copies_count: true }}));
out.here = read();
out.hint = byId("backup-remind-copies").hidden;
out.date = formatWhen(covered.created);
show(card({{ covered: covered, state: "ok", place: "absent", away: away }}));
out.away = read();
show(card({{ covered: covered, state: "incomplete", problems: 1,
  last_success: covered.created }}));
out.incomplete = said("backup-status");
show(card({{ covered: covered, state: "failed", way_out: "retry", reason: "WinError" }}));
out.failed = said("backup-status");
show(card({{ copies_count: false }}));
out.plain = [...read(), byId("backup-remind-copies").hidden];
""",
    )
    home = companion_i18n_bundle(language)["home"]
    sentence = home[f"backup_covered_{kind}"].format(date=out["date"])

    assert out["here"] == [sentence, home["backup_badge_covered"]]
    assert out["hint"] is False
    assert out["away"][0].endswith(" " + sentence)
    assert out["away"][1] == home["backup_badge_away"]
    assert sentence not in out["incomplete"]
    assert sentence not in out["failed"]
    assert out["plain"] == ["", home["backup_badge_ok"], True]


def test_the_card_is_read_again_when_a_copy_ends(tmp_path: Path) -> None:
    out = _copy_page(
        tmp_path,
        "en",
        f"""
const due = {{ state: "late", late: true, due: true, can_choose: true }};
const covered = {{ state: "ok", late: false, due: false, can_choose: true,
  covered: {{ kind: "emergency", created: "{_DATE}" }} }};
STATE.backup = due; APP_STATE.backup = due; renderBackup(due, false);
byId("inp-vault").value = "typed, not saved";
STATE.backup = covered;
await click("btn-emergency-open");
progress = [done()];
await click("btn-emergency-start");
await settle();
out.badge = byId("backup-badge").textContent;
out.typed = byId("inp-vault").value;
const asked = () => sent("/api/state").length;
const before = asked();
await refreshBackupCard({{ status: "done" }});
out.notDue = asked() - before;
APP_STATE.backup = due;
await refreshBackupCard({{ status: "failed" }});
out.failed = asked() - before;
""",
    )

    assert out["badge"] == companion_i18n_bundle("en")["home"]["backup_badge_covered"]
    assert out["typed"] == "typed, not saved"
    assert (out["notDue"], out["failed"]) == (0, 0)


# A card that waits for a backup, the one a copy gives, and how often the state was read.
_CARDS = f"""
const due = {{ state: "late", late: true, due: true, can_choose: true }};
const lateOnly = {{ state: "incomplete", late: true, due: false, can_choose: true,
  problems: 1 }};
const onTime = {{ state: "ok", late: false, due: false, can_choose: true }};
const covered = {{ state: "ok", late: false, due: false, can_choose: true,
  covered: {{ kind: "KIND", created: "{_DATE}" }} }};
const holding = (view) => {{
  STATE.backup = view; APP_STATE.backup = view; renderBackup(view, false);
}};
const reads = () => calls.filter((c) => c[0] === "/api/state").length;
const badge = () => byId("backup-badge").textContent;
"""
_BADGE = companion_i18n_bundle("en")["home"]["backup_badge_covered"]
_PAGES = [("emergency", _copy_page), ("locked", _locked_page)]


@pytest.mark.parametrize(("kind", "page"), _PAGES)
def test_a_job_adopted_already_done_reads_the_card_once(
    tmp_path: Path, kind: str, page: Any
) -> None:
    adopt = "adoptEmergencyJob" if kind == "emergency" else "adoptLockedJob"
    out = page(
        tmp_path,
        "en",
        _CARDS.replace("KIND", kind)
        + f"""
const count = async (end) => {{
  const before = reads();
  {adopt}(end);
  await settle();
  return reads() - before;
}};
// One job keeps its date from one answer to the next.
const ended = done({{ date: "{_DATE}" }});
holding(due);
STATE.backup = covered;
// Held as followed, so that the running job is not asked about until it ends.
{kind.upper()}.following = true;
out.running = await count(job());
{kind.upper()}.following = false;
out.first = await count(ended);
out.badge = badge();
holding(due);
out.again = await count(ended);
holding(onTime);
out.onTime = await count(done({{ folder: "another" }}));
holding(lateOnly);
STATE.backup = covered;
out.late = await count(done({{ folder: "a third" }}));
""",
    )

    assert (out["first"], out["badge"]) == (1, _BADGE)
    assert (out["running"], out["again"], out["onTime"]) == (0, 0, 0)
    # An incomplete backup that is late is never due: the card is read for it too.
    assert out["late"] == 1


def test_the_card_is_read_again_when_a_locked_copy_ends(tmp_path: Path) -> None:
    out = _locked_page(
        tmp_path,
        "en",
        _CARDS.replace("KIND", "locked")
        + """
holding(due);
STATE.backup = covered;
await finish(done());
out.badge = badge();
""",
    )

    assert out["badge"] == _BADGE
