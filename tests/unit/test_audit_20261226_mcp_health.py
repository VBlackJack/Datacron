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
"""Full health findings go through the same redaction as every other read."""

from __future__ import annotations

import json
from pathlib import Path

from datacron.core.config import Settings
from datacron.core.paths import sidecar_index_db
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.ops import _get_health_impl

_HIDDEN = "Projet Aurore"


async def _health(root: Path, patterns: list[str]) -> dict[str, object]:
    settings = Settings(
        vault_root=root,
        read_paths=[root],
        write_paths=[root],
        session_context_paths=[],
        log_dir=root / "logs",
        repair_min_interval_seconds=0,
        secret_redaction_patterns=patterns,
    )
    app: DatacronApp = build_app(settings=settings, vault_root=root)
    await app.store.open(sidecar_index_db(root))
    try:
        return await _get_health_impl(app, detail="full")
    finally:
        await app.store.close()


async def test_full_health_redacts_targets_keys_and_parse_errors(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text(f"# A\n\nSee [[{_HIDDEN}]].\n", encoding="utf-8")
    (tmp_path / f"{_HIDDEN}.md").write_bytes(b"\xff\xfe broken")

    plain = await _health(tmp_path, [])
    redacted = await _health(tmp_path, [_HIDDEN])

    assert _HIDDEN in json.dumps(plain["integrity"])
    assert _HIDDEN not in json.dumps(redacted["integrity"])
    before = plain["integrity"]["findings"]["violations"]  # type: ignore[index]
    after = redacted["integrity"]["findings"]["violations"]  # type: ignore[index]
    assert after
    assert [v["fingerprint"] for v in after] == [v["fingerprint"] for v in before]
    assert [v["rel_path"] for v in after] == [v["rel_path"] for v in before]
