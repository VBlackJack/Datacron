# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Typed MCP input and output contracts exposed through ``tools/list``."""

from __future__ import annotations

from typing import Any, Final, Literal, NotRequired, Required, TypeAlias

from typing_extensions import TypedDict

GetNoteFormat: TypeAlias = Literal["full", "map", "chunk", "metadata"]
# ``extra`` is a note served from a read-only DATACRON_EXTRA_READ_VAULTS mount; its
# payload also carries ``source_mount``, the mount prefix.
VaultSourceKind: TypeAlias = Literal["docs", "memory", "extra"]
EXTRA_SOURCE_VAULT: Final = "extra"
MemoryOrigin: TypeAlias = Literal["ai", "human", "merged"]
MemoryConfidence: TypeAlias = Literal["high", "medium", "low", "needs_verification"]
ContradictionScanMode: TypeAlias = Literal["scan", "confirm"]
ContradictionScanDetail: TypeAlias = Literal["summary", "full"]
HealthDetail: TypeAlias = Literal["summary", "full"]
OrganizationManifestMode: TypeAlias = Literal["validate", "apply"]
OrganizationManifestStatus: TypeAlias = Literal[
    "validated",
    "already_committed",
    "applied",
    "committed_index_incomplete",
    "committed_report_mismatch",
]
ContradictionClassName: TypeAlias = Literal[
    "CONTRADICTION",
    "RAFFINEMENT",
    "QUESTION_OUVERTE",
]
ContradictionMutationScope: TypeAlias = Literal["section", "whole_note"]


class ReconcileStatsOutput(TypedDict):
    """Index repair counters returned alongside repaired searches."""

    checked_notes: int
    indexed_notes_before: int
    reindexed_notes: int
    deleted_notes: int
    skipped_notes: int


class NoteSummaryOutput(TypedDict):
    """Stable note metadata returned by ``list_notes``."""

    id: str
    rel_path: str
    title: str
    tags: list[str]
    aliases: list[str]
    frontmatter: dict[str, Any]
    created: str
    updated: str
    metadata_truncated: NotRequired[bool | None]
    source_vault: NotRequired[VaultSourceKind]
    source_mount: NotRequired[str]
    writable: NotRequired[bool]


class SessionContextOutput(TypedDict, total=False):
    """Bounded initialization; returned context is not a behavior attestation."""

    contract: dict[str, str]
    capabilities: dict[str, bool]
    evidence: str
    sources: list[dict[str, Any]]
    unavailable: int
    omitted: int
    coverage: str
    index_repaired: bool
    identity: str
    truncated: bool
    subject_state: dict[str, Any] | None
    runbook: dict[str, str] | None
    warnings: list[str] | None


class PreparedFollowUpOutput(TypedDict, total=False):
    """Read-only validation and existing-writer plans, never a committed receipt."""

    status: str
    committed: bool
    writes_enabled: bool
    validation: str
    plans: list[dict[str, Any]]
    already_recorded: list[str]
    next_action: str


class GetFollowUpOutput(TypedDict, total=False):
    """Latest structured revisions within explicitly requested live notes."""

    records: list[dict[str, Any]]
    returned: int
    legacy_notes: int
    coverage: str
    truncated: bool
    omitted: int
    total: int
    offset: int
    next_offset: int | None
    snapshot_hash: str


class ListNotesOutput(TypedDict):
    """Successful ``list_notes`` payload."""

    notes: list[NoteSummaryOutput]
    total: int
    returned: int
    offset: int
    next_offset: int | None
    truncated: bool
    limit_applied: int
    skipped_unreadable_notes: NotRequired[int | None]
    index_repair_skipped: NotRequired[bool | None]


class HeadingOutput(TypedDict):
    """One heading in a note map."""

    level: int
    text: str
    path: str
    chunk_id: str


class NoteSectionOutput(TypedDict):
    """Selected heading subtree; physical line bounds are inclusive and 1-based."""

    heading_path: list[str]
    heading_occurrence: int
    matching_headings: int
    line_start: int
    line_end: int


class FreshnessOutput(TypedDict, total=False):
    """Review verdict on ``last_verified``; present only when the vault sets review windows."""

    status: Required[str]
    rule_tag: str | None
    review_after_days: int | None
    last_verified: str | None
    age_days: int | None


class GetNoteOutput(TypedDict, total=False):
    """Successful ``get_note`` payload across body, map, chunk, and metadata formats."""

    format: Required[GetNoteFormat]
    rel_path: Required[str]
    id: str | None
    note_id: str | None
    title: str | None
    tags: list[str] | None
    aliases: list[str] | None
    frontmatter: dict[str, Any] | None
    created: str | None
    updated: str | None
    content_hash: str | None
    note_content_hash: str | None
    chunk_content_hash: str | None
    content_hash_contract: str | None
    content: str | None
    estimated_tokens: int | None
    returned_estimated_tokens: int | None
    offset: int | None
    limit_applied: int | None
    total_chars: int | None
    returned_chars: int | None
    next_offset: int | None
    truncated: bool | None
    section: NoteSectionOutput | None
    headings: list[HeadingOutput] | None
    chunk_count: int | None
    chunk_id: str | None
    header_path: str | None
    line_start: int | None
    line_end: int | None
    prev_chunk_id: str | None
    next_chunk_id: str | None
    metadata_truncated: bool | None
    metadata_json: str | None
    total: int | None
    returned: int | None
    source_vault: VaultSourceKind | None
    source_mount: str | None
    writable: bool | None
    freshness: FreshnessOutput
    as_of: str
    historical: bool
    historical_timestamp: str
    historical_op_id: str


class SearchResultOutput(TypedDict):
    """One ranked retrieval hit."""

    chunk_id: str
    note_id: str
    note_rel_path: str
    header_path: str
    section_title: str | None
    chunk_type: str
    score: float
    snippet: str
    line_start: int
    line_end: int
    token_count: int
    note_matches: NotRequired[int | None]
    lifecycle: NotRequired[str | None]
    source_vault: NotRequired[VaultSourceKind]
    source_mount: NotRequired[str]
    writable: NotRequired[bool]
    freshness: NotRequired[FreshnessOutput]


class SearchFiltersOutput(TypedDict, total=False):
    """Scope filters actually applied to one ``search_text`` call."""

    folder: str | None
    tags: list[str]
    frontmatter: dict[str, str]


class SearchTextOutput(TypedDict, total=False):
    """Successful ``search_text`` payload."""

    query: Required[str]
    results: Required[list[SearchResultOutput]]
    returned: Required[int]
    limit_applied: Required[int]
    truncated_for_tokens: Required[bool]
    limit_reached: Required[bool]
    skipped_unreadable_notes: int | None
    index_repair_skipped: bool | None
    filters: SearchFiltersOutput | None
    grouped_by_note: bool | None
    index_repair: ReconcileStatsOutput | None
    timings_ms: dict[str, float] | None


class ContradictionSectionReferenceOutput(TypedDict):
    """One section-level assertion reference.

    ``chunk_id`` is null when the heading it derives from was redacted, because
    the id embeds that heading. ``chunk_id_redacted`` says which of the two
    happened, so a caller never has to read the absence as an index fault.
    """

    note_id: str
    note_rel_path: str
    header_path: str
    chunk_id: str | None
    chunk_id_redacted: bool
    line_start: int
    line_end: int


class ContradictionEvidenceOutput(TypedDict):
    """Bounded excerpts supporting one candidate."""

    target: str
    source: str


class ContradictionMutationSummaryOutput(TypedDict):
    """Read-only summary of one content-addressed mutation proposal."""

    proposal_token: str
    classification: ContradictionClassName
    scope: ContradictionMutationScope
    tool: Literal["patch_note_section", "set_frontmatter"]
    block: str | None


ContradictionCandidateOutput = TypedDict(
    "ContradictionCandidateOutput",
    {
        "candidate_id": str,
        "score": float,
        "class": ContradictionClassName,
        "classification_options": list[ContradictionClassName],
        "rationale": str,
        "evidence": ContradictionEvidenceOutput,
        "target": ContradictionSectionReferenceOutput,
        "source": ContradictionSectionReferenceOutput,
        "addressable": bool,
        "manual_action": str | None,
        "suggested_mutation": ContradictionMutationSummaryOutput | None,
        "alternative_mutations": list[ContradictionMutationSummaryOutput],
    },
)


class ContradictionLimitsOutput(TypedDict):
    """Configured hard scan bounds."""

    max_sections: int
    max_pairs: int
    max_candidates: int
    max_per_note_pair: int


class PatchSectionCallArgumentsOutput(TypedDict):
    """Exact arguments for the section-level write path."""

    rel_path: str
    heading: str
    new_content: str
    expected_hash: str
    heading_level: int


class InvalidateNoteCallArgumentsOutput(TypedDict):
    """Exact arguments for whole-note temporal invalidation."""

    rel_path: str
    invalid_at: str
    invalidated_by: str
    expected_hash: str


class ContradictionWriteCallOutput(TypedDict):
    """One existing write tool and its complete arguments."""

    tool: Literal["patch_note_section", "set_frontmatter"]
    arguments: PatchSectionCallArgumentsOutput | InvalidateNoteCallArgumentsOutput


class ContradictionWorkflowOutput(TypedDict):
    """Client-owned execution and retrieval verification instructions."""

    execute: str
    verify: str
    verification_tool: Literal["search_text"]
    verification_query: str


class ContradictionConfirmationOutput(TypedDict):
    """Accepted read-only proposal ready for an explicit client write."""

    proposal_token: str
    classification: ContradictionClassName
    scope: ContradictionMutationScope
    write_call: ContradictionWriteCallOutput
    workflow: ContradictionWorkflowOutput


class ContradictionScanOutput(TypedDict, total=False):
    """Successful scan or confirmation response.

    Every non-required key must also accept ``None``: structured-output
    serialization materializes absent optional keys as ``None`` before the
    low-level server validates the result against this schema, so a
    non-nullable optional key can never validate.
    """

    schema_version: Required[int]
    mode: Required[ContradictionScanMode]
    candidates: list[ContradictionCandidateOutput] | None
    candidate_count: int | None
    examined_pairs: int | None
    section_count: int | None
    vault_section_count: int | None
    sections_truncated: bool | None
    limits: ContradictionLimitsOutput | None
    deterministic_order: str | None
    index_repair: ReconcileStatsOutput | None
    index_repair_skipped: bool | None
    elicitation_action: Literal["accept", "decline", "cancel", "rejected"] | None
    elicitation_reason: str | None
    confirmation: ContradictionConfirmationOutput | None


class HealthIndexOutput(TypedDict):
    """Index evidence included in operational health."""

    generation: int
    generation_hash: str
    last_reindex: str | None
    notes_count: int
    vault_notes_count: int
    chunks_count: int
    consistent_with_vault: bool
    stale_entries: int
    hash_divergences: int
    staleness_seconds: float | None


class HealthViolationOutput(TypedDict, total=False):
    """One finding with an addressable path and an opaque baseline fingerprint."""

    kind: Required[str]
    key: Required[str]
    fingerprint: Required[str]
    rel_path: Required[str]
    target: str
    classification: str
    details: dict[str, str]


class HealthFlaggedPathsOutput(TypedDict):
    """Raw mixed-EOL paths and sanitized read, decode, or frontmatter error descriptions."""

    mixed_eol_notes: list[str]
    frontmatter_parse_errors: list[str]


class HealthFindingsOutput(TypedDict):
    """Bounded detailed reliability findings."""

    violations: list[HealthViolationOutput]
    flagged_paths: HealthFlaggedPathsOutput
    total: int
    returned: int
    limit_applied: int
    truncated: bool


class HealthIntegrityOutput(TypedDict, total=False):
    """Vault integrity counters and optional detailed findings."""

    notes_count: Required[int]
    id_mismatches: Required[int]
    broken_wikilinks: Required[int]
    broken_wikilinks_misdirected: Required[int]
    mixed_eol_notes: Required[int]
    supersedes_cycles: Required[int]
    frontmatter_parse_errors: Required[int]
    detail: Required[HealthDetail]
    findings: HealthFindingsOutput


class HealthChecksumOutput(TypedDict):
    """Point-in-time vault checksum evidence."""

    algorithm: str
    value: str
    notes_count: int
    scope: str
    claim: str


class InvariantSummaryOutput(TypedDict):
    """Counts by reliability evidence status."""

    proven: int
    baseline_tracked: int
    deferred: int


class HealthInvariantsOutput(TypedDict):
    """Reliability invariant evidence included in operational health."""

    summary: InvariantSummaryOutput
    statuses: dict[str, str]
    scope_notes: dict[str, str]


class HealthRecoveryOperationOutput(TypedDict):
    """Content-free evidence for one operation that requires explicit repair."""

    operation_id: str
    rel_path: str
    reason: str
    expected_before_hash: str | None
    expected_after_hash: str
    disk_hash: str | None


class HealthRecoveryOutput(TypedDict):
    """Bounded recovery evidence included in operational health."""

    required: bool
    pending_batch: NotRequired[bool]
    blocked_operations: int
    unexpected_entries: list[str]
    operations: list[HealthRecoveryOperationOutput]


class HealthBackupOutput(TypedDict):
    """Regular backup of the memory vault: no path and no value from the vault."""

    configured: bool
    last_success: str | None
    last_complete: str | None
    late: bool
    last_error: str | None


class GetHealthOutput(TypedDict):
    """Successful ``get_health`` payload."""

    status: Literal["healthy", "degraded", "critical"]
    server_version: str
    read_only: bool
    index: HealthIndexOutput
    integrity: HealthIntegrityOutput
    vault_checksum: HealthChecksumOutput
    durability: dict[str, Any]
    recovery: HealthRecoveryOutput
    backup: HealthBackupOutput
    scrubber: dict[str, Any]
    invariants: HealthInvariantsOutput
    guidance: NotRequired[list[dict[str, str]]]


class CreatedNoteOutput(TypedDict):
    """Identity of a newly created memory note."""

    id: str
    rel_path: str
    title: str


class SuccessfulWriteOutput(TypedDict):
    """Required fields shared by ordinary writes and historical receipts."""

    content_hash: str
    indexed: bool


class CreateNoteOutput(SuccessfulWriteOutput, total=False):
    """Successful ``create_note_ai`` payload."""

    created: CreatedNoteOutput | None
    organization: dict[str, Any] | None

    operation_id: str | None
    committed: bool | None
    replayed: bool | None
    rel_path: str | None


class AppendedNoteOutput(TypedDict):
    """Target of a journal append."""

    rel_path: str
    heading: str


class AppendJournalOutput(SuccessfulWriteOutput, total=False):
    """Successful ``append_journal`` payload."""

    appended: AppendedNoteOutput | None

    operation_id: str | None
    committed: bool | None
    replayed: bool | None
    rel_path: str | None


class UpdatedFrontmatterOutput(TypedDict):
    """Frontmatter fields updated on a note."""

    rel_path: str
    fields: list[str]


class SetFrontmatterOutput(SuccessfulWriteOutput, total=False):
    """Successful ``set_frontmatter`` payload."""

    updated: UpdatedFrontmatterOutput | None

    operation_id: str | None
    committed: bool | None
    replayed: bool | None
    rel_path: str | None


class PatchedPreambleOutput(TypedDict):
    """Note selected by a successful preamble patch."""

    rel_path: str


class PatchNotePreambleOutput(SuccessfulWriteOutput, total=False):
    """Successful ``patch_note_preamble`` payload."""

    patched: PatchedPreambleOutput | None

    operation_id: str | None
    committed: bool | None
    replayed: bool | None
    rel_path: str | None


class PatchedSectionOutput(TypedDict):
    """Section selected by a successful patch."""

    rel_path: str
    heading: str
    level: int
    heading_occurrence: NotRequired[int]


class PatchNoteSectionOutput(SuccessfulWriteOutput, total=False):
    """Successful ``patch_note_section`` payload."""

    patched: PatchedSectionOutput | None

    operation_id: str | None
    committed: bool | None
    replayed: bool | None
    rel_path: str | None


class DeletedSectionOutput(TypedDict):
    """Section selected by a successful deletion."""

    rel_path: str
    heading: str
    level: int
    heading_occurrence: NotRequired[int]


class DeleteNoteSectionOutput(SuccessfulWriteOutput, total=False):
    """Successful ``delete_note_section`` payload."""

    deleted: DeletedSectionOutput | None

    operation_id: str | None
    committed: bool | None
    replayed: bool | None
    rel_path: str | None


class RenamedSectionOutput(TypedDict):
    """Section title changed by a successful rename."""

    rel_path: str
    old_heading: str
    new_heading: str
    level: int
    heading_occurrence: NotRequired[int]


class RenameNoteSectionOutput(SuccessfulWriteOutput, total=False):
    """Successful ``rename_note_section`` payload."""

    renamed: RenamedSectionOutput | None

    operation_id: str | None
    committed: bool | None
    replayed: bool | None
    rel_path: str | None


class MoveNoteSectionOutput(TypedDict, total=False):
    """Content-free section move preview or durable write receipt."""

    selection: dict[str, int] | None
    content_hash: str | None
    indexed: bool | None
    before_hash: str | None
    projected_hash: str | None
    operation_id: str | None
    committed: bool | None
    replayed: bool | None
    rel_path: str | None


class RevertedNoteOutput(TypedDict):
    """Identity and history target of a successful revert."""

    id: str
    rel_path: str
    to_hash: str


class RevertNoteOutput(SuccessfulWriteOutput, total=False):
    """Successful ``revert_note`` payload."""

    reverted: RevertedNoteOutput | None

    operation_id: str | None
    committed: bool | None
    replayed: bool | None
    rel_path: str | None


class ApplyOrganizationManifestOutput(TypedDict):
    """Content-free validation or application receipt for one organization bundle."""

    schema_version: int
    mode: OrganizationManifestMode
    status: OrganizationManifestStatus
    manifest_sha256: str
    payload_set_sha256: str
    scope_digest: str | None
    config_before_sha256: str | None
    projected_report_sha256: str
    final_report_sha256: str | None
    operation_count: int
    derived_operation_count: int
    identity_sidecar_replaced: bool
    identity_sidecar_case_canonicalization_count: int
    identity_sidecar_case_canonicalization_sha256: str
    total_payload_bytes: int
    confirmation_token: str
    batch_id: str | None
    applied_operations: int | None
    already_committed: bool | None
    indexed: bool | None
    committed_error_code: str | None
    committed_error_message: str | None
