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
"""Make sure a file is on a disk that may be pulled out: flush it, then read it from it.

An ordinary read just after a write is answered from the memory of the computer, which
says nothing of the disk. On Windows the file is therefore opened without that memory.
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import mmap
import os
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import IO, Final, cast

from datacron.core.logger import get_logger
from datacron.core.paths import openable_path

__all__ = ["CHUNK_BYTES", "FLUSH_EVERY_BYTES", "device_digest", "flush_file"]

_LOGGER = get_logger(__name__)

CHUNK_BYTES: Final[int] = 1024 * 1024
# Flushed this often, so that the progress is true and a cancel is quick on a slow stick.
FLUSH_EVERY_BYTES: Final[int] = 16 * 1024**2
# A scanner may hold the new file for a moment with a sharing mode that refuses the open.
_UNBUFFERED_TRY_SECONDS: Final[float] = 3.0
_UNBUFFERED_PAUSE_SECONDS: Final[float] = 0.25
_GENERIC_READ: Final[int] = 0x80000000
_FILE_SHARE_READ: Final[int] = 0x1
_OPEN_EXISTING: Final[int] = 3
_FILE_FLAG_NO_BUFFERING: Final[int] = 0x20000000
_FILE_FLAG_SEQUENTIAL_SCAN: Final[int] = 0x08000000
# macOS: read around the file cache.
_F_NOCACHE: Final[int] = 48


if sys.platform == "win32":
    import msvcrt

    def _unbuffered(path: Path) -> IO[bytes] | None:
        """Open ``path`` without the file cache of Windows, or ``None`` when refused."""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = ctypes.c_void_p
        handle = kernel32.CreateFileW(
            str(openable_path(path)),
            _GENERIC_READ,
            _FILE_SHARE_READ,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_NO_BUFFERING | _FILE_FLAG_SEQUENTIAL_SCAN,
            None,
        )
        if handle is None or handle == ctypes.c_void_p(-1).value:
            return None
        return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY), "rb", buffering=0)

else:
    import fcntl

    def _unbuffered(path: Path) -> IO[bytes] | None:
        """Only Windows can be asked to read the disk itself."""
        return None


def flush_file(path: Path) -> None:
    """Flush a file under its final name: a FAT32 or exFAT disk has no folder flush."""
    # Windows needs a writable handle to flush.
    with openable_path(path).open("r+b") as stream:
        os.fsync(stream.fileno())


def _open_from_disk(path: Path) -> IO[bytes] | None:
    deadline = time.monotonic() + _UNBUFFERED_TRY_SECONDS
    while True:
        stream = _unbuffered(path)
        if stream is not None or time.monotonic() >= deadline:
            return stream
        time.sleep(_UNBUFFERED_PAUSE_SECONDS)


def _forget_cache(stream: IO[bytes]) -> None:
    """Ask a system other than Windows to read the disk again; it promises nothing."""
    with suppress(OSError):
        if sys.platform == "linux":
            os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        elif sys.platform == "darwin":
            fcntl.fcntl(stream.fileno(), _F_NOCACHE, 1)


def _read_into(stream: IO[bytes], buffer: memoryview) -> int:
    """Fill ``buffer`` from a raw file; return how much was read."""
    return int(cast("io.RawIOBase", stream).readinto(buffer) or 0)


def device_digest(path: Path, on_read: Callable[[int], None]) -> tuple[str, bool]:
    """Return the SHA-256 of ``path`` and whether it was read from the disk itself.

    ``on_read`` is told the bytes read so far after each chunk, and may raise to stop.
    """
    digest = hashlib.sha256()
    total = 0
    direct = _open_from_disk(path) if sys.platform == "win32" else None
    if direct is None:
        if sys.platform == "win32":
            _LOGGER.warning("The disk cannot be read directly, reading it as usual: %s", path)
        with openable_path(path).open("rb") as stream:
            _forget_cache(stream)
            while chunk := stream.read(CHUNK_BYTES):
                digest.update(chunk)
                total += len(chunk)
                on_read(total)
        return digest.hexdigest(), False
    # A page aligned buffer, which a direct read needs.
    with direct, mmap.mmap(-1, CHUNK_BYTES) as buffer:
        view = memoryview(buffer)
        try:
            while True:
                size = _read_into(direct, view)
                digest.update(view[:size])
                total += size
                on_read(total)
                # One more read past a short one would be at an offset that is refused.
                if size < CHUNK_BYTES:
                    break
        finally:
            view.release()
    return digest.hexdigest(), True
