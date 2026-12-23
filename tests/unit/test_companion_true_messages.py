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
"""The panel says only what is true about what it did, and about the backup."""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from datacron.backup.settings import (
    ENV_BACKUP_CONFIG,
    ArchiveRecord,
    BackupProfile,
    profile_key,
    update_profile,
)
from datacron.bootstrap import initialize_vault
from datacron.companion.api import (
    companion_i18n_bundle,
    get_companion_state,
    run_companion_migration,
    run_companion_sync,
    save_companion_topology,
)
from datacron.companion.folders import CompanionRefusalError
from datacron.companion.ui import render_companion_html
from datacron.config_contract import read_companion_profile
from datacron.core.config import reset_settings_cache
from datacron.core.vault import FilesystemVaultReader
from datacron.i18n import t
from datacron.installers import mcp_clients

from .backup_vaults import Vaults, make_vaults
from .test_audit_20261221_companion import _profile, _run_page, needs_node
from .test_backup_visibility import _ago, _companion_profile, _set_state


@pytest.fixture(autouse=True)
def _private_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home))
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_BACKUP_CONFIG, str(tmp_path / "machine" / "backup.json"))
    monkeypatch.setenv("DATACRON_COMPANION_CONFIG", str(tmp_path / "companion.json"))
    reset_settings_cache()


@pytest.fixture
def vaults(tmp_path: Path) -> Vaults:
    made = make_vaults(tmp_path / "source", dual=True)
    made.write("_memory/alpha.md", "# Alpha\n\nfirst\n")
    return made


def _view(vaults: Vaults, tmp_path: Path) -> dict[str, Any]:
    state = asyncio.run(get_companion_state(_companion_profile(vaults, tmp_path)))
    view: dict[str, Any] = state["backup"]
    return view


def _record(directory: Path, *, kind: str, sequence: int, **changes: Any) -> ArchiveRecord:
    values: dict[str, Any] = {
        "name": f"datacron-{sequence}.zip",
        "directory": str(directory),
        "size": 1,
        "created": _ago(hours=2),
        "set_id": "s1",
        "kind": kind,
        "history": True,
        "pending": False,
        "sequence": sequence,
    }
    record = ArchiveRecord(**{**values, **changes})
    # The card names a folder only while the archive is still in it.
    record.path.parent.mkdir(parents=True, exist_ok=True)
    record.path.write_bytes(b"x")
    return record


def _with_records(vaults: Vaults, *records: ArchiveRecord, **changes: Any) -> None:
    def change(current: BackupProfile | None) -> BackupProfile:
        assert current is not None
        current.archives = list(records)
        for name, value in changes.items():
            setattr(current, name, value)
        return current

    update_profile(profile_key(vaults.base), change)


# -- the backup card -----------------------------------------------------------


def test_the_last_complete_copy_is_located_only_when_a_record_proves_it(
    vaults: Vaults, tmp_path: Path
) -> None:
    _set_state(vaults, tmp_path, "failed")
    assert _view(vaults, tmp_path)["last_copy"] is None

    local, sent = tmp_path / "local", tmp_path / "sent"
    _with_records(vaults, _record(local, kind="local", sequence=1, created=_ago(hours=1)))
    copy = _view(vaults, tmp_path)["last_copy"]
    assert (copy["folder"], copy["only_local"]) == (str(local), True)

    _with_records(
        vaults,
        _record(local, kind="local", sequence=1, created=_ago(hours=1)),
        _record(sent, kind="destination", sequence=2, created=_ago(hours=1)),
        _record(sent, kind="destination", sequence=3, set_id="s2", complete=False),
    )
    copy = _view(vaults, tmp_path)["last_copy"]
    assert (copy["folder"], copy["only_local"]) == (str(sent), False)

    # The newest record is older than the last complete backup: its folder proves nothing.
    _with_records(vaults, _record(sent, kind="destination", sequence=1, created=_ago(days=30)))
    assert _view(vaults, tmp_path)["last_copy"] is None


def test_a_failed_run_keeps_the_command_advice_out_of_the_card(
    vaults: Vaults, tmp_path: Path
) -> None:
    _set_state(vaults, tmp_path, "failed")

    reason = _view(vaults, tmp_path)["reason"]

    assert "secret-destination" in reason
    assert "backup run" not in reason


@pytest.mark.parametrize(
    ("changes", "excluded"),
    [
        ({}, True),
        ({"include_documents": True}, False),
        ({"runbook_vault": "VAULT"}, False),
        ({"write_folders": ["VAULT"]}, False),
        ({"runbook_vault": "VAULT/_runbooks"}, True),
    ],
)
def test_the_card_knows_when_the_own_notes_are_left_out(
    vaults: Vaults, tmp_path: Path, changes: dict[str, Any], excluded: bool
) -> None:
    _set_state(vaults, tmp_path, "ok")
    root = str(vaults.vault)
    resolved = {
        name: [item.replace("VAULT", root) for item in value]
        if isinstance(value, list)
        else (value.replace("VAULT", root) if isinstance(value, str) else value)
        for name, value in changes.items()
    }
    _with_records(vaults, **resolved)

    assert _view(vaults, tmp_path)["documents_excluded"] is excluded


@pytest.mark.parametrize(
    ("changes", "excluded", "happened"),
    [
        # The last run took everything although the settings would not say so.
        ({"documents_left_out": 0}, False, False),
        # It left files out although the settings suggest the whole vault is taken.
        ({"documents_left_out": 3, "runbook_vault": "VAULT"}, True, True),
        ({"documents_left_out": 3, "write_folders": ["VAULT"]}, True, True),
        ({"documents_left_out": 3, "include_documents": True}, False, False),
        # A profile of an earlier version: the guess of the settings, never stated as a fact.
        ({}, True, False),
    ],
)
def test_the_card_says_what_the_last_backup_really_took(
    vaults: Vaults,
    tmp_path: Path,
    changes: dict[str, Any],
    excluded: bool,
    happened: bool,
) -> None:
    _set_state(vaults, tmp_path, "ok")
    root = str(vaults.vault)
    resolved = {
        name: [item.replace("VAULT", root) for item in value]
        if isinstance(value, list)
        else (value.replace("VAULT", root) if isinstance(value, str) else value)
        for name, value in changes.items()
    }
    _with_records(vaults, **resolved)

    view = _view(vaults, tmp_path)

    assert view["documents_excluded"] is excluded
    assert view["left_out_by_last_run"] is happened


@needs_node
def test_the_card_words_a_recorded_fact_and_a_guess_apart(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderBackup({ state: "ok", documents_excluded: true, left_out_by_last_run: true });
out.fact = byId("backup-scope").textContent;
renderBackup({ state: "ok", documents_excluded: true, left_out_by_last_run: false });
out.guess = byId("backup-scope").textContent;
""",
    )

    home = companion_i18n_bundle("en")["home"]
    assert out["fact"] == home["backup_docs_left_out"]
    assert out["guess"] == home["backup_docs_excluded"]
    assert out["guess"] == (
        "According to its settings, the backup takes only the memory and the folders your "
        "assistants write in: the next backups will not take the notes you keep elsewhere."
    )
    assert companion_i18n_bundle("fr")["home"]["backup_docs_excluded"] == (
        "D'après ses réglages, la sauvegarde ne prend que la mémoire et les dossiers où vos "
        "assistants écrivent : les prochaines sauvegardes ne prendront pas les notes que vous "
        "gardez ailleurs."
    )


@needs_node
def test_each_backup_state_has_its_word_colour_and_last_copy(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const copy1 = { date: "2026-12-20T10:00:00+00:00", folder: "E:/Saved", only_local: false };
const views = {
  ok: { state: "ok", last_copy: copy1, documents_excluded: true },
  late: { state: "late", last_copy: Object.assign({}, copy1, { only_local: true }) },
  failed: { state: "failed", reason: "r", last_copy: copy1 },
  incomplete: { state: "incomplete", problems: 2, last_complete: copy1.date },
  waiting: { state: "waiting", documents_excluded: false },
  never: { state: "failed", reason: "r" },
  no_vault: { state: "no_vault" },
};
for (const [name, view] of Object.entries(views)) {
  renderBackup(view);
  out[name] = {
    badge: [byId("backup-badge").textContent, byId("backup-badge").className,
      byId("backup-badge").hidden],
    text: byId("backup-status").textContent,
    last: byId("backup-last").textContent,
    scope: byId("backup-scope").textContent,
    card: byId("backup-card").getAttribute("data-state"),
    run: [byId("btn-backup-run").textContent, byId("btn-backup-run").className],
  };
}
""",
    )

    words = {name: view["badge"][0] for name, view in out.items()}
    assert words == {
        "ok": "Up to date",
        "late": "Late",
        "failed": "Failed",
        "incomplete": "Incomplete",
        "waiting": "Not run yet",
        "never": "Failed",
        "no_vault": "",
    }
    assert out["ok"]["badge"][1] == "badge badge-ok"
    assert out["late"]["badge"][1] == out["waiting"]["badge"][1] == "badge badge-warn"
    assert out["failed"]["badge"][1] == "badge badge-err"
    assert out["no_vault"]["badge"][2] is True
    assert "in E:/Saved." in out["ok"]["last"]
    assert "on this computer only, in E:/Saved." in out["late"]["last"]
    assert out["failed"]["last"].startswith("Last complete copy: ")
    assert out["incomplete"]["last"].startswith("Last complete copy: ")
    assert " in " not in out["incomplete"]["last"]
    assert out["never"]["last"] == "No complete copy yet."
    assert out["waiting"]["last"] == out["no_vault"]["last"] == ""
    assert "has saved nothing yet" in out["waiting"]["text"]
    assert out["ok"]["scope"].startswith("According to its settings, the backup takes only ")
    assert "the next backups will not take the notes you keep elsewhere." in out["ok"]["scope"]
    assert out["waiting"]["scope"] == ""
    assert out["failed"]["run"] == ["Try again", "btn btn-primary"]
    assert out["ok"]["run"] == ["Back up now", "btn"]


@needs_node
def test_a_language_switch_redraws_the_backup_card(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.backup = { state: "late", emptied: ["old sentence"] };
await click("btn-global-refresh");
routes["/api/preferences"] = () => {
  STATE.backup = { state: "late", emptied: ["phrase neuve"] };
  const i18n = copy(STATE.i18n);
  i18n.home.backup_badge_late = "En retard";
  return [200, { i18n, profile_snapshot: copy(STATE.profile_snapshot) }];
};
byId("lang-select").value = "fr";
byId("lang-select").listeners.change.forEach((fn) => fn());
await settle();
out.badge = byId("backup-badge").textContent;
out.text = byId("backup-status").textContent;
out.emptied = byId("backup-emptied").textContent;
""",
    )

    assert out == {"badge": "En retard", "text": "", "emptied": "phrase neuve"}


# -- the index update and the cleanup -------------------------------------------


def _vault_profile(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / "notes"
    initialize_vault(vault)
    (vault / "good.md").write_text("# Good\n\nbread\n", encoding="utf-8")
    profile = _profile(tmp_path, vault_path=str(vault), ui_language="en")
    return vault, profile


@pytest.mark.parametrize("rebuild", [False, True])
def test_an_index_update_names_the_notes_it_could_not_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rebuild: bool
) -> None:
    vault, profile = _vault_profile(tmp_path)
    (vault / "latin.md").write_bytes(b"# caf\xe9\n")
    (vault / "locked.md").write_text("# Locked\n", encoding="utf-8")
    real = FilesystemVaultReader.read_note

    async def read_note(self: FilesystemVaultReader, path: Path) -> Any:
        if path.name == "locked.md":
            raise PermissionError("held")
        return await real(self, path)

    monkeypatch.setattr(FilesystemVaultReader, "read_note", read_note)

    out = asyncio.run(run_companion_sync({"rebuild": rebuild}, profile_path=profile))

    assert out["unreadable"] == {"count": 1, "paths": ["locked.md"]}
    assert out["undecodable"] == {"count": 1, "paths": ["latin.md"]}
    assert "unreadable" not in out["stats"]


@needs_node
def test_the_result_of_an_update_says_nothing_false_and_names_the_notes(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const result = { mode: "incremental",
  stats: { checked_notes: 17, indexed_notes_before: 17, reindexed_notes: 0, deleted_notes: 0,
    skipped_notes: 17 },
  unreadable: { count: 0, paths: [] }, undecodable: { count: 0, paths: [] } };
renderSync(result);
announceSync(result);
out.clean = byId("vaults-output").textContent;
out.cleanStatus = [byId("status-message").textContent, byId("status-error").textContent];
result.unreadable = { count: 2, paths: ["a.md", "b.md"] };
result.undecodable = { count: 25, paths: ["c.md"] };
result.stats.deleted_notes = 3;
renderSync(result);
announceSync(result);
out.bad = byId("vaults-output").textContent;
out.badStatus = byId("status-error").textContent;
""",
    )

    assert "Unchanged: 17" in out["clean"]
    assert "Skipped" not in out["clean"]
    assert "Deleted" not in out["clean"]
    assert "Removed from the index" not in out["clean"]
    assert out["cleanStatus"][1] == ""
    assert "Removed from the index (this action deletes no file): 3" in out["bad"]
    assert "Unchanged: 15" in out["bad"]
    assert "a.md" in out["bad"]
    assert "and 24 more" in out["bad"]
    assert "2 notes could not be read: a.md, b.md." in out["badStatus"]
    assert "25 notes are left out of the search" in out["badStatus"]


@needs_node
def test_a_cleanup_reports_no_copy_and_no_missing_reconfiguration(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/migrate"] = () => [200, { migration: { source_cleaned: true,
  memory_vault_path: "D:/mem", warnings: [], verified_files: 0, resumed_files: 0,
  indexed_notes: 0 } }];
byId("inp-vault").value = "D:/docs";
byId("inp-mem-vault").value = "D:/mem";
await click("btn-cleanup-only");
out.box = byId("vaults-output").textContent;
routes["/api/preferences"] = () => [200, { i18n: copy(STATE.i18n),
  profile_snapshot: copy(STATE.profile_snapshot) }];
byId("lang-select").listeners.change.forEach((fn) => fn());
await settle();
out.again = byId("vaults-output").textContent;
""",
    )

    assert "removed from the documentation vault. Your memory is in D:/mem." in out["box"]
    assert "Indexed notes" not in out["box"]
    assert "not reconfigured" not in out["box"]
    assert out["again"] == out["box"]


# -- saving the vaults ----------------------------------------------------------


def _save(profile: Path, values: dict[str, Any]) -> dict[str, Any]:
    return asyncio.run(
        save_companion_topology(
            {"expected_hash": read_companion_profile(profile).content_hash, "profile": values},
            profile_path=profile,
        )
    )


def test_an_empty_save_with_no_vault_anywhere_is_not_announced_as_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATACRON_VAULT_ROOT", raising=False)
    reset_settings_cache()
    profile = _profile(tmp_path, ui_language="en")

    with pytest.raises(CompanionRefusalError) as refused:
        _save(profile, {"vault_path": "", "ui_language": "en"})

    assert (refused.value.code, refused.value.field) == ("vault_path_required", "vault_path")


def test_the_panel_says_the_personal_folder_in_plain_words(tmp_path: Path) -> None:
    profile = _profile(tmp_path, ui_language="en")

    with pytest.raises(CompanionRefusalError) as refused:
        _save(profile, {"vault_path": str(Path.home()), "ui_language": "en"})

    assert str(refused.value) == (
        "This is your whole personal folder. Choose or create a folder inside it, "
        "for example Notes."
    )


# The page saves another vault: entries of the previous one stay where they were.
_MOVE_JS = r"""
const entry = (registration, name, path) =>
  ({ display_name: name, scope: "user", config_path: path, registration });
STATE.mcp_targets = [entry("registered_this_vault", "Claude Code", "a"),
  entry("registered_this_vault", "Claude Code", "b"),
  entry("registered_this_vault", "Codex", "c")];
await click("btn-global-refresh");
const moved = copy(STATE);
moved.profile_snapshot.profile.vault_path = "C:/elsewhere";
moved.mcp_targets = [entry("registered_other_vault", "Claude Code", "a"),
  entry("registered_this_vault", "Codex", "c")];
routes["/api/topology"] = () => {
  Object.assign(STATE, copy(moved));
  return [200, copy(moved)];
};
const update = { mode: "incremental", stats: { checked_notes: 3 },
  unreadable: { count: 0, paths: [] }, undecodable: { count: 0, paths: [] } };
let synced = 0;
routes["/api/sync"] = () => { synced += 1; return [200, update]; };
byId("inp-vault").value = "C:/elsewhere";
"""


@needs_node
def test_saving_another_vault_updates_the_index_and_names_the_assistants_left_behind(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
moved.readiness.index_stats.note_count = 3;
await click("btn-save-topology");
out.synced = synced;
out.status = byId("status-message").textContent;
out.lines = ["vaults-assistants-text", "mcp-assistants-text", "home-assistants-text"]
  .map((id) => byId(id).textContent);
out.home = [byId("home-verdict").textContent, byId("home-assistants").hidden];
await click("btn-save-topology");
out.again = [synced, byId("status-message").textContent];
STATE.mcp_targets = [entry("registered_this_vault", "Claude Code", "a")];
await click("btn-global-refresh");
out.after = [byId("vaults-assistants").hidden, byId("home-assistants").hidden];
""",
    )

    previous = "Claude Code still uses the previous folder."
    assert out["synced"] == 1
    assert out["status"] == f"Folder saved. 3 notes indexed. {previous}"
    # The page that holds the button also says what to do about it.
    way_on = (
        'To connect it to this vault, choose "All detected assistants" in the assistant '
        'list, then "Whole computer (recommended)" in "Advanced options", then click Configure.'
    )
    assert out["lines"] == [previous, f"{previous} {way_on}", previous]
    # Home says it once, in the verdict: the line above the card is left out there.
    assert out["home"] == [f"{previous} Codex uses the folders of this panel.", True]
    assert out["again"] == [1, f"Vaults saved. {previous}"]
    assert out["after"] == [True, True]


@needs_node
def test_a_failed_index_update_is_not_a_failed_save(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
routes["/api/sync"] = () => [400, { error: "The index is busy." }];
await click("btn-save-topology");
out.status = byId("status-message").textContent;
out.error = byId("status-error").textContent;
""",
    )

    assert out["status"].startswith("Folder saved. The index was not updated: The index is busy.")
    assert out["error"] == ""


@needs_node
@pytest.mark.parametrize(
    "setup",
    [
        'moved.readiness.folder_missing = { field: "vault_path", path: "C:/elsewhere" };',
        "moved.readiness.vault_ready = false;",
        'moved.policy.allowed_write_roots = ["C:/only"];',
    ],
)
def test_no_index_update_follows_a_save_on_a_folder_the_server_would_not_take(
    tmp_path: Path, setup: str
) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + setup
        + """
await click("btn-save-topology");
out.synced = synced;
out.status = byId("status-message").textContent;
""",
    )

    assert out["synced"] == 0
    assert out["status"].startswith("Vaults saved.")


@needs_node
def test_typed_but_unsaved_folders_lock_the_index_update(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const state = () => [byId("btn-sync-inc").disabled, byId("btn-sync-rebuild").disabled,
  byId("topology-unsaved").hidden, byId("btn-migrate-dual").disabled];
const type = (id, value) => {
  byId(id).value = value;
  (byId(id).listeners.input || []).forEach((fn) => fn());
};
const saved = byId("inp-vault").value;
out.start = state();
type("inp-vault", saved + "x");
out.typed = state();
out.why = byId("btn-sync-inc").title;
type("inp-vault", saved + "/");
out.same = state();
type("inp-extra-vaults", "ref=C:/r");
out.extra = state();
""",
    )

    assert out["start"] == out["same"] == [False, False, True, False]
    assert out["typed"] == out["extra"] == [True, True, False, False]
    assert out["why"] == t("companion.app.disabled_unsaved", locale="en")


@needs_node
def test_changed_excluded_folders_are_applied_to_the_index(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
let synced = 0;
routes["/api/vault-config"] = (body) => {
  Object.assign(STATE.vault_config_snapshot.values, body.values);
  STATE.vault_config_snapshot.content_hash += "x";
  return [200, {}];
};
routes["/api/sync"] = () => {
  synced += 1;
  STATE.readiness.index_stats.note_count = 14;
  return [200, { mode: "incremental", stats: {} }];
};
byId("txt-excluded").value = "garden";
await click("btn-save-vault-cfg");
out.synced = synced;
out.status = byId("status-message").textContent;
byId("txt-archive-tags").value = "old";
await click("btn-save-vault-cfg");
out.again = synced;
""",
    )

    assert out["synced"] == out["again"] == 1
    assert out["status"] == "Settings saved. Index updated: 14 notes."


# -- configuring the assistants --------------------------------------------------


@needs_node
@pytest.mark.parametrize(
    ("client", "rows", "status", "failed"),
    [
        (
            "all",
            '[["a", true], ["a", true], ["b", true], ["b", true]]',
            "2 assistants configured, 0 failed.",
            False,
        ),
        (
            "all",
            '[["a", true], ["a", false]]',
            "1 assistant configured, 0 failed. Restart it to apply the change. "
            "1 assistant was only partly configured",
            True,
        ),
        (
            "all",
            '[["a", true], ["b", false], ["b", false]]',
            "1 assistant configured, 1 failed.",
            True,
        ),
        ("all", "[]", "Nothing was configured: no AI assistant was found", True),
        ("claude-desktop", "[]", "Nothing was configured: Claude Desktop was not found", True),
        ("all", '[["a", false], ["a", false]]', "Nothing was configured. See the details", True),
    ],
)
def test_a_configuration_counts_assistants_and_never_claims_an_unwritten_one(
    tmp_path: Path, client: str, rows: str, status: str, failed: bool
) -> None:
    out = _run_page(
        tmp_path,
        f"""
out.offered = byId("sel-mcp-client").children.map((option) => option.value);
// No assistant listed, whatever is installed on the machine that runs the test.
STATE.mcp_targets = [];
await click("btn-global-refresh");
routes["/api/mcp-setup"] = () => [200, {{ installed: {rows}.map(([name, installed]) =>
  ({{ client_id: name, display_name: name, scope: "user", installed }})) }}];
byId("sel-mcp-client").value = "{client}";
await click("btn-mcp-configure");
out.status = byId("status-message").textContent;
out.error = byId("status-error").textContent;
""",
    )

    assert "none" not in out["offered"]
    said = out["error"] if failed else out["status"]
    assert status in said
    assert (out["error"] != "") is failed


@needs_node
def test_the_durability_choice_says_what_connected_assistants_keep(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const choose = (value) => {
  byId("sel-durability").value = value;
  byId("sel-durability").listeners.change.forEach((fn) => fn());
  return [byId("row-durability-hint").hidden, byId("durability-hint").textContent];
};
out.nobody = choose("strict");
STATE.mcp_targets = [{ display_name: "Codex", registration: "registered_this_vault" }];
await click("btn-global-refresh");
out.plain = choose("best-effort");
out.strict = choose("strict");
STATE.profile_snapshot.profile.durability = "strict";
STATE.mcp_targets[0].strict = true;
await click("btn-global-refresh");
out.back = choose("best-effort");
""",
    )

    assert out["nobody"] == out["plain"] == [True, ""]
    assert out["strict"][0] is False
    assert "configure them again" in out["strict"][1]
    assert out["back"] == [False, "Assistants already set to Strict stay on Strict."]


# -- a folder that goes missing while the page is open ---------------------------

# The folder disappears on disk: the next request is refused, and the next state shows it.
_GONE_JS = r"""
const before = copy(STATE);
const vanish = () => {
  STATE.readiness.folder_missing = { field: "vault_path", path: "C:/notes" };
  STATE.readiness.vault_ready = false;
  STATE.vault_config_snapshot = { valid: true, present: false, content_hash: "absent",
    errors: [], values: { excluded_folders: ["_attachments"], archive_tags: [],
      query_expansion: {} } };
  return [400, { error: "Folder not found: C:/notes.", code: "folder_missing" }];
};
routes["/api/sync"] = vanish;
routes["/api/vault-config"] = vanish;
const fields = () => ["txt-excluded", "txt-archive-tags", "txt-query-exp"]
  .map((id) => [byId(id).value, byId(id).disabled]);
"""


@needs_node
def test_a_refusal_for_a_missing_folder_reloads_the_state_and_keeps_typed_text(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _GONE_JS
        + """
byId("inp-mem-vault").value = "typed";
await click("btn-sync-inc");
out.badge = byId("home-status-badge").textContent;
out.banner = byId("folder-banner").hidden;
out.locked = ["btn-sync-inc", "btn-mcp-configure", "btn-save-vault-cfg", "btn-save-topology"]
  .map((id) => byId(id).disabled);
out.error = byId("status-error").textContent;
out.typed = byId("inp-mem-vault").value;
out.fields = fields();
out.sentence = byId("vault-cfg-unreadable").hidden;
out.states = calls.filter((c) => c[0] === "/api/state").length;
Object.assign(STATE, copy(before));
await click("btn-global-refresh");
out.back = fields();
out.backLocked = byId("btn-save-vault-cfg").disabled;
""",
    )

    assert out["badge"] == "Folder Not Found"
    assert out["banner"] is False
    assert out["locked"] == [True, True, True, False]
    assert "Folder not found: C:/notes." in out["error"]
    assert out["typed"] == "typed"
    assert out["fields"] == [["", True]] * 3
    assert out["sentence"] is False
    assert out["states"] == 2
    assert [disabled for _value, disabled in out["back"]] == [False] * 3
    assert out["back"][0][0]
    assert out["backLocked"] is False


@needs_node
def test_typed_settings_survive_a_folder_that_goes_and_comes_back(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _GONE_JS
        + """
// A vault with its VAULT.yaml: the state of a missing folder carries another hash.
STATE.vault_config_snapshot.content_hash = "file";
await click("btn-global-refresh");
before.vault_config_snapshot = copy(STATE.vault_config_snapshot);
const loaded = fields().map((field) => field[0]);
byId("txt-excluded").value = "typed";
await click("btn-sync-inc");
out.gone = fields();
Object.assign(STATE, copy(before));
STATE.vault_config_snapshot.content_hash += "changed";
window.answer = false;
await click("btn-global-refresh");
out.back = fields().map((field) => field[0]);
out.loaded = loaded;
""",
    )

    assert out["gone"][0] == ["typed", True]
    assert out["gone"][1:] == [["", True], ["", True]]
    assert out["back"] == ["typed", *out["loaded"][1:]]


@needs_node
def test_settings_without_a_vault_ask_for_one_first(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
STATE.readiness.vault_ready = false;
STATE.vault_config_snapshot.present = false;
await click("btn-global-refresh");
out.badge = byId("lbl-vault-cfg-status").textContent;
""",
    )

    assert out["badge"] == "Choose a vault first"


# -- what an empty or partial answer proves --------------------------------------


@needs_node
@pytest.mark.parametrize(
    ("client", "scope", "listed"),
    [
        ("claude-desktop", "project", "[]"),
        ("all", "project", "[]"),
        ("claude-desktop", "user", '[{ client_id: "claude-desktop" }]'),
        ("all", "both", '[{ client_id: "codex" }]'),
    ],
)
def test_an_empty_answer_does_not_say_that_an_installed_assistant_is_missing(
    tmp_path: Path, client: str, scope: str, listed: str
) -> None:
    out = _run_page(
        tmp_path,
        f"""
STATE.mcp_targets = {listed};
await click("btn-global-refresh");
routes["/api/mcp-setup"] = () => [200, {{ installed: [], warnings: ["no configuration"] }}];
byId("sel-mcp-client").value = "{client}";
byId("sel-mcp-scope").value = "{scope}";
await click("btn-mcp-configure");
out.error = byId("status-error").textContent;
""",
    )

    assert out["error"] == "Error: Nothing was configured. See the details on this page."


# The page saves settings: excluded folders change, then the index update follows.
_SETTINGS_JS = r"""
routes["/api/vault-config"] = (body) => {
  Object.assign(STATE.vault_config_snapshot.values, body.values);
  STATE.vault_config_snapshot.content_hash += "x";
  return [200, {}];
};
byId("txt-excluded").value = "garden";
"""


@needs_node
def test_a_refused_update_after_a_settings_save_speaks_of_no_folder(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _SETTINGS_JS
        + """
routes["/api/sync"] = () => [400, { error: "The index is busy." }];
await click("btn-save-vault-cfg");
out.status = byId("status-message").textContent;
""",
    )

    assert out["status"] == "Settings saved. The index was not updated: The index is busy."


@needs_node
def test_an_update_after_a_settings_save_names_the_notes_left_out(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _SETTINGS_JS
        + """
routes["/api/sync"] = () => [200, { mode: "incremental", stats: {},
  unreadable: { count: 5, paths: ["a.md", "b.md", "c.md", "d.md", "e.md"] },
  undecodable: { count: 1, paths: ["f.md"] } }];
await click("btn-save-vault-cfg");
out.error = byId("status-error").textContent;
""",
    )

    assert out["error"].startswith("Warning: Settings saved. Index updated: ")
    assert "5 notes could not be read: a.md, b.md, c.md and 2 more." in out["error"]
    assert "f.md" in out["error"]


@needs_node
def test_notes_left_out_after_a_vault_save_are_an_error(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
update.unreadable = { count: 1, paths: ["a.md"] };
await click("btn-save-topology");
out.error = byId("status-error").textContent;
""",
    )

    assert "Folder saved." in out["error"]
    assert "a.md" in out["error"]


@needs_node
def test_a_partly_saved_settings_message_is_prefixed_once(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _SETTINGS_JS
        + """
routes["/api/preferences"] = () => [400, { error: "disk full" }];
byId("sel-durability").value = "strict";
routes["/api/sync"] = () => [200, { mode: "incremental", stats: {} }];
await click("btn-save-vault-cfg");
out.error = byId("status-error").textContent;
""",
    )

    assert out["error"].startswith("Error: Partially saved")
    assert out["error"].count("Error:") == 1
    assert "Index updated" in out["error"]


@needs_node
def test_a_failed_reload_is_not_told_as_a_failed_update(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _SETTINGS_JS
        + """
routes["/api/sync"] = () => {
  routes["/api/state"] = () => [400, { error: "state failed" }];
  return [200, { mode: "incremental", stats: {} }];
};
await click("btn-save-vault-cfg");
out.settings = byId("status-message").textContent;
""",
    )

    assert out["settings"] == (
        "Settings saved. Index updated. The page could not be reloaded: click Refresh."
    )


@needs_node
@pytest.mark.parametrize(
    ("button", "rebuild"),
    [("btn-sync-inc", False), ("btn-sync-rebuild", True), ("home-cta-sync", False)],
)
def test_a_failed_reload_after_a_manual_update_keeps_its_result(
    tmp_path: Path, button: str, rebuild: bool
) -> None:
    out = _run_page(
        tmp_path,
        f"""
routes["/api/sync"] = () => {{
  routes["/api/state"] = () => [400, {{ error: "state failed" }}];
  return [200, {{ mode: "incremental", stats: {{ reindexed_notes: 2 }},
    unreadable: {{ count: 1, paths: ["locked.md"] }} }}];
}};
await click("{button}");
out.sent = calls.filter((c) => c[0] === "/api/sync").map((c) => c[1].rebuild);
out.result = byId("vaults-output").textContent;
out.message = byId("status-message").textContent;
out.error = byId("status-error").textContent;
""",
    )

    assert out["sent"] == [rebuild]
    assert "locked.md" in out["result"]
    said = out["error"]
    assert "locked.md" in said
    assert said.endswith("The page could not be reloaded: click Refresh.")
    assert "state failed" not in said + out["message"]


@needs_node
def test_a_failed_reload_after_a_vault_save_keeps_the_update(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
routes["/api/sync"] = () => {
  routes["/api/state"] = () => [400, { error: "state failed" }];
  return [200, update];
};
await click("btn-save-topology");
out.status = byId("status-message").textContent;
""",
    )

    assert out["status"].startswith(
        "Folder saved. The index was updated. The page could not be reloaded: click Refresh."
    )


@needs_node
def test_a_new_empty_folder_is_not_questioned(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
moved.readiness.index_stats.note_count = 0;
update.stats = { checked_notes: 0 };
const taken = routes["/api/topology"];
routes["/api/topology"] = (body) => body.create_missing ? taken() : [409,
  { error: "Create it?", code: "folder_missing", path: "C:/elsewhere" }];
await click("btn-save-topology");
out.status = byId("status-message").textContent;
""",
    )

    assert out["status"].startswith("Folder created. It is empty: add your notes to it.")


@needs_node
def test_the_save_that_succeeds_after_a_failed_first_save_updates_the_index(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
routes["/api/topology"] = () => {
  Object.assign(STATE, copy(moved));
  routes["/api/topology"] = () => [200, copy(moved)];
  return [400, { error: "Cannot prepare.", code: "folder_failed" }];
};
await click("btn-save-topology");
out.first = synced;
await click("btn-save-topology");
out.second = synced;
await click("btn-save-topology");
out.third = synced;
""",
    )

    assert out == {"first": 0, "second": 1, "third": 1}


# -- what the entries prove ------------------------------------------------------


@needs_node
@pytest.mark.parametrize(
    ("rows", "left"),
    [
        ('[entry("not_registered", "Claude Code", "a")]', ""),
        # Nothing about the previous folder: only that this file cannot be read.
        (
            '[entry("unreadable", "Claude Code", "a")]',
            "The settings file of Claude Code cannot be read: a. Repair it, or rename it "
            'to keep a copy, then click "Configure".',
        ),
        ("[]", ""),
    ],
)
def test_an_assistant_no_longer_proved_on_the_old_folder_is_not_named(
    tmp_path: Path, rows: str, left: str
) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + f"""
await click("btn-save-topology");
out.before = byId("mcp-assistants-text").textContent;
STATE.mcp_targets = {rows};
await click("btn-global-refresh");
out.after = byId("mcp-assistants-text").textContent;
""",
    )

    assert "Claude Code" in out["before"]
    assert out["after"] == left


@needs_node
def test_a_project_entry_of_the_old_vault_counts_while_the_assistant_is_listed(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
STATE.mcp_targets = [Object.assign(entry("registered_this_vault", "Claude Code", "old"),
  { scope: "project" })];
await click("btn-global-refresh");
moved.mcp_targets = [Object.assign(entry("no_config_file", "Claude Code", "new"),
  { scope: "project" })];
await click("btn-save-topology");
out.moved = byId("mcp-assistants-text").textContent;
STATE.mcp_targets = [];
await click("btn-global-refresh");
out.gone = byId("mcp-assistants-text").textContent;
""",
    )

    assert "Claude Code" in out["moved"]
    assert out["gone"] == ""


@needs_node
def test_durability_asks_again_only_until_the_assistants_are_configured(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const hint = () => byId("durability-hint").textContent;
STATE.mcp_targets = [{ client_id: "codex", display_name: "Codex",
  registration: "registered_this_vault", strict: true }];
STATE.profile_snapshot.profile.durability = "strict";
await click("btn-global-refresh");
out.found = hint();
STATE.profile_snapshot.profile.durability = "best-effort";
STATE.mcp_targets[0].strict = false;
await click("btn-global-refresh");
routes["/api/preferences"] = () => {
  STATE.profile_snapshot.profile.durability = "strict";
  return [200, { i18n: STATE.i18n, profile_snapshot: copy(STATE.profile_snapshot) }];
};
byId("sel-durability").value = "strict";
await click("btn-save-vault-cfg");
out.saved = hint();
routes["/api/mcp-setup"] = () => {
  STATE.mcp_targets[0].strict = true;
  return [200, { installed: [{ client_id: "codex", installed: true }] }];
};
await click("btn-mcp-configure");
out.done = hint();
""",
    )

    assert out["found"] == out["done"] == ""
    assert "configure them again" in out["saved"]


@needs_node
def test_a_failed_metrics_request_keeps_the_diagnosis(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
routes["/api/doctor"] = () => [200, { overall: "warn",
  checks: [{ name: "x", status: "warn", summary: "look here" }] }];
routes["/api/stats"] = () => [400, { error: "no metrics" }];
await loadDoctor();
try { await loadStats(); } catch (err) { out.failed = err.message; }
out.report = byId("doctor-checks").textContent;
""",
    )

    assert out["failed"] == "no metrics"
    assert "look here" in out["report"]


# -- the other side of the card and of the refusals ------------------------------


def test_the_runbook_vault_of_the_settings_decides_what_is_left_out(
    vaults: Vaults, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_state(vaults, tmp_path, "ok")
    _with_records(vaults, runbook_vault=str(vaults.vault))
    monkeypatch.setenv("DATACRON_RUNBOOK_VAULT", str(vaults.vault / "_runbooks"))
    reset_settings_cache()

    assert _view(vaults, tmp_path)["documents_excluded"] is True


def test_a_copy_without_the_history_is_said_to_be_one(vaults: Vaults, tmp_path: Path) -> None:
    _set_state(vaults, tmp_path, "ok")
    local, sent = tmp_path / "local", tmp_path / "sent"
    light = _record(sent, kind="destination", sequence=2, created=_ago(hours=1), history=False)
    _with_records(vaults, _record(local, kind="local", sequence=1, created=_ago(hours=1)), light)

    copy = _view(vaults, tmp_path)["last_copy"]
    # The copy with the history is the one named; the one without is said beside it.
    assert (copy["folder"], copy["only_local"], copy["light_folder"]) == (
        str(local),
        True,
        str(sent),
    )
    assert "without_history" not in copy

    _with_records(vaults, light)
    copy = _view(vaults, tmp_path)["last_copy"]
    assert (copy["folder"], copy["without_history"]) == (str(sent), True)
    assert "light_folder" not in copy


@needs_node
def test_the_card_words_a_copy_without_the_history(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const copy1 = { date: "2026-12-20T10:00:00+00:00", folder: "E:/Sent", only_local: false,
  without_history: true };
renderBackup({ state: "ok", last_copy: copy1 });
out.alone = byId("backup-last").textContent;
renderBackup({ state: "ok", last_copy: { date: copy1.date, folder: "C:/Local",
  only_local: true, light_folder: "E:/Sent" } });
out.both = byId("backup-last").textContent;
""",
    )

    assert out["alone"].endswith("in E:/Sent, without the change history.")
    assert out["both"].endswith(
        "on this computer, in C:/Local. A copy without the change history is also in E:/Sent."
    )


@pytest.mark.parametrize("field", ["vault_path", "memory_vault_path"])
def test_a_migration_refuses_the_personal_folder_in_plain_words(tmp_path: Path, field: str) -> None:
    profile = _profile(tmp_path, ui_language="en")
    folder = tmp_path / "notes"
    folder.mkdir()
    payload = {"vault_path": str(folder), "memory_vault_path": str(tmp_path / "memory")}
    payload[field] = str(Path.home())

    with pytest.raises(CompanionRefusalError) as refused:
        asyncio.run(run_companion_migration(payload, profile_path=profile))

    assert (refused.value.code, refused.value.field) == ("home_folder", field)
    assert str(refused.value).startswith("This is your whole personal folder.")


# -- found by using the panel in a browser ----------------------------------------


@pytest.mark.parametrize("held", ["strict", "best-effort", None])
def test_the_state_says_which_entries_are_strict_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str | None
) -> None:
    vault, profile = _vault_profile(tmp_path)
    env = {"DATACRON_VAULT_ROOT": str(vault)}
    if held is not None:
        env["DATACRON_DURABILITY"] = held
    # The assistants are the ones this test creates, whatever the computer has installed.
    monkeypatch.setattr(mcp_clients, "shutil", SimpleNamespace(which=lambda _name: None))
    entry = {"mcpServers": {"datacron": {"command": "datacron-mcp", "args": [], "env": env}}}
    for folder in (Path.home(), vault):
        for config in (folder / ".cursor" / "mcp.json", folder / ".gemini" / "settings.json"):
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(json.dumps(entry), encoding="utf-8")

    targets = asyncio.run(get_companion_state(profile))["mcp_targets"]

    assert {(target["client_id"], target["scope"]) for target in targets} == {
        (client, scope) for client in ("cursor", "gemini-cli") for scope in ("user", "project")
    }
    assert {target["strict"] for target in targets} == {held == "strict"}


@needs_node
def test_the_durability_hint_follows_the_entries_not_the_page(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const hint = () => byId("durability-hint").textContent;
const entry = (name, strict) =>
  ({ client_id: name, display_name: name, registration: "registered_this_vault", strict });
// Just loaded: Strict is saved, one assistant of two was configured with it.
STATE.profile_snapshot.profile.durability = "strict";
STATE.mcp_targets = [entry("codex", true), entry("cursor", false)];
await click("btn-global-refresh");
out.partly = hint();
STATE.mcp_targets = [entry("codex", true), entry("cursor", true)];
await click("btn-global-refresh");
out.all = hint();
""",
    )

    assert "configure them again" in out["partly"]
    assert out["all"] == ""


@pytest.mark.parametrize("state", ["ok", "waiting"])
def test_the_card_says_when_the_archive_is_no_longer_there(
    vaults: Vaults, tmp_path: Path, state: str
) -> None:
    _set_state(vaults, tmp_path, state)
    sent = tmp_path / "earlier"
    record = _record(sent, kind="destination", sequence=1, created=_ago(hours=1))
    _with_records(vaults, record)
    present = _view(vaults, tmp_path)
    record.path.unlink()
    gone = _view(vaults, tmp_path)

    assert present["last_copy"]["folder"] == str(sent)
    assert "missing" not in present["last_copy"]
    assert gone["last_copy"]["missing"] is True
    assert present["new_destination"] is True


def test_a_local_copy_that_exists_is_named_when_the_sent_one_is_gone(
    vaults: Vaults, tmp_path: Path
) -> None:
    _set_state(vaults, tmp_path, "ok")
    local, sent = tmp_path / "local", tmp_path / "sent"
    kept = _record(local, kind="local", sequence=1, created=_ago(hours=1))
    lost = _record(sent, kind="destination", sequence=2, created=_ago(hours=1))
    _with_records(vaults, kept, lost)
    lost.path.unlink()

    copy = _view(vaults, tmp_path)["last_copy"]

    assert (copy["folder"], copy["only_local"]) == (str(local), True)
    assert "missing" not in copy


@needs_node
def test_the_card_words_a_new_destination_and_a_lost_copy(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
const copy1 = { date: "2026-12-20T10:00:00+00:00", folder: "E:/Old", only_local: false };
renderBackup({ state: "waiting", new_destination: true, last_copy: copy1 });
out.moved = [byId("backup-status").textContent, byId("backup-last").textContent];
renderBackup({ state: "ok", last_copy: Object.assign({ missing: true }, copy1) });
out.lost = [byId("backup-badge").textContent, byId("backup-badge").className,
  byId("backup-last").textContent];
renderBackup({ state: "incomplete", problems: 5,
  missing: { count: 5, paths: ["a.md", "b.md", "c.md", "d.md", "e.md"] } });
out.incomplete = byId("backup-status").textContent;
""",
    )

    assert out["moved"][0] == "Nothing has been written in the new destination yet."
    assert "in E:/Old." in out["moved"][1]
    assert out["lost"][:2] == ["Copy not found", "badge badge-warn"]
    assert out["lost"][2].endswith("written in E:/Old, but it cannot be found now.")
    assert out["incomplete"].endswith("Missing: a.md, b.md, c.md and 2 more.")


def test_an_incomplete_backup_names_the_missing_files(vaults: Vaults, tmp_path: Path) -> None:
    _set_state(vaults, tmp_path, "incomplete")
    record = _record(tmp_path / "sent", kind="destination", sequence=3, complete=False, problems=1)
    with zipfile.ZipFile(record.path, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {"problems": [{"role": "vault", "path": "held.md", "reason": "unreadable"}]}
            ),
        )
    _with_records(vaults, record)

    assert _view(vaults, tmp_path)["missing"] == {"count": 1, "paths": ["vault/held.md"]}


def test_the_card_gives_the_whole_command_for_the_own_notes(vaults: Vaults, tmp_path: Path) -> None:
    _set_state(vaults, tmp_path, "ok")

    command = _view(vaults, tmp_path)["docs_command"]

    assert command == (
        f"datacron backup configure --vault '{vaults.vault}' "
        f"--memory-vault '{vaults.base}' --include-docs"
    )


@pytest.mark.parametrize("state", ["none", "ok"])
def test_no_command_is_offered_while_a_folder_is_gone(
    vaults: Vaults, tmp_path: Path, state: str
) -> None:
    _set_state(vaults, tmp_path, state)
    profile = _companion_profile(vaults, tmp_path)
    vaults.base.rename(tmp_path / "moved-away")

    view = asyncio.run(get_companion_state(profile))["backup"]

    assert "command" not in view
    assert "docs_command" not in view
    assert view.get("command_hidden", False) is (state == "none")


@needs_node
def test_a_hidden_command_hides_the_run_button_and_is_announced(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        """
renderBackup({ state: "none", command_hidden: true });
out.text = byId("backup-status").textContent;
out.run = byId("btn-backup-run").hidden;
""",
    )

    assert out["text"].endswith("will be shown once the folder is found.")
    assert out["run"] is True


@needs_node
@pytest.mark.parametrize("action", ["language", "refresh"])
def test_the_result_line_of_a_backup_does_not_outlive_the_card(tmp_path: Path, action: str) -> None:
    out = _run_page(
        tmp_path,
        f"""
routes["/api/preferences"] = () => [200, {{ i18n: copy(STATE.i18n),
  profile_snapshot: copy(STATE.profile_snapshot) }}];
byId("backup-result").textContent = "Backup written.";
if ("{action}" === "language") {{
  byId("lang-select").listeners.change.forEach((fn) => fn());
  await settle();
}} else {{
  await click("btn-global-refresh");
}}
out.result = byId("backup-result").textContent;
""",
    )

    assert out["result"] == ""


def test_an_index_update_on_a_broken_vault_config_names_the_file(tmp_path: Path) -> None:
    vault, profile = _vault_profile(tmp_path)
    (vault / ".datacron" / "VAULT.yaml").write_text("folders: [unclosed", encoding="utf-8")

    with pytest.raises(CompanionRefusalError) as refused:
        asyncio.run(run_companion_sync({}, profile_path=profile))

    assert refused.value.code == "vault_config_invalid"
    assert "VAULT.yaml" in str(refused.value)


@needs_node
def test_a_broken_vault_config_after_a_save_is_a_warning_of_two_sentences(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
routes["/api/sync"] = () => [400, { error: "VAULT.yaml is invalid", code: "vault_config_invalid" }];
await click("btn-save-topology");
out.error = byId("status-error").textContent;
out.kind = byId("status-error").getAttribute("data-kind");
""",
    )

    assert out["kind"] == "warn"
    assert out["error"].startswith(
        "Warning: Folder saved. The index was not updated: VAULT.yaml is invalid. "
        "Claude Code still uses the previous folder."
    )


@needs_node
def test_every_assistant_elsewhere_is_named_and_keeps_the_badge_orange(tmp_path: Path) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
// Claude Desktop was already on an older folder before this change.
const older = entry("registered_other_vault", "Claude Desktop", "d");
STATE.mcp_targets.push(older);
moved.mcp_targets.push(older);
await click("btn-global-refresh");
await click("btn-save-topology");
out.line = byId("mcp-assistants-text").textContent;
out.status = byId("status-message").textContent;
out.badge = byId("home-status-badge").className;
""",
    )

    for said in (out["line"], out["status"]):
        assert "Claude Code still uses the previous folder." in said
        assert "Claude Desktop uses other folders than this panel." in said
    assert out["badge"] == "badge badge-warn"


@needs_node
def test_an_accepted_save_is_the_reference_when_the_page_cannot_be_reloaded(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _MOVE_JS
        + """
routes["/api/topology"] = () => [500, { error: "Saved, not reloaded.",
  code: "saved_reload_failed" }];
await click("btn-save-topology");
out.unsaved = byId("topology-unsaved").hidden;
out.locked = byId("btn-sync-inc").disabled;
out.kind = byId("status-error").getAttribute("data-kind");
window.asked = [];
await click("btn-global-refresh");
out.asked = window.asked.length;
""",
    )

    assert out == {"unsaved": True, "locked": False, "kind": "warn", "asked": 0}


@needs_node
def test_a_missing_folder_locks_the_lists_and_moves_the_focus_to_the_notice(
    tmp_path: Path,
) -> None:
    out = _run_page(
        tmp_path,
        _GONE_JS
        + """
let focused = "";
byId("btn-folder-recheck").focus = () => { focused = "recheck"; };
document.activeElement = byId("home-cta-sync");
await click("home-cta-sync");
out.focused = focused;
out.lists = ["sel-durability"].map((id) => byId(id).disabled);
""",
    )

    assert out == {"focused": "recheck", "lists": [True]}
    assert "sel-timeout" not in render_companion_html(
        "tok", i18n=companion_i18n_bundle("en"), lang="en"
    )


@pytest.mark.parametrize("locale", ["en", "fr"])
@pytest.mark.parametrize("form", ["one", "other"])
def test_a_note_with_invalid_content_comes_with_what_to_do(locale: str, form: str) -> None:
    said = t(f"companion.vaults.sync_undecodable_{form}", locale=locale, count=2, names="a.md")

    assert "UTF-8" in said.split("a.md")[1]
