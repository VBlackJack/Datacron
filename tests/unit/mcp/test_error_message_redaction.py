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
"""Error messages and guidance texts must survive the secret redactor unchanged."""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

from datacron.core.config import Settings
from datacron.mcp.server import DatacronApp, build_app

_SRC_ROOT: Final[Path] = Path(__file__).resolve().parents[3] / "src" / "datacron"
_LOCALES_DIR: Final[Path] = _SRC_ROOT / "i18n" / "locales"
_LOCALES: Final[tuple[str, ...]] = ("en.json", "fr.json")
_GUIDANCE_SECTION: Final[str] = "guidance"
_NEUTRAL_WORD: Final[str] = "value"
_REACH_PROOF_SUBPACKAGE: Final[Path] = _SRC_ROOT / "mcp" / "tools"
_MIN_LITERALS: Final[int] = 1000
_MESSAGE_CONSTANT_SUFFIX: Final[str] = "_MESSAGE"
_ERROR_CALLEE_SUFFIXES: Final[tuple[str, ...]] = ("Error", "Exception")


def _app(tmp_path: Path) -> DatacronApp:
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    settings = Settings(read_paths=[vault], write_paths=[vault], vault_root=vault)
    return build_app(settings=settings, vault_root=vault)


def _render(node: ast.expr, placeholder: str) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for piece in node.values:
            if isinstance(piece, ast.Constant) and isinstance(piece.value, str):
                parts.append(piece.value)
            else:
                parts.append(placeholder)
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _render(node.left, placeholder)
        right = _render(node.right, placeholder)
        if left is not None and right is not None:
            return left + right
    return None


def _callee_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _is_message_constant(target: ast.expr) -> bool:
    return isinstance(target, ast.Name) and target.id.endswith(_MESSAGE_CONSTANT_SUFFIX)


def _candidate(node: ast.AST) -> ast.expr | None:
    """Return the message expression a node carries, if it carries one."""
    if (
        isinstance(node, ast.Call)
        and node.args
        and _callee_name(node.func).endswith(_ERROR_CALLEE_SUFFIXES)
    ):
        return node.args[0]
    if (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and _is_message_constant(node.targets[0])
    ):
        return node.value
    if isinstance(node, ast.AnnAssign) and _is_message_constant(node.target):
        return node.value
    return None


def _literals(placeholder: str) -> Iterator[tuple[Path, int, str]]:
    for path in sorted(_SRC_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            candidate = _candidate(node)
            if candidate is None:
                continue
            text = _render(candidate, placeholder)
            if text is not None:
                yield path, candidate.lineno, text


def _guidance_strings() -> Iterator[tuple[str, str]]:
    def walk(value: Any, trail: str) -> Iterator[tuple[str, str]]:
        if isinstance(value, str):
            yield trail, value
        elif isinstance(value, dict):
            for key, item in value.items():
                yield from walk(item, f"{trail}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                yield from walk(item, f"{trail}[{index}]")

    for name in _LOCALES:
        data = json.loads((_LOCALES_DIR / name).read_text(encoding="utf-8"))
        yield from walk(data[_GUIDANCE_SECTION], f"{name}:{_GUIDANCE_SECTION}")


def _mangled(app: DatacronApp, text: str) -> bool:
    return bool(app.secret_redactor.redact_value(text) != text)


def _report(app: DatacronApp, failures: list[tuple[str, str]]) -> str:
    return "\n".join(
        f"{where}\n  original: {text}\n  redacted: {app.secret_redactor.redact_value(text)}"
        for where, text in failures
    )


def test_the_scan_reaches_subpackages_and_enough_literals() -> None:
    literals = list(_literals(_NEUTRAL_WORD))
    assert any(_REACH_PROOF_SUBPACKAGE in path.parents for path, _, _ in literals)
    assert len(literals) > _MIN_LITERALS


def test_error_messages_and_message_constants_survive_the_redactor(tmp_path: Path) -> None:
    app = _app(tmp_path)
    failures = [
        (f"{path.relative_to(_SRC_ROOT)}:{line}", text)
        for path, line, text in _literals(_NEUTRAL_WORD)
        if _mangled(app, text)
    ]
    assert not failures, "\n" + _report(app, failures)


def test_guidance_texts_survive_the_redactor(tmp_path: Path) -> None:
    app = _app(tmp_path)
    strings = list(_guidance_strings())
    assert {where.split(":")[0] for where, _ in strings} == set(_LOCALES)
    failures = [(where, text) for where, text in strings if _mangled(app, text)]
    assert not failures, "\n" + _report(app, failures)
