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

import inspect
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final

import typer
from rich.console import Console
from typer.core import TyperCommand, TyperGroup
from typer.main import get_command_name

from datacron import cli_pipe
from datacron.cli_locale import ct as t

VAULT_ROOT_HELP: Final[str] = t("cli.help.vault_root")
MEMORY_VAULT_HELP: Final[str] = t("cli.help.memory_vault")

# Below this width the tables of the rich help cut option names, which then cannot be typed.
_TABLE_COLUMNS: Final[int] = 100
# The variable typer takes its help width from. Importing typer's rich module to ask
# it would load rich.markdown at every start, the server's included.
_ENV_HELP_WIDTH: Final[str] = "TERMINAL_WIDTH"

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


def _is_narrow() -> bool:
    # Read at each call: ``COLUMNS`` or a resized window counts at once.
    width = os.getenv(_ENV_HELP_WIDTH)
    return ((int(width) if width else 0) or Console().width) < _TABLE_COLUMNS


@contextmanager
def _without_tables_when_narrow(command: TyperCommand | TyperGroup) -> Iterator[None]:
    """Print the plain help, which never cuts a name, while the window is narrow."""
    mode = command.rich_markup_mode
    if _is_narrow():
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
    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        # Called alone, the help is handed to an error that typer expects rich to
        # have printed already: the plain help would be lost, so print it here.
        if not args and self.no_args_is_help and not ctx.resilient_parsing and _is_narrow():
            typer.echo(ctx.get_help(), color=ctx.color)
            ctx.exit(2)
        return super().parse_args(ctx, args)

    def format_help(self, ctx: Any, formatter: Any) -> None:
        with _without_tables_when_narrow(self):
            super().format_help(ctx, formatter)


# Where the root group leaves the words that follow the command it runs.
REMAINING_WORDS: Final[str] = "datacron.remaining_words"


# The server owns its standard output, which carries the protocol and not text.
_SERVER_WORDS: Final[list[str]] = ["mcp", "serve"]


class _RootGroup(_ReadableGroup):
    def main(self, args: Any = None, *positional: Any, **extra: Any) -> Any:
        """Run every command, help included, behind the one guard for a closed pipe."""
        words = sys.argv[1:] if args is None else list(args)
        if words[: len(_SERVER_WORDS)] == _SERVER_WORDS:
            return super().main(args, *positional, **extra)
        with cli_pipe.ending_quietly():
            return super().main(args, *positional, **extra)

    def resolve_command(self, ctx: Any, args: list[str]) -> Any:
        """Keep the words after the command: the root callback runs before they are read."""
        name, command, rest = super().resolve_command(ctx, args)
        ctx.meta[REMAINING_WORDS] = list(rest)
        return name, command, rest

    def list_commands(self, ctx: Any) -> list[str]:
        """List the commands group by group; the tables follow the same order."""
        order = [name for _group, names in COMMAND_GROUPS for name in names]
        return sorted(
            super().list_commands(ctx),
            key=lambda name: order.index(name) if name in order else len(order),
        )


def _group_of(name: str) -> str:
    return next((group for group, names in COMMAND_GROUPS if name in names), _LAST_GROUP)


def _first_paragraph(*texts: object) -> str | None:
    """Return the first paragraph of the first text given, on one line."""
    for text in texts:
        if isinstance(text, str) and text.strip():
            return " ".join(inspect.cleandoc(text).split("\n\n")[0].split())
    return None


def _read_well(app: typer.Typer) -> None:
    # A list of commands cuts a description with "..." unless it is given as the short one.
    for command in app.registered_commands:
        command.cls = _ReadableCommand
        if command.short_help is None:
            command.short_help = _first_paragraph(command.help, inspect.getdoc(command.callback))
    for group in app.registered_groups:
        group.cls = _ReadableGroup
        if group.typer_instance is not None:
            if not isinstance(group.short_help, str):
                described = _first_paragraph(group.help, group.typer_instance.info.help)
                if described is not None:
                    group.short_help = described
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
