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
"""Setup warns about one writing computer in every synchronised folder the panel knows."""

from __future__ import annotations

from pathlib import Path

import pytest

from datacron import setup_wizard
from datacron.backup.destinations import _KNOWN_DRIVE_FOLDERS
from datacron.i18n import t


@pytest.mark.parametrize("name", sorted(_KNOWN_DRIVE_FOLDERS))
def test_every_known_drive_folder_triggers_the_single_writer_warning(
    tmp_path: Path, name: str
) -> None:
    warning = setup_wizard._single_writer_warning(tmp_path / name / "vault")

    assert warning == t("cli.setup.single_writer_warning")


def test_the_pcloud_folder_of_a_mac_triggers_the_single_writer_warning(tmp_path: Path) -> None:
    warning = setup_wizard._single_writer_warning(tmp_path / "pCloud Drive" / "vault")

    assert warning == t("cli.setup.single_writer_warning")
