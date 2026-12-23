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
"""An in-memory stand-in for ``winreg``, so no test reaches the real registry."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from types import SimpleNamespace

from datacron import installer_state


class FakeRegistry:
    """Hold registry keys as dictionaries and record every write."""

    def __init__(self) -> None:
        self.keys: dict[str, dict[str, str]] = {}
        self.writes: list[tuple[str, str | None]] = []
        self.opened: list[str] = []
        self.fail_on_write = False

    def install(self, program_folder: Path, **recorded: str) -> None:
        """Describe a copy the installer put in ``program_folder``."""
        # Inno Setup ends the folder with a separator. The running system's own one:
        # off Windows a backslash is an ordinary character of the folder name.
        self.keys[installer_state.UNINSTALL_KEY] = {"InstallLocation": f"{program_folder}{os.sep}"}
        self.keys[installer_state.STATE_KEY] = dict(recorded)

    @property
    def state(self) -> dict[str, str]:
        return self.keys[installer_state.STATE_KEY]

    def module(self) -> SimpleNamespace:
        @contextmanager
        def open_key(_hive: object, name: str, _reserved: int, _access: int) -> Iterator[str]:
            self.opened.append(name)
            if name not in self.keys:
                raise FileNotFoundError(name)
            yield name

        def open_existing(
            hive: object, name: str, reserved: int, access: int
        ) -> AbstractContextManager[str]:
            if name not in self.keys:
                raise FileNotFoundError(name)
            return open_key(hive, name, reserved, access)

        def query(key: str, name: str) -> tuple[str, int]:
            if name not in self.keys[key]:
                raise FileNotFoundError(name)
            return self.keys[key][name], 1

        def set_value(key: str, name: str, _reserved: int, _kind: int, value: str) -> None:
            if self.fail_on_write:
                raise PermissionError("access is denied")
            self.writes.append((name, value))
            self.keys[key][name] = value

        def delete(key: str, name: str) -> None:
            self.writes.append((name, None))
            del self.keys[key][name]

        def create(*_arguments: object) -> None:
            raise AssertionError("a registry key must never be created")

        return SimpleNamespace(
            HKEY_CURRENT_USER=object(),
            KEY_READ=1,
            KEY_SET_VALUE=2,
            REG_EXPAND_SZ=2,
            REG_SZ=1,
            OpenKey=open_existing,
            CreateKeyEx=create,
            QueryValueEx=query,
            SetValueEx=set_value,
            DeleteValue=delete,
        )
