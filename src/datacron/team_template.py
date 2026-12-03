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

import stat
from pathlib import Path
from typing import Any, Final, Literal, final

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from datacron.core.config import VaultConfig
from datacron.core.error_text import describe_config_error
from datacron.core.frontmatter import assert_unique_yaml_mapping_keys
from datacron.core.link_guards import inspect_unlinked_host_path
from datacron.i18n import DEFAULT_LOCALE, t

__all__ = [
    "TEAM_TEMPLATE_VERSION",
    "TeamTemplate",
    "TeamTemplateError",
    "load_team_template",
]

TEAM_TEMPLATE_VERSION: Final[int] = 1
_TEAM_TEMPLATE_MAX_BYTES: Final[int] = 1024 * 1024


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
            raise ValueError(t("team_template.version_int", expected=TEAM_TEMPLATE_VERSION))
        if value != TEAM_TEMPLATE_VERSION:
            raise ValueError(
                t(
                    "team_template.version_unsupported",
                    value=value,
                    expected=TEAM_TEMPLATE_VERSION,
                )
            )
        return value

    @model_validator(mode="after")
    def _validate_coherent_setup_options(self) -> TeamTemplate:
        if self.read_only is True and self.enable_write is True:
            raise ValueError(t("team_template.conflict_ro_write"))
        if self.preset == "enterprise-readonly" and self.enable_write is True:
            raise ValueError(t("team_template.conflict_preset_write"))
        if self.preset == "enterprise-readonly" and self.read_only is False:
            raise ValueError(t("team_template.conflict_preset_ro_mutable"))
        if self.preset == "team-runbook" and self.read_only is True:
            raise ValueError(t("team_template.conflict_preset_ro"))
        if self.preset == "team-runbook" and self.enable_write is False:
            raise ValueError(t("team_template.conflict_preset_no_write"))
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


def load_team_template(path: Path, *, locale: str = DEFAULT_LOCALE) -> TeamTemplate:
    """Load and strictly validate a YAML team setup template file."""
    try:
        safe_path, leaf_stat = inspect_unlinked_host_path(path, allow_missing=False)
    except FileNotFoundError as exc:
        raise TeamTemplateError(t("team_template.not_found", locale=locale, path=path)) from exc
    except (OSError, ValueError) as exc:
        raise TeamTemplateError(
            t("team_template.refused", locale=locale, path=path, detail=exc)
        ) from exc
    if leaf_stat is None or not stat.S_ISREG(leaf_stat.st_mode):
        raise TeamTemplateError(t("team_template.not_regular", locale=locale, path=safe_path))
    if leaf_stat.st_size > _TEAM_TEMPLATE_MAX_BYTES:
        raise TeamTemplateError(
            t(
                "team_template.exceeds_limit",
                locale=locale,
                path=safe_path,
                limit=_TEAM_TEMPLATE_MAX_BYTES,
            )
        )
    resolved = safe_path.resolve()
    try:
        with safe_path.open("rb") as fh:
            raw_bytes = fh.read(_TEAM_TEMPLATE_MAX_BYTES + 1)
        if len(raw_bytes) > _TEAM_TEMPLATE_MAX_BYTES:
            raise TeamTemplateError(
                t(
                    "team_template.exceeds_limit",
                    locale=locale,
                    path=safe_path,
                    limit=_TEAM_TEMPLATE_MAX_BYTES,
                )
            )
        raw_text = raw_bytes.decode("utf-8-sig")
        assert_unique_yaml_mapping_keys(raw_text)
        decoded = yaml.safe_load(raw_text)
    except TeamTemplateError:
        raise
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise TeamTemplateError(
            t("team_template.read_failed", locale=locale, path=resolved, detail=exc)
        ) from exc

    if not isinstance(decoded, dict):
        raise TeamTemplateError(t("team_template.must_be_mapping", locale=locale, path=resolved))

    try:
        template = TeamTemplate.model_validate(decoded)
        vault_overrides = template.vault_config_values()
        if vault_overrides:
            VaultConfig.model_validate(vault_overrides)
    except (ValidationError, ValueError, TypeError) as exc:
        detail = describe_config_error(exc) if isinstance(exc, ValidationError) else str(exc)
        raise TeamTemplateError(
            t("team_template.invalid", locale=locale, path=resolved, detail=detail)
        ) from exc
    return template
