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
"""The panel reads a manifest with care and says which notes the graph could not read."""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path

import pytest

from datacron.companion.api import companion_i18n_bundle, run_companion_graph_health
from datacron.core.config import reset_settings_cache
from datacron.i18n import t

from .backup_vaults import Vaults
from .test_audit_20261221_companion import _profile, _run_page, needs_node
from .test_backup_visibility import _set_state
from .test_companion_true_messages import _private_machine, _record, _view, _with_records, vaults

__all__ = ["_private_machine", "vaults"]


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_a_manifest_packed_in_a_way_datacron_never_writes_is_not_opened(
    vaults: Vaults, tmp_path: Path, method: int
) -> None:
    _set_state(vaults, tmp_path, "incomplete")
    record = _record(tmp_path / "sent", kind="destination", sequence=3, complete=False, problems=1)
    with zipfile.ZipFile(record.path, "w", compression=method) as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {"problems": [{"role": "vault", "path": "held.md", "reason": "unreadable"}]}
            ),
        )
    _with_records(vaults, record)

    assert _view(vaults, tmp_path)["missing"] is None


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_page_says_the_words_of_the_command_line(language: str) -> None:
    words = companion_i18n_bundle(language)["graph"]

    for plural in ("one", "other"):
        said = words[f"unreadable_{plural}"]
        assert said == t(f"cli.graph_health.unreadable_{plural}", locale=language)


@needs_node
def test_the_graph_page_says_how_many_notes_were_not_read(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "good.md").write_text("# Good\n", encoding="utf-8")
    (vault / "bad.md").write_bytes(b"# Bad \xff\xfe\n")
    reset_settings_cache()
    profile = _profile(tmp_path, vault_path=str(vault), ui_language="en")
    report = asyncio.run(run_companion_graph_health(profile_path=profile))
    assert report["unreadable_note_count"] == 1

    out = _run_page(
        tmp_path,
        f"""
const report = {json.dumps(report)};
const said = () => byId("graph-output").children.map((piece) => piece.textContent);
renderGraph(report);
out.one = said();
renderGraph(Object.assign({{}}, report, {{ unreadable_note_count: 3 }}));
out.three = said();
renderGraph(Object.assign({{}}, report, {{ unreadable_note_count: 0 }}));
out.none = said();
""",
    )

    one = t("cli.graph_health.unreadable_one", locale="en", count=1)
    three = t("cli.graph_health.unreadable_other", locale="en", count=3)
    assert one in out["one"]
    assert three in out["three"]
    assert not [line for line in out["none"] if "could not be read" in line]
