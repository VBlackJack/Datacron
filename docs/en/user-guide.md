---
title: User guide
verified: 2026-09-20
tested_on: "Datacron MCP stdio / mcp 2.3.0 / Python 3.11.15"
---

# User guide

**English** | [Français](../fr/user-guide.md)

This guide explains how to use Datacron day to day from Claude, once installation is done
(see the [Installation guide](setup.md)). Datacron is an MCP server that your client
(Claude Desktop, Claude Code, Codex, Gemini, etc.) queries, complemented by an optional local
graphical control panel (`datacron companion` on `127.0.0.1`). You work in natural
language, and your assistant calls the Datacron tools for you.

Looking for what to say to your assistant? Start with [Concrete requests](#concrete-requests),
then [Review and undo](#review-what-was-written-the-companion-memory-inbox).

## The mental model in one minute

Datacron gives your AI assistant a memory that lasts between conversations: it saves
decisions, people and project facts as plain Markdown notes on your computer, finds them when
you ask, and lets you see and undo everything it wrote.

Datacron indexes your notes folder and, instead of sending the whole vault into the context,
returns only the relevant notes or fragments (chunks) to Claude. Concretely:

- You ask a question or request an action on your notes.
- Claude picks the right Datacron tool (search, read, write...).
- Datacron returns a bounded result (limited count and token budget), wrapped in
  `<vault_content>...</vault_content>`, along with provenance metadata (`source_vault` and
  `writable`) indicating whether each note comes from the primary documentation vault, a
  dedicated Dual-Vault memory root (`DATACRON_MEMORY_ROOT`), or a read-only secondary vault
  mount (`DATACRON_EXTRA_READ_VAULTS`). `source_vault` is `docs`, `memory` or `extra`; an
  `extra` note also carries `source_mount`, the mount prefix that names it.
- When another Datacron writer holds the vault lock, a write tool refuses with the code
  `vault_lock_busy` and `retryable: true`: nothing was written, and the same call can be
  repeated a moment later.
- Your notes stay ordinary Markdown files, editable by hand at any time.

## Tools, by use

### Read and search

| Tool | What it does |
|---|---|
| `session_context` | Bounded session context and versioned common protocol; a registered subject's state note first. |
| `prepare_follow_up` | Prepare sourced follow-up plans without writing. |
| `get_follow_up` | Latest structured follow-up revisions. |
| `list_notes` | Paginated list of notes, filterable by folder, tags, and top-level frontmatter; returns ULID, title, tags, aliases, and dates. |
| `get_note` | Reads a specific note by ULID, chunk id, or relative path; paginated content, single chunk, or heading outline. |
| `search_text` | BM25 search over the FTS5 index: ranked snippets, stale notes demoted by default. |
| `search_regex` | Literal regular-expression search via ripgrep (ripgrep syntax), resolved to indexed chunks. It searches note bodies only: a match inside frontmatter is not returned. Without ripgrep it scans indexed chunk bodies with Python regex syntax instead, which is slower. |
| `get_backlinks` | Returns chunks whose wikilinks point to a given ULID or alias; page with `offset`. |

For example, `list_notes(frontmatter={"confidence": "needs_verification", "origin": "ai"})`
returns notes matching both pairs. Frontmatter keys and values are matched case-insensitively;
a list value matches when any element matches. A request can contain at most eight pairs.

### Write (if enabled)

These tools only work if `DATACRON_WRITE_PATHS` is set (see
[Installation guide, §8](setup.md#8-enable-writing-optional)). Ordinary writes are confined,
atomic per file, versioned, and audited.

| Tool | What it does |
|---|---|
| `create_note_ai` | Creates a new typed note without overwriting any existing file, and says where it belongs and which state note to update. |
| `append_journal` | Adds an entry under a heading of a note; a missing heading is created at the end of the note. |
| `set_frontmatter` | Updates lifecycle fields without touching the Markdown body. |
| `patch_note_preamble` | Replaces or removes the preamble before the first Markdown heading, with version control. |
| `patch_note_section` | Replaces the content under an existing heading, with compare-and-set (CAS). |
| `delete_note_section` | Explicitly removes an H2-H6 section and its subtree. |
| `rename_note_section` | Renames an H2-H6 section heading without changing its content. |
| `move_note_section` | Previews or moves a section and its subtree beneath another heading in the same note, with CAS. See [section operations](note-sections.md). |
| `revert_note` | Restores the exact bytes of a version kept in history. |
| `apply_organization_manifest` | Validates and then applies a local content-addressed bundle containing at least one exact note operation and/or an exact `organization` configuration replacement. |

When writes are enabled (`not read_only`), the vault declares `runbooks`, and the resolved
runbook vault (`DATACRON_RUNBOOK_VAULT`, else `_runbooks` beside `_memory`) lies inside the
served vault (and within `policy.yaml` `allowed_write_roots` when enforced), the standard
profile also offers `runbook_capture`, which files a durable fact in the subject's runbook and
writes nowhere else. See [Runbooks](runbooks.md).

`apply_organization_manifest` always uses two calls. `mode="validate"` authenticates the manifest
and payloads, checks every CAS, projects the organization report, and returns a
`confirmation_token` without writing. `mode="apply"` requires that exact token and revalidates the
same authenticated organization pre-state under the global lock before the first mutation. That
pre-state covers every admitted Markdown note inside `organization.scope`, the exact vault
configuration and identity sidecars, and the projected report, but not unrelated note bytes outside
the scope. Each file replacement is atomic and the transaction is crash-consistent; the different
paths do not become visible at one instant. `history_mode=full` is required at validation time.
Note sources and targets must remain inside the unchanged live `organization.scope`, pass the live
note-admission policy, and stay inside `DATACRON_WRITE_PATHS`. Only the exact
`.datacron/VAULT.yaml` target may sit outside that allowlist as a declared member, under CAS, and
only to replace the top-level `organization` mapping without changing `organization.scope`.
Datacron may also add one derived internal `.datacron/ulids.json` member, strictly limited to key
migrations required by validated moves and mechanically proven obsolete case collisions. Validate
mode exposes their count and a content-free SHA-256, both token-bound; the durable receipt retains
the exact evidence needed for recovery and index cleanup. A `replace_exact` source without a
frontmatter `id` is accepted when the ULID sidecar maps its exact path to the identity the
manifest names and the payload writes that `id` into frontmatter; a `move_replace_exact`
source must carry its `id` in frontmatter. Stop every other Datacron
client and server during this maintenance window.

The receipt distinguishes manifest operations from derived internal members. If bytes are already
durably committed but reconciliation or the planner oracle fails, status becomes
`committed_index_incomplete` or `committed_report_mismatch`: do not infer that no write occurred,
and retry the same call with the same token.

### Supervise

| Tool | What it does |
|---|---|
| `get_health` | Real state: index freshness, integrity, checksum, durability, invariants. |
| `get_write_progress` | Read-only multi-note receipts, conflicts and index progress. |
| `get_note_history` | Metadata of a note's committed operations, without reading historical content. |
| `audit_query` | Queries the operation journal by period, tool, or note, read-only. |
| `contradiction_scan` | Scans for contradictions and proposes an explicit update without ever executing it. |

Three MCP resources round out these tools: `datacron://vault/map` (vault map),
`datacron://vault/info` (metadata), and `datacron://policy/active` (active policy).

When the vault declares an `organization` block, `datacron reorganize --dry-run` measures the
gap between its actual state and the declared organization. It is read-only: it measures and
applies nothing. `apply_organization_manifest` is what applies, and only after validation. See
[Vault organization](organization.md).

### Review what was written: the Companion memory inbox

The **Memory Inbox** tab of the Companion lists the writes recorded in the operation journal,
newest first, so you can read what your assistant stored and undo it when it is wrong.

- **What it lists**: one row per journaled write (create, append, section patch, revert and so
  on) with its time, tool, actor, note and review state. Only changes the vault's scope admits
  appear: a note in an excluded folder is never listed, and its operation is reported as not
  found. By default only changes you have not reviewed are shown. The filters are the note path,
  the tool, the actor and a period (last 24 hours, 7 days, 30 days, or all time).
- **Diff**: opening a row shows a unified diff between the exact text before and after the change,
  with added and removed lines marked. When secret redaction is on, each whole text is redacted
  before the comparison, so a multi-line private key shows only as a marker; if the only thing
  that changed was redacted content, the view says so. A creation shows the content that was
  created. When the exact text is no longer stored (history retention purged it, or the vault
  keeps a redacted history), the row stays in the list with its review mark, shows no diff, and
  cannot be reverted.
- **Mark reviewed**: a toggle on each change. The mark is stored in
  `.datacron/companion/review-state.json`, beside the operation journal: in the memory vault's
  sidecar in Dual-Vault mode, in the vault's own sidecar in Single-Vault mode. It is not written
  to the operation journal or to any note. Marks from two windows or two processes are merged
  under a file lock, a stale view of the state is refused and reloaded, marks of operations the
  journal no longer holds are dropped, and the file keeps at most 10,000 marks. Marking works
  when writes are disabled, because it changes no note.
- **Revert**: after a confirmation, restores the exact bytes the note had before the change,
  through the same path as the `revert_note` tool. The revert is itself journaled (actor
  `companion:local-operator`), appears in the inbox, can be reverted in turn, and refreshes the
  search index. Sending the same request twice applies it once.

The Revert button is hidden, and the request is refused, when writes are disabled (the Companion
profile has writes off, `DATACRON_READ_ONLY` is set, locked enterprise `policy.yaml` enforces
`force_read_only` or restricts `allowed_write_roots`, or strict durability cannot be provided);
when the change targets a non-revertable runbook entry or a creation (no earlier text to restore);
and when the earlier text is no longer stored. If you turned writing off on the **MCP Clients** page,
tick the write box there again (if it is already ticked, untick it first), then configure your
assistants. If the note changed after the list was loaded, nothing is written: the
Companion reports a conflict and asks you to reload and look at the change again, and it never
retries with a fresh hash on its own. If another Datacron writer holds the vault lock, nothing is
changed and the message asks you to try again in a moment.

## How search works

Heading trails contain only headings present in the Markdown body. A parent must have
a strictly lower heading level; sibling H2 sections remain siblings even without an H1.
The frontmatter title is indexed separately and is never a virtual trail root.
After upgrading from a version with incorrect trails, run a full `datacron reindex`:
affected chunk IDs change, so retrieve fresh IDs before using saved chunk references.

`search_text` combines several signals, which is why results are not a plain "word match":

- **FTS5 / BM25** for the base lexical score.
- **Title and heading weight**: the note title and the heading trail above a chunk are
  indexed alongside its body and weigh three times more. Asking for "datacron backlog" ranks
  the note titled after that project above notes that only mention the word.
- **Scope filters**: `folder`, `tags`, and `frontmatter` narrow the searched notes with the
  same rules as `list_notes` (folder prefix, every tag present, case-insensitive top-level
  frontmatter). The response repeats the filters it applied under `filters`.
- **Grouping**: `group_by_note=true` keeps only the best-ranked chunk of each note and adds
  `note_matches`, the number of chunks of that note that matched. That count describes the
  note, so it does not shrink when you ask for fewer results. Use it when you want to know
  which notes to open rather than every matching passage.
- **Excerpts**: the snippet comes from the chunk body; when only the note title or a heading
  matched, the excerpt shows that title or heading trail instead of an unrelated first line.
- **FR↔EN query expansion** configured in `VAULT.yaml` (and `datacron glossary import`): expands
  single terms, hyphenated expressions, and multi-word phrases with NFKD diacritic-insensitive
  matching (for example "sauvegarde" also surfaces notes that mention "backup").
- **Conservative temporal re-ranking**:
  - a note referenced in another note's `supersedes` field is strongly demoted;
  - a note carrying `invalid_at` is demoted identically;
  - `confidence: low` and `confidence: needs_verification` receive a light penalty;
  - `include_superseded=true` brings superseded or invalidated history back up.

`search_text` matches whole words. Accents are folded (`cafe` finds `café`), but a text
written without spaces between words, as Chinese and Japanese usually are, is one long word:
`東京` does not find `東京都に住む`. Use `search_regex` for a substring in such text.

`search_regex` stays **literal**: no query expansion, no temporal re-ranking. Use it when you
are after an exact string (an identifier, a path, a snippet of code).

Rule of thumb: `search_text` for "what was I saying about X", `search_regex` for "where did I
write exactly this string".

### Evaluating a knowledge update

By default, `datacron eval` measures the real `search_text` pipeline (re-ranking, confinement,
budget, and serialized snippets). To test that outdated information no longer pollutes answers,
create a pair: the active note declares the old note's ULID in `supersedes`, then add a question
to the private golden set:

```yaml
- id: rotation-certificats-active
  question: Quelle politique de rotation des certificats est active ?
  expected_paths:
    - securite/rotation-certificats-2026.md
  forbidden_paths:
    - securite/rotation-certificats-2025.md
```

Paths are relative to the vault and use `/`. The freshness check fails if the replaced note
appears among the first five distinct notes. Then run:

```bash
datacron eval --vault /chemin/vault --questions local/golden.yaml --save-baseline
datacron eval --vault /chemin/vault --questions local/golden.yaml --compare
```

The second command returns exit code 1 if recall@5 or nDCG@10 drops by more than 0.02. Configure
this threshold with `DATACRON_EVAL_REGRESSION_TOLERANCE`.

## Note trust states

The notes' frontmatter carries signals that Datacron honors at ranking time. The most useful
day to day:

- `confidence: low` / `confidence: needs_verification` - the note is still considered but
  slightly demoted; handy to flag a draft or an item to verify.
- `supersedes: <ULID>` - designates the replaced note, which will be strongly demoted in
  everyday searches.
- `invalid_at: <UTC datetime>` with `invalidated_by: <ULID>` - invalidates a targeted fact
  without deleting it or rewriting its history.

The result: you can keep history in the vault without polluting answers, while still being
able to recall it explicitly with `include_superseded=true`.

### Recording rejected options

Use the optional `rejected` frontmatter list to record discarded options so they are not
proposed again. Each entry uses the exact `option -- reason` format; a note can contain at most
16 entries of 300 characters each. `create_note_ai` can set the list, and `set_frontmatter`
replaces it completely; pass `rejected=[]` to remove the key.

This field is declarative in this release and does not alter retrieval or
`contradiction_scan`. `list_notes` can filter it only by matching one complete entry,
case-insensitively.

### Fact lifecycle

A fact is **active** until another note supersedes it or it receives an `invalid_at` field. For a
targeted correction, prefer `invalid_at + invalidated_by`: the note becomes **invalidated**, stays
queryable as history with `include_superseded=true`, and the replacement note may be written before
or after it. `valid_from` can state when validity began; otherwise `created` is the implicit value.

## Concrete requests

You phrase things in natural language; Claude translates them into tool calls. A few
examples:

- "What did I note about certificate rotation?"
  → `search_text` then `get_note` on the best results.
- "Show me the outline of the enterprise-deployment note."
  → `get_note(format="map")`.
- "Where did I write exactly `DATACRON_WRITE_PATHS`?"
  → `search_regex`.
- "Which notes link back to the security-boundary one?"
  → `get_backlinks`.
- "Add today's journal entry under 'Tracking' in the Datacron project note."
  → `append_journal` (requires writing enabled).
- "Set this note to confidence: low."
  → `set_frontmatter`.
- "Is the index fresh and intact?"
  → `get_health`.

## Best practices

- **Keep a single writer** on the vault: concurrent multi-machine writing is not supported.
- **Back up your vault**: see [Backup, export and import](backup-and-transfer.md).
- **Close every other client and server** before applying an organization manifest; never confirm
  a token produced for another hash or another vault state.
- **Leave writing disabled** until you need it; enable it on a targeted subfolder (`_memory`,
  for example), not on the whole vault.
- **Edit freely by hand**: Datacron repairs the index on read, so your manual changes are
  picked up automatically.
- **Check via `get_health`** after a large change rather than guessing.
- **Retire stale notes** with `supersedes` instead of deleting them: you keep traceability
  without degrading search.

## Privacy

Datacron does no telemetry and calls no cloud LLM. However, the MCP client (for example
Claude Desktop) may itself forward to its provider the chunks that Datacron returns -
Datacron never sends it the whole vault, only the relevant, bounded fragments. Details:
[Security boundary](security-boundary.md).

## Command line language

The command line prints English by default. Set the `DATACRON_LANG` environment variable to
`fr` (`fr_FR` and `fr_FR.UTF-8` also work) to get French help and messages for commands such
as `datacron doctor` or `datacron stats`. Every command and option help, runtime message,
prompt and error is translated. An unrecognised value falls back to English with a warning on
stderr.

A few things stay English on purpose, so a French session can still show some English:

- the words Click and Typer print themselves (`Usage`, `Options`, `Commands`,
  `Show this message and exit`, usage errors);
- machine output (`--json`, SARIF) and other structured formats;
- field identifiers you copy back into options (`operation_id`, `rel_path`, hashes,
  `vault_id`...);
- error details that come from shared library code, which the MCP server also returns;
- the runtime messages of `datacron mcp serve`.

MCP messages are always English. The Companion has its own language setting.

## Going further

- [Installation and configuration guide](setup.md)
- [Architecture and public surface](architecture.md)
- [Vault conventions (SPEC)](spec.md)
- [Documentation index](index.md)


## Retrieval and write failure guarantees

Search redaction examines undecorated source text. When it detects sensitive text, the
response uses the masked source excerpt without query highlighting; ordinary excerpts keep
highlighting. Physical chunk line coordinates account for frontmatter, LF/CRLF and UTF-8 BOM.
Reading by ULID validates the current file identity instead of trusting a stale path mapping.

Secrets spanning multiple chunks stay concealed: Datacron checks the complete parent note
and masks a fragment that contains only part of a secret. Public chunks elsewhere in the note
remain readable; the file and its hashes do not change.

Search budgets include the serialized results and their metadata/envelopes, using the project's
four-characters-per-token estimate; outer tool fields and the echoed query are separate.
`truncated_for_tokens=true` signals cropped excerpts or omitted results. Regex excerpts keep the
matching region when it fits, and frontmatter matches no longer consume the result limit.

Answers say what they leave out. `limit_reached=true` means the search stopped at its limit,
so other matches may exist. `get_backlinks` returns `next_offset`: repeat the call with
`offset=next_offset` until it is null. `skipped_unreadable_notes` counts the notes the system
refused to open (locked by another program, for instance), so an empty result is then not proof
of absence. `index_repair_skipped=true` means another process held the index and the answer
comes from the index as it was before the latest edits; call again. The last two fields appear
only when they apply.

For unusually large lines, `regex_frame_too_large` means one ripgrep JSON frame exceeded
`DATACRON_REGEX_MAX_FRAME_BYTES` (8 MiB by default). Narrow the glob, or increase this setting
deliberately for trusted input. The search stops cleanly and subsequent calls remain available.

If an ordinary note write succeeds but index reconciliation fails, the MCP result is an error
with `error.code="committed_index_incomplete"`, `error.committed=true`, `error.indexed=false`,
`error.content_hash` (the committed bytes), and a diagnostic `error.correlation_id`.
**Do not repeat the mutation.** Re-read the note, diagnose/repair the index, and verify health.
The hash records this write, not a guarantee that no later writer changed the file.
Without `request_id`, a retry with the original expected hash is rejected by CAS; omitting
the hash can duplicate an append. Failures before a confirmed commit retain their existing
error contracts. Without `request_id`, cancellation or a lost transport response requires
checking the note/history before deciding what to do. With a stable `request_id`, retry the
exact same arguments to recover the historical receipt without repeating a committed edit.


See [Reliability improvements](improvements.md) for request replay, targeted indexing, shared Markdown selection and quality gates.


### Regex file filters

Regex globs are case-sensitive and relative to the vault on both backends. Use `/`
separators: `*.md` matches filenames at any depth, `_memory/*.md` matches direct files,
and `_memory/**/*.md` includes descendants (`**` can match zero folders). Ripgrep runs
with the vault as its working directory and `.` as its search target.

Ripgrep reads no `.gitignore` or `.ignore` file and searches dot files but not dot
folders, like the vault walk behind `search_text`; an explicit glob cannot re-include a
dot folder. The fallback scans admitted indexed chunks,
so file coverage can differ even though glob matching uses the same path rules.

Use positive globs with `*`, `?`, character classes, and whole `**` path segments.
Negation, brace alternatives and backslash separators are refused with
`regex_glob_invalid`. `regex_glob_no_files` means the filter selects no admitted indexed
note; an empty successful result means the pattern did not produce a visible match.

## Offline human-readable library

[Prepare navigation, consolidate notes and review archives](human-library.md).

## Point-in-time reads and diagnostics

- Pass `as_of` (ISO-8601 date or UTC timestamp) to `get_note` to inspect historical note bytes retained in `.datacron/history/` (with ULID isolation across reused paths, deleted-note recovery reads, inline `#tag` extraction, and live-note fallback) under the same redaction and confinement guarantees as current reads.
- Run `datacron doctor` for a read-only diagnostic report (`--json` supported, plus `--support-bundle <file.json>` for a pseudonymized support bundle: secrets redacted, paths hashed, no note content; runs even when `policy.yaml` is invalid) covering vault access, index health, boundaries, regex backend, active system policy, and client protocols; `--runbook-vault <path>` names the runbook vault doctor checks (its location and `runbooks.domains`) when `DATACRON_RUNBOOK_VAULT` is not set in the shell; a locked policy (`allowed_write_roots`) may still drop it.
- Run `datacron scan-secrets` (`--format text|json|sarif`) to scan admitted vault notes for exposed secrets without revealing raw values, or `datacron check` (`--format text|json|sarif`, `--fail-on-secrets`, `--fail-on-stale`, `--fail-on-broken-links`, `--strict`) as a unified CI quality gate (failing closed with `scan_errors` / `datacron/scan-error` on unreadable notes or invalid `VAULT.yaml` and RFC 3986 percent-encoded SARIF URIs).
- Run `datacron policy validate|show|schema` and `datacron template validate|schema` to inspect active enterprise policies, validate configuration files, and emit JSON Schemas.
- Run `datacron stats` for local read-only adoption, `vault_config_valid`/`index_error` health, freshness distribution, and admitted operation-journal counts (`--json` supported, zero outbound telemetry).
- Run `datacron demo` to execute a self-contained 4-step sandbox walkthrough with automatic cleanup.
- Run `datacron audit export --format json|csv` to export sanitized operation metadata for compliance reviews (`--until YYYY-MM-DD` inclusive through end-of-day UTC; JSON reports accurate `chain_verified` for v1/v2 journals and redacted `request_key_hash`; CSV neutralizes spreadsheet formula prefixes).
- Run `datacron glossary import <file>` to import internal acronyms, phrases, and synonyms from CSV (with or without UTF-8 BOM), YAML, or JSON into `.datacron/VAULT.yaml` under CAS protection.
- Run `datacron setup --from-template <file>` to initialize workspaces from a versioned YAML team template.
- See the [Enterprise adoption guide](enterprise-adoption.md) for deployment presets (`--preset enterprise-readonly` and `--preset team-runbook`).
