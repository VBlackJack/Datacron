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
"""End quietly when the program reading the output stops early, as ``head`` does.

Windows reports a write to such a pipe as ``OSError`` 22, which nothing expects: it ended
in a traceback. The refused write is not raised: the rest of the output is dropped and the
command goes to its end, so that one that saves or backs up never stops halfway for want of
a reader. It then exits 1. A question asked afterwards could not be seen, so nothing is read
from the input: the command stops there as on a closed input.

Only the writes to standard output and standard error are watched, so the same error from
anywhere else keeps its traceback.
"""

from __future__ import annotations

import errno
import io
import os
import stat
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Final, TextIO, cast

from datacron import cli_support

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

__all__ = ["ending_quietly"]

# The exit code click already gives a broken pipe.
_EXIT_READER_GONE: Final[int] = 1
_CLOSED_PIPE_ERRNOS: Final[frozenset[int]] = frozenset({errno.EPIPE, errno.EINVAL})


class _Watched:
    """A standard stream on a pipe, which goes to the null device once its reader is gone."""

    def __init__(self, stream: Any, lost: list[int]) -> None:
        self._stream = stream
        self._lost = lost  # the descriptors without a reader, shared by every stream

    def _drop(self, error: OSError) -> None:
        if error.errno not in _CLOSED_PIPE_ERRNOS:
            raise error
        descriptor = self._stream.fileno()
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, descriptor)
        os.close(devnull)
        self._lost.append(descriptor)
        sys.stdin = io.StringIO()  # an answer to a question nobody saw is not taken

    def write(self, data: Any) -> Any:
        try:
            return self._stream.write(data)
        except OSError as exc:
            self._drop(exc)
            return len(data)

    def writelines(self, lines: Iterable[object]) -> None:
        try:
            self._stream.writelines(lines)
        except OSError as exc:
            self._drop(exc)

    def flush(self) -> None:
        try:
            self._stream.flush()
        except OSError as exc:
            self._drop(exc)

    @property
    def buffer(self) -> _Watched:
        return _Watched(self._stream.buffer, self._lost)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def _is_pipe(stream: Any) -> bool:
    try:
        return stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode)
    except (AttributeError, OSError, ValueError):  # no stream, or one held in memory
        return False


@contextmanager
def ending_quietly() -> Iterator[None]:
    """Run a command so that a reader leaving early neither stops it nor shows a traceback."""
    saved = sys.stdin, sys.stdout, sys.stderr
    # Before wrapping: it can only reach the real streams.
    cli_support.tolerate_unwritable_output()
    lost: list[int] = []
    watched: list[_Watched] = []
    if _is_pipe(sys.stdout):
        watched.append(_Watched(sys.stdout, lost))
        sys.stdout = cast("TextIO", watched[-1])
    if _is_pipe(sys.stderr):
        watched.append(_Watched(sys.stderr, lost))
        sys.stderr = cast("TextIO", watched[-1])

    def delivered() -> bool:
        for stream in watched:
            stream.flush()  # what is left goes now, so that the exit cannot fail on it
        return not lost

    try:
        try:
            yield
        except SystemExit as exc:
            # A command that already failed keeps its own exit code.
            if not delivered() and exc.code in (None, 0):
                raise SystemExit(_EXIT_READER_GONE) from None
            raise
        if not delivered():
            raise SystemExit(_EXIT_READER_GONE)
    finally:
        sys.stdin, sys.stdout, sys.stderr = saved
