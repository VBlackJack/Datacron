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
"""Guard the French coverage of the whole command line selected by ``DATACRON_LANG``."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

import pytest
import typer.rich_utils
from typer.testing import CliRunner

from datacron.cli import app
from datacron.cli_locale import ENV_CLI_LANG
from datacron.core.config import reset_settings_cache
from datacron.glossary import GlossaryImportError, parse_glossary_file
from datacron.i18n import DEFAULT_LOCALE, t
from datacron.setup_wizard import SETUP_PRESET_CHOICES, SetupPlan, apply_setup_preset
from datacron.team_template import TeamTemplateError, load_team_template

_ROOT: Final[Path] = Path(__file__).parents[2]
_SRC_DIR: Final[Path] = _ROOT / "src"
_PACKAGE_DIR: Final[Path] = _SRC_DIR / "datacron"
_LOCALES_DIR: Final[Path] = _PACKAGE_DIR / "i18n" / "locales"
_SUBPROCESS_TIMEOUT_SECONDS: Final[int] = 120
_WIDE_TERMINAL: Final[str] = "1000"
_MIN_COMMAND_COUNT: Final[int] = 40
_NESTED_COMMANDS: Final[tuple[str, ...]] = ("datacron ops repair", "datacron library audit")

# Walk the Click tree and print every help text. ``hasattr(cmd, "commands")`` is used
# instead of ``isinstance(click.Group)`` because Typer may vendor its own click.
_HELP_TREE_CODE: Final[str] = """
import json
from pathlib import Path
import typer.main
from datacron.cli import app

tree = {}

def walk(cmd, path):
    entry = {}
    if getattr(cmd, "help", None):
        entry["help"] = cmd.help
    if getattr(cmd, "short_help", None):
        entry["short_help"] = cmd.short_help
    for param in getattr(cmd, "params", []):
        if getattr(param, "help", None):
            entry["param:" + str(param.name)] = param.help
    tree[path] = entry
    if hasattr(cmd, "commands"):
        for name, child in cmd.commands.items():
            walk(child, path + " " + name)

walk(typer.main.get_command(app), "datacron")

from typer.testing import CliRunner

runner = CliRunner()
rendered = {
    " ".join(args): runner.invoke(app, [*args, "--help"], prog_name="datacron").output
    for args in ((), ("ops",))
}
print(json.dumps({"tree": tree, "rendered": rendered, "home": str(Path.home())}))
"""

# (path, key) pairs whose French help may equal the English one. Empty: every help text
# of the tree has a distinct French rendering, identifiers included.
_IDENTICAL_HELP_ALLOWLIST: Final[frozenset[tuple[str, str]]] = frozenset()

_CLI_MODULES: Final[tuple[str, ...]] = (
    "cli.py",
    "cli_backup.py",
    "cli_enterprise.py",
    "cli_support.py",
    "cli_help.py",
    "cli_library.py",
)
_LOGGER_METHODS: Final[frozenset[str]] = frozenset(
    {"debug", "info", "warning", "error", "exception", "critical", "log"}
)
_LOG_HELPERS: Final[frozenset[str]] = frozenset({"log_invocation", "_log_invocation"})
_TRANSLATORS: Final[frozenset[str]] = frozenset({"t", "ct"})
_DECLARATIONS: Final[frozenset[str]] = frozenset({"Option", "Argument"})
_TWO_WORDS: Final[re.Pattern[str]] = re.compile(r"[^\W\d_]+\s+[^\W\d_]+")

# English by design (plan D3): the constant must appear in the source, the reason says why.
_ENGLISH_BY_DESIGN: Final[dict[str, str]] = {
    "Vault not found: ": "datacron mcp serve runtime echo, MCP side stays English",
}


def _subprocess_env(home: Path, **extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("DATACRON_")}
    for name in ("HOMEDRIVE", "HOMEPATH"):
        env.pop(name, None)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["APPDATA"] = str(home / "AppData" / "Roaming")
    env["LOCALAPPDATA"] = str(home / "AppData" / "Local")
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["DATACRON_LOG_DIR"] = str(home / "logs")
    env["PYTHONPATH"] = str(_SRC_DIR)
    env["PYTHONIOENCODING"] = "cp1252"
    env.update(extra)
    return env


def _run_python(code: str, home: Path, *args: str, **env: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code, *args],
        capture_output=True,
        env=_subprocess_env(home, **env),
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("cp1252", errors="replace")
    return result.stdout.decode("cp1252")


def _catalog(name: str) -> dict[str, Any]:
    return json.loads((_LOCALES_DIR / name).read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _dig(node: dict[str, Any], dotted: str) -> str:
    for part in dotted.split("."):
        node = node[part]
    return str(node)


def _collapse(text: str) -> str:
    return " ".join(text.replace("\u2502", " ").split())


def _help_dump(home: Path, **env: str) -> dict[str, Any]:
    wide = {"TERMINAL_WIDTH": _WIDE_TERMINAL, "COLUMNS": _WIDE_TERMINAL, "NO_COLOR": "1"}
    return json.loads(_run_python(_HELP_TREE_CODE, home, **wide, **env))  # type: ignore[no-any-return]


@pytest.fixture(scope="module")
def child_home(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Throwaway profile for the help-dump children.

    The module-scoped dumps run before the function-scoped autouse isolation of
    ``tests/conftest.py``, so the children must never see the real profile. The system
    policy file is not redirectable (Windows reads ProgramData from the registry and
    ``DATACRON_POLICY_FILE`` only overlays it); it is only read, never written.
    """
    return tmp_path_factory.mktemp("help-dump-home")


@pytest.fixture(scope="module")
def help_dumps(child_home: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    return _help_dump(child_home), _help_dump(child_home, **{ENV_CLI_LANG: "fr"})


def test_help_dump_children_run_in_the_throwaway_profile(
    help_dumps: tuple[dict[str, Any], dict[str, Any]], child_home: Path
) -> None:
    for dump in help_dumps:
        assert Path(dump["home"]).resolve().is_relative_to(child_home.resolve()), dump["home"]


def test_help_tree_is_translated_everywhere(
    help_dumps: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    english, french = help_dumps[0]["tree"], help_dumps[1]["tree"]

    assert english.keys() == french.keys()
    assert len(english) >= _MIN_COMMAND_COUNT
    for nested in _NESTED_COMMANDS:
        assert nested in english, nested
    untranslated = [
        (path, key)
        for path, entry in english.items()
        for key, value in entry.items()
        if value and french[path].get(key) in (None, "", value)
        if (path, key) not in _IDENTICAL_HELP_ALLOWLIST
    ]
    assert not untranslated, untranslated[:10]
    assert sum(len(entry) for entry in english.values()) > _MIN_COMMAND_COUNT


@pytest.mark.parametrize(
    ("path", "key"),
    [("", "cli.app.help"), ("ops", "cli.ops.help")],
)
def test_rendered_help_is_french(
    help_dumps: tuple[dict[str, Any], dict[str, Any]], path: str, key: str
) -> None:
    rendered = _collapse(help_dumps[1]["rendered"][path])

    assert _collapse(_dig(_catalog("fr.json"), key)) in rendered
    assert _collapse(_dig(_catalog("en.json"), key)) not in rendered


def _is_named(func: ast.expr, names: frozenset[str]) -> bool:
    if isinstance(func, ast.Name):
        return func.id in names
    return isinstance(func, ast.Attribute) and func.attr in names


def _is_typer_constructor(func: ast.expr) -> bool:
    return _is_named(func, frozenset({"Typer"}))


def _is_logger_call(call: ast.Call) -> bool:
    func = call.func
    if _is_named(func, _LOG_HELPERS):
        return True
    if isinstance(func, ast.Attribute) and func.attr in _LOGGER_METHODS:
        owner = ast.unparse(func.value).lower()
        return "log" in owner
    return False


def _exempt_nodes(tree: ast.AST) -> set[int]:
    """Ids of every node whose string constants are not user-facing prose."""
    exempt: set[int] = set()

    def exempt_subtree(node: ast.AST) -> None:
        exempt.update(id(child) for child in ast.walk(node))

    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                exempt_subtree(first)
        elif isinstance(node, ast.Dict):
            for key in node.keys:
                if key is not None:
                    exempt_subtree(key)
        elif isinstance(node, ast.Call):
            if _is_logger_call(node):
                exempt_subtree(node)
            elif _is_named(node.func, _TRANSLATORS) and node.args:
                exempt_subtree(node.args[0])
            elif _is_named(node.func, _DECLARATIONS):
                for arg in node.args:
                    exempt_subtree(arg)
    return exempt


def _scan_cli_module(path: Path) -> tuple[list[str], list[str], int]:
    """Return (prose constants, help-contract violations, count of ``t(`` calls)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    exempt = _exempt_nodes(tree)
    prose: list[str] = []
    violations: list[str] = []
    translator_calls = 0
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in exempt
            and _TWO_WORDS.search(node.value)
        ):
            prose.append(node.value)
        if not isinstance(node, ast.Call):
            continue
        if _is_named(node.func, _TRANSLATORS):
            translator_calls += 1
        keywords = {kw.arg: kw.value for kw in node.keywords}
        # The root ``@app.callback()`` takes its help from ``typer.Typer(help=...)``, so a
        # callback is not required to repeat it; the Typer constructors are checked instead.
        needs_help = (
            isinstance(node.func, ast.Attribute) and node.func.attr == "command"
        ) or _is_typer_constructor(node.func)
        if needs_help and "help" not in keywords:
            violations.append(f"{path.name}:{node.lineno} command or Typer() without help=")
        help_value = keywords.get("help")
        if isinstance(help_value, ast.Constant) and isinstance(help_value.value, str):
            violations.append(f"{path.name}:{node.lineno} help= is a string literal")
    return prose, violations, translator_calls


def test_cli_modules_hold_no_untranslated_prose() -> None:
    allowed_hits: set[str] = set()
    problems: list[str] = []
    for name in _CLI_MODULES:
        prose, violations, translator_calls = _scan_cli_module(_PACKAGE_DIR / name)
        assert translator_calls > 0, f"{name}: the guard found no t( call, check the path"
        problems.extend(violations)
        for value in prose:
            if value in _ENGLISH_BY_DESIGN:
                allowed_hits.add(value)
            else:
                problems.append(f"{name}: {value[:70]!r}")
    assert not problems, problems[:15]
    assert allowed_hits == set(_ENGLISH_BY_DESIGN), "stale entry in the English allowlist"


@pytest.fixture
def french(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CliRunner:
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    monkeypatch.delenv("DATACRON_VAULT_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    # Typer reads GITHUB_ACTIONS, FORCE_COLOR and TERMINAL_WIDTH once, at import: on CI it
    # forces a colored 80-column console that splits error boxes across lines. Pin a plain,
    # wide console so each runtime message is matched whole, whatever the host sets.
    monkeypatch.setattr(typer.rich_utils, "FORCE_TERMINAL", False)
    monkeypatch.setattr(typer.rich_utils, "MAX_WIDTH", int(_WIDE_TERMINAL))
    reset_settings_cache()
    return CliRunner()


def _fr(key: str, **kwargs: object) -> str:
    return t(key, locale="fr", **kwargs)


def _en(key: str, **kwargs: object) -> str:
    return t(key, locale=DEFAULT_LOCALE, **kwargs)


def _invoke(runner: CliRunner, args: list[str]) -> str:
    result = runner.invoke(app, args)
    return _collapse(result.output)


def test_runtime_init_status_and_ops_inspect(
    french: CliRunner, tmp_path: Path, tmp_vault: Path
) -> None:
    fresh = tmp_path / "fresh"
    created = _invoke(french, ["init", str(fresh)])
    assert _fr("cli.init.initialized", vault_path=fresh) in created
    assert _en("cli.init.initialized", vault_path=fresh) not in created

    bare = tmp_path / "bare"
    bare.mkdir()
    status = _invoke(french, ["status", "--vault", str(bare)])
    assert _fr("cli.status.not_initialized") in status
    assert _en("cli.status.not_initialized") not in status

    inspected = _invoke(french, ["ops", "inspect", "--vault", str(tmp_vault)])
    assert _fr("cli.ops.no_blocked") in inspected
    assert _en("cli.ops.no_blocked") not in inspected


def test_runtime_setup_and_unregister_without_a_vault(french: CliRunner) -> None:
    setup = _invoke(french, ["setup", "--yes"])
    assert _collapse(_fr("cli.setup.vault_required_non_interactive")) in setup
    assert _collapse(_en("cli.setup.vault_required_non_interactive")) not in setup

    unregister = _invoke(french, ["unregister", "--yes"])
    assert _fr("cli.error.no_vault_root") in unregister
    assert _en("cli.error.no_vault_root") not in unregister


def test_runtime_eval_option_conflict(french: CliRunner, tmp_path: Path) -> None:
    questions = tmp_path / "questions.yaml"
    questions.write_text("questions: []\n", encoding="utf-8")

    rendered = _invoke(
        french, ["eval", "--questions", str(questions), "--save-baseline", "--compare"]
    )

    assert _fr("cli.eval.baseline_exclusive") in rendered
    assert _en("cli.eval.baseline_exclusive") not in rendered


def test_runtime_glossary_template_and_reorganize(
    french: CliRunner, tmp_path: Path, tmp_vault: Path
) -> None:
    init = french.invoke(app, ["init", str(tmp_vault)])
    assert init.exit_code == 0, init.output
    source = tmp_path / "terms.txt"
    source.write_text("a,b\n", encoding="utf-8")

    glossary = _invoke(french, ["glossary", "import", str(source), "--vault", str(tmp_vault)])
    assert _fr("glossary.cannot_infer_format", name=source.name) in glossary
    assert _en("glossary.cannot_infer_format", name=source.name) not in glossary

    missing = tmp_path / "missing.yaml"
    template = _invoke(french, ["template", "validate", str(missing)])
    assert _fr("team_template.not_found", path=missing) in template
    assert _en("team_template.not_found", path=missing) not in template

    report = _invoke(french, ["reorganize", "--vault", str(tmp_vault), "--dry-run"])
    assert _fr("cli.reorganize.report.no_rules") in report
    assert _en("cli.reorganize.report.no_rules") not in report


@pytest.mark.parametrize(
    "args",
    [
        ["graph-health", "--json"],
        ["compact-memory", "--json"],
        ["check", "--format", "json"],
        ["check", "--format", "sarif"],
        ["config", "get", "--json"],
    ],
    ids=["graph-health", "compact-memory", "check", "check-sarif", "config-get"],
)
def test_json_output_stays_english(
    args: list[str], tmp_path: Path, tmp_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    monkeypatch.delenv(ENV_CLI_LANG, raising=False)
    assert runner.invoke(app, ["init", str(tmp_vault)]).exit_code == 0
    full = [*args, "--vault", str(tmp_vault)]
    reference = runner.invoke(app, full)
    assert reference.exit_code == 0, reference.output

    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    reset_settings_cache()
    selected = runner.invoke(app, full)

    assert selected.exit_code == 0, selected.output
    assert isinstance(json.loads(selected.stdout), dict)
    assert selected.stdout == reference.stdout


def test_glossary_import_json_stays_english(
    tmp_path: Path, tmp_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    monkeypatch.delenv(ENV_CLI_LANG, raising=False)
    assert runner.invoke(app, ["init", str(tmp_vault)]).exit_code == 0
    source = tmp_path / "terms.json"
    source.write_text('{"api": ["interface"]}', encoding="utf-8")
    full = ["glossary", "import", str(source), "--dry-run", "--json", "--vault", str(tmp_vault)]
    reference = runner.invoke(app, full)
    assert reference.exit_code == 0, reference.output

    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    reset_settings_cache()
    selected = runner.invoke(app, full)

    assert selected.exit_code == 0, selected.output
    assert isinstance(json.loads(selected.stdout), dict)
    assert selected.stdout == reference.stdout


def test_non_cli_callers_stay_english_with_french_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_CLI_LANG, "fr")
    reset_settings_cache()
    source = tmp_path / "terms.txt"
    source.write_text("a,b\n", encoding="utf-8")
    missing = tmp_path / "missing.yaml"

    with pytest.raises(ValueError, match="bogus") as preset_error:
        apply_setup_preset("bogus", SetupPlan(vault_path=tmp_path))
    with pytest.raises(GlossaryImportError) as glossary_error:
        parse_glossary_file(source)
    with pytest.raises(TeamTemplateError) as template_error:
        load_team_template(missing)

    assert str(preset_error.value) == _en(
        "cli.setup.unknown_preset", preset="bogus", choices=", ".join(SETUP_PRESET_CHOICES)
    )
    assert str(glossary_error.value) == _en("glossary.cannot_infer_format", name=source.name)
    assert str(template_error.value) == _en("team_template.not_found", path=missing)
