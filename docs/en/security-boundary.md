---
title: Datacron local security boundary
verified: 2026-12-02
tested_on: "Datacron MCP stdio / mcp 2.3.x / Python 3.11"
---

# Datacron local security boundary

**English** | [Français](../fr/security-boundary.md)

Datacron currently serves one local Markdown vault over MCP stdio. The server
security claim is deliberately narrower than prompt-injection resistance for an
agent or model.

## Responsibility boundary

The server guarantees that:

- note filesystem access is mediated by one `VaultScope`;
- reads stay inside the configured vault and writes also require
  `DATACRON_WRITE_PATHS`;
- vault text is returned inside a data-only envelope;
- registered tools do not evaluate note content or turn note content into a
  filesystem, arbitrary process, or network command;
- write attribution comes from MCP transport context, never from note content;
- likely secret values are redacted at configured output boundaries.

The MCP consumer remains responsible for deciding whether to call another tool.
A model can still be influenced by hostile prose and can copy that prose into a
new explicit tool call. The server-side envelope and escaping do not prove model
compliance.

## Caller identity

The supported transport is local stdio. `StdioCallerIdentityProvider` is the only
caller-attribution point. The local OS process connection is the trust boundary;
MCP client name, version, and client ID are self-asserted attribution metadata,
not cryptographically verified credentials. Vault content cannot set the actor in
the durable operation journal.

A remote transport must replace the identity provider with one that validates
credentials before constructing an actor. Remote authentication, SSO, tenant
namespaces, and cross-tenant ACLs are not implemented.

## Vault scope

`SingleTenantVaultScope` confines every path to one configured vault root, and the two
boundaries narrow it differently.

Reads are **not** permitted throughout the vault. Every note read also passes note
admission: the path must end in `.md`, no parent component may start with a dot or appear
in `excluded_folders`, and the filename must not appear in `excluded_files`, both taken
from `VAULT.yaml` and compared casefolded. A file the vault holds but the policy excludes
is refused to every read tool. Each entry is a single name: one of `excluded_folders` is
compared with the parent folders of a note, one of `excluded_files` with its file name,
anywhere in the vault. A trailing `/` is dropped, and an entry that still holds a `/` or a `\` is refused at startup, naming it,
instead of loading as an exclusion that would never match. On Windows, a path component
holding `:` is refused, since it names an NTFS alternate data stream.

Writes are confined to the vault root and, in addition, must fall within an explicit
`DATACRON_WRITE_PATHS` root. Neither boundary implies the other: a path can be readable
and not writable, and a path outside note admission is neither. Every note write passes
the same admission as a read, on the path as given and on the path it resolves to, before
the note is opened, and the refusal is the same whether the note exists or not. A write
and every host-path guard in `datacron.core.link_guards` also refuse paths that traverse a
symlink, junction, or link reparse point along the full ancestor chain (exempting only
macOS system firmlinks `/var`, `/tmp`, and `/etc`); other reparse points, such as OneDrive
cloud placeholders, are not links and are handled normally. Operation recovery repair
(`repair_recovery`) likewise checks `assert_within_write_paths` and lexical path/link
safety before `.resolve()` and rechecks them inside advisory locks. A refused path is
reported as the vault-relative path the client sent; the resolved host path is only
logged locally.

Runbook files have a second, separate write root, the runbook vault
(`DATACRON_RUNBOOK_VAULT`, else `_runbooks` beside `_memory`), always inside the served vault. Only the
runbook capture writes there, and it never reads `DATACRON_WRITE_PATHS`; the generic write
tools never treat the runbook vault as a write path. A runbook write must also fall inside a
folder that belongs to one runbook domain (named like a runbook, or listed as a member), and is
always refused under `runbooks.protected_paths` and under `.git`, `confluence-source` or
`confluence-updates`. Domains subdivide the runbook vault, are pairwise disjoint, each have
their own writer confined to their root, and a misconfigured domain disables the whole capture.
The capture never runs git; it only reads files to refuse a write while git is busy or a file
holds a conflict. See [Runbooks](runbooks.md#write-boundary) and
[Domains](runbooks.md#domains).

Scoped reader and writer adapters mediate filesystem operations, while index results,
chunk resolution, backlinks, resources, audit metadata, and the fixed ripgrep search root
are checked against the same scope dependency. The journal records `audit_query` and
`get_note_history` return pass note admission when they name a Markdown note, whether or
not the note still exists, and every string in their parameters is redacted like their
path. Recovery state is not filtered by note admission: a blocked operation on a sidecar,
an attachment or an excluded note still counts in `get_health`.

The underlying reader and durable writer retain their own path-containment checks.
`VaultScope` is the replacement seam for a future ACL or namespace policy; the
current implementation is not a multi-tenant isolation mechanism.

## Locked enterprise system policy (`policy.yaml`)

Administrators can deploy a read-only OS-level policy file outside user control so local
workstation settings cannot relax organizational security ceilings:

- Linux: `/etc/datacron/policy.yaml`
- macOS: `/Library/Application Support/Datacron/policy.yaml`
- Windows: `%ProgramData%\Datacron\policy.yaml` resolved from the OS kernel (`GetSystemWindowsDirectoryW`) and HKLM `SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\ProgramData`, ignoring user-overridable `PROGRAMDATA` and `SYSTEMDRIVE` environment variables
- Overlay / explicit override: `DATACRON_POLICY_FILE` (explicit file path; fails closed if missing or symlinked along any ancestor component via `datacron.core.link_guards`; merges taking the strictest security ceiling per field when an OS-level `policy.yaml` also exists)

Any malformed file, unknown field, invalid or catastrophic regex pattern (checked via the
shared AST-based `re._parser` guard in `datacron.core.regex_safety`), or symlinked path
component fails closed at startup. Policy ceilings stay enforced across `Settings.model_copy`,
Companion, `compact-memory`, `migrate-memory`, `setup`, `glossary import`, and
`runbook_capture`. Supported enforcement fields:

- `force_read_only`: enforces certified read-only mode (`DATACRON_READ_ONLY=true`) and refuses mutating registrations.
- `forbid_disable_secret_redaction`: refuses `DATACRON_REDACT_SECRETS=off`.
- `required_redact_secrets`: sets a non-overridable minimum (`log`, `retrieval`, or `all`).
- `require_strict_durability`: forces `DATACRON_DURABILITY=strict`.
- `block_secret_writes`: enables the write secret guard even if `DATACRON_BLOCK_SECRET_WRITES` is false.
- `allowed_tool_profiles`: restricts `DATACRON_TOOL_PROFILE` (for instance `["essential"]`).
- `allowed_write_roots`: enforces that every configured `DATACRON_WRITE_PATHS` entry lies within an approved parent root. Entries must be absolute paths: a relative entry, or a Windows root-relative one such as `\srv\x`, makes the policy fail to load.
- `extra_secret_redaction_patterns`: appends validated regular expressions to `SecretRedactor`.

Inspect and validate policies offline with `datacron policy validate <file>`,
`datacron policy show`, and `datacron policy schema`.

## Secret redaction

Secrets should not be stored in a Markdown vault. Use a secret manager and enable
volume encryption for the vault and `.datacron` sidecar at rest.

`DATACRON_REDACT_SECRETS` accepts:

- `off`: no optional FileLogger or retrieval redaction;
- `log`: FileLogger redaction only;
- `retrieval`: MCP retrieval redaction only;
- `all`: both boundaries, and the conservative default.

The durable operation journal always redacts detected values regardless of this
optional policy. This prevents an audit setting from making clear credentials
durable. Exact note history is not scrubbed because it is the reversible source
material, not an output log.

The default detector covers labelled passwords, tokens, keys and fingerprints
(including compound, quoted, and Markdown bold/italic/backtick-wrapped labels such as
`DB_PASSWORD=`, `"api_key":`, `**Password:**`, or YAML block scalars `|`/`>`, plus the
French labels `mot de passe` and `mdp`), Bearer and Basic
credentials, passwords in URL userinfo, common token prefixes (GitHub, GitLab,
HashiCorp Vault `hvs.`/`hvb.`, npm `npm_`, PyPI `pypi-`, Slack tokens and webhooks,
Stripe, Google API keys, OpenAI-style keys, Anthropic, JWTs), Azure Storage
`AccountKey=` credentials, AWS access keys, linear-time PEM and PGP private keys, and
secret-bearing heading slugs, while skipping already redacted `[REDACTED]` markers. Additional regular expressions can be supplied as a
JSON string list in `DATACRON_SECRET_REDACTION_PATTERNS` or through
`extra_secret_redaction_patterns` in `policy.yaml` (both validated through `datacron.core.regex_safety` to reject nested repetition, quantified alternation, repeated backreferences, and long runs of consecutive unbounded quantifiers). A custom expression may
define a named group called `secret` to preserve the surrounding match; otherwise
the complete match is replaced.

A custom pattern is not trusted to be fast. The static shape check above is only a first
filter: every custom pattern also runs under a hard runtime timeout (the `regex` module),
and `re` syntax stays the validity rule, so regex-only syntax such as fuzzy matching
`{e<=1}` or POSIX `[[:alpha:]]` is refused. If a pattern times out, Datacron fails closed:
a read returns a withheld marker instead of the text, a write is refused, and a log line is
withheld. A text whose scan timed out stays withheld or refused for up to five minutes
(a fixed time-to-live), then the pattern runs on it again. Built-in patterns are linear-time
and keep using `re`.

When `DATACRON_BLOCK_SECRET_WRITES=true` (or `block_secret_writes: true` in `policy.yaml`), ordinary
journaled and non-journaled vault writes, `apply_organization_manifest`, `runbook_capture`
(including its `source` metadata), and `revert_note` inspect target content, and all pass through
the same guard before commit. A write is refused with `SecretWriteBlockedError` when the resulting
note contains a high-confidence credential that the note did not already contain. The guard compares
the credentials found in the whole note before and after the write, so assembling a secret across
several writes is refused, including by deletion (removing a line that broke a PEM block or
separated a label from its value). A secret already stored in a note does not block later writes,
and a revert that restores a revision containing a secret the current note lacks is refused. In an
organization manifest, note payloads are checked whole, since they carry no previous content, and
`.datacron/VAULT.yaml` is compared with the current file: a secret already there does not block
another change. `mode="validate"` refuses what `mode="apply"` would refuse. The guard covers notes
and manifests, not the settings that a person writes with `datacron config set`, `glossary import`
or the Companion. Detected kinds: known token formats, `Authorization`/Bearer/Basic credentials,
passwords in URLs, `AccountKey=` and webhook credentials, PEM private keys, labelled assignments
with a secret-looking value (`password: ...`, `DB_PASSWORD=...`, also a value on the next line or in
a YAML block scalar at any depth), and custom patterns. Placeholders (`<token>`, `${VAR}`,
`{{ var }}`, `%VAR%`, `%(name)s`, `YOUR_TOKEN_HERE`, `your-token-here`, `[REDACTED]`) and plain
prose labels ("The token is stored in Vault", `password: documentation`) are ignored: a value made
of letters only counts only in assignment or environment form (`password=...`, `DB_PASSWORD: ...`),
and a Bearer or Basic token needs a digit or symbol, or a Basic value that decodes to
`user:password`. The dash form `password-Xk9mP2vL8q` is not detected on writes, because it cannot be
told apart from prose like `password-reset`. Point-in-time reads (`get_note(as_of=...)`) keep the
same redaction, confinement, and sandbox guarantees as live reads. Operators can also audit existing
admitted notes read-only with `datacron scan-secrets --format text|json|sarif` (or export a
pseudonymized support snapshot via `datacron doctor --support-bundle <file.json>`, which hashes
paths, scrubs local roots, and passes output through `SecretRedactor`).

Example:

```powershell
$env:DATACRON_REDACT_SECRETS = "all"
$env:DATACRON_SECRET_REDACTION_PATTERNS = '["INTERNAL-[0-9]{8}"]'
```

Redaction is deterministic loss prevention, not credential validation or vault
scrubbing. False positives are possible under the conservative default.

Heading metadata is checked against the complete parent note, including custom
multiline patterns. When a protected heading contributes to a chunk's ancestry,
maps, search results, backlinks and chunk navigation return an opaque chunk alias
instead of its heading slug. Pass that alias unchanged to `get_note`; it resolves
the indexed chunk and retains the normal stale-source checks. Stored chunk IDs,
note bytes and hashes are unchanged. Synthesized search snippets cannot reinsert
the protected heading through their context labels.

## Text removed from a note

When you remove text from a note, the search index is brought up to date in two steps.

- The next indexing of the note erases the old passage from the index file.
- Single words of that passage, and with some effort their order, can stay in the search part of the
  index until `datacron index` is run, or **Update the index** in the Companion. Reading a note and
  writes by an assistant do not run this cleanup. If another program is using the index, the command
  or the panel says so: close your AI assistants and run it again. A damaged index is not
  cleaned: rebuild it with `datacron reindex`.

**Text removed before this version** can still be in the index file. Close your AI assistants, then
run `datacron reindex` once, or click **Rebuild the whole index** on the **Vaults & Index** page. If
your memory has its own vault, give `--memory-vault` as well.

This covers the search index only. The note history and the backups keep earlier text by design, and
so do git histories. If the removed text was a password or a key, change it.

## Backup archives

`datacron export` and `datacron backup` write ZIP archives that are **not encrypted**. Only the
[locked copy](#locked-copy), made in the Companion, is encrypted. These archives hold your notes,
the history of the git repositories they take and, unless the archive is light or made with
`--no-history`, the previous versions of your notes. With `--include-docs`, or when the runbook
vault is the documents vault, they hold your private documents too. Secrets you have since removed
may still be in those histories, and secret redaction does not apply to archives. A synced
destination uploads what it receives: choose one only if that is acceptable. See [Backup, export and
import](backup-and-transfer.md).

## Locked copy

The Companion can make a locked copy: a ZIP holding one entry, the usual Datacron archive, locked
with WinZip AES-256 (AE-2) under a password of 8 words. The regular backups, `datacron export` and
the emergency copy are unchanged and readable.

**What the lock protects:** the content of that file, which includes the names of the notes and how
many there are.

**What anyone who has the file sees:** its name (date, time, sheet number), its size (close to that
of the compressed notes), the ZIP comment (format number and sheet number), the name of the entry
inside, which says the language, and its time. The sheet number is computed from the words (scrypt),
so copies made with the same words show the same number. For one copy, testing a guess against it
costs more than trying the lock itself. Someone who holds the copies of many different people can
sort the same guess among all of them at once by the sheet number, a gain of about 13 bits on 80.
The text left beside the copy says that it is a Datacron locked copy and how to open it; it holds no
words and no path.

**Strength.** The words hold 80 random bits. That is below 128 bits, the usual mark for a secret that
must last. The format fixes the derivation at PBKDF2-HMAC-SHA1 with 1,000 rounds, which slows each
guess very little, and nothing limits the number of guesses on a file someone has taken. The words
are drawn by Datacron, not chosen.

**What it does not protect against:**

- Loss or replacement: whoever can write to the folder can delete the file or put another in its
  place. A changed byte of the locked content is detected, and Datacron checks the whole copy before
  restoring. The file name and the sheet number are not covered. The lock does not say who made a
  copy: whoever knows the words can make another.
- Someone who has the words, or a program running on the computer that can read the screen, the
  keyboard or the clipboard. Datacron keeps the words in no file, setting or log, but the printed
  sheet holds them, and Windows may keep what you copy.
- The other copies of the notes: the notes on the computer, the regular backups, the emergency
  copies and the files taken out of a locked copy stay readable.
- While a copy is being made, the files are first copied, then the archive is built, both unlocked,
  in folders named `datacron-backup-...` of the temporary folder of the computer, and removed at the
  end. If the computer stops, if the process is killed or if another program keeps one of them open,
  they can stay there, to be deleted by hand, until a later Datacron copy or backup, or the opening of
  the panel, more than a day later, removes them.

The format can be opened without Datacron. It was tried here with the 7-Zip command line and the
`tar` of Windows, on small files; the 7-Zip window, Keka and PeaZip were not tried.
What comes out is readable and lands beside the copy: opened in a synced folder or on a stick, it
leaves the readable notes there, and a file deleted from an online account can stay in its recycle
bin.

## Content-hash output

`get_note` also returns the byte-exact note hash under both `content_hash` and
`note_content_hash`, plus the `content_hash_contract` identifier. Chunk reads
return `chunk_content_hash`, the SHA-256 of the indexed derived chunk content.
These fields are fixed-length lowercase hexadecimal digests, not raw note or
chunk content. They do not bypass the existing retrieval redaction, sandboxing,
or vault-scope checks; the only content-bearing fields remain subject to those
boundaries.

## Error disclosure

An unexpected system error returns the same opaque envelope from every tool:

```json
{"error": {"type": "RuntimeError", "message": "internal error",
           "code": "internal_error", "correlation_id": "d5eb466345ad"}}
```

Nothing about the host filesystem crosses the surface -- no `errno`, no `winerror`, no path, no
`strerror`. That is the boundary, and it is deliberate: a caller of the MCP surface is not
entitled to a map of the machine serving it.

The detail is not lost, it is local. The full exception, traceback included, goes to the
FileLogger under the same `correlation_id` the payload carries, so an operator holding an error
payload can find the one log line that explains it. Quote the `correlation_id`, not the message:
`code` is the stable field to branch on, and the message is prose.

Read it as `error.get("code")`. Most error payloads carry no `code` at all -- a refused argument
or a missing note reports `type` and `message` only -- so the field marks the classes of failure
worth branching on rather than every failure.

## Audited tool capabilities

The closed manifest is `datacron.mcp.security_manifest.MCP_TOOL_CAPABILITIES`.
The blocking injection-surface property compares it with the live `MCPServer` registry.
The only process-backed capability is `search_regex`, which starts the configured
ripgrep executable with explicit caller-provided pattern and glob arguments. When that
executable cannot be launched, `search_regex` starts no process at all: it compiles the
caller-provided pattern with Python `re`, which decides validity, and evaluates it with the
`regex` module (execution only, under the deadline) against indexed chunk bodies in
this process. That path refuses over-long patterns and known catastrophic shapes before
reading the index (a first filter, not the protection), then runs each line under a hard
timeout equal to the time left in the search deadline. On timeout the search ends with the
"regex fallback exceeded its advisory timeout" error and the worker thread stops. It is
still a best-effort path rather than a sandbox: ripgrep stays the preferred path and is
linear-time. No MCP tool provides network access, arbitrary process execution, eval,
or dynamic tool dispatch.

The server boundary accesses no private SDK manager. It delegates to the public
`MCPServer.call_tool` API, then translates an unknown tool name to JSON-RPC error `-32602`.
An absent resource also uses `-32602`, while an internal resource-read failure is sanitized to
`-32603` without exposing exception details.

## Companion local HTTP boundary

Datacron Companion binds exclusively to loopback `127.0.0.1` (`datacron companion`), serves a
single HTML document protected by a per-response Content Security Policy nonce and session
token header, validates `Host` and `Origin` on **both `GET` and `POST`** API routes, refuses
saving the user profile home root (`Path.home()`) as a vault topology target, and maps
`ReadOnlyModeError`, `PathConfinementError`, and `SystemPolicyError` to HTTP `403`.

The HTML page carries `Content-Security-Policy` (`frame-ancestors 'none'`),
`Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy: same-origin`. JSON
API responses carry `X-Frame-Options: DENY`, `Cross-Origin-Opener-Policy: same-origin` and
`Cross-Origin-Resource-Policy: same-origin`. Built-in error responses from the HTTP server
(unsupported methods, malformed requests) carry only fixed text.

The session token protects against web pages: CSRF, DNS rebinding, cross-origin reads and
framing. It does not authenticate local processes. Anything that can connect to `127.0.0.1`,
including another account's session on a shared host (Remote Desktop Session Host, multi-user
Linux), can load the page, read the token and act with the Companion user's vault, profile and
MCP registration rights, including repointing Companion at any folder that user can read and
then reading it through the API. Run Companion only where every local account is trusted, and stop it
(Ctrl+C) after use. Processes of the same user are out of scope because they can already read
the vault.
