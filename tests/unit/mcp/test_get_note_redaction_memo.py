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
"""Counting guards for the get_note redaction memo: scan a note version once."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import pytest

from datacron.core.config import RETRIEVAL_REDACTION_MEMO_MIN_CHARS, Settings
from datacron.core.frontmatter import serialize
from datacron.core.markdown_headings import markdown_headings, split_markdown_lines
from datacron.core.redaction_memo import RedactionMemo
from datacron.core.regex_runtime import RegexTimeoutError
from datacron.core.security import REDACTED, REDACTION_TIMEOUT_WITHHELD, SecretRedactor
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.read import _get_note_impl
from datacron.mcp.tools.retrieval import protect_note_title

_NOTE_ID: Final[str] = "01HQXR7K9YZ8M2N3PQRSTV4WX5"
_REL_PATH: Final[str] = "big.md"
_PAGE_CHARS: Final[int] = 12_000
_PAGES_CHECKED: Final[int] = 5
_FULL_PASSES_COLD: Final[int] = 2
_HIDDEN_VALUE: Final[str] = "hunter2-secret-value"
_SECRET_LINE: Final[str] = f"password: {_HIDDEN_VALUE}"
_DIRTY_TITLE: Final[str] = "token ghp_abcdefghijklmnopqrstuvwxyz0123456789"
_FILLER_LINE: Final[str] = "A plain sentence about gardens and lunch breaks, nothing sensitive.\n"
_MIN_CHARS: Final[int] = RETRIEVAL_REDACTION_MEMO_MIN_CHARS
_CUSTOM_PATTERN: Final[str] = r"zebra-\d+"
_ENTRY_CAP: Final[int] = 3
_STORED_AFTER_CLEAN_READ: Final[int] = 3
_STORED_AFTER_DIRTY_TITLE: Final[int] = 2
_SMALL_BUDGET_BYTES: Final[int] = 600
_FINAL_CALLS_AFTER_RETRY: Final[int] = 2


class CountingRedactor(SecretRedactor):
    """SecretRedactor that counts full passes over large texts and fragment scans."""

    def __init__(self, threshold: int = _MIN_CHARS) -> None:
        super().__init__()
        self._threshold = threshold
        self.full_passes = 0
        self.scans = 0

    def try_redact_text(self, value: str) -> str | None:
        if len(value) >= self._threshold:
            self.full_passes += 1
        return super().try_redact_text(value)

    def _finditer(self, pattern: Any, text: str, digest: bytes | None = None) -> Any:
        self.scans += 1
        return super()._finditer(pattern, text, digest)

    def reset(self) -> None:
        self.full_passes = 0
        self.scans = 0


def _filler(chars: int) -> str:
    return _FILLER_LINE * (chars // len(_FILLER_LINE) + 1)


def _write(root: Path, body: str, title: str = "Big note") -> None:
    metadata = {
        "id": _NOTE_ID,
        "title": title,
        "created": "2026-01-01T00:00:00+00:00",
        "updated": "2026-01-01T00:00:00+00:00",
        "origin": "ai",
        "confidence": "high",
        "last_verified": "2026-01-01",
        "tags": ["memory"],
    }
    (root / _REL_PATH).write_text(serialize(metadata, body), encoding="utf-8")


def _clean_body() -> str:
    return "# Big note\n\n" + _filler(_MIN_CHARS * 2)


def _write_dirty(root: Path) -> None:
    _write(root, _dirty_body(), title=_DIRTY_TITLE)


def _dirty_body() -> str:
    parts = [f"# {_DIRTY_TITLE}\n\n"]
    chunk = _filler(_MIN_CHARS // _PAGES_CHECKED)
    for _ in range(_PAGES_CHECKED + 1):
        parts.append(chunk)
        parts.append(_SECRET_LINE + "\n")
    return "".join(parts)


def _make_app(
    root: Path, redactor: SecretRedactor | None = None, memo: RedactionMemo | None = None
) -> DatacronApp:
    app = build_app(
        settings=Settings(read_paths=[root], vault_root=root),
        vault_root=root,
        secret_redactor=redactor,
    )
    if memo is not None:
        object.__setattr__(app, "redaction_memo", memo)
    return app


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    return root


async def _read(app: DatacronApp, offset: int = 0) -> dict[str, Any]:
    return await _get_note_impl(
        app, id_or_path=_REL_PATH, fmt="full", offset=offset, limit=_PAGE_CHARS
    )


async def _pages(app: DatacronApp) -> list[dict[str, Any]]:
    pages = []
    offset: int | None = 0
    while offset is not None:
        page = await _read(app, offset)
        assert "error" not in page, page
        pages.append(page)
        offset = page["next_offset"]
    return pages


async def test_clean_large_note_is_scanned_once_per_version(vault: Path) -> None:
    _write(vault, _clean_body())
    redactor = CountingRedactor()
    app = _make_app(vault, redactor)
    first = await _read(app)
    assert redactor.full_passes == _FULL_PASSES_COLD
    redactor.reset()
    offset = first["next_offset"]
    for _ in range(_PAGES_CHECKED - 1):
        assert offset is not None
        page = await _read(app, offset)
        offset = page["next_offset"]
    await _read(app)
    assert redactor.full_passes == 0
    _write(vault, _clean_body() + "an edit\n")
    await _read(app)
    assert redactor.full_passes == _FULL_PASSES_COLD


async def test_dirty_large_note_later_pages_do_no_scan(vault: Path) -> None:
    _write_dirty(vault)
    redactor = CountingRedactor()
    app = _make_app(vault, redactor)
    first = await _read(app)
    assert redactor.full_passes == _FULL_PASSES_COLD
    assert first["title"] == REDACTED
    redactor.reset()
    offset = first["next_offset"]
    count = 0
    while offset is not None:
        page = await _read(app, offset)
        assert page["title"] == REDACTED
        offset = page["next_offset"]
        count += 1
    assert count >= 1
    assert redactor.full_passes == 0
    assert redactor.scans == 0


async def test_dirty_title_matches_unmemoized_computation(vault: Path) -> None:
    _write_dirty(vault)
    memo_app = _make_app(vault)
    plain_app = _make_app(vault, memo=RedactionMemo(max_entries=0))
    note = await memo_app.vault_reader.read_note(vault / _REL_PATH)
    for _ in range(2):
        assert protect_note_title(memo_app, note) == protect_note_title(plain_app, note)
    assert protect_note_title(memo_app, note) == REDACTED
    # Same result when a caller supplies a pre-parsed heading list.
    headings = markdown_headings(split_markdown_lines(note.content))
    assert protect_note_title(memo_app, note, headings=headings) == REDACTED


async def test_pages_equal_unmemoized_pages_with_secrets_at_boundaries(vault: Path) -> None:
    filler = _filler(_PAGE_CHARS)
    body = ""
    for index in range(_PAGES_CHECKED):
        body += filler[: _PAGE_CHARS - index - 7] + "\n" + _SECRET_LINE + "\n"
    body += filler
    _write(vault, body)
    memo_app = _make_app(vault)
    plain_app = _make_app(vault, memo=RedactionMemo(max_entries=0))
    memo_pages = await _pages(memo_app)
    # Read a second time so every page is served from the memo.
    again = await _pages(memo_app)
    plain_pages = await _pages(plain_app)
    assert len(memo_pages) >= _PAGES_CHECKED
    assert json.dumps(memo_pages) == json.dumps(plain_pages) == json.dumps(again)
    assert all(_HIDDEN_VALUE not in json.dumps(page) for page in memo_pages)


async def test_full_payload_key_order_and_content_are_unchanged(vault: Path) -> None:
    _write(vault, _clean_body())
    app = _make_app(vault)
    page = await _read(app)
    keys = list(page)
    assert keys.index("format") + 1 == keys.index("content")
    note = await app.vault_reader.read_note(vault / _REL_PATH)
    expected_text = app.secret_redactor.redact_text(note.content)[:_PAGE_CHARS]
    assert expected_text in page["content"]
    assert page["total_chars"] == len(app.secret_redactor.redact_text(note.content))


def _raise_timeout(*_args: object, **_kwargs: object) -> Any:
    raise RegexTimeoutError("custom_pattern_0", 1.0)


async def test_timeout_is_withheld_and_never_stored(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(vault, _clean_body())
    redactor = SecretRedactor([_CUSTOM_PATTERN])
    app = _make_app(vault, redactor)
    note = await app.vault_reader.read_note(vault / _REL_PATH)
    with monkeypatch.context() as patch:
        patch.setattr(redactor, "_run_custom", _raise_timeout)
        assert app.redaction_memo.redact(redactor, note.content) == REDACTION_TIMEOUT_WITHHELD
        assert app.redaction_memo.is_clean(redactor, note.raw_content) is False
        assert app.redaction_memo.clean_verdict(redactor, note.raw_content) is None
        # The raw note counts as dirty on a timeout, so the heading scan withholds the title.
        assert protect_note_title(app, note) == REDACTED
        assert len(app.redaction_memo) == 0
    assert app.redaction_memo.redact(redactor, note.content) == note.content
    assert app.redaction_memo.is_clean(redactor, note.raw_content) is True
    assert protect_note_title(app, note) == note.title
    assert len(app.redaction_memo) == _STORED_AFTER_CLEAN_READ


async def test_dirty_title_timeout_is_not_stored(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_dirty(vault)
    redactor = SecretRedactor([_CUSTOM_PATTERN])
    app = _make_app(vault, redactor)
    note = await app.vault_reader.read_note(vault / _REL_PATH)
    with monkeypatch.context() as patch:
        patch.setattr(redactor, "_run_custom", _raise_timeout)
        assert protect_note_title(app, note) == REDACTED
        assert len(app.redaction_memo) == 0
    assert protect_note_title(app, note) == REDACTED
    assert len(app.redaction_memo) == _STORED_AFTER_DIRTY_TITLE


def test_two_redactors_never_share_entries() -> None:
    memo = RedactionMemo()
    text = "zebra-1234 " + _filler(_MIN_CHARS)
    plain = SecretRedactor()
    custom = SecretRedactor([_CUSTOM_PATTERN])
    assert memo.is_clean(plain, text) is True
    assert memo.redact(plain, text) == text
    assert memo.is_clean(custom, text) is False
    assert memo.redact(custom, text) == custom.redact_text(text)
    assert memo.redact(custom, text) != text
    assert memo.redact(plain, text) == text
    assert len(memo) == 4


def test_small_texts_are_never_stored() -> None:
    memo = RedactionMemo()
    redactor = SecretRedactor()
    small = f"{_SECRET_LINE} and more"
    assert len(small) < _MIN_CHARS
    assert memo.redact(redactor, small) == redactor.redact_text(small)
    assert memo.is_clean(redactor, small) is False
    assert memo.is_clean(redactor, "nothing here") is True
    assert (
        memo.protected_title(redactor, small, small, "t", lambda: ("computed", True)) == "computed"
    )
    assert len(memo) == 0


def test_protected_title_computes_once_and_skips_incomplete() -> None:
    memo = RedactionMemo()
    redactor = SecretRedactor()
    big = _filler(_MIN_CHARS)
    calls: list[int] = []

    def compute_complete() -> tuple[str, bool]:
        calls.append(1)
        return "value", True

    assert memo.protected_title(redactor, big, big, "t", compute_complete) == "value"
    assert memo.protected_title(redactor, big, big, "t", compute_complete) == "value"
    assert len(calls) == 1
    assert memo.protected_title(redactor, big, big, "other", lambda: ("o", False)) == "o"
    assert len(memo) == 1


def test_lru_evicts_by_entry_count_and_recency() -> None:
    memo = RedactionMemo(max_entries=_ENTRY_CAP, min_chars=1)
    redactor = CountingRedactor(threshold=1)
    texts = [f"text number {index}" for index in range(_ENTRY_CAP + 1)]
    for text in texts[:_ENTRY_CAP]:
        memo.redact(redactor, text)
    memo.redact(redactor, texts[0])
    assert redactor.full_passes == _ENTRY_CAP
    memo.redact(redactor, texts[_ENTRY_CAP])
    assert len(memo) == _ENTRY_CAP
    assert redactor.full_passes == _ENTRY_CAP + 1
    memo.redact(redactor, texts[0])
    assert redactor.full_passes == _ENTRY_CAP + 1
    memo.redact(redactor, texts[1])
    assert redactor.full_passes == _ENTRY_CAP + 2


def test_lru_respects_byte_budget_and_skips_oversized_entry() -> None:
    redactor = SecretRedactor()
    memo = RedactionMemo(max_bytes=_SMALL_BUDGET_BYTES, min_chars=1)
    for index in range(10):
        memo.redact(redactor, f"short text {index}")
    assert memo.total_bytes <= _SMALL_BUDGET_BYTES
    assert 0 < len(memo) < 10
    big = "x" * (_SMALL_BUDGET_BYTES * 4)
    before = len(memo)
    assert memo.redact(redactor, big) == big
    assert len(memo) == before
    assert memo.total_bytes <= _SMALL_BUDGET_BYTES


def test_disabled_memo_stores_nothing() -> None:
    memo = RedactionMemo(max_entries=0, min_chars=1)
    redactor = SecretRedactor()
    assert memo.redact(redactor, "abc") == "abc"
    assert len(memo) == 0


class FinalPassTimeoutRedactor(SecretRedactor):
    """Redactor whose redaction of one exact text can be made to time out."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_on: str | None = None
        self.final_calls = 0

    def try_redact_text(self, value: str) -> str | None:
        if value == self.fail_on:
            self.final_calls += 1
            return None
        return super().try_redact_text(value)


def _dirty_note_with_plain_title() -> str:
    return "# Big note\n\n" + _filler(_MIN_CHARS) + _SECRET_LINE + "\n"


def test_fragment_redactor_reports_final_pass_timeout() -> None:
    redactor = FinalPassTimeoutRedactor()
    fragment = redactor.fragment_redactor("# Big note\n\nbody\n")
    assert fragment.redact("Big note", 1, 1) == "Big note"
    assert fragment.timed_out is False
    redactor.fail_on = "Big note"
    assert fragment.redact("Big note", 1, 1) == REDACTION_TIMEOUT_WITHHELD
    assert fragment.timed_out is True


async def test_final_pass_timeout_on_title_is_not_stored(vault: Path) -> None:
    _write(vault, _dirty_note_with_plain_title())
    redactor = FinalPassTimeoutRedactor()
    app = _make_app(vault, redactor)
    note = await app.vault_reader.read_note(vault / _REL_PATH)
    assert len(note.raw_content) >= _MIN_CHARS
    redactor.fail_on = note.title
    assert protect_note_title(app, note) == REDACTED
    assert redactor.final_calls == 1
    stored = len(app.redaction_memo)
    # The timeout outcome was not memoized: the computation runs again.
    assert protect_note_title(app, note) == REDACTED
    assert redactor.final_calls == _FINAL_CALLS_AFTER_RETRY
    assert len(app.redaction_memo) == stored
    redactor.fail_on = None
    assert protect_note_title(app, note) == note.title
