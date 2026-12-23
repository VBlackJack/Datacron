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
in a traceback. Only the writes to standard output and standard error are watched, so the
same error from anywhere else keeps its traceback.
"""

from __future__ import annotations

import errno
import os
import stat
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Final, TextIO, cast

from datacron import cli_support

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

__all__ = ["ending_quietly"]

# The exit code click already gives a broken pipe.
_EXIT_READER_GONE: Final[int] = 1
_CLOSED_PIPE_ERRNOS: Final[frozenset[int]] = frozenset({errno.EPIPE, errno.EINVAL})


class _ReaderGone(BaseException):
    """Standard output lost its reader.

    Not an ``Exception``: no handler of a command may report it as a failure of its own.
    """


def _broken_pipe() -> BaseException:
    # For standard error, which the logger writes to: it survives an ``OSError``.
    return BrokenPipeError(errno.EPIPE, os.strerror(errno.EPIPE))


class _Watched:
    """A standard stream on a pipe, whose refused writes say that the reader is gone."""

    def __init__(self, stream: Any, gone: Callable[[], BaseException]) -> None:
        self._stream = stream
        self._gone = gone

    def _call(self, method: Callable[..., Any], *arguments: object) -> Any:
        try:
            return method(*arguments)
        except OSError as exc:
            if exc.errno not in _CLOSED_PIPE_ERRNOS:
                raise
            raise self._gone() from exc

    def write(self, data: object) -> Any:
        return self._call(self._stream.write, data)

    def writelines(self, lines: Iterable[object]) -> None:
        self._call(self._stream.writelines, lines)

    def flush(self) -> None:
        self._call(self._stream.flush)

    @property
    def buffer(self) -> _Watched:
        return _Watched(self._stream.buffer, self._gone)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def _is_pipe(stream: Any) -> bool:
    try:
        return stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode)
    except (AttributeError, OSError, ValueError):  # no stream, or one held in memory
        return False


def _delivered(stream: _Watched) -> bool:
    """Flush what is left; without a reader, drop it so that the exit cannot fail on it."""
    try:
        stream.flush()
    except (_ReaderGone, BrokenPipeError):
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, stream.fileno())
        os.close(devnull)
        return False
    return True


@contextmanager
def ending_quietly() -> Iterator[None]:
    """Run a command so that a reader leaving early ends it without a traceback."""
    saved = sys.stdout, sys.stderr
    # Before wrapping: it can only reach the real streams.
    cli_support.tolerate_unwritable_output()
    watched: list[_Watched] = []
    if _is_pipe(sys.stdout):
        watched.append(_Watched(sys.stdout, _ReaderGone))
        sys.stdout = cast("TextIO", watched[-1])
    if _is_pipe(sys.stderr):
        watched.append(_Watched(sys.stderr, _broken_pipe))
        sys.stderr = cast("TextIO", watched[-1])

    def delivered() -> bool:
        results = [_delivered(stream) for stream in watched]  # every stream, always
        return all(results)

    try:
        try:
            yield
        except SystemExit as exc:
            # A command that already failed keeps its own exit code.
            if not delivered() and exc.code in (None, 0):
                raise SystemExit(_EXIT_READER_GONE) from None
            raise
        except _ReaderGone:
            delivered()
            raise SystemExit(_EXIT_READER_GONE) from None
        if not delivered():
            raise SystemExit(_EXIT_READER_GONE)
    finally:
        sys.stdout, sys.stderr = saved
