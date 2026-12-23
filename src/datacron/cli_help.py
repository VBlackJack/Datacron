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
"""What the help of the command line shares: option sentences, groups and layout.

``cli.py`` mounts ``cli_library.py`` under ``datacron library``, so both are
rendered by the same ``--help``. The vault sentence was written out in each of
them, byte for byte, which meant one half of a single command's help could
drift away from the other. Neither module can import the other without a
cycle, so the shared text lives here.

The layout lives here too: the commands are listed in groups with one plain line
each, and a narrow window gets the help without tables, which cut option names.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final

import typer
from rich.console import Console
from typer import rich_utils
from typer.core import TyperCommand, TyperGroup
from typer.main import get_command_name

from datacron.cli_locale import ct as t

VAULT_ROOT_HELP: Final[str] = t("cli.help.vault_root")
MEMORY_VAULT_HELP: Final[str] = t("cli.help.memory_vault")

# Below this width the tables of the rich help cut option names, which then cannot be typed.
_TABLE_COLUMNS: Final[int] = 100

# The groups of the root help, in the order shown. A command listed nowhere goes last.
_LAST_GROUP: Final[str] = "advanced"
COMMAND_GROUPS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("start", ("setup", "companion", "status", "doctor")),
    ("backup", ("backup", "export", "import")),
    ("index", ("index", "reindex")),
    ("memory", ("compact-memory", "migrate-memory", "graph-health", "reorganize", "library")),
    ("assistants", ("mcp", "protocol", "unregister")),
    (_LAST_GROUP, ()),
)


@contextmanager
def _without_tables_when_narrow(command: TyperCommand | TyperGroup) -> Iterator[None]:
    """Print the plain help, which never cuts a name, while the window is narrow.

    Read at each call: ``COLUMNS`` or a resized window counts at once.
    """
    mode = command.rich_markup_mode
    if (rich_utils.MAX_WIDTH or Console().width) < _TABLE_COLUMNS:
        command.rich_markup_mode = None
    try:
        yield
    finally:
        command.rich_markup_mode = mode


class _ReadableCommand(TyperCommand):
    def format_help(self, ctx: Any, formatter: Any) -> None:
        with _without_tables_when_narrow(self):
            super().format_help(ctx, formatter)


class _ReadableGroup(TyperGroup):
    def format_help(self, ctx: Any, formatter: Any) -> None:
        with _without_tables_when_narrow(self):
            super().format_help(ctx, formatter)


class _RootGroup(_ReadableGroup):
    def list_commands(self, ctx: Any) -> list[str]:
        """List the commands group by group; the tables follow the same order."""
        order = [name for _group, names in COMMAND_GROUPS for name in names]
        return sorted(
            super().list_commands(ctx),
            key=lambda name: order.index(name) if name in order else len(order),
        )


def _group_of(name: str) -> str:
    return next((group for group, names in COMMAND_GROUPS if name in names), _LAST_GROUP)


def _read_well(app: typer.Typer) -> None:
    for command in app.registered_commands:
        command.cls = _ReadableCommand
    for group in app.registered_groups:
        group.cls = _ReadableGroup
        if group.typer_instance is not None:
            _read_well(group.typer_instance)


def apply_help_layout(app: typer.Typer) -> None:
    """Group the root commands, give each one plain line, and keep narrow help whole.

    Call it once, after every command is registered.
    """
    _read_well(app)
    app.info.cls = _RootGroup
    entries: list[tuple[str, Any]] = [
        (entry.name or get_command_name(entry.callback.__name__), entry)
        for entry in app.registered_commands
        if entry.callback is not None
    ]
    entries += [(entry.name, entry) for entry in app.registered_groups if entry.name]
    for name, entry in entries:
        if entry.hidden is True:
            continue
        entry.rich_help_panel = t(f"cli.command_group.{_group_of(name)}")
        entry.short_help = t(f"cli.command_line.{name}")
