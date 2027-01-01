# Frequently asked questions

**English** | [Français](../fr/faq.md)

These answers describe the current Datacron behavior. For the complete workflows, see the
[installation and configuration guide](setup.md), the
[Windows installer guide](installation-windows.md), and
[operational health and durability](operational-health.md).

## Datacron configured the wrong folder - or my user profile - as the vault. Why, and how do I fix it?

Interactive setup uses the vault path you select; its default is the current directory, except when
you start it from your user folder: it then proposes a `Datacron` folder in your Documents, and it
asks again if you type your user folder itself or a file. Current
releases explain that choice before prompting. Non-interactive `setup --yes` no longer adopts an
arbitrary directory: it requires `--vault`, `DATACRON_VAULT_ROOT`, or an existing
`.datacron/VAULT.yaml` in the current directory. The root of your user profile folder itself is
always refused in CLI setup and Datacron Companion, even when passed explicitly. A dedicated
subfolder inside the profile remains valid.

Remove only Datacron's MCP entries for the wrong target, then set up the correct folder:

```bash
datacron unregister --client all --scope both --vault "WRONG_PATH"
datacron setup --client all --scope both --vault "CORRECT_PATH"
```

`unregister` preserves other MCP servers and does not delete notes. If you also installed a
project-scope memory protocol, remove its marked block separately from the workspace where it was
installed:

```bash
datacron protocol uninstall --client all --scope project --project "WORKSPACE_PATH"
```

Do not use `--reset` to move a vault: reset changes only the selected vault's Datacron config and
index, not client registrations.

## Why can't my AI assistant write notes?

By default, AI assistants can read your notes but never change them. To let them create and
update notes, tick **Let my AI assistants write notes** in the Windows installer (`Datacron-Setup.exe`). The default
permission covers only three dedicated subfolders: `<vault>/_memory`, `<vault>/_drafts`, and
`<vault>/_journal`. Everything else stays untouched. Certified `--read-only` mode and locked
enterprise `policy.yaml` ceilings (`force_read_only`, `allowed_write_roots`) block writing even
when this permission is enabled.

From the graphical route, open Datacron Companion > MCP Clients, choose the assistant under
**Assistant to configure**, tick **Let these assistants write notes (only in _memory, _drafts and
_journal)**, click **Configure**, confirm, then restart the AI assistant. If the box is already
ticked, the assistant you chose can already write.

In Dual-Vault mode, `_memory` is in the memory vault. The **MCP Clients** page of the Companion
says what each assistant can do. **Diagnostics** names, under **Folders where writing is allowed**,
the folders where the panel itself can change notes: this does not mean that an assistant can write
there.

You can also enable writing later by running setup again, then restarting the AI assistant so it
reloads the configuration:

```bash
datacron setup --yes --vault "VAULT_PATH" --client all --scope both --enable-write
```

Use `--write-path` to replace the three default subfolders with one explicit location; every other
path stays protected. The installer option **Remember this permission for AI assistants installed
later**, or the CLI flag `--machine-wide-write`, reuses the same permission for assistants added
in the future. It never expands the selected writing locations.

## Why can't Antigravity see Datacron?

Datacron detects the live Antigravity profile only at `~/.gemini/antigravity`. For user scope it
merges the `datacron` server into `~/.gemini/config/mcp_config.json`. For project scope it writes
`<vault>/.agents/mcp_config.json`; Antigravity loads that file only when the vault folder is opened
as the IDE workspace. Restart Antigravity after setup so it reloads MCP configuration.

```bash
datacron setup --yes --vault "VAULT_PATH" --client antigravity --scope both
```

The workspace path was validated end to end on 2026-07-19. Datacron writes and unit-tests the
user-scope target, but discovery of that global file by Antigravity still needs validation against
the installed IDE version. If the global route does not load, open the vault as a workspace and
use the validated `.agents/mcp_config.json` route. Stale `antigravity-ide` and
`antigravity-backup` profile folders are intentionally ignored.

## Why can't LM Studio see Datacron?

LM Studio 0.3.17+ has one user MCP configuration at `~/.lmstudio/mcp.json` and no project
configuration. Datacron detects the real `~/.lmstudio` profile directory, then merges only
the `datacron` entry and preserves every other server and setting.

```bash
datacron setup --yes --vault "VAULT_PATH" --client lmstudio --scope user
```

Restart LM Studio after setup so it reloads the file. Do not use `--scope project`: LM Studio
has no project target. Its absence from `datacron protocol install` is also intentional,
because the official documentation defines no global instruction file. The
[README deeplink](../../README.md#add-to-lm-studio) is a manual alternative for Python
installations, but its `<YOUR_VAULT>` placeholders must be replaced in the MCP editor.

## Why did the memory protocol install fail for Windsurf?

Windsurf keeps its global rules in `~/.codeium/windsurf/memories/global_rules.md` and accepts at
most 6000 characters in that file. Datacron installs a compact Windsurf-specific block of about
1,520 characters (leaving about 4,470 characters for your own rules, compared to the ~5,800-character
block used on other clients). Only if your existing rules plus that compact block exceed 6000
characters is the install refused for Windsurf.

What happens:

- the file is left exactly as it was: Datacron never truncates the block or your rules;
- the MCP registration is a separate step and is not affected: Windsurf still sees Datacron's
  tools, only the memory instructions are missing;
- `datacron protocol install` (and the Windows installer, which runs it) reports the failure for
  Windsurf, with the size of the block, the size of your existing rules, and how many characters
  are over the limit. The other clients are installed normally.

To free the space, move excess global rules out of `global_rules.md`, for example into a
workspace rule under `.windsurf/rules/` of the project that needs them, until enough budget
remains for your rules plus the compact ~1,520-character block. Then run the install again:

```bash
datacron protocol install --client windsurf
```

If you prefer to keep your global rules where they are, leave the protocol out of Windsurf: the
tools keep working, and the other clients still receive the protocol.

## Why does the CLI say "Unknown client X" when the documentation lists it?

The documentation may come from a newer repository revision than the executable on your `PATH`.
Check both the version and the executable being launched:

```bash
datacron --version
```

On Windows, `where datacron` or `Get-Command datacron` identifies the executable. Reinstall or
upgrade the current Datacron release - with the latest `Datacron-Setup.exe` or
`python -m pip install --upgrade datacron` - then open a new terminal and restart the AI client.
Running an older installed binary from a fresh source checkout does not add the checkout's newer
client identifiers.

## Is my index up to date?

Writes made through Datacron reconcile the index synchronously. A successful write response with
`indexed: true` is sufficient evidence for that change. Index-backed reads also repair external
file changes periodically, so `get_health` should not be polled after every operation.

Call `get_health` after out-of-band edits, when indexing confirmation is missing, or when search
results look inconsistent. It performs an exact live scan: inspect `consistent_with_vault`,
`stale_entries`, and `hash_divergences`. If the index is inconsistent, stop all writers, make a
verified backup of `.datacron` outside the vault, and run:

```bash
datacron reindex --vault "VAULT_PATH"
```

[`datacron export`](backup-and-transfer.md) makes a verified archive of the memory, `.datacron` and the write folders.

`reindex` is offline maintenance. It validates and atomically publishes a complete replacement,
and fails closed while a SQLite `-wal`, `-shm` or `-journal` file lies beside the index.

## The search index is damaged. What do I do?

Rebuild it. The index is made from your notes, so nothing is lost: your notes are not changed, and
their history and the operation journal are not stored in the index.

What you may see:

- the Companion says `The search index is damaged`;
- `datacron status` shows `index: unreadable`, and `datacron index` says that the index is damaged;
- `datacron doctor` reports `Search index could not be read`;
- your AI assistant may no longer start Datacron, or its search may fail.

What to do:

1. Close your AI assistants.
2. Rebuild, in one of these two ways:
   - in the Companion, open the **Vaults & Index** page, click **Rebuild the whole index** and confirm;
   - or run the command below (add `--memory-vault "MEMORY_PATH"` when the memory has its own vault).
3. Open your AI assistant again.

```bash
datacron reindex --vault "VAULT_PATH"
```

Read-only mode refuses the rebuild: turn it off first. If the rebuild names a file ending in
`-journal`, a program was stopped while writing: run `datacron index` once with the same options,
then rebuild again. In the Companion, the message is `The index rebuild was not published`: with
your assistants closed, click **Update the index** once, then rebuild again.

If the index is still reported as damaged after that and the rebuild is still refused, delete the
file `datacron.db-journal`, and only that one, in the `.datacron/index` folder of your vault (of
the memory vault when the memory has its own), then rebuild.

## Why is my note not governed by the organization?

Because no rule claims it. `datacron reorganize` governs a note only when it carries a tag
declared in `organization.rules`. A note with no governed tag is not at fault: it is counted in
`unmatched`, never reported as a deviation, and Datacron invents no placement for it.

Three causes, told apart by the report counters:

- **It carries none of the declared tags.** It then shows up in `unmatched`. This includes a note
  with no frontmatter at all: it is admitted and counted in `scanned`, but with no tag it can
  match no rule.
- **It is outside the scope.** Only the subtree declared in `organization.scope` is walked; the
  rest of the vault is never opened, and the note appears in no counter.
- **It is excluded at admission.** A folder listed in `excluded_folders`, a file listed in
  `excluded_files`, and any directory starting with a dot are never traversed.

To tell the first case from the other two, compare `scanned` with the real number of `.md` files
in the scope: if the note is missing from `scanned`, it is excluded or out of scope rather than
merely unmatched.

One case often surprises: a `#tag` written in the note body counts as much as a frontmatter tag.
It can therefore make a different rule win than the one expected, and change the expected folder.
See [Vault organization](organization.md).

## What does `datacron setup --reset` remove and preserve?

Reset deletes exactly two allowlisted targets under the selected vault: `.datacron/VAULT.yaml`
and the complete `.datacron/index/` directory. Setup then recreates the configuration and index
according to the current options. The previous `VAULT.yaml`, unless it is empty, is first copied
beside itself as `VAULT.yaml.datacron-backup` (later copies get a date); if it cannot be copied,
nothing is removed. Symlink and reparse-point guards prevent reset from following a
redirected target.

Reset preserves Markdown notes, stable note identities, history, operation journals, audit data,
logs, and the rest of the `.datacron` sidecar. It does not remove MCP client entries, memory
protocol blocks, the installed application, or a user-level write environment setting. Use
`unregister` or `protocol uninstall` for those separate concerns.

## Which switches are available for a silent Windows installation?

`/VAULT` is required in silent mode. The other Datacron switches are opt-in:

```bat
Datacron-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /VAULT="C:\Users\me\Notes" /INDEX /ENABLEWRITE
```

- `/VAULT="PATH"`: select the vault; required for a silent install.
- `/MEMORYVAULT="PATH"`: optional dedicated Memory Vault root for Dual-Vault mode.
- `/SINGLEVAULT`: return a Dual-Vault install to Single-Vault (cannot be combined with `/MEMORYVAULT=`).
- `/RUNBOOKVAULT="PATH"`: optional runbooks folder inside the vault.
- `/INDEX`: build the index during installation. Without it, silent setup skips indexing.
- `/RESETCONFIG`: delete the selected vault's Datacron config and generated index before setup.
- `/PRESET=enterprise-readonly` or `/PRESET=team-runbook`: apply the corresponding deployment preset.
- `/ENABLEWRITE`: enable write tools with the `_memory`, `_drafts`, and `_journal` allowlist.
- `/DISABLEWRITE`: remove the write allowlist from every client entry.
- `/MACHINEWIDEWRITE`: also persist that allowlist in the user environment; ignored unless
  `/ENABLEWRITE` or `/PRESET=team-runbook` is present (and cannot be combined with `/PRESET=enterprise-readonly`).

Without `/RESETCONFIG`, existing configuration is kept. Without `/ENABLEWRITE`, `/DISABLEWRITE`,
or `/PRESET=...`, the installer passes no write flag to setup and leaves an existing user write
environment unchanged, with one exception: when `/VAULT=` names another folder than the recorded
one, the value this installer had created is removed after a successful setup.

A script that passes `/VAULT=` must also pass `/MEMORYVAULT=` (and `/RUNBOOKVAULT=`) when it uses
them: see [Silent install](installation-windows.md#5-silent-install-deployment).

## What does the Windows uninstaller remove, and what does it leave behind?

Before you uninstall, close your AI assistants and the Datacron control panel, and delete the
Datacron line you pasted in Claude's preferences, if any. The uninstaller cannot reach that line.

The uninstaller attempts to remove Datacron's MCP entries from user configs and from the project
config under the vault stored by the installer. It removes Datacron-managed user-scope memory
protocol blocks, the application directory and shortcuts, Datacron's user `PATH` entry, and the
installer's registry state. It also removes the daily backup task created by
`datacron backup schedule`. Other MCP servers in shared config files are preserved.

Backup archives and the backup settings file are never deleted.

It never deletes the vault, Markdown notes, or the `.datacron` sidecar, including the config,
index, identities, history, operation journal, audit data, and logs. It removes `DATACRON_WRITE_PATHS`
from the user environment only when this installer created it (`/MACHINEWIDEWRITE` or the second
write box) and nobody changed it since; any pre-existing or user-modified `DATACRON_WRITE_PATHS`
value is left unchanged. Project protocol blocks installed
manually and project registrations for other vaults may remain; remove them with
`datacron protocol uninstall` or `datacron unregister` before uninstalling the executable.

Close your assistants first: the files a running Datacron uses cannot be deleted, so part of an
`_internal-<version>` folder can stay in the installation folder. Delete it after a restart.

## How do I get my notes back from a copy?

Plug in the stick or disk, or download the copy to the computer. Open Datacron Companion, and on the
**Home** page press **Get my notes back from a copy**. For a locked copy, first type its 8 words and
press **Open with the 8 words**. Then press **Put my notes back**, then **Use these notes**. Nothing
in use changes before that last button. The steps, what is not put back, and what to do if the computer
stopped on the way are in
[Get your notes back from a copy](backup-and-transfer.md#get-your-notes-back-from-a-copy).

## Do I need ripgrep?

No, but it is recommended. `search_regex` uses ripgrep when the server finds it. Without
ripgrep it falls back to a built-in scan, which:

- is slower, and searches only the indexed notes: a note changed outside Datacron is seen once
  the index has caught up with it;
- uses Python regular-expression syntax instead of ripgrep's, so a few patterns behave
  differently;
- refuses patterns longer than 512 characters and stops when its time budget
  (`DATACRON_REGEX_FALLBACK_TIMEOUT_SECONDS`) runs out, which a query that matches nothing can
  reach on a large vault.

The Windows installer includes ripgrep, so you only need the steps below with a PyPI install
(or if the installer's copy was removed). `datacron status` shows which backend is in use on
its `regex:` line. To add ripgrep:

1. Install it: `winget install BurntSushi.ripgrep.MSVC` on Windows, `apt install ripgrep` or
   `brew install ripgrep` elsewhere.
2. Restart your AI client: a client that is already running keeps its old `PATH`.
3. Check what the server sees: `datacron status` checks the `PATH` of the terminal it runs
   in, while the server started by your client reports its own view as
   `capabilities.regex_search_ripgrep` in `session_context`. If that is still `false` after
   the restart, set `DATACRON_RIPGREP_PATH` to the absolute path of `rg` (on Windows,
   `(Get-Command rg).Source` prints it) in the environment of the server.

## How do I update Datacron?

1. Close your AI assistants and the Datacron control panel.
2. Rerun the latest `Datacron-Setup.exe` and choose **Keep** when it finds your existing
   configuration, or run `python -m pip install --upgrade datacron` for a PyPI install.
3. Restart your AI clients so they load the new version.
4. Run `datacron doctor` to confirm that everything is still wired up.

## What if my antivirus blocks a file during a backup?

A file Datacron cannot read, one an antivirus blocks for example, is named in the output and in
`manifest.json`: the archive is written but marked incomplete (exit code `3`). If it is a file no
archive can do without (configuration, identity or journal), the run fails instead. A file the
antivirus removed is no longer in later backups: take it from an earlier archive that holds it,
while that archive is still kept. Datacron never changes the antivirus or its settings. See
[Backup, export and import](backup-and-transfer.md#when-an-archive-is-incomplete).

## Where are the logs, and how do I diagnose a problem?

Setup creates `<vault>/.datacron/logs/`, `datacron status --vault "VAULT_PATH"` reports the
vault, note count, index state, index database, and expected daily sidecar log path, and
`datacron doctor --vault "VAULT_PATH"` (or `--support-bundle support-bundle.json`, which works even
when `policy.yaml` is invalid and scrubs paths and secrets automatically) checks system policy,
index, and clients read-only. Start diagnosis with those commands and verify the intended vault.
Doctor runs in your terminal, but the server runs with the environment `datacron setup` wrote into
each client entry. For the write boundary check, doctor therefore reads whichever of
`DATACRON_MEMORY_ROOT` and `DATACRON_RUNBOOK_VAULT` your terminal lacks from the registered client
entries of the vault: `--memory-vault`, `--runbook-vault` and the terminal environment still win,
and an entry that disagrees with them is not used. When entries disagree with each other, each distinct
pair is checked and the failing clients are named. Relative paths in an entry are ignored, because
the server resolves them against a folder doctor cannot know. The memory vault gets the same
treatment for every check, including the vault configuration, the search index and the health scan
(whose sidecar lives under it): when your terminal sets none and every entry names the same existing
memory vault, and the vault has no `.datacron/VAULT.yaml` of its own, doctor uses it and a
`memory_root` row names the clients. When entries disagree, one names no memory vault, the folder is
missing or overlaps the vault, or the vault has its own configuration, the `memory_root` row warns
and names the clients, and doctor keeps your terminal values: pass `--memory-vault` or rerun
`datacron setup`. When an entry sets its own `DATACRON_EXTRA_READ_VAULTS` (setup never writes it,
but keeps a hand-written one), doctor validates that client's runbook paths with the entry's
mounts, as the server it launches does; a blank value means no mounts, and an entry whose value cannot be read or holds a relative
path is ignored. Known limit: when this terminal sets `DATACRON_RUNBOOK_VAULT` itself, entries are
only used if they agree with it.

The location of the runtime log files is controlled by `DATACRON_LOG_DIR`; its current default is
`~/.datacron/logs`. If the sidecar log directory is empty, check that environment value and the
default directory. Set `DATACRON_LOG_DIR` to `<vault>/.datacron/logs` in the server environment if
you want runtime logs colocated with the vault. Daily files use the name
`datacron_YYYYMMDD.log`; the handler switches files at local midnight and appends
to the same daily file after a restart. Files older than 14 days are pruned at
startup and on date changes. Warnings are also sent to stderr. When reporting a failure, include the
`datacron status` output, Datacron version, client name and scope, and the relevant redacted log
lines.
