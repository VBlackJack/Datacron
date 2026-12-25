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
"""The lock of a locked copy: one stored entry in a WinZip AE-2 AES-256 ZIP.

The layout can never change for the copies already made, and other programs open
it. Nothing here ever writes the words, in clear or derived, anywhere.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import os
import re
import struct
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING, Final, Literal

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from datacron.backup.phrase import Phrase

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer

__all__ = [
    "FORMAT_VERSION",
    "LOCKED_NAMES",
    "LockedCopyError",
    "LockedLabel",
    "LockedView",
    "is_locked_name",
    "lock",
    "opened",
    "read_label",
]

FORMAT_VERSION: Final[int] = 1

# The names given to locked copies, in both languages of the program. They are
# part of the format: a copy made years ago must still be recognised.
_NAME: Final[str] = (
    r"Datacron-(?:copie-verrouillee-{date}-feuille|locked-copy-{date}-sheet)"
    r"-(?P<sheet>[0-9]{{4}})(?: ?\([0-9]+\))?\.zip"
).format(date=r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{2}h[0-9]{2}")
LOCKED_NAMES: Final[str] = f"(?i:{_NAME})"
_LOCKED_NAME: Final[re.Pattern[str]] = re.compile(LOCKED_NAMES)

_COMMENT: Final[str] = (
    "Datacron locked copy {version} / copie verrouillee {version} - sheet / feuille {sheet:04d}"
)
_COMMENT_VERSION: Final[re.Pattern[bytes]] = re.compile(rb"Datacron locked copy ([0-9]{1,9}) ")
_COMMENT_SHEET: Final[re.Pattern[bytes]] = re.compile(rb"feuille ([0-9]{4})(?![0-9])")

_LOCAL: Final[struct.Struct] = struct.Struct("<4sHHHHHIIIHH")
_CENTRAL: Final[struct.Struct] = struct.Struct("<4sHHHHHHIIIHHHHHII")
_END: Final[struct.Struct] = struct.Struct("<4sHHHHIIH")
_END64: Final[struct.Struct] = struct.Struct("<4sQHHIIQQQQ")
_LOCATOR: Final[struct.Struct] = struct.Struct("<4sIQI")
_FIELD: Final[struct.Struct] = struct.Struct("<HH")
_AES_FIELD: Final[struct.Struct] = struct.Struct("<H2sBH")

_LOCAL_SIGNATURE: Final[bytes] = b"PK\x03\x04"
_CENTRAL_SIGNATURE: Final[bytes] = b"PK\x01\x02"
_END_SIGNATURE: Final[bytes] = b"PK\x05\x06"
_END64_SIGNATURE: Final[bytes] = b"PK\x06\x06"
_LOCATOR_SIGNATURE: Final[bytes] = b"PK\x06\x07"

_VERSION_NEEDED: Final[int] = 51
_FLAG_LOCKED: Final[int] = 0x0001
_FLAG_SIZES_AFTER: Final[int] = 0x0008
_FLAG_UTF8: Final[int] = 0x0800
_METHOD_AES: Final[int] = 99
_METHOD_STORED: Final[int] = 0
_AES_ID: Final[int] = 0x9901
_ZIP64_ID: Final[int] = 0x0001
_AES_VERSION: Final[int] = 2
_AES_VENDOR: Final[bytes] = b"AE"
_AES_STRENGTH: Final[int] = 3
_MASK32: Final[int] = 0xFFFFFFFF
_MASK16: Final[int] = 0xFFFF
# The value from which a size or an offset no longer fits its 32-bit field.
_ZIP64_LIMIT: int = _MASK32

_ROUNDS: Final[int] = 1000
_KEY_BYTES: Final[int] = 32
_SALT_BYTES: Final[int] = 16
_CHECK_BYTES: Final[int] = 2
_CODE_BYTES: Final[int] = 10
_OVERHEAD: Final[int] = _SALT_BYTES + _CHECK_BYTES + _CODE_BYTES

_BLOCK: Final[int] = 16
_CHUNK: Final[int] = 1 << 18
_RUN_BLOCKS: Final[int] = _CHUNK // _BLOCK
# The counters 1 to _RUN_BLOCKS, and a 1 in each of their lanes: adding n times the
# second to the first moves the whole run n blocks further without any carry.
_COUNTERS: Final[bytes] = b"".join(
    number.to_bytes(_BLOCK, "little") for number in range(1, _RUN_BLOCKS + 1)
)
_ONES: Final[bytes] = (1).to_bytes(_BLOCK, "little") * _RUN_BLOCKS
# A full run is what a copy is made of: its two numbers are converted once.
_RUN: Final[tuple[int, int]] = (
    int.from_bytes(_COUNTERS, "little"),
    int.from_bytes(_ONES, "little"),
)

_TAIL_BYTES: Final[int] = _END.size + _MASK16 + _LOCATOR.size + _END64.size
_MAX_DIRECTORY_BYTES: Final[int] = 1 << 17
_DOS_FIRST_YEAR: Final[int] = 1980
_DOS_LAST_YEAR: Final[int] = 2107

Reason = Literal["words", "damaged", "not_ours", "newer"]


class LockedCopyError(Exception):
    """A locked copy could not be opened or made."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason: Reason = reason


@dataclass(frozen=True, slots=True)
class LockedLabel:
    """What a copy says of itself outside the lock. Hints for messages, nothing more."""

    sheet: int
    written: datetime | None
    version: int = FORMAT_VERSION


def is_locked_name(name: str) -> int | None:
    """Return the sheet number of a file named like a locked copy, or None."""
    found = _LOCKED_NAME.fullmatch(name)
    return None if found is None else int(found["sheet"])


class _KeyStream:
    """WinZip AES-CTR: a little-endian block counter that starts at 1."""

    def __init__(self, key: bytes) -> None:
        self._encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()  # noqa: S305 - ECB only makes the key stream of WinZip's CTR; the library has no little-endian counter

    def apply(self, data: bytes, offset: int) -> bytes:
        """Lock or unlock ``data``, which starts ``offset`` bytes into the entry."""
        first, skip = divmod(offset, _BLOCK)
        parts = []
        view = memoryview(data)
        while view:
            piece = view[: _CHUNK - skip]
            width = (skip + len(piece) + _BLOCK - 1) // _BLOCK * _BLOCK
            base, ones = (
                _RUN
                if width == _CHUNK
                else (
                    int.from_bytes(_COUNTERS[:width], "little"),
                    int.from_bytes(_ONES[:width], "little"),
                )
            )
            counters = base + first * ones
            stream = self._encryptor.update(counters.to_bytes(width, "little"))
            mixed = int.from_bytes(piece, "little") ^ int.from_bytes(
                stream[skip : skip + len(piece)], "little"
            )
            parts.append(mixed.to_bytes(len(piece), "little"))
            view = view[len(piece) :]
            first += width // _BLOCK
            skip = 0
        return b"".join(parts)


def _keys(phrase: Phrase, salt: bytes) -> tuple[_KeyStream, hmac.HMAC, bytes]:
    # Tested before encoding: an encoding error would carry the words with it. No
    # local name holds them, so that no frame of a traceback does.
    if not phrase.text.isascii():
        raise LockedCopyError("words")
    raw = hashlib.pbkdf2_hmac(
        "sha1", phrase.text.encode("ascii"), salt, _ROUNDS, 2 * _KEY_BYTES + _CHECK_BYTES
    )
    return (
        _KeyStream(raw[:_KEY_BYTES]),
        hmac.new(raw[_KEY_BYTES : 2 * _KEY_BYTES], digestmod=hashlib.sha1),
        raw[2 * _KEY_BYTES :],
    )


def _dos_stamp(written: datetime) -> tuple[int, int]:
    local = written.astimezone()
    year = min(max(local.year, _DOS_FIRST_YEAR), _DOS_LAST_YEAR)
    return (
        (local.hour << 11) | (local.minute << 5) | (local.second // 2),
        ((year - _DOS_FIRST_YEAR) << 9) | (local.month << 5) | local.day,
    )


def _moment(time: int, date: int) -> datetime | None:
    try:
        return datetime(
            (date >> 9) + _DOS_FIRST_YEAR,
            (date >> 5) & 0x0F,
            date & 0x1F,
            time >> 11,
            (time >> 5) & 0x3F,
            (time & 0x1F) * 2,
        )
    except ValueError:
        return None


def lock(
    source: IO[bytes],
    size: int,
    sink: IO[bytes],
    phrase: Phrase,
    *,
    inner_name: str,
    written: datetime,
    sheet: int,
    after: Callable[[int], None],
) -> str:
    """Write ``size`` bytes of ``source`` to ``sink``, locked with the words.

    ``after`` is told how many bytes of the source are done. Return the SHA-256 of
    everything that went to ``sink``. A source that does not hold exactly ``size``
    bytes is refused as damaged.
    """
    name = inner_name.encode("ascii")
    locked_size = size + _OVERHEAD
    big = locked_size >= _ZIP64_LIMIT
    extra = _FIELD.pack(_AES_ID, _AES_FIELD.size) + _AES_FIELD.pack(
        _AES_VERSION, _AES_VENDOR, _AES_STRENGTH, _METHOD_STORED
    )
    if big:
        extra += _FIELD.pack(_ZIP64_ID, 16) + struct.pack("<QQ", size, locked_size)
    time, date = _dos_stamp(written)
    fields = (
        _VERSION_NEEDED,
        _FLAG_LOCKED | _FLAG_UTF8,
        _METHOD_AES,
        time,
        date,
        0,
        _MASK32 if big else locked_size,
        _MASK32 if big else size,
        len(name),
        len(extra),
    )
    salt = os.urandom(_SALT_BYTES)
    keystream, code, check = _keys(phrase, salt)

    digest = hashlib.sha256()
    total = 0

    def put(data: bytes) -> None:
        nonlocal total
        if sink.write(data) != len(data):
            raise OSError("short write")
        digest.update(data)
        total += len(data)

    put(_LOCAL.pack(_LOCAL_SIGNATURE, *fields) + name + extra + salt + check)
    done = 0
    while done < size:
        data = source.read(min(_CHUNK, size - done))
        if not data:
            raise LockedCopyError("damaged")
        locked = keystream.apply(data, done)
        code.update(locked)
        put(locked)
        done += len(data)
        after(done)
    if source.read(1):
        raise LockedCopyError("damaged")
    put(code.digest()[:_CODE_BYTES])

    comment = _COMMENT.format(version=FORMAT_VERSION, sheet=sheet).encode("ascii")
    start = total
    put(_CENTRAL.pack(_CENTRAL_SIGNATURE, _VERSION_NEEDED, *fields, 0, 0, 0, 0, 0) + name + extra)
    length = total - start
    if start >= _ZIP64_LIMIT:
        end64 = total
        put(
            _END64.pack(
                _END64_SIGNATURE,
                _END64.size - 12,
                _VERSION_NEEDED,
                _VERSION_NEEDED,
                0,
                0,
                1,
                1,
                length,
                start,
            )
        )
        put(_LOCATOR.pack(_LOCATOR_SIGNATURE, 0, end64, 1))
    offset = _MASK32 if start >= _ZIP64_LIMIT else start
    put(_END.pack(_END_SIGNATURE, 0, 0, 1, 1, length, offset, len(comment)) + comment)
    return digest.hexdigest()


def _read_at(stream: IO[bytes], offset: int, size: int) -> bytes:
    """Read ``size`` bytes at ``offset``; less only when the file ends first."""
    stream.seek(offset)
    parts = []
    while size > 0 and (data := stream.read(size)):
        parts.append(data)
        size -= len(data)
    return b"".join(parts)


def _tail(stream: IO[bytes]) -> tuple[bytes, int]:
    end = stream.seek(0, os.SEEK_END)
    start = max(0, end - _TAIL_BYTES)
    return _read_at(stream, start, end - start), start


def _comment(tail: bytes) -> bytes:
    """Return the comment of the last end record, even one that is cut or followed."""
    at = tail.rfind(_END_SIGNATURE)
    if at < 0 or at + _END.size > len(tail):
        return b""
    length = _END.unpack_from(tail, at)[-1]
    return tail[at + _END.size : at + _END.size + length]


def read_label(path: Path) -> LockedLabel | None:
    """Return what the two ends of ``path`` say, or None without a comment of ours."""
    with path.open("rb") as stream:
        tail, _ = _tail(stream)
        head = _read_at(stream, 0, _LOCAL.size)
    comment = _comment(tail)
    version = _COMMENT_VERSION.match(comment)
    if version is None:
        return None
    number = int(version[1])
    sheet = _COMMENT_SHEET.search(comment)
    # A later format may say the rest another way: it is still reported as newer.
    if number <= FORMAT_VERSION and sheet is None:
        return None
    written = None
    if len(head) == _LOCAL.size and head.startswith(_LOCAL_SIGNATURE):
        fields = _LOCAL.unpack(head)
        written = _moment(fields[4], fields[5])
    return LockedLabel(int(sheet[1]) if sheet else 0, written, number)


def _aes_field_and_sizes(extra: bytes, sizes: list[int]) -> bytes | None:
    """Return the AES field, and replace the masked ``sizes`` by their Zip64 values."""
    found = None
    at = 0
    while at + _FIELD.size <= len(extra):
        identifier, length = _FIELD.unpack_from(extra, at)
        value = extra[at + _FIELD.size : at + _FIELD.size + length]
        if len(value) != length:
            raise LockedCopyError("damaged")
        if identifier == _AES_ID:
            found = value
        elif identifier == _ZIP64_ID:
            wide = 0
            for index, size in enumerate(sizes):
                if size == _MASK32:
                    if wide + 8 > length:
                        raise LockedCopyError("damaged")
                    sizes[index] = int.from_bytes(value[wide : wide + 8], "little")
                    wide += 8
        at += _FIELD.size + length
    return found


def _directory(stream: IO[bytes]) -> tuple[int, int]:
    """Locate the one-entry directory: its offset and its length."""
    tail, tail_start = _tail(stream)
    at = tail.rfind(_END_SIGNATURE)
    if at < 0 or at + _END.size > len(tail):
        head = _read_at(stream, 0, _LOCAL.size)
        # A locked entry, or a start too short to tell, with no end: the file is cut.
        cut = head[:4] == _LOCAL_SIGNATURE[: len(head)] and (
            len(head) < _LOCAL.size or _LOCAL.unpack(head)[3] == _METHOD_AES
        )
        raise LockedCopyError("damaged" if cut else "not_ours")
    _, disk, directory_disk, here, count, length, offset, comment = _END.unpack_from(tail, at)
    after = len(tail) - at - _END.size - comment
    if after:
        raise LockedCopyError("damaged" if after < 0 else "not_ours")
    end = tail_start + at
    locator = at - _LOCATOR.size
    if locator >= 0 and tail[locator : locator + 4] == _LOCATOR_SIGNATURE:
        record = locator - _END64.size
        if record < 0 or tail[record : record + 4] != _END64_SIGNATURE:
            raise LockedCopyError("damaged")
        _, _, _, _, disk, directory_disk, here, count, length, offset = _END64.unpack_from(
            tail, record
        )
        end = tail_start + record
        stated = _LOCATOR.unpack_from(tail, locator)[2]
        if stated != end:
            raise LockedCopyError("damaged" if stated > end else "not_ours")
    elif offset == _MASK32:
        raise LockedCopyError("damaged")
    if disk or directory_disk or here != 1 or count != 1:
        raise LockedCopyError("not_ours")
    start = end - length
    if start != offset:
        # Bytes are missing when the directory comes too early, added when too late.
        raise LockedCopyError("damaged" if start < offset else "not_ours")
    if length > _MAX_DIRECTORY_BYTES:
        raise LockedCopyError("not_ours")
    return start, length


def _entry(stream: IO[bytes]) -> tuple[int, int]:
    """Check the structure; return where the locked data starts and its plain size."""
    start, length = _directory(stream)
    central = _read_at(stream, start, length)
    if len(central) < _CENTRAL.size or not central.startswith(_CENTRAL_SIGNATURE):
        raise LockedCopyError("damaged")
    fields = _CENTRAL.unpack_from(central)
    flags, method = fields[3], fields[4]
    name_length, extra_length, comment_length = fields[10], fields[11], fields[12]
    if _CENTRAL.size + name_length + extra_length + comment_length != length:
        raise LockedCopyError("damaged")
    extra_at = _CENTRAL.size + name_length
    sizes = [fields[9], fields[8], fields[16]]
    aes = _aes_field_and_sizes(central[extra_at : extra_at + extra_length], sizes)
    plain_size, locked_size, local_offset = sizes
    if method != _METHOD_AES or not flags & _FLAG_LOCKED or flags & _FLAG_SIZES_AFTER:
        raise LockedCopyError("not_ours")
    if aes is None or len(aes) != _AES_FIELD.size:
        raise LockedCopyError("not_ours")
    version, _, strength, real_method = _AES_FIELD.unpack(aes)
    if (version, strength, real_method) != (_AES_VERSION, _AES_STRENGTH, _METHOD_STORED):
        raise LockedCopyError("not_ours")
    if local_offset:
        raise LockedCopyError("not_ours")
    if locked_size != plain_size + _OVERHEAD:
        raise LockedCopyError("damaged")

    head = _read_at(stream, 0, _LOCAL.size)
    if len(head) < _LOCAL.size or not head.startswith(_LOCAL_SIGNATURE):
        raise LockedCopyError("damaged")
    local = _LOCAL.unpack(head)
    if local[2] != flags or local[3] != method:
        raise LockedCopyError("damaged")
    data_at = _LOCAL.size + local[9] + local[10]
    if data_at + locked_size != start:
        raise LockedCopyError("damaged" if data_at + locked_size > start else "not_ours")
    return data_at, plain_size


class LockedView(io.RawIOBase):
    """The content of a locked copy, read through the lock from one open file.

    Reading does not prove anything: call ``prove`` before trusting what is read.
    """

    def __init__(self, stream: IO[bytes], data_at: int, size: int, phrase: Phrase) -> None:
        super().__init__()
        self._stream = stream
        self._size = size
        self._position = 0
        salt_and_check = _read_at(stream, data_at, _SALT_BYTES + _CHECK_BYTES)
        if len(salt_and_check) != _SALT_BYTES + _CHECK_BYTES:
            raise LockedCopyError("damaged")
        self._keystream, self._code, expected = _keys(phrase, salt_and_check[:_SALT_BYTES])
        if not hmac.compare_digest(salt_and_check[_SALT_BYTES:], expected):
            raise LockedCopyError("words")
        self._body = data_at + _SALT_BYTES + _CHECK_BYTES

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def _refuse_if_closed(self) -> None:
        if self.closed:
            raise ValueError("I/O operation on closed file")

    def tell(self) -> int:
        self._refuse_if_closed()
        return self._position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        self._refuse_if_closed()
        origin = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self._size}
        if whence not in origin:
            raise ValueError("unsupported whence")
        position = origin[whence] + offset
        if position < 0:
            raise OSError("negative position")
        self._position = position
        return position

    def read(self, size: int | None = -1) -> bytes:
        """Return all the bytes asked for; less only at the end of the content."""
        self._refuse_if_closed()
        left = max(0, self._size - self._position)
        if size is not None and size >= 0:
            left = min(left, size)
        if not left:
            return b""
        data = _read_at(self._stream, self._body + self._position, left)
        if len(data) != left:
            raise LockedCopyError("damaged")
        plain = self._keystream.apply(data, self._position)
        self._position += left
        return plain

    def readinto(self, buffer: WriteableBuffer) -> int:
        with memoryview(buffer).cast("B") as view:
            data = self.read(len(view))
            view[: len(data)] = data
        return len(data)

    def prove(self, check: Callable[[int], None] = lambda done: None) -> None:
        """Compare the code of all the locked bytes; raise ``damaged`` when it differs.

        ``check`` is told how many bytes are done, and may raise to stop.

        ``damaged`` can also mean wrong words: once in 65,536 they pass the 2-byte
        check of the format, and only the code then tells them apart.
        """
        self._refuse_if_closed()
        code = self._code.copy()
        done = 0
        while done < self._size:
            data = _read_at(self._stream, self._body + done, min(_CHUNK, self._size - done))
            if not data:
                raise LockedCopyError("damaged")
            code.update(data)
            done += len(data)
            check(done)
        stated = _read_at(self._stream, self._body + self._size, _CODE_BYTES)
        if not hmac.compare_digest(code.digest()[:_CODE_BYTES], stated):
            raise LockedCopyError("damaged")


@contextmanager
def opened(path: Path, phrase: Phrase) -> Iterator[LockedView]:
    """Open a locked copy with its words.

    The file stays open for as long as the view is used, so a file put in its place
    meanwhile has no effect. Bytes rewritten inside this same file are not held off: a
    proof says what was read while it ran. ``OSError`` passes through.
    """
    with path.open("rb") as stream:
        version = _COMMENT_VERSION.match(_comment(_tail(stream)[0]))
        if version is not None and int(version[1]) > FORMAT_VERSION:
            raise LockedCopyError("newer")
        data_at, size = _entry(stream)
        with LockedView(stream, data_at, size, phrase) as view:
            yield view
