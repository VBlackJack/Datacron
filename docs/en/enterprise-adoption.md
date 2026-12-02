# Enterprise adoption guide

**English** | [Français](../fr/enterprise-adoption.md)

This guide explains how engineering, security, and platform teams deploy Datacron in an organization without leaking confidential notes, overloading workstations, or altering existing Markdown repositories.

## Local-first security and zero-cloud boundary

Datacron runs as a single local stdio MCP server with no outbound telemetry, no remote database, and no background network service:

- **Fail-closed read and write allowlists**: `DATACRON_READ_PATHS` and `DATACRON_WRITE_PATHS` confine every tool to explicit folders. `excluded_folders` hides sensitive directories from search, listings, and `get_note`.
- **Certified read-only mode (`DATACRON_READ_ONLY=true`)**: removes every mutating MCP tool from registration at startup, suited for audit and documentation-discovery rollouts.
- **Locked enterprise system policy (`policy.yaml`)**: administrators can provision a read-only OS-level policy file (`/etc/datacron/policy.yaml` on Linux, `/Library/Application Support/Datacron/policy.yaml` on macOS, `%ProgramData%\Datacron\policy.yaml` resolved via Win32 `GetSystemWindowsDirectoryW` and HKLM `ProgramData` on Windows while ignoring user `PROGRAMDATA`/`SYSTEMDRIVE`) and optionally overlay `DATACRON_POLICY_FILE` (merged taking the strictest security ceiling per field) to enforce non-overridable limits across `Settings.model_copy`, MCP, Companion, `setup`, `glossary import`, `compact-memory`, and `migrate-memory` (`force_read_only`, `forbid_disable_secret_redaction`, `required_redact_secrets`, `require_strict_durability`, `block_secret_writes`, `allowed_tool_profiles`, `allowed_write_roots` including `runbook_capture`, and validated `extra_secret_redaction_patterns`). Malformed files, catastrophic regexes, or symlinked path components along any ancestor fail closed. Validate or inspect policies with `datacron policy validate <file>`, `datacron policy show`, and `datacron policy schema`.
- **Retrieval secret redaction and write guard**: credentials and key-value secrets matched by `SecretRedactor` (including AWS/GCP/GitHub/OpenAI/Anthropic/HashiCorp Vault/npm/PyPI tokens, Slack webhooks, PEM keys, Azure Storage keys, Markdown-formatted labels, and YAML block scalars) are replaced with `[REDACTED]` in `search_text`, `search_regex`, `get_note`, `recall`, and `scan-secrets` / `check` outputs, without altering files on disk. Enable `DATACRON_BLOCK_SECRET_WRITES=true` or set `block_secret_writes: true` in `policy.yaml` to reject single-note writes (journaled or not), `apply_organization_manifest` commits, and `runbook_capture` (`source` included) when the resulting note holds a high-confidence credential it did not already hold (a manifest payload is the exception: it is checked whole, so any credential it contains refuses the commit; assembly across writes, deletions included, is refused; secrets already in a note do not block later writes; placeholders and prose labels are ignored).
- **Compare-and-swap durability (`DATACRON_DURABILITY=strict`)**: mutations verify the file hash before writing, journal every change into `.datacron/oplog/`, and store exact history blobs in `.datacron/history/`.

See [Security boundary](security-boundary.md) and [Operational health and durability](operational-health.md) for the full contract.

## Recommended deployment profiles

Pick the topology and preset that match the team's governance posture:

| Scenario | Recommended topology | Setup command |
|---|---|---|
| Documentation discovery pilot (read-only) | Single-Vault or Dual-Vault, zero sidecar edits inside shared docs | `datacron setup --vault /path/vault --preset enterprise-readonly --client all --yes` |
| Engineering team sharing Git-tracked runbooks | Shared docs/runbooks root + strict durability + `runbook_capture` | `datacron setup --vault /path/vault --preset team-runbook --client all --yes` |
| Individual developer with shared corp repo + private notes | Dual-Vault (`--vault /path/corp-docs --memory-vault /path/private-memory`) | `datacron setup --vault /path/corp-docs --memory-vault /path/private-memory --enable-write --durability strict --yes` |

Zero-convention vaults (no `.datacron/VAULT.yaml`) are supported out of the box: `datacron status` counts notes read-only, `datacron reorganize --dry-run --freshness-days 30` reports review freshness, and `remember` writes dated notes directly inside the first admitted directory in `DATACRON_WRITE_PATHS`.

On Windows, the graphical installer (`Datacron-Setup.exe`) also exposes the `enterprise-readonly` and `team-runbook` presets both interactively and in unattended mode (`/PRESET=enterprise-readonly` or `/PRESET=team-runbook`).

### Shareable team templates (`--from-template`) and glossaries

Standardize onboarding across workstations by versioning a YAML team template in Git (`datacron setup --vault C:\path\vault --from-template team-template.yaml --client all --yes`):

```yaml
template_version: 1
name: Core Operations
preset: team-runbook
excluded_folders:
  - .git
  - _archive
  - _scratch
archive_tags:
  - status/retired
query_expansion:
  slo:
    - service level objective
organization:
  scope: _memory
  tags:
    placement_namespace: kind
  rules:
    - tag: kind/runbook
      folder: _memory/runbooks
      review_after_days: 60
```

Internal acronyms, multi-word phrases, hyphenated expressions, diacritic variants, and bilingual domain terms can also be imported incrementally from CSV (with or without UTF-8 BOM), YAML, or JSON files under strict string validation and CAS protection into `query_expansion`. Team templates reject contradictory options (`read_only` combined with `enable_write` or conflicting presets) and can be validated in CI before rollout (`datacron template validate <file>` and `datacron template schema`), while `datacron setup --single-vault` cleanly reverts a Dual-Vault installation back to Single-Vault:

```powershell
datacron glossary import .\glossary.csv --vault C:\path\to\vault --dry-run
datacron glossary import .\glossary.csv --vault C:\path\to\vault
datacron template validate .\team-template.yaml --json
datacron policy validate .\policy.yaml --json
```

## Fast evaluation and fleet diagnostics

Validate Datacron safely in 90 seconds before wiring a production repository, then audit every workstation or CI repository read-only:

```powershell
# 1. Run a self-contained 4-step sandbox walkthrough (writes, redaction, audit, revert)
datacron demo

# 2. Verify workstation health, boundaries, index, policy (reports system_policy error cleanly even on invalid policy.yaml), and client instructions read-only
datacron doctor --vault C:\path\to\vault --json

# 3. Write an anonymized diagnostic support bundle (scrubs secrets, extra vaults, runbook_folder, policy/ripgrep/root paths, and actor IDs atomically)
datacron doctor --vault C:\path\to\vault --support-bundle support-bundle.json

# 4. Scan for exposed secrets or run the unified CI quality gate (fail-closed scan_errors -> exit 1; RFC 3986 encoded SARIF 2.1.0 URIs)
datacron scan-secrets --vault C:\path\to\vault --format sarif
datacron check --vault C:\path\to\vault --format sarif --fail-on-secrets --fail-on-stale --fail-on-broken-links

# 5. Measure local adoption, vault_config_valid/index_error health, admitted audit counts, and journal chain_verified (zero telemetry)
datacron stats --vault C:\path\to\vault --json

# 6. Export sanitized audit trails read-only (admitted paths only, redacted secrets & request_key_hash, inclusive --until YYYY-MM-DD UTC, v1/v2 chain_verified, formula-safe CSV, atomic write)
datacron audit export --vault C:\path\to\vault --format csv --output audit-trail.csv
```

Datacron Companion (`datacron companion`) also includes a **Diagnostics** (`Doctor`) view with a **Stats & Governance** panel (`GET /api/stats`) and direct **Export Audit (JSON/CSV)** buttons in the **History & Audit** tab.

## Governance, freshness, and point-in-time auditability

Teams maintain living knowledge reliably over time by combining three primitives:

- **Per-type review windows (`review_after_days`)**: `search_text`, `recall`, `session_context`, and `get_note` attach a structured `freshness` verdict (`fresh`, `stale`, `unverified`, `invalid`) so outdated procedures are re-verified before reuse.
- **Point-in-time reads (`get_note(as_of=...)`)**: inspect what a note contained on a given UTC date or timestamp using `.datacron/history/` (with ULID isolation across reused paths, deleted-note recovery reads, inline `#tag` retention, and live-note fallback for the current version), preserving the same redaction, confinement, and sandbox wrapping as live reads.
- **Human supervision (`datacron companion`)**: review unreviewed changes per actor, inspect unified diffs, or execute a one-click atomic revert back to the exact prior bytes.

## Reusable team instruction snippet

Teams rolling out MCP client instructions can adapt this generic block into their project or workstation instruction file:

```markdown
## Knowledge vault rules (Datacron)
- Search before answering (`search_text`, `recall`, or `list_notes`), then read full sources with `get_note`.
- When `freshness` reports `stale`, `unverified`, or `invalid`, verify the primary source before relying on it and update `last_verified`.
- Keep confirmed facts and runbook updates inside approved folders; never persist secrets or unverified assumptions.
- Use `get_note(as_of=...)` when investigating past incidents or checking historical states.
```

## See also

- [Installation and configuration guide](setup.md)
- [User guide](user-guide.md)
- [Runbooks](runbooks.md)
- [Security boundary](security-boundary.md)
