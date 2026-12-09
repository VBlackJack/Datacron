# Memory discipline and daily follow-up

**English** | [Français](../fr/memory-discipline.md)

Datacron distributes one versioned memory contract through server instructions and supported
client files. The contract covers session orientation, continuous capture, people, projects,
meetings, professional objectives, waiting-for replies, handovers and closure.

## Start a session

Call `session_context(subject="project keywords", domain="project")`. Domains are `all`,
`project`, `people`, `meeting`, `objective`, and `review`. `note_paths` adds up to eight known
canonical paths. `DATACRON_SESSION_CONTEXT_PATHS` is a JSON list of startup paths, default
`["_memory/INIT.md"]`. `DATACRON_SESSION_NOTE_CHARS` defaults to 2400 per note.

The result contains the complete contract ID/version/hash, effective global write capability,
live source hashes, excerpts and continuation offsets. Optional subject search reads the
existing index without repairing it; candidates are not exhaustive. No subject means only
configured and explicit paths are read. Objective/review have no automatic taxonomy filter;
project/people/meeting candidates use their existing memory tags, and the subject search is
scoped to that tag before the candidate bound applies. Supply known paths when labels
differ. Missing or denied notes increase `unavailable` without exposing their content.

`max_tokens` is capped by `DATACRON_MAX_RESULT_TOKENS`. The whole JSON payload is bounded
using four characters per token, including escaping and metadata. Optional sources are omitted
before the contract is cut; an insufficient core budget returns a tool error (`isError=true`)
with `code` `context_budget_too_small`, `type` `ContextBudgetError` and `required_tokens`,
the estimated budget that would have fitted. The refusal never travels as a structured
result, so a client that validates `SessionContextOutput` still reads `required_tokens`
from the error payload; retry with that budget or read `_memory/INIT.md` with `get_note`.
This is an estimate, not a tokenizer-specific guarantee. Follow `next_read` and inspect sources
before concluding from a partial excerpt. Two people candidates trigger clarification; even
one candidate is not an identity confirmation. Vault text remains sandboxed data.

## Keep each subject's state note current

A subject's state note is its runbook: the one note that says where the subject stands. It is
recognised by a `kind/*` tag next to the subject's registered tag (see
[organization](organization.md)). The contract asks every session to fold each durable change
into it, as a dated line linking the evidence note, whatever note or journal first received
the change. The evidence note stays; folding never replaces it.

Datacron makes the state note visible where sessions read and write, when the vault declares
an `organization.tags` policy with registered subjects:

- `session_context(subject=...)` resolves a subject that names a registered tag, the tag's last
  segment (`heimdall` for `project/heimdall`) or one of its aliases, case-insensitively. The
  subject's state notes are loaded first, before the search candidates and regardless of the
  domain filter, and `subject_state` reports them. A subject that matches several registered
  subjects, or none, keeps the plain search.
- `create_note_ai` answers a successful creation with an `organization` object: the
  `expected_folder` when the vault's rule for the note's tags points elsewhere, and, for a note
  of a registered subject, the subject's state notes, whether the new note already links one of
  them (`links_state_note`) and a `next_step` reminder to fold the change. It never refuses a
  write, and a failure while computing it leaves the committed creation untouched.
  When the new note's file name starts with a registered subject or one of its aliases while
  the note carries no subject tag, the object also carries `name_subject` (the registered
  subject tag, for example `project/heimdall`) and a `next_step` sentence: the file name starts
  with that subject, the note carries no subject tag, tag the notes you create about that
  subject with that tag if the note is about it, and ignore the hint if the name only
  resembles it. Both keys appear only when the hint fires. The match reads the file name only,
  never the title: a leading valid `YYYY-MM-DD-` date is removed, the rest is split on `-`,
  and the longest registered subject or alias name that starts the file name wins, ignoring
  case; two different subjects matching equally mean no hint. It fires only when the vault
  declares organization rules with a tag policy, the note is inside the organization scope,
  the note carries no tag of the subject namespace (registered or not) and no state-note tag,
  and the name is neither number-led nor a history name (`-history-`). It is advisory: it adds
  no tool and no input field, and
  changes neither the tool schemas nor the memory protocol contract version. The essential
  profile's `remember` does not show it, because its receipt carries no `organization` object.
  The hint looks forward: no write tool edits the frontmatter tags of an existing note, so it
  is about the next notes, and retagging existing notes goes through a reorganization
  manifest, decided by the owner. It uses the same "no subject tag" test and the same name
  matching as `datacron reorganize --dry-run --cluster-min N` (see
  [organization](organization.md#accumulation-series-and-name-clusters)), and like that
  option it ignores state notes, history notes and number-led names. The `name_clusters`
  block reports, after the fact and per folder, the groups of at least N such notes. Known limit: a
  project whose name starts with a registered alias (a `heimdall-rs` note when only `heimdall`
  is registered) gets the hint for the shorter subject until its own subject is registered; the
  conditional wording of `next_step` covers that.

`subject_state` carries `subject_tag`, `subject_notes` (notes carrying the tag, in any folder),
and one entry per state note with `rel_path`, `last_verified` and `newer_notes`: the notes of
the subject dated (`created`, then `updated`) strictly after that `last_verified`, excluding
state notes and `-history-` splits. `newer_notes` is `null` when the state note was never
verified. A growing count means the state note is behind; fold the newer notes, then set
`last_verified`. At most eight state notes are listed; `state_notes_omitted` counts the rest.

When the vault declares [review windows](organization.md#review-windows) per note type, every
`session_context` source, every `recall` result and every `get_note` read carries a `freshness`
object. A source that is `stale`, `unverified` or `invalid` is re-verified before it is relied
on; once re-verified, set its `last_verified` with `set_frontmatter`. The memory contract
(1.3.0) carries this guidance for the standard profile; a missing `freshness` field is no
verdict. The essential profile gets it from the `recall` description only.

## Enrich people and preserve commitments

Read the existing person record before attributing an interaction. Match professional context,
not just a name. Ask a short clarification if identity is ambiguous. Preserve role changes,
dated interactions, original evidence, reciprocal commitments and next discussion points.
Reuse the existing history heading and link the original meeting; do not copy entire transcripts.

Use `prepare_follow_up(records=[...])` for structured revisions in existing canonical notes.
Each record supplies `record_id`, `revision`, `kind`, `target_path`, `target_id`, `expected_hash`,
`heading`, `source_path`, `source_hash`, `source_excerpt`, and `summary`. Kinds are `action`,
`interaction`, `decision`, `objective`, and `project_state`. Unknown `event_date`, `owner` and
`due_date` remain null. Status is `unknown`, `proposed`, `open`, `in_progress`, `waiting`,
`completed`, or `cancelled`; a proposal is not an agreed commitment.
The tool description repeats the record schema clause by clause (required fields, identifier,
hash and ULID patterns, enumerations, text bounds, nullable fields and defaults) plus the
runtime limit on records per call, because some MCP clients present the schema without its
definitions or patterns; the schema itself is unchanged.

Targets tagged `memory/contact`, paths under `people/`, and interactions require `identity_confirmed=true` and a
nonempty `identity_basis`. That is caller-supplied confirmation, not identity inference by the
server. Sources must already exist: capture a conversation/meeting through existing writers
before preparing its follow-up. Target history headings must exist exactly once at H2-H6.
Use existing creation conventions for new subjects; this tool does not create files or folders.

The preparer verifies live IDs, hashes, exact excerpts, history headings and revision chains.
It also refuses a record whose source note is the target note itself (by ID or path), a
`source_excerpt` shorter than 20 non-blank characters, an `event_date` later than tomorrow
(UTC), and a `due_date` earlier than the `event_date`. These refusals carry code
`follow_up_validation_failed` and a `next_action`; more than the per-call record limit returns
`follow_up_record_count_exceeded`. When retrieval redaction is on, it refuses secret-shaped
text in the persisted fields (`follow_up_sensitive_content`, naming the field) rather than
silently changing evidence; the rest of the source note is not examined. It does not establish that a summary follows logically from its excerpt,
that a caller-supplied deadline was agreed, or that identity confirmation is truthful.

Prepared plans group records by target note and provide `append_journal` arguments, a fresh
CAS hash and stable `request_id`. Apply sequentially, require `indexed:true`, then reread.
An uncertain write must retrieve/replay its original request. A CAS conflict requires rereading
and preparing remaining work again. Multi-note completion is not atomic. The preparer remains
available in read-only mode and reports `writes_enabled=false`; it never claims persistence.

Keep record IDs stable and canonical within one note. An identical revision is detected as
already recorded; different content under that revision is refused. A new revision references
the latest `previous_revision`. Semantic duplicates under different IDs or in different notes
are not automatically detected. Do not manually edit the integrity-protected revision blocks;
append a correction revision. Normal narrative sections remain editable.

## Read current state

`get_follow_up(note_paths=[...], include_closed=false)` validates stored envelopes and returns
the latest structured revision per record identity, hiding completed/cancelled records by
default. Older revisions remain in the note and history. It reports legacy notes explicitly:
unstructured prose is not parsed, and an empty result does not mean no commitments exist.
Source freshness is labelled `not_revalidated`; reread original evidence when needed.
The note's `updated` and operation history provide capture evidence; they do not replace the
record's event date. Output truncation is explicit. A malformed/tampered envelope causes refusal.

When `next_offset` is not null, repeat the call with `offset=next_offset` and
`expected_snapshot=snapshot_hash`, keeping `note_paths` and `include_closed` unchanged.
`total` counts matching current records; `omitted` counts records after this page. Continue
until `next_offset` is null. Any requested-note or filter change invalidates the snapshot;
restart at offset zero without `expected_snapshot` on `follow_up_snapshot_changed`.
A negative offset, or an offset beyond `total`, returns `follow_up_offset_invalid`.
If a single record cannot fit, `follow_up_record_too_large` requests a larger
`DATACRON_MAX_RESULT_TOKENS` budget or a paginated `get_note` read instead of returning
an empty page that cannot advance. Returned text is sandboxed even for older revisions;
stored bytes and revision integrity remain unchanged.

For weekly reviews, interviews, handovers and recurring meetings, collect relevant canonical
notes, read current records, then consult the dated original sources and legacy prose. Keep
observations separate from evaluations. A stored deadline is not a scheduled reminder.
No scheduler, external message sending or automatic inbox/calendar collection is added.

## Check distribution

```text
datacron protocol status --client all --scope user
datacron protocol status --client cursor --scope project --project PATH
datacron protocol install --client codex-cli --scope user
```

Status is read-only JSON: `current`, `outdated`, `missing`, `invalid`, `manual` or `unverified`.
Expected version/hash and detected block evidence are separate from `activation` and `behavior`,
which remain `unverified`. Cursor global rules need manual installation. At user scope Cursor
reports `invalid`, with its `path`, when `~/.cursorrules` or `~/.cursor/rules/datacron.mdc`,
files earlier releases wrote, cannot be read as UTF-8 or carry broken protocol markers: the
installer refuses to migrate them until they are fixed by hand. A legacy file behind a link (or
with a linked `.datacron-backup`) whose block would be removed with other content left around
it is reported `invalid` with `"reason": "linked"`, and the installer refuses before changing
anything: remove the Datacron block from the link target by hand, or replace the link with a
regular copy. A link that holds only the block is removed and its target left alone. A
permission error can still stop the migration part-way. Claude Desktop is `manual` too:
it has no rules file, and its chat does not present the MCP server instructions
to the model, so the contract reaches it only through the user's Claude preferences. Paste
there the first sentence of the contract, printed by `datacron protocol install --client
claude-desktop`: "Begin memory-dependent work with session_context; if unavailable, read
_memory/INIT.md with get_note." The `session_context` result carries the full contract text
in `contract.instructions`, so a model that follows that one line reads the rest from the
server. Neither client can be certified by file inspection. Refresh owned blocks with the
existing installer and
restart the server/client so cached tool catalogs and instructions are reloaded. The previous
server can still fall back to `get_note` until it is upgraded.

`datacron doctor` reads the same states for user scope only (project-scope rules are not
inspected) and warns on `outdated` and `invalid`. The installer
will not repair an `invalid` file (for example duplicated or out-of-order
`datacron:protocol:begin` markers, or bytes that are not valid UTF-8): fix it by hand as the
remediation says, then run the installer. `manual` clients are listed in the details, and
`missing` and `unverified` clients are ignored: none of them warn.

## Upgrade to 2026.0905.01

Install the new Datacron version, then refresh the selected client block with
`datacron protocol install --client codex-cli --scope user` (adjust the client as needed).
Reconnect the MCP server in the application: an existing session may retain old tools and
instructions. Verify that `session_context`, `prepare_follow_up`, and `get_follow_up` are
available in the tool list.

Run `datacron protocol status --client all --scope user` to inspect distribution, then open a
fresh session and request project context. A current file does not certify loading or model
behavior.

No Markdown note migration is required. Existing prose actions remain available in their
sources and do not automatically become structured revisions. Existing write permissions
continue to apply. This upgrade does not schedule reminders.

## Validation boundaries

`tests/fixtures/memory_discipline/scenarios.json` contains eight synthetic workflows. Integration
tests exercise preparation, existing writers, receipts and current projections. Additional tests
cover ambiguity, stale sources, long notes, hostile content, budget refusal, duplicate revisions,
partial completion, tampered history and read-only operation. These are deterministic product
tests, not live-model evaluations.

For each actual client/model version, run fresh sessions on these fixtures and after context
loss. Inspect tool traces for bootstrap, source reads, complete commitments, correct identities,
unknown dates, write receipts and rereads. Record client/model/contract versions and failures;
do not infer universal compliance from one successful run. No live client is certified by the
installation tests alone.
