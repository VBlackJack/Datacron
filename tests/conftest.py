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
"""Shared pytest fixtures for the Datacron test suite.

The demo vault under ``tests/fixtures/demo-vault/`` is the canonical fixture
used by the core, MCP and indexing tests. ``tmp_vault`` copies that vault
into a per-test temporary directory so mutations stay isolated.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, NoReturn, cast

import pytest
from pydantic.fields import FieldInfo
from typer.testing import CliRunner
from ulid import ULID

from _env_guard import (
    diff_vault_configs,
    is_failure,
    snapshot_vault_configs,
    write_backup,
)
from datacron import doctor as doctor_mod
from datacron import setup_wizard
from datacron.cli_locale import ENV_CLI_LANG
from datacron.companion import api as companion_api
from datacron.config_contract import ENV_COMPANION_CONFIG
from datacron.core import logger as logger_module
from datacron.core import policy as policy_mod
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.hashing import hash_text
from datacron.core.logger import shutdown_logging
from datacron.core.models import Chunk, ChunkType, Note
from datacron.core.policy import ENV_POLICY_FILE
from datacron.core.vault import FilesystemVaultReader

NoteFactory = Callable[..., Note]
ChunkFactory = Callable[..., Chunk]

# Real vault configuration files named by the raw environment, recorded before collection
# (and so before the unit, integration and properties packages scrub the environment on import).
# pytest_sessionfinish compares them with the disk once the run is over.
_VAULT_CONFIG_SNAPSHOT: Final = snapshot_vault_configs()

# The CLI help is built when cli.py is imported at collection, so the language variable
# must be gone before any test module imports it.
os.environ.pop(ENV_CLI_LANG, None)

_DEMO_VAULT_DIR: Final[Path] = Path(__file__).parent / "fixtures" / "demo-vault"
FROZEN_TIMESTAMP: Final[datetime] = datetime(2026, 5, 17, 12, 0, 0, tzinfo=UTC)
_ORIGINAL_DEFAULT_SYSTEM_POLICY_PATH: Final[Callable[[], Path]] = (
    policy_mod.default_system_policy_path
)


def _settings_env_var(name: str, field: FieldInfo) -> str:
    """The environment variable pydantic-settings reads for one Settings field."""
    alias = field.validation_alias if isinstance(field.validation_alias, str) else field.alias
    if alias:
        return alias.upper()
    prefix = str(Settings.model_config.get("env_prefix", ""))
    return f"{prefix}{name}".upper()


# Derived from the model so that a new Settings field is stripped without editing this
# list; test_isolated_env_strips_every_settings_variable guards the derivation. The former
# manual list named no variable outside Settings; the three read outside Settings (policy
# file, CLI language, companion config) are appended by name below.
_ENV_VARS: Final[tuple[str, ...]] = tuple(
    sorted(
        {_settings_env_var(name, field) for name, field in Settings.model_fields.items()}
        | {ENV_POLICY_FILE, ENV_CLI_LANG, ENV_COMPANION_CONFIG}
    )
)
# Client installers locate their config files from the user profile (Path.home(),
# APPDATA, LOCALAPPDATA, XDG_CONFIG_HOME). A test that reaches one with a real profile
# rewrites the developer's own MCP client configs, so every test gets a private profile.
_PROFILE_DIR_NAME: Final[str] = "user-profile"
_PROFILE_ENV_DIRS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("HOME", ()),
    ("USERPROFILE", ()),
    ("APPDATA", ("AppData", "Roaming")),
    ("LOCALAPPDATA", ("AppData", "Local")),
    ("XDG_CONFIG_HOME", (".config",)),
)
# On Windows, expanduser falls back to these when USERPROFILE is missing.
_PROFILE_FALLBACK_ENV_VARS: Final[tuple[str, ...]] = ("HOMEDRIVE", "HOMEPATH")


def _isolate_user_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point every user-profile lookup at a fresh directory under ``tmp_path``."""
    profile = tmp_path / _PROFILE_DIR_NAME
    for key, parts in _PROFILE_ENV_DIRS:
        target = profile.joinpath(*parts)
        target.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(key, str(target))
    for key in _PROFILE_FALLBACK_ENV_VARS:
        monkeypatch.delenv(key, raising=False)
    return profile


def _refuse_real_registry() -> NoReturn:
    pytest.fail("a test reached the real Windows registry: replace setup_wizard._load_winreg")


@pytest.fixture(autouse=True)
def _no_real_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every test out of the developer's registry; a test that needs one fakes it."""
    monkeypatch.setattr(setup_wizard, "_load_winreg", _refuse_real_registry)


@pytest.fixture(autouse=True)
def _no_real_documents_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test proposes, and so writes into, the Documents folder of the developer."""
    monkeypatch.setattr("datacron.cli_support._windows_documents", lambda: None, raising=False)


@pytest.fixture(autouse=True)
def _no_real_known_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads or writes the Downloads folder or the desktop of the developer."""
    monkeypatch.setattr(
        "datacron.backup.destinations._windows_known_folder", lambda _identifier: None
    )


@pytest.fixture(autouse=True)
def _no_real_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test asks or changes the task scheduler of the machine that runs it."""

    async def refuse(arguments: list[str], seconds: float) -> tuple[int, str]:
        raise OSError("tests never reach the real scheduler")

    monkeypatch.setattr("datacron.backup.schedule._execute", refuse)


@pytest.fixture(autouse=True)
def _logging_outlives_no_captured_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hand the logger's error stream back before ``CliRunner`` closes the one it captured.

    The logger binds the error stream of the moment for the life of the process. A real
    process keeps it open to its end; ``CliRunner`` closes it after each invocation, and a
    later record was then written to a closed file by the listener thread.
    """
    isolation = CliRunner.isolation

    @contextlib.contextmanager
    def handing_back(runner: CliRunner, *args: Any, **kwargs: Any) -> Iterator[Any]:
        outside = sys.stderr
        with isolation(runner, *args, **kwargs) as streams:
            captured = sys.stderr
            try:
                yield streams
            finally:
                listener = logger_module._listener
                for handler in listener.handlers if listener is not None else ():
                    if getattr(handler, "stream", None) is captured:
                        cast("logging.StreamHandler[Any]", handler).setStream(outside)

    monkeypatch.setattr(CliRunner, "isolation", handing_back)


@pytest.fixture(autouse=True)
def _isolated_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[None]:
    """Strip Datacron env vars, isolate system policy, user profile, and logs."""
    for key in _ENV_VARS:
        monkeypatch.delenv(key, raising=False)
    _isolate_user_profile(monkeypatch, tmp_path)
    isolated_policy = tmp_path / "system-policy" / "policy.yaml"
    monkeypatch.setattr(policy_mod, "default_system_policy_path", lambda: isolated_policy)
    monkeypatch.setattr(doctor_mod, "default_system_policy_path", lambda: isolated_policy)
    monkeypatch.setenv("DATACRON_LOG_DIR", str(tmp_path / "logs"))
    reset_settings_cache()
    yield
    shutdown_logging()
    reset_settings_cache()


@pytest.fixture(scope="session", autouse=True)
def _isolated_session_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Strip Datacron variables and isolate the system policy path for wider-scoped fixtures.

    Pytest sets up module- and session-scoped fixtures before the function-scoped
    ``_isolated_env``, so they would otherwise see the developer's real environment
    (a real ``DATACRON_MEMORY_ROOT``, the real system policy file). Profile and log
    isolation stay per test, in ``_isolated_env``.
    """
    isolated_policy = tmp_path_factory.mktemp("session-system-policy") / "policy.yaml"
    with pytest.MonkeyPatch.context() as patch:
        for key in _ENV_VARS:
            patch.delenv(key, raising=False)
        patch.setattr(policy_mod, "default_system_policy_path", lambda: isolated_policy)
        patch.setattr(doctor_mod, "default_system_policy_path", lambda: isolated_policy)
        reset_settings_cache()
        yield
    reset_settings_cache()


@pytest.fixture
def real_default_system_policy_path(
    _isolated_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[], Path]:
    """Restore OS system-policy lookup for tests that inspect platform paths."""
    monkeypatch.setattr(
        policy_mod, "default_system_policy_path", _ORIGINAL_DEFAULT_SYSTEM_POLICY_PATH
    )
    monkeypatch.setattr(
        doctor_mod, "default_system_policy_path", _ORIGINAL_DEFAULT_SYSTEM_POLICY_PATH
    )
    return _ORIGINAL_DEFAULT_SYSTEM_POLICY_PATH


@pytest.fixture
def isolated_env_vars() -> frozenset[str]:
    """The variables the autouse isolation strips, for the guard test."""
    return frozenset(_ENV_VARS)


@pytest.fixture(scope="session")
def demo_vault_source() -> Path:
    """Return the read-only source path of the bundled demo vault."""
    assert _DEMO_VAULT_DIR.is_dir(), f"Demo vault missing at {_DEMO_VAULT_DIR}"
    return _DEMO_VAULT_DIR


@pytest.fixture
def tmp_vault(demo_vault_source: Path, tmp_path: Path) -> Path:
    """Copy the demo vault into ``tmp_path`` so tests may freely mutate it."""
    target = tmp_path / "vault"
    shutil.copytree(demo_vault_source, target)
    return target


@pytest.fixture
def vault_reader(tmp_vault: Path) -> FilesystemVaultReader:
    """A :class:`FilesystemVaultReader` bound to a freshly-copied demo vault."""
    return FilesystemVaultReader(tmp_vault)


@pytest.fixture
def configured_read_paths(monkeypatch: pytest.MonkeyPatch, tmp_vault: Path) -> Path:
    """Configure ``DATACRON_READ_PATHS`` to point at ``tmp_vault``."""
    monkeypatch.setenv("DATACRON_READ_PATHS", str(tmp_vault))
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(tmp_vault))
    reset_settings_cache()
    return tmp_vault


@pytest.fixture
def extra_read_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tmp_vault: Path,
) -> tuple[Path, Path]:
    """Configure two read roots separated by the OS path separator."""
    second = tmp_path / "second-vault"
    second.mkdir()
    raw = os.pathsep.join([str(tmp_vault), str(second)])
    monkeypatch.setenv("DATACRON_READ_PATHS", raw)
    reset_settings_cache()
    return tmp_vault, second


@pytest.fixture
def frozen_timestamp() -> datetime:
    """Deterministic timestamp for tests that need a fixed clock reference."""
    return FROZEN_TIMESTAMP


@pytest.fixture
def note_factory() -> NoteFactory:
    """Build :class:`Note` instances in-memory without touching the filesystem.

    Intended for downstream tests (e.g. chunker unit tests) that need to feed a
    populated Note into pure-function code paths. All fields can be overridden
    via kwargs; ``content_hash`` is recomputed from ``raw_content`` whenever
    the caller does not pin it explicitly.
    """

    def _build(**overrides: Any) -> Note:
        raw_content = overrides.pop("raw_content", "# Test Note\n\nBody.\n")
        content = overrides.pop("content", raw_content)
        defaults: dict[str, Any] = {
            "id": str(ULID()),
            "path": Path("vault") / "note.md",
            "rel_path": "note.md",
            "title": "Test Note",
            "frontmatter": {},
            "content": content,
            "raw_content": raw_content,
            "created": FROZEN_TIMESTAMP,
            "updated": FROZEN_TIMESTAMP,
            "content_hash": hash_text(raw_content),
            "tags": [],
            "aliases": [],
        }
        defaults.update(overrides)
        return Note.model_validate(defaults)

    return _build


@pytest.fixture
def chunk_factory(note_factory: NoteFactory) -> ChunkFactory:
    """Build :class:`Chunk` instances bound to a synthetic Note.

    The default chunk is a top-level narrative chunk with ordinal 0. Pass
    ``note=...`` to bind to an existing Note; otherwise a fresh one is built
    via :func:`note_factory`.
    """

    def _build(**overrides: Any) -> Chunk:
        note = overrides.pop("note", None) or note_factory()
        header_path = overrides.pop("header_path", "")
        ordinal = overrides.pop("ordinal", 0)
        content = overrides.pop("content", "Hello world.")
        defaults: dict[str, Any] = {
            "chunk_id": f"{note.id}::{header_path}::{ordinal:04d}",
            "note_id": note.id,
            "note_rel_path": note.rel_path,
            "header_path": header_path,
            "section_title": None,
            "chunk_type": ChunkType.NARRATIVE,
            "content": content,
            "ordinal": ordinal,
            "content_hash": hash_text(content),
            "token_count": max(1, len(content) // 4),
            "line_start": 1,
            "line_end": 1,
            "wikilinks_out": [],
            "lang": None,
        }
        defaults.update(overrides)
        return Chunk.model_validate(defaults)

    return _build


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail the run when a real vault configuration file changed during it.

    Only the controller compares: xdist workers inherit the same environment and would
    report the same change several times. The pre-run bytes go to a folder pytest never
    cleans (not the basetemp, which is rotated and may be wiped) and are printed; nothing is
    restored automatically. A file that could not be read at either end is reported but does
    not fail the run.
    """
    if hasattr(session.config, "workerinput"):
        return
    changes = diff_vault_configs(_VAULT_CONFIG_SNAPSHOT)
    if not changes:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")

    def say(line: str) -> None:
        if reporter is not None:
            reporter.write_line(line, red=True)
        else:
            print(line)

    say("")
    say(
        "A real vault configuration file changed during the test run (by a test or by "
        "another process, such as a running Datacron server), or could not be verified:"
    )
    for change in changes:
        note = " (could not be read before or after the run)" if change.kind == "unverified" else ""
        say(f"  {change.kind}: {change.path}{note}")
    failures = [change for change in changes if is_failure(change)]
    if failures:
        backup_dir: Path | None
        try:
            backup_dir = Path(tempfile.mkdtemp(prefix="datacron-vault-config-"))
        except OSError as exc:
            backup_dir = None
            say(f"  pre-run copies failed: no backup folder could be created ({exc})")
        for index, change in enumerate(failures):
            if backup_dir is None:
                break
            try:
                backup = write_backup(change, backup_dir, index)
            except OSError as exc:
                say(f"  pre-run copy failed for {change.path}: {exc}")
                continue
            if backup is None:
                say(f"  no pre-run copy for {change.path} (nothing readable before the run)")
            else:
                say(f"  pre-run copy: {backup}")
        say("Nothing was restored; compare and restore by hand if needed.")
        if session.exitstatus in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def _no_machine_write_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the panel from reading the developer's permission for the whole computer.

    It lives in the user's registry key on Windows, which no test may read. A test
    about that permission replaces this value itself.
    """
    monkeypatch.setattr(companion_api, "get_user_write_env", lambda: None)
