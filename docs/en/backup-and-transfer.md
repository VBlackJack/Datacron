# Backup, export and import

**English** | [Français](../fr/backup-and-transfer.md)

Datacron writes one kind of archive, used both for regular backups and to move to another
computer. It is an ordinary ZIP file that you can read without Datacron, with a `manifest.json`
listing every file, its size and its SHA-256.

## What an archive holds

| Included | Not included |
|---|---|
| `_memory`, `_runbooks` | the search index (rebuilt on import) |
| `.datacron`: configuration, note identities, operation journal, stored note versions | locks, logs, temporary files, scrubber state |
| the write folders and the runbook folder of the documents vault | the other files of the documents vault, unless you ask with `export --include-docs` |
| | empty folders: they are not restored |

The third row matters. Documents you keep in the vault outside the write and runbook folders are
**not** in a regular backup. The command says how many Markdown files it left out: back them up
with your usual tool, or export them with `--include-docs` (version control folders named `.git`
stay out).

Archives are **not encrypted**. They hold your notes, and by default the previous versions of
your notes, which may contain secrets you have since removed.

Export and backup are refused in read-only mode: a consistent copy needs the writer lock inside
`.datacron`.

## When an archive is incomplete

Datacron never hides that something is missing. A file it cannot read, a link, a name that
Windows cannot hold, a damaged stored version or journal, or an expected folder that is missing or
empty does not stop the archive: it is published, marked **incomplete**, with each path and reason
in `manifest.json` and in the output, and the command exits with code `3`.

Two more cases are problems: a write operation still pending that touches a note the archive does
not cover, and notes a memory migration left in a `.datacron/migration-tombstone-*` folder. For
those, compare the folder with your memory vault and move the notes it lacks into it, or move them
all to a folder outside the vault, then run the backup again.

| Exit code | Meaning |
|---|---|
| `0` | done |
| `1` | failed: no new archive you can count on. Also: an import restored the vault but the client asked for with `--client` could not be configured |
| `2` | the command was not understood: a wrong or missing option, or a vault that does not exist |
| `3` | an archive was written or restored, and something is missing from it. Also: `backup run` saved a memory vault that its documents vault no longer uses |
| `4` | nothing was done: another backup or export of this vault was running |

A missing vault folder, an unplugged drive for example, fails the run. So does a configuration,
identity or journal file that cannot be read.

An expected folder is a write or runbook folder you configured, or one that the last complete
backup held files from. It is a problem when it is missing.

`_memory` and `_runbooks` in the memory vault are reserved: once they held files, finding one empty
makes the archive incomplete. A sync client or an assistant can empty them by mistake. Restore their
files from the last complete archive.

You may empty any other of these folders: the archive is complete. Until the folder holds files
again or leaves your configuration, the run, `--json`, `backup verify`, `backup list`,
`datacron doctor` and the Companion say since which archive it is empty and how many files it held:
that is the archive to open if you want them back.

One more case is a problem: a volume was mounted on the folder at the last complete backup, and the
folder is now empty and no longer a mount point. Mount the volume again. A missing or empty memory
vault stops the run.

`backup configure` run again keeps what it knows of these folders. To stop expecting a write or
runbook folder, take it out of your settings and run `backup configure` again: it names the folders
it no longer expects.

## Move to another computer

On the old computer:

1. Stop your AI clients, so that nothing changes after the copy.
2. Export to a USB disk or a share:

```powershell
datacron export D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --include-docs
```

Leave `--memory-vault` out if you have a single vault. `--no-history` leaves out previous note
versions: reverting to one of them after the import then reports that the history is missing.

On the new computer:

3. Install Datacron. In the Windows installer, give it a temporary empty folder as vault and leave
   "Let my AI assistants write notes" unticked.
4. Check the archive, then import it into new empty or missing folders:

```powershell
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --dry-run
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

5. Point your clients at the restored folders.
   - **Installed with the Windows installer:** run the installer again and choose the restored
     folders (a custom runbook folder goes in the third field, "Runbooks folder"), keep "Keep my
     current Datacron configuration", and tick "Let my AI assistants write notes".
   - **Installed without the installer:** run the `datacron setup` command that the import printed.
     Do not use it on an installer setup: it does not update the vault the installer remembers, so
     the next upgrade would point your clients back to the temporary folder.
6. If the import listed other write folders, add them to `DATACRON_WRITE_PATHS` in the client
   entry.
7. Open your AI client and ask it to search for a note you know.
8. The temporary folder of step 3 is no longer used.
9. Configure the backups again: their settings do not travel.

```powershell
datacron backup configure --vault C:\Notes\docs --memory-vault C:\Notes\memory
datacron backup run
datacron backup schedule
```

On the old computer:

10. Stop its scheduled backup:

```powershell
datacron backup schedule --remove
```

Import checks the whole archive first and never overwrites anything. It refuses a target inside a
vault in use. Some disks treat names that differ only by case or by the way an accent is encoded as
one name. There the second file gets a suffix such as ` (2)` and is listed with its original name,
and two such folders become one, which the import says, naming both. Links to a renamed file are not
rewritten. It configures no client unless you pass `--client`.

## Regular backups

### 1. Choose where they go

```powershell
datacron backup configure --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

The destination is always your choice. In a terminal, the command proposes the folders it found
(company OneDrive, personal OneDrive, other fixed drives) and accepts any path you type. It can
also be given directly:

```powershell
datacron backup configure --destination E:\Backups --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

Any folder works: local, another drive, a network share such as `\\server\share\backups`, or a
synced folder. `--destination onedrive` is a shortcut that works only when a single OneDrive
account is present. A folder inside a vault is refused, and a folder on the same drive as the
vault is accepted with a warning.

Only `configure` creates the destination. It writes a small file there,
`.datacron-backup-destination`, and a run refuses a folder without it: an unmounted disk or a
reused drive letter never receives a backup by mistake. To use a folder that lost the file, run
`configure` again.

### 2. Synced folders

Datacron recognises **OneDrive** folders only. For any other synced folder (another cloud client,
a redirected folder), `configure` says it treats it as an ordinary folder: add `--synced`.

Archives are not encrypted, and people who administer the account that holds the folder can read
them. `configure` says so once and asks for confirmation, or takes `--acknowledge-cleartext`. It
also shows how many possible secrets the scan finds in your current notes.

In a synced folder, Datacron writes by default:

- in the synced folder, a **light** archive, without previous note versions;
- on this computer only, a **complete** archive, in the `backups` folder beside `backup.json`.

Pass `--with-history` to put the complete archive in the synced folder instead: no local copy is
kept then. When there is a local copy, it is written first, so it exists even when the destination
is unavailable. Datacron writes into the
folder but cannot confirm that the upload happened: check your sync client.

Running `configure` again on the same folder keeps `--synced`, `--with-history` and the interval
unless you give an option, and says what it kept. `--not-synced` and `--without-history` undo them.

A former memory vault counts as abandoned only on positive evidence: the settings or a client
entry of that documents vault name another memory vault, none names the former one, and all of
them can be read. Until the memory vault in use has its own backup, `datacron doctor`, the
Companion and `session_context` say that the regular backup still saves the former memory vault,
and `setup` and `migrate-memory` print the command.

`configure` replaces a former backup only after a real migration: the former one saved a single
vault, the new one a documents vault and a separate memory vault. It then takes its destination and
options unless you give others, and says that the archives already written are kept and no longer
rotated. In every other case it keeps both backups, both run, and it prints the command that
removes the other one.

`datacron backup configure --remove` removes exactly the backup the options name, or nothing:
`--vault <folder> --memory-vault <folder>`, or `--vault <folder>` alone for a single vault. Its
archives are kept.

### 3. Run them

```powershell
datacron backup run
datacron backup schedule --at 12:30
```

`schedule` registers a Windows task for your user that runs `datacron backup run --if-due` every
day. It catches up after sleep and also runs on battery. With the installed `datacron.exe`, a
console window may appear while it runs: do not close it. On Linux and macOS, the command prints
the cron line or launchd entry to install and changes nothing. `--remove` deletes the Windows task.

If your computer is managed and the task cannot be registered, your settings are kept and the
command to run by other means is printed. An enterprise policy that restricts
`allowed_write_roots` refuses a destination outside those folders: an administrator has to add it.
If it only excludes the local copy, that copy is skipped and said so.

With the default interval, `--if-due` runs once per calendar day. With another
`--interval-hours`, it waits that many hours since the last successful run.

### 4. Check them

```powershell
datacron backup list
datacron backup verify datacron-1a2b3c4d-20261221T123000Z-5e6f7a8b-full.zip
```

`list` shows, per vault, the last complete backup, the last success, the last error, and **LATE**
when no complete backup happened within twice the interval. It reads only the table of contents
of each archive, to mark one that cannot be opened, and leaves cloud-only files alone so that
nothing is downloaded. `verify NAME` opens one, and shows what an incomplete archive
lacks. Test a restore now and then: import an
archive into a temporary folder.

**A scheduled run that fails shows nothing on screen.** Look at `datacron backup list` (and
`datacron doctor`) from time to time.

## How many are kept

| Folder | Complete archives kept |
|---|---|
| destination | the last 7 days that have one, and 5 weeks (about four weeks back) |
| local copies on this computer | 3 |

Incomplete archives, and those taken while a write operation was pending, are counted apart: the
3 newest are kept and they never push a complete one out. "Newest" follows the order in which
archives were written, so a wrong clock does not delete them. Only archives this computer wrote
and recorded are deleted, and only while the file still has the recorded name and size. The newest
complete one is never deleted. After you change the destination, the archives in the old folder
stay there.

## Settings file

`backup.json` sits beside the Companion profile: `%LOCALAPPDATA%\Datacron\` on Windows,
`~/.config/datacron/` elsewhere. `DATACRON_BACKUP_CONFIG` names another file. A scheduled task does
not inherit variables set in your terminal.

## Restoring after a loss

1. Stop your AI clients.
2. Import the newest complete archive into new empty folders.
3. Point the clients at them, as in step 5 of the move above.
