# Enterprise adoption guide

**English** | [Français](../fr/enterprise-adoption.md)

This guide explains how engineering, security, and platform teams deploy Datacron in an organization without leaking confidential notes, overloading workstations, or altering existing Markdown repositories.

## Local-first security and zero-cloud boundary

Datacron runs as a single local stdio MCP server with no outbound telemetry, no remote database, and no background network service:

- **Fail-closed read and write allowlists**: `DATACRON_READ_PATHS` and `DATACRON_WRITE_PATHS` confine every tool to explicit folders. `excluded_folders` hides sensitive directories from search, listings, and `get_note`.
- **Certified read-only mode (`DATACRON_READ_ONLY=true`)**: removes every mutating MCP tool from registration at startup, suited for audit and documentation-discovery rollouts.
- **Retrieval secret redaction**: credentials and key-value secrets matched by `SecretRedactor` are replaced with `[REDACTED]` in `search_text`, `search_regex`, `get_note`, and `recall`, without altering files on disk.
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

## Fast evaluation and fleet diagnostics

Validate Datacron safely in 90 seconds before wiring a production repository, then audit every workstation read-only:

```powershell
# 1. Run a self-contained 4-step sandbox walkthrough (writes, redaction, audit, revert)
datacron demo

# 2. Verify workstation health, boundaries, index, and client instructions read-only
datacron doctor --vault C:\path\to\vault --json

# 3. Export sanitized audit trails (JSON or CSV, zero note body content)
datacron audit export --vault C:\path\to\vault --format csv --output audit-trail.csv
```

## Governance, freshness, and point-in-time auditability

Teams maintain living knowledge reliably over time by combining three primitives:

- **Per-type review windows (`review_after_days`)**: `search_text`, `recall`, `session_context`, and `get_note` attach a structured `freshness` verdict (`fresh`, `stale`, `unverified`, `invalid`) so outdated procedures are re-verified before reuse.
- **Point-in-time reads (`get_note(as_of=...)`)**: inspect what a note contained on a given UTC date or timestamp using `.datacron/history/`, preserving the same redaction, confinement, and sandbox wrapping as live reads.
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
