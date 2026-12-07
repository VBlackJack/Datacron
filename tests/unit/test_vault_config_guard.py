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
"""Guards that keep the test suite away from the developer's real vault configuration.

Reproduces the 2026-12-06 incident (a helper imported outside pytest with the shell's
``DATACRON_MEMORY_ROOT`` rewrote a real ``.datacron/VAULT.yaml``) and checks both layers
of the defence: the import-time scrub of the test packages and the session safety net in
``tests/conftest.py``.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from types import ModuleType
from typing import Final

import pytest

_TESTS_DIR: Final[Path] = Path(__file__).resolve().parents[1]
_ROOT: Final[Path] = _TESTS_DIR.parent
_SRC_DIR: Final[Path] = _ROOT / "src"
_ENV_MEMORY_ROOT: Final[str] = "DATACRON_MEMORY_ROOT"
_ENV_TARGET: Final[str] = "GUARD_TARGET"
_DROPPED_PREFIXES: Final[tuple[str, ...]] = ("DATACRON_", "PYTEST_", "COV_CORE_")
_SEEDED_CONFIG: Final[bytes] = b"schema_version: 1\nsentinel: seeded\n"
_SUBPROCESS_TIMEOUT_SECONDS: Final[int] = 180
_FAILURE_TAIL_CHARS: Final[int] = 3000
_XDIST_WORKERS: Final[str] = "2"


def _load_guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_env_guard", _TESTS_DIR / "_env_guard.py")
    assert spec is not None
    assert spec.loader is not None
    return importlib.util.module_from_spec(spec)


def _guard() -> ModuleType:
    module = sys.modules.get("_env_guard")
    if module is None:
        module = _load_guard()
        sys.modules["_env_guard"] = module
        assert module.__spec__ is not None
        assert module.__spec__.loader is not None
        try:
            module.__spec__.loader.exec_module(module)
        except BaseException:
            sys.modules.pop("_env_guard", None)
            raise
    return module


def _child_env(tmp_path: Path, extra: dict[str, str], *, pythonpath: list[Path]) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(_DROPPED_PREFIXES)
    }
    profile = tmp_path / "child-profile"
    for key, parts in (
        ("HOME", ()),
        ("USERPROFILE", ()),
        ("APPDATA", ("AppData", "Roaming")),
        ("LOCALAPPDATA", ("AppData", "Local")),
        ("XDG_CONFIG_HOME", (".config",)),
    ):
        target = profile.joinpath(*parts)
        target.mkdir(parents=True, exist_ok=True)
        env[key] = str(target)
    child_temp = tmp_path / "child-temp"
    child_temp.mkdir(exist_ok=True)
    for key in ("TEMP", "TMP", "TMPDIR"):
        env[key] = str(child_temp)
    env["PYTHONPATH"] = os.pathsep.join(str(path) for path in pythonpath)
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra)
    return env


def _run(args: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        capture_output=True,
        cwd=cwd,
        env=env,
        encoding="utf-8",
        errors="replace",
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )


def _tail(result: subprocess.CompletedProcess[str]) -> str:
    return (result.stdout + "\n" + result.stderr)[-_FAILURE_TAIL_CHARS:]


def _seed_memory_root(tmp_path: Path) -> tuple[Path, Path]:
    memory = tmp_path / "fake-memory"
    config = memory / ".datacron" / "VAULT.yaml"
    config.parent.mkdir(parents=True)
    config.write_bytes(_SEEDED_CONFIG)
    return memory, config


# --- (a) the incident and the import-time scrub ---------------------------------------


def test_helper_imported_outside_pytest_leaves_the_environment_vault_alone(
    tmp_path: Path,
) -> None:
    memory, config = _seed_memory_root(tmp_path)
    code = (
        "from tests.unit.test_doctor_client_runbook_vault import _dual_vault; "
        "import tempfile, pathlib; "
        "_dual_vault(pathlib.Path(tempfile.mkdtemp()))"
    )
    env = _child_env(tmp_path, {_ENV_MEMORY_ROOT: str(memory)}, pythonpath=[_SRC_DIR, _ROOT])
    result = _run(["-c", code], cwd=_ROOT, env=env)
    assert result.returncode == 0, _tail(result)
    assert config.read_bytes() == _SEEDED_CONFIG


def test_unit_package_imported_by_its_short_name_drops_datacron_variables(
    tmp_path: Path,
) -> None:
    env = _child_env(
        tmp_path,
        {_ENV_MEMORY_ROOT: str(tmp_path / "leak"), "DATACRON_RELIABILITY_VAULT": "kept"},
        pythonpath=[_SRC_DIR, _TESTS_DIR],
    )
    code = (
        "import unit, os; print(sorted(k for k in os.environ if k.upper().startswith('DATACRON_')))"
    )
    result = _run(["-c", code], cwd=_TESTS_DIR, env=env)
    assert result.returncode == 0, _tail(result)
    assert result.stdout.strip() == "['DATACRON_RELIABILITY_VAULT']"


def test_integration_package_drops_datacron_variables(tmp_path: Path) -> None:
    env = _child_env(
        tmp_path, {_ENV_MEMORY_ROOT: str(tmp_path / "leak")}, pythonpath=[_SRC_DIR, _TESTS_DIR]
    )
    code = (
        "import integration, os; "
        "print([k for k in os.environ if k.upper().startswith('DATACRON_')])"
    )
    result = _run(["-c", code], cwd=_TESTS_DIR, env=env)
    assert result.returncode == 0, _tail(result)
    assert result.stdout.strip() == "[]"


# --- (b) scrub semantics ---------------------------------------------------------------


def test_scrub_keeps_the_allow_listed_variable_and_drops_any_case() -> None:
    environ = {
        "DATACRON_RELIABILITY_VAULT": "keep",
        "datacron_memory_root": "drop",
        "DataCron_Log_Dir": "drop",
        "DATACRON_VAULT_ROOT": "drop",
        "PATH": "keep",
    }
    removed = _guard().scrub_datacron_env(environ)
    assert sorted(removed) == ["DATACRON_VAULT_ROOT", "DataCron_Log_Dir", "datacron_memory_root"]
    assert environ == {"DATACRON_RELIABILITY_VAULT": "keep", "PATH": "keep"}


# --- (c) snapshot and diff ---------------------------------------------------------------


def _env(**roots: Path) -> list[tuple[str, str]]:
    return [(name, str(path)) for name, path in roots.items()]


def test_empty_environment_is_a_no_op() -> None:
    guard = _guard()
    assert guard.snapshot_vault_configs([]) == ()
    assert guard.snapshot_vault_configs([(_ENV_MEMORY_ROOT, "  ")]) == ()
    assert guard.diff_vault_configs(()) == ()


def test_unchanged_file_reports_nothing(tmp_path: Path) -> None:
    guard = _guard()
    memory, _ = _seed_memory_root(tmp_path)
    before = guard.snapshot_vault_configs(_env(DATACRON_MEMORY_ROOT=memory))
    assert len(before) == 1
    assert before[0].exists is True
    assert guard.diff_vault_configs(before) == ()


def test_missing_file_stays_unchanged_until_created(tmp_path: Path) -> None:
    guard = _guard()
    before = guard.snapshot_vault_configs(_env(DATACRON_MEMORY_ROOT=tmp_path / "absent"))
    assert before[0].exists is False
    assert guard.diff_vault_configs(before) == ()
    config = tmp_path / "absent" / ".datacron" / "VAULT.yaml"
    config.parent.mkdir(parents=True)
    config.write_bytes(b"new")
    changes = guard.diff_vault_configs(before)
    assert [(change.kind, change.original) for change in changes] == [("created", None)]


def test_changed_file_is_reported_with_its_original_bytes(tmp_path: Path) -> None:
    guard = _guard()
    memory, config = _seed_memory_root(tmp_path)
    before = guard.snapshot_vault_configs(_env(DATACRON_VAULT_ROOT=memory))
    config.write_bytes(b"other")
    changes = guard.diff_vault_configs(before)
    assert [(change.kind, change.original) for change in changes] == [("changed", _SEEDED_CONFIG)]
    backups = guard.write_backups(changes, tmp_path / "backups")
    assert backups[config].read_bytes() == _SEEDED_CONFIG
    assert config.read_bytes() == b"other"


def test_deleted_file_is_reported(tmp_path: Path) -> None:
    guard = _guard()
    memory, config = _seed_memory_root(tmp_path)
    before = guard.snapshot_vault_configs(_env(DATACRON_RUNBOOK_VAULT=memory))
    config.unlink()
    changes = guard.diff_vault_configs(before)
    assert [(change.kind, change.original) for change in changes] == [("deleted", _SEEDED_CONFIG)]


def test_same_file_named_by_two_variables_is_snapshotted_once(tmp_path: Path) -> None:
    guard = _guard()
    memory, _ = _seed_memory_root(tmp_path)
    before = guard.snapshot_vault_configs(
        [
            (_ENV_MEMORY_ROOT, str(memory)),
            ("datacron_vault_root", str(memory)),
            ("DATACRON_RUNBOOK_VAULT", str(memory / ".." / memory.name)),
        ]
    )
    assert len(before) == 1


def test_unrelated_variables_are_ignored(tmp_path: Path) -> None:
    guard = _guard()
    memory, _ = _seed_memory_root(tmp_path)
    assert guard.snapshot_vault_configs([("DATACRON_LOG_DIR", str(memory))]) == ()


# --- (d) the session safety net ----------------------------------------------------------

_EDIT_TEST: Final[str] = textwrap.dedent(
    """
    import os
    from pathlib import Path


    def test_edit() -> None:
        Path(os.environ["GUARD_TARGET"]).write_text("edited by a test", encoding="utf-8")
    """
)
_NOOP_TEST: Final[str] = "def test_noop() -> None:\n    assert True\n"


def _child_pytest(
    tmp_path: Path, source: str, memory: Path, config: Path, extra_args: list[str]
) -> subprocess.CompletedProcess[str]:
    """Run a pytest whose rootdir is a bare folder and which loads the repo conftest."""
    child = tmp_path / "child-tests"
    child.mkdir()
    (child / "test_child.py").write_text(source, encoding="utf-8")
    env = _child_env(
        tmp_path,
        {_ENV_MEMORY_ROOT: str(memory), _ENV_TARGET: str(config)},
        pythonpath=[_SRC_DIR, _TESTS_DIR],
    )
    return _run(
        [
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "conftest",
            f"--rootdir={child}",
            f"--basetemp={tmp_path / 'child-basetemp'}",
            *extra_args,
            str(child / "test_child.py"),
        ],
        cwd=child,
        env=env,
    )


def _assert_net_fires(tmp_path: Path, extra_args: list[str]) -> None:
    memory, config = _seed_memory_root(tmp_path)
    result = _child_pytest(tmp_path, _EDIT_TEST, memory, config, extra_args)
    out = result.stdout + result.stderr
    assert result.returncode == 1, _tail(result)
    assert re.search(r"\b1 passed\b", result.stdout), _tail(result)
    assert str(config) in out, _tail(result)
    match = re.search(r"pre-run copy: (.+)", out)
    assert match is not None, _tail(result)
    assert Path(match.group(1).strip()).read_bytes() == _SEEDED_CONFIG
    assert config.read_text(encoding="utf-8") == "edited by a test"


def test_run_fails_when_a_test_edits_the_real_vault_configuration(tmp_path: Path) -> None:
    _assert_net_fires(tmp_path, [])


@pytest.mark.skipif(
    importlib.util.find_spec("xdist") is None, reason="pytest-xdist is not installed"
)
def test_run_fails_under_xdist_when_a_test_edits_the_real_vault_configuration(
    tmp_path: Path,
) -> None:
    _assert_net_fires(tmp_path, ["-n", _XDIST_WORKERS])


def test_run_stays_green_when_no_test_touches_the_vault_configuration(tmp_path: Path) -> None:
    memory, config = _seed_memory_root(tmp_path)
    result = _child_pytest(tmp_path, _NOOP_TEST, memory, config, [])
    assert result.returncode == 0, _tail(result)
    assert config.read_bytes() == _SEEDED_CONFIG


def _make_unreadable(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    original = Path.read_bytes

    def fake(self: Path) -> bytes:
        if self == target:
            raise PermissionError(13, "denied", str(self))
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", fake)


def test_relative_environment_value_is_stored_as_an_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard = _guard()
    memory, _ = _seed_memory_root(tmp_path)
    monkeypatch.chdir(tmp_path)
    before = guard.snapshot_vault_configs([(_ENV_MEMORY_ROOT, memory.name)])
    assert before[0].path.is_absolute()
    assert before[0].exists is True
    monkeypatch.chdir(tmp_path.parent)
    assert guard.diff_vault_configs(before) == ()


def test_file_that_becomes_unreadable_is_a_failing_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard = _guard()
    memory, config = _seed_memory_root(tmp_path)
    before = guard.snapshot_vault_configs(_env(DATACRON_MEMORY_ROOT=memory))
    _make_unreadable(monkeypatch, config)
    changes = guard.diff_vault_configs(before)
    assert [(change.kind, change.original) for change in changes] == [
        ("unreadable", _SEEDED_CONFIG)
    ]
    assert guard.is_failure(changes[0])


def test_unreadable_file_is_recorded_not_skipped(tmp_path: Path) -> None:
    guard = _guard()
    memory, config = _seed_memory_root(tmp_path)
    with pytest.MonkeyPatch.context() as patch:
        _make_unreadable(patch, config)
        before = guard.snapshot_vault_configs(_env(DATACRON_MEMORY_ROOT=memory))
        assert len(before) == 1
        assert (before[0].exists, before[0].readable) == (True, False)
        changes = guard.diff_vault_configs(before)
        assert [change.kind for change in changes] == ["unverified"]
        assert not guard.is_failure(changes[0])
    # Readable again at the end: still no baseline, so still not a failure.
    after = guard.diff_vault_configs(before)
    assert [change.kind for change in after] == ["unverified"]
    assert not guard.is_failure(after[0])


# --- the session hook: exit status and reporting -----------------------------------------

_EDIT_THEN_INTERRUPT_TEST: Final[str] = _EDIT_TEST + textwrap.dedent(
    """

    def test_interrupt() -> None:
        raise KeyboardInterrupt
    """
)
_SUBPROCESS_INTERRUPTED: Final[int] = 2


def test_interrupted_run_keeps_its_exit_status_but_reports_the_change(tmp_path: Path) -> None:
    memory, config = _seed_memory_root(tmp_path)
    result = _child_pytest(tmp_path, _EDIT_THEN_INTERRUPT_TEST, memory, config, [])
    assert result.returncode == _SUBPROCESS_INTERRUPTED, _tail(result)
    assert str(config) in result.stdout + result.stderr, _tail(result)


@pytest.mark.parametrize(
    ("patch", "expected"),
    [
        ("tempfile.mkdtemp = _boom", "pre-run copies failed"),
        ("pathlib.Path.write_bytes = _boom", "pre-run copy failed for"),
    ],
)
def test_failed_backup_write_still_prints_the_changed_path(
    tmp_path: Path, patch: str, expected: str
) -> None:
    memory, config = _seed_memory_root(tmp_path)
    prefix = textwrap.dedent(
        """
        import pathlib
        import tempfile


        def _boom(*args, **kwargs):
            raise OSError("disk full")


        """
    )
    source = prefix + patch + "\n" + _EDIT_TEST
    result = _child_pytest(tmp_path, source, memory, config, [])
    assert result.returncode == 1, _tail(result)
    out = result.stdout + result.stderr
    assert "1 passed" in result.stdout, _tail(result)
    assert str(config) in out, _tail(result)
    assert expected in out, _tail(result)


# --- (e) the session fixture on its own --------------------------------------------------

_SESSION_PROBE: Final[str] = textwrap.dedent(
    """
    import os
    from pathlib import Path

    import pytest

    from datacron.core.config import Settings


    @pytest.fixture(scope="module")
    def module_view(tmp_path_factory: pytest.TempPathFactory) -> tuple[list[str], object]:
        root = tmp_path_factory.mktemp("probe-vault")
        settings = Settings(read_paths=[root], vault_root=root)
        names = sorted(k for k in os.environ if k.upper().startswith("DATACRON_"))
        return names, settings.memory_root


    def test_module_fixture_sees_no_datacron_variable(module_view) -> None:
        assert module_view == ([], None)
    """
)


def test_session_fixture_scrubs_the_environment_without_the_package_scrub(
    tmp_path: Path,
) -> None:
    """The child folder has no ``__init__.py``, so only ``_isolated_session_env`` can help."""
    memory, config = _seed_memory_root(tmp_path)
    result = _child_pytest(tmp_path, _SESSION_PROBE, memory, config, [])
    assert result.returncode == 0, _tail(result)
    assert re.search(r"\b1 passed\b", result.stdout), _tail(result)
