# Backup, export and import

**English** | [Français](../fr/backup-and-transfer.md)

Datacron writes one kind of archive, used both for regular backups and to move to another
computer. It is an ordinary ZIP file that you can read without Datacron, with a `manifest.json`
listing every file, its size and its SHA-256. The one archive you cannot read freely is the
[locked copy](#a-locked-copy-for-the-internet-or-a-stick): the same archive, behind 8 words.

## Take everything with you now: the emergency copy

For when you have to leave, change computers, or hand your notes to someone else. It needs a USB
stick or disk, and the control panel (**Datacron Companion**).

1. Plug in the stick or disk.
2. On the **Home** page, in **Emergency copy**, press **Copy everything to a USB stick or disk**.
3. Check the disk under **Where to copy**. When there is only one you can unplug, it is already
   chosen. Then press **Start the copy**.
4. Leave the disk plugged in and Datacron open until the page says that the copy is finished. Do
   not close the lid of the computer.
5. Eject the disk.

**Whoever has this disk can read everything on it: your notes are not locked.** If the disk asks
for a password when you plug it in (BitLocker), it asks for it on the other computer too: keep that
password, or its recovery key, somewhere else than on this computer.

What is copied: your notes and what your assistants remember, with their previous versions, their
git repositories and the other files of these folders. Not the rest of the computer, and not the
folders that Datacron only reads.

The copy goes into a new folder of the disk. Nothing already there is changed, and your regular
backups keep their settings. Beside the copy, `LISEZ-MOI - READ ME.txt` says how to read the notes
at once by opening the ZIP, without installing anything.

The page says it first when the copy is not complete, and names what is missing. When Datacron
cannot make its usual archive (a damaged settings file, for example), it writes a plain ZIP of
every file it can read.

A file whose name the usual archive cannot take (a very long name, or `?` or `:` in it) is not left
out: it goes into `Datacron-files.zip`, beside the copy, under a name every computer can write.
When the disk has no room for it, or if you choose to leave these files out, the page and the text
on the disk name them as not copied.

On macOS and Linux, a disk is chosen for you only when the system says that it can be removed; when
the system says nothing, a disk mounted under `/media` or `/run/media` counts too. The others say
that they are perhaps inside this computer. The copy is read again after it is written, but not
from the disk itself.

A complete emergency copy also counts for the [reminder to back up](#5-see-them-in-the-companion),
when you chose a delay there. A plain ZIP, a copy that is not complete, or one made with an earlier
version does not. The reminder relies on what Datacron recorded when the copy ended: it does not
check that the copy still exists.

To get the notes back in Datacron, follow the next section.

## A locked copy, for the internet or a stick

For when you want your notes somewhere else, on the internet (OneDrive, Google Drive, Proton
Drive...) or on a USB stick, without whoever finds them being able to read them. It is a single
file, opened by 8 words. It needs the control panel (**Datacron Companion**).

1. On the **Home** page, in **Locked copy**, press **Make a locked copy**.
2. Choose where to put it, then press **Continue**. The panel proposes the last place used, your OneDrive accounts (on Windows), your other disks (a stick, a USB disk, a second disk of the
   computer) and the Downloads folder of this computer (to send the file afterwards with your web
   browser). **Another folder** takes a path you type: on a Mac or on Linux, it is the way to your
   OneDrive folder.
3. The first time, press **Create 8 new words**. Press **Print the sheet**, or copy the 8 words and
   the 4-digit sheet number by hand. Then press **I have kept my words**.
4. Type or paste the 8 words, then press **Make the copy**.
5. Leave Datacron open until the page says that the copy is made. Do not close the lid of the
   computer, and leave a stick or disk plugged in.
6. If the file goes to the internet, wait until it has been sent completely. If you made it in
   Downloads, send it yourself, with the text file beside it.

**If you lose the words, nobody can open the copy, not even Datacron.** It does not keep them: you
type or paste them at each copy.

- Do not take a photo of the words, do not write them in your notes, and do not keep them in the
  same account as the copy. A password manager is fine. Put the sheet away, far from the computer.
- Use the same words next time. If you create new ones, keep both sheets: each copy opens only with
  the words it was made with, and the file name ends with their sheet number.
- **Whoever has the words and a copy can read everything.**

**What is in it:** the same as in the [emergency copy](#take-everything-with-you-now-the-emergency-copy):
your notes, what your assistants remember, their earlier versions and the other files of these
folders. Not the folders that Datacron only reads: the page names
them, before the copy and at the end. Three differences:

- a file whose name is too long, or has `?` or `:` in it, is **not** in the copy, nor put beside it:
  the page names it as missing, as it does a file that could not be read;
- the Datacron installer is not put beside it: on a new computer, download it;
- when Datacron cannot make its archive (a damaged settings file, for example), nothing readable
  is written instead: the page then points to the emergency copy.

**What can be seen without the words:** the name of the file (date, time and sheet number), its size,
and that it is a Datacron locked copy. Not your notes, nor their names.

**The lock covers this copy only.** The notes on the computer, the regular backups and the emergency
copies stay readable. On an online account or a removable disk that Datacron recognises, the page
warns you when it finds your notes folders or Datacron backups there. It does not see everything:
look yourself.

Each copy is a new file. Datacron makes none by itself and deletes none of the old ones. A complete
copy counts for the [reminder to back up](#5-see-them-in-the-companion), when you chose a delay there.
A copy that is not complete, or one made with an earlier version, does not count. The reminder relies
on what Datacron recorded when the copy ended: it does not check that the copy still exists.

**To get the notes back**, see [the next section](#get-your-notes-back-from-a-copy).

### Open a locked copy without Datacron

On Windows, a double click is not enough: File Explorer cannot open this file.

1. Put the copy in the **Downloads** folder of the computer, unless it is already there: download it
   if it is on the internet, otherwise copy and paste it (dragging it could move it). Do not open it
   in OneDrive, Google Drive, Proton Drive or on a USB stick: what comes out lands beside it and can
   be read without the 8 words. If your Downloads folder is itself sent to the internet, use another
   folder of the computer.
2. Install [7-Zip](https://www.7-zip.org).
3. In Downloads, right-click the copy (on Windows 11, then **Show more options**), choose **7-Zip**,
   then **Extract Here**.
4. Type the 8 words: in small letters, without accents, with one space between two words.
5. A second `.zip` file comes out, with `notes` in its name. Open it: it asks for no password.

**To check the words without taking anything out:** right-click the copy as in step 3, choose
**7-Zip**, then **Test archive**, and type the 8 words. Nothing is written, so the copy can stay
where it is. If the words are right, 7-Zip says **There are no errors**.

If you cannot install 7-Zip, Windows has a tool of its own, `tar`, which is used by typing a line.
Open the **Downloads** folder, where you put the copy, right-click an empty space and choose
**Open in Terminal** (Windows 11).
Type this line, with the name of your file in place of `copy.zip` and your words in place of
`the 8 words`, keeping the quotation marks, then press **Enter**:

```
tar -xf "copy.zip" --passphrase "the 8 words"
```

The second `.zip` file comes out in the same folder. **The terminal can keep this line, with your
words, even after you close it:** do not do this on someone else's computer. The printed sheet does
not name this tool, but it is part of Windows: you can type your words there.

On a Mac or on Linux, use a program that opens ZIP files protected by a password (AES-256), for
example Keka or PeaZip.

What was tried: the command line of 7-Zip and the `tar` of Windows, on small files. The steps above
in the 7-Zip window, Keka and PeaZip have not been tried with a locked copy.

- If the program says that the password is wrong or that the data is wrong, the copy is not
  necessarily damaged: read the words again, delete the `.zip` file that has just come out (not the
  copy), then start again. If it fails again, take another copy.
- If you have no other copy, do not delete the file that came out the last time: open it. Most of
  the notes can still be in it.
- If the second `.zip` comes out without the words being asked for, stop: this is not your copy.
- Never type the words in the window that opens when you download the copy.
- Keep the original copy. On someone else's computer, when you have finished, delete the copy you put
  there and everything that came out of it, in the Recycle Bin too.
- **If you have already opened a copy in OneDrive, in another folder sent to the internet or on a
  stick**, delete `your-notes-open-next.zip` (or `vos-notes-ouvrir-ensuite.zip`) from it, with what
  you took out, then delete them from the Recycle Bin of the computer and from the recycle bin of the
  website too. On a work or school OneDrive, your organisation may still be able to get them back.
- The text beside the copy and the sheet of version 2026.1226.00 did not say where to open the copy.
  Datacron replaces that text when it makes a new copy in the same folder, unless you changed it or it
  is kept online only (a cloud beside its name): then delete it first, and the next copy brings the
  new one. On a sheet already printed, add by hand: "open the copy in Downloads".

**Technical facts.** A ZIP with one entry, locked with WinZip AES-256 (AE-2). The words come from a
list of 2,048, in French or in English, and hold 80 random bits, which is below 128 bits: see
[the security boundary](security-boundary.md#locked-copy). On a FAT32 disk, a copy over 4 GB is
refused. Making a copy needs free room on this computer, about twice the size of what is copied,
three times when the copy stays on the same disk. Opening one without Datacron needs room for twice
the size of the copy, and for the notes you take out. The git repositories of the folders go into the
copy with their history. The commands `datacron import` and `datacron backup verify` do not open a
locked copy.

## Get your notes back from a copy

For a new computer, a lost notes folder, or notes that someone hands to you. It needs the stick or
disk that holds the copy, or the copy as a file you received or downloaded, and the control panel
(**Datacron Companion**). No command is typed.

1. Plug in the stick or disk. If Windows shows it with a padlock, open it first in File Explorer.
   If the copy is on the internet, download it to this computer first, in Downloads for example.
2. Open **Datacron Companion** from the Start menu. If Datacron is not on the computer, run
   `Datacron-Setup.exe` from the folder of the copy (or download it from the
   [latest release](https://github.com/VBlackJack/datacron/releases/latest)), keep what is
   proposed, and tick **Open Datacron Companion** on the last page. A locked copy has no installer
   beside it: download it.
3. On the **Home** page, press **Get my notes back from a copy**. If the page is in French, first
   choose **English** in the list **Langue**, at the foot of the menu.
4. A copy is already chosen: the newest readable one that holds your own notes, complete or not. A
   locked copy is chosen in advance only when no readable copy can be used: if a locked copy in the
   list is newer, choose it yourself. Check the choice in the list. The new folder is already filled
   in. For a [locked copy](#a-locked-copy-for-the-internet-or-a-stick), first type
   its 8 words and press **Open with the 8 words**: the new folder shows once the copy is open.
5. Press **Put my notes back**. Leave the disk plugged in and Datacron open while it runs. You can
   cancel.
6. When the page says that your notes are back, press **Use these notes**.

**Nothing in use changes before Use these notes.** The files go to a new folder; the copy is only
read. Keep the copy until you have seen your notes.

**Where copies are looked for:** in the folders named `Datacron ...` at the top of the disks
(emergency copies, and backups kept in `Datacron Backups`), and in the backup folders this computer
already knows. On Windows, the disk of Windows is not searched; on macOS and Linux, the disks
mounted under `/Volumes`, `/media`, `/run/media` and `/mnt` are.

**Locked copies** are also looked for in Downloads, on the Desktop, at the top of the disks you can
unplug and, on Windows, in your OneDrive folders (at their top and in the folders named
`Datacron ...`). On a Mac or on Linux, type the path of a copy that is in OneDrive (see below). In
the list, one reads **Locked copy**, with its sheet number. Its words are checked before anything
is restored, and the whole copy is checked before anything is put back. If the words are wrong,
the page says what it can: a word that is not in the list, a missing word, two words perhaps
swapped, or the sheet that this copy needs.

**A copy that is somewhere else:** in the field **Or the full path of another copy (.zip), even one
you received or downloaded, or of its folder**, type or paste its path, or the path of its folder,
then press **Enter** (in File Explorer,
right-click it and choose **Copy as path**). The panel looks there and checks in the list the copy
you named or, for a folder, its newest usable copy, one with your own notes when there is one. Then
press **Put my notes back**. If you press that button without pressing Enter first, the first press
only looks, and the next one starts. When the path gives no copy that can be used, none is checked
and the page says why; empty the field and press **Enter** to use the list again.

**The new folder** is `Datacron` in your home folder, or `Datacron 2` and so on when that name is
taken. The notes are in `notes` and, for a copy that has a separate memory, what the assistants
remember is in `memory`. The panel refuses a folder that is not new or empty, that is inside a
folder in use, on a network share (Windows), on the removable disk of the copy, on a Windows drive
letter that is not a disk, or in a folder that has the name of a drive sent to the internet:
OneDrive, Google Drive, Proton Drive, Dropbox, Nextcloud, iCloud Drive, pCloud Drive, kDrive and a
few others. It knows them by their name, so it cannot recognise them all, for example a folder that
was renamed: choose a folder that stays on this computer. On a Mac, Desktop and Documents are sent
to the internet when iCloud keeps them.

**After Use these notes**, the panel uses these folders and updates its search index. Connect your
AI assistants on the **MCP Clients** page, including those that were already connected to another
folder. Configure the regular backups again: their settings do not travel. If your assistants also
wrote in other folders, add those folders to `DATACRON_WRITE_PATHS` in the Datacron entry of each
assistant; the entry on the first computer holds the list.
**Open the git repositories of the notes only if you trust whoever made the copy**: a git
configuration or a hook can start a program.

**Files that are not put back:** those of `Datacron-files.zip`, when it is beside the copy. Open
that ZIP and copy them yourself.

**If something goes wrong**, the page says what to do:

- the copy was made by a newer Datacron: it is good. Run the `Datacron-Setup.exe` beside it, or
  install the latest version (a locked copy has none beside it). Do not tick **Open Datacron Companion** on its last page: open the
  panel from the Start menu, so that it keeps the folders it uses today;
- the copy is damaged: choose another one. For a locked copy,
  [7-Zip and the 8 words](#open-a-locked-copy-without-datacron) can still take out most of the
  notes;
- the folder holds only a plain `Datacron-files.zip`: Datacron does not put it back. Extract it
  with File Explorer into the new folder that its line names, then type the folders that the line
  gives on the **Vaults & Index** page;
- files are in place but their paths are too long for this Windows: before you press
  **Use these notes**, either allow [long paths](#long-paths-on-windows) and restart, or put the
  notes into a shorter folder. For that, press **Close**, then **Get my notes back from a copy**,
  then **Choose another copy**, type a short new folder such as `C:\Vault`, and press
  **Put my notes back**.

**Closing the panel's browser window does not stop a restore.** Closing Datacron itself does.

**If the computer stopped during a restore:** open Datacron again and press **Get my notes back from
a copy**. When the restore had finished, the page offers **Use these notes**. Otherwise press
**Put my notes back** again: the copy is intact, and the new folder is then `Datacron 2`. The
unfinished folder `Datacron` holds a folder whose name starts with `.dc-import-` (hidden on macOS
and Linux): you can delete that unfinished `Datacron` folder once your notes are back.

### Notes put back into a folder sent to the internet

Up to version 2026.1226.00, the panel could accept a new folder in Google Drive, Proton Drive,
Dropbox, Nextcloud, iCloud Drive or another drive of this kind. The command `datacron import` could
also do so, up to version 2026.1227.00. Your notes can be read there. If the page still offers **Use these notes** for that folder, do not press it. Bring your notes back to
this computer:

1. Close your AI assistants and Datacron.
2. Copy the whole folder, the one that holds `notes` and perhaps `memory`, to a short place such as
   `C:\Vault`. Not in Documents nor on the Desktop: OneDrive or iCloud can send them. If a file
   cannot be copied, stop there and keep the old folder.
3. Open Datacron. On the **Vaults & Index** page, type the new `notes` folder in the field for your
   notes and, if there is one, the new `memory` folder in the field for the memory. Click
   **Save the vaults**.
4. Configure your assistants again on the **MCP Clients** page, and choose again where the backups
   go on the **Home** page.
5. Once you have seen your notes in the new folder, delete the old folder, then delete it from the
   Recycle Bin of the computer and from the recycle bin of the website too.

Regular backups that were set for the old folder fail once it is deleted. Remove them with
`datacron backup configure --remove` and the `--vault` and `--memory-vault` of the old folder.

## What an archive holds

| Included | Not included |
|---|---|
| `_memory`, `_runbooks` | the search index (rebuilt on import) |
| `.datacron`: configuration, note identities, operation journal, stored note versions | locks, logs, temporary files, system files such as `Thumbs.db`, scrubber state |
| the write folders and the runbook folder of the documents vault | the other files of both vaults, unless you ask (see below) |
| git repositories found inside what the archive takes, with their history | the `*.lock` files of a `.git` folder and its unfinished `tmp_*` objects |
| | empty folders: they are not restored, except those a git repository needs |

The third row matters. Documents you keep outside the write and runbook folders are **not** in a
regular backup until you ask for them:

```powershell
datacron backup configure --include-docs --vault C:\Notes\docs --memory-vault C:\Notes\memory
datacron export D:\datacron-move.zip --include-docs --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

The archive then holds every file of the documents vault and of the memory vault, whatever the
folder names (`.obsidian`, `node_modules` and the like included). Still left out: what the right
column of the table names, the documents vault's own `.datacron` folder when the memory vault is
separate, and links, which make the archive incomplete. When your runbook vault is the documents
vault itself, every file is already taken, and `--without-docs` is refused because it would leave
runbooks out. `export` and `backup run` say how many files they left out.

In a terminal, `export` asks whether to take these files, and Enter takes them. `--include-docs` and
`--without-docs` answer in advance, and `--json` never asks. A script that runs `export` in a
terminal must pass one of the two options.

### Git repositories

A `.git` folder is copied file by file, with its commits, branches, configuration and hooks. On
Linux and macOS, make the hooks executable again after an import. No git program is needed. That
holds for light archives and for `export --no-history` too: what you once committed, a removed
secret included, travels with the repository.

Files are listed, copied and listed again until nothing has moved, at most four listings
in each attempt. A repository that still changes then is reported as "kept changing while being
read" (`keeps_changing` in the manifest) and the archive is incomplete: run the backup again when
the work on it has stopped. What you change after the last listing goes into the next backup.

A repository can keep part of its history elsewhere: a `.git` file that points to another folder (a
linked worktree for example), or an `objects/info/alternates` file. When that place is outside what
the archive takes, the output of the run names the file that points to it: that history is **not**
backed up. The archive still counts as complete, and `backup verify` and `backup list` do not repeat
the warning: run `datacron backup run` by hand once to see it.

A linked worktree restored to another place still points to the old one. Run
`git worktree repair <new worktree folder>` in the restored main repository to fix it.

These archives are **not encrypted**, except the
[locked copy](#a-locked-copy-for-the-internet-or-a-stick). They hold your notes and, by default, their previous versions and
the history of your git repositories, which may contain secrets you have since removed.

Export and backup are refused in read-only mode: a consistent copy needs the writer lock inside
`.datacron`.

### Names too long for Windows

Windows lists the content of a ZIP on a double click only when the names in it are short enough:
past 259 bytes (folders included, an accented letter counting for two), it can say that the folder
is not valid. A file whose name in the archive would be longer is therefore stored under a shorter
one, made of the beginning of the name, a mark of 8 characters taken from the real name, and the
extension: `docs/.../Beginning of the name (a8086a9b).docx`. The mark stays the same from one
archive to the next. The content of the file does not change.

Such an archive also holds, at its root, `NOMS-RACCOURCIS_SHORTENED-NAMES.txt`, which gives the real
name of every shortened one, in French and in English. `import` gives each file its real name back,
and the Companion counts notes by their real names. The list is never restored. It is left out only
if it would pass 256 MiB, which takes hundreds of thousands of shortened names.

An archive with a shortened name is in **format 2**. Datacron 2026.1224.00 and earlier releases
cannot read it: they say that it was written by a newer Datacron, and an import writes nothing.
Update Datacron before you import it. A check made by one of these releases (`backup verify`, or the
check button of the Companion) also marks such an archive as failed although it is sound: check it
again after the update. An archive without a shortened name stays in format 1, which they read.

**Archives already written** keep their long names: Datacron still checks and restores them. To
open one that Windows refuses, use Datacron, 7-Zip or WinRAR, never the `tar` command of Windows.
The next backup holds the short names.

This applies to the whole name in the archive, not to one file or folder name. A file or folder name
over 255 bytes in UTF-8 (about 85 Japanese characters or 127 accented letters) is one that other
systems cannot hold: the file is **left out** of the archive, which is reported as incomplete.
Shorten the name to have it saved.

### Long paths on Windows

A Windows left at its default refuses a full path of about 260 characters or more (folders and file
name together), unless long paths are allowed (the `LongPathsEnabled` system setting, "Enable Win32
long paths" in the group policies). On Windows, a backup and `import` reach such files anyway: they
are copied into the archive, and restored, whether the setting is on or off.

After a restore, **the files are there, but some programs cannot open them** until long paths are
allowed. With long paths off:

- Datacron's index leaves out the notes whose full path is too long, and it is not built at all when
  the path of the restored folder that holds the index is about 180 characters or more, since the
  index file and its temporary name need the rest;
- Datacron cannot write a note there;
- git needs `core.longpaths`, set to `true`, to read the long files of a restored repository, and it
  may still fail to enter a folder that is too long.

`import` then says how many restored files are in that case (`over_path_limit` with `--json`), and
`import --dry-run` how many would be.

To avoid it, restore into a short folder such as `C:\Vault`. Otherwise allow long paths, restart, and
run `datacron reindex`, or, in the panel, press **Update the index** on the **Vaults & Index** page. To
put notes back from the panel into a shorter folder, see
[Get your notes back from a copy](#get-your-notes-back-from-a-copy).

The destination of a backup and of an `export` must be short too: an archive is first written under
a temporary name, 42 characters longer than its own. With long paths off, keep the folder of a
regular backup under about 160 characters, and the full path of an `export` archive under about 210.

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
| `1` | failed: no new archive you can count on. Also: an import restored the vault but the client asked for with `--client` could not be configured. Also: `backup run` or `export` wrote the archive, but the program reading its output stopped early (an incomplete archive keeps code `3`) |
| `2` | the command was not understood: a wrong or missing option, or a vault that does not exist |
| `3` | an archive was written or restored, and something is missing from it. Also: `backup run` saved a memory vault that its documents vault no longer uses |
| `4` | nothing was done: another backup or export of this vault was running |

A missing vault folder, an unplugged drive for example, fails the run. So does a configuration,
identity or journal file that cannot be read.

When every file is taken, both vault folders are expected too. One that disappears during the run,
or that is found empty after it held files, makes the archive incomplete. If you emptied the
documents vault on purpose, run `backup configure --without-docs`; when it is also the runbook
vault, run `backup configure --remove` with the `--vault` and `--memory-vault` of this backup, then
`configure` again (earlier archives stay, no longer rotated).

An expected folder is a write or runbook folder you configured, or one that a backup held files
from, an incomplete backup included. It is a problem when it is missing. While it is empty or
missing, the archive that last held its files is kept at the destination, and also on this computer
as long as runs reach the destination.

`_memory` and `_runbooks` in the memory vault are reserved: once they held files, finding one empty
makes the archive incomplete. A sync client or an assistant can empty them by mistake. Restore their
files from an earlier archive: `datacron backup list` shows them.

You may empty any other of these folders: the archive is complete. Until the folder holds files
again or leaves your configuration, the run, `--json`, `backup verify`, `backup list`,
`datacron doctor` and the Companion say since which archive it is empty and how many files it held:
that is the archive to open if you want them back. For the new archive, `backup verify` and
`import --dry-run` then say that its files are intact and that it does not hold everything.

One more case is a problem: a volume was mounted on the folder at an earlier backup, and the folder
is now empty and no longer a mount point. Mount the volume again. A missing or empty memory vault
stops the run.

`backup configure` run again keeps what it knows of these folders. To stop expecting a write or
runbook folder, take it out of your settings and run `backup configure` again: it names the folders
it no longer expects.

## Move to another computer

The whole move in order, so that nothing is forgotten:

1. **Old computer:** stop your AI assistants.
2. **Old computer:** export with `--include-docs`, so that all your files travel, not only the memory.
3. **New computer:** install Datacron.
4. **New computer:** check the archive with `--dry-run`, which writes nothing.
5. **New computer:** import into new folders.
6. **New computer:** point your AI assistants at these folders.
7. **New computer:** if the import listed other write folders, add them to `DATACRON_WRITE_PATHS`.
8. **New computer:** ask your assistant for a note you know.
9. **New computer:** set up the backup again. Its settings do not travel.
10. **Old computer:** stop its scheduled backup.

The details follow. On the old computer:

1. Stop your AI clients, so that nothing changes after the copy.
2. Export to a USB disk or a share:

```powershell
datacron export D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --include-docs
```

Leave `--memory-vault` out if you have a single vault. `--no-history` leaves out stored note
versions: reverting to one of them after the import then reports that the history is missing. Git
repositories keep their history all the same.

On the new computer, the panel does it without a command: see
[Get your notes back from a copy](#get-your-notes-back-from-a-copy). With the command line:

3. Install Datacron. In the Windows installer, give it a temporary empty folder on the first page
   and leave **Let my AI assistants write notes (in 3 dedicated subfolders only)** unticked.
4. Check the archive, then import it into new empty or missing folders:

```powershell
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --dry-run
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

   **Choose new folders that stay on this computer.** `import` refuses a folder that looks sent to
   the internet: see [Folders sent to the internet](#folders-sent-to-the-internet).

   On Windows, `import` refuses a target in which a folder name ends with a space or a dot, whether
   that folder exists or not: other programs would drop it and open the folder beside it.

   **If the disk of your old notes is locked or failing**, the import still works. Afterwards, give
   `--vault` to the other commands, and `--memory-vault` too if you have a separate memory vault. To
   stop typing them, change the `DATACRON_` variables that name the old folders so that they name
   the new ones. With `--client`, an extra read vault on that disk is left out: add it again once
   the disk is back.

   An import that was killed (power cut, closed window) can leave a folder named `.dc-import-...`
   beside the target: you can delete it.

5. Point your clients at the restored folders.
   - **Installed with the Windows installer:** run the installer again.
     - On the first page, choose the restored notes folder.
     - With a separate memory, tick **Keep the memory in a separate folder** and choose the restored
       memory folder on the next page.
     - With a custom runbooks folder, tick **Use a dedicated runbooks folder** and choose it on the
       next page. If that folder is in the memory folder, the memory box must be ticked too,
       otherwise the page refuses it.
     - Keep **Keep my current Datacron configuration (recommended)**.
     - Tick **Let my AI assistants write notes (in 3 dedicated subfolders only)**.
     - Prefer this to the `datacron setup` command that the import printed: that command also works,
       but the Start menu shortcuts keep opening the temporary folder until you run the installer
       again.
   - **Installed without the installer:** run the `datacron setup` command that the import printed.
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

An archive holds no empty folder, and git refuses a repository without its `refs` and `objects`
folders: the import creates both for every restored repository.

`import` and `import --dry-run` say how many git repositories the archive holds. **Open them only if
you trust the author of the archive**: a git configuration or a hook can start a program. Nothing is
refused.

### Folders sent to the internet

Your notes are written readable. In a folder sent to the internet, they could be read there. So
`datacron import` refuses a target that looks like one, with `--dry-run` too, for `--vault` and for
`--memory-vault`. Nothing is created. **Run it again with a new folder that stays on this computer.**

It refuses:

- a OneDrive folder;
- a folder with the name of another drive: Google Drive (also `My Drive` or `Mon Drive`), Proton
  Drive, Dropbox, Nextcloud, iCloud Drive, pCloud Drive, kDrive, and on a Mac the folders under
  `Library/CloudStorage` and `Library/Mobile Documents`;
- a link that leads to one of these folders;
- on Windows, a drive letter that Datacron does not recognise as a disk, such as the letter that
  Google Drive or pCloud adds.

It knows these drives by their name. It does not see a folder that was renamed, nor, on a Mac,
Desktop and Documents when iCloud keeps them. No refusal does not prove that a folder stays on this
computer. A network share is accepted when its path holds none of these names.

If you know that the folder can receive your notes, add `--allow-online`: the import restores there
anyway, and your notes can be read there. A script that imports into such a folder needs this option
now.

## Regular backups

### 1. Choose where they go

You can do it without a terminal from the Companion: see
[Choose the folder in the Companion](#choose-the-folder-in-the-companion). The command is:

```powershell
datacron backup configure --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

The destination is always your choice. In a terminal, the command proposes the folders it found
(company OneDrive, personal OneDrive, other fixed drives). Type the number of one of them, a full
path (also one that starts with `~`, or a network path) or `onedrive`: any other word, number or
relative path is asked again. When a destination is already stored and its folder still holds its
marker file, Enter keeps it. The destination can also be given directly:

```powershell
datacron backup configure --destination E:\Backups --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

Any folder works: local, another drive, a network share such as `\\server\share\backups`, or a
synced folder. `--destination onedrive` is a shortcut that works only when a single OneDrive
account is present. A folder inside a vault is refused, and a folder on the same drive as the
vault is accepted with a warning.

In a terminal, when no choice is stored and some files would be left out, `configure` asks whether
to take them too, with their number and size; the proposed answer is yes. Without a terminal, they
are not taken, and the command says what is left out and names `--include-docs`. A yes belongs to
the vault: it is kept when you change the destination, until `--without-docs`. A no is not
remembered: `configure` asks again each time it runs in a terminal without `--include-docs` or
`--without-docs`, even with `--yes`. After that question, and before it asks you to accept the
folder, `configure` prints what one run takes (number of files and size before compression) and how
many archives are kept. It also names what it cannot take (links, folders it cannot open): each
archive is incomplete while they are there. It warns when the size is above what one archive may
hold, 64 GB, since every run would then fail. One archive also holds at most one million files;
`configure` does not warn about that limit.

Only `configure` creates the destination. It writes a small file there,
`.datacron-backup-destination`, and a run refuses a folder without it: an unmounted disk or a
reused drive letter never receives a backup by mistake. To use a folder that lost the file, run
`configure` again.

### 2. Synced folders

**If a program sends the folder to the internet, treat it as synced.** `configure` recognises:

- **OneDrive** folders, also when a link leads to them. They are always synced.
- **On a Mac**, the folders under `Library/CloudStorage` and `Library/Mobile Documents`.
- **Other drives, by the name of the folder** or of the link you type: Google Drive, Proton Drive,
  Dropbox (also `Dropbox (Team)` or `Team Dropbox`), Nextcloud, iCloud Drive, pCloud Drive, kDrive.

It does not recognise a folder that was renamed, a network share, the drive letter that a cloud
program adds, a folder named `My Drive` on its own, or, on a Mac, Desktop and Documents when iCloud
keeps them. For these, and for any other synced folder, `configure` says it treats it as an ordinary
folder: add `--synced`.

For a drive other than OneDrive:

| How you run `configure` | What happens |
|---|---|
| In a terminal | It asks the same questions as for OneDrive. |
| Without a terminal, or with `--yes` | The choice is saved as for an ordinary folder, with a warning: each archive then goes there complete and not encrypted. Run `configure` again with `--synced`. |
| With `--synced` or `--acknowledge-cleartext` | The folder is synced. |
| With `--not-synced` | For a folder that only has such a name and stays on this computer. Datacron remembers it for this folder. |

`--not-synced` never changes a OneDrive folder, nor these two folders of a Mac.

**If your backups already go to such a folder** and it was never accepted, the daily backup goes on
as before. The Companion card now says that nothing is sent from there until you accept it. Do one
of these:

- the folder is sent to the internet: on the card, click **See what would be sent**, or run
  `configure` with `--synced`;
- it stays on this computer: run `configure` with `--not-synced`, with the same `--vault` and
  `--memory-vault` options as before.

**If your backups already go to a OneDrive folder that Datacron took for an ordinary one**, because
the OneDrive of this computer is a link to a folder with another name, the next backup makes a
complete copy on this computer, sends nothing, and ends with an error: the folder is synced and the
archives are not encrypted. On the card, click **See what would be sent**, or run `configure` with
`--acknowledge-cleartext`. The complete archives already sent stay there, and can be read there,
until later backups replace them. To remove them sooner, delete them, then empty the recycle bin of
the online account.

**If you chose your backup folder through a link that has the name of another drive**, such as
`Dropbox`, before this version, Datacron cannot see it now: it kept only the folder behind the link.
If that folder is sent to the internet, run `configure` again with `--synced`.

The archives of a regular backup are not encrypted, and people who administer the account that holds the folder can read
them. `configure` says so once and asks for confirmation, or takes `--acknowledge-cleartext`. It
also shows how many possible secrets the scan finds in the Markdown notes the archive takes. Nothing
but Markdown notes is scanned, and git repositories go with their whole history. Git histories are
confirmed too: when the archive takes every file or holds a git repository and the folder was
accepted without them, `backup run` sends nothing there until `configure` has asked again. The copy
kept on this computer is still made, except with `--with-history`, which keeps none: such a
destination gets nothing until accepted.

In a synced folder, Datacron writes by default:

- in the synced folder, a **light** archive, without stored note versions (git repositories are
  still there with their history);
- on this computer only, a **complete** archive, in the `backups` folder beside `backup.json`.

Pass `--with-history` to put the complete archive in the synced folder instead: no local copy is
kept then. When there is a local copy, it is written first, so it exists even when the destination
is unavailable. Datacron writes into the
folder but cannot confirm that the upload happened: check your sync client.

Without `--destination`, `configure` keeps the stored destination as long as its folder still holds
the marker file. Running `configure` again on the same folder keeps `--synced`, `--with-history` and the interval
unless you give an option, and says what it kept (`--include-docs` too). `--not-synced`,
`--without-history` and `--without-docs` undo them.

A former memory vault counts as abandoned only on positive evidence: the settings or a client
entry of that documents vault name another memory vault, none names the former one, and all of
them can be read. Until the memory vault in use has its own backup, `datacron doctor`, the
Companion and `session_context` say that the regular backup still saves the former memory vault,
and `setup` and `migrate-memory` print the command.

`configure` replaces a former backup only after a real migration: the former one saved a single
vault, the new one a documents vault and a separate memory vault. It then takes its options unless
you give others, and its destination only while that folder is there with its marker file: otherwise
it asks for a folder in a terminal, or exits with code `2` without one. It says that the archives already written are kept and no longer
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
console window may appear while it runs: do not close it. On Linux and macOS, the command prints the
cron line or launchd entry to install and changes nothing. `--remove` deletes the Windows task.
Windows stops a run that lasts more than two hours, and no error is recorded: `backup list` then
only shows **LATE**. Do the first run of a large vault by hand.

Once the task is registered, or the line printed, `schedule` forgets the reminder chosen in the
Companion, for every vault: a backup is late again after twice the interval, so a daily run that
stops is seen. You can choose a reminder on the card again.

Only `schedule` does this. When the task already runs every day and you then choose the first folder
of another vault in the Companion, that vault gets the 30 days of a first choice, so a task that stops
is seen for it after 30 days only. Pick **2 days** on its card to see it after two.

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
when no complete backup happened within twice the interval, or within the reminder chosen in the
Companion. When a complete emergency or locked copy
counts for the reminder, it says so with the date of the copy instead of **LATE**. It also looks for
the last complete
archive: it says when that archive is missing or failed its check, and what is left, or that the
destination is not connected or is not the folder that was prepared. A newer complete copy on this
computer is named first. The date alone is only the recorded one. It reads only the table of contents
of each archive, to mark one that cannot be opened, and leaves cloud-only files alone so that
nothing is downloaded. Dates are shown in local time. `list` also says whether the daily backup is
scheduled (unknown outside Windows), and for a late backup it prints the command to run.
`verify NAME` opens one, and shows what an incomplete archive
lacks. Test a restore now and then: import an
archive into a temporary folder.

**A scheduled run that fails shows nothing on screen.** Look at `datacron backup list` (and
`datacron doctor`) from time to time.
A run that the configuration refuses before it starts is recorded too. `backup list` is itself
refused while the fault lasts, and so is `doctor` when a `DATACRON_*` value is wrong; they show the
record once the configuration loads again.

### 5. See them in the Companion

The backup card of the Companion Home page shows the state of the backup of the vault. **Back up
now** runs one. To see the archives:

1. Click **Show the backups**.
2. Read the list. Each backup is shown once, with its copies under it.
3. Click **Show all** when there are more than five.
4. Click **Refresh the list** to look at the folders again.

For each copy, the list gives its date, size and folder, then:

- whether it is complete, and whether its file is found now;
- how many of your other notes it holds: a number, none, or not known. They are the notes outside
  `_memory`, `_runbooks`, `_drafts` and `_journal`, counted in the archive itself. A number does not
  say that all your notes are there;
- how many files were left out, when the last run recorded it;
- whether it failed its last check.

#### Choose the folder in the Companion

The backup card always says where the backups go.

1. Click **Choose where to save** (or **Change the folder** when a backup is already set up).
2. Click a proposal, or type the full path of a folder and click **Check this folder**. On
   Windows, the proposals are your OneDrive accounts, your other disks and removable disks;
   elsewhere, type the path. A drive letter that is not a disk (a cloud client's drive, for
   example) is not proposed.
3. Read what would be saved.
4. For a folder that is not recognised as synced, answer whether a program sends it to the
   internet. **Yes** treats it as a synced folder. The names of the other drives are recognised too
   (see [Synced folders](#2-synced-folders)). A folder that you declared as staying on this computer
   with `--not-synced` gets the question again, with your answer.
5. For a synced folder, tick the box that accepts unencrypted archives there. It is never ticked in
   advance, and a yes given for one folder does not count for another.
6. Click **Use this folder**. Nothing is backed up yet: click **Back up now**.

Only the last folder of the path is created. When a synced folder was accepted before backups took
git histories, the card shows **See what would be sent** instead of a button to try again.
Choosing a folder deletes no archive.

**A disk plugged in only for a backup.** While the folder is not there, the card shows no alarm: it
says to connect the disk, unlock it if needed, then back up. **Back up now** does not start when
the disk or the share cannot be reached, and records no failure. After a backup on another disk,
the card says that you can eject it.

**The reminder.** The list **Remind me when the last backup is older than**, on the backup card,
takes 7, 30 or 90 days without a complete backup, or **Never remind me**. It is saved as soon as you
pick a line. With the default interval, the list also takes **2 days**, the delay of a daily run, and
shows **No delay chosen** while nothing is stored. The first folder you choose in the Companion sets 30 days, and the review says so. Then
the card says **It is time to back up.** The reminder shows when you open the Companion, in
Diagnostics and in `datacron backup list`, and an AI assistant connected to this vault may mention
it. Nothing opens by itself: no window, no message. Without a choice in this list, and before the
first successful backup, a backup is late after twice the interval of the settings, two days by
default, which suits a daily run. When every backup so far is incomplete, the delay you chose counts
from the last one that succeeded. When you set your own interval, the list shows the delay it gives.

**A complete emergency or locked copy also counts.** When the last backup is older than the delay you
chose, and such a copy is not, nothing says that it is time to back up: the card names the copy and
its date, and shows the badge **Covered by a copy** when the backup folder is there. A failed or
incomplete backup keeps its own message. A copy made while an assistant was writing still counts,
though its very last changes may be missing. Only complete copies count, only when a delay is chosen (never with
the interval alone, so that a daily run that stops is seen), and only after a first successful backup.
Copies made with an earlier version are not counted. The reminder relies on what Datacron recorded
when the copy ended: it does not check that the copy still exists. A copy does not change the dates or
the errors of the regular backup, and it does not count when a folder that the backup holds files from
has none in the copy.

**Another disk in the same place** is taken as another folder: the review says that the recorded
archives are not in it, and they stay listed for the disk that holds them. A folder that the
Companion knows as synced, such as one under `Library/CloudStorage` or one with the name of an
online drive, and that was never accepted receives nothing from **Back up now** until you accept it on the card.

#### Which copy to restore

For the command line, the list marks one copy **offered for a restore**: it is complete, its file is found, and
its last check did not fail. When it is not the newest backup, the panel gives the date of the
newest one and why it is not offered. Offered does not mean checked: check it before you rely on it.

The panel may also name another backup that holds notes the newest one, or the offered one, lacks.
It gives its date, its folder and its number of notes, and says if it is incomplete.

#### Check a copy

1. Click **Check the last copy**. When the offered copy is older than the newest backup, the button
   reads **Check the offered copy**. When no copy is offered, it may name an older one by its date:
   **Check the copy (date)**.
2. Wait. The whole archive is read, which can take a long time. You can use the other pages: the end
   is announced there. Closing the panel stops the check.
3. Read the result, under the buttons.

When the check passes, the result says which copy was read. When it fails, that copy is marked in
the list as having failed its last check. The result is one of these:

- it reads back as written, then what it does not hold, when something is missing, and how many of
  your other notes it holds;
- the check failed: do not restore that copy. **Technical details** may say more;
- nothing was checked: the file or its folder could not be read.

A copy that failed its check keeps a **Check this copy** button on its row. The button to check is
unavailable in read-only mode. The panel does not check an archive while it backs up the same vault,
nor back up while it checks one. It does not see a backup started by the command line or by the
scheduled task.

#### When no copy can be offered

The panel says so, gives the reason, and shows no command.

- File not found, or folder not reachable or refused: plug in the disk, or reconnect the share or
  the synced folder, then click **Refresh the list**.
- Not in this folder: it was written on another disk under the same path, or before the folder was
  emptied. Plug in the disk that holds the copy, if there is one.
- Failed check: do not restore that copy. You can check it again from its row.
- Incomplete: **Get my notes back from a copy** can still put back what it holds. See also
  [When an archive is incomplete](#when-an-archive-is-incomplete).

**Back up now** saves what the vault holds today. It does not bring back what the vault has lost.

#### Prepare a restore

To get your notes back, use the panel: see
[Get your notes back from a copy](#get-your-notes-back-from-a-copy). The command under the list is
for those who want to check a backup from the command line:

1. Open **On the command line** under the list, then click **Copy** under the restore command.
2. Paste the line in a terminal (on Windows: PowerShell, from the Start menu).
3. Replace each folder name in capitals with an empty folder.
4. Press Enter.

The command ends with `--dry-run`: nothing is written while it does.

## How many are kept

| Folder | Complete archives kept |
|---|---|
| destination | the last 7 days that have one, and 5 weeks (about four weeks back) |
| local copies on this computer | 3 |

Incomplete archives, and those taken while a write operation was pending, are counted apart: the 3
newest are kept and they never push a complete one out. At the destination, those newer than the
last complete one (all of them when there is none) follow the same days and weeks as complete ones.
An archive kept for an emptied folder comes on top. "Newest" follows the order in which archives
were written, so a wrong clock does not delete them. Only archives this computer wrote and recorded
are deleted, and only while the file still has the recorded name and size. The newest complete one
is never deleted. After you change the destination, the archives in the old folder stay there.

## How much room to plan for

A run first copies every file it takes into the temporary folder of the system, then builds the
archive there. Plan for the size before compression that `configure` prints, plus one archive. At
the destination, plan for the number of archives kept, plus the one being written; up to twice as
many archives when no backup is complete for weeks. Each archive is complete in itself: nothing is
shared between two of them. Files that are already compressed (images, office documents, archives,
git packs) take about their own size. With a synced folder, plan on this computer too for the copies
in the `backups` folder, which hold the previous note versions: 3 complete ones, up to 3 incomplete
ones, and the one being written.

## An external disk as destination

A disk used only for backups protects from the failure of the disk that holds the vault. Plug it in
and give a folder on it to `configure`, for example `--destination E:\DatacronBackups`,
or choose it on the backup card of the Companion.

**Formatting a disk erases everything on it.** It is not needed for a disk that already works. Only
format a new or empty disk, and check its name and size before you do.

- A run refuses the folder unless it holds the marker file `.datacron-backup-destination`. With the
  disk unplugged, or another disk under that letter, the run fails and writes nothing there.
- Windows can give the disk another letter. The run then fails: give the disk its former letter
  again, or run `configure --destination` with the new path, or choose the new path on the backup
  card of the Companion. The archives found in that folder are then recorded under the new path and
  rotated as before.
- Archives are not encrypted: encrypt the disk itself, with BitLocker or another disk encryption.
  Keep the recovery key somewhere else than on this computer.

## Settings file

`backup.json` sits beside the Companion profile: `%LOCALAPPDATA%\Datacron\` on Windows,
`~/.config/datacron/` elsewhere. `DATACRON_BACKUP_CONFIG` names another file. A scheduled task does
not inherit variables set in your terminal.

Version 2026.1222.00 cannot read a `backup.json` that holds `include_documents`, which
`--include-docs` or a yes to the question writes, or `git_acknowledged`, which the confirmation of a
synced folder writes. To go back to that version:

1. With the current version, run
   `datacron backup configure --remove --vault <folder> --memory-vault <folder>` for each configured
   vault (`--vault` alone for a single vault). This removes its entry from `backup.json`. The
   archives, local copies included, stay where they are.
2. Install the old version and run `datacron backup configure` again.

The old version does not know the archives written before: it never rotates or lists them.

## Restoring after a loss

In the panel: stop your AI clients, then follow
[Get your notes back from a copy](#get-your-notes-back-from-a-copy).

With the command line:

1. Stop your AI clients.
2. Import the newest complete archive into new empty folders.
3. Point the clients at them, as in step 5 of the move above.
