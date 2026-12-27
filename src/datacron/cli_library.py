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
"""The ``datacron library`` commands: offline navigation and sourced consolidation reviews."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Final

import typer

from datacron.cli_help import MEMORY_VAULT_HELP, VAULT_ROOT_HELP
from datacron.cli_locale import ct as t
from datacron.core.config import Settings
from datacron.core.frontmatter import FrontmatterError
from datacron.organization.library import audit_library, read_library
from datacron.organization.library_models import EditorialRecipe, LibraryOptions
from datacron.organization.library_workbench import check_library, prepare_library, propose_split

_EXIT_INPUT_ERROR: Final[int] = 2
_OPTIONS_HELP: Final[str] = t("cli.library.options_help")
_OUTPUT_HELP: Final[str] = t("cli.library.output_help")
_RECIPE_HELP: Final[str] = t("cli.library.recipe_help")
_SOURCE_HELP: Final[str] = t("cli.library.source_help")

app = typer.Typer(help=t("cli.library.app_help"))
VaultArgument = Annotated[
    Path | None, typer.Option("--vault", exists=True, file_okay=False, help=VAULT_ROOT_HELP)
]
MemoryVaultArgument = Annotated[
    Path | None,
    typer.Option("--memory-vault", exists=True, file_okay=False, help=MEMORY_VAULT_HELP),
]
OptionsArgument = Annotated[
    Path, typer.Option("--options", exists=True, dir_okay=False, help=_OPTIONS_HELP)
]
OutputArgument = Annotated[Path, typer.Option("--output", help=_OUTPUT_HELP)]
RecipeArgument = Annotated[
    Path | None, typer.Option("--recipe", exists=True, dir_okay=False, help=_RECIPE_HELP)
]
SourceArgument = Annotated[str, typer.Option("--source", help=_SOURCE_HELP)]


def _options(path: Path) -> LibraryOptions:
    return LibraryOptions.model_validate_json(path.read_text(encoding="utf-8"))


def _failure_message(exc: Exception) -> str:
    if isinstance(exc, KeyError):
        return t("cli.library.missing_required_note_field", field=exc.args[0])
    return str(exc)


def _vault_root(
    vault: Path | None,
    memory_vault: Path | None = None,
) -> tuple[Path, Settings]:
    """Resolve the vault the way every other command does: flag, environment, then cwd.

    The settings are bound to that vault like every other vault command binds them,
    so an explicit vault needs no separate read or write path configuration.
    """
    # The root CLI module mounts this sub-application, so the shared helpers are
    # imported when a command runs, not when the module loads.
    from datacron.cli import _bind_cli_vault, _load_vault_yaml_or_exit  # noqa: PLC0415

    vault_root, settings = _bind_cli_vault(vault, memory_vault, error_exit_code=_EXIT_INPUT_ERROR)
    # A VAULT.yaml that does not load is named here, apart from the options and recipe.
    _load_vault_yaml_or_exit(vault_root, settings=settings)
    return vault_root, settings


@app.command(help=t("cli.library.audit_help"))
def audit(
    options: OptionsArgument,
    vault: VaultArgument = None,
    memory_vault: MemoryVaultArgument = None,
) -> None:
    """Print a scoped readability report as JSON without changing the vault.

    Exit code 0 means success; 2 means the vault, the options, the recipe or the bundle
    could not be read or is invalid.
    """
    try:
        vault_root, settings = _vault_root(vault, memory_vault)
        config = _options(options)
        notes = asyncio.run(read_library(vault_root, config, settings=settings))
        typer.echo(audit_library(notes, config).model_dump_json(indent=2))
    except (OSError, ValueError, FrontmatterError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(_EXIT_INPUT_ERROR) from exc


@app.command(help=t("cli.library.prepare_help"))
def prepare(
    options: OptionsArgument,
    output: OutputArgument,
    vault: VaultArgument = None,
    memory_vault: MemoryVaultArgument = None,
    recipe: RecipeArgument = None,
) -> None:
    """Create an external preview, source snapshot, diff and exact apply manifest.

    Exit code 0 means success; 2 means the vault, the options, the recipe or the bundle
    could not be read or is invalid.
    """
    try:
        vault_root, settings = _vault_root(vault, memory_vault)
        editorial = (
            EditorialRecipe.model_validate_json(recipe.read_text(encoding="utf-8"))
            if recipe
            else None
        )
        result = asyncio.run(
            prepare_library(vault_root, output, _options(options), settings, editorial)
        )
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, FrontmatterError) as exc:
        typer.echo(_failure_message(exc), err=True)
        raise typer.Exit(_EXIT_INPUT_ERROR) from exc


@app.command(help=t("cli.library.check_help"))
def check(
    output: OutputArgument,
    vault: VaultArgument = None,
    memory_vault: MemoryVaultArgument = None,
) -> None:
    """Recheck source freshness, preview integrity and exact manifest admission.

    Exit code 0 means success; 2 means the vault, the options, the recipe or the bundle
    could not be read or is invalid.
    """
    try:
        vault_root, settings = _vault_root(vault, memory_vault)
        result = asyncio.run(check_library(vault_root, output, settings))
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, FrontmatterError) as exc:
        typer.echo(_failure_message(exc), err=True)
        raise typer.Exit(_EXIT_INPUT_ERROR) from exc


@app.command(help=t("cli.library.split_help"))
def split(
    options: OptionsArgument,
    source: SourceArgument,
    vault: VaultArgument = None,
    memory_vault: MemoryVaultArgument = None,
) -> None:
    """Print an exact H2 split recipe; retain original notes and anchors.

    Exit code 0 means success; 2 means the vault, the options, the recipe or the bundle
    could not be read or is invalid.
    """
    try:
        vault_root, settings = _vault_root(vault, memory_vault)
        config = _options(options)
        notes = asyncio.run(read_library(vault_root, config, settings=settings))
        note = next((n for n in notes if n.rel_path == source), None)
        if note is None:
            raise ValueError(t("cli.library.source_not_admitted"))
        typer.echo(propose_split(note, config).model_dump_json(indent=2))
    except (OSError, ValueError, FrontmatterError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(_EXIT_INPUT_ERROR) from exc
