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
"""What setup, status, doctor, unregister and the installer contract answer."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from datacron import cli, cli_backup, cli_support, doctor, installer_state, setup_wizard
from datacron.backup.status import BackupStatus
from datacron.backup_health import BackupHealth
from datacron.cli import app
from datacron.config_contract import read_companion_profile
from datacron.core.logger import configure_logging
from datacron.i18n import t
from datacron.installers.claude_desktop import MCPServerInvocation, config_path_for_platform

from .fake_registry import FakeRegistry

_SOURCE = Path(__file__).resolve().parents[2] / "src"
_WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="cmd and PowerShell are Windows")


@pytest.fixture(autouse=True)
def _only_the_private_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Detect clients from the isolated profile alone, never from programs on PATH."""
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command="datacron-mcp", args=()),
    )


def _invoke(*arguments: object, expect: int = 0, keys: str | None = None) -> Result:
    result = CliRunner().invoke(app, [str(argument) for argument in arguments], input=keys)
    assert result.exit_code == expect, f"{result.output}\n{result.exception!r}"
    return result


def _cursor_config() -> Path:
    return Path.home() / ".cursor" / "mcp.json"


def _register(
    vault: Path | None = None,
    *,
    memory: Path | None = None,
    write: bool = False,
    name: str = "cursor",
) -> Path:
    """Write a Datacron entry for ``name`` in the isolated profile."""
    folder = {"cursor": ".cursor", "gemini": ".gemini"}[name]
    file_name = {"cursor": "mcp.json", "gemini": "settings.json"}[name]
    config = Path.home() / folder / file_name
    config.parent.mkdir(parents=True, exist_ok=True)
    env: dict[str, str] = {}
    if vault is not None:
        env["DATACRON_VAULT_ROOT"] = str(vault)
    if memory is not None:
        env["DATACRON_MEMORY_ROOT"] = str(memory)
    if write:
        env["DATACRON_WRITE_PATHS"] = str((vault or Path.home()) / "_drafts")
    config.write_text(
        json.dumps({"mcpServers": {"datacron": {"command": "datacron", "env": env}}}),
        encoding="utf-8",
    )
    return config


def _folder(root: Path, name: str) -> Path:
    folder = root / name
    folder.mkdir()
    return folder


# A folder that does not exist


def test_a_declined_new_folder_is_not_created(tmp_path: Path) -> None:
    vault = tmp_path / "typo"

    result = _invoke("setup", "--vault", vault, "--client", "none", keys="n\n", expect=1)

    assert t("cli.setup.create_vault_prompt", path=vault.resolve()) in result.output
    assert t("cli.setup.stopped") in result.output
    assert not vault.exists()


def test_an_unattended_setup_says_which_folder_it_created(tmp_path: Path) -> None:
    vault = tmp_path / "new"

    result = _invoke("setup", "--vault", vault, "--client", "none", "--yes")

    assert t("cli.setup.created_vault", path=vault.resolve()) in result.output
    # Already said: no second sentence about the empty folder.
    assert t("cli.setup.no_note_found", path=vault.resolve()) not in result.output


def test_a_first_setup_that_finds_no_note_says_so(tmp_path: Path) -> None:
    """The installer creates the folder itself, then calls setup."""
    vault = _folder(tmp_path, "made-by-the-installer")
    sentence = t("cli.setup.no_note_found", path=vault.resolve())

    assert sentence not in _invoke("setup", "--vault", vault, "--yes", "--no-index").output
    shutil.rmtree(vault / ".datacron")

    assert sentence in _invoke("setup", "--vault", vault, "--yes").output
    assert sentence not in _invoke("setup", "--vault", vault, "--yes").output


def test_a_vanished_memory_folder_is_never_recreated_unasked(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "notes")
    memory = tmp_path / "unplugged"
    _register(vault.resolve(), memory=memory.resolve())

    declined = _invoke(
        "setup", "--vault", vault, "--client", "cursor", "--no-index",
        keys="\n" * 20, expect=1,
    )  # fmt: skip
    assert t("cli.setup.create_memory_prompt", path=memory.resolve()) in declined.output
    assert not memory.exists()

    unattended = _invoke("setup", "--vault", vault, "--client", "cursor", "--yes", "--no-index")
    assert t("cli.setup.created_memory", path=memory.resolve()) in unattended.output


def test_companion_refuses_a_missing_vault_but_not_a_missing_preset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "gone"
    served: list[bool] = []

    class _Server:
        def serve_forever(self) -> None:
            served.append(True)

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(
        "datacron.companion.create_companion_server", lambda **_kwargs: (_Server(), "url", "token")
    )

    refused = _invoke("companion", "--vault", missing, "--no-browser", expect=2)
    assert t("cli.error.vault_not_found", path=missing.resolve()) in refused.stderr
    assert not served

    _invoke("companion", "--preset-vault", missing, "--no-browser")
    assert served == [True]


def test_companion_says_the_memory_vault_it_drops_and_speaks_the_panel_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")

    class _Server:
        def serve_forever(self) -> None:
            pass

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(
        "datacron.companion.create_companion_server", lambda **_kwargs: (_Server(), "url", "token")
    )
    titles: list[str] = []
    monkeypatch.setattr(cli, "_set_console_title", titles.append)
    _invoke("companion", "--vault", vault, "--memory-vault", memory, "--no-browser")

    result = _invoke("companion", "--vault", vault, "--no-browser")

    assert t("cli.companion.memory_dropped", path=str(memory.resolve())) in result.stderr
    locale = read_companion_profile().profile.ui_language
    assert t("cli.companion.keep_open", locale=locale) in result.stdout
    assert titles[-1] == "Datacron Companion"


# status


def test_status_says_a_missing_folder_is_missing(tmp_path: Path) -> None:
    missing = tmp_path / "nope"

    result = _invoke("status", "--vault", missing, expect=2)

    assert t("cli.status.vault_missing_hint") in result.stderr
    assert "datacron init" not in result.output
    assert not missing.exists()


def test_status_advises_nothing_when_the_memory_folder_is_missing(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "notes")

    result = _invoke("status", "--vault", vault, "--memory-vault", tmp_path / "unplugged")

    assert t("cli.status.memory_unreachable") in result.output
    assert "datacron init" not in result.output
    assert "datacron setup" not in result.output


def test_status_names_the_memory_folder_the_assistants_use(tmp_path: Path) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _register(vault.resolve(), memory=memory.resolve())

    result = _invoke("status", "--vault", vault)

    assert t("cli.status.assistant_memory", path=memory.resolve()) in result.output
    assert t("cli.status.memory_elsewhere") in result.output
    assert "datacron init" not in result.output


def test_status_does_not_say_nothing_to_do_when_that_memory_is_gone(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "notes")
    _register(vault.resolve(), memory=(tmp_path / "unplugged").resolve())

    result = _invoke("status", "--vault", vault)

    assert t("cli.status.memory_unreachable") in result.output
    assert t("cli.status.memory_elsewhere") not in result.output
    assert "datacron init" not in result.output


def test_status_prints_the_whole_command(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "my notes")

    result = _invoke("status", "--vault", vault)

    assert t("cli.status.not_initialized") in result.output
    assert f'    datacron init "{vault.resolve()}"' in result.output


@pytest.mark.parametrize(
    "name", ["100% sure", "a$b", "x!y", "back`tick", "\u201cperso\u201d", "\u201ebas"]
)
def test_a_folder_double_quotes_would_rewrite_is_given_for_powershell(name: str) -> None:
    lines = cli_support.command_lines(["datacron", "index"], [("--vault", name)], windows=True)

    assert lines == [t("cli.command.powershell_only"), f"    datacron index --vault '{name}'"]


def test_a_drive_root_keeps_its_closing_quote() -> None:
    lines = cli_support.command_lines(["datacron", "index"], [("--vault", "D:\\")], windows=True)

    assert lines == ['    datacron index --vault "D:\\\\"']


def test_a_name_that_cannot_be_shown_gets_no_command() -> None:
    assert cli_support.command_lines(["datacron"], [("--vault", "a\u200bb")]) == []


@_WINDOWS_ONLY
@pytest.mark.parametrize("shell", [["cmd", "/d", "/s", "/c"], ["powershell", "-NoProfile", "-c"]])
def test_a_printed_command_works_when_pasted(tmp_path: Path, shell: list[str]) -> None:
    folder = _folder(tmp_path, "Bob's notes & more (1)")
    printer = tmp_path / "printer.py"
    printer.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    (line,) = cli_support.command_lines(["datacron"], [("--vault", folder)])
    pasted = line.strip().replace("datacron", "python printer.py", 1)
    interpreter = str(Path(sys.executable).parent)
    command: str | list[str] = [*shell, pasted]
    if shell[0] == "cmd":
        command = f'cmd /d /s /c "{pasted}"'

    done = subprocess.run(
        command,
        cwd=tmp_path,
        env={**os.environ, "PATH": interpreter + os.pathsep + os.environ["PATH"]},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )

    assert json.loads(done.stdout) == ["--vault", str(folder)]


# No vault, unregister, search, doctor


def _added(*options: tuple[str, object]) -> str:
    """Return the line that says which vault options to add to the command."""
    return "    " + " ".join(f'{name} "{value}"' for name, value in options)


def test_a_known_vault_is_named_on_stderr_and_never_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _folder(tmp_path, "notes")
    _register(vault.resolve())
    monkeypatch.chdir(tmp_path)

    result = _invoke("doctor", expect=1)

    assert not result.stdout
    assert t("cli.error.no_vault_root") in result.stderr
    assert t("cli.error.known_vaults") in result.stderr
    assert _added(("--vault", vault.resolve())) in result.stderr
    assert not (vault / ".datacron").exists()


def test_without_any_known_vault_the_error_points_to_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    result = _invoke("index", expect=1)

    assert t("cli.error.no_vault_known") in result.stderr


def test_unregister_without_a_vault_gives_the_user_scope_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _register(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = _invoke("unregister", "--client", "cursor", "--yes", expect=1)

    assert "    datacron unregister --client cursor --scope user" in result.stderr
    assert t("cli.error.known_vaults") not in result.stderr
    assert "datacron" in config.read_text(encoding="utf-8")


def test_unregister_names_the_clients_and_enter_means_no(tmp_path: Path) -> None:
    config = _register(tmp_path)
    before = config.read_bytes()

    result = _invoke("unregister", "--scope", "user", keys="\n")

    assert str(config) in result.output
    assert t("cli.unregister.notes_untouched") in result.output
    assert t("cli.unregister.aborted") in result.output
    assert config.read_bytes() == before


def test_search_is_answered_without_looking_like_a_success() -> None:
    result = _invoke("search", "some", "words", "--limit", "3", expect=2)

    assert t("cli.search.answer") in result.stderr
    assert not result.stdout
    assert "\u2502 search " not in _invoke("--help").output


def test_doctor_does_not_call_an_unconfigured_backup_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_BACKUP_CONFIG", str(tmp_path / "machine" / "backup.json"))
    vault = _folder(tmp_path, "notes")
    _invoke("init", vault)

    text = _invoke("doctor", "--vault", vault).output
    data = json.loads(_invoke("doctor", "--vault", vault, "--json").stdout)

    assert f"  [{t('cli.doctor.status_todo')}] backup:" in text
    assert f'    datacron index --vault "{vault.resolve()}"' in text
    (backup,) = [check for check in data["checks"] if check["name"] == "backup"]
    assert backup["status"] == "ok"
    (index,) = [check for check in data["checks"] if check["name"] == "search_index"]
    assert str(vault) not in index["remediation"]


@pytest.mark.parametrize("language", ["en", "fr"])
def test_doctor_calls_the_backup_date_a_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setenv("DATACRON_LANG", language)
    day = "2026-01-02T00:00:00+00:00"
    status = BackupStatus(
        vault="v",
        last_success=day,
        last_complete=day,
        last_error=None,
        last_error_params={},
        last_error_at=None,
        late=False,
    )
    vault = _folder(tmp_path, "notes")
    word = "record" if language == "en" else "enregistr"

    for state in ("ok", "late", "incomplete"):
        health = BackupHealth(state=state, status=status, problems=1)
        monkeypatch.setattr(doctor, "read_backup_health", lambda *_a, health=health: health)

        output = _invoke("doctor", "--vault", vault).output

        (line,) = [row for row in output.splitlines() if "] backup:" in row]
        assert word in line or "registre" in line, line


# What doctor prints as a command


def _doctor_commands(output: str) -> list[str]:
    return [line.strip() for line in output.splitlines() if line.startswith("    datacron ")]


def test_doctor_prints_no_command_for_a_missing_vault(tmp_path: Path) -> None:
    result = _invoke("doctor", "--vault", tmp_path / "absent notes", expect=1)

    assert not _doctor_commands(result.output)


def test_doctor_prints_no_command_when_the_memory_vault_is_gone(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "notes")
    _register(vault.resolve(), memory=(tmp_path / "unplugged").resolve())

    result = _invoke("doctor", "--vault", vault)
    shell = _invoke("doctor", "--vault", vault, "--memory-vault", tmp_path / "gone")

    assert not _doctor_commands(result.output)
    assert not _doctor_commands(shell.output)


def test_doctor_prints_no_command_when_the_assistants_disagree(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "notes")
    _register(vault.resolve(), memory=_folder(tmp_path, "one").resolve())
    _register(vault.resolve(), memory=_folder(tmp_path, "two").resolve(), name="gemini")

    assert not _doctor_commands(_invoke("doctor", "--vault", vault).output)


def test_doctor_names_the_memory_vault_of_the_assistants(tmp_path: Path) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _register(vault.resolve(), memory=memory.resolve())

    commands = _doctor_commands(_invoke("doctor", "--vault", vault).output)

    options = f'--vault "{vault.resolve()}" --memory-vault "{memory.resolve()}"'
    assert f"datacron index {options}" in commands
    assert not [command for command in commands if command.startswith("datacron init")]


def _break_gemini() -> Path:
    """Leave a client file that cannot be read in the isolated profile."""
    config = Path.home() / ".gemini" / "settings.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("{broken", encoding="utf-8")
    return config


def _init_commands(output: str) -> list[str]:
    return [line for line in _doctor_commands(output) if line.startswith("datacron init")]


def test_doctor_and_status_print_no_init_when_a_client_file_is_unreadable(
    tmp_path: Path,
) -> None:
    # Bind the log handler to a stream that stays open: bound by the first run below, it
    # would write the warnings of the later runs to a closed one, and its thread dies.
    configure_logging()
    vault = _folder(tmp_path, "notes")
    command = f'datacron init "{vault.resolve()}"'
    assert command in _init_commands(_invoke("doctor", "--vault", vault).output)
    assert command in _doctor_commands(_invoke("status", "--vault", vault).output)
    config = _break_gemini()

    doctor_run = _invoke("doctor", "--vault", vault)
    status_run = _invoke("status", "--vault", vault)

    assert not _doctor_commands(doctor_run.output)
    assert "    datacron " not in status_run.output
    assert "`datacron init`" not in status_run.output
    assert t("cli.status.settings_unreadable", files=config) in status_run.output


def test_doctor_prints_no_init_when_the_shell_names_another_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _register(vault.resolve(), memory=memory.resolve())
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(_folder(tmp_path, "other")))

    assert not _init_commands(_invoke("doctor", "--vault", vault).output)


def test_doctor_reads_the_entries_when_the_report_borrowed_no_memory_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shell naming the notes as their own memory vault borrows nothing from the entries."""
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _register(vault.resolve(), memory=memory.resolve())
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(vault))
    monkeypatch.setenv("DATACRON_MEMORY_ROOT", str(vault))

    assert not _doctor_commands(_invoke("doctor", "--vault", vault).output)


# The installer's markers and probe


def _markers(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("@@datacron:")]


def test_setup_prints_markers_only_when_asked(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "notes")

    plain = _invoke("setup", "--vault", vault, "--yes", "--no-index")
    marked = _invoke("setup", "--vault", vault, "--yes", "--no-index", "--installer-markers")

    assert not _markers(plain.output)
    assert _markers(marked.output) == [installer_state.MARKER_NO_CLIENTS]
    assert marked.output.index("@@datacron:") < marked.output.index(t("cli.setup.finished"))


def test_setup_marks_written_entries_a_kept_read_only_mode_and_hidden_memory(
    tmp_path: Path,
) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    (vault / "_memory").mkdir()
    (vault / "_memory" / "kept.md").write_text("# Kept\n", encoding="utf-8")
    config = _register(vault.resolve())
    data = json.loads(config.read_text(encoding="utf-8"))
    data["mcpServers"]["datacron"]["env"]["DATACRON_READ_ONLY"] = "true"
    config.write_text(json.dumps(data), encoding="utf-8")

    result = _invoke(
        "setup", "--vault", vault, "--memory-vault", memory, "--yes", "--no-index",
        "--installer-markers",
    )  # fmt: skip

    assert _markers(result.output) == [
        installer_state.MARKER_MEMORY_HIDDEN,
        installer_state.MARKER_ENTRIES_WRITTEN,
        installer_state.MARKER_READ_ONLY_KEPT,
    ]


def test_setup_marks_an_index_that_was_not_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_arguments: object, **_keywords: object) -> int:
        raise OSError("locked")

    monkeypatch.setattr(setup_wizard, "_build_index", fail)

    result = _invoke(
        "setup", "--vault", tmp_path, "--client", "none", "--yes", "--installer-markers"
    )

    assert _markers(result.output) == [installer_state.MARKER_INDEX_NOT_BUILT]


def _probe() -> list[str]:
    result = _invoke("installer-probe")
    return result.stdout_bytes.decode("utf-8").splitlines()


def _tree(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*")}


def test_the_probe_creates_nothing_and_says_none(tmp_path: Path) -> None:
    before = _tree(tmp_path)

    assert _probe() == ["state=none", "vault=", "memory=", "write=no"]
    assert _tree(tmp_path) == before


def test_the_probe_gives_the_shared_folders_in_utf8(tmp_path: Path) -> None:
    vault, memory = tmp_path / "Zo\u00e9 \u65e5\u672c", tmp_path / "m\u00e9moire"
    _register(vault, memory=memory, write=True)
    _register(vault, memory=memory, write=True, name="gemini")
    before = _tree(tmp_path)

    assert _probe() == ["state=agreed", f"vault={vault}", f"memory={memory}", "write=yes"]
    assert _tree(tmp_path) == before


def test_the_probe_says_mixed_and_tolerates_a_broken_file(tmp_path: Path) -> None:
    _register(tmp_path / "a", write=True)
    _register(tmp_path / "b", name="gemini")

    assert _probe() == ["state=mixed", "vault=", "memory=", "write=mixed"]

    _cursor_config().write_text("{broken", encoding="utf-8")
    assert _probe() == ["state=agreed", f"vault={tmp_path / 'b'}", "memory=", "write=no"]


# The folders the installer remembers


class _Installed:
    def __init__(self, registry: FakeRegistry, program: Path) -> None:
        self.registry = registry
        self.program = program


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Installed:
    program = _folder(tmp_path, "program")
    executable = program / "datacron.exe"
    executable.write_bytes(b"fixture")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    registry = FakeRegistry()
    registry.install(program)
    monkeypatch.setattr(setup_wizard, "_is_windows", lambda: True)
    monkeypatch.setattr(setup_wizard, "_load_winreg", registry.module)
    return _Installed(registry, program)


def _setup(vault: Path, *extra: object) -> Result:
    return _invoke("setup", "--vault", vault, "--yes", "--no-index", *extra)


def test_setup_brings_the_remembered_folders_in_step(tmp_path: Path, installed: _Installed) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    memory = _folder(tmp_path, "memory")
    installed.registry.state.update(
        VaultRoot=str(old), RunbookVaultRoot="gone", WriteToolsEnabled="1"
    )
    _register(old)

    result = _setup(new, "--memory-vault", memory)

    assert installed.registry.state == {
        "VaultRoot": str(new.resolve()),
        "MemoryVaultRoot": str(memory.resolve()),
        "WriteToolsEnabled": "0",
    }
    assert t("cli.setup.shortcuts_note") in result.output
    installed.registry.writes.clear()

    _setup(new, "--single-vault")
    assert installed.registry.writes == [("MemoryVaultRoot", None)]


def test_the_same_folder_spelled_otherwise_is_not_rewritten(
    tmp_path: Path, installed: _Installed
) -> None:
    vault = _folder(tmp_path, "Notes")
    spelled = f"{vault}{os.sep}..{os.sep}Notes{os.sep}"
    installed.registry.state.update(VaultRoot=spelled, WriteToolsEnabled="0")
    _register(vault)

    result = _setup(vault)

    assert not installed.registry.writes
    assert t("cli.setup.shortcuts_note") not in result.output


def test_no_key_is_ever_created(tmp_path: Path, installed: _Installed) -> None:
    del installed.registry.keys[installer_state.STATE_KEY]
    _register(tmp_path)

    result = _setup(_folder(tmp_path, "notes"))

    assert installer_state.STATE_KEY not in installed.registry.keys
    assert not installed.registry.writes
    # A portable or PyPI user has no such key: that is not a problem to report.
    assert not result.stderr


@pytest.mark.parametrize("uncertain", ["another copy", "not packaged", "two vaults", "broken"])
def test_nothing_is_written_when_anything_is_uncertain(
    tmp_path: Path, installed: _Installed, monkeypatch: pytest.MonkeyPatch, uncertain: str
) -> None:
    vault = _folder(tmp_path, "notes")
    _register(vault)
    if uncertain == "another copy":
        installed.registry.keys[installer_state.UNINSTALL_KEY]["InstallLocation"] = str(tmp_path)
    elif uncertain == "not packaged":
        monkeypatch.setattr(sys, "frozen", False)
    elif uncertain == "two vaults":
        _register(tmp_path / "other", name="gemini")
    else:
        broken = Path.home() / ".gemini" / "settings.json"
        broken.parent.mkdir()
        broken.write_text("{broken", encoding="utf-8")

    _invoke(
        "setup", "--vault", vault, "--client", "cursor", "--scope", "user", "--yes", "--no-index"
    )

    assert not installed.registry.writes
    if uncertain in {"not packaged", "two vaults", "broken"}:
        assert not installed.registry.opened


def test_only_what_the_shortcuts_hold_is_announced(tmp_path: Path, installed: _Installed) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    installed.registry.state.update(VaultRoot=str(vault), RunbookVaultRoot="gone")
    _register(vault)

    runbooks_only = _setup(vault)

    assert ("RunbookVaultRoot", None) in installed.registry.writes
    assert t("cli.setup.shortcuts_note") not in runbooks_only.output
    assert t("cli.setup.shortcuts_note_memory") not in runbooks_only.output

    memory_only = _setup(vault, "--memory-vault", memory)

    assert t("cli.setup.shortcuts_note_memory") in memory_only.output
    assert t("cli.setup.shortcuts_note") not in memory_only.output


def test_two_memory_vaults_leave_the_record_alone(tmp_path: Path, installed: _Installed) -> None:
    vault = _folder(tmp_path, "notes")
    first, second = _folder(tmp_path, "one"), _folder(tmp_path, "two")
    installed.registry.state.update(MemoryVaultRoot=str(first))
    _register(vault, memory=first)
    _register(vault, memory=second, name="gemini")

    _setup(vault)

    assert installed.registry.state == {"MemoryVaultRoot": str(first)}


def test_differing_runbook_vaults_leave_that_folder_alone(
    tmp_path: Path, installed: _Installed
) -> None:
    vault = _folder(tmp_path, "notes")
    installed.registry.state.update(VaultRoot=str(vault), RunbookVaultRoot="kept")
    _register(vault)
    second = _register(vault, name="gemini")
    data = json.loads(second.read_text(encoding="utf-8"))
    data["mcpServers"]["datacron"]["env"]["DATACRON_RUNBOOK_VAULT"] = str(tmp_path)
    second.write_text(json.dumps(data), encoding="utf-8")

    _invoke(
        "setup", "--vault", vault, "--client", "cursor", "--scope", "user", "--yes", "--no-index"
    )

    assert installed.registry.writes == [("WriteToolsEnabled", "0")]
    assert installed.registry.state["RunbookVaultRoot"] == "kept"


def test_a_registry_refusal_is_a_warning_only(tmp_path: Path, installed: _Installed) -> None:
    installed.registry.fail_on_write = True
    _register(tmp_path)

    result = _setup(_folder(tmp_path, "notes"))

    assert t("cli.setup.installer_record_failed", detail="access is denied") in result.stderr


# Moving the assistants to another folder


def test_moving_the_assistants_asks_first_and_defaults_to_no(tmp_path: Path) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    config = _register(old.resolve())
    before = config.read_bytes()

    result = _invoke(
        "setup", "--vault", new, "--client", "cursor", "--no-index", keys="\n" * 20, expect=1
    )

    assert t("cli.setup.switch_notice", old=old.resolve(), new=new.resolve()) in result.output
    assert t("cli.setup.switch_prompt") in result.output
    assert config.read_bytes() == before
    assert not (new / ".datacron").exists()


_MORE_RIGHTS = "three default folders"


def _more_rights(vault: Path, held: str) -> str:
    """Return the line that says the way back opens more than the entry held."""
    defaults = ", ".join(str(vault / name) for name in ("_memory", "_drafts", "_journal"))
    return t("cli.setup.switch_back_more_rights", defaults=defaults, held=held)


def _switch_back(output: str) -> list[str]:
    return [line.strip() for line in output.splitlines() if line.startswith("    datacron setup")]


def _env(config: Path) -> dict[str, str]:
    data = json.loads(config.read_text(encoding="utf-8"))
    env: dict[str, str] = data["mcpServers"]["datacron"]["env"]
    return env


def test_an_unattended_move_says_both_folders_and_how_to_go_back(tmp_path: Path) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    _register(old.resolve())

    result = _setup(new, "--client", "cursor")

    assert t("cli.setup.switch_notice", old=old.resolve(), new=new.resolve()) in result.output
    assert _switch_back(result.output) == [
        f'datacron setup --client cursor --scope user --vault "{old.resolve()}"'
    ]
    assert t("cli.setup.switch_prompt") not in result.output


def test_each_assistant_is_sent_back_to_its_own_folder(tmp_path: Path) -> None:
    first, second, new = (_folder(tmp_path, name) for name in ("one", "two", "new"))
    _register(first.resolve())
    _register(second.resolve(), name="gemini")

    result = _setup(new, "--client", "all")

    assert _switch_back(result.output) == [
        f'datacron setup --client cursor --scope user --vault "{first.resolve()}"',
        f'datacron setup --client gemini-cli --scope user --vault "{second.resolve()}"',
    ]


def test_one_command_for_every_assistant_only_when_they_agreed(tmp_path: Path) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    _register(old.resolve())
    _register(old.resolve(), name="gemini")

    result = _setup(new, "--client", "all")

    assert _switch_back(result.output) == [
        f'datacron setup --client all --scope user --vault "{old.resolve()}"'
    ]


def test_the_way_back_restores_the_write_right_and_the_runbooks(tmp_path: Path) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    books = _folder(old, "books")
    _invoke("setup", "--vault", old, "--client", "none", "--yes", "--no-index")
    config = _register(old.resolve())
    _setup(old, "--client", "cursor", "--enable-write", "--runbook-vault", books)
    before = _env(config)
    assert before["DATACRON_WRITE_PATHS"]
    assert before["DATACRON_RUNBOOK_VAULT"]

    moved = _setup(new, "--client", "cursor")
    assert "DATACRON_WRITE_PATHS" not in _env(config)
    (command,) = _switch_back(moved.output)
    words = shlex.split(command, posix=False)
    _invoke(*[word.strip('"') for word in words[1:]], "--yes", "--no-index")

    after = _env(config)
    for name in ("DATACRON_VAULT_ROOT", "DATACRON_WRITE_PATHS", "DATACRON_RUNBOOK_VAULT"):
        assert after[name] == before[name]
    # It held the three default folders: the command gives nothing more.
    assert _MORE_RIGHTS not in moved.output


def test_folders_of_its_own_are_named_for_the_way_back(tmp_path: Path) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    config = _register(old.resolve(), write=True)
    custom = str(old.resolve() / "elsewhere")
    data = json.loads(config.read_text(encoding="utf-8"))
    data["mcpServers"]["datacron"]["env"]["DATACRON_WRITE_PATHS"] = custom
    config.write_text(json.dumps(data), encoding="utf-8")

    result = _setup(new, "--client", "cursor")

    assert t("cli.setup.switch_back_write_paths", paths=custom) in result.output
    assert "--enable-write" in _switch_back(result.output)[0]
    assert _more_rights(old.resolve(), custom) in result.output.splitlines()


def test_the_way_back_says_when_it_opens_more_than_was_held(tmp_path: Path) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    config = _register(old.resolve(), write=True)
    drafts = str(old.resolve() / "_drafts")

    result = _setup(new, "--client", "cursor")

    assert _more_rights(old.resolve(), drafts) in result.output.splitlines()
    (command,) = _switch_back(result.output)
    words = shlex.split(command, posix=False)
    _invoke(*[word.strip('"') for word in words[1:]], "--yes", "--no-index")
    opened = _env(config)["DATACRON_WRITE_PATHS"].split(os.pathsep)
    assert len(opened) == 3
    assert drafts in opened


def test_a_whole_vault_right_is_not_called_narrower_than_the_defaults(tmp_path: Path) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    config = _register(old.resolve(), write=True)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["mcpServers"]["datacron"]["env"]["DATACRON_WRITE_PATHS"] = str(old.resolve())
    config.write_text(json.dumps(data), encoding="utf-8")

    result = _setup(new, "--client", "cursor")

    assert _MORE_RIGHTS not in result.output
    assert t("cli.setup.switch_back_write_paths", paths=old.resolve()) in result.output


def test_the_way_back_of_claude_code_is_not_presented_as_done_by_the_command(
    tmp_path: Path,
) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    (Path.home() / ".claude.json").write_text(
        json.dumps(
            {"mcpServers": {"datacron": {"env": {"DATACRON_VAULT_ROOT": str(old.resolve())}}}}
        ),
        encoding="utf-8",
    )
    _register(old.resolve(), write=True)

    result = _setup(new, "--client", "all")

    lines = result.output.splitlines()
    sentence = t("cli.setup.switch_back_snippet", old=old.resolve())
    assert lines.count(sentence) == 1, result.output
    assert lines[lines.index(sentence) + 1] == (
        f'    datacron setup --client claude-code --scope user --vault "{old.resolve()}"'
    )


def test_a_claude_code_snippet_moves_nothing(tmp_path: Path) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    (Path.home() / ".claude.json").write_text(
        json.dumps(
            {"mcpServers": {"datacron": {"env": {"DATACRON_VAULT_ROOT": str(old.resolve())}}}}
        ),
        encoding="utf-8",
    )

    result = _setup(new, "--client", "claude-code")

    assert t("cli.setup.switch_notice", old=old.resolve(), new=new.resolve()) not in result.output


# Folders of writing that do not exist


def test_a_declined_runbooks_folder_is_not_created(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "notes")
    books = vault / "typo"

    result = _invoke(
        "setup", "--vault", vault, "--client", "none", "--no-index", "--enable-write",
        "--runbook-vault", books, keys="\n" * 20, expect=1,
    )  # fmt: skip

    assert t("cli.setup.create_folder_prompt", path=books.resolve()) in result.output
    assert not books.exists()


@pytest.mark.parametrize("dedicated", [False, True])
def test_the_runbooks_folder_of_a_preset_is_not_asked_about(
    tmp_path: Path, dedicated: bool
) -> None:
    vault = _folder(tmp_path, "notes")
    memory = ["--memory-vault", _folder(tmp_path, "memory")] if dedicated else []

    result = _invoke(
        "setup", "--vault", vault, "--client", "none", "--no-index",
        "--preset", "team-runbook", *memory, keys="\n" * 20,
    )  # fmt: skip

    books = (tmp_path / "memory" if dedicated else vault).resolve() / "_runbooks"
    assert t("cli.setup.create_folder_prompt", path=books) not in result.output
    assert t("cli.setup.stopped") not in result.output
    assert (vault / ".datacron").exists() or dedicated


def test_an_unattended_setup_says_the_write_folders_it_created(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "notes")
    books, inbox = vault / "books", vault / "my inbox"

    result = _setup(
        vault, "--client", "none", "--enable-write", "--runbook-vault", books,
        "--write-path", inbox,
    )  # fmt: skip

    for folder in (books, inbox):
        assert t("cli.setup.created_folder", path=folder.resolve()) in result.output
    for own in ("_memory", "_drafts", "_journal"):
        assert t("cli.setup.created_folder", path=vault.resolve() / own) not in result.output


def test_init_says_the_folder_it_created(tmp_path: Path) -> None:
    vault = tmp_path / "new"
    sentence = t("cli.setup.created_vault", path=vault.resolve())

    assert sentence in _invoke("init", vault).output
    assert sentence not in _invoke("init", vault, "--force").output


@pytest.mark.parametrize(
    ("language", "memory", "assistants"),
    [("en", "memory vault", "AI assistants"), ("fr", "vault m\u00e9moire", "assistants IA")],
)
def test_the_new_texts_follow_the_word_table(language: str, memory: str, assistants: str) -> None:
    for key in ("create_memory_prompt", "created_memory"):
        assert memory in t(f"cli.setup.{key}", locale=language, path="P").casefold()
    assert assistants in t("cli.unregister.listing", locale=language)


# What to add when no vault is named


@pytest.mark.parametrize(
    ("command", "takes_memory", "destination"),
    [
        (["export", "archive.zip"], True, False),
        (["mcp", "serve"], False, False),
        (["migrate-memory", "--memory-vault", "fresh"], False, True),
    ],
)
def test_the_hint_only_says_what_to_add(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    takes_memory: bool,
    destination: bool,
) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _register(vault.resolve(), memory=memory.resolve())
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(app, command)

    options: list[tuple[str, object]] = [("--vault", vault.resolve())]
    if takes_memory:
        options.append(("--memory-vault", memory.resolve()))
    assert _added(*options) in result.stderr.splitlines(), result.stderr
    assert "    datacron" not in result.stderr
    by_variable = t("cli.error.memory_by_variable", memory=str(memory.resolve()))
    assert (by_variable in result.stderr) is (not takes_memory and not destination)


def test_mcp_install_gives_the_command_that_keeps_the_memory_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, memory = _folder(tmp_path, "notes"), _folder(tmp_path, "memory")
    _invoke(
        "setup", "--vault", vault, "--memory-vault", memory, "--client", "none",
        "--yes", "--no-index",
    )  # fmt: skip
    _register(vault.resolve(), memory=memory.resolve())
    monkeypatch.chdir(tmp_path)

    refused = _invoke("mcp", "install", "--client", "claude-desktop", expect=1)

    lines = refused.stderr.splitlines()
    note = t("cli.error.memory_needs_setup", vault=vault.resolve(), memory=memory.resolve())
    command = lines[lines.index(note) + 1].strip()
    assert command == (
        "datacron setup --client claude-desktop --scope user "
        f'--vault "{vault.resolve()}" --memory-vault "{memory.resolve()}"'
    )
    assert "DATACRON_MEMORY_ROOT" not in refused.stderr
    assert t("cli.error.known_vaults") not in refused.stderr
    assert _added(("--vault", vault.resolve())) not in lines

    words = shlex.split(command, posix=False)
    _invoke(*[word.strip('"') for word in words[1:]], "--yes", "--no-index")

    env = _env(config_path_for_platform())
    assert env["DATACRON_VAULT_ROOT"] == str(vault.resolve())
    assert env["DATACRON_MEMORY_ROOT"] == str(memory.resolve())


def test_several_known_vaults_are_announced_in_the_plural(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _folder(tmp_path, "one"), _folder(tmp_path, "two")
    _register(first.resolve())
    _register(second.resolve(), name="gemini")
    monkeypatch.chdir(tmp_path)

    result = _invoke("index", expect=1)

    lines = result.stderr.splitlines()
    assert t("cli.error.known_vaults_many") in lines
    assert t("cli.error.known_vaults") not in lines
    assert _added(("--vault", first.resolve())) in lines
    assert _added(("--vault", second.resolve())) in lines


def test_the_server_program_gives_no_argument_to_add(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = _folder(tmp_path, "notes")
    _register(vault.resolve())
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as refusal:
        cli.mcp_entry()
    assert refusal.value.code == 1

    printed = capsys.readouterr()
    assert not printed.out
    assert t("cli.error.no_vault_root") in printed.err
    assert str(vault.resolve()) not in printed.err


def test_the_hint_names_the_vault_of_the_panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _folder(tmp_path, "notes")
    profile = tmp_path / "profile" / "companion.json"
    profile.parent.mkdir()
    profile.write_text(json.dumps({"vault_path": str(vault.resolve())}), encoding="utf-8")
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(profile))
    monkeypatch.chdir(tmp_path)

    result = _invoke("index", expect=1)

    assert _added(("--vault", vault.resolve())) in result.stderr


def test_an_unreadable_file_is_not_taken_for_no_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _register(tmp_path)
    config.write_text("{broken", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = _invoke("index", expect=1)

    assert t("cli.error.no_vault_known") not in result.stderr
    assert t("cli.error.settings_unreadable", files=str(config)) in result.stderr


@pytest.mark.parametrize("modules", [("no.such.module", "click.globals"), ("no.such.module",)])
def test_the_hint_survives_another_typer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, modules: tuple[str, ...]
) -> None:
    vault = _folder(tmp_path, "notes")
    _register(vault.resolve())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_support, "_CLICK_GLOBALS", modules)

    result = _invoke("index", expect=1)

    assert _added(("--vault", vault.resolve())) in result.stderr.splitlines()


# The list of unregister


def test_unregister_lists_only_the_files_that_hold_datacron(tmp_path: Path) -> None:
    _register(tmp_path)
    other = Path.home() / ".claude.json"
    other.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")

    result = _invoke("unregister", "--scope", "user", keys="\n")

    assert "[cursor]" in result.output
    assert str(other) not in result.output
    assert t("cli.unregister.confirm", count=1) in result.output


def test_unregister_asks_nothing_when_no_file_holds_datacron() -> None:
    other = Path.home() / ".claude.json"
    other.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")

    result = _invoke("unregister", "--scope", "user")

    assert t("cli.unregister.no_entry") in result.output


# Commands under the backup messages


def test_the_backup_messages_give_the_command_for_this_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_BACKUP_CONFIG", str(tmp_path / "machine" / "backup.json"))
    vault = _folder(tmp_path, "my notes")
    _invoke("init", vault)
    (vault / "picture.bin").write_bytes(b"x")
    named = f'--vault "{vault.resolve()}"'

    missing = _invoke("backup", "configure", "--vault", vault, expect=2)
    assert f'--destination "{t("cli.backup.folder_placeholder")}" {named}' in missing.stderr

    target = _folder(tmp_path, "target")
    done = _invoke("backup", "configure", "--vault", vault, "--destination", target)
    assert f"    datacron backup configure --include-docs {named}" in done.stderr
    ran = _invoke("backup", "run", "--vault", vault)
    assert f"    datacron backup configure --include-docs {named}" in ran.stdout

    synced = _invoke(
        "backup", "configure", "--vault", vault, "--destination", target, "--synced", expect=1
    )
    assert f"    --acknowledge-cleartext {named}" in synced.stderr


def test_an_import_that_cannot_index_gives_the_command_for_the_restored_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _folder(tmp_path, "notes")
    _invoke("init", vault)
    archive = tmp_path / "out.zip"
    _invoke("export", archive, "--vault", vault)
    monkeypatch.setattr(cli_backup, "_rebuild", lambda _result: (None, "locked"))
    restored = tmp_path / "restored copy"

    result = _invoke("import", archive, "--vault", restored)

    assert f'    datacron reindex --vault "{restored.resolve()}"' in result.stderr


# Output through a pipe


def test_a_folder_outside_the_code_page_does_not_fail_a_redirected_run(tmp_path: Path) -> None:
    """The installer reads setup and unregister through a pipe, in the machine's code page."""
    vault = _folder(tmp_path, "Zo\u00e9 \u65e5\u672c \U0001f600")
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONPATH": str(_SOURCE)}
    written: dict[str, bytes] = {}

    for command in (
        ["setup", "--vault", str(vault), "--client", "none", "--yes", "--no-index"],
        ["status", "--vault", str(vault)],
        ["unregister", "--vault", str(vault), "--client", "cursor", "--yes"],
    ):
        out = tmp_path / "out.txt"
        with out.open("wb") as stream:
            done = subprocess.run(
                [sys.executable, "-m", "datacron.cli", *command],
                cwd=tmp_path,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.PIPE,
                timeout=120,
                check=False,
            )
        assert done.returncode == 0, done.stderr.decode("cp1252", "replace")
        written[command[0]] = out.read_bytes()

    assert b"Zo\xe9 \\u65e5\\u672c \\ud83d\\ude00" in written["status"]


def test_an_escaped_character_reads_back_from_json() -> None:
    cli_support.tolerate_unwritable_output()
    name = "\u65e5 \U0001f600"

    written = json.dumps(name, ensure_ascii=False).encode("ascii", "datacron-escape")

    assert json.loads(written) == name
