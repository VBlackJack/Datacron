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
"""What lifts a stored backup error, and which ones only say that the folder was away."""

from __future__ import annotations

import pytest

from datacron.backup.status import BackupStatus, is_absent_folder_error, way_out

# What Windows answers for a volume locked by BitLocker, as Python 3.11 shows it.
_LOCKED_WINERROR = -2144272384


def _failed(key: str | None, detail: str = "") -> BackupStatus:
    params = {"detail": detail} if detail else {}
    return BackupStatus("vault", None, None, key, params, None, False)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("backup.error.scope_not_acknowledged", "accept"),
        ("backup.error.acknowledge_required", "accept"),
        ("backup.error.inside_vault", "destination"),
        ("backup.error.outside_allowed_roots", "destination"),
        ("backup.error.destination_unavailable", "retry"),
        ("backup.error.io", "retry"),
        (None, "retry"),
    ],
)
def test_what_lifts_a_stored_error(key: str | None, expected: str) -> None:
    assert way_out(_failed(key)) == expected


@pytest.mark.parametrize(
    ("key", "detail", "absent"),
    [
        ("backup.error.destination_unavailable", "", True),
        ("backup.error.destination_unmarked", "", True),
        ("backup.error.io", f"[WinError {_LOCKED_WINERROR}] locked: 'H:\\\\x'", True),
        ("backup.error.io", "[WinError 2150694912] locked", True),
        ("backup.error.io", "[WinError 21] The device is not ready", True),
        ("backup.error.io", "[WinError 1167] The device is not connected", True),
        ("backup.error.io", "[WinError 53] The network path was not found", True),
        ("backup.error.io", "[WinError 51] the share is not reached", True),
        ("backup.error.io", "[WinError 59] the share is not reached", True),
        ("backup.error.io", "[WinError 121] the share is not reached", True),
        ("backup.error.io", "[WinError 1222] the share is not reached", True),
        ("backup.error.io", "[WinError 1231] the share is not reached", True),
        ("backup.error.io", "[WinError 1232] the share is not reached", True),
        ("backup.error.io", "[WinError 5] Access is denied", False),
        ("backup.error.io", "[WinError 1326] The user name or password is incorrect", False),
        ("backup.error.io", "[WinError 112] There is not enough space on the disk", False),
        ("backup.error.io", "[Errno 28] No space left on device", False),
        ("backup.error.io", "", False),
        ("backup.error.destination_lost", "[WinError 21]", False),
        (None, "", False),
    ],
)
def test_which_stored_errors_say_that_the_folder_was_not_there(
    key: str | None, detail: str, absent: bool
) -> None:
    assert is_absent_folder_error(_failed(key, detail)) is absent
