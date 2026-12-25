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
"""Generate and verify deterministic third-party license notices.

The notices file carries, for every runtime dependency of ``datacron`` locked in
``uv.lock`` (including those reached through a requested extra) and for the locked
build packages that PyInstaller partly freezes, the full license text read from the
installed distribution, plus the license texts of the native libraries that
PyInstaller bundles with CPython.

Modes:

* ``--refresh`` (default): rewrite the notices file. It needs the locked packages
  installed at their locked versions (``uv sync --frozen --extra build``), so it is
  meant to run on Windows, the superset platform (pywin32 and colorama are
  Windows-only).
* ``--check``: needs no installed package and works on every OS. It verifies that
  the committed file lists exactly the locked runtime closure plus those frozen
  build packages (names and versions) and the native-library section, with the
  committed override texts.
"""

from __future__ import annotations

import argparse
import importlib.metadata as importlib_metadata
import re
import sys
import tomllib
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Final

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_DEFAULT_LOCK: Final[Path] = _REPO_ROOT / "uv.lock"
_DEFAULT_OUTPUT: Final[Path] = _REPO_ROOT / "packaging" / "THIRD-PARTY-NOTICES.txt"
_DEFAULT_OVERRIDES: Final[Path] = _REPO_ROOT / "packaging" / "license-overrides"
_NATIVE_SUBDIR: Final[str] = "native"
_MAX_LICENSE_FIELD_CHARS: Final[int] = 120
_UNKNOWN_LICENSE_LABEL: Final[str] = "See package distribution metadata"
_RULE: Final[str] = "-" * 78
_PACKAGE_MARKER_RE: Final[re.Pattern[str]] = re.compile(
    r"^=== PACKAGE: (\S+) VERSION: (\S+) ===$", re.MULTILINE
)
_NATIVE_MARKER_RE: Final[re.Pattern[str]] = re.compile(r"^=== NATIVE: (\S+) ===$", re.MULTILINE)
_WHITESPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")
_LICENSE_NAME_RE: Final[re.Pattern[str]] = re.compile(
    r"^(LICEN[SC]E|COPYING|NOTICE)([-._].*)?$", re.IGNORECASE
)
_EMSCRIPTEN_ONLY_MARKER: Final[str] = "sys_platform == 'emscripten'"
# Build-environment packages that PyInstaller partly freezes although no runtime
# dependency requires them (measured in the 2026.1225.00 program). Optional imports
# lead to them: python-ulid tries importlib_metadata and pydantic-settings tries tomli,
# which PyInstaller takes from the copies vendored in setuptools, setuptools imports
# packaging, and anyio imports _pytest.outcomes. Added by name only; one absent from the
# lock cannot be frozen, because the build environment is synced from it, and is left out.
_FROZEN_BUILD_PACKAGES: Final[tuple[str, ...]] = ("packaging", "pytest", "setuptools")
_TYPOGRAPHIC_TO_ASCII: Final[dict[int, str]] = {
    0x2013: "-",
    0x2014: "-",
    0x2010: "-",
    0x2011: "-",
    0x2212: "-",
    0x2018: "'",
    0x2019: "'",
    0x201C: '"',
    0x201D: '"',
    0x00AB: '"',
    0x00BB: '"',
    0x2026: "...",
    0x00A0: " ",
    0x2009: " ",
    0x200B: "",
    0xFEFF: "",
    0x00A9: "(C)",
    0x0141: "L",
    0x0142: "l",
    0x00D8: "O",
    0x00F8: "o",
}
# Native libraries PyInstaller bundles next to CPython in the frozen binaries.
# The key is the override file stem under packaging/license-overrides/native/.
_NATIVE_LIBRARIES: Final[tuple[tuple[str, str, str], ...]] = (
    ("cpython", "CPython runtime (PSF license, includes bzip2 and Tcl/Tk terms)", "PSF-2.0"),
    ("libffi", "libffi", "MIT"),
    ("openssl", "OpenSSL", "Apache-2.0"),
    ("sqlite", "SQLite", "Public Domain"),
    ("xz", "XZ Utils / liblzma", "Public Domain / 0BSD"),
    ("zlib", "zlib", "Zlib"),
)


class NoticesError(RuntimeError):
    """Raised when notices cannot be generated or verified."""


def _normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _is_emscripten_only(marker: object) -> bool:
    """Return True when a marker is false on every shipping platform (Emscripten only).

    Conservative: only a marker made of ``and`` terms, one of which is exactly the
    Emscripten platform test, is skipped. Any ``or`` or parenthesis keeps the edge.
    """
    if not isinstance(marker, str):
        return False
    if "(" in marker or re.search(r"\bor\b", marker):
        return False
    terms = [term.strip() for term in re.split(r"\band\b", marker)]
    return _EMSCRIPTEN_ONLY_MARKER in terms


def _dependency_nodes(deps: object) -> list[tuple[str, str | None]]:
    """Return the ``(package, extra)`` nodes that a list of dependency entries reaches.

    Each entry yields the base node ``(name, None)`` plus one node per requested extra.
    """
    if not isinstance(deps, list):
        return []
    nodes: list[tuple[str, str | None]] = []
    for dep in deps:
        if not isinstance(dep, dict) or _is_emscripten_only(dep.get("marker")):
            continue
        name = dep.get("name")
        if not isinstance(name, str):
            continue
        normalized = _normalize_name(name)
        nodes.append((normalized, None))
        extras = dep.get("extra", [])
        if isinstance(extras, list):
            nodes.extend(
                (normalized, _normalize_name(extra)) for extra in extras if isinstance(extra, str)
            )
    return nodes


def _node_dependencies(entry: dict[str, object], extra: str | None) -> list[tuple[str, str | None]]:
    """Return the nodes required by a package itself, or by one of its extras."""
    if extra is None:
        return _dependency_nodes(entry.get("dependencies", []))
    optional = entry.get("optional-dependencies", {})
    if not isinstance(optional, dict):
        return []
    return [
        node
        for name, deps in optional.items()
        if _normalize_name(name) == extra
        for node in _dependency_nodes(deps)
    ]


def _locked_packages(lock_path: Path) -> dict[str, dict[str, object]]:
    """Return the ``uv.lock`` package entries keyed by normalized name."""
    data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    raw_packages = data.get("package", [])
    return {
        _normalize_name(entry["name"]): entry
        for entry in raw_packages
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }


def _closure_keys(by_name: dict[str, dict[str, object]], lock_path: Path) -> set[str]:
    """Return the normalized names of the runtime dependencies of ``datacron``."""
    root = by_name.get("datacron")
    if root is None:
        raise RuntimeError(f"Package 'datacron' not found in {lock_path}")

    visited: set[tuple[str, str | None]] = set()
    queue = _node_dependencies(root, None)
    while queue:
        node = queue.pop()
        name, extra = node
        if node in visited or name == "datacron":
            continue
        entry = by_name.get(name)
        if entry is None:
            continue
        visited.add(node)
        queue.extend(_node_dependencies(entry, extra))
    return {name for name, _extra in visited}


def _name_version_pairs(
    by_name: dict[str, dict[str, object]], keys: set[str]
) -> list[tuple[str, str]]:
    return [
        (str(by_name[key].get("name", key)), str(by_name[key].get("version", "unknown")))
        for key in sorted(keys)
    ]


def _runtime_dependency_closure(lock_path: Path) -> list[tuple[str, str]]:
    """Return sorted ``(name, version)`` pairs for runtime dependencies of ``datacron``."""
    by_name = _locked_packages(lock_path)
    return _name_version_pairs(by_name, _closure_keys(by_name, lock_path))


def _shipped_packages(lock_path: Path) -> list[tuple[str, str]]:
    """Return sorted ``(name, version)`` pairs for every package the notices must list.

    This is the runtime closure plus the locked ``_FROZEN_BUILD_PACKAGES``.
    """
    by_name = _locked_packages(lock_path)
    frozen = {name for name in _FROZEN_BUILD_PACKAGES if name in by_name}
    return _name_version_pairs(by_name, _closure_keys(by_name, lock_path) | frozen)


def _license_label(dist: importlib_metadata.Distribution) -> str:
    """Resolve a concise single-line license label from installed package metadata."""
    meta = dist.metadata
    expr_values = meta.get_all("License-Expression", [])
    expr = expr_values[0] if expr_values else None
    if expr and expr.strip():
        return _WHITESPACE_RE.sub(" ", expr.strip())
    classifiers = [
        line.split("License ::")[-1].strip()
        for line in meta.get_all("Classifier", [])
        if "License ::" in line
    ]
    if classifiers:
        return "; ".join(dict.fromkeys(classifiers))
    license_values = meta.get_all("License", [])
    raw_license = license_values[0] if license_values else None
    if raw_license and raw_license.strip():
        cleaned = _WHITESPACE_RE.sub(" ", raw_license.strip().splitlines()[0].strip())
        if cleaned and len(cleaned) <= _MAX_LICENSE_FIELD_CHARS:
            return cleaned
    return _UNKNOWN_LICENSE_LABEL


def _normalize_text(raw: bytes) -> str:
    """Decode a license file and reduce it to deterministic ASCII-safe LF text."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    text = text.translate(_TYPOGRAPHIC_TO_ASCII)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip("\n")


def _installed_license_files(dist: importlib_metadata.Distribution) -> list[tuple[str, str]]:
    """Return sorted ``(relative path, text)`` license files shipped by a distribution."""
    declared = {
        entry.strip().replace("\\", "/") for entry in dist.metadata.get_all("License-File", [])
    }
    found: dict[str, str] = {}
    for package_path in dist.files or []:
        parts = package_path.parts
        in_dist_info = bool(parts) and parts[0].endswith(".dist-info")
        posix = package_path.as_posix()
        relative = posix
        if in_dist_info:
            relative = "/".join(parts[1:])
            if relative.startswith("licenses/"):
                relative = relative[len("licenses/") :]
        is_declared = in_dist_info and relative in declared
        is_named = (
            _LICENSE_NAME_RE.match(package_path.name) is not None and package_path.suffix != ".py"
        )
        if not (is_declared or is_named):
            continue
        located = Path(str(dist.locate_file(package_path)))
        if not located.is_file():
            continue
        found[posix] = _normalize_text(located.read_bytes())
    return sorted(found.items())


def _override_text(overrides_dir: Path, relative: str) -> str | None:
    path = overrides_dir / relative
    if not path.is_file():
        return None
    return _normalize_text(path.read_bytes())


def _render_package(name: str, version: str, overrides_dir: Path) -> str:
    try:
        dist = importlib_metadata.distribution(name)
    except importlib_metadata.PackageNotFoundError as exc:
        raise NoticesError(
            f"Locked package {name} {version} is not installed; run --refresh in an "
            "environment synced on Windows with: uv sync --frozen --extra build"
        ) from exc
    if dist.version != version:
        raise NoticesError(
            f"Installed {name} is {dist.version} but uv.lock pins {version}; "
            "sync the environment from uv.lock before refreshing."
        )
    texts: dict[str, list[str]] = {}
    for source, text in _installed_license_files(dist):
        if text:
            texts.setdefault(text, []).append(source)
    if not texts:
        override = _override_text(overrides_dir, f"{_normalize_name(name)}.txt")
        if override is None:
            raise NoticesError(
                f"Package {name} {version} ships no license file and no override exists at "
                f"{overrides_dir / (_normalize_name(name) + '.txt')}."
            )
        texts[override] = ["override"]
    lines = [
        f"=== PACKAGE: {_normalize_name(name)} VERSION: {version} ===",
        f"License: {_license_label(dist)}",
        "",
    ]
    for text, sources in texts.items():
        lines.append(f"[{', '.join(sources)}]")
        lines.append(_RULE)
        lines.append(text)
        lines.append(_RULE)
        lines.append("")
    return "\n".join(lines)


def _render_native_section(overrides_dir: Path) -> str:
    lines = [
        "CPython runtime and native libraries",
        "====================================",
        "",
        "PyInstaller binaries include these native libraries through the CPython runtime.",
        "",
    ]
    for key, title, expression in _NATIVE_LIBRARIES:
        text = _override_text(overrides_dir, f"{_NATIVE_SUBDIR}/{key}.txt")
        if text is None:
            raise NoticesError(
                f"Missing native license text: {overrides_dir / _NATIVE_SUBDIR / (key + '.txt')}"
            )
        lines.extend(
            [f"=== NATIVE: {key} ===", f"{title} - {expression}", "", _RULE, text, _RULE, ""]
        )
    return "\n".join(lines)


def _render_header() -> str:
    return "\n".join(
        [
            "Datacron - Third-Party Notices",
            "==============================",
            "",
            "Datacron is licensed under the Apache License, Version 2.0 (see LICENSE).",
            "Standalone binaries and installers bundle the CPython runtime (PSF-2.0), the",
            "native libraries listed in the last section, and the following third-party",
            "Python packages resolved from uv.lock. Each package entry reproduces the license",
            "text and copyright notice shipped with the package.",
            "",
            "Python packages",
            "===============",
            "",
        ]
    )


def render_notices(lock_path: Path, overrides_dir: Path) -> str:
    """Render the notices document from the installed distributions and overrides."""
    parts = [_render_header()]
    parts.extend(
        _render_package(name, version, overrides_dir)
        for name, version in _shipped_packages(lock_path)
    )
    parts.append(_render_native_section(overrides_dir))
    return "\n".join(parts).rstrip("\n") + "\n"


def check_notices(lock_path: Path, notices_path: Path, overrides_dir: Path) -> list[str]:
    """Return a list of human-readable problems; empty means the file is consistent."""
    if not notices_path.is_file():
        return [f"Missing notices file: {notices_path}"]
    text = notices_path.read_text(encoding="utf-8")
    expected = {_normalize_name(name): version for name, version in _shipped_packages(lock_path)}
    committed = {_normalize_name(n): v for n, v in _PACKAGE_MARKER_RE.findall(text)}
    problems: list[str] = []
    for name in sorted(expected.keys() - committed.keys()):
        problems.append(f"- missing package: {name} {expected[name]}")
    for name in sorted(committed.keys() - expected.keys()):
        problems.append(f"+ unexpected package: {name} {committed[name]}")
    for name in sorted(expected.keys() & committed.keys()):
        if expected[name] != committed[name]:
            problems.append(
                f"~ {name}: notices have {committed[name]}, uv.lock has {expected[name]}"
            )
    wanted_native = [key for key, _title, _expr in _NATIVE_LIBRARIES]
    if _NATIVE_MARKER_RE.findall(text) != wanted_native:
        problems.append(f"native library sections differ from the expected list {wanted_native}")
    else:
        try:
            native_block = _render_native_section(overrides_dir)
        except NoticesError as exc:
            problems.append(str(exc))
        else:
            if native_block.strip("\n") not in text:
                problems.append("native library section differs from the committed override texts")
    if problems:
        problems.insert(0, f"Out-of-date notices file: {notices_path}")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate packaging/THIRD-PARTY-NOTICES.txt.")
    parser.add_argument("--lock", type=Path, default=_DEFAULT_LOCK, help="Path to uv.lock")
    parser.add_argument("--output", type=Path, default=_DEFAULT_OUTPUT, help="Notices file path")
    parser.add_argument(
        "--overrides",
        type=Path,
        default=_DEFAULT_OVERRIDES,
        help="Directory holding committed license override texts",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="Verify the committed file against uv.lock without installed packages.",
    )
    mode.add_argument(
        "--refresh",
        action="store_true",
        help="Rewrite the notices file from installed distributions (default).",
    )
    args = parser.parse_args(argv)
    try:
        if args.check:
            problems = check_notices(args.lock, args.output, args.overrides)
            if problems:
                sys.stderr.write("\n".join(problems) + "\n")
                return 1
            return 0
        rendered = render_notices(args.lock, args.overrides)
    except NoticesError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
