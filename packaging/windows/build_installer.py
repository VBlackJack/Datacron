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
"""Build the Windows installer only after validating its executable payload."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Final

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_DEFAULT_PAYLOAD: Final[Path] = _REPO_ROOT / "dist" / "datacron" / "datacron.exe"
_INSTALLER_SCRIPT: Final[Path] = Path(__file__).with_name("datacron-installer.iss")
_INSTALLER_OUTPUT: Final[Path] = _REPO_ROOT / "dist-installer" / "Datacron-Setup.exe"
_VERSION_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\d{4}\.\d{4}\.\d{2}$")
_PAYLOAD_VERSION_TIMEOUT_SECONDS: Final[int] = 30
# The folder PyInstaller puts beside the executable, named after the version so
# that an update never writes into a folder a running program uses.
_RUNTIME_PREFIX: Final[str] = "_internal-"
_RIPGREP_LOCK: Final[Path] = Path(__file__).with_name("ripgrep.lock")
_RIPGREP_NOTICES: Final[Path] = Path(__file__).with_name("ripgrep-notices.txt")
_RIPGREP_VERSION_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\d+\.\d+\.\d+$")
_RIPGREP_DOWNLOAD_TIMEOUT_SECONDS: Final[int] = 60
_RIPGREP_DOWNLOAD_MAX_BYTES: Final[int] = 64 * 1024 * 1024
_RIPGREP_READ_CHUNK_BYTES: Final[int] = 1024 * 1024
_RIPGREP_EXE_NAME: Final[str] = "rg.exe"
_RIPGREP_REQUIRED_URL_PREFIX: Final[str] = "https://"
_RESERVED_ISCC_DEFINES: Final[tuple[str, ...]] = (
    "/dappversion",
    "/dpayloadpath",
    "/dpayloadversionverified",
    "/dripgreppath",
    "/dripgrepversionverified",
    "/dripgrepnoticespath",
    "/druntimepath",
    "/druntimefilecount",
    "/drehearserejection",
)


class InstallerBuildError(RuntimeError):
    """Raised when the installer cannot be built without violating its contract."""


def _default_iscc_path() -> Path:
    """Return the Inno Setup 6 compiler path, by convention then by PATH.

    ``PROGRAMFILES(X86)`` is set on every 64-bit Windows, so returning the
    conventional path whenever that variable exists made the PATH lookup below
    unreachable there: an installation anywhere else failed with a path the user
    never chose, while ``ISCC.exe`` sat on their PATH. The convention is tried
    first and only kept when the file is actually there.
    """
    program_files_x86 = os.environ.get("PROGRAMFILES(X86)")
    if program_files_x86:
        candidate = Path(program_files_x86) / "Inno Setup 6" / "ISCC.exe"
        if candidate.is_file():
            return candidate
    discovered = shutil.which("ISCC.exe") or shutil.which("iscc")
    return Path(discovered) if discovered else Path("ISCC.exe")


def _validate_app_version(app_version: str) -> None:
    if not _VERSION_PATTERN.fullmatch(app_version):
        raise InstallerBuildError(
            f"AppVersion '{app_version}' is not a Datacron CalVer (YYYY.MMDD.XX)."
        )


def runtime_folder(executable: Path, app_version: str) -> Path:
    """Return the folder that the executable of this version loads beside it."""
    return executable.parent / f"{_RUNTIME_PREFIX}{app_version}"


def validate_payload(executable: Path, app_version: str) -> str:
    """Return the payload version output after an exact AppVersion match.

    The payload is a one-folder build: its runtime folder must be beside it.
    """
    _validate_app_version(app_version)
    if not executable.is_file():
        raise InstallerBuildError(
            f"Installer payload is missing: {executable}. "
            "Rebuild dist/datacron/datacron.exe before compiling the installer."
        )

    try:
        completed = subprocess.run(  # noqa: S603
            [str(executable), "--version"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=_PAYLOAD_VERSION_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallerBuildError(
            f"Could not execute installer payload '{executable}': {exc}. "
            "Rebuild dist/datacron/datacron.exe before compiling the installer."
        ) from exc

    expected_output = f"datacron {app_version}"
    actual_output = completed.stdout.strip()
    if completed.returncode != 0:
        diagnostic = (completed.stderr or completed.stdout).strip()
        suffix = f" Output: {diagnostic}" if diagnostic else ""
        raise InstallerBuildError(
            f"Installer payload version check failed with exit code "
            f"{completed.returncode}.{suffix} Rebuild dist/datacron/datacron.exe before "
            "compiling the installer."
        )
    if actual_output != expected_output:
        displayed_output = actual_output or "<empty>"
        raise InstallerBuildError(
            f"Installer payload version mismatch: expected '{expected_output}', "
            f"got '{displayed_output}'. Rebuild dist/datacron/datacron.exe before "
            "compiling the installer."
        )
    runtime = runtime_folder(executable, app_version)
    if not runtime.is_dir() or not any(runtime.iterdir()):
        raise InstallerBuildError(
            f"Installer payload has no runtime folder: {runtime} is missing or empty. "
            "Rebuild dist/datacron/datacron.exe as a one-folder build before "
            "compiling the installer."
        )
    return actual_output


def read_ripgrep_lock(lock_path: Path = _RIPGREP_LOCK) -> dict[str, str]:
    """Return the pinned ripgrep ``version``, ``url``, ``sha256`` and ``exe_sha256`` entries."""
    if not lock_path.is_file():
        raise InstallerBuildError(f"ripgrep lock file is missing: {lock_path}")
    entries: dict[str, str] = {}
    for raw_line in lock_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            raise InstallerBuildError(f"Malformed ripgrep lock line: '{line}'.")
        entries[key.strip()] = value.strip()
    for required in ("version", "url", "sha256", "exe_sha256"):
        if not entries.get(required):
            raise InstallerBuildError(f"ripgrep lock is missing '{required}'.")
    if not _RIPGREP_VERSION_PATTERN.fullmatch(entries["version"]):
        raise InstallerBuildError(f"ripgrep lock version '{entries['version']}' is invalid.")
    return entries


def validate_ripgrep(executable: Path, expected_version: str, expected_sha256: str) -> str:
    """Return the first ``--version`` line after exact SHA-256 and version matches.

    The SHA-256 is compared first and ``--version`` runs only once it matches:
    unverified bytes are never executed. Residual gap: ISCC re-reads the file
    after this validation, so a swap between the check and the compilation is
    not detected; that is acceptable on an ephemeral CI runner.
    """
    if not executable.is_file():
        raise InstallerBuildError(f"ripgrep executable is missing: {executable}.")
    actual_sha256 = hashlib.sha256(executable.read_bytes()).hexdigest()
    if actual_sha256 != expected_sha256.lower():
        raise InstallerBuildError(
            f"ripgrep executable hash mismatch: expected {expected_sha256.lower()}, "
            f"got {actual_sha256}."
        )
    try:
        completed = subprocess.run(  # noqa: S603
            [str(executable), "--version"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=_PAYLOAD_VERSION_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallerBuildError(f"Could not execute ripgrep '{executable}': {exc}.") from exc
    if completed.returncode != 0:
        diagnostic = (completed.stderr or completed.stdout).strip()
        raise InstallerBuildError(
            f"ripgrep version check failed with exit code {completed.returncode}. {diagnostic}"
        )
    lines = completed.stdout.strip().splitlines()
    first_line = lines[0].strip() if lines else ""
    expected_prefix = f"ripgrep {expected_version}"
    if first_line != expected_prefix and not first_line.startswith(expected_prefix + " "):
        raise InstallerBuildError(
            f"ripgrep version mismatch: expected '{expected_prefix}', "
            f"got '{first_line or '<empty>'}'."
        )
    return first_line


def _read_capped(stream: Any, limit: int, label: str) -> bytes:
    """Read ``stream`` in chunks and refuse as soon as more than ``limit`` bytes arrive."""
    buffer = bytearray()
    while True:
        chunk = stream.read(_RIPGREP_READ_CHUNK_BYTES)
        if not chunk:
            return bytes(buffer)
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise InstallerBuildError(f"{label} exceeds the {limit} byte limit.")


def _require_sha256(data: bytes, expected: str, label: str) -> None:
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected.lower():
        raise InstallerBuildError(
            f"{label} SHA-256 mismatch: expected {expected.lower()}, got {actual}."
        )


def fetch_pinned_ripgrep(
    destination: Path,
    *,
    lock_path: Path = _RIPGREP_LOCK,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> Path:
    """Download the pinned ripgrep archive and return the verified ``rg.exe`` path.

    Fail-closed: the archive is held in memory and its SHA-256 is compared to the
    lock before the zip is opened; ``rg.exe`` is read in memory and hashed before
    anything is written; only ``destination / rg.exe`` is ever written (the member
    name never forms the output path); the binary is executed last, by
    ``validate_ripgrep``. The host is not pinned (GitHub redirects release assets
    to another host): the hashes are the control.

    Args:
        destination: Directory that receives ``rg.exe``; absent or empty.
        lock_path: Lock file with ``version``, ``url``, ``sha256`` and ``exe_sha256``.
        opener: Callable with the ``urllib.request.urlopen`` signature, injectable for tests.

    Returns:
        The absolute path of the verified ``rg.exe``.

    Raises:
        InstallerBuildError: On any verification or I/O failure.
    """
    lock = read_ripgrep_lock(lock_path)
    url = lock["url"]
    if not url.startswith(_RIPGREP_REQUIRED_URL_PREFIX):
        raise InstallerBuildError(f"ripgrep lock url must start with https://: '{url}'.")
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise InstallerBuildError(f"ripgrep destination must be empty or absent: {destination}.")
    destination.mkdir(parents=True, exist_ok=True)

    try:
        # https is enforced above and the SHA-256 checks below are the control.
        with opener(url, timeout=_RIPGREP_DOWNLOAD_TIMEOUT_SECONDS) as response:
            archive = _read_capped(response, _RIPGREP_DOWNLOAD_MAX_BYTES, "ripgrep archive")
    except (OSError, http.client.HTTPException) as exc:
        raise InstallerBuildError(f"Could not download ripgrep from '{url}': {exc}.") from exc
    _require_sha256(archive, lock["sha256"], "ripgrep archive")

    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            members = [
                info
                for info in bundle.infolist()
                if not info.is_dir()
                and PurePosixPath(info.filename.replace("\\", "/")).name.casefold()
                == _RIPGREP_EXE_NAME
            ]
            if len(members) != 1:
                raise InstallerBuildError(
                    f"ripgrep archive must hold exactly one {_RIPGREP_EXE_NAME}, "
                    f"found {len(members)}."
                )
            with bundle.open(members[0]) as member:
                executable_bytes = _read_capped(
                    member, _RIPGREP_DOWNLOAD_MAX_BYTES, _RIPGREP_EXE_NAME
                )
    except zipfile.BadZipFile as exc:
        raise InstallerBuildError(f"ripgrep archive is not a valid zip: {exc}.") from exc
    _require_sha256(executable_bytes, lock["exe_sha256"], _RIPGREP_EXE_NAME)

    target = (destination / _RIPGREP_EXE_NAME).resolve()
    target.write_bytes(executable_bytes)
    try:
        validate_ripgrep(target, lock["version"], lock["exe_sha256"])
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target


def _resolve_iscc_path(candidate: Path) -> Path:
    if candidate.is_file():
        return candidate.resolve()
    discovered = shutil.which(str(candidate))
    if discovered:
        return Path(discovered).resolve()
    raise InstallerBuildError(f"Inno Setup compiler not found: {candidate}")


def _validate_additional_iscc_arguments(arguments: Sequence[str]) -> None:
    for argument in arguments:
        folded = argument.casefold()
        if folded.startswith("-d"):
            folded = "/" + folded[1:]
        define_key = folded.split("=", 1)[0]
        if define_key in _RESERVED_ISCC_DEFINES:
            raise InstallerBuildError(
                f"ISCC argument '{argument}' attempts to override a reserved version define."
            )


def build_installer(
    *,
    app_version: str,
    executable: Path,
    iscc: Path,
    additional_iscc_arguments: Sequence[str],
    ripgrep: Path | None = None,
    rehearse_rejection: bool = False,
) -> Path:
    """Validate the payload, invoke ISCC, and return the installer path.

    ``rehearse_rejection`` is for test builds only: setup then rejects the
    program it has just installed.
    """
    validated_output = validate_payload(executable, app_version)
    ripgrep_defines: list[str] = []
    if ripgrep is not None:
        lock = read_ripgrep_lock()
        resolved_ripgrep = ripgrep.expanduser().resolve()
        print(
            "[installer] Validated ripgrep: "
            f"{validate_ripgrep(resolved_ripgrep, lock['version'], lock['exe_sha256'])}"
        )
        if not _RIPGREP_NOTICES.is_file():
            raise InstallerBuildError(f"ripgrep notices are missing: {_RIPGREP_NOTICES}")
        ripgrep_defines = [
            f"/DRipgrepPath={resolved_ripgrep}",
            f"/DRipgrepVersionVerified={lock['version']}",
            f"/DRipgrepNoticesPath={_RIPGREP_NOTICES}",
        ]
    _validate_additional_iscc_arguments(additional_iscc_arguments)
    compiler = _resolve_iscc_path(iscc)
    if not _INSTALLER_SCRIPT.is_file():
        raise InstallerBuildError(f"Installer script is missing: {_INSTALLER_SCRIPT}")

    print(f"[installer] Validated payload: {validated_output}", flush=True)
    resolved_payload = executable.expanduser().resolve()
    runtime = runtime_folder(resolved_payload, app_version)
    # Setup counts the installed files: a person can skip one that fails to copy.
    runtime_files = sum(1 for path in runtime.rglob("*") if path.is_file())
    command = [
        str(compiler),
        f"/DAppVersion={app_version}",
        f"/DPayloadPath={resolved_payload}",
        f"/DRuntimePath={runtime}",
        f"/DRuntimeFileCount={runtime_files}",
        f"/DPayloadVersionVerified={app_version}",
        *ripgrep_defines,
        *(["/DRehearseRejection"] if rehearse_rejection else []),
        *additional_iscc_arguments,
        str(_INSTALLER_SCRIPT),
    ]
    completed = subprocess.run(command, cwd=_REPO_ROOT, check=False)  # noqa: S603
    if completed.returncode != 0:
        raise InstallerBuildError(
            f"Inno Setup compilation failed with exit code {completed.returncode}."
        )
    if not _INSTALLER_OUTPUT.is_file():
        raise InstallerBuildError(
            f"Inno Setup reported success but the installer is missing: {_INSTALLER_OUTPUT}"
        )
    return _INSTALLER_OUTPUT


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate dist/datacron/datacron.exe and build the Windows installer."
    )
    parser.add_argument("--app-version", required=True, help="Expected YYYY.MMDD.XX version.")
    parser.add_argument(
        "--payload",
        type=Path,
        default=_DEFAULT_PAYLOAD,
        help="Executable payload to validate and package.",
    )
    parser.add_argument(
        "--iscc",
        type=Path,
        default=_default_iscc_path(),
        help="Path to the Inno Setup 6 compiler.",
    )
    parser.add_argument(
        "--iscc-argument",
        action="append",
        default=[],
        help="Additional ISCC argument; repeat for multiple arguments.",
    )
    parser.add_argument(
        "--rehearse-rejection",
        action="store_true",
        help="Test builds only: setup rejects the program it has just installed.",
    )
    ripgrep_group = parser.add_mutually_exclusive_group(required=True)
    ripgrep_group.add_argument(
        "--ripgrep-path",
        type=Path,
        help=(
            "rg.exe to package; its --version and SHA-256 must match "
            "packaging/windows/ripgrep.lock."
        ),
    )
    ripgrep_group.add_argument(
        "--no-ripgrep",
        action="store_true",
        help="Build without the bundled ripgrep (local builds only).",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate the payload version without invoking ISCC.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the fail-closed installer build."""
    arguments = _build_parser().parse_args(argv)
    try:
        if arguments.validate_only:
            validated_output = validate_payload(arguments.payload, arguments.app_version)
            print(f"[installer] Validated payload: {validated_output}")
            if arguments.ripgrep_path is not None:
                lock = read_ripgrep_lock()
                resolved_ripgrep = arguments.ripgrep_path.expanduser().resolve()
                print(
                    "[installer] Validated ripgrep: "
                    f"{validate_ripgrep(resolved_ripgrep, lock['version'], lock['exe_sha256'])}"
                )
            return 0
        output = build_installer(
            app_version=arguments.app_version,
            executable=arguments.payload,
            iscc=arguments.iscc,
            additional_iscc_arguments=arguments.iscc_argument,
            ripgrep=arguments.ripgrep_path,
            rehearse_rejection=arguments.rehearse_rejection,
        )
        print(f"[installer] Built Windows installer: {output}")
        return 0
    except InstallerBuildError as exc:
        print(f"[installer] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
