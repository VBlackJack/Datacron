---
title: Datacron - Public Vault and MCP Server Contract
verified: 2026-09-20
tested_on: "Datacron MCP stdio / mcp 2.3.0 / Python 3.11.15"
---

# Datacron - Public Vault and MCP Server Contract

**English** | [Français](../fr/spec.md)

> **Status**: Spec v2.0 - normative for the implementation delivered by this version
> **Date**: 2026-08-30
> **Replaces**: v1.1 (2026-05-17)
> **License**: [Apache 2.0](../../LICENSE)
> **Scope**: This document defines Datacron's observable formats, invariants, and surfaces.
> Design decisions and ADRs remain in [architecture.md](architecture.md).

The words "must", "must not", and "never" express contracts of the current implementation.
This document describes no future or aspirational behavior.

---

## 1. Vault reads and zero migration

Datacron accepts any folder containing Markdown files without requiring a migration, folder
structure, or frontmatter. Existing notes are not normalized or rewritten during reads or
indexing.

- YAML frontmatter is optional. When present and valid, Datacron parses it.
- A leading UTF-8 BOM does not hide otherwise valid YAML frontmatter. It remains part of the raw
  bytes used for freshness hashing and, when no frontmatter is present, part of the Markdown body.
- The title comes from the `title` field, then the first non-empty H1, then the filename.
- Missing or invalid dates come from filesystem timestamps.
- Valid hashtags come from frontmatter and the Markdown body, excluding inline and fenced code.
- A note without a frontmatter identifier receives a deterministic ULID. It is kept in the
  sidecar when that sidecar is writable; in read-only mode, the same ULID is derived without a
  write. That identifier is not injected into the note.
- Invalid YAML frontmatter does not prevent a read: the whole file is treated as the Markdown
  body with empty metadata.

The Markdown vault remains the source of truth. The index and other sidecar data are derived or
operational data.

---

## 2. `.datacron/` sidecar and `VAULT.yaml`

The sidecar is located at the vault root. Its elements are created during initialization or on
demand, so each subdirectory is not guaranteed to exist before the feature that uses it.

| Path | Observable contract |
|---|---|
| `.datacron/VAULT.yaml` | Vault metadata and read settings |
| `.datacron/index/datacron.db` | SQLite FTS5 index, chunks, and index metadata |
| `.datacron/ulids.json` | Stable identifiers for notes without a frontmatter `id` |
| `.datacron/history/<sha256>` | Content-addressed prior bytes in `full` history mode |
| `.datacron/oplog/operations.jsonl` | JSONL journal of committed writes |
| `.datacron/oplog/pending/` | Recoverable manifests for in-progress writes |
| `.datacron/oplog/batches/` | Prepared payloads and `pending`/`committed` receipts for recoverable organization batches |
| `.datacron/locks/` | Local advisory locks created during writes |
| `.datacron/scrubber/` | Integrity checkpoint and canaries |
| `.datacron/companion/review-state.json` | Companion Memory Inbox reviewed marks (max 10,000, CAS-protected) |
| `.datacron/logs/` | Vault-local directory created by initialization but not selected for runtime logs by default |

Runtime logs default to `~/.datacron/logs`; `DATACRON_LOG_DIR` can select another location.

`VAULT.yaml` accepts, among others, `datacron_version`, `vault_id`, `created`, `encoding`,
`line_endings`, `history_retention_days`, `history_mode`, `folders`, `excluded_folders`,
`excluded_files`, `archive_tags`, `query_expansion`, `organization`, and `runbooks`. `line_endings` is `lf` or `crlf`; `history_mode` is
`full` or `redacted`. `datacron_version` is a provenance stamp for the build that wrote the file,
not a format compatibility gate. A `read_only` key in this file protects nothing: Datacron refuses
to set it to `true`, and Diagnostics reports a file that already holds `read_only: true` while
read-only mode is not really on. Use `datacron setup --read-only`, which sets `DATACRON_READ_ONLY`
in the entry of each assistant, or `force_read_only` in `policy.yaml`. The same variable set on the
user account is not enough: an assistant may start Datacron without passing it on.

The `folders` mapping is loaded as configuration metadata. It defines neither a state machine nor
write boundaries. Write boundaries come exclusively from `DATACRON_WRITE_PATHS`.

The `organization` block is optional; a vault that does not declare it is unaffected. It holds
a scope and rules binding a frontmatter tag to a folder, with an optional naming template and
size ceiling. It changes neither write boundaries nor note admission: it exists only to measure
the gap between the vault and the organization it declares. Full schema, naming templates, and
report contract: [Vault organization](organization.md).

---

## 3. Memory frontmatter and lifecycle

`create_note_ai` writes a new Markdown note with the following fields. Optional fields remain
absent until given a value.

| Field | Observable contract |
|---|---|
| `id` | Canonical 26-character ULID |
| `title` | Non-empty title provided at creation |
| `created`, `updated` | ISO 8601 datetimes generated at creation; `updated` changes on a frontmatter update |
| `origin` | `ai`, `human`, or `merged` |
| `confidence` | `high`, `medium`, `low`, or `needs_verification` |
| `last_verified` | Supplied value; otherwise absent for origin `ai`, the current UTC date for `human` and `merged` |
| `supersedes` | List of identifiers for fully replaced notes, empty by default |
| `rejected` | Optional list of at most 16 entries in `option -- reason` format |
| `tags` | List of tags supplied at creation |
| `valid_from` | Optional ISO date, validated but with no direct effect on current ranking |
| `invalid_at` | Optional ISO 8601 UTC datetime; the note becomes historical in default ranking |
| `invalidated_by` | Optional validated ULID, retained as provenance with no direct effect on current ranking |
| `archived` | Optional boolean; a true value demotes the note in default ranking the way an archive tag does |

Every `create_note_ai` or `create_exact` creation requires a canonical Crockford ULID. To replace
or move an existing note, the manifest also accepts its bounded historical identifier of 26
uppercase alphanumeric characters, but requires it to be preserved exactly in the result: this
channel never migrates an identity.

`set_frontmatter` can change `origin`, `confidence`, `last_verified`, `supersedes`, `rejected`,
`valid_from`, `invalid_at`, `invalidated_by`, `archived`, and `last_id`; it also updates `updated`
and preserves the Markdown body. `archived` takes a boolean and requires `expected_hash`, because
it changes how every later search ranks the note. An empty `rejected` list removes that key. Every unknown frontmatter key is
preserved during serialization.

`last_id` requires CAS and cannot decrease. See [note section operations](note-sections.md)
for counter migration, exact heading reads, and previewed moves within one note.

The observable temporal ranking is conservative:

- a note referenced by `supersedes`, or carrying `invalid_at`, is demoted by default;
- `include_superseded=true` disables this historical demotion;
- `confidence=low` and `confidence=needs_verification` apply a score penalty;
- `valid_from` and `invalidated_by` are validated and retained, but alone do not change
  eligibility or score.

`important: true` does not escalate any write policy. Its only current observable effect is a
`*` marker in the `datacron://vault/map` resource.

---

## 4. Wikilinks, tags, and resolution

Datacron recognizes these wikilink forms:

```markdown
[[target]]
[[target|display alias]]
[[target#Heading]]
[[target#^block-ref]]
```

The target, alias, heading, and block reference are extracted from the wikilink. A standalone
`^block-id` in the body is not indexed as a semantic reference.

Alias resolution follows three global tiers, in this order:

1. exact frontmatter `title` match;
2. filename match without `.md`;
3. match against a frontmatter `aliases` entry.

Ambiguity within the highest matching tier produces an unresolved target and a log; Datacron
never silently selects a note. `get_backlinks` also accepts a bare canonical ULID as a direct
target. The `@` prefix is not part of the resolution contract.

---

## 5. Chunk identifiers

Indexed chunks use a deterministic identifier:

```text
{note_id}::{header_slug_path}::{ordinal:04d}
```

`note_id` is the stable note ULID, `header_slug_path` is the slugged heading path, and `ordinal`
is a four-digit integer. Example:

```text
01HQXR7K9YZ8M2N3PQRSTV4WX5::architecture/chunking::0003
```

Identifier stability depends on indexed content and structure. The chunk freshness contract is
defined in section 15.

---

## 6. Path semantics

Vault folders encode no imposed business state. Datacron does not interpret `_drafts`,
`_journal`, or another folder as canonical, approved, or dangerous.

Setup proposes `_memory`, `_drafts`, and `_journal` as the common write allowlist when the user
enables write tools. This list is a setup default, not a format rule: explicit configuration can
authorize other vault subdirectories.

All read and write paths are resolved and confined to the vault. Symlinks or traversals escaping
the authorized roots are rejected.

---

## 7. Operation history and audit journal

Each committed write appends one ASCII JSON object per line to
`.datacron/oplog/operations.jsonl`. Format 2 records contain `prev_hash`, the SHA-256 of the
previous canonical JSON line, or `null` for the first line. Reads through `audit_query` verify
the full chain. Read-only consumers such as `datacron audit export` and `datacron stats` also inspect legacy format 1 journals without rewriting them and accurately report `chain_verified: false`. A legacy journal is durably migrated to format 2 before its next append.
The write path verifies only the part of the chain it reads: it establishes the baseline for a
note from the newest record naming that note, and chain-verifies every line from the tail down
to that record. A torn tail, a rewritten recent record and a journal cut off at its head all
refuse the write; damage older than that record is reported by `audit_query` rather than by the
write.

`operation_id` is a UUID v4 rendered as 32 hexadecimal characters. `note_id` remains a ULID. A
record also contains the UTC timestamp, operation, tool, path, before and after hashes, actor,
redacted parameters, and the `history_stored` flag.

The journal append is flushed and fsynced. `pending` manifests allow an interrupted operation to
finish or reconcile without duplicating an already committed record.

An organization batch prepares its payloads and histories before publishing its `pending`
receipt. Recovery invents no content: it rolls forward only while every path still has exactly
its expected before or after hash. Any third hash blocks every writer and appears in recovery
evidence until explicit intervention. Move sources are deleted after target creation and
replacement. The `committed` receipt retains the manifest hash, confirmation token, projected
report hash, and bounded hashes for every member; it retains no note payload.

---

## 8. Compatibility and format version

- A vault without Datacron frontmatter remains readable and indexable.
- Unknown frontmatter keys are preserved by supported writes.
- Raw Markdown, callouts, embeds, and other uninterpreted syntax are preserved as content. The
  specific indexed semantics are limited to headings, tags, and the wikilink forms described in
  this spec; standalone block identifiers are not resolved.
- `datacron_version` records the writing build and never blocks a vault read.
- This spec version is independent from the package CalVer.

| Spec version | Date | Change |
|---|---|---|
| 1.1 | 2026-05-17 | Previous overlay reference |
| 2.0 | 2026-07-21 | Observable contracts aligned with the `main` implementation |

---

## 9. MCP tool surface

In standard mode with writes effectively enabled, the server registers exactly the closed manifest described below (`DATACRON_TOOL_PROFILE=essential` registers 5 verbs instead, and when `runbooks` is declared inside a valid runbook vault `runbook_capture` is also offered). In
certified read-only mode (`DATACRON_READ_ONLY=true`), every mutating tool is removed and only
read, advisory, and operational tools remain exposed.

| Category | Tool | Observable contract |
|---|---|---|
| Read | `session_context` | Bounded session context and versioned common protocol; a registered subject's state note first. |
| Read | `prepare_follow_up` | Prepare sourced follow-up plans without writing. |
| Read | `get_follow_up` | Latest structured follow-up revisions with snapshot-bound pagination. |
| Read | `list_notes` | Paginated list, filterable by folder, tags, and top-level frontmatter |
| Read | `get_note` | Read by ULID, chunk ID, or path, in `full`, `chunk`, `map`, or `metadata` format, with optional `as_of` point-in-time reads (ULID-isolated, deleted notes, inline `#tags`); `heading_path` is a list or one string joined by `" / "`, and a path that matches nothing or several ancestries returns `heading_path_not_found` or `heading_path_ambiguous` with `candidates` |
| Read | `search_text` | FTS5 BM25 search weighting titles and heading trails, scoped by folder, tags, or frontmatter, attaching `freshness` verdicts when configured and temporal re-ranking |
| Read | `search_regex` | Ripgrep regex search with a bounded indexed fallback, filterable by glob |
| Read | `get_backlinks` | Chunks whose wikilinks target a ULID or resolved alias |
| Advisory | `contradiction_scan` | Deterministic candidates and a proposed write call; never writes |
| Operational | `get_health` | Freshness, integrity, checksum, durability, and invariant evidence |
| Write | `create_note_ai` | Creates a memory note without overwrite and returns placement and state-note guidance |
| Write | `append_journal` | Appends an entry under a heading of a note, after the heading's own content and before its first subsection; a missing heading is created as a level-2 section at the end of the note (`heading` is the text without `#`) |
| Write | `set_frontmatter` | Changes allowed lifecycle fields, the monotone `last_id` counter, and `updated` |
| Write | `patch_note_preamble` | Replaces or removes the preamble before the first recognized Markdown heading |
| Write | `patch_note_section` | Replaces content under an existing heading while preserving its heading line; refuses a section that contains subsections |
| Write | `delete_note_section` | Explicitly deletes an H2-H6 section and its subtree |
| Write | `rename_note_section` | Renames an H2-H6 heading without changing its content |
| Write | `move_note_section` | Previews or commits an exact subtree move within a note with mandatory CAS |
| Write | `revert_note` | Restores exact bytes from a content-addressed history version |
| Write | `apply_organization_manifest` | Validates and then applies a content-addressed organization bundle after exact confirmation |
| Operational | `get_write_progress` | Read-only multi-note receipts, conflicts and index progress. |
| Operational | `get_note_history` | Lists committed operation metadata for a note without reading prior bytes |
| Operational | `audit_query` | Filters the committed journal by time, tool, or note without changing it |

Note bodies and snippets returned to the client are confined, redacted according to the secret
policy, and sandbox-wrapped as untrusted content. Titles, paths, tags, and other retrieval
metadata are sanitized and redacted according to the same policy.

---

## 10. Write tools, allowlist, CAS, and history

Write tools are opt-in at the effect level:

- `DATACRON_READ_ONLY=true` removes them from the MCP surface;
- otherwise nine of the ten write tools are registered and an empty `DATACRON_WRITE_PATHS`
  allowlist makes every target unauthorized, with `policy/active` reporting writes as
  disabled; `apply_organization_manifest` is not registered at all unless writes are
  effectively enabled and the scope is the single-tenant vault scope, so the same gate also
  removes it under `strict` durability with no directory flush;
- each target must be inside the vault and below at least one allowlisted root;
- if `DATACRON_BLOCK_SECRET_WRITES=true` or `policy.yaml` `block_secret_writes: true`, a write whose resulting note contains a high-confidence credential that the note did not already contain is refused with `SecretWriteBlockedError`, `revert_note` included; secrets already stored in the note do not block later writes, and a secret cannot be assembled across writes, deletions included;
- the durability mode must permit the write.

Two path exceptions are internal to `apply_organization_manifest`. Every note source and target
must remain inside the intersection of the unchanged live `organization.scope`, the live
note-admission policy, and `DATACRON_WRITE_PATHS`. `.datacron/VAULT.yaml` may be replaced outside
that allowlist under exact CAS only when the top-level `organization` mapping is the sole semantic
difference; `organization.scope` itself remains unchanged in v1. Datacron may also derive one
exact-CAS `.datacron/ulids.json` member solely to move a sidecar key from a source to the target of
the same `move_replace_exact`; the manifest never supplies that payload freely.

Every note mutation supports compare-and-swap (CAS) through `expected_hash`.
`patch_note_preamble` always requires that hash; the other tools make it optional unless their
occurrence selector requires it. When supplied, a mismatching SHA-256 of the current bytes
rejects the write. Creation always refuses to overwrite an existing file.

When a mutation targets an existing note, it stores the prior bytes by SHA-256 in
`history_mode=full`. Every committed mutation writes a pending manifest, atomically replaces or
creates the note, appends the chained journal, then removes the manifest. `redacted` mode retains
hashes and the journal but not prior bytes, so `revert_note` cannot read a historical version.
Switching a vault from `full` to `redacted` stops new bytes being stored and leaves the ones
already on disk alone: the retention sweep does nothing while history is disabled. Removing
those versions is a deliberate act, not a side effect of the next write.
`get_note_history` marks each operation with `restore_available`, saying whether the prior
bytes its `before_hash` names are still on disk. `history_stored` only records what was
stored when the write committed, so on its own it would offer restore points retention has
since deleted. Queried by path, it also reads false for a version recorded for an earlier note
at that path: `revert_note` restores only versions of the note currently there since it arrived.
Retention defaults to 1278 days, forty-two months, and is configurable through
`history_retention_days`. The default is long because retention decides when the only
stored copy of a previous version is deleted, and a subject can be left untouched for
months and then resumed. The sweep that applies it reads back to its cutoff, so a long
window costs a read of that window, throttled to once every thirty seconds of sustained
writing.

After a successful MCP write, Datacron refreshes the written note in the index synchronously. The response carries
`indexed: true` only after that reconciliation.

`apply_organization_manifest` is the only public multi-file mutator. Its absolute
`manifest_path` identifies a local bundle outside the vault: `manifest.json` references only
sibling files under `payloads/` by SHA-256. A manifest declares at least one exact note operation
and/or one exact `organization` configuration replacement; neither category is required when the
other is present. Effect-free `validate` mode strictly checks sizes, hashes, paths, CAS, identities
and aliases, organization scope, the only permitted `VAULT.yaml` change, and the projected planner
report. It returns a token that signs all those preconditions without exposing content. The scope
digest covers every admitted Markdown note inside `organization.scope` and the exact identity
sidecar pre-state; the exact configuration pre-hash is bound separately. Unrelated note bytes
outside that scope are not part of the token. `apply` mode requires that exact token, reloads and
revalidates the bundle under the global mutation lock, and accepts only `create_exact`,
`replace_exact`, `move_replace_exact`, plus exact CAS replacement of `.datacron/VAULT.yaml` where
only the top-level `organization` mapping may change semantically and `organization.scope` remains
unchanged. A `replace_exact` source without a frontmatter `id` is accepted when the ULID sidecar maps its
exact path to the identity the manifest names and the payload writes that `id` into
frontmatter; any other sidecar state, absent, a different id, a differing case or a
non-normalized key, is refused with `source_identity_invalid`. A `move_replace_exact` source
must carry the expected `id` in frontmatter. If a move also has a redundant `ulids.json` entry,
Datacron derives its key migration as an internal member. It may also remove an obsolete case
collision only when the live inventory mechanically proves the exact key and unclaimed ID.
Validate mode exposes the canonicalization count and content-free SHA-256; the token, journal, and
durable receipt bind the exact evidence used by recovery and index cleanup.

`validate` already refuses the bundle unless `history_mode` is `full`; no executable token is
issued when prior bytes could not be retained.

The batch is crash-recoverable and every file replacement is atomic. It does not promise that
several paths become visible at the same instant. Every other Datacron client and server must
therefore be stopped during this maintenance window. A fresh success performs exactly one index
reconcile and invalidates the alias cache; the final planner-report hash must equal the projected
hash. A retry of the same validated manifest returns the durable receipt without rewriting notes.
`operation_count` counts declared operations and the config member;
`derived_operation_count` and `identity_sidecar_replaced` expose any internal member;
`identity_sidecar_case_canonicalization_count` and its SHA-256 bound case cleanup.
`total_payload_bytes` describes the external bundle payloads. After durable commit, a reconcile
failure or differing planner oracle returns `committed_index_incomplete` or
`committed_report_mismatch`, respectively, with `already_committed: true|false` depending on replay;
it is never reported as though no mutation occurred.
`validate` consults the durable receipt first: a manifest already committed returns
`status: already_committed` with its receipt's `confirmation_token`. When the receipt's notes have
changed since (a move undone by hand, a later edit), both modes refuse with the error code
`manifest_already_committed_state_diverged`: nothing is corrupt and no recovery is needed; plan a new
manifest from the current vault instead of replaying this one.

---

## 11. Read allowlist

`DATACRON_READ_PATHS` is a list of absolute roots after expansion and resolution. In an
environment variable, entries are separated by the OS path separator.

- If the list is empty, `DATACRON_VAULT_ROOT` is the implicit read boundary.
- If the list is non-empty, the server refuses to start unless the served vault is contained in
  an allowed root.
- After startup, every read remains confined to the served vault; an escaping traversal or
  symlink is rejected.

The read allowlist grants no write permission.

---

## 12. Supported MCP clients

Setup knows exactly nine client identifiers. `user` scope is available for all nine;
`project` scope is written only when a project path is defined for that client.

| CLI ID | Display name | Configuration scopes | Format |
|---|---|---|---|
| `claude-desktop` | Claude Desktop | `user` | JSON `mcpServers` |
| `claude-code` | Claude Code | `user`, `project` | JSON `mcpServers` |
| `cursor` | Cursor | `user`, `project` | JSON `mcpServers` |
| `gemini-cli` | Gemini CLI | `user`, `project` | JSON `mcpServers` |
| `antigravity` | Antigravity | `user`, `project` | JSON `mcpServers` |
| `lmstudio` | LM Studio | `user` | JSON `mcpServers` |
| `codex-cli` | Codex CLI | `user`, `project` | TOML |
| `windsurf` | Windsurf | `user` | JSON `mcpServers` |
| `vscode` | VS Code | `user`, `project` | JSON `servers` |

Discovery is best-effort. For Antigravity, it requires the live
`~/.gemini/antigravity` profile directory; `antigravity-ide` and `antigravity-backup` do not
count. Antigravity project scope targets `<project>/.agents/mcp_config.json`; user scope targets
`~/.gemini/config/mcp_config.json`. An empty JSON file is treated as absent configuration.
Installation and unregistration change only the `datacron` entry and preserve other servers.

LM Studio discovery requires the real `~/.lmstudio` profile directory. Its only target is
the user configuration `~/.lmstudio/mcp.json`; no project target is defined. LM Studio is
excluded from `datacron protocol install` because no global instruction file is documented.

---

## 13. stdio transport

The exposed server transport is MCP over stdio. `datacron mcp serve` and the `datacron-mcp`
entry point start the Python MCP SDK v2 `MCPServer` loop (`mcp>=2.3.0,<3`) and stop when the client
disconnects or the process is interrupted.

The server opens no network listener, and the current CLI exposes no HTTP transport. A Python
installation configures the `datacron-mcp` executable without arguments; a frozen binary
configures its own executable with `mcp`, `serve` arguments. Both forms pass the vault
environment variables.

The same stdio server supports the final modern `2026-07-28` protocol and legacy
`2025-11-25` mode, with no separate installer flag. Real stdio tests cover both modes.
Datacron enables none of the SDK's HTTP transports.

An unknown tool and an absent resource return JSON-RPC error `-32602`. The server preserves
that tool contract by translating after the public `MCPServer.call_tool` lookup, without a
private manager. An internal resource failure is sanitized to `-32603`. Validation errors for a
known tool remain a tool result with the wire field `isError=true`. Datacron business exceptions and argument-validation errors carry the stable text payload
`{"error": {"type": ..., "message": ...}}`; a validation error has code `invalid_arguments` and lists
`fields`, `missing` and `unexpected` without echoing values. SDK/protocol errors remain distinct.

Push elicitation through `ctx.elicit()` requires a legacy `2025-11-25` session with a
back-channel. On `2026-07-28`, `contradiction_scan` does not attempt that push: it returns its
normal scan and leaves confirmation to a later explicit call. When the form is accepted but its
choices cannot build a proposal, the scan is returned with `elicitation_action=rejected` and the
reason in `elicitation_reason`.

Official references: [final MCP 2026-07-28 release](https://blog.modelcontextprotocol.io/posts/2026-07-28/)
and [what is new in the MCP Python SDK v2](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/whats-new.md).

---

## 14. `strict` and `best-effort` durability

`DATACRON_DURABILITY` accepts exactly `strict` or `best-effort`; the default is `best-effort`.
Directory-entry flush capability is probed on the vault backend.

| Mode | If directory flush is supported | If it is unsupported |
|---|---|---|
| `best-effort` | Policy-governed atomic mutation is allowed | Policy-governed mutation is allowed with an explicit warning |
| `strict` | Policy-governed atomic mutation is allowed | Policy-governed mutation is refused with `DurabilityUnavailableError` |

These rows cover mutations routed through `WritePolicy.ensure_writable`; local maintenance paths
that bypass that policy are outside this durability gate. Certified read-only mode always refuses
registered MCP mutations, regardless of durability mode, but local maintenance commands remain a
separate operator surface. `get_health` and `datacron://policy/active` expose the relevant effective
state.

---

## 15. Freshness contract

The observable freshness contract is `freshness-contract-v1`; its calculation details are
defined in [freshness-contract-v1.md](freshness-contract-v1.md).

- A write performed by a write tool refreshes the written note in the index before returning `indexed: true`.
- Before an index-backed read, Datacron attempts a serialized incremental repair with an `mtime`
  gate and `content_hash` authority. Sweeps are spaced 30 seconds apart by default. A policy
  that forbids index mutations performs no such repair.
- Between sweeps, a read can serve the current index; `get_health` provides exact state to
  diagnose drift after an out-of-band change. The sweep's walk decides note admission for
  every path it returns, and `list_notes` reuses it to count admitted notes without deciding
  admission a second time per indexed path. It is used only to confirm admission: a path the
  walk does not hold is still checked, so a note indexed by a targeted write since the sweep
  is counted. A note deleted outside Datacron between sweeps stays in `total` until the next
  one, which is the same window in which a search still returns hits for it. That walk
  decides admission from one resolution of each path: it holds both a file's path and its
  vault-relative spelling, and once the two agree, resolving the second could only return
  the first. A pair whose two sides disagree is resolved on both sides and must meet.
- A client-held `chunk_id` becomes stale if its parent note identity or `content_hash` no longer
  matches the index. `get_note(chunk_id)` then returns an explicit error requesting reindex and
  retry; it never silently serves a stale chunk.

A large offline change should be followed by `datacron index`. `datacron reindex` rebuilds the
index when a complete repair is required.

---

## 16. MCP resources

The server registers exactly three pull-only resources:

| URI | Type | Observable contract |
|---|---|---|
| `datacron://vault/map` | `text/markdown` | Lightweight tree with titles and tags, truncated to budget; `important: true` adds `*` |
| `datacron://vault/info` | `application/json` | Root folder name, initialization, note count, index path and statistics, and result limits; the vault root and `VAULT.yaml` are given relative and labelled with their root (`docs` or `memory`) rather than as host paths |
| `datacron://policy/active` | `application/json` | `read-only` or `read-write` mode, effective write-tool activation, and write allowlist |

`policy/active` returns empty lists for `auto-create`, `review-patch`, `dangerous`, and
`active_policies`. The L0-L5 trust engine is not exposed by the current server.

---

## 17. Documentation boundary and license

This spec is the reference for observable contracts. Internal topology, component choices, ADRs,
design security, and architectural limits are documented in [architecture.md](architecture.md);
they are not duplicated here.

This spec and the reference [Datacron](../../README.md) implementation are published under the
[Apache License, Version 2.0](../../LICENSE).


## Retrieval and write failure guarantees

`get_follow_up` returns `total`, `offset`, `next_offset`, `omitted`, and `snapshot_hash`.
Start at offset zero. Continue with `offset=next_offset` and
`expected_snapshot=snapshot_hash`, keeping `note_paths` and `include_closed` unchanged.
A changed requested note or filter returns `follow_up_snapshot_changed`; restart at zero.
A negative offset or one beyond `total` returns `follow_up_offset_invalid`.
A record that cannot fit returns `follow_up_record_too_large`: increase
`DATACRON_MAX_RESULT_TOKENS` or read the source with `get_note`. The budget covers the
complete serialized follow-up response. See [Memory discipline](memory-discipline.md).

Public structured tool errors mask detected secrets when the redaction policy is
`all` or `retrieval`; `log` and `off` do not enable retrieval masking. Error codes and
failure status remain available.

Search redaction examines undecorated source text. When it detects sensitive text, the
response uses the masked source excerpt without query highlighting; ordinary excerpts keep
highlighting. Physical chunk line coordinates account for frontmatter, LF/CRLF and UTF-8 BOM.
Reading by ULID validates the current file identity instead of trusting a stale path mapping.

Chunk and search masking also examines secret spans in the complete current parent note.
A fragment intersecting only part of a secret is concealed as `[REDACTED]`; independent public
chunks remain readable. Source bytes and hashes are unchanged. Search verifies each indexed
fragment against chunks recomputed from the live parent before applying its redaction context.
Unchanged fragments remain usable in read-only mode; unverifiable fragments cause a refusal.

`DATACRON_MAX_RESULT_TOKENS` bounds the serialized results array using the four-characters-per-token
estimate, including JSON escaping, result metadata and sandbox envelopes. The outer tool fields
and echoed query are separate. `token_count` still describes the indexed chunk, not the rendered
excerpt. Cropping or omitted results set `truncated_for_tokens=true`; cropped regex excerpts retain
the matching region when it fits. If metadata alone does not fit, fewer results are returned.

Answers say what they leave out. `limit_reached=true` means the search stopped at its limit,
so other matches may exist. `get_backlinks` returns `next_offset`: repeat the call with
`offset=next_offset` until it is null. `skipped_unreadable_notes` counts the notes the system
refused to open (locked by another program, for instance), so an empty result is then not proof
of absence. `index_repair_skipped=true` means another process held the index and the answer
comes from the index as it was before the latest edits; call again. `search_incomplete=true`, from
`search_regex` only, means one of the folders could not be searched to the end. The last three
fields appear only when they apply.

Regex `limit` counts resolved, admitted matches rather than raw frontmatter/file occurrences.
Large ripgrep frames are read progressively. `DATACRON_REGEX_MAX_FRAME_BYTES` (default 8 MiB)
bounds each JSON frame; exceeding it returns `error.code="regex_frame_too_large"` and terminates
the child process. Narrow the glob or deliberately increase that bound for trusted large inputs.

If an ordinary note write succeeds but index reconciliation fails, the MCP result is an error
with `error.code="committed_index_incomplete"`, `error.committed=true`, `error.indexed=false`,
`error.content_hash` (the committed bytes), and a diagnostic `error.correlation_id`.
**Do not repeat the mutation.** Re-read the note, diagnose/repair the index, and verify health.
The hash records this write, not a guarantee that no later writer changed the file.
Without `request_id`, a retry with the original expected hash is rejected by CAS; omitting
the hash can duplicate an append. Failures before a confirmed commit retain their existing
error contracts. Without `request_id`, cancellation or a lost transport response requires
checking the note/history before deciding what to do. With a stable `request_id`, retry the
exact same arguments to recover the receipt without repeating a committed edit. The receipt
only suppresses a write the note still holds: once the note has moved away from what the
receipt recorded, the call proceeds under CAS if it carries `expected_hash`, and is refused
otherwise. That is what lets a reverted write be made again under its original request id.


See [Reliability improvements](improvements.md) for request replay, targeted indexing, shared Markdown selection and quality gates.
