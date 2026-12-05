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
"""Companion local HTTP boundary: isolation headers and web-page protections."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse

import pytest

from datacron.companion.server import TOKEN_HEADER_NAME, create_companion_server

_EVIL_ORIGIN = "http://evil.example"
_SAME_ORIGIN = "same-origin"
_ACAO = "Access-Control-Allow-Origin"


class _Running:
    def __init__(self, url: str, token: str, port: int) -> None:
        self.url = url
        self.token = token
        self.port = port

    def request(
        self,
        method: str,
        path: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.msg, resp.read()
        finally:
            conn.close()


@pytest.fixture
def running(tmp_path: Path) -> Iterator[_Running]:
    server, url, token = create_companion_server(
        host="127.0.0.1", port=0, profile_path=tmp_path / "companion.json"
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = urlparse(url).port
    assert port is not None
    try:
        yield _Running(url, token, port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_html_and_json_responses_carry_cross_origin_isolation_headers(running: _Running) -> None:
    for path in ("/", "/api/state"):
        status, headers, _ = running.request("GET", path)
        assert status == (200 if path == "/" else 403)
        assert headers["Cross-Origin-Opener-Policy"] == _SAME_ORIGIN
        assert headers["Cross-Origin-Resource-Policy"] == _SAME_ORIGIN


def test_no_response_grants_cross_origin_access(running: _Running) -> None:
    auth = {TOKEN_HEADER_NAME: running.token}
    for path, hdrs in (("/", {}), ("/api/state", {}), ("/api/state", auth)):
        _, headers, _ = running.request("GET", path, {"Origin": _EVIL_ORIGIN, **hdrs})
        assert headers.get(_ACAO) is None


def test_cross_origin_preflight_is_refused(running: _Running) -> None:
    status, headers, _ = running.request(
        "OPTIONS",
        "/api/sync",
        {
            "Origin": _EVIL_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": TOKEN_HEADER_NAME.lower(),
        },
    )
    assert not 200 <= status < 300
    assert headers.get(_ACAO) is None


def test_foreign_host_is_refused_and_token_not_leaked(running: _Running) -> None:
    status, _, body = running.request("GET", "/", {"Host": f"evil.example:{running.port}"})
    assert status == 403
    assert running.token.encode() not in body


def test_returned_url_does_not_embed_the_token(running: _Running) -> None:
    assert running.token not in running.url


def test_valid_token_with_foreign_origin_is_refused(running: _Running) -> None:
    status, _, _ = running.request(
        "POST",
        "/api/sync",
        {
            TOKEN_HEADER_NAME: running.token,
            "Origin": _EVIL_ORIGIN,
            "Content-Type": "application/json",
        },
        json.dumps({}).encode("utf-8"),
    )
    assert status == 403
