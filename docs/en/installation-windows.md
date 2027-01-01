# Windows installation (installer)

**English** | [Français](../fr/installation-windows.md)

This page covers the graphical `Datacron-Setup.exe` installer: one double-click, no
Python and no terminal, that installs Datacron for your user account and
**automatically registers Datacron with the detected AI clients** (Claude Desktop, Claude
Code, Cursor, Gemini CLI, Antigravity, LM Studio, Codex CLI, Windsurf, VS Code). It also installs the
supported user-scope memory protocol.

If you prefer the command line (`datacron setup`), see the
[installation and setup guide](setup.md) instead. For troubleshooting after installation,
see the [frequently asked questions](faq.md).

> Datacron never modifies your notes unless you explicitly enable writing, and never
> sends anything to a cloud service. It only adds a `.datacron/` folder next to your
> notes, registers its MCP server, and only adds a marked instruction block to supported
> global client rules.

## 1. Install

### Get the installer

1. Open the official page: <https://github.com/VBlackJack/datacron/releases/latest>.
2. Click `Datacron-Setup.exe`. Your browser saves it, usually in your **Downloads** folder.

### Check the file (recommended)

The installer is not signed. You can check that your copy is the published one.

1. On the same page, click `SHA256SUMS`, then open the saved file with Notepad.
2. Open the Start menu, type `PowerShell` and open it.
3. Copy this line into the window, then press Enter:

   ```powershell
   (Get-FileHash "$HOME\Downloads\Datacron-Setup.exe" -Algorithm SHA256).Hash
   ```

4. Compare the characters on screen with the ones in front of `Datacron-Setup.exe` in
   `SHA256SUMS`. Capital or small letters do not matter.
5. If they differ, delete the file and do not run it.
6. Close the PowerShell window.

### Run it

1. Double-click `Datacron-Setup.exe`. The install is for your account only: no administrator
   rights are asked.
2. Windows may show a blue window because the installer is not signed. Only for this file,
   downloaded from the page above: click **More info**, then **Run anyway**.
3. A small window, **Select Setup Language**, asks for a language. Choose it and click **OK**.

The labels below are the English ones. The French installer shows the same pages in the same
order.

### Page "Where are your notes?"

1. Under **Your notes folder:**, keep the proposed folder, or click **Browse...** and
   choose the folder of the notes you already have (Obsidian, `.md` files). Your whole user
   folder is refused.
2. Leave **Index my notes now (recommended)** ticked, so that your assistant can search your notes at once.
3. Leave **Keep the memory in a separate folder** unticked, unless you want what Datacron
   remembers kept apart from your notes.
4. Leave **Use a dedicated runbooks folder** unticked, unless you keep project runbooks in a
   folder of your own.
5. Click **Next**.

### Page "Memory folder" (only if you ticked the memory box)

1. Under **Memory folder:**, click **Browse...** and choose a folder outside your notes
   folder. Datacron keeps `.datacron/` (index, configuration, history) and `_memory/` there, not in
   your notes folder. If you allow writing, `_drafts` and `_journal` are still created in your
   notes folder: only `_memory` goes in the memory folder.
2. Click **Next**.

### Page "Runbooks folder" (only if you ticked the runbooks box)

1. Under **Runbooks folder:**, choose a folder inside your notes folder, or `_runbooks` (or a
   folder under it) in the memory folder. A `.git` folder and a Confluence export folder are
   refused. With a separate memory, so are `_memory` and `_runbooks` of the notes folder.
2. Click **Next**.

### Page "Existing Datacron configuration" (only if the folder was already used with Datacron)

1. Keep **Keep my current Datacron configuration (recommended)**. See
   [section 3](#3-reinstalling-keep-or-reset) for the other choice.
2. Click **Next**.

### Page "Type of use"

1. Keep **Standard (recommended for most people)**. The two other choices are for companies and
   teams:
   - **Company, read-only (Enterprise Read-Only): assistants never write**: certified read-only
     mode, strict durability and the [essential profile](essential-profile.md) in read-only form
     (4 tools: `recall`, `what_changed`, `get_note`, `get_health`);
   - **Team (Team Runbook): shared runbooks, writing allowed**: strict durability, confined
     writing, the standard 23 tools and shared runbooks.
2. Click **Next**. With one of the two other choices, the next page is skipped.

### Page "Allow note writing" (Standard only)

1. To let your AI assistants create and update notes, tick **Let my AI assistants write notes
   (in 3 dedicated subfolders only)**. They then write only in `_memory`, `_drafts` and
   `_journal` (and in the runbooks folder, if your vault uses runbooks). With a separate memory
   folder, `_drafts` and `_journal` are still created in your notes folder: only `_memory` goes in
   the memory folder.
2. Unticked on a first installation, they can only read your notes, and Datacron remembers nothing
   from one conversation to the next, unless you had already allowed writing in this folder. For an
   update, see [section 3](#3-reinstalling-keep-or-reset).
3. Tick **Remember this permission for AI assistants installed later** only if you want the
   assistants you add later to get the same permission.
4. Click **Next**.

### Page "Select Destination Location" (first installation only)

1. Keep the proposed folder and click **Next**.

### Page "Ready to Install"

1. Read the summary: **Your notes:**, **Memory folder:** and **Runbooks folder:** when you chose
   them, and a line that starts with **AI assistants can write:**.
2. **AI assistants can write: no, unless you already allowed it in this folder** means that this
   installation gives no new permission: your assistants can write only if you had allowed it
   there before.
3. To change something, click **Back**. Otherwise click **Install**.
4. Wait. With indexing ticked, the window says **Connecting your AI assistants and reading your
   notes. This can take several minutes.**

### Last page, "Completing the Datacron Setup Wizard"

1. Read the message. **Datacron is ready** means that setup succeeded. It can also say that no AI
   assistant was found on this computer (install one, then connect it in Datacron Companion, on the
   **MCP Clients** page), that the
   setup did not finish, or that the memory instructions could not be written.
2. **Open Datacron Companion** is unticked: tick it to open the control panel now.
3. Click **Finish**.

To get notes back from a copy on a new computer, tick that box, then press **Get my notes back from
a copy** in the panel: see
[Get your notes back from a copy](backup-and-transfer.md#get-your-notes-back-from-a-copy).

### After the installation

1. Close your AI assistant completely, then open it again, so that it loads Datacron.
2. **Claude Desktop only:** its chat does not receive the server instructions. Copy this line
   into the preferences of Claude (in its settings). The installer does not show it:

   ```text
   Begin memory-dependent work with session_context; if unavailable, read _memory/INIT.md with get_note.
   ```

3. **Cursor only:** its rules for all projects are pasted by hand. Open a new PowerShell window
   (one opened before the installation does not know `datacron`), run the
   command below, then paste the block it prints into Cursor, in **Settings > Rules**:

   ```powershell
   datacron protocol install --client cursor --scope user
   ```

   See [memory discipline](memory-discipline.md) for what these instructions do.

**What gets installed** (in `%LOCALAPPDATA%\Programs\Datacron` unless you picked another
folder):

- `datacron.exe`, the program itself (its folder is added to your user PATH);
- `_internal-<version>\`, the Python runtime and the files the program loads. Each version has
  its own folder, so `datacron.exe` does not work on its own: do not move or copy it alone;
- `Datacron-Setup.exe`, a copy of the installer you ran. The
  [emergency copy](backup-and-transfer.md#take-everything-with-you-now-the-emergency-copy) puts it
  on the disk, for a computer with no internet;
- `LICENSE.txt`, the Datacron licence (Apache 2.0), and `THIRD-PARTY-NOTICES.txt`, the
  licence texts of the Python packages and native libraries bundled with the program;
- `ripgrep\rg.exe`, the upstream [ripgrep](https://github.com/BurntSushi/ripgrep) search tool
  that `search_regex` uses, kept in its own subfolder so it is not added to your PATH;
- `ripgrep\THIRD-PARTY-NOTICES.txt`, the licence notices of ripgrep and of the libraries
  linked into it (including PCRE2).

The ripgrep version is pinned. When the installer is built, the SHA-256 of the downloaded
archive and of the extracted `rg.exe` are both checked against `ripgrep.lock`, and `rg.exe`
must report the pinned version. Uninstalling removes all of these files.

Older versions unpacked themselves into your temporary folder at each start, and a program
that was stopped abruptly left its `_MEI...` folder there. This version creates none, and does
not delete the old ones: other programs use the same names. To get the space back, restart the
computer, then delete the `_MEI...` folders of `%TEMP%` before you open other programs.

## 2. About the vault

The vault is **your notes folder**: the source of truth. Datacron adds `.datacron/` to it, and
`_memory`, `_drafts` and `_journal` if you allow writing. In Dual-Vault mode `.datacron/` and
`_memory/` are placed in the dedicated Memory Vault instead; `_drafts` and `_journal` stay in
your notes folder. If you point at a folder that does not exist yet, it is created.

## 3. Reinstalling (Keep or Reset)

Close your AI assistants and the Datacron control panel first, and let a running backup finish.
Then run the new `Datacron-Setup.exe` over the old installation. The pages come back with the folders of
last time, and **Select Destination Location** is not shown again.

When you click **Next** on the first page, the installer may ask a question:

- **Your AI assistants use `A`, not `B`. Keep `A`?** All your assistants use another notes folder
  than the one the installer remembers (you moved them with the panel or with `datacron setup`).
  **Yes**, the proposed answer, puts their folders on the page: check them, then click **Next**
  again. **No** keeps the folder shown.
- **Your AI assistants keep their memory in `A`, not in `B`. Keep `A`?** The same, for the memory
  folder. Silent installations ask neither question.

If you changed your notes folder before this version and see no question, check the folder on the
first page.

If a Datacron configuration already exists in the chosen vault, the installer offers:

- **Keep my current Datacron configuration (recommended)**, selected by default: nothing is
  overwritten; your configuration and index are preserved, and so are the write permission and
  the Dual-Vault layout of your client entries unless you change them on the other pages.
- **Reset these settings to the default ones**: erases the configuration (`VAULT.yaml`) and the
  index and starts again from the default settings: your synonyms and folder rules are erased. The
  previous `VAULT.yaml` is kept beside it as `VAULT.yaml.datacron-backup` (a later copy gets a
  date). The index is rebuilt at once if **Index my notes now (recommended)** is ticked. **Preserved**: your
  `.md` notes, the stable note identities, the history and the audit log.

About the folders and the write box on a reinstall:

- The memory box is ticked when a memory folder is recorded or used by your assistants. Unticking it
  is the way back to one folder; a box that was never ticked leaves the memory folder your
  assistants already use.
- Unticking a ticked runbooks box returns to the default `_runbooks` folder, unless a system policy
  is in place.
- The write box shows the current permission when Datacron can read it, otherwise your last choice
  in the installer. It is unticked when you switch to a notes folder where the permissions of your
  assistants differ. Leaving it as it is keeps the permission; unticking it removes it. After a
  change of notes folder, a ticked box allows writing in the new folder and an unticked box gives
  no permission there.
- When you asked for writing before any assistant was installed, the box opens ticked and the page
  says so. Leaving it ticked allows writing.
- After a change of notes folder, a permission remembered for assistants installed later that this
  installer created is removed: tick the second box again if you want it.
- After an installation as **Company, read-only**, ticking the write box asks **Your assistants are
  in read-only mode. Allow them to write notes?** The proposed answer is **No**. Nothing is asked
  when a system policy imposes read-only.

If something still uses Datacron after you click **Install**, a page **Preparing to Install** says
that Datacron is in use and must be closed to be updated:

1. Keep **Automatically close the applications**.
2. Continue with the button at the bottom of the window.
3. After the installation, close your AI assistant completely, then open it again.

The installer ends a Datacron that is still running from this folder, so a session left open
during an update must be reopened. The folder of the previous version is removed at the end of
the installation; if something still holds it, it stays until the next installation.

Reinstalling the same version restores missing files, but keeps those already there, even a
damaged one. If Datacron still does not start after a reinstall:

1. Close your AI assistants completely.
2. In the installation folder (`%LOCALAPPDATA%\Programs\Datacron` unless you picked another),
   delete the `_internal-<version>` folder.
3. Run the same installer again.

Your notes and settings are not touched. If Windows refuses to delete the folder, restart the
computer first.

If you point at a **different vault**, setup first replaces the entries of your assistants, then
removes the Datacron entries stored in the assistant settings files inside the previous folder.
Your notes, `_memory` and `.datacron` stay there; nothing is deleted.

If setup fails before it reaches any assistant, nothing moves: your assistants and the remembered
folder stay as they were. If only some assistants could not be changed, the others already use the
new folder and the installer remembers it: correct the problem it names, then run the installer
again.

## 4. Start menu shortcuts

- **Datacron Companion**: opens the local graphical control panel (`127.0.0.1`) in your browser, to manage vault topology, search, graph health, archiving of old journal notes, MCP clients, audit history, and settings. Its Home page says whether Datacron is ready, gives the next step, shows the state of the backup and lets you choose where it goes. The first time the panel opens, it uses the language of the installer. A language already in the profile is kept (an earlier version stored French at its first opening). To change it, use the list **Langue** in a French panel, **Language** in an English one. The shortcut fills the Companion profile with the installer's vault only when the profile names none yet, so the vaults you choose in the panel are kept; to move the panel to another vault after a reinstall, change it in **Vaults & Index**. A shortcut left by an earlier version is rewritten when you run the installer again. The last page of the installer also offers to open the Companion (unchecked). That entry switches the Companion to the vault you just chose when its profile names another one; a profile already on that vault is left as it is, and so is one whose folder holds notes while the chosen folder holds none.
- **Datacron Status**: opens a console showing vault, index, and health state.
- **Datacron Setup**: runs setup again for every detected AI assistant, for your user account, with
  the memory instructions (for example after installing a new assistant).

After a French installation, **Datacron Status** and **Datacron Setup** speak French. Both open the
folders chosen at installation: run the installer again after moving your notes.

## 5. Silent install (deployment)

For scripted deployment, `/VAULT=` is **required** in silent mode. A script that passes
`/VAULT=` must also pass `/MEMORYVAULT=` (and `/RUNBOOKVAULT=`) when it uses them: the folders the
installer remembers now follow a move made with the panel or `datacron setup`, so a script that still
names the old folder sends your assistants back to it without the memory folder recorded since. Pass
`/SUPPRESSMSGBOXES` with it: without that switch a configuration failure, such as a
missing or empty `/VAULT=`, raises a modal error box that an unattended run cannot
dismiss, and the deployment blocks until the task times out instead of failing:

```bat
Datacron-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /VAULT="C:\Users\me\Notes"
```

Options:

- `/MEMORYVAULT="C:\Users\me\Datacron-Memory"`: optional dedicated Memory Vault root for Dual-Vault mode.
  Without it, the Memory Vault recorded by the previous install is kept only when `/VAULT=`
  names the same vault (switching to another vault does not inherit a stale Memory Vault).
- `/SINGLEVAULT`: return a Dual-Vault install to Single-Vault (silent `/SINGLEVAULT` also
  clears an inherited `RunbookVaultRoot` when it lived inside the removed Memory Vault).
  Cannot be combined with `/MEMORYVAULT=`.
- `/RUNBOOKVAULT="C:\Users\me\Notes\_runbooks"`: optional runbooks folder inside the vault
  (kept on silent reinstall only when `/VAULT=` names the same vault; a silent run that names
  another vault without this switch forgets the recorded folder). In the pages, unticking the
  runbooks box removes it.
- `/RESETCONFIG`: reset the config and index (instead of keeping).
- `/INDEX`: index during installation. Without this switch, the index is not built at
  that time.
- `/ENABLEWRITE`: enable the confined write tools (`_memory`, `_drafts`, `_journal`).
- `/DISABLEWRITE`: remove the write allowlist from every client entry. Cannot be
  combined with `/ENABLEWRITE`.
- With neither switch, the installer passes no write choice to setup: each client entry
  keeps the write permission it already has, and an existing `DATACRON_WRITE_PATHS`
  user environment setting remains unchanged, with one exception: when `/VAULT=` names another
  folder than the recorded one, the value this installer had created is removed after a successful
  setup.
- `/MACHINEWIDEWRITE`: also apply the write allowlist to the user environment.
  Honored when `/ENABLEWRITE` or `/PRESET=team-runbook` is present; disabling writes via
  `/DISABLEWRITE` or `/PRESET=enterprise-readonly` removes an installer-created
  `DATACRON_WRITE_PATHS` entry.
- `/PRESET=enterprise-readonly` or `/PRESET=team-runbook`: apply the corresponding deployment
  preset during setup (also selectable on the **Type of use** page) and persist
  the effective write choice in installer state. `/PRESET=enterprise-readonly` cannot be combined
  with `/ENABLEWRITE` or `/MACHINEWIDEWRITE`; `/PRESET=team-runbook` cannot be combined with
  `/DISABLEWRITE`.

## 6. Uninstall

Before you start:

1. Close Claude and your other AI assistants, and the Datacron control panel.
2. If you pasted a Datacron line in Claude's preferences, delete it.

Then uninstall from **Windows Settings > Apps**. It asks **Remove Datacron from this computer? Your
notes, their history and your backups stay where they are. The scheduled backup, if you set one,
stops.** If Datacron is still running, it first warns you that some files may stay on the computer
(silent removals do not warn). In order, it: removes the `datacron` MCP
entry from your clients, removes the daily backup task that `datacron backup schedule`
created (your archives and backup settings are kept), removes Datacron-managed instruction
blocks, removes
`datacron.exe` from your user PATH, removes the `DATACRON_WRITE_PATHS` user environment
variable when this installer created it (`/MACHINEWIDEWRITE` or the second write box) and
nobody changed it since, then removes the program. **Your vault and your notes
are never touched.** If an assistant was still open, part of an `_internal-<version>` folder can
stay in the installation folder: delete it after a restart.

## 7. Verify

- From Claude, ask for a `get_health`, or
- launch **Datacron Status** from the Start menu (or `datacron status --vault
  "<vault>"`).

The installer includes ripgrep (see **What gets installed** above), so you do not need to
install it yourself. The `regex:` line of **Datacron Status** shows which search backend is
in use; see [Do I need ripgrep?](faq.md#do-i-need-ripgrep) if it reports the built-in scan.

## 8. Windsurf: the global rules limit

Windsurf accepts at most 6000 characters in its global rules file. Datacron installs a compact
Windsurf-specific memory protocol block of about 1,520 characters (leaving about 4,470 characters
for your own rules, compared to about 5,800 characters for other clients). If your existing
rules plus the compact block still exceed 6000 characters, the installer registers Datacron but
reports that the memory instructions could not be installed in every client: Windsurf's rules file
is left untouched, and the Datacron tools still work there. The
[FAQ explains what happens and how to free the space](faq.md#why-did-the-memory-protocol-install-fail-for-windsurf).
