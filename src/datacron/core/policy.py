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
import tempfile
from pathlib import Path
from typing import Any, Final, Literal, final

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

from datacron.core.regex_safety import validate_secret_redaction_patterns

__all__ = [
    "ENV_POLICY_FILE",
    "POLICY_FILENAME",
    "POLICY_SCHEMA_VERSION",
    "EnterprisePolicy",
    "SystemPolicyError",
    "default_system_policy_path",
    "load_system_policy",
    "merge_policies",
    "resolve_system_policy_path",
]

ENV_POLICY_FILE: Final[str] = "DATACRON_POLICY_FILE"
POLICY_SCHEMA_VERSION: Final[int] = 1
POLICY_FILENAME: Final[str] = "policy.yaml"
_VALID_TOOL_PROFILES: Final[frozenset[str]] = frozenset({"standard", "essential"})
_FILE_ATTRIBUTE_REPARSE_POINT: Final[int] = 0x0400
_IO_REPARSE_TAG_SYMLINK: Final[int] = 0xA000000C
_IO_REPARSE_TAG_MOUNT_POINT: Final[int] = 0xA0000003
_LINK_REPARSE_TAGS: Final[frozenset[int]] = frozenset(
    {_IO_REPARSE_TAG_SYMLINK, _IO_REPARSE_TAG_MOUNT_POINT}
)


class SystemPolicyError(ValueError):
    """Raised fail-closed when a system policy file is malformed, linked, or unreadable."""


def _is_link_stat(component_stat: os.stat_result) -> bool:
    if stat.S_ISLNK(component_stat.st_mode):
        return True
    attributes = getattr(component_stat, "st_file_attributes", 0)
    if not attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    reparse_tag = getattr(component_stat, "st_reparse_tag", None)
    if reparse_tag is None:
        return True
    return reparse_tag in _LINK_REPARSE_TAGS


def _windows_program_data_dir() -> Path:
    """Resolve the system ProgramData path via Shell Known Folder without user env."""
    if sys.platform == "win32":
        try:

            class _GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", ctypes.c_uint32),
                    ("Data2", ctypes.c_uint16),
                    ("Data3", ctypes.c_uint16),
                    ("Data4", ctypes.c_uint8 * 8),
                ]

            folder_id = _GUID(
                0x62AB5D82,
                0xFDC1,
                0x4DC3,
                (ctypes.c_uint8 * 8)(0xA9, 0xDD, 0x07, 0x0D, 0x1D, 0x49, 0x5D, 0x97),
            )
            windll = getattr(ctypes, "windll", None)
            if windll is not None:
                path_ptr = ctypes.c_wchar_p()
                hr = int(
                    windll.shell32.SHGetKnownFolderPath(
                        ctypes.byref(folder_id),
                        0,
                        None,
                        ctypes.byref(path_ptr),
                    )
                )
                try:
                    if hr == 0 and path_ptr.value:
                        return Path(path_ptr.value)
                finally:
                    if path_ptr.value is not None:
                        windll.ole32.CoTaskMemFree(path_ptr)
        except OSError:
            pass
    system_drive = os.environ.get("SYSTEMDRIVE", "C:").strip() or "C:"
    if not system_drive.endswith(("\\", "/")):
        system_drive = f"{system_drive}\\"
    return Path(system_drive) / "ProgramData"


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
            resolved = Path(text).expanduser().resolve()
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


def merge_policies(base: EnterprisePolicy, overlay: EnterprisePolicy) -> EnterprisePolicy:
    """Combine two policies using the strictest security ceiling on every field."""
    if base.allowed_tool_profiles and overlay.allowed_tool_profiles:
        profiles = tuple(
            item for item in base.allowed_tool_profiles if item in overlay.allowed_tool_profiles
        )
        if not profiles:
            raise SystemPolicyError(
                "Conflicting allowed_tool_profiles between OS policy and DATACRON_POLICY_FILE"
            )
    else:
        profiles = base.allowed_tool_profiles or overlay.allowed_tool_profiles

    if base.allowed_write_roots and overlay.allowed_write_roots:
        roots: list[Path] = []
        for root in overlay.allowed_write_roots:
            if any(_path_is_within(root, base_root) for base_root in base.allowed_write_roots) and (
                root not in roots
            ):
                roots.append(root)
        for base_root in base.allowed_write_roots:
            if (
                any(_path_is_within(base_root, root) for root in overlay.allowed_write_roots)
                and base_root not in roots
            ):
                roots.append(base_root)
        if not roots:
            raise SystemPolicyError(
                "Conflicting allowed_write_roots between OS policy and DATACRON_POLICY_FILE"
            )
        merged_roots = tuple(roots)
    else:
        merged_roots = base.allowed_write_roots or overlay.allowed_write_roots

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


def _policy_walk_components(raw_abs: Path) -> tuple[Path, ...]:
    """Return existing-path components from filesystem anchor (or temp root) to ``raw_abs``."""
    temp_abs = Path(os.path.abspath(tempfile.gettempdir()))
    try:
        rel_to_temp = raw_abs.relative_to(temp_abs)
    except ValueError:
        anchor = Path(raw_abs.anchor) if raw_abs.anchor else Path("/")
        rel_parts = raw_abs.relative_to(anchor).parts
        start = anchor
    else:
        rel_parts = rel_to_temp.parts
        start = temp_abs
    chain: list[Path] = []
    current = start
    for part in rel_parts:
        current = current / part
        chain.append(current)
    return tuple(chain) if chain else (raw_abs,)


def _load_single_policy_file(
    target: Path,
    *,
    explicit: bool,
) -> tuple[Path, EnterprisePolicy | None]:
    raw_abs = Path(os.path.abspath(os.fspath(target.expanduser())))
    leaf_stat: os.stat_result | None = None
    for component in _policy_walk_components(raw_abs):
        try:
            component_stat = os.lstat(component)
        except FileNotFoundError as exc:
            if explicit:
                raise SystemPolicyError(f"System policy file not found: {target}") from exc
            return raw_abs, None
        except OSError as exc:
            raise SystemPolicyError(
                f"Cannot inspect system policy file {component}: {exc}"
            ) from exc
        if _is_link_stat(component_stat):
            raise SystemPolicyError(f"Refusing linked system policy path component: {component}")
        leaf_stat = component_stat

    if leaf_stat is None or not stat.S_ISREG(leaf_stat.st_mode):
        raise SystemPolicyError(f"System policy path must be a regular file: {target}")

    try:
        raw_text = raw_abs.read_bytes().decode("utf-8")
        decoded = yaml.safe_load(raw_text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise SystemPolicyError(f"Failed to parse system policy file {target}: {exc}") from exc

    payload = {} if decoded is None else decoded
    if not isinstance(payload, dict):
        raise SystemPolicyError(f"System policy file {target} must be a YAML mapping")

    try:
        policy = EnterprisePolicy.model_validate(payload)
    except ValueError as exc:
        raise SystemPolicyError(f"Invalid system policy file {target}: {exc}") from exc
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
