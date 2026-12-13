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
"""Vault-content sandboxing re-exports for MCP tool responses.

The pure implementation lives in :mod:`datacron.core.sandbox` so non-MCP
modules can share the exact escaping and framing helpers without depending on
``datacron.mcp``.
"""

from __future__ import annotations

from datacron.core.sandbox import (
    ESCAPE_PREFIX,
    ESCAPE_SUFFIX,
    PAGE_BOUNDARY_CONTEXT_CHARS,
    VAULT_CONTENT_CLOSE,
    VAULT_CONTENT_NOTICE,
    boundary_context,
    escape_suspicious,
    sanitize_metadata_value,
    sanitize_payload_strings,
    wrap_vault_content,
)

_escape_suspicious = escape_suspicious

__all__ = [
    "ESCAPE_PREFIX",
    "ESCAPE_SUFFIX",
    "PAGE_BOUNDARY_CONTEXT_CHARS",
    "VAULT_CONTENT_CLOSE",
    "VAULT_CONTENT_NOTICE",
    "boundary_context",
    "sanitize_metadata_value",
    "sanitize_payload_strings",
    "wrap_vault_content",
]
