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
from pathlib import Path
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
from datacron.companion.api import get_companion_state, run_companion_sync
from datacron.core.config import reset_settings_cache
from datacron.core.vault import FilesystemVaultReader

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
    return ArchiveRecord(**{**values, **changes})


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
    assert "Your other notes are not saved." in out["ok"]["scope"]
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
  i18n.home.backup_late = "La sauvegarde est en retard.";
  return [200, { i18n, profile_snapshot: copy(STATE.profile_snapshot) }];
};
byId("lang-select").value = "fr";
byId("lang-select").listeners.change.forEach((fn) => fn());
await settle();
out.text = byId("backup-status").textContent;
out.emptied = byId("backup-emptied").textContent;
""",
    )

    assert out == {"text": "La sauvegarde est en retard.", "emptied": "phrase neuve"}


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
