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
"""The Companion never lies about a folder: no silent creation, no false state."""

from __future__ import annotations

import asyncio
import http.client
import json
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager, suppress
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from datacron import bootstrap, setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.companion import api as companion_api
from datacron.companion import server as companion_server
from datacron.companion.api import (
    companion_i18n_bundle,
    export_companion_audit,
    get_companion_doctor,
    get_companion_history,
    get_companion_state,
    get_companion_stats,
    list_companion_notes,
    run_companion_backup,
    run_companion_compaction,
    run_companion_graph_health,
    run_companion_mcp_setup,
    run_companion_migration,
    run_companion_search,
    run_companion_sync,
    save_companion_preferences,
    save_companion_topology,
    save_vault_config,
)
from datacron.companion.folders import CompanionRefusalError, check_folder, clean_folder_text
from datacron.companion.inbox import (
    get_companion_inbox_diff,
    list_companion_inbox,
    revert_companion_inbox,
    review_companion_inbox,
)
from datacron.companion.server import TOKEN_HEADER_NAME, create_companion_server
from datacron.companion.ui import render_companion_html
from datacron.config_contract import (
    ConfigCasConflictError,
    read_companion_profile,
    write_companion_profile_cas,
)
from datacron.core.config import reset_settings_cache
from datacron.core.durability import VaultLockBusyError
from datacron.i18n import t

Route = Callable[..., Coroutine[Any, Any, Any]]

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _profile(tmp_path: Path, **values: Any) -> Path:
    path = tmp_path / "companion.json"
    write_companion_profile_cas(
        {"ui_language": "fr", "memory_vault_path": "", **values}, path=path, expect_absent=True
    )
    return path


def _hash(profile: Path) -> str:
    return read_companion_profile(profile).content_hash


def _save(profile: Path, values: dict[str, Any], **extra: Any) -> dict[str, Any]:
    payload = {"expected_hash": _hash(profile), "profile": values, **extra}
    return asyncio.run(save_companion_topology(payload, profile_path=profile))


def _refused(profile: Path, values: dict[str, Any], **extra: Any) -> CompanionRefusalError:
    with pytest.raises(CompanionRefusalError) as caught:
        _save(profile, values, **extra)
    return caught.value


def _tree(root: Path) -> set[str]:
    return {item.relative_to(root).as_posix() for item in root.rglob("*")}


def _vaults(tmp_path: Path) -> tuple[Path, Path, Path]:
    docs, memory = tmp_path / "docs", tmp_path / "memory"
    initialize_vault(docs)
    initialize_vault(memory)
    profile = _profile(tmp_path, vault_path=str(docs), memory_vault_path=str(memory))
    return docs, memory, profile


def _deny(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Make any folder called ``name`` behave like one the system cannot reach."""
    real_stat = Path.stat

    def denied(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == name:
            raise PermissionError("denied")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", denied)


# -- folders.py ---------------------------------------------------------------


def test_folder_text_is_cleaned_of_spaces_and_one_pair_of_quotes() -> None:
    assert clean_folder_text('  "C:\\My Notes"  ') == "C:\\My Notes"
    assert clean_folder_text('""x""') == '"x"'
    assert clean_folder_text('"') == '"'


def test_folder_states(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "file.md").write_text("x", encoding="utf-8")
    assert check_folder(tmp_path) == "ready"
    assert check_folder(tmp_path / "nothing" / "here") == "missing"
    assert check_folder(tmp_path / "file.md") == "not_folder"
    assert check_folder(tmp_path / "file.md" / "below") == "not_folder"
    _deny(monkeypatch, "locked")
    assert check_folder(tmp_path / "locked") == "unreachable"


# -- saving the vaults ---------------------------------------------------------


def test_a_new_folder_is_created_only_after_its_exact_path_is_accepted(tmp_path: Path) -> None:
    profile = _profile(tmp_path)
    docs, memory = tmp_path / "vualt", tmp_path / "memory"
    values = {"vault_path": str(docs), "memory_vault_path": str(memory)}

    question = _refused(profile, values)
    assert (question.code, question.field) == ("folder_missing", "vault_path")
    assert question.http_status == HTTPStatus.CONFLICT
    assert question.path == str(docs.resolve())
    assert question.path in str(question)
    # A blanket "yes" is not an answer.
    assert _refused(profile, values, create_missing=True).path == question.path

    # Accepting one folder accepts nothing else.
    second = _refused(profile, values, create_missing=[question.path])
    assert second.field == "memory_vault_path"
    assert not docs.exists()
    assert not memory.exists()
    assert read_companion_profile(profile).profile.vault_path == ""

    state = _save(profile, values, create_missing=[question.path, second.path])
    assert state["readiness"]["vault_mode"] == "dual"
    assert state["readiness"]["folder_missing"] is None
    assert (memory / ".datacron" / "VAULT.yaml").is_file()
    assert docs.is_dir()


@pytest.mark.parametrize("gone", ["docs", "memory"])
def test_a_saved_folder_that_disappeared_is_never_created_again(tmp_path: Path, gone: str) -> None:
    docs, memory, profile = _vaults(tmp_path)
    shutil.rmtree(tmp_path / gone)
    values = {"vault_path": str(docs), "memory_vault_path": str(memory), "ui_language": "en"}

    state = _save(profile, values)

    assert not (tmp_path / gone).exists()
    assert read_companion_profile(profile).profile.ui_language == "en"
    field = "vault_path" if gone == "docs" else "memory_vault_path"
    assert state["readiness"]["folder_missing"] == {
        "field": field,
        "path": str((tmp_path / gone).resolve()),
    }
    # The existing keys keep their meaning.
    assert state["readiness"]["vault_mode"] == "dual"
    assert state["readiness"]["vault_ready"] is (gone != "docs")

    asyncio.run(
        save_companion_preferences({"preferences": {"ui_language": "fr"}}, profile_path=profile)
    )
    assert not (tmp_path / gone).exists()


def test_a_single_vault_that_is_gone_is_reported_missing(tmp_path: Path) -> None:
    profile = _profile(tmp_path, vault_path=str(tmp_path / "gone"))
    readiness = asyncio.run(get_companion_state(profile))["readiness"]
    assert readiness["folder_missing"]["field"] == "vault_path"
    assert readiness["vault_mode"] == "unconfigured"
    assert not (tmp_path / "gone").exists()


def test_an_environment_memory_folder_is_not_missed_without_a_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATACRON_MEMORY_ROOT", str(tmp_path / "gone"))
    reset_settings_cache()

    readiness = asyncio.run(get_companion_state(_profile(tmp_path)))["readiness"]

    assert readiness["folder_missing"] is None
    assert readiness["vault_mode"] == "unconfigured"
    assert not (tmp_path / "gone").exists()


def test_a_quoted_path_is_stored_clean(tmp_path: Path) -> None:
    profile = _profile(tmp_path)
    docs, extra = tmp_path / "docs", tmp_path / "extra"
    initialize_vault(docs)
    extra.mkdir()

    _save(profile, {"vault_path": f' "{docs}" ', "extra_read_vaults": {"ref": f'"{extra}"'}})

    stored = read_companion_profile(profile).profile
    assert stored.vault_path == str(docs)
    assert stored.extra_read_vaults == {"ref": str(extra)}


@pytest.mark.parametrize("field", ["vault_path", "memory_vault_path", "extra_read_vaults"])
@pytest.mark.parametrize(
    ("kind", "code"),
    [("file", "not_folder"), ("relative", "relative_path"), ("unreachable", "unreachable")],
)
def test_an_unusable_path_is_refused_before_any_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, kind: str, code: str
) -> None:
    docs = tmp_path / "docs"
    initialize_vault(docs)
    profile = _profile(tmp_path, vault_path=str(docs))
    before = profile.read_bytes()
    (tmp_path / "note.md").write_text("x", encoding="utf-8")
    bad = {
        "file": str(tmp_path / "note.md"),
        "relative": "notes",
        "unreachable": str(tmp_path / "locked"),
    }[kind]
    _deny(monkeypatch, "locked")
    values: dict[str, Any] = {"vault_path": str(docs)}
    values[field] = {"ref": bad} if field == "extra_read_vaults" else bad

    refusal = _refused(profile, values)

    assert (refusal.code, refusal.field) == (code, field)
    assert refusal.http_status == HTTPStatus.BAD_REQUEST
    key = "relative" if kind == "relative" else code
    path = "" if kind == "relative" else str(Path(bad).resolve())
    assert str(refusal) == t(f"companion.errors.{key}", locale="fr", path=path)
    assert profile.read_bytes() == before


def test_an_unchanged_bad_value_does_not_block_a_save(tmp_path: Path) -> None:
    (tmp_path / "note.md").write_text("x", encoding="utf-8")
    profile = _profile(tmp_path, vault_path=str(tmp_path / "note.md"))

    _save(profile, {"vault_path": str(tmp_path / "note.md"), "ui_language": "en"})

    assert read_companion_profile(profile).profile.ui_language == "en"


def test_an_empty_main_folder_is_refused_only_when_one_is_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    initialize_vault(docs)
    stored = _profile(tmp_path, vault_path=str(docs))
    refusal = _refused(stored, {"vault_path": '""'})
    assert (refusal.code, refusal.field) == ("vault_path_required", "vault_path")
    assert read_companion_profile(stored).profile.vault_path == str(docs)

    environment = tmp_path / "environment"
    environment.mkdir()
    monkeypatch.setenv("DATACRON_VAULT_ROOT", str(docs))
    reset_settings_cache()
    try:
        fresh = _profile(environment)
        state = _save(fresh, {"vault_path": "", "ui_language": "en"})
    finally:
        reset_settings_cache()
    assert state["readiness"]["vault_ready"] is True
    assert read_companion_profile(fresh).profile.vault_path == ""


def test_a_missing_extra_folder_is_a_question_and_is_never_created(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    initialize_vault(docs)
    profile = _profile(tmp_path, vault_path=str(docs))
    values = {"vault_path": str(docs), "extra_read_vaults": {"usb": str(tmp_path / "usb")}}

    question = _refused(profile, values)
    assert (question.code, question.http_status) == ("extra_missing", HTTPStatus.CONFLICT)
    assert read_companion_profile(profile).profile.extra_read_vaults == {}

    _save(profile, values, keep_missing=[question.path])
    assert not (tmp_path / "usb").exists()
    # Once saved, the same absent mount no longer asks.
    _save(profile, {**values, "ui_language": "en"})


@pytest.mark.parametrize("had_profile", [True, False])
def test_a_folder_that_cannot_be_prepared_leaves_a_page_able_to_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, had_profile: bool
) -> None:
    old = tmp_path / "old"
    initialize_vault(old)
    profile = _profile(tmp_path, vault_path=str(old)) if had_profile else tmp_path / "c.json"
    new = tmp_path / "deep" / "new"
    values = {"vault_path": str(new), "ui_language": "fr"}

    def full_disk(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(companion_api, "initialize_vault", full_disk)
        refusal = _refused(profile, values, create_missing=[str(new.resolve())])

    assert refusal.code == "folder_failed"
    assert not (tmp_path / "deep").exists()
    assert refusal.payload()["profile_hash"] == _hash(profile)
    stored = read_companion_profile(profile).profile.vault_path
    assert stored == (str(old) if had_profile else str(new))
    key = "folder_failed_unchanged" if had_profile else "folder_failed_saved"
    assert str(refusal) == t(
        f"companion.errors.{key}", locale="fr", path=str(new.resolve()), detail="disk full"
    )

    # The cause is fixed: the next save, with the list the page kept, creates the folder.
    state = _save(profile, values, create_missing=[str(new.resolve())])
    assert state["readiness"]["folder_missing"] is None
    assert (new / ".datacron" / "VAULT.yaml").is_file()


@pytest.mark.parametrize("stuck", [False, True])
def test_a_failed_settings_file_write_leaves_no_new_folder_or_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stuck: bool
) -> None:
    old = tmp_path / "old"
    initialize_vault(old)
    profile = _profile(tmp_path, vault_path=str(old))
    new = tmp_path / "deep" / "new"

    def refused_write(path: Path, *_args: Any, **_kwargs: Any) -> Any:
        if stuck:
            (path.parent / "left.tmp").write_text("x", encoding="utf-8")
        raise PermissionError(13, "Access is denied", str(path))

    monkeypatch.setattr(bootstrap, "atomic_durable_write", refused_write)
    refusal = _refused(profile, {"vault_path": str(new)}, create_missing=[str(new.resolve())])

    key = "folder_failed_leftover" if stuck else "folder_failed_unchanged"
    # The reason alone: the system text would repeat the path with doubled backslashes.
    assert str(refusal) == t(
        f"companion.errors.{key}",
        locale="fr",
        path=str(new.resolve()),
        detail="Access is denied",
    )
    assert (tmp_path / "deep").exists() is stuck
    assert read_companion_profile(profile).profile.vault_path == str(old)


@pytest.mark.parametrize("field", ["vault_path", "memory_vault_path", "extra_read_vaults"])
def test_a_refused_layout_or_home_folder_names_its_field(tmp_path: Path, field: str) -> None:
    docs = tmp_path / "docs"
    initialize_vault(docs)
    profile = _profile(tmp_path, vault_path=str(docs))
    values: dict[str, Any] = {"vault_path": str(docs)}
    if field == "vault_path":
        values["vault_path"] = str(Path.home())
    elif field == "memory_vault_path":
        values[field] = str(docs / "memory")
    else:
        values[field] = {"ref": str(docs / "ref")}

    refusal = _refused(profile, values)

    assert (refusal.field, refusal.http_status) == (field, HTTPStatus.BAD_REQUEST)
    assert refusal.code == ("home_folder" if field == "vault_path" else "topology_overlap")


@pytest.mark.parametrize("field", ["vault_path", "memory_vault_path", "extra_read_vaults"])
def test_a_new_relative_text_is_refused_even_for_the_stored_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    docs, memory, profile = _vaults(tmp_path)
    extra = tmp_path / "extra"
    extra.mkdir()
    stored: dict[str, Any] = {"vault_path": str(docs), "memory_vault_path": str(memory)}
    _save(profile, {**stored, "extra_read_vaults": {"ref": str(extra)}})
    before = profile.read_bytes()
    monkeypatch.chdir(tmp_path)
    relative = {"vault_path": "docs", "memory_vault_path": "memory"}.get(field, {"ref": "extra"})

    refusal = _refused(profile, {**stored, field: relative})

    assert (refusal.code, refusal.field) == ("relative_path", field)
    assert profile.read_bytes() == before


def test_a_renamed_prefix_of_an_absent_extra_folder_does_not_block_a_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    initialize_vault(docs)
    absent = str(tmp_path / "locked")
    profile = _profile(tmp_path, vault_path=str(docs), extra_read_vaults={"usb": absent})
    _deny(monkeypatch, "locked")

    _save(profile, {"vault_path": str(docs), "extra_read_vaults": {"disk": absent}})

    assert read_companion_profile(profile).profile.extra_read_vaults == {"disk": absent}


def test_the_state_asks_the_disk_once_per_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, memory, profile = _vaults(tmp_path)
    shutil.rmtree(docs)
    asked: list[Path] = []
    real = companion_api._is_folder

    def counted(path: Path) -> bool:
        asked.append(path)
        return real(path)

    def no_parent_walk(path: Path) -> Any:
        raise AssertionError(f"the state must not walk the parents of {path}")

    monkeypatch.setattr(companion_api, "_is_folder", counted)
    monkeypatch.setattr(companion_api, "check_folder", no_parent_walk)

    readiness = asyncio.run(get_companion_state(profile))["readiness"]

    assert readiness["folder_missing"]["field"] == "vault_path"
    assert readiness["vault_ready"] is False
    # The notice names every missing folder, so the memory root is looked at too, once.
    assert asked == [docs.resolve(), memory.resolve()]
    asked.clear()
    initialize_vault(docs)
    asyncio.run(get_companion_state(profile))
    assert asked == [docs.resolve(), memory.resolve()]


def test_a_refused_settings_value_names_its_field(tmp_path: Path) -> None:
    _docs, _memory, profile = _vaults(tmp_path)

    with pytest.raises(CompanionRefusalError) as caught:
        asyncio.run(
            save_vault_config(
                {"values": {"query_expansion": {"k": "not a list"}}}, profile_path=profile
            )
        )

    assert (caught.value.code, caught.value.field) == ("invalid_value", "query_expansion")


# -- every route that writes ---------------------------------------------------

_HASH = "0" * 64
_ROUTES: list[tuple[Route, dict[str, Any]]] = [
    (run_companion_sync, {}),
    (run_companion_sync, {"rebuild": True}),
    (run_companion_mcp_setup, {"client": "all"}),
    (run_companion_migration, {}),
    (run_companion_migration, {"cleanup_only": True, "confirm_cleanup": True}),
    (run_companion_compaction, {"dry_run": False}),
    (run_companion_compaction, {"dry_run": True}),
    (save_vault_config, {"values": {"archive_tags": ["old"]}}),
    (revert_companion_inbox, {"operation_id": "op", "expected_hash": _HASH}),
    (review_companion_inbox, {"operation_id": "op", "reviewed": True}),
    (list_companion_inbox, {}),
    (get_companion_inbox_diff, {"operation_id": "op"}),
    (get_companion_history, {}),
    (run_companion_search, {"query": "x"}),
    (list_companion_notes, {}),
    (run_companion_graph_health, {}),
    (get_companion_doctor, {}),
    (get_companion_stats, {}),
    (export_companion_audit, {}),
]


@pytest.mark.parametrize("gone", ["docs", "memory"])
@pytest.mark.parametrize(
    ("route", "payload"),
    _ROUTES,
    ids=[f"{route.__name__}-{index}" for index, (route, _payload) in enumerate(_ROUTES)],
)
def test_no_route_works_on_or_recreates_a_folder_that_is_gone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: Route,
    payload: dict[str, Any],
    gone: str,
) -> None:
    _docs, _memory, profile = _vaults(tmp_path)
    shutil.rmtree(tmp_path / gone)

    async def no_setup(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("setup must not run")

    monkeypatch.setattr(companion_api, "run_setup", no_setup)
    before = _tree(tmp_path)

    with pytest.raises(CompanionRefusalError) as caught:
        asyncio.run(route(payload, profile_path=profile))

    assert caught.value.code == "folder_missing"
    assert caught.value.path == str((tmp_path / gone).resolve())
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("gone", ["docs", "memory"])
def test_a_backup_creates_nothing_in_a_folder_that_is_gone(tmp_path: Path, gone: str) -> None:
    _docs, _memory, profile = _vaults(tmp_path)
    shutil.rmtree(tmp_path / gone)

    # A refusal is as good as an answer here: only what is left on disk matters.
    with suppress(Exception):
        asyncio.run(run_companion_backup({}, profile_path=profile))

    assert not (tmp_path / gone).exists()


def test_setup_does_not_recreate_the_memory_vault_of_an_existing_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, gone = tmp_path / "docs", tmp_path / "gone-memory"
    initialize_vault(docs)
    profile = _profile(tmp_path, vault_path=str(docs))
    entry = {"DATACRON_VAULT_ROOT": str(docs), "DATACRON_MEMORY_ROOT": str(gone)}
    monkeypatch.setattr(setup_wizard, "_existing_vault_envs", lambda *_args: [entry])

    async def no_setup(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("setup must not run")

    monkeypatch.setattr(companion_api, "run_setup", no_setup)

    with pytest.raises(CompanionRefusalError) as caught:
        asyncio.run(run_companion_mcp_setup({"client": "all"}, profile_path=profile))

    assert caught.value.path == str(gone.resolve())
    assert not gone.exists()


def test_a_migration_may_create_a_new_memory_vault_but_no_docs_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    initialize_vault(docs)
    profile = _profile(tmp_path, vault_path=str(docs))
    reached: list[tuple[Path, Path]] = []

    async def engine(vault: Path, memory: Path, **_kwargs: Any) -> Any:
        reached.append((vault, memory))
        raise OSError("stop here")

    monkeypatch.setattr(companion_api, "migrate_vault_to_dual", engine)
    payload = {"vault_path": f'"{docs}"', "memory_vault_path": str(tmp_path / "new")}
    with pytest.raises(ValueError, match="stop here"):
        asyncio.run(run_companion_migration(payload, profile_path=profile))
    assert reached == [(docs, tmp_path / "new")]

    typo = str(tmp_path / "typo")
    for values, code in (
        ({"vault_path": str(docs), "memory_vault_path": "relative"}, "relative_path"),
        ({"vault_path": typo, "memory_vault_path": str(tmp_path / "new")}, "folder_missing"),
    ):
        with pytest.raises(CompanionRefusalError) as caught:
            asyncio.run(run_companion_migration(values, profile_path=profile))
        assert caught.value.code == code
    assert not (tmp_path / "typo").exists()
    assert len(reached) == 1


# -- HTTP ----------------------------------------------------------------------


@contextmanager
def _serve(profile: Path) -> Iterator[Callable[[str, dict[str, Any]], tuple[int, Any]]]:
    server, url, token = create_companion_server(profile_path=profile, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
        address = urlparse(url)
        connection = http.client.HTTPConnection(address.netloc, timeout=30)
        try:
            connection.request(
                "POST",
                f"/{path}",
                body=json.dumps(body).encode("utf-8"),
                headers={TOKEN_HEADER_NAME: token, "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    try:
        yield post
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_the_server_sends_the_code_the_field_and_the_path(tmp_path: Path) -> None:
    profile = _profile(tmp_path)
    target = tmp_path / "new"
    with _serve(profile) as post:
        status, body = post(
            "api/topology",
            {"expected_hash": _hash(profile), "profile": {"vault_path": str(target)}},
        )
    assert status == HTTPStatus.CONFLICT
    path = str(target.resolve())
    assert body == {
        "error": t("companion.errors.folder_missing_question", locale="fr", path=path),
        "code": "folder_missing",
        "field": "vault_path",
        "path": path,
    }


@pytest.mark.parametrize(
    ("route", "busy", "key"),
    [
        ("api/topology", False, "settings_changed"),
        ("api/vault-config", False, "settings_changed_discard"),
        ("api/topology", True, "busy"),
        ("api/vault-config", True, "busy"),
    ],
)
def test_a_conflict_is_explained_in_the_language_of_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str, busy: bool, key: str
) -> None:
    async def conflicting(*_args: Any, **_kwargs: Any) -> Any:
        cause = VaultLockBusyError("held") if busy else None
        raise ConfigCasConflictError("CAS conflict: expected sha256:a, found sha256:b") from cause

    monkeypatch.setitem(companion_server._POST_ROUTES, f"/{route}", conflicting)
    with _serve(_profile(tmp_path)) as post:
        status, body = post(route, {})
    assert status == HTTPStatus.CONFLICT
    assert body == {"error": t(f"companion.errors.{key}", locale="fr"), "code": key}


# -- the page ------------------------------------------------------------------

_DOM = r"""
const elements = {};
function element(id) {
  const attributes = {};
  const names = new Set();
  return {
    id, value: "", checked: false, hidden: false, disabled: false, textContent: "",
    className: "", title: "", dataset: {}, options: [], attributes,
    classList: {
      add: (n) => names.add(n), remove: (n) => names.delete(n),
      toggle: () => {}, contains: (n) => names.has(n)
    },
    setAttribute: (k, v) => { attributes[k] = v; },
    getAttribute: (k) => attributes[k] === undefined ? null : attributes[k],
    removeAttribute: (k) => { delete attributes[k]; },
    addEventListener: () => {}, appendChild: () => {}, replaceChildren: () => {},
    closest: () => null, focus: () => {}
  };
}
const document = {
  documentElement: {}, body: element("body"), activeElement: null,
  getElementById: (id) => elements[id] || (elements[id] = element(id)),
  createElement: () => element(""),
  querySelectorAll: () => [], querySelector: () => null
};
const asked = [];
let answer = true;
const window = {
  addEventListener: () => {},
  confirm: (text) => { asked.push(text); return answer; }
};
"""


def _run_page(tmp_path: Path, scenario: str) -> dict[str, Any]:
    """Run the whole page script against a minimal DOM, then ``scenario``."""
    html = render_companion_html("tok", i18n=companion_i18n_bundle("en"), lang="en")
    match = re.search(r"<script[^>]*>(.*)</script>", html, re.S)
    assert match is not None
    script = tmp_path / "page.js"
    script.write_text(
        f"{_DOM}{match.group(1)}\n(async () => {{ const out = {{}};\n{scenario}\n"
        "console.log(JSON.stringify(out)); })();\n",
        "utf-8",
    )
    done = subprocess.run(
        [str(shutil.which("node")), str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


_STATE_JS = r"""
function state(changes) {
  return Object.assign({
    profile_snapshot: { valid: true, content_hash: "h", profile: { ui_language: "en" } },
    readiness: { vault_ready: true, vault_mode: "single", folder_missing: null,
      index_stats: { note_count: 3, chunk_count: 4, generation: 5 } },
    mcp_targets: [{ registration: "registered_this_vault" }],
    vault_config_snapshot: { valid: true, present: false }
  }, changes);
}
const missing = { field: "vault_path", path: "D:/gone" };
const gone = { vault_ready: false, vault_mode: "unconfigured", folder_missing: missing,
  index_stats: { note_count: 0, chunk_count: 0, generation: 0 } };
const empty = Object.assign({}, state({}).readiness,
  { index_stats: { note_count: 0, chunk_count: 0, generation: 0 } });
const unset = Object.assign({}, gone, { folder_missing: null });
const damaged = { valid: false, content_hash: "h", profile: { ui_language: "en" } };
"""


@needs_node
def test_the_home_badge_names_the_worst_state_first(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + r"""
const pick = (s) => { const r = homeStatus(s); return [r.kind, r.key]; };
out.damaged = pick(state({ profile_snapshot: damaged, readiness: gone }));
out.gone = pick(state({ readiness: gone }));
out.unset = pick(state({ readiness: unset }));
out.empty = pick(state({ readiness: empty }));
out.alone = pick(state({ mcp_targets: [{ registration: "not_registered" }] }));
const targets = (...list) => state({ mcp_targets: list.map((r) => ({ registration: r })) });
out.elsewhere = pick(targets("unreadable", "registered_other_vault"));
out.unreadable = pick(targets("not_registered", "unreadable"));
out.both = pick(targets("registered_other_vault", "registered_this_vault"));
out.ok = pick(state({}));
out.unnamed = pick(targets("registered_vault_unspecified"));
out.named = pick(targets("registered_vault_unspecified", "registered_this_vault"));
out.config = pick(state({ vault_config_snapshot: { valid: false, present: true } }));
APP_STATE = state({ readiness: gone });
renderHome(APP_STATE);
out.counts = ["stat-notes", "stat-chunks", "stat-clients", "stat-mode"]
  .map((id) => document.getElementById(id).textContent);
out.badge = [document.getElementById("home-status-badge").className,
  document.getElementById("home-status-badge").textContent];
out.banner = [document.getElementById("folder-banner").hidden,
  document.getElementById("folder-banner-text").textContent];
out.cfg = vaultCfgStatus({ valid: true, present: false }).kind;
APP_STATE = state({});
renderHome(APP_STATE);
out.bannerAfter = document.getElementById("folder-banner").hidden;
out.absent = vaultCfgStatus({ valid: true, present: false }).kind;
""",
    )
    assert out["damaged"] == ["error", "home.status_profile_invalid"]
    assert out["gone"] == ["error", "home.status_folder_missing"]
    assert out["unset"] == ["info", "home.status_unconfigured"]
    assert out["empty"] == ["warn", "home.status_no_note"]
    assert out["alone"] == ["warn", "home.status_no_assistant"]
    assert out["elsewhere"] == ["warn", "home.status_assistant_other_folders"]
    assert out["unreadable"] == ["warn", "home.status_assistant_unreadable"]
    assert out["both"] == ["warn", "home.status_assistant_other_folders"]
    assert out["ok"] == ["ok", "home.status_single"]
    assert out["unnamed"] == ["warn", "home.status_assistant_unnamed"]
    assert out["named"] == ["ok", "home.status_single"]
    assert out["config"] == ["error", "home.status_config_invalid"]
    assert out["counts"] == ["-", "-", "-", "-"]
    assert out["badge"] == ["badge badge-err", "Folder Not Found"]
    assert out["banner"] == [
        False,
        "Folder not found: D:/gone. Plug the disk back in, or correct the folder on the "
        "Vaults & Index page.",
    ]
    assert out["cfg"] == "error"
    assert out["bannerAfter"] is True
    assert out["absent"] == "info"


@needs_node
def test_a_language_switch_keeps_the_damaged_profile_badge(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + r"""
APP_STATE = state({});
populateAllChoiceSelects = () => {};
renderMcpTargets = () => {};
renderInboxAll = () => {};
renderDoctorEmptyHint = () => {};
apiCall = async () => ({ profile_snapshot: damaged, i18n: FALLBACK_I18N });
document.getElementById("lang-select").value = "en";
await saveLanguage();
out.badge = document.getElementById("home-status-badge").textContent;
out.cfg = document.getElementById("lbl-vault-cfg-status").className;
""",
    )
    assert out["badge"] == "Damaged Profile"
    # A vault without a settings file is neutral, never the green of a valid one.
    assert out["cfg"] == "badge"


@needs_node
def test_a_folder_question_is_asked_once_per_path(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
const sent = [];
function refusal(code, path) {
  const err = new Error("Question " + path);
  err.status = 409; err.code = code; err.field = "vault_path"; err.payload = { path };
  return err;
}
let script = [refusal("folder_missing", "A"), refusal("extra_missing", "B")];
apiCall = async (path, method, body) => {
  sent.push(JSON.parse(JSON.stringify(body)));
  if (script.length) throw script.shift();
  return "saved";
};
out.result = await postWithFolderAnswer("/api/topology", { expected_hash: "h" });
out.sent = sent.slice();
out.asked = asked.slice();
answer = false;
script = [refusal("folder_missing", "C")];
try { await postWithFolderAnswer("/api/topology", {}); } catch (err) {
  out.cancel = [err.message, err.field];
}
answer = true;
script = [refusal("folder_missing", "D"), refusal("folder_missing", "D")];
asked.length = 0;
try { await postWithFolderAnswer("/api/topology", {}); } catch (err) { out.again = err.message; }
out.askedAgain = asked.length;
""",
    )
    assert out["result"] == "saved"
    assert out["sent"][-1] == {
        "expected_hash": "h",
        "create_missing": ["A"],
        "keep_missing": ["B"],
    }
    assert out["asked"] == ["Question A", "Question B"]
    assert out["cancel"] == [
        "Nothing was saved. Correct the path, then save again.",
        "vault_path",
    ]
    assert out["again"] == "Question D"
    assert out["askedAgain"] == 1


@needs_node
def test_a_refusal_marks_its_field_and_keeps_the_footer_alert(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
APP_STATE = { profile_snapshot: { content_hash: "old" } };
globalThis.fetch = async () => ({ ok: false, status: 400, statusText: "",
  text: async () => JSON.stringify({ error: "Bad folder", code: "not_folder",
    field: "memory_vault_path", profile_hash: "new" }) });
refreshActionAvailability = () => {};
await runAction(null, () => apiCall("/api/topology", "POST", {}));
const input = document.getElementById("inp-mem-vault");
const box = document.getElementById("err-inp-mem-vault");
out.marked = [input.attributes["aria-invalid"], box.textContent, box.hidden];
out.footer = document.getElementById("status-error").textContent;
out.hash = APP_STATE.profile_snapshot.content_hash;
await runAction(null, async () => {});
out.cleared = [input.attributes["aria-invalid"] || null, box.textContent, box.hidden];
""",
    )
    assert out["marked"] == ["true", "Bad folder", False]
    assert out["footer"] == "Error: Bad folder"
    assert out["hash"] == "new"
    assert out["cleared"] == [None, "", True]


@needs_node
def test_a_missing_folder_locks_the_index_migration_and_compaction(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        r"""
APP_STATE = { readiness: { folder_missing: { path: "x" } }, profile_snapshot: { profile: {} } };
applyServerGates();
const locked = (id) => document.getElementById(id).disabled;
out.locked = FOLDER_LOCKED_IDS.filter(locked);
out.open = ["btn-save-topology"].filter(locked);
const sync = document.getElementById("btn-sync-inc");
out.why = [sync.title, sync.attributes["aria-describedby"]];
APP_STATE.readiness.folder_missing = null;
applyServerGates();
out.after = locked("btn-sync-inc");
""",
    )
    assert out["locked"] == [
        "btn-sync-inc",
        "btn-sync-rebuild",
        "home-cta-sync",
        "btn-migrate-dual",
        "btn-cleanup-only",
        "btn-compact-apply",
        "btn-backup-run",
        "btn-save-vault-cfg",
        "btn-mcp-configure",
    ]
    assert out["open"] == []
    assert out["why"] == [
        t("companion.app.disabled_folder_missing", locale="en"),
        "folder-banner",
    ]
    assert out["after"] is False


@needs_node
def test_an_inbox_loaded_empty_says_nothing_once_a_folder_is_gone(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + r"""
const read = () => [document.getElementById("inbox-list").textContent,
  document.getElementById("inbox-summary").textContent];
INBOX.loaded = true;
APP_STATE = state({});
renderInboxAll();
out.before = read();
APP_STATE = state({ readiness: gone });
renderInboxAll();
out.gone = read();
""",
    )
    assert out["before"] == ["No changes to review.", "Shown: 0 of 0."]
    assert out["gone"] == ["", ""]


@needs_node
def test_a_save_after_a_failed_preparation_sends_the_accepted_folders(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + r"""
APP_STATE = state({ profile_snapshot: damaged });
collectProfileDraft = () => ({ vault_path: "D:/new" });
confirmVaultChange = () => true;
const sent = [];
let refreshes = 0;
refreshState = async () => { refreshes += 1; APP_STATE = state({}); };
renderState = () => {};
const refusal = (status, code) => Object.assign(new Error(code),
  { status, code, payload: { path: "D:/new" } });
let script = [refusal(409, "folder_missing"), refusal(400, "folder_failed")];
apiCall = async (path, method, body) => {
  sent.push(JSON.parse(JSON.stringify(body)));
  if (script.length) throw script.shift();
  return {};
};
try { await saveTopology(); } catch (err) { out.failed = err.code; }
out.refreshes = refreshes;
asked.length = 0;
await saveTopology();
out.retry = sent[2];
out.askedOnRetry = asked.length;
await saveTopology();
out.later = sent[3].create_missing || null;
""",
    )
    assert out["failed"] == "folder_failed"
    assert out["refreshes"] == 1
    assert out["retry"]["create_missing"] == ["D:/new"]
    # The refreshed snapshot is valid again: nothing more to replace.
    assert "reset_profile" not in out["retry"]
    assert out["askedOnRetry"] == 0
    assert out["later"] is None


@needs_node
def test_an_accepted_folder_is_forgotten_once_nothing_is_missing(tmp_path: Path) -> None:
    _docs, _memory, profile = _vaults(tmp_path)
    served = json.dumps(asyncio.run(get_companion_state(profile)))
    out = _run_page(
        tmp_path,
        f"const served = {served};"
        + r"""
APP_STATE = served;
collectProfileDraft = () => ({ vault_path: "D:/new" });
confirmVaultChange = () => true;
const sent = [];
const gone = Object.assign({}, served.readiness,
  { folder_missing: { field: "vault_path", path: "D:/new" } });
let states = [Object.assign({}, served, { readiness: gone }), served];
let script = [Object.assign(new Error("failed"), { status: 400, code: "folder_failed" })];
apiCall = async (path, method, body) => {
  if (path === "/api/state") return states.shift();
  sent.push(JSON.parse(JSON.stringify(body)));
  if (script.length) throw script.shift();
  return served;
};
ACCEPTED_FOLDERS = ["D:/new"];
try { await saveTopology(); } catch (err) { out.failed = err.code; }
out.kept = ACCEPTED_FOLDERS;
await refreshState("");
await saveTopology();
out.first = sent[0].create_missing;
out.later = sent[1].create_missing || null;
""",
    )
    assert out["failed"] == "folder_failed"
    assert out["first"] == out["kept"] == ["D:/new"]
    assert out["later"] is None


@needs_node
def test_an_empty_history_says_nothing_once_a_folder_is_gone(tmp_path: Path) -> None:
    _docs, _memory, profile = _vaults(tmp_path)
    served = json.dumps(asyncio.run(get_companion_state(profile)))
    out = _run_page(
        tmp_path,
        f"const served = {served};"
        + r"""
const read = () => document.getElementById("history-output").textContent;
renderState(served);
renderHistory({ operations: [] });
out.before = read();
const gone = Object.assign({}, served.readiness,
  { folder_missing: { field: "vault_path", path: "D:/gone" } });
renderState(Object.assign({}, served, { readiness: gone }));
out.gone = read();
""",
    )
    assert out["before"] == t("companion.history.empty_log", locale="fr")
    assert out["gone"] == ""


@needs_node
def test_a_half_saved_settings_page_does_not_say_nothing_was_saved(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + r"""
APP_STATE = state({});
VAULT_CFG_BASE = { valid: true, hash: "v", values: { archive_tags: [] } };
vaultCfgResetRequested = () => false;
vaultCfgFieldValues = () => ({ archive_tags: ["old"] });
refreshState = async () => {};
apiCall = async () => ({});
savePreferences = async () => {
  throw Object.assign(new Error("nothing was saved"), { code: "settings_changed" });
};
document.getElementById("sel-durability").value = "strict";
await saveVaultConfig();
out.footer = document.getElementById("status-error").textContent;
""",
    )
    partial = t("companion.settings.partial_saved", locale="en", error="{reason}")
    reason = t("companion.settings.partial_conflict_reason", locale="en")
    assert out["footer"] == "Error: " + partial.replace("{reason}", reason)


def test_the_page_marks_up_the_banner_and_the_field_errors() -> None:
    html = render_companion_html("tok", i18n=companion_i18n_bundle("fr"), lang="fr")
    assert 'id="btn-folder-recheck" data-i18n="app.folder_check_again">V' in html
    assert 'aria-describedby="mem-env-hint err-inp-mem-vault"' in html
    for input_id in ("inp-vault", "inp-mem-vault", "inp-extra-vaults", "txt-query-exp"):
        assert f'<p class="field-error" id="err-{input_id}" hidden></p>' in html


@needs_node
def test_an_old_diagnosis_leaves_with_the_folder_it_described(tmp_path: Path) -> None:
    _docs, _memory, profile = _vaults(tmp_path)
    served = json.dumps(asyncio.run(get_companion_state(profile)))
    out = _run_page(
        tmp_path,
        f"const served = {served};"
        + r"""
const badge = document.getElementById("doctor-overall-badge");
const box = document.getElementById("doctor-output");
const report = { overall: "ok", checks: [] };
const read = () => [badge.textContent, badge.className, box.textContent,
  DOCTOR_CACHE, STATS_CACHE];
renderState(served);
renderDoctor(report);
STATS_CACHE = {};
const gone = Object.assign({}, served.readiness,
  { folder_missing: { field: "vault_path", path: "D:/gone" } });
renderState(Object.assign({}, served, { readiness: gone }));
out.gone = read();
renderState(served);
renderDoctor(report);
STATS_CACHE = {};
apiCall = async () => {
  throw Object.assign(new Error("refused"), { code: "folder_missing" });
};
for (const load of [loadDoctor, loadStats]) {
  try { await load(); } catch (err) { out.code = err.code; }
}
out.refused = read();
""",
    )
    red = [t("companion.home.status_folder_missing", locale="fr"), "badge badge-err", ""]
    assert out["gone"] == [*red, None, None]
    assert out["code"] == "folder_missing"
    assert out["refused"] == [*red, None, None]


def test_long_paths_wrap_and_the_folder_notice_and_locks_stand_out() -> None:
    html = render_companion_html("tok", i18n=companion_i18n_bundle("en"), lang="en")
    assert ".field-error { color: var(--error); overflow-wrap: anywhere; }" in html
    assert ".banner p { overflow-wrap: anywhere; }" in html
    assert "#folder-banner { border-color: var(--error); }" in html
    locked = html[html.index(".btn[data-locked]:disabled {") :]
    assert "opacity:" in locked[: locked.index("}")]
    assert '<p data-i18n="app.folder_banner_locks">' in html
    assert "Vaults & Index" in t("companion.app.folder_banner", locale="en", path="x")


@needs_node
def test_kept_edits_show_the_true_state_of_the_settings_file(tmp_path: Path) -> None:
    _docs, _memory, profile = _vaults(tmp_path)
    served = json.dumps(asyncio.run(get_companion_state(profile)))
    out = _run_page(
        tmp_path,
        f"const served = {served};"
        + r"""
const badge = document.getElementById("lbl-vault-cfg-status");
const stale = document.getElementById("vault-cfg-stale");
const hash = document.getElementById("lbl-cas-hash");
const absent = Object.assign({}, served.vault_config_snapshot,
  { present: false, content_hash: "absent" });
const gone = Object.assign({}, served.readiness,
  { folder_missing: { field: "vault_path", path: "D:/gone" } });
const away = Object.assign({}, served, { readiness: gone, vault_config_snapshot: absent });
renderState(away);
document.getElementById("txt-excluded").value = "mine";
renderState(served);
out.back = [badge.textContent, hash.textContent, stale.hidden, VAULT_CFG_BASE.hash,
  document.getElementById("txt-excluded").value];
renderState(away);
out.gone = stale.hidden;
""",
    )
    real = json.loads(served)["vault_config_snapshot"]["content_hash"]
    valid = t("companion.settings.config_valid", locale="fr")
    assert out["back"] == [valid, real, False, "absent", "mine"]
    assert out["gone"] is True


@needs_node
def test_check_again_says_what_it_found_and_keeps_the_focus(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _STATE_JS
        + r"""
let next = state({ readiness: gone });
refreshState = async () => { APP_STATE = next; };
let reloads = 0;
reloadActiveTab = async () => { reloads += 1; };
const heading = element("title");
const page = element("tab-home");
page.querySelector = () => heading;
document.querySelector = () => page;
const footer = document.getElementById("status-message");
await refreshAndAnnounce(true);
out.still = [footer.textContent, reloads, PENDING_FOCUS];
next = state({ readiness: Object.assign({}, gone,
  { folders_missing: [missing, { field: "memory_vault_path", path: "E:/away" }] }) });
await refreshAndAnnounce(true);
out.both = [footer.textContent, folderNotice(next.readiness, "app.folder_banner")];
next = state({});
await refreshAndAnnounce(true);
out.found = [footer.textContent, PENDING_FOCUS === heading];
""",
    )
    assert out["still"] == [
        t("companion.app.folder_still_missing", locale="en", path="D:/gone"),
        0,
        None,
    ]
    both = {"locale": "en", "path": "D:/gone", "other": "E:/away"}
    assert out["both"] == [
        t("companion.app.folder_still_missing_both", **both),
        t("companion.app.folder_banner_both", **both),
    ]
    assert out["found"] == [t("companion.app.refreshed", locale="en"), True]


def test_the_state_names_both_missing_folders(tmp_path: Path) -> None:
    docs, memory, profile = _vaults(tmp_path)
    shutil.rmtree(docs)
    shutil.rmtree(memory)
    readiness = asyncio.run(get_companion_state(profile))["readiness"]
    assert readiness["folder_missing"] == {"field": "vault_path", "path": str(docs)}
    assert readiness["folders_missing"] == [
        {"field": "vault_path", "path": str(docs)},
        {"field": "memory_vault_path", "path": str(memory)},
    ]
