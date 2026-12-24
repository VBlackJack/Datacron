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
"""The whole output and the exit code of ``backup configure``, case by case.

Both streams are compared as a whole, so that moving the logic of a choice out of the
command cannot add, drop, reorder or reword a line. The expected lines are built from
the catalog, which keeps them the same on every system.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import Result

from datacron import cli_backup
from datacron.backup.layout import (
    VaultSources,
    iter_history,
    iter_left_out,
    iter_taken_files,
    measure_files,
)
from datacron.backup.rotation import DAILY_KEPT, LOCAL_KEPT, WEEKLY_KEPT
from datacron.backup.settings import backup_config_path, local_backups_dir, read_profiles
from datacron.backup_health import remove_command
from datacron.cli_support import command_lines
from datacron.core.config import reset_settings_cache
from datacron.core.policy import ENV_POLICY_FILE
from datacron.i18n import t
from datacron.setup_wizard import default_write_paths

from .backup_vaults import Vaults, make_vaults
from .test_backup_commands import (
    _account,
    _configure,
    _flags,
    _invoke,
    _private_backup_settings,
    vaults,
)

__all__ = ["_private_backup_settings", "vaults"]

_FAILURE = 1
_USAGE = 2
_CONFIGURE = ("datacron", "backup", "configure")


@pytest.fixture(autouse=True)
def _no_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    # Only Windows asks its scheduler: elsewhere the state is unknown, on every runner.
    monkeypatch.setattr(cli_backup, "_platform", lambda: "linux")


def _expect(result: Result, out: Sequence[str], err: Sequence[str] = ()) -> None:
    assert result.stdout == "".join(f"{line}\n" for line in out)
    assert result.stderr == "".join(f"{line}\n" for line in err)


def _options(made: Vaults) -> list[tuple[str, Path | str]]:
    options: list[tuple[str, Path | str]] = [("--vault", made.vault.resolve())]
    if made.memory is not None:
        options.append(("--memory-vault", made.memory.resolve()))
    return options


def _size(sources: VaultSources, *, history: bool = True) -> str:
    count, total = measure_files(iter_taken_files(sources, lambda *_problem: None))
    if history:
        for _role, _relative, blob in iter_history(sources):
            count += 1
            total += blob.stat().st_size
    return t("cli.backup.run_size", count=count, size=cli_backup._size(total))


def _takes(made: Vaults, *, history: bool = True, local_copies: bool = False) -> list[str]:
    kept = DAILY_KEPT + WEEKLY_KEPT
    lines = [
        _size(made.sources(), history=history),
        t("cli.backup.archives_kept", count=kept, days=DAILY_KEPT, weeks=WEEKLY_KEPT),
    ]
    if local_copies:
        lines.append(t("cli.backup.local_copies_kept", count=LOCAL_KEPT))
    return lines


def _ordinary(folder: Path) -> str:
    return t("cli.backup.treated_as_ordinary", path=folder)


def _same_volume(folder: Path) -> str:
    return t("backup.notice.same_volume", path=str(folder))


def _done(folder: Path) -> str:
    return t("cli.backup.configured", path=folder)


def _next() -> list[str]:
    return [t("cli.backup.configure_next"), t("cli.backup.daily_unknown")]


def _cleartext(made: Vaults, folder: Path, *, secrets: int = 0) -> list[str]:
    lines = [
        t("cli.backup.cleartext", path=folder),
        t("cli.backup.secret_count", count=secrets),
    ]
    if secrets:
        lines.append(t("cli.backup.secret_where"))
        for folder_searched in (made.vault.resolve(), made.base.resolve()):
            lines += command_lines(("datacron", "scan-secrets"), [("--vault", folder_searched)])
    return lines


def _light(made: Vaults) -> str:
    (key,) = read_profiles()[0]
    return t("cli.backup.light_destination", path=local_backups_dir(key))


def _secret(made: Vaults) -> None:
    # Assembled at run time so the repository holds no token-shaped literal.
    made.write("_memory/key.md", "# Key\n\n" + "AKIA" + "Q7WXZ4RTBN2KMPLD" + "\n")


def _policy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *roots: Path) -> None:
    policy = tmp_path / "policy.yaml"
    listed = ", ".join(f"'{root}'" for root in roots)
    policy.write_text(f"policy_version: 1\nallowed_write_roots: [{listed}]\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()


# A first choice


def test_a_first_choice_of_a_named_folder(vaults: Vaults, tmp_path: Path) -> None:
    folder = (tmp_path / "dest").resolve()

    result = _configure(vaults, folder)

    _expect(result, [*_takes(vaults), _ordinary(folder), _done(folder), *_next()],
            [_same_volume(folder)])  # fmt: skip


def test_a_first_choice_typed_at_the_prompt(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = (tmp_path / "dest").resolve()
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    result = _invoke("backup", "configure", *_flags(vaults), keys=f"relative\n{folder}\ny\n")

    asked = t("cli.backup.destination_prompt")
    _expect(
        result,
        [
            f"{asked}: relative",
            t("cli.backup.destination_not_listed", answer="relative"),
            f"{asked}: {folder}",
            *_takes(vaults),
            _ordinary(folder),
            f"{t('cli.backup.confirm_prompt', path=folder)} [Y/n]: y",
            _done(folder),
            *_next(),
        ],
        [_same_volume(folder)],
    )


@pytest.mark.parametrize("answer", ["y", "n"])
def test_a_first_choice_of_a_proposal(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    folder = _account(tmp_path, monkeypatch, "OneDrive", "cloud") / "Datacron Backups"
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    result = _invoke(
        "backup",
        "configure",
        *_flags(vaults),
        keys=f"1\n{answer}\ny\n",
        expect=0 if answer == "y" else _FAILURE,
    )

    before = [
        t("cli.backup.suggestions_title"),
        f"  1. {t('cli.backup.suggestion.onedrive')}: {folder}",
        f"{t('cli.backup.destination_prompt')}: 1",
        *_takes(vaults, local_copies=True),
        f"{t('cli.backup.cleartext_prompt')} [y/N]: {answer}",
    ]
    asked = _cleartext(vaults, folder)
    if answer == "n":
        _expect(result, before, [*asked, t("backup.error.cancelled")])
        return
    _expect(
        result,
        [
            *before,
            f"{t('cli.backup.confirm_prompt', path=folder)} [Y/n]: y",
            _done(folder),
            _light(vaults),
            *_next(),
        ],
        [*asked, _same_volume(folder)],
    )


def test_a_question_left_unanswered_is_a_cancel(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    result = _invoke("backup", "configure", *_flags(vaults), keys="", expect=_FAILURE)

    # The prompt is left open on stdout, and the line that ends it goes to the error stream.
    assert result.stdout == f"{t('cli.backup.destination_prompt')}: "
    assert result.stderr == f"\n{t('backup.error.cancelled')}\n"


def test_without_a_terminal_and_no_folder_the_command_is_given(vaults: Vaults) -> None:
    result = _invoke("backup", "configure", *_flags(vaults), expect=_USAGE)

    words = (*_CONFIGURE, "--destination", f'"{t("cli.backup.folder_placeholder")}"')
    command = "\n  ".join(line.strip() for line in command_lines(words, _options(vaults)))
    listed = f"  {t('cli.backup.no_suggestion')}"
    _expect(
        result,
        [],
        [t("cli.backup.destination_required", suggestions=listed, command=command)],
    )


# A folder already chosen


def test_the_kept_folder_and_options_are_named(vaults: Vaults, tmp_path: Path) -> None:
    folder = (tmp_path / "dest").resolve()
    _configure(vaults, folder, "--interval-hours", "48", "--with-history")

    result = _invoke("backup", "configure", *_flags(vaults))

    _expect(
        result,
        [
            t("cli.backup.destination_kept", path=folder),
            *_takes(vaults),
            _ordinary(folder),
            _done(folder),
            t("cli.backup.kept_options", options="--with-history --interval-hours 48"),
            *_next(),
        ],
        [_same_volume(folder)],
    )


def test_an_empty_answer_keeps_the_offered_folder(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = (tmp_path / "dest").resolve()
    _configure(vaults, folder)
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    result = _invoke("backup", "configure", *_flags(vaults), keys="\n")

    _expect(
        result,
        [
            f"{t('cli.backup.destination_prompt_keep', path=str(folder))}: ",
            t("cli.backup.destination_kept", path=folder),
            *_takes(vaults),
            _ordinary(folder),
            _done(folder),
            *_next(),
        ],
        [_same_volume(folder)],
    )


def test_a_new_folder_names_the_archives_left_behind(vaults: Vaults, tmp_path: Path) -> None:
    first, second = (tmp_path / "first").resolve(), (tmp_path / "second").resolve()
    _configure(vaults, first)
    _invoke("backup", "run")
    (profile,) = read_profiles()[0].values()
    (record,) = profile.archives

    result = _configure(vaults, second)

    _expect(
        result,
        [
            *_takes(vaults),
            _ordinary(second),
            _done(second),
            t("cli.backup.old_archives_kept"),
            f"  {record.path}",
            *_next(),
        ],
        [_same_volume(second)],
    )


# A synced folder


def test_a_synced_folder_without_the_flag_saves_nothing(vaults: Vaults, tmp_path: Path) -> None:
    folder = (tmp_path / "dest").resolve()
    _secret(vaults)

    result = _configure(vaults, folder, "--synced", expect=_FAILURE)

    added = command_lines(["--acknowledge-cleartext"], _options(vaults))
    _expect(
        result,
        _takes(vaults, local_copies=True),
        [
            *_cleartext(vaults, folder, secrets=1),
            t("cli.backup.nothing_saved"),
            t("cli.command.add_this"),
            *added,
        ],
    )
    assert not read_profiles()[0]
    assert not folder.exists()


@pytest.mark.parametrize("history", [False, True])
def test_a_synced_folder_with_the_flag_and_then_again(
    vaults: Vaults, tmp_path: Path, history: bool
) -> None:
    folder = (tmp_path / "dest").resolve()
    extra = ["--with-history"] if history else []

    first = _configure(vaults, folder, "--synced", "--acknowledge-cleartext", *extra)

    takes = _takes(vaults, local_copies=not history)
    light = [] if history else [_light(vaults)]
    _expect(
        first,
        [*takes, _done(folder), *light, *_next()],
        [*_cleartext(vaults, folder), _same_volume(folder)],
    )

    again = _configure(vaults, folder)

    kept = "--synced --with-history" if history else "--synced"
    _expect(
        again,
        [*takes, _done(folder), t("cli.backup.kept_options", options=kept), *light, *_next()],
        [_same_volume(folder)],
    )


def test_a_synced_folder_where_no_local_copy_is_allowed(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = (tmp_path / "dest").resolve()
    _policy(monkeypatch, tmp_path, vaults.vault.parent, folder)

    result = _configure(vaults, folder, "--synced", "--acknowledge-cleartext")

    (key,) = read_profiles()[0]
    refused = t("backup.notice.local_copy_refused", path=str(local_backups_dir(key)))
    _expect(
        result,
        [*_takes(vaults, history=False), _done(folder), *_next()],
        [*_cleartext(vaults, folder), refused, _same_volume(folder)],
    )


# Refusals


def test_a_folder_inside_a_vault_is_refused(vaults: Vaults) -> None:
    folder = (vaults.base / "inside").resolve()

    result = _configure(vaults, folder, expect=_FAILURE)

    said = t("backup.error.inside_vault", path=str(folder), vault=str(vaults.base.resolve()))
    _expect(result, [], [said])


def test_a_file_is_refused(vaults: Vaults, tmp_path: Path) -> None:
    folder = (tmp_path / "file").resolve()
    folder.write_text("here", encoding="utf-8")

    result = _configure(vaults, folder, expect=_FAILURE)

    _expect(result, [], [t("backup.error.destination_unavailable", path=str(folder))])


def test_a_folder_the_policy_refuses(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = (tmp_path / "elsewhere").resolve()
    _policy(monkeypatch, tmp_path, vaults.vault.parent)

    result = _configure(vaults, folder, expect=_FAILURE)

    assert not result.stdout
    assert str(folder) in result.stderr
    assert "allowed_write_roots" in result.stderr


def test_too_long_an_interval_is_refused(vaults: Vaults, tmp_path: Path) -> None:
    result = _configure(vaults, tmp_path / "dest", "--interval-hours", "8761", expect=_FAILURE)

    _expect(result, [], [t("backup.error.interval_too_long", maximum=8760)])


# Unreadable settings


def test_unreadable_settings_are_set_aside_and_said(vaults: Vaults, tmp_path: Path) -> None:
    folder = (tmp_path / "dest").resolve()
    settings = backup_config_path()
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("{ damaged", encoding="utf-8")

    result = _configure(vaults, folder)

    (aside,) = settings.parent.glob(f"{settings.name}.unreadable-*")
    _expect(
        result,
        [*_takes(vaults), _ordinary(folder), _done(folder), *_next()],
        [
            t("backup.notice.settings_unreadable"),
            _same_volume(folder),
            t("backup.notice.settings_set_aside", path=str(aside)),
        ],
    )


# Another backup of the same documents vault


def _other_memory(tmp_path: Path) -> Path:
    return make_vaults(tmp_path / "other", dual=True).base.resolve()


def _with_memory(made: Vaults, memory: Path) -> Vaults:
    """Return ``made`` as the command sees it once ``memory`` is its memory vault."""
    update = {
        "memory_root": memory,
        "read_paths": [made.vault, memory],
        "write_paths": default_write_paths(made.vault, memory),
    }
    return Vaults(made.vault, memory, made.settings.model_copy(update=update))


def test_a_replaced_backup_is_said(tmp_path: Path) -> None:
    made = make_vaults(tmp_path / "single")
    made.write("_memory/alpha.md", "# Alpha\n")
    folder = (tmp_path / "dest").resolve()
    _invoke("backup", "configure", "--destination", folder, "--vault", made.vault)
    _invoke("backup", "run")
    (former,) = read_profiles()[0].values()
    (record,) = former.archives
    memory = _other_memory(tmp_path)
    client = made.vault / ".mcp.json"
    env = {"DATACRON_VAULT_ROOT": str(made.vault), "DATACRON_MEMORY_ROOT": str(memory)}
    client.write_text(
        json.dumps({"mcpServers": {"datacron": {"command": "datacron-mcp", "env": env}}}),
        encoding="utf-8",
    )

    result = _invoke("backup", "configure", "--vault", made.vault, "--memory-vault", memory)

    split = _with_memory(made, memory)
    left, total = measure_files(iter_left_out(split.sources()))
    _expect(
        result,
        [
            t("cli.backup.destination_kept", path=folder),
            *_takes(split),
            _ordinary(folder),
            _done(folder),
            t("cli.backup.replaced", vault=former.vault_root),
            f"  {record.path}",
            *_next(),
        ],
        [
            t("cli.backup.documents_not_taken", count=left, size=cli_backup._size(total)),
            *command_lines((*_CONFIGURE, "--include-docs"), _options(split)),
            _same_volume(folder),
        ],
    )


def test_another_backup_that_is_kept_is_named(vaults: Vaults, tmp_path: Path) -> None:
    folder = (tmp_path / "dest").resolve()
    _configure(vaults, folder)
    (former,) = read_profiles()[0].values()
    memory = _other_memory(tmp_path)

    result = _invoke(
        "backup", "configure", "--destination", folder,
        "--vault", vaults.vault, "--memory-vault", memory,
    )  # fmt: skip

    other = _with_memory(vaults, memory)
    command = remove_command(former)
    _expect(
        result,
        [
            *_takes(other),
            _ordinary(folder),
            _done(folder),
            t("cli.backup.other_kept", vault=former.memory_root, command=command),
            *_next(),
        ],
        [_same_volume(folder)],
    )


# The other files of the vault


def test_the_other_files_are_offered_and_not_taken_unasked(vaults: Vaults, tmp_path: Path) -> None:
    folder = (tmp_path / "dest").resolve()
    (vaults.vault / "report.txt").write_text("figures", encoding="utf-8")

    result = _configure(vaults, folder)

    left = t("cli.backup.documents_not_taken", count=1, size=cli_backup._size(7))
    include = command_lines((*_CONFIGURE, "--include-docs"), _options(vaults))
    _expect(
        result,
        [*_takes(vaults), _ordinary(folder), _done(folder), *_next()],
        [left, *include, _same_volume(folder)],
    )


def test_the_other_files_accepted_at_the_prompt(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = (tmp_path / "dest").resolve()
    (vaults.vault / "report.txt").write_text("figures", encoding="utf-8")
    monkeypatch.setattr(cli_backup, "_interactive", lambda: True)

    result = _invoke("backup", "configure", "--destination", folder, *_flags(vaults), keys="y\n")

    question = t("cli.backup.documents_question", count=1, size=cli_backup._size(7))
    everything = _size(replace(vaults.sources(), include_documents=True))
    kept = _takes(vaults)[1]
    _expect(
        result,
        [f"{question} [Y/n]: y", everything, kept, _ordinary(folder), _done(folder), *_next()],
        [_same_volume(folder)],
    )
