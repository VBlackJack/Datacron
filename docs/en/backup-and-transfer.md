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
| the write folders and the runbook folder of the documents vault | every other file of the documents vault |

The last row matters. Documents you keep in the vault outside the write and runbook folders are
**not** in the archive. The command says how many Markdown files it left out: back them up with
your usual tool.

Archives are **not encrypted**. They hold your notes, and by default the previous versions of
your notes, which may contain secrets you have since removed.

## Move to another computer

On the old computer:

```powershell
datacron export D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

Leave `--memory-vault` out if you have a single vault. `--no-history` leaves out previous note
versions: reverting to one of them after the import then reports that the history is missing.

On the new computer, into empty or missing folders:

```powershell
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --dry-run
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

Import checks the whole archive first, never overwrites anything, rebuilds the index and prints
the `datacron setup` command that registers your clients. It configures no client unless you pass
`--client`.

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

### 2. Synced folders (company or personal OneDrive)

Archives are not encrypted, and people who administer the account that holds the folder can read
them. `configure` says so once and asks for confirmation, or takes `--acknowledge-cleartext`. It
also shows how many possible secrets the scan finds in your current notes.

In a synced folder, Datacron writes by default:

- in the synced folder, a **light** archive, without previous note versions;
- on this computer only, a **complete** archive, in the `backups` folder beside `backup.json`.

Pass `--with-history` to put the complete archive in the synced folder instead. Datacron writes
into the folder but cannot confirm that the upload happened: check your sync client.

### 3. Run them

```powershell
datacron backup run
datacron backup schedule --at 12:30
```

`schedule` registers a Windows task for your user that runs `datacron backup run --if-due` every
day. It catches up after sleep and also runs on battery. On Linux and macOS, it prints the cron
line or launchd entry to install and changes nothing. `--remove` deletes the Windows task.

If your computer is managed and the task cannot be registered, your settings are kept and the
command to run by other means is printed. An enterprise policy that restricts
`allowed_write_roots` refuses a destination outside those folders: an administrator has to add it.

`--if-due` does nothing until 24 hours (`--interval-hours`) have passed since the last
successful run.

### 4. Check them

```powershell
datacron backup list
datacron backup verify datacron-1a2b3c4d-20261221T123000Z-5e6f7a8b-full.zip
```

`list` never opens the archives, so cloud-only files are not downloaded. `verify` opens one.
Test a restore now and then: import an archive into a temporary folder.

## How many are kept

| Folder | Kept |
|---|---|
| destination | the last 7 days that have an archive, and 4 weeks |
| complete archives on this computer | 3 |

Only archives this computer wrote and recorded are deleted, and only while the file still has the
recorded name and size. The newest verified one is never deleted. An archive taken while a write
operation was pending or blocked is never deleted. After you change the destination, the archives
in the old folder stay there.

## Settings file

`backup.json` sits beside the Companion profile: `%LOCALAPPDATA%\Datacron\` on Windows,
`~/.config/datacron/` elsewhere. `DATACRON_BACKUP_CONFIG` names another file. A scheduled task does
not inherit variables set in your terminal.

## Restoring after a loss

1. Stop your MCP clients.
2. Import the archive into new empty folders.
3. Run the printed `datacron setup` command to point the clients at them.
