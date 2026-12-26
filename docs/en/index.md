# Datacron documentation

**English** | [Français](../fr/index.md)

Entry point for all documentation. Datacron gives your AI assistant a memory that lasts
between conversations: it saves decisions, people and project facts as plain Markdown notes on
your computer, finds them when you ask, and lets you see and undo everything it wrote. It is a
local MCP server that queries and maintains a Markdown vault from Claude, without sending the
whole vault into the context.

## Get started

| Document | For what |
|---|---|
| [Install on Windows (start here)](installation-windows.md) | The `Datacron-Setup.exe` installer: double-click, no Python, automatic client registration, `Datacron Companion` shortcut, reinstall, silent mode, uninstall. |
| [User guide](user-guide.md) | Day-to-day use from your assistant: search, read, write, supervise, provenance metadata (`source_vault`, `writable`), and example requests. |
| [Backup, export and import](backup-and-transfer.md) | In the panel (**Datacron Companion**): the emergency copy to a USB stick, the locked copy for the internet or a stick, getting your notes back, choosing where the backups go. On the command line: `datacron export`, `import` and `backup`. Also archive content, destinations, schedule, retention and restore. |
| [Frequently asked questions](faq.md) | Symptom-first fixes for vault selection, write access, clients, index freshness, reset, uninstall, and logs. |
| [README](../../README.md) | Overview, capabilities, current measurements. |
| [Installation and configuration guide](setup.md) | Install, initialize a vault (Single-Vault, Dual-Vault, or Multi-Vault), wire up MCP clients, launch `datacron companion`, run `migrate-memory`, `graph-health`, `compact-memory`, and `config get/set`. |
| [Use Datacron with Ollama](ollama.md) | Connect Ollama to Datacron's stdio MCP server through an explicit bridge with documented evidence limits. |
| [Memory discipline](memory-discipline.md) | Common initialization, people enrichment, sourced follow-up and client diagnostics. |
| [Essential tool profile](essential-profile.md) | The 5-tool surface (`remember`, `recall`, `what_changed`, `get_note`, `get_health`), selected with `DATACRON_TOOL_PROFILE` or `datacron setup --tool-profile`. |

## Understand how it works

| Document | For what |
|---|---|
| [Vault conventions (SPEC)](spec.md) | Vault contract: `.datacron/` sidecar, frontmatter, trust model, wikilinks, chunks, audit, versioning. |
| [Vault organization](organization.md) | The `organization` block in `VAULT.yaml`: tags, folders, naming templates, size ceilings, and `datacron reorganize`, which measures the gap read-only. |
| [Runbooks](runbooks.md) | One runbook per project in the runbook vault (`DATACRON_RUNBOOK_VAULT`), created from the `runbooks` template of `VAULT.yaml` and filled by `runbook_capture`. |
| [Architecture and public surface](architecture.md) | Technical architecture and exposed surface. |
| [Freshness contract v1](freshness-contract-v1.md) | Index freshness guarantees. |

## Security, integrity, operations

| Document | For what |
|---|---|
| [Security boundary](security-boundary.md) | Read/write confinement, locked `policy.yaml` ceilings, `block_secret_writes`, guarantees, local threat model. |
| [Integrity scrubber](integrity-scrubber.md) | Silent-corruption detection, canaries, scrub passes. |
| [Operational health and durability](operational-health.md) | Certified read-only mode, durability policy, `get_health`, `doctor`, `stats`, `scan-secrets`, `check`. |
| [Enterprise adoption guide](enterprise-adoption.md) | Organization deployment profiles (`enterprise-readonly`, `team-runbook`), `policy`/`template`, `doctor --support-bundle`, `stats`, `scan-secrets`, `check`, `audit export`, and governance templates. |

## Work day to day

| Document | For what |
|---|---|
| [Daily workflows and measured validation](daily-workflows.md) | Session orientation, sourced follow-up, write progress and archive workflows, with the measured evidence behind each. |
| [Read and reorganize note sections](note-sections.md) | Select, move, rename and delete sections from a note's heading outline; configure the sections a session reads. |
| [Read your notes without a connection](human-library.md) | Prepare a browsable Markdown library of the vault for Obsidian or a file browser, review it, then apply its manifest. |

## Reference

| Document | For what |
|---|---|
| [Reliable writes and retrieval quality](improvements.md) | `request_id` replay of ordinary writes, indexing contracts and retrieval quality measurements. |
| [Complete contradiction proposals](contradiction-proposals.md) | How a contradiction proposal stays complete within its budget, with dated source references and sandboxed evidence. |
| [Follow-up storage and presentation](follow-up-storage.md) | What `prepare_follow_up` stores and how `get_follow_up` presents it. |
| [Frontmatter audit fields](frontmatter-audit.md) | The lifecycle fields a frontmatter write records in the operation journal. |
| [Proposal token lifetime](proposal-token-lifetime.md) | A `cs2:` proposal token carries a proposal date, not a time to live. |

## Release notes

| Document | For what |
|---|---|
| [Datacron 2026.0913.02: offline library](offline-library-release-notes.md) | The release that added the local Markdown library. |
| [Datacron 2026.0910.02: surface test fixes](surface-fixes-release-notes.md) | Heading trails with actual Markdown levels and the reindex they require. |
