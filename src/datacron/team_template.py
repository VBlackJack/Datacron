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
"""Versionable team onboarding templates for ``datacron setup --from-template``."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final, Literal, final

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from datacron.core.config import VaultConfig

__all__ = [
    "TEAM_TEMPLATE_VERSION",
    "TeamTemplate",
    "TeamTemplateError",
    "load_team_template",
]

TEAM_TEMPLATE_VERSION: Final[int] = 1


class TeamTemplateError(ValueError):
    """Raised when a team setup template cannot be loaded or fails validation."""


@final
class TeamTemplate(BaseModel):
    """Shareable YAML template declaring team vault conventions and setup defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    template_version: int = TEAM_TEMPLATE_VERSION
    name: str | None = None
    description: str | None = None
    preset: Literal["enterprise-readonly", "team-runbook"] | None = None
    durability: Literal["strict", "best-effort"] | None = None
    tool_profile: Literal["standard", "essential"] | None = None
    read_only: bool | None = None
    enable_write: bool | None = None
    excluded_folders: list[str] | None = None
    excluded_files: list[str] | None = None
    archive_tags: list[str] | None = None
    query_expansion: dict[str, list[str]] | None = None
    organization: dict[str, Any] | None = None
    runbooks: dict[str, Any] | None = None

    @field_validator("template_version", mode="before")
    @classmethod
    def _validate_version(cls, value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"template_version must be integer {TEAM_TEMPLATE_VERSION}")
        if value != TEAM_TEMPLATE_VERSION:
            raise ValueError(
                f"Unsupported template_version {value}; expected {TEAM_TEMPLATE_VERSION}"
            )
        return value

    @model_validator(mode="after")
    def _validate_coherent_setup_options(self) -> TeamTemplate:
        if self.read_only is True and self.enable_write is True:
            raise ValueError("Team template cannot combine read_only=true with enable_write=true.")
        if self.preset == "enterprise-readonly" and self.enable_write is True:
            raise ValueError(
                "Team template cannot combine preset='enterprise-readonly' with enable_write=true."
            )
        if self.preset == "team-runbook" and self.read_only is True:
            raise ValueError(
                "Team template cannot combine preset='team-runbook' with read_only=true."
            )
        return self

    def vault_config_values(self) -> dict[str, Any]:
        """Return only the non-empty ``VAULT.yaml`` overrides declared by this template."""
        candidates: dict[str, Any] = {
            "excluded_folders": self.excluded_folders,
            "excluded_files": self.excluded_files,
            "archive_tags": self.archive_tags,
            "query_expansion": self.query_expansion,
            "organization": self.organization,
            "runbooks": self.runbooks,
        }
        return {key: value for key, value in candidates.items() if value is not None}


def load_team_template(path: Path) -> TeamTemplate:
    """Load and strictly validate a YAML team setup template file."""
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise TeamTemplateError(f"Team template file not found: {resolved}")
    try:
        raw_text = resolved.read_bytes().decode("utf-8")
        decoded = yaml.safe_load(raw_text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise TeamTemplateError(f"Failed to read team template {resolved}: {exc}") from exc

    if not isinstance(decoded, dict):
        raise TeamTemplateError(f"Team template {resolved} must be a YAML mapping")

    try:
        template = TeamTemplate.model_validate(decoded)
        vault_overrides = template.vault_config_values()
        if vault_overrides:
            VaultConfig.model_validate(vault_overrides)
    except (ValidationError, ValueError, TypeError) as exc:
        raise TeamTemplateError(f"Invalid team template {resolved}: {exc}") from exc
    return template
