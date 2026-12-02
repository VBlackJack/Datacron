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
"""Tests for installing the marked memory protocol into client instructions."""

from __future__ import annotations

import codecs
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

import datacron.cli as cli_module
from datacron import setup_wizard
from datacron.cli import app
from datacron.core.memory_protocol import SESSION_START_INSTRUCTION, WINDSURF_PROTOCOL_BLOCK
from datacron.installers import mcp_clients, protocol
from datacron.installers.claude_desktop import ClaudeDesktopConfigError, MCPServerInvocation
from datacron.installers.protocol import (
    _WINDSURF_GLOBAL_RULE_MAX_CHARS,
    PROTOCOL_ALL,
    PROTOCOL_BLOCK,
    PROTOCOL_CLIENT_IDS,
    PROTOCOL_MARKER_BEGIN,
    PROTOCOL_MARKER_END,
    ProtocolInstallError,
    ProtocolInstallOutcome,
    _atomic_write_text,
    install_memory_protocol,
    uninstall_memory_protocol,
)
from datacron.installers.protocol_status import protocol_status

_RUNNER = CliRunner()
_CURSOR_RULE_RELATIVE_PATH = Path(".cursor") / "rules" / "datacron.mdc"
_CURSOR_RULE_FRONTMATTER = "---\ndescription: Datacron memory protocol\nalwaysApply: true\n---"
_VSCODE_RULE_RELATIVE_PATH = Path(".copilot") / "instructions" / "datacron.instructions.md"


def _canonical_cursor_rule_bytes() -> bytes:
    return f"{_CURSOR_RULE_FRONTMATTER}\n{PROTOCOL_BLOCK}\n".encode()


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect client instruction paths into an isolated home directory."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


@pytest.mark.parametrize(
    ("client", "relative_path"),
    [
        ("claude-code", Path(".claude/CLAUDE.md")),
        ("gemini-cli", Path(".gemini/GEMINI.md")),
        ("codex-cli", Path(".codex/AGENTS.md")),
        ("windsurf", Path(".codeium/windsurf/memories/global_rules.md")),
    ],
)
def test_install_and_uninstall_are_idempotent_and_reversible(
    fake_home: Path,
    client: str,
    relative_path: Path,
) -> None:
    path = fake_home / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    original = codecs.BOM_UTF8 + b"# User instructions\r\n\r\nKeep this text."
    path.write_bytes(original)

    first = install_memory_protocol(client)
    installed = path.read_bytes()
    second = install_memory_protocol(client)

    assert first[0].changed is True
    assert second[0].changed is False
    assert path.read_bytes() == installed
    assert installed.startswith(original)
    assert installed.startswith(codecs.BOM_UTF8)
    decoded = installed[len(codecs.BOM_UTF8) :].decode("utf-8")
    assert decoded.count(PROTOCOL_MARKER_BEGIN) == 1
    assert decoded.count(PROTOCOL_MARKER_END) == 1
    assert "\r\n## Datacron memory protocol\r\n" in decoded

    removed = uninstall_memory_protocol(client)
    absent = uninstall_memory_protocol(client)

    assert removed[0].changed is True
    assert absent[0].changed is False
    assert path.read_bytes() == original


_USER_RULES_RESERVE_CHARS = 1500
"""Room a user's own global rules need beside the protocol block."""

_CONTRACT_1_3_RESERVE_CHARS = 150
"""Windsurf room that contract 1.3.0 gained by folding duplicated rules away."""


def test_cursor_install_returns_manual_instructions_without_creating_home_file(
    fake_home: Path,
) -> None:
    outcome = install_memory_protocol("cursor")[0]

    assert outcome.successful is True
    assert outcome.changed is False
    assert outcome.skipped is True
    assert outcome.instruction_path is None
    assert outcome.manual_instructions is not None
    assert "Settings > Rules" in outcome.manual_instructions
    assert PROTOCOL_BLOCK in outcome.manual_instructions
    assert not (fake_home / ".cursor").exists()


def test_vscode_user_rule_is_always_on_idempotent_and_reversible(fake_home: Path) -> None:
    path = fake_home / _VSCODE_RULE_RELATIVE_PATH

    first = install_memory_protocol("vscode")[0]
    installed = path.read_bytes()
    second = install_memory_protocol("vscode")[0]

    assert first.successful is True
    assert first.changed is True
    assert first.instruction_path == path
    assert second.changed is False
    assert installed.startswith(b"---\n")
    assert b"name: Datacron memory protocol\n" in installed
    assert b'applyTo: "**"\n' in installed
    assert installed.count(PROTOCOL_MARKER_BEGIN.encode()) == 1
    assert path.read_bytes() == installed

    removed = uninstall_memory_protocol("vscode")[0]
    absent = uninstall_memory_protocol("vscode")[0]

    assert removed.changed is True
    assert not path.exists()
    assert absent.changed is False
    assert absent.detail == "already absent"


def test_vscode_user_rule_refuses_to_overwrite_foreign_file(fake_home: Path) -> None:
    path = fake_home / _VSCODE_RULE_RELATIVE_PATH
    path.parent.mkdir(parents=True)
    foreign = b'---\napplyTo: "**"\n---\nKeep this rule.\n'
    path.write_bytes(foreign)

    outcome = install_memory_protocol("vscode")[0]

    assert outcome.successful is False
    assert outcome.changed is False
    assert "refusing to overwrite" in outcome.detail
    assert path.read_bytes() == foreign


def test_windsurf_global_rule_limit_fails_without_rewriting(fake_home: Path) -> None:
    path = fake_home / ".codeium" / "windsurf" / "memories" / "global_rules.md"
    path.parent.mkdir(parents=True)
    original = ("x" * 5900).encode()
    path.write_bytes(original)

    outcome = install_memory_protocol("windsurf")[0]

    assert outcome.successful is False
    assert outcome.changed is False
    assert "client limit of 6000" in outcome.detail
    # The message names whose bytes they are, because the block alone is within a
    # hundred characters of this client's whole budget: for most users the answer
    # is not to shorten their own rules.
    assert "The Datacron block is" in outcome.detail
    assert "your existing rules are" in outcome.detail
    assert path.read_bytes() == original
    assert not (fake_home / ".cursorrules").exists()


def test_cursor_install_migrates_both_obsolete_paths_safely(fake_home: Path) -> None:
    modern = fake_home / ".cursor" / "rules" / "datacron.mdc"
    modern.parent.mkdir(parents=True)
    modern.write_text(f"{PROTOCOL_BLOCK}\n", encoding="utf-8")
    legacy = fake_home / ".cursorrules"
    legacy.write_text(f"Keep this user rule.\n\n{PROTOCOL_BLOCK}\n", encoding="utf-8")

    outcome = install_memory_protocol("cursor")[0]

    assert outcome.successful is True
    assert outcome.changed is True
    assert outcome.skipped is True
    assert not modern.exists()
    assert legacy.is_file()
    assert legacy.read_text(encoding="utf-8") == "Keep this user rule.\n"


def test_cursor_install_preflights_all_markers_before_migration(fake_home: Path) -> None:
    modern = fake_home / ".cursor" / "rules" / "datacron.mdc"
    modern.parent.mkdir(parents=True)
    modern_bytes = f"{PROTOCOL_BLOCK}\n".encode()
    modern.write_bytes(modern_bytes)
    legacy = fake_home / ".cursorrules"
    legacy_bytes = f"user text\n{PROTOCOL_MARKER_BEGIN}\nunterminated\n".encode()
    legacy.write_bytes(legacy_bytes)

    outcome = install_memory_protocol("cursor")[0]

    assert outcome.successful is False
    assert outcome.changed is False
    assert outcome.skipped is False
    assert "markers" in outcome.detail
    assert modern.read_bytes() == modern_bytes
    assert legacy.read_bytes() == legacy_bytes


def test_cursor_uninstall_deletes_block_only_file(fake_home: Path) -> None:
    modern = fake_home / ".cursor" / "rules" / "datacron.mdc"
    modern.parent.mkdir(parents=True)
    modern.write_text(f"{PROTOCOL_BLOCK}\n", encoding="utf-8")

    outcome = uninstall_memory_protocol("cursor")[0]

    assert outcome.successful is True
    assert outcome.changed is True
    assert not modern.exists()


def test_cursor_project_install_writes_canonical_lf_rule_idempotently(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    rule_path = project_dir / _CURSOR_RULE_RELATIVE_PATH

    first = install_memory_protocol("cursor", project_dir=project_dir, scope="project")[0]
    first_bytes = rule_path.read_bytes()
    second = install_memory_protocol("cursor", project_dir=project_dir, scope="project")[0]

    assert first.successful is True
    assert first.changed is True
    assert first.skipped is False
    assert first.instruction_path == rule_path
    assert first.detail == "installed"
    assert first_bytes == _canonical_cursor_rule_bytes()
    assert first_bytes.startswith(b"---\n")
    assert not first_bytes.startswith(codecs.BOM_UTF8)
    assert b"\r\n" not in first_bytes
    assert second.successful is True
    assert second.changed is False
    assert second.detail == "already installed"
    assert rule_path.read_bytes() == first_bytes


def test_cursor_project_install_refreshes_owned_rule_without_touching_sibling(
    tmp_path: Path,
) -> None:
    project_dir = tmp_path / "project"
    rule_path = project_dir / _CURSOR_RULE_RELATIVE_PATH
    sibling = rule_path.with_name("team.mdc")
    rule_path.parent.mkdir(parents=True)
    rule_path.write_text(
        f"---\r\nalwaysApply: false\r\n---\r\n"
        f"{PROTOCOL_MARKER_BEGIN}\r\nEdited body\r\n{PROTOCOL_MARKER_END}\r\n",
        encoding="utf-8-sig",
        newline="",
    )
    sibling_bytes = b"---\nteam-owned: true\n---\n"
    sibling.write_bytes(sibling_bytes)

    outcome = install_memory_protocol("cursor", project_dir=project_dir, scope="project")[0]

    assert outcome.successful is True
    assert outcome.changed is True
    assert rule_path.read_bytes() == _canonical_cursor_rule_bytes()
    assert sibling.read_bytes() == sibling_bytes


def test_cursor_project_install_refuses_foreign_file_byte_for_byte(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    rule_path = project_dir / _CURSOR_RULE_RELATIVE_PATH
    rule_path.parent.mkdir(parents=True)
    foreign_bytes = codecs.BOM_UTF8 + b"---\r\nalwaysApply: true\r\n---\r\nForeign rule.\r\n"
    rule_path.write_bytes(foreign_bytes)

    outcome = install_memory_protocol("cursor", project_dir=project_dir, scope="project")[0]

    assert outcome.successful is False
    assert outcome.changed is False
    assert outcome.instruction_path == rule_path
    assert "refusing to overwrite" in outcome.detail
    assert rule_path.read_bytes() == foreign_bytes


def test_cursor_project_install_refuses_malformed_owned_markers(tmp_path: Path) -> None:
    rule_path = tmp_path / _CURSOR_RULE_RELATIVE_PATH
    rule_path.parent.mkdir(parents=True)
    malformed_bytes = f"{PROTOCOL_MARKER_BEGIN}\nunterminated\n".encode()
    rule_path.write_bytes(malformed_bytes)

    outcome = install_memory_protocol("cursor", project_dir=tmp_path, scope="project")[0]

    assert outcome.successful is False
    assert outcome.changed is False
    assert "markers" in outcome.detail
    assert rule_path.read_bytes() == malformed_bytes


def test_cursor_project_uninstall_deletes_owned_rule_and_leaves_foreign_file(
    tmp_path: Path,
) -> None:
    project_dir = tmp_path / "project"
    rule_path = project_dir / _CURSOR_RULE_RELATIVE_PATH
    install_memory_protocol("cursor", project_dir=project_dir, scope="project")

    removed = uninstall_memory_protocol("cursor", project_dir=project_dir, scope="project")[0]

    assert removed.successful is True
    assert removed.changed is True
    assert removed.skipped is False
    assert removed.detail == "removed"
    assert not rule_path.exists()

    rule_path.parent.mkdir(parents=True, exist_ok=True)
    foreign_bytes = b"---\nalwaysApply: true\n---\nForeign rule.\n"
    rule_path.write_bytes(foreign_bytes)
    foreign = uninstall_memory_protocol("cursor", project_dir=project_dir, scope="project")[0]

    assert foreign.successful is True
    assert foreign.changed is False
    assert foreign.skipped is True
    assert "foreign file left unchanged" in foreign.detail
    assert rule_path.read_bytes() == foreign_bytes


def test_antigravity_project_protocol_is_idempotent_and_reversible(tmp_path: Path) -> None:
    project_dir = tmp_path / "workspace"
    path = project_dir / "GEMINI.md"
    path.parent.mkdir(parents=True)
    original = codecs.BOM_UTF8 + b"# Workspace instructions\r\n\r\nKeep this text."
    path.write_bytes(original)

    first = install_memory_protocol("antigravity", project_dir=project_dir, scope="project")[0]
    installed = path.read_bytes()
    second = install_memory_protocol("antigravity", project_dir=project_dir, scope="project")[0]

    assert first.successful is True
    assert first.changed is True
    assert first.instruction_path == path
    assert second.successful is True
    assert second.changed is False
    assert path.read_bytes() == installed
    assert installed.startswith(original)
    assert installed.count(PROTOCOL_MARKER_BEGIN.encode()) == 1
    assert installed.count(PROTOCOL_MARKER_END.encode()) == 1

    removed = uninstall_memory_protocol("antigravity", project_dir=project_dir, scope="project")[0]
    absent = uninstall_memory_protocol("antigravity", project_dir=project_dir, scope="project")[0]

    assert removed.successful is True
    assert removed.changed is True
    assert absent.changed is False
    assert path.read_bytes() == original


def test_antigravity_user_protocol_is_explicitly_skipped(fake_home: Path) -> None:
    outcome = install_memory_protocol("antigravity")[0]

    assert outcome.successful is True
    assert outcome.changed is False
    assert outcome.skipped is True
    assert outcome.instruction_path is None
    assert "no validated user-scope instruction target" in outcome.detail
    assert not (fake_home / ".gemini").exists()


def test_cursor_project_all_is_not_gated_on_client_detection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detected: list[tuple[str, ...] | None] = []

    def absent_antigravity(*, include: tuple[str, ...] | None = None) -> tuple[str, ...]:
        detected.append(include)
        return ()

    monkeypatch.setattr(protocol, "detect_clients", absent_antigravity)

    outcome = install_memory_protocol(PROTOCOL_ALL, project_dir=tmp_path, scope="project")[0]

    assert outcome.client_id == "cursor"
    assert outcome.successful is True
    assert (tmp_path / _CURSOR_RULE_RELATIVE_PATH).is_file()
    assert detected == [("antigravity",)]


def test_project_all_adds_antigravity_protocol_when_profile_is_detected(
    fake_home: Path, tmp_path: Path
) -> None:
    (fake_home / ".gemini" / "antigravity").mkdir(parents=True)

    outcomes = install_memory_protocol(PROTOCOL_ALL, project_dir=tmp_path, scope="project")

    assert [outcome.client_id for outcome in outcomes] == ["cursor", "antigravity"]
    assert all(outcome.successful for outcome in outcomes)
    assert (tmp_path / "GEMINI.md").read_text(encoding="utf-8").count(PROTOCOL_MARKER_BEGIN) == 1


def test_non_cursor_project_scope_is_an_explicit_skip(tmp_path: Path) -> None:
    outcome = install_memory_protocol("codex-cli", project_dir=tmp_path, scope="project")[0]

    assert outcome.client_id == "codex-cli"
    assert outcome.successful is True
    assert outcome.changed is False
    assert outcome.skipped is True
    assert outcome.detail == "no project-scope protocol target for codex-cli"
    assert not (tmp_path / ".codex").exists()


def test_cursor_project_scope_requires_project_directory() -> None:
    with pytest.raises(ValueError, match="project directory"):
        install_memory_protocol("cursor", scope="project")


def test_install_replaces_only_existing_marked_block(fake_home: Path) -> None:
    path = fake_home / ".codex" / "AGENTS.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        f"before\n{PROTOCOL_MARKER_BEGIN}\nold protocol\n{PROTOCOL_MARKER_END}\nafter\n",
        encoding="utf-8",
    )

    outcome = install_memory_protocol("codex-cli")[0]
    updated = path.read_text(encoding="utf-8")

    assert outcome.changed is True
    assert updated.startswith("before\n")
    assert updated.endswith("\nafter\n")
    assert "old protocol" not in updated
    assert PROTOCOL_BLOCK in updated


def test_malformed_markers_fail_without_rewriting(fake_home: Path) -> None:
    path = fake_home / ".gemini" / "GEMINI.md"
    path.parent.mkdir(parents=True)
    original = f"user text\n{PROTOCOL_MARKER_BEGIN}\nunterminated\n".encode()
    path.write_bytes(original)

    outcome = install_memory_protocol("gemini-cli")[0]

    assert outcome.successful is False
    assert "markers" in outcome.detail
    assert path.read_bytes() == original


def test_all_uses_shared_detection_and_skips_claude_desktop(
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        protocol,
        "detect_clients",
        lambda **_: ("claude-desktop", "codex-cli", "windsurf", "vscode"),
    )

    outcomes = install_memory_protocol(PROTOCOL_ALL)

    assert outcomes[0].client_id == "claude-desktop"
    assert outcomes[0].skipped is True
    assert "does not present server instructions" in outcomes[0].detail
    assert SESSION_START_INSTRUCTION in outcomes[0].detail
    assert outcomes[1].instruction_path == fake_home / ".codex" / "AGENTS.md"
    assert outcomes[1].changed is True
    assert outcomes[2].instruction_path == (
        fake_home / ".codeium" / "windsurf" / "memories" / "global_rules.md"
    )
    assert outcomes[2].changed is True
    assert outcomes[3].instruction_path == fake_home / _VSCODE_RULE_RELATIVE_PATH
    assert outcomes[3].changed is True


def test_uninstall_tells_claude_desktop_users_what_to_remove(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(protocol, "detect_clients", lambda **_: ("claude-desktop",))

    outcomes = uninstall_memory_protocol(PROTOCOL_ALL)

    assert outcomes[0].client_id == "claude-desktop"
    assert outcomes[0].skipped is True
    assert "remove the session start line" in outcomes[0].detail
    assert SESSION_START_INSTRUCTION not in outcomes[0].detail


def test_protocol_clients_explicitly_exclude_clients_without_instruction_target() -> None:
    assert set(PROTOCOL_CLIENT_IDS) == set(mcp_clients.ALL_CLIENT_IDS) - {mcp_clients.LMSTUDIO}
    assert mcp_clients.LMSTUDIO not in PROTOCOL_CLIENT_IDS
    with pytest.raises(ValueError, match="Unknown protocol client"):
        install_memory_protocol(mcp_clients.LMSTUDIO)


def test_windows_installer_manages_user_protocol_lifecycle() -> None:
    installer = (
        Path(__file__).parents[2] / "packaging" / "windows" / "datacron-installer.iss"
    ).read_text(encoding="utf-8")

    assert "protocol install --client all --scope user" in installer
    assert "protocol uninstall --client all --scope user" in installer


def test_shared_detection_reports_present_instruction_client(
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (fake_home / ".codex").mkdir()
    monkeypatch.setattr(shutil, "which", lambda _binary: None)

    detected = mcp_clients.detect_clients(include=("codex-cli", "gemini-cli"))

    assert detected == ("codex-cli",)


def test_uninstall_missing_file_is_noop_and_does_not_create_it(fake_home: Path) -> None:
    path = fake_home / ".claude" / "CLAUDE.md"

    outcome = uninstall_memory_protocol("claude-code")[0]

    assert outcome.successful is True
    assert outcome.changed is False
    assert not path.exists()


def test_cli_protocol_install_forwards_client(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[tuple[str, Path | None, str]] = []

    def fake_install(
        client: str,
        *,
        project_dir: Path | None = None,
        scope: str = "user",
    ) -> list[ProtocolInstallOutcome]:
        captured.append((client, project_dir, scope))
        return [
            ProtocolInstallOutcome(
                client_id="codex-cli",
                display_name="Codex CLI",
                instruction_path=Path("/fake/AGENTS.md"),
                successful=True,
                changed=True,
                skipped=False,
                detail="installed",
            )
        ]

    monkeypatch.setattr(cli_module, "install_memory_protocol", fake_install)

    result = _RUNNER.invoke(app, ["protocol", "install", "--client", "codex-cli"])

    assert result.exit_code == 0, result.output
    assert captured == [("codex-cli", None, "user")]
    assert "Codex CLI" in result.output
    assert "installed" in result.output


def test_cli_protocol_install_renders_manual_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_install(
        client: str,
        *,
        project_dir: Path | None = None,
        scope: str = "user",
    ) -> list[ProtocolInstallOutcome]:
        assert client == "cursor"
        assert project_dir is None
        assert scope == "user"
        return [
            ProtocolInstallOutcome(
                client_id="cursor",
                display_name="Cursor",
                instruction_path=None,
                successful=True,
                changed=False,
                skipped=True,
                detail="manual setup required; no user-global rules file",
                manual_instructions="Open Settings > Rules.\nPaste the protocol block.",
            )
        ]

    monkeypatch.setattr(cli_module, "install_memory_protocol", fake_install)

    result = _RUNNER.invoke(app, ["protocol", "install", "--client", "cursor"])

    assert result.exit_code == 0, result.output
    assert "[skip] Cursor" in result.output
    assert "Open Settings > Rules." in result.output
    assert "Paste the protocol block." in result.output


def test_setup_protocol_flag_is_opt_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, Path | None, str]] = []

    def fake_install(
        client: str,
        *,
        project_dir: Path | None = None,
        scope: str = "user",
    ) -> list[ProtocolInstallOutcome]:
        calls.append((client, project_dir, scope))
        return []

    monkeypatch.setattr(cli_module, "install_memory_protocol", fake_install)
    base_args = [
        "setup",
        "--vault",
        str(tmp_path),
        "--client",
        "none",
        "--no-index",
        "--yes",
    ]

    without_flag = _RUNNER.invoke(app, base_args)
    with_flag = _RUNNER.invoke(app, [*base_args, "--protocol"])

    assert without_flag.exit_code == 0, without_flag.output
    assert with_flag.exit_code == 0, with_flag.output
    assert calls == [(PROTOCOL_ALL, None, "user")]
    assert "No supported clients detected" in with_flag.output


def test_cli_cursor_project_install_and_uninstall_e2e(tmp_path: Path) -> None:
    project_dir = tmp_path / "code-project"
    resolved_rule_path = (project_dir / _CURSOR_RULE_RELATIVE_PATH).resolve()

    installed = _RUNNER.invoke(
        app,
        [
            "protocol",
            "install",
            "--client",
            "cursor",
            "--scope",
            "project",
            "--project",
            str(project_dir),
        ],
    )

    assert installed.exit_code == 0, installed.output
    assert str(resolved_rule_path) in installed.output
    assert "installed" in installed.output
    assert resolved_rule_path.read_bytes() == _canonical_cursor_rule_bytes()

    removed = _RUNNER.invoke(
        app,
        [
            "protocol",
            "uninstall",
            "--client",
            "cursor",
            "--scope",
            "project",
            "--project",
            str(project_dir),
        ],
    )

    assert removed.exit_code == 0, removed.output
    assert str(resolved_rule_path) in removed.output
    assert "removed" in removed.output
    assert not resolved_rule_path.exists()


def test_cli_cursor_project_defaults_to_resolved_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir = tmp_path / "code-project"
    project_dir.mkdir()
    monkeypatch.chdir(project_dir)
    rule_path = project_dir / _CURSOR_RULE_RELATIVE_PATH

    result = _RUNNER.invoke(
        app,
        ["protocol", "install", "--client", "cursor", "--scope", "project"],
    )

    assert result.exit_code == 0, result.output
    assert str(rule_path.resolve()) in result.output
    assert rule_path.read_bytes() == _canonical_cursor_rule_bytes()


def test_cli_cursor_both_scope_emits_manual_and_project_outcomes(
    fake_home: Path,
    tmp_path: Path,
) -> None:
    project_dir = tmp_path / "code-project"
    rule_path = (project_dir / _CURSOR_RULE_RELATIVE_PATH).resolve()

    result = _RUNNER.invoke(
        app,
        [
            "protocol",
            "install",
            "--client",
            "cursor",
            "--scope",
            "both",
            "--project",
            str(project_dir),
        ],
    )

    assert result.exit_code == 0, result.output
    assert result.output.count("Cursor:") == 2
    assert "[skip] Cursor: manual setup required" in result.output
    assert "Settings > Rules" in result.output
    assert str(rule_path) in result.output
    assert rule_path.is_file()
    assert not (fake_home / ".cursor").exists()


def test_setup_cursor_project_protocol_uses_cwd_not_vault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code_project = tmp_path / "code-project"
    vault = tmp_path / "vault"
    code_project.mkdir()
    monkeypatch.chdir(code_project)
    monkeypatch.setattr(
        setup_wizard,
        "resolve_mcp_invocation",
        lambda: MCPServerInvocation(command="datacron-mcp", args=()),
    )
    monkeypatch.setattr(mcp_clients, "_is_present", lambda client: client == "cursor")

    result = _RUNNER.invoke(
        app,
        [
            "setup",
            "--vault",
            str(vault),
            "--client",
            "cursor",
            "--scope",
            "project",
            "--protocol",
            "--no-index",
            "--yes",
        ],
    )

    assert result.exit_code == 0, result.output
    assert (vault / ".cursor" / "mcp.json").is_file()
    assert (code_project / _CURSOR_RULE_RELATIVE_PATH).read_bytes() == (
        _canonical_cursor_rule_bytes()
    )
    assert not (vault / _CURSOR_RULE_RELATIVE_PATH).exists()


def test_cli_protocol_rejects_unknown_client() -> None:
    result = _RUNNER.invoke(app, ["protocol", "install", "--client", "bogus"])

    assert result.exit_code == 1
    assert "Unknown protocol client" in result.output


def test_protocol_block_has_single_marked_source() -> None:
    lines = PROTOCOL_BLOCK.splitlines()

    assert lines[0] == PROTOCOL_MARKER_BEGIN
    assert lines[-1] == PROTOCOL_MARKER_END
    assert "datacron:contract id=datacron-memory version=" in PROTOCOL_BLOCK
    assert "session_context" in PROTOCOL_BLOCK
    assert "identity" in PROTOCOL_BLOCK
    assert "search_text" in PROTOCOL_BLOCK
    assert "create_note_ai" in PROTOCOL_BLOCK
    assert "contradiction_scan" in PROTOCOL_BLOCK
    assert "delete_note_section" in PROTOCOL_BLOCK
    assert "rename_note_section" in PROTOCOL_BLOCK
    assert "patch_note_preamble" in PROTOCOL_BLOCK
    assert "H2-H6" in PROTOCOL_BLOCK
    assert "ATX" in PROTOCOL_BLOCK
    assert "Setext" in PROTOCOL_BLOCK
    assert "note title" in PROTOCOL_BLOCK
    assert "shared AST selector" in PROTOCOL_BLOCK
    assert "fenced-code headings are ignored" in PROTOCOL_BLOCK
    assert "closing hashes are normalized" in PROTOCOL_BLOCK
    assert "not a journal" in PROTOCOL_BLOCK
    assert "request_id" in PROTOCOL_BLOCK
    assert "historical" in PROTOCOL_BLOCK
    assert "dominant-EOL" in PROTOCOL_BLOCK
    assert "strictly before the first Markdown heading" in PROTOCOL_BLOCK
    assert "heading_occurrence" in PROTOCOL_BLOCK
    assert "1-based" in PROTOCOL_BLOCK
    assert "heading_level" in PROTOCOL_BLOCK
    assert "exact expected_hash" in PROTOCOL_BLOCK
    assert "document order" in PROTOCOL_BLOCK
    assert "chunk_id" in PROTOCOL_BLOCK
    assert "lifecycle invalidation" in PROTOCOL_BLOCK
    assert "indexed: true" in PROTOCOL_BLOCK
    assert "datacron reindex" in PROTOCOL_BLOCK


def test_the_protocol_block_leaves_a_client_room_for_its_own_rules() -> None:
    """Windsurf uses WINDSURF_PROTOCOL_BLOCK, leaving ample reserve for user rules."""
    rendered = WINDSURF_PROTOCOL_BLOCK.replace("\n", "\r\n")
    reserve = _WINDSURF_GLOBAL_RULE_MAX_CHARS - len(rendered)
    assert reserve >= _USER_RULES_RESERVE_CHARS, (
        f"Windsurf block leaves only {reserve} characters of the "
        f"{_WINDSURF_GLOBAL_RULE_MAX_CHARS} budget"
    )


def test_the_windsurf_reserve_keeps_the_room_gained_by_contract_1_3_0() -> None:
    """Pin the room contract 1.3.0 gained, not the exact number.

    Folding duplicated rules away moved the Windsurf reserve from 59 characters to
    about 200. A later addition that eats that room again must fail here.
    """
    rendered = PROTOCOL_BLOCK.replace("\n", "\r\n")
    assert _WINDSURF_GLOBAL_RULE_MAX_CHARS - len(rendered) >= _CONTRACT_1_3_RESERVE_CHARS


@pytest.mark.parametrize(
    ("page", "heading"),
    [
        ("docs/en/faq.md", "## Why did the memory protocol install fail for Windsurf?"),
        (
            "docs/fr/faq.md",
            "## Pourquoi l'installation du protocole mémoire échoue-t-elle pour Windsurf ?",
        ),
    ],
)
def test_the_windsurf_budget_is_documented_with_its_real_limit(page: str, heading: str) -> None:
    """Until a shorter Windsurf block is decided, users must find the limit documented."""
    text = (Path(__file__).resolve().parents[2] / page).read_text(encoding="utf-8")
    assert heading in text
    section = text.split(heading, 1)[1].split("\n## ", 1)[0]
    assert str(_WINDSURF_GLOBAL_RULE_MAX_CHARS) in section
    assert "global_rules.md" in section


def test_an_instruction_file_that_is_a_link_is_refused(fake_home: Path) -> None:
    """Replacing a link with a regular file detaches a dotfiles repository.

    ``os.replace`` onto a symlink writes through the link's place, not through the
    link: the repository still holds the old file and nothing points at it any
    more, while the content Datacron wrote is the only copy. These are files the
    product does not own, so it refuses and names the target.
    """
    real = fake_home / "dotfiles" / "AGENTS.md"
    real.parent.mkdir(parents=True)
    real.write_text("# My instructions" + chr(10), encoding="utf-8")
    link = fake_home / ".codex" / "AGENTS.md"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(real)
    except OSError as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")

    with pytest.raises(ProtocolInstallError, match="is a link to"):
        _atomic_write_text(link, "replaced" + chr(10), has_bom=False)

    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "# My instructions" + chr(10)


def test_an_instruction_file_keeps_a_copy_of_what_it_replaced(fake_home: Path) -> None:
    """A file the product does not own is not rewritten without a way back."""
    path = fake_home / ".codex" / "AGENTS.md"
    path.parent.mkdir(parents=True)
    original = "# Mine" + chr(10) + chr(10) + "Notes I wrote." + chr(10)
    path.write_text(original, encoding="utf-8")

    _atomic_write_text(path, "# Replaced" + chr(10), has_bom=False)

    assert path.read_text(encoding="utf-8") == "# Replaced" + chr(10)
    backup = path.with_name(path.name + ".datacron-backup")
    assert backup.read_text(encoding="utf-8") == original


class TestInstallerRecoveryP3:
    """Two ways the installers refused work they should have done."""

    def test_an_empty_rule_file_is_written_rather_than_refused(self, fake_home: Path) -> None:
        """Zero bytes have no foreign content to protect.

        The guard exists to keep a user's own rules from being overwritten, and
        it fired on a file with nothing in it: a killed run, a crash between
        metadata and data, a New-Item or a placeholder committed to a
        repository all leave zero bytes, and the install was then permanently
        stuck on a message about content the file does not have.
        """
        path = fake_home / _VSCODE_RULE_RELATIVE_PATH
        path.parent.mkdir(parents=True)
        path.write_bytes(b"")

        outcomes = protocol.install_memory_protocol("vscode")

        assert outcomes[0].successful is True
        assert PROTOCOL_MARKER_BEGIN in path.read_text(encoding="utf-8")

    def test_a_file_holding_only_whitespace_is_also_written(self, fake_home: Path) -> None:
        """Blank lines are not content either, and read the same to a person."""
        path = fake_home / _VSCODE_RULE_RELATIVE_PATH
        path.parent.mkdir(parents=True)
        path.write_text("\n\n  \n", encoding="utf-8")

        outcomes = protocol.install_memory_protocol("vscode")

        assert outcomes[0].successful is True
        assert PROTOCOL_MARKER_BEGIN in path.read_text(encoding="utf-8")

    def test_real_foreign_content_is_still_refused(self, fake_home: Path) -> None:
        """Owned rule files must still refuse to overwrite foreign content."""
        path = fake_home / _VSCODE_RULE_RELATIVE_PATH
        path.parent.mkdir(parents=True)
        path.write_text("# My own rules\n", encoding="utf-8")

        outcomes = protocol.install_memory_protocol("vscode")

        assert outcomes[0].successful is False
        assert "refusing to overwrite" in outcomes[0].detail
        assert path.read_text(encoding="utf-8") == "# My own rules\n"

    @pytest.mark.parametrize(
        "existing",
        [b"", b"\n\n  \n"],
        ids=["empty", "whitespace-only"],
    )
    def test_codex_agents_file_without_content_receives_the_block(
        self, fake_home: Path, existing: bytes
    ) -> None:
        """Codex keeps its rules in a shared AGENTS.md; a blank one must not stall the install.

        These cases were first written against Codex and later moved to the VS Code
        owned file, which left the shared AGENTS.md path without them.
        """
        path = fake_home / ".codex" / "AGENTS.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(existing)

        outcomes = protocol.install_memory_protocol("codex-cli")

        assert outcomes[0].successful is True
        text = path.read_text(encoding="utf-8")
        assert text.startswith(existing.decode("utf-8"))
        assert text.count(PROTOCOL_MARKER_BEGIN) == 1

    def test_codex_agents_file_keeps_foreign_content_beside_the_block(
        self, fake_home: Path
    ) -> None:
        """AGENTS.md is shared with the user's own rules: append, never refuse or replace."""
        path = fake_home / ".codex" / "AGENTS.md"
        path.parent.mkdir(parents=True)
        path.write_text("# My own rules\n", encoding="utf-8")

        outcomes = protocol.install_memory_protocol("codex-cli")

        assert outcomes[0].successful is True
        text = path.read_text(encoding="utf-8")
        assert text.startswith("# My own rules\n")
        assert text.count(PROTOCOL_MARKER_BEGIN) == 1

    def test_client_detection_survives_a_platform_without_claude_desktop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One entry of the detection table decided the fate of the whole call.

        The table is built whole on every lookup, so detecting Cursor ran the
        Claude Desktop path resolver, which raises on any platform outside
        darwin, win32 and linux, and on Windows with APPDATA unset. The error
        subclasses RuntimeError and no caller catches it, so `datacron setup`
        aborted with a traceback after the reset had already removed the config
        and the index.
        """
        monkeypatch.setattr(
            mcp_clients,
            "config_path_for_platform",
            _raise_unsupported_platform,
        )

        assert mcp_clients._is_present(mcp_clients.CLAUDE_DESKTOP) is False
        assert mcp_clients._user_config_path(mcp_clients.CLAUDE_DESKTOP) is None
        # The question that used to fail was about a different client entirely.
        assert mcp_clients._user_config_path(mcp_clients.CURSOR) is not None
        assert isinstance(mcp_clients._is_present(mcp_clients.CURSOR), bool)


def _raise_unsupported_platform(*_args: object, **_kwargs: object) -> Path:
    raise ClaudeDesktopConfigError("unsupported platform: freebsd14")


def test_windsurf_compact_block_leaves_1500_char_user_reserve_and_installs_cleanly(
    fake_home: Path,
) -> None:
    rendered = WINDSURF_PROTOCOL_BLOCK.replace("\n", "\r\n")
    assert _WINDSURF_GLOBAL_RULE_MAX_CHARS - len(rendered) >= _USER_RULES_RESERVE_CHARS

    rules_path = fake_home / ".codeium" / "windsurf" / "memories" / "global_rules.md"
    rules_path.parent.mkdir(parents=True, exist_ok=True)
    user_rules = "# User Global Rules\n" + ("Keep rule text concise.\n" * 58)
    assert len(user_rules) >= 1300
    rules_path.write_text(user_rules, encoding="utf-8")

    outcomes = install_memory_protocol("windsurf")
    assert outcomes[0].successful is True
    assert outcomes[0].changed is True
    assert len(rules_path.read_text(encoding="utf-8")) <= _WINDSURF_GLOBAL_RULE_MAX_CHARS

    statuses = protocol_status("windsurf")
    clients = statuses["clients"]
    assert len(clients) == 1
    assert clients[0]["distribution"] == "current"
