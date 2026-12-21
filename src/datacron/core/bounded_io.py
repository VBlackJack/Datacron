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
"""Bounded reads that do not allocate their limit up front."""

from __future__ import annotations

from typing import BinaryIO, Final

__all__ = ["BOUNDED_READ_CHUNK_BYTES", "read_at_most"]

BOUNDED_READ_CHUNK_BYTES: Final[int] = 64 * 1024


def read_at_most(stream: BinaryIO, size: int) -> bytes:
    """Return up to ``size`` bytes of ``stream``, asking for one chunk at a time.

    ``stream.read(size)`` allocates ``size`` bytes before it reads anything, so a
    64 MiB safety limit cost 64 MiB of allocation for every 4 KB note. Sizing the
    request from the file instead would cut a file that grows during the read,
    so the caller passes its limit plus one and compares the length.
    """
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(min(remaining, BOUNDED_READ_CHUNK_BYTES))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)
