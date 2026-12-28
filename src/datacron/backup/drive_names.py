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
"""The folder names of the online drives, apart so that any module can import them.

``destinations`` says what a path with one of them means.
"""

from __future__ import annotations

from typing import Final

__all__ = ["KNOWN_DRIVE_FOLDERS"]

# Folders that other drives name after themselves, casefolded.
KNOWN_DRIVE_FOLDERS: Final[frozenset[str]] = frozenset(
    {
        "proton drive",
        "dropbox",
        "nextcloud",
        "iclouddrive",
        "icloud drive",
        "google drive",
        "pclouddrive",
        "pcloud drive",
        "kdrive",
    }
)
