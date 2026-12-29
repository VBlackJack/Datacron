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
"""The panel under a policy does not widen a write list it cannot read."""

from __future__ import annotations

from pathlib import Path

import pytest

from datacron.companion import api
from datacron.config_contract import read_companion_profile

from .test_audit_20261221_companion import _profile
from .test_audit_20261228_locked_disk import _policy, _set_env
from .test_backup_destination_look import _lock_volume


@pytest.mark.parametrize("under_policy", [False, True], ids=["no policy", "policy"])
def test_an_unreadable_write_list_does_not_become_the_default_folders(
    under_policy: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path.resolve() / "vault"
    drafts = vault / "drafts"
    drafts.mkdir(parents=True)
    panel = _profile(tmp_path, vault_path=str(vault), enable_write=True)
    if under_policy:
        _policy(monkeypatch, tmp_path, vault)
    _set_env(monkeypatch, write_paths=drafts)
    _lock_volume(monkeypatch, drafts)

    _, settings = api._build_runtime_settings(read_companion_profile(panel).profile)

    assert settings.write_paths == []
