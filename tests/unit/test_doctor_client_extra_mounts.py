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
"""``datacron doctor`` validates client runbook paths with the entry's own mounts."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.core.config import Settings
from datacron.core.paths import sidecar_vault_config
from datacron.doctor import (
    _new_pseudonymizer,
    _resolve_client_paths,
    _scrub_roots,
    build_support_bundle,
    run_doctor,
)
from datacron.installers.mcp_clients import ClientTarget
from datacron.setup_wizard import registered_client_entries

_ENV_MOUNTS = "DATACRON_EXTRA_READ_VAULTS"
_TEMPLATE: dict[str, Any] = {
    "language": "en",
    "readme": "README",
    "observation_label": "On site",
    "roles": {
        "troubleshooting": {
            "stem": "50-troubleshooting",
            "match": r"^\d{2}-troubleshooting$",
            "title": "Troubleshooting",
        },
    },
    "labels": {
        "symptom": "Symptom",
        "cause": "Cause",
        "fix": "Fix",
        "not_captured": "Not captured",
        "update": "Update",
        "placeholder": "Placeholder",
        "meaning": "Meaning",
        "value": "On site",
        "skeleton": "Not captured yet.",
        "readme_title": "{slug} runbook",
        "documents": "Documents",
    },
    "routing": {"error_fix": "troubleshooting"},
}


def _vault(tmp_path: Path, *, root: str = "CPDC") -> Path:
    """A single vault with a ``work`` domain under ``root`` (created only for ``CPDC``)."""
    vault = tmp_path / "vault"
    initialize_vault(vault)
    (vault / "CPDC").mkdir()
    config_path = sidecar_vault_config(vault, settings=Settings(vault_root=vault))
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    config["runbooks"] = {
        "templates": {"infra": _TEMPLATE},
        "domains": {"work": {"root": root, "directory_naming": "{slug}-runbook"}},
    }
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return vault.resolve()


def _mounts(**mounts: Path) -> str:
    return json.dumps({prefix: str(path) for prefix, path in mounts.items()})


def _register(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clients: Sequence[tuple[str, str, dict[str, str]]],
) -> None:
    targets: list[ClientTarget] = []
    for client_id, display_name, env in clients:
        config = tmp_path / "clients" / client_id / "mcp.json"
        config.parent.mkdir(parents=True)
        config.write_text(
            json.dumps({"mcpServers": {"datacron": {"command": "x", "args": [], "env": env}}}),
            encoding="utf-8",
        )
        targets.append(ClientTarget(client_id, display_name, "user", config, "json-mcpservers"))
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: targets)


def _env(vault: Path, runbook_vault: Path | None, mounts: str | None = None) -> dict[str, str]:
    env = {"DATACRON_VAULT_ROOT": str(vault)}
    if runbook_vault is not None:
        env["DATACRON_RUNBOOK_VAULT"] = str(runbook_vault)
    if mounts is not None:
        env[_ENV_MOUNTS] = mounts
    return env


def _settings(vault: Path, **mounts: Path) -> Settings:
    return Settings(
        vault_root=vault, read_paths=[vault], write_paths=[], extra_read_vaults=dict(mounts)
    )


def _check(vault: Path, settings: Settings, **kwargs: Any) -> dict[str, Any]:
    report = run_doctor(vault, settings=settings, **kwargs)
    return {row.name: row for row in report.checks}["write_boundary"].to_dict()


def test_entry_mount_masks_the_borrowed_runbook_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(vault, vault / "CPDC", _mounts(CPDC=other)))],
    )

    check = _check(vault, _settings(vault))

    assert check["status"] == "error"
    assert "Cursor" in check["remediation"]
    assert "DATACRON_EXTRA_READ_VAULTS" in check["remediation"]


def test_entry_mount_replaces_the_shell_mount_that_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(vault, vault, _mounts(unrelated=other)))],
    )

    check = _check(vault, _settings(vault, CPDC=other))

    assert check["status"] == "ok"
    assert check["details"]["runbook_vault_source"] == "client_config"


def test_entry_without_mounts_keeps_borrowing_with_the_shell_mounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, vault))])

    check = _check(vault, _settings(vault, CPDC=other))

    assert check["status"] == "error"
    assert "DATACRON_EXTRA_READ_VAULTS" not in check["remediation"]
    assert check["details"]["runbook_vault_source"] == "client_config"


def test_entry_mounts_equal_to_the_shell_mounts_make_one_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    spelled = json.dumps({"B": str(two), "a": str(one)})
    _register(
        tmp_path,
        monkeypatch,
        [
            ("cursor", "Cursor", _env(vault, vault, spelled)),
            ("windsurf", "Windsurf", _env(vault, vault)),
        ],
    )
    entries = registered_client_entries(vault)

    paths = _resolve_client_paths(entries, _settings(vault), vault, None, {"A": one, "b": two})

    assert len(paths.pairs) == 1
    assert paths.pairs[0].extra_read_vaults is None
    assert paths.pairs[0].client_ids == ("cursor", "windsurf")


@pytest.mark.parametrize("kind", ["unparseable", "relative"])
def test_unreadable_entry_mounts_skip_the_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    vault = _vault(tmp_path)
    value = "not a mapping" if kind == "unparseable" else json.dumps({"CPDC": "relative/dir"})
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, vault, value))])
    entries = registered_client_entries(vault)

    assert entries is not None
    assert entries[0].extra_read_vaults_invalid is True
    assert _resolve_client_paths(entries, _settings(vault), vault, None, {}).pairs == ()
    check = _check(vault, _settings(vault))
    assert check["status"] == "error"
    assert "client_runbook_vaults" not in check["details"]


def test_two_entries_differing_by_mounts_make_two_pairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [
            ("cursor", "Good Client", _env(vault, vault, _mounts(unrelated=other))),
            ("windsurf", "Bad Client", _env(vault, vault, _mounts(CPDC=other))),
        ],
    )

    check = _check(vault, _settings(vault))

    assert check["status"] == "error"
    assert len(check["details"]["client_runbook_vaults"]) == 2
    assert "Bad Client" in check["remediation"]
    assert "Good Client" not in check["remediation"]


def test_mounts_alone_never_create_a_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, None, _mounts(CPDC=other)))])
    entries = registered_client_entries(vault)

    assert entries is not None
    assert entries[0].extra_read_vaults is not None
    assert _resolve_client_paths(entries, _settings(vault), vault, None, {}).pairs == ()


def test_support_bundle_redacts_the_entry_mounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "zz-secret-mount"
    other.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(vault, vault, _mounts(CPDC=other)))],
    )

    bundle = build_support_bundle(vault, settings=_settings(vault))

    dump = json.dumps(bundle)
    check = next(row for row in bundle["doctor"]["checks"] if row["name"] == "write_boundary")
    assert check["status"] == "error"
    assert "zz-secret-mount" not in dump
    assert "extra read vault 'CPDC'" not in dump
    assert "<extra_vault>" in check["summary"]


def test_mount_prefix_masks_without_regard_to_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(vault, vault, _mounts(cpdc=other)))],
    )

    check = _check(vault, _settings(vault))

    assert check["status"] == "error"
    assert "DATACRON_EXTRA_READ_VAULTS" in check["remediation"]


def test_unrelated_failure_keeps_its_own_remediation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path, root="missing-folder")
    other = tmp_path / "other"
    other.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [("cursor", "Cursor", _env(vault, vault, _mounts(unrelated=other)))],
    )

    check = _check(vault, _settings(vault))

    assert check["status"] == "error"
    assert "DATACRON_EXTRA_READ_VAULTS" not in check["remediation"]


def test_blank_entry_value_means_no_mounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, vault, ""))])
    entries = registered_client_entries(vault)

    assert entries is not None
    assert entries[0].extra_read_vaults == ()
    assert _check(vault, _settings(vault, CPDC=other))["status"] == "ok"


def test_entry_mount_equal_to_the_vault_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(tmp_path, monkeypatch, [("cursor", "Cursor", _env(vault, vault, _mounts(x=vault)))])
    entries = registered_client_entries(vault)

    assert entries is not None
    assert entries[0].extra_read_vaults == ()
    assert _check(vault, _settings(vault, CPDC=other))["status"] == "ok"


def test_entry_that_cannot_be_resolved_does_not_hide_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [
            ("cursor", "Cursor", _env(vault, vault, _mounts(a=other))),
            ("windsurf", "Windsurf", _env(vault, vault)),
        ],
    )

    def refuse(*_args: object, **_kwargs: object) -> dict[str, Path]:
        raise OSError("unresolvable")

    monkeypatch.setattr(setup_wizard, "effective_extra_read_vaults", refuse)

    entries = registered_client_entries(vault)

    assert entries is not None
    assert [entry.extra_read_vaults_invalid for entry in entries] == [True, False]


def test_two_failing_pairs_name_every_failing_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    _register(
        tmp_path,
        monkeypatch,
        [
            ("cursor", "First Client", _env(vault, vault, _mounts(CPDC=one))),
            ("windsurf", "Second Client", _env(vault, vault, _mounts(CPDC=two))),
        ],
    )

    check = _check(vault, _settings(vault))

    assert "First Client" in check["remediation"]
    assert "Second Client" in check["remediation"]


def test_scrub_hides_the_mount_phrase_whatever_its_case() -> None:
    text = "DATACRON_RUNBOOK_VAULT is masked by extra read vault 'CPDC'"

    cleaned = _scrub_roots(text, [], _new_pseudonymizer())

    assert "CPDC" not in cleaned
    assert "extra read vault '<extra_vault>'" in cleaned


def test_scrub_hides_a_mount_name_holding_an_apostrophe() -> None:
    single = _scrub_roots("masked by extra read vault 'CPDC'", [], _new_pseudonymizer())
    phrase = "masked by extra read vault " + '"' + "it's-Ops" + '"'
    double = _scrub_roots(phrase, [], _new_pseudonymizer())

    assert "CPDC" not in single
    assert "Ops" not in double
    assert "s-" not in double
    assert 'extra read vault "<extra_vault>"' in double
