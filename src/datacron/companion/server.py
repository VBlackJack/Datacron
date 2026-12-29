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
"""Localhost-bound HTTP server and desktop app-window launcher for Datacron Companion."""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, NamedTuple
from urllib.parse import parse_qsl, urlparse

from pydantic import ValidationError

from datacron.backup.leftovers import remove_temporary_folders
from datacron.companion.api import (
    companion_i18n_bundle,
    companion_locale,
    companion_read_only,
    export_companion_audit,
    get_companion_doctor,
    get_companion_history,
    get_companion_state,
    get_companion_stats,
    list_companion_notes,
    remember_companion_damage,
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
from datacron.companion.backups import (
    get_companion_backup_check,
    list_companion_backups,
    verify_companion_backup,
)
from datacron.companion.destination import (
    check_backup_destination,
    list_backup_destinations,
    save_backup_destination,
    save_backup_reminder,
)
from datacron.companion.emergency import (
    cancel_emergency_copy,
    close_emergency_copy,
    get_emergency_progress,
    list_emergency_disks,
    measure_emergency_copy,
    start_emergency_copy,
)
from datacron.companion.folders import CompanionRefusalError
from datacron.companion.inbox import (
    InboxError,
    get_companion_inbox_diff,
    list_companion_inbox,
    revert_companion_inbox,
    review_companion_inbox,
)
from datacron.companion.locked import (
    cancel_locked_copy,
    check_locked_words,
    close_locked_copy,
    draw_locked_words,
    get_locked_progress,
    judge_locked_folder,
    look_for_places,
    measure_locked_copy,
    start_locked_copy,
)
from datacron.companion.restore import (
    cancel_restore,
    close_restore,
    get_restore_progress,
    look_for_copies,
    start_restore,
    unlock_copy,
)
from datacron.companion.ui import render_companion_html
from datacron.config_contract import (
    ConfigCasConflictError,
    ConfigPendingBatchError,
    ConfigValidationError,
)
from datacron.core.config import get_settings
from datacron.core.durability import ReadOnlyModeError, VaultLockBusyError
from datacron.core.logger import get_logger
from datacron.core.operation_log import OperationLogError
from datacron.core.paths import PathConfinementError
from datacron.core.policy import SystemPolicyError
from datacron.i18n import SUPPORTED_LOCALES, t
from datacron.indexing.fts5_store import is_index_damaged
from datacron.indexing.rebuild import IndexRebuildError
from datacron.migration import MigrationError

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Mapping

    PostHandler = Callable[..., Coroutine[Any, Any, dict[str, Any]]]

__all__ = [
    "DEFAULT_COMPANION_HOST",
    "MAX_REQUEST_BODY_BYTES",
    "REQUEST_SOCKET_TIMEOUT_SECONDS",
    "TOKEN_HEADER_NAME",
    "CompanionHTTPServer",
    "create_companion_server",
    "launch_companion_window",
]

DEFAULT_COMPANION_HOST: Final[str] = "127.0.0.1"
TOKEN_HEADER_NAME: Final[str] = "X-Datacron-Token"  # noqa: S105
MAX_REQUEST_BODY_BYTES: Final[int] = 262_144
# Bounds every socket read and write, so a client that announces a body and never
# sends it cannot hold a handler thread forever.
REQUEST_SOCKET_TIMEOUT_SECONDS: Final[float] = 30.0
# Cross-origin isolation headers sent on every response (defense in depth).
_ISOLATION_HEADERS: Final[tuple[tuple[str, str], ...]] = (
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
)
_SESSION_TOKEN_BYTES: Final[int] = 24
_SCRIPT_NONCE_BYTES: Final[int] = 18


def _is_system_policy_error(exc: BaseException) -> bool:
    if isinstance(exc, SystemPolicyError):
        return True
    if isinstance(exc, ValidationError):
        errors = exc.errors()
        return bool(errors) and all(
            isinstance((err.get("ctx") or {}).get("error"), SystemPolicyError) for err in errors
        )
    return False


_LOGGER = get_logger(__name__)

# How often the serving loop looks for a request to stop, as the standard library does.
_SHUTDOWN_POLL_SECONDS: Final[float] = 0.5
# SQLite reports a held database or table only through this wording.
_SQLITE_LOCKED_MARKER: Final[str] = "is locked"
_APP_BROWSER_CANDIDATES: Final[tuple[str, ...]] = (
    "msedge",
    "chrome",
    "google-chrome",
    "chromium",
)


async def _state_route(_query: Mapping[str, Any], *, profile_path: Path | None) -> dict[str, Any]:
    """Serve the Companion state through the shared GET route error mapping."""
    return await get_companion_state(profile_path)


_POST_ROUTES: Final[dict[str, PostHandler]] = {
    "/api/topology": save_companion_topology,
    "/api/preferences": save_companion_preferences,
    "/api/vault-config": save_vault_config,
    "/api/sync": run_companion_sync,
    "/api/backup": run_companion_backup,
    "/api/backup/verify": verify_companion_backup,
    "/api/backup/destination": save_backup_destination,
    "/api/backup/destination/check": check_backup_destination,
    "/api/backup/reminder": save_backup_reminder,
    # The emergency copy lasts minutes and is never exclusive: nothing waits for it.
    "/api/emergency/disks": list_emergency_disks,
    "/api/emergency/measure": measure_emergency_copy,
    "/api/emergency/start": start_emergency_copy,
    "/api/emergency/cancel": cancel_emergency_copy,
    "/api/emergency/close": close_emergency_copy,
    # Neither is the restore, which shares the one job slot of the copy.
    "/api/restore/look": look_for_copies,
    "/api/restore/unlock": unlock_copy,
    "/api/restore/start": start_restore,
    "/api/restore/cancel": cancel_restore,
    "/api/restore/close": close_restore,
    # Nor the locked copy, in the same slot.
    "/api/locked/look": look_for_places,
    "/api/locked/folder": judge_locked_folder,
    "/api/locked/measure": measure_locked_copy,
    "/api/locked/words": draw_locked_words,
    "/api/locked/check": check_locked_words,
    "/api/locked/start": start_locked_copy,
    "/api/locked/cancel": cancel_locked_copy,
    "/api/locked/close": close_locked_copy,
    "/api/migrate": run_companion_migration,
    "/api/notes": list_companion_notes,
    "/api/search": run_companion_search,
    "/api/graph-health": run_companion_graph_health,
    "/api/compact-memory": run_companion_compaction,
    "/api/mcp-setup": run_companion_mcp_setup,
    "/api/history": get_companion_history,
    "/api/inbox/review": review_companion_inbox,
    "/api/inbox/revert": revert_companion_inbox,
}
# Read-only routes served over GET: the handler receives the query string as a mapping.
_GET_ROUTES: Final[dict[str, PostHandler]] = {
    "/api/audit/export": export_companion_audit,
    "/api/backup/archives": list_companion_backups,
    "/api/backup/check": get_companion_backup_check,
    "/api/backup/destinations": list_backup_destinations,
    "/api/doctor": get_companion_doctor,
    "/api/emergency/progress": get_emergency_progress,
    "/api/inbox": list_companion_inbox,
    "/api/inbox/diff": get_companion_inbox_diff,
    "/api/locked/progress": get_locked_progress,
    "/api/restore/progress": get_restore_progress,
    "/api/state": _state_route,
    "/api/stats": get_companion_stats,
}
# Routes that initialize a vault, write its configuration or change its index. They run
# one at a time: two rebuilds, or a sync during a migration, would race on the sidecar.
_EXCLUSIVE_ROUTES: Final[frozenset[str]] = frozenset(
    {
        "/api/topology",
        "/api/preferences",
        "/api/vault-config",
        "/api/sync",
        "/api/backup",
        "/api/backup/destination",
        "/api/backup/reminder",
        "/api/migrate",
        "/api/compact-memory",
        "/api/mcp-setup",
        "/api/inbox/revert",
    }
)


def _html_csp(nonce: str) -> str:
    return (
        "default-src 'self'; "
        f"script-src 'nonce-{nonce}'; "
        f"style-src 'nonce-{nonce}'; "
        "img-src 'self' data:; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    )


def _conflict_key(path: str, exc: ConfigCasConflictError) -> str:
    """Name the message of a CAS conflict.

    The same error is raised when the settings lock is held, where "changed
    elsewhere" would be false. The Settings page keeps its old hash while edits
    exist, so only discarding them gets past its conflict.
    """
    if isinstance(exc.__cause__, VaultLockBusyError):
        return "busy"
    if path == "/api/vault-config":
        return "settings_changed_discard"
    return "settings_changed"


class _RequestBodyError(ValueError):
    """Raised when a request body is malformed; the message is already localized."""


class _Answer(NamedTuple):
    """An HTTP answer that is ready to be written."""

    status: HTTPStatus
    body: bytes


def _json_answer(status: HTTPStatus, payload: Mapping[str, Any]) -> _Answer:
    """Serialize now, so that a result json refuses fails where the answer is built."""
    return _Answer(status, json.dumps(payload).encode("utf-8"))


def _remove_old_working_folders() -> None:
    """Remove what a copy that was cut short left; the panel never shows a failure of it."""
    try:
        remove_temporary_folders(Path(tempfile.gettempdir()))
    except Exception:
        _LOGGER.debug("Old working folders could not be removed", exc_info=True)


class CompanionHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server holding Companion session state."""

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        *,
        session_token: str,
        profile_path: Path | None = None,
    ) -> None:
        super().__init__(server_address, handler_class)
        self.session_token = session_token
        self.profile_path = profile_path
        self.exclusive_lock = threading.Lock()

    def serve_forever(self, poll_interval: float = _SHUTDOWN_POLL_SECONDS) -> None:
        """Serve the panel, cleaning up old working folders once without delaying it."""
        threading.Thread(
            target=_remove_old_working_folders, name="datacron-working-folders", daemon=True
        ).start()
        super().serve_forever(poll_interval)


class _CompanionRequestHandler(BaseHTTPRequestHandler):
    """Strict localhost request handler with CSRF token verification."""

    timeout = REQUEST_SOCKET_TIMEOUT_SECONDS

    def log_message(self, format: str, *args: object) -> None:
        return

    @property
    def _companion_server(self) -> CompanionHTTPServer:
        if not isinstance(self.server, CompanionHTTPServer):
            raise TypeError("Expected CompanionHTTPServer instance")
        return self.server

    def _locale(self) -> str:
        return companion_locale(self._companion_server.profile_path)

    def _error(self, key: str) -> dict[str, str]:
        return {"error": t(f"companion.errors.{key}", locale=self._locale())}

    def _send_old_window(self) -> None:
        """Refuse a wrong session token with a code the page turns into its notice."""
        payload = {**self._error("invalid_token"), "code": "invalid_token"}
        self._send_json(HTTPStatus.FORBIDDEN, payload)

    def _check_host(self) -> bool:
        host_header = self.headers.get("Host", "").strip().lower()
        if not host_header:
            return False
        port = self._companion_server.server_address[1]
        allowed = {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            "127.0.0.1",
            "localhost",
        }
        return host_header in allowed

    def _check_origin(self) -> bool:
        origin = self.headers.get("Origin", "").strip().lower().rstrip("/")
        if not origin:
            return True
        port = self._companion_server.server_address[1]
        allowed = {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
        }
        return origin in allowed

    def _check_token(self) -> bool:
        supplied = self.headers.get(TOKEN_HEADER_NAME, "")
        expected = self._companion_server.session_token
        return bool(supplied) and hmac.compare_digest(supplied, expected)

    def _send_json(self, status: HTTPStatus, payload: Mapping[str, Any]) -> None:
        self._send_answer(_json_answer(status, payload))

    def _send_answer(self, answer: _Answer) -> None:
        self.send_response(int(answer.status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in _ISOLATION_HEADERS:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(answer.body)))
        self.end_headers()
        self.wfile.write(answer.body)

    def _send_html(self, html_text: str, nonce: str) -> None:
        raw = html_text.encode("utf-8")
        self.send_response(int(HTTPStatus.OK))
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in _ISOLATION_HEADERS:
            self.send_header(name, value)
        self.send_header("Content-Security-Policy", _html_csp(nonce))
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length_str = self.headers.get("Content-Length", "0").strip()
        if not length_str.isascii() or not length_str.isdigit():
            raise _RequestBodyError(
                t("companion.errors.invalid_content_length", locale=self._locale())
            )
        length = int(length_str)
        if length <= 0:
            return {}
        if length > MAX_REQUEST_BODY_BYTES:
            raise _RequestBodyError(t("companion.errors.payload_too_large", locale=self._locale()))
        raw = self.rfile.read(length)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _RequestBodyError(
                t("companion.errors.invalid_json", locale=self._locale())
            ) from exc
        if not isinstance(decoded, dict):
            raise _RequestBodyError(t("companion.errors.body_not_object", locale=self._locale()))
        return decoded

    def _authorize_api_get(self) -> bool:
        if not self._check_origin():
            self._send_json(HTTPStatus.FORBIDDEN, self._error("invalid_host_or_origin"))
            return False
        if not self._check_token():
            self._send_old_window()
            return False
        return True

    def do_GET(self) -> None:
        if not self._check_host():
            self._send_json(HTTPStatus.FORBIDDEN, self._error("invalid_host"))
            return
        parsed = urlparse(self.path)
        if parsed.path == "/":
            locale = self._locale()
            nonce = secrets.token_urlsafe(_SCRIPT_NONCE_BYTES)
            html = render_companion_html(
                self._companion_server.session_token,
                i18n=companion_i18n_bundle(locale),
                other_i18n={other: companion_i18n_bundle(other) for other in SUPPORTED_LOCALES},
                lang=locale,
                nonce=nonce,
            )
            self._send_html(html, nonce)
            return
        query_handler = _GET_ROUTES.get(parsed.path)
        if query_handler is not None:
            if self._authorize_api_get():
                query = dict(parse_qsl(parsed.query, keep_blank_values=True))
                self._send_answer(self._answer_for(parsed.path, query_handler, query))
            return
        self._send_json(HTTPStatus.NOT_FOUND, self._error("not_found"))

    def do_POST(self) -> None:
        if not self._check_host() or not self._check_origin():
            self._send_json(HTTPStatus.FORBIDDEN, self._error("invalid_host_or_origin"))
            return
        parsed = urlparse(self.path)
        if not self._check_token():
            self._send_old_window()
            return
        handler = _POST_ROUTES.get(parsed.path)
        if handler is None:
            self._send_json(HTTPStatus.NOT_FOUND, self._error("not_found"))
            return
        if parsed.path not in _EXCLUSIVE_ROUTES:
            self._send_answer(self._request_answer(parsed.path, handler))
            return
        lock = self._companion_server.exclusive_lock
        if not lock.acquire(blocking=False):
            self._send_json(HTTPStatus.CONFLICT, self._error("busy"))
            return
        try:
            answer = self._request_answer(parsed.path, handler)
        finally:
            lock.release()
        # Sent after the release: a client that has read it may send its next request at once.
        self._send_answer(answer)

    def _request_answer(self, path: str, handler: PostHandler) -> _Answer:
        try:
            body = self._read_json_body()
        except _RequestBodyError as exc:
            return _json_answer(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        return self._answer_for(path, handler, body)

    def _answer_for(self, path: str, handler: PostHandler, arguments: Mapping[str, Any]) -> _Answer:
        try:
            result = asyncio.run(
                handler(arguments, profile_path=self._companion_server.profile_path)
            )
            answer = _json_answer(HTTPStatus.OK, result)
        except (InboxError, CompanionRefusalError) as exc:
            # Before the ValueError branch: a folder refusal is one too.
            answer = _json_answer(HTTPStatus(exc.http_status), exc.payload())
        except (
            ReadOnlyModeError,
            PathConfinementError,
            SystemPolicyError,
        ) as exc:
            answer = _json_answer(HTTPStatus.FORBIDDEN, {"error": str(exc)})
        except ValidationError as exc:
            if _is_system_policy_error(exc):
                answer = _json_answer(HTTPStatus.FORBIDDEN, {"error": str(exc)})
            else:
                answer = _json_answer(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except (ConfigCasConflictError, ConfigPendingBatchError, OperationLogError) as exc:
            answer = self._conflict_answer(path, exc)
        except (ConfigValidationError, MigrationError, ValueError, FileNotFoundError) as exc:
            answer = _json_answer(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except IndexRebuildError as exc:
            _LOGGER.warning("Companion index rebuild refused on %s: %s", path, exc)
            answer = _json_answer(HTTPStatus.CONFLICT, self._error("index_rebuild_refused"))
        except VaultLockBusyError as exc:
            _LOGGER.warning("Companion found the vault locked on %s: %s", path, exc)
            answer = _json_answer(HTTPStatus.SERVICE_UNAVAILABLE, self._error("vault_busy"))
        except sqlite3.DatabaseError as exc:
            answer = self._index_error_answer(path, exc)
        except Exception:
            answer = self._internal_error_answer(path)
        return answer

    def _index_error_answer(self, path: str, exc: sqlite3.DatabaseError) -> _Answer:
        """Answer for the index: locked, damaged, or a failure with nothing to advise."""
        if isinstance(exc, sqlite3.OperationalError) and _SQLITE_LOCKED_MARKER in str(exc):
            _LOGGER.warning("Companion found the index locked on %s: %s", path, exc)
            answer = _json_answer(HTTPStatus.SERVICE_UNAVAILABLE, self._error("vault_busy"))
        elif is_index_damaged(exc):
            _LOGGER.warning("Companion found the index damaged on %s: %s", path, exc)
            payload = self._error("index_damaged")
            # The state must not deny afterwards what this answer says.
            remember_companion_damage(str(exc), self._companion_server.profile_path)
            if companion_read_only(self._companion_server.profile_path):
                payload = {
                    "error": t(
                        "companion.home.verdict_index_damaged_read_only", locale=self._locale()
                    )
                }
            payload = {**payload, "code": "index_damaged"}
            answer = _json_answer(HTTPStatus.CONFLICT, payload)
        else:
            answer = self._internal_error_answer(path)
        return answer

    def _conflict_answer(self, path: str, exc: Exception) -> _Answer:
        """Answer 409, saying in the user's language when the settings moved."""
        if not isinstance(exc, ConfigCasConflictError):
            return _json_answer(HTTPStatus.CONFLICT, {"error": str(exc)})
        _LOGGER.warning("Companion settings conflict on %s: %s", path, exc)
        key = _conflict_key(path, exc)
        return _json_answer(HTTPStatus.CONFLICT, {**self._error(key), "code": key})

    def _internal_error_answer(self, path: str) -> _Answer:
        """Log the active exception and answer without its detail."""
        _LOGGER.exception("Companion internal error on %s", path)
        payload = {
            "error": t(
                "companion.errors.internal",
                locale=self._locale(),
                folder=get_settings().log_dir,
            )
        }
        return _json_answer(HTTPStatus.INTERNAL_SERVER_ERROR, payload)


def create_companion_server(
    *,
    host: str = DEFAULT_COMPANION_HOST,
    port: int = 0,
    profile_path: Path | None = None,
    session_token: str | None = None,
) -> tuple[CompanionHTTPServer, str, str]:
    """Create a bound Companion HTTP server and return `(server, url, token)`."""
    if host != DEFAULT_COMPANION_HOST:
        raise ValueError("Datacron Companion must bind exclusively to 127.0.0.1")
    token = session_token or secrets.token_urlsafe(_SESSION_TOKEN_BYTES)
    server = CompanionHTTPServer(
        (host, port),
        _CompanionRequestHandler,
        session_token=token,
        profile_path=profile_path,
    )
    bound_port = server.server_address[1]
    url = f"http://{host}:{bound_port}/"
    return server, url, token


def launch_companion_window(url: str) -> bool:
    """Open the Companion URL in a chromeless desktop app window or default browser."""
    for candidate in _APP_BROWSER_CANDIDATES:
        binary = shutil.which(candidate)
        if binary is not None:
            try:
                subprocess.Popen(  # noqa: S603
                    [binary, f"--app={url}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except OSError:
                continue
    return webbrowser.open(url)
