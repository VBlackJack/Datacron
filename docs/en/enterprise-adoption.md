# Enterprise adoption guide

**English** | [Français](../fr/enterprise-adoption.md)

This guide explains how engineering, security, and platform teams deploy Datacron in an organization without leaking confidential notes, overloading workstations, or altering existing Markdown repositories.

## Local-first security and zero-cloud boundary

Datacron runs as a single local stdio MCP server with no outbound telemetry, no remote database, and no background network service:

- **Fail-closed read and write allowlists**: `DATACRON_READ_PATHS` and `DATACRON_WRITE_PATHS` confine every tool to explicit folders. `excluded_folders` hides sensitive directories from search, listings, and `get_note`.
- **Certified read-only mode (`DATACRON_READ_ONLY=true`)**: removes every mutating MCP tool from registration at startup, suited for audit and documentation-discovery rollouts.
- **Locked enterprise system policy (`policy.yaml`)**: an administrator places a policy file in a machine-wide folder:
  - Windows: `%ProgramData%\Datacron\policy.yaml` (Datacron locates the real ProgramData folder itself; user environment variables cannot redirect it)
  - macOS: `/Library/Application Support/Datacron/policy.yaml`
  - Linux: `/etc/datacron/policy.yaml`

  Protect the file and its folder so that only administrators can change them: Datacron reads the file but does not check who owns it. `DATACRON_POLICY_FILE` can name a second policy file; when both exist, the strictest value of each field wins.

  The policy sets ceilings that no user setting can relax: `force_read_only`, `forbid_disable_secret_redaction`, `required_redact_secrets`, `require_strict_durability`, `block_secret_writes`, `allowed_tool_profiles`, `allowed_write_roots` (which also bounds `runbook_capture`), and `extra_secret_redaction_patterns`. They apply to the MCP server, the Companion, `setup`, `glossary import`, `compact-memory` and `migrate-memory`. Datacron refuses to start with a policy file that is malformed, holds an unsafe regular expression, or sits behind a symbolic link, rather than ignore it. Check a file before deploying it with `datacron policy validate <file>`; `datacron policy show` prints the active policy and `datacron policy schema` its JSON Schema.
- **Secret redaction**: likely credentials (cloud and API tokens, webhooks, private keys, and `key: value` secrets) are replaced with `[REDACTED]` in the output of `search_text`, `search_regex`, `get_note`, `recall`, `scan-secrets` and `check`. Files on disk are not changed.
- **Secret write guard (opt-in)**: with `DATACRON_BLOCK_SECRET_WRITES=true`, or `block_secret_writes: true` in `policy.yaml`, a write is refused when the note it produces holds a high-confidence credential that the note did not hold before. Secrets already in a note do not block later writes, and placeholders are ignored. Edge cases (organization manifests, `runbook_capture`) are listed in the security boundary.
- **Exact history and audit**: every change Datacron makes to an existing note keeps the previous bytes in `.datacron/history/` (with the default `history_mode: full`, for `history_retention_days`) and is recorded in `.datacron/oplog/`. A write is refused if the note changed since the caller's `expected_hash` (required for preamble edits) or since Datacron's last recorded write. Edits made outside Datacron are not recorded. `DATACRON_DURABILITY=strict` adds one guarantee: writes are refused when the file system cannot confirm a durable directory flush.

See [Security boundary](security-boundary.md) for the complete rules and [Operational health and durability](operational-health.md) for durability and read-only mode.

## Recommended deployment profiles

Pick the topology and preset that match the team's governance posture:

| Scenario | Recommended topology | Setup command |
|---|---|---|
| Documentation discovery pilot (read-only) | Dual-Vault with `--scope user`, so the shared docs folder is not modified (Single-Vault adds `.datacron/` to it, and the default `--scope both` writes client config files into it) | `datacron setup --vault /path/docs --memory-vault /path/datacron-memory --preset enterprise-readonly --client all --scope user --yes` |
| Engineering team sharing Git-tracked runbooks | Shared docs/runbooks root + strict durability + `runbook_capture` (in Single-Vault mode setup adds `.datacron/`, `_memory/`, `_drafts/`, `_journal/` and `_runbooks/` to that root) | `datacron setup --vault /path/vault --preset team-runbook --client all --yes` |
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

A glossary import rewrites `VAULT.yaml` without its comments. When the file holds any, it is first
copied beside it as `VAULT.yaml.datacron-backup` (later copies get a date) and the command names the
copy (`previous_copy` with `--json`). `--dry-run` writes nothing, and an import that changes nothing
leaves the file as it is.

## Fast evaluation and fleet diagnostics

Try Datacron safely before wiring a production repository, then check every workstation or CI repository read-only:

```powershell
# 1. Run a 4-step walkthrough in a temporary sample vault (write, redaction, audit, revert), deleted afterwards
datacron demo

# 2. Check vault, index, write boundaries, system policy and client instructions, read-only
#    (an invalid policy.yaml is reported as an error, not a crash)
datacron doctor --vault C:\path\to\vault --json

# 3. Write a support bundle to attach to a ticket: secrets are redacted, local roots and the
#    user name become placeholders, other paths and actor names become short hashes, and no
#    note content is included
datacron doctor --vault C:\path\to\vault --support-bundle support-bundle.json

# 4. Scan for exposed secrets, or run all CI checks (exit code 1 when a gate fails or a note cannot be read)
datacron scan-secrets --vault C:\path\to\vault --format sarif
datacron check --vault C:\path\to\vault --format sarif --strict

# 5. Local adoption, freshness and audit-chain metrics (nothing is sent anywhere)
datacron stats --vault C:\path\to\vault --json

# 6. Export the audit trail for a compliance review (no note content, secrets redacted, CSV safe to open in a spreadsheet)
datacron audit export --vault C:\path\to\vault --format csv --output audit-trail.csv
```

The support bundle is pseudonymized rather than anonymous: its tags are pseudonymized with a
random key generated for each bundle and never written to it. Tags are comparable only inside
one bundle: a reader cannot confirm a guessed path, and path, actor and vault identifiers
cannot be matched across two bundles. The Datacron version, platform, Python version and note
counts stay in clear. Review it before sharing it outside your organization.

Datacron Companion (`datacron companion`) shows the same diagnostics in its **Diagnostics** tab: one verdict, then **What to do**, which names the page and button to use when the panel can do the repair and gives a command otherwise, and the passed checks in a closed list. The tab also shows the installed version, a link to the latest one and a **Figures of this vault** panel. The Companion offers **Export Audit (JSON)** and **Export Audit (CSV)** buttons in the **History & Audit** tab. For Claude Desktop and Cursor, the panel shows the memory protocol check as **To do by hand**, because Datacron cannot check the line you paste yourself; `datacron doctor` can still show that check as passed.

## Governance, freshness, and point-in-time auditability

Teams maintain living knowledge reliably over time by combining three primitives:

- **Per-type review windows (`review_after_days`)**: `search_text`, `recall`, `session_context`, and `get_note` attach a structured `freshness` verdict (`fresh`, `stale`, `unverified`, `invalid`) so outdated procedures are re-verified before reuse.
- **Point-in-time reads (`get_note(as_of=...)`)**: inspect what a note contained on a given UTC date or timestamp using `.datacron/history/` (with ULID isolation across reused paths, deleted-note recovery reads, inline `#tag` retention, and live-note fallback for the current version), preserving the same redaction, confinement, and sandbox wrapping as live reads.
- **Human supervision (`datacron companion`)**: review unreviewed changes per author, read the text of each change (the unified diff is under **Technical details**), and use **Restore the earlier text**, which asks for a confirmation and puts back the exact prior bytes.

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
