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
"""The Graph page says that a file of note identities cannot be read."""

from __future__ import annotations

import json
from pathlib import Path

from datacron.companion.api import companion_i18n_bundle
from datacron.i18n import t

from .test_audit_20261221_companion import _run_page, needs_node


@needs_node
def test_the_graph_page_says_which_identity_file_failed(tmp_path: Path) -> None:
    french = json.dumps(companion_i18n_bundle("fr"))
    detail = ".datacron/ulids.json: $& is a folder"

    out = _run_page(
        tmp_path,
        f"const FRENCH = {french};\n"
        f"const DETAIL = {json.dumps(detail)};\n"
        """
const answer = { total_notes: 1, total_links: 0, resolved_links: 0, broken_link_count: 0,
  orphan_note_count: 0, unreadable_note_count: 1 };
renderGraph(answer);
out.without = byId("graph-output").textContent;
renderGraph(Object.assign({ identity_error: DETAIL }, answer));
out.english = byId("graph-output").textContent;
await applyLanguage({ i18n: FRENCH, profile_snapshot: APP_STATE.profile_snapshot }, "fr");
out.french = byId("graph-output").textContent;
""",
    )

    said = {
        language: t("cli.index.identity_damaged", locale=language, detail=detail)
        for language in ("en", "fr")
    }
    assert said["en"] in out["english"]
    assert said["fr"] in out["french"]
    assert said["en"] not in out["without"]
