# Installation and configuration guide

**English** | [Français](../fr/setup.md)

This guide takes you from a folder of Markdown notes to a running Datacron server wired into
Claude Desktop or Claude Code. It complements the [README](../../README.md) and the
[user guide](user-guide.md). For symptom-first troubleshooting, see the
[frequently asked questions](faq.md).

> Datacron never modifies your notes unless you explicitly enable writing, and never sends
> anything to a cloud service. It adds a `.datacron/` folder next to your notes, and at the
> default project scope it also writes each detected client's project config into the vault
> root: `.mcp.json`, `.cursor/mcp.json`, `.gemini/settings.json`, `.agents/mcp_config.json`,
> `.codex/config.toml` or `.vscode/mcp.json`, depending on what is installed. Those files
> carry machine-local absolute paths. Pass `--scope user` to keep them out of the vault.

## Guided setup (the easy path)

A single command does everything - initialize the sidecar, wire the MCP client, and build
the index:

```bash
datacron setup
```

By default (`--client all`), it **detects every installed AI client and registers Datacron
with each**: Claude Desktop, Claude Code, Cursor, Gemini CLI, Antigravity, LM Studio,
Codex CLI, Windsurf, and VS Code. Each config is merged without clobbering existing servers (JSON or
TOML depending on the client). It asks questions with sensible defaults (vault location,
client, scope, writing, user-wide write environment, durability, read-only), then runs
`init`, registers the clients, indexes, and prints a per-client summary. An indexing failure
is deferred and never undoes client registration.

It also asks before two actions, and the proposed answer to both is **no**, which ends the run with
nothing written:

- creating a notes, memory, runbooks or write folder that does not exist. The default subfolders
  `_memory`, `_drafts`, `_journal` and `_runbooks` are created without a question;
- moving your AI assistants to another folder, when all of those it configures use another one
  today. It names both folders and prints the command that sends each assistant back.

With `--yes`, it creates the missing folders and says so, and it only names the folders when
assistants move. A script that runs `setup` without `--yes` and with a closed input now stops at
these questions.
Useful options:

- `datacron setup --yes --vault PATH` - accept every default, no prompts (unattended install). `--yes` needs to know the vault: pass `--vault`, set `DATACRON_VAULT_ROOT`, or run it from a folder that already holds `.datacron/VAULT.yaml`.
- `datacron setup --scope both` - write config at **user** and **project** scope (default); use `user` or `project` to restrict.
- `datacron setup --vault PATH --client claude-desktop` - target a single specific client.
- `datacron setup --vault PATH --client antigravity` - register Antigravity in its user and
  workspace MCP configurations.
- `datacron setup --vault PATH --client lmstudio --scope user` - register LM Studio in its
  user MCP configuration.
- `datacron setup --enable-write --write-path PATH` - enable writing on one explicit subfolder; without `--write-path`, the defaults are `<vault>/_memory`, `<vault>/_drafts`, and `<vault>/_journal` (or `<memory-vault>/_memory`, `<vault>/_drafts`, and `<vault>/_journal` when `--memory-vault` is set).
- `datacron setup --vault DOCS_PATH --memory-vault MEMORY_PATH` - separate the user documentation vault from the Datacron memory vault (`.datacron/` and `_memory/` live in `MEMORY_PATH`).
- `datacron setup --vault DOCS_PATH --single-vault` - return a Dual-Vault install to Single-Vault: the client entries drop `DATACRON_MEMORY_ROOT`. Without it, a rerun on the same vault keeps the memory vault its client entry already names, and a rerun on another vault starts in Single-Vault, unless `DATACRON_MEMORY_ROOT` is set in the shell (see "Environment memory vault" in section 12).
- **How a rerun treats an existing install**:
  - When the clients being configured have no entry for the vault yet, setup looks at the entries of the other installed clients, and only when none has one at those left by clients that are gone: it takes their memory vault when they all name the same one.
  - When entries use different memory vaults, or some are Single-Vault and others Dual-Vault, each keeps its own, a client with no entry for this vault is left untouched and not registered, and `--reset`, `--force` and team templates are refused until `--memory-vault` or `--single-vault` says which vault is meant.
  - A change of mode that would stop showing memory notes is announced with a warning; the run still proceeds.
  - Nested vault and memory roots are refused before any folder is created. A client whose entry would hold an overlapping `DATACRON_EXTRA_READ_VAULTS` mount is not written and is reported as failed.
  - The Claude Code snippet (and the Cursor fallback) is built on top of the entry already there, so pasting it keeps its write folders, tool profile and read-only mode.
  - Before a client file changes, it is copied to `<name>.datacron-backup`. That first copy is never overwritten; later versions get a dated name, and the five newest are kept.
  - `.datacron/VAULT.yaml` is copied beside itself in the same way before a change that would drop its comments, before `--reset` removes it, and before `--force` (`init` or `setup`) replaces it.
- `datacron setup --enable-write --machine-wide-write` - also opt in to the user environment allowlist for future clients.
- `datacron setup --durability strict --read-only` - strict durability and certified read-only mode.
- `datacron setup --preset enterprise-readonly` / `--preset team-runbook` - apply a preconfigured enterprise profile:
  - `enterprise-readonly`: certified read-only mode, strict durability, and the [essential profile](essential-profile.md) in read-only form (4 tools: `recall`, `what_changed`, `get_note`, `get_health`). It refuses `--enable-write`, `--write-path`, `--runbook-vault` and `--no-read-only`.
  - `team-runbook`: writing on the default folders (`_memory`, `_drafts`, `_journal`), strict durability, the standard 23-tool profile, and a `_runbooks` folder beside `_memory`. It refuses `--read-only` and `--no-write`. In Single-Vault mode that `_runbooks` folder is created inside the vault.
  - `--durability` and `--tool-profile` (and `--runbook-vault` for `team-runbook`) override the preset values; a rerun with a preset applies its tool profile again.
- `datacron setup --from-template PATH` - apply a versioned YAML team setup template validated with `datacron template validate`.
- `datacron setup --tool-profile essential` - register the 5-tool [essential profile](essential-profile.md) (`standard` returns to the 23 tools). A rerun that omits the option keeps what each client config already holds.
- `datacron setup --no-write` / `datacron setup --no-read-only` - remove an existing write allowlist or read-only mode from the client configs. A rerun that names neither form keeps what each client config already holds, and the summary prints the settings actually written, preserved ones included. Pointing setup at another vault drops preserved write paths that lie outside it. Interactively, the write and read-only prompts default to the setting this vault's existing client entry holds: Enter keeps it, only an explicit answer changes it.
- `datacron setup --no-index` - skip building the index.
- `datacron setup --client claude-code` - print a ready-to-paste stdio config snippet for Claude Code.
- `datacron setup --client none` - configure the vault without writing or printing any client config.
- `datacron setup --protocol` - also install the memory protocol in detected client instructions; without this flag the unattended default is no. The Windows installer performs this step automatically.

To try Datacron on sample notes first, run `datacron demo`: it works in a temporary vault,
shows a confined write, a search with secret redaction, an audited update and a revert, then
deletes that vault. Your own notes and client configurations are not touched.

The sections below describe the **same steps manually**, if you prefer full step-by-step
control.

## 1. Prerequisites

Before you start, make sure you have:

| Requirement | Detail |
|---|---|
| Python 3.11+ (not needed with the Windows installer) | `python --version` must report 3.11 or newer. |
| `ripgrep` (recommended) | The `rg` binary on your `PATH` makes `search_regex` fast. Without it, `search_regex` falls back to a slower scan of the indexed notes, with Python regular-expression syntax. The Windows installer bundles a verified ripgrep binary (`rg.exe`) in its install folder. |
| A Markdown vault | Any folder of `.md` files. It stays an ordinary folder. |
| An MCP client | Claude Desktop (automatic installer) or any stdio MCP client. |

Quick `ripgrep` check:

```bash
rg --version
```

If `rg` is not found, install it (`winget install BurntSushi.ripgrep.MSVC` on Windows,
`apt install ripgrep` / `brew install ripgrep` elsewhere) or point Datacron at a specific
binary with the `DATACRON_RIPGREP_PATH` variable.

## 2. Installation

Pick one route:

### Windows installer

`Datacron-Setup.exe` installs `datacron.exe` for your user account, with no Python and no
terminal, and runs the guided setup for you. See [Windows installation](installation-windows.md);
you can skip the rest of this section.

### From PyPI

Install into a virtual environment or with `pipx install datacron`: on Windows, a plain
`pip install` outside a virtual environment can put `datacron.exe` in a Scripts folder that is
not on your `PATH`.

```bash
python -m pip install datacron
```

### From source

From a clone of the repository:

```bash
python -m pip install -e ".[dev]"
```

To install only the application, without the development tooling:

```bash
python -m pip install -e .
```

A Python installation (PyPI or source) exposes two commands:

- `datacron` - the CLI (init, index, status, eval, MCP server management).
- `datacron-mcp` - the direct stdio server entry point, used by the installer.

Check that the CLI responds:

```bash
datacron --help
```

## 3. Initialize the vault

`datacron init` creates the `.datacron/` sidecar (index, logs, history, operation journal)
and a `VAULT.yaml` configuration file.

```bash
datacron init /path/to/vault
```

Expected output:

```text
Initialized Datacron vault at /path/to/vault
  sidecar:    /path/to/vault/.datacron
  config:     /path/to/vault/.datacron/VAULT.yaml
  vault_id:   01J...
```

`datacron init` refuses to run (exit code `2`) when `DATACRON_MEMORY_ROOT` is set,
`DATACRON_VAULT_ROOT` is unset and the target is not that memory root: the command
could otherwise write the configuration of the environment's memory vault. Unset
`DATACRON_MEMORY_ROOT`, set `DATACRON_VAULT_ROOT` to the vault it belongs to, or use
`datacron setup` with `--memory-vault` or `--single-vault`.

If a `VAULT.yaml` already exists, `init` leaves it untouched; use `--force` to overwrite it.
The previous file is first copied beside it as `VAULT.yaml.datacron-backup` (later copies get a
date), and the command names the copy. If it cannot be copied, it is left as it is.
The command creates the vault folder if it does not yet exist.

## 4. Build the index

The FTS5 index is what enables BM25 search. Build it once:

```bash
datacron index --vault /path/to/vault
```

- `datacron index` is **incremental**: it skips unchanged notes (mtime gate), re-chunks
  modified notes, and deletes vanished ones.
- `datacron reindex` rebuilds a complete index in a separate database, validates it (hash +
  SQLite), then atomically swaps it over the live index. Use it if the index looks
  inconsistent or is reported as damaged: it does not need the old index to be readable. Close
  your AI assistants first. `datacron index` and `datacron status` name this command for a
  damaged index (see [Troubleshooting](#troubleshooting)).

Note: the MCP server also repairs the index on read, so a manual `index` is strictly needed
only for the first population or after a large offline change.

A note that could not be read, or whose content is invalid, is named on a warning line after the
result of `index` and `reindex`; the command still succeeds. Both commands also delete the
temporary databases that a rebuild stopped half way left more than a day ago, except in read-only
mode.

## 5. Check the state

```bash
datacron status --vault /path/to/vault
```

Typical output:

```text
Datacron 2026.0714.00
  vault_root: /path/to/vault
  initialized: yes
  vault_id:   01J...
  created:    2026-07-14T...
  notes:      312
  index:      built (312 notes, 1450 chunks) (/path/to/vault/.datacron/index/datacron.db)
  regex:      ripgrep (rg)
  log file:   ~/.datacron/logs/datacron_20260714.log
```

If `initialized: no` appears, run the command that `status` prints under that line: `datacron init`,
or `datacron setup` with a separate memory vault. When it prints no command, do not run `init`: the
memory vault is missing or your AI assistants keep it elsewhere, or the settings file of an assistant
cannot be read (repair the file it names first). A folder that does not exist is reported as missing,
with exit code `2`. `status` also checks the pages of the index file, without writing to it; damage
inside the full-text index itself is only found by `datacron doctor`. If `index: not built` or `empty`,
run `datacron index` again. When ripgrep is not found, the `regex:` line reads
`indexed fallback - ripgrep not found (rg)` and says how to fix it.

## 6. Wire up an MCP client

### Claude Desktop (automatic installer)

```bash
datacron mcp install --client claude-desktop --vault /path/to/vault
```

This writes the server entry into the Claude Desktop configuration and sets the read
allowlist to the vault. It cannot name a separate memory vault: for that layout, use
`datacron setup --client claude-desktop --scope user --vault V --memory-vault M`. **Restart Claude Desktop** for the change to take effect. The
`mcp install` command targets only `claude-desktop`; to register Datacron with **every**
detected client at once, use `datacron setup` instead (see "Guided setup" above).

To target a specific configuration file (testing, non-standard install):

```bash
datacron mcp install --client claude-desktop --vault /path/to/vault --config-path /path/config.json
```

### Claude Code or another stdio client

Clients that can launch a stdio MCP server can use either of the two entry points directly:

```bash
datacron mcp serve --vault /path/to/vault
```

or the script entry, which reads the vault from `DATACRON_VAULT_ROOT`:

```bash
DATACRON_VAULT_ROOT=/path/to/vault datacron-mcp
```

Declare this command in the client's MCP configuration. The server reads JSON-RPC messages
on stdin and replies on stdout; logs go to the log file, never to stdout (reserved for the
protocol).

Antigravity is detected only from its live `~/.gemini/antigravity` profile. Its user MCP
configuration is `~/.gemini/config/mcp_config.json`; its project configuration is
`<vault>/.agents/mcp_config.json`. Both use the standard top-level `mcpServers` object. An
existing empty user configuration is treated as a new configuration, while non-Datacron
entries in either file are preserved.

LM Studio is detected only from its real `~/.lmstudio` profile directory. It has user scope
only and targets `~/.lmstudio/mcp.json`, using the same top-level `mcpServers` object. A
requested project scope produces no LM Studio target. Installation and unregistration
preserve every other server and top-level setting.

### Install the client-side memory protocol

The MCP connection exposes the tools and already sends the standard MCP `instructions`
field. Native client rules reinforce that behavior in clients that have their own instruction
files: search first, read `_memory/INIT.md`, proactively persist confirmed durable facts, and
never persist speculation. Install the protocol in every detected client:

```bash
datacron protocol install --client all
```

Check the contract version with `datacron protocol status --client all --scope user`.
See [memory discipline](memory-discipline.md) for upgrade, reconnection, people and commitment workflows.

You can also target `claude-code`, `cursor`, `gemini-cli`, `antigravity`, `codex-cli`,
`windsurf`, or `vscode`. Datacron automatically installs global rules for Claude Code,
Gemini CLI, Codex, Windsurf, and VS Code. Antigravity is project-scoped only:
`--client antigravity --scope project` manages the marked block in `<project>/GEMINI.md`
and does not write a user-global instruction file. Cursor still requires a paste in
**Settings > Rules** because its global user rules are only exposed through the UI. Claude
Desktop has no rules file either, and its chat does not present the MCP server instructions
to the model: `datacron protocol install --client claude-desktop` prints the one-line session
start instruction to paste into your Claude preferences, and `protocol status` reports it as
`manual`.

LM Studio is deliberately absent from the protocol client list. Its official documentation
does not define a global instruction file, so Datacron configures only its MCP server entry.

Datacron only writes between `<!-- datacron:protocol:begin -->` and
`<!-- datacron:protocol:end -->`; reinstalling replaces that block and preserves the rest of
the file. The VS Code rule is a dedicated file with `applyTo: "**"`. Datacron refuses to
write if its addition would exceed Windsurf's 6,000-character global limit. To remove
Datacron-managed rules:

```bash
datacron protocol uninstall --client all
```

## 7. Environment variables

| Variable | Default | Role |
|---|---|---|
| `DATACRON_VAULT_ROOT` | unset | Fallback after `--vault`; the current directory is accepted only when it contains `.datacron/VAULT.yaml`. |
| `DATACRON_MEMORY_ROOT` | unset | Optional dedicated memory vault root; hosts `.datacron/` and `_memory/` while keeping `DATACRON_VAULT_ROOT` free of both. |
| `DATACRON_EXTRA_READ_VAULTS` | empty | Optional read-only secondary vault mounts (`prefix=path` separated by the OS path separator or a JSON object). Each prefix becomes a top-level folder of the vault and wins over a docs folder of the same name, compared without case: that docs folder drops out of the walk, the index and search while the mount is configured (its files stay on disk), even when the mount path does not exist. The server logs a warning at startup for such a masked folder and for a mount path that is not an existing folder. A mount that contains, or sits inside, the vault root, the memory root or another mount is refused. |
| `DATACRON_READ_PATHS` | empty | Read allowlist; the installer sets it to the vault (and memory vault when configured). |
| `DATACRON_WRITE_PATHS` | empty | Write allowlist; **empty = writing disabled**. |
| `DATACRON_READ_ONLY` | `false` | `true` starts the server in certified read-only mode: every writing tool is removed. See [Operational health](operational-health.md#certified-read-only-mode). |
| `DATACRON_DURABILITY` | `best-effort` | `strict` refuses writes when the file system cannot guarantee a durable directory flush. See [Operational health](operational-health.md#durability-mode). |
| `DATACRON_LOG_DIR` | `~/.datacron/logs` | Folder of the daily log files. |
| `DATACRON_RUNBOOK_VAULT` | `_runbooks` beside `_memory` | Folder that holds runbooks, one sub-folder per project; asked by interactive setup, written by `datacron setup --runbook-vault`. Only the runbook capture writes there. From a terminal that does not set it, `datacron doctor --runbook-vault <path>` checks the same folder as the server. See [Runbooks](runbooks.md#setting-up-the-runbook-vault). |
| `DATACRON_MAX_RESULT_COUNT` | `20` | Maximum number of results returned. `list_notes` pages may reach 100, unless this value is set below the default. |
| `DATACRON_MAX_RESULT_TOKENS` | `8000` | Token budget for search results. |
| `DATACRON_REPAIR_MIN_INTERVAL_SECONDS` | `30` | Minimum interval between repair-on-read sweeps; `0` = every read. |
| `DATACRON_VAULT_LOCK_TIMEOUT_SECONDS` | `5.0` | Seconds to wait for a vault lock held by another writer, before giving up; a write then refuses with `vault_lock_busy` and can be repeated. |
| `DATACRON_GET_NOTE_MAX_TOKENS` | `25000` | Budget for `get_note(format="full")`. |
| `DATACRON_MAX_READ_RESPONSE_CHARS` | `131072` (minimum `4096`) | Serialized JSON ceiling for `get_note` and `list_notes`, including metadata and escaping. |
| `DATACRON_SESSION_CONTEXT_SECTIONS` | `{}` (no section selected) | JSON mapping of note paths to heading paths for [orientation excerpts](note-sections.md); `{}` keeps opening-page reads. |
| `DATACRON_CHUNK_MAX_TOKENS` | `1024` | Target maximum chunk size. |
| `DATACRON_RIPGREP_PATH` | `rg` | ripgrep binary. Lookup order: an explicit value other than `rg`, then the copy bundled by the Windows installer, then PATH. A blank value and an explicit `rg` both mean automatic lookup. An absolute path is the reliable form: an MCP client does not pass its own PATH to the server it starts. |
| `DATACRON_REGEX_FALLBACK_TIMEOUT_SECONDS` | `10.0` | Budget for one complete indexed fallback scan, used only when ripgrep is absent. |
| `DATACRON_REGEX_FALLBACK_MAX_PATTERN_LENGTH` | `512` | Longest pattern the indexed fallback accepts. |
| `DATACRON_TOOL_DESCRIPTION_PROFILE` | `standard` | Tool description profile: `standard` or opt-in `compact`. |
| `DATACRON_TOOL_PROFILE` | `standard` | Tool profile: `standard` (23 tools) or opt-in `essential` (5 tools, see the [essential profile](essential-profile.md)). An unknown value refuses to start. |
| `DATACRON_LANG` | `en` | Language of the command line help and messages: `fr` (also `fr_FR`, `fr_FR.UTF-8`) for French, anything else falls back to English with a warning on stderr. `--json` output and MCP messages are not affected. The Companion keeps the language chosen in it; this variable counts there only while its profile names none (see [Language of the Companion](user-guide.md#language-of-the-companion)). |
| `DATACRON_POLICY_FILE` | unset | Explicit path to the locked enterprise `policy.yaml` file; merges taking the strictest security ceiling per field when an OS system policy also exists. See [Security boundary](security-boundary.md). |
| `DATACRON_BLOCK_SECRET_WRITES` | `false` | Opt-in write secret guard rejecting single-note writes (journaled or not), `apply_organization_manifest` commits, and `runbook_capture` (`source` included) before commit when the resulting note holds a high-confidence credential it did not already hold; the notes of a manifest are checked whole, its `VAULT.yaml` is compared with the current file. |

Path lists use the OS separator: `:` on Unix, `;` on Windows.

The `compact` profile strengthens only the `search_text` usage trigger for compact language
models. Tool names, schemas, annotations, handlers, and access controls remain unchanged. MCP
clients may cache `tools/list`; restart the server and client after changing the profile. Guided
setup does not persist this opt-in, so configure it in the process or user environment explicitly.

## 8. Enable writing (optional)

Write tools are **disabled by default**. Without `DATACRON_WRITE_PATHS` they return a clear
error and create no file. To allow writing to a specific subfolder:

```powershell
$env:DATACRON_VAULT_ROOT = "C:\Notes"
$env:DATACRON_READ_PATHS = "C:\Notes"
$env:DATACRON_WRITE_PATHS = "C:\Notes\_memory;C:\Notes\_drafts;C:\Notes\_journal"
datacron mcp serve --vault C:\Notes
```

Writing stays confined to `DATACRON_WRITE_PATHS`, atomic (temp file + `os.replace`),
content-addressed in history before any modification, and audited. Keep a **single-writer**
rule: concurrent multi-machine writing is not supported.

### Machine-wide write allowlist

The guided setup offers a separate, explicit opt-in to apply the resolved write allowlist to
the user environment. On Windows it writes `DATACRON_WRITE_PATHS` under
`HKCU\Environment` and broadcasts `WM_SETTINGCHANGE` for future processes. If a value already
exists, setup displays it and asks whether to keep or replace it; values are never merged
silently. Already-open MCP clients must still be restarted.

On Unix, setup does not edit shell dotfiles. It prints an
`export DATACRON_WRITE_PATHS=...` line to copy into the appropriate shell profile. Vaults on
UNC/network paths or in well-known synchronized folders also trigger a reminder that only one
writer may be active.

Details and guarantees: [Security boundary](security-boundary.md).

## 9. Integrity (optional)

To watch for silent corruption of the index and notes, initialize the integrity canaries
then run a scrub pass:

```bash
datacron scrub-init --vault /path/to/vault
datacron scrub --vault /path/to/vault
```

`scrub` is resumable and alert-only; it exits with code 2 if anomalies are detected. See
[Integrity scrubber](integrity-scrubber.md) and
[Operational health](operational-health.md).

## 10. Organization (optional)

A vault can declare where its notes belong and how they are named, in an `organization`
block inside `.datacron/VAULT.yaml`. Without that block nothing changes: the feature is
entirely optional. Tags and folders come from your vault; Datacron ships none of them.

```yaml
organization:
  scope: knowledge
  rules:
    - tag: kind/meeting
      folder: knowledge/meetings
      naming: "{iso_date}-{slug}"
```

Then measure the gap between the vault and that declaration:

```bash
datacron reorganize --vault /path/to/vault --dry-run
```

`reorganize` is read-only: it never moves, renames, or rewrites a note. It exits 1 when it
finds deviations, which is not an error. See
[Vault organization](organization.md).

## 11. Final verification

From your MCP client (Claude), ask for a `get_health` call: it returns the real state of
index freshness, integrity, checksum, durability, and invariants. If everything is green and
`list_notes` returns your notes, the installation is operational.

For the next steps, move on to the [user guide](user-guide.md).

## 12. Datacron Companion, Dual-Vault migration & maintenance CLI

- **Graphical Control Panel (`datacron companion`)**: opens a local control panel in a browser window, served on `127.0.0.1` only. It has 9 tabs: Home, Vaults & Index, Search, Graph & Memory, MCP Clients, History & Audit (with JSON and CSV export), Memory Inbox, Diagnostics (with the Figures of this vault panel), and Settings. The interface switches between English and French without a restart. Archiving of old journal notes respects the locked `policy.yaml` ceilings. How the panel protects its local HTTP server is described in the [security boundary](security-boundary.md). `--vault` and `--memory-vault` are saved into the Companion profile before it starts (a folder that does not exist is refused with exit code `2`, and nothing is saved); `--vault` without `--memory-vault` is a single-vault choice and clears the stored memory vault. `--preset-vault` (what the Windows Start menu shortcut passes, with `--memory-vault` for Dual-Vault) only fills a profile that names no vault yet: a vault chosen in the Companion is kept at the next launch. It cannot be combined with `--vault`. Adding `--switch-to-preset` (what the last page of the installer passes) also replaces a stored vault that is another one; a profile already on that vault keeps everything, its memory vault included. `--preset-language en` or `fr` (what both pass, with the language of the installer) is the language of the panel while its profile names none. An invalid profile is refused rather than replaced: the panel names the damaged file and asks before a save replaces it.
  ```bash
  datacron companion --vault /path/to/vault
  ```
- **The Home page of the panel**: one sentence says whether Datacron is ready, and the highlighted button is the next step. **Get my notes back from a copy** puts the notes of an emergency copy, of a backup or of a locked copy into a new folder (see [Backup, export and import](backup-and-transfer.md#get-your-notes-back-from-a-copy)). **Review** opens the changes that wait for you (see the [user guide](user-guide.md#review-what-was-written-the-companion-memory-inbox)). The backup card gives the state of the backup and its archives (see [Backup, export and import](backup-and-transfer.md#5-see-them-in-the-companion)).
- **Diagnostics, Settings and the memory move**: **Diagnostics** gives one verdict, then **What to do**, keeps the passed checks in a closed list, and shows the **Figures of this vault**. **Settings** uses plain names; the words with the same meaning (JSON) and the fingerprint of the settings file are under **Advanced: words with the same meaning, file details**. **Folders Datacron leaves out** takes folder names only, not paths. To move the AI memory to its own folder from the panel, open **Move the AI memory to its own folder (advanced)** on the **Vaults & Index** page; **Remove the originals** shows there only when the memory has its own vault.
- **Enterprise diagnostics, stats, and CI governance CLI**: run `datacron doctor` (`--json`, `--support-bundle <file.json>`), `datacron stats --json`, `datacron demo`, `datacron scan-secrets` (`--format text|json|sarif`), `datacron check` (`--format text|json|sarif`, `--strict`), `datacron policy validate|show|schema`, `datacron template validate|schema`, `datacron audit export --format json|csv`, and `datacron glossary import <file>`. See the [Enterprise adoption guide](enterprise-adoption.md).
- **Atomic Single-to-Dual Vault Migration (`datacron migrate-memory`)**: copies `.datacron/`, `_memory/` and `_runbooks/` (when present) from an existing single vault into a dedicated memory vault under locked `policy.yaml` checks (`force_read_only`, `allowed_write_roots`), verifies every copied file by SHA-256, rebuilds the FTS5 index across both roots, and reconfigures the detected MCP clients (`--client all --scope user` by default; `--client none` leaves them unchanged). The source copies are kept unless you pass `--cleanup-source`. Even then they are kept when writing a client configuration fails, or when the `datacron-mcp` command cannot be resolved: the command reports the error and exits with code 1. They are also kept, with exit code 1, while a client configuration found on this computer still uses the documentation vault for its memory, or cannot be checked: the command names each one. A client that is not detected, or that has no configuration for the chosen scope, does not count as a failure in itself, and a warning is shown only when there is no client configuration to write at all. `--enable-write` / `--no-write` set the write allowlist of the reconfigured clients; omitted, each client keeps, in each scope, its own write folders (those that moved now point to the memory vault) and its read-only mode; a client with no entry for this vault is registered without write folders.

  **Stop the running MCP clients and Datacron servers first**: a write made during the copy is not carried over. Afterwards, restart the clients, check that they read the memory vault, then remove the source with `--cleanup-only` (below). Deleting `.datacron/`, `_memory/` and `_runbooks/` from the documentation vault by hand checks nothing. With `--client none`, run `datacron setup --memory-vault ...` to point the clients at the new location.

  Removing the source (`--cleanup-source` or `--cleanup-only`) first moves it aside and compares every `_memory/` and `_runbooks/` file with the memory vault. A file that changed or appeared meanwhile puts the source back, and the warning names it. The command exits with code 1 whenever `--cleanup-source` was asked for and the source remains. A rerun also takes out of the memory vault the copies of notes since renamed or deleted in the source, only when they still hold the bytes that were copied: they are moved to `.datacron/backups/` of the memory vault, never deleted, and nothing is moved when the source holds no memory file at all. Migration and cleanup are refused while a `.datacron/migration-tombstone-*` folder of the source still holds notes; move them back first, as the message says. After a copy that was interrupted, cleanup only accepts files the memory vault really holds. `--cleanup-only` also refuses when the memory vault holds no memory file at all while the source does, and warns with the names of the source notes the memory vault no longer has. When the copy was made by 2026.1214.00 or older, a note renamed or deleted in the memory vault makes `--cleanup-only` refuse and list it: rename it back, or copy the listed source file to the same path in the memory vault, run the cleanup, then rename or delete it again. Do not run the full migration again for a renamed note: it would copy the old name back beside the new one.

  To remove the kept source later without copying again, run `datacron migrate-memory --vault ... --memory-vault ... --cleanup-only`: it verifies the source `_memory/` and `_runbooks/` against the memory vault (or the copy manifest), then removes the source `.datacron/`, `_memory/` and `_runbooks/`. It refuses, and removes nothing, while a client configuration found on this computer still uses the source. The check reads the user configuration of each supported client at its default location, and the project configuration inside this vault; it does not see the configuration of other projects (including the per-project entries of `~/.claude.json`), other accounts or other computers, nor a script that starts Datacron without naming it or a `DATACRON_*` variable in the client entry. It changes no client and cannot be combined with `--cleanup-source`, `--client`, `--scope` or the write options.
  ```bash
  datacron migrate-memory --vault /path/to/docs --memory-vault /path/to/memory
  ```
- **Graph Health & Link Integrity (`datacron graph-health`)**: scans the vault (and any mounted memory or secondary vaults) to report broken wikilinks, non-journal orphan notes, hub notes, and cross-vault links. It also says how many notes it could not read. `--json` gives that count in `unreadable_note_count`, the links that name one of these notes in `unverified_link_count` (they are not counted as broken), and the reason in `identity_error` when a file of note identities is damaged. A `VAULT.yaml` that does not load ends the command with exit code `2`. The vault is given with `--vault` (or as a positional argument):
  ```bash
  datacron graph-health --vault /path/to/vault --json
  ```
- **Smart Memory Compaction (`datacron compact-memory`)**, called **Archive old journal notes** in the Companion: enforces locked `policy.yaml` ceilings (`force_read_only`, `allowed_write_roots`) and consolidates `_memory/journal/` notes older than `--older-than-days` (default `30`) into monthly archive digests (`_memory/archive/journal-YYYY-MM.md`) while preserving wikilinks. Only notes of that folder are archived, and a preview proposes no others; the count of superseded notes covers the whole `_memory` folder. `_memory` is the one of the memory vault when there is one. When there is nothing to archive, the Companion says so and names that folder. With `--apply`, each compacted source journal gets the `archive/compacted` and `memory/archive` tags and a `compacted_into` field naming its digest; its `status` is not changed. A month whose digest cannot be written (the digest cannot be read or is not UTF-8, its frontmatter cannot be read or edited in place, it holds a likely secret under `block_secret_writes`, a custom secret rule cannot check its text in time under that same setting, or `_memory/archive` is a file) is left as it is and the later months go on. So is a month whose digest changes while the run is going, before it is written. A journal note that cannot be read, or whose frontmatter cannot be read or edited, is skipped too, and so is a note that changes or disappears while the run writes its month, and so is a note whose text the digest no longer holds, or whose digest cannot be read again to check it, at the moment of marking it. Notes and digests edited by hand before the run are archived or completed normally. A preview lists the same entries, with the reason, except those that only happen during a run. `--apply` exits `3` when it skipped something (done in part; a skipped note used to exit `0`). When the notes were archived but the file of the search index was in use, damaged or could not be written, the command still prints the report, says that the notes were updated but not the index, and exits `1`, even if it skipped something. A `VAULT.yaml` that does not load ends the command with exit code `2`. `--json` gives the entries in `skipped_notes`; `candidate_journals` and `digests_planned` hold nothing that is in it, with one exception: a digest that lost its text, or could not be read, after its notes were marked is in `skipped_notes` and in `digests_planned`. After `--apply` `digests_planned` holds only the digests written. The vault is given with `--vault` (or as a positional argument):
  ```bash
  datacron compact-memory --vault /path/to/vault --older-than-days 30 --dry-run
  datacron compact-memory --vault /path/to/vault --older-than-days 30 --apply
  ```
- **Versioned Configuration CAS (`datacron config get` / `datacron config set`)**: reads and atomically updates `.datacron/VAULT.yaml` or, with `--target companion`, the Companion profile `companion.json`, under Compare-And-Swap (`--expected-hash` or `--expect-absent`). `config set` writes only the keys whose value changes, on top of the file's existing content; it never writes the defaults back. When nothing changes, the file is not rewritten. A file that does not parse or validate, an empty one included, is refused (exit `6`) instead of being replaced by defaults: fix it, or pass `--reset-invalid` to start again from the defaults plus the given values. Comments are not kept in a rewritten `VAULT.yaml`: a file that holds any, or an invalid one replaced with `--reset-invalid`, is first copied beside it as `VAULT.yaml.datacron-backup` (later copies get a date) unless it is empty, and the command names the copy (`previous_copy`, the full path, with `--json`). A `--vault` that does not exist is refused (exit `2`). Give the values with exactly one of `--values-json` (inline) or `--values-file` (a file holding the JSON object); giving both or neither is a usage error (exit `2`). A values file that is missing, a symlink, not a regular file, larger than 1 MiB, not valid JSON, not a JSON object, or not decodable is refused (exit `6`). Read and decoding errors name the file and never print its content; a JSON error gives the parser position, as with `--values-json`. Accepted encodings: UTF-8 with or without a BOM, or UTF-16 with a BOM (what Windows PowerShell 5.1 writes with `>` or `Out-File`); UTF-32 is refused. There is no stdin form (`--values-file -`): Windows PowerShell 5.1 pipes text to a native program through `$OutputEncoding`, which defaults to ASCII and silently turns accents into `?`.

  Windows PowerShell 5.1 strips the double quotes of an argument passed to a native program, so an inline `--values-json '{"a":1}'` arrives as `{a:1}` and fails. Use `--values-file` instead (PowerShell 7.3 and later pass the quotes through to a normal `.exe` when `$PSNativeCommandArgumentPassing` is `Standard` or `Windows`, the default on Windows, and in 5.1 an inline value can also be escaped as `'{\"a\":1}'`):
  ```bash
  datacron config get --vault /path/to/vault --json
  datacron config set --vault /path/to/vault --expected-hash sha256:... --values-json '{"excluded_folders":[".git"]}'
  datacron config set --target companion --values-json '{"ui_language":"en"}'
  ```
  ```powershell
  Set-Content -Path values.json -Encoding utf8 -Value '{"excluded_folders":[".git"]}'
  datacron config set --vault C:\path\to\vault --values-file values.json
  '{"ui_language":"en"}' > values.json
  datacron config set --target companion --values-file values.json
  ```
- **Environment memory vault**: `DATACRON_MEMORY_ROOT` belongs to the vault named by `DATACRON_VAULT_ROOT`. A command run on another vault ignores it, together with `DATACRON_EXTRA_READ_VAULTS` and the `DATACRON_WRITE_PATHS` entries outside that vault (a warning names the memory root), and works in single-vault mode; pass `--memory-vault` to give it a dedicated memory vault. When `DATACRON_VAULT_ROOT` is unset, the memory root is still used for an explicit `--vault`, for `mcp serve`, `datacron-mcp` and for a vault found from the current folder, each time with a warning naming it; an explicit `--vault` (and `mcp serve --vault`) on a vault that holds its own `.datacron/VAULT.yaml` is refused (exit `2`) until you pass `--memory-vault` or set `DATACRON_VAULT_ROOT` (`datacron setup` also accepts `--single-vault`). `datacron setup` applies the same warning and refuses `--force` and `--reset` on a memory vault it inherited this way (exit `2`): pass `--memory-vault` explicitly, pass `--single-vault`, or unset the variable. Code that builds its settings from a vault root, such as vault initialization, never inherits the environment memory root. The Companion applies `DATACRON_MEMORY_ROOT` only when `DATACRON_VAULT_ROOT` names the profile vault; otherwise it runs that vault in single-vault mode and the Vaults tab says so. A memory vault set in the profile always wins.

## Build the standalone executable (optional)

To ship Datacron to users without Python, a standalone program can be built with
PyInstaller:

```powershell
# Windows
pip install -e ".[build]"
./scripts/build_installer.ps1        # produces dist/datacron/ (datacron.exe and its runtime folder)
```

```bash
# Linux / macOS
pip install -e ".[build]"
./scripts/build_installer.sh         # produces dist/datacron
```

The binary bundles the full CLI (including `datacron setup`) and its packaged data; it needs no
installed Python. On Windows the build is a folder, `datacron.exe` with `_internal-<version>\`
beside it: a one-file program unpacks itself into `%TEMP%` at each start and leaves that copy
behind when it is killed. On Linux and macOS it is one file. `dist/` and `build/` are not
version-controlled. Context: ADR-017 in the
[architecture](architecture.md).

### Standalone binaries

Each GitHub Release also attaches the prebuilt programs, so you do not have to build them:
`datacron-windows-x64.zip`, `datacron-macos-arm64` (Apple silicon only) and
`datacron-linux-x64`, with a `SHA256SUMS` file to check the download. Extract the whole
`datacron` folder of the ZIP and keep `datacron.exe` with its `_internal-<version>` folder.
Extracting a new version over an old one leaves the earlier `_internal-<version>` folder, which
you can delete. `datacron-windows-x64.exe` is no longer published; a script that downloads it
must download `datacron-windows-x64.zip` and extract the whole folder.

### Build the Windows installer

Rebuild `dist/datacron/` before every local installer build, then use the same fail-closed
wrapper as CI:

```powershell
./scripts/build_installer.ps1
$version = & .venv\Scripts\python.exe -c "from datacron import __version__; print(__version__)"
& .venv\Scripts\python.exe packaging\windows\build_installer.py --app-version $version --no-ripgrep
```

`--no-ripgrep` builds a local installer without ripgrep. A release build passes
`--ripgrep-path <rg.exe>` instead: the wrapper requires `rg.exe --version` to match the
version pinned in `packaging/windows/ripgrep.lock` and the SHA-256 of `rg.exe` to match its
`exe_sha256` entry, and exactly one of the two options is
required. `scripts/generate_ripgrep_notices.py` regenerates `ripgrep-notices.txt` when the pin
changes.

The wrapper runs `dist/datacron/datacron.exe --version`, requires an exact match with the
requested installer version and a non-empty `_internal-<version>` folder beside it, and forwards
the reserved `/DPayloadPath` and `/DRuntimePath` defines to Inno Setup before starting
compilation. On Linux, `scripts/build_installer.sh` clears and verifies the binary's
executable stack flag (`PT_GNU_STACK`) via `scripts/clear_execstack.py`. A missing or stale
executable stops the build with an explicit error. Direct ISCC compilation is intentionally
rejected by the `.iss` file so local and CI builds cannot bypass this check.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `No vault root provided` | No `--vault`, no `DATACRON_VAULT_ROOT`, no `.datacron/VAULT.yaml` in the current folder. | Pass `--vault` or set `DATACRON_VAULT_ROOT`. |
| `search_regex` is slow, or `datacron status` shows `indexed fallback` | The server does not find `ripgrep`. | Install `rg` and restart the client, or set `DATACRON_RIPGREP_PATH` to the absolute path of `rg`. |
| `regex fallback exceeded its advisory timeout` | ripgrep is absent and the indexed fallback ran out of budget, which a query matching nothing on a large vault can do. | Install ripgrep, or narrow `glob`, or raise `DATACRON_REGEX_FALLBACK_TIMEOUT_SECONDS`. `datacron status` names the backend in use. |
| Write tools return an error | `DATACRON_WRITE_PATHS` empty (normal default behavior). | Set the write allowlist (section 8). |
| `index: not built` in `status` | Index never built. | `datacron index --vault ...`. |
| `index: unreadable` in `status`, or `The search index is damaged` in `datacron index` or in the Companion | The index file is damaged. It is made from your notes: nothing is lost. | Close your AI assistants, then rebuild: `datacron reindex --vault ...`, or **Rebuild the whole index** on the **Vaults & Index** page of the Companion. Details in the [FAQ](faq.md#the-search-index-is-damaged-what-do-i-do). |
| Claude Desktop does not see Datacron | Client not restarted after `mcp install`. | Restart Claude Desktop. |
