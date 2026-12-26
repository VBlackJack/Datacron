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
"""The lock of a locked copy: its format, its refusals and what other programs make of it."""

from __future__ import annotations

import copy
import hashlib
import hmac
import io
import itertools
import os
import pickle
import shutil
import struct
import subprocess
import traceback
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from datacron.backup import archive, locked
from datacron.backup.locked import LockedCopyError, is_locked_name, lock, opened, read_label
from datacron.backup.phrase import Phrase
from datacron.i18n import t

if TYPE_CHECKING:
    from _typeshed import ReadableBuffer as Buffer

WORDS = "amande barque cerise dalle ferme galet hibou jardin"
OTHER_WORDS = "amande barque cerise dalle ferme galet hibou lampe"
WRITTEN = datetime(2026, 12, 25, 15, 6, 8)
SHEET = 4827
INNER = "vos-notes-ouvrir-ensuite.zip"
SALT = bytes(range(16))
GOLDEN_SHA256 = "4746af962d98c5a710c495965069119470711024860d28fc42de42e3b268bb5b"
LONG_GOLDEN_SHA256 = "8f3f9f36e19fbafb765b0e13eb5ab1bd6a79748bf687d0d78e3cbae98afd3984"
FIXTURE = Path(__file__).parents[1] / "fixtures" / "locked" / "made-by-7zip.zip"
FIXTURE_CONTENT = b"Invented notes: the club meets on Tuesday.\n"
# Local header, name and AES field come before the salt.
DATA_AT = 30 + len(INNER) + 11
BODY_AT = DATA_AT + 18
CODE_BYTES = 10


def invented_bytes(size: int) -> bytes:
    """Bytes without any pattern, the same at every run."""
    return hashlib.shake_256(b"invented").digest(size)


def make(
    folder: Path, content: bytes, *, words: str = WORDS, name: str = "copy.zip"
) -> tuple[Path, str]:
    path = folder / name
    with path.open("wb") as sink:
        digest = lock(
            io.BytesIO(content),
            len(content),
            sink,
            Phrase(words),
            inner_name=INNER,
            written=WRITTEN,
            sheet=SHEET,
            after=lambda done: None,
        )
    return path, digest


def read_all(path: Path, words: str = WORDS) -> bytes:
    with opened(path, Phrase(words)) as view:
        view.prove()
        return view.read()


def reason_of(path: Path, words: str = WORDS) -> str:
    with pytest.raises(LockedCopyError) as caught:
        read_all(path, words)
    return caught.value.reason


def inner_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr("notes/outing.md", "# Outing\n\nMeet at the old bridge.\n" * 50)
    return buffer.getvalue()


# More than one run of the key stream, and no multiple of a block.
PLAIN = invented_bytes(locked._CHUNK * 2 + 1234)


@pytest.fixture
def fixed_salt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "urandom", lambda size: SALT[:size])


def test_the_format_never_changes(tmp_path: Path, fixed_salt: None) -> None:
    path, digest = make(tmp_path, b"Invented notes.\n" * 8)

    written = path.read_bytes()
    assert hashlib.sha256(written).hexdigest() == digest == GOLDEN_SHA256
    assert struct.unpack_from("<4sHHH", written) == (b"PK\x03\x04", 51, 0x0801, 99)
    assert written[DATA_AT : DATA_AT + 16] == SALT


def test_round_trip_through_zipfile(tmp_path: Path) -> None:
    content = inner_zip()
    path, digest = make(tmp_path, content)

    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    done: list[int] = []
    with opened(path, Phrase(WORDS)) as view:
        view.prove(done.append)
        with zipfile.ZipFile(view) as bundle:
            assert bundle.testzip() is None
            assert bundle.read("notes/outing.md").startswith(b"# Outing")
    assert done[-1] == len(content)
    with zipfile.ZipFile(path) as outer:
        (info,) = outer.infolist()
        assert (info.filename, info.compress_type, info.CRC) == (INNER, 99, 0)
        assert info.date_time == (2026, 12, 25, 15, 6, 8)


@pytest.mark.parametrize("size", [0, 1, 16, locked._CHUNK, locked._CHUNK * 2 + 7])
def test_any_size(tmp_path: Path, size: int) -> None:
    content = invented_bytes(size)
    path, _ = make(tmp_path, content)

    assert path.stat().st_size > size
    assert read_all(path) == content


def test_the_key_stream_counts_from_one_little_endian(tmp_path: Path, fixed_salt: None) -> None:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    plain = bytes(48)
    path, _ = make(tmp_path, plain)
    key = hashlib.pbkdf2_hmac("sha1", WORDS.encode(), SALT, 1000, 66)[:32]
    # CTR of the library counts big-endian: one block at a time gives the reference.
    expected = b"".join(
        Cipher(algorithms.AES(key), modes.CTR(number.to_bytes(16, "little")))
        .encryptor()
        .update(bytes(16))
        for number in (1, 2, 3)
    )

    assert path.read_bytes()[BODY_AT : BODY_AT + 48] == expected


@pytest.mark.parametrize("blocks", [2**16, 2**32], ids=["1-MiB", "64-GiB"])
def test_the_key_stream_counter_carries_far_into_an_entry(blocks: int) -> None:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    key, skip, first = bytes(range(32)), 5, blocks - 2
    reference = b"".join(
        Cipher(algorithms.AES(key), modes.CTR(number.to_bytes(16, "little")))
        .encryptor()
        .update(bytes(16))
        for number in range(first + 1, first + 6)
    )

    stream = locked._KeyStream(key).apply(bytes(64), 16 * first + skip)

    assert stream == reference[skip : skip + 64]


@pytest.mark.parametrize("size", [31, 33])
def test_a_source_of_another_size_is_refused(size: int) -> None:
    with pytest.raises(LockedCopyError) as caught:
        lock(
            io.BytesIO(bytes(32)),
            size,
            io.BytesIO(),
            Phrase(WORDS),
            inner_name=INNER,
            written=WRITTEN,
            sheet=SHEET,
            after=lambda done: None,
        )
    assert caught.value.reason == "damaged"


def test_wrong_words(tmp_path: Path, fixed_salt: None) -> None:
    path, _ = make(tmp_path, inner_zip())

    assert reason_of(path, OTHER_WORDS) == "words"


@pytest.mark.parametrize(
    ("offset", "reason"),
    [
        (DATA_AT, "words"),
        (DATA_AT + 16, "words"),
        (BODY_AT + 5, "damaged"),
        (-CODE_BYTES, "damaged"),
    ],
    ids=["salt", "check", "data", "code"],
)
def test_one_byte_changed(tmp_path: Path, fixed_salt: None, offset: int, reason: str) -> None:
    content = inner_zip()
    path, _ = make(tmp_path, content)
    raw = bytearray(path.read_bytes())
    if offset < 0:
        offset = BODY_AT + len(content) + CODE_BYTES + offset
    raw[offset] ^= 1
    path.write_bytes(raw)

    assert reason_of(path) == reason


def test_the_label(tmp_path: Path) -> None:
    path, _ = make(tmp_path, b"x")

    label = read_label(path)
    assert label is not None
    assert (label.sheet, label.written, label.version) == (SHEET, WRITTEN, 1)
    assert path.read_bytes().endswith(
        b"Datacron locked copy 1 / copie verrouillee 1 - sheet / feuille 4827"
    )


def test_a_missing_file_passes_through(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        read_label(tmp_path / "absent.zip")
    with pytest.raises(FileNotFoundError), opened(tmp_path / "absent.zip", Phrase(WORDS)):
        pass


def test_a_changed_comment_does_not_close_the_lock(tmp_path: Path) -> None:
    content = inner_zip()
    path, _ = make(tmp_path, content)
    path.write_bytes(path.read_bytes()[:-1] + b"8")

    label = read_label(path)
    assert label is not None
    assert label.sheet == 4828
    assert read_all(path) == content


def test_a_newer_format_is_said_before_any_look_at_the_structure(tmp_path: Path) -> None:
    path = tmp_path / "later.zip"
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("a", "a")
        bundle.writestr("b", "b")
        bundle.comment = b"Datacron locked copy 2 / copie verrouillee 2 - sheet / feuille 4827"

    assert reason_of(path) == "newer"
    label = read_label(path)
    assert label is not None
    assert (label.sheet, label.version) == (SHEET, 2)


@pytest.mark.parametrize("cut", [1, 30, 69, 200])
def test_a_cut_end(tmp_path: Path, cut: int) -> None:
    path, _ = make(tmp_path, inner_zip())
    path.write_bytes(path.read_bytes()[:-cut])

    assert reason_of(path) == "damaged"


@pytest.mark.parametrize("cut", [1, 4, 40, 500])
def test_a_cut_start(tmp_path: Path, cut: int) -> None:
    path, _ = make(tmp_path, inner_zip())
    path.write_bytes(path.read_bytes()[cut:])

    assert reason_of(path) == "damaged"


@pytest.mark.parametrize("keep", [0, 3, 29, 200])
def test_only_the_start_is_left(tmp_path: Path, keep: int) -> None:
    path, _ = make(tmp_path, inner_zip())
    path.write_bytes(path.read_bytes()[:keep])

    assert reason_of(path) == "damaged"


@pytest.mark.parametrize("where", ["before", "between", "after"])
def test_bytes_that_do_not_belong(tmp_path: Path, where: str) -> None:
    content = inner_zip()
    path, _ = make(tmp_path, content)
    raw = path.read_bytes()
    at = {"before": 0, "between": BODY_AT + len(content) + CODE_BYTES, "after": len(raw)}[where]
    path.write_bytes(raw[:at] + b"added" + raw[at:])

    assert reason_of(path) == "not_ours"


def our_comment() -> bytes:
    return locked._COMMENT.format(version=1, sheet=SHEET).encode("ascii")


@pytest.mark.parametrize("names", [["one"], ["one", "two"]], ids=["not-locked", "two-entries"])
def test_another_zip_with_our_comment(tmp_path: Path, names: list[str]) -> None:
    path = tmp_path / "other.zip"
    with zipfile.ZipFile(path, "w") as bundle:
        for name in names:
            bundle.writestr(name, "readable by anyone")
        bundle.comment = our_comment()

    assert reason_of(path) == "not_ours"


def test_not_a_zip(tmp_path: Path) -> None:
    path = tmp_path / "letter.zip"
    path.write_bytes(b"Dear club members, " * 20)

    assert reason_of(path) == "not_ours"
    assert read_label(path) is None


@pytest.mark.parametrize(
    ("offset", "value"),
    [(8, 0), (6, 0x09)],
    ids=["method", "sizes-after"],
)
def test_the_local_header_must_agree(tmp_path: Path, offset: int, value: int) -> None:
    path, _ = make(tmp_path, b"x" * 64)
    raw = bytearray(path.read_bytes())
    raw[offset] = value
    path.write_bytes(raw)

    assert reason_of(path) == "damaged"


@pytest.mark.parametrize(
    ("in_central", "value", "in_local", "reason"),
    [
        (46 + len(INNER) + 4, b"\x01\x00", None, "not_ours"),
        (46 + len(INNER) + 8, b"\x01", None, "not_ours"),
        (46 + len(INNER) + 9, b"\x08\x00", None, "not_ours"),
        (8, b"\x00\x08", None, "not_ours"),
        (8, b"\x09\x08", 6, "not_ours"),
        (42, b"\x01\x00\x00\x00", None, "not_ours"),
        (24, struct.pack("<I", 65), None, "damaged"),
    ],
    ids=[
        "vendor-version-1",
        "strength-1",
        "compressed",
        "not-flagged-locked",
        "sizes-after",
        "local-offset",
        "plain-size",
    ],
)
def test_what_the_reader_checks(
    tmp_path: Path, in_central: int, value: bytes, in_local: int | None, reason: str
) -> None:
    content = b"x" * 64
    path, _ = make(tmp_path, content)
    raw = bytearray(path.read_bytes())
    at = BODY_AT + len(content) + CODE_BYTES + in_central
    assert raw[at : at + len(value)] != value
    raw[at : at + len(value)] = value
    if in_local is not None:
        raw[in_local : in_local + len(value)] = value
    path.write_bytes(raw)

    # Refused at the opening, before a byte of the content is read.
    with pytest.raises(LockedCopyError) as caught, opened(path, Phrase(WORDS)):
        pass
    assert caught.value.reason == reason


def test_a_file_made_by_7zip_is_read() -> None:
    assert read_label(FIXTURE) is None
    assert read_all(FIXTURE) == FIXTURE_CONTENT
    assert reason_of(FIXTURE, OTHER_WORDS) == "words"


def foreign_program() -> list[str] | None:
    """A program that is not ours and opens a locked ZIP: its command, without the file."""
    for name in ("7z", "7zz", "C:/Program Files/7-Zip/7z.exe"):
        if found := shutil.which(name):
            return [found]
    system = Path(os.environ.get("SYSTEMROOT", "C:/Windows")) / "System32" / "tar.exe"
    for name in ("bsdtar", "tar", str(system)):
        if found := shutil.which(name):
            answer = subprocess.run([found, "--version"], capture_output=True, check=False)
            if b"bsdtar" in answer.stdout:
                return [found]
    return None


def extract(program: list[str], path: Path, target: Path) -> None:
    if "tar" in Path(program[0]).stem:
        command = [*program, "-xf", str(path), "--passphrase", WORDS, "-C", str(target)]
    else:
        command = [*program, "x", f"-p{WORDS}", f"-o{target}", "-y", str(path)]
    subprocess.run(command, capture_output=True, check=True, timeout=60)


@pytest.mark.parametrize(
    "limit", [None, 100, len(PLAIN) + 29], ids=["plain", "zip64", "zip64-offset-only"]
)
def test_a_foreign_program_opens_ours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int | None
) -> None:
    program = foreign_program()
    if program is None:
        if os.environ.get("CI"):
            pytest.fail("no 7-Zip and no bsdtar: the format cannot be checked")
        pytest.skip("no 7-Zip and no bsdtar on this computer")
    if limit is not None:
        monkeypatch.setattr(locked, "_ZIP64_LIMIT", limit)
    path, _ = make(tmp_path, PLAIN)
    target = tmp_path / "out"
    target.mkdir()

    extract(program, path, target)

    assert (target / INNER).read_bytes() == PLAIN


def test_zip64_without_writing_four_gigabytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(locked, "_ZIP64_LIMIT", 100)
    content = inner_zip()
    path, digest = make(tmp_path, content)
    raw = path.read_bytes()

    assert digest == hashlib.sha256(raw).hexdigest()
    assert struct.unpack_from("<II", raw, 18) == (0xFFFFFFFF, 0xFFFFFFFF)
    extra = raw[30 + len(INNER) : 30 + len(INNER) + 31]
    assert extra[11:] == struct.pack("<HHQQ", 1, 16, len(content), len(content) + 28)
    assert b"PK\x06\x06" in raw
    assert b"PK\x06\x07" in raw
    with opened(path, Phrase(WORDS)) as view:
        view.prove()
        assert view.read() == content
    path.write_bytes(raw[:-200])
    assert reason_of(path) == "damaged"


def test_the_format_holds_past_one_run_of_the_key_stream(tmp_path: Path, fixed_salt: None) -> None:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    path, digest = make(tmp_path, PLAIN)
    keys = hashlib.pbkdf2_hmac("sha1", WORDS.encode(), SALT, 1000, 66)
    aes = algorithms.AES(keys[:32])
    stream = b"".join(
        Cipher(aes, modes.CTR(number.to_bytes(16, "little"))).encryptor().update(bytes(16))
        for number in range(1, (len(PLAIN) + 15) // 16 + 1)
    )
    expected = bytes(a ^ b for a, b in zip(PLAIN, stream, strict=False))
    written = path.read_bytes()
    body = written[BODY_AT : BODY_AT + len(PLAIN)]

    assert body == expected
    code = written[BODY_AT + len(PLAIN) : BODY_AT + len(PLAIN) + CODE_BYTES]
    assert code == hmac.digest(keys[32:64], expected, "sha1")[:CODE_BYTES]
    assert hashlib.sha256(written).hexdigest() == digest == LONG_GOLDEN_SHA256


@pytest.mark.parametrize("offset", [locked._CHUNK + 5, len(PLAIN) - 1], ids=["second-run", "last"])
def test_damage_far_from_the_start_is_found(tmp_path: Path, offset: int) -> None:
    path, _ = make(tmp_path, PLAIN)
    raw = bytearray(path.read_bytes())
    raw[BODY_AT + offset] ^= 1
    path.write_bytes(raw)

    assert reason_of(path) == "damaged"


@pytest.mark.parametrize("index", range(CODE_BYTES))
def test_every_byte_of_the_code_counts(tmp_path: Path, index: int) -> None:
    content = b"x" * 64
    path, _ = make(tmp_path, content)
    raw = bytearray(path.read_bytes())
    raw[BODY_AT + len(content) + index] ^= 1
    path.write_bytes(raw)

    assert reason_of(path) == "damaged"


class Trickle(io.BytesIO):
    """A stream that gives less than asked, in sizes that match no block."""

    def __init__(self, content: bytes) -> None:
        super().__init__(content)
        self._sizes = itertools.cycle([1, 7, 16, 17, 4096, 100_003])

    def read(self, size: int | None = -1) -> bytes:
        step = next(self._sizes)
        return super().read(step if size is None or size < 0 else min(size, step))


class ShortSink(io.BytesIO):
    def write(self, data: Buffer) -> int:
        return super().write(bytes(data)[:-1])


def lock_into(source: io.BytesIO, size: int, sink: io.BytesIO) -> str:
    return lock(
        source,
        size,
        sink,
        Phrase(WORDS),
        inner_name=INNER,
        written=WRITTEN,
        sheet=SHEET,
        after=lambda done: None,
    )


def test_a_source_that_reads_short_gives_the_same_copy(fixed_salt: None) -> None:
    sink = io.BytesIO()

    digest = lock_into(Trickle(PLAIN), len(PLAIN), sink)

    assert digest == hashlib.sha256(sink.getvalue()).hexdigest() == LONG_GOLDEN_SHA256


def test_a_short_write_is_an_error() -> None:
    with pytest.raises(OSError, match="short write"):
        lock_into(io.BytesIO(b"x" * 64), 64, ShortSink())


def test_the_view_reads_a_stream_that_reads_short(tmp_path: Path) -> None:
    path, _ = make(tmp_path, PLAIN)

    view = locked.LockedView(Trickle(path.read_bytes()), DATA_AT, len(PLAIN), Phrase(WORDS))

    view.prove()
    assert view.read() == PLAIN


def test_a_file_that_became_shorter_is_damaged(tmp_path: Path) -> None:
    path, _ = make(tmp_path, b"x" * 64)
    stream = io.BytesIO(path.read_bytes())
    view = locked.LockedView(stream, DATA_AT, 64, Phrase(WORDS))
    stream.truncate(BODY_AT + 10)

    for attempt in (view.read, view.prove):
        with pytest.raises(LockedCopyError) as caught:
            attempt()
        assert caught.value.reason == "damaged"


@pytest.mark.parametrize("how", ["closed", "left"])
def test_a_closed_view_gives_nothing_more(tmp_path: Path, how: str) -> None:
    path, _ = make(tmp_path, b"0123456789")
    with opened(path, Phrase(WORDS)) as view:
        view.seek(0, os.SEEK_END)
        if how == "closed":
            view.close()
            assert_refuses(view)
    assert_refuses(view)


def assert_refuses(view: locked.LockedView) -> None:
    uses: list[Callable[[], object]] = [
        view.read,
        lambda: view.read(0),
        lambda: view.readinto(bytearray(1)),
        lambda: view.seek(0),
        view.tell,
        view.prove,
    ]
    for use in uses:
        with pytest.raises(ValueError, match="closed"):
            use()


def test_an_unknown_whence_is_refused(tmp_path: Path) -> None:
    path, _ = make(tmp_path, b"0123456789")
    with opened(path, Phrase(WORDS)) as view, pytest.raises(ValueError, match="whence"):
        view.seek(0, 3)


@pytest.mark.parametrize("shift", [-1, 0, 1])
@pytest.mark.parametrize("threshold", ["sizes", "directory"])
def test_zip64_at_its_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, threshold: str, shift: int
) -> None:
    content = b"x" * 64
    locked_size = len(content) + 28
    # Where the directory starts when the sizes need no Zip64 field.
    offset = BODY_AT + len(content) + CODE_BYTES
    limit = (locked_size if threshold == "sizes" else offset) + shift
    monkeypatch.setattr(locked, "_ZIP64_LIMIT", limit)
    masked = locked_size >= limit
    start = offset + (20 if masked else 0)

    path, _ = make(tmp_path, content)
    raw = path.read_bytes()

    sizes = (0xFFFFFFFF, 0xFFFFFFFF) if masked else (locked_size, len(content))
    assert struct.unpack_from("<II", raw, 18) == sizes
    assert struct.unpack_from("<H", raw, 28) == (31 if masked else 11,)
    assert raw[start : start + 4] == b"PK\x01\x02"
    assert (b"PK\x06\x06" in raw) == (start >= limit)
    end_at = raw.rfind(b"PK\x05\x06")
    stated = 0xFFFFFFFF if start >= limit else start
    assert struct.unpack_from("<I", raw, end_at + 16) == (stated,)
    assert read_all(path) == content
    with zipfile.ZipFile(path) as outer:
        assert outer.infolist()[0].file_size == len(content)


@pytest.fixture(scope="module")
def big_copy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make(tmp_path_factory.mktemp("seek"), PLAIN)[0]


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    steps=st.lists(
        st.tuples(
            st.integers(0, len(PLAIN) + 50),
            st.one_of(st.integers(0, 80), st.integers(0, locked._CHUNK + 100), st.just(-1)),
        ),
        max_size=6,
    )
)
def test_reading_anywhere_gives_the_plain_bytes(
    big_copy: Path, steps: list[tuple[int, int]]
) -> None:
    with opened(big_copy, Phrase(WORDS)) as view:
        for position, size in steps:
            assert view.seek(position) == position
            expected = PLAIN[position:] if size < 0 else PLAIN[position : position + size]
            assert view.read(size) == expected
            assert view.tell() == position + len(expected)


def test_the_view_behaves_like_a_file(tmp_path: Path) -> None:
    path, _ = make(tmp_path, b"0123456789")
    with opened(path, Phrase(WORDS)) as view:
        assert view.readable()
        assert view.seekable()
        assert not view.writable()
        assert view.seek(-4, os.SEEK_END) == 6
        buffer = bytearray(3)
        assert view.readinto(buffer) == 3
        assert bytes(buffer) == b"678"
        assert view.seek(-1, os.SEEK_CUR) == 8
        assert view.read() == b"89"
        with pytest.raises(OSError, match="negative"):
            view.seek(-1)
    assert view.closed


def test_the_view_keeps_the_file_it_opened(tmp_path: Path) -> None:
    content = inner_zip()
    path, _ = make(tmp_path, content)
    other, _ = make(tmp_path, b"something else", name="other.zip")
    with opened(path, Phrase(WORDS)) as view:
        view.prove()
        try:
            os.replace(other, path)
        except PermissionError:
            pytest.skip("this system does not replace an open file")
        assert view.read() == content


@pytest.mark.parametrize(
    "name",
    [
        "Datacron-copie-verrouillee-2026-12-25-15h06-feuille-4827.zip",
        "Datacron-locked-copy-2026-12-25-15h06-sheet-4827.zip",
        "DATACRON-COPIE-VERROUILLEE-2026-12-25-15H06-FEUILLE-4827.ZIP",
        "Datacron-copie-verrouillee-2026-12-25-15h06-feuille-4827 (2).zip",
        "Datacron-locked-copy-2026-12-25-15h06-sheet-4827(13).zip",
    ],
)
def test_names_of_locked_copies(name: str) -> None:
    assert is_locked_name(name) == SHEET
    stale = f".{name}.{'a' * 32}.partial"
    assert archive._partial_name(locked.LOCKED_NAMES).fullmatch(stale)


@pytest.mark.parametrize(
    "name",
    [
        "Datacron-copie-verrouillee-2026-12-25-15h06-feuille-482.zip",
        "Datacron-copie-verrouillee-2026-12-25-15h06-sheet-4827.zip",
        "Datacron-backup-2026-12-25.zip",
        "Datacron-locked-copy-2026-12-25-15h06-sheet-4827.zip.partial",
        "my Datacron-locked-copy-2026-12-25-15h06-sheet-4827.zip",
    ],
)
def test_other_names(name: str) -> None:
    assert is_locked_name(name) is None


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_the_names_the_program_gives_are_recognised(locale: str) -> None:
    name = t("backup.locked.file_name", locale=locale, date="2026-12-25-15h06", sheet=SHEET)

    assert is_locked_name(name) == SHEET


def test_the_words_show_nowhere(tmp_path: Path, fixed_salt: None) -> None:
    path, _ = make(tmp_path, inner_zip())
    phrase = Phrase(WORDS)

    shown = [repr(phrase), str(phrase), f"{phrase}", f"{phrase:>40}", repr([phrase])]
    for wrong in (OTHER_WORDS, "amande barque cerise dalle ferme galet hibou élan"):
        with pytest.raises(LockedCopyError) as caught, opened(path, Phrase(wrong)):
            pass
        assert caught.value.reason == "words"
        assert caught.value.__cause__ is None
        assert caught.value.__context__ is None
        shown.append(repr(caught.value))
        # The frames of this file hold the words in their source: keep the last line only.
        shown.extend(traceback.format_exception_only(caught.value))
        shown.extend(
            repr(frame.locals)
            for frame in traceback.StackSummary.extract(
                traceback.walk_tb(caught.value.__traceback__), capture_locals=True
            )
            if frame.filename == locked.__file__
        )
    with opened(path, phrase) as view:
        shown.append(repr(view))
        shown.append(repr(vars(view)))

    for text in shown:
        assert not any(word in text for word in [*WORDS.split(), "lampe", "élan"])


@pytest.mark.parametrize("duplicate", [pickle.dumps, copy.copy, copy.deepcopy])
def test_a_phrase_cannot_be_duplicated(duplicate: Callable[[object], object]) -> None:
    with pytest.raises(TypeError) as caught:
        duplicate(Phrase(WORDS))
    assert "amande" not in str(caught.value)
