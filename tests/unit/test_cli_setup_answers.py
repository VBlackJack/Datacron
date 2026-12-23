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
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from datacron import cli, cli_support, installer_state, setup_wizard
from datacron.cli import app
from datacron.config_contract import read_companion_profile
from datacron.i18n import t
from datacron.installers.claude_desktop import MCPServerInvocation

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


def test_status_prints_the_whole_command(tmp_path: Path) -> None:
    vault = _folder(tmp_path, "my notes")

    result = _invoke("status", "--vault", vault)

    assert t("cli.status.not_initialized") in result.output
    assert f'    datacron init "{vault.resolve()}"' in result.output


@pytest.mark.parametrize("name", ["100% sure", "a$b", "x!y", "back`tick"])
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


def test_a_known_vault_is_named_on_stderr_and_never_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _folder(tmp_path, "notes")
    _register(vault.resolve())
    monkeypatch.chdir(tmp_path)

    result = _invoke("doctor", expect=1)

    assert not result.stdout
    assert t("cli.error.no_vault_root") in result.stderr
    assert f'    datacron doctor --vault "{vault.resolve()}"' in result.stderr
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
def test_doctor_calls_the_backup_date_a_record(language: str) -> None:
    for state in ("ok", "late"):
        text = t(f"doctor_check.backup_{state}_summary", locale=language, date="D")
        assert ("record" if language == "en" else "enregistr") in text or "registre" in text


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


def test_an_unattended_move_says_both_folders_and_how_to_go_back(tmp_path: Path) -> None:
    old, new = _folder(tmp_path, "old"), _folder(tmp_path, "new")
    _register(old.resolve())

    result = _setup(new, "--client", "cursor")

    assert t("cli.setup.switch_notice", old=old.resolve(), new=new.resolve()) in result.output
    assert f'datacron setup --client all --scope user --vault "{old.resolve()}"' in result.output
    assert t("cli.setup.switch_prompt") not in result.output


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
