---
title: Operational health, certified read-only mode, and durability policy
verified: 2026-09-20
tested_on: "Datacron 2026.0828.01 / MCP stdio / mcp 2.3.0 / Python 3.11.15"
---

# Operational health, certified read-only mode, and durability policy

**English** | [Français](../fr/operational-health.md)

## `get_health`

`get_health` is a read-only MCP tool intended for operator and buyer evidence. It
does not repair the index, recover pending operations, purge history, or write a
cached result.

The response contains:

- `status`, `server_version`, and the active `read_only` flag;
- `index`: completed generation counter, deterministic generation hash, latest stored per-note
  indexing timestamp exposed as `last_reindex`, indexed/live note counts, chunk count,
  path-and-content-hash consistency, stale entry count, byte-hash divergence count, and
  staleness seconds;
- `integrity`: live read-only counts for ID mismatches, broken wikilinks
  (`broken_wikilinks`) and their blocking subset (`broken_wikilinks_misdirected`),
  mixed-EOL Markdown notes, supersedes cycles, and note read, decode, or frontmatter parse errors;
- `vault_checksum`: SHA-256 rollup of sorted relative paths and byte-exact note
  content hashes, over every readable Markdown note outside hidden and build directories --
  including folders that `excluded_folders` omits from admitted reads, indexing, and the integrity
  counters, and carrying its own `notes_count` because that scope is wider than the one
  `integrity` reports on;
- `durability`: filesystem backend, directory-flush support, selected mode, the
  policy/durability-only `writes_allowed` gate, whether at least one write path is configured
  (`write_paths_configured`), and their conjunction (`effective_writes_enabled`). The conjunction
  is a policy/configuration precondition, not proof that ACLs, free space, recovery state, or a
  concrete I/O operation will allow a write;
- `recovery`: `pending_batch`, present and true while an organization batch waits to be recovered (the next
  write finishes it once no other program holds its files), whether blocked operations require
  explicit repair, their count, and bounded
  content-free evidence in `detail=full` mode, plus `unexpected_entries`, the vault-relative
  paths of files in a recovery directory that recovery cannot classify (see below). It reflects
  the latest recovery scan by any writer of this server, runbook domain writers included: they
  share one operation journal. `datacron ops repair` runs in its own process: it rescans the
  journal so the operations and entries it did not resolve stay reported to it, and the server's
  `recovery` view updates at the server's next recovery scan (its next write, or a restart);
- `backup`: the regular backup of the memory vault, read from the settings file of this computer
  only: `configured`, `last_success`, `last_complete`, `late`, and `last_error` as a catalog key
  such as `backup.error.destination_unavailable`, never a path. It does not change `status`.
  `late` is false when a complete emergency or locked copy is newer than the delay chosen for the
  reminder; the two dates stay those of the regular backup.
  `session_context` adds one line under `warnings` when a configured backup failed or is late, and
  nothing otherwise;
- `scrubber`: last completed scrub, current pass and index generation, coverage,
  checked bytes, canary state, and path/type anomaly evidence;
- `invariants`: I1 through I15 from packaged `reliability_evidence.json`.

The scan is intentionally uncached and O(Markdown paths + total readable Markdown bytes + indexed
rows). Do not poll it as a high-frequency metrics endpoint.

### Blocked organization batches

Before `apply_organization_manifest`, stop every Datacron client and server and make a verified,
byte-exact backup outside the vault of the affected notes and the complete `.datacron` directory.
Keep it until the apply response, index reconcile, planner oracle, and health checks are all green.

[`datacron export`](backup-and-transfer.md) makes a verified archive of the memory, `.datacron` and the write folders.

`datacron ops inspect --vault PATH` reports ordinary and organization-batch recovery blockers.
A reason beginning with `pending_batch_` belongs to a whole transaction: both actions are reported
as unavailable because the single-note `ops repair` command cannot safely resolve one member while
the rest of its batch remains pending. Stop all writers and do not delete or edit the pending
receipt, stage, operation log, or content-addressed history. Preserve a forensic copy, then restore
the complete verified pre-apply backup as one offline maintenance rollback. If no such backup is
available, stop and preserve the evidence for manual recovery; never force or quarantine only one
member. Restart Datacron, run `datacron ops inspect` again, then reconcile or reindex and verify
`get_health` before resuming writes.

### A note changed outside Datacron during a write

When a write was interrupted and another program then changed the note, Datacron does not choose
between the two texts: every write answers `recovery_required`, and `datacron ops inspect
--vault PATH` names the note, its `operation_id` and the current hash of the file.
If you have a separate memory vault, add `--memory-vault PATH` to both commands: without it, the
answer can be that nothing is blocked. For each choice that is available, `inspect` also prints the
full command, ready to copy. Choose one:

- `adopt-disk` keeps the note as it is on the disk now;
- `restore-before` puts back the text from before the interrupted write. The current text goes to
  the history.

```powershell
datacron ops repair --vault PATH --operation-id ID --action adopt-disk --expected-disk-hash HASH --confirm ID
```

Run `datacron ops inspect` again afterwards: it lists what still blocks.

### Unexpected entries in recovery directories

Recovery reads `.datacron/oplog/pending` and the organization batch `pending` and `stage`
directories. Operating system metadata files (`desktop.ini`, `.DS_Store`, `Thumbs.db`,
AppleDouble `._*`) are ignored there. Any other entry, such as a file left by hand or a sync
client's conflict copy of a pending manifest, is not guessed at: the server still starts and
serves reads, every write is refused with `recovery_required` naming the entry, and
`get_health` lists it under `recovery.unexpected_entries`. `datacron ops inspect` lists every
such entry next to the blocked operations. With no Datacron writer running, inspect each one,
move it out of the `.datacron` directory, and retry.

A final operation-log line cut short by a kill or a power loss is repaired by recovery: a
fragment that is not valid JSON is cut back to the last complete record and saved next to the
log as `operations.jsonl.torn-<timestamp>`. A complete record that only lost its newline is left
in place for an operator.

That case shows as every write refused with `operation log does not end at a JSONL boundary`,
and the server log names it: `The operation log ends with a complete record that has no trailing
newline at byte offset <n>`. Recovery never adds the newline itself, because it cannot tell a
committed record from bytes written by hand. To restore writes:

1. Stop every Datacron server, Companion and CLI that uses the vault.
2. Copy `.datacron/oplog/operations.jsonl` somewhere outside the `.datacron` directory.
3. Check that the last line of the log is one whole JSON object: it starts with `{` and ends
   with `}`. If it does not, stop here and keep the copy: that is not this case.
4. From the vault root, append exactly one line feed byte (LF, not CRLF) to the end of the
   file, and nothing else. On Linux or macOS:

    ```sh
    printf '\n' >> .datacron/oplog/operations.jsonl
    ```

    In PowerShell:

    ```powershell
    [IO.File]::AppendAllText("$PWD\.datacron\oplog\operations.jsonl", "`n")
    ```

5. Restart Datacron, run `datacron ops inspect`, and check `get_health` before resuming writes.

In Dual-Vault mode the `.datacron` directory is the one under the memory vault.

### Index staleness definition

An exact indexed-to-live path and content-hash match reports `0.0`, even when the index contains
no timestamp. IDs are not part of this consistency boolean; inspect `integrity.id_mismatches` for
identity disagreements. When rows differ, staleness is the positive difference between the newest
live file mtime and the latest stored note-indexing timestamp. If that timestamp is unavailable or
there are no live-note mtimes, it reports `null`. Always inspect `consistent_with_vault` and
`stale_entries`; a deleted row can be stale even when the timestamp difference is zero.

`stale_entries` includes path additions, path deletions, and content-hash changes.
`hash_divergences` counts only paths present in both views whose stored hash differs
from the current byte-exact disk SHA-256. The numeric `generation` advances after an incremental
reconcile changes the complete index state, and after every successfully published full rebuild,
including an empty one. `generation_hash` remains the deterministic rollup of indexed path, ID, and
content-hash rows. Despite its public name,
`last_reindex` is `MAX(notes.indexed_at)`, not a reconcile-completion clock: a deletion-only pass
can advance `generation` without changing it.

Health remains `degraded` when the index is current but the live scan finds ID
mismatches, misdirected wikilinks, mixed-EOL notes, supersedes cycles, or note read, decode, or
frontmatter parse errors. This separates index freshness from known content-cleanup backlog.

Broken wikilinks are judged by classification, not by count. A link whose target
exists nowhere (`nonexistent`) is an intent link: some vaults use one to mark a note
that still has to be written, so it counts in `broken_wikilinks` without blocking
`healthy`. A link whose target exists under another title or alias
(`existing_under_other_title_or_alias`) is always a mistake: it counts in
`broken_wikilinks_misdirected` and keeps `degraded`. Without that split, a legitimate
writing convention pins `status` to `degraded` forever, and the only field meant to
alert becomes the field readers learn to ignore.

A link resolves as the reader resolves it for `get_backlinks`: by title, then file stem,
then alias, and only when all three miss, by vault path, with or without the `.md` suffix
and a leading `/`, case-insensitively (`[[_memory/subjects/perso/heimdall/heimdall]]`).
A path relative to the linking note is not resolved.

A scrubber anomaly is different: top-level health becomes `critical`. A readable checkpoint can
carry anomalies from a direct primary-filesystem byte comparison or a configured canary check. If
the checkpoint cannot be read or validated, health instead synthesizes a transient
`checkpoint_unreadable` anomaly in memory. `get_health` never starts a scrub or repairs an anomaly;
it reads the durable checkpoint when possible and reports that read failure otherwise. See
[Integrity scrubber](integrity-scrubber.md) for the execution, budget, resume, and canary contract.

### What the scan looks at

The counts under `integrity` cover the notes admitted by the current `VAULT.yaml`:
`excluded_folders` and `excluded_files` are reloaded for each scan. The long-lived reader and
index use the policy captured at server startup, so restart the server and reconcile the index
after changing those settings before expecting all three views to agree. A defect inside an
excluded folder is not reported, and `get_note` refuses such a path with `note_not_admitted`.

Exclusion governs both read and write note admission (`admits_note_path`). Both ordinary
single-note mutators and `apply_organization_manifest` refuse paths inside `excluded_folders` or
matching `excluded_files`, even when they fall under `DATACRON_WRITE_PATHS`, and `apply_organization_manifest`
additionally keeps every note source and target inside the unchanged live `organization.scope`.

`vault_checksum` is the deliberate exception. It stays exhaustive and carries its own
`notes_count`, so the two numbers differ when at least one readable Markdown note is actually
excluded. Narrowing the checksum would silently change what a comparison against an earlier
trusted value means, and a byte integrity claim that quietly changes scope is worse than no claim.

### Checksum boundary

The rollup is a point-in-time signal for Markdown note bytes and paths. The filesystem walk is not
an atomic snapshot, so use a quiescent vault for a reproducible checkpoint; concurrent edits can
mix observations from different instants. Comparing a stable result with a trusted earlier value
detects alteration. It is not proof of future durability, hardware cache behavior, attachment
integrity, or protection against an attacker who can replace both data and reference evidence.

## Repairing a note identity divergence

A note carries its identity in three places: the frontmatter `id` field, the `.datacron/ulids.json`
sidecar, and the SQLite index. `get_health` reports every disagreement in `integrity.id_mismatches`,
and any mismatch keeps `status` at `degraded`.

`set_frontmatter` writes allowed lifecycle fields and the monotone `last_id` counter, `patch_note_preamble` edits the body placed before
the first heading, and `datacron ops repair` resolves blocked operations rather than identities.
`revert_note` can restore exact history bytes, including an earlier `id`, but only by reversing a
recorded operation; it cannot choose or canonicalize an identity. A divergent note therefore had
no sanctioned targeted repair. Two `ops` commands close that gap.

`revert_note` accepts only versions recorded for the note currently at the path since it arrived
there (created, or moved in), including its own journaled id repairs. A version recorded for an
earlier note at the same path is refused as if the hash were unknown, and `get_note_history`
reports `restore_available: false` for it when queried by path. A note whose `id` was removed
outside Datacron cannot be reverted until the id is restored. A note that left a path and another
created at the same path entirely outside Datacron cannot be told apart when the earlier note has
no `id` (the later one may have one).

### `datacron ops inspect-id`

```text
datacron ops inspect-id --vault PATH
```

Read-only. It lists every divergence with the value recorded by each of the three sources, the
`classification`, the exact `content_hash` to copy into the repair, and the preferred action that
passes its collision and migrated-sidecar preflight, or why no action can be suggested. Run it
first: `ops repair-id` refuses to guess the hash for you and repeats its preconditions against the
current state, so it can still refuse after an inspection when that state changes.

A `mismatch` is one note whose sources disagree. A `duplicate` is several notes claiming the same
ID; it is reported and never repaired automatically, because choosing which note keeps the ID is
an editorial decision.

### `datacron ops repair-id`

Incremental indexing refuses duplicate live identities before changing index rows.
Search read-repair reports `duplicate_note_identity` with the conflicting paths;
it does not silently replace one note with the other. Resolve the duplicate
identities before retrying. A normal move remains supported when the old path no
longer exists. For a lookup by ULID, a sidecar miss alone is not proof of absence:
Datacron checks live notes because frontmatter can have changed since indexing.

```text
datacron ops repair-id --vault PATH --rel-path NOTE.md --action adopt-index --expected-hash HASH --confirm NOTE.md
```

`--rel-path`, `--action`, `--expected-hash`, and `--confirm` are mandatory. `--vault` is optional
and falls back to `DATACRON_VAULT_ROOT`, or to the current directory only when it contains
`.datacron/VAULT.yaml`. `--confirm` repeats `--rel-path` exactly, and `--expected-hash` is a strict
compare-and-swap against the note bytes: a note that changed since the inspection is refused, not
overwritten.

`--action adopt-index` is the nominal case. When the frontmatter differs, the canonical ID --
SQLite, or the sidecar when the index holds none -- is written through the ordinary atomic,
journaled note path. When the frontmatter already carries that ID, the note is not rewritten and
only the sidecar/index sources that differ are realigned. For a rewritten note, the BOM and body
bytes are preserved when line endings are uniform. A note that mixes CRLF and LF is instead
normalized to its dominant EOL, exactly as any other structured note write normalizes it. In the
frontmatter only the `id` and `updated` values are edited; every other line, comments included,
is kept as written. When that edit cannot be made precisely (a YAML anchor or alias on `id` or
`updated`, a flow mapping), the repair is refused and the note is left unchanged, as every
structured write does in that case: the block is never re-serialized.

`--action adopt-frontmatter` promotes the note's own ID to canonical and realigns the sidecar and
the index instead. It leaves the note untouched, and it is refused when the frontmatter ID is not a
canonical 26-character Crockford ULID. That refusal is the point: adopting a malformed ID would
propagate the very defect the command exists to remove.

The command never generates a new ID and never accepts one typed by hand. It also fails closed
when the note has no frontmatter, when no divergence is recorded for the path, when the divergence
is a duplicate, and when `.datacron/ulids.json.migrated` still maps the path to another ID.
`JsonIdStore` gives the migrated file precedence, while the reliability scanner and index
migration prefer the primary sidecar. The refusal prevents those readers from silently disagreeing
again after the repair.

After the write, the repaired identity is realigned through the same incremental reconcile the
`index` command uses, so no offline `datacron reindex` is required for that repair. The reconcile
walks the whole vault and drops rows for notes that no longer exist, but its mtime gate trusts other
unchanged-mtime rows without rereading or hashing them. Unrelated index-only drift can therefore
persist and requires an offline reindex. The command then rescans the vault and prints the
divergence count it cleared, for example `id_mismatches: 1 -> 0`; it exits non-zero if the count did
not fall.

## Offline atomic reindex

`datacron reindex --vault PATH` builds a complete SQLite database under a unique
temporary name in the live index directory. It reads notes without writing them,
stores byte-exact content hashes, and uses the configured fence- and Bash-aware
wikilink parser. Before publication it validates exact path, ID, and content-hash
equality against the vault, checks note count and next generation, runs SQLite
`integrity_check`, and flushes the temporary database. The old index does not have to be readable:
when its generation cannot be read, the new index starts again at generation 1.

On Windows the command refuses before it starts when another process holds the live index open:
`os.replace` cannot replace an open file, and a running `datacron mcp serve` keeps the index open
for as long as it serves. POSIX permits replacing an open file, so no equivalent preflight exists
there and an already-open reader can remain attached to the previous file until it reopens. Stop
every MCP client and server on the vault first on every platform. The Windows check costs one file
handle; discovering the same condition at publication costs the whole rebuild.

Publication uses one same-filesystem atomic replacement and then attempts a directory flush. A
failed or unavailable flush is logged as degraded; the new generation can therefore be visible
without confirmed directory-metadata durability. A failure before replacement preserves the old
complete generation; a failure after replacement exposes the new complete generation. The command
fails closed if a `-wal`, `-shm` or `-journal` file lies beside the index. Run it as an offline maintenance operation
with note writers quiesced and a verified `.datacron` backup outside the vault.

## Measuring organization in continuous integration

`datacron reorganize --dry-run` reports the gap between the vault and the `organization` block
in `VAULT.yaml`. The command is read-only by construction: it never moves, renames, or rewrites
a note. `--dry-run` is required and must never become implicit.

| Exit code | Meaning |
|---|---|
| `0` | No deviation |
| `1` | At least one deviation |
| `2` | The vault or its configuration could not be read |

Skipped entries and the informative blocks do not count: a report can list some and still exit
`0`. `1` is not an error. The split between `1` and `2` exists precisely so a deviation stays
detectable in continuous integration without failing the job for the wrong reason: a job tells
organization drift from a broken configuration by the exit code alone.

```text
datacron reorganize --vault /path/to/vault --dry-run --json
```

`--json` emits a stable document identified by `organization-plan-v2`, serialized
deterministically: two runs over an unchanged vault produce the same report. The counters always
satisfy `scanned = governed + unmatched + skipped`, and a note no rule claims is counted in `unmatched`
without being a deviation.

Full schema, naming templates, and report contract:
[Vault organization](organization.md).

## Fleet diagnostics, local stats, and CI quality gate

Datacron exposes read-only operational diagnostics, sanitized compliance exports, and SARIF
quality gates for workstation and repository pipelines:

- **`datacron doctor`** (`--json`): checks that the vault is reachable, that `VAULT.yaml` is valid, the search index, interrupted writes, a health scan of the notes, the write boundaries, which regex backend is in use, the active `policy.yaml`, and the instructions installed in each client. A `read_only: true` line in `VAULT.yaml` while read-only mode is not really on is a warning: that line protects nothing. An invalid `policy.yaml` is reported as an error instead of stopping the command. For the search index, SQLite checks the pages of the file, the full-text data included: a damaged index is an error (exit code `1`), and an index used by another program is a warning that asks to run the check again. A `backup` row reports the [regular backup](backup-and-transfer.md) of the memory vault: none configured, up to date, late, covered by a recent emergency or locked copy, failed, incomplete or unreadable settings. It warns at most and never changes the exit code. `--runbook-vault <path>` names the runbook vault doctor checks (its location and `runbooks.domains`) when `DATACRON_RUNBOOK_VAULT` is not set in the shell; the option wins over the environment, and a locked policy (`allowed_write_roots`) may still drop it.
  - `--support-bundle <file.json>` writes the same report as a file to attach to a support request. Secrets are redacted; local roots and the user name become placeholders; other paths and actor names become short hashes pseudonymized with a random per-bundle key (tags are comparable only inside one bundle, and one path can carry different tags depending on where and how it is written, for example as a whole `details` value or inside message text); no note content is included.
- **`datacron stats`** (`--json`): local, read-only metrics: note counts per vault, freshness distribution, journaled operations, whether the audit chain verifies, and whether `VAULT.yaml` and the index are healthy. Nothing is sent anywhere.
- **`datacron scan-secrets`** (`--format text|json|sarif`): lists the notes that hold likely secrets, without printing the secret values. Exit codes: `0` clean, `1` when a secret is found or a note cannot be read, `2` for a usage error (bad `--format` or vault path).
- **`datacron check`** (`--format text|json|sarif`): one CI gate for secrets, broken wikilinks and stale notes. `--fail-on-secrets` is on by default; add `--fail-on-stale`, `--fail-on-broken-links`, or `--strict` for all three. Exit code `1` when a gate fails, a note cannot be read, or `VAULT.yaml` is invalid; `2` for a usage error (bad `--format` or vault path). SARIF output is accepted by code-scanning tools.
- **`datacron audit export`** (`--format json|csv`, `--output <file>`): exports the operation journal for a compliance review, without note content and with secrets redacted. Filters: `--since`, `--until` (a date alone is read as UTC; `--until` includes that whole day), `--actor`, `--tool`, `--rel-path`, `--op`. The JSON export says whether the journal chain verifies; the CSV export is safe to open in a spreadsheet (formula prefixes are neutralized). The JSON envelope has an `omitted_count`: how many matching records were left out because they lie outside the notes the server may read (`null` with `--rel-path`); the CLI prints a note on stderr when it is not zero, which also covers CSV. Usage errors (bad `--format`, `--since` or `--until`) exit with `2`.

See the [Enterprise adoption guide](enterprise-adoption.md) for deployment workflows.

## Certified read-only mode

Set:

```text
DATACRON_READ_ONLY=true
```

The server must receive this variable. `datacron setup --read-only` writes it in the entry of each
assistant it configures. Set on the user account alone, it is not enough: an assistant may start
Datacron without passing it on.

The live MCP registry then omits `create_note_ai`, `append_journal`, `set_frontmatter`,
`patch_note_preamble`, `patch_note_section`, `delete_note_section`, `rename_note_section`, `move_note_section`,
`revert_note`, `apply_organization_manifest`, `remember`, and `runbook_capture`. Direct calls also fail with `ReadOnlyModeError`.

The guarantee includes the `.datacron` sidecar: startup recovery is skipped, the
prebuilt SQLite index opens with `mode=ro`, and search read-repair is disabled. The
live reader keeps SQLite locking and change detection enabled so it can follow index
commits from another process safely. FileLogger remains active at `DATACRON_LOG_DIR`; its default
is `~/.datacron/logs`, but the setting is configurable and certified read-only mode does not ensure
that the log directory is outside the vault. A prebuilt index is required; certified mode never
creates one.

## Durability mode

Set one of:

```text
DATACRON_DURABILITY=best-effort
DATACRON_DURABILITY=strict
```

`best-effort` is the default. If the startup directory-flush probe is unsupported, mutations
governed by the write policy continue with a loud FileLogger warning and the existing per-write
fallback.

`strict` refuses those policy-governed mutations with `DurabilityUnavailableError` when the probe
is unsupported. Maintenance commands that bypass `WritePolicy.ensure_writable` are outside this
gate. Reads remain available from a prebuilt read-only index.

On Windows the probe opens the existing directory with
`FILE_FLAG_BACKUP_SEMANTICS` and calls `FlushFileBuffers`. On POSIX it opens the
directory and calls `fsync`. The probe creates no file. Success proves only that
the primitive is supported for the current filesystem, permissions, and startup
moment. VaultWriter note writes attempt their own directory flush; when that attempt is unavailable
or fails, they use a degraded target-file fsync fallback and log a warning. Maintenance paths that
bypass VaultWriter use `atomic_durable_write` directly (`ops repair-id` realigns `ulids.json`
with a temporary-file write, target-file flush, and best-effort directory flush rather than full
VaultWriter durability policy checks).
