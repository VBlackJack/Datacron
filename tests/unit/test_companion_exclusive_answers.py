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
"""An exclusive Companion route releases its lock before its answer goes out."""

from __future__ import annotations

import http.client
import json
import logging
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlparse

import pytest

from datacron.companion import server as server_module
from datacron.companion.folders import CompanionRefusalError
from datacron.config_contract import ConfigCasConflictError, ConfigPendingBatchError
from datacron.core.config import reset_settings_cache
from datacron.core.durability import ReadOnlyModeError, VaultLockBusyError
from datacron.core.paths import PathConfinementError
from datacron.i18n import t
from datacron.indexing.rebuild import IndexRebuildError

# Only bounds a failure: a passing run never waits this long.
_WAIT_SECONDS: Final[float] = 30.0
_ROUTE: Final[str] = "/api/sync"


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    reset_settings_cache()


Post = Callable[..., tuple[int, dict[str, Any]]]


@contextmanager
def _serve(profile: Path) -> Iterator[tuple[server_module.CompanionHTTPServer, Post]]:
    # English messages whatever the language of the machine.
    profile.write_text(json.dumps({"ui_language": "en"}), encoding="utf-8")
    server, url, token = server_module.create_companion_server(profile_path=profile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(path: str, raw: str = "{}") -> tuple[int, dict[str, Any]]:
        connection = http.client.HTTPConnection(urlparse(url).netloc, timeout=_WAIT_SECONDS)
        try:
            headers = {server_module.TOKEN_HEADER_NAME: token, "Content-Type": "application/json"}
            connection.request("POST", path, body=raw, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    try:
        yield server, post
    finally:
        server.shutdown()
        server.server_close()


def _replace_route(
    monkeypatch: pytest.MonkeyPatch,
    outcome: Callable[[], dict[str, Any]],
    path: str = _ROUTE,
) -> None:
    async def handler(
        _arguments: Mapping[str, Any], *, profile_path: Path | None
    ) -> dict[str, Any]:
        return outcome()

    monkeypatch.setitem(server_module._POST_ROUTES, path, handler)


def _record_lock_at_answer(
    monkeypatch: pytest.MonkeyPatch, failure: Callable[[], None] = lambda: None
) -> list[bool]:
    """Record whether the exclusive lock is held each time an answer starts to be written."""
    held: list[bool] = []
    original = BaseHTTPRequestHandler.send_response

    def send_response(
        self: server_module._CompanionRequestHandler, code: int, message: str | None = None
    ) -> None:
        held.append(self._companion_server.exclusive_lock.locked())
        failure()
        original(self, code, message)

    monkeypatch.setattr(server_module._CompanionRequestHandler, "send_response", send_response)
    return held


def _returns(result: dict[str, Any]) -> Callable[[], dict[str, Any]]:
    return lambda: result


def _raises(error: Exception) -> Callable[[], dict[str, Any]]:
    def outcome() -> dict[str, Any]:
        raise error

    return outcome


def _damaged_index_error() -> sqlite3.DatabaseError:
    error = sqlite3.DatabaseError("database disk image is malformed")
    error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
    return error


_OUTCOMES: Final = [
    pytest.param(_returns({"done": True}), 200, None, id="success"),
    pytest.param(_raises(IndexRebuildError("refused")), 409, None, id="rebuild-refused"),
    pytest.param(_raises(VaultLockBusyError("held")), 503, None, id="vault-locked"),
    pytest.param(
        _raises(ConfigCasConflictError("moved")), 409, "settings_changed", id="cas-conflict"
    ),
    pytest.param(_raises(ConfigPendingBatchError("pending")), 409, None, id="other-conflict"),
    pytest.param(_raises(ReadOnlyModeError("read only")), 403, None, id="read-only"),
    pytest.param(_raises(PathConfinementError("outside")), 403, None, id="confinement"),
    pytest.param(_raises(ValueError("wrong")), 400, None, id="value-error"),
    pytest.param(
        _raises(sqlite3.OperationalError("database is locked")), 503, None, id="index-locked"
    ),
    pytest.param(_raises(_damaged_index_error()), 409, "index_damaged", id="index-damaged"),
    pytest.param(
        _raises(CompanionRefusalError("no", code="refused", http_status=HTTPStatus.LOCKED)),
        423,
        "refused",
        id="refusal",
    ),
    pytest.param(_raises(RuntimeError("boom")), 500, None, id="unexpected"),
    pytest.param(_returns({"x": object()}), 500, None, id="unserializable"),
]


@pytest.mark.parametrize(("outcome", "status", "code"), _OUTCOMES)
def test_the_lock_is_free_when_the_answer_is_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: Callable[[], dict[str, Any]],
    status: int,
    code: str | None,
) -> None:
    _replace_route(monkeypatch, outcome)
    held = _record_lock_at_answer(monkeypatch)

    with _serve(tmp_path / "panel.json") as (_server, post):
        answered, body = post(_ROUTE)

    assert (answered, body.get("code")) == (status, code)
    assert held == [False]


def test_the_lock_is_free_when_a_malformed_body_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[bool] = []

    def outcome() -> dict[str, Any]:
        ran.append(True)
        return {}

    _replace_route(monkeypatch, outcome)
    held = _record_lock_at_answer(monkeypatch)

    with _serve(tmp_path / "panel.json") as (_server, post):
        status, _body = post(_ROUTE, "{")

    assert status == 400
    assert ran == []
    assert held == [False]


@pytest.mark.parametrize("second_route", [_ROUTE, "/api/backup"])
def test_a_second_exclusive_request_is_refused_while_the_first_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second_route: str
) -> None:
    entered = threading.Event()
    release = threading.Event()

    def blocking() -> dict[str, Any]:
        entered.set()
        assert release.wait(_WAIT_SECONDS)
        return {"done": True}

    _replace_route(monkeypatch, _returns({"done": True}), second_route)
    _replace_route(monkeypatch, blocking)

    with _serve(tmp_path / "panel.json") as (_server, post), ThreadPoolExecutor(1) as pool:
        first = pool.submit(post, _ROUTE)
        try:
            assert entered.wait(_WAIT_SECONDS)
            # No body: the refusal does not read it, and Windows may then reset the connection.
            refused_status, refused = post(second_route, "")
        finally:
            release.set()
        first_status, _first = first.result(_WAIT_SECONDS)
        third_status, _third = post(second_route)

    assert (refused_status, refused["error"]) == (409, t("companion.errors.busy", locale="en"))
    assert (first_status, third_status) == (200, 200)


def test_an_unexpected_error_is_logged_with_its_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _replace_route(monkeypatch, _raises(RuntimeError("boom")))
    # Attached to the module logger: configured logging does not propagate to the root.
    logger = logging.getLogger(server_module.__name__)
    logger.addHandler(caplog.handler)
    try:
        with _serve(tmp_path / "panel.json") as (_server, post):
            status, _body = post(_ROUTE)
    finally:
        logger.removeHandler(caplog.handler)

    assert status == 500
    records = [r for r in caplog.records if r.getMessage().startswith("Companion internal error")]
    assert records
    assert records[0].exc_info is not None
    assert records[0].exc_info[0] is RuntimeError


def test_a_client_that_left_does_not_keep_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = threading.Event()
    gone.set()
    reported = threading.Event()
    errors: list[type[BaseException] | None] = []

    def write_fails() -> None:
        if gone.is_set():
            raise ConnectionResetError("client left")

    def handle_error(_request: object, _client_address: object) -> None:
        errors.append(sys.exc_info()[0])
        reported.set()

    _replace_route(monkeypatch, _returns({"done": True}))
    held = _record_lock_at_answer(monkeypatch, write_fails)

    with _serve(tmp_path / "panel.json") as (server, post):
        monkeypatch.setattr(server, "handle_error", handle_error)
        with pytest.raises((http.client.RemoteDisconnected, ConnectionResetError)):
            post(_ROUTE)
        assert reported.wait(_WAIT_SECONDS)
        assert not server.exclusive_lock.locked()
        assert held == [False]
        gone.clear()
        status, _body = post(_ROUTE)

    assert errors == [ConnectionResetError]
    assert status == 200
