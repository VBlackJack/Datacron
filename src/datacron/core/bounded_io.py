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

import os
from typing import BinaryIO, Final

__all__ = ["BOUNDED_READ_CHUNK_BYTES", "read_at_most"]

BOUNDED_READ_CHUNK_BYTES: Final[int] = 64 * 1024


def read_at_most(stream: BinaryIO, size: int) -> bytes:
    """Return up to ``size`` bytes of ``stream``, asking for the whole file at once.

    ``stream.read(size)`` allocates ``size`` bytes before it reads anything, so a
    64 MiB safety limit cost 64 MiB of allocation for every 4 KB note. The first
    request is therefore sized from the file, as one call: reading a file another
    program rewrites in place in small pieces mixes its old and new content far
    more often. One byte more than the file holds is asked for, so a short answer
    means the end; a file that grew meanwhile is read on up to ``size``.
    """
    request = min(size, os.fstat(stream.fileno()).st_size + 1)
    chunks = [stream.read(request)]
    remaining = size - len(chunks[0])
    if len(chunks[0]) == request:
        while remaining > 0:
            chunk = stream.read(min(remaining, BOUNDED_READ_CHUNK_BYTES))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    return b"".join(chunks)
