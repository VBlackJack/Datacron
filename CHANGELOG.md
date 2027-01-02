# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Releases use **Calendar Versioning**: `YYYY.MMDD.XX` - UTC year, zero-padded month and day,
and a two-digit same-day build counter starting at `00` (e.g. `2026.0714.00`). Git tags are
prefixed with `v` (e.g. `v2026.0714.00`).

## [Unreleased]

### Changed

- **The reminder to back up now counts your emergency copies and your locked copies.** When your last backup is older than the delay you chose, a complete copy made since then keeps the reminder quiet: the card names the copy and its date, and `datacron doctor` and `datacron backup list` say the same. The badge "Covered by a copy" shows when the backup folder is there. A failed or incomplete backup keeps its own message. Only complete copies count, and only when a delay is chosen. Copies made with an earlier version are not counted, and the reminder relies on the record of the copy: it does not check that the copy still exists.

### Fixed

- **`datacron status` no longer says that the index is built when pages of its file are damaged.** It said so as long as the notes could be counted. It now also checks the pages, without writing anything, and sends you to `datacron reindex`. Damage inside the full-text part of the index is still found only by `datacron doctor`.
- **`datacron index` and `datacron reindex` name the notes that they could not read.** A note that another program held was counted as unchanged by `datacron index`, and a note that is not in UTF-8 was named only in the log. Both commands now say how many there are, name the first five and still end with exit code 0.
- **What an interrupted rebuild of the index leaves is removed.** A `datacron reindex` that was stopped abruptly left a temporary file with the text of your notes beside the index, and nothing removed it. The next update or rebuild of the index, from the command line or the panel, removes the ones that are more than a day old.
- **The names of OpenSSH security-key algorithms are no longer taken for secrets.** A name such as `sk-ecdsa-sha2-nistp256@openssh.com`, in a note about SSH, was hidden from the assistants and could block a write. Only the exact names are accepted: anything longer, or from another domain, is still hidden.
- **On Linux and Mac, `datacron setup` moves a write folder named `_Memory` or `_Runbooks` to the memory folder**, as it does for `_memory` and `_runbooks`. Datacron reserves these names whatever their case, so this write folder never worked when the memory has its own folder. **Upgrade**: if an assistant has such a folder in its settings, run `datacron setup` again.
- **In the panel, "Close" on the emergency copy card works the first time**, even when the list of disks or the size of the copy arrives while the button is held.
- **The panel no longer suggests a rebuild of the index that it would refuse.** With a damaged index and a `VAULT.yaml` that is not valid, the Vaults & Index page said to rebuild the index, which is refused until that file is corrected. The Home page names the file first, as before.
- **In the panel, what is on screen says more exactly how old it is.** A refresh that fails because the panel has stopped keeps the last diagnosis, and drops it once the panel answers again. When a new folder is saved but cannot be read right away, the panel says that its state is old instead of keeping the message about the former folder.

## [2027.0102.00] - 2027-01-02

### Changed

- **The Windows program without installer is now a ZIP, `datacron-windows-x64.zip`, instead of `datacron-windows-x64.exe`.** The installer, `Datacron-Setup.exe`, keeps its name. The ZIP holds one `datacron` folder: `datacron.exe`, its `_internal-<version>` folder and the licence notices. **Upgrade**: a script that downloads the `.exe` must take the ZIP and extract the whole folder. Do not copy `datacron.exe` alone over the old file: it does not start without the folder beside it. If an assistant or the daily backup starts a copy of the old `.exe`, open PowerShell in the new folder and run `.\datacron.exe setup`. If you use the daily backup, also run `.\datacron.exe backup schedule`, with `--at` if you chose another time. Restart your assistants, and only then delete the old `.exe`.
- **The Windows installer always closes a Datacron that runs from its folder**, the panel and a running backup included, and now also with `/NOCLOSEAPPLICATIONS`. **Upgrade**: let a running backup finish before you start the installer, and reopen your assistants afterwards.

### Fixed

- **The Windows program no longer unpacks itself into the temporary folder at each start.** It was one file, which copied about 39 MB into a `_MEI...` folder of `%TEMP%` each time it started, and left it there when an assistant stopped it abruptly: thousands of folders could pile up. The program is now installed with its runtime in `_internal-<version>` beside it. An update removes the folder of the earlier version, or leaves it until the next update when a program still uses it. If the update stops with an error, or if the new program is incomplete (a file skipped in the wizard) or does not answer within two minutes, the installer puts the earlier version back. **Upgrade**: run the new installer; your assistants need no change, and a session left open during the update must be reopened. If the computer stops during the update, or if an antivirus removed a file and Datacron no longer starts, run the installer again. The folders already left in `%TEMP%` are not deleted: restart the computer, then delete the `_MEI...` folders before you open other programs.

## [2026.1229.00] - 2026-12-29

### Security

- **`datacron import` refuses a new folder that looks sent to the internet**, as the Companion already did: OneDrive and the folders with the name of another drive, such as Google Drive, Dropbox or pCloud Drive, a link that leads to one, and on Windows a drive letter that is not recognised as a disk. Nothing is restored, with `--dry-run` too. Choose a new folder on this computer. `--allow-online` restores there anyway: your notes can be read there. Datacron knows these drives by their name: no refusal does not prove that a folder stays on the computer, and a network share is still accepted. **Upgrade**: a script that runs `import` into such a folder now fails with exit code 1: give it another folder, or add `--allow-online`.
- **Text removed from a note is now erased from the search index.** The next indexing of the note erases the old passage from the index file. Its single words, and with some effort their order, can stay in the search part of the index until `datacron index` or **Update the index** in the Companion. The note history and the backups keep earlier text by design. No measurable change for the indexing of an ordinary note. On a large index (267 MB), that update takes about 3 seconds more when a note changed. **Upgrade**: text removed before this version can still be in the index file. Close your AI assistants, then click **Rebuild the whole index** on the **Vaults & Index** page of the Companion, once. Or run `datacron reindex`, with `--memory-vault` too if your memory has its own vault.
- **A OneDrive folder that a link leads to is recognised, and nothing goes there without your yes.** When the OneDrive of the computer was a link, or a short Windows name, for a folder with another name, `datacron backup configure --destination onedrive` took it for an ordinary folder: every backup, complete and not encrypted, went online without a question. The same happened with a link that has the name of another drive, such as `Dropbox`. The command now asks as it does for the folder itself. **Upgrade**: a script that runs `configure` for such a OneDrive folder now fails with exit code 1, even with `--yes`, and nothing is saved: add `--acknowledge-cleartext`. If your backups already go to such a OneDrive folder, the next one makes a complete copy on this computer, sends nothing, and ends with an error until you accept: click **See what would be sent** on the Backup card, or run `configure` with `--acknowledge-cleartext`. The complete archives already sent stay there, readable, until later backups replace them. A backup already set up through a link that has the name of another drive is not recognised, because only the folder behind the link was kept: run `configure` again with `--synced`. A backup folder that you later move into OneDrive, with a link left in its place, is recognised at the next backup.
- **`block_secret_writes` also covers `VAULT.yaml` in an organization manifest.** A key or a token put there, in a comment for example, was written. The file is compared with the current one: a secret already there does not block another change. `mode="validate"` now refuses what `mode="apply"` would refuse, for notes too. The guard still does not cover the settings that a person writes with `datacron config set`, `glossary import` or the Companion, and the guides now say so.
- **On Linux and Mac, more files are created readable by your account only**: the settings of the Companion, what it keeps about the last restore, and the default folder of the log, which names the notes that were written. The settings of an assistant, when they are private, no longer become readable by others for a moment while Datacron replaces them or keeps a copy beside them. What already exists keeps its rights: to close it, run `chmod -R go-rwx ~/.config/datacron ~/.datacron/logs`, the usual places. **Upgrade**: a program that runs under another account can no longer read these new files.

### Changed

- **`datacron backup configure` recognises other online drives than OneDrive, by the name of the folder.** In a terminal it asks the same questions as for OneDrive. Without a terminal or with `--yes`, the choice is saved as before, with a warning: add `--synced`. `--not-synced` says that a folder which only has such a name stays on this computer. `datacron export` also says when its target is such a folder and the archive holds the note history. **Upgrade**: if your backups already go to a folder with such a name that was never accepted, the scheduled backup still sends a complete copy there, not encrypted. Only the **Back up now** button of the Companion stops, and the card shows the folder as not accepted. If the folder is sent to the internet, click **See what would be sent** on the card. If it stays on this computer, run `datacron backup configure --not-synced`, with the same `--vault` and `--memory-vault` as before. A script that runs `configure` in a terminal for such a folder now stops on a question: add `--acknowledge-cleartext` or `--not-synced`.

### Fixed

- **Your notes can be put back while the disk that held them is locked or failing.** `datacron import` and the Companion stopped with an error about the old folder, whatever new folder you gave. The old folder stays protected: nothing can be restored into it. The Home page of the Companion opens too, and offers the restore. `status`, `reindex` and `doctor` work on the restored notes with `--vault`, and `--memory-vault` if the memory has its own folder, even while `DATACRON_VAULT_ROOT` still names the old folder. If only another `DATACRON_` variable names a folder of the locked disk, remove it first. The search index that `import` builds no longer includes the extra read vaults of the old notes: one that could not be read left you without an index. A healthy vault can be backed up even when an assistant or a variable still names another vault on the locked disk. `datacron doctor` completes on it too, and reports a runbook folder or an extra read vault that it cannot read. **Upgrade**: when you change the folder of the notes, the Companion, `import --client`, `datacron setup` and `datacron mcp install` leave out, without a message, an extra read vault that cannot be read: add it again once its disk is back. The others are kept.
- **A folder on a locked disk no longer stops what does not need it, and never gives more rights.** With a system policy, an allowed folder that cannot be read no longer hides the other allowed ones. A write folder that could not be read stopped every command: `status`, `reindex`, `doctor` and `import` now work, and nothing else becomes writable in its place. Without a system policy, the server still refuses to start until that folder can be read. **Upgrade**: with a system policy that limits the write folders, `datacron mcp install`, `datacron setup` and the Companion leave out of the entry of the assistant a write folder that cannot be read. If it was the only one, the assistant can no longer write, and it does not come back by itself: unlock the disk before you run them. When the runbook folder cannot be read, the server now starts without `runbook_capture`: restart the assistant once the disk is back.
- **An identical retry of `runbook_capture` or `remember` finishes the write that was interrupted.** When another program held the operation journal for a moment, the note was written but the write stayed unfinished, and the retry could answer that all was well. A change made to that file afterwards, by hand or by git, then blocked every write in the vault. While the vault is busy, the retry now answers `vault_lock_busy` or `recovery_required`, with `retryable: true`, instead of `internal_error`: repeat the call with the same `request_id`. The other write tools do the same when the journal is held. Without `retryable: true`, `recovery_required` means that the file was changed in between: repeating does not help, run `datacron ops inspect`. Datacron also tries again for a moment when the journal is held, so this happens less often.
- **A `datacron ops repair` that was stopped half way no longer disturbs the next one.** That next repair could be recorded twice, or block the vault again just after it said that it was done. It now clears what the first one left, unless that may be the only trace of a change made to the note: `datacron ops inspect` then still lists it.
- **After `datacron ops repair --action adopt-disk`, repeating the call with the same `request_id` no longer adds the same text twice**: it is refused, with the reason. **Upgrade**: this does not cover a repair made with an earlier version: read the note before you repeat such a call.
- **On Windows, `datacron import` judges a drive letter before it touches the drive.** A cloud drive that answers with an error is now refused in plain words, before the archive is read.
- **The Companion no longer answers that it is busy just after an action has ended.** It gave its answer a moment before it was free again, so an action started at once could be refused.

## [2026.1227.00] - 2026-12-27

### Added

- **Datacron says that a `read_only: true` line in `VAULT.yaml` protects nothing.** That line was accepted and never had any effect. When the file holds it and read-only mode is not really on, the panel and `datacron doctor` now say so, and `datacron config set` refuses to add it. To stop the assistants from writing, run `datacron setup --read-only`; to make everything read-only, put `force_read_only: true` in `policy.yaml`, a file of the computer and not of the vault: `datacron policy show` says where it goes. In both cases, restart the assistants. `DATACRON_READ_ONLY=true` set on your user account is not enough: an assistant may start Datacron without passing it on. **Upgrade**: a script that adds `read_only: true` with `datacron config set` now fails with exit code 6, and `datacron doctor` can turn from OK to a warning, with the same exit code.
- **`search_regex` says when its answer is incomplete.** `skipped_unreadable_notes` now also counts the notes that another program holds open, and the new `search_incomplete: true` says that a folder could not be searched to the end. The Search page of the panel shows both. When nothing is found and a note or a folder could not be read, the tool now answers with the count, or with `search_incomplete` for a folder, instead of an error. It still fails when the vault folder itself cannot be read. **Upgrade**: an answer without results does not prove that the text is absent when it holds `search_incomplete: true` or counts unreadable notes.
- **`get_write_progress` leaves an audit line**, like the other tools, with counts only.

### Changed

- **`datacron check` reports the notes it cannot read.** Unless the vault declared review periods, a note that is not in UTF-8, or whose header is damaged, was only named in a warning: it was missing from the report and did not make the check fail. A damaged file of note identities is reported once, by its name. **Upgrade**: the command can now end with exit code 1 on a vault that passed before, even without `--strict`; the message names the note to convert or to correct.
- **With a damaged `VAULT.yaml`, more commands end with exit code 2**, as `index`, `reindex`, `status` and `reorganize` already did: `graph-health`, `compact-memory`, `ops`, `audit export`, `library`, `mcp serve` and the program `datacron-mcp`. `scrub`, `scrub-init`, `migrate-memory`, `check`, `doctor` and `eval` keep 1. **Upgrade**: a script that expects exactly 1 from one of the commands that changed must accept 2.
- **`datacron graph-health` says how many notes it could not read**, in the text, in the JSON (`unreadable_note_count`) and on the Graph page of the panel. A link that names one of these notes by its file name or path is no longer reported as broken, here or by `datacron check`. The JSON of `graph-health` counts these links in `unverified_link_count`, and explains a damaged file of note identities in `identity_error`.
- **A release page on GitHub now starts with the section of this file for its version**, before the list of pull requests.
- **When the assistants may write, setup warns about more synced folders**: Nextcloud, Proton Drive, pCloud Drive, kDrive and the iCloud Drive folder of Windows. It knows them by their usual name: no warning does not prove that a folder stays on the computer.
- **More commands to copy put folder names between double quotes**, which `cmd`, PowerShell, bash and zsh all read, when the names allow it. Before, some backup and restore commands used the PowerShell form, which `cmd` does not read, nor bash or zsh for a name with an apostrophe. On a Mac, the text for the daily backup now gives the whole command to run.
- **The build scripts, with `-Clean` or `--clean`, remove only what they build** and no longer empty the whole output folder.

### Fixed

- **A secret cut by the edge of an excerpt, such as a private key, is hidden even when the same one is whole elsewhere in the excerpt.** The part that was cut could be shown to the assistant.
- **`get_health` with `detail="full"` hides secrets in the targets, keys and messages it lists**, as the other tools do. Before, the assistant could see them. The paths of notes are still shown as they are, except in `frontmatter_parse_errors`, where a secret is hidden too.
- **After the form of `contradiction_scan` is accepted, a choice that cannot be used no longer loses the scan.** When the choice could not become a proposal, or when the answer was too long, the tool failed. It now returns the scan with `elicitation_action: rejected` and the reason in `elicitation_reason`. A note that cannot be opened no longer fails the scan either. If the note changed since the scan, the tool still asks for a new one.
- **A note can be named in more than one way when asking for its history**: `./note.md` or, where the disk ignores case (Windows and most Macs), another case. A backslash works too, on Windows only for `get_write_progress`. Before, `get_note_history` and `audit_query` gave an empty answer, and `get_write_progress` could say `not_recorded` for a write that was recorded.
- **Diagnostics, read-only mode and `datacron reindex` work for a vault on a network share or behind a `\\?\` path.** `datacron doctor`, `datacron status` and the panel said that the index was damaged when it was not, a read-only server did not start, and `datacron reindex` failed.
- **On Windows with long paths off, its default, notes in deep folders can be created and changed.** A note whose full path has 222 to 259 characters could not be written. When the folder that holds `.datacron` has a path of 139 characters or more, no note already there could be changed: that folder can now have up to 173.
- **A damaged `VAULT.yaml` no longer ends a command in a technical trace**, and the faulty line is not shown. `index`, `reindex`, `scrub`, `eval`, `compact-memory` and `mcp serve` also say in plain words why the index cannot be opened. When the system refuses all access to a note, `status`, `stats`, `scan-secrets`, `check`, `index` and `reindex` name it in one line.
- **When old journal notes were archived but the file of the search index was in use, damaged or could not be written, `datacron compact-memory` and the panel keep the result**, and say that the notes were updated but not the index. The command ends with exit code 1. Before, the result was lost.
- **The readable working files of a copy are removed even when another program, such as an antivirus, holds one of them for a moment.** They are your notes without encryption, in a folder named `datacron-backup-...` in the temporary folder of your account; your backups are elsewhere, in the folder you chose. On Windows, Datacron tries again for three seconds, then names the folder in its log. The panel also clears, when it opens, the ones that an interrupted copy left more than a day before.
- **On Linux and Mac, the complete backups that Datacron keeps in its own folder when the one you chose is synced, and its own backup settings, are created readable by your account only.** The files that already exist keep their rights: to close them, run `chmod -R go-rwx ~/.config/datacron`, their usual place. The folder you chose for the backups keeps its own rights. **Upgrade**: a program that runs under another account can no longer read these new files.
- **Checking or restoring a copy never expands more than its size says.** This matters for a file that someone else gave you: one made on purpose could take a lot of memory. A compression method that Datacron never writes is now refused.
- **In the panel, the sheet of 8 words is printed only from the Home page.** Printing another page while the words were still open on the Home page printed the sheet instead. If that happened to you, do not leave that sheet lying around: its words open the locked copy.
- **In the panel, moving the memory to its own folder keeps the Strict writing mode** of the assistants, refuses at once two folders that overlap, and reminds you to restart the assistants it changed.
- **On the Diagnostics page, a diagnosis started while a copy was being checked no longer ends in an error**, and long paths no longer leave the page on a narrow window. In the whole panel, the headings to unfold are taller and easier to touch.

## [2026.1226.01] - 2026-12-26

### Fixed

- **The steps to open a locked copy without Datacron now start by putting it in the Downloads folder**, on the printed sheet, in the text beside the copy, in the guides and when the page finds a damaged copy. Followed as written in 2026.1226.00, they left the readable notes beside the copy: on the internet when it was in a synced folder such as OneDrive, on the stick when it was on one. **If you opened a copy that way**, delete `your-notes-open-next.zip` or `vos-notes-ouvrir-ensuite.zip` there, with what you took out, then from the Recycle Bin of the computer and the recycle bin of the online account too. **Upgrade**: Datacron replaces the text it left beside your copies when it makes a new copy in the same folder, unless you changed that text or it is kept online only: then delete it first, and the next copy brings the new one. A sheet already printed does not change: add by hand "open the copy in Downloads".
- **A file that only looks like a locked copy, or whose structure shows that someone changed it, is no longer said to be a damaged copy to open with 7-Zip** in the list of copies: the page says not to open it, as it did once the words were typed. Datacron cannot always tell a changed copy from a damaged one. For a locked copy that the disk cannot read, the page no longer says that 7-Zip can take out most of the notes.
- **In the panel, putting your notes back from a copy now refuses a new folder inside Google Drive, Proton Drive, Dropbox, Nextcloud, iCloud Drive, pCloud Drive or kDrive**, as it already did for OneDrive and as the guides said. Before, it could accept such a folder: the notes were written there, readable, and the program of that drive could send them to the internet. The page now says why it refuses and proposes a folder of the computer again; for a locked copy, it refuses before it reads the whole copy. A link that leads to a network share is refused too (Windows). Datacron knows these drives by the name of their folder: it does not recognise one that was renamed, nor every other drive, nor, on a Mac, Desktop and Documents when iCloud keeps them. The command `datacron import` does not change: it does not refuse these folders. **If your notes were put back into such a folder**, they are still there and can still be sent: the backup guide says step by step how to bring them back to the computer, under "Notes put back into a folder sent to the internet".
- **On a managed computer, the page that puts notes back says to ask the administrator** when no folder the organisation allows can receive them: before, it could name a folder that it then refused.

## [2026.1226.00] - 2026-12-26

### Added

- **Make a locked copy**, from the new **Locked copy** card of the Home page: one ZIP file, to put on the internet or on a USB stick, that opens only with 8 words. Datacron draws the words and gives them a 4-digit sheet number; you print the sheet or copy it by hand, then type or paste the words at each copy, and Datacron does not keep them. **If you lose them, nobody can open the copy.** A short text beside it says how to open it. Each copy is a new file, and Datacron deletes none. Making one needs free room on this computer, about twice the size of what is copied, three times when the copy stays on the same disk. It does not change the regular backups, their reminder or what goes into the emergency copy.
- **What a locked copy holds**: what the emergency copy holds. The folders that Datacron only reads are not in it, and the page names them. A file whose name the archive cannot take is named as missing, and when Datacron cannot make its archive no readable copy is written instead. The Datacron installer is not put beside it: a new computer needs the internet, or the installer or 7-Zip brought another way. The name of the file (date, time and sheet number) and its size stay visible. The lock is WinZip AES-256 and the words hold 80 random bits, below 128; the notes on the computer and the other copies stay readable.
- **Get my notes back from a copy** opens a locked copy with its 8 words. It also looks for locked copies in Downloads, on the Desktop, at the top of removable disks and, on Windows, in OneDrive folders; elsewhere, type the path. Without Datacron, a locked copy opens with 7-Zip, not by a double click in Windows: this was tried with the 7-Zip command line and the `tar` of Windows on small files; the 7-Zip window, Keka and PeaZip were not tried. Earlier versions cannot open a locked copy. `datacron import` and `datacron backup verify` say that the copy is locked and do not open it.

### Changed

- **The Emergency copy card shows how much is done** while the copy is being prepared.
- **On a Mac, a backup kept only online is no longer opened**, so it is not downloaded: `datacron backup list --json` gives `null` for its `readable`.

### Fixed

- **`THIRD-PARTY-NOTICES.txt` names six packages it left out**, with their licence texts: `cryptography`, `cffi` and `pycparser`, which came through an optional part of another package, and `packaging`, `pytest` and `setuptools`, parts of which the standalone programs take from the build environment. Datacron now also requires `cryptography` itself, 43.0.1 or later, for the locked copy. **Upgrade**: a pip environment that pins an older version must allow this one.
- **The Emergency copy card follows a change of language at once.** What it already showed, such as the list of disks or the progress of a copy, stayed in the former language until the next redraw. A disk without a name of its own keeps the words it had when the copy started.

## [2026.1225.00] - 2026-12-25

### Added

- **Get your notes back from a copy**, from the Home page of the panel, without typing a command. The panel looks for copies in the folders named `Datacron ...` at the top of your sticks and other disks, and in the backup folders this computer knows; for a copy that is somewhere else, you type its path, or the path of its folder, and press Enter: the panel looks there and checks the copy it finds, and nothing starts before you press **Put my notes back**. It chooses one for you: the newest one it can use that holds your own notes, when there is one. It puts the notes into a new folder, with a progress bar and a way to cancel, and only reads the copy. The panel changes folders only when you press **Use these notes**. After that, connect your AI assistants again on the **MCP Clients** page and set up your regular backups again. A copy made by a newer Datacron, a damaged one, a full disk or an unplugged stick is said in words, with what to do. On the stick, the text of an emergency copy gives these steps for Windows. Running the installer again does not move the panel from folders that hold notes to folders that hold none. When it finds no AI assistant, the last page of the Windows installer now says to connect one in the panel instead of running the installer again.
- **Copy everything to a USB stick or disk**, from the new Emergency copy card of the Home page. It takes your notes and what your assistants remember. It leaves out the folders that Datacron only reads, and those that assistants write in outside your notes folders: the page names them. When only one removable disk can be used, it is already chosen. The page says how much will be copied and, when it takes more than a minute, about how long, then shows the progress. The copy goes into a new folder of the disk, is read back from the disk on Windows, and comes with a short text in French and English that says how to open it without Datacron. When Datacron cannot make its usual copy, it writes a plain ZIP of every file it can read, unless a rule of your organization forbids the copy. Files whose name the usual copy cannot take go into a second ZIP beside it, when there is room and you do not leave them out; otherwise the page names them. A copy that is not complete says so first. The copy is not encrypted: whoever can open the disk can read everything. It does not touch your regular backups or their settings. To get your notes back, use **Get my notes back from a copy** in the panel. Datacron does not put back a `Datacron-files.zip`, whether it is the whole copy or the second ZIP: open it and copy the files yourself.
- **The Windows installer keeps a copy of itself** as `Datacron-Setup.exe` in the application folder, which the emergency copy also puts on the disk, when there is room, for a computer with no internet. The uninstaller removes it. A version installed before this one does not have it until you run a newer installer.
- **The Companion shows the name of each disk it proposes for a backup**, such as `BACKUP (H:)` on Windows.
- **The Companion lets you choose where the backups go**, from the backup card of the Home page. On Windows, it proposes your OneDrive accounts, other disks and removable disks. Everywhere, you can type a path. It shows what would be saved there before you confirm. For a folder that is not recognised as synced, it asks whether a program sends it to the internet. A synced folder is saved only after you tick the box that accepts unencrypted archives there. Choosing deletes no archive. When you choose the same disk under another letter, the archives found there stay with the backup under the new path.
- **The card says where the backups go**, how old the last complete copy is, and, after a backup on another disk, that you can eject it.
- **A reminder to back up, chosen on the backup card**: after 7, 30 or 90 days without a complete backup, or never. With the usual daily interval, 2 days can be chosen too. For notes that had no backup yet, the first folder chosen in the Companion sets 30 days and says so before you confirm. Until a first backup succeeds, the reminder comes after two days (twice your own interval), unless you chose never. The card says a due reminder calmly; it also shows in Diagnostics, in `datacron backup list` and to connected assistants. Nothing opens by itself. `datacron backup schedule` clears the reminder of every vault: a backup is then late after two days again, or twice your own interval. **Upgrade**: a script that reads `late` (from `backup list --json`, `get_health` or `doctor`) now follows the reminder you chose. **Upgrade**: if you go back to 2026.1224.00, its next backup forgets the reminder, and a backup is late after two days again.

### Changed

- **The Companion opens in your language the first time**, instead of always in French. It takes French or English as you ran the installer, or else French when your computer is set to French and English otherwise. `DATACRON_LANG`, when set, goes first. A language already stored does not change, and one chosen in the list always wins. **Upgrade**: a panel that an earlier installed version already opened stays in French, even if nobody chose it: choose **English** once in the **Langue** list. **Upgrade**: after a `pip` install on a computer that is not set to French, a panel that never saved a language now opens in English: choose French once in the **Language** list. **Upgrade**: when the Companion settings name no language, `datacron config set` now records yours in them instead of French.
- **The backup card no longer shows an unplugged disk as a failure**: it says to connect the disk, unlock it if needed, then back up. It also says when a backup last did not find it. Diagnostics still names a failed run. A network folder (`\\server\share`) is not looked at this way, so the card can still show a failure for it.
- **No "Try again" where it cannot succeed**: when a synced folder was accepted before backups also took git histories, the card offers instead to see what would be sent, or to change the folder.
- **The Companion does not start a backup when the disk or share of its folder is not there**: an unplugged or locked disk is said as such and no failure is recorded. When the disk is there but the folder is gone, the backup is still recorded as failed. When a synced folder also has a complete copy kept on this computer, that copy is still made.
- **On the backup card, a refused backup is explained without a command to type**: a synced folder that has not been accepted, a folder that is not there or is not the prepared one, a folder refused by your organization.
- **The Companion does not send to a folder it knows as synced and that was never accepted**, such as one under `Library/CloudStorage` configured from the command line: the card offers to see what would be sent. The command line does not change. **Upgrade**: on a Mac, **Back up now** sends nothing to such a folder until you accept it on the card.
- **The advice for a late backup no longer proposes a daily run to somebody who chose a delay**, by the reminder or by `--interval-hours`. With the default interval, it also names the reminder.
- **With your own `--interval-hours`**, and while no backup was complete, lateness now counts from the last successful backup instead of the day you chose the folder. **Upgrade**: a script that reads `late` can see it turn true later than before.
- **When you choose a folder again**, the card and Diagnostics say that no backup was made since, not that nothing was saved.

### Fixed

- **An archive that holds very long names can be listed by Windows again**: a double click on the ZIP could say that the folder is not valid when a name in it, folders included, was longer than 259 bytes. Such a file now gets a shorter name in the ZIP. A text at its root (`NOMS-RACCOURCIS_SHORTENED-NAMES.txt`) gives the real names in French and English, and `import` puts them back. Archives already written do not change: restore them with Datacron, or open them with 7-Zip or WinRAR. **Upgrade**: Datacron 2026.1224.00 and earlier cannot read an archive with a shortened name, and their check records it as failed although it is sound. Update first, then import it or check it again. They still read an archive without one. A file or folder name over 255 bytes in UTF-8, which other systems cannot hold, is still left out of the archive: the message now says so and asks to shorten it, instead of saying that the name cannot be restored on Windows.
- **A backup and a restore now take files whose full path is longer than about 260 characters.** Before, with the default setting of Windows, `import` stopped on the first one and a backup left them out. Some programs, Datacron's search included, still cannot open such files until long paths are allowed. After a restore on such a Windows, `import` and the panel say how many files other programs cannot open, and `import --dry-run` how many would be. When the path of the restored folder leaves no room for the search index, `import` says that this is why it was not built. **Upgrade**: on Windows, `import` now refuses (exit code `1`) a target folder when its name, or the name of a folder above it, ends with a space or a dot: other programs would open the folder beside it. A script must give another name.
- **`export` and `backup configure` refuse a folder inside a vault also when its path is typed with the `\\?\` prefix** of Windows: that form got past the check. **Upgrade**: a script that gives such a path is now refused (exit code `1`).
- **A check no longer records an archive written by a newer Datacron as failed**, with `backup verify` or in the Companion: the archive is not damaged.
- **The Companion no longer says that all is well after it has met a damaged search index**: the Home and Vaults & Index pages name the damage at once. It stays named until the index is rebuilt, a full check finds nothing in an index that has changed, or you close the panel. Damage found only by a check also goes when a new diagnosis finds nothing.
- **`datacron doctor` and Diagnostics no longer call a sound search index damaged with SQLite 3.44.0 to 3.45.0**, the database inside Datacron, which cannot check the search words of an index opened for reading only.
- **A backup is no longer called incomplete because of a note that no longer exists**: a renamed or deleted note whose old name Windows cannot hold was still reported as missing (exit code `3`).
- **The archives of another backup disk that had the same letter stay in the list**: the next backup no longer forgets them. **Upgrade**: if you go back to 2026.1224.00, it forgets which disk holds each archive.
- **`datacron backup configure` follows a disk that came back under another letter**: the archives found there are recorded under the new path and rotated again, as when the folder is chosen in the Companion.

## [2026.1224.00] - 2026-12-24

### Added

- **Step-by-step progress**: `backup run`, `export`, `import` and `backup verify` show what they are doing in a terminal, never with `--json` or when the error output is redirected. The Windows installer also shows what it is doing while it connects your AI assistants and reads your notes.
- **The daily backup task is shown**: on Windows, `backup list` and `backup configure` say whether it is scheduled, and `backup configure --remove` says when it is still there after the last backup is removed. Linux and macOS answer "unknown".
- **More to check before the Windows installer acts**: a last page lists your folders, whether AI assistants can write, the type of use and a reset. When all your AI assistants use another notes or memory folder than the one the installer remembers, an update names both folders and asks which one to keep, instead of moving the assistants back. Silent installations do not ask.
- **`datacron restore`, `datacron search` and `datacron backup status` now answer**: `restore` names the `import` command to use and restores nothing, `search` says where searching happens (both exit with code `2`), and `backup status` does what `backup list` does.
- **The Companion shows the line to paste by hand** for Claude Desktop and Cursor, with a Copy button, and Diagnostics marks this step "To do by hand".
- **The Companion lists the archives of your backup**: "Show the backups", on the backup card of the Home page, shows one entry per backup, its copies under it, with date, size and folder, whether each is complete and found now, and how many of your other notes it holds (a number, none or not known, counted in the archive). Notes outside `_memory`, `_runbooks`, `_drafts` and `_journal` count. Nothing is counted until you open the list or check a copy. The Home page itself only looks in the folders of the newest backup and of the newest complete one; the other folders are looked at when you open or refresh the list.
- **The Companion offers one copy for a restore**, only one that is complete, found in its folder and whose last check did not fail, with a command that previews the restore, ready to copy. When it is not the newest backup, the panel gives its date and why the newer one is not offered; when no copy fits, it says so and gives no command.
- **When the newest backup, or the one offered for a restore, holds only notes from the folders your assistants write in, the Companion names another backup that holds notes it lacks**: the most recent one, or an older one made with all your notes when that one holds more. It gives its date, folder and number of notes, and says if it is incomplete. The sentence is beside the restore command and, once the list has been opened, on the backup card.
- **The Companion checks a copy** by reading the whole archive: when the check passes, the result says which copy was read, what it does not hold and how many of your other notes it holds. A copy whose check failed can be checked again from its row. The rest of the panel stays usable and the end is announced on any page. The panel does not check an archive while it backs up the same vault, nor back up while it checks one. Not available in read-only mode.
- **The Memory Inbox marks several changes at once** (a button such as "Mark these 50 as reviewed", 200 at most, after a question that says what stays to be reviewed), and the Home page counts the changes to review, with a "Review" button. It also keeps a reminder to restart an assistant you have just configured until you dismiss it or close the window.

### Changed

- **`export` asks in a terminal** whether to take the files outside the memory and write folders (Enter means yes); `--include-docs` and the new `--without-docs` answer in advance. **Upgrade**: a script that runs `export` in a terminal must pass one of them.
- **`setup` asks before it creates a notes, memory, runbooks or write folder**, and, when all the assistants it configures use another folder today, before it moves them; the proposed answer is no. The default subfolders are still created without a question. With `--yes` it creates and moves without asking, and names both folders when all the assistants move. **Upgrade**: a script must pass `--yes`.
- **`unregister` lists what it will remove and Enter now means no**; it asks nothing when there is nothing to remove. **Upgrade**: a script must pass `--yes`.
- **A missing folder is refused**: `status` exits with code `2` instead of advising to create a vault there, and so does `companion` for a `--vault` or `--memory-vault` folder that does not exist. **Upgrade**: a script that relied on success must check the folder.
- **Some output of the command line changed**: `[ok ]` and `[err]` are now `[done]` and `[FAILED]`, the `status` labels `memory_root` and `extra_vaults` are now `memory` and `mounted` (translated with `DATACRON_LANG=fr`, where `vault_id` and `regex` are also now `id vault` and `recherche`), and `backup list` shows local dates and times instead of ages. **Upgrade**: a script that reads this text must be updated; the `--json` output of `backup list` keeps its names.
- **`backup verify` and `import --dry-run` start with one verdict**: nothing missing, intact but not holding everything, or INCOMPLETE. Their text no longer calls an archive valid when something is missing from it. **Upgrade**: a script that looks for the old sentence must be updated. The `--json` output does not change: `valid` stays true for an incomplete archive, so read `incomplete` or exit code `3`.
- **The write box of the Companion shows what the chosen assistants can do today in this vault** (always unticked in read-only mode). Left alone, with the whole-computer choice, each assistant already connected to this vault keeps its access. One that comes from another folder, or that you configure in read-only mode, can no longer write until you tick the box and configure again. Before you confirm, you are told who gains, keeps or loses writing, and that the Inbox cannot restore a previous state once writing is off. **Ticking that box also removes the read-only mode stored in an assistant's settings**, and the question names the assistants concerned. The Companion also warns when a permission set for the whole computer (`DATACRON_WRITE_PATHS`) still lets assistants write. It no longer asks when nothing could be written, and says why.
- **The Companion connects assistants for the whole computer by default** ("User-wide" is now "Whole computer (recommended)") and no longer adds settings files to the notes folder. Under "Advanced options", "Project-local" is now "Only in this vault folder" and "Both (user and project)" is "Whole computer and this vault folder". Settings already in that folder that name another folder are left alone and named.
- **The MCP Clients page shows one line per assistant**: connected to this vault or not, and whether it can write. The "Enable confined write tools" box and the "Configure Selected Client" button are now "Let these assistants write notes (only in _memory, _drafts and _journal)" and "Configure", also in the message an assistant gets when writing is off.
- **Changing the memory or documentation folder in the Companion asks first when the vault settings differ**, for example the folders left out of the search. The migration to a separate memory checks both folders before it asks anything. Moving the AI memory to its own folder is now in a closed block of the Vaults & Index page, "Remove the originals" shows only when the memory has its own vault, and a long refusal is written in full on that page.
- **The Companion Home page answers whether Datacron is ready**: one sentence, one highlighted button for the next step, and "Done" beside the steps already taken, in a guide that folds when everything needed is done. It counts the assistants configured instead of the index generation, and its buttons read "Choose the folders" and "Update the index".
- **The badge and the backup card of the Home page say more**: the badge also reports no note indexed, no assistant set up for this vault, an assistant entry that names no folder and an invalid `VAULT.yaml`. The backup card shows its state with a word and a colour, the folder of the last complete copy when it is known (and its date after a failed backup too), what is not saved, a "Try again" button, and a command you can copy, with where to paste it. The Home page also says when the settings of an assistant cannot be read. The backup card mentions the archives of an earlier backup setup of the same vault, and locks "Back up now" while a vault folder is missing.
- **The Memory Inbox reads in words**: each change says what was done (Creation, Addition, Edit, Restore, Archive mark...), when in local time, by whom and in which note. Opening one shows the text removed and added, the section and the properties that changed; the tool name, UTC date and full diff are under "Technical details". A new note shows the path of its file with a copy button, because Datacron does not delete notes.
- **"Revert this change" is now "Restore the earlier text"**, and the question before it says what else is replaced: newer changes to the note, and edits made outside Datacron. The change is then marked as reviewed and the inbox names the note; when the change leaves the list, the inbox moves to the next one and offers "See this restore". **The Memory Inbox shows what is still to review**: your own restores made in the Companion, and the changes they took back, are no longer to review (untick "Show only changes not yet reviewed" to see your restores). A restore made by an assistant never hides a change. A change that a later restore took back is marked "Undone" and no longer offered for restore.
- **The Memory Inbox filters are folded under "Filters"**: "Tool" and "Actor" are now "Action" and "Author"; they accept a part of a name or the word shown, ignore capitals and accents, and apply when you press Enter or leave the field. The note filter also searches titles. The number of active filters and "Clear the filters" stay at hand, a list emptied by filters says so, and changes to review stand out by their colour.
- **The Memory Inbox and the History page ask for the current list each time you open them**; the History page used to stay empty until you asked it to reload. The inbox keeps your selection when nothing changed; the History page says who made each change and how many operations exist, and "See all changes" opens the inbox without the review filter.
- **The Companion search shows one row per note**, with its title, path and number of passages, instead of one row per passage with internal ids and scores. The preview shows the words found in bold, unless bold text of the note itself gets in the way, and headings without their `#` marks; the file path can be copied. **A search that finds nothing helps**: it says when no indexed note is under the folder you typed and offers the real spelling when only capitals or accents differ, offers "Search inside words" or "Update the index", and asks for a word when the box is empty.
- **The link check of the Companion uses plainer words** ("Check the links", "Notes with no link", "Most linked notes"), says that a note with no link is not an error, explains how to repair a broken link, and hides links between vaults when there is only one.
- **"Smart Memory Compaction" in the Companion is now "Archive old journal notes"**: the notes stay where they are with their text, a monthly summary is written and archived notes come later in word searches. The reason why its button is locked is written under it, when there is nothing to archive it says that only `_memory/journal` is looked at, and the usual reasons for leaving a note aside are in French when Datacron runs in French (two technical ones stay in English on the command line; `--json` stays in English). The `compact-memory` command keeps its name.
- **Archiving old journal notes counts only what is or will be archived**: what is left aside is listed apart with its reason, and a preview also names a month whose digest cannot be written. A monthly digest keeps the first heading of each note, unless it is only the date, and says when a newer text of a note replaces an older one. Values added to a list written one per line keep the comments between its lines when notes are archived. **Upgrade**: with `--json`, `candidate_journals` and `digests_planned` no longer count what is in `skipped_notes`, except a digest found damaged or unreadable after its notes were marked, which is in both.
- **An empty or comment-only `VAULT.yaml` is now reported as invalid** by the Companion and by `datacron config get`, as the server already refused to start on it; the Companion settings, `config set` and `glossary import` no longer write into it. Reset it from the Settings page, or pass `--reset-invalid` to `config set`. **Upgrade**: a script that ran `config set` on an empty file must add `--reset-invalid`; `glossary import` on such a file now exits with code `1` until it is reset, and `config get --json` answers `valid: false` for it.
- **When the Companion cannot show a page, it says why**: with no notes folder chosen, one sentence and a button to choose the folders; with an invalid `VAULT.yaml`, the way to Settings; when a list, a search or a diagnosis fails to load, a "Try again" button, without the earlier result left on screen. Pages stopped by an invalid `VAULT.yaml` load again once it is repaired, when you press Refresh or open them.
- **A stopped panel says how to open it again**, a window left from an earlier Companion says so instead of "Invalid session token.", a running action is named in the status bar while the menu looks locked, and a message no longer follows you to another page. An old error leaves that bar when a new action starts, and changing the language keeps the last message. When the state cannot be read again, the Home page and the backup card are marked "Old state"; a language that cannot be saved holds for that window. Read-only mode says beside the locked buttons where it was set and how to leave it.
- **Diagnostics lists the errors first**: one verdict, then what is to do (such as a backup not configured or not run yet, shown as "TO DO"), with the passed checks in a closed list. It names the page and button to use (in read-only mode, the command when the button is locked, and for a damaged index to turn that mode off first), names the folders where the panel can change notes instead of counting them, says when `DATACRON_WRITE_PATHS`, set for the whole computer, may still let assistants write, and shows the installed version with a link to the latest one. A vault without `VAULT.yaml` is no longer something to check.
- **The Settings page of the Companion uses plain names** and keeps the words with the same meaning (JSON) and the file fingerprint in a closed "Advanced" block. It explains the list of folders to leave out (folder names only, wherever they are; a single note cannot be left out there), refuses a path in it and names the line, says after saving when a new name matches no folder, and names the word whose list is not a list. The command timeout, which had no effect, is gone; a stored value is kept. It shows the state of `VAULT.yaml` only when something blocks saving, and locks the vault fields until a vault is chosen. When `VAULT.yaml` holds a path in `excluded_folders` or `excluded_files`, the refusal now says whether a folder name or a file name is expected.
- **The Companion looks more like one application**: its icon beside its name, languages under their full names, each page titled as in the menu and the window named after it. The button that updates the index is called "Update the index" everywhere, in English and French, and failure messages say what to do next, or name the log folder. In a window wide and tall enough, an open change or search preview stays in view while you scroll the list.
- **Saving another notes folder or other excluded folders in the Companion updates the index** (not in read-only mode, nor when a system policy limits the write folders), and the result no longer calls unchanged notes "skipped" or removed index entries "deleted notes". Until changed folders are saved, the two index buttons wait and the page says "Not saved yet". The result of an index update appears under the two index buttons of the Vaults & Index page.
- **The Windows installer asks one thing at a time, in plainer words**: the memory and runbooks folders have their own pages (on an update, the memory box is ticked when your assistants already use one), the permission page shows only what applies to you, the reset choice says that synonyms and folder rules are erased, and "Deployment profile" is now "Type of use". Its pages show the Datacron icon.
- **With the installed Windows version, `setup` and the Companion keep the folders the installer remembers in step** with your assistants when all of them use the same folders; otherwise, check the folder on the first page of the installer at the next update. Start menu shortcuts change only when you run the installer again. **Upgrade**: a script that passes `/VAULT=` to the installer must also pass `/MEMORYVAULT=` and `/RUNBOOKVAULT=` when it uses them.
- **The Datacron Setup shortcut connects every detected assistant for your user account** and adds the memory instructions, instead of offering to write assistant files into your notes folder. After a French installation the Setup and Status shortcuts speak French.
- **`doctor` shows `[TO DO]` instead of `[OK]` for a backup that is not configured**, and for a backup that is up to date or late it says that the date is the recorded one and that it does not look for the archive. **Upgrade**: a script that reads this text must be updated; the `status` values of `--json` for a backup, and the exit code, do not change.
- **The command line is easier to read**: the help groups commands and no longer cuts option names in a narrow window, and French says "vous" everywhere and accepts `oui` or `non`. **Interactive `setup` started from your user folder proposes a `Datacron` folder in your Documents**, and asks the question again when you type your user folder itself or a file, instead of stopping. `mcp install` with an unknown `--client` says so even when no vault is found.
- **Commands ready to paste**: `status`, `doctor` and the end of `setup` print them with your folders, a command run without a vault names the vaults your assistants and the Companion know, and a first `setup` that finds no note says so.
- **The guides follow what the screens show** (installation, checking the download, backup, moving to another computer), in English and French.

### Fixed

- **The Windows installer no longer refuses Next on its first page** with the default choices, when the memory and runbooks folders are not used.
- **A damaged search index can now be rebuilt, and is named instead of ending in a traceback**: `datacron reindex` and the "Rebuild the whole index" button of the Companion no longer fail because the old index cannot be read, and your notes are not changed. The Companion opens on a damaged index and, outside read-only mode, names that button on the Home and Vaults & Index pages, also from the search and "Update the index"; `datacron index` and `setup` give the `datacron reindex` command, and `status` no longer blames another program for an empty index file. Damage inside the full-text data alone is not seen by those two pages, "Update the index", `datacron index` or `setup`: Diagnostics and `datacron doctor` name it, and so does a Companion search that meets it.
- **`VAULT.yaml` is copied before its comments are lost**: when the file holds comments, saving in the Companion, `config set`, `glossary import` and `setup` with a team template keep the previous file beside it as `VAULT.yaml.datacron-backup` and name it (later copies get a date; the first one and the five newest are kept). A reset in Settings, `config set --reset-invalid`, `setup --reset`, `setup --force` and `init --force` keep a copy of the file they replace. If the file cannot be copied, `init --force`, `setup --force` and `setup --reset` leave it as it is. When `setup` fails after `--reset`, `--force` or a team template (`--from-template`) replaced the file, it still names the copy. A change that alters nothing no longer rewrites the file, and Settings says that nothing was written. **Upgrade**: with `--json`, `config set` and `glossary import` gain the key `previous_copy` when a copy was made.
- **`datacron doctor` and Diagnostics detect an index damaged only in part**, the full-text data included, and report an index used by another program as busy instead of advising a rebuild. **Upgrade**: for such damage `doctor` now exits with code `1` and its `search_index` check is `error` with `--json`; a busy index is `warn` and no longer makes it exit with `1` by itself.
- **Diagnostics in the Companion no longer shows an old result after a repair**: once you have rebuilt the index or changed something else it checks from the Companion, opening the page runs the checks again.
- **The Companion no longer creates an empty vault in place of a missing one**: it asks before it creates a folder, and a saved folder that has disappeared (unplugged disk, renamed folder) is shown as missing, with a "Check again" button, instead of being recreated or shown as empty. The Windows installer still creates the folders shown on its pages when they do not exist.
- **A failed update to another notes folder no longer removes your assistants' entries first**: the installer runs setup before it cleans up the previous folder. If setup stops halfway, some assistants may already have moved.
- **The installer refuses some folder choices on their page instead of failing after copying the files**: your whole user folder, a memory folder that overlaps the notes folder, and a runbooks folder Datacron cannot serve.
- **A ticked write box now applies when you change the notes folder** in the installer, and writing allowed before any assistant was installed is applied at the next run. Silent installations still need `/ENABLEWRITE`.
- **When you tick the write box after an installation as Enterprise Read-Only, the installer asks before it lifts the read-only mode** (the default is No). After a change of notes folder, the permission remembered for assistants installed later is removed when the installer had created it: tick its box again for the new folder.
- **The last page of the installer says when setup did not finish**, instead of only saying that the installation has finished. It also says when no AI assistant was found or only the memory instructions could not be written, and after a success it tells you to close your AI assistant completely and open it again. A message says when some memory notes are no longer seen by your assistants (nothing is deleted).
- **The installer treats the same folder written another way** (short name, junction, mapped drive) as the same folder in its pages; a silent installation still compares the text of `/VAULT=` before it reuses the remembered memory and runbooks folders. Unticking the runbooks box returns to the default `_runbooks` folder.
- **The French installer messages have their accents, and the French Companion says in French why it refuses an empty or oversized `VAULT.yaml`.**
- **The installer and uninstaller report a removal problem truthfully**: an error no longer reads as "entries not removed". The uninstaller says that your notes and backups stay and that a scheduled backup stops, and warns when Datacron is still running (not in silent mode).
- **`backup list` checks that the last complete archive is still there**, says when it is missing, damaged or in another folder, when the destination is not connected, and where to look on a new computer. The backup card of the Companion no longer says "Up to date" when that archive is missing, cannot be reached or failed its check: the badge says which.
- **`backup configure` keeps the stored destination** when you change another option, asks again for an answer that is neither a number nor a full path instead of creating a folder with that name, and no longer advises `backup schedule` when the daily task exists. The help of `backup schedule --remove` no longer describes another command. Its confirmation for a synced folder says how to list possible secrets.
- **`export` says what is not in the archive** before it announces the file, and refuses an unusable output path before asking anything. Backup, export and import errors say what to do next.
- **Stopping a question (Ctrl+C or closed input) says that nothing was changed**, and on Windows `export` and `backup` no longer take `< NUL` for a person at a terminal.
- **Redirected output no longer fails on a folder name outside the Windows code page** in `setup`, `status`, `doctor` and `unregister`: such characters are written as `\uXXXX`. **A command whose output goes to a program that stops early** (`datacron status | head -3`) finishes its work and ends with exit code `1`, or with its own code when it already reports a problem, without an error trace on Windows. A question that can no longer be seen is never answered for you.
- **`status` says when the memory vault cannot be found** or is kept elsewhere by your assistants, or when their settings cannot be read, and then gives no `init` command.
- **Vault paths in the Companion are checked before anything is saved**: surrounding quotes are removed; a file, a relative or unreachable path and your whole personal folder are refused, and emptying the documentation field no longer disconnects the vault.
- **Settings no longer says "Settings saved." for what it did not save**: when `VAULT.yaml` cannot be used, its fields are locked until you tick the reset box, and what you typed stays on the page. When the page cannot be read again after a save, it still says that your changes were saved.
- **Errors in the Companion point to the field to correct**, explain a settings conflict in your language, say what was kept when a folder could not be prepared, and no longer show messages of an earlier result in the previous language.
- **The Companion names the assistant concerned** when it still uses the previous folder after a change of vault, does not say which folder it uses or has a settings file that cannot be read, with the path of that file and what to do. It also counts assistants rather than settings entries, and reports an error when nothing was configured.
- **`datacron index` and `datacron reindex` no longer end in a traceback** for two notes that hold the same id, a damaged file of note identities or a busy index: one sentence says which, and `reindex` does the same when an open assistant prevents the replacement.
- **Archiving no longer stops on a journal note or a monthly digest edited by hand, or that cannot be read**: what cannot be processed is listed with its reason and the other months go on. A note is marked as archived only when its digest really holds its text, and marking it no longer adds a final line break. **Upgrade**: `compact-memory --apply` now exits `3` (done in part) when an old journal note or a monthly digest cannot be read; an unreadable note used to be ignored with exit code `0`.
- **A `backup run` that the configuration refuses before it starts is now recorded** as a failed backup, and a wrong `DATACRON_*` value is named; `backup list`, `doctor` and the Companion show it once the configuration loads again, and a later `backup run --if-due` that finds nothing due clears it.
- **A `~` home folder that cannot be found is explained instead of ending in a traceback**: `doctor`, `status`, the `backup` commands and most other commands name the setting that starts with it, such as `DATACRON_LOG_DIR`, `DATACRON_WRITE_PATHS` or `DATACRON_POLICY_FILE`, and it is named too in the policy file, in `DATACRON_BACKUP_CONFIG` and in the folder settings of a `backup run`.
- **`setup` says that `migrate-memory` copies the notes and keeps the originals**, instead of saying that it moves them.
- **A note corrected by hand after a change can still be read in the Memory Inbox**: a creation is still shown as such, with the path of its file, and an edit shows the text the note had before it.
- **One long note no longer hides the others in a pattern search of the Companion**: at most 10 matching lines are kept for each note.

## [2026.1222.01] - 2026-12-22

### Added

- **Application icon**: `datacron.exe`, its Windows shortcuts, the uninstall entry, the installer and the Companion browser tab now show the Datacron icon.
- **Documents in regular backups**: `datacron backup configure --include-docs` takes every file of the vaults, and `--without-docs` undoes it. In a terminal, `configure` asks when files would be left out. The choice follows the vault. **Upgrade**: version 2026.1222.00 cannot read the new settings. To go back to it, first run `datacron backup configure --remove --vault <folder> --memory-vault <folder>` with the current version for each configured vault (`--vault` alone for a single vault), then `backup configure` with the old one. The archives stay, but the old version neither lists nor rotates them. A script that runs `configure` in a terminal must now pass `--include-docs` or `--without-docs`, even with `--yes`.
- **Git repositories are backed up with their history**, wherever they are inside what an archive takes, light archives and `export --no-history` included. The import recreates the empty folders git needs, says how many repositories the archive holds, and warns to open them only if its author is trusted. When a repository keeps history outside the archive, the output of the run names the file that points to it; the archive still counts as complete.
- **Sizes before confirming**: `backup configure` prints the number of files and the size of one run and how many archives are kept, names what it cannot take, and warns when the size is above what one archive may hold. The secret count of a synced destination covers the Markdown notes the archive takes.

### Changed

- **When the runbook vault is the documents vault itself, regular backups and exports take every file of both vaults**, `.git`, `.obsidian` and `node_modules` included. **Upgrade**: archives can become much larger and hold git histories from the first run, without a question when the destination is not a synced folder. Run `datacron backup configure` again to see the size of one run first.
- **Synced folders are confirmed again** before they receive git histories. **Upgrade**: every synced destination whose archives hold a git repository, or every file, gets nothing until `datacron backup configure` has asked again; the copy kept on this computer is still made, except with `--with-history`, which keeps none. Until then each run fails with exit code `1`, and a scheduled run shows nothing on screen. Run `datacron backup configure` with the same `--destination`, `--vault` and `--memory-vault`.
- **The count of files left out** covers every file of both vaults, not only Markdown notes. The number can be much larger than before although nothing more is left out.
- A repository that keeps changing while it is copied makes the archive incomplete.
- **Incomplete archives keep days and weeks** at the destination while they are newer than the last complete one, instead of only the 3 newest.
- **The archive that last held the files of an emptied or missing folder is kept** beyond the usual days and weeks, until the folder holds files again or leaves your configuration. A folder first seen in an incomplete backup is now expected too.

### Fixed

- **Regular backup and export no longer fail because the runbook vault is large** ("The vault kept writers waiting beyond ... s"): while writers wait, only `_memory`, `_runbooks` and `.datacron` are listed, plus the files named by the journal or by a pending operation. It can still happen when those three folders are very large.
- **`export --include-docs` no longer loses a problem found in the documents**: an unreadable folder or a link now makes the archive incomplete (exit code `3`), and a folder renamed during the copy is no longer left out. **Upgrade**: an archive made with `export --include-docs` by 2026.1222.00 can lack files and still be called complete. Make it again.

## [2026.1222.00] - 2026-12-22

### Added

- **`datacron export` and `datacron import`**: one verified ZIP archive with a `manifest.json` (size and SHA-256 of every file) to move a vault to another computer. It holds `_memory`, `_runbooks`, `.datacron` without index, locks, logs or scrubber state, and the write and runbook folders of the documents vault; other documents are not included and are counted in the output. It is taken while clients keep writing, and reopened and checked before it is published. When an expected file or folder is missing (an unreadable file, a link, a folder that is gone) the archive is marked incomplete and the command exits with code `3`; a missing vault folder fails, and a write folder outside the vaults is only named. The archive is not encrypted and holds previous note versions unless `--no-history` is given. `--include-docs` also takes the whole documents vault. Import accepts empty or missing folders only, refuses unsafe names, altered or truncated archives and newer formats, rebuilds the index and configures no client unless `--client` is given. When the new disk treats two names as one, both files are restored: the second gets a suffix and is listed with its original name.
- **`datacron backup configure`, `run`, `list`, `verify` and `schedule`**: regular backups to any folder you choose. In a OneDrive folder, or any other synced folder declared with `--synced`, the destination receives the archive without previous note versions and the complete one stays on the computer, after one acknowledgement that archives are not encrypted. Retention keeps 7 daily and 5 weekly complete archives in the destination, about four weeks, the last 3 of the copies kept on the computer and the last 3 incomplete ones, follows the order of writing rather than the clock and deletes only files it wrote. What an interrupted run left behind is removed after a day, and an unreadable settings file is set aside by `configure`. `_memory` or `_runbooks` found empty after it held files makes the archive incomplete; any other emptied folder is named until it holds files again. `list` shows the last complete backup, the last error and whether backups are late. `schedule` registers a per-user Windows task, and prints the cron or launchd entry elsewhere. See [Backup, export and import](docs/en/backup-and-transfer.md).
- **The backup is visible without asking**: `datacron doctor` has a `backup` row, `get_health` a `backup` block and `session_context` one `warnings` line when a configured backup failed or is late; none changes the `get_health` status or the exit code of `doctor`, whose overall line can become a warning. The Companion Home page shows the state in words with a "Back up now" button, the search results say how many locked notes were left out, a compaction that skipped something reports "done in part", and the Windows uninstaller removes the scheduled backup task while keeping archives and settings.
- **The backup follows the memory vault**: when the settings or a client of a documents vault name another memory vault and none names the former one, `doctor`, the Companion, `session_context` and `get_health` say the regular backup still saves the former one, `setup` and `migrate-memory` print the command, `backup run` exits `3` (after a migration from a single vault it fails with `1` and writes nothing until `backup configure` is run again), `backup configure` replaces the former backup after a migration from a single vault (and otherwise keeps both, saying how to remove one) and `backup configure --remove` removes exactly the backup its options name, archives kept.
- **`datacron companion --preset-vault`**: fills a Companion profile that names no vault yet and leaves a stored one alone; with `--switch-to-preset`, what the installer's last page passes, another stored vault is replaced. The Windows installer's Companion shortcut uses it, and the installer's last page offers to open the Companion (unchecked).

### Changed

- **Documentation**: exit code `1` of `reorganize` is described as "at least one deviation"; the MCP dependency range, the distribution channels, the CI matrix and the Companion preference example are corrected.
- **Index repair no longer resolves every note**: the walk that precedes a search proves each folder once and asks the filesystem for the real path of a note only when the note is a link, a reparse point or reached through one. On a synthetic vault of 1,500 notes the walk and its admission went from about 2.1 s to 1.2 s. Confinement answers are unchanged, and reading a note still checks its full path.
- **Result ceilings are announced**: `get_backlinks` takes an `offset` and returns `next_offset`, `search_text` and `search_regex` report `limit_reached`, and `list_notes` pages may hold up to 100 notes unless `DATACRON_MAX_RESULT_COUNT` is set below its default.
- **Accepted values are in the schemas**: `remember` publishes its kinds, `runbook_capture` publishes its kinds and the fields each one takes.
- **Much faster organization manifests**: bounded reads are sized from the file instead of allocating their whole limit for every note (64 MiB per note during the identity inventory), and the projected identity check no longer compares every note with every sidecar entry.

### Fixed

- **`migrate-memory` no longer deletes notes edited while it runs**: the source is compared with the memory vault after being moved aside, and put back when a `_memory/` or `_runbooks/` file changed or appeared. `--cleanup-source` that leaves the source behind now exits with code 1.
- **A migration can be rerun after a source note was renamed or deleted**: unchanged copies of notes gone from the source are moved to the memory vault's `.datacron/backups/` instead of making the index rebuild fail.
- **Migration and cleanup never delete a note they have not proven copied**: they are refused while an earlier cleanup folder still holds notes, after an interrupted copy only real destination files count, a folder that cannot be listed stops the run, the copy manifest only records bytes the destination held, and `--cleanup-only` refuses a memory vault that lost all its notes and names the ones it no longer has.
- **`setup` no longer writes a layout the server refuses**: nested roots are rejected before any folder is created, and a client whose extra read vault overlaps them is left unwritten and reported as failed.
- **`setup` no longer hides or splits memory silently**: a change between Single-Vault and Dual-Vault warns about notes that stop being visible; a client added to a Dual-Vault install takes the memory vault the other clients use; clients on different memory vaults, or on different layouts, each keep their own, and in that case entries bound to another vault are left untouched.
- **The Claude Code and Cursor snippets keep the settings of the entry they replace** (write folders, tool profile, read-only mode).
- **`doctor` keeps reading the other clients when one configuration file is unreadable**, and names that file in a `client_configs` warning row.
- **The first `.datacron-backup` of a client file is never overwritten**: later versions get a dated copy, five are kept, and a read-only client file no longer blocks later runs through its backup.
- `protocol install`, `mcp install` and `unregister` print their refusals in the CLI language, and a lone surrogate escape in a client JSON file no longer stops the write.
- **The Start menu shortcut no longer undoes Dual-Vault at every launch**: it passed `--vault`, which clears the stored memory vault. Run the installer again to rewrite an existing shortcut. A memory vault already cleared by the old shortcut is not restored: choose it again in Vaults & Index.
- **Companion**: a refused index rebuild or a locked index now says to close the AI clients and retry instead of "internal server error"; configuring a client no longer makes the next save fail with a conflict; the status bar stays in view and errors are marked and announced; the search says when it shows only the first results and how many changed notes it left out; an extra vault line without `=` is refused instead of dropped; Refresh reloads the visible tab and keeps unsaved fields unless you confirm; a failed diff in the Inbox clears the detail pane; overlapping-folder refusals are localized; a damaged `companion.json` is reported, blocks the actions that write, and is replaced only after confirmation; the write checkbox keeps your choice after a failed client configuration and the confirmation says whether write access is given; changing vaults asks before unsaved Settings edits are dropped; switching language keeps the result on screen.
- **Windows installer**: the output of `datacron setup` goes to the installer log and its last lines are shown in the failure dialog; a refusal made before anything is installed no longer says that Datacron was installed.
- **Release binaries are built with Python 3.12**: `uv run` followed `.python-version` and rebuilt the synced 3.12 environment with 3.11, so the published executables bundled 3.11. The release and runtime validation jobs now pin `UV_PYTHON` and fail when the interpreter is not 3.12.
- **The vulnerability scan covers Windows and macOS packages**: CI audits an export of the whole lock, without platform markers, instead of the Linux environment.
- **Integrity scrub**: a note written while a pass runs is judged against the current index, not reported as a mismatch against the hash read at the start of the pass.
- **Memory compaction goes on after a month the secret guard refuses**: that month is reported as skipped instead of stopping the run. `compact-memory --apply` now lists every skipped entry with its reason and exits `3` (done in part). This includes a note whose frontmatter cannot be edited, which used to exit `0`. `digests_planned` then holds only the digests written.
- **Frontmatter**: a note with a `content` or `handler` key can be edited; a change from `1` to `true`, `0` to `false` or `1` to `1.0` is written; an indented `---` inside a block scalar no longer closes the block.
- **`reorganize` lists a folder it cannot read** as a skipped entry (`folder/`, counted in `scanned`) instead of passing over its notes.
- **`init --force` while another process holds the configuration lock** prints an error instead of a traceback.
- **`get_backlinks` no longer answers "none" after another process or an editor writes**: the index is repaired before the target is resolved, and the alias cache is dropped when the index generation moved.
- **One process indexing no longer fails the reads of another**: a bulk index pass now also commits on elapsed time, and a read that finds the index locked serves it as it stands instead of returning `internal_error`.
- **A sweep no longer deletes the row of a note another process just indexed**: before a row is dropped as vanished, the vault is walked again.
- **`recall` excerpts show the match**: the section is located from the matched chunk, so a heading holding " / " or repeated in a note no longer yields the opening page, and a match far into a section is paged to.
- **One locked note no longer fails a whole call**: `list_notes`, `search_text` and `get_backlinks` skip a note the system refuses to open and report how many were skipped, a new or changed note the index could not read included; `session_context` counts it as `unavailable`.
- **English update blocks are recognized**: `contradiction_scan` now reads the dates of, and ignores in comparisons, update blocks labelled in English as well as in French. Proposed blocks are still written with French labels.
- **A refused index write no longer wedges the server**: a write that another process blocks is rolled back, so the next sweep succeeds; a long index pass leaves a gap between batches for a waiting process and advances the generation with each batch.
- **An incomplete answer says so**: `recall` reports the matches it could not read, `list_notes` keeps that count in its structured result, index-backed reads set `index_repair_skipped` when another process held the index, and backlink pages follow the note paths.
- **A cancelled call no longer leaves the index write open**, and the index generation is advanced in one statement, so a number is never reused.
- **`datacron ops repair` can act on a renamed or deleted note**: `--expected-disk-hash absent` with `--action restore-before` restores it from history, never replaces a file that reappeared, and warns when another note carries the same frontmatter id.
- **A file briefly held by another program no longer blocks writes until a restart**: reads of a single note and of batch files now retry the sharing violation Windows reports to `open()`, as replacements and deletes already did, for at most 0.555 seconds per file operation (a real permission refusal costs the same delay before it is reported). A scan over many notes tries each one once and skips what it cannot read. When an apply or a recovery is stopped by a held file, the journal included, and leaves a batch pending, the next write of the same server retries it; `apply_organization_manifest` says so and names the file. The server starts in that situation too. While a batch is pending, no read, index pass or listing writes the identity sidecars: a new identity is kept in memory and written later, so it cannot make the batch unrecoverable. A damaged journal still refuses. A batch that cannot be read during recovery is reported as `pending_batch_read_unavailable`, not as a precondition mismatch.
- **A pending organization batch is reported and protected**: while another program holds a file recovery needs, a write returns a retryable `recovery_required` instead of `internal_error`, and `get_health` reports `recovery.pending_batch`. `datacron config set`, the Companion vault settings, `datacron glossary import`, `datacron init --force`, `datacron setup --reset` and `--force`, and `datacron ops repair-id` refuse until the batch is recovered. A note briefly held during a scrub is read a second time instead of being reported as `read_error`.
- **A committed write is no longer reported as failed** when its pending receipt cannot be deleted. The leftover is marked under `.datacron/oplog/cleanup` and removed by a later write, even if the note has been edited meanwhile; a batch leftover also needs its commit receipt and journal records, and no longer blocks the next manifest preview. Each receipt or mark still held is tried once per write, and marks without a receipt are swept. A pending batch that nothing recognizes as committed refuses the write.

### Upgrade

- No reindex and no protocol install: the index layout and the memory protocol are unchanged.
- No backup runs until you choose a folder: `datacron backup configure`, then `datacron backup run` and `datacron backup schedule`.
- On Windows, installing this version with the installer rewrites the Start menu shortcut that cleared the memory vault. If the Companion no longer shows your memory vault, choose it again in Vaults & Index.
- Scripts that read exit codes: `compact-memory --apply` exits `3` when it skipped something, `migrate-memory --cleanup-source` exits `1` when it leaves the source behind, and `setup` exits `1` for nested vault folders. While an organization batch is pending, `init --force`, `setup --force` and `setup --reset` exit `9`.
- `migrate-memory --cleanup-only` now refuses when a note copied by an earlier version was since renamed or deleted in the memory vault. The message names the first ones: put each note back under its old name, clean up, then rename or delete it again.

## [2026.1214.00] - 2026-12-14

### Added

- **`organization.archive_subfolder` files archived notes in a dated subfolder**: an optional folder pattern relative to each rule folder, for instance `archive/{year}`, where `{year}` is the only token and is the year of the note's `created` date as written (never `updated`, no UTC conversion). A note is archived by `archived: true`, a `status` of `archived`, `historical` or `superseded`, or an archive tag; `invalid_at` and being superseded by another note do not count. An archived note is in place flat or in its archive folder; a non-archived note in an archive folder, or an archived note in the wrong year folder, is `WRONG_FOLDER`; an archived note with no usable `created` date is in place only flat (patterns with `{year}` only: a pattern without it needs no date). The suffix is matched case-insensitively on a case-insensitive filesystem. Subject measurements (`NO_STATE_NOTE`, `UNLINKED`) are unchanged by the move, and `apply_organization_manifest` measures a `move_replace_exact` into the archive folder with the same planner (a bundle whose new target folders differ only by case or Unicode normalization form is refused with `target_folder_case_conflict`; spell an existing folder as on disk, otherwise `target_case_mismatch`). Without the key the report is unchanged. **Upgrade every installation before declaring it**: an older executable refuses the whole `VAULT.yaml` with an `extra_forbidden` validation error. See [Vault organization](docs/en/organization.md#archived-notes).
- **`datacron config set --values-file <path>`**: reads the JSON object from a file, for shells that mangle `--values-json`. Windows PowerShell 5.1 strips the double quotes of an argument passed to a native program, so `--values-json '{"a":1}'` arrives as `{a:1}` and fails. Give exactly one of `--values-json` or `--values-file` (both or neither is a usage error, exit `2`). The file is bounded to 1 MiB, must be a regular file and not a link, and is decoded as UTF-8 with or without a BOM, or UTF-16 with a BOM (what PowerShell 5.1 `>` and `Out-File` write); UTF-32 and undecodable bytes are refused. Any read, decoding or JSON error exits `6`; read and decoding errors name the file and never print its content, and a JSON error gives the parser position, as with `--values-json`. There is no stdin form: PowerShell 5.1 pipes text to a native program with `$OutputEncoding` set to ASCII, which silently turns accents into `?`.

## [2026.1213.00] - 2026-12-13

### Changed

- **`datacron://vault/info` no longer gives the vault as a host path**: `vault_root` is now the folder name and `vault_config` the path of `VAULT.yaml` relative to its root, with `vault_root_label` and `vault_config_root_label` (`docs` or `memory`) naming that root; `index.path` is unchanged. A client that read the two changed fields as filesystem paths must use the CLI instead. `datacron://vault/map` no longer prints the host path when the vault is unavailable, and the support bundle now also pseudonymizes write roots, the log folder, policy write roots and symlink targets.
- **`eval` baselines are reported stale after upgrade until saved again**: the evaluation configuration hash now includes the memory root and the extra read vaults, so a baseline saved by an earlier version is reported stale until it is saved again. When the tool profile has no `search_text`, `eval` now falls back to `recall`, and it passes the memory root, the extra read vaults and the tool profile to the evaluated server. In Dual-Vault, baselines now live under the memory root, and a baseline saved under the docs vault is still read.
- **The Windows installer ships the licence texts**: `LICENSE.txt` and `THIRD-PARTY-NOTICES.txt` are installed next to `datacron.exe` and attached to the GitHub release, and the setup-failure dialog shows the path of the installer log. The notices carry the full licence text of every bundled Python package and of the CPython runtime and native libraries (libffi, OpenSSL, SQLite, xz, zlib).
- **CI**: every job has a timeout, the full matrix also runs weekly, and the PyPI workflow installs the built wheel in a clean environment before publishing.

### Fixed

- **Setup keeps strict durability**: `setup` (interactive, `--yes` and `--client claude-code`) and the Companion no longer turn a client's `DATACRON_DURABILITY=strict` into `best-effort`. When client entries hold different values, pressing Enter keeps each client's own value; the setup summary reports `mixed` in that case and reads the targets actually written. Choosing strict in the Companion upgrades existing entries; best-effort never downgrades them.
- **Enterprise policy in `mcp install` and tool profiles**: `datacron mcp install` now applies the enterprise policy (forced read-only, strict durability, allowed tool profiles, allowed write roots) to the Claude Desktop entry. `mcp install`, `setup` and the Companion share one profile rule: keep the profile an entry already holds when the policy allows it, else the requested one, else `standard` when allowed, else the first allowed profile; the Companion no longer rewrites a held `essential` to `standard`.
- **Client configuration writes refuse a file that changed since it was read**: `setup`, `mcp install` and uninstall check a client configuration file just before replacing it and refuse instead of overwriting another program's change. Each client's configuration is read on its own, so an unreadable file affects only that client.
- **Memory and runbook folders follow the memory vault**: when setup moves an entry to a separate memory vault, write folders and `DATACRON_RUNBOOK_VAULT` under `<docs>/_memory` or `<docs>/_runbooks` are moved under the memory vault. `setup` and `migrate-memory` now also repair an entry already in Dual-Vault that still held such a folder, which the memory vault masks, so writes to the memory vault were refused; the same applies when the memory vault moves from one folder to another. Only those folders move; no write access is added.
- **Organization manifests and Dual-Vault**: a batch stays inside its declared roots, and content in an extra read vault (a link, an unreadable folder, a note with invalid frontmatter) can no longer abort a manifest or its recovery; a manifest whose resulting id equals a note id in an extra read vault is still refused.
- **Note ids are never lost between processes**: the id sidecar is merged under a cross-process lock, adds only missing mappings and never overwrites one written by another process; a read that cannot take the lock keeps the new mapping pending instead of failing. The lock wait follows `vault_lock_timeout_seconds`, and recovery takes the identity and configuration locks only when a batch is pending.
- **Hardlinked notes and Windows device names**: hardlinked notes are listed and read again. Creating a note named after a Windows device (`con`, `aux`, `nul`, `com1`...) is refused; existing such notes stay readable.
- **Secret scan and quality check never scan less**: an unreadable `VAULT.yaml` is reported and the vault is still scanned, and a vault without `VAULT.yaml` is scanned with the same coverage as before.
- **`get_follow_up` paths round-trip**: `note_rel_path` is redacted like other tools' paths but no longer escaped, so it can be passed back to `get_note`.
- **`datacron ops repair-id` no longer deadlocks on its own identity lock.**
- **Companion**: the MCP write choice is saved by "Configure clients"; busy buttons are restored after every error and navigation is disabled while busy; pressed buttons meet WCAG AA contrast and controls are at least 44 px high; preferences can be saved while `VAULT.yaml` is invalid; the reason a client failed is shown, and foreign-file refusals are localized.
- **`datacron doctor` reports pending recovery** with a `recovery` check.
- **`migrate-memory --cleanup-only` reports a refused cleanup**: it prints the client errors and warnings and exits 1 when the source is kept.
- **`contradiction_scan` no longer proposes a patch for a section that has subsections**.
- **Linked paths and clearer errors**: the Companion profile file and the scrub checkpoint refuse links, and policy and `VAULT.yaml` errors are worded the same way everywhere.
- **Cursor paste instructions**: when Cursor alone is configured and its file is not written, the Companion now shows the snippet to paste, as the CLI does, and the snippet keeps the durability Cursor already holds instead of `best-effort`.
- **Migration refusals in the user's language**: the refusal to clean a source still used by a client is shown in French in a French Companion, and `migrate-memory` passes the CLI language to the migration.

## [2026.1210.00] - 2026-12-10

### Fixed

- **Memory migration keeps each client's write access**: without a write option, `migrate-memory` and the Companion migration now keep each client's own write folders and read-only mode, in each scope, and only adapt the folders that moved to the memory vault; before, one client's setting could be applied to the others, giving write access to a client that had none. A folder outside the enterprise policy `allowed_write_roots` is dropped with a warning. A client configuration that cannot be read is left untouched and reported as failed, and the source is kept.
- **Memory migration shows the setup warnings**: `migrate-memory` and the Companion migration now report the warnings raised while reconfiguring clients (for example the single-writer warning for a synchronized folder) instead of dropping them.
- **Accurate message for a client with no project configuration**: when project scope is requested for an installed client that has none (LM Studio, Windsurf, and Claude Desktop in `migrate-memory` and the Companion), the warning now says that no configuration exists for that scope and suggests scope 'user', instead of claiming the client was not detected; `--client all` gets the same message when only such clients are installed.
- **Migration keeps the source while a client still uses it**: `migrate-memory --cleanup-source`, `migrate-memory --cleanup-only` and the Companion cleanup no longer remove `.datacron/`, `_memory/` and `_runbooks/` from the docs vault while an MCP client entry still uses the docs vault without a memory vault, has its memory vault inside it, or cannot be checked (unreadable file, relative or unexpanded path, path that cannot be resolved). Entries under any server name are checked, by their `DATACRON_*` variables, command and arguments (including a `--vault` option). The source is kept and the warning names each client and the command to repoint it; `migrate-memory` then exits with code 1, and a cleanup-only run moves nothing. Only client configurations found on this computer are checked.

## [2026.1209.01] - 2026-12-09

### Changed

- **CI**: a pull request that only bumps the version no longer waits for a macOS runner (Ubuntu and Windows still run; tags keep the full matrix with macOS), and a run whose macOS runner is never acquired is now rerun automatically up to three times.

### Fixed

- **Companion "Configure" and memory migration write Claude Desktop and Claude Code like other clients**: choosing either client now writes its configuration and reports one result row per scope instead of "0 clients configured" (Claude Code was not written at all, and a command resolution failure returned an internal error); a migration no longer cleans the source when a client row failed; `setup --client claude-code` reads the existing Claude Code entry for its defaults and memory vault, like other clients, and still prints the snippet; `migrate-memory --client claude-code` now writes Claude Code and keeps its write setting, and `migrate-memory` exits 1 and lists a client it failed to reconfigure.

## [2026.1209.00] - 2026-12-09

### Added

- **`reorganize --dry-run` reports accumulation of notes per folder**: `--series-min N` lists the groups of at least `N` notes (minimum 2) that share a series key taken from the file name (leading date removed, words before the first number token), and `--cluster-min N` lists the groups of at least `N` notes without a subject tag that share a name prefix, with the subject's tag when the name starts with a registered subject or alias. `--accumulation-folder REL` (repeatable) restricts both blocks and is a configuration error (exit `2`) without one of the two options, and a value that is blank, absolute, carries a drive letter or has a `..` segment is refused with exit code `2`. Informative only: no deviation, the exit code and the `organization-plan-v2` schema are unchanged, the JSON keys `series` and `name_clusters` appear only when their option is passed, and `apply_organization_manifest` is unaffected. Unlike `--freshness-days`, both options still require a `VAULT.yaml`. Known limits: names only are read, a series whose notes carry no number is not seen, two spellings of one series give two keys, and a name matches a subject only when both spell their word separators with `-`.

- **`create_note_ai` hints at a missing subject tag from the file name**: when a note is created inside the organization scope of a vault that declares a tag policy, and its file name starts with a registered subject or alias (leading date removed, split on `-`, longest match, case-insensitive, a tie between two subjects means no hint) while the note carries no subject-namespace tag and no state-note tag and the name is neither number-led nor a history name (`-history-`), the advisory `organization` object of the receipt carries `name_subject` (the registered subject tag) and a `next_step` sentence. Both keys appear only when the hint fires. It uses the same "no subject tag" test as `reorganize --dry-run --cluster-min`, looks forward only (no write tool edits the frontmatter tags of an existing note; retagging goes through a reorganization manifest), and never refuses or fails a write. No tool, input schema or memory protocol contract version changed, and the essential profile's `remember` does not show the hint. Known limit: a `heimdall-rs` note gets the hint for `heimdall` until its own subject is registered.

### Fixed

- **Windows: a first concurrent write on a new lock file no longer fails**: `hold_sidecar_lock` no longer writes a byte into the empty lock file, so a contended lock waits and refuses with `vault_lock_busy` instead of raising a permission error.
- **A committed organization manifest no longer reports an internal error when the history purge fails**: the purge that follows the commit is guarded, and its failure is logged as a warning.
- **Excluded folders and files match after Unicode normalization**: names are compared after NFC normalization and case folding, so an excluded name spelled with decomposed accents on disk is no longer indexed or served.
- **`VAULT.yaml` and Companion profile compare-and-swap writes hold a lock from read to replace**: two writers that present the same expected hash can no longer both succeed; the loser gets a configuration conflict. A dry run takes no lock.
- **`init --force` and `setup --force` write `VAULT.yaml` atomically**: the file is replaced durably, and a linked `.datacron` path is refused.
- **Companion Memory Inbox**: the diff of an operation whose history is sealed (the note was later moved out of scope) returns `unavailable` instead of content.
- **Companion**: listing notes on an indexed vault no longer fails; `GET /api/state` maps typed errors to the same 400, 409 and 403 responses as the other routes.
- **Companion "Configure Selected Client"** keeps the tool profile already set on the client entry unless a policy restricts profiles, and passes the Companion language to the setup plan.
- **`get_backlinks` returns the typed duplicate-identity error; `what_changed` logs an index refresh failure** instead of swallowing it.
- **The Companion no longer reports a client as registered for this vault when it uses another memory vault**: with the Companion in Single-Vault, an MCP client entry for the same vault whose `DATACRON_MEMORY_ROOT` names a different memory vault is now shown as registered for another vault, as the Dual-Vault case already was.
- **Companion "Configure" shows the setup warnings**: a memory vault kept from the existing client entry, or no client detected, is now reported in the result, and the confirmation says what the action writes and that other settings are kept instead of claiming the entry is overwritten.

### Changed

- **"Writes disabled" refusals and health guidance say how to turn writing on** (the installer, or Companion > MCP Clients), and recovery guidance names `datacron ops inspect` then `datacron ops repair`.
- **`datacron ops inspect` explains each available repair action** and prints the ready-to-run `datacron ops repair` command, repeating the `--vault` and `--memory-vault` options you passed.
- **`revert_note` and `runbook_capture` descriptions** say where `to_hash` comes from and which facts belong to which tool.
- **Completion messages and help**: setup and Companion completion messages ask to restart the clients; the Companion home button reads "Search your notes"; `datacron --help`, the PyPI description and the registry description state what Datacron does.
- **Documentation**: the README opens with the benefit and a 5-minute Windows trial; new sections cover standalone binaries, updating Datacron, the `DATACRON_VAULT_LOCK_TIMEOUT_SECONDS` variable and the `essential` profile for small local models; the `reorganize` exit code wording is corrected.
- **CI and packaging**: the `lint-type-test` job has a timeout; `release.bat` prints a working `gh pr create` line; the legacy licence classifier is removed; mypy also checks `scripts` and `packaging`; runs that failed only because a hosted macOS runner was never acquired are now rerun automatically (at most twice).

## [2026.1208.01] - 2026-12-08

### Changed

- **The Companion binds a memory root from the environment to its own vault**: `DATACRON_MEMORY_ROOT` now applies to a Companion profile only when `DATACRON_VAULT_ROOT` names that profile's vault, the rule the CLI and the server follow since 2026.1208.00. Otherwise the profile vault runs in Single-Vault and the Vaults tab says why. To keep Dual-Vault, set `DATACRON_VAULT_ROOT` or enter the memory vault in the Companion profile. A memory vault entered in the profile always wins.

## [2026.1208.00] - 2026-12-08

### Fixed

- **A memory root from the environment no longer gets its configuration overwritten**: with `DATACRON_MEMORY_ROOT` exported, `datacron init --force` and `datacron setup --force` or `--reset` (run without `--memory-vault`) could overwrite or delete the `.datacron/VAULT.yaml` and index of that memory vault while working on another vault; they are now refused (exit `2`). Setup, the Companion and `migrate-memory` with an explicit memory vault no longer touch the environment's one, and code that passes a vault root no longer inherits it. Vault initialization takes its sidecar folder from its caller and never from the environment.

### Changed

- **A memory root from the environment applies only to the vault it was configured for**: `DATACRON_MEMORY_ROOT` and `DATACRON_EXTRA_READ_VAULTS` apply only to the vault named by `DATACRON_VAULT_ROOT`; a command bound to another vault now drops both. `datacron init` refuses (exit `2`) when `DATACRON_MEMORY_ROOT` is set, `DATACRON_VAULT_ROOT` is unset and the target is not the memory root. Discovery of the vault from the current folder now warns when it uses the environment memory root.
- **`setup --vault X` on a self-contained X**: when X has its own `.datacron/VAULT.yaml` and `DATACRON_MEMORY_ROOT` is set without `DATACRON_VAULT_ROOT`, setup now refuses (exit `2`); pass `--single-vault` or `--memory-vault`.
- **`mcp serve` and `datacron-mcp` bind like the other commands**: they bind their settings the same way and fill empty read paths with the vault and memory roots; `mcp serve --vault X` also refuses a self-contained X (exit `2`) when only `DATACRON_MEMORY_ROOT` is set, and drops environment write paths outside the bound roots when X is not `DATACRON_VAULT_ROOT`.
- **Known limit**: the Companion still applies `DATACRON_MEMORY_ROOT` to a profile that has a vault but no memory vault while `DATACRON_VAULT_ROOT` is unset.
- **Known limit**: a Windows installer run in Single-Vault mode by a user who set `DATACRON_MEMORY_ROOT` at user level now stops when setup refuses (a reset, or an upgrade of a self-contained vault); run it with `/SINGLEVAULT` or remove the variable. The installer itself never sets that variable.

## [2026.1207.01] - 2026-12-07

### Changed

- **Test suite protects the real vault configuration**: the unit and integration test packages now drop every `DATACRON_*` variable when they are imported, even outside pytest, and the run fails, with a pre-run copy of the file saved, if a real `.datacron/VAULT.yaml` named by the environment changed.

## [2026.1207.00] - 2026-12-07

### Fixed

- **Doctor validates client runbook paths with the entry's mounts**: when a registered MCP client entry carries its own `DATACRON_EXTRA_READ_VAULTS`, `datacron doctor` checks that client's runbook vault and domains against those mounts instead of the shell's, which removes a false pass and a false error. A blank value means no mounts; an entry whose mounts cannot be read or hold a relative path is ignored. The mount remediation appears only when the shell's mounts would have passed. Support bundles redact the entry mounts.

## [2026.1206.02] - 2026-12-06

### Changed

- **Doctor uses the client entry memory root for every check**: when the terminal sets no memory vault and every registered MCP client entry names the same existing one, `datacron doctor` and the Companion diagnostics read the vault configuration, search index and health scan from it, and validate `runbooks.domains` declared there, instead of reporting them absent. A new `memory_root` row names the clients, or warns (disagreeing entries, one without a memory vault, a missing or overlapping folder, a vault with its own `.datacron/VAULT.yaml`) and keeps the terminal values. Mixed entries (one names a memory vault, another none) now give a `memory_root` warn; the exit code is unchanged because only errors fail. Support bundles redact every root named.
- **Doctor borrows the runbook vault and memory root of client entries**: the `write_boundary` check validates `runbooks.domains` with whichever of `DATACRON_RUNBOOK_VAULT` and `DATACRON_MEMORY_ROOT` the shell lacks, taken from the registered MCP client entries `datacron setup` wrote, which removes a false error. A borrowed runbook vault no longer hides the client write-path verdict. Options and the shell environment still win, relative paths in an entry are ignored, system policy is applied, and support bundles redact the borrowed paths.

## [2026.1206.01] - 2026-12-06

### Added

- **Doctor can name the runbook vault**: `datacron doctor --runbook-vault <path>` checks the runbook location and `runbooks.domains` against the vault you name, with priority over `DATACRON_RUNBOOK_VAULT`. Run from a shell without that variable while the MCP server sets it, doctor used to report a false `write_boundary` error ("root ... is not an existing folder"). When no runbook vault is in effect, the error now names the default vault it checked and points to `--runbook-vault`. A locked system policy (`allowed_write_roots`) may still drop the option, as it does for the server.

### Fixed

- **Doctor honours `DATACRON_RUNBOOK_VAULT` with an invalid `policy.yaml`**: runbook domains are now validated against that variable instead of the default vault.
- **A legacy Cursor file behind a link is refused before any change**: `datacron protocol install` for Cursor no longer fails part-way when `~/.cursorrules` or `~/.cursor/rules/datacron.mdc` is a link (or has a linked backup) and removing its block would rewrite the file. It now refuses before changing anything and names the file. `protocol status` reports it `invalid` with `reason: "linked"` and `datacron doctor` warns with the steps to fix it. A link that holds only the block is removed and its target left alone; a linked `~/.cursor` folder keeps working.

## [2026.1206.00] - 2026-12-06

### Changed

- **Companion cross-origin isolation**: the Companion page and its JSON API responses now carry `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy: same-origin`. The security boundary guide (EN and FR) now says which responses carry which headers, and that the session token protects against web pages but does not authenticate local processes: on a shared host (Remote Desktop Session Host, multi-user Linux) another account can load the page, read the token and act with the Companion user's rights, including pointing Companion at any folder that user can read. Run Companion only where every local account is trusted, and stop it after use.

### Fixed

- **Runbook capture accepts the caller's local date**: `observed_on` may now be up to one day after the server's UTC date, the same margin follow-ups already use, so a capture made just after local midnight is no longer refused as "in the future". The default stays today (UTC).
- **Runbook capture rechecks git under the writer lock**: for an existing file, the git busy check (lock file, merge, rebase, cherry-pick, revert) now runs again just before the edit, under the writer lock, so a git operation that started while the capture waited for the lock refuses the write and leaves no journal record.
- **`get_health` shows a block found by a runbook capture**: runbook domain writers now share the main writer's recovery state, so a blocked operation that makes `runbook_capture` answer `recovery_required` is also reported by `get_health` instead of staying hidden until another write.
- **A repair no longer reports the journal as clean**: after repairing one blocked operation, the writer rescans the journal, so other blocked operations and unexpected entries stay reported. `datacron ops repair` runs in its own process; the server's `recovery` view updates at its next recovery scan.
- **Doctor warns on an unreadable memory protocol block**: `datacron doctor` and the Companion diagnostics now warn when a client instruction file has duplicated or out-of-order protocol markers, is not UTF-8 or cannot be read, with the steps to fix it by hand, instead of reporting the check as ok while `protocol install` refuses the file. When only manually configured clients (Cursor and Claude Desktop global rules) exist, the summary names them instead of saying no client carries the protocol.
- **Legacy Cursor rule files are checked**: `protocol status` and the doctor report Cursor as `invalid`, with the file path, when `~/.cursorrules` or `~/.cursor/rules/datacron.mdc`, written by earlier releases, would make `protocol install` fail, instead of always reporting `manual`.

## [2026.1205.01] - 2026-12-05

### Added

- **Companion shows read-only mode and the system policy before the click**: a banner explains when read-only mode is on (from the settings or forced by a system policy) and when a policy is active, and every control the server would refuse is disabled with an explanation instead of failing with a 403 after the click: topology and vault settings save, sync, rebuild and the Home sync button, migration, cleanup, compaction Apply (also when writing is off in the profile) and inbox Mark reviewed. The lock is re-applied after every action and redraw, and Ctrl+S respects it. The MCP write checkbox is unchecked and disabled under read-only and returns to the profile value afterwards. `/api/state` gains `read_only`, `read_only_source`, `profile_write_enabled` and a `policy` view (`active`, `force_read_only`, `require_strict_durability`, `allowed_tool_profiles`, `allowed_write_roots`).
- **Durability options locked by policy**: when the policy requires strict durability, the other options are disabled and labelled as locked by policy; the forced value is never saved as a user edit, so the stored mode comes back once the policy is lifted.

### Changed

- **One Dual-Vault migration confirmation**: the migration now always asks for confirmation, including when the source is kept, in one message that says what happens to the source, which MCP clients are reconfigured (named only when the typed vault is the saved one) and that MCP clients should be stopped first.
- **Destructive actions look destructive**: "Remove the migrated source" and "Apply compaction" use a new danger style (theme tokens `danger`, `danger_hover`, `danger_pressed`, with text contrast checks); Revert becomes a secondary action and compaction Preview the primary one.
- **Compaction Apply requires a matching preview**: Apply stays disabled until a successful preview with the same saved vaults and the same number of days; any Apply attempt, a failed preview, a new days value or a changed saved vault requires a new preview.

### Fixed

- **Migration texts name `_runbooks/`**: the Companion migration description and both deletion confirmations, the `migrate-memory` CLI help and messages, and the setup guide (EN and FR) now list `_runbooks/` next to `.datacron/` and `_memory/` wherever they say what is copied, verified or removed.
- **Companion keeps keyboard focus and quiets its live regions**: the Inbox keeps keyboard focus across list redraws, after marking a change reviewed, after a revert and after loading more; the output panels are no longer live regions except the diagnostics panel (every action announces a one-line summary in the status bar instead, and a stale error no longer lingers after a successful refresh or save), every focusable panel is a named region, and inbox rows expose separate title, state and detail elements.
- **French revert action no longer collides with Cancel**: the French inbox revert button and its messages now use restore wording (restaurer, restauration) instead of annuler, so the action no longer collides with the confirmation dialog's Cancel button.
- **Companion MCP Clients tab reports what is really registered**: each client now shows whether Datacron is registered for this vault, for another vault, registered without a vault in the entry, not registered, has no configuration file, or has an unreadable one, instead of "configured" whenever the file exists; one malformed file no longer affects the others.
- **Companion search failures are no longer shown as "no results"**: a refused or failed search now shows a localized explanation for the known error codes (query too large, stale index, invalid folder filter, duplicate identity, oversized result, internal error), with the technical message as a secondary details line.
- **Companion audit export reports chain integrity**: the export status now warns when the audit chain could not be verified and says how many records were omitted, with correct singular and plural wording.
- **Diagnostics no longer reads as a global verdict**: the Companion badge is labelled as the installation checks, the statistics card warns when stale, unverified or invalid notes need review, and the doctor says no MCP client carries the memory protocol yet instead of "0 current".

## [2026.1205.00] - 2026-12-05

### Fixed

- **Runbook table width**: a capture whose row width differs from the existing table under its heading is now refused instead of writing a row with the wrong cell count. The refusal applies to a replaced row and to an appended one, dry runs included, and carries the stable error code `table_shape_mismatch`; nothing is written. A row already left with the wrong width by an earlier capture is refused too instead of being reported unchanged.

## [2026.1204.01] - 2026-12-04

### Added

- **Runbook domains**: `runbooks.domains` splits the runbook vault into separate domains that never mix (for example work runbooks named `<name>-runbook` under one root and personal projects listed by name under another). Each domain has its own `root`, exactly one membership rule (`directory_naming` or an explicit `members` list, never "every child folder"), and optional `default_template`, `assignments` and `protected_paths`; templates stay shared. `DATACRON_RUNBOOK_VAULT` remains the outer ceiling. Without `domains` one implicit `default` domain keeps the previous behaviour.
- **One writer per domain**: each domain gets a writer confined to its root, and the write boundary admits a path only inside one domain root whose first folder is a member of that domain, so a non-member sibling folder is never writable. A domain root that is missing, linked, masked, excluded or overlapping another disables the capture and is reported by `datacron doctor`; under a locked policy a domain outside `allowed_write_roots` is dropped alone.
- **`runbook_capture` `domain` argument and receipt field**: `domain` searches one domain, without it every domain is searched and a match in several is refused with `domain:folder` candidates. With several domains `create_runbook=true` requires `domain` unless the subject already names exactly one existing runbook, and a `members` domain only creates a listed name whose folder does not exist yet. Receipts gain `domain`.
- **Git safety for runbook writes**: the capture refuses to write while the enclosing git repository holds `index.lock`, `MERGE_HEAD`, `rebase-merge`, `rebase-apply`, `CHERRY_PICK_HEAD` or `REVERT_HEAD`, or when the target file holds a conflict marker outside a fenced code block (seven `<` or `>` followed by a space or the end of the line). A fence still open at the end of the file counts as no fence, so a stray opener never hides a real conflict. Accepted gap: a real conflict whose markers all sit inside one closed fence is not detected; a merge, rebase, cherry-pick or revert in progress is still caught by the git state check. It finds the repository by reading `.git` (directory or `gitdir:` file) from the runbook folder up to the served vault root, never above it, and never runs git. A successful write inside a repository returns `git_worktree: true` and a note that the change is not committed.

### Changed

- **Locked policy and runbook domains (stricter, not wider)**: when a policy `allowed_write_roots` entry lies inside the configured runbook vault, the vault is now kept and the policy is applied to each runbook domain root, so a domain inside an allowed root stays available and the others are dropped. Without domains the capture is off in that case: the implicit domain is the whole runbook vault, which is not inside the allowed root. Before, the dropped vault fell back to `_runbooks`, which could lie inside the allowed root; that fallback no longer happens when domains are declared. A vault wholly outside the allowed roots is dropped as before.

### Fixed

- **Runbook vault in an excluded directory**: a `DATACRON_RUNBOOK_VAULT` that is, or lies inside, `.git`, `confluence-source` or `confluence-updates` was accepted because only paths below the vault were checked; it is now refused and the capture is not offered.

## [2026.1204.00] - 2026-12-04

### Added

- The `Runtime validation` workflow now builds the Windows installer with the pinned ripgrep and checks end to end, on a disposable runner, that the installed `datacron.exe` uses its bundled `rg.exe` (`doctor` reports source bundled, a regex only ripgrep accepts is answered), that `rg.exe` is not reachable through the user PATH, that the licence notices are installed and that uninstalling removes them; a `--no-ripgrep` build installed over it removes the stale copy. It runs on pull requests that touch the installer. The pinned ripgrep download is shared by release and runtime validation (`packaging/windows/fetch_ripgrep.py`) and both hashes are checked before anything is extracted or executed; `build_installer.py` now checks the `rg.exe` hash before running it.
- **Windows installer ships ripgrep**: `rg.exe` 15.2.0 (pinned by SHA-256 in `packaging/windows/ripgrep.lock`) is installed in `{app}\ripgrep\` with its licence notices, so `search_regex` uses ripgrep instead of the slower Python fallback. Release builds must pass `--ripgrep-path`; local builds pass `--no-ripgrep`.
- The frozen Windows executable finds a ripgrep shipped beside it before looking on `PATH`; an explicit `DATACRON_RIPGREP_PATH` still wins. `datacron status` and `doctor` report where ripgrep came from (bundled, configured, PATH or missing).
- `DATACRON_LANG=fr` switches the command line to French where a translation exists (default English; `fr`, `fr-FR` and `fr_FR.UTF-8` are accepted, an unknown value falls back to English with a warning). MCP messages, `--json` output and the support bundle stay English.
- `audit export` JSON envelope and the Companion export carry `omitted_count` (records withheld by the admission scope; `null` with `--rel-path`), and the CLI prints a note on stderr when it is not zero.
- **Zero-convention vault support**: `remember` creates dated notes inside the first confined directory in `DATACRON_WRITE_PATHS` when `organization` rules are absent (instead of refusing), `datacron status` reports admitted `.md` counts read-only without `VAULT.yaml`, and `datacron reorganize --dry-run --freshness-days` runs without requiring `VAULT.yaml`.
- **`datacron doctor` & `datacron demo` CLI commands**: `doctor` performs a read-only vault, index, boundary, regex, and protocol diagnostic (`--json` supported); `demo` runs a self-contained 4-step sandbox walkthrough (write, redacted stale recall, `what_changed`, and Companion Inbox atomic revert) with automatic cleanup.
- **`get_note(as_of=...)` point-in-time reads**: inspects historical note versions retained in `.datacron/history/` as of a UTC date or timestamp while keeping redaction, sandboxing, and read confinement intact.
- **Enterprise setup presets (`--preset`) and `datacron audit export`**: added `enterprise-readonly` and `team-runbook` presets to `datacron setup` (plus interactive and `/PRESET=` Windows installer support), hardened `datacron audit export --format json|csv` (CSV formula neutralization and `chain_verified` JSON proof), and exposed Doctor diagnostics and JSON/CSV Audit Export in Datacron Companion.
- **Locked enterprise system policy (`policy.yaml` / `DATACRON_POLICY_FILE`)**: enforces fail-closed security ceilings (`force_read_only`, `forbid_disable_secret_redaction`, `required_redact_secrets`, `require_strict_durability`, `allowed_tool_profiles`, `allowed_write_roots`, `extra_secret_redaction_patterns`) surfaced in `datacron doctor`.
- **Adoption telemetry & team onboarding CLI**: added pure local read-only `datacron stats`, CAS-protected `datacron glossary import` (CSV/YAML/JSON), and shareable `datacron setup --from-template <file>` team templates.
- **Freshness verdict on `search_text` and compact Windsurf protocol**: `search_text` now returns `freshness` when review windows are declared, `reorganize --freshness-days` flags invalid/future dates consistently, and `WINDSURF_PROTOCOL_BLOCK` preserves a 1500+ character reserve inside Windsurf's 6000-character global rules budget.
- **Enterprise adoption guide (EN/FR)**: added `docs/en/enterprise-adoption.md` and `docs/fr/enterprise-adoption.md`.
- **Phrase-level and hyphenated `query_expansion`**: extended `expand_terms` in retrieval with token-sequence phrase lookup so multi-word and hyphenated domain expressions expand cleanly in `search_text` and `recall`.
- **Enterprise secret scanner & opt-in write secret guard**: added HashiCorp Vault, npm, PyPI, Slack webhook, and Azure Storage key patterns to `SecretRedactor`, added read-only `datacron scan-secrets` (`text`/`json`/`sarif`), and added opt-in `block_secret_writes` (`DATACRON_BLOCK_SECRET_WRITES` / `policy.yaml`), which refuses a write only when the resulting note holds a high-confidence credential it did not already hold (manifest payloads are checked whole).
- **Policy/template governance CLI & unified CI quality gate**: added `datacron policy validate|show|schema`, `datacron template validate|schema`, and `datacron check` (`--format text|json|sarif`, `--fail-on-secrets`, `--fail-on-stale`, `--fail-on-broken-links`, `--strict`).
- **Companion Stats & Governance view & anonymized support bundle**: added `GET /api/stats` (`Stats & Governance` card inside Doctor tab) and `datacron doctor --support-bundle <file.json>` with hashed path fields, scrubbed vault/memory/home roots, and `SecretRedactor` scrubbing.

### Changed

- **Argument validation errors** now use the JSON error contract with code `invalid_arguments` (`fields`, `missing`, `unexpected`; no received value echoed) instead of raw pydantic text.
- **`get_note` section reads**: `heading_path` accepts a `" / "`-joined string; a path that matches nothing or several ancestries returns `heading_path_not_found` or `heading_path_ambiguous` with redacted candidates (the error `type` of these refusals is now `HeadingPathError`, a `ValueError` subclass; it was `ValueError`); an invalid `as_of` names the accepted formats.
- **Tool descriptions**: `append_journal` states that a missing heading is created; `search_text` and `search_regex` no longer say a writable server needs `datacron index` first.
- `search_text`, `search_regex` and backlink lookups no longer re-parse every hit's parent note on each call: chunker output is kept in a bounded memo (32 MiB estimated, 128 entries), only the returned chunks are protected, and secret redaction scans each source once per call instead of once per fragment. On a 5,000-note vault, repeated queries are 2.2-2.7x faster and a sequence of distinct queries 3.3x faster, with lower peak memory.
- **Compatibility**: a `policy.yaml` entry in `allowed_write_roots` must be an absolute path. A relative entry, or a Windows root-relative one such as `/srv/x`, now makes the policy fail to load.
- **Compatibility**: `VAULT.yaml` writes (`config set`, the Companion, `glossary import`) refuse a rendered file above 1 MiB, the size the server loads; `glossary import --dry-run` runs the same checks without writing.
- **Compatibility**: a `VAULT.yaml` with duplicate keys, aliases or non-string keys now reads as invalid in `setup`, `glossary import`, the Companion and `config set`, as the server already did at startup.
- **Compatibility**: `check`, `scan-secrets` and `audit export` exit with `2` on a usage error (bad `--format`, vault path, `--since` or `--until`) instead of `1`. Exit codes are now `0` ok, `1` gate failed, `2` usage error.
- **Compatibility**: `config set` refuses `VAULT.yaml` writes under read-only mode or `force_read_only`, and the Companion accepts only a `ui_language` change in that state.
- `doctor` and the Companion doctor read the write boundary from the client entry the server runs with, so it can report ok even when the Companion profile has writes off.
- The support bundle is pseudonymized, not anonymized: path, actor and vault id digests use a random key drawn per bundle (HMAC-SHA256), so they are comparable only inside one bundle and a guessed path cannot be confirmed. Version, platform and note counts stay in clear. The bundle carries `"pseudonymization": "hmac-sha256-per-bundle"`, never the key.
- `audit export` reads a date-only `--since` or `--until` as UTC, and says so in its help.
- **Security**: regexes not written by Datacron now run under a hard runtime timeout (`regex` module) in three places: the `search_regex` Python fallback (timeout is the time left in the search deadline, per line; the worker thread stops), custom secret redaction patterns (fail closed: a read returns a withheld marker, a write is refused, a log line is withheld), and runbook role `match` patterns (a timeout means no role plus a warning; stems are capped at 255 characters).
- The static regex shape check stays as a first filter, `re` syntax remains the validity rule (regex-only syntax such as fuzzy `{e<=1}` or POSIX `[[:alpha:]]` is refused), and built-in patterns keep using `re`.
- **Dependencies**: added `regex>=2024.9.11`.
- Release smoke test now exercises the `search_regex` fallback and a custom redaction pattern in the built binary, with no ripgrep and an isolated profile.
- Retired remaining architectural import-purity debts in `test_import_purity.py` by extracting pure manifest models and helpers into `datacron.core.manifest_types` and publishing public `validate_expected_hash` and `search_text_impl` entry points.
- Split enterprise, diagnostic, and CI commands (`doctor`, `demo`, `stats`, `audit export`, `glossary import`, `scan-secrets`, `check`, `policy`, `template`) out of `datacron.cli` into `datacron.cli_enterprise`.
- Extended `query_expansion` with NFKD diacritic-insensitive matching and pre-compiled `CompiledTermExpansion` matchers.
- `DATACRON_LANG=fr` now covers the whole command line: every command and option help, runtime messages, prompts and errors, plus the setup, migration, reorganize, protocol, eval, demo, glossary, template, check and audit output. Machine-readable output (`--json`, SARIF), MCP messages and Click/Typer framework text stay English.
- `get_note` on a large note redacts the body and checks the raw note once per note version instead of on every page: a bounded memo keeps the redacted output (no plaintext) and the clean verdicts, and a redaction timeout is never memoized. The discarded first sandbox wrap of a full page is no longer computed.
- `get_note` with `as_of` decides read scope and note admission only for the journal records of the requested note, instead of for every path in the journal, so path resolutions no longer grow with journal size. One behavior change: an unrelated journal record whose admission fails no longer fails every `as_of` read.

### Fixed

- **Error messages** (`contradiction_scan` proposal token missing, misplaced or stale; `apply_organization_manifest` confirmation token missing) no longer lose their key word to the secret redactor; a guard test scans all error literals.
- Resolved audit P1/P2 findings across `runbook_capture` (CAS against current on-disk bytes, scaffold replay/context isolation, fenced Markdown comments/rules, slug/case validation, prefix collision guard), Companion Inbox (read-only search store, non-revertable runbook gating, `create` diff byte cap, confined `DATACRON_WRITE_PATHS` preservation), `what_changed` (out-of-band subject visibility and newest record selection), `recall` (redacted-path ULID lookup and `last_verified` sync), and freshness scope checks (`not_governed` outside `organization.scope`).
- Sped up `scan_vault_read_only` (`get_health`) by skipping `.datacron/history/`, `oplog/`, `logs/`, and `scrubber/` in SQLite sidecar walks, short-circuiting wikilink extraction on notes without `[[`, and skipping YAML/title parsing on excluded notes while preserving exhaustive content hashes.
- Resolved `dev` audit P1-P3 findings across enterprise policy enforcement (Win32 `GetSystemWindowsDirectoryW` and HKLM `ProgramData` lookup ignoring user `PROGRAMDATA` and `SYSTEMDRIVE`, full-ancestor link/reparse-point guards in `datacron.core.link_guards` with Darwin firmlink exemptions limited to `/var`, `/tmp`, and `/etc`, strictest-ceiling merge between OS `policy.yaml` and `DATACRON_POLICY_FILE`, shared AST-based `re._parser` catastrophic regex guard in `datacron.core.regex_safety`, `Settings.model_copy` enforcement, `runbook_capture` confinement under `allowed_write_roots`, and `force_read_only`/`allowed_write_roots` enforcement across Companion, `setup`, `glossary import`, `compact-memory`, and `migrate-memory`), `repair_recovery` write-path confinement and lexical link checks before `.resolve()`, secret & audit safety (`block_secret_writes` also enforced on non-journaled writes and `runbook_capture` `source`, Markdown label and YAML block-scalar redaction, linear-time PEM matching and `[REDACTED]` self-match skipping in `SecretRedactor`, strictly non-mutating v1/v2 journal reads, note-admission/redaction, inclusive `--until YYYY-MM-DD` UTC end-of-day, accurate `chain_verified` on v1/v2 journals, `request_key_hash` extraction/redaction, and leading-newline CSV neutralization in `audit export`, plus fail-closed `scan_errors` / `datacron/scan-error` exit status and RFC 3986 percent-encoded SARIF URIs in `scan-secrets` and `check`), `stats` (`vault_config_valid`, `index_error`, admitted-only audit counts, real `chain_verified`), `glossary import` UTF-8 BOM handling and strict string validation, `TeamTemplate` conflicting-option validation, `doctor` EN/FR check localization, invalid-`policy.yaml` resilience (`allow_policy_error=True`), and scrubbed `runbook_folder`/policy/ripgrep/extra-vault/actor fields in `--support-bundle`, MCP recall/read hardening (`last_verified` sanitization when `metadata_truncated=true`, `get_note(as_of=...)` ULID isolation on reused paths, deleted-note reads, inline `#tag` extraction, `OperationLogError` handling, `remember` zero-convention `admits_note_path` selection, `search_regex` covering all `MEMORY_ROOT_SUBFOLDERS`, FTS5 single-group phrase fallback skip, `runbook_capture` unclosed fence rejection, `reliability.py` iterative DFS), Companion hardening (`Origin` validation on both `GET` and `POST` API routes, HTTP `403` mapping for policy/read-only/confinement violations, `Path.home()` refusal, WCAG 2.1 AA border/badge contrast, `h2` heading hierarchy, full EN/FR Stats/boolean/mode i18n export, Doctor cache invalidation, and `cleanup_only` render fix), Windows installer (`/DPayloadPath` forwarding, silent `/VAULT=` stale-path isolation, HKCU `RunbookVaultRoot` cleanup, `/PRESET=team-runbook /DISABLEWRITE` conflict check, and preset write-checkbox isolation), Linux `scripts/build_installer.sh` executable-stack clearing via `scripts/clear_execstack.py`, Single-Vault `_runbooks` alignment, `demo` policy/`--keep-dir` error handling, and CI `pull_request`/`push` coverage on `dev`.
- Hardened secret redaction and regex validation (`_LABELLED_SECRET` escaped quotes, multiline YAML block scalars with blank lines, quoted `[REDACTED]` lookahead, linear `SecretRedactor.scan_text` with `asyncio.to_thread` offload, and `ATOMIC_GROUP`/`POSSESSIVE_REPEAT` checks in `regex_safety`), `VAULT.yaml`/`policy.yaml`/`glossary`/`team_template` duplicate-key and link-guard checks, `revert_note` `block_secret_writes` enforcement, `get_note(as_of=...)` ULID exclusion and path confinement, `reliability.py` `scandir` symlink/junction skipping and non-UTF-8 `ulids.json` resilience, `RunbookScopeError` host-path privacy, async event-loop offloading across MCP tools, `migration.py` `--cleanup-only` allowlist fix and localized errors, Companion `/api/preferences` read-only HTTP `403` and strict-durability gating, nonce-only `style-src` CSP, `Referrer-Policy: no-referrer`, responsive reflow, semantic `<button>` controls, visible form labels, selection contrast indicators, and `Ctrl+S` tab scoping, CLI/setup/glossary/demo/protocol EN/FR localization, Windows installer `WriteEnvAdded` cleanup on write revocation, `/SINGLEVAULT` `RunbookVaultRoot` clearing, and `/PRESET=team-runbook /MACHINEWIDEWRITE` handling, Linux `build_installer.sh` venv `execstack` clearing and absolute `--output` support, `conftest.py` OS `policy.yaml` isolation, and stricter doc-link/release-notes guards.
- Completed second-pass `dev` audit hardening across policy and write boundaries (`read_only` guard on `POST /api/inbox/review`, `allowed_write_roots` enforcement in `write_vault_config_cas`, `glossary import`, and Companion topology saves, `setup --force` refusal under `force_read_only`, accurate unset `DATACRON_WRITE_PATHS` reporting in `datacron doctor`, support-bundle path scrubbing for `<home>` and whitespace paths, Companion `SecretWriteBlockedError`/`read_only`/`allowed_write_roots` HTTP `403` and strict-durability checks, `/api/state` `SystemPolicyError` `403`, and post-redaction Inbox filtering and `actor` redaction), setup and core diagnostics (Dual-Vault + `--preset team-runbook` runbook relocation and validation, invalid `VAULT.yaml` resilience in `doctor --support-bundle`, `stats`, `check`, and `scan-secrets`, `policy`/`template` diagnostic access under invalid `policy.yaml`, partial `allowed_write_roots` defaults in `setup`, eager preset conflict checks, single-pass bounded-read `quality_check` with redacted error details, strict glossary YAML/JSON parsing and accurate `--replace` counters, safe recursive link/junction checking in `reset_user_state`, early `demo --keep-dir` policy gate check, UTF-8 BOM and sanitized errors in `team_template`, and foreign vault `DATACRON_MEMORY_ROOT` isolation in `doctor` fallback), Companion UI/A11Y/i18n (`runAction` label and focus preservation, WCAG 2.1 `2.5.3` Label-in-Name `aria-label` alignment and `1.4.3` dark-mode `::placeholder` contrast, `role="status"` live region isolation, keyboard-scrollable `.mono-box` regions and `:focus-visible`, `.grid-2` overflow containment, full FR Companion i18n coverage, vault-switch cache resets, and `clearSearch`/`saveLanguage` polish), packaging (`build_installer.ps1` repo-rooted `$Python` and PS 5.1 stderr safety, `build_installer.py` `-D` prefix validation and `--version` timeout), and EN/FR documentation (`revert_note` under `block_secret_writes`, per-response CSP nonce, `/MACHINEWIDEWRITE` preset parity, and complete `MUTATING_TOOL_NAMES` read-only list).

### Security

- Upgraded `opentelemetry-api` from `1.45.1` to `1.45.3` in `uv.lock` to resolve an upstream advisory.
- **`get_note(as_of=...)` history of a moved note**: when a note moved into a folder the injected read scope denies, its pre-move history was still served by its old path or ULID, because the move's only record sits at the unreadable destination and was dropped before the latest-location check. The journal is now read once and the scope layer reports, by identifier only, which notes last sat outside the scope, following chains of moves for records without an identity. A read of a note whose last location is outside the scope is refused with the usual `Access denied` text whatever the cutoff; a reused path or a record without an identity is refused only for the states that later left the scope. The destination is never named.
- **`revert_note` identity at a reused path**: a revert matched its target version by path alone, so after a note moved into an unreadable folder (or was removed) and another note was created at the same path, the second note could be rewritten with the first note's bytes. A revert now accepts only versions recorded for the note currently at the path since it arrived there, including its own journaled id repairs; a refused version gives the same error as an unknown hash, and `get_note_history` computes `restore_available` from the same rule when queried by path.

## [2026.1103.00] - 2026-11-03

### Fixed

- **Linux binary refused on glibc 2.41 and newer**: the bundled libpython requested an
  executable stack, which those loaders refuse, so the binary failed at start-up with "cannot
  enable executable stack". The release build now clears that request on the interpreter before
  bundling and verifies the bundle contents. The v2026.1020.00 Linux binary bundled the same
  libpython (measured in its build log) and is likely affected.

## [2026.1102.00] - 2026-11-02

### Added

- **Per-type review windows**: an organization rule may declare `review_after_days`, read
  strictly (a boolean, a string, a float or a value below 1 is refused at load). The type of a
  note is the rule that governs it, resolved as for placement. A rule refuses unknown keys, so
  a server older than this release refuses a `VAULT.yaml` that declares the field: upgrade
  every server that serves the vault before adding it.
- **`freshness` in `recall`, `session_context` and `get_note`**: once the vault declares at
  least one window, each result, source and `get_note` read (full, map, metadata, section and
  chunk formats) carries a verdict, `fresh`, `stale`, `unverified`, `invalid` or
  `not_governed`, with the rule tag, the window, the parsed `last_verified` and its age in
  days. A missing date is `unverified`, never derived from `updated`; an unreadable or future
  date is `invalid` instead of an error, and only a parsed date is echoed back. A vault that
  declares no window gets no field at all, so a tight `session_context` keeps every source it
  had.
- **`datacron reorganize --freshness-by-type`**: lists the governed notes that are `stale`,
  `unverified` or `invalid` under their own rule's window, with the same verdict retrieval
  returns, as the optional `type_freshness` field of the JSON plan. Informative: the exit code
  is unchanged, and without the option the plan and its hash are unchanged.
- The `recall` and `session_context` tool descriptions ask the agent to re-verify a source that
  is not fresh before relying on it. Memory contract 1.3.0 carries the same re-verification
  guidance; four legacy bullets and one sentence that repeated another rule were folded away, so
  the Windsurf block leaves about 200 characters instead of 59. Installed copies read as outdated
  until `datacron protocol install` is rerun.
- **Runbook vault (`DATACRON_RUNBOOK_VAULT`, `datacron setup --runbook-vault`)**: one folder
  inside the served vault holds the runbooks, one `{slug}-runbook` sub-folder per project. It is
  optional: interactive setup and the Windows installer offer to choose it, a rerun keeps it,
  and without one runbooks go to `_runbooks` beside `_memory`, in the memory vault in Dual-Vault
  mode, whose `_runbooks` masks the documentation vault's as `_memory` does. It is the only
  place the runbook capture writes; the generic write tools never treat it as a write path. A
  folder outside the vault, or a memory-vault folder other than `_runbooks`, is refused by
  `setup`, and the server then logs a warning and does not offer the capture.
  `datacron migrate-memory` moves `_runbooks` with `_memory`.
- **Runbook template (`runbooks` in `VAULT.yaml`)**: templates name each file by role, find it by
  the pattern its stem matches, and carry every rendered word in their own language;
  `default_template` and `assignments` pick a runbook's template, `protected_paths` (empty by
  default) lists paths always refused, and `.git`, `confluence-source` and `confluence-updates`
  are always refused. Unknown keys are refused at startup; a vault without the block is unchanged.
- **`runbook_capture`** (standard profile, registered only when `runbooks` is declared and
  the runbook vault lies inside the served vault): files one durable fact (`error_fix`, `command`,
  `server`, `variable`, `contact`, `decision`, `fact`, `open_question`) in the runbook of the
  project the conversation is about, routed by role pattern to its file and section, with the
  neutral provenance mark
  `<measured|said|unverified> YYYY-MM-DD`. A present entry is skipped, a known symptom gets a
  dated update, a table row is replaced by its placeholder. It never adds frontmatter to a file
  without one, never writes `origin` or `confidence`, refuses a field that looks like a secret,
  journals every write through a writer confined to the runbook vault, and never runs git.
  With `create_runbook=true` a project without a runbook gets `<slug>-runbook/` from the
  template: the captured file, a titled skeleton file per other role and a README listing them.
  `dry_run` returns the plan; `request_id` makes a retry safe.
- **Runbook capture habit**: when `runbook_capture` is offered, the server instructions are the
  memory protocol block followed by one runbook paragraph and nothing else; otherwise they stay
  exactly the protocol block. The paragraph stays outside the memory contract and its hash,
  and no client rule file receives it. `session_context` with a `subject` naming one
  existing runbook adds `runbook: {path, language}`, attached after the sources are fitted and
  dropped when it does not fit.

### Changed

- **`create_note_ai` no longer stamps `last_verified` on an AI capture.** Without a supplied
  date, a note of origin `ai`, which covers every `remember` capture, is written without the
  key and reads as `unverified` under a review window: writing a note is not verifying it.
  Notes of origin `human` or `merged` still get the creation date, and a supplied date is
  written as before. The human library audit now lists such captures under review, which is
  what they are.

### Security

- `certifi` 2026.10.23, `opentelemetry-api` 1.45.1 and `setuptools` 84.2.1 in `uv.lock`, for
  PYSEC-2026-4320, CVE-2026-114603 and GHSA-xmj3-9gf7-h52w reported by `pip-audit`.

## [2026.1020.00] - 2026-10-20

### Added

- **Essential tool profile (`DATACRON_TOOL_PROFILE=essential`)**: registers 5 tools instead
  of 23 (`remember`, `recall`, `what_changed`, `get_note`, `get_health`) with a short
  server-instructions block that names only those tools. `standard` stays the default and
  registers exactly the existing 23 tools. An unknown value refuses to start. In read-only
  mode `remember` is not exposed. `datacron setup --tool-profile essential|standard` writes
  the variable into the client entry; a rerun that omits the option keeps it.
- **`remember`** (essential profile): saves a fact, decision or preference. `about` resolves to
  an exact note path or id, or to a registered subject (tag, last segment or alias) whose state
  note receives a dated entry under a single `Remembered` heading; an ambiguous, unknown or
  multi-state-note target is refused with the candidates. Without `about` it creates a note in
  the folder the organization rules declare for the kind. Built on `append_journal` and
  `create_note_ai`, with one compare-and-swap retry and `request_id` replay.
- **`recall`** (essential profile): full-text search grouped by note, returning a sandbox-wrapped
  excerpt of the best section per hit and the exact `get_note` arguments (`read_more`) to read it
  in full, bounded by `DATACRON_MAX_READ_RESPONSE_CHARS`.
- **`what_changed`** (essential profile): lists committed writes since an ISO-8601 date,
  timestamp or duration (`7d`, `12h`), grouped per note with summaries that hold no note body
  (the name of the heading touched may appear), and flags
  notes edited outside Datacron by comparing the index content hash with the last journaled
  write.
- **Companion Memory Inbox**: a new Companion view lists the journaled writes the vault scope
  admits, newest first, with filters (unreviewed only by default, note, tool, actor, period)
  through `GET /api/inbox`. `GET /api/inbox/diff` returns a unified diff over the exact history
  bytes, redacted as whole texts so a multi-line private key shows only as a marker, with
  `redacted_change_only` when only redacted content differs, a `created` shape for a creation and
  an `unavailable` shape when the stored text is gone. `POST /api/inbox/review` marks a change as
  reviewed in `.datacron/companion/review-state.json` beside the operation journal, under a file
  lock and a compare-and-swap on the file hash; marking works when writes are disabled.
  `POST /api/inbox/revert` restores the previous bytes through the `revert_note` path, indexed
  and journaled as `companion:local-operator`, refused when writes are disabled, after a stale
  `expected_hash`, for a creation, or when the earlier text is no longer stored. The migration
  cleanup-only check ignores the new `companion/` sidecar entry. `VaultWriter` gains
  `read_history_bytes`.

## [2026.1018.00] - 2026-10-18

### Added

- **Read response ceiling (`DATACRON_MAX_READ_RESPONSE_CHARS`)**: the complete serialized JSON
  response of `get_note` and `list_notes` is bounded (default `131072` characters, minimum
  `4096`), metadata, wrappers and escaping included. Listings may return fewer notes than
  requested and continue through `next_offset`; a chunk or map entry that cannot fit returns an
  explicit error instead of a shortened identity.
- **`get_note(format="metadata")`**: pages the sanitized frontmatter as a JSON string in
  `metadata_json` (`offset` / `limit` count characters). Inline metadata too large for the
  ceiling is replaced with empty fields and `metadata_truncated: true`.
- **Paginated `get_note(format="map")`**: `offset` / `limit` count heading entries, with
  `total` and `next_offset`.
- **Top-level `archive_tags:` in `.datacron/VAULT.yaml`**: when present, it takes precedence
  over `organization.tags.archive_tags` and the defaults.
- **Companion vault selection from the CLI**: `datacron companion --vault <path>` and
  `--memory-vault <path>` record the vaults in the Companion profile before launch.
- **`datacron config get/set --target companion`**: reads and writes the Companion profile under
  the same Compare-And-Swap contract as `VAULT.yaml`; `--vault` is accepted as an option
  alongside the positional path, and `--json/--text` selects the output (text by default).
- **`--memory-vault` on `ops inspect`, `ops repair`, `ops inspect-id` and `ops repair-id`**:
  the operation and identity tools inspect and repair a Dual-Vault memory sidecar.
- **Companion notes listing (`/api/notes`)**: bounded `limit` / `offset` listing of the
  configured vaults.

- **`datacron setup --single-vault`** (and `/SINGLEVAULT` in the Windows installer): returns a
  Dual-Vault install to Single-Vault by dropping `DATACRON_MEMORY_ROOT` from the client entries.
- **`datacron migrate-memory --cleanup-only`**: removes the source `.datacron/` and `_memory/` of
  an earlier migration after verifying every source memory note against the memory vault or the
  copy manifest, without copying anything; the Companion exposes it as "Remove the migrated
  source".
- **`datacron config set --reset-invalid`**: the only way to replace an invalid or unreadable
  `VAULT.yaml` (or Companion profile) with defaults plus the given values.
- **`--vault/-v` on `graph-health` and `compact-memory`** (positional path kept), and
  `--memory-vault` on `eval`.
- **Windows installer `/DISABLEWRITE`**: write access becomes a three-way choice
  (`/ENABLEWRITE`, `/DISABLEWRITE`, neither = keep the current setting).
- **`source_vault: "extra"` and `source_mount`**: notes read from a `DATACRON_EXTRA_READ_VAULTS`
  mount now say so in `list_notes`, `get_note`, search results and `session_context`.
- **`skipped_notes` in compaction reports**: notes whose frontmatter cannot be edited in place
  are reported and left untouched instead of stopping the run.

### Changed

- **Default archive tags**: `archive/compacted` and `archive/journal-digest` join
  `meta/archive` and `memory/archive`, so digests and compacted journal notes written by
  `compact-memory` are marked archived in every vault that does not declare its own list.
- **Daily log files**: the file logger switches to the new local day's file at midnight
  without renaming open files on Windows, appends to the same day's file after a restart, and
  prunes dated logs older than 14 days at startup and on date changes.
- **`compact-memory --apply` writes through the vault writer**: digests and compacted notes go
  through advisory locks, the operation journal and the history store, so a later MCP write no
  longer fails with a write conflict. Apply refuses read-only mode; when
  `DATACRON_WRITE_PATHS` is empty, the command allows `_memory` for its own run only. Digest
  source links read `[[<path>|<rel_path>]] (id: <ulid>)` and resolve; compacted notes also
  carry `memory/archive`; BOM, line endings and comma-separated scalar tags are preserved.
- **`datacron config set --target vault` merges partial values**: `--values-json` is applied
  over the current configuration, and every VAULT.yaml write keeps the keys it does not set
  (`vault_id`, `created`, `datacron_version`, `folders`, `organization`). A top-level
  `archive_tags` is written only when the vault already declares one or the list changes.
- **Graph health**: links into `_memory` count as cross-vault only when a dedicated memory vault
  is configured; links into `extra_read_vaults` mounts are reported as `extra:<prefix>`; a note
  whose only outgoing links are unresolved is no longer reported as an orphan.
- **`migrate-memory`**: refuses the home directory as either root, refuses symlinks and reparse
  points anywhere under `.datacron/` and `_memory/` before creating the destination, and, without
  `--keep-source`, removes the source `.datacron/` before `_memory/`.
- **Companion UI**: actions show a busy state and report errors; jump cards and search results
  are reachable from the keyboard (Enter and Space); controls carry ARIA labels, the active view
  is marked with `aria-current`, and the page language follows the selected locale.
- **Windows installer and setup wizard**: the installer passes `--no-write` when write tools are
  not requested; the wizard's first index honors the vault's archive tags and Dual-Vault
  settings.

- **Environment memory vault rule (CLI and Companion)**: `--memory-vault` (or the Companion
  memory field) always wins; `DATACRON_MEMORY_ROOT` is ignored, with a warning, when
  `DATACRON_VAULT_ROOT` names another vault; otherwise it applies, as in the MCP server. An
  explicit `--vault` that holds its own `.datacron/VAULT.yaml` while only `DATACRON_MEMORY_ROOT`
  is set is refused, so a command on another vault can no longer write into the configured
  memory vault.
- **`migrate-memory` defaults**: reconfigures the detected clients (`--client all --scope
  user`), keeps the source unless `--cleanup-source` is given, and keeps each client's current
  write setting unless `--enable-write/--no-write` is given. The migration holds the vault write
  lock, removes the source through an all-or-nothing tombstone, and can resume from a copy
  manifest. The Companion does the same, with confirmation before any cleanup.
- **VAULT.yaml and Companion profile writes**: a present but invalid file is refused instead of
  being reset to defaults; only the keys the caller changed are written over the existing
  content (defaults are never frozen into the file, removed keys stay removed); unknown keys are
  checked against the change only.
- **Setup reruns and the Windows installer**: a rerun on the same vault keeps its memory vault
  and read allowlist; a rerun on another vault never inherits the previous memory vault; a
  silent upgrade without `/MEMORYVAULT` reuses the recorded one only for the same vault; the
  write checkbox is pre-filled from the recorded choice.
- **Roots**: overlapping vault, memory and extra-mount roots are refused at startup with a
  one-line error; a mount prefix that masks a docs top-level folder, or a missing mount path,
  logs a warning.
- **Line model**: chunks, headings, sections, redaction windows and regex matches split lines on
  CR, LF and CRLF only, so U+2028, NEL, VT or FF no longer create lines or phantom headings
  (`CHUNKER_VERSION` 3: the index re-chunks once).
- **`search_regex`** ignores `.gitignore`/`.ignore` and searches dot files but not dot folders,
  like `search_text`.
- **Ranking**: archive detection uses the normalized tags (`#`-prefixed and inline tags included)
  and `status: superseded`/`historical`; BM25 ties are ordered by path; compacted notes also get
  `archived: true`.
- **Companion**: the language switch saves preferences only; index-changing actions are
  serialized; error messages follow the profile language; most panels are structured instead of
  raw JSON.

### Fixed

- **Dual-Vault organization manifests**: validation, planning and apply resolve `_memory/` and
  `.datacron/` against the memory vault and other paths against the docs vault, and a
  `_Memory/` spelling can no longer bypass Dual-Vault routing.
- **Regex search shadowing**: residual `<docs vault>/_memory` files, or files under a mounted
  prefix, no longer shadow the memory vault or the mount in `search_regex` results.
- **Companion request validation**: non-integer or out-of-range `limit`, `offset` and
  `older_than_days` return HTTP 400 instead of 500; a memory vault equal to the docs vault runs
  in Single-Vault mode; invalid `extra_read_vaults` prefixes are refused when the profile is
  saved and skipped at runtime; the migration updates the profile under its CAS hash.

- **Non-string frontmatter keys** (`2026: done`, a date, `true`) no longer make `search_text`
  and `list_notes` fail for the whole vault; the note keeps its string keys and its id, and
  writes to it are refused with a clear error.
- **Recreating a note** at a path whose journalled version was deleted outside Datacron, or
  moved by an organization manifest, is no longer refused forever.
- **`_Memory/...` spellings** are written to the canonical `_memory` folder, so bytes, journal
  and reader agree on case-sensitive filesystems.
- **compact-memory** edits only the frontmatter keys it sets; times, versions, leading zeros,
  comments and key order survive.
- **Directory links inside the vault** are no longer listed twice or able to fail `list_notes`;
  a note vanishing during a sweep no longer aborts it.
- **Repair after a mass touch** (git checkout, sync) commits once per batch instead of once per
  note (28.9 s to 4.2 s on 3000 notes); long reads no longer hold the index lock against
  another Datacron process.
- **Companion**: the VAULT.yaml save uses the hash the edit was based on (a concurrent edit is
  a conflict, not an overwrite); the regex folder filter matches the folder.
- **Minor**: `.MD` notes are writable; invalid `last_verified` refused on creation; a held lock
  returns `vault_lock_busy` (retryable); `get_backlinks` truncation is exact; drive-root vault
  paths in installer shortcuts; the Companion shortcut opens the configured vault.

### Security

- **Companion server**: an empty `Host` header is refused, HTML responses carry a
  `Content-Security-Policy`, and HTTP 500 responses hide internal details, which go to the log.
- **Companion data exposure**: `/api/history` lists only operations on admitted notes, and
  secret-bearing paths and values are redacted in history, graph health and compaction reports.
- **Linked configuration paths**: VAULT.yaml writes refuse a symlinked or reparse-point file or
  parent chain.
- **Search highlighting** no longer lets the matched word inside an injection phrase bypass
  the escape, and `get_note` pages are checked across page boundaries.
- **Journal parameters** returned by `audit_query` and `get_note_history` go through the
  injection escape; ripgrep diagnostics no longer expose absolute host paths.
- **Writer link checks** run on the path as written, before it is resolved or any folder is
  created; a padded path spelling can no longer follow a junction.
- **Companion server**: per-response CSP nonce and `form-action 'self'`, request socket timeout,
  non-numeric `Content-Length` refused.
- **Uninstall** removes the `DATACRON_WRITE_PATHS` user variable the installer created.

## [2026.1016.00] - 2026-10-16

### Added

- **Windows Setup Wizard Dual-Vault Support (`Datacron-Setup.exe`)**: added Single-Vault vs
  Dual-Vault explanation and an optional second directory picker (`Memory Vault`) on the
  installer vault page (English and French), `/MEMORYVAULT=<path>` silent-install parameter,
  `MemoryVaultRoot` registry persistence, `--memory-vault` pass-through to `datacron.exe setup`
  and Start Menu shortcuts, and updated EN/FR documentation (`docs/en/setup.md`,
  `docs/fr/setup.md`, `docs/en/installation-windows.md`, `docs/fr/installation-windows.md`,
  `docs/en/user-guide.md`, `docs/fr/user-guide.md`).

## [2026.1015.00] - 2026-10-15

### Added

- **Datacron Companion (`datacron companion`)**: local graphical control panel (`127.0.0.1` with
  session-token CSRF and Host/Origin protection) featuring a Dracula high-contrast dark theme
  (verified against WCAG 2.1 AA contrast ratios), 7 operational views (Dashboard, Vaults &
  Topology, Search & Preview, Graph & Compaction, MCP Clients, History & Audit, Settings),
  live FR/EN language switching, and a Windows Start Menu shortcut (`Datacron Companion`).
- **Atomic Dual-Vault Migration (`datacron migrate-memory`) & Multi-Vault Read Mounts
  (`DATACRON_EXTRA_READ_VAULTS`)**: atomic migration of `.datacron/` and `_memory/` from an
  existing single vault into a dedicated memory vault with SHA-256 verification and index rebuild,
  plus read-only secondary vault mounts (`prefix=path`) and MCP response provenance metadata
  (`source_vault`, `writable`) on `get_note`, `list_notes`, `search_text`, and `search_regex`.
- **Graph Health & Link Integrity (`datacron graph-health`)**: full-vault and cross-vault analysis
  reporting broken wikilinks, non-journal orphan notes, high-centrality hub notes, and cross-vault
  wikilinks in human or `--json` output.
- **Smart Memory Compaction (`datacron compact-memory`)**: consolidates aged `_memory/journal/`
  notes into monthly archive digests (`_memory/archive/journal-YYYY-MM.md`) with backlink
  preservation, `status: archived` frontmatter stamping, and `--dry-run` / `--apply` modes.
- **Versioned Configuration CAS Contract (`datacron config get` / `datacron config set`)**:
  Compare-And-Swap (`--expected-hash`, `--expect-absent`) contract for `.datacron/VAULT.yaml` and
  `companion.json` with deterministic CLI exit codes (`0`, `1`, `2`, `6`, `9`).
- Dual-Vault support (`DATACRON_MEMORY_ROOT` / `datacron setup --memory-vault PATH`): store the
  `.datacron/` sidecar (`VAULT.yaml`, FTS5 index, operation log, history snapshots, integrity
  scrubber state) and the `_memory/` subtree in a dedicated memory vault while keeping the user
  documentation vault (`DATACRON_VAULT_ROOT`) free of `.datacron/` and `_memory/`. Residual
  `_memory/` or `.datacron/` directories in the documentation vault are masked automatically,
  while explicit documentation subfolders can still be allowlisted in `DATACRON_WRITE_PATHS`.
- Lightweight zero-dependency localization helper (`datacron.i18n`) with English (`en.json`) and
  French (`fr.json`) catalogs for library workbench, CLI help, evaluation reports, configuration
  validation, Companion UI, and MCP guidance strings.

### Changed

- Re-enabled Ruff rules `PLR2004` (magic value comparison), `PLR0915` (too many statements), and
  `S101` (assert usage) across `src/` and `scripts/`, extracting named constants and centralizing
  shared validation helpers (`WINDOWS_RESERVED_NAMES`, `CANONICAL_ULID_PATTERN`,
  `assert_unique_yaml_mapping_keys`, `assert_finite_yaml_values`, `is_link_stat`).
- Added an indexed `chunk_lookup` SQLite table alongside `chunks_fts` so chunk deletions,
  per-note chunk queries, and wikilink scans use B-tree lookups instead of full FTS5 table scans.
- Cached indexed contradiction candidate discovery across calls for the same index generation and
  reused `ReliabilityScan` content hashes and mtimes in `get_health` to avoid duplicate full-vault
  reads.

### Security

- Upgraded `mcp` floor and lockfile pin to `>=2.3.0` (`2.3.0`) to remediate `CVE-2026-59951`.

### Fixed

- Unified Windows reparse-point checks via `is_link_stat` so OneDrive Files On-Demand cloud
  placeholders are not rejected as symlinks while genuine symlinks and junctions remain blocked.
- Enforced an explicit `asyncio.timeout` and guaranteed subprocess cleanup around `ripgrep`
  invocations, and extended ReDoS heuristics (`has_catastrophic_regex_shape`) to reject nested
  quantified groups and backreferences in both fallback and `ripgrep` regex paths.
- Enabled SQLite `busy_timeout` and an `asyncio.Lock` around write transactions in `FTS5Store`,
  switched `ulids.json` persistence to `atomic_durable_write`, cached operation log reads outside
  the recovery loop, applied `redact_value` to persisted operation parameters, re-verified target
  directory chains under the vault write lock after `mkdir`, and checked `.datacron-backup` paths
  for symlinks before writing installer backups.

## [2026.1001.00] - 2026-10-01

This release makes each subject's state note the place a session meets first. A vault measured
on 2026-09-30 had drifted by 67 organization deviations in 17 days while its own report was
never run, and the largest subject's state note had become a journal missing its latest
decision. Datacron now shows the state note where sessions read and write a subject, and says
how far behind it is.

Upgrade notes:

- The new `session_context` and `create_note_ai` fields appear only in a vault that declares an
  `organization.tags` policy with registered subjects; other vaults see no change.
- The memory protocol contract moves to `1.2.0`. Refresh each installed client block with
  `datacron protocol install` so clients read the new sentence.
- No reindex is needed: the subject lookup reads columns the index already keeps.
- `get_health` reports fewer `broken_wikilinks` on a vault that links notes by vault path. The
  status does not move on that account: a link classified `nonexistent` never blocked `healthy`.

### Added

- `session_context(subject=...)` loads the state note of a registered subject first, whatever
  the domain filter, and reports it in a new `subject_state` field with the number of subject
  notes dated after its `last_verified`. A subject resolves by its registered tag, the tag's
  last segment or an alias; an ambiguous or unknown subject keeps the plain search.
- `create_note_ai` answers a creation with an `organization` object: the folder the vault's
  rule expects when the note is elsewhere, and for a note of a registered subject, its state
  notes, whether the new note links one of them, and a reminder to fold the change into it.
  It never refuses a write.

### Changed

- Memory protocol contract `1.2.0`: a state note is a runbook, not a journal, and each durable
  change is also folded into it as a dated line linking the evidence note. The duplicate
  selector sentence of the `patch_note_preamble` line is removed so the installed block keeps
  its size; the same rule stays in the contract's write-safety paragraph. Refresh installed
  client blocks with `datacron protocol install`.

### Fixed

- `get_health` no longer reports a wikilink that names its note by vault path, or with the
  `.md` suffix, as broken. The reader already resolved those forms for `get_backlinks`; the
  read-only scan stopped after the title, stem and alias tiers. On a live vault of 4410 notes,
  672 of 688 reported broken links were such paths to existing notes, which hid the 16 real
  ones.
- `datacron reindex` on Windows names the running servers again when one opens the index
  during the rebuild. The swap fails with `ERROR_ACCESS_DENIED`, not a sharing violation,
  when a SQLite connection holds the destination, so the actionable message only covered the
  up-front check and a 14-minute rebuild ended in a raw traceback. The swap now asks the same
  exclusive-open probe as the up-front check; a read-only attribute or denied ACL is still
  re-raised as it came.

### Security

- The locked `pyjwt` moves from 2.13.0 to 2.15.0. Eleven advisories published after the last
  release (CVE-2026-101917 and CVE-2026-102265 to CVE-2026-102274) name 2.14.0 as fixed, and
  CVE-2026-101918 names 2.15.0. It is a transitive dependency of `mcp[crypto]`, so only the
  lockfile changes, and it moves to the exact version the advisories name rather than to the
  newest release. The dependency scan turned red on unchanged code.

## [2026.0926.00] - 2026-09-26

This release closes the third audit in a row. Its four most serious findings were silent: write
tools could edit notes in excluded folders, frontmatter edits could rewrite keys nobody asked to
change, one journal append could erase a note's id, and a single note edited in another editor
could turn every search into an internal error. Each fix was also reviewed against the others
before merge, which caught five regressions the fixes themselves had introduced.

Upgrade notes:

- The index now records the version of the chunker. The first `datacron index`, or the first
  search after the upgrade, reads every note once and rewrites only the notes whose chunks
  changed.
- `patch_note_section` now refuses a section that has subsections, and the section tools refuse
  content that would open a code fence or HTML block without closing it. Both refusals name
  what to do instead.
- A frontmatter edit that cannot keep the other keys byte for byte is now refused instead of
  rewritten, for example when the edited key carries a YAML anchor.
- `append_journal` on a heading with subsections now writes before the first subsection, not
  inside the last one.
- `datacron setup` keeps the existing write and read-only settings unless `--no-write` or
  `--no-read-only` is given, and the interactive prompts default to the current setting.
- `get_follow_up` applies the configured redaction policy like the other read tools.

### Added

- `datacron setup --no-write` and `--no-read-only` remove an existing write allowlist or
  read-only mode from the client configs. Without either form, a rerun keeps what each config
  already holds, as before. In interactive setup, the write and read-only prompts default to
  the setting this vault's existing client entry holds, so pressing Enter keeps it; only an
  explicit answer changes it.

### Changed

- The macOS release binary is now backed by a macOS leg in the CI test matrix.
- The CI tools that were fetched at their latest version are pinned: twine, pip-audit, and the
  Chocolatey packages for Inno Setup and ripgrep.
- Pull requests are refused when a commit message credits a code assistant (a co-author
  trailer or a "Generated with" footer), through a new `release_preflight.py attribution`
  phase. History is not rewritten.
- The licence header guard covers every tracked Python, YAML, TOML, shell, PowerShell, batch
  and Inno Setup file instead of `src/` only; 45 files with a truncated header and 5 empty
  package markers now carry the whole header.
- The typography guard also refuses the figure space, zero width joiners and the word joiner,
  scans SVG files as text, and holds the changelog and release notes to ASCII plus French
  accented letters.
- The `.githooks/pre-push` hook, tracked but never wired and calling a bare `python`, is
  removed; CI is the gate.
- The Windsurf global rules limit (6000 characters, of which the protocol block takes about
  5900) is documented in the FAQ and the Windows installation guide, with how to free space.
- `search_regex` documents that both of its paths search note bodies only: a match inside
  frontmatter is not returned.

### Fixed

- The declared dependency floors were below what the code needs: `pydantic-settings>=2.2`
  could not import `NoDecode` (added in 2.7), and `typer>=0.12` crashed on every command. The
  floors are now `pydantic-settings>=2.7` and `typer>=0.16`, and `click>=8.2` is declared
  because the CLI imports it directly. A new CI job installs every direct dependency at its
  floor (`--resolution lowest-direct`) and runs a smoke test and a test subset there.
- The release script tagged the version bump commit and asked for that tag to be pushed after
  the merge, while the last three releases were tagged on the merge commit of the release pull
  request. `release.bat` no longer creates the tag: it prints the post-merge commands, and a
  new `release_preflight.py merged` phase checks that the tag points at origin main's tip and
  that the tip contains the version bump. `bump_version.py` prints the same steps.
- The Windows release build picked the Inno Setup compiler by sorting folder names as text,
  so `Inno Setup 10` would lose to `Inno Setup 7`. It now compares the parsed version.
- Documentation fixes: a script message named `datacron index --rebuild` instead of
  `datacron reindex`; a source comment pointed to a design note that is not in the repository;
  the architecture pages cited a README section that does not exist (it is "Privacy and
  security"); three pages carried their translation link at the bottom instead of under the
  title.
- `prepare_follow_up` scanned the whole source note for secret-shaped text, whatever the
  redaction policy, so an ordinary meeting line the record did not even quote ("We moved to
  token-based authentication.", "Password: reset via the helpdesk portal.") refused every
  record citing that meeting, with a message that named nothing. Only the persisted fields
  are checked now, only when retrieval redaction is on, and the refusal carries the code
  `follow_up_sensitive_content`, the field name and a next action. `get_follow_up` applies
  the same policy to its own redaction.
- `prepare_follow_up` accepted records that contradict themselves: a due date before the
  event date, an event date centuries ahead, a note cited as its own evidence, and a
  one-character excerpt. These are refused now (the excerpt needs 20 non-blank characters,
  the event date may be at most one day ahead of today in UTC), and every validation refusal,
  including too many records in one call, carries a code and a next action.
- One stray file in a recovery directory stopped the server. A `desktop.ini`, `.DS_Store`
  or sync-conflict copy in `.datacron/oplog/pending` or the organization batch directories
  aborted startup, so the client saw no tool at all, and failed every write with an opaque
  internal error. Shell metadata (`desktop.ini`, `.DS_Store`, `Thumbs.db`, AppleDouble
  `._*`) is now ignored. Any other entry, including a pending manifest whose name does not
  match its content, lets startup finish with reads available, refuses writes with a
  `recovery_required` error naming the entry, and is listed in `get_health`
  (`recovery.unexpected_entries`) and by `datacron ops inspect`, which no longer stops at
  the first one.
- A torn `ulids.json` emptied the index. Every note without a frontmatter id failed to
  resolve its identity with a JSON error, and reconcile took that for an undecodable note
  and purged its rows: three notes out of four disappeared from search. A damaged identity
  sidecar now raises its own error, logged once per read with the sidecar path, and the
  notes it affects keep their rows and are reported as unreadable.
- A frontmatter date that does not exist, such as `created: 2024-02-30`, made the note
  unreadable: PyYAML reports it with a plain `ValueError`, which escaped the handling of
  malformed frontmatter. The note is now read with empty metadata like any other malformed
  frontmatter, so it stays indexed, searchable and listed. A write to such a note, such as
  `append_journal` or `set_frontmatter`, is refused with a typed `FrontmatterError` and
  leaves the note untouched, and the write tools' check for an ambiguous leading block no
  longer leaks the same `ValueError`.
- The guidance for a keyed write that was committed and then reverted could not succeed.
  The request fingerprint includes `expected_hash`, so a write first made without one cannot
  be replayed with one, yet both the writer's refusal and `get_write_progress` said to do
  exactly that. The writer now says to write again under a new `request_id`, and
  `get_write_progress` answers `retry_with_new_request_id_and_expected_hash` unless the
  caller supplies an original `expected_hash` that an identical replay can still satisfy.
- A kill or a power loss in the middle of an operation-log append left the log ending
  mid-line: startup succeeded and every write then failed with an internal error, with no
  command to repair it. Recovery now cuts a final fragment that is not valid JSON back to
  the last complete record, under the journal lock, and saves the cut bytes next to the log
  as `operations.jsonl.torn-<timestamp>`. A complete record that only lost its newline is
  never cut.
- `patch_note_section` silently deleted the subsections of an H2-H6 target: the replaced span
  runs to the next heading of the same or a shallower level, and only level 1 was guarded. It
  now refuses, at every level, a section that contains subsections, with the error code
  `section_has_subsections`, the list of those subsections (level and occurrence included,
  redacted like heading suggestions) and a next action: patch a subsection, or delete it
  explicitly first.
- `append_journal` filed an entry under the last subsection of the target heading, because it
  inserted at the end of the whole subtree. The entry now goes at the end of the heading's own
  content, before its first subsection.
- `patch_note_section`, `append_journal` and `patch_note_preamble` did not check the note after
  splicing: content that left a code fence or an HTML comment open turned every later heading
  into code, and each later `append_journal` then created an invisible duplicate section. The
  result must now keep the heading sequence outside the edited span, and the inserted content
  must close every fence and HTML block it opens; otherwise the write is refused with
  `section_structure_changed`.
- `append_journal` did not find a heading whose text looks like Markdown markup, such as
  `## \*draft\* notes`, and created a duplicate section on every call, while
  `patch_note_section` matched the same selector. The exact parsed text is now tried first,
  and the rendered form of the selector only on a miss.
- Only HTML comments were masked from the heading model. Headings inside the other CommonMark
  HTML blocks that end on a fixed marker (`<pre>`, `<script>`, `<style>`, `<textarea>`,
  processing instructions, declarations and CDATA) counted as sections, so
  `move_note_section` could carry a heading out of a `<pre>` block and leave an orphan opener
  that swallowed the next section. They are now masked like comments; an unclosed block still
  masks nothing.
- The write tools refused a Windows reserved device name (`projects/Con.md`) and a colon
  (`Meetings/10:30 standup.md`) on every platform, although Linux and macOS store and read
  such notes. Both rules now apply on Windows only, like the trailing dot and space rule;
  the hidden folder rule still applies everywhere.
- Frontmatter kept as written, for every edit this time: when the key-by-key edit gave up,
  the whole block was still re-dumped through PyYAML, so `14:30`, `01234`, `NO` and `1.10`
  came back as `870`, `668`, `false` and `1.1` and comments went. That happened on every
  edit of a block list (the style `create_note_ai` writes), on removing a key such as
  `set_frontmatter(rejected=[])`, and on every body edit of a note holding a YAML anchor
  anywhere in its header. Block lists and key removal are now edited in place, untouched
  keys keep their bytes, and an edit that cannot be made precisely (an anchor or alias on
  the edited key) is refused with the `frontmatter_edit_refused` code; the header is never
  re-dumped.
- A note whose last byte was its closing `---` had the new body glued to it
  (`---## Log`) by `append_journal`, and lost its id, title and tags while the tool
  reported success. The line break is restored and the whole written note is now checked
  to read back with the expected metadata.
- A note with an empty frontmatter value such as `updated:` (a common Obsidian template),
  or with a block scalar (`|`, `>-`), could not be written by any section tool or by
  `set_frontmatter`: the value splice broke the header and the parser error escaped. Such a
  value is now replaced whole.
- A note opening with a `---` that is never closed lost its leading and trailing whitespace
  and its final newline on the first section edit.
- An organization manifest could name a replace target or a move source with a file name
  spelled in another case than on disk. On a case-insensitive filesystem it validated and
  committed, then answered `committed_report_mismatch` on every retry. Only the folders were
  compared; the file name now is too, and the manifest is refused with `target_case_mismatch`.
- Organization manifests, batches, the planner and the tag-policy scope check folded path
  case only when running on Windows. The default macOS filesystem is case-insensitive too, so
  there two spellings of one note were treated as two paths. Whether the vault's volume folds
  case is now probed on the volume itself, once per vault root.
- `validate` on an organization manifest never looked at its committed receipt. After the move
  was undone by hand it validated again with the same token, and `apply` then answered
  `recovery_required`, telling the operator to stop writers over a vault that was not corrupt.
  `validate` now reports `already_committed`, and a committed manifest whose notes changed since
  is refused in both modes with `manifest_already_committed_state_diverged`, which says no
  recovery is needed.
- Rerunning `datacron setup` without `--read-only` printed "read-only: no" while the client
  config kept `DATACRON_READ_ONLY=true`, and the same for the write allowlist: the summary showed
  what was asked, not what was written. It now shows the merged settings. Setting up another
  vault also dropped nothing: preserved write paths kept pointing into the old vault, and are
  now removed when they lie outside the new one.
- Offline library link checks read wikilinks as URLs: `[[Project: Alpha]]` counted as an
  external link, a broken `[[Missing: thing]]` was never reported, and `[[What is X?]]` was
  looked up without its question mark. Wikilink names are now matched literally.
- `datacron setup` exited 0 with "setup complete" when the Claude Desktop config could not be
  written, or when the server command could not be resolved for `--client all`. Both now fail
  the setup with exit code 1.
- `datacron protocol status` crashed with a traceback on an instruction file holding the
  protocol markers twice. That file is now reported as `invalid`.
- `datacron status`, `index` and `reindex` crashed with a raw parser or validation traceback on
  a malformed `VAULT.yaml`; they now exit 2 with a message that names the problem without
  echoing the offending value. `datacron setup` refuses such a vault instead of reporting
  success.
- One note edited outside Datacron (Obsidian, a sync client) inside the 30 s repair window
  made `search_text`, `search_regex` and `get_backlinks` fail with `internal_error` whenever
  that note ranked, and a read-only server kept failing until `datacron index`. A hit whose
  indexed chunk no longer matches the note on disk is now dropped while the others are
  returned, and the next read refreshes that note at once, even when its mtime or hash did
  not move. When every hit was stale the read answers with the retryable code
  `search_index_stale`. A note whose frontmatter the reader refuses after indexing (a date
  out of range) is dropped the same way instead of failing the read.
- Notes whose chunks this release computes differently kept their old chunks after an
  upgrade, because their bytes, mtime and hash had not moved, and `datacron index` skipped
  them. The index now records the chunker version that wrote it; the first `datacron index`
  or read repair after an upgrade re-chunks every note once and rewrites only those whose
  chunks changed.
- `search_regex` skipped notes with an upper-case extension such as `Upper.MD`, which the
  vault reader indexes and `search_text` finds: the ripgrep file type was case-sensitive.
- The secret detector took 45 s on a 96 KB run such as `token_token_...`, and the URL
  userinfo detector grew the same way on `a-a-a-...`: both restarted a scan at every
  separator. Both are linear again, with every detection kept.
- A list item such as ``- ```git log``` shows history`` was read as a code fence opener,
  so every wikilink after it in the chunk was missing from the backlinks. A backtick fence
  whose info string holds a backtick is inline code, as in CommonMark.
- `get_note` with `format=map` failed on a note with a heading inside an HTML comment, or
  reported that heading with a wrong level and a path `get_note` then refused. The chunker
  now shares the heading model of the map and the write tools.
- `get_backlinks` admitted every note any wikilink in the vault named, not only the source
  notes: 5.7 s at 3000 notes, now 2.9 s, with half the admission checks.
- Chunking a long list or paragraph rescanned the whole block for every segment, which was
  quadratic in the block length.
- A table wikilink with an escaped pipe, `[[Target\|label]]`, was recorded with the target
  `Target\`, so the note was missing from the backlinks of `Target`.
- `search_regex` validated every pattern with Python's `re`, so ripgrep syntax such as
  `\p{Lu}\w+` was refused on the ripgrep path. Python now judges only the patterns it runs,
  on the indexed fallback; ripgrep reports its own parse errors.
- `get_note` with an unknown ULID walked the whole vault on every call (2.7 s at 5000 notes).
  An ID the walk did not find is now remembered for the repair interval; any other ID
  still walks, so a note written since the last sweep is still found.
- The first index-backed call on a cold index resolved each note path about thirteen times;
  it now resolves it about seven times (2000 notes: 16.5 s to 14.2 s).

### Security

- `get_follow_up` returned the stored `summary` (up to 4000 characters) and `identity_basis`
  bare, with only the control-token escape, and stripped the envelope older entries were
  stored with, so vault text reached later sessions as plain instructions. Both now come back
  inside a `vault_content` envelope, like `source_excerpt`.
- Note writes checked confinement only, never note admission. Every write tool created,
  appended to, patched or reverted a note under an `excluded_folders` folder or with an
  `excluded_files` name, although no read would ever serve it, and `patch_note_section` with
  a wrong heading answered with that excluded note's headings. A junction or symlink inside
  the vault also carried a write into an excluded folder. Every write now passes the read
  admission on both the given and the resolved path before the note is opened, refuses a
  path crossing a symlink or junction below the vault root (a OneDrive cloud placeholder
  is not a link and stays writable), and refuses identically whether the note exists or
  not.
- `audit_query` and `get_note_history` returned the path, the heading and the restore
  availability of writes to excluded notes: journal records were filtered by confinement
  only. Records naming a Markdown note are now filtered by note admission, as the security
  boundary document says. Recovery state keeps every record, so a blocked operation on a
  sidecar or an excluded note still makes `get_health` degraded.
- `excluded_folders` and `excluded_files` entries holding a path separator, such as
  `Clients/Confidential`, `Private/` or `sub/blocked.md`, were accepted and excluded nothing,
  because matching is per path component. A trailing separator is now dropped, and any
  other separator is refused at startup with an error naming the entry.
- On Windows, a colon in a read path opened an NTFS alternate data stream: `get_note` served
  `a.md:evil.md`, and `blocked.md:x.md` read a stream of an excluded file. A colon in any
  path component is now refused on Windows.
- A path refused by confinement was reported with the absolute host path and every allowed
  root, user name included. The MCP client now gets the vault-relative path it sent; the
  resolved path is only logged locally.
- `audit_query` and `get_note_history` redacted the note path only: an organization move
  kept a secret-shaped source path in `parameters.source_rel_path`. Every string in the
  parameters is now redacted.
- A `search_text` query had no size bound: 50 000 terms held the shared index connection for
  seconds and the echoed query escaped the result budget. A query is now refused above 2048
  characters or 64 terms, with the code `search_query_too_large`, and is not echoed back.

## [2026.0924.00] - 2026-09-24

This release closes an audit run two days after the previous one. About one finding in five
had been introduced by the fixes of that previous pass.

### Security

- `apply_organization_manifest` echoed the contents of the file it was pointed at when that
  file failed validation: the error carried every rejected value, unredacted, into the tool
  result and the audit log. The manifest path may name any JSON file outside the vault, so a
  credentials file came back verbatim. Manifest, `VAULT.yaml` payload and strict note parsing
  errors now report the location and the rule only (#110).
- The secret detector missed common labelled shapes: a quoted key (`"password": "x"`), a
  compound key (`DB_PASSWORD=`, `GITHUB_TOKEN=`, `AWS_SECRET_ACCESS_KEY=`, `secret_key:`),
  the French labels `mot de passe` and `mdp`, Basic credentials, a password in URL userinfo,
  PGP private key blocks, and GitHub fine-grained, GitLab, Slack, Stripe, Google API and JWT
  tokens. They are now redacted; ordinary keys such as `max_tokens` are kept (#117).
- Settings were also read from a `.env` file in the working directory, which for a stdio
  server is whatever folder the client opened: a cloned repository could turn redaction off
  or move the log directory. No `.env` file is read any more; set `DATACRON_*` variables in
  the client configuration instead (#117).
- `audit_query` and `get_note_history` returned note paths in full while search redacted a
  secret-shaped path; they redact it too now (#120).
- Rewriting a client config on Linux or macOS dropped its permission bits, so a private
  `~/.claude.json` became readable by other local users. The mode of the replaced file is
  now kept (#118).

### Fixed

- Content loss in section edits: an HTML comment opener quoted in the middle of a line,
  such as `<!--` in inline code, hid every heading up to the next `-->`, so
  `patch_note_section` and `delete_note_section` replaced or removed the hidden sections
  while reporting success. Only a line-leading opener starts a comment now (#109).
- Frontmatter kept as written: every body or field edit re-serialized the whole block, which
  dropped comments and let YAML 1.1 rewrite typed values (`14:30` became `870`, `1.10` became
  `1.1`, `NO` became `false`). Only the keys that change are edited now, and the result is
  verified by parsing it back (#114).
- A note with classic Mac line endings (CR only) lost its id, title and tags on its first
  body edit. Such a frontmatter block is refused like any other ambiguous one (#113).
- One note re-saved in a legacy encoding broke `list_notes`, search and the index rebuild
  for the whole vault, and no pass ever healed it. Its index rows are dropped and the other
  tools carry on (#111).
- An organization manifest that passed validation could fail after its pending receipt was
  published, leaving every write in the vault refused until an offline repair. Two ordinary
  inputs reached it: any note over 2 MB, and a stale `ulids.json` entry. The stage is now
  checked before anything is published (#112).
- `search_regex` could hang when ripgrep reported many unreadable files, `$` never matched
  in CRLF notes, and a note holding a stray NUL byte was invisible to it (#115, #120).
- `group_by_note` could return a single note when several matched, with no truncation flag
  (#115).
- `get_backlinks` missed path-style and `.md` wikilinks (`[[folder/note]]`, `[[note.md]]`),
  and dropped the links that followed a fence opened on a list item or a chunk cut inside a
  fence (#115).
- A heading written with inline Markdown, or one whose text starts with `#` (`#1 Priorities`),
  was duplicated by `append_journal` on every call or refused by `rename_note_section`
  (#116).
- Note write tools accepted paths the reader never admits (`.datacron/`, `.obsidian/`), a
  colon naming an NTFS stream, and Windows reserved names; the note was then unreadable, or
  a stray temporary file was left behind (#117).
- A backward clock step with two servers on one vault made a successful write report a
  failure and then blocked every write (#119).
- On Linux and macOS, notes in a folder whose name ends in a dot or a space vanished from
  every listing, and a symlinked note made every index-backed tool fail for the whole vault
  (#119).
- A manifest target whose folder was spelled unlike the disk committed and then reported
  `committed_report_mismatch` on every retry, and a created note could take over the
  `[[title]]` link of an untouched note. Both are refused at validation (#119).
- Re-running setup, as the Windows installer does on every upgrade, removed write access and
  every other key of the existing Datacron entry; a second run overwrote the backup of the
  comments the first had dropped; a symlinked client config was replaced by a regular file;
  a failed client registration still exited 0; and the installer wrote client configs into
  the vault. All five are fixed (#118).
- A tag filter written with its leading `#` matched no note, `datacron status` named a log
  file that is never written, and `setup --client claude-code` ended in a traceback when
  `datacron-mcp` could not be found (#120).

### Changed

- The Windows installer registers MCP clients at user scope only. Uninstall still removes
  project-scope entries left by earlier releases (#118).
- CI runs with a read-only token, the release build finds whichever Inno Setup version is
  installed, and `packaging/` is linted and type-checked with the rest of the code (#121).

## [2026.0921.00] - 2026-09-21

### Security

- A section heading is vault-controlled metadata, and `contradiction_scan` returned it
  unescaped. `header_path` on a candidate's source and target was the one metadata string in
  that payload that did not go through the sanitizer, so a hostile heading reached the client
  verbatim. Fixed on 2026-09-15 and recorded here now: a security fix that is not in the
  changelog is one nobody downstream can act on.
- The locked `anyio` moves from 4.14.1 to 4.14.2, the release named as fixed by
  CVE-2026-63374, CVE-2026-64847 and CVE-2026-63349. It is a transitive dependency, so only
  the lockfile changes and it moves to the exact version the advisories name rather than to
  the newest release, which keeps an urgent fix separable from a deliberate dependency
  refresh. The dependency scan went from green to red between two runs on unchanged code,
  because the advisories were published in between.

### Added

- `apply_organization_manifest` reports the progress of its post-commit reindex as MCP
  progress notifications, at most one every half second. That reindex runs ungated over
  every note in the vault, and without progress a client cannot tell a slow apply from a
  hung one: an apply of about twenty moves outlasted the tool timeout and was reported as a
  failure even when it had committed, leaving the reconcile unfinished. A notification that
  cannot be delivered is logged and dropped rather than failing a committed write.

### Changed

- The derivation that gives a note without frontmatter its identity lives in one place. The
  same two lines, salt and digest width included, were copied into the vault scan that mints
  and persists the id, the recovery path that reconstructs it, and the organization projection
  that plans moves against it. Nothing linked them and no test asserted they agreed, so
  changing one would have had the scanner and the manifest disagree about which note is which,
  and a planned move applied against an identity the index does not hold.
- One scoped enumeration of the vault decides each note's admission once, not twice. The
  filter that every walk passes through resolved the path it was handed, then resolved the
  vault-relative spelling of the same file to compare the two. A realpath resolves to itself,
  so once the pair agrees the second resolution can only return the path already in hand: the
  two admission checks then read the same components and the liveness check the same file.
  The pair a walk produces always agrees, because the walk derives one side from the other by
  the same expression this compares against. Agreeing means the identical string and not an
  equivalent one: normalising the two sides towards each other would make the proof
  platform-dependent, since a backslash separates components on Windows and names a file
  everywhere else. A pair that disagrees is not assumed to be anything and goes through the
  full two-sided comparison, so a delegate answering with a path and an unrelated spelling of
  some other note is refused exactly as before; a test removes the equality guard and shows
  that refusal disappearing. Measured on 4000 notes: `note_paths` 665 to 342 microseconds per
  note, `stat_notes` 684 to 434, which is about five seconds off a cold sweep of twenty
  thousand.
- `VaultScope` gained `admits_walked_note`. The protocol is `runtime_checkable`, so a scope
  injected by an embedder and written against the previous protocol no longer satisfies it
  and raises when an index sweep reaches the new method. Implementations must add it;
  delegating to the pair of calls it replaced, `authorize_path` and
  `authorize_note_rel_path`, reproduces the previous behaviour exactly.
- A page of `list_notes` costs the page, not the whole index. Deciding admission resolves a
  path and stats it, about 340 microseconds each measured, and it ran over every indexed path
  so that `total` could count the admitted ones: close to seven seconds on a vault of twenty
  thousand, spent on paths the caller never asked for. It never had to be. The read repair
  walks the whole vault immediately before, and `ScopedVaultReader.stat_notes` returns only
  the paths that passed this exact admission, so the sweep was buying an answer already in
  hand. That walk is now published and reused as a positive cache: membership proves
  admission, absence proves nothing and is still checked, so a note a targeted write indexed
  after the sweep is still counted. Measured on 4000 notes, one page of twenty: 1537 ms to
  65 ms, with the same `total`. The same walk is also handed to `reconcile` instead of being
  performed twice per sweep. What this gets wrong, for at most `repair_min_interval_seconds`:
  a note deleted outside Datacron while the sweep is throttled, whose index row falls outside
  the requested page, is still counted in `total`. The page itself is unaffected, because
  every note on it goes through full admission when it is read; that window is the same one
  in which `search_text` still returns hits for the deleted note.
- Finding a write request's receipt costs the journal's tail instead of its whole history.
  The lookup parsed and chain-verified every record ever written, on every keyed write. It
  now scans backwards and stops at the match, and a key the journal has never carried is
  answered from an in-memory set of the keys it holds, without a scan at all. Measured on a
  journal of 20000 operations, 13.5 MiB: a retry of the last write 836 ms to 1.3 ms, a first
  use of a key 656 ms to 1.7 ms, plus 90 ms once per process to build the set. The set is
  rebuilt from the journal and never written to disk, because a second durable structure is a
  second thing that can disagree with it; it advances by reading only the bytes appended since
  it was last brought up to date, from whichever process appended them, and it is only ever
  trusted to say that a key is absent.
- `apply_organization_manifest` validates the bundle once instead of twice. Before committing,
  it rebuilt the whole preview a second time and compared projected report hashes, which walks
  and hashes every note in the organization scope and reprojects the report. That second pass
  costs 608 ms on a 200-note scope, 1423 ms on 400 and 2275 ms on 800: it grows with the vault
  while the batch it protects stays the same size, which is the shape of cost this product
  exists to avoid. It also answered a question the transaction already answers, under the same
  mutation lock: `_validate_before_states` compares the scope inventory the preview captured
  against a live one, in both directions and by exact hash, then checks the before state of
  every path the batch touches, `VAULT.yaml` and the projected report included. What the second
  pass covered on its own was the manifest file changing on disk between the two, so the
  pre-commit step still reloads and re-authenticates the bundle; that read is bounded by the
  batch, not by the vault. A test drives a scope note being edited inside that exact window and
  pins the refusal.
- Refreshing the index after a committed organization batch costs the notes the batch moved
  or rewrote, instead of every note in the vault. That pass ran ungated, reading and hashing
  the whole vault on every apply, and it is the tail that pushed an apply of about twenty
  moves past the client timeout and left the index half refreshed, which is the failure the
  pass exists to prevent. Gating loses nothing a batch can do: a moved note arrives at a path
  the index has no row for, so the gate cannot hold and it is read, while its old path is
  gone from the enumeration and its row is dropped by identity; a note rewritten in place
  went through an atomic replace and carries a new mtime; a removed identity is deleted
  before the pass runs. What the gate does not see is a note edited outside Datacron whose
  mtime did not move, which is the exposure every other pass already accepts, including the
  read repair. The ungated pass was stricter here than anywhere else in the product and
  nothing recorded why; arbitrated by Julien on 2026-09-19.
- `contradiction_scan(mode='confirm')` refuses a confirmation larger than the caller's result
  budget instead of returning it. The confirmation carries the write call the caller is meant
  to execute, and that call carries the section's new content: the whole live section plus
  the block to append, byte for byte, with no excerpt limit. A long running journal section
  is measured in hundreds of kilobytes, and the transport serialises a result twice, once as
  text and once as structured content, so one confirmation could take the caller's whole
  context. Every other tool that returns vault bytes measures itself against
  `max_result_tokens`; this one did not. It refuses rather than truncating, because the
  payload is an exact write call and a truncated one would corrupt the note it is applied to,
  and the refusal says to target a lower-level heading.
- The atomic rebuild validates without holding the vault in memory. Before publishing, it
  compares the temp index against the live notes, and it built that comparison by listing
  every note: each one carries its body and the whole file, all alive at once, to produce a
  mapping of two short strings per note. `reconcile` goes out of its way to avoid exactly
  that, keeping identities rather than notes and saying so in its docstring, and the
  validation undid it three statements later; on a large vault it was the rebuild's peak, and
  being killed there wastes the expensive part after it has already succeeded. Measured on
  1200 notes, each form in its own process: peak allocation 6.1 MiB, now 1.0 MiB, and flat
  when the same notes carry twenty times the text. Time is unchanged, 2088 ms against
  2081 ms as warm minima, because the pass is dominated by reading and parsing every note
  either way.
- The vault reader gained `note_paths`, the enumeration `stat_notes` performs without the
  `stat()` per file. The validation needs to know which notes exist and opens each one
  anyway, so the mtimes were collected and discarded: measured alone on those 1200 notes,
  88 ms against 18 ms. It walks the same tree with the same exclusions as `list_notes` and
  `stat_notes`, so all three agree on which notes exist.
- The identities are still read from the vault rather than taken from the pass that built the
  index, although that would remove the third read entirely. The check exists to compare the
  index against the vault independently of what produced it, and a note edited while the
  rebuild ran is the one case where publishing would publish something already wrong. A test
  pins that independence.
- `datacron status` counts notes without reading them, and without writing to the vault. It
  listed every note, which reads the bytes, decodes them, parses the YAML, extracts tags and
  aliases and hashes the file, then discarded all of it but the length. Its reader was also
  writable, so on a vault whose notes have no frontmatter id and no sidecar entry the health
  check resolved an identity for each one and rewrote the whole sidecar every time.
- The vault-relative path of a file the vault walk produced is computed rather than resolved.
  The walk starts at an already-resolved root, so both sides were being resolved for an
  answer already known, twice per note, in three sweeps including the one `reconcile` keys
  its index by. Measured on 1200 notes, all three interleaved in one process: counting
  through `list_notes` takes 1726 ms, through `stat_notes` 601 ms, and through `stat_notes`
  with the path computed 85 ms. A test pins the computed path against the resolved one over
  nested, spaced, uppercase and accented names, because a different spelling there would not
  look like a bug: the index would quietly stop recognising notes it already holds.
- `get_follow_up` sizes a page by halving instead of by dropping one record at a time. Each
  measurement re-serialises the page it is measuring, so dropping one record at a time cost
  one serialisation of the whole remaining page per record dropped, and nothing bounds how
  many records a note holds: the note count is capped at eight, the records harvested from
  them are not. A canonical person or project note that accumulated a few hundred
  commitments over a couple of years turned a read into seconds, once per page, on the
  synchronous path. Measured on records of about a kilobyte, sizing one page of 27: 100
  records 33 ms, 400 records 459 ms, 1000 records 3.0 s, 2000 records 12.5 s, now 1.4, 3.4,
  6.2 and 12.1 ms. The page is the same one the loop arrived at, which a test pins across
  budgets that fit a handful of records, the default page, and the whole set.
- `search_regex` resolves a note once per search instead of once per line that matched in
  it, and applies the glob and the scope admission before resolving at all. `chunks_fts`
  declares `note_id` UNINDEXED, so listing a note's chunks scans the table and builds a model
  for every chunk in it; doing that per matching line made the cost the number of matches
  times the size of the notes they fell in, rather than the number of distinct notes. A
  match the caller had already excluded by glob or scope paid that scan too, for a result
  that was then discarded. Measured on 120 notes of 40 sections, a pattern matching every
  section, limit 20: 214 ms and 20 chunk-list fetches, now 53 ms and one. The caches live
  for one search.
- `get_note` answers an unknown ULID without reading the vault. It does not repair the index
  first, so it falls back to looking at live notes for an identity written since the last
  pass, and that fallback read, decoded, hashed and YAML-parsed every note in the vault, on
  the event loop, with the scope resolving each path on top. The identity that reaches it is
  precisely the one that resolves nowhere: a plausible but nonexistent ULID, which a caller
  can repeat, stalling every other tool call each time before answering that there is no such
  note. Only the notes the index has not seen in their current state are examined now, which
  on a vault nobody has edited outside Datacron is none of them. That is the gate `reconcile`
  already applies, and as there it decides whether to look, never what the content is: a note
  written since the last pass is still read and still found.
- Authorizing a path no longer resolves the vault root a second time. A scope resolves its
  root when it is built, and every authorization resolved it again before comparing, which is
  a realpath per call for an answer already held. This is on every path the product
  authorizes, not only on listings. Measured interleaved in one process over 2000 indexed
  paths: 1167 ms, now 825 ms. A test compares the two forms over live, missing, non-Markdown,
  hidden, traversing, escaping and empty paths and requires the same decision for each.
- `list_notes` admits its candidate paths off the event loop. Admission resolves and stats
  every indexed path, because the page has to be taken from the admitted ones, and it ran on
  the loop: about 410 microseconds per note, so nothing else the server was serving could
  progress for eight seconds on a vault of twenty thousand notes. It is not cheaper now, it
  is survivable, and a test pins that by requiring the loop to keep ticking through a sweep
  that would otherwise freeze it. Making it cheaper means paging admission alongside the SQL
  page, which changes what `total` counts, so it is not done here.
- `get_backlinks` reads four fields per candidate instead of whole chunks, and stops when it
  has a page. It listed every chunk in the vault carrying a wikilink, with its body, and
  turned each one into a validated model before examining the first candidate, so the scan's
  own break saved nothing and a call with `limit=10` still paid for the whole vault. The scan
  now streams identity, note and outgoing links, and the page it keeps is fetched whole in
  one statement afterwards, because the protection pass compares each returned chunk against
  the note as it is on disk right now. Measured on 4800 linking chunks: 202 ms and 17.8 MiB
  of peak allocation, now 2 ms and no measurable allocation when the page fills early. The
  worst case, a target with no backlinks, reads every candidate and measured between 46 and
  116 ms across runs against 202 ms. A chunk that disappears between the scan and the fetch
  is dropped from the page rather than failing the call, which is what the protection pass
  would do with it anyway.
- History retention defaults to 1278 days, forty-two months, instead of 30. Retention decides
  when the only stored copy of a previous version of a note is deleted, and a subject can be
  left untouched for months and then resumed, so a window measured in weeks silently discarded
  the history of everything paused. An existing vault that sets `history_retention_days` keeps
  its own value.
- A long retention window costs a read of that window on the write path, and the sweep is
  throttled to once every thirty seconds of sustained writing. A first attempt skipped the
  read whenever the journal's oldest record was still inside the window, reasoning that
  nothing could then be deleted. That reasoning was wrong and a test caught it: the sweep
  deletes for two independent reasons, and the second is a blob no record names at all, left
  behind when a write stores the previous bytes and then fails before appending its record.
  Telling one of those apart from a live blob needs exactly the set the window scan builds.
- Rebuilding the alias index costs the notes that moved instead of the whole vault. The
  index is dropped after every write, so in the ordinary loop of writing a note and then
  asking for its backlinks it was rebuilt once per write, and rebuilding it read, hashed and
  YAML-parsed every note in the vault to extract four fields from each. Three things
  changed, none of which moves the source of truth off the files: a record carries only the
  identity, title, filename stem and aliases the tiers consume, records are remembered
  between rebuilds and re-read only when a note's `(st_mtime_ns, st_size)` moved, and the
  relative path of a note produced by the vault walk is computed rather than resolved, which
  removed two filesystem round trips per note from the event loop. Measured on 1500 notes,
  interleaved against the previous build in the same process: 2236 ms, now 106 ms. Peak
  allocation during a rebuild fell from 10 MiB to 3 MiB, because whole notes are no longer
  held at once.
- Identity, title and aliases are still resolved by the same helpers a full note read uses,
  so the cheaper build cannot answer differently; a test pins the two against each other
  over a vault covering every tier and every shape of the two inputs that are not stored
  verbatim. The mtime gate is the one `reconcile` already applies. Unlike `reconcile` there
  is no stored hash behind it here, so an out-of-band edit that leaves both the nanosecond
  mtime and the size untouched is not seen until something else drops the records; writes
  through Datacron move the mtime.
- Indexing a vault commits in batches instead of once per note. `upsert_note` and
  `delete_note` each opened and committed their own transaction, which is the right
  boundary for a single tool call and the wrong one for a pass over the vault, so a cold
  index of N notes paid N durable commits and they dominated its wall clock. The store now
  offers a bulk scope that commits every 500 notes, and `reconcile` opens one per pass.
  Nothing weaker is promised than before: the index is derived from the vault, and a crash
  mid-pass leaves it missing the notes of the uncommitted batch, which the next pass indexes
  because their stored mtime is absent. The scope does hold the SQLite write lock for a batch
  rather than for a note, so a concurrent datacron process waits longer, which is why the
  batch is bounded rather than the whole pass.
- One pass writes the ULID sidecar once instead of once per note. Resolving the identity of a
  note with no frontmatter `id` reserialized the whole mapping and replaced the file, so a
  cold index wrote it once per resolved identity and its total bytes grew with the square of
  the vault. Deferring loses nothing: that identity is a pure function of the note's
  vault-relative path, so a pass that dies before the flush recomputes exactly the same
  identities next time. The flush also runs when the pass raises, because leaving a cache
  closer to the truth costs nothing.
- Measured on a cold index of 800 id-less notes: 25.5 s, now 11.1 s. The sidecar went from
  800 rewrites and 17.1 MiB written to one rewrite, and that part of the cost was growing
  quadratically, so it dominates at vault sizes the measurement did not reach. What remains
  is the note reads and the chunk inserts themselves.
- Opening the index for writing no longer rebuilds its derived data every time. Two repairs
  ran unconditionally on every writable open, which is every MCP server start and every
  writable CLI command: one deleted and reinserted every row of `note_frontmatter`, the other
  counted the chunks missing their search context, which on a contentful FTS5 table
  deserializes the body of every chunk. Both exist for rows an earlier release wrote, and on
  every open but the one after an upgrade there was nothing to repair. Measured on 2000 notes
  and 12000 chunks, a 55 MiB index: a writable open took 198 ms against 1 ms read-only, and
  now takes 5 ms.
- A `notes` row records which release wrote it, and the two repairs above run only when a row
  predates the current one. They deliberately carried no one-shot marker, because a release
  that predates the derived data cannot clear one and the next upgrade would skip the repair
  forever, leaving `search_text` and `list_notes` answering the same documented filter
  differently on the same vault. A per-row stamp is not that kind of marker: an earlier
  release does not name the column in its INSERT, so its rows take the column default and are
  visible as stale. A pair table that is empty while notes exist also triggers the repair, so
  a table lost independently of the rows is still rebuilt.
- `list_notes` answers a frontmatter filter through the `note_frontmatter` index instead of
  decoding every note's frontmatter in Python. The schema comment says the table exists so a
  frontmatter filter is an index lookup rather than a scan of every note; `search_text`
  honoured that and `list_notes` did not, so the same filter cost wildly different amounts
  through the two tools. Measured on 4000 notes, in the shape the MCP tool actually calls it,
  which asks for the total and then for every matching path because the scope admission filter
  runs in Python afterwards: 48 ms whatever the filter selected, now 29 ms for a filter
  matching 2666 notes and 20 ms for one matching 80. The cost now follows the answer rather
  than the vault. An index predating the pair table keeps the Python scan, and both branches
  are held to returning the same pages.
- The committed-write baseline is established from the tail of the operation journal when the
  note already has a record there, instead of parsing and hash-verifying the whole file.
  `_check_committed_baseline` calls `latest_record_for_path` on every write that carries no
  `expected_hash`, and that call read and SHA-256-hashed every line of `operations.jsonl`.
  Measured on a 5000 record, 2.2 MiB journal, for a note whose last record is near the tail:
  180 ms, now 1.8 ms, and no longer a function of the journal's length. Proving that a path has
  no record at all still reads back to the first line, because nothing short of that proves an
  absence, so a first write to a new note is unchanged at about 165 ms. The write path also
  still carries a full parse in `_check_request_replay`, which is a separate finding and is not
  addressed here.
- The history retention sweep reads back to its cutoff instead of reading the whole journal.
  It runs after every committed write, at most once every thirty seconds of sustained writing,
  and it needs the hashes named by records inside the window only. Since records are appended
  in time order, those records are a suffix of the journal, so the scan stops at the first
  record older than the cutoff. Measured with the window holding about 410 records while the
  journal grows behind it: 92 ms at 2500 records, 220 ms at 5000, 340 ms at 10000, now 11, 14
  and 12 ms. The cost follows the retention window and no longer the accumulated history,
  which is the whole point: a vault kept for years stops paying for its own age on every write.
  A journal that fits entirely inside the window still reads in full, at parity with before.
- `append_record` refuses a record whose timestamp precedes the journal tail. The retention
  sweep stops at the first record older than its cutoff, which is only the right answer while
  position and time agree; a record out of order would sit behind that stopping point while
  still being inside the window, and its history blob, the only stored copy of that version of
  the note, would be deleted. Equal timestamps stay legal, because two records sharing an
  instant are either both inside the window or both outside it. The sweep additionally checks
  the order over the records it reads and falls back to reading the whole journal if it is ever
  contradicted, and it verifies the hash chain over what it reads, so a journal it cannot trust
  makes it keep everything rather than delete anything.
- A failing history retention sweep no longer fails the write that triggered it. By the time it
  runs, the note, the journal record and the pending cleanup are all durable. Raising there
  reported a committed write as failed, and because the journal records the sweep as done only
  once it finishes, the next write repeated it and failed again, with no way out but repair.
- The write path refuses two corrupt journals it used to accept. A journal whose last line has
  no trailing newline was parsed happily whenever the tail state was already cached, and the
  next append then concatenated two records onto one line. A journal whose head has been cut
  away now fails the oldest line the scan reaches, which must declare itself the chain root.
- The operation journal chains over the canonical rendering of each record everywhere, as
  section 7 of the specification defines and as `read_records` already did. Loading the tail
  state hashed the bytes as they sat on the line instead, so a journal repaired by hand kept a
  meaning every reader agreed on while the next append recorded a `prev_hash` no reader would
  ever recompute, breaking the chain permanently from that point on.
- `get_note_history` and `audit_query` decide read admission once per note instead of once
  per journal record. The scope filter resolved the candidate path and every allowed root
  on each record, on the event loop, so a caller asking about one note blocked the server
  for every record in the vault's history first. Measured over 10000 records spanning 50
  notes: 20000 path resolutions and 5.09 seconds, now 100 and 0.03 seconds. The same
  per-record pattern applied to the recovery inspection paths. The admission decision is
  unchanged; the cache lives for one call.
- One organization apply walks the vault seven times instead of thirteen, and computes the
  case-canonicalization inventory once per validation pass instead of twice. The five stage
  validators run back to back against a vault none of them touches, so each whole-vault
  inventory is now computed once and shared for the duration of that pass. The cache is
  scoped to the pass rather than held on the transaction, which is built once per writer and
  would otherwise answer the next apply from a stale vault; nesting a pass raises, because
  the classifier's loop over several pending batches rolls them forward and moves the vault
  underneath a cached inventory. What remains is `_stage_error` running three times per
  apply and the separate scope walk that streams a SHA-256 of every note in scope.

- One organization apply hashes the organization scope once instead of twice. That sweep
  streams a SHA-256 of every note in scope and is the most expensive step of the preflight;
  it ran from the before-state validation and again from the classifier, against a vault
  that had not changed in between. Measured on one clean apply: two scope walks to one, and
  three full vault walks to two. Recovery still re-classifies every batch it rolls forward,
  because its own loop moves the vault underneath the next one.

- The history retention sweep no longer revalidates every blob from the vault root. It ran
  on every committed write, at most once every thirty seconds of sustained writing and
  unconditionally on the first write after a server start, and it validated each entry with
  a root-to-leaf walk that lstats every path component, twice for a blob it deleted.
  Measured over 2000 blobs: 38020 stat syscalls and 3.14 seconds, now 20 syscalls and 0.41
  seconds, most of it the unlinking. The cost was paid in full even when the sweep deleted
  nothing. A link or reparse point inside the history directory still raises.

### Fixed

- The documentation link guard checks every internal link, not only the ones with an anchor.
  Anchorless links are the majority - 266 of them went unverified - so a renamed page broke
  every plain link to it while the guard stayed green. It also resolves the absolute GitHub
  URLs the READMEs now use, and skips any URI scheme rather than a fixed list of three.
- The READMEs link absolutely. `README.md` is the PyPI long description and PyPI does not
  rewrite relative targets, so 29 links per language resolved under `pypi.org/project/...`
  and returned 404 on the page most new users see first.
- Nine shipped modules had lost the warranty disclaimer from their licence header, and three
  of those had lost the blank comment lines that separate its paragraphs. The whole block is
  now compared, so the next paragraph cannot go the same way.
- `datacron status` is documented as it prints: the log filename uses an underscore, as the
  code has always produced, and the `regex:` line the command always emits is no longer
  missing from the sample.
- A wrapped line beginning with "+ " turned the middle of ADR-017 into a bullet list on
  GitHub. Every page was scanned for the same trap; this was the only one.
- The changelog no longer documents `datacron index --full`, a flag the CLI has never had,
  and now records the 2026-09-15 fix that escapes a hostile section heading in
  `contradiction_scan` candidate references. A security fix absent from the changelog is one
  nobody downstream can act on.
- `set_frontmatter` lists `archived` among the fields it changes, which it does change.
- The `--vault` help sentence lives in one place. Both command groups mount into the same
  CLI, so one command's help could drift away from itself.
- The baseline's schema version is read back. It was stamped on every saved baseline and never
  checked, so a format change would have been absorbed by the model's defaults: a baseline
  written under a different shape loads with empty metrics, and no later run can regress
  against empty metrics.
- The drift guard on the PyInstaller recipe covers the fourth copy. Three were compared; the
  fourth builds the candidate the disposable-machine validation installs, so drift there means
  validating a binary that is not the one being published.
- `_build_command` no longer takes a vault root and a limit it never used. The signature
  promised a subprocess rooted at the vault and bounded by the caller's limit while neither is
  expressed there: the root is the working directory the caller sets, and the limit is the
  collection loop, which stops reading and kills the process.
- The apply receipt no longer threads a preview through two functions that never read it.
- `httpx` is gone from the dev dependencies. Nothing in the repository imports it, and it is
  not what `mcp` depends on; the lock now carries three fewer packages.
- `preserve_hashes` says which caller reaches it and which do not. It protects bytes stored
  microseconds earlier from a retention sweep that cannot see them, and exactly one code path
  passes it - the unlogged write, which nothing shipped reaches, because every write tool
  supplies an operation context. A reader could take it for a protection the logged path has.
- `get_note` on a `chunk_id` reads one row instead of the whole notes table. Following a
  search hit into its section is the documented way an agent reads a chunk, and it built a
  dictionary of the entire vault to take exactly one key out of it.
- `list_notes` runs its selection once. The first call asked for a single row purely to learn
  the total and the second then asked for that many, so every listing selected twice - and on
  an index predating the frontmatter pair table, where the filter runs in Python, that means
  parsing the frontmatter of every note twice.
- The organization apply no longer runs its whole-scope filesystem scan on the event loop.
  `plan_organization` authorizes every directory and every candidate file, at least two stat
  calls each, and every other tool call waited on it.
- The sidecar identity check builds its index once per bundle rather than once per operation.
  A bundle at the schema maximum rebuilt the normalized mapping 512 times and scanned it end
  to end each time, over inputs that do not change during the loop.
- ripgrep's diagnostic output is bounded. It is returned verbatim in the caller-visible error
  message and was the one payload in the server with no cap, while stdout beside it is capped
  and every other payload is sized against `max_result_tokens`.
- The CI matrix is read from the classifiers rather than written out a second time. Adding an
  interpreter means editing the published metadata, which a support request is checked
  against; the matrix would have stayed where it was and the new version would have been
  advertised without ever being run.
- `scripts/reliability_scan.py --enforce` refuses a scan that found no notes. The scan only
  rejects a path that is not a directory, so an unmounted network vault whose placeholder
  folder exists, a fresh directory or a path mistyped one level off all came back clean: no
  notes, no violations and a green enforcement that measured nothing.
- Claude Desktop's config is replaced durably and with a copy of what was there, like every
  other third-party config this product writes. The rename kept the old file if the process
  died mid-write, but nothing flushed the file or its directory, which is the shape that
  leaves a zero-length config after a power loss.
- A refused review bundle no longer blocks every retry. Validation reads the manifest from the
  output directory, so it necessarily runs after that directory exists, and a refusal left
  `payloads/` and `manifest.json` behind while the guard above refuses to reuse an existing
  output directory. The directory this call created is removed when it fails.
- A dead Python-version guard is gone from the MCP e2e module. The branch was unreachable
  under `requires-python`, and `pytest.skip` outside a test raises rather than skips, so the
  one day it fired the module would have errored during collection instead of skipping.
- The auditability properties draw 12 examples instead of one or two. They were advertised as
  properties and behaved as randomly-seeded fixtures, while the durable-write properties
  beside them use 5 to 20.
- The build backend that produces the published wheel has a ceiling. Every other moving part
  of the release is pinned - uv, every Action by SHA, the publisher by version and hash, all
  runtime packages in the lock - while the one component that writes the bytes uploaded to
  PyPI was resolved fresh at release time with no bound. `uv` now enforces the same bound
  during the build.
- `vault/info` sanitizes the two error strings that skipped the sanitizer. `stats()` parses a
  column of a database that lives inside the vault, which is the untrusted surface the
  sandbox exists for, and a tampered value reached the model's context verbatim, in the only
  strings of that resource with no envelope around them.
- One unanswerable question no longer discards a whole eval run. The search layer answers with
  an error dict rather than raising, from four paths including a question that is the empty
  string, so a typo in one YAML entry cost every measurement already taken. The run keeps them,
  records what failed, and still refuses to report success or save a baseline.
- Three magic values are named: the scrub's exit code, written as a bare 2 two lines from the
  module's own exit-code constants; the temporal-signal bonus in contradiction scoring, the
  only unnamed number among named thresholds; and the vault-map tag ellipsis, which repeated
  the limit's value instead of the limit. The `.md` check and its message, written out at
  seven call sites, is one function.
- `datacron eval --compare` fails on a comparison the code knows is invalid. A differing
  config hash, pipeline or transport was recorded, printed as a prose warning and then given
  exit 0: the two pipelines do not return the same results and the two transports do not
  measure the same payload, so those deltas are deltas of nothing, and a gate reading the exit
  code was told the change was safe.
- `tokens_returned` counts what a client receives. The impl transport asks the tool for a
  timings block that the production registration never requests and the e2e transport never
  sees, and it was being charged to every question, so the same vault and the same questions
  reported different payload sizes depending on how they were measured.
- An attachment two notes share is counted once. The duplicate guard compared the raw link
  text while the write and the accounting used the rewritten path, so a file referenced as
  `img/logo.png` from one note and `logo.png` from another was read twice and counted twice
  toward `max_export_bytes`; a bundle that fits was refused after the output directory had
  already been written.
- `scripts/audit_excluded_notes.py`, published copy-pasteable in the scrubber documentation,
  says what to do instead of raising a bare sqlite traceback: neither "unable to open database
  file" on a vault that was never indexed nor "no such table" on an older index mentions
  indexing, which is the whole of the remedy.
- `scripts/evaluate_conversation_trace.py` names the file and the line it could not read. The
  trace is hand-assembled from a client export, as the documentation instructs, and the model
  forbids extra fields, so any provider metadata an exporter adds ended in a pydantic stack
  trace pointing at no line in a file that can hold hundreds.
- `datacron setup` and `datacron unregister` survive a platform Claude Desktop does not
  support. The client detection table is built whole on every lookup, so detecting Cursor ran
  the Claude Desktop path resolver, which raises outside darwin, win32 and linux, and on
  Windows when `APPDATA` is unset. Nothing caught it, so setup aborted with a traceback after
  the reset had already removed the config and the index, for a user who never installed that
  client.
- An empty rule file no longer blocks `datacron protocol install` for good. The guard that
  protects a user's own rules fired on a file with nothing in it - what a killed run, a crash
  between metadata and data, or a placeholder committed to a repository leaves - and refused
  with a message about content the file does not have. Real foreign content is still refused.
- `set_frontmatter` publishes the same enums for `origin` and `confidence` that its handler
  enforces. They were declared as free-form strings while the call ran the identical check
  `create_note_ai` declares, so a model told "a fact's lifecycle changed: verified today"
  guessed `confidence="verified"` and lost a round trip to a refusal the schema could have
  prevented.
- Every `get_follow_up` row names the note it was found on. Records are matched by identity,
  and the only path inside one is `target_path`, stored verbatim from whoever prepared it and
  never re-checked; a rename that preserves the ULID, which `apply_organization_manifest`
  performs by design, left every record pointing at a file that no longer exists.
- A batch write against an unreachable volume refuses instead of spinning. The ancestor walk
  in `_ensure_directory_durable` had no termination guard, and a filesystem anchor is its own
  parent; `Path.exists()` swallows every OSError and answers False, so a removed drive letter
  or a dropped SMB mount made the leaf and every ancestor look missing, the anchor included.
  The loop then appended the same path forever at full CPU until memory ran out. Four batch
  write paths reach it, and the confinement check upstream does not stop it.
- The degraded file fsync absorbs the same Windows window as the replace and the read beside
  it. It is the third participant in that race and had no retry, on exactly the backends where
  it runs - FAT, exFAT, SMB - so a held handle turned an already committed write into an error
  that aborted before the operation was journalled.
- `rename_note_section` refuses a title ending in a closing sequence of `#`. Markdown drops it,
  so "Section #" was stored and read back as "Section" while the tool reported the requested
  title: the next rename by that title failed with `heading_not_found`, and any stored selector
  built from it was dead. A `#` inside the words, as in "C# et F#", is untouched.
- `create_note_ai` no longer advertises an `expected_hash` it could never honour. With the note
  absent the hash was matched against nothing and refused as "changed since read" for a path
  that had never existed; with the note present the next line raised anyway. The writer refuses
  one by name for any other caller. The replay conflict on that path also stopped telling a
  creation to retry with an exact hash, which is advice it cannot follow: reverting a note and
  recreating it under the same derived request id was unrecoverable, and `prepare_follow_up`
  derives that id by design.
- Content before the first Markdown block a note emits is indexed. Every chunk range is
  derived from a block's line number, so lines mistletoe consumes without emitting a token
  belonged to no chunk when they sat before the first one. A link reference definition at the
  top of a note is exactly that: the URL was absent from the index, and a search for it
  returned a clean empty result rather than an error - the false absence the memory protocol
  tells an agent not to report. Lines consumed in the middle of a note were already covered.
- A wikilink is no longer destroyed by the cut of an over-long line. Targets are extracted per
  segment, so a `[[target]]` straddling a brute-split boundary matched nothing in either half,
  no link row was written, and the note vanished from the backlinks of a note it does link to,
  silently. A cut now moves back before an unclosed `[[` inside a bounded window. ADR-016 said
  the content stays "fully indexed and correct", which was true of the text and false of the
  link graph; it now records the consequence and the one case still outside it.
- An over-long table row respects the chunk budget. Code blocks brute-split an over-long body
  line and tables did not, so one pasted cell produced a chunk half again over the budget every
  downstream consumer is sized against, against a class docstring promising the opposite. A
  header and separator with no data row is split too, instead of being returned whole.
- The atomic reindex refuses to run over a rollback journal. Nothing sets a journal mode, so
  the store runs in SQLite's default delete mode and writes `<db>-journal`; the offline guard
  looked for `-wal` and `-shm`, which this configuration never creates. It could only ever see
  files that do not exist, so a concurrent writer and a hot journal left by a crashed one both
  passed, and a brand new database was published beside a journal from an unrelated
  transaction for the next open to replay into it.
- A SQLite built without FTS5 is named instead of leaking. FTS5 is a compile-time option, so it
  is a real requirement of this distribution that no package metadata can declare and nothing
  checked: the install succeeded, the server started, and the first search failed with a bare
  `no such module: fts5` through a tool response, which nothing connects to a build flag.
- The Windows installer compiles again. Inno Setup's Pascal Script has no implicit forward
  declaration, and moving the vault-path normalization into `PrepareToInstall` left it calling
  `NormalizePathEntry` before that function was declared, so the compiler answered
  `Unknown identifier` and aborted: no installer could be built at all. Every static guard on
  the script passed, because each found the text it looked for exactly where it looked for it.
  A guard now reads the routine declarations in order and refuses a call to one declared later.
- `scripts/verify_windows_install.py` exercises the four installer defects the audit found,
  not only a default install. Each needs a state a normal install never reaches - a vault path
  carrying an ampersand, a trailing backslash or a double quote, a PATH entry written by hand,
  a superseded vault whose unregistration fails, a silent install with no `/VAULT=` - so all
  four survived every install anyone had run. Seven scenarios now run, each in its own
  installation. Five pass on a disposable host; two report themselves inconclusive rather
  than passing, because the command line cannot deliver a double quote to the installer and
  because the unregistration under test did not fail; the report names both, and names the
  wizard step that stays manual. Uninstalling waits for Inno's relaunched uninstaller to
  finish before reading what it left, which the exit code does not say.
- `datacron mcp install` keeps the settings an existing entry already carries. It rewrote the
  whole env block, so re-running it after an upgrade dropped `DATACRON_WRITE_PATHS`,
  `DATACRON_READ_ONLY` and `DATACRON_DURABILITY`: a configured writable vault became a
  read-only one, and the next write was refused with nothing connecting the two. Anything the
  call supplies still wins; only the keys it does not mention survive.
- Client configs and instruction files are written the way Datacron writes its own: durably,
  and with a copy of what was there. These are files the product does not own. The Codex
  `config.toml` came back with every comment gone, because the TOML and JSON writers emit data
  rather than documents, and there was nothing to restore it from; none of these writes reached
  an fsync or a directory flush either. Each replacement now leaves a `.datacron-backup` beside
  the file.
- An instruction file that is a symlink or a junction is refused instead of replaced. Writing
  through it put a regular file in the link's place: the user's dotfiles repository still held
  the old file with nothing pointing at it, and what Datacron wrote was the only copy. The
  refusal names the link's target.
- `datacron setup --client none` no longer reports write paths, read-only and durability as
  configured. Those three reach the server through a client's env block, so with no client
  written they were chosen and discarded; the operator left believing a writable vault was set
  up. They are marked as requested but not applied, with the environment variables to set.
- A Cursor project rule written into the home directory is left alone by the next user-scope
  install. `--project` defaults to the working directory and nothing requires it to be a
  project, so running the install from home writes a project rule at the exact path a
  user-scope rule uses; stripping it left an orphan frontmatter file that is non-blank, so it
  was not deleted, and Cursor applied an empty rule with `alwaysApply: true`. The scope
  resolution also warns when the project directory resolves to the home directory.
- The Windsurf budget refusal says whose characters they are. The protocol block is within 66
  characters of that client's entire 6000-character global-rules budget, so the install fails
  for anyone with existing rules, and a bare limit message sent them looking through their own
  text to cut. A test states the invariant with a named 1500-character reserve and fails
  expectedly until a shorter Windsurf variant exists, which is a decision about what the
  protocol says.
- The Inno Setup compiler is found when it is not in the conventional location.
  `PROGRAMFILES(X86)` is set on every 64-bit Windows, so returning the conventional path
  whenever that variable exists made the PATH lookup unreachable: a non-default Inno Setup
  install failed with a path the user never chose.
- Four defects in the Windows installer script, which cannot be compiled or exercised by this
  suite and are covered by static guards on its source: `/RESETCONFIG` seeds the wizard page
  instead of overriding the "Keep my current configuration" the operator then chooses; the
  vault path is normalized once so a trailing backslash cannot escape the closing quote of
  every command line built from it, and a path carrying a double quote is refused; the Start
  menu shortcuts quote the executable and the vault path unconditionally, with `/s`, so an
  ampersand in a space-free path can no longer inject a second command; and a failed
  unregistration of a superseded vault is reported as the warning its own message already
  described, rather than failing an install that did everything it had to do.
- Six documentation pages carried a `verified:` date older than their own last edit, and the
  guard hard-coded those dates so it pinned the staleness rather than catching it. Every
  checkable assertion on all six was re-checked against the code, which found ten more wrong
  claims, all of them mirrored identically in French: the spec said every write tool is
  registered when `DATACRON_WRITE_PATHS` is empty, while `apply_organization_manifest` is
  de-registered entirely unless writes are effectively enabled and the scope is the
  single-tenant one; the spec and the user guide said a source identified only by the sidecar
  is unsupported, while a `replace_exact` source is accepted on an exact sidecar match, and it
  is `move_replace_exact` that requires the frontmatter `id`; the architecture page named a
  `maxMatchesPerHit` and a `chunk_max_chars` that do not exist, called the per-call audit line
  an NDJSON log when the NDJSON file is the write journal of committed writes, placed the
  runtime logs in the vault sidecar when they default to `~/.datacron/logs`, and understated
  the planner sharing that the manifest surface actually performs; the Ollama page repeated the
  write-tool claim and gave a route count with no version attached. The dates and the constants
  now move together, and both languages carry every correction.
- The typography guard sweeps the tracked tree instead of two hand-listed roots. It covered
  137 of 299 tracked files, and everything a user reads outside `docs/` was outside it: the
  Windows installer's own UI strings, the PyPI long description, the MCP registry entry. A
  sweep a curly quote can walk around is the failure the rule exists to stop, so the scan is
  driven from `git ls-files` and two files outside `docs/` are asserted reachable.
- The tool-annotation guard covers every registered tool. It asserted a hand-written subset and
  never checked the subset was the surface, so five tools carried unasserted annotations,
  `move_note_section`'s `destructiveHint` among them. A tool registered without being classified
  now fails the test instead of shipping unclassified.
- `release.bat` pushes the version bump to a side branch instead of attempting an atomic push to
  `main` that the branch ruleset cannot accept. The refusal used to arrive after the commit and
  the tag already existed locally, leaving the operator to undo both by hand; the script now
  prints the pull-request and tag steps, and says how to roll back if even the branch push
  fails.
- A released binary is exercised as an MCP server before publication, not only with `--help`.
  A one-file bundle fails at import time on the user's machine when a module reached through a
  dynamic import was not collected, and `--help` returns before any of that is imported. The
  release workflow now indexes a throwaway vault with the built binary, serves one MCP session
  from it and reads a note back.
- The three PyInstaller recipes cannot drift apart unnoticed. The bundling flags are spelled in
  the POSIX build script, the Windows build script and the release workflow that produces the
  published binaries, with nothing linking them: a module collected in the scripts an operator
  runs locally and forgotten in the workflow ships a binary that fails on a user's machine. A
  test compares the three. Merging them is deliberately not done here, because it changes how
  the published binaries are built.
- The reliability policy fixture is pinned by its own consistency rather than by a literal
  copied from it: the accepted counts must equal the lengths of the accepted fingerprint lists,
  and the lists must hold no duplicate. Editing a list used to move the debt the policy accepts
  with nothing to say so.
- The offline library is tested in both rendering languages. Every `LibraryOptions` in the suite
  pinned French, so the default English path - the one a first-time reader gets - had no test at
  all, and a key present in one language table and missing from the other would have shipped.
- `datacron eval` no longer reports success on an empty question set, and refuses to save one
  as a baseline. Every metric of a run with no questions is zero, so a baseline written from it
  cannot be regressed against and `--compare` reports PASS for good; the run itself also exited
  zero, so a question file that failed to load looked like a clean evaluation.
- A question with no ground truth is refused where the set is loaded. Every metric divides by
  an expectation set, so a question naming nothing and expecting nothing scored a perfect 1.0
  on both gate metrics and pulled the aggregate up with it. Expecting nothing is still
  expressible, with `expected_empty`.
- The evaluation config hash covers the archive tags and the read paths. Which paths are served
  changes which notes a question can retrieve, and archive tags demote results, so an edit that
  moved every score left the hash identical and the stale-baseline warning silent through
  exactly the change it exists to catch.
- The conversation grader stops failing every trace that contains an organization apply. That
  tool moves many notes at once and takes no `rel_path`, so the per-note re-read rule could
  never be satisfied. It is checked against its own receipt instead: committed, indexed, no
  committed error, and a final report matching the projected one.
- `audit_excluded_notes.py` renders the healthy vault. The median of an empty list raises, so a
  vault with nothing excluded - the outcome the report exists to certify - ended in a traceback.
  It also matches exclusion folders and files the way the indexer does, casefolded: a vault
  declaring `_Archive` over a directory named `_archive` had every archived note reported as an
  unexplained index gap, which is the one line of that report an operator acts on. Its verdict
  reports the archived-candidate count it already computed instead of the words "One archived
  note".
- One hand-typed date no longer takes `contradiction_scan` down for the whole vault. The
  provenance pattern matches the shape of a date, not a date, so `> CORRECTION 2026-02-30 :`
  in one note raised on parse and unwound out of every candidate: scan and confirm alike were
  dead vault-wide, with "day is out of range for month" as the only clue to which note. The
  sibling helper already skipped an unparseable date; this one now does too.
- `contradiction_scan` no longer reports a partial audit as a clean one. One setting served as
  both the cap on sections collected and the cap on pairs examined, so a vault with more than
  256 sections had everything past the first 256 excluded, in index insertion order - and
  editing a note moves it to the end of that order, out of the window, precisely when it is
  most likely to contradict something. The payload said `section_count: 256` with no way to
  tell that from a vault of 256 sections. Sections now have their own budget, and the payload
  carries `vault_section_count` and `sections_truncated`. The selection within that budget is
  still index order, which a larger budget makes rarely reached but does not make principled.
- A refused proposal no longer throws away the scan that produced it. The elicitation form
  offers six combinations of classification and scope and four of them build; its own default
  is the class that cannot be widened to a whole note, so picking the safe class and then the
  wider scope lands on a refusal the form itself offered. That refusal replaced the entire
  response, discarding every candidate and every proposal token, and recomputing them re-walks
  every chunk and issues one search per section. The scan survives; only the proposal is
  refused, and the reason is reported as the elicitation outcome.
- One long note no longer blocks every organization validate and apply. Each admitted note in
  the vault was read under the bundle payload bound of 2 MiB, so a single pasted log - legal
  for `datacron reorganize`, which applies no limit at all - failed every bundle, including one
  that only creates a note in an unrelated folder, and reported a corrupt identity inventory
  rather than a size rule. The inventory has its own ceiling now, and a note past it is refused
  as `admitted_note_too_large`, by name.
- A vault whose config case differs from its directories can commit an organization batch
  again. The live report derives folders from a resolved path, which on Windows carries the
  true on-disk case, while the projection took them verbatim from `VAULT.yaml`. Every scope
  check casefolds, so validation passed and the two reports then disagreed on every governed
  note: the projection called a correctly placed note `WRONG_FOLDER`, the hashes could never be
  equal, and every apply ended in `committed_report_mismatch` after committing. The projection
  resolves the same way, which also corrects the case of a folder the batch has yet to create.
- `get_note` finds a note renamed on disk before the next reindex. Admission raises its own
  exception type, which is not a `ValueError`, so the best-effort read whose whole contract is
  to answer "not here" propagated instead: resolution stopped at the stale index row and never
  reached the sidecar and on-disk fallbacks that exist for this case. The note was present,
  readable and carried the ULID asked for, and the tool reported it unresolvable until a
  rebuild. A refusal met on one route no longer ends the resolution, and it is carried rather
  than dropped: when no route finds the note, the refusal is what the caller is told, so a
  path the scope will not serve is still reported as an admission decision and not as an
  absence.
- Wikilinks in ordinary prose are no longer discarded as shell tests. Any one signal was
  enough, and each fires on English: "Applies only if [[Retention Policy]] is signed." and
  "Runs while [[Batch Job]] is active." went on the keyword, "See [[Plan A > Plan B]] for the
  comparison." on a bare `>`, "[[Runbook|use git log -n 5]]" on the `-n`. A discarded
  candidate leaves no row at all, so `get_backlinks` omitted the source and the link graph was
  incomplete with nothing to say so. A shell test now needs an operator and something only
  shell has: the keyword that opens it, the syntax that closes it, or a variable between the
  brackets.
- `search_regex` keeps the matches ripgrep printed before it failed. ripgrep exits 2 when any
  file could not be read, which on Windows is routine, and every valid result was discarded to
  report `pattern rejected by ripgrep` over a stderr reading `Access is denied`, so an agent
  rewrote a correct regex indefinitely. A run that produced nothing and exited 2 still raises,
  and says it returned no results rather than asserting the pattern was at fault.
- A scrub anomaly for a note that has left the index no longer pins `get_health` to critical
  for good. Note anomalies are only dropped when that exact path is checked again, and the
  pass only walks paths the index still holds, so doing the right thing about a flagged note -
  restoring it under another name, or deleting it - carried its anomaly forward into every
  later pass, with no way to clear it but deleting the checkpoint and its genuine evidence.
  Evidence about a note the index no longer holds is retired the way canary evidence already
  is.
- A reconcile pass that fails after publishing rows advances the index generation. Every
  delete and every upsert commits as it goes, so a pass that aborts part-way has already
  changed the index; the generation is what tells the temporal cache its answer is stale, and
  that cache lives as long as the server, so an unmoved counter kept a note ranked from its
  pre-edit metadata for the rest of the run with no error on any later search. A refusal that
  published nothing, such as a duplicate identity, still leaves the counter alone: the pass now
  records what it writes as it writes it, so the two cases are told apart rather than guessed.
- `prepare_follow_up` and `get_follow_up` name the note whose stored follow-up bytes are
  malformed. It was reported through the generic handler, whose message lists six other causes
  and not this one, and every one of those is fixed by re-reading and resubmitting: an agent
  did exactly that, forever, because no amount of rereading changes bytes already in a note.
  One bad target still refuses the whole request, which may carry records for up to twenty
  notes; saying which target it was is the least that can be done about it.
- `get_backlinks` reports `truncated`. The scan stops the moment it has a full page, so a hub
  note referenced more times than the cap returned exactly the cap with nothing to say the rest
  existed, and it was the only listing on this surface that could mislead by omission.
- A failed append no longer wedges the operation log. The rollback that exists to stop a torn
  record could not run: the journal was opened buffered, so the first real write happened
  inside `flush()`, and `truncate()` flushes before truncating, which re-attempted the write
  that had just failed and was swallowed. Measured with a write that accepts 40 bytes and then
  refuses: 936 committed bytes became 976 with no trailing newline, and the journal was
  unreadable and unwritable for good, since every append, every recovery scan and every read
  refuse a tail that does not end at a JSONL boundary and no command repairs one. The journal
  is now written unbuffered and rolled back with `ftruncate` on the raw descriptor. A cut that
  cannot be made says the journal is torn, by name; a cut that lands but cannot be flushed is
  logged, because the file already holds the last complete record.
- A mixed setext underline no longer makes a note unreadable and unwritable. `-=-=-` under a
  line of text is a heading to the parser, whose underline pattern accepts a mixed run, while
  this module required one repeated character. The search for an underline the parser had
  already found then raised `StopIteration`, which no write tool expects and which PEP 479
  turns into a `RuntimeError` inside the caller's generator, so every read and every write of
  that note failed until a human edited the file outside Datacron. The two patterns now agree,
  and a disagreement degrades to a wrong span rather than an uncaught exception.
- `rename_note_section` refuses a rename whose result is no longer the heading it claims.
  A Setext title is written as a bare line above its surviving underline, so `2026. Bilan`,
  `- Roadmap` or `> Bilan` turned the heading into a list or a quote followed by a thematic
  break: the section stopped existing, its body merged into the one above, no selector reached
  it again, and the tool reported success. An ATX title ending in `#` is a closing sequence the
  parser strips, so renaming `Bar` to `Foo #` beside an existing `Foo` produced two headings
  with the same identity, which is what the duplicate guard exists to prevent. Both are caught
  by asking the parser what the splice produced, the post-condition `move_note_section` has
  always had.
- `append_journal` refuses a heading containing a newline. An ATX heading cannot carry one, so
  the value never matched the section the tool had just created: every call took the create
  branch again and the note gained another duplicate heading, without bound, until patching any
  of them was ambiguous. `rename_note_section` already refused the same input.
- `set_frontmatter` says what it cannot do instead of failing as a YAML parse error. Combining
  `last_id` with an edit to a list the note stores in block style spliced a flow value over a
  span that ends after its newline, which ran the next key onto the same line and broke the
  header; the caller was handed a parser message about a file it had never written. The
  combination is now refused by name, and the note was never modified either way.
- The history retention sweep no longer abandons the rest of its pass at the first blob it
  cannot delete. A vault in a synced folder meets a locked file routinely, and everything
  behind it accumulated, sweep after sweep.
- `datacron ops inspect` reads the journal under the same lock as every other reader. It was
  the only one that took none, and its own promise to change nothing is what made that
  dangerous: loading the tail migrates a format-version-1 log by replacing the whole file, so
  run against a live server it could swap in content predating an append the server had just
  made inside its own lock, losing a committed record while the command printed that no changes
  were made.
- A write request's receipt no longer suppresses a write the note no longer holds. Any journal
  record carrying the request key made the call a replay, and the caller got the old receipt
  with `committed: true` while nothing was written. Revert a note and reissue the same call,
  which is what `prepare_follow_up` does by design because it derives the request id from the
  plan, and the entry was dropped with no trace: a write the caller was told had landed and
  which is nowhere. The receipt is now read against the note as it is. The note still holds
  what the record produced, so it is the ordinary retry after a timeout, a crash or a
  concurrent duplicate, and it replays. The note has moved and the call carries
  `expected_hash`, so the write proceeds and CAS judges it: a reverted note is written again,
  a stale retry raises a conflict. The note has moved and no `expected_hash` was supplied, so
  it refuses and says to re-read and retry with an exact hash, rather than fabricating a
  receipt for bytes that are no longer anywhere or appending the entry twice. This covers all
  nine ordinary write tools, not only follow-up plans.
- `get_note_history` says whether each operation is still a restore point. It returned
  `history_stored`, which records what was stored when the write committed and says nothing
  about now: retention deletes a version once it falls out of the window, so the tool offered
  reverts that could only fail. Each operation now also carries `restore_available`, the
  presence of the bytes its `before_hash` names. A listing checks presence rather than reading
  and rehashing every blob, because a page holds up to `max_result_count` records and
  verifying each would read that many whole note versions to render metadata; `revert_note`
  still verifies the bytes it restores.
- Switching a vault's `history_mode` from `full` to `redacted` no longer destroys the versions
  the `full` period stored. `redacted` means this vault stores no new prior bytes; it never
  meant deleting the ones already on disk. The retention sweep is skipped while history is
  disabled, so the retained set was empty and every blob counted as unreferenced: editing one
  key in `.datacron/VAULT.yaml` and making one unrelated write deleted every earlier version of
  every note, silently, with no confirmation and no way back. The sweep now does nothing at all
  while history is disabled. Removing those bytes is a deliberate act, not a side effect of the
  next write.
- An unterminated `<!--` no longer hides every heading below it, which made a patch on the
  section above replace the rest of the note. Headings inside a closed HTML comment are still
  skipped, which is what that rule exists for; a comment that is never closed now masks
  nothing. An opener with no closing marker is a typo, not an instruction to comment out the
  rest of a note, and hiding gave up nothing in exchange: the damage a closed comment can
  suffer is a marker relocated or orphaned by an edit, and there is no closing marker to
  relocate. Found by the patch property test, which had never generated a bare `<!--` before.

- `search_regex` no longer hangs when it finds enough results before ripgrep has finished
  writing. The search stops reading as soon as it has `limit` matches and kills the child,
  but `Process.wait` returns only once the child has exited *and* every pipe transport it
  owns has closed, and a child killed with output still queued on stdout leaves that
  transport open. The call then waited forever on output nobody would ever read, with the
  server thread held. This is the ordinary path for any pattern with many matches, not an
  error path: reproduced with a pattern matching every note of a 300 note vault, where the
  tool ran for over ten minutes without returning, while a pattern matching nothing
  resolvable on the same vault answered in 1.3 seconds. The remaining output is now read
  before the wait, which is bounded because the child is already dead.

## [2026.0918.00] - 2026-09-18

### Security

- A vault-relative path is now refused while it is still a string, before it is joined to
  the vault root or resolved. Path confinement resolved its argument first, and on Windows
  that resolution is a `CreateFileW` call, so a UNC argument such as
  `get_note(id_or_path="//host/share/x.md")` opened an SMB session against a
  caller-named host, with the automatic NTLM response that implies, before the path was
  refused. The same argument also stalled the stdio server for the network timeout, since
  the check runs synchronously inside the async tool bodies. Reachable from `get_note`,
  `list_notes`, `search_text`, `session_context`, `get_follow_up` and every write tool. A
  drive letter, an absolute path and directory traversal are refused by the same screen,
  which keeps raising `PathConfinementError`.
- `contradiction_scan` no longer offers a candidate for automatic correction when the
  source note carries a secret outside the cited section. The gate read the source only
  through the indexed chunks of one header path, which exclude frontmatter, headings, code
  fences and subsections, so a key one heading below left the candidate addressable. The
  scan displayed the provenance block as `[REDACTED]` while `mode="confirm"` returned the
  same text unredacted and proposed writing it into the target note, against a
  `proposal_token` computed over content the operator was never shown. Both notes are now
  checked in full.
- `contradiction_scan` no longer exposes a `chunk_id` whose heading slug carries a secret:
  when the redactor changes a section's `header_path`, its `target` or `source` reference
  carries `chunk_id: null` and `chunk_id_redacted: true`. Confirmation is unaffected, the
  `proposal_token` alone identifies the candidate.

### Added

- `publish-pypi` refuses to build a distribution when the pushed tag is not `v` followed by
  `datacron.__version__`, read through the CalVer normalizer that `check_invariants.py`
  uses. `scripts/release_preflight.py` gains a `tagged` phase with the same check, and its
  `committed` phase applies it before the tag is pushed. PyPI is immutable; the Windows leg
  of `release.yml` was the only place that compared the two.
- A documentation link guard checks every internal anchor of the English and French pages
  and of both READMEs against the headings GitHub derives (accented letters kept, a colon
  between two spaces becomes a double hyphen), and every page under `docs/en` and `docs/fr`
  must be listed by its language index.

### Changed

- The index reconcile pre-pass keeps only the identity and content hash of each note it
  reads, then reads a changed note again when it commits it, so `datacron index` and
  `apply_organization_manifest` no longer hold every note of the vault in memory (a full pass
  over 2000 synthetic notes peaks at 2.4 MiB of traced allocations instead of 14.6 MiB, for
  about six percent more time). The progress counter now also advances during that
  pre-pass, for every note whose content is unchanged; a new or changed note still
  counts when it is committed.
- `create_note_ai` enforces the tag policy that the server read at startup, with the rest
  of `VAULT.yaml`, instead of parsing the file again on every creation. Editing the
  policy now takes effect after a server restart, like the excluded folders and the
  query expansion already did.
- One first-level heading pattern: `core.vault.H1_PATTERN` is the only definition, and
  the batch transaction and the organization manifest import it. The manifest previously
  kept its own pattern without the CommonMark indentation tolerance, so a title derived
  from an H1 indented by one to three spaces now matches the reader, the planner and the
  offline library instead of falling back to the filename.
- The test suite strips every `Settings` variable from the environment before each test.
  The list is derived from the model fields and the `DATACRON_` prefix, and a guard test
  fails when a field has no isolated variable; the former manual list ignored eight fields,
  so a host `DATACRON_SESSION_CONTEXT_SECTIONS` changed a session-sections test result.
- The documentation indexes list the daily workflows, note sections, offline library,
  reliability, contradiction, follow-up, frontmatter audit, proposal token and release notes
  pages; four French anchors point at the slugs GitHub derives; the architecture layout tree
  is regenerated from the repository and its footer keeps the date only. The sdist ships
  `docs/en/spec.md` next to `docs/fr/spec.md`.
- Error-path tests cover the vault glob segment semantics and refusals, the reference
  bounds, duplicate, budget, vanished-target and conflict paths of `get_write_progress`,
  and the source-side selector and `rel_path` refusals of `move_note_section`.

- The offline library resolves links through casefolded lookup tables built once per
  audit, parses each note body once for the audit and the navigation, and `prepare`
  checks the bundle it just wrote against the notes it just read. An audit of 2000 notes
  with 24 links each drops from minutes to seconds; findings are unchanged.
- One wikilink parser: the organization planner and the offline library extract wikilink
  targets through the indexing parser. The planner no longer counts a wikilink inside inline
  code, an escaped `\[[...]]` or a tilde fence as a link, and the library normalizes the
  whitespace inside `[[ target ]]` the way the index does. Two more audit findings follow
  the parser: a block reference (`[[Note#^block]]`) is not a heading and is no longer
  reported as an unverified anchor, and a bash condition written in prose (`[[ -f x ]]`) is
  no longer read as a link. A same-note anchor (`[[#Heading]]`) is still audited and reports
  `ANCHOR_UNVERIFIED` when the heading does not exist.
- `datacron library` options carry help text, `--vault` falls back to `DATACRON_VAULT_ROOT`
  and then to a current directory that holds `.datacron/VAULT.yaml`, like the other vault
  commands, and each command documents its exit codes in `--help`. An explicit vault binds
  the read and write scope of the command like every other vault command.
- `session_context` selects no orientation section by default: the two French headings of
  one particular `INIT.md` that were built into the package are gone. An orientation note
  without configured sections returns its opening text and reports `section_selection.mode`
  as `full` with the reason `no_sections_configured`, so every orientation source now
  carries `section_selection`. Select sections through `DATACRON_SESSION_CONTEXT_SECTIONS`;
  the note-sections page documents the JSON format with an example.
- The archive tags and the state-note namespace are declared once, in the core
  configuration. A vault overrides the archive tags through `organization.tags.archive_tags`
  in `VAULT.yaml`; the index, the offline library and the planner follow the same source.
  An executable older than that release refuses a `VAULT.yaml` that declares the key, as it
  does for the whole `tags` block: upgrade every installation first.
  The planner names its expectation for a missing state note as `one note carrying any
  kind/* tag`, which is what it checks.
- The library command module lives outside the domain package (`datacron.cli_library`);
  the `datacron library` commands and their help are unchanged.

### Fixed

- `append_journal`, `patch_note_section`, `rename_note_section`, `delete_note_section` and
  `patch_note_preamble` no longer delete the content above a leading `---` block that is
  not frontmatter. The exact body span was computed from the two delimiter lines alone,
  while `python-frontmatter` reported no metadata, so a note opening with a thematic break
  or with a leading block holding a YAML list or scalar had everything above the second
  delimiter dropped on the next write, and the tool reported success. The parser now keeps
  the whole document as the body when the block is not a mapping, and the five tools refuse
  an ambiguous block outright. A block that parses to an empty mapping is still
  frontmatter.
- A heading inside an HTML comment is no longer treated as a live section. mistletoe parses
  no HTML block, so `move_note_section` accepted a commented-out draft, carried the closing
  `-->` away with it and buried the section that followed, while reporting that every byte
  was preserved; `delete_note_section` orphaned the opener and swallowed the rest of the
  note. Fenced code is respected, so a `<!--` inside a fence opens nothing.
- One undecodable byte in the vault no longer breaks every index-backed tool. The reader
  already skips an unreadable note and logs its path, but reconcile propagated the
  `UnicodeDecodeError` out of the read repair and through `search_text`, `search_regex`,
  `get_note`, `list_notes` and the advisory tools, with a message naming the byte offset
  and not the file. `reindex` went through the same path, so the documented repair could
  not run either. Reconcile now applies the reader's policy, names each skipped note and
  reports the count; existing index rows for a note it could not read are kept.
- `contradiction_scan` passes its own structured-output validation when redaction is
  active. The tool declared `chunk_id` as a required non-nullable string while the
  redaction branch emits `null`, and redaction is on by default, so a vault holding one
  heading that trips a default pattern turned the whole tool into a transport-level
  failure. `chunk_id_redacted` is now declared as well, having been emitted and then
  stripped from `structured_content`.
- A vault-relative path whose directory component ends in a dot or a space no longer wedges
  every subsequent write. Win32 strips a trailing space from the final component only, so
  `create_note_ai(rel_path="_memory/facts /note.md")` created a directory named `facts`,
  wrote a pending journal record naming `facts `, then failed to open its temporary file.
  The record survived, and recovery, which runs before every write, could no longer resolve
  it: `create_note_ai`, `patch_note_section`, `append_journal`, `set_frontmatter`,
  `revert_note`, `repair_recovery` and `datacron ops` all raised, and only deleting the
  pending file by hand restored writes. Such a path is now refused up front; a note write
  that fails synchronously discards the pending record it created, unless the target
  already holds the prepared bytes; and recovery tolerates the extended-length form that
  Windows returns for a partially existing path.
- The frontmatter pair table is indexed by `note_id`, so every index write removes a
  note's pairs through an index lookup instead of a full table scan. A full reindex of a
  large vault was quadratic in the number of stored pairs.
- Operation journal appends are constant-time again: a mutating tool appends its chained
  record in place, fsyncs it and reads only the journal tail. Full hash chain verification
  stays with the readers (`audit_query`, `get_note_history`, `revert_note` and recovery).
- `get_write_progress` refuses a reference that is not an admitted live note, or that
  escapes the vault, with the typed `note_not_admitted` error instead of an internal error,
  reports a target that vanished before it was read as `target_unavailable`, and accepts a
  note ULID in `note` like `get_note_history` and `revert_note`.
- `contradiction_scan` evidence and block previews pass through the vault content sandbox;
  the confirmed `new_content` write payload stays byte-exact.
- `datacron library prepare` resolves the title of an archived note without a frontmatter
  `title` from its first heading or filename, like the vault reader, and reports a missing
  note field with exit code 2 instead of a traceback.
- `move_note_section` errors carry the failing `selector` (`source` or `destination`), and a
  destination message names `destination_level` and `destination_occurrence`.
- `get_follow_up` returns `follow_up_offset_invalid`, with a next action, for a negative
  offset or one beyond `total`.
- A `session_context` fallback report no longer shares one entry between
  `unavailable_sections` and `omitted_sections`.

## [2026.0913.02] - 2026-09-13

### Added

- Offline library commands (`audit`, `prepare`, `check`, `split`) build a readable
  Markdown preview with navigation, local attachments and English or French labels.
  Sourced consolidation recipes preserve originals and prepare a reviewable organization
  manifest with source hashes, diffs and archive safeguards.
- Prioritized session context with adaptive budgets and an optional cached contract hash.
- Read-only `get_write_progress` reports durable receipts, conflicts and indexing status.
- Fictional conversation acceptance cases, trace evaluation, concurrent session benchmarks,
  and an opt-in Windows runtime validation workflow.

### Changed

- Explicit archive lifecycle metadata influences retrieval ranking and is writable through
  `set_frontmatter` with concurrency checks and durable replay.
- Health and tool errors include actionable recovery guidance.
- English and French guides cover daily workflows and offline note organization.
- Public examples use fictional identities and neutral local paths.

### Fixed

- Concurrent index upserts reserve the SQLite write transaction before checking note
  identity, preventing read-to-write lock conflicts between independent clients.
- Contextual redaction covers note titles, headings and ancestor metadata while returning
  opaque chunk aliases without changing stored identities.
- Duplicate note identities are rejected before index reconciliation mutates state.
- Missing entries in a stale identity sidecar trigger live discovery rather than false absence.

## [2026.0913.01] - 2026-09-13

### Added

- `move_note_section` previews and commits exact heading subtree moves within one note,
  with mandatory CAS, explicit confirmation, durable replay and index reconciliation.
- `get_note` reads an exact heading ancestry and its subtree with section-relative
  pagination, source coordinates and the original note hash.
- `set_frontmatter` accepts a monotone `last_id` backlog counter with mandatory CAS.
  Existing requests without this field retain their durable replay fingerprints.
- Configurable section excerpts in `session_context` make orientation headings available
  within the existing note and response budgets, with explicit continuation and fallback.
- Missing-heading write errors provide bounded, sanitized suggestions without selecting
  or changing a section automatically.

### Fixed

- An unknown chunk identifier now returns an explicit error instead of the whole parent note.
- Release preflight validates effective and committed identities against the configured
  GitHub noreply email, replacing the obsolete empty-email requirement.

## [2026.0913.00] - 2026-09-13

### Added

- Three organization deviations, measured by `datacron reorganize` and projected by
  `apply_organization_manifest` from the bundle's payload bytes, so the report signed at
  validation equals the report measured after apply. `NO_STATE_NOTE`: a subject folder that
  holds at least `organization.state_note_min_notes` governed notes and none tagged `kind/*`;
  the deviation names the folder. `UNLINKED`: a note of a subject folder dated on or after
  `organization.linking_since` that carries no wikilink to a state note of its folder, by
  stem, frontmatter title or alias, case-insensitively; state notes and `-history-` stems
  are exempt, and a wikilink inside a fenced block does not count. `UNBALANCED_FENCE`: a
  governed note whose body has an odd number of lines starting with three backticks after at
  most three spaces of indentation; it needs no key. Both new keys default to absent, which
  means not measured, so an existing sidecar measures exactly what it measured before. They
  are read strictly (a boolean is not a count, a number is not a date) and require a tag
  policy with a `subject_namespace`, the namespace of the subject rules whose folders they
  measure; either key declared without it is a load-time error that names the key. An
  executable older than this version refuses a `VAULT.yaml` that declares them, as it does
  for the `tags` block: upgrade every installation first.
- `datacron reorganize --freshness-days N` lists, after the counters, every governed note
  tagged `kind/*` whose `last_verified` is missing or older than `N` days relative to the
  UTC run date, sorted by path, as a `freshness` field in JSON and a `Freshness` block in
  text. The list is informative: the exit code is unchanged, and the manifest projection,
  which has no run date, never carries it.
- The planner snapshot derives, once per note and without keeping any prose, the frontmatter
  title and aliases (strings only), the wikilink targets outside fenced blocks, the fence
  line count and the rendered `last_verified` day; both snapshot builders share one
  derivation, which folds CRLF and lone CR to LF first, so a CRLF note measures the same
  from the filesystem scan and from a manifest payload.

### Changed

- The organization report schema is `organization-plan-v2`: `counts` carries one key per
  kind, nine in all (sorted alphabetically in the serialized JSON, in declared order in the
  text report), `--kind` accepts the three new names, and the text report aligns its columns
  on the longest kind. A vault without rules still answers `--freshness-days` with an empty
  list. A bundle validated under version 1 is not replayable across the upgrade, which is
  acceptable: a validate token never survives any vault write either.
- The report contract states its counter identity as `scanned = governed + unmatched +
  skipped`: a note the planner cannot read is scanned, then skipped, and is neither
  governed nor unmatched. Earlier wording omitted the `skipped` term; the counters
  themselves are unchanged.
- The `MISSING_KIND` gap sketched in the organization inventory is not implemented. With the
  state note recognised by its `kind/*` tag rather than by its stem, "a state note without a
  kind" is not measurable; `NO_STATE_NOTE` covers the same need at folder level.
- The organization pages, in English and French, describe the nine kinds, the two keys, the
  state note and link conventions, `--freshness-days`, the text and JSON samples and the
  schema version.

### Upgrade

- No reindex and no protocol install: the index layout and the memory protocol are
  unchanged. Upgrade every installation before declaring `state_note_min_notes` or
  `linking_since` in `VAULT.yaml`; an older executable refuses the keys and stops its server.

## [2026.0912.03] - 2026-09-12

### Added

- The `prepare_follow_up` tool description ends with the record schema rendered as prose,
  one clause per property: required fields, extra fields refused, identifier, ULID and hash
  patterns, enumerations, text bounds, nullable alternatives, defaults, and the runtime limit
  on records per call. Some MCP clients present the input schema without its definitions or
  patterns; the description carries the same constraints for them. The JSON schema itself is
  unchanged. The renderer refuses any schema keyword, type, format, variant or name it cannot
  express unambiguously, so a constraint added to the model can never be silently missing
  from the description, and a test compares every rendered clause with an expectation rebuilt
  from the listed schema.
- `datacron protocol install --client claude-desktop` prints the one-line session start
  instruction to paste into the Claude preferences, the first sentence of the memory
  contract; `datacron protocol uninstall` tells the user to remove it.

### Changed

- `datacron protocol status` reports `claude-desktop` as `manual` at user scope, like Cursor,
  instead of `unverified`. The Claude Desktop chat presents the tool schemas intact but does not
  present the MCP server instructions to the model, so the memory contract reaches that client
  only through the user's Claude preferences; `session_context` returns the full contract text
  in `contract.instructions`. Earlier entries of this changelog describing Claude Desktop as
  receiving the instructions during MCP initialization recorded an assumption that this
  measurement refutes. The README, installation, setup and memory discipline pages, in English
  and French, describe the manual step.
- Upgrading from `2026.0912.02` changes no chunk ID, index format, note bytes or protocol block:
  the chunker, the index store and the memory contract bytes are untouched, so no
  `datacron reindex` and no `datacron protocol install` are required for this increment.
  Reconnect the MCP server so the client reloads the `prepare_follow_up` description.

## [2026.0912.02] - 2026-09-12

### Added

- Identity adoption through the organization manifest: a `replace_exact` whose source note has
  no frontmatter id is accepted when the manifest spells the target exactly as the file exists
  on disk, the manifest's expected id is the identity the ULID sidecar already maps to that exact
  path (the key the reader resolves) and the payload carries the same id. The replacement writes
  the id into the note; the index, backlinks and history keep the identity they always used.
  Batch commit and recovery check the same sidecar baseline. Move sources without a frontmatter
  id stay unsupported, and a frontmatter id that is present but not a string is still refused.

### Changed

- Upgrading from `2026.0912.01` changes no chunk ID, index format, note bytes or protocol block:
  the chunker, the index store and the memory contract are untouched, so no `datacron reindex`
  and no `datacron protocol install` are required for this increment.

## [2026.0912.01] - 2026-09-12

### Added

- Subject placement rules: with an `organization.tags` policy declared, a placement rule may
  be keyed by a registered subject tag (`project/heimdall` to `_memory/subjects/perso/heimdall`)
  next to the rules keyed by placement tags. The winning rule still decides the folder, the
  naming template and the size ceiling; the policy still requires exactly one placement tag
  per note and does not count the subject rule as one. Markers and exempt tags must name
  placement rules, and at least one placement rule must remain.

### Changed

- Configuration validation refuses a rule tag that is neither in the placement namespace nor
  a declared subject with a message naming both conditions; before this version every rule
  tag had to live in the placement namespace as soon as the policy was declared. A marker or
  exempt tag that names a subject rule is refused with a new message; one that names no rule
  at all keeps the previous message.
- Upgrading from `2026.0912.00` changes no chunk ID, index format, note bytes or protocol block:
  the chunker, the index store and the memory contract are untouched, so no `datacron reindex`
  and no `datacron protocol install` are required for this increment.

## [2026.0912.00] - 2026-09-12

### Added

- Vault-declared tag policy: an optional `organization.tags` block in `.datacron/VAULT.yaml`
  declares the placement namespace, the transversal markers, the subject namespace, a closed
  subject registry with aliases, the placement tags exempt from the single-subject rule, and
  the other admitted namespaces. Datacron still ships no taxonomy.
- `create_note_ai` refuses, with the typed error code `tag_policy_violation`, a note inside the
  organization scope whose effective tags (frontmatter plus inline `#tags`) break the declared
  policy; nothing is written.
- `apply_organization_manifest` refuses at validation, with the same code, a bundle whose result
  notes break the policy of the target configuration; untouched notes are not judged.
- `datacron reorganize` reports three new deviation kinds when a policy is declared:
  `UNGOVERNED`, `UNKNOWN_TAG` and `TAG_CARDINALITY`; `--kind` accepts them. The identity
  `scanned = governed + unmatched` is unchanged.

### Changed

- Memory protocol contract `1.1.0`: the shared discipline states the declared tag policy in one
  sentence and trims a few phrasings to stay under the client size ceiling. Reinstall the client
  blocks with `datacron protocol install` after upgrading.
- The `reorganize` JSON report now lists six `counts` keys on every vault, the three policy
  counters staying at zero without a policy, and `--kind` accepts the three new names; every
  other field of the report is unchanged. Vaults without an `organization.tags` block are not
  judged.
- Deployment constraint: an executable that predates this version refuses a `VAULT.yaml` that
  declares `organization.tags` (`extra_forbidden`), so every Datacron installation sharing a
  vault must be upgraded before the block is declared. Only `create_note_ai` and the
  organization manifest are gated; body mutations are measured by `reorganize`, not refused.
- Upgrading from `2026.0911.00` changes no chunk ID, index format or note bytes: the chunker
  and the index store are untouched, so no `datacron reindex` is required for this increment.
  Vaults still on `2026.0910.00` or earlier keep the full reindex requirement documented for
  `2026.0910.02`.

## [2026.0911.00] - 2026-09-11

### Fixed

- Return the `session_context` budget refusal as a typed tool error (`isError=true`, `code`
  `context_budget_too_small`, `type` `ContextBudgetError`) instead of a result outside the
  declared `SessionContextOutput` schema, and carry `required_tokens` on both refusal paths so
  a schema-validating client can retry with a sufficient budget.

### Changed

- Upgrading from `2026.0910.02` changes only the `session_context` refusal path: no chunk
  ID, index format or note bytes change, so no `datacron reindex` is required for this
  increment. Vaults still on `2026.0910.00` or earlier keep the full reindex requirement
  documented for `2026.0910.02`.

## [2026.0910.02] - 2026-09-10

### Fixed

- Preserve Markdown heading hierarchy, remove retrieval envelopes from stored follow-up
  payloads, and resolve regex globs relative to the vault with explicit error reporting.
- Build contradiction proposals from complete source sections, return typed section
  errors, and audit only changed frontmatter fields.

### Changed

- Document proposal tokens without a time-based expiry and report unresolved tokens as
  `proposal_token_stale_or_unknown`, without claiming a definite cause.
- Upgrades from `2026.0910.00` or earlier require a full `datacron reindex` and refreshed
  chunk references. The local `.01` candidate rebuilt 2,431 notes in 4 min 20 s
  (260.197 seconds), replacing 22,364 chunk IDs across 641 notes. This is one Windows
  vault measurement, not a duration guarantee. See the
  [upgrade notes](docs/en/surface-fixes-release-notes.md) and
  [French translation](docs/fr/surface-fixes-release-notes.md), including validation limits.
- Reserve `.01` for the local migration candidate; `.02` is the intended public version.

### Known issues

- With an insufficient budget, `session_context` can return a refusal outside its
  declared output schema, hiding `required_tokens` from strict clients. This
  pre-existing issue remains unchanged. Retry with a larger budget or read
  `_memory/INIT.md` through `get_note` when available; see the upgrade notes.

## [2026.0910.01] - 2026-09-10

### Fixed

- Preserve sibling heading boundaries when a note has no H1 or skips heading levels.
- Store follow-up payload text without retrieval envelopes while retaining legacy compatibility.
- Resolve regex globs relative to the vault and report invalid or unmatched globs explicitly.
- Build contradiction proposals from the complete source section instead of a truncated excerpt.
- Return typed section-selection errors and record only changed frontmatter fields in audit receipts.

### Changed

- Document proposal tokens without a time-based expiry and return
  `proposal_token_stale_or_unknown` when a proposal can no longer be resolved.
- Require a full `datacron reindex` after installation because affected chunk IDs change.
  Retrieve fresh chunk references and rescan unresolved contradiction proposals.
  This version is a local migration candidate. Its local vault migration rebuilt
  2,431 notes in 260.197 seconds; this measurement is not a duration guarantee.
  See the [upgrade notes](docs/en/surface-fixes-release-notes.md)
  and their [French translation](docs/fr/surface-fixes-release-notes.md).

## [2026.0910.00] - 2026-09-10

### Fixed

- `search_regex` no longer fails on every query when ripgrep is absent. The indexed
  fallback used to build a list of every chunk in the vault inside its own deadline,
  and to run the admission predicate once per chunk while doing so. Admission resolves
  and stats a path, measured at 552 to 902 microseconds per call, so on a 94589-chunk
  vault the 2.0s budget was gone after 2432 chunks and the scan never reached the
  matching step. The glob filter, the `limit` early exit and the catastrophic-pattern
  guard all sat downstream of that point and were therefore unreachable, which is why
  a trivial literal failed exactly like a pathological one. The fallback now streams
  the index, applies the cheap lexical glob first, matches in bounded worker batches,
  and admits only the chunks whose body already matched, once per distinct note. A
  query with matches stops at the first `limit` of them instead of paying for the whole
  index.
- A catastrophic regex is refused before the index is read, so the refusal is reported
  as such instead of surfacing as a timeout on a large vault.
- An explicit `rg_path` argument now outranks `DATACRON_RIPGREP_PATH`, matching the
  precedence everywhere else in the settings, and a blank environment value falls
  through to the default instead of blanking the command.
- A ripgrep binary that exists but cannot be launched, such as a path that is not a
  valid executable, now routes to the indexed fallback like an absent one. Only
  `FileNotFoundError` was caught before.

### Added

- `datacron status` names the regex backend in use, `session_context` reports a
  `regex_search_ripgrep` capability, and the server logs a warning at startup when
  ripgrep cannot be resolved. A missing prerequisite was previously invisible until a
  query failed, and the failure named a timeout rather than the absent binary. An MCP
  client does not hand its own PATH to the server it starts, so a shell that finds `rg`
  proves nothing about the server.
- `DATACRON_REGEX_FALLBACK_TIMEOUT_SECONDS` and
  `DATACRON_REGEX_FALLBACK_MAX_PATTERN_LENGTH` are documented. The fallback budget
  default moves from 2.0s to 10.0s: a complete scan that matches nothing measures 1.7s
  over 94589 chunks, and the headroom covers a cold cache and vault growth.
- Regression coverage at scale. Every previous fallback test ran on three chunks, which
  is how a glob and a limit that were unreachable in production stayed green in CI.

### Changed

- The documented security boundary now states that `search_regex` starts no process
  when ripgrep is unavailable, and instead compiles and evaluates the caller's pattern
  in-process against indexed chunk bodies.

## [2026.0909.00] - 2026-09-09

### Added

- `search_text` accepts `folder`, `tags`, and `frontmatter` scope filters with the
  `list_notes` semantics, and echoes the filters it applied. The OR fallback for multi-term
  queries honours the same scope.
- `search_text` accepts `group_by_note`: the best-ranked chunk of each note survives and
  carries `note_matches`, the number of that note's matching chunks, asked of the index rather
  than counted off the bounded result window; the response reports `grouped_by_note`. On the
  retrieval corpus the returned tokens drop from 26382 to 15929 for the same 44 questions.
- The index keeps a `note_frontmatter` table of casefolded top-level pairs, filled on write
  and rebuilt on every writable open, so a `frontmatter` filter is an index lookup instead of
  a scan of every note. A read-only legacy index keeps the scan.
- The retrieval corpus grows from 32 to 44 questions with hard cases: title against passing
  mentions, heading-only matches, duplicate section titles, bilingual queries, backlog and
  archive distractors, and an `invalid_at` note behind its replacement. The integration gate
  requires note recall@5 of 0.99, MRR of 0.94 and nDCG@10 of 0.95.
- A documentation guard refuses a hyphen glued to a following conjunction, the damage an em
  dash removal leaves behind, and requires every public page to link to its translation.

### Changed

- `session_context` scopes its subject search to the domain tag, so project, people and
  meeting candidates are no longer crowded out by notes the domain filter discards.
- Search excerpts fall back to the note title and heading trail when only that context
  matched, instead of showing the unrelated start of the chunk body. Which column matched is
  decided on private markers, so a body containing Markdown bold no longer counts as a match.
- The chunk context holds the note title once. The heading trail starts at the H1 a title is
  usually resolved from, so joining them naively applied an undeclared weight multiplier to
  the notes whose H1 restates their title, and to no others.
- The context-column migration logs the number of migrated chunks and its duration.
- `pytest-xdist` joins the development dependencies; `pytest -n auto` runs the suite in
  parallel with one temporary directory per worker.
- The FTS index carries a `context` column holding the note title and heading trail of each
  chunk, weighted three times the chunk body in BM25 scoring. A writable open migrates a
  legacy index in place, preserving chunk identities and hashes; a certified read-only open
  keeps searching a legacy index with unweighted scoring until it is rebuilt.
- On the enriched retrieval corpus, MRR moves from 0.922 to 0.950 and nDCG@10 from 0.944 to
  0.964, with note recall@5, empty-answer accuracy and forbidden-path violations unchanged at
  1.0, 1.0 and 0.

### Fixed

- A secret carried by a note title or a section heading no longer reaches the client in clear
  text. An excerpt taken from the context column now supplies its own undecorated redaction
  source; the existing guard compares against the chunk body and could not see it.
- `search_text` and `list_notes` answer a `frontmatter` filter identically. Filter pairs are
  derived from the serialized metadata both tools compare against, so an unquoted YAML
  timestamp is no longer indexed with a space where the other tool expects a `T`.
- An index written by an older release is repaired on the next writable open instead of being
  skipped forever by a one-shot marker: frontmatter pairs are rebuilt and chunks left without
  a context are refilled.
- Reindexing a note under a new identity at a stable path no longer leaves its former
  frontmatter pairs behind.
- `datacron status` opens the index read-only. A writable open runs the schema migrations, so
  reporting a note count would rename and refill the chunk table under a write lock that a
  running `datacron mcp serve` contends with. It also stops naming `datacron reindex` for a
  failure a rebuild cannot fix, and distinguishes a corrupt index from one it cannot open.
- Follow-up owner metadata is sandboxed during preparation and retrieval, including older
  revisions, while historical hashes and replay compatibility remain intact.
- Current follow-up reads expose snapshot-bound pagination and an actionable error when
  one record exceeds the response budget, preventing unreachable trailing commitments.
- Session context passes plain search text to the index without adding a spurious `OR` term.
- Public structured tool errors respect the configured retrieval secret-redaction policy.

## [2026.0905.01] - 2026-09-05

### Added

- A shared, versioned memory discipline for server and client instructions, with read-only
  `protocol status` diagnostics that distinguish distribution from observed behavior.
- Bounded `session_context`, sourced `prepare_follow_up` plans using existing journal writers,
  and integrity-checked `get_follow_up` projections for current commitments and people history.
- Synthetic daily-follow-up scenarios covering meetings, projects, professional objectives,
  conversation preparation, waiting-for replies, interruption, weekly reviews and decisions.

### Fixed

- Retrieval checks secret spans in the complete parent note before exposing split chunks
  or search excerpts. Fragments crossing a secret boundary are concealed; raw hashes stay intact.
- Search budgets account for serialized result metadata, escaping and sandbox envelopes.
  Oversized excerpts retain the matching region and report truncation.
- Regex search reads large JSON frames progressively, with an explicit configurable byte
  ceiling and actionable `regex_frame_too_large` errors instead of a hidden stream limit.
- Regex result limits count resolved, admitted matches; frontmatter and excluded matches
  no longer hide valid body results.

## [2026.0905.00] - 2026-09-05

### Added

- Optional `request_id` on all eight ordinary note writers binds exact arguments to a
  durable operation receipt. Identical retries after restart return the historical receipt;
  conflicting reuse is refused under the existing cross-process mutation lock.
- `get_note_history` accepts `request_id` to locate a receipt without repeating a mutation.
- A versioned 32-question bilingual retrieval corpus covers ambiguity, superseded notes,
  excluded paths and absent answers. Eval reports separate empty-query accuracy and gate
  its regression alongside freshness. `scripts/benchmark_writes.py` measures disposable vaults.

### Changed

- Ordinary writes index only the committed target; global read repair and health remain
  responsible for vault-wide consistency. Unrelated malformed files do not break write receipts.
- Maps and section mutations share AST heading identities. Setext and closing ATX headings
  are supported, code-block headings ignored, and ambiguous journal headings refused.
- Publication reuses the complete six-platform/Python CI matrix, dependency audit and
  ShellCheck; an aggregate Quality gate fails if any required job fails or is skipped.

### Fixed

- Search detects secrets on undecorated source text before returning highlighted excerpts.
  Sensitive excerpts use the masked source without highlighting, including FTS, ripgrep and
  the indexed fallback.
- Chunk line coordinates remain aligned with physical LF/CRLF files and UTF-8 BOM notes.
- Indexed ULID lookups validate the live identity and resolve moved notes instead of returning
  an unrelated replacement at the old path.
- Ordinary note writes return `error.code=committed_index_incomplete`, the committed
  `content_hash`, `committed=true` and `indexed=false` when post-commit reconciliation fails.
  Callers must re-read and repair the index rather than repeat the mutation.

## [2026.0831.00] - 2026-08-31

### Fixed

- Reading a note now absorbs the transient Windows sharing violation raised while another
  writer atomically replaces that same path, instead of surfacing it as an internal error.
  Two concurrent appends to one note could make the post-write index reconciliation fail its
  re-read and report failure for a mutation that had already been committed durably. Only the
  transient codes are retried, with bounded exponential backoff; a durable permission failure
  and every non-Windows platform still fail on the first attempt.

## [2026.0830.00] - 2026-08-30

### Added

- A new `apply_organization_manifest` MCP tool validates a local content-addressed bundle without
  writing, returns a confirmation token bound to the exact admitted vault state, and applies the
  same note, organization-configuration, and derived identity-sidecar changes only after that
  token is presented.
- Organization batches keep durable pending and committed receipts so an interrupted application
  can be recovered or replayed deterministically without silently repeating completed mutations.

### Changed

- Organization planning and application now share strict path, scope, admission, naming, and
  identity checks, including case-insensitive collision handling on Windows and exact before/after
  hashes for every declared or derived member.
- Operational guidance now requires a single-writer maintenance window and a verified byte-exact
  backup outside the vault before applying an organization manifest.

### Fixed

- Ordinary note writers now fail closed while an organization batch is pending instead of
  observing or extending a partially applied global reorganization.

## [2026.0829.01] - 2026-08-29

### Added

- Organization naming rules can use `{iso_date}` exactly once at the start of a template to
  require a valid ASCII `YYYY-MM-DD` calendar date without comparing it with frontmatter
  lifecycle fields. The existing `{date}` token keeps its exact `created`-then-`updated`
  semantics.

## [2026.0829.00] - 2026-08-29

### Added

- An optional `organization` block in `.datacron/VAULT.yaml` declares where notes carrying a
  given tag belong, how they should be named, and an optional size ceiling. Rule order is
  priority order: the first rule whose tag is present on a note wins, which is the tie-break
  for notes carrying several tags at once. A vault without the block is unaffected.
- `datacron reorganize --dry-run` reports the gap between a vault and the organization it
  declares, as text or as stable JSON, optionally narrowed with `--kind`. The command is
  read-only: it never moves, renames or rewrites a note. It exits 0 when the report is empty,
  1 when it is not, and 2 on a configuration error, so a non-empty report stays detectable in
  CI without being an error. `--dry-run` is mandatory and deliberately never implicit.
- Active organization rules now declare an explicit, confined vault scope. Planning shares the
  canonical note-admission policy, reports only that scope, and matches `{date}` to frontmatter
  `created` (falling back to `updated`) instead of accepting any date-shaped filename.

### Changed

- The Windows release command now verifies a clean, synchronized `main`, empty Git identity
  emails, absent release tags, exact version-only changes, and the final commit and annotated tag
  before pushing the branch and tag atomically.
- The bilingual architecture and Ollama guides now record the implemented structured-read
  contracts and distinguish the completed BL-0019 campaign from the parked BL-0107 follow-up.

### Fixed

- Invalid YAML types in organization rules now fail with exit code 2 instead of being coerced
  into text or silently disabling organization.
- A manual `publish-pypi` workflow dispatch from a branch can no longer reach the PyPI
  publication job; publishing now requires a `v*` tag reference.

## [2026.0828.01] - 2026-08-28

### Added

- An opt-in `DATACRON_TOOL_DESCRIPTION_PROFILE=compact` mode strengthens the `search_text`
  usage trigger for compact language models without changing tool schemas or handlers.

### Changed

- Operational documentation and every public `--vault` help surface now describe the measured
  admission, durability, reindex, identity-repair, and vault-root fallback contracts without
  treating read exclusions as write ACLs or best-effort flushes as confirmed durability.
- The typed `get_health` output now includes the bounded `recovery` block already emitted by the
  runtime, including blocked operation identifiers and content-free hash evidence.

### Fixed

- Certified read-only readers now keep SQLite locking and change detection enabled. A running
  reader can follow committed index updates from another process instead of retaining an
  `immutable=1` snapshot that eventually reports a live database as malformed.
- A complete `datacron reindex` now publishes and advances the generation even when the vault is
  empty, instead of rejecting a valid zero-note replacement as an incomplete rebuild.
- `datacron ops repair-id` now rechecks the note hash while holding the identity and note locks
  through sidecar/index realignment. Its inspection recommendation also falls back to another safe
  source or reports why no action passes collision and migrated-sidecar preflight, instead of
  proposing an action the repair would immediately refuse.

## [2026.0828.00] - 2026-08-28

### Changed

- `get_health` now judges broken wikilinks by classification instead of by count. A link whose
  target does not exist anywhere is editorial backlog and no longer prevents `healthy`; a link
  whose target exists under another title or alias is a misdirection and still reports
  `degraded`. Vaults that mark a note yet to be written with an unresolved link kept `status`
  pinned to `degraded`, which made the field unusable as an alert.

### Added

- The `integrity` payload exposes `broken_wikilinks_misdirected` next to `broken_wikilinks`, so
  a reader can tell the blocking subset from the total.
- `datacron ops inspect-id` lists every note whose identity diverges between the frontmatter, the
  ULID sidecar, and the index, with the three recorded values, the classification, the exact
  content hash to copy, and the preferred action that passes its collision and migrated-sidecar
  preflight, or the reason no action can be suggested. It changes no durable state.
- `datacron ops repair-id` repairs one such divergence under `--rel-path`, `--action`,
  `--expected-hash`, and a `--confirm` repeating the path. `adopt-index` writes the canonical ID
  into the frontmatter through the ordinary atomic, journaled write path, preserving the body
  byte for byte for uniform-EOL notes while re-serializing the frontmatter in canonical key order
  through this structured identity-repair path; `adopt-frontmatter`
  realigns the sidecar and the index instead, and is refused when the frontmatter ID is not a
  canonical 26-character Crockford ULID, so a malformed identity can never be propagated. The
  command generates no ID, accepts none by hand, reports duplicate IDs instead of guessing at
  them, refuses to adopt an ID another note already carries, and realigns the live index
  without an offline `datacron reindex`. No write tool on the
  MCP surface could reach the `id` field, which left a single divergent note pinning `get_health`
  to `degraded` with no sanctioned way out.

### Fixed

- Markdown notes with a leading UTF-8 BOM now expose their YAML frontmatter during reads and
  indexing instead of being treated as notes with empty metadata. The original BOM remains part
  of `content_hash`, and a note without frontmatter keeps its body unchanged.
- An unexpected system error now returns a stable `code` and a `correlation_id` alongside the
  opaque `internal error` message. The nine sites that flatten such failures disclose exactly as
  much about the host as before -- no `errno`, no `winerror`, no path, no `strerror` -- which is
  the arbitrated boundary and has not moved. What changed is that the payload can now be joined
  to the local log line that does carry the detail: the same `correlation_id` appears in both.
  Before, `internal error` left the caller with nothing to go on and nothing to quote.
- `datacron reindex` now refuses up front when another process holds the live index, instead of
  indexing every note and then failing at publication with a bare `PermissionError [WinError 5]`
  from `os.replace`. A running `datacron mcp serve` holds the index open for as long as it
  serves, which is knowable before the rebuild starts and costs one file handle to test; the old
  behaviour threw away minutes of work and named neither the cause nor the remedy. The
  publication path reports the same actionable message, since a server can still open the index
  while a rebuild runs.
- `datacron scrub` and `datacron scrub-init` run under the same maintenance write scope as
  `datacron ops`, so they can write their own checkpoint and canaries under `.datacron/`. The
  content write scope exists to bound agent writes to note folders and deliberately excludes
  Datacron's own state, so with a real `DATACRON_WRITE_PATHS` both commands failed with
  `PathConfinementError` before reading a single note. No bit-rot detection ran at all, while
  `get_health` kept reporting the last successful pass's `anomalies_count: 0` and its healthy
  canaries, with only `status: stale` and a frozen `index_generation` to say the measurement had
  stopped -- an absence of evidence that reads like evidence of absence unless `last_scrub` is
  checked. The
  widening now lives in one helper the three commands share, since each building it separately
  is how `scrub` came to be the one that never got it.
- The reliability scan now honours `excluded_folders` and `excluded_files` from `VAULT.yaml`,
  as the reader, the index and the MCP surface already did. It was the only component that did
  not, so it reported defects on notes nothing else treats as part of the vault -- notes
  `get_note` refuses with `note_not_admitted`. One of them pinned `status` to `degraded` even
  though admitted reads and indexing deliberately ignored it. `integrity.notes_count` now matches
  `index.notes_count` for the first time. `vault_checksum` is the deliberate exception and stays
  exhaustive: it is a byte-integrity claim over the folder, and narrowing it would silently
  change what an earlier trusted value means, so it now reports its own count and says plainly
  that it covers folders the vault excludes from what it serves.
- The write tools no longer eat a note's last byte. `parse()` strips the body it returns, so
  `set_frontmatter`, `rename_note_section`, and `delete_note_section` silently removed the
  trailing newline of every note they touched, along with the blank line after the closing
  frontmatter delimiter; a metadata-only write therefore rewrote the body and moved the note's
  `content_hash`. `append_journal` and `patch_note_section` shared the same parser and were only
  masking the loss, because the fragment they insert ends in a newline. All five now use the
  exact-body parser `patch_note_preamble` already used, which is what the published freshness
  contract promises: uniform-EOL suffix bytes stay exact. Creating an absent section through
  `append_journal` still leaves exactly one blank line before the new heading. Existing notes
  are not rewritten; the fix applies to writes from now on.

## [2026.0827.01] - 2026-08-27

### Fixed

- The PyPI trusted-publishing action now supports Core Metadata 2.5 distributions produced by
  the current build toolchain.

## [2026.0827.00] - 2026-08-27

### Fixed

- Every MCP read payload now uses the same canonical vault sandbox delimiters, including
  retrieval, search, contradiction, and resource responses.
- Production read paths no longer create persistent path-to-ULID mappings or restore
  `ulids.json` from the migrated sidecar. Explicit indexing and write workflows keep their
  existing identity-persistence contract.
- Every note lookup route now enforces the same live Markdown admission boundary. Missing,
  excluded, non-Markdown, and escaping targets fail closed with the stable
  `note_not_admitted` code instead of being returned through a stale index, sidecar, alias, or
  chunk reference.

### Dependencies

- The development extra now declares and locks `httpx`, which is required by the BL-0019
  experiment harness and its regression tests.

## [2026.0811.00] - 2026-08-11

### Added

- Three confined write tools bring the MCP surface from 14 to 17 tools, and the write surface
  from five to eight. `patch_note_preamble` replaces or removes the content placed strictly
  before the first recognized ATX heading; it always requires `expected_hash`, an empty or
  whitespace-only `new_content` removes the preamble, and a note without a recognized ATX
  heading is refused instead of being rewritten whole. `rename_note_section` changes only the
  title of an ATX H2-H6 section, without touching its level, its content, or its subtree, and
  refuses a colliding title. `delete_note_section` removes an ATX H2-H6 section and its
  subtree. All three refuse level-1 headings, are annotated as destructive, store the exact
  prior bytes in history, write atomically, and disappear from the surface under
  `DATACRON_READ_ONLY=true`.
- `patch_note_section`, `rename_note_section`, and `delete_note_section` accept a 1-based
  `heading_occurrence` selector for notes that repeat the same section title. The ordinal
  follows document order and requires both `heading_level` and the exact `expected_hash`.
  Without it an ambiguous heading is still refused rather than guessed, and the refusal
  message now names the selector to pass.
- `get_health` accepts `detail` (`summary` by default, or `full`) and `limit`. In `full` mode
  `integrity.findings` returns bounded, sanitized reliability findings in deterministic
  severity order with `total`, `returned`, `limit_applied`, and `truncated`; `limit <= 0`
  selects the server ceiling and a positive limit is capped by the configured maximum result
  count. Findings carry no line numbers, and `integrity.detail` always reports the mode used.
- `get_health` reports a `recovery` block with `required` and `blocked_operations`, plus the
  bounded blocked operations themselves in `full` mode. Any blocked operation makes the
  reported status `degraded`.
- `datacron ops inspect` lists blocked operation manifests with their reason, expected hashes,
  on-disk hash, and available repair actions, without changing durable state.
  `datacron ops repair` then repairs exactly one of them under
  `--action restore-before|adopt-disk`, the exact `--expected-disk-hash` copied from the
  inspection, and a `--confirm` repeat of the operation ID. The repair is itself journaled.
- A verified guide for driving Datacron from Ollama through an explicit MCP bridge, with the
  evidence level stated per path: `mcpo` was tested end to end against the local server (17
  routes discovered, then real `get_health`, `search_text`, and `get_note` calls), while
  `ollmcp` and Open WebUI are verified against official documentation only.

### Changed

- The stdio transport now runs on the Python MCP SDK v2. Datacron requires `mcp>=2,<3` (locked
  at 2.0.0) and can no longer be installed into an environment pinned to `mcp` 1.x. Nothing
  else changes for a client: the same server answers the final `2026-07-28` protocol revision
  and stays compatible with the legacy `2025-11-25` revision without a separate flag, no new
  environment variable or configuration entry is required, no HTTP listener is opened, and the
  supported Python range is unchanged (3.11, 3.12, 3.13).
- Push elicitation is used only on a legacy `2025-11-25` session that offers a back-channel.
  On a `2026-07-28` session `contradiction_scan` no longer prompts: it returns its normal scan
  result and leaves confirmation to a later explicit call with the proposal token.
- Structured tool errors can carry a machine-readable `code` beside `type` and `message` when
  the underlying error defines one; `recovery_required` is the first such code.
- Error mapping is unchanged on the wire and is now stated in the specification: an unknown
  tool and an absent resource return JSON-RPC `-32602`, an internal resource failure is
  sanitized to `-32603`, a validation error on a known tool stays a tool result flagged as an
  error, and a Datacron business error keeps its stable `{"error": {...}}` text payload.
- The English and French user guide, specification, architecture document, operational-health
  page, and security boundary were re-verified against the running server on 2026-08-11 and
  now state the exact tested environment.

### Fixed

- A note modified outside Datacron since its last committed operation is no longer
  overwritten. When `expected_hash` is omitted, a write now compares the current bytes with
  the last committed operation recorded for that exact path and refuses with a write conflict
  asking the caller to re-read and retry with an exact `expected_hash`. Callers that relied on
  hash-free writes must pass `expected_hash` or handle the refusal. Notes that Datacron has
  never written are unaffected.
- `patch_note_section` refuses a level-1 heading whose span contains subsections instead of
  replacing them; patch a lower-level heading instead.
- Unresolvable operation evidence now fails closed instead of raising an opaque error. Every
  mutation is refused with a `recovery_required` error until the blocked operations are
  repaired with `datacron ops repair`, history purge is held back while any operation stays
  blocked, and startup no longer aborts: tools still register and reads stay available while
  the blocked count is logged and reported by `get_health`.
- Windows installer compilation now fails closed when `dist/datacron.exe` is missing or its
  reported version differs from `AppVersion`; local and CI builds share the same validated
  wrapper, and direct ISCC compilation is rejected.
- The architecture documentation no longer claims that Cowork is remote-MCP-only; ADR-009 is
  superseded by the 2026-07-21 production validation of local stdio MCP in Cowork desktop.

### Dependencies

- `mcp` moves from `>=1.2` to `>=2,<3`, locked at 2.0.0. The resolved transitive set changes
  with it: `httpx2` and `httpcore2` replace `httpx`, `httpcore`, `httpx-sse`, and `certifi`,
  while `mcp-types` and `opentelemetry-api` are added. Datacron declares no HTTP client of its
  own and the server still opens no network connection.
- The locked `cryptography` moves to 50.0.0 so the dependency-audit gate passes again.

## [2026.0721.01] - 2026-07-21

### Added

- `datacron setup` now detects LM Studio from its real `~/.lmstudio` profile and merges the
  Datacron server into the user-only `~/.lmstudio/mcp.json`, preserving every other entry.
  The documentation includes an official `lmstudio://add_mcp` deeplink, while protocol
  installation deliberately excludes LM Studio because it has no documented global
  instruction file.

### Changed

- The installer write page and matching interactive setup prompts were reworded for
  non-technical users, explaining who may write, the three dedicated subfolders, what
  remains protected, and how to enable the permission later.
- The public specification was rewritten as v2.0 to match the current implementation.

### Removed

- The historical decision record was moved out of the public documentation; Git history
  remains the archive.

## [2026.0721.00] - 2026-07-21

### Added

- Interactive `datacron setup` now explains every prompted choice, its safe default, and
  the concrete effect of opting in before asking for an answer; `--yes` and explicitly
  supplied options remain quiet and script-compatible.
- Strictly matched English and French FAQs now cover vault-selection recovery, write-tool
  opt-in, Antigravity scopes, installed-version mismatches, index freshness, reset, silent
  installer switches, uninstall boundaries, and log diagnosis from current behavior.
- The Windows installer wizard now offers a **Write tools** page with two fail-safe
  opt-ins (unchecked by default): enable the confined write tools and apply the write
  allowlist to the user environment, mapped to `setup --enable-write` and
  `--machine-wide-write`. Silent installs get the matching `/ENABLEWRITE` and
  `/MACHINEWIDEWRITE` switches.
- `datacron setup` now detects Google Antigravity from its live profile and merges the
  Datacron server into `~/.gemini/config/mcp_config.json` and
  `<project>/.agents/mcp_config.json`, accepting an empty user config and preserving all
  other entries. Its memory protocol is supported in the workspace `GEMINI.md` only.

### Fixed

- `datacron setup --yes` no longer adopts the current directory as the vault silently:
  non-interactive runs require `--vault`, `DATACRON_VAULT_ROOT`, or an existing
  `.datacron/VAULT.yaml` in the current directory, and the user profile root is always
  refused as a vault target, even when passed explicitly.

## [2026.0720.00] - 2026-07-20

### Added

- `datacron setup` can optionally apply the write allowlist machine-wide through the user
  environment (`HKCU` registry value plus settings broadcast on Windows; printed `export`
  line on Unix), defaulting to the `_memory`, `_drafts`, and `_journal` folders, so every
  MCP client on the machine inherits it.
- Memory notes can record up to 16 structured rejected options in the optional `rejected`
  frontmatter list through `create_note_ai` and `set_frontmatter`.
- `list_notes` now accepts up to eight case-insensitive top-level frontmatter key/value
  filters with AND semantics and list-element matching.

## [2026.0719.01] - 2026-07-19

### Added

- CI now auto-publishes `server.json` to the MCP Registry via GitHub OIDC after the PyPI
  publish succeeds, with a bounded PyPI-propagation wait and an idempotent registry pre-check
  (#27).

### Changed

- The memory protocol now routes contradiction and refinement detection to the
  `contradiction_scan` tool, kept distinct from consolidation (#26).
- The memory protocol ships index-freshness guidance - trust writes returning `indexed: true`,
  use `get_health` only on suspicion, and run `datacron reindex` if the index is inconsistent -
  replacing the prior `get_health` line (#28).

### Fixed

- `contradiction_scan` statements no longer truncate mid-word and now mark truncation visibly
  (#25).
- Atomic writes retry `os.replace` on transient Windows sharing errors (WinError 5/32/33),
  fixing an intermittent concurrent-write failure on Windows (#29).

## [2026.0719.00] - 2026-07-19

### Added

- The memory protocol now covers every MCP client supported by Datacron. Windsurf receives
  an always-on block in its global rules file, and VS Code receives a dedicated user-profile
  `datacron.instructions.md` rule with `applyTo: "**"`. Claude Code, Gemini CLI, Codex,
  Cursor, and Claude Desktop keep their existing native or MCP-initialization behavior.

### Changed

- The Windows installer now installs the Datacron memory protocol after registering detected
  AI clients and removes Datacron-managed instruction blocks during uninstall.

## [2026.0718.04] - 2026-07-18

### Added

- `get_health` now reports `write_paths_configured` and `effective_writes_enabled` under
  `durability`, distinguishing the write-policy gate from whether a write can actually land.
  An effective write requires both an enabling policy and at least one configured write path.
- Release binaries now ship a `SHA256SUMS` manifest and a build-provenance attestation.

### Changed

- The `datacron://policy/active` MCP resource now reports the real write policy, including
  mode, `write_tools_enabled`, and configured write paths, instead of a static read-only
  placeholder.
- `bump_version` now updates `server.json` together with `__init__.py`, and a blocking
  invariant fails CI if the package version and `server.json` drift.
- All GitHub Actions are pinned to commit SHAs, and the PyPI publish and release workflows
  are gated on the invariant suite before building or publishing.
- The regex search fallback, used only when ripgrep is unavailable, is documented as
  best-effort with an advisory timeout and rejects a broader set of catastrophic patterns.
- History purge now runs at most once per configurable interval, off the hot write path, and
  temporal retrieval metadata is cached by index generation.
- Contradiction provenance labels are sourced from configuration instead of being hardcoded.
- CI enforces a minimum coverage floor.

### Dependencies

- `pydantic` is constrained below 3.0 to guard against the known breaking major.

## [2026.0718.03] - 2026-07-18

### Changed

- Updated the MCP registry namespace marker to match the GitHub account casing
  (`io.github.VBlackJack/datacron`).

## [2026.0718.02] - 2026-07-18

### Added

- PyPI releases can be published through a dedicated Trusted Publishing workflow with a
  separate build job and a manually approved `pypi` environment. The publish job receives
  only the short-lived OIDC permission and uses no persistent PyPI credential.
- Tested and supported on Python 3.13, which is now included in the CI matrix.

### Changed

- The PyPI project description now uses the English README and carries the MCP ownership
  marker for the future `io.github.vblackjack/datacron` registry entry.
- Distribution versions use PEP 440 normalization: Git tag `v2026.0718.01` and source
  version `2026.0718.01` map to PyPI/registry version `2026.718.1`. PEP 440 removes leading
  zeroes from numeric release segments while preserving version ordering.

## [2026.0718.01] - 2026-07-18

### Added

- Cursor project rules are now a first-class protocol target. `datacron protocol
  install` and `datacron protocol uninstall` accept `--scope user|project|both`
  and `--project PATH` (defaulting to the current directory). At project scope
  for Cursor, Datacron writes a dedicated, canonically owned
  `<project>/.cursor/rules/datacron.mdc` rule (MDC frontmatter with
  `alwaysApply: true`; body is the shared protocol block). Re-installs are
  idempotent, a `datacron.mdc` without Datacron markers is refused rather than
  overwritten, and uninstall removes only a Datacron-owned rule. `setup` installs
  the project rule at the code-project root when project scope is selected,
  without conflating it with the vault root.

## [2026.0718.00] - 2026-07-18

### Fixed

- `datacron setup --client <name>` now installs the requested non-Claude MCP client
  (Gemini CLI, Cursor, Codex CLI, Windsurf, VS Code). The setup dispatcher previously
  handled only `all`, `claude-desktop`, and `claude-code`; other client identifiers fell
  through without writing a configuration or emitting a warning. Specific clients now use
  the shared detected-client installer with an explicit include filter and keep the
  requested scope; an unknown or undetected client produces an explicit warning.
- Protocol installation no longer writes an unsupported Cursor user-global rule file
  (`~/.cursor/rules/datacron.mdc`). Cursor global rules are configured through the Cursor
  UI (Settings > Rules), so Datacron returns copyable manual instructions instead and
  safely migrates Datacron-marked blocks out of the two obsolete home paths without
  removing unrelated user content.

### Changed

- The release workflow runs on Node 24 runtimes: `actions/upload-artifact@v6`,
  `actions/download-artifact@v7`, and `softprops/action-gh-release@v3`.

## [2026.0717.03] - 2026-07-17

### Added

- `contradiction_scan` accepts a `detail` parameter (`summary` by default, or `full`).
  Summary responses drop the pre-rendered blocks from alternative mutations and shorten
  evidence excerpts; `full` preserves the previous verbose payload for debugging.
  Confirmation is unaffected: the exact write-tool call, including its block, is still
  recomputed from the proposal token.
- A per-note-pair candidate cap (`contradiction_max_per_note_pair`, default 2), applied
  after deterministic ranking and before the overall candidate limit, so a single pair of
  notes can no longer dominate scan results.
- A configurable summary evidence length (`contradiction_summary_evidence_chars`,
  default 160).

### Changed

- Scan results default to the compact `summary` payload. On a real vault this roughly
  halves the response size while preserving candidate identity and ordering.
- A suggested `CONTRADICTION` between notes with disjoint `project/` tags and no explicit
  temporal ordering is downgraded to an open question. All classification options remain
  available at confirmation, so a human can still choose contradiction.

## [2026.0717.02] - 2026-07-17

### Fixed

- `contradiction_scan` results no longer fail structured-output validation: optional
  output keys are nullable, matching how absent keys are serialized before the
  protocol-level schema check. Scan calls now return their payload on every client.
  An end-to-end regression test exercises the tool through the full validation layer.

## [2026.0717.01] - 2026-07-17

### Added

- A live contradiction scan (`contradiction_scan`, `schema_version: 2`): deterministic,
  bounded, index-driven detection of potentially conflicting sections across notes, with
  per-candidate classification (contradiction, refinement, or open question), evidence
  excerpts from both sides, and conservative defaults. The scan is strictly read-only.
- Stateless, content-addressed mutation proposals with idempotent confirmation:
  confirming a proposal returns the exact write-tool call to execute (expected hash
  included). The client performs the mutation through the existing write tools, and a
  replayed write is rejected by the compare-and-swap check.
- Typed elicitation for classification and scope on clients that support it, with a
  token-based confirmation fallback on clients that do not.

### Changed

- Ambiguous or duplicate section headings are refused as mutation targets: the candidate
  is reported as non-addressable instead of guessing which section to change.

### Removed

- The frozen cache-only contradiction advisory and its packaged replay artifacts. The
  `contradiction_scan` tool name is unchanged; its output now reports `schema_version: 2`.

### Fixed

- Logging shutdown restores log propagation, so test runs no longer depend on execution
  order.

## [2026.0717.00] - 2026-07-17

### Added

- A memory protocol for MCP clients: server instructions covering session start,
  search-first answering, and conditional proactive persistence, plus trigger-led
  descriptions on the MCP tools, with structural test coverage.
- `datacron protocol install` and `datacron protocol uninstall` manage an idempotent,
  tagged Datacron block in supported agent instruction files; clients that honor the
  server instructions natively are skipped.
- Bi-temporal note metadata: `valid_from`, `invalid_at`, and `invalidated_by`
  frontmatter keys. Notes past `invalid_at` are demoted in search results the same way
  superseded notes are. Fully backward compatible, no vault migration required.
- Evaluation harness v2: deduplicated note- and chunk-level metrics, MRR, nDCG@10,
  forbidden-path checks for knowledge-update questions, latency percentiles, measured
  payload token counts, per-stage timing, pipeline and transport selection
  (`--pipeline store|tool`, `--transport impl|e2e`), and a versioned baseline with
  `--compare` that fails on regression.
- MCP tool annotations (read-only and destructive hints), typed output schemas, and
  structured tool errors that preserve the JSON error payload.
- `--version` on the CLI and progress reporting while indexing.

### Changed

- Note creation resolves ULIDs through the index and sidecar authorities instead of
  walking the whole vault, cutting creation cost from proportional-to-vault-size to
  roughly 16 ms on an 1800-note vault. Unreadable files are skipped with a warning.
- The write tools share a common execution and error-reporting path.
- Repair-on-read is throttled (`DATACRON_REPAIR_MIN_INTERVAL_SECONDS`, default 30
  seconds; `0` restores the previous always-repair behavior). `get_health` remains
  exhaustive. The freshness contract documents this amendment.
- Personal defaults moved out of the code base; folder exclusions are read from the
  vault configuration.
- CI workflows track current major versions of the checkout and setup-python actions.

### Fixed

- Temporal re-ranking no longer merges non-comparable BM25 scores from the strict
  (AND) and fallback (OR) search passes; result tiers are preserved through
  re-ranking. Tool-pipeline recall@5 is restored to parity with the store pipeline.

## [2026.0716.00] - 2026-07-16

### Added

- A per-user Windows installer (`Datacron-Setup.exe`) with optional release signing and
  automatic shutdown of a running Datacron process before replacement.
- `datacron unregister` for removing Datacron from supported MCP client configurations.
- `datacron setup --reset` for a guarded, targeted reset of Datacron-managed state.

### Changed

- Frozen executables are registered directly in MCP client configurations instead of relying
  on a Python launcher.
- Guided setup registers MCP clients before indexing and reports an indexing failure without
  discarding a successful client registration.
- Frozen packaging uses the operating system certificate store through `truststore`.
- Installer guidance is available in English and French and linked from the main READMEs.

### Fixed

- Windows setup uses a portable reparse-point constant while retaining cross-platform mypy
  compatibility.
- Repository hygiene excludes local installer output from version control.

## [2026.0714.00] - 2026-07-14

### Added

- `datacron setup`, a guided end-to-end wizard that initializes the sidecar, builds the index,
  and wires an MCP client in one command, with location and option choices (interactive by
  default, `--yes` for unattended runs). Vault initialization is now shared through
  `datacron.bootstrap` between `init` and `setup`. Supports `--client claude-code`, which
  prints a ready-to-paste stdio MCP config snippet.
- Multi-client auto-detection and registration (`datacron setup --client all`, the default):
  detects installed AI clients - Claude Desktop, Claude Code, Cursor, Gemini CLI, Codex CLI,
  Windsurf, VS Code - and merges the Datacron MCP server into each config (JSON `mcpServers`,
  VS Code `servers` with `type`, or Codex TOML `mcp_servers`), at user and/or project scope
  (`--scope`), preserving existing entries. New `datacron.installers.mcp_clients` module.
- Standalone single-file executable build (PyInstaller) behind the optional `[build]` extra,
  with `scripts/build_installer.ps1` and `scripts/build_installer.sh`. Ships Datacron to users
  without Python (ADR-017, revising the PyPI/pipx-only distribution decision).
- `release` GitHub Actions workflow: on a `v*` tag it builds the standalone executable on
  Windows, macOS, and Linux, smoke-tests each binary, and attaches them to the GitHub Release.
- `scripts/bump_version.py`: computes the next CalVer (`YYYY.MMDD.XX`, UTC date + same-day
  counter) from `__init__.py`, so cutting a release never requires choosing a version number.
  `scripts/release.bat` wraps it for a one-click Windows release (bump, commit, tag, push,
  with a confirmation prompt).
- Fourteen MCP tools covering vault reads, lexical and regex search, confined writes,
  operational health, note history, operation-audit queries, and a cache-only
  `contradiction_scan` advisory (experimental, non-blocking).
- Content-addressed note history, durable operation evidence, integrity scrubbing, and
  byte-exact freshness contracts.
- A locked uv environment for the complete runtime and development dependency set.
- Import-purity regression coverage for core write-path and MCP modules.

### Changed

- CI installs frozen dependencies and validates Python 3.11 and 3.12 on Ubuntu and Windows.
- CI adds a `dependency-audit` job that scans locked dependencies for known CVEs (`pip-audit`).
- Vault encoding/line-ending defaults and the `datacron_version` stamp key are centralized in
  `core.config` (single source of truth shared by the writer and the `vault/info` resource).
- Durable-write primitives live in `datacron.core.durability`, removing the former
  `vault_writer` and `operation_log` import cycle.
- Logging configuration is explicit at CLI and MCP server entrypoints; importing Datacron
  modules no longer parses environment settings, creates log directories, or starts threads.

### Fixed

- Platform-specific durability and locking code now passes strict mypy checks on Linux and
  Windows.
- CLI logging teardown tolerates already-closed captured streams without suppressing unrelated
  errors.
