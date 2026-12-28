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
"""Optional locked enterprise system policy loaded fail-closed.

When an administrator provisions a system-level ``policy.yaml`` (or sets
``DATACRON_POLICY_FILE``), Datacron enforces non-overridable security ceilings on
``Settings`` regardless of local user environment variables or ``model_copy`` overrides.
"""

from __future__ import annotations

import ctypes
import os
import stat
import sys
from pathlib import Path
from typing import Any, Final, Literal, final

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

from datacron.core.error_text import describe_config_error
from datacron.core.frontmatter import assert_unique_yaml_mapping_keys
from datacron.core.link_guards import inspect_unlinked_host_path, is_link_stat, is_within
from datacron.core.regex_safety import validate_secret_redaction_patterns
from datacron.i18n import DEFAULT_LOCALE, t

__all__ = [
    "ENV_POLICY_FILE",
    "POLICY_FILENAME",
    "POLICY_SCHEMA_VERSION",
    "EnterprisePolicy",
    "SystemPolicyError",
    "default_system_policy_path",
    "env_names_an_unreadable_folder",
    "is_surely_within",
    "load_system_policy",
    "merge_policies",
    "resolve_or_keep_spelling",
    "resolve_system_policy_path",
]

ENV_POLICY_FILE: Final[str] = "DATACRON_POLICY_FILE"
POLICY_SCHEMA_VERSION: Final[int] = 1
POLICY_FILENAME: Final[str] = "policy.yaml"
_VALID_TOOL_PROFILES: Final[frozenset[str]] = frozenset({"standard", "essential"})
_WINDOWS_PATH_BUF_CHARS: Final[int] = 260
_WINDOWS_PROFILE_LIST_KEY: Final[str] = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList"
_WINDOWS_SYSTEM_DRIVE_PLACEHOLDER: Final[str] = "%systemdrive%"
_is_link_stat = is_link_stat


class SystemPolicyError(ValueError):
    """Raised fail-closed when a system policy file is malformed, linked, or unreadable."""


def resolve_or_keep_spelling(path: Path) -> Path:
    """Resolve ``path``, or make it absolute as spelled when its disk cannot answer.

    A locked or failing disk must not stop what only needs to name one of its folders.
    ``path`` has its ``~`` expanded already.
    """
    try:
        return path.resolve()
    except OSError:
        # Imported here: that module imports the settings, which import this one.
        from datacron.core.paths import strip_extended_length_prefix  # noqa: PLC0415

        return strip_extended_length_prefix(Path(os.path.abspath(path)))


def is_surely_within(path: Path, root: Path) -> bool:
    """``is_within``, with a pair that cannot be compared counted as not inside."""
    try:
        return is_within(path, root)
    except OSError:
        return False


def env_names_an_unreadable_folder(variable: str) -> bool:
    """Whether ``variable`` names a folder whose disk cannot answer.

    The settings may have dropped such a folder under the policy, which must not be read
    as nobody having named one.
    """
    # The settings read the variable whatever its case.
    named = next((value for name, value in os.environ.items() if name.upper() == variable), "")
    for part in named.split(os.pathsep):
        if not part.strip():
            continue
        try:
            Path(part).expanduser().resolve()
        except OSError:
            return True
    return False


def _windows_system_drive() -> str:
    """Resolve the OS drive letter from Win32 kernel APIs, ignoring user env vars."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return "C:"
    kernel32 = getattr(windll, "kernel32", None)
    if kernel32 is None:
        return "C:"
    try:
        get_sys_win_dir = kernel32.GetSystemWindowsDirectoryW
        get_sys_win_dir.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
        get_sys_win_dir.restype = ctypes.c_uint
        buf = ctypes.create_unicode_buffer(_WINDOWS_PATH_BUF_CHARS)
        length = int(get_sys_win_dir(buf, len(buf)))
        if length > len(buf):
            buf = ctypes.create_unicode_buffer(length + 1)
            length = int(get_sys_win_dir(buf, len(buf)))
        if length > 0 and buf.value:
            drive, _rest = os.path.splitdrive(buf.value)
            if drive:
                return drive
    except (AttributeError, OSError):
        pass
    return "C:"


def _windows_program_data_dir() -> Path:
    """Resolve the Windows ProgramData path via kernel/HKLM without reading user env vars."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return Path("C:\\ProgramData")
    drive = _windows_system_drive()
    program_data = Path(f"{drive}\\") / "ProgramData"
    if sys.platform == "win32":
        try:
            import winreg  # noqa: PLC0415

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _WINDOWS_PROFILE_LIST_KEY) as key:
                raw_val, _reg_type = winreg.QueryValueEx(key, "ProgramData")
            if isinstance(raw_val, str):
                trimmed = raw_val.strip()
                if trimmed.casefold().startswith(_WINDOWS_SYSTEM_DRIVE_PLACEHOLDER):
                    suffix = trimmed[len(_WINDOWS_SYSTEM_DRIVE_PLACEHOLDER) :].lstrip("\\/")
                    if suffix:
                        program_data = Path(f"{drive}\\") / suffix
                else:
                    candidate = Path(trimmed)
                    if candidate.is_absolute():
                        program_data = candidate
        except OSError:
            pass
    return program_data


def default_system_policy_path() -> Path:
    """Return the standard OS administrator policy path for the current platform."""
    platform_name = sys.platform
    if platform_name == "win32":
        return _windows_program_data_dir() / "Datacron" / POLICY_FILENAME
    if platform_name == "darwin":
        return Path("/Library/Application Support/Datacron") / POLICY_FILENAME
    return Path("/etc/datacron") / POLICY_FILENAME


def resolve_system_policy_path() -> tuple[Path, bool]:
    """Return ``(policy_path, explicit)`` from ``DATACRON_POLICY_FILE`` or OS defaults."""
    raw = os.environ.get(ENV_POLICY_FILE, "").strip()
    if raw:
        return Path(raw).expanduser(), True
    return default_system_policy_path(), False


@final
class EnterprisePolicy(BaseModel):
    """Declarative administrator policy enforcing non-overridable security ceilings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_version: int = POLICY_SCHEMA_VERSION
    force_read_only: bool = False
    forbid_disable_secret_redaction: bool = False
    required_redact_secrets: Literal["log", "retrieval", "all"] | None = None
    require_strict_durability: bool = False
    block_secret_writes: bool = False
    allowed_tool_profiles: tuple[str, ...] = ()
    allowed_write_roots: tuple[Path, ...] = ()
    extra_secret_redaction_patterns: tuple[str, ...] = ()

    @field_validator("policy_version", mode="before")
    @classmethod
    def _validate_policy_version(cls, value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"policy_version must be integer {POLICY_SCHEMA_VERSION}")
        if value != POLICY_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported policy_version {value}; expected {POLICY_SCHEMA_VERSION}"
            )
        return value

    @field_validator("allowed_tool_profiles", mode="before")
    @classmethod
    def _normalize_tool_profiles(cls, value: object) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            raise ValueError("allowed_tool_profiles must be a list of tool profile names")
        result: list[str] = []
        for raw in value:
            if not isinstance(raw, str):
                raise ValueError("allowed_tool_profiles entries must be strings")
            cleaned = raw.strip().lower()
            if cleaned not in _VALID_TOOL_PROFILES:
                raise ValueError(
                    f"Unknown tool profile in policy: {raw!r}; "
                    f"expected one of {sorted(_VALID_TOOL_PROFILES)}"
                )
            if cleaned not in result:
                result.append(cleaned)
        return tuple(result)

    @field_validator("allowed_write_roots", mode="before")
    @classmethod
    def _normalize_write_roots(cls, value: object) -> tuple[Path, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            raise ValueError("allowed_write_roots must be a list of directory paths")
        roots: list[Path] = []
        for raw in value:
            text = str(raw).strip() if raw is not None else ""
            if not text:
                raise ValueError("allowed_write_roots entries must not be empty")
            try:
                candidate = Path(text).expanduser()
            except RuntimeError as exc:
                # A bare RuntimeError would name neither the policy file nor this field.
                raise ValueError(
                    t(
                        "cli.config.home_unresolved",
                        locale=DEFAULT_LOCALE,
                        variable="allowed_write_roots",
                        value=text,
                    )
                ) from exc
            # A relative entry used to resolve against the working directory of whatever
            # process loaded the policy, so the same file granted different roots.
            if not candidate.is_absolute():
                raise ValueError(f"allowed_write_roots entries must be absolute paths: {text}")
            # An empty list means no limit: a root whose disk is locked stays listed.
            resolved = resolve_or_keep_spelling(candidate)
            if resolved not in roots:
                roots.append(resolved)
        return tuple(roots)

    @field_validator("extra_secret_redaction_patterns", mode="before")
    @classmethod
    def _normalize_redaction_patterns(cls, value: object) -> tuple[str, ...]:
        if value is None:
            return ()
        if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
            raise ValueError("extra_secret_redaction_patterns must be a list of regex strings")
        try:
            return tuple(validate_secret_redaction_patterns(value))
        except ValueError as exc:
            raise ValueError(f"Invalid extra_secret_redaction_patterns entry: {exc}") from exc

    def enforced_summary(self) -> dict[str, Any]:
        """Return a JSON-serializable summary of active policy constraints."""
        summary: dict[str, Any] = {"policy_version": self.policy_version}
        if self.force_read_only:
            summary["force_read_only"] = True
        if self.forbid_disable_secret_redaction:
            summary["forbid_disable_secret_redaction"] = True
        if self.required_redact_secrets is not None:
            summary["required_redact_secrets"] = self.required_redact_secrets
        if self.require_strict_durability:
            summary["require_strict_durability"] = True
        if self.block_secret_writes:
            summary["block_secret_writes"] = True
        if self.allowed_tool_profiles:
            summary["allowed_tool_profiles"] = list(self.allowed_tool_profiles)
        if self.allowed_write_roots:
            summary["allowed_write_roots"] = [str(root) for root in self.allowed_write_roots]
        if self.extra_secret_redaction_patterns:
            summary["extra_secret_redaction_pattern_count"] = len(
                self.extra_secret_redaction_patterns
            )
        return summary


def _path_is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _merge_redaction_floor(
    first: Literal["log", "retrieval", "all"] | None,
    second: Literal["log", "retrieval", "all"] | None,
) -> Literal["log", "retrieval", "all"] | None:
    if first is None:
        return second
    if second is None:
        return first
    if first == second:
        return first
    return "all"


def _merge_tool_profiles(
    base_profiles: tuple[str, ...],
    overlay_profiles: tuple[str, ...],
) -> tuple[str, ...]:
    if not (base_profiles and overlay_profiles):
        return base_profiles or overlay_profiles
    profiles = tuple(item for item in base_profiles if item in overlay_profiles)
    if not profiles:
        raise SystemPolicyError(
            "Conflicting allowed_tool_profiles between OS policy and DATACRON_POLICY_FILE"
        )
    return profiles


def _merge_write_roots(
    base_roots: tuple[Path, ...],
    overlay_roots: tuple[Path, ...],
) -> tuple[Path, ...]:
    if not (base_roots and overlay_roots):
        return base_roots or overlay_roots
    roots: list[Path] = []
    for root in overlay_roots:
        if any(_path_is_within(root, base_root) for base_root in base_roots) and root not in roots:
            roots.append(root)
    for base_root in base_roots:
        if (
            any(_path_is_within(base_root, root) for root in overlay_roots)
            and base_root not in roots
        ):
            roots.append(base_root)
    if not roots:
        raise SystemPolicyError(
            "Conflicting allowed_write_roots between OS policy and DATACRON_POLICY_FILE"
        )
    return tuple(roots)


def merge_policies(base: EnterprisePolicy, overlay: EnterprisePolicy) -> EnterprisePolicy:
    """Combine two policies using the strictest security ceiling on every field."""
    profiles = _merge_tool_profiles(base.allowed_tool_profiles, overlay.allowed_tool_profiles)
    merged_roots = _merge_write_roots(base.allowed_write_roots, overlay.allowed_write_roots)
    merged_patterns = tuple(
        dict.fromkeys(
            [
                *base.extra_secret_redaction_patterns,
                *overlay.extra_secret_redaction_patterns,
            ]
        )
    )
    return EnterprisePolicy(
        policy_version=POLICY_SCHEMA_VERSION,
        force_read_only=base.force_read_only or overlay.force_read_only,
        forbid_disable_secret_redaction=(
            base.forbid_disable_secret_redaction or overlay.forbid_disable_secret_redaction
        ),
        required_redact_secrets=_merge_redaction_floor(
            base.required_redact_secrets,
            overlay.required_redact_secrets,
        ),
        require_strict_durability=(
            base.require_strict_durability or overlay.require_strict_durability
        ),
        block_secret_writes=base.block_secret_writes or overlay.block_secret_writes,
        allowed_tool_profiles=profiles,
        allowed_write_roots=merged_roots,
        extra_secret_redaction_patterns=merged_patterns,
    )


def _load_single_policy_file(
    target: Path,
    *,
    explicit: bool,
) -> tuple[Path, EnterprisePolicy | None]:
    raw_abs = Path(os.path.abspath(os.fspath(target.expanduser())))
    try:
        raw_abs, leaf_stat = inspect_unlinked_host_path(target, allow_missing=False)
    except FileNotFoundError as exc:
        if explicit:
            raise SystemPolicyError(f"System policy file not found: {target}") from exc
        return raw_abs, None
    except ValueError as exc:
        raise SystemPolicyError(str(exc)) from exc
    except OSError as exc:
        raise SystemPolicyError(f"Cannot inspect system policy file {target}: {exc}") from exc

    if leaf_stat is None or not stat.S_ISREG(leaf_stat.st_mode):
        raise SystemPolicyError(f"System policy path must be a regular file: {target}")

    try:
        raw_text = raw_abs.read_bytes().decode("utf-8")
        assert_unique_yaml_mapping_keys(raw_text)
        decoded = yaml.safe_load(raw_text)
    except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
        detail = (
            describe_config_error(exc)
            if isinstance(exc, (ValueError, yaml.YAMLError))
            else str(exc)
        )
        raise SystemPolicyError(f"Failed to parse system policy file {target}: {detail}") from exc

    payload = {} if decoded is None else decoded
    if not isinstance(payload, dict):
        raise SystemPolicyError(f"System policy file {target} must be a YAML mapping")

    try:
        policy = EnterprisePolicy.model_validate(payload)
    except ValueError as exc:
        detail = describe_config_error(exc)
        raise SystemPolicyError(f"Invalid system policy file {target}: {detail}") from exc
    return raw_abs.resolve(), policy


def load_system_policy(path: Path | None = None) -> tuple[Path, EnterprisePolicy | None]:
    """Load the enterprise system policy file, failing closed on any invalid file.

    When ``path`` is supplied explicitly, only that file is validated and loaded.
    Otherwise, the default OS administrator policy is always checked first, and any
    ``DATACRON_POLICY_FILE`` overlay is merged taking the strictest ceiling on each
    field so a user variable can never relax OS-deployed constraints.
    """
    if path is not None:
        return _load_single_policy_file(path.expanduser(), explicit=True)

    os_path, os_policy = _load_single_policy_file(default_system_policy_path(), explicit=False)
    raw_env = os.environ.get(ENV_POLICY_FILE, "").strip()
    if not raw_env:
        return os_path, os_policy

    env_path, env_policy = _load_single_policy_file(Path(raw_env), explicit=True)
    if env_policy is None:  # pragma: no cover - explicit=True raises if missing
        raise SystemPolicyError(f"System policy file not found: {raw_env}")
    if os_policy is not None:
        return env_path, merge_policies(os_policy, env_policy)
    return env_path, env_policy
