<img src="https://raw.githubusercontent.com/VBlackJack/Datacron/main/docs/assets/datacron-icon.png" alt="Datacron icon" width="96">

# Datacron

> Datacron gives your AI assistant a memory that lasts between conversations: it saves
> decisions, people and project facts as plain Markdown notes on your computer, finds them
> when you ask, and lets you see and undo everything it wrote.

**English** | [Français](https://github.com/VBlackJack/Datacron/blob/main/README.fr.md)

<!-- mcp-name: io.github.VBlackJack/datacron -->

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://github.com/VBlackJack/Datacron/blob/main/LICENSE)
[![Python: 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)](https://github.com/VBlackJack/Datacron/blob/main/pyproject.toml)
[![MCP: local stdio](https://img.shields.io/badge/MCP-local_stdio-purple)](#mcp-tools)
[![CI](https://github.com/VBlackJack/datacron/actions/workflows/ci.yml/badge.svg)](https://github.com/VBlackJack/datacron/actions/workflows/ci.yml)

Datacron is a local MCP server: it lets Claude, Codex, Gemini, or another stdio MCP client
query and maintain a Markdown vault without sending the whole vault into the context.

## Try it in 5 minutes (Windows)

1. Download `Datacron-Setup.exe` from the
   [latest Release](https://github.com/VBlackJack/datacron/releases/latest) and double-click it.
   No Python, no terminal, no administrator rights. The installer is not signed, so Windows may show
   a blue window: only for this file from that page, after
   [checking it against `SHA256SUMS`](https://github.com/VBlackJack/Datacron/blob/main/docs/en/installation-windows.md#check-the-file-recommended),
   click **More info**, then **Run anyway**.
2. Pick your notes folder as the vault and leave **Index my notes now (recommended)** checked. Your assistant can read
   the notes but not change them: writing stays off unless you tick it.
3. Finish, then restart Claude Desktop (or your client) so it loads Datacron. Claude Desktop does
   not present the server instructions: copy this line into the preferences of Claude (the installer
   does not show it):

   ```text
   Begin memory-dependent work with session_context; if unavailable, read _memory/INIT.md with get_note.
   ```

   With Cursor, [one block of rules is pasted by hand](https://github.com/VBlackJack/Datacron/blob/main/docs/en/installation-windows.md#after-the-installation).
4. Ask: "Find the notes for my project and summarize its status with sources."
5. Optional: in a new terminal, run `datacron demo`. It creates a temporary sample vault, runs a
   confined write, an audited update and a revert, then deletes the sample vault.

Full guide: [Windows installation](https://github.com/VBlackJack/Datacron/blob/main/docs/en/installation-windows.md).
Other platforms: see [Installation](#installation).

## What can you do with Datacron?

Recover project context, prepare for a conversation, and keep track of commitments.
Datacron gives your assistant durable memory in readable, editable Markdown. Your notes
remain usable independently of the client you choose.

| Need | Example request to your assistant |
|---|---|
| Resume a project | "Where did we leave off? Find the decisions and next actions." |
| Prepare a meeting | "Summarize our recent conversations and open points, with sources." |
| Remember a person | "Who is this person, how have we interacted, and what should we follow up on?" |
| Track objectives | "Find the commitments and achievements relevant to my next review." |
| Preserve a reliable record | "Save this decision, link it to the project, and verify that it was stored." |

The assistant orchestrates these requests using the available tools and granted permissions.
A shared protocol guides reading, people updates, and write verification. Ambiguous identities
require clarification; storing a deadline does not schedule a reminder.
[Explore daily follow-up](https://github.com/VBlackJack/Datacron/blob/main/docs/en/memory-discipline.md).

**Offline library:** build a browsable Markdown
library for Obsidian or another local reader, with a home page and topic indexes.
Review proposed rewrites, splits and archives before changing the source vault.
See the [offline library guide](https://github.com/VBlackJack/Datacron/blob/main/docs/en/human-library.md) and the
[2026.0913.02 release notes](https://github.com/VBlackJack/Datacron/blob/main/docs/en/offline-library-release-notes.md).

**Start here:** [install](#installation) · [first session](#first-session) ·
[user guide](https://github.com/VBlackJack/Datacron/blob/main/docs/en/user-guide.md) · [MCP reference](#mcp-tools) ·
[privacy](#privacy-and-security).

## Installation

### Windows: one double-click installer

The easiest way on Windows: download `Datacron-Setup.exe` from the
[latest Release](https://github.com/VBlackJack/datacron/releases/latest), double-click it,
and pick your vault. No Python, no terminal, no administrator rights; Datacron registers
itself with your AI clients automatically. Full guide:
[Windows installation](https://github.com/VBlackJack/Datacron/blob/main/docs/en/installation-windows.md).

### Python: from PyPI

Install into a virtual environment or with `pipx install datacron`: on Windows, a plain
`pip install` outside a virtual environment can put `datacron.exe` in a Scripts folder that is
not on your `PATH`.

```bash
python -m pip install datacron
datacron setup
```

### From source

From a clone of the repository:

```bash
python -m pip install -e ".[dev]"
```

Or, to install only the application:

```bash
python -m pip install -e .
```

### Standalone binaries

Each [Release](https://github.com/VBlackJack/datacron/releases/latest) also attaches one
standalone download per platform, with no Python required, and a `SHA256SUMS` file:

| Platform | Asset |
|---|---|
| Windows (x64) | `datacron-windows-x64.zip` |
| macOS (Apple silicon, arm64 only) | `datacron-macos-arm64` |
| Linux (x64) | `datacron-linux-x64` |

Check the download against `SHA256SUMS` before running it. On Windows, extract the whole
`datacron` folder: `datacron.exe` needs the `_internal-<version>` folder beside it. The other
two are single binaries. Each bundles the full CLI, including `datacron setup`.
`datacron-windows-x64.exe` is no longer published; a script that downloads it must download
`datacron-windows-x64.zip` and extract the whole folder.

### Requirements

These apply to every installation route:

- Python 3.11+ (not needed with the Windows installer)
- `ripgrep` available on the `PATH` for `search_regex` (recommended; the Windows installer already includes it, PyPI installs do not); without it that tool falls back to a slower scan of indexed chunk bodies
- a folder of Markdown notes
- a supported stdio MCP client, such as Claude Desktop, Codex CLI, or Gemini CLI

## First session

1. Choose your notes folder with the installer or `datacron setup`.
2. Reconnect Datacron in your MCP client to load the tools and instructions. The Claude
   Desktop chat does not present the server instructions: paste the session start line shown above
   into your Claude preferences; `datacron protocol install --client claude-desktop` prints it too
   (see [setup](https://github.com/VBlackJack/Datacron/blob/main/docs/en/setup.md)).
3. Ask: "Find the notes for my project and summarize its status with sources."

To see what Datacron does before you point it at real notes, run `datacron demo`: it creates a
temporary sample vault, runs a confined write, a search with secret redaction, an audited update
and a revert, then deletes the sample vault.

For memory sessions, `session_context` returns bounded context and the shared protocol.
`prepare_follow_up` prepares sourced updates; existing writers apply them according to
permissions. `get_follow_up` retrieves the latest structured revisions. Existing prose notes
remain readable and are not automatically converted.

The server operates locally. Your client may send returned excerpts to its model provider;
see [privacy and security](#privacy-and-security).

For cached session contracts, archive ranking, resumable write tracking and
conversation evaluation, see [daily workflow improvements](https://github.com/VBlackJack/Datacron/blob/main/docs/en/daily-workflows.md).

## Quick start

The easy path - one command detects your AI clients, initializes the vault, indexes it, and
registers Datacron everywhere:

```bash
datacron setup            # interactive: asks for the vault and each option
datacron setup --yes --vault /path/to/vault --scope user   # unattended
```

`--yes` accepts every default without prompting, so it needs to know the vault: pass `--vault`,
set `DATACRON_VAULT_ROOT`, or run it from a folder that already holds `.datacron/VAULT.yaml`.
`--scope user` keeps client configuration files out of the vault folder.

See the [installation guide](https://github.com/VBlackJack/Datacron/blob/main/docs/en/setup.md) for options (`--client`, `--scope`, writing,
durability). Or step by step:

```bash
datacron init /path/to/vault
datacron index --vault /path/to/vault
datacron status --vault /path/to/vault
datacron mcp install --client claude-desktop --vault /path/to/vault
```

The `mcp install` subcommand above is dedicated to Claude Desktop and cannot name a separate
memory vault: for that layout, use
`datacron setup --client claude-desktop --scope user --vault V --memory-vault M`. For Codex CLI, Gemini CLI,
Antigravity, LM Studio, Cursor, and the other clients, use multi-client setup with
`datacron setup --client <identifier>` or auto-detection with `--client all`.

### Add to LM Studio

LM Studio 0.3.17+ has one user configuration and no project scope. The preferred command is:

```bash
datacron setup --yes --vault "VAULT_PATH" --client lmstudio --scope user
```

For a Python installation where `datacron-mcp` is on `PATH`, the equivalent read-only
configuration can also be imported with this official deeplink:

[Add to LM Studio](lmstudio://add_mcp?name=datacron&config=eyJjb21tYW5kIjoiZGF0YWNyb24tbWNwIiwiYXJncyI6W10sImVudiI6eyJEQVRBQ1JPTl9WQVVMVF9ST09UIjoiPFlPVVJfVkFVTFQ%2BIiwiREFUQUNST05fUkVBRF9QQVRIUyI6IjxZT1VSX1ZBVUxUPiIsIkRBVEFDUk9OX0RVUkFCSUxJVFkiOiJiZXN0LWVmZm9ydCJ9fQ%3D%3D)

The link imports this example. Open LM Studio's MCP editor and replace both
`<YOUR_VAULT>` placeholders before starting the server:

```json
{
  "mcpServers": {
    "datacron": {
      "command": "datacron-mcp",
      "args": [],
      "env": {
        "DATACRON_VAULT_ROOT": "<YOUR_VAULT>",
        "DATACRON_READ_PATHS": "<YOUR_VAULT>",
        "DATACRON_DURABILITY": "best-effort"
      }
    }
  }
}
```

The example does not enable write tools. CLI setup is safer for packaged installations
because it writes the actual executable path automatically.

Small local models choose better from a short tool list: add `--tool-profile essential` to the
setup command above (or set `DATACRON_TOOL_PROFILE=essential` in the `env` block) to register the
5-tool [essential profile](https://github.com/VBlackJack/Datacron/blob/main/docs/en/essential-profile.md).

Restart the configured client or clients after installation.

To run the server manually:

```bash
datacron mcp serve --vault /path/to/vault
```

The direct script entry used by the installer is also available:

```bash
datacron-mcp
```

`datacron-mcp` reads the vault from `DATACRON_VAULT_ROOT`.

## Configuration

`datacron init` creates `.datacron/VAULT.yaml`. That file can carry vault-local
configuration, notably query expansion:

```yaml
query_expansion:
  supervision: [monitoring]
  sauvegarde: [backup]
  restauration: [restore]
  chiffrement: [encryption]
  sécurité: [security]
  validité: [validity]
  certificat: [certificate]
```

Useful environment variables:

| Variable | Default | Role |
|---|---:|---|
| `DATACRON_VAULT_ROOT` | unset | primary user documentation vault root (fallback after `--vault`; the current directory is accepted only when it contains `.datacron/VAULT.yaml`) |
| `DATACRON_MEMORY_ROOT` | unset | optional dedicated memory vault root hosting `.datacron/` and `_memory/` (Dual-Vault mode) |
| `DATACRON_EXTRA_READ_VAULTS` | empty | optional read-only secondary vault mounts (`prefix=path` separated by OS path separator or JSON object) |
| `DATACRON_READ_PATHS` | empty | read allowlist; client setup sets it to the vault(s) |
| `DATACRON_WRITE_PATHS` | empty | write allowlist; empty = write tools disabled |
| `DATACRON_POLICY_FILE` | unset | optional explicit overlay for locked enterprise `policy.yaml` (merges at the strictest ceiling per field with the OS policy path) |
| `DATACRON_BLOCK_SECRET_WRITES` | `false` | opt-in write secret guard rejecting a write when the resulting note holds a high-confidence credential it did not already hold (the notes of a manifest are checked whole, its `VAULT.yaml` is compared with the current file) |
| `DATACRON_MAX_RESULT_COUNT` | `20` | maximum number of results returned (`list_notes` pages may reach 100) |
| `DATACRON_MAX_RESULT_TOKENS` | `8000` | token budget for search results |
| `DATACRON_REPAIR_MIN_INTERVAL_SECONDS` | `30` | minimum interval between repair-on-read sweeps; `0` = every read |
| `DATACRON_GET_NOTE_MAX_TOKENS` | `25000` | budget for `get_note(format="full")` |
| `DATACRON_MAX_READ_RESPONSE_CHARS` | `131072` (minimum `4096`) | serialized JSON ceiling for `get_note` and `list_notes`, including metadata, envelopes, and escaping |
| `DATACRON_SESSION_CONTEXT_SECTIONS` | `{}` (no section selected) | JSON mapping of note paths to heading paths for bounded [orientation excerpts](https://github.com/VBlackJack/Datacron/blob/main/docs/en/note-sections.md) |
| `DATACRON_CHUNK_MAX_TOKENS` | `1024` | target maximum chunk size |
| `DATACRON_RIPGREP_PATH` | `rg` | ripgrep binary |

Path lists use the OS separator (`:` on Unix, `;` on Windows).

## Writing

Writes are deliberately OFF by default. Without `DATACRON_WRITE_PATHS`, write tools return a
clear error and create no file.

To enable writing to a specific subfolder:

```powershell
$env:DATACRON_VAULT_ROOT = "C:\Notes"
$env:DATACRON_READ_PATHS = "C:\Notes"
$env:DATACRON_WRITE_PATHS = "C:\Notes\_memory"
datacron mcp serve --vault C:\Notes
```

`datacron setup` can also apply the allowlist machine-wide (user environment
variable, opt-in) so every MCP client inherits it; default: `_memory`, `_drafts`,
`_journal`. See the [setup guide](https://github.com/VBlackJack/Datacron/blob/main/docs/en/setup.md).

Available write tools:

- `create_note_ai`: creates a typed Markdown note, without overwrite.
- `append_journal`: adds an entry under a heading of a note; a missing heading is created as a level-2 section at the end of the note.
- `set_frontmatter`: updates lifecycle fields, the `rejected` options list, and the monotone `last_id` counter without modifying the Markdown body.
- `patch_note_preamble`: replaces or removes the Markdown preamble before the first recognized Markdown heading (ATX or Setext), with mandatory CAS control.
- `patch_note_section`: replaces the content under an existing heading with CAS control.
- `delete_note_section`: explicitly deletes an H2-H6 section (ATX or Setext) and its subtree.
- `rename_note_section`: renames only the title of an H2-H6 section (ATX or Setext).
- `move_note_section`: previews or commits an exact H2-H6 subtree move within a note, with mandatory CAS.
- `revert_note`: restores the exact bytes of a version kept in history.
- `apply_organization_manifest`: validates and then applies a local content-addressed bundle
  after confirmation bound to the exact admitted organization pre-state.

Guarantees:

- strict note confinement within `DATACRON_WRITE_PATHS`; organization-batch note sources and
  targets must also stay inside the unchanged live `organization.scope` and pass the live
  note-admission policy, including exclusions
- two internal exact-CAS targets for an organization batch: `.datacron/VAULT.yaml`, only to change
  the top-level `organization` mapping without changing `organization.scope`, and
  `.datacron/ulids.json`, only when Datacron derives the key migration required by a
  `move_replace_exact`
- atomic overwrite via temporary file + `os.replace`
- content-addressed history before modifying an existing note
- synchronous `reconcile()` after a normal write; immediate searchability is guaranteed only when
  reconciliation succeeds
- local audit log
- for an organization manifest: crash-consistent recovery and atomic replacement of each file;
  simultaneous visibility across several paths is not guaranteed

Concurrent multi-machine mode is not supported for writes: keep a single-writer rule on the
vault.

For `apply_organization_manifest`, also stop every other Datacron client and server during the
maintenance window. Before applying, keep a verified byte-exact backup outside the vault of the
affected notes and the complete `.datacron` directory until every post-commit check is green
([`datacron export`](docs/en/backup-and-transfer.md) makes one). Call
`mode="validate"` first, review the bounded hashes it returns, then reuse
the exact `confirmation_token` with `mode="apply"`. The token binds the manifest and payloads, all
admitted Markdown notes inside `organization.scope`, the exact vault configuration and identity
sidecars, and the projected report. It deliberately does not bind unrelated note bytes outside
`organization.scope`. A change to any authenticated component invalidates the confirmation before
mutation. `history_mode=full` is required at validation time. If Datacron derives identity-sidecar
case-collision cleanup, also review `identity_sidecar_case_canonicalization_count` and its
content-free SHA-256 before applying; both proofs are token-bound and retained in the durable
receipt.
An existing `replace_exact` source without a frontmatter `id` is accepted when the ULID sidecar
maps its exact path to the identity named by the manifest and the payload writes that `id` into
frontmatter; an existing `move_replace_exact` source must carry its `id` in frontmatter. If the
batch is already durably committed but index reconciliation or the planner oracle fails, the
response says so explicitly (`committed_index_incomplete` or `committed_report_mismatch`) and the
same call can be retried with the same token.
An organization-batch blocker is reported by `datacron ops inspect` with a `pending_batch_` reason
and both single-note repair actions unavailable; use the full offline rollback procedure in the
operational-health guide rather than repairing or quarantining one member.

## Available capabilities

Datacron indexes a folder of Markdown notes, exposes a local MCP server, then returns the
relevant notes or chunks to the client instead of a full dump. The vault stays an ordinary
Markdown folder: Datacron only adds a `.datacron/` sidecar for the index, logs, internal
ULIDs, history, and the operation journal. The one exception is `datacron setup` at project
scope, which is part of the default: it also writes each detected client's project config
into the vault root, such as `.mcp.json`, `.cursor/mcp.json`, `.gemini/settings.json`,
`.agents/mcp_config.json`, `.codex/config.toml` or `.vscode/mcp.json`. Those files carry
machine-local absolute paths, so a synced vault carries them to every machine. Pass
`--scope user` to keep the vault free of them.

| Surface | Current state |
|---|---|
| Vault reading | `list_notes`, `get_note`, resources `datacron://vault/map`, `vault/info`, `policy/active` |
| Search | SQLite FTS5/BM25, single-word, multi-word phrase, hyphenated and diacritic-insensitive `query_expansion`, `freshness` verdicts, temporal re-rank, `ripgrep` via `search_regex` |
| Local graph | Wikilinks and backlinks via `get_backlinks` |
| Writing | 9 confined note tools + 1 organization batch, journaled and disabled by default without `DATACRON_WRITE_PATHS` |
| MCP transport | Python MCP SDK v2 through `MCPServer`, local stdio only; modern `2026-07-28` protocol and legacy `2025-11-25` compatibility, with no HTTP listener |
| Index | `datacron index` incremental, `datacron reindex` full, conditional repair on read |
| Organization | Optional `organization` block in `VAULT.yaml`; `datacron reorganize --dry-run` measures the gap read-only, `apply_organization_manifest` applies |
| Evaluation | `datacron eval` over the real MCP pipeline: recall@k, MRR, nDCG, freshness, latency, and payload tokens |
| Guided setup | `datacron setup`: init + index + MCP registration in one command (`--memory-vault`, `--single-vault`, `--preset enterprise-readonly` or `team-runbook`, `--from-template`) |
| Graphical control panel | `datacron companion`: local graphical control panel (`127.0.0.1`, 9 tabs) for topology, search, graph diagnostics, journal archiving, MCP clients, audit export (JSON/CSV), memory inbox, Diagnostics with the figures of the vault (`GET /api/stats`), and CAS settings |
| Enterprise & CI governance | Locked `policy.yaml` ceilings, `datacron doctor` (`--support-bundle`), `datacron stats`, `datacron scan-secrets`, `datacron check --format sarif`, `datacron audit export`, `datacron policy`/`template`, `datacron glossary import`, and `datacron demo` |
| Backup & transfer | Datacron backs up, exports and imports a vault: `datacron backup` for scheduled regular backups, `datacron export` and `import` to move to another computer, `--include-docs` to take every file of the vaults. To get the notes back from a copy, the Companion needs no command: **Get my notes back from a copy**. To put on the internet or on a stick a copy that only 8 words open: **Make a locked copy** ([guide](https://github.com/VBlackJack/Datacron/blob/main/docs/en/backup-and-transfer.md)) |
| Clients | Auto-detect and register via `datacron setup --client all`: Claude Desktop, Claude Code, Cursor, Gemini CLI, Antigravity, LM Studio, Codex CLI, Windsurf, VS Code |
| Daily memory | `session_context`, `prepare_follow_up`, `get_follow_up`: bounded context, sourced follow-up, and structured state |
| Graph & Compaction | `datacron graph-health` (broken links, orphans, hubs, cross-vault links) and `datacron compact-memory` (monthly journal digests) |
| Memory protocol | Shared versioned server/client contract; `protocol status` checks distribution, not model behavior |
| Distribution | Windows installer (`Datacron-Setup.exe`), standalone executable (PyInstaller) with no Python required, PyPI package, or installation from source |

## MCP Tools

The tables below list the standard profile (23 tools). For assistants that choose better from a
short list, `DATACRON_TOOL_PROFILE=essential` registers 5 tools instead: `remember`, `recall`,
`what_changed`, `get_note` and `get_health`. See the
[essential tool profile](https://github.com/VBlackJack/Datacron/blob/main/docs/en/essential-profile.md).

### Reading

| Tool | Description |
|---|---|
| `session_context` | Bounded session context and versioned common protocol. |
| `prepare_follow_up` | Prepare sourced follow-up plans without writing. |
| `get_follow_up` | Latest structured follow-up revisions with snapshot-bound pagination. |
| `list_notes` | returns a paginated list, filterable by folder, tags, and frontmatter key/value pairs, with ULID, title, tags, aliases, and dates |
| `get_note` | reads a note, an exact heading subtree, or a point-in-time version (`as_of`), with pagination, chunk lookup, or a heading outline |
| `search_text` | runs a BM25 search on the FTS5 index with ranked snippets, `freshness` verdicts when review windows exist, and stale notes demoted by default |
| `search_regex` | runs a regex search via ripgrep and resolves the found lines to indexed chunks |
| `get_backlinks` | returns chunks whose wikilinks target a ULID or a resolved alias |

### Writing

| Tool | Description |
|---|---|
| `create_note_ai` | creates a new typed `_memory` note, confined to allowed paths, without overwrite and with a durable journal |
| `append_journal` | adds a Markdown entry under a heading (created at the end of the note if missing), with confinement, exact history, and atomic write |
| `set_frontmatter` | updates allowed lifecycle fields, `rejected`, the monotone `last_id` counter, and `updated`, preserving the Markdown body |
| `patch_note_preamble` | replaces or removes the preamble before the first recognized Markdown heading (ATX or Setext), with mandatory CAS and suffix preservation |
| `patch_note_section` | replaces the content of an existing heading with CAS, exact history, and preservation of other sections |
| `move_note_section` | previews or commits an exact subtree move beneath an existing heading in the same note |
| `delete_note_section` | explicitly deletes an H2-H6 section (ATX or Setext) and its subtree, with optional CAS and exact history |
| `rename_note_section` | renames the title of an H2-H6 section (ATX or Setext) without modifying its content or subtree |
| `revert_note` | restores a note from its content-addressed history; the operation stays durable, reversible, and audited |
| `apply_organization_manifest` | validates a local content-addressed bundle containing at least one exact note operation and/or an exact `organization` configuration replacement, then applies its declared members and any required derived ULID-sidecar migration under CAS; application is journaled and crash-consistent |

### Operational

| Tool | Description |
|---|---|
| `get_health` | returns the real state of index freshness, integrity, checksum, durability, and invariants |
| `get_write_progress` | Inspect multi-note write receipts, conflicts and current indexing without retrying writes. |
| `get_note_history` | lists the committed operation metadata of a note without reading historical content or modifying the journal |
| `audit_query` | queries operation metadata by period, tool, or note without modifying the journal or the vault |

### Advisory (experimental)

| Tool | Description |
|---|---|
| `contradiction_scan` | live, deterministic, bounded scan of contradictions/refinements between sections; proposes and confirms an explicit CAS call read-only, without ever writing automatically |

MCP resources:

- `datacron://vault/map`
- `datacron://vault/info`
- `datacron://policy/active`

Project runbooks use a separate tool, `runbook_capture`, which files each durable project fact
in that project's runbook. See [Runbooks](https://github.com/VBlackJack/Datacron/blob/main/docs/en/runbooks.md).

## Search

`search_text` combines several signals:

- FTS5/BM25 for the base lexical score
- a heavier weight on the note title and heading trail than on the chunk body, so a
  note about a subject outranks a note that merely mentions it
- single-word, multi-word phrase, and hyphenated `query_expansion` configured in `VAULT.yaml` (or imported via `datacron glossary import`)
- conservative temporal re-rank:
  - a note referenced in another note's `supersedes` is strongly demoted
  - `confidence: low` and `confidence: needs_verification` apply a light penalty
  - `include_superseded=true` brings historical notes back up
- optional scope: `folder`, `tags`, and `frontmatter` narrow the searched notes with the
  same semantics as `list_notes`; the response echoes the filters actually applied
- optional grouping: `group_by_note=true` keeps the best chunk of each note and reports how
  many of its chunks matched, which cuts the returned tokens by about 40 percent on the eval
  corpus

`search_regex` stays literal: it applies neither query expansion nor temporal re-rank.

<details>
<summary>Historical search measurements - July 17, 2026</summary>

These measurements cover 19 questions and one configuration. They are not a benchmark of
the current release or a guarantee for another vault.

Local measurement of the `tool/impl` pipeline actually received by the agent, 19 questions,
8k-token / 20-result configuration, July 17, 2026:

```text
recall@5       0.89
recall@10      0.95
recall@20      0.95
MRR            0.73
nDCG@10        0.79
latency p50    57 ms
latency p95    276 ms
payload tokens 90567
```

On this historical set, tool-level recall@5 matched the BM25 store. Use `datacron eval`
with a suitable question set to measure behavior on your own notes.

</details>

## Privacy and security

- Datacron does no telemetry.
- Datacron calls no cloud LLM.
- The MCP client, for example Claude, Codex, or Gemini, may send the chunks that Datacron
  returns to its provider. Datacron does not send it the full vault.
- Content returned to clients is wrapped in `<vault_content>...</vault_content>`.
- Results are bounded by count and by token budget.
- Filesystem access is confined by `DATACRON_READ_PATHS` and `DATACRON_WRITE_PATHS`, with non-overridable OS-level ceilings via `policy.yaml` / `DATACRON_POLICY_FILE`.
- Likely secrets are redacted in logs and in the text returned to clients, and `DATACRON_BLOCK_SECRET_WRITES=true` (or `block_secret_writes: true` in `policy.yaml`) rejects, before commit, a write whose resulting note holds a high-confidence credential it did not already hold (the notes of a manifest are checked whole, its `VAULT.yaml` is compared with the current file).
- MCP operations are audited in the local logs and exportable via `datacron audit export --format json|csv` (`chain_verified` proof + spreadsheet formula neutralization).

## CLI commands

```bash
datacron companion                  # launch the local graphical control panel (127.0.0.1)
datacron setup                      # guided path: init + index + client config
datacron setup --yes --vault /path/to/vault  # all defaults, no prompts
datacron setup --client all --scope both --vault /path/to/vault
datacron setup --vault /path/to/docs --memory-vault /path/to/memory  # Dual-Vault setup
datacron migrate-memory --vault /path/to/docs --memory-vault /path/to/memory
datacron graph-health --vault /path/to/vault --json
datacron compact-memory --vault /path/to/vault --older-than-days 30 --dry-run
datacron compact-memory --vault /path/to/vault --older-than-days 30 --apply
datacron config get --vault /path/to/vault --json
datacron config set --vault /path/to/vault --expected-hash sha256:... --values-json '{"excluded_folders":[".git"]}'
datacron config set --vault /path/to/vault --values-file values.json   # Windows PowerShell 5.1 strips the quotes of --values-json: use a file
datacron setup --protocol           # also install client memory rules
datacron protocol install --client all
datacron protocol status --client all --scope user
datacron init /path/to/vault
datacron status --vault /path/to/vault
datacron index --vault /path/to/vault
datacron reindex --vault /path/to/vault
datacron scrub-init --vault /path/to/vault
datacron scrub --vault /path/to/vault
datacron reorganize --vault /path/to/vault --dry-run          # measure organization, read-only
datacron reorganize --vault /path/to/vault --dry-run --json   # stable machine-readable report
datacron eval --questions examples/eval-questions.example.yaml --vault /path/to/vault
datacron eval --questions local/golden.yaml --vault /path/to/vault --save-baseline
datacron eval --questions local/golden.yaml --vault /path/to/vault --compare --json
datacron setup --vault /path/to/vault --preset enterprise-readonly --client all --yes
datacron setup --vault /path/to/vault --from-template team-template.yaml --client all --yes
datacron demo
datacron doctor --vault /path/to/vault --json
datacron doctor --vault /path/to/vault --support-bundle support-bundle.json
datacron stats --vault /path/to/vault --json
datacron scan-secrets --vault /path/to/vault --format sarif
datacron check --vault /path/to/vault --format sarif --strict
datacron policy validate policy.yaml --json
datacron policy show
datacron policy schema
datacron template validate team-template.yaml --json
datacron template schema
datacron audit export --vault /path/to/vault --format csv --output audit.csv
datacron glossary import glossary.csv --vault /path/to/vault
datacron backup configure --vault /path/to/vault   # regular backups: choose what is saved and where
datacron backup run                 # back up now
datacron backup schedule            # one backup a day
datacron backup list
datacron backup verify ARCHIVE.zip
datacron export /path/to/datacron-move.zip --vault /path/to/vault      # one file, to move to another computer
datacron import /path/to/datacron-move.zip --vault /path/to/new-vault --dry-run
datacron library prepare --vault /path/to/vault --options options.json --output /path/to/new-folder
datacron ops inspect --vault /path/to/vault        # writes that were interrupted
datacron mcp serve --vault /path/to/vault
datacron mcp install --client claude-desktop --vault /path/to/vault  # Claude Desktop only
datacron unregister --client all --scope both --vault /path/to/vault
datacron protocol uninstall --client all
```

## Current limitations

- Lexical search only: no vector search or embeddings.
- No autonomous agent: the MCP client orchestrates.
- No concurrent multi-machine writes.
- Client detection in `datacron setup` is best-effort (a config directory or a binary on the
  `PATH`); an install in a non-standard location may be missed and can then be configured by
  hand.

## Documentation

Full index: [docs/en/index.md](https://github.com/VBlackJack/Datacron/blob/main/docs/en/index.md) | [Index français](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/index.md).

To get started:

- [Install on Windows (start here)](https://github.com/VBlackJack/Datacron/blob/main/docs/en/installation-windows.md)
- [User guide](https://github.com/VBlackJack/Datacron/blob/main/docs/en/user-guide.md)
- [Backup, export and import](https://github.com/VBlackJack/Datacron/blob/main/docs/en/backup-and-transfer.md)
- [Frequently asked questions](https://github.com/VBlackJack/Datacron/blob/main/docs/en/faq.md)
- [Installation and configuration guide](https://github.com/VBlackJack/Datacron/blob/main/docs/en/setup.md)
- [Use Datacron with Ollama](https://github.com/VBlackJack/Datacron/blob/main/docs/en/ollama.md)
- [Offline library and note consolidation](https://github.com/VBlackJack/Datacron/blob/main/docs/en/human-library.md)
- [Daily memory, people, and commitments](https://github.com/VBlackJack/Datacron/blob/main/docs/en/memory-discipline.md)
- [Essential tool profile](https://github.com/VBlackJack/Datacron/blob/main/docs/en/essential-profile.md)

Technical references:

- [Vault conventions (SPEC)](https://github.com/VBlackJack/Datacron/blob/main/docs/en/spec.md)
- [Vault organization](https://github.com/VBlackJack/Datacron/blob/main/docs/en/organization.md)
- [Runbooks](https://github.com/VBlackJack/Datacron/blob/main/docs/en/runbooks.md)
- [Read and reorganize note sections](https://github.com/VBlackJack/Datacron/blob/main/docs/en/note-sections.md)
- [Architecture and public surface](https://github.com/VBlackJack/Datacron/blob/main/docs/en/architecture.md)
- [Security boundary](https://github.com/VBlackJack/Datacron/blob/main/docs/en/security-boundary.md)
- [Integrity scrubber](https://github.com/VBlackJack/Datacron/blob/main/docs/en/integrity-scrubber.md)
- [Operational health and durability](https://github.com/VBlackJack/Datacron/blob/main/docs/en/operational-health.md)
- [Enterprise adoption guide](https://github.com/VBlackJack/Datacron/blob/main/docs/en/enterprise-adoption.md)
- [Freshness contract](https://github.com/VBlackJack/Datacron/blob/main/docs/en/freshness-contract-v1.md)

## Development

CI runs the invariants and the entire regression suite on Linux/Python 3.12 for changes limited to the READMEs, CHANGELOG, and Markdown pages under `docs/fr/` or `docs/en/`. A pull request that only changes the version literals runs six legs (Linux and Windows on Python 3.11-3.13). All other changes retain the full seven-leg matrix (the same six, plus macOS on Python 3.12). Publications require the full matrix, as do empty or unverifiable diffs. ShellCheck, the dependency audit, the declared dependency floor (`lowest-direct`), and the required `Quality gate` remain active in both paths. The first push of a new branch also uses the full matrix because no previous comparison point is available.

```bash
python -m pip install -e ".[dev]"
ruff check .
ruff format --check .
mypy
pytest
python scripts/check_invariants.py
```

`python scripts/check_invariants.py` is the local gate: run it with the commands above before
you push. CI runs the same checks, and runs the tests marked `invariants` once, within the
whole suite.

## License

Copyright 2026 Julien Bombled.

Licensed under the [Apache License, Version 2.0](https://github.com/VBlackJack/Datacron/blob/main/LICENSE).

[Reliable writes and quality gates](https://github.com/VBlackJack/Datacron/blob/main/docs/en/improvements.md)
