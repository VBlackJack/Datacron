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
"""Bounded, thread-safe LRU memo of secret-redaction outcomes for large texts."""

from __future__ import annotations

import sys
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import final

from datacron.core.config import (
    RETRIEVAL_REDACTION_MEMO_MAX_BYTES,
    RETRIEVAL_REDACTION_MEMO_MAX_ENTRIES,
    RETRIEVAL_REDACTION_MEMO_MIN_CHARS,
)
from datacron.core.security import REDACTION_TIMEOUT_WITHHELD, SecretRedactor

_Key = tuple[object, ...]
_Value = str | bool

_KIND_REDACT = "redact"
_KIND_CLEAN = "clean"
_KIND_TITLE = "title"


def _digest(text: str) -> bytes:
    return SecretRedactor._text_digest(text)


@final
class RedactionMemo:
    """Memoize redaction outcomes so a large note is scanned once per version.

    ``get_note`` pages a large note: every page used to redact the whole body and
    re-check the whole raw note, only to slice a small window of the result. The
    outcome of a redaction pass is a pure function of the redactor and the text,
    so this memo keeps it keyed by ``(redactor, kind, sha256(text)...)``. The
    redactor object is part of the key: a different pattern set never hits. The
    kind is part of the key: a redacted string, a clean verdict and a protected
    title of the same text never collide.

    Only texts of at least ``RETRIEVAL_REDACTION_MEMO_MIN_CHARS`` are memoized;
    smaller ones go straight to the redactor (no hashing, no entry for titles,
    tags or paths).

    Stored values are redacted outputs (secret-free), booleans and protected
    titles, never the plaintext that was scanned. The key holds digests only.

    Only outcomes of a pass that completed are stored. A custom-pattern timeout
    yields the withheld marker (or a "not clean" verdict) exactly as an unmemoized
    call does, and is never stored, so the redactor's own timeout memo keeps
    governing retries. A hit serves a completed redaction where a fresh call
    might have timed out: both fail closed.

    The budget is an estimate in bytes (``sys.getsizeof`` of the stored value plus
    the key digests). Least recently used entries are evicted until both limits
    hold; an entry larger than ``max_bytes`` alone is returned but never stored.
    Work is done outside the lock, so two threads may compute the same entry once
    each; the result is identical.
    """

    def __init__(
        self,
        max_bytes: int = RETRIEVAL_REDACTION_MEMO_MAX_BYTES,
        max_entries: int = RETRIEVAL_REDACTION_MEMO_MAX_ENTRIES,
        min_chars: int = RETRIEVAL_REDACTION_MEMO_MIN_CHARS,
    ) -> None:
        self._max_bytes = max_bytes
        self._max_entries = max_entries
        self._min_chars = min_chars
        self._lock = threading.Lock()
        self._entries: OrderedDict[_Key, tuple[_Value, int]] = OrderedDict()
        self._total_bytes = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def total_bytes(self) -> int:
        """Return the estimated size in bytes of the stored entries."""
        with self._lock:
            return self._total_bytes

    def redact(self, redactor: SecretRedactor, text: str) -> str:
        """Return ``redactor.redact_text(text)``, computed once per text while cached."""
        if len(text) < self._min_chars:
            return redactor.redact_text(text)
        key: _Key = (redactor, _KIND_REDACT, _digest(text))
        hit = self._get(key)
        if isinstance(hit, str):
            return hit
        redacted = redactor.try_redact_text(text)
        if redacted is None:
            return REDACTION_TIMEOUT_WITHHELD
        self._put(key, redacted)
        return redacted

    def clean_verdict(self, redactor: SecretRedactor, text: str) -> bool | None:
        """Return whether redaction leaves ``text`` unchanged, or None on a timeout.

        None is never stored, so a later call runs the pass again.
        """
        if len(text) < self._min_chars:
            redacted = redactor.try_redact_text(text)
            return None if redacted is None else redacted == text
        key: _Key = (redactor, _KIND_CLEAN, _digest(text))
        hit = self._get(key)
        if isinstance(hit, bool):
            return hit
        redacted = redactor.try_redact_text(text)
        if redacted is None:
            return None
        verdict = redacted == text
        self._put(key, verdict)
        return verdict

    def is_clean(self, redactor: SecretRedactor, text: str) -> bool:
        """Return ``redactor.redact_text(text) == text``; a timeout is never clean."""
        return self.clean_verdict(redactor, text) is True

    def protected_title(
        self,
        redactor: SecretRedactor,
        raw_content: str,
        content: str,
        title: str,
        compute: Callable[[], tuple[str, bool]],
    ) -> str:
        """Return the protected title of a note, computed once per note version.

        ``compute`` returns ``(title, complete)``; ``complete`` is False when any
        timeout shaped the result, in which case it is returned but not stored.
        Notes shorter than the memo threshold are computed directly.
        """
        if len(raw_content) < self._min_chars:
            return compute()[0]
        key: _Key = (redactor, _KIND_TITLE, _digest(raw_content), _digest(content), _digest(title))
        hit = self._get(key)
        if isinstance(hit, str):
            return hit
        value, complete = compute()
        if complete:
            self._put(key, value)
        return value

    def _get(self, key: _Key) -> _Value | None:
        with self._lock:
            hit = self._entries.get(key)
            if hit is None:
                return None
            self._entries.move_to_end(key)
            return hit[0]

    def _put(self, key: _Key, value: _Value) -> None:
        cost = sys.getsizeof(value) + sum(
            sys.getsizeof(part) for part in key if isinstance(part, bytes)
        )
        if cost > self._max_bytes or self._max_entries < 1:
            return
        with self._lock:
            previous = self._entries.pop(key, None)
            if previous is not None:
                self._total_bytes -= previous[1]
            self._entries[key] = (value, cost)
            self._total_bytes += cost
            while self._entries and (
                len(self._entries) > self._max_entries or self._total_bytes > self._max_bytes
            ):
                _, (_, evicted_cost) = self._entries.popitem(last=False)
                self._total_bytes -= evicted_cost
