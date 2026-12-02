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

import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, Final, Literal, final

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

__all__ = [
    "ENV_POLICY_FILE",
    "POLICY_FILENAME",
    "POLICY_SCHEMA_VERSION",
    "EnterprisePolicy",
    "SystemPolicyError",
    "default_system_policy_path",
    "load_system_policy",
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
_WINDOWS_FALLBACK_PROGRAMDATA: Final[str] = r"C:\ProgramData"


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


def default_system_policy_path() -> Path:
    """Return the standard OS administrator policy path for the current platform."""
    platform_name = sys.platform
    if platform_name == "win32":
        program_data = os.environ.get("PROGRAMDATA") or _WINDOWS_FALLBACK_PROGRAMDATA
        return Path(program_data) / "Datacron" / POLICY_FILENAME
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
        patterns = [item for item in value if item]
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(
                    f"Invalid extra_secret_redaction_patterns regex {pattern!r}: {exc}"
                ) from exc
        return tuple(patterns)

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


def load_system_policy(path: Path | None = None) -> tuple[Path, EnterprisePolicy | None]:
    """Load the enterprise system policy file, failing closed on any invalid file.

    Returns ``(resolved_path, None)`` when using the default OS location and no
    policy file is provisioned. If ``path`` is supplied explicitly or named via
    ``DATACRON_POLICY_FILE``, a missing file raises :class:`SystemPolicyError`.
    """
    if path is not None:
        target, explicit = path.expanduser(), True
    else:
        target, explicit = resolve_system_policy_path()

    try:
        st = os.lstat(target)
    except FileNotFoundError as exc:
        if explicit:
            raise SystemPolicyError(f"System policy file not found: {target}") from exc
        return target, None
    except OSError as exc:
        raise SystemPolicyError(f"Cannot inspect system policy file {target}: {exc}") from exc

    if _is_link_stat(st):
        raise SystemPolicyError(f"Refusing linked system policy file: {target}")
    if not stat.S_ISREG(st.st_mode):
        raise SystemPolicyError(f"System policy path must be a regular file: {target}")

    try:
        raw_text = target.read_bytes().decode("utf-8")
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
    return target.resolve(), policy
