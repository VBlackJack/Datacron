#!/usr/bin/env python3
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
"""Regenerate packaging/windows/ripgrep-notices.txt for the pinned ripgrep.

The notices ship next to rg.exe in the Windows installer. They are generated,
never hand-written, from three sources at the tag named by
packaging/windows/ripgrep.lock:

* ``cargo about generate`` over the ripgrep dependency tree (Windows MSVC target,
  ``pcre2`` feature, as in the upstream release binary);
* ripgrep's own COPYING, LICENSE-MIT and UNLICENSE files;
* the PCRE2 and sljit licence comments found in the vendored ``pcre2-sys`` sources
  (the upstream Windows binary links PCRE2 statically; ``rg --version`` shows
  ``+pcre2``).

Requirements: ``git``, ``cargo`` and ``cargo-about`` on PATH (or ``--cargo-about``).
Install the tool outside the repository, for example::

    cargo install cargo-about --locked --features cli --root <tools-dir>

Usage::

    python scripts/generate_ripgrep_notices.py [--cargo-about PATH] [--source-dir DIR]

Without ``--source-dir`` the tag is shallow-cloned into a temporary directory.
Set ``CARGO_HOME`` to a scratch directory to keep the crate downloads out of the
user-wide cargo cache.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Final

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_WINDOWS_DIR: Final[Path] = _REPO_ROOT / "packaging" / "windows"
_LOCK: Final[Path] = _WINDOWS_DIR / "ripgrep.lock"
_ABOUT_DIR: Final[Path] = _WINDOWS_DIR / "ripgrep-about"
_DEFAULT_OUTPUT: Final[Path] = _WINDOWS_DIR / "ripgrep-notices.txt"
_RIPGREP_REPOSITORY: Final[str] = "https://github.com/BurntSushi/ripgrep"
_OWN_LICENCE_FILES: Final[tuple[str, ...]] = ("COPYING", "LICENSE-MIT", "UNLICENSE")
_RIPGREP_FEATURES: Final[str] = "pcre2"
_RULE: Final[str] = "=" * 80
_LICENCE_MARKER: Final[str] = "Redistribution and use in source and binary forms"
_PCRE2_HEADER_SOURCE: Final[str] = "upstream/src/pcre2_compile.c"
_SLJIT_HEADER_SOURCE: Final[str] = "upstream/deps/sljit/sljit_src/sljitLir.c"


class NoticesError(RuntimeError):
    """Raised when the notices cannot be generated faithfully."""


def _read_lock() -> dict[str, str]:
    entries: dict[str, str] = {}
    for raw_line in _LOCK.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            entries[key.strip()] = value.strip()
    if not entries.get("version"):
        raise NoticesError(f"{_LOCK} has no version entry.")
    return entries


def _run(command: Sequence[str], *, cwd: Path | None = None) -> str:
    try:
        completed = subprocess.run(  # noqa: S603
            list(command),
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except OSError as exc:
        raise NoticesError(f"Could not run '{command[0]}': {exc}") from exc
    if completed.returncode != 0:
        raise NoticesError(
            f"'{' '.join(command)}' failed with exit code {completed.returncode}: "
            f"{completed.stderr.strip()}"
        )
    return completed.stdout


def _clone(version: str, destination: Path) -> None:
    _run(
        [
            "git",
            "clone",
            "--quiet",
            "--depth",
            "1",
            "--branch",
            version,
            _RIPGREP_REPOSITORY,
            str(destination),
        ]
    )


def _licence_comment(path: Path) -> str:
    """Return the first C block comment of ``path`` that holds licence conditions.

    The comment is copied verbatim, delimiters included. PCRE2 opens its files with a
    decorative banner comment; the licence is the next block comment, so the first
    comment is not always the right one.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    for match in re.finditer(r"/\*.*?\*/", text, re.DOTALL):
        if _LICENCE_MARKER in match.group(0):
            return match.group(0)
    raise NoticesError(f"No licence comment with '{_LICENCE_MARKER}' in {path}.")


def _pcre2_sys_directory(source: Path, cargo: str) -> Path:
    metadata = json.loads(
        _run(
            [
                cargo,
                "metadata",
                "--locked",
                "--format-version",
                "1",
                "--features",
                _RIPGREP_FEATURES,
                "--filter-platform",
                "x86_64-pc-windows-msvc",
                "--manifest-path",
                str(source / "Cargo.toml"),
            ]
        )
    )
    for package in metadata["packages"]:
        if package["name"] == "pcre2-sys":
            return Path(package["manifest_path"]).parent
    raise NoticesError("pcre2-sys is not in the ripgrep dependency tree.")


def _section(title: str, body: str) -> str:
    return f"{_RULE}\n{title}\n{_RULE}\n\n{body.strip()}\n\n"


def generate(cargo_about: str, source: Path, version: str) -> str:
    """Return the full notices text for the ripgrep checkout in ``source``."""
    crates = _run(
        [
            cargo_about,
            "about",
            "generate",
            "--manifest-path",
            str(source / "Cargo.toml"),
            "--features",
            _RIPGREP_FEATURES,
            "--config",
            str(_ABOUT_DIR / "about.toml"),
            str(_ABOUT_DIR / "about.hbs"),
        ],
        cwd=source,
    )
    pcre2_sys = _pcre2_sys_directory(source, "cargo")
    header = (
        f"Third-party notices for ripgrep {version} (rg.exe)\n"
        f"Source: {_RIPGREP_REPOSITORY}/tree/{version}\n"
        "Generated by scripts/generate_ripgrep_notices.py from the sources of the\n"
        "pinned tag. Do not edit by hand: regenerate it when ripgrep.lock changes.\n\n"
    )
    parts = [header]
    for name in _OWN_LICENCE_FILES:
        parts.append(_section(f"ripgrep: {name}", (source / name).read_text(encoding="utf-8")))
    parts.append(
        _section(
            "PCRE2 (statically linked, 10.x, from the vendored pcre2-sys sources)",
            _licence_comment(pcre2_sys / _PCRE2_HEADER_SOURCE),
        )
    )
    parts.append(
        _section(
            "sljit (JIT compiler vendored with PCRE2)",
            _licence_comment(pcre2_sys / _SLJIT_HEADER_SOURCE),
        )
    )
    parts.append(_section("Rust crates linked into rg.exe", crates))
    return "".join(parts)


def main(argv: Sequence[str] | None = None) -> int:
    """Generate the notices file and return a process exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cargo-about", default="cargo-about", help="cargo-about executable.")
    parser.add_argument("--source-dir", type=Path, help="Existing checkout of the pinned tag.")
    parser.add_argument("--output", type=Path, default=_DEFAULT_OUTPUT, help="File to write.")
    arguments = parser.parse_args(argv)

    version = _read_lock()["version"]
    scratch: Path | None = None
    try:
        source = arguments.source_dir
        if source is None:
            scratch = Path(tempfile.mkdtemp(prefix="ripgrep-notices-"))
            source = scratch / "ripgrep"
            _clone(version, source)
        text = generate(arguments.cargo_about, source.resolve(), version)
        arguments.output.write_text(text, encoding="utf-8", newline="\n")
        print(f"[notices] Wrote {arguments.output} for ripgrep {version}")
        return 0
    except NoticesError as exc:
        print(f"[notices] ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
