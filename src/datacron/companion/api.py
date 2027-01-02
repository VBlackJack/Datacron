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
"""Backend API controller for the Datacron Companion graphical control panel."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import threading
import time
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from functools import cache
from http import HTTPStatus
from pathlib import Path
from typing import Any, Final, TypeVar

import yaml

from datacron import __version__
from datacron.audit_export import (
    audit_export_result,
    export_audit_csv,
    export_audit_json,
    parse_audit_timestamp,
)
from datacron.backup import BackupError, printable
from datacron.backup.archive import MANIFEST_NAME, read_bounded, refuse_unknown_methods
from datacron.backup.configure import local_copy_refused
from datacron.backup.destinations import (
    ASKED_LOOK_SECONDS,
    FolderLook,
    counts_as_synced,
    is_network_path,
    is_synced,
    on_other_disk,
    unreachable_folder,
)
from datacron.backup.runner import KIND_DESTINATION, STATUS_DONE, run_backup
from datacron.backup.settings import (
    DEFAULT_INTERVAL_HOURS,
    REMINDER_DAYS,
    ArchiveRecord,
    BackupProfile,
    key_digest,
    local_backups_dir,
    profile_key,
    read_profiles,
)
from datacron.backup.status import (
    DAILY_LATE_DAYS,
    BackupStatus,
    describe_emptied,
    describe_last_error,
    is_absent_folder_error,
    last_run_left_documents_out,
    late_after_hours,
    profiles_of_documents,
    reminder_chosen,
    way_out,
)
from datacron.backup_health import configure_command, find_profile, read_backup_health
from datacron.bootstrap import _format_vault_yaml, initialize_vault
from datacron.companion import backups, emergency, locked, restore
from datacron.companion.folders import (
    CompanionRefusalError,
    FolderState,
    check_folder,
    clean_folder_text,
)
from datacron.companion.wording import folded_text
from datacron.config_contract import (
    ALLOWED_CLI_TIMEOUTS,
    VAULT_CONFIG_MAX_BYTES,
    CompanionProfile,
    CompanionProfileSnapshot,
    ConfigCasConflictError,
    ConfigContractError,
    ConfigPendingBatchError,
    ConfigValidationError,
    VaultConfigSnapshot,
    read_companion_profile,
    read_vault_config_snapshot,
    write_companion_profile_cas,
    write_vault_config_cas,
)
from datacron.core.config import (
    COMPANION_REVERT_ACTOR,
    MEMORY_SUBFOLDER_NAME,
    SIDECAR_DIR_NAME,
    VALID_DURABILITY_MODES,
    VAULT_CONFIG_FILENAME,
    RootTopologyError,
    Settings,
    VaultConfig,
    enforce_system_policy,
    get_settings,
    load_vault_config,
    validate_extra_vault_prefix,
    validate_root_topology,
)
from datacron.core.durability import ReadOnlyModeError
from datacron.core.logger import get_logger
from datacron.core.memory_protocol import PROTOCOL_BLOCK, SESSION_START_INSTRUCTION
from datacron.core.paths import (
    PathConfinementError,
    effective_memory_root,
    is_within,
    sidecar_index_db,
    sidecar_vault_config,
    strip_prefix_from_error,
)
from datacron.core.policy import (
    EnterprisePolicy,
    SystemPolicyError,
    env_names_an_unreadable_folder,
    is_surely_within,
    load_system_policy,
    resolve_or_keep_spelling,
)
from datacron.core.sandbox import unwrap_vault_content
from datacron.core.scope import NoteAdmissionError, admits_note_path
from datacron.core.security import SecretRedactor
from datacron.core.vault import NoteAdmissionPolicy, build_configured_reader
from datacron.doctor import (
    finding_is_damage,
    index_failure,
    ineffective_read_only_line,
    quick_check_index,
    run_doctor_async,
)
from datacron.graph_health import analyze_vault_graph
from datacron.i18n import DEFAULT_LOCALE, SUPPORTED_LOCALES, t
from datacron.indexing.chunker import MarkdownChunker
from datacron.indexing.fts5_store import (
    SQLiteFTS5Store,
    is_index_damaged,
    is_index_unreadable,
    is_index_without_tables,
)
from datacron.indexing.rebuild import (
    IndexRebuildError,
    has_sqlite_sidecars,
    rebuild_index_atomic,
    remove_rebuild_leftovers,
)
from datacron.indexing.reconcile import reconcile
from datacron.indexing.ripgrep import RipgrepWrapper
from datacron.installers.env_merge import (
    ENV_MEMORY_ROOT,
    ENV_READ_ONLY,
    ENV_VAULT_ROOT,
    ENV_WRITE_PATHS,
    env_flag_enabled,
    env_names_vault,
    split_env_paths,
)
from datacron.installers.mcp_clients import (
    ALL_CLIENT_IDS,
    CLAUDE_DESKTOP,
    CURSOR,
    SCOPE_PROJECT,
    SCOPE_USER,
    ClientTarget,
    InstallOutcome,
    MCPClientError,
    client_display_name,
    detect_clients,
    discover_targets,
    discover_unregistration_targets,
    read_datacron_env,
)
from datacron.mcp.server import DatacronApp, build_app
from datacron.mcp.tools.payloads import collect_internal_causes
from datacron.mcp.tools.read import list_notes_impl
from datacron.mcp.tools.retrieval import protect_note_title
from datacron.mcp.tools.search import search_regex_impl, search_text_impl
from datacron.memory_compaction import (
    DEFAULT_COMPACTION_DAYS,
    CompactionIndexError,
    compact_vault_memory,
)
from datacron.migration import (
    MigrationError,
    MigrationResult,
    client_reconfiguration_failed,
    migrate_vault_to_dual,
)
from datacron.setup_wizard import (
    CLIENT_ALL,
    CLIENT_CHOICES,
    CLIENT_NONE,
    INSTALL_SCOPE_BOTH,
    INSTALL_SCOPE_CHOICES,
    INSTALL_SCOPE_PROJECT,
    INSTALL_SCOPE_USER,
    SetupPlan,
    SetupResult,
    _inherit_memory_vault,
    default_write_paths,
    existing_client_settings,
    get_user_write_env,
    no_target_warning,
    resolve_policy_tool_profile,
    run_setup,
)
from datacron.stats import compute_vault_stats_async

__all__ = [
    "companion_i18n_bundle",
    "companion_locale",
    "export_companion_audit",
    "get_companion_doctor",
    "get_companion_graph_health",
    "get_companion_history",
    "get_companion_state",
    "get_companion_stats",
    "list_companion_notes",
    "run_companion_backup",
    "run_companion_compaction",
    "run_companion_graph_health",
    "run_companion_mcp_setup",
    "run_companion_memory_compaction",
    "run_companion_migration",
    "run_companion_search",
    "run_companion_sync",
    "save_companion_preferences",
    "save_companion_topology",
    "save_vault_config",
    "search_companion",
]

_MAX_HISTORY_RECORDS: Final[int] = 25
_NOTES_DEFAULT_LIMIT: Final[int] = 50
_NOTES_MAX_LIMIT: Final[int] = 200
_NOTES_MAX_OFFSET: Final[int] = 100_000
_SEARCH_DEFAULT_LIMIT: Final[int] = 15
_SEARCH_MAX_LIMIT: Final[int] = 100
# Matching lines a pattern search keeps for one note, so a long one cannot hide the others.
_SEARCH_PATTERN_LINES_PER_NOTE: Final[int] = 10
# Room for that many matching lines: the usual budget cuts them far sooner.
_SEARCH_PATTERN_MAX_TOKENS: Final[int] = 100_000
_HISTORY_MAX_LIMIT: Final[int] = 200
_COMPACTION_MAX_DAYS: Final[int] = 3650
# A profile written by somebody else while a migration ran is re-read and merged once more
# before the migration reports the profile as not updated.
_PROFILE_WRITE_ATTEMPTS: Final[int] = 2
_PREFERENCE_FIELDS: Final[frozenset[str]] = frozenset(
    {"ui_language", "cli_timeout_seconds", "durability"}
)
# Preferences that only change how the Companion talks to this user, never what a
# server writes: allowed while read-only mode or the policy force_read_only is active.
_READ_ONLY_SAFE_PREFERENCES: Final[frozenset[str]] = frozenset({"ui_language"})
_GLOB_METACHARACTERS: Final[str] = "*?["
_MEMORY_SOURCE_PROFILE: Final[str] = "profile"
_MEMORY_SOURCE_ENVIRONMENT: Final[str] = "environment"
_MEMORY_SOURCE_NONE: Final[str] = "none"
_READ_ONLY_SOURCE_NONE: Final[str] = "none"
_READ_ONLY_SOURCE_SETTINGS: Final[str] = "settings"
_READ_ONLY_SOURCE_POLICY: Final[str] = "policy"

_BACKUP_NO_VAULT: Final[str] = "no_vault"
# States in which the panel does not offer to choose a folder: the command stays the way.
_BACKUP_NO_CHOICE: Final[frozenset[str]] = frozenset({"moved", "unreadable"})
_PANEL_BACKUP_REASONS: Final[Mapping[str, str]] = {
    "backup.error.scope_not_acknowledged": "backup_scope",
    "backup.error.acknowledge_required": "backup_not_accepted",
    "backup.error.destination_unavailable": "backup_unavailable",
    "backup.error.destination_unmarked": "backup_unmarked",
    "backup.error.destination_lost": "backup_lost",
    "backup.error.inside_vault": "backup_inside_vault",
    "backup.error.outside_allowed_roots": "backup_policy",
    "backup.error.not_a_vault": "backup_not_a_vault",
    "backup.error.settings_invalid": "backup_settings_unreadable",
}

_FOLDER_FIELDS: Final[tuple[str, str]] = ("vault_path", "memory_vault_path")
_EXTRA_FIELD: Final[str] = "extra_read_vaults"
_VAULT_CONFIG_FIELDS: Final[tuple[str, ...]] = ("excluded_folders", "query_expansion")
# Refusal codes of the folder states a route cannot work with.
_STATE_CODES: Final[dict[FolderState, str]] = {
    "missing": "folder_missing",
    "not_folder": "not_folder",
    "unreachable": "unreachable",
}


def companion_locale(profile_path: Path | None = None) -> str:
    """Return the Companion user's UI language, falling back to the default locale."""
    try:
        lang = read_companion_profile(profile_path).profile.ui_language
    except (OSError, ValueError):
        return DEFAULT_LOCALE
    return lang if lang in SUPPORTED_LOCALES else DEFAULT_LOCALE


def _parse_bounded_int(
    value: Any,
    *,
    field_name: str,
    default: int,
    minimum: int,
    maximum: int,
    locale: str = DEFAULT_LOCALE,
) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(t("companion.errors.integer_required", locale=locale, field=field_name))
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            t("companion.errors.integer_required", locale=locale, field=field_name)
        ) from exc
    if parsed < minimum or parsed > maximum:
        raise ValueError(
            t(
                "companion.errors.integer_range",
                locale=locale,
                field=field_name,
                minimum=minimum,
                maximum=maximum,
            )
        )
    return parsed


_LOGGER = get_logger("datacron.companion")
_LEFT_OUT_NOTES_SHOWN: Final[int] = 20

_COMPANION_I18N_SECTIONS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (
        "app",
        (
            "title",
            "subtitle",
            "connected",
            "labelled",
            "refresh",
            "language_label",
            "busy",
            "refreshed",
            "bool_true",
            "label_value",
            "bool_false",
            "banner_read_only_settings",
            "banner_read_only_policy",
            "banner_read_only_configure",
            "banner_read_only_ineffective",
            "banner_policy_active",
            "banner_profile_invalid",
            "error_status",
            "warning_status",
            "discard_edits_confirm",
            "disabled_read_only",
            "disabled_write_off",
            "disabled_preview_required",
            "disabled_filter_pending",
            "disabled_nothing_to_archive",
            "disabled_folder_missing",
            "disabled_unsaved",
            "locked_by_policy",
            "folder_banner",
            "folder_banner_both",
            "folder_banner_locks",
            "old_window",
            "config_invalid_page",
            "folder_still_missing",
            "folder_still_missing_both",
            "folder_check_again",
            "panel_stopped",
            "no_answer",
            "disconnected",
            "progress_sync",
            "progress_rebuild",
            "progress_migration",
            "progress_cleanup",
            "progress_compaction",
            "progress_named",
            "progress",
            "loading",
            "load_failed",
            "retry",
            "lang_fr",
            "lang_en",
            "document_title",
            "choose_folder_first",
            "when_today",
            "when_yesterday",
            "disabled_checking",
            "read_only_way_settings",
            "read_only_way_policy",
            "language_not_saved",
        ),
    ),
    (
        "nav",
        (
            "primary_aria",
            "home",
            "vaults",
            "search",
            "graph",
            "mcp",
            "history",
            "inbox",
            "doctor",
            "settings",
        ),
    ),
    (
        "home",
        (
            "headline",
            "status_unconfigured",
            "status_dual",
            "status_single",
            "status_profile_invalid",
            "status_config_invalid",
            "status_index_damaged",
            "status_assistant_unnamed",
            "status_folder_missing",
            "status_no_note",
            "status_no_assistant",
            "status_assistant_other_folders",
            "status_assistant_unreadable",
            "mode_dual",
            "mode_single",
            "mode_unconfigured",
            "cta_configure",
            "cta_sync",
            "cta_search",
            "card_notes",
            "card_chunks",
            "card_mode",
            "getting_started_title",
            "step1_title",
            "step2_title",
            "step3_title",
            "step4_title",
            "backup_title",
            "backup_run",
            "backup_none",
            "backup_moved",
            "backup_ok",
            "backup_waiting",
            "backup_late",
            "backup_failed",
            "backup_incomplete_one",
            "backup_incomplete_other",
            "backup_unreadable",
            "backup_cli_only",
            "backup_never",
            "backup_done",
            "backup_done_incomplete_one",
            "backup_done_incomplete_other",
            "backup_busy",
            "backup_no_vault",
            "backup_also_late",
            "backup_running",
            "backup_badge_ok",
            "backup_badge_late",
            "backup_badge_failed",
            "backup_badge_incomplete",
            "backup_badge_waiting",
            "backup_badge_waiting_again",
            "backup_badge_none",
            "backup_badge_moved",
            "backup_badge_unreadable",
            "backup_retry",
            "backup_last",
            "backup_last_in",
            "backup_older_in",
            "backup_older_local",
            "backup_older_full_light",
            "backup_last_local",
            "backup_last_light",
            "backup_last_none",
            "backup_docs_excluded",
            "backup_docs_left_out",
            "backup_docs_run",
            "backup_new_destination",
            "backup_again",
            "backup_none_since",
            "backup_last_missing",
            "backup_badge_missing",
            "backup_missing_names",
            "backup_none_no_command",
            "backup_moved_no_command",
            "backup_unreadable_no_command",
            "state_not_loaded",
            "cta_connect",
            "card_clients",
            "step_done",
            "step_optional",
            "verdict_profile_invalid",
            "verdict_folder_missing",
            "verdict_unconfigured",
            "verdict_no_note",
            "verdict_no_note_read_only",
            "verdict_no_assistant",
            "verdict_stopped",
            "verdict_profile_invalid_read_only",
            "verdict_folder_missing_read_only",
            "verdict_config_invalid_read_only",
            "verdict_unconfigured_read_only",
            "verdict_unreadable_one",
            "verdict_unreadable_other",
            "verdict_ready",
            "verdict_unnamed_one",
            "verdict_unnamed_other",
            "also_these_folders_one",
            "also_these_folders_other",
            "restart_pending",
            "restart_dismiss",
            "verdict_config_invalid",
            "verdict_index_damaged",
            "verdict_index_damaged_read_only",
            "cta_settings",
            "verdict_notes_one",
            "verdict_notes_other",
            "verdict_assistants_one",
            "verdict_assistants_other",
            "verdict_not_loaded",
            "review_waiting_one",
            "review_waiting_other",
            "review_none",
            "review_open",
            "backup_copy",
            "backup_copy_label",
            "backup_copy_docs_label",
            "backup_where",
            "backup_help_link",
            "backup_last_full_light",
            "backup_last_refused",
            "backup_last_elsewhere",
            "backup_last_elsewhere_away",
            "backup_check_failed_copy",
            "backup_badge_check_failed",
            "backup_badge_unreachable",
            "backup_badge_silent",
            "backup_badge_denied",
            "backup_badge_other_disk",
            "backup_docs_pending",
            "backup_earlier_unread",
            "backup_earlier_one",
            "backup_earlier_other",
            "backup_documents_left_out_short",
            "state_old",
            "verdict_old",
            "backup_choose",
            "backup_change",
            "backup_accept",
            "backup_none_choose",
            "backup_to",
            "backup_to_synced",
            "backup_to_light",
            "backup_away",
            "backup_away_run",
            "backup_away_plain",
            "backup_away_normal",
            "backup_away_tried",
            "backup_away_tried_light",
            "backup_back",
            "backup_badge_back",
            "backup_unaccepted",
            "backup_badge_away",
            "backup_when_one",
            "backup_when_other",
            "backup_eject",
            "backup_docs_choose",
            "backup_documents_left_out_choose",
            "backup_remind_label",
            "backup_remind_days_one",
            "backup_remind_days_other",
            "backup_remind_never",
            "backup_remind_hint",
            "backup_remind_copies",
            "backup_covered_emergency",
            "backup_covered_locked",
            "backup_badge_covered",
            "backup_remind_saved",
            "backup_remind_unset",
            "backup_remind_due",
        ),
    ),
    (
        "restore",
        (
            "more_renamed_one",
            "more_renamed_other",
            "copy_date",
            "done_memory_one",
            "done_memory_other",
            "waiting_memory",
            "confined",
            "also_empty",
            "also_failed",
            "also_unusable",
            "field_changed",
            "checked_now",
            "chosen_gone",
            "row_aside",
            "row_failed",
            "row_plain_one",
            "row_plain_two",
            "used_unread",
            "profile_reset",
            "not_changed",
            "help_anchor",
            "question",
            "open",
            "title",
            "intro",
            "read_only",
            "choose_title",
            "running_title",
            "end_title",
            "used_title",
            "failed_title",
            "looking",
            "found_chosen_one",
            "found_chosen_other",
            "found_one",
            "found_other",
            "none",
            "none_locked",
            "none_usable",
            "slow",
            "again",
            "legend",
            "row_copy",
            "row_backup",
            "row_plain",
            "row_undated",
            "row_missing_one",
            "row_missing_other",
            "row_incomplete",
            "row_memory_only",
            "row_newer",
            "row_newer_installer",
            "row_damaged",
            "row_unreadable",
            "row_other_program",
            "row_plain_way",
            "row_online",
            "row_foreign",
            "path_label",
            "path_hint",
            "path_hint_windows",
            "also_missing",
            "target_label",
            "target_hint",
            "target_none",
            "target_empty",
            "start",
            "close",
            "step_preparing",
            "step_checking",
            "step_writing",
            "step_finishing",
            "amount",
            "keep_open",
            "page_closed",
            "page_closed_windows",
            "cancel",
            "cancelling",
            "lost",
            "stopped",
            "nothing_changed",
            "left",
            "done_one",
            "done_other",
            "waiting",
            "two_folders",
            "missing_one",
            "missing_other",
            "renamed_one",
            "renamed_other",
            "too_long_one",
            "too_long_other",
            "aside",
            "aside_windows",
            "use_hint",
            "use",
            "other",
            "searchable_one",
            "searchable_other",
            "search_later",
            "connect",
            "busy_copy",
            "busy_restore",
            "command_line",
            "fail_gone",
            "fail_online",
            "fail_room",
            "fail_filled",
            "fail_newer",
            "fail_newer_installer",
            "fail_damaged",
            "fail_unreadable",
            "damaged_file",
            "damaged_open",
            "damaged_program",
            "fail_plain",
            "plain_settings",
            "fail_foreign",
            "fail_target",
            "fail_target_online",
            "target_after_words",
            "allowed",
            "fail_other",
            "row_locked",
            "row_locked_undated",
            "words_label",
            "unlock",
            "unlocked",
            "date_differs",
            "unlock_sheet",
            "unlock_refused",
            "unlock_not_ours",
            "unlock_damaged",
            "unlock_slow",
            "damaged_locked",
            "fail_words",
        ),
    ),
    (
        "emergency",
        (
            "title",
            "intro",
            "open",
            "read_only",
            "choose_title",
            "looking",
            "none",
            "none_hint",
            "disks_legend",
            "disk_row",
            "disk_inside",
            "disk_refused",
            "refused_vault",
            "refused_read_only",
            "refused_policy",
            "refused_synced",
            "policy_help",
            "what",
            "two_folders",
            "folder_missing",
            "not_copied",
            "measuring",
            "size_one",
            "size_other",
            "not_measured",
            "duration",
            "duration_about",
            "may_space",
            "may_fat32",
            "usual_today",
            "usual_one",
            "usual_other",
            "usual_take",
            "usual_closed",
            "temp_short",
            "open_to_all",
            "password",
            "start",
            "again",
            "cancel",
            "cancelling",
            "close",
            "retry",
            "folders",
            "step_preparing",
            "step_packing",
            "step_writing",
            "step_checking",
            "step_finishing",
            "stalled",
            "stalled_for",
            "files_one",
            "files_other",
            "amount",
            "left_one",
            "left_other",
            "left_short",
            "keep_open",
            "done",
            "done_unchecked",
            "done_incomplete",
            "where_one",
            "where_other",
            "plain",
            "missing_one",
            "missing_other",
            "missing_folder",
            "missing_more_one",
            "missing_more_other",
            "unlocked",
            "outside",
            "no_installer",
            "open_text",
            "no_text",
            "eject",
            "stopped",
            "full_need",
            "left_nothing",
            "left_folder",
            "typed_folder",
            "inside_only",
            "all_refused",
            "switch_hint",
            "chosen_disk",
            "choose_disk",
            "lost",
            "done_reread",
            "step_rereading",
            "eject_inside",
            "aside_one",
            "aside_other",
            "step_aside",
            "cancel_aside",
            "cancelling_aside",
            "aside_stopped",
        ),
    ),
    (
        "locked",
        (
            "title",
            "intro",
            "last_today",
            "last_one",
            "last_other",
            "open",
            "place_title",
            "looking",
            "place_last",
            "place_onedrive_personal",
            "place_onedrive_company",
            "place_onedrive",
            "place_disk",
            "place_computer",
            "refused_one",
            "refused_other",
            "other_folder",
            "path_label",
            "path_example",
            "next",
            "checking_folder",
            "folder_new",
            "press_again",
            "need_computer",
            "need_place",
            "online_yes",
            "online_yes_unmeasured",
            "online_maybe",
            "online_maybe_unmeasured",
            "readable_notes",
            "readable_backups",
            "type_title",
            "type_first",
            "type_again",
            "type_last",
            "type_label",
            "type_hint",
            "make",
            "new_words",
            "sheet_good",
            "sheet_other_than_last",
            "sheet_other_than_new",
            "words_empty",
            "words_unknown",
            "words_unknown_near",
            "words_missing_one",
            "words_missing_other",
            "words_extra_one",
            "words_extra_other",
            "words_order",
            "new_title",
            "new_warning",
            "new_keep",
            "new_care",
            "print",
            "print_hint",
            "copy_words",
            "copied",
            "copied_windows",
            "copy_failed",
            "kept",
            "running_title",
            "step_writing",
            "step_checking",
            "stalled",
            "keep_open",
            "running_folder",
            "lost",
            "done",
            "done_unchecked",
            "done_incomplete",
            "done_where_one",
            "done_where_other",
            "missing_more_one",
            "missing_more_other",
            "missing_emergency",
            "wait_upload",
            "wait_upload_maybe",
            "send_now",
            "send_text",
            "keep_sheet",
            "no_text",
            "failed_title",
            "full_need_computer",
            "left_nothing",
            "left_partial",
            "sheet_number",
            "sheet_date",
            "sheet_words_title",
            "sheet_one_line",
            "sheet_where",
            "sheet_where_blank",
            "sheet_risk",
            "sheet_second",
            "sheet_call",
            "sheet_with_title",
            "sheet_with",
            "sheet_without_title",
            "sheet_copy_first",
            "sheet_windows",
            "sheet_other_systems",
            "sheet_exact",
            "sheet_second_zip",
            "sheet_no_prompt",
            "sheet_wrong",
            "sheet_only_there",
            "sheet_elsewhere",
        ),
    ),
    (
        "backups",
        (
            "choose_row_named",
            "choose_row_named_current",
            "show",
            "title",
            "intro",
            "count_one",
            "count_other",
            "empty",
            "state_no_vault",
            "state_none",
            "state_moved",
            "state_unreadable",
            "row",
            "size_kb",
            "size_mb",
            "size_gb",
            "complete",
            "incomplete_one",
            "incomplete_other",
            "presence_present",
            "presence_missing",
            "presence_unreachable",
            "presence_unknown",
            "presence_other_disk",
            "failed_check",
            "in_folder",
            "in_local",
            "without_history",
            "show_all",
            "verify",
            "verify_row",
            "verify_row_label",
            "refresh",
            "checking",
            "verified_one",
            "verified_other",
            "verified_copy_one",
            "verified_copy_other",
            "verified_incomplete",
            "check_failed",
            "check_missing",
            "check_unreachable",
            "check_unknown",
            "check_running",
            "restore_hint",
            "restore_hidden",
            "folder_word",
            "memory_folder_word",
            "copy_restore_label",
            "check_denied",
            "presence_denied",
            "checked_local",
            "checked_row",
            "checked_at",
            "verified_partial",
            "verified_emptied_one",
            "verified_emptied_other",
            "verified_missing_history",
            "verified_no_history",
            "restore_hint_two",
            "hide",
            "offered",
            "notes_held_one",
            "notes_held_other",
            "notes_none",
            "notes_unknown",
            "notes_left_out_one",
            "notes_left_out_other",
            "why_incomplete",
            "why_failed_check",
            "why_missing",
            "why_unreachable",
            "why_denied",
            "why_unknown",
            "why_unseen",
            "why_other_disk",
            "newer",
            "restore_choice",
            "restore_none",
            "restore_none_incomplete",
            "restore_none_older",
            "offered_now",
            "verify_offered",
            "verified_offered_one",
            "verified_offered_other",
            "verified_held_one",
            "verified_held_other",
            "verified_none",
            "verified_left_out_one",
            "verified_left_out_other",
            "verified_unknown",
            "other_holds_one",
            "other_holds_other",
            "other_holds_incomplete_one",
            "other_holds_incomplete_other",
            "other_compared",
            "details",
            "check_see_list",
            "check_see_list_failed",
            "check_see_list_reserves",
            "check_see_list_unread",
            "verify_dated",
            "verified_dated_one",
            "verified_dated_other",
            "check_none",
            "choose_title",
            "choose_intro",
            "choose_loading",
            "choose_none",
            "choose_refused_one",
            "choose_refused_other",
            "choose_refused_more_one",
            "choose_refused_more_other",
            "choose_again",
            "choose_missing",
            "choose_found_one",
            "choose_found_other",
            "choose_row",
            "choose_row_current",
            "kind_onedrive_company",
            "kind_onedrive_personal",
            "kind_onedrive",
            "kind_drive",
            "kind_removable",
            "folder_label",
            "folder_hint",
            "check_folder",
            "checking_folder",
            "checked_folder",
            "review_title",
            "review_create",
            "review_moved",
            "review_other_disk_one",
            "review_other_disk_other",
            "review_docs_later",
            "review_files_one",
            "review_files_other",
            "review_kept",
            "review_same_disk",
            "review_disk",
            "review_network",
            "review_other",
            "review_synced",
            "review_git_found",
            "review_git_none",
            "review_light",
            "review_local_refused",
            "review_history",
            "review_secrets_none",
            "review_secrets_one",
            "review_secrets_other",
            "review_searched",
            "review_left_behind_one",
            "review_left_behind_other",
            "review_local_stay",
            "review_reminder",
            "review_replaced",
            "docs_label_one",
            "docs_label_other",
            "docs_label_none",
            "docs_hint",
            "uploads_question",
            "uploads_yes",
            "uploads_no",
            "answer_required",
            "yes_label",
            "yes_required",
            "use_folder",
            "cancel",
            "saving_folder",
            "saved",
            "saved_short",
        ),
    ),
    (
        "vaults",
        (
            "headline",
            "docs_vault_label",
            "result_docs_label",
            "result_memory_label",
            "memory_vault_label",
            "memory_from_env_hint",
            "memory_env_not_applied_hint",
            "extra_vaults_label",
            "extra_line_invalid",
            "extra_line_duplicate",
            "vault_change_discards_settings",
            "profile_reset_confirm",
            "not_saved",
            "kept_previous",
            "save_topology",
            "sync_now",
            "rebuild_now",
            "rebuild_confirm",
            "migrate_title",
            "migrate_desc",
            "migrate_keep_source",
            "migrate_reconfigure_clients",
            "install_scope_label",
            "migrate_button",
            "migrate_confirm_keep",
            "migrate_confirm_remove",
            "migrate_confirm_clients_named",
            "migrate_confirm_clients_generic",
            "migrate_confirm_stop_clients",
            "migrate_confirm_creates",
            "migrate_confirm_rights_generic",
            "migrate_confirm_rights_generic_folder",
            "migrate_confirm_rights_generic_machine",
            "migrate_confirm_rights_generic_folder_machine",
            "migrate_confirm_rights_generic_both",
            "migrate_confirm_rights_generic_both_machine",
            "vault_required",
            "memory_required",
            "migrate_clients_reminder",
            "cleanup_only_button",
            "cleanup_refused_see",
            "cleanup_only_confirm",
            "result_verified",
            "result_resumed",
            "result_indexed",
            "result_source_cleaned",
            "result_source_kept",
            "result_clients",
            "result_client_detail",
            "result_warnings",
            "result_mode",
            "result_stats",
            "sync_mode_incremental",
            "sync_mode_rebuild",
            "output_label",
            "sync_done_one",
            "sync_done_other",
            "words_left",
            "sync_unreadable_one",
            "sync_unreadable_other",
            "sync_undecodable_one",
            "sync_undecodable_other",
            "sync_unreadable_title",
            "sync_undecodable_title",
            "sync_more_one",
            "sync_more_other",
            "cleanup_removed",
            "cleanup_not_removed",
            "topology_saved",
            "unsaved",
            "saved_indexing",
            "saved_indexed_one",
            "saved_indexed_other",
            "saved_no_note",
            "saved_not_indexed",
            "saved_new_folder",
            "saved_index_updated",
            "index_updated_uncounted",
            "index_not_updated",
            "page_not_reloaded",
            "index_updated_one",
            "index_updated_other",
            "migration_done_one",
            "migration_done_other",
            "cleanup_done",
            "sync_stat_checked_notes",
            "sync_stat_indexed_notes_before",
            "sync_stat_reindexed_notes",
            "sync_stat_deleted_notes",
            "sync_stat_skipped_notes",
            "sync_stat_chunk_count",
            "sync_stat_generation",
            "sync_stat_db_path",
            "folders_title",
            "output_hint",
        ),
    ),
    (
        "search",
        (
            "headline",
            "query_label",
            "query_placeholder",
            "folder_label",
            "folder_placeholder",
            "mode_label",
            "mode_fts",
            "mode_regex",
            "run_button",
            "clear_button",
            "empty_state",
            "error_title",
            "error_query_too_large",
            "error_index_stale",
            "error_lock_busy",
            "error_invalid_pattern",
            "error_glob_invalid",
            "error_glob_no_files",
            "error_folder",
            "error_duplicate_identity",
            "error_frame_too_large",
            "error_internal",
            "error_generic",
            "error_reference",
            "error_details",
            "results_found_one",
            "results_found_other",
            "results_limited_one",
            "results_limited_other",
            "results_dropped_one",
            "results_dropped_other",
            "results_unreadable_one",
            "results_unreadable_other",
            "results_incomplete",
            "preview_title",
            "preview_section",
            "preview_source",
            "source_docs",
            "source_memory",
            "source_extra",
            "results_label",
            "results_hint",
            "preview_hint",
            "type_word",
            "empty_pattern",
            "inside_words",
            "folder_unknown",
            "folder_spelled",
            "empty_in_folder",
            "empty_pattern_in_folder",
            "others_first_one",
            "others_first_other",
            "others_first_floor_one",
            "others_first_floor_other",
            "title_only",
            "title_only_preview",
            "match_in_title",
            "holding_one",
            "holding_other",
            "maybe_not_indexed",
            "update_index",
            "search_in_folder",
            "passages_one",
            "passages_other",
            "passages_floor_one",
            "passages_floor_other",
            "others_one",
            "others_other",
            "copy_path",
            "go_to_preview",
            "back_to_list",
        ),
    ),
    (
        "graph",
        (
            "headline",
            "analyze_button",
            "summary_title",
            "total_notes",
            "total_links",
            "resolved_links",
            "broken_links_title",
            "orphan_notes_title",
            "hub_notes_title",
            "cross_vault_title",
            "none_found",
            "output_label",
            "analysis_done_one",
            "analysis_done_other",
            "unreadable_one",
            "unreadable_other",
            "identity_damaged",
            "compaction_preview_done_one",
            "compaction_preview_done_other",
            "compaction_apply_done_one",
            "compaction_apply_done_other",
            "compaction_apply_partial_one",
            "compaction_apply_partial_other",
            "compaction_apply_check_one",
            "compaction_apply_check_other",
            "compaction_title",
            "compaction_days_label",
            "compaction_preview_btn",
            "compaction_apply_btn",
            "compaction_apply_confirm",
            "compact_field_dry_run",
            "compact_field_older_than_days",
            "compact_field_cutoff_date",
            "compact_field_compacted_count",
            "compact_field_digests_written",
            "compact_field_candidate_journals",
            "compact_field_digests_planned",
            "compact_field_superseded_notes",
            "compact_field_skipped_notes",
            "compact_field_rel_path",
            "compact_field_reason",
            "compact_field_month",
            "compact_field_source_count",
            "compact_field_digest_rel_path",
            "compact_field_compacted_notes",
            "compact_field_note_count",
            "compact_field_date",
            "compact_field_note_id",
            "compact_field_title",
            "compact_field_entry_date",
            "compact_field_month_bucket",
            "compact_field_byte_size",
            "compact_field_source_note_count",
            "compact_field_source_rel_paths",
            "check_title",
            "output_hint",
            "compaction_hint",
            "compaction_index_behind",
            "orphan_hint",
            "orphan_journals",
            "broken_advice",
            "reason_anchor",
            "reason_duplicate",
            "reason_no_header",
            "reason_invalid_header",
            "reason_header_shape",
            "reason_secret",
            "reason_secret_timeout",
            "hub_counts",
            "compaction_nothing",
            "compact_planned_item_one",
            "compact_planned_item_other",
            "compact_skipped_item",
        ),
    ),
    (
        "choices",
        (
            "client_all",
            "client_none",
            "scope_both",
            "scope_user",
            "scope_project",
            "scope_short_user",
            "scope_short_project",
            "durability_best_effort",
            "durability_strict",
            "redaction_all",
            "redaction_retrieval",
            "redaction_log",
            "redaction_off",
        ),
    ),
    (
        "mcp",
        (
            "headline",
            "client_label",
            "scope_label",
            "enable_write_label",
            "configure_button",
            "configure_confirm",
            "configure_confirm_write",
            "configure_confirm_no_write",
            "confirm_gain",
            "confirm_lose",
            "confirm_undo_lost",
            "confirm_keep",
            "confirm_keep_writers",
            "confirm_keep_lose",
            "confirm_keep_unknown",
            "confirm_keep_others",
            "confirm_folder_reads",
            "confirm_new_reads",
            "confirm_machine_keep",
            "confirm_machine_refuse",
            "confirm_machine_keep_other",
            "confirm_machine_refuse_other",
            "confirm_machine_gain",
            "confirm_lose_own_folders",
            "confirm_folder_updated",
            "write_folder_reads_untick",
            "write_folder_reads_tick",
            "write_folder_reads_all",
            "write_touch_dropped",
            "write_touched_off_machine",
            "write_mixed_hint_machine",
            "write_mixed_one_hint_machine",
            "write_unknown_hint_machine",
            "messages_left_out",
            "confirm_lift_read_only",
            "confirm_other_writers",
            "confirm_also_folder",
            "folder_elsewhere",
            "folder_elsewhere_after_migration",
            "folder_elsewhere_several",
            "folder_elsewhere_after_migration_several",
            "write_touched_on",
            "write_touched_off",
            "write_undo_off_hint",
            "write_keep_button",
            "confirm_policy_roots",
            "confirm_read_only",
            "confirm_project_files",
            "advanced",
            "row_can_write",
            "row_read_only",
            "row_write_unknown",
            "row_write_mixed",
            "details",
            "press_configure",
            "confirm_keep_split",
            "place_user",
            "place_project",
            "write_mixed_one_hint",
            "copy_button",
            "copy_label",
            "copied",
            "copy_failed",
            "result_line",
            "detail_line",
            "all_inline",
            "manual_title",
            "manual_claude_desktop",
            "manual_cursor",
            "write_mixed_hint",
            "write_unknown_hint",
            "status_registered_this_vault",
            "status_registered_other_vault",
            "status_not_registered",
            "status_no_config_file",
            "status_unreadable",
            "status_vault_unspecified",
            "status_unknown",
            "status_installed",
            "status_failed",
            "target_detail",
            "targets_label",
            "still_previous_one",
            "still_previous_other",
            "use_other_one",
            "use_other_other",
            "open_page",
            "configure_done_one",
            "configure_done_other",
            "configure_partial_one",
            "configure_partial_other",
            "configure_none",
            "configure_none_named",
            "configure_none_folder",
            "configure_none_all",
            "configure_none_failed",
            "errors_title",
            "warnings_title",
            "stdio_config_title",
            "setup_title",
            "unreadable_here_one",
            "unreadable_here_other",
            "unnamed_here_one",
            "unnamed_here_other",
            "press_configure_one",
        ),
    ),
    (
        "history",
        (
            "headline",
            "reload_button",
            "empty_log",
            "export_json",
            "export_csv",
            "export_done_one",
            "export_done_other",
            "export_chain_broken",
            "export_omitted_one",
            "export_omitted_other",
            "output_label",
            "reloaded_one",
            "reloaded_other",
            "recent_title",
            "output_hint",
            "latest_one",
            "latest_other",
            "open_inbox",
        ),
    ),
    (
        "doctor",
        (
            "headline",
            "run_button",
            "overall_label",
            "output_label",
            "announce_done",
            "stats_reloaded",
            "status_ok",
            "status_warn",
            "status_error",
            "remediation_label",
            "empty_hint",
            "verdict_todo",
            "verdict_clean",
            "problems_title",
            "version",
            "update_hint",
            "releases_link",
            "passed_one",
            "passed_other",
            "check_memory_root",
            "check_vault_directory",
            "check_vault_config",
            "check_search_index",
            "check_write_boundary",
            "check_durability_and_regex",
            "check_system_policy",
            "check_client_protocols",
            "check_backup",
            "check_client_configs",
            "status_manual",
            "check_health_scan",
            "check_recovery",
            "stats_title",
            "stats_reload_button",
            "stats_notes",
            "stats_freshness",
            "stats_audit",
            "stats_governance",
            "stats_field_docs",
            "stats_field_memory",
            "stats_field_runbooks",
            "stats_field_fresh",
            "stats_field_stale",
            "stats_field_unverified",
            "stats_field_invalid",
            "stats_review_needed_one",
            "stats_review_needed_other",
            "stats_field_ops",
            "stats_field_notes",
            "stats_field_chain_verified",
            "stats_field_read_only",
            "stats_field_durability",
            "stats_field_redaction",
            "stats_field_policy",
            "policy_active",
            "policy_inactive",
            "checking",
            "checks_title",
            "status_todo",
        ),
    ),
    (
        "inbox",
        (
            "headline",
            "reload_button",
            "filters_label",
            "filter_unreviewed",
            "filter_note",
            "filter_tool",
            "filter_actor",
            "filter_since",
            "since_all",
            "since_24h",
            "since_7d",
            "since_30d",
            "list_label",
            "empty",
            "summary",
            "load_more",
            "writes_disabled_hint",
            "row_reviewed",
            "row_unreviewed",
            "diff_title",
            "diff_hint",
            "diff_empty",
            "diff_unavailable",
            "diff_created",
            "diff_redacted_change_only",
            "diff_truncated",
            "diff_line_endings_only",
            "diff_too_large",
            "diff_added_one",
            "diff_added_other",
            "diff_removed_one",
            "diff_removed_other",
            "mark_reviewed",
            "mark_unreviewed",
            "mark_reviewed_aria",
            "mark_unreviewed_aria",
            "marked_reviewed",
            "marked_unreviewed",
            "revert_button",
            "revert_aria",
            "revert_confirm",
            "revert_done",
            "revert_replayed",
            "revert_index_incomplete",
            "revert_conflict",
            "revert_busy",
            "revert_unavailable_creation",
            "revert_unavailable_history",
            "empty_all",
            "empty_filtered",
            "clear_filters",
            "filters_more",
            "row_meta",
            "row_meta_no_actor",
            "by_you",
            "row_own",
            "row_undone",
            "row_undone_unreviewed",
            "undone_hint",
            "revert_already",
            "revert_missing",
            "diff_created_empty",
            "diff_created_header",
            "actor_compaction",
            "actor_unidentified",
            "op_archive_mark",
            "diff_earlier",
            "diff_created_edited",
            "diff_created_lost",
            "diff_blank_only",
            "diff_blank_in_text",
            "diff_earlier_empty",
            "value_cut",
            "value_more_one",
            "value_more_other",
            "text_block_added_in",
            "text_block_removed_in",
            "technical_change",
            "value_none",
            "value_no",
            "value_yes",
            "field_archived",
            "field_compacted_into",
            "field_compacted_notes",
            "field_confidence",
            "field_created",
            "field_id",
            "field_last_verified",
            "field_status",
            "field_superseded_by",
            "field_supersedes",
            "field_tags",
            "field_title",
            "field_valid_from",
            "field_valid_until",
            "filters_active_one",
            "filters_active_other",
            "see_restore",
            "revert_done_named",
            "review_all_one",
            "review_all_other",
            "review_all_left_one",
            "review_all_left_other",
            "review_all_left_unknown",
            "review_all_left_filtered_one",
            "review_all_left_filtered_other",
            "op_create",
            "op_append",
            "op_edit",
            "op_restore",
            "op_move",
            "op_summary",
            "op_repair",
            "op_other",
            "review_all_aria",
            "review_all_confirm_one",
            "review_all_confirm_other",
            "review_all_done_one",
            "review_all_done_other",
            "revert_newer_one",
            "revert_newer_other",
            "revert_edited_outside",
            "revert_unsure",
            "copy_path",
            "back_to_list",
            "go_to_change",
            "technical_detail",
            "detail_when",
            "detail_tool",
            "detail_actor",
            "detail_path",
            "diff_before",
            "diff_after",
            "text_block_added",
            "text_block_removed",
            "technical_too",
            "technical_only",
            "technical_fields",
            "technical_date",
            "writes_read_only_hint",
        ),
    ),
    (
        "settings",
        (
            "headline",
            "excluded_folders_label",
            "archive_tags_label",
            "query_expansion_label",
            "durability_label",
            "durability_reconnect",
            "durability_stays_strict",
            "save_vault_config_btn",
            "cas_hash_label",
            "config_valid",
            "config_invalid",
            "config_absent",
            "choose_vault_first",
            "folder_unreadable",
            "errors_title",
            "reset_label",
            "reset_confirm",
            "reset_empty_confirm",
            "advanced",
            "errors_intro",
            "errors_details",
            "excluded_folders_hint",
            "excluded_folders_path",
            "query_expansion_lists",
            "query_expansion_invalid",
            "saved",
            "previous_copy",
            "previous_copy_comments",
            "vault_config_not_saved",
            "vault_config_repaired_not_saved",
            "nothing_written",
            "partial_saved",
            "partial_conflict_reason",
            "nothing_to_save",
            "folder_not_found",
            "values_not_from_vault",
            "vault_title",
        ),
    ),
)


def companion_i18n_bundle(lang: str) -> dict[str, dict[str, str]]:
    """Build the localized string dictionary for the Companion frontend."""
    bundle: dict[str, dict[str, str]] = {}
    for section, keys in _COMPANION_I18N_SECTIONS:
        bundle[section] = {}
        for key in keys:
            full_key = f"companion.{section}.{key}"
            if full_key == "companion.app.connected":
                bundle[section][key] = t(full_key, locale=lang, version=__version__)
            else:
                bundle[section][key] = t(full_key, locale=lang)
    # The panel labels the places itself: the page needs none of those words.
    for key in list(bundle["locked"]):
        if key.startswith("place_") and key != "place_title":
            del bundle["locked"][key]
    # The printed sheet is in both languages, whatever the language of the page.
    other = next(locale for locale in SUPPORTED_LOCALES if locale != lang)
    bundle["locked_other"] = {
        key: t(f"companion.locked.{key}", locale=other)
        for key in bundle["locked"]
        if key.startswith("sheet_")
    }
    return bundle


def _resolved_or_spelled(path: Path) -> Path:
    """Resolve a folder of the person; keep its spelling when its disk cannot be read.

    A locked or failing disk must not stop the panel, which can bring the notes back on
    another one.
    """
    return resolve_or_keep_spelling(path.expanduser())


def _inside_or_unknown(path: Path, root: Path) -> bool:
    """``is_within``, with a pair that cannot be compared counted as inside."""
    try:
        return is_within(path, root)
    except OSError:
        return True


def _resolve_runtime_roots(
    profile: CompanionProfile,
    env_settings: Settings,
) -> tuple[Path | None, Path | None, str]:
    """Resolve the docs vault, the memory vault and where the memory vault came from.

    An explicit profile memory vault always wins. The environment memory root applies only
    when DATACRON_VAULT_ROOT is set and names the vault this profile uses; with no
    environment vault root, or a different one, it would point this vault's sidecar and
    index at an unrelated memory vault, so an empty profile memory field then means
    Single-Vault.
    """
    env_vault = _resolved_or_spelled(env_settings.vault_root) if env_settings.vault_root else None
    vault_str = profile.vault_path or (str(env_vault) if env_vault else "")
    if not vault_str:
        return None, None, _MEMORY_SOURCE_NONE
    vault_root = _resolved_or_spelled(Path(vault_str))
    memory_root: Path | None = None
    source = _MEMORY_SOURCE_NONE
    if profile.memory_vault_path:
        memory_root = _resolved_or_spelled(Path(profile.memory_vault_path))
        source = _MEMORY_SOURCE_PROFILE
    elif env_settings.memory_root is not None and env_vault is not None and env_vault == vault_root:
        memory_root = _resolved_or_spelled(env_settings.memory_root)
        source = _MEMORY_SOURCE_ENVIRONMENT
    if memory_root is not None and memory_root == vault_root:
        return vault_root, None, _MEMORY_SOURCE_NONE
    return vault_root, memory_root, source


def _unused_env_memory_root(
    profile: CompanionProfile,
    env_settings: Settings,
    memory_source: str,
    vault_root: Path | None,
) -> str | None:
    """Return the environment memory root that is set but not applied to this profile.

    Nothing is reported for an unconfigured profile, or when the environment memory root is
    the profile vault itself (a valid Single-Vault layout that is honoured).
    """
    if vault_root is None or env_settings.memory_root is None or profile.memory_vault_path:
        return None
    if memory_source == _MEMORY_SOURCE_ENVIRONMENT:
        return None
    env_memory = _resolved_or_spelled(env_settings.memory_root)
    if env_memory == vault_root:
        return None
    return str(env_memory)


def _build_runtime_settings(profile: CompanionProfile) -> tuple[Path | None, Settings]:
    env_settings = get_settings()
    vault_root, memory_root, _source = _resolve_runtime_roots(profile, env_settings)
    if vault_root is None:
        return None, enforce_system_policy(env_settings)
    extra_map: dict[str, Path] = {}
    for raw_prefix, raw_path in profile.extra_read_vaults.items():
        if not str(raw_path).strip():
            continue
        try:
            clean_prefix = validate_extra_vault_prefix(raw_prefix)
        except (TypeError, ValueError):
            continue
        extra_map[clean_prefix] = _resolved_or_spelled(Path(raw_path))
    read_paths = [vault_root]
    if memory_root is not None and memory_root not in read_paths:
        read_paths.append(memory_root)
    for extra_root in extra_map.values():
        if extra_root not in read_paths:
            read_paths.append(extra_root)
    if profile.enable_write:
        env_vault = (
            _resolved_or_spelled(env_settings.vault_root) if env_settings.vault_root else None
        )
        env_writes = (
            list(map(_resolved_or_spelled, env_settings.write_paths))
            if env_vault in (None, vault_root)
            else []
        )
        confined_env_writes = [
            path
            for path in env_writes
            if is_surely_within(path, vault_root)
            or (memory_root is not None and is_surely_within(path, memory_root))
        ]
        # A folder that cannot be judged may be one of these: the person did name folders.
        # The policy may have dropped an unreadable folder from the list already.
        maybe_confined = any(
            _inside_or_unknown(path, vault_root)
            or (memory_root is not None and _inside_or_unknown(path, memory_root))
            for path in env_writes
        ) or (
            env_vault in (None, vault_root)
            and env_names_an_unreadable_folder("DATACRON_WRITE_PATHS")
        )
        if confined_env_writes and memory_root is None and env_settings.memory_root is not None:
            # The environment memory root is not applied here. When a dropped write entry
            # covered its memory folder, keep this vault's own memory folder writable.
            env_memory_dir = _resolved_or_spelled(env_settings.memory_root) / MEMORY_SUBFOLDER_NAME
            single_memory_dir = vault_root / MEMORY_SUBFOLDER_NAME
            dropped_env_writes = [
                path
                for path in map(_resolved_or_spelled, env_settings.write_paths)
                if path not in confined_env_writes
            ]
            if any(
                is_surely_within(path, env_memory_dir) or is_surely_within(env_memory_dir, path)
                for path in dropped_env_writes
            ) and not any(
                # Unknown counts as covered here: nothing is added on a doubt.
                _inside_or_unknown(single_memory_dir, path)
                for path in confined_env_writes
            ):
                confined_env_writes.append(single_memory_dir)
        write_paths = (
            confined_env_writes
            if confined_env_writes or maybe_confined
            else default_write_paths(vault_root, memory_root=memory_root)
        )
    else:
        write_paths = []
    update = {
        "vault_root": vault_root,
        "memory_root": memory_root,
        "extra_read_vaults": extra_map,
        "read_paths": read_paths,
        "write_paths": write_paths,
        "durability": profile.durability,
    }
    return vault_root, enforce_system_policy(env_settings.model_copy(update=update))


_SEARCH_SWEEP_CACHE_MAX: Final[int] = 16
# A share that is off can keep a look at a file waiting far longer than a page can.
_ARCHIVE_PROBE_SECONDS: Final[float] = 3.0
_MANIFEST_PROBE_BYTES: Final[int] = 16 * 1024**2
_Probed = TypeVar("_Probed")
_SEARCH_SWEEP_CACHE: dict[tuple[str, str], tuple[int, float]] = {}


def _unwrap_companion_search_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Strip outer ``<vault_content>`` frames from Companion search snippets only."""
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return payload
    cleaned: list[Any] = []
    for item in raw_results:
        if not isinstance(item, dict):
            cleaned.append(item)
            continue
        updated = dict(item)
        for field in ("snippet", "text", "content"):
            val = updated.get(field)
            if isinstance(val, str):
                updated[field] = unwrap_vault_content(val)
        cleaned.append(updated)
    return {**payload, "results": cleaned}


def _cap_search_payload(
    payload: Mapping[str, Any], *, limit: int, dropped_notes: int
) -> dict[str, Any]:
    """Cut a probed search to ``limit`` and say what the list leaves out."""
    results = list(payload.get("results") or [])
    applied = int(payload.get("limit_applied", limit))
    # A server cap at or under the limit leaves no room to probe: a full list may be cut.
    reached = len(results) > limit if applied > limit else len(results) >= applied
    shown = results[:limit]
    reached = (
        reached or bool(payload.get("truncated_for_tokens")) or len(shown) + dropped_notes > limit
    )
    return {
        **payload,
        "results": shown,
        "returned": len(shown),
        "limit_applied": min(limit, applied),
        "limit_reached": reached,
        "dropped_notes": dropped_notes,
    }


def _group_pattern_matches(payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Keep one row per note of a pattern search, with the number of its passages.

    The second value says that the engine stopped early, so the numbers are a floor.
    """
    rows: dict[str, dict[str, Any]] = {}
    passages: dict[str, set[str]] = {}
    lines: Counter[str] = Counter()
    for position, item in enumerate(payload.get("results") or []):
        path = str(item.get("note_rel_path"))
        row = rows.setdefault(path, {**item, "note_matches": 0})
        # One result per matching line: two lines of one passage are one passage.
        passages.setdefault(path, set()).add(str(item.get("chunk_id") or position))
        row["note_matches"] = len(passages[path])
        lines[path] += 1
        # Its other lines were left aside: the number of passages is a floor.
        if lines[path] >= _SEARCH_PATTERN_LINES_PER_NOTE:
            row["matches_floor"] = True
    partial = bool(payload.get("limit_reached") or payload.get("truncated_for_tokens"))
    return {**payload, "results": list(rows.values()), "matches_partial": partial}, partial


async def _count_passages_holding(app: DatacronApp, payload: dict[str, Any], query: str) -> None:
    """Count, per result, the passages whose own text holds a word of the query.

    A passage whose note title or heading alone matches is not one of them.
    """
    results = payload.get("results") or []
    held = await app.store.matching_chunks_by_note(
        query, [str(item.get("note_id") or "") for item in results]
    )
    for item in results:
        chunks = held.get(str(item.get("note_id") or ""), set())
        item["note_matches"] = len(chunks)
        item["shown_matches"] = item.get("chunk_id") in chunks


async def _describe_search_results(app: DatacronApp, payload: dict[str, Any]) -> None:
    """Give each result the title of its note and, when nothing is hidden, its file."""
    for item in payload.get("results") or []:
        rel_path = str(item.get("note_rel_path") or "")
        item["note_title"] = Path(rel_path).stem
        try:
            path = app.scope.authorize_note_rel_path(rel_path)
            note = await app.vault_reader.read_note(path)
        except (OSError, ValueError, NoteAdmissionError, PathConfinementError):
            continue
        item["note_title"] = protect_note_title(app, note).strip() or item["note_title"]
        item["file_path"] = str(path)


def _typed_folder(folder: str | None) -> str:
    """Return the typed folder as the search reads it; empty for the whole vault."""
    normalized = (folder or "").replace("\\", "/").strip().strip("/")
    while normalized.startswith("./"):
        normalized = normalized[2:].lstrip("/")
    return "" if normalized == "." else normalized


async def _folder_answer(app: DatacronApp, folder: str) -> dict[str, Any]:
    """Say whether an indexed note lies under the folder, compared in its exact case.

    The search is case-sensitive: a folder that differs by case or accents alone holds
    nothing, and its real spelling is given.
    """
    depth = folder.count("/") + 1
    spelled: str | None = None
    for rel_path in await app.store.list_indexed_notes():
        parts = rel_path.replace("\\", "/").split("/")
        above = "/".join(parts[:depth])
        if len(parts) <= depth or folded_text(above) != folded_text(folder):
            continue
        if above == folder:
            return {"folder_unknown": False}
        spelled = above
    return {"folder_unknown": True, **({"folder_spelled": spelled} if spelled else {})}


def _is_folder(path: Path) -> bool:
    """Say whether ``path`` is a folder now; one the system cannot reach is not.

    No parent is looked at: on a dead share every look can wait for a timeout.
    """
    try:
        return path.is_dir()
    except (OSError, ValueError):
        return False


def _missing_folder(
    vault_root: Path | None,
    memory_root: Path | None,
    is_folder: Callable[[Path], bool] = _is_folder,
) -> tuple[str, Path] | None:
    """Return the field and path of the first configured vault that is not a folder."""
    return next(iter(_missing_folders(vault_root, memory_root, is_folder)), None)


def _missing_folders(
    vault_root: Path | None,
    memory_root: Path | None,
    is_folder: Callable[[Path], bool] = _is_folder,
) -> list[tuple[str, Path]]:
    """Return the field and path of each configured vault that is not a folder.

    With no vault there is nothing to miss: a memory folder the environment names is not used.
    """
    if vault_root is None:
        return []
    return [
        (field, path)
        for field, path in zip(_FOLDER_FIELDS, (vault_root, memory_root), strict=True)
        if path is not None and not is_folder(path)
    ]


def _folder_unavailable(path: Path, field: str | None, locale: str) -> CompanionRefusalError:
    return CompanionRefusalError(
        t("companion.app.folder_banner", locale=locale, path=str(path)),
        code="folder_missing",
        field=field,
        path=str(path),
    )


def _require_folders_present(settings: Settings, vault_root: Path | None, locale: str) -> None:
    """Refuse a route before it writes when a configured vault folder is gone.

    Several of the writers below create what they do not find, which would put a new
    empty vault where an unplugged disk or a renamed folder was.
    """
    found = _missing_folder(vault_root, settings.memory_root)
    if found is not None:
        raise _folder_unavailable(found[1], found[0], locale)


def _folder_refusal(
    state: FolderState, path: Path, field: str, locale: str
) -> CompanionRefusalError:
    """Refuse a folder a request names: a file, an unreachable drive or a missing vault."""
    if state == "missing":
        return _folder_unavailable(path, field, locale)
    return CompanionRefusalError(
        t(f"companion.errors.{_STATE_CODES[state]}", locale=locale, path=str(path)),
        code=_STATE_CODES[state],
        field=field,
        path=str(path),
    )


def _require_absolute(text: str, field: str, locale: str) -> None:
    """Refuse a path the server would resolve against the folder it was started from."""
    if not Path(text).expanduser().is_absolute():
        raise CompanionRefusalError(
            t("companion.errors.relative", locale=locale),
            code="relative_path",
            field=field,
            path=text,
        )


def _require_vault(vault_root: Path | None, locale: str) -> Path:
    if vault_root is None or not vault_root.is_dir():
        raise ValueError(t("companion.errors.vault_required", locale=locale))
    return vault_root


def _topology_refusal(
    vault_root: Path,
    memory_root: Path | None,
    extra_read_vaults: Mapping[str, Path],
    *,
    locale: str,
    fallback: str,
) -> tuple[str, str | None]:
    """Say which two folders of a refused layout overlap, and the field to correct."""

    def _overlap(first: Path, second: Path) -> bool:
        return first.is_relative_to(second) or second.is_relative_to(first)

    roots = [vault_root]
    if memory_root is not None and memory_root != vault_root:
        if _overlap(memory_root, vault_root):
            message = t(
                "companion.errors.topology_memory_overlap",
                locale=locale,
                memory=memory_root,
                vault=vault_root,
            )
            return message, _FOLDER_FIELDS[1]
        roots.append(memory_root)
    mounts = list(extra_read_vaults.items())
    for index, (prefix, mount) in enumerate(mounts):
        for root in roots:
            if _overlap(mount, root):
                message = t(
                    "companion.errors.topology_mount_overlap",
                    locale=locale,
                    prefix=prefix,
                    mount=mount,
                    root=root,
                )
                return message, _EXTRA_FIELD
        for other, other_mount in mounts[index + 1 :]:
            if _overlap(mount, other_mount):
                message = t(
                    "companion.errors.topology_mounts_overlap",
                    locale=locale,
                    prefix=prefix,
                    other=other,
                )
                return message, _EXTRA_FIELD
    return fallback, None


def _validate_runtime_topology(
    vault_root: Path, settings: Settings, *, locale: str = DEFAULT_LOCALE
) -> None:
    try:
        validate_root_topology(
            vault_root,
            memory_root=settings.memory_root,
            extra_read_vaults=settings.extra_read_vaults,
        )
    except RootTopologyError as exc:
        message, _field = _topology_refusal(
            vault_root,
            settings.memory_root,
            settings.extra_read_vaults,
            locale=locale,
            fallback=str(exc),
        )
        raise ConfigValidationError(message) from exc


# The last index this process checked and found healthy: path to (size, mtime in ns).
_HEALTHY_INDEX: dict[str, tuple[int, int]] = {}
# The indexes this process met damaged by a stronger look than the one of the state:
# path to the (size, mtime in ns) the file had before that look.
_DAMAGED_INDEX: dict[str, tuple[int, int]] = {}
# Among them, those where a request failed on the damage, with what SQLite said. A check
# can pass over what a request met, so a clean diagnosis of the same file does not end it.
_MET_DAMAGE: dict[str, str] = {}
# The version of the file could not be read: no file has this mark.
_UNKNOWN_MARK: Final[tuple[int, int]] = (-1, -1)


def _index_mark(db_path: Path) -> tuple[int, int]:
    status = db_path.stat()
    return status.st_size, status.st_mtime_ns


def remember_companion_damage(detail: str, profile_path: Path | None = None) -> None:
    """Remember that a request met damage in the index of the panel.

    The mark is the one of the file as the failed request left it: what it wrote before
    it failed has moved the file, and what SQLite met then is still there.
    """
    vault_root, settings = _build_runtime_settings(read_companion_profile(profile_path).profile)
    if vault_root is None:
        return
    db_path = sidecar_index_db(vault_root, settings=settings)
    seen = _UNKNOWN_MARK
    with suppress(OSError):
        seen = _index_mark(db_path)
    _DAMAGED_INDEX[str(db_path)] = seen
    _MET_DAMAGE[str(db_path)] = detail


def _forget_damage(key: str) -> None:
    _DAMAGED_INDEX.pop(key, None)
    _MET_DAMAGE.pop(key, None)


async def _still_damaged(db_path: Path, proven: tuple[int, int], seen: tuple[int, int]) -> bool:
    """Say whether remembered damage holds for the file as it is now, or forget it."""
    key = str(db_path)
    # A file that has not moved is not checked again.
    finding = None
    if proven != seen:
        finding = await asyncio.to_thread(quick_check_index, db_path, thorough=True)
    _HEALTHY_INDEX.clear()
    if proven == seen or finding is not None:
        # A check that could not look proves nothing: the next read checks again.
        if finding is None or finding_is_damage(finding):
            _DAMAGED_INDEX[key] = seen
        return True
    # Another request may have met damage during this check: its mark stays.
    if _DAMAGED_INDEX.get(key) == proven:
        _forget_damage(key)
    _HEALTHY_INDEX[key] = seen
    return False


async def _read_index_stats(
    vault_root: Path | None,
    settings: Settings,
    *,
    trust_last_check: bool = False,
    use_memory: bool = True,
) -> dict[str, Any]:
    """Count what the index holds, or say that it is damaged (``problem``).

    A damaged index must not take the whole state with it: the page that names the
    repair is drawn from that state. A lock is not damage and is raised as it came.

    The check of the tables takes seconds on a large index and holds a read lock
    against the assistants: with ``trust_last_check``, a file that has not moved since
    it was found healthy is only counted. For this read, any line of the check counts as
    damage, one that only says SQLite could not read included. A damaged verdict of this
    check is never remembered. Damage met by a stronger look is: this check can pass over it, so the
    file is called damaged until it moves and a thorough check finds nothing. Without
    ``use_memory`` only what this look finds counts.
    """
    empty: dict[str, Any] = {"note_count": 0, "chunk_count": 0, "generation": 0}
    damaged: dict[str, Any] = {**empty, "problem": _INDEX_PROBLEM_DAMAGED}
    db_path = None if vault_root is None else sidecar_index_db(vault_root, settings=settings)
    if db_path is None or not db_path.is_file():
        return empty
    key = str(db_path)
    store = SQLiteFTS5Store()
    try:
        # Taken before the reads: a change during the check is seen the next time.
        seen = _index_mark(db_path)
        await store.open(db_path, read_only=True)
        stats = await store.stats()
        # Only now: a journal left by a killed program stops the reads above, and the
        # update that rolls it back must not be refused from memory.
        proven = _DAMAGED_INDEX.get(key) if use_memory else None
        if proven is not None:
            if await _still_damaged(db_path, proven, seen):
                return damaged
        # The counts read a few pages only: damage elsewhere would read as ready.
        elif not (trust_last_check and _HEALTHY_INDEX.get(key) == seen):
            finding = await asyncio.to_thread(quick_check_index, db_path)
            _HEALTHY_INDEX.clear()
            if finding is not None:
                return damaged
            _HEALTHY_INDEX[key] = seen
        return {
            "note_count": stats.note_count,
            "chunk_count": stats.chunk_count,
            "generation": stats.generation,
        }
    except (ValueError, sqlite3.DatabaseError) as exc:
        # A value that does not read is damage too.
        if isinstance(exc, ValueError) or is_index_unreadable(exc):
            _HEALTHY_INDEX.clear()
            # An older SQLite raises from a thorough check: once per version of the file.
            if key in _DAMAGED_INDEX:
                _DAMAGED_INDEX[key] = seen
            return damaged
        # An empty file holds no index at all: an update creates it.
        if is_index_without_tables(exc):
            return empty
        raise
    finally:
        await store.close()


_INDEX_PROBLEM_DAMAGED: Final[str] = "damaged"


def _index_damaged_key(settings: Settings) -> str:
    """Name the sentence for a damaged index: no rebuild can be advised while read-only."""
    if settings.read_only:
        return "companion.home.verdict_index_damaged_read_only"
    return "companion.errors.index_damaged"


def _index_damaged_refusal(settings: Settings, locale: str) -> CompanionRefusalError:
    return CompanionRefusalError(
        t(_index_damaged_key(settings), locale=locale),
        code="index_damaged",
        http_status=HTTPStatus.CONFLICT,
    )


async def _refuse_damaged_index(
    vault_root: Path, settings: Settings, *, locale: str, use_memory: bool = True
) -> None:
    """Refuse with the cause and the way out when the index is proven damaged.

    Any other failure of this read-only look is left to what comes next. A journal left
    by a killed program refuses the look (``SQLITE_READONLY_ROLLBACK``), and only the
    writable open of an update rolls it back.
    """
    try:
        stats = await _read_index_stats(vault_root, settings, use_memory=use_memory)
    except (OSError, sqlite3.Error) as exc:
        _LOGGER.info("Companion could not look at the index first: %s", exc)
        return
    if "problem" in stats:
        raise _index_damaged_refusal(settings, locale)


def _is_undecodable_text(cause: BaseException) -> bool:
    """Say whether a stored text is no longer UTF-8: SQLite gives that no error code."""
    return (
        isinstance(cause, sqlite3.DatabaseError)
        and getattr(cause, "sqlite_errorcode", None) is None
        and str(cause).startswith(_UNDECODABLE_TEXT_PREFIX)
    )


_UNDECODABLE_TEXT_PREFIX: Final[str] = "Could not decode to UTF-8"


def _remember_search_damage(
    causes: Iterable[BaseException], db_path: Path, seen: tuple[int, int]
) -> bool:
    """Remember the damage a search met among the causes it hid, and say if there is one."""
    for cause in causes:
        if is_index_damaged(cause) or _is_undecodable_text(cause):
            _DAMAGED_INDEX[str(db_path)] = seen
            _MET_DAMAGE[str(db_path)] = str(cause)
            return True
    return False


def companion_read_only(profile_path: Path | None = None) -> bool:
    """Say whether this panel runs in read-only mode."""
    return _build_runtime_settings(read_companion_profile(profile_path).profile)[1].read_only


REGISTRATION_THIS_VAULT: Final[str] = "registered_this_vault"
_ENV_DURABILITY: Final[str] = "DATACRON_DURABILITY"
REGISTRATION_OTHER_VAULT: Final[str] = "registered_other_vault"
REGISTRATION_NONE: Final[str] = "not_registered"
REGISTRATION_NO_FILE: Final[str] = "no_config_file"
REGISTRATION_UNREADABLE: Final[str] = "unreadable"
REGISTRATION_UNSPECIFIED: Final[str] = "registered_vault_unspecified"


def _entry_memory_matches(
    env: Mapping[str, object], vault_root: Path, memory_root: Path | None
) -> bool:
    """Say whether the memory vault of an entry is the one the Companion works with.

    A missing, null, empty or blank entry memory root means no separate memory vault.
    Any other string is compared as written, with the same path normalization as the
    vault root, and a value that is not a string never matches.
    """
    raw = env.get(ENV_MEMORY_ROOT)
    if raw is None:
        entry_memory: str | None = None
    elif isinstance(raw, str):
        entry_memory = raw if raw.strip() else None
    else:
        return False
    if memory_root is None:
        # Single-Vault: no separate memory vault, or the vault named as its own memory.
        return entry_memory is None or env_names_vault({ENV_VAULT_ROOT: entry_memory}, vault_root)
    return entry_memory is not None and env_names_vault({ENV_VAULT_ROOT: entry_memory}, memory_root)


def _entry_registration(
    env: Mapping[str, object], vault_root: Path | None, memory_root: Path | None
) -> str:
    """Classify the environment of a Datacron entry against the Companion's vaults.

    The entry must name the Companion's vault. Its memory root must then agree with
    the Companion's layout: absent or equal to the vault in Single-Vault, equal to
    the memory vault in Dual-Vault. Otherwise the entry serves another memory vault.
    """
    entry_vault = env.get(ENV_VAULT_ROOT)
    if vault_root is None or not isinstance(entry_vault, str) or not entry_vault.strip():
        # The server then resolves its vault from its arguments or from the
        # environment of the client process: the entry alone cannot say.
        return REGISTRATION_UNSPECIFIED
    if env_names_vault(env, vault_root) and _entry_memory_matches(env, vault_root, memory_root):
        return REGISTRATION_THIS_VAULT
    return REGISTRATION_OTHER_VAULT


def _read_registration(
    target: ClientTarget, vault_root: Path | None, memory_root: Path | None
) -> tuple[str, dict[str, object] | None]:
    """Read one client config once: what it registers and the environment of the entry.

    Whatever goes wrong with one client is confined to its own row, so one bad file
    never breaks the whole state.
    """
    try:
        if not target.config_path.is_file():
            # A missing file reads as no entry; anything else at that path is not read.
            absent = not target.config_path.exists()
            return REGISTRATION_NO_FILE, read_datacron_env(target) if absent else None
        env = read_datacron_env(target)
        if env is None:
            return REGISTRATION_NONE, None
        return _entry_registration(env, vault_root, memory_root), env
    except (MCPClientError, OSError, ValueError, RuntimeError, RecursionError) as exc:
        _LOGGER.warning(
            "MCP registration state unavailable client=%s error=%s",
            target.client_id,
            type(exc).__name__,
        )
        return REGISTRATION_UNREADABLE, None


def _mcp_registration_state(
    target: ClientTarget, vault_root: Path | None, memory_root: Path | None = None
) -> str:
    """Say what a client config really registers, never just that the file exists.

    The environment of the entry never leaves this function: only the resulting state.
    """
    return _read_registration(target, vault_root, memory_root)[0]


def _entry_is_strict(env: Mapping[str, object] | None) -> bool:
    """Say whether an entry asks for strict durability; only this leaves the file."""
    return str((env or {}).get(_ENV_DURABILITY, "")).strip().lower() == "strict"


def _machine_grants_write() -> bool:
    """Say whether a write permission of the whole computer reaches an entry that has none."""
    # A system-wide variable is not in the user's own key; this process inherited it.
    if os.environ.get(ENV_WRITE_PATHS, "").strip():
        return True
    try:
        return bool((get_user_write_env() or "").strip())
    except OSError:
        return True  # It cannot be read: no entry is then told it can only read.


def _machine_write_in_account() -> bool:
    """Say whether that permission can be removed from the variables of this account."""
    try:
        return bool((get_user_write_env() or "").strip())
    except OSError:
        return True  # It cannot be read: the list of the account is the place to look.


def _within_roots(text: str, roots: tuple[Path, ...]) -> bool:
    candidate = Path(text).expanduser()
    try:
        return candidate.is_absolute() and any(
            is_surely_within(candidate.resolve(), root) for root in roots
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _entry_write(env: Mapping[str, object] | None, policy: EnterprisePolicy | None) -> bool | None:
    """Say whether the server of an entry may write; ``None`` when that cannot be told.

    Only this answer leaves the server, never a value of the entry or of the computer.
    """
    if env is None:
        return None
    if env_flag_enabled(env.get(ENV_READ_ONLY)) or (policy is not None and policy.force_read_only):
        return False
    if ENV_WRITE_PATHS not in env:
        return None if _machine_grants_write() else False
    value = env[ENV_WRITE_PATHS]
    if not isinstance(value, str):
        return None
    paths = split_env_paths(value)
    if policy is not None and policy.allowed_write_roots:
        paths = [path for path in paths if _within_roots(path, policy.allowed_write_roots)]
    return bool(paths)


def _target_row(
    target: ClientTarget,
    vault_root: Path | None,
    memory_root: Path | None,
    policy: EnterprisePolicy | None,
) -> dict[str, Any]:
    registration, env = _read_registration(target, vault_root, memory_root)
    return {
        "client_id": target.client_id,
        "display_name": target.display_name,
        "scope": target.scope,
        "config_path": str(target.config_path),
        "registration": registration,
        "strict": _entry_is_strict(env),
        "write": _entry_write(env, policy),
        "read_only": env is not None and env_flag_enabled(env.get(ENV_READ_ONLY)),
        # Setup keeps the write folders of an entry that names this vault, and of no other.
        "same_vault": bool(
            env is not None and vault_root is not None and env_names_vault(env, vault_root)
        ),
    }


# The order of the list on the page: the default first, and the choice naming both last.
_PANEL_SCOPE_ORDER: Final[tuple[str, ...]] = (
    INSTALL_SCOPE_USER,
    INSTALL_SCOPE_PROJECT,
    INSTALL_SCOPE_BOTH,
)


def _discover_mcp_targets(
    vault_root: Path | None,
    memory_root: Path | None = None,
    policy: EnterprisePolicy | None = None,
) -> list[dict[str, Any]]:
    scopes = (SCOPE_USER, SCOPE_PROJECT) if vault_root is not None else (SCOPE_USER,)
    targets = discover_targets(
        scopes=scopes,
        project_dir=vault_root if vault_root is not None else Path.cwd(),
    )
    return [_target_row(target, vault_root, memory_root, policy) for target in targets]


def _holds_no_setting(snapshot: VaultConfigSnapshot) -> bool:
    """Whether a refused VAULT.yaml is empty or holds only comments."""
    if not snapshot.present or snapshot.valid:
        return False
    path = Path(snapshot.config_path)
    try:
        if path.stat().st_size > VAULT_CONFIG_MAX_BYTES:
            return False
        return yaml.safe_load(path.read_bytes().decode("utf-8")) is None
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError):
        return False


async def get_companion_state(profile_override: Path | None = None) -> dict[str, Any]:
    """Assemble the complete initial state for the Companion frontend."""
    profile_snap = read_companion_profile(profile_override)
    profile = profile_snap.profile
    env_settings = get_settings()
    # One policy snapshot feeds read_only, its source and the policy view, so the three agree.
    _, active_policy = load_system_policy()
    vault_root, settings = _build_runtime_settings(profile)
    _vault, _memory, memory_source = _resolve_runtime_roots(profile, env_settings)
    # The editable fields show what the profile stores, never a value inherited from
    # the environment: saving the topology back must not persist the environment.
    effective_profile = CompanionProfile(
        vault_path=str(vault_root) if vault_root else profile.vault_path,
        memory_vault_path=profile.memory_vault_path,
        extra_read_vaults=dict(profile.extra_read_vaults),
        ui_language=profile.ui_language,
        cli_timeout_seconds=profile.cli_timeout_seconds,
        enable_write=profile.enable_write,
        durability=profile.durability,
    )
    # The disk is asked once per root: the state is read again after most actions.
    is_folder = cache(_is_folder)
    vault_ready = vault_root is not None and is_folder(vault_root)
    absent = _missing_folders(vault_root, settings.memory_root, is_folder)
    missing = absent[0] if absent else None
    vault_cfg_snap = VaultConfigSnapshot(
        contract_version=1,
        config_path="",
        present=False,
        content_hash="absent",
        valid=True,
        values=VaultConfig().model_dump(mode="json"),
        errors=[],
    )
    if vault_root is not None and vault_ready:
        try:
            vault_cfg_snap = read_vault_config_snapshot(
                vault_root, settings=settings, locale=profile.ui_language
            )
        except OSError as exc:
            # A missing folder is what the page says first. Otherwise the file itself
            # does not answer: it is shown as one that cannot be used.
            if not absent:
                vault_cfg_snap = replace(
                    vault_cfg_snap,
                    present=True,
                    valid=False,
                    errors=[strip_prefix_from_error(exc)],
                )
    # The index and the read-only setting of a vault with a folder gone are not looked at:
    # they sit in one of these folders, which may not even answer.
    index_stats = await _read_index_stats(
        vault_root if vault_ready and not absent else None, settings, trust_last_check=True
    )
    is_dual = vault_root is not None and settings.memory_root is not None
    read_only = bool(
        settings.read_only or (active_policy is not None and active_policy.force_read_only)
    )
    read_only_line = (
        None
        if read_only or vault_root is None or not vault_ready or absent
        else ineffective_read_only_line(vault_root, settings, snapshot=vault_cfg_snap)
    )
    return {
        "version": __version__,
        "read_only": read_only,
        "ineffective_read_only": None if read_only_line is None else str(read_only_line),
        "read_only_source": _read_only_source(env_settings, active_policy),
        "profile_write_enabled": bool(profile.enable_write),
        "policy": _policy_view(active_policy),
        "profile_snapshot": {
            **profile_snap.to_dict(),
            "profile": asdict(effective_profile),
        },
        "vault_config_snapshot": {
            **vault_cfg_snap.to_dict(),
            "empty": _holds_no_setting(vault_cfg_snap),
        },
        "readiness": {
            "vault_ready": vault_ready,
            "vault_mode": "dual" if is_dual else ("single" if vault_ready else "unconfigured"),
            "index_stats": index_stats,
            "folder_missing": (
                None if missing is None else {"field": missing[0], "path": str(missing[1])}
            ),
            "folders_missing": [{"field": field, "path": str(path)} for field, path in absent],
            "memory_root": str(settings.memory_root) if is_dual else None,
            # Not the index count: it is 0 right after a restore. Bounded in time.
            "note_files": (
                None
                if vault_root is None or absent
                else await asyncio.to_thread(restore.note_files, vault_root, settings.memory_root)
            ),
            "memory_source": memory_source if is_dual else _MEMORY_SOURCE_NONE,
            "memory_env_unused_root": _unused_env_memory_root(
                profile,
                env_settings,
                memory_source if is_dual else _MEMORY_SOURCE_NONE,
                vault_root,
            ),
        },
        "mcp_targets": _discover_mcp_targets(
            vault_root, settings.memory_root if is_dual else None, active_policy
        ),
        "machine_write": _machine_grants_write(),
        "machine_write_in_account": _machine_write_in_account(),
        "manual_steps": _manual_steps(),
        "log_folder": str(env_settings.log_dir),
        "choices": {
            "clients": list(CLIENT_CHOICES),
            "client_names": {
                client_id: client_display_name(client_id) for client_id in ALL_CLIENT_IDS
            },
            "scopes": list(_PANEL_SCOPE_ORDER),
            "durability_modes": sorted(VALID_DURABILITY_MODES),
            "timeouts": list(ALLOWED_CLI_TIMEOUTS),
        },
        "i18n": companion_i18n_bundle(effective_profile.ui_language),
        # Read from memory only: no disk is looked at when the page loads.
        "emergency": {"job": emergency.current_job(effective_profile.ui_language)},
        "restore": {"job": restore.current_job()},
        "locked": locked.state(
            effective_profile.ui_language,
            None if vault_root is None else settings.memory_root or vault_root,
        ),
        "backup": _backup_view(
            None if profile_snap.present and not profile_snap.valid else vault_root,
            settings,
            effective_profile.ui_language,
            folder_gone=bool(absent),
        ),
    }


def _read_only_source(env_settings: Settings, policy: EnterprisePolicy | None) -> str:
    """Name what made the Companion read-only: the policy, the settings, or nothing."""
    if policy is not None and policy.force_read_only:
        return _READ_ONLY_SOURCE_POLICY
    if env_settings.read_only:
        return _READ_ONLY_SOURCE_SETTINGS
    return _READ_ONLY_SOURCE_NONE


def _policy_view(policy: EnterprisePolicy | None) -> dict[str, Any]:
    """Describe the active system policy for the page, with no environment or secret."""
    if policy is None:
        return {
            "active": False,
            "force_read_only": False,
            "require_strict_durability": False,
            "allowed_tool_profiles": [],
            "allowed_write_roots": [],
        }
    return {
        "active": True,
        "force_read_only": bool(policy.force_read_only),
        "require_strict_durability": bool(policy.require_strict_durability),
        "allowed_tool_profiles": list(policy.allowed_tool_profiles),
        "allowed_write_roots": [str(root) for root in policy.allowed_write_roots],
    }


def _require_valid_profile(snapshot: CompanionProfileSnapshot, locale: str) -> None:
    """Refuse to act for a damaged profile.

    Its snapshot holds the defaults, so an action would run on whatever vault the
    environment names, with write access on.
    """
    if snapshot.present and not snapshot.valid:
        raise ConfigValidationError(
            t(
                "companion.errors.profile_damaged_action",
                locale=locale,
                path=snapshot.config_path,
                errors="; ".join(snapshot.errors),
            )
        )


def _require_writable_companion(settings: Settings, locale: str) -> None:
    """Refuse mutating Companion operations while read-only mode or policy is active."""
    if settings.read_only:
        raise ReadOnlyModeError(t("companion.errors.read_only_policy", locale=locale))


def _validate_topology_payload(
    values: Mapping[str, Any],
    resolved_fields: Mapping[str, Path],
    *,
    locale: str,
) -> None:
    raw_extra = values.get("extra_read_vaults")
    if isinstance(raw_extra, Mapping):
        # The profile writer refuses these too, but only in English.
        for raw_prefix, raw_extra_path in raw_extra.items():
            prefix, target = str(raw_prefix).strip(), str(raw_extra_path).strip()
            if not prefix and not target:
                continue
            try:
                validate_extra_vault_prefix(prefix)
            except ValueError as exc:
                raise ConfigValidationError(
                    t("companion.errors.extra_prefix_invalid", locale=locale, prefix=prefix)
                ) from exc
            if not target:
                raise ConfigValidationError(
                    t("companion.errors.extra_path_empty", locale=locale, prefix=prefix)
                )
    if "vault_path" in resolved_fields:
        _require_separate_folders(raw_extra, resolved_fields, locale=locale)


def _require_separate_folders(
    raw_extra: object, resolved_fields: Mapping[str, Path], *, locale: str
) -> None:
    """Refuse a layout where one folder of a request holds another."""
    extra_resolved: dict[str, Path] = {}
    if isinstance(raw_extra, Mapping):
        for raw_prefix, raw_extra_path in raw_extra.items():
            if not isinstance(raw_prefix, str) or not isinstance(raw_extra_path, str):
                continue
            if not raw_extra_path.strip():
                continue
            try:
                clean_prefix = validate_extra_vault_prefix(raw_prefix)
            except (TypeError, ValueError):
                continue
            extra_resolved[clean_prefix] = _resolved_or_spelled(Path(raw_extra_path.strip()))
    try:
        validate_root_topology(
            resolved_fields["vault_path"],
            memory_root=resolved_fields.get("memory_vault_path"),
            extra_read_vaults=extra_resolved,
        )
    except RootTopologyError as exc:
        message, field = _topology_refusal(
            resolved_fields["vault_path"],
            resolved_fields.get("memory_vault_path"),
            extra_resolved,
            locale=locale,
            fallback=str(exc),
        )
        if field is None:
            raise ConfigValidationError(message) from exc
        raise CompanionRefusalError(message, code="topology_overlap", field=field) from exc


def _clean_topology_folders(values: dict[str, Any]) -> None:
    """Put the cleaned folder texts back, so that the stored profile holds them."""
    for field in _FOLDER_FIELDS:
        raw = values.get(field)
        if isinstance(raw, str):
            values[field] = clean_folder_text(raw)
    extra = values.get(_EXTRA_FIELD)
    if isinstance(extra, Mapping):
        values[_EXTRA_FIELD] = {
            prefix: clean_folder_text(path) if isinstance(path, str) else path
            for prefix, path in extra.items()
        }


def _leave_unreadable_mounts_behind(
    values: dict[str, Any], current: CompanionProfileSnapshot
) -> None:
    """Drop the stored mounts whose disk cannot answer, for a save that changes the vault.

    One of them would stop the index of the new vault. A mount that answers stays.
    """
    extra = values.get(_EXTRA_FIELD)
    if not isinstance(extra, Mapping):
        return
    stored = {clean_folder_text(path) for path in current.profile.extra_read_vaults.values()}

    def _unreadable(text: object) -> bool:
        if not isinstance(text, str) or text not in stored:
            return False
        try:
            Path(text).expanduser().resolve()
        except OSError:
            return True
        return False

    values[_EXTRA_FIELD] = {prefix: path for prefix, path in extra.items() if not _unreadable(path)}


def _same_folder(candidate: Path, text: str, known: str) -> bool:
    """Say whether a request names the folder the page was already showing."""
    return bool(known) and (text == known or candidate == _resolved_or_spelled(Path(known)))


@dataclass(frozen=True, slots=True)
class _NamedFolder:
    """One folder of a topology request, and whether the request changes it."""

    field: str
    path: Path
    state: FolderState
    changed: bool


def _refuse_home_folder(path: Path, field: str, locale: str) -> None:
    """Refuse the whole personal folder in the words of the panel."""
    if path == Path.home().expanduser().resolve():
        raise CompanionRefusalError(
            t("companion.errors.home_folder", locale=locale),
            code="home_folder",
            field=field,
            path=str(path),
        )


def _named_folders(
    values: Mapping[str, Any], current: CompanionProfileSnapshot, locale: str
) -> list[_NamedFolder]:
    """Resolve the main and memory folders, refusing a changed one that cannot be used."""
    stored = current.profile
    # The page shows the resolved vault, which may come from the environment.
    shown, _memory, _source = _resolve_runtime_roots(stored, get_settings())
    shown_vault = str(shown) if shown is not None else ""
    known_vault = stored.vault_path or shown_vault
    known = dict(zip(_FOLDER_FIELDS, (known_vault, stored.memory_vault_path), strict=True))
    texts = {
        _FOLDER_FIELDS[0]: {clean_folder_text(stored.vault_path), shown_vault},
        _FOLDER_FIELDS[1]: {clean_folder_text(stored.memory_vault_path)},
    }
    folders: list[_NamedFolder] = []
    for field in _FOLDER_FIELDS:
        text = values.get(field)
        if not isinstance(text, str) or not text.strip():
            continue
        if text in texts[field]:
            # Left as it was: its disk may be locked while another folder changes.
            candidate = _resolved_or_spelled(Path(text))
        else:
            candidate = Path(text).expanduser().resolve()
            # A relative text means another folder when the panel starts elsewhere.
            _require_absolute(text, field, locale)
        changed = not _same_folder(candidate, text, known[field])
        state = check_folder(candidate)
        if changed and state in ("not_folder", "unreachable"):
            raise _folder_refusal(state, candidate, field, locale)
        _refuse_home_folder(candidate, field, locale)
        folders.append(_NamedFolder(field, candidate, state, changed))
    return folders


def _changed_missing_extras(
    values: Mapping[str, Any], current: CompanionProfileSnapshot, locale: str
) -> list[Path]:
    """Refuse a changed extra folder that cannot be used; return the changed absent ones."""
    extra = values.get(_EXTRA_FIELD)
    if not isinstance(extra, Mapping):
        return []
    missing: list[Path] = []
    stored = {clean_folder_text(path) for path in current.profile.extra_read_vaults.values()}
    for text in extra.values():
        if not isinstance(text, str) or not text.strip() or text in stored:
            continue
        _require_absolute(text, _EXTRA_FIELD, locale)
        candidate = Path(text).expanduser().resolve()
        if any(_same_folder(candidate, text, known) for known in stored):
            continue
        state = check_folder(candidate)
        if state == "missing":
            missing.append(candidate)
        elif state != "ready":
            raise _folder_refusal(state, candidate, _EXTRA_FIELD, locale)
    return missing


def _requested_paths(payload: Mapping[str, Any], key: str) -> frozenset[str]:
    raw = payload.get(key)
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(item for item in raw if isinstance(item, str))


def _require_folder_answers(
    folders: list[_NamedFolder],
    extras: list[Path],
    *,
    create_missing: frozenset[str],
    keep_missing: frozenset[str],
    locale: str,
) -> None:
    """Ask about each new folder that does not exist, one path per answer."""
    for folder in folders:
        if folder.changed and folder.state == "missing" and str(folder.path) not in create_missing:
            raise CompanionRefusalError(
                t(
                    "companion.errors.folder_missing_question",
                    locale=locale,
                    path=str(folder.path),
                ),
                code="folder_missing",
                field=folder.field,
                path=str(folder.path),
                http_status=HTTPStatus.CONFLICT,
            )
    for path in extras:
        if str(path) not in keep_missing:
            raise CompanionRefusalError(
                t("companion.errors.extra_missing_question", locale=locale, path=str(path)),
                code="extra_missing",
                field=_EXTRA_FIELD,
                path=str(path),
                http_status=HTTPStatus.CONFLICT,
            )


def _settings_of(host: Path) -> dict[str, Any]:
    """Return what the settings file of ``host`` sets, or what a new one would."""
    config = load_vault_config(host / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME)
    if config is None:
        seeded = _format_vault_yaml("", datetime.now(tz=UTC))
        config = VaultConfig.model_validate(yaml.safe_load(seeded))
    settings = config.model_dump(mode="json", exclude={"datacron_version", "vault_id", "created"})
    settings["archive_tags"] = config.top_level_archive_tags
    return settings


def _readable_settings_of(host: Path) -> dict[str, Any] | None:
    """Return the settings of ``host``; ``None`` when they cannot be read, never a guess."""
    with suppress(OSError, ValueError, TypeError, yaml.YAMLError):
        return _settings_of(host)
    return None


def _settings_question(
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
    *,
    old_host: Path,
    new_host: Path,
    locale: str,
) -> str:
    """Word what changes with the settings file, naming only what could be read."""
    folders = {"old": str(old_host), "new": str(new_host)}
    if (
        before is not None
        and after is not None
        and before["excluded_folders"] == after["excluded_folders"]
    ):
        differing = sorted(key for key in before if before[key] != after.get(key))
        return t(
            "companion.errors.settings_change_other",
            locale=locale,
            names=", ".join(differing),
            **folders,
        )

    def _left_out(settings: Mapping[str, Any] | None) -> str:
        if settings is None:
            return t("companion.errors.settings_unreadable", locale=locale)
        names = ", ".join(settings["excluded_folders"])
        return names or t("companion.errors.settings_none", locale=locale)

    return t(
        "companion.errors.settings_change_question",
        locale=locale,
        before=_left_out(before),
        after=_left_out(after),
        **folders,
    )


def _require_settings_answer(
    values: Mapping[str, Any],
    stored: CompanionProfile,
    resolved: Mapping[str, Path],
    *,
    accepted: frozenset[str],
    locale: str,
) -> None:
    """Ask before a save makes another settings file apply, excluded folders included."""
    if not stored.vault_path:
        return
    memory = str(values.get("memory_vault_path", stored.memory_vault_path) or "")
    field = "memory_vault_path" if memory else "vault_path"
    typed = memory or str(values.get("vault_path", stored.vault_path) or "")
    if not typed:
        return
    old_host = _resolved_or_spelled(Path(stored.memory_vault_path or stored.vault_path))
    new_host = resolved.get(field) or Path(typed).expanduser().resolve()
    # A folder that is gone holds no setting to compare with.
    if old_host == new_host or not _is_folder(old_host) or str(new_host) in accepted:
        return
    before = _readable_settings_of(old_host)
    after = _readable_settings_of(new_host)
    if before is not None and before == after:
        return
    raise CompanionRefusalError(
        _settings_question(before, after, old_host=old_host, new_host=new_host, locale=locale),
        code="settings_change",
        field=field,
        path=str(new_host),
        http_status=HTTPStatus.CONFLICT,
    )


def _make_folder(path: Path, created: list[Path]) -> None:
    """Create ``path`` and record what did not exist, parents first."""
    absent = [folder for folder in (path, *path.parents) if not folder.exists()]
    created.extend(reversed(absent))
    path.mkdir(parents=True, exist_ok=True)


def _folders_under(root: Path) -> set[Path]:
    """Return ``root`` and every folder below it, or nothing when it is absent."""
    if not _is_folder(root):
        return set()
    return {root, *(item for item in root.rglob("*") if item.is_dir())}


def _folder_failure(
    error: Exception,
    path: Path,
    field: str,
    *,
    previous: CompanionProfileSnapshot,
    written: CompanionProfileSnapshot,
    profile_path: Path | None,
    leftover: bool,
    locale: str,
) -> CompanionRefusalError:
    """Put the previous profile back when there was one, and say what was kept.

    The refusal carries the hash the profile now has, so that the next save of the
    page is not taken for a conflict.
    """
    key = "folder_failed_saved"
    profile_hash = written.content_hash
    if previous.present and previous.valid:
        try:
            restored = write_companion_profile_cas(
                asdict(previous.profile), path=profile_path, expected_hash=written.content_hash
            )
        except (ConfigContractError, OSError) as exc:
            _LOGGER.warning("Companion could not restore the previous profile: %s", exc)
        else:
            key = "folder_failed_leftover" if leftover else "folder_failed_unchanged"
            profile_hash = restored.content_hash
    # The full text of a system error repeats the path, with doubled backslashes.
    detail = (error.strerror if isinstance(error, OSError) else None) or str(error)
    return CompanionRefusalError(
        t(f"companion.errors.{key}", locale=locale, path=str(path), detail=detail),
        code="folder_failed",
        field=field,
        path=str(path),
        extra={"profile_hash": profile_hash},
    )


def _prepare_saved_folders(
    profile: CompanionProfile,
    *,
    create_missing: frozenset[str],
    allowed_roots: tuple[Path, ...],
    previous: CompanionProfileSnapshot,
    written: CompanionProfileSnapshot,
    profile_path: Path | None,
    locale: str,
) -> None:
    """Initialize the vaults that exist, and create only those the request accepted."""
    vault_root, settings = _build_runtime_settings(profile)
    if vault_root is None:
        return
    sidecar_target = settings.memory_root if settings.memory_root is not None else vault_root
    created: list[Path] = []
    sidecar = sidecar_target / SIDECAR_DIR_NAME
    sidecar_before: set[Path] | None = None
    failing = (_FOLDER_FIELDS[0], vault_root)
    try:
        if str(vault_root) in create_missing and (
            not allowed_roots or any(is_surely_within(vault_root, root) for root in allowed_roots)
        ):
            _make_folder(vault_root, created)
        if sidecar_target != vault_root:
            failing = (_FOLDER_FIELDS[1], sidecar_target)
        if (sidecar_target.is_dir() or str(sidecar_target) in create_missing) and (
            not allowed_roots
            or any(
                is_surely_within(sidecar_target / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME, root)
                for root in allowed_roots
            )
        ):
            _make_folder(sidecar_target, created)
            if not (sidecar / VAULT_CONFIG_FILENAME).is_file():
                # The initialization makes its folders before the file that can fail.
                sidecar_before = _folders_under(sidecar)
            initialize_vault(sidecar_target)
    except Exception as exc:
        _LOGGER.warning("Companion could not prepare %s: %s", failing[1], exc)
        made = list(created)
        if sidecar_before is not None:
            with suppress(OSError):
                new_folders = _folders_under(sidecar) - sidecar_before
                made += sorted(new_folders, key=lambda folder: len(folder.parts))
        for folder in reversed(made):
            # Only what this request made and left empty: never a recursive removal.
            with suppress(OSError):
                folder.rmdir()
        raise _folder_failure(
            exc,
            failing[1],
            failing[0],
            previous=previous,
            written=written,
            profile_path=profile_path,
            leftover=any(_is_folder(folder) for folder in made),
            locale=locale,
        ) from exc


async def save_companion_topology(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Validate and save Companion topology & preferences under CAS protection."""
    locale = companion_locale(profile_path)
    _require_writable_companion(enforce_system_policy(get_settings()), locale)
    expected_hash = payload.get("expected_hash")
    exp_str = str(expected_hash) if isinstance(expected_hash, str) and expected_hash else None
    values = payload.get("profile")
    if not isinstance(values, Mapping):
        raise ValueError(t("companion.errors.profile_mapping_missing", locale=locale))
    values = dict(values)
    _, active_policy = load_system_policy()
    if (
        active_policy is not None
        and active_policy.require_strict_durability
        and "durability" in values
        and values.get("durability") != "strict"
    ):
        raise ConfigValidationError(t("companion.errors.strict_durability_required", locale=locale))
    current = read_companion_profile(profile_path)
    if current.present and not current.valid and payload.get("reset_profile") is not True:
        # The page then shows defaults: replacing the file must be asked for.
        raise ConfigValidationError(
            t(
                "companion.errors.profile_invalid",
                locale=locale,
                errors="; ".join(current.errors),
            )
        )
    _clean_topology_folders(values)
    if (
        "vault_path" in values
        and isinstance(values["vault_path"], str)
        and not values["vault_path"]
        and (current.profile.vault_path or get_settings().vault_root is None)
    ):
        # Saving it would disconnect the panel while the assistants keep the vault, or
        # announce a saved topology when nothing names a vault.
        raise CompanionRefusalError(
            t("companion.errors.vault_path_required", locale=locale),
            code="vault_path_required",
            field="vault_path",
        )
    folders = _named_folders(values, current, locale)
    if any(folder.changed and folder.field == _FOLDER_FIELDS[0] for folder in folders):
        _leave_unreadable_mounts_behind(values, current)
    extras = _changed_missing_extras(values, current, locale)
    resolved_fields = {folder.field: folder.path for folder in folders}
    _validate_topology_payload(values, resolved_fields, locale=locale)
    create_missing = _requested_paths(payload, "create_missing")
    allowed_roots = active_policy.allowed_write_roots if active_policy is not None else ()
    if allowed_roots and "vault_path" in resolved_fields:
        # An unchanged folder that is gone stays gone: nothing to hold to the policy.
        left_alone = {
            folder.field
            for folder in folders
            if not folder.changed
            and folder.state != "ready"
            and str(folder.path) not in create_missing
        }
        candidate_vault = resolved_fields["vault_path"]
        sidecar_field = (
            "memory_vault_path" if "memory_vault_path" in resolved_fields else "vault_path"
        )
        candidate_sidecar = resolved_fields[sidecar_field]
        vault_needs_create = "vault_path" not in left_alone and not candidate_vault.exists()
        sidecar_needs_create = (
            sidecar_field not in left_alone
            and not (candidate_sidecar / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME).is_file()
        )
        vault_outside = vault_needs_create and not any(
            is_surely_within(candidate_vault, root) for root in allowed_roots
        )
        sidecar_outside = sidecar_needs_create and not any(
            is_surely_within(candidate_sidecar / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME, root)
            for root in allowed_roots
        )
        if vault_outside or sidecar_outside:
            raise SystemPolicyError(
                t("companion.errors.outside_allowed_write_roots", locale=locale)
            )
    _require_folder_answers(
        folders,
        extras,
        create_missing=create_missing,
        keep_missing=_requested_paths(payload, "keep_missing"),
        locale=locale,
    )
    _require_settings_answer(
        values,
        current.profile,
        resolved_fields,
        accepted=_requested_paths(payload, "accept_settings"),
        locale=locale,
    )
    snap = write_companion_profile_cas(
        values,
        path=profile_path,
        expected_hash=exp_str,
    )
    _prepare_saved_folders(
        snap.profile,
        create_missing=create_missing,
        allowed_roots=allowed_roots,
        previous=current,
        written=snap,
        profile_path=profile_path,
        locale=locale,
    )
    try:
        return await get_companion_state(profile_path)
    except Exception as exc:
        _LOGGER.exception("Companion saved the vaults but could not read the state")
        raise CompanionRefusalError(
            t("companion.errors.saved_reload_failed", locale=locale),
            code="saved_reload_failed",
            extra={"profile_hash": snap.content_hash},
        ) from exc


def _profile_values(snapshot: CompanionProfileSnapshot, locale: str) -> dict[str, Any]:
    """Return the stored profile as a mapping, refusing to rebuild an invalid one."""
    if snapshot.present and not snapshot.valid:
        raise ConfigValidationError(
            t(
                "companion.errors.profile_invalid",
                locale=locale,
                errors="; ".join(snapshot.errors),
            )
        )
    return asdict(snapshot.profile)


async def save_companion_preferences(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Save UI preferences alone: no topology change and no vault initialization.

    A language switch or a preference change goes through here, so it can never
    persist a typed but unsaved vault path or create a vault at it.
    """
    locale = companion_locale(profile_path)
    preferences = payload.get("preferences")
    language_only = (
        isinstance(preferences, Mapping)
        and bool(preferences)
        and set(preferences) <= _READ_ONLY_SAFE_PREFERENCES
    )
    if not language_only:
        _require_writable_companion(enforce_system_policy(get_settings()), locale)
    if not isinstance(preferences, Mapping):
        raise ValueError(t("companion.errors.preferences_mapping_missing", locale=locale))
    unknown = sorted(set(preferences) - _PREFERENCE_FIELDS)
    if unknown:
        raise ValueError(
            t("companion.errors.unknown_preference", locale=locale, keys=", ".join(unknown))
        )
    _, active_policy = load_system_policy()
    if (
        active_policy is not None
        and active_policy.require_strict_durability
        and "durability" in preferences
        and preferences["durability"] != "strict"
    ):
        raise ConfigValidationError(t("companion.errors.strict_durability_required", locale=locale))
    snapshot = read_companion_profile(profile_path)
    expected_hash = payload.get("expected_hash")
    exp_str = (
        str(expected_hash)
        if isinstance(expected_hash, str) and expected_hash
        else snapshot.content_hash
    )
    values = _profile_values(snapshot, locale)
    values.update(preferences)
    written = write_companion_profile_cas(values, path=profile_path, expected_hash=exp_str)
    return {
        "profile_snapshot": written.to_dict(),
        "i18n": companion_i18n_bundle(written.profile.ui_language),
    }


def _write_vault_config(
    vault_root: Path,
    values: Mapping[str, Any],
    *,
    settings: Settings,
    expected_hash: str | None,
    reset: bool,
) -> VaultConfigSnapshot:
    # The core writer refuses to replace an invalid file unless allow_reset says so.
    extra: dict[str, Any] = {"allow_reset": True} if reset else {}
    return write_vault_config_cas(
        vault_root,
        values,
        settings=settings,
        expected_hash=expected_hash,
        **extra,
    )


def _folders_found_nowhere(vault_root: Path, names: Sequence[str]) -> list[str]:
    """Return the names no folder of the vault bears, compared as admission compares them.

    Nothing is said when a part of the vault cannot be read: the folder may be there.
    """
    missing = {
        name: NoteAdmissionPolicy(excluded_folders=frozenset({name}), excluded_files=frozenset())
        for name in names
    }

    def _unread(exc: OSError) -> None:
        raise exc

    try:
        for _current, folders, _files in os.walk(vault_root, onerror=_unread):
            for folder in folders:
                for name in [n for n, policy in missing.items() if policy.excludes_folder(folder)]:
                    del missing[name]
            if not missing:
                break
    except OSError:
        return []
    return list(missing)


async def save_vault_config(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Save the fields the user edited in `.datacron/VAULT.yaml` under CAS protection.

    Only the edited fields are sent to the writer, which keeps every other key of the
    file as it is on disk. The snapshot values are never merged in: for an invalid file
    they are the defaults, and writing them would replace the vault identity, folders
    and organization with defaults. An invalid file is refused unless the user asks for
    an explicit reset. ``expected_hash`` is the hash the edit was based on, so an
    external edit made since the Settings view was loaded is a CAS conflict.
    """
    profile_snap = read_companion_profile(profile_path)
    locale = companion_locale(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_valid_profile(profile_snap, locale)
    _require_writable_companion(settings, locale)
    _require_folders_present(settings, vault_root, locale)
    resolved_root = _require_vault(vault_root, locale)
    expected_hash = payload.get("expected_hash")
    exp_str = str(expected_hash) if isinstance(expected_hash, str) and expected_hash else None
    values = payload.get("values")
    if not isinstance(values, Mapping):
        raise ValueError(t("companion.errors.values_mapping_missing", locale=locale))
    reset = payload.get("reset") is True
    current = read_vault_config_snapshot(resolved_root, settings=settings, locale=locale)
    if current.present and not current.valid and not reset:
        raise ConfigValidationError(
            t(
                "companion.errors.vault_config_invalid",
                locale=locale,
                errors="; ".join(current.errors),
            )
        )
    if not values and not reset:
        return {"vault_config_snapshot": current.to_dict(), "unchanged": True}
    # A reset is an explicit request to start again from the defaults the Settings
    # view displays for an invalid file, with the user's edits on top.
    to_write: dict[str, Any] = {**current.values, **values} if reset else dict(values)
    try:
        vault_snap = _write_vault_config(
            resolved_root,
            to_write,
            settings=settings,
            expected_hash=exp_str,
            reset=reset,
        )
    except ConfigPendingBatchError as exc:
        raise ConfigPendingBatchError(t("config_contract.pending_batch", locale=locale)) from exc
    except ConfigValidationError as exc:
        # Name the box to correct when the writer's message names one of the edited keys.
        field = next(
            (key for key in _VAULT_CONFIG_FIELDS if key in to_write and key in str(exc)), None
        )
        if field is None:
            raise
        raise CompanionRefusalError(str(exc), code="invalid_value", field=field) from exc
    saved: dict[str, Any] = {"vault_config_snapshot": vault_snap.to_dict()}
    if current.present and vault_snap.content_hash == current.content_hash:
        # The file already said this: the page must not announce a save.
        saved["unchanged"] = True
    if vault_snap.previous_copy is not None:
        saved["previous_copy_name"] = Path(vault_snap.previous_copy).name
    listed = current.values.get("excluded_folders") or []
    added = [
        name
        for name in vault_snap.values.get("excluded_folders") or []
        if "excluded_folders" in to_write and name not in listed
    ]
    if added:
        # A note, never a refusal: the folder may be created later.
        nowhere = await asyncio.to_thread(_folders_found_nowhere, resolved_root, added)
        if nowhere:
            saved["folders_not_found"] = nowhere
    return saved


def shown_vault(memory_base: Path) -> str:
    """Name the vault of the backup card, for the page to send back with a change."""
    return key_digest(profile_key(memory_base))


def _card_vault(memory_base: Path, found_key: str) -> str:
    """``shown_vault``, or the name of the backup found when the disk cannot answer."""
    try:
        return shown_vault(memory_base)
    except OSError:
        return key_digest(found_key)


def _backup_view(
    vault_root: Path | None, settings: Settings, lang: str, *, folder_gone: bool = False
) -> dict[str, Any]:
    """Describe the regular backup of the vault for the Home page card."""
    if vault_root is None:
        # Saying "none" here would be false when a backup exists for the vault to come.
        return {"state": _BACKUP_NO_VAULT, "problems": 0}
    health = read_backup_health(settings.memory_root or vault_root, vault_root)
    view: dict[str, Any] = {
        "state": health.state,
        "problems": health.problems,
        "can_choose": not folder_gone and health.state not in _BACKUP_NO_CHOICE,
    }
    status = health.status
    if health.state == "moved" and status is not None:
        view["old"] = printable(status.vault)
    elif status is not None:
        view["late"] = status.late
        view["last_complete"] = status.last_complete
        view["last_success"] = status.last_success
        view["last_error_at"] = status.last_error_at
        view["reason"] = _panel_reason(status, lang)
        view["emptied"] = describe_emptied(status, locale=lang)
        view["way_out"] = None if status.last_error is None else way_out(status)
        found = _found_backup(settings.memory_root or vault_root)
        if found is not None:
            key, profile = found
            # One look per folder for a page load; a network folder is left to the card.
            deadline = backups.card_deadline()
            ahead = None
            if not is_network_path(profile.destination):
                ahead = backups.begin_destination_look(profile)
            # The other folders of the card are looked at while the destination is.
            last_copy = backups.card_copy(
                profile, status.last_complete, ahead=ahead, deadline=deadline
            )
            look = None if ahead is None else ahead(deadline)
            view.update(_destination_view(key, profile, status, look))
            view.update(_reminder_view(profile, health.state, status.late, view["away"]))
            view.update(_copy_view(profile, status, view["away"]))
            view["reminder"]["vault"] = _card_vault(settings.memory_root or vault_root, key)
            view["last_copy"] = last_copy
            view["new_destination"] = _nothing_in_destination(profile)
            # Records alone never show that the folder holds a file.
            view["holds_here"] = look is not None and look.holds_archives
            view["has_archives"] = bool(profile.archives)
            view["documents_excluded"] = _documents_excluded(profile, settings)
            # The settings now take every note, and no run has said what it took since.
            view["documents_pending"] = bool(
                profile.include_documents
                and profile.documents_left_out is None
                and profile.archives
            )
            # Told by the last run itself: the card may then state it as what happened.
            view["left_out_by_last_run"] = view["documents_excluded"] and bool(
                last_run_left_documents_out(profile)
            )
            # A command naming a folder that is gone would configure the wrong thing.
            if view["documents_excluded"] and not folder_gone:
                view["docs_command"] = _include_documents_command(profile, lang)
                if configure_command(profile.vault_root, profile.memory_root) is None:
                    view["docs_command_is_notice"] = True
            if health.state == "incomplete":
                view["missing"] = _missing_names(profile, settings)
    view.update(_earlier_archives(health.state, vault_root, settings.memory_root or vault_root))
    if status is None or health.state == "moved":
        if folder_gone:
            view["command_hidden"] = True
        else:
            command = configure_command(vault_root, settings.memory_root)
            view["command"] = command or t("backup.notice.invisible_name", locale=lang)
            if command is None:
                view["command_is_notice"] = True
    return view


def _reminder_view(
    profile: BackupProfile, state: str, late: bool, away: dict[str, Any] | None
) -> dict[str, Any]:
    """Return the lines of the reminder list, the selected one, and whether it is due.

    A line without a value follows the interval of the settings; 0 days is never. With
    the default interval, such a line does not remind of anything: it is shown only
    while nothing is stored, without days, and the daily delay has a line of its own.
    An incomplete backup is never due: it has its own sentences.
    """
    passed = late and reminder_chosen(profile)
    # Nothing is normal about a disk that is away once the chosen delay has passed.
    if passed and away is not None:
        away["normal"] = False
    interval_hours = late_after_hours(replace(profile, reminder_days=None)) or 0
    followed = interval_hours // 24 if interval_hours % 24 == 0 else None
    stored = profile.reminder_days
    daily = profile.interval_hours == DEFAULT_INTERVAL_HOURS
    days = [*([DAILY_LATE_DAYS] if daily else []), *REMINDER_DAYS, 0]
    if stored is not None and stored not in days:
        days.insert(0, stored)
    options: list[dict[str, int | None]] = [{"value": value, "days": value} for value in days]
    selected = stored
    if daily:
        if stored is None:
            options.insert(0, {"value": None, "days": None})
    elif followed in REMINDER_DAYS:
        selected = followed if stored is None else stored
    else:
        options.insert(0, {"value": None, "days": -(-interval_hours // 24)})
    return {
        "reminder": {"options": options, "selected": selected},
        "due": passed and (state == "late" or (state == "failed" and away is not None)),
    }


def _copy_view(
    profile: BackupProfile, status: BackupStatus, away: dict[str, Any] | None
) -> dict[str, Any]:
    """Say whether copies count for the reminder, and which one makes this backup not late."""
    # A copy counts only against a delay the person chose.
    view: dict[str, Any] = {"copies_count": bool(profile.reminder_days)}
    if status.covered_by is not None:
        view["covered"] = asdict(status.covered_by)
        # Nothing is normal between two backups once the chosen delay has passed.
        if away is not None:
            away["normal"] = False
    return view


def _earlier_archives(state: str, documents: Path, memory_base: Path) -> dict[str, Any]:
    """Return the archives this computer lists for the vault under an earlier setup.

    Read from the settings of this computer only: no folder is looked at.
    """
    if state not in ("none", "moved"):
        return {}
    try:
        others = profiles_of_documents(read_profiles()[0], documents, memory_base)
    except (BackupError, OSError, ValueError):
        return {}
    records = [record for _key, profile in others for record in profile.archives]
    if not records:
        return {}
    newest = max(records, key=lambda record: record.created)
    return {"earlier": {"count": len(records), "folder": printable(newest.directory)}}


def _include_documents_command(profile: BackupProfile, lang: str) -> str:
    """Return the whole command that adds the person's own notes to this backup."""
    command = configure_command(profile.vault_root, profile.memory_root)
    if command is None:
        return t("backup.notice.invisible_name", locale=lang)
    return f"{command} --include-docs"


def _nothing_in_destination(profile: BackupProfile) -> bool:
    """Whether no archive is recorded in the folder the backup now goes to."""
    current = os.path.normcase(profile.destination)
    return not any(
        record.kind == KIND_DESTINATION
        and os.path.normcase(record.directory) == current
        # Not one of another disk that had this path.
        and record.destination_id in ("", profile.destination_id)
        for record in profile.archives
    )


def _bounded(probe: Callable[[], _Probed], fallback: _Probed) -> _Probed:
    """Run a look at an archive folder, giving up on a share that does not answer."""
    found: list[_Probed] = []
    thread = threading.Thread(target=lambda: found.append(probe()), daemon=True)
    thread.start()
    thread.join(_ARCHIVE_PROBE_SECONDS)
    return found[0] if found else fallback


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):
        return False


def _archived_problems(records: list[ArchiveRecord]) -> set[str]:
    """Return what the first readable copy of an incomplete archive could not hold."""
    for record in records:
        try:
            with zipfile.ZipFile(record.path) as archive:
                refuse_unknown_methods(archive.infolist())
                header = archive.getinfo(MANIFEST_NAME)
                if header.file_size > _MANIFEST_PROBE_BYTES:
                    continue
                manifest = read_bounded(archive, header, _MANIFEST_PROBE_BYTES)
                payload = json.loads(manifest.decode("utf-8"))
            return {printable(f"{row['role']}/{row['path']}") for row in payload["problems"]}
        except (
            # A refused compression method is a BackupError, which is a ValueError.
            OSError,
            ValueError,
            KeyError,
            TypeError,
            RuntimeError,
            NotImplementedError,
            zipfile.BadZipFile,
            zlib.error,
        ):
            continue
    return set()


def _missing_names(profile: BackupProfile, settings: Settings) -> dict[str, Any] | None:
    """Name the files the newest archive lacks, when a copy of it can still be read."""
    if not profile.archives:
        return None
    newest = max(profile.archives, key=lambda record: record.sequence)
    copies = [record for record in profile.archives if record.set_id == newest.set_id]
    names = _bounded(lambda: _archived_problems(copies), set[str]())
    return _left_out_notes(names, settings) if names else None


def _found_backup(memory_base: Path) -> tuple[str, BackupProfile] | None:
    """Return the backup of a vault and its key, or nothing when it cannot be read."""
    try:
        return find_profile(memory_base)
    except (BackupError, OSError, ValueError, TypeError, OverflowError):
        return None


def _sends_light(key: str, profile: BackupProfile) -> bool:
    """Whether a run keeps a complete copy here and sends a lighter one, as the runner does."""
    synced = profile.synced or is_synced(Path(profile.destination))
    if not synced or profile.with_history:
        return False
    roots = [Path(profile.vault_root), Path(profile.memory_root or profile.vault_root)]
    try:
        return not local_copy_refused(key, roots)
    except (BackupError, OSError):
        return False


def _unaccepted(profile: BackupProfile) -> bool:
    """Whether the folder is synced, as stored or as the panel knows it, and not accepted.

    The runner refuses one stored as synced. It would send to one that only the panel
    knows, since the command takes some of those for ordinary folders. No disk is read.
    """
    synced = profile.synced or counts_as_synced(
        Path(profile.destination), declared_local=profile.declared_local
    )
    return synced and not profile.cleartext_acknowledged


def _destination_view(
    key: str,
    profile: BackupProfile,
    status: BackupStatus,
    look: backups.DestinationLook | None,
) -> dict[str, Any]:
    """Say where the backups go, and whether that folder is there.

    A network folder has no ``look``; one without an answer in time is ``unknown``
    too, which proves nothing.
    """
    folder = Path(profile.destination)
    light = _sends_light(key, profile)
    place: FolderLook = "unknown"
    if look is not None and look.prepared is not None:
        place = "ready" if look.prepared else "absent"
    back = None
    # Once the folder is there again, what a run did not find is a thing of the past.
    if place == "ready" and status.last_error is not None and is_absent_folder_error(status):
        back = {"tried_at": status.last_error_at}
    away = None
    # A folder that is not there is no failure, unless a run met something else.
    if place == "absent" and (status.last_error is None or is_absent_folder_error(status)):
        away = {
            "normal": status.last_complete is not None and status.last_error is None,
            "tried_at": None if status.last_error is None else status.last_error_at,
        }
    complete = [record for record in profile.archives if record.complete]
    newest = max(complete, key=lambda record: record.sequence, default=None)
    return {
        "destination": {
            "path": printable(profile.destination),
            "synced": profile.synced
            or counts_as_synced(folder, declared_local=profile.declared_local),
            "light": light,
            "local_folder": printable(str(local_backups_dir(key))) if light else None,
        },
        "place": place,
        "away": away,
        "back": back,
        "unaccepted": _unaccepted(profile),
        "last_known": None
        if newest is None
        else {
            "date": newest.created,
            "folder": printable(newest.directory),
            "only_local": newest.kind != KIND_DESTINATION,
            # Written under another mark than the folder asked for: not to be placed in it.
            "other_disk": newest.kind == KIND_DESTINATION
            and newest.directory == profile.destination
            and newest.destination_id not in ("", profile.destination_id),
        },
    }


def _panel_backup_sentence(key: str, params: Mapping[str, object], lang: str) -> str | None:
    """Return the panel's own words for a backup refusal, when the command's do not fit."""
    name = _PANEL_BACKUP_REASONS.get(key)
    if name is None:
        return None
    shown = {param: printable(str(value)) for param, value in params.items()}
    template = t(f"companion.errors.{name}", locale=lang)
    return template.format_map(defaultdict(lambda: "?", shown))


def _panel_reason(status: BackupStatus, lang: str) -> str | None:
    """Return the last error without the command advice: the card has a button for that."""
    if status.last_error is not None:
        worded = _panel_backup_sentence(status.last_error, status.last_error_params, lang)
        if worded is not None:
            return worded
    sentence = describe_last_error(status, locale=lang)
    if sentence is None:
        return None
    return sentence.removesuffix(" " + t("backup.advice.run_again", locale=lang))


def _documents_excluded(profile: BackupProfile, settings: Settings) -> bool:
    """Whether the archives leave out the person's own notes; no folder is walked.

    What the last run recorded wins: a later change of the write folders, or a runbook
    vault named only by a client config, is known to it and not to the settings. Without
    a record the settings are the only guess: the runbook vault of the settings wins over
    the stored one, as in a run, and one declared only by a client config is not read.
    """
    if profile.include_documents:
        return False
    recorded = last_run_left_documents_out(profile)
    if recorded is not None:
        return recorded
    return _settings_leave_documents_out(profile, settings)


def _settings_leave_documents_out(profile: BackupProfile, settings: Settings) -> bool:
    """Whether the folders that the settings name today are less than the whole vault."""
    vault = os.path.normcase(os.path.abspath(profile.vault_root))
    named = [*profile.write_folders, settings.runbook_vault or profile.runbook_vault]
    return all(os.path.normcase(os.path.abspath(path)) != vault for path in named if path)


def _backup_settings(profile: BackupProfile) -> Settings:
    """Bind the settings to the vault of a backup, as ``datacron backup run`` does."""
    memory_root = None if profile.memory_root is None else Path(profile.memory_root)
    return _settings_bound_to(Path(profile.vault_root), memory_root)


def _settings_bound_to(vault_root: Path, memory_root: Path | None) -> Settings:
    """Bind the settings to a vault and its memory vault, under the enterprise policy."""
    return enforce_system_policy(
        get_settings().model_copy(
            update={
                "vault_root": vault_root,
                "memory_root": memory_root,
                "read_paths": [root for root in (vault_root, memory_root) if root is not None],
            }
        )
    )


async def run_companion_backup(
    _payload: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Run the configured backup of the vault now, with the runner of the command line.

    It only adds an archive. A destination that is clearly not there refuses the run
    before it starts, and no failure is recorded; a light destination does not, since
    the run still makes the complete copy of this computer.
    """
    profile_snap = read_companion_profile(profile_path)
    locale = companion_locale(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_valid_profile(profile_snap, locale)
    _require_writable_companion(settings, locale)
    resolved_root = _require_vault(vault_root, locale)

    def _message(key: str, params: Mapping[str, object]) -> str:
        return _panel_backup_sentence(key, params, locale) or t(key, locale=locale, **params)

    try:
        found = find_profile(settings.memory_root or resolved_root)
        if found is None:
            raise BackupError("backup.error.not_configured")
        key, profile = found
        folder = Path(profile.destination)
        if _unaccepted(profile):
            raise CompanionRefusalError(
                _message("backup.error.acknowledge_required", {"path": profile.destination}),
                code="acknowledge_required",
                path=profile.destination,
                http_status=HTTPStatus.CONFLICT,
            )
        if not _sends_light(key, profile) and await asyncio.to_thread(
            unreachable_folder, folder, seconds=ASKED_LOOK_SECONDS
        ):
            raise CompanionRefusalError(
                _message("backup.error.destination_unavailable", {"path": profile.destination}),
                code="destination_absent",
                path=profile.destination,
                http_status=HTTPStatus.CONFLICT,
            )
        # Removing old archives cannot delete the one a check holds open.
        with backups.backing_up(key, profile.archives) as free:
            if not free:
                raise CompanionRefusalError(
                    t("companion.errors.backup_checking", locale=locale),
                    code="busy",
                    http_status=HTTPStatus.CONFLICT,
                )
            outcome = await asyncio.to_thread(run_backup, key, _backup_settings(profile))
    except BackupError as exc:
        parts = [_message(exc.key, exc.params)]
        parts += [_message(notice.key, notice.params) for notice in exc.notices]
        if exc.key == "backup.error.acknowledge_required":
            # Only the run could tell: answered like the refusal made before a run.
            raise CompanionRefusalError(
                " ".join(parts),
                code="acknowledge_required",
                path=str(exc.params["path"]),
                http_status=HTTPStatus.CONFLICT,
            ) from exc
        raise ValueError(" ".join(parts)) from exc
    except OSError as exc:
        detail = strip_prefix_from_error(exc)
        raise ValueError(_message("backup.error.io", {"detail": detail})) from exc
    notices = [_message(notice.key, notice.params) for notice in outcome.notices]
    if outcome.documents_left_out:
        form = "one" if outcome.documents_left_out == 1 else "other"
        notices.append(
            _message(
                f"companion.home.backup_documents_left_out_{form}",
                {
                    "count": outcome.documents_left_out,
                    "command": _include_documents_command(profile, locale),
                },
            )
        )
    # Said so that the person can unplug: only for a disk that holds none of the vaults.
    eject = (
        outcome.status == STATUS_DONE
        and any(record.kind == KIND_DESTINATION for record in outcome.archives)
        and not (profile.synced or counts_as_synced(folder, declared_local=profile.declared_local))
        and await asyncio.to_thread(
            on_other_disk,
            folder,
            [Path(profile.vault_root), Path(profile.memory_root or profile.vault_root)],
        )
    )
    return {
        "eject": eject,
        "status": outcome.status,
        "problems": len(outcome.problems),
        "documents_left_out": outcome.documents_left_out,
        "notices": notices,
    }


def _left_out_notes(paths: set[str], settings: Settings) -> dict[str, Any]:
    """Count the notes an index pass could not take, and name the first of them."""
    shown = sorted(paths)[:_LEFT_OUT_NOTES_SHOWN]
    if SecretRedactor.retrieval_enabled(settings):
        shown = SecretRedactor.from_settings(settings).redact_value(shown)
    return {"count": len(paths), "paths": shown}


async def run_companion_sync(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Run incremental index reconciliation or atomic full index rebuild."""
    profile_snap = read_companion_profile(profile_path)
    locale = companion_locale(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_valid_profile(profile_snap, locale)
    _require_writable_companion(settings, locale)
    _require_folders_present(settings, vault_root, locale)
    resolved_root = _require_vault(vault_root, locale)
    stored_config = read_vault_config_snapshot(resolved_root, settings=settings)
    if stored_config.present and not stored_config.valid:
        raise CompanionRefusalError(
            t("companion.errors.vault_config_unusable", locale=locale),
            code="vault_config_invalid",
        )
    sidecar_target = settings.memory_root if settings.memory_root is not None else resolved_root
    initialize_vault(sidecar_target)
    cfg_path = sidecar_vault_config(resolved_root, settings=settings)
    vault_cfg = load_vault_config(cfg_path) or VaultConfig()
    full_rebuild = bool(payload.get("rebuild", False))
    unreadable: set[str] = set()
    undecodable: set[str] = set()
    if full_rebuild:
        try:
            rebuild_stats = await rebuild_index_atomic(
                resolved_root,
                settings,
                vault_cfg,
                unreadable_paths=unreadable,
                undecodable_paths=undecodable,
            )
        except IndexRebuildError:
            # The general refusal advises an update first, which a damaged index cannot
            # take. With a journal left beside it, that update is still the way: it
            # rolls the journal back, which a rebuild will not go past.
            if not has_sqlite_sidecars(sidecar_index_db(resolved_root, settings=settings)):
                await _refuse_damaged_index(resolved_root, settings, locale=locale)
            raise
        # The rebuild checked the new index thoroughly before it published it.
        _forget_damage(str(sidecar_index_db(resolved_root, settings=settings)))
        return {
            "mode": "rebuild",
            "stats": dict(rebuild_stats),
            "unreadable": _left_out_notes(unreadable, settings),
            "undecodable": _left_out_notes(undecodable, settings),
        }
    db_path = sidecar_index_db(resolved_root, settings=settings)
    # A journal left beside the index refuses a rebuild: the update that takes it away
    # must not be refused from memory, or neither button would be left.
    await _refuse_damaged_index(
        resolved_root, settings, locale=locale, use_memory=not has_sqlite_sidecars(db_path)
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(remove_rebuild_leftovers, db_path, settings)
    reader = build_configured_reader(
        resolved_root,
        read_only=False,
        settings=settings,
    )
    chunker = MarkdownChunker(max_tokens=settings.chunk_max_tokens)
    store = SQLiteFTS5Store(
        term_map=vault_cfg.query_expansion,
        archive_tags=vault_cfg.archive_tags,
    )
    await store.open(db_path)
    try:
        rec_stats = await reconcile(
            store,
            reader,
            chunker,
            mtime_gate=False,
            unreadable_paths=unreadable,
            undecodable_paths=undecodable,
        )
        words_forgotten = await store.purge_deleted_words()
        return {
            "mode": "incremental",
            "stats": dict(rec_stats),
            "words_left": not words_forgotten,
            "unreadable": _left_out_notes(unreadable, settings),
            "undecodable": _left_out_notes(undecodable, settings),
        }
    finally:
        await store.close()


def _write_migrated_profile(
    vault_path: Path,
    memory_vault_path: Path,
    *,
    profile_path: Path | None,
    locale: str,
) -> tuple[bool, list[str]]:
    """Point the profile at the migrated layout without ever failing the migration.

    The migration has already happened when this runs. A concurrent profile write is
    merged by re-reading the latest profile and applying the two paths again; when it
    still cannot be written, a warning tells the user what to set by hand.
    """
    for _attempt in range(_PROFILE_WRITE_ATTEMPTS):
        snapshot = read_companion_profile(profile_path)
        if snapshot.present and not snapshot.valid:
            break
        values = asdict(snapshot.profile)
        values["vault_path"] = str(vault_path)
        values["memory_vault_path"] = str(memory_vault_path)
        try:
            write_companion_profile_cas(
                values,
                path=profile_path,
                expected_hash=snapshot.content_hash,
            )
        except ConfigCasConflictError:
            continue
        except (ConfigValidationError, OSError):
            break
        return True, []
    return False, [
        t(
            "companion.migration.profile_not_updated",
            locale=locale,
            vault=vault_path,
            memory_vault=memory_vault_path,
        )
    ]


@dataclass(frozen=True, slots=True)
class _MigrationOptions:
    keep_source: bool
    cleanup_only: bool
    client: str
    install_scope: str


def _migration_options(payload: Mapping[str, Any], locale: str) -> _MigrationOptions:
    cleanup_only = payload.get("cleanup_only") is True
    keep_source = False if cleanup_only else payload.get("keep_source", True) is not False
    client = str(payload.get("client", CLIENT_ALL)).strip()
    if client not in CLIENT_CHOICES:
        raise ValueError(t("companion.errors.unknown_client", locale=locale, client=client))
    install_scope = str(payload.get("install_scope", INSTALL_SCOPE_USER)).strip()
    if install_scope not in INSTALL_SCOPE_CHOICES:
        raise ValueError(t("companion.errors.unknown_scope", locale=locale, scope=install_scope))
    if not keep_source:
        if payload.get("confirm_cleanup") is not True:
            raise MigrationError(t("companion.errors.cleanup_needs_confirmation", locale=locale))
        if client == CLIENT_NONE and not cleanup_only:
            raise MigrationError(t("companion.errors.cleanup_needs_clients", locale=locale))
    return _MigrationOptions(keep_source, cleanup_only, client, install_scope)


def _client_ids_to_reconfigure(vault_root: Path, client: str, scope: str) -> list[str]:
    if client != CLIENT_ALL:
        return [client]
    targets = discover_targets(scopes=(scope,), project_dir=vault_root)
    return sorted({target.client_id for target in targets})


# What each assistant without a rules file of its own is told to hold, pasted by hand.
_MANUAL_PROTOCOL_LINES: Final[dict[str, str]] = {
    CLAUDE_DESKTOP: SESSION_START_INSTRUCTION,
    CURSOR: PROTOCOL_BLOCK,
}


def _manual_steps() -> list[dict[str, str]]:
    """Return the line to paste for each detected assistant that needs it done by hand."""
    return [
        {
            "client_id": client_id,
            "display_name": client_display_name(client_id),
            "line": _MANUAL_PROTOCOL_LINES[client_id],
        }
        for client_id in detect_clients(include=tuple(_MANUAL_PROTOCOL_LINES))
    ]


def _word_manual_protocols(report: dict[str, Any], locale: str) -> None:
    """Say on screen that a step by hand is not a passed check, and only when it applies."""
    for check in report.get("checks", []):
        details = check.get("details") or {}
        if check.get("name") != "client_protocols" or check.get("status") != "ok":
            continue
        manual = details.get("manual") or []
        if not manual:
            continue
        detected = detect_clients()
        mine = [client_id for client_id in manual if client_id in detected]
        details["manual"] = mine
        if mine:
            check["manual_step"] = True
            step = t(
                "companion.doctor.manual_step_summary",
                locale=locale,
                names=", ".join(client_display_name(client_id) for client_id in mine),
            )
            check["summary"] = f"{check['summary']} {step}" if details.get("current") else step
        elif not details.get("current"):
            check["summary"] = t("doctor_check.protocols_none_summary", locale=locale)


# Advice of a check that names a command, and what the panel offers for it instead.
_PANEL_DOCTOR_FIXES: Final[Mapping[str, str]] = {
    "write_empty_fix": "companion.doctor.fix_write_empty",
    "health_failed_fix": "companion.doctor.fix_health_failed",
    "health_issues_fix": "companion.doctor.fix_health_issues",
    "client_config_unreadable_fix": "companion.doctor.fix_client_config",
}
# Advice that points to a button the panel refuses or hides in read-only mode: the command
# line stays the only way there.
_PANEL_DOCTOR_BUTTON_FIXES: Final[Mapping[str, str]] = {
    "config_invalid_fix": "companion.doctor.fix_config_invalid",
    "index_absent_fix": "companion.doctor.fix_index_absent",
    "index_invalid_fix": "companion.doctor.fix_index_invalid",
    "memory_root_clients_disagree_fix": "companion.doctor.fix_memory_disagree",
    "memory_root_client_missing_fix": "companion.doctor.fix_memory_missing",
    "backup_waiting_fix": "companion.doctor.fix_backup_waiting",
    "backup_late_fix": "companion.doctor.fix_backup_late",
    "backup_late_chosen_fix": "companion.doctor.fix_backup_late_chosen",
    "backup_failed_fix": "companion.doctor.fix_backup_failed",
    "backup_incomplete_fix": "companion.doctor.fix_backup_incomplete",
}
# Sentences of passed checks written for a shell or for a developer.
_PANEL_DOCTOR_SUMMARIES: Final[Mapping[str, str]] = {
    "config_absent_summary": "companion.doctor.summary_config_absent",
    "config_ok_summary": "companion.doctor.summary_config_ok",
    "write_empty_summary": "companion.doctor.summary_write_empty",
}


def _word_checks_for_panel(report: dict[str, Any], locale: str, *, read_only: bool) -> None:
    """Reword for the panel the checks that speak of a shell or give a command.

    Only the words change: the name, the state and the details of a check are those of
    the command line.
    """
    offered = dict(_PANEL_DOCTOR_FIXES)
    if read_only:
        # The command of this one is refused too while read-only mode is on.
        offered["index_invalid_fix"] = "companion.doctor.fix_index_invalid_read_only"
    else:
        offered.update(_PANEL_DOCTOR_BUTTON_FIXES)
    fixes = {t(f"doctor_check.{key}", locale=locale): value for key, value in offered.items()}
    summaries = {
        t(f"doctor_check.{key}", locale=locale): value
        for key, value in _PANEL_DOCTOR_SUMMARIES.items()
    }
    no_folder = t("doctor_check.write_empty_summary", locale=locale)
    no_settings_file = t("doctor_check.config_absent_fix", locale=locale)
    for check in report.get("checks", []):
        if check.get("summary") == no_folder and _machine_grants_write():
            _word_machine_write(check, locale)
            continue
        summary = summaries.get(check.get("summary"))
        if summary is not None:
            check["summary"] = t(summary, locale=locale)
        if check.get("remediation") == no_settings_file:
            # A vault without VAULT.yaml works: nothing is left to do, whatever the state.
            check["optional"] = True
            del check["remediation"]
        remediation = fixes.get(check.get("remediation"))
        if remediation is not None:
            # Only the sentences that name a button of the panel hold these places.
            check["remediation"] = t(
                remediation,
                locale=locale,
                run=t("companion.home.backup_run", locale=locale),
                retry=t("companion.home.backup_retry", locale=locale),
            )
        if check.get("name") == "write_boundary" and check.get("status") == "ok":
            _word_write_folders(check, locale)


def _word_machine_write(check: dict[str, Any], locale: str) -> None:
    """Say that no folder is open in the settings, yet the computer may let assistants write.

    The entries and the profile were read; the permission of the whole computer reaches
    past both, so "nobody can write" would be false. The way to remove it is the one the
    MCP Clients page gives.
    """
    where = "" if _machine_write_in_account() else "_other"
    check["summary"] = t("companion.doctor.summary_write_empty_machine", locale=locale)
    check["remediation"] = t(f"companion.mcp.confirm_machine_keep{where}", locale=locale)


def _word_write_folders(check: dict[str, Any], locale: str) -> None:
    details = check.get("details") or {}
    paths = details.get("write_paths") or []
    count = len(paths)
    folders = ", ".join(paths)
    if not count:
        return
    names = ", ".join(sorted({client_display_name(c) for c in details.get("clients") or []}))
    if check.get("summary") == t("doctor_check.write_ok_summary", locale=locale, count=count):
        check["summary"] = t("companion.doctor.summary_write_ok", locale=locale, folders=folders)
    elif check.get("summary") == t(
        "doctor_check.write_client_summary", locale=locale, count=count, clients=names
    ):
        check["summary"] = t(
            "companion.doctor.summary_write_client",
            locale=locale,
            folders=folders,
            clients=names,
        )


def _scopes_of(install_scope: str) -> tuple[str, ...]:
    return {
        INSTALL_SCOPE_USER: (SCOPE_USER,),
        INSTALL_SCOPE_PROJECT: (SCOPE_PROJECT,),
    }.get(install_scope, (SCOPE_USER, SCOPE_PROJECT))


def _pairs_holding_the_vault(
    vault_root: Path, client: str, scopes: tuple[str, ...]
) -> list[tuple[str, str]]:
    """Return the (client, scope) pairs among ``scopes`` whose entry names ``vault_root``.

    Only a config file that already exists is looked at, so nothing here can lead to
    a new entry.
    """
    if not scopes:
        return []
    include = None if client == CLIENT_ALL else (client,)
    pairs: list[tuple[str, str]] = []
    for target in discover_unregistration_targets(
        scopes=scopes, project_dir=vault_root, include=include
    ):
        try:
            env = read_datacron_env(target)
        except (MCPClientError, OSError, ValueError, RuntimeError, RecursionError):
            continue  # The cleanup of the source still refuses what it cannot check.
        if env is not None and env_names_vault(env, vault_root):
            pairs.append((target.client_id, target.scope))
    return pairs


def _folder_entries_elsewhere(vault_root: Path, client: str) -> list[str]:
    """Name the assistants whose entry in the vault folder names another folder.

    A renamed or moved notes folder takes these settings files with it. They are never
    rewritten without being asked: a synced folder can hold the path of another computer,
    and an unplugged disk looks the same.
    """
    include = None if client == CLIENT_ALL else (client,)
    names: list[str] = []
    for target in discover_unregistration_targets(
        scopes=(SCOPE_PROJECT,), project_dir=vault_root, include=include
    ):
        env = _read_registration(target, vault_root, None)[1] or {}
        named = env.get(ENV_VAULT_ROOT)
        if not isinstance(named, str) or not named.strip() or env_names_vault(env, vault_root):
            continue
        # The way out only writes for a program that is here.
        if _is_installed(vault_root, target.client_id, target.scope):
            names.append(target.display_name)
    return names


def _folder_elsewhere_warnings(
    vault_root: Path, client: str, key: str, *, locale: str
) -> list[str]:
    """Say which entries of the vault folder are not changed, and how to update them."""
    names = _folder_entries_elsewhere(vault_root, client)
    if not names:
        return []
    return [
        t(
            f"{key}_several" if len(names) > 1 else key,
            locale=locale,
            names=", ".join(names),
            choice=t("companion.choices.scope_project", locale=locale),
            section=t("companion.mcp.advanced", locale=locale),
            page=t("companion.nav.mcp", locale=locale),
            button=t("companion.mcp.configure_button", locale=locale),
        )
    ]


def _is_installed(vault_root: Path, client_id: str, scope: str) -> bool:
    return bool(discover_targets(scopes=(scope,), project_dir=vault_root, include=(client_id,)))


def _left_alone_warnings(vault_root: Path, client: str, *, locale: str) -> list[str]:
    """Say which entries of this vault no run can write: their program is not here."""
    names = [
        f"{client_display_name(client_id)} "
        f"({t(f'companion.choices.scope_short_{scope}', locale=locale)})"
        for client_id, scope in _pairs_holding_the_vault(
            vault_root, client, (SCOPE_USER, SCOPE_PROJECT)
        )
        if not _is_installed(vault_root, client_id, scope)
    ]
    if not names:
        return []
    return [t("companion.mcp.warn_not_updated", locale=locale, names=", ".join(names))]


def _held_setting(vault_root: Path, client_id: str, scope: str) -> tuple[bool, bool]:
    current = existing_client_settings(vault_root, client_id, scope)
    return (bool(current[0]), bool(current[1])) if current is not None else (False, False)


def _reconfiguration_runs(
    vault_root: Path, client: str, install_scope: str
) -> list[tuple[str, str, bool, bool]]:
    """Return the setup runs of a migration as (client, scope, write, read_only).

    The chosen scopes come first, then the pairs of another scope that already hold an
    entry for this vault. Each run covers one scope, never both at once.
    """
    chosen = _scopes_of(install_scope)
    runs: list[tuple[str, str, bool, bool]] = []
    for scope in chosen:
        groups: dict[tuple[bool, bool], list[str]] = {}
        for client_id in _client_ids_to_reconfigure(vault_root, client, scope):
            # A named assistant without a settings file in one of two scopes is left out
            # of that scope, as one run over both did.
            if (
                client != CLIENT_ALL
                and len(chosen) > 1
                and scope == SCOPE_PROJECT
                and not discover_targets(
                    scopes=(scope,), project_dir=vault_root, include=(client_id,)
                )
            ):
                continue
            groups.setdefault(_held_setting(vault_root, client_id, scope), []).append(client_id)
        if client == CLIENT_ALL and len(groups) == 1:
            (write, read_only), _ids = next(iter(groups.items()))
            runs.append((CLIENT_ALL, scope, write, read_only))
        else:
            runs.extend(
                (client_id, scope, write, read_only)
                for (write, read_only), ids in groups.items()
                for client_id in ids
            )
    others = tuple(scope for scope in (SCOPE_USER, SCOPE_PROJECT) if scope not in chosen)
    runs.extend(
        (client_id, scope, *_held_setting(vault_root, client_id, scope))
        for client_id, scope in _pairs_holding_the_vault(vault_root, client, others)
        if _is_installed(vault_root, client_id, scope)
    )
    return runs


def _companion_durability(profile: CompanionProfile, policy: EnterprisePolicy | None) -> str | None:
    """Return the durability the panel asks setup to write, or None to keep what is held.

    Strict (forced by policy or chosen in the profile) upgrades existing entries. Best-effort
    never downgrades one: it only seeds a new entry, so a strict set by the CLI survives.
    """
    forced = policy is not None and policy.require_strict_durability
    return "strict" if forced or profile.durability == "strict" else None


async def _reconfigure_clients(
    vault_root: Path,
    memory_root: Path,
    *,
    client: str,
    install_scope: str,
    locale: str,
    profile: CompanionProfile,
) -> tuple[list[InstallOutcome], list[str], list[str]]:
    """Point the clients at the Dual-Vault layout, each keeping its own write setting.

    The write and read-only settings come from each client's current entry for this
    vault: rewriting an entry must neither grant write access to a read-only client nor
    take it from a writable one. The plan asks setup to keep them (``keep_client_write``),
    which resolves every config file, so every scope of a client, on its own; the grouping
    only decides how many runs there are. A client with no entry for the vault is
    registered without write folders, and a config that cannot be read is reported as
    failed. Clients of one scope sharing one setting are written in one run; otherwise
    each client gets its own run.

    Returns the installs, the client errors and the setup warnings (deduplicated, in
    order). When ``client`` is ``all`` and no client is found, nothing is written and
    the warning says why.
    """
    runs = _reconfiguration_runs(vault_root, client, install_scope)
    left_alone = _left_alone_warnings(vault_root, client, locale=locale)
    if client == CLIENT_ALL and not runs:
        return [], [], [no_target_warning(client, install_scope, locale=locale), *left_alone]
    installs: list[InstallOutcome] = []
    errors: list[str] = []
    warnings: list[str] = list(left_alone)
    _, active_policy = load_system_policy()
    durability = _companion_durability(profile, active_policy)
    for position, (run_client, run_scope, write, read_only) in enumerate(runs):
        plan = SetupPlan(
            vault_path=vault_root,
            memory_vault_path=memory_root,
            build_index=False,
            enable_write=write,
            write_paths=default_write_paths(vault_root, memory_root=memory_root) if write else [],
            client=run_client,
            install_scope=run_scope,
            read_only=True if read_only else None,
            locale=locale,
            claude_clients_as_detected=True,
            keep_client_write=True,
            durability=durability,
            default_durability=profile.durability,
        )
        try:
            result = await run_setup(plan)
        except (ValueError, OSError) as exc:
            if not position:
                raise
            # Entries are already written: the refusal is a failed row, not a lost result.
            installs.extend(_refused_rows(plan, exc, locale=locale))
            continue
        installs.extend(result.client_installs)
        errors.extend(result.client_errors)
        warnings.extend(result.warnings)
    return installs, errors, list(dict.fromkeys(warnings))


def _refused_rows(plan: SetupPlan, refusal: Exception, *, locale: str) -> list[InstallOutcome]:
    """Report a run that setup refused as one failed row per entry it was to write."""
    detail = _without_command_line_advice(str(refusal), locale)
    include = None if plan.client == CLIENT_ALL else (plan.client,)
    return [
        InstallOutcome(
            target.client_id,
            target.display_name,
            target.scope,
            target.config_path,
            installed=False,
            detail=detail,
        )
        for target in discover_targets(
            scopes=_scopes_of(plan.install_scope), project_dir=plan.vault_path, include=include
        )
    ]


def _name_scopes(text: str, locale: str) -> str:
    """Replace "Name (user)" and "Name (project)" with the words of the panel."""
    for client_id in ALL_CLIENT_IDS:
        name = client_display_name(client_id)
        for scope in (SCOPE_USER, SCOPE_PROJECT):
            readable = t(f"companion.choices.scope_short_{scope}", locale=locale)
            text = text.replace(f"{name} ({scope})", f"{name} ({readable})")
    return text


def _filled_values(
    message: str, key: str, fields: tuple[str, ...], locale: str
) -> dict[str, str] | None:
    """Return what ``message`` holds in ``fields`` when it is the catalog text ``key``."""
    template = t(key, locale=locale, **{field: f"\0{field}\0" for field in fields})
    parts = re.split("\0(\\w+)\0", template)
    pattern = re.escape(parts[0])
    seen: set[str] = set()
    for field, text in zip(parts[1::2], parts[2::2], strict=True):
        pattern += f"(?P={field})" if field in seen else f"(?P<{field}>.*?)"
        seen.add(field)
        pattern += re.escape(text)
    found = re.fullmatch(pattern, message, re.DOTALL)
    return None if found is None else found.groupdict()


# Setup messages whose text or advice belongs to the command line, which the panel is not.
_COMMAND_LINE_ADVICE: Final[tuple[tuple[str, tuple[str, ...], str], ...]] = (
    (
        "cli.setup.client_not_registered_memory_differs",
        ("clients",),
        "companion.mcp.warn_not_connected_memory",
    ),
    ("cli.setup.memory_vaults_differ", ("paths",), "companion.mcp.warn_memory_differs"),
    ("cli.setup.memory_layouts_differ", ("paths",), "companion.mcp.warn_memory_differs"),
    ("cli.setup.memory_vault_kept", ("path",), "companion.mcp.warn_memory_kept"),
    (
        "cli.setup.docs_memory_hidden",
        ("count", "vault", "memory_vault"),
        "companion.mcp.warn_docs_memory_hidden",
    ),
    (
        "cli.setup.memory_vault_hidden",
        ("count", "memory_vault"),
        "companion.mcp.warn_memory_vault_hidden",
    ),
    ("cli.setup.config_does_not_load", ("path", "detail"), "companion.mcp.warn_config_not_loaded"),
)


def _without_command_line_advice(message: str, locale: str) -> str:
    for source, fields, replacement in _COMMAND_LINE_ADVICE:
        values = _filled_values(message, source, fields, locale)
        if values is not None:
            page = t("companion.nav.vaults", locale=locale)
            if "paths" in values or "clients" in values:
                values = {"value": values.get("paths", values.get("clients", ""))}
            return t(replacement, locale=locale, page=page, **values)
    return message


def _panel_warnings(warnings: list[str], *, differ: str | None, locale: str) -> list[str]:
    """Reword the warnings that carry write folders of the entries.

    Those folders are values of the entries, which do not leave the server. ``differ``
    is the sentence that stands for their list; ``None`` when mixed rights were asked for.
    A folder a policy removed is said once, without its path.
    """
    worded: list[str] = []
    outside_said = False
    for message in warnings:
        if _filled_values(message, "cli.setup.settings_differ", ("details",), locale) is not None:
            if differ is not None:
                worded.append(differ)
        elif (
            _filled_values(message, "cli.setup.write_path_outside_allowed_roots", ("path",), locale)
            is not None
        ):
            if not outside_said:
                worded.append(t("companion.mcp.warn_folders_outside_policy", locale=locale))
            outside_said = True
        else:
            worded.append(message)
    return worded


def _companion_messages(messages: list[str], *, client: str, locale: str) -> list[str]:
    """Word the setup messages with the names the panel shows, not ids or scope codes."""
    known: dict[str, str] = {}
    if client == CLIENT_NONE:
        detected: tuple[str, ...] = ()
    else:
        detected = detect_clients(include=None if client == CLIENT_ALL else (client,))
    if detected:
        names = ", ".join(client_display_name(client_id) for client_id in detected)
        known[no_target_warning(client, INSTALL_SCOPE_PROJECT, locale=locale)] = t(
            "companion.mcp.warn_no_project_settings", locale=locale, names=names
        )
    if client not in (CLIENT_ALL, CLIENT_NONE):
        for scope in INSTALL_SCOPE_CHOICES:
            known.setdefault(
                no_target_warning(client, scope, locale=locale),
                t(
                    "companion.mcp.warn_not_found",
                    locale=locale,
                    names=client_display_name(client),
                ),
            )
    return [
        _name_scopes(_without_command_line_advice(known.get(message, message), locale), locale)
        for message in messages
    ]


def _migration_payload(
    result: MigrationResult,
    *,
    source_cleaned: bool,
    clients_reconfigured: bool,
    installs: list[InstallOutcome],
    client_errors: list[str],
    profile_updated: bool,
    warnings: list[str],
    policy: EnterprisePolicy | None = None,
) -> dict[str, Any]:
    return {
        "migration": {
            "vault_path": str(result.vault_path),
            "memory_vault_path": str(result.memory_vault_path),
            "copied_sidecar_files": result.copied_sidecar_files,
            "copied_memory_files": result.copied_memory_files,
            "verified_files": result.verified_files,
            "resumed_files": result.resumed_files,
            "indexed_notes": result.indexed_notes,
            "indexed_chunks": result.indexed_chunks,
            "source_cleaned": source_cleaned,
            "clients_reconfigured": clients_reconfigured,
            "client_installs": [
                {
                    "client_id": item.client_id,
                    "display_name": item.display_name,
                    "scope": item.scope,
                    "installed": item.installed,
                    "detail": item.detail,
                    "write": _entry_write(item.env, policy),
                }
                for item in installs
            ],
            "client_errors": client_errors,
            "profile_updated": profile_updated,
            "warnings": warnings,
        }
    }


async def _run_engine(
    vault_path: Path,
    memory_path: Path,
    *,
    locale: str,
    **kwargs: Any,
) -> MigrationResult:
    if locale != DEFAULT_LOCALE:
        # Bound only off the default, so the engine call stays unchanged for the default locale.
        kwargs["locale"] = locale
    try:
        return await migrate_vault_to_dual(vault_path, memory_path, **kwargs)
    except MigrationError as exc:
        worded = _name_scopes(str(exc), locale)
        if worded == str(exc):
            raise
        raise type(exc)(worded) from exc
    except OSError as exc:
        raise MigrationError(
            t("companion.errors.migration_os_error", locale=locale, detail=str(exc))
        ) from exc


def _refuse_overlapping_roots(vault_path: Path, memory_path: Path, locale: str) -> None:
    """Refuse at the preview what the engine would refuse after the confirmation."""
    if memory_path == vault_path:
        message = t("cli.migrate_memory.same_root", locale=locale, path=str(vault_path))
    elif memory_path.is_relative_to(vault_path) or vault_path.is_relative_to(memory_path):
        message = t(
            "companion.errors.topology_memory_overlap",
            locale=locale,
            memory=memory_path,
            vault=vault_path,
        )
    else:
        return
    raise CompanionRefusalError(
        message, code="topology_overlap", field="memory_vault_path", path=str(memory_path)
    )


def _require_migration_folders(
    vault_str: str,
    memory_str: str,
    *,
    profile: CompanionProfile,
    cleanup_only: bool,
    locale: str,
) -> None:
    """Check the two folders of a migration before the engine writes anything.

    The engine creates the memory folder it is asked to fill. That is wanted for a new
    one, never for the memory vault already in use, nor when only the source is removed.
    """
    _require_absolute(vault_str, "vault_path", locale)
    _require_absolute(memory_str, "memory_vault_path", locale)
    vault_path = Path(vault_str).expanduser().resolve()
    memory_path = Path(memory_str).expanduser().resolve()
    _refuse_home_folder(vault_path, "vault_path", locale)
    _refuse_home_folder(memory_path, "memory_vault_path", locale)
    vault_state = check_folder(vault_path)
    if vault_state != "ready":
        raise _folder_refusal(vault_state, vault_path, "vault_path", locale)
    _refuse_overlapping_roots(vault_path, memory_path, locale)
    state = check_folder(memory_path)
    if state == "ready":
        return
    _vault, settings = _build_runtime_settings(profile)
    in_use = settings.memory_root is not None and settings.memory_root == memory_path
    saved = _same_folder(memory_path, memory_str, profile.memory_vault_path) or in_use
    if state != "missing" or cleanup_only or saved:
        raise _folder_refusal(state, memory_path, "memory_vault_path", locale)


async def run_companion_migration(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Execute the Single-Vault to Dual-Vault migration and update the profile.

    The copy runs with the source kept. The detected MCP clients are then reconfigured
    by default, each keeping its current write setting, and only after that, and only
    when the request confirms it, is the source removed through the engine's
    cleanup-only mode. A cleanup refused at that point is a warning on the successful
    migration. ``cleanup_only`` alone finishes an earlier migration whose source was kept.
    ``preview`` writes nothing: it checks the two folders and says whether the memory
    folder would be created, for the question the page asks before the run.
    """
    profile_snap = read_companion_profile(profile_path)
    locale = companion_locale(profile_path)
    _require_valid_profile(profile_snap, locale)
    _require_writable_companion(enforce_system_policy(get_settings()), locale)
    vault_str = clean_folder_text(str(payload.get("vault_path") or profile_snap.profile.vault_path))
    mem_str = clean_folder_text(
        str(payload.get("memory_vault_path") or profile_snap.profile.memory_vault_path)
    )
    if not vault_str or not mem_str:
        raise ValueError(t("companion.errors.migration_paths_required", locale=locale))
    if payload.get("preview") is True:
        _require_migration_folders(
            vault_str,
            mem_str,
            profile=profile_snap.profile,
            cleanup_only=False,
            locale=locale,
        )
        state = check_folder(Path(mem_str).expanduser().resolve())
        return {"preview": {"memory_missing": state == "missing"}}
    options = _migration_options(payload, locale)
    vault_path, memory_path = Path(vault_str), Path(mem_str)
    _require_migration_folders(
        vault_str,
        mem_str,
        profile=profile_snap.profile,
        cleanup_only=options.cleanup_only,
        locale=locale,
    )
    if options.cleanup_only:
        cleaned = await _run_engine(vault_path, memory_path, locale=locale, cleanup_only=True)
        return _migration_payload(
            cleaned,
            source_cleaned=cleaned.source_cleaned,
            clients_reconfigured=False,
            installs=[],
            client_errors=[],
            profile_updated=False,
            warnings=[_name_scopes(item, locale) for item in cleaned.warnings],
        )
    result = await _run_engine(
        vault_path,
        memory_path,
        locale=locale,
        keep_source=True,
        client=CLIENT_NONE,
    )
    warnings = list(result.warnings)
    installs: list[InstallOutcome] = []
    client_errors: list[str] = []
    reconfigure = options.client != CLIENT_NONE
    if reconfigure:
        installs, client_errors, client_warnings = await _reconfigure_clients(
            result.vault_path,
            result.memory_vault_path,
            client=options.client,
            install_scope=options.install_scope,
            locale=locale,
            profile=profile_snap.profile,
        )
        warnings.extend(
            _companion_messages(
                _panel_warnings(client_warnings, differ=None, locale=locale),
                client=options.client,
                locale=locale,
            )
        )
        if SCOPE_PROJECT not in _scopes_of(options.install_scope):
            warnings.extend(
                _folder_elsewhere_warnings(
                    result.vault_path,
                    options.client,
                    "companion.mcp.folder_elsewhere_after_migration",
                    locale=locale,
                )
            )
    source_cleaned = False
    if not options.keep_source and client_reconfiguration_failed(installs, client_errors):
        warnings.append(t("migration.warning.cleanup_skipped_client_errors", locale=locale))
    elif not options.keep_source:
        try:
            cleanup_kwargs: dict[str, Any] = {"cleanup_only": True}
            if locale != DEFAULT_LOCALE:
                cleanup_kwargs["locale"] = locale
            cleaned = await migrate_vault_to_dual(
                result.vault_path, result.memory_vault_path, **cleanup_kwargs
            )
        except (MigrationError, OSError) as exc:
            warnings.append(str(exc))
        else:
            source_cleaned = cleaned.source_cleaned
            warnings.extend(cleaned.warnings)
    profile_updated, profile_warnings = _write_migrated_profile(
        result.vault_path,
        result.memory_vault_path,
        profile_path=profile_path,
        locale=locale,
    )
    return _migration_payload(
        result,
        source_cleaned=source_cleaned,
        clients_reconfigured=reconfigure,
        installs=installs,
        client_errors=client_errors,
        profile_updated=profile_updated,
        warnings=[_name_scopes(item, locale) for item in [*warnings, *profile_warnings]],
        policy=load_system_policy()[1],
    )


async def list_companion_notes(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """List notes in the configured vault(s) with bounded limit and offset."""
    locale = companion_locale(profile_path)
    limit = _parse_bounded_int(
        payload.get("limit"),
        field_name="limit",
        default=_NOTES_DEFAULT_LIMIT,
        minimum=1,
        maximum=_NOTES_MAX_LIMIT,
        locale=locale,
    )
    offset = _parse_bounded_int(
        payload.get("offset"),
        field_name="offset",
        default=0,
        minimum=0,
        maximum=_NOTES_MAX_OFFSET,
        locale=locale,
    )
    folder_raw = str(payload.get("folder") or "").strip()
    folder = folder_raw if folder_raw else None
    profile_snap = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_folders_present(settings, vault_root, locale)
    if vault_root is None:
        return {"notes": [], "total": 0, "returned": 0}
    list_settings = settings.model_copy(update={"read_only": True, "write_paths": []})
    app = build_app(settings=list_settings, vault_root=vault_root)
    db_path = sidecar_index_db(vault_root, settings=list_settings)
    if db_path.is_file():
        await app.store.open(db_path, read_only=True)
    try:
        return await list_notes_impl(
            app,
            folder=folder,
            tags=None,
            limit=limit,
            offset=offset,
        )
    finally:
        await app.store.close()


def _folder_to_regex_glob(folder: str | None) -> str | None:
    """Map the Search view's folder filter to the vault glob search_regex expects.

    The text search takes a folder; the regex search takes a glob, where a bare
    folder name only matches a file of that name. A value without glob syntax is a
    folder and becomes ``<folder>/**``; a value with glob syntax passes unchanged.
    """
    if folder is None:
        return None
    normalized = folder.replace("\\", "/").strip("/")
    if not normalized:
        return None
    if any(char in normalized for char in _GLOB_METACHARACTERS):
        return normalized
    return f"{normalized}/**"


async def _present_search(
    app: DatacronApp,
    payload: dict[str, Any],
    *,
    pattern: bool,
    folder: str | None,
    limit: int,
    query: str,
) -> dict[str, Any]:
    """Turn what the engine found into the rows and the facts the page shows."""
    partial = False
    if pattern:
        payload, partial = _group_pattern_matches(payload)
    payload = _cap_search_payload(
        payload,
        limit=limit,
        # This app lives for one request and never repairs, so these are the
        # notes whose hits were just left out because they changed on disk.
        dropped_notes=len(app.repair_state.stale_note_paths),
    )
    payload["limit_reached"] = payload["limit_reached"] or partial
    await _describe_search_results(app, payload)
    if not pattern:
        await _count_passages_holding(app, payload, query)
    typed = _typed_folder(folder)
    if typed and not payload["results"]:
        payload["in_folder"] = True
        # A file filter names no one folder to look for.
        if not (pattern and any(char in typed for char in _GLOB_METACHARACTERS)):
            payload.update(await _folder_answer(app, typed))
    return payload


async def run_companion_search(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Run FTS5 or Regex search across the configured vault(s)."""
    locale = companion_locale(profile_path)
    limit = _parse_bounded_int(
        payload.get("limit"),
        field_name="limit",
        default=_SEARCH_DEFAULT_LIMIT,
        minimum=1,
        maximum=_SEARCH_MAX_LIMIT,
        locale=locale,
    )
    profile_snap = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_folders_present(settings, vault_root, locale)
    resolved_root = _require_vault(vault_root, locale)
    _validate_runtime_topology(resolved_root, settings, locale=locale)
    query = str(payload.get("query") or "").strip()
    if not query:
        return {
            "query": "",
            "results": [],
            "returned": 0,
            "limit_applied": limit,
            "limit_reached": False,
            "dropped_notes": 0,
        }
    folder_raw = str(payload.get("folder") or "").strip()
    folder = folder_raw if folder_raw else None
    mode = str(payload.get("mode") or "fts").strip().lower()
    overrides: dict[str, Any] = {"read_only": True, "write_paths": []}
    if mode == "regex":
        # One result per matching line: the usual caps let one long note hide the rest.
        overrides["max_result_count"] = max(
            settings.max_result_count, (limit + 1) * _SEARCH_PATTERN_LINES_PER_NOTE
        )
        overrides["max_result_tokens"] = max(settings.max_result_tokens, _SEARCH_PATTERN_MAX_TOKENS)
    search_settings = settings.model_copy(update=overrides)
    app = build_app(
        settings=search_settings,
        vault_root=resolved_root,
        ripgrep=RipgrepWrapper(per_note_limit=_SEARCH_PATTERN_LINES_PER_NOTE),
    )
    db_path = sidecar_index_db(resolved_root, settings=search_settings)
    # An empty file is no index either.
    if not db_path.is_file() or not db_path.stat().st_size:
        raise ValueError(t("companion.errors.index_missing", locale=locale))
    cache_key = (str(resolved_root), str(db_path))
    db_mtime_ns = db_path.stat().st_mtime_ns
    cached_sweep = _SEARCH_SWEEP_CACHE.get(cache_key)
    if (
        cached_sweep is not None
        and cached_sweep[0] == db_mtime_ns
        and search_settings.repair_min_interval_seconds > 0
        and (time.monotonic() - cached_sweep[1]) < search_settings.repair_min_interval_seconds
    ):
        app.repair_state.last_sweep_completed_at = cached_sweep[1]
    seen = _index_mark(db_path)
    await app.store.open(db_path, read_only=True)
    # One result more than shown tells a full page from a cut one.
    probe_limit = limit + 1
    try:
        with collect_internal_causes() as causes:
            if mode == "regex":
                raw_result = await search_regex_impl(
                    app,
                    pattern=query,
                    glob=_folder_to_regex_glob(_typed_folder(folder)),
                    # Grouping by note needs the passages, not only the notes shown.
                    limit=probe_limit * _SEARCH_PATTERN_LINES_PER_NOTE,
                )
            else:
                raw_result = await search_text_impl(
                    app,
                    query=query,
                    limit=probe_limit,
                    include_superseded=False,
                    folder=folder,
                    tags=None,
                    frontmatter=None,
                    group_by_note=True,
                )
        if app.repair_state.last_sweep_completed_at is not None:
            if (
                cache_key not in _SEARCH_SWEEP_CACHE
                and len(_SEARCH_SWEEP_CACHE) >= _SEARCH_SWEEP_CACHE_MAX
            ):
                _SEARCH_SWEEP_CACHE.pop(next(iter(_SEARCH_SWEEP_CACHE)), None)
            _SEARCH_SWEEP_CACHE[cache_key] = (
                db_mtime_ns,
                app.repair_state.last_sweep_completed_at,
            )
        if "error" in raw_result:
            # The tool hides its cause: a damaged index has one, and a way out. What
            # the search met counts first: damage inside the full-text index passes
            # the check of the pages. The panel's own settings say if it is read-only,
            # those of the search always are.
            if _remember_search_damage(causes, db_path, seen):
                raise _index_damaged_refusal(settings, locale)
            await _refuse_damaged_index(resolved_root, settings, locale=locale)
        else:
            raw_result = await _present_search(
                app,
                raw_result,
                pattern=mode == "regex",
                folder=folder,
                limit=limit,
                query=query,
            )
        return _unwrap_companion_search_payload(raw_result)
    finally:
        await app.store.close()


async def run_companion_graph_health(
    _payload: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Run knowledge-graph link integrity and topology diagnostics."""
    profile_snap = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    locale = companion_locale(profile_path)
    _require_folders_present(settings, vault_root, locale)
    resolved_root = _require_vault(vault_root, locale)
    report = await analyze_vault_graph(resolved_root, settings=settings)
    payload_dict = report.to_dict()
    if SecretRedactor.retrieval_enabled(settings):
        redactor = SecretRedactor.from_settings(settings)
        payload_dict = redactor.redact_value(payload_dict)
    return payload_dict


async def run_companion_compaction(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Preview or apply smart monthly memory compaction."""
    locale = companion_locale(profile_path)
    days = _parse_bounded_int(
        payload.get("older_than_days"),
        field_name=t("companion.errors.compaction_days_field", locale=locale),
        default=DEFAULT_COMPACTION_DAYS,
        minimum=0,
        maximum=_COMPACTION_MAX_DAYS,
        locale=locale,
    )
    profile_snap = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_folders_present(settings, vault_root, locale)
    resolved_root = _require_vault(vault_root, locale)
    dry_run = bool(payload.get("dry_run", True))
    if not dry_run:
        _require_valid_profile(profile_snap, locale)
        _require_writable_companion(settings, locale)
        if not profile_snap.profile.enable_write:
            raise ReadOnlyModeError(t("companion.errors.compaction_writes_disabled", locale=locale))
        memory_root = effective_memory_root(resolved_root, settings=settings)
        memory_dir = (memory_root or resolved_root) / MEMORY_SUBFOLDER_NAME
        if not any(is_within(memory_dir, root) for root in settings.write_paths):
            raise PathConfinementError(
                t("companion.errors.compaction_outside_write_paths", locale=locale)
            )
    index_behind = False
    try:
        report = await compact_vault_memory(
            resolved_root,
            settings=settings,
            older_than_days=days,
            dry_run=dry_run,
            locale=locale,
        )
    except CompactionIndexError as exc:
        # The notes did change: an error answer would hide what was written.
        _LOGGER.warning("Companion archived notes but could not update the index: %s", exc)
        report, index_behind = exc.report, True
    payload_dict = report.to_dict()
    if SecretRedactor.retrieval_enabled(settings):
        redactor = SecretRedactor.from_settings(settings)
        payload_dict = redactor.redact_value(payload_dict)
    if index_behind:
        payload_dict["index_behind"] = True
    return payload_dict


async def run_companion_mcp_setup(
    payload: Mapping[str, Any],
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Configure MCP client registrations using SetupPlan and run_setup."""
    profile_snap = read_companion_profile(profile_path)
    locale = companion_locale(profile_path)
    _require_valid_profile(profile_snap, locale)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_folders_present(settings, vault_root, locale)
    resolved_root = _require_vault(vault_root, locale)
    client = str(payload.get("client", "all")).strip()
    scope = str(payload.get("install_scope", INSTALL_SCOPE_USER)).strip()
    # "keep_write" is the untouched box of the page: each entry keeps the right it has, and
    # nothing is stored in the profile, whose value also drives undo in the inbox.
    keep_write = "keep_write" in payload
    if keep_write and ("enable_write" in payload or payload["keep_write"] is not True):
        raise ValueError(t("companion.errors.write_choice_conflict", locale=locale))
    requested_write = not keep_write and bool(
        payload.get("enable_write", profile_snap.profile.enable_write)
    )
    if settings.read_only and requested_write:
        raise ReadOnlyModeError(t("companion.errors.read_only_policy", locale=locale))
    _, active_policy = load_system_policy()
    enable_write = False if settings.read_only else requested_write
    write_roots = (
        default_write_paths(resolved_root, memory_root=settings.memory_root) if enable_write else []
    )
    if active_policy is not None and active_policy.allowed_write_roots and write_roots:
        write_roots = [
            path
            for path in write_roots
            if any(is_surely_within(path, root) for root in active_policy.allowed_write_roots)
        ]
    durability = _companion_durability(profile_snap.profile, active_policy)
    tool_profile: str | None
    if active_policy is None or not active_policy.allowed_tool_profiles:
        # No policy ceiling: keep whatever tool profile the client entry already has.
        tool_profile = None
    else:
        # No requested profile: the process default is not a choice made here, and supplying
        # it would rewrite a held allowed profile and make run_setup skip its per-target clamp.
        tool_profile = resolve_policy_tool_profile(active_policy.allowed_tool_profiles)
    plan = SetupPlan(
        vault_path=resolved_root,
        memory_vault_path=settings.memory_root,
        build_index=False,
        enable_write=None if keep_write else enable_write,
        write_paths=write_roots,
        keep_client_write=keep_write,
        client=client,
        install_scope=scope,
        durability=durability,
        default_durability=profile_snap.profile.durability,
        tool_profile=tool_profile,
        # A ticked box lifts the read-only mode an entry holds, or it would give nothing.
        read_only=True
        if settings.read_only
        else (False if "enable_write" in payload and enable_write else None),
        locale=locale,
        claude_clients_as_detected=True,
    )
    plans = [plan]
    if client != CLIENT_NONE and scope == INSTALL_SCOPE_USER:
        # The whole-computer scope covers the entries of this vault that sit in its
        # folder: they override the others there. Only existing ones, one at a time.
        plans.extend(
            replace(plan, client=client_id, install_scope=entry_scope)
            for client_id, entry_scope in _pairs_holding_the_vault(
                resolved_root, client, (SCOPE_PROJECT,)
            )
            if _is_installed(resolved_root, client_id, entry_scope)
        )
    # A Single-Vault panel lets setup keep the memory vault of an existing entry, which
    # it would create when that folder is gone. That folder is checked for every run before
    # the first one writes; setup can still refuse a later run for another reason.
    for each in plans:
        inherited = _inherit_memory_vault(each, []).memory_vault_path
        if inherited is not None and check_folder(inherited) != "ready":
            raise _folder_unavailable(inherited, None, locale)
    try:
        results, refused = await _run_in_turn(plans, locale=locale)
    except ValueError as exc:
        # The first run refuses in the words of the command line, which the page is not.
        worded = _without_command_line_advice(str(exc), locale)
        if worded == str(exc):
            raise
        raise type(exc)(worded) from exc
    installs = [item for res in results for item in res.client_installs] + refused
    differ = None
    if not keep_write:
        names = {item.display_name for item in installs if item.installed}
        differ = t(
            "companion.mcp.warn_settings_differ", locale=locale, names=", ".join(sorted(names))
        )
    warnings = _panel_warnings(
        [warning for res in results for warning in res.warnings], differ=differ, locale=locale
    )
    warnings.extend(_unwritten_warnings(resolved_root, client, scope, locale=locale))
    if "enable_write" in payload and any(item.installed for item in installs):
        warnings.extend(
            _persist_enable_write(enable_write, profile_path=profile_path, locale=locale)
        )
    return {
        "installed": [
            {
                "client_id": item.client_id,
                "display_name": item.display_name,
                "scope": item.scope,
                "config_path": str(item.config_path),
                "installed": item.installed,
                "detail": item.detail,
                "write": _entry_write(item.env, active_policy),
            }
            for item in installs
        ],
        "errors": _companion_messages(
            [error for res in results for error in res.client_errors],
            client=client,
            locale=locale,
        ),
        "warnings": _companion_messages(
            list(dict.fromkeys(warnings)), client=client, locale=locale
        ),
        "stdio_config": results[0].stdio_config,
    }


async def _run_in_turn(
    plans: list[SetupPlan], *, locale: str
) -> tuple[list[SetupResult], list[InstallOutcome]]:
    """Run the plans one by one; a refusal after the first one is a failed row.

    The first run has written by then: its result and the stored choice are kept.
    """
    results = [await run_setup(plans[0])]
    refused: list[InstallOutcome] = []
    for plan in plans[1:]:
        try:
            results.append(await run_setup(plan))
        except (ValueError, OSError) as exc:
            refused.extend(_refused_rows(plan, exc, locale=locale))
    return results, refused


def _unwritten_warnings(vault_root: Path, client: str, scope: str, *, locale: str) -> list[str]:
    """Say which entries a configuration of ``scope`` did not write."""
    if client == CLIENT_NONE:
        return []
    warnings = _left_alone_warnings(vault_root, client, locale=locale)
    if scope == INSTALL_SCOPE_USER:
        warnings += _folder_elsewhere_warnings(
            vault_root, client, "companion.mcp.folder_elsewhere", locale=locale
        )
    return warnings


def _persist_enable_write(
    enable_write: bool,
    *,
    profile_path: Path | None,
    locale: str,
) -> list[str]:
    """Store the write choice the MCP client configuration just applied.

    The topology save no longer carries this value, so this is the one place
    that keeps the checkbox across reloads. A concurrent profile write is merged
    by reading the latest profile again; a failure is reported, never raised,
    because the client entries are already written.
    """
    for _attempt in range(_PROFILE_WRITE_ATTEMPTS):
        snapshot = read_companion_profile(profile_path)
        if snapshot.present and not snapshot.valid:
            break
        if snapshot.profile.enable_write == enable_write:
            return []
        values = asdict(snapshot.profile)
        values["enable_write"] = enable_write
        try:
            write_companion_profile_cas(
                values,
                path=profile_path,
                expected_hash=snapshot.content_hash,
            )
        except ConfigCasConflictError:
            continue
        except (ConfigValidationError, OSError):
            break
        return []
    return [t("companion.mcp.write_choice_not_saved", locale=locale)]


async def get_companion_history(
    _payload: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Return recent durable operation log records for the configured vault."""
    payload = _payload or {}
    limit = _parse_bounded_int(
        payload.get("limit"),
        field_name="limit",
        default=_MAX_HISTORY_RECORDS,
        minimum=1,
        maximum=_HISTORY_MAX_LIMIT,
        locale=companion_locale(profile_path),
    )
    profile_snap = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_folders_present(settings, vault_root, companion_locale(profile_path))
    if vault_root is None:
        return {"operations": [], "total": 0}
    app = build_app(settings=settings, vault_root=vault_root)
    records = await app.vault_writer.list_operations()
    admitted = [rec for rec in records if admits_note_path(app.scope, rec.rel_path)]
    recent = list(reversed(admitted[-limit:]))
    redact = SecretRedactor.retrieval_enabled(app.settings)
    return {
        "operations": [
            {
                "op_id": rec.operation_id,
                "timestamp": rec.timestamp,
                "tool": rec.tool,
                "op": rec.op,
                "rel_path": (
                    app.secret_redactor.redact_text(rec.rel_path) if redact else rec.rel_path
                ),
                "note_id": rec.note_id,
                "actor": (
                    app.secret_redactor.redact_text(rec.actor)
                    if redact and rec.actor is not None
                    else rec.actor
                ),
                "before_hash": rec.before_hash,
                "after_hash": rec.after_hash,
                "own": rec.actor == COMPANION_REVERT_ACTOR,
            }
            for rec in recent
        ],
        "total": len(admitted),
    }


def _audit_filter_text(payload: Mapping[str, Any], key: str) -> str | None:
    raw = payload.get(key)
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


async def get_companion_doctor(
    _payload: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Run strictly read-only vault and policy diagnostics for the Companion UI."""
    locale = companion_locale(profile_path)
    profile_snap = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_folders_present(settings, vault_root, locale)
    resolved_root = _require_vault(vault_root, locale)
    db_path = sidecar_index_db(resolved_root, settings=settings)
    key = str(db_path)
    seen = _UNKNOWN_MARK
    with suppress(OSError):
        seen = _index_mark(db_path)
    before = _DAMAGED_INDEX.get(key)
    report = await run_doctor_async(resolved_root, settings=settings, locale=locale)
    payload_dict = report.to_dict()
    for check in payload_dict["checks"]:
        details = check.get("details") or {}
        # The diagnosis can check another index than the one of the panel.
        if check["name"] != "search_index" or details.get("db_path") != key:
            continue
        if check["status"] == "error":
            # The next read of the state looks, instead of trusting its last check.
            _HEALTHY_INDEX.pop(key, None)
        if details.get("damaged"):
            _DAMAGED_INDEX[key] = seen
        elif check["status"] == "ok":
            held = _DAMAGED_INDEX.get(key)
            if held == seen and key in _MET_DAMAGE:
                # The diagnosis must not call readable what a request could not read.
                failure = index_failure(db_path, _MET_DAMAGE[key], locale, damaged=True)
                check.update(failure.to_dict())
                payload_dict["overall"] = failure.status
            elif held is not None and held == before:
                _forget_damage(key)
    _word_manual_protocols(payload_dict, locale)
    _word_checks_for_panel(payload_dict, locale, read_only=settings.read_only)
    if SecretRedactor.retrieval_enabled(settings):
        redactor = SecretRedactor.from_settings(settings)
        payload_dict = redactor.redact_value(payload_dict)
    return payload_dict


async def get_companion_stats(
    _payload: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Return local read-only adoption, freshness, and governance telemetry for Companion."""
    locale = companion_locale(profile_path)
    profile_snap = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_folders_present(settings, vault_root, locale)
    resolved_root = _require_vault(vault_root, locale)
    report = await compute_vault_stats_async(resolved_root, settings=settings)
    payload_dict = report.to_dict()
    if SecretRedactor.retrieval_enabled(settings):
        redactor = SecretRedactor.from_settings(settings)
        payload_dict = redactor.redact_value(payload_dict)
    return payload_dict


async def export_companion_audit(
    payload: Mapping[str, Any] | None = None,
    *,
    profile_path: Path | None = None,
) -> dict[str, Any]:
    """Export sanitized operation-journal records as JSON or CSV for Companion download."""
    params = payload or {}
    locale = companion_locale(profile_path)
    fmt = str(params.get("format", "json")).strip().lower()
    if fmt not in {"json", "csv"}:
        raise ValueError(t("companion.errors.audit_export_invalid_format", locale=locale))
    profile_snap = read_companion_profile(profile_path)
    vault_root, settings = _build_runtime_settings(profile_snap.profile)
    _require_folders_present(settings, vault_root, locale)
    resolved_root = _require_vault(vault_root, locale)

    since_raw = _audit_filter_text(params, "since")
    until_raw = _audit_filter_text(params, "until")
    since_dt = parse_audit_timestamp(since_raw) if since_raw is not None else None
    until_dt = parse_audit_timestamp(until_raw, end_of_day=True) if until_raw is not None else None

    result = await asyncio.to_thread(
        audit_export_result,
        resolved_root,
        settings=settings,
        since=since_dt,
        until=until_dt,
        actor=_audit_filter_text(params, "actor"),
        tool=_audit_filter_text(params, "tool"),
        rel_path=_audit_filter_text(params, "rel_path"),
        op=_audit_filter_text(params, "op"),
    )
    records = result.records
    if fmt == "csv":
        content = export_audit_csv(records)
        content_type = "text/csv; charset=utf-8"
        filename = "datacron-audit-export.csv"
    else:
        content = export_audit_json(
            resolved_root,
            records,
            chain_verified=result.chain_verified,
            omitted_count=result.omitted_count,
        )
        content_type = "application/json; charset=utf-8"
        filename = "datacron-audit-export.json"
    return {
        "format": fmt,
        "filename": filename,
        "content_type": content_type,
        "content": content,
        "count": len(records),
        "chain_verified": result.chain_verified,
        "omitted_count": result.omitted_count,
    }


search_companion = run_companion_search
get_companion_graph_health = run_companion_graph_health
run_companion_memory_compaction = run_companion_compaction
