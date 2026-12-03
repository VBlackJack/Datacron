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
"""Unit and CLI tests for ``datacron doctor``."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from datacron import setup_wizard
from datacron.bootstrap import initialize_vault
from datacron.cli import app
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.paths import sidecar_index_db, sidecar_vault_config
from datacron.core.policy import ENV_POLICY_FILE
from datacron.doctor import run_doctor
from datacron.indexing.fts5_store import SQLiteFTS5Store
from datacron.installers.mcp_clients import ClientTarget


async def _touch_index(db_path: Path) -> None:
    store = SQLiteFTS5Store()
    await store.open(db_path)
    await store.close()


def _snapshot(root: Path) -> dict[str, tuple[int, bytes]]:
    return {
        path.relative_to(root).as_posix(): (path.stat().st_mtime_ns, path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_doctor_reports_healthy_initialized_vault(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    (vault / "hello.md").write_text(
        "---\nid: 01J00000000000000000000011\ntitle: Hello\n---\n# Hello\n",
        encoding="utf-8",
    )
    asyncio.run(_touch_index(sidecar_index_db(vault)))
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[vault])

    report = run_doctor(vault, settings=settings, clients=())
    payload = report.to_dict()

    assert payload["vault_root"] == str(vault.resolve())
    checks = {row["name"]: row for row in payload["checks"]}
    assert checks["vault_directory"]["status"] == "ok"
    assert checks["vault_config"]["status"] == "ok"
    assert checks["search_index"]["status"] == "ok"
    assert checks["write_boundary"]["status"] == "ok"
    assert checks["health_scan"]["status"] == "ok"


def test_doctor_is_strictly_read_only_on_zero_convention_vault(tmp_path: Path) -> None:
    vault = tmp_path / "plain"
    vault.mkdir()
    (vault / "note.md").write_text("# Uninitialized\n", encoding="utf-8")
    before = _snapshot(vault)

    runner = CliRunner()
    result = runner.invoke(app, ["doctor", "--vault", str(vault), "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    checks = {row["name"]: row for row in payload["checks"]}
    assert checks["vault_config"]["status"] == "warn"
    assert checks["search_index"]["status"] == "warn"
    assert not (vault / ".datacron").exists()
    assert _snapshot(vault) == before


def test_doctor_exits_one_on_corrupt_config_or_missing_vault(tmp_path: Path) -> None:
    runner = CliRunner()
    missing = runner.invoke(app, ["doctor", "--vault", str(tmp_path / "missing"), "--json"])
    assert missing.exit_code == 1
    assert json.loads(missing.stdout)["overall"] == "error"

    vault = tmp_path / "corrupt"
    initialize_vault(vault)
    sidecar_vault_config(vault).write_text("vault_id: [broken", encoding="utf-8")
    broken = runner.invoke(app, ["doctor", "--vault", str(vault), "--json"])
    assert broken.exit_code == 1
    payload = json.loads(broken.stdout)
    assert payload["overall"] == "error"
    checks = {row["name"]: row for row in payload["checks"]}
    assert checks["vault_config"]["status"] == "error"


def test_doctor_support_bundle_anonymizes_paths_and_excludes_note_content(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "sensitive-corp-vault"
    initialize_vault(vault)
    note_marker_text = "PRIVATE_NOTE_MARKER_CONTENT_12345"
    (vault / "note.md").write_text(
        f"---\nid: 01J00000000000000000000099\ntitle: Note\n---\n# Note\n\n{note_marker_text}\n",
        encoding="utf-8",
    )
    bundle_file = tmp_path / "support-bundle.json"

    runner = CliRunner()
    res = runner.invoke(
        app,
        ["doctor", "--vault", str(vault), "--support-bundle", str(bundle_file)],
    )
    assert res.exit_code == 0, res.output
    assert bundle_file.is_file()

    raw_json = bundle_file.read_text(encoding="utf-8")
    assert "sensitive-corp-vault" not in raw_json
    assert note_marker_text not in raw_json

    payload = json.loads(raw_json)
    assert payload["schema"] == "datacron-support-bundle-v1"
    assert payload["doctor"]["vault_root"].startswith("<path:")
    assert payload["stats"]["vault_root"].startswith("<path:")
    assert payload["stats"]["total_notes"] == 1


def test_doctor_support_bundle_anonymizes_policy_extra_vaults_and_actors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datacron.core.config import Settings, reset_settings_cache
    from datacron.core.operation_log import OperationJournal, OperationRecord
    from datacron.core.policy import ENV_POLICY_FILE
    from datacron.doctor import build_support_bundle

    vault = tmp_path / "main-vault"
    extra_vault = tmp_path / "corp-secret-extra-vault"
    initialize_vault(vault)
    extra_vault.mkdir()
    (extra_vault / "doc.md").write_text("# Doc\n", encoding="utf-8")

    OperationJournal(vault, retention_days=30, history_mode="full").append_record(
        OperationRecord(
            operation_id="01J5OP00000000000000000077",
            timestamp="2026-10-10T09:00:00+00:00",
            op="create",
            tool="remember",
            note_id="01J5S000000000000000000077",
            rel_path="_memory/facts/n.md",
            before_hash=None,
            after_hash="a" * 64,
            actor="secret-corp-username",
            parameters={},
            history_stored=False,
        )
    )

    policy_file = tmp_path / "corp-secret-policy-dir" / "policy.yaml"
    policy_file.parent.mkdir()
    policy_file.write_text("policy_version: 1\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy_file))
    reset_settings_cache()
    try:
        settings = Settings(
            vault_root=vault,
            read_paths=[vault, extra_vault],
            extra_read_vaults={"corpdocs": extra_vault},
        )
        bundle = build_support_bundle(vault, settings=settings, clients=())
    finally:
        reset_settings_cache()

    dumped = json.dumps(bundle)
    assert "corp-secret-policy-dir" not in dumped
    assert "corp-secret-extra-vault" not in dumped
    assert "secret-corp-username" not in dumped
    actor_map = bundle["stats"]["audit"]["operations_by_actor"]
    assert all(str(k).startswith("<actor:") for k in actor_map)


def test_doctor_localizes_french_and_reports_invalid_policy_under_cli_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datacron.core.config import reset_settings_cache
    from datacron.core.policy import ENV_POLICY_FILE
    from datacron.doctor import build_support_bundle

    vault = tmp_path / "vault"
    initialize_vault(vault)
    fr_report = run_doctor(vault, locale="fr", clients=())
    fr_checks = {row.name: row for row in fr_report.checks}
    assert "VAULT.yaml" in fr_checks["vault_config"].summary
    assert "proprement" in fr_checks["vault_config"].summary

    runbook_dir = vault / "Team-Runbooks"
    runbook_dir.mkdir()
    settings = Settings(
        vault_root=vault,
        read_paths=[vault],
        write_paths=[vault],
        runbook_vault=runbook_dir,
    )
    bundle = build_support_bundle(vault, settings=settings, clients=())
    wb_details = {row["name"]: row for row in bundle["doctor"]["checks"]}["write_boundary"][
        "details"
    ]
    assert wb_details["runbook_folder"].startswith("<path:")

    bad_policy = tmp_path / "bad_policy.yaml"
    bad_policy.write_text("policy_version: 99\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(bad_policy))
    reset_settings_cache()
    try:
        runner = CliRunner()
        res = runner.invoke(app, ["doctor", "--vault", str(vault), "--json"])
        assert res.exit_code == 1
        payload = json.loads(res.stdout)
        checks = {row["name"]: row for row in payload["checks"]}
        assert checks["system_policy"]["status"] == "error"
    finally:
        reset_settings_cache()


def test_support_bundle_scrubs_trailing_paths_in_doctor_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datacron.core.config import reset_settings_cache
    from datacron.doctor import build_support_bundle

    vault = tmp_path / "vault"
    extra = tmp_path / "secret-extra-mount"
    initialize_vault(vault)
    extra.mkdir()
    monkeypatch.setenv("DATACRON_WRITE_PATHS", str(vault))
    reset_settings_cache()
    try:
        settings = Settings(
            vault_root=vault,
            read_paths=[vault, extra],
            write_paths=[vault],
            extra_read_vaults={"secretcorp": extra},
        )
        bundle = build_support_bundle(vault, settings=settings, clients=())
    finally:
        reset_settings_cache()

    dumped = json.dumps(bundle)
    assert "secret-extra-mount" not in dumped
    assert "secretcorp" not in dumped


@pytest.mark.parametrize(
    ("raw_path", "username"),
    [
        (r"C:\Users\jdoe\Vault\x.md", "jdoe"),
        (r"c:\users\JDoe\Vault\x.md", "jdoe"),
        ("/home/jdoe/Vault/x.md", "jdoe"),
        ("/Users/jdoe/Vault/x.md", "jdoe"),
    ],
)
def test_support_bundle_scrubs_repr_escaped_oserror_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_path: str,
    username: str,
) -> None:
    import dataclasses

    import datacron.doctor as doctor_module

    vault = tmp_path / "vault"
    initialize_vault(vault)
    fake_home = tmp_path / "Users" / "fakehome"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))
    leaked = str(PermissionError(13, "Permission denied", raw_path))
    assert "jdoe" in leaked.casefold()
    home_leak = str(PermissionError(13, "Permission denied", str(fake_home / "n.md")))
    original = doctor_module.run_doctor_async

    async def inject(*args: Any, **kwargs: Any) -> doctor_module.DoctorReport:
        report = await original(*args, **kwargs)
        extra = doctor_module.DoctorCheck(
            name="injected", status="error", summary=leaked, remediation=home_leak
        )
        return dataclasses.replace(report, checks=(*report.checks, extra))

    monkeypatch.setattr(doctor_module, "run_doctor_async", inject)

    bundle = doctor_module.build_support_bundle(vault, settings=Settings(vault_root=vault))

    dumped = json.dumps(bundle)
    assert username not in dumped.casefold()
    assert "fakehome" not in dumped
    injected = next(c for c in bundle["doctor"]["checks"] if c["name"] == "injected")
    assert "Vault" not in injected["summary"]
    assert "x.md" not in dumped


def _bundle_with_injected_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    username: str,
    summary: str,
) -> dict[str, Any]:
    import dataclasses

    import datacron.doctor as doctor_module

    vault = tmp_path / "vault"
    initialize_vault(vault)
    fake_home = tmp_path / "homes" / username
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))
    original = doctor_module.run_doctor_async

    async def inject(*args: Any, **kwargs: Any) -> doctor_module.DoctorReport:
        report = await original(*args, **kwargs)
        extra = doctor_module.DoctorCheck(name="injected", status="error", summary=summary)
        return dataclasses.replace(report, checks=(*report.checks, extra))

    monkeypatch.setattr(doctor_module, "run_doctor_async", inject)
    return doctor_module.build_support_bundle(vault, settings=Settings(vault_root=vault))


def _injected_summary(bundle: dict[str, Any]) -> str:
    check = next(c for c in bundle["doctor"]["checks"] if c["name"] == "injected")
    return str(check["summary"])


def test_support_bundle_generic_username_keeps_english_word_but_scrubs_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = r"user cannot read C:\Users\User\Vault\x.md; Users group missing"
    bundle = _bundle_with_injected_check(tmp_path, monkeypatch, username="User", summary=summary)
    text = _injected_summary(bundle)
    assert text.startswith("user cannot read ")
    assert "Users group missing" in text
    assert "Vault" not in text
    assert "x.md" not in text


def test_support_bundle_username_data_keeps_schema_identifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle_with_injected_check(tmp_path, monkeypatch, username="data", summary="plain")
    assert bundle["schema"] == "datacron-support-bundle-v1"


def test_support_bundle_username_dev_keeps_longer_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle_with_injected_check(
        tmp_path, monkeypatch, username="dev", summary="device busy"
    )
    assert _injected_summary(bundle) == "device busy"


def test_support_bundle_hex_username_keeps_inserted_digest_tags() -> None:
    from datacron.doctor import _new_pseudonymizer, _scrub_roots

    scrubbed = _scrub_roots(
        "see <path:cafe1234abcd> and <home> at cafe", [], _new_pseudonymizer(), username="cafe"
    )
    assert "<path:cafe1234abcd>" in scrubbed
    assert "<home>" in scrubbed
    assert scrubbed.endswith("at <user>")


def test_support_bundle_distinctive_username_scrubbed_outside_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle_with_injected_check(
        tmp_path, monkeypatch, username="jdoe", summary="owner jdoe denied"
    )
    assert _injected_summary(bundle) == "owner <user> denied"


def _register_cursor_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    """Route client discovery to one temp Cursor config holding a Datacron entry."""
    config = tmp_path / "client" / "mcp.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps({"mcpServers": {"datacron": {"command": "x", "args": [], "env": env}}}),
        encoding="utf-8",
    )
    target = ClientTarget("cursor", "Cursor", "user", config, "json-mcpservers")
    monkeypatch.setattr(setup_wizard, "discover_targets", lambda **_: [target])


def _write_boundary(vault: Path) -> dict[str, Any]:
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[])
    checks = {row.name: row for row in run_doctor(vault, settings=settings).checks}
    return checks["write_boundary"].to_dict()


def test_doctor_write_boundary_reads_the_registered_client_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    memory = vault.resolve() / "_memory"
    _register_cursor_entry(
        tmp_path,
        monkeypatch,
        {"DATACRON_VAULT_ROOT": str(vault.resolve()), "DATACRON_WRITE_PATHS": str(memory)},
    )

    check = _write_boundary(vault)

    assert check["status"] == "ok"
    assert check["details"]["source"] == "client_config"
    assert check["details"]["write_paths"] == [str(memory)]
    assert check["details"]["clients"] == ["cursor"]


def test_doctor_write_boundary_reports_read_only_client_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    _register_cursor_entry(
        tmp_path,
        monkeypatch,
        {"DATACRON_VAULT_ROOT": str(vault.resolve()), "DATACRON_READ_ONLY": "true"},
    )

    check = _write_boundary(vault)

    assert check["status"] == "ok"
    assert check["details"]["read_only"] is True
    assert check["details"]["source"] == "client_config"


@pytest.mark.parametrize("foreign", ["other_vault", "outside_path"])
def test_doctor_write_boundary_ignores_foreign_or_unconfined_client_entries(
    foreign: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    other = tmp_path / "other"
    other.mkdir()
    env = (
        {"DATACRON_VAULT_ROOT": str(other.resolve()), "DATACRON_WRITE_PATHS": str(other)}
        if foreign == "other_vault"
        else {"DATACRON_VAULT_ROOT": str(vault.resolve()), "DATACRON_WRITE_PATHS": str(other)}
    )
    _register_cursor_entry(tmp_path, monkeypatch, env)

    check = _write_boundary(vault)

    assert check["status"] == "warn"
    assert check["details"]["write_paths"] == []


def test_doctor_write_boundary_skips_client_configs_when_no_client_is_inspected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)

    def forbidden(**_kwargs: object) -> list[object]:
        raise AssertionError("clients=() must not read client configs")

    monkeypatch.setattr(setup_wizard, "discover_targets", forbidden)
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[])

    checks = {row.name: row for row in run_doctor(vault, settings=settings, clients=()).checks}

    assert checks["write_boundary"].status == "warn"


def test_doctor_write_boundary_ignores_client_paths_outside_the_policy_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    allowed = vault.resolve() / "_drafts"
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        f"policy_version: 1\nallowed_write_roots:\n  - {allowed.as_posix()}\n", encoding="utf-8"
    )
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))
    reset_settings_cache()
    _register_cursor_entry(
        tmp_path,
        monkeypatch,
        {
            "DATACRON_VAULT_ROOT": str(vault.resolve()),
            "DATACRON_WRITE_PATHS": str(vault.resolve() / "_memory"),
        },
    )
    try:
        check = _write_boundary(vault)
    finally:
        reset_settings_cache()

    assert check["status"] == "warn"


def test_doctor_write_boundary_survives_an_unresolvable_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)

    def no_home(**_kwargs: object) -> list[object]:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(setup_wizard, "discover_targets", no_home)

    check = _write_boundary(vault)

    assert check["status"] == "warn"


def _salt_bundle(vault: Path) -> dict[str, Any]:
    from datacron.doctor import build_support_bundle

    return build_support_bundle(vault, settings=Settings(vault_root=vault), clients=())


def test_support_bundle_tags_differ_between_two_bundles(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)

    first = _salt_bundle(vault)
    second = _salt_bundle(vault)

    first_tag = first["doctor"]["vault_root"]
    second_tag = second["doctor"]["vault_root"]
    assert first_tag.startswith("<path:")
    assert second_tag.startswith("<path:")
    assert first_tag != second_tag


def test_support_bundle_tags_are_stable_inside_one_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses

    import datacron.doctor as doctor_module
    from datacron.core.operation_log import OperationJournal, OperationRecord

    vault = tmp_path / "vault"
    initialize_vault(vault)
    for index in range(2):
        OperationJournal(vault, retention_days=30, history_mode="full").append_record(
            OperationRecord(
                operation_id=f"01J5OP0000000000000000008{index}",
                timestamp="2026-10-10T09:00:00+00:00",
                op="create",
                tool="remember",
                note_id=f"01J5S00000000000000000008{index}",
                rel_path="_memory/facts/n.md",
                before_hash=None,
                after_hash="a" * 64,
                actor="stable-actor",
                parameters={},
                history_stored=False,
            )
        )
    original = doctor_module.run_doctor_async
    outside_policy = str(tmp_path / "elsewhere" / "policy.yaml")

    async def inject(*args: Any, **kwargs: Any) -> doctor_module.DoctorReport:
        report = await original(*args, **kwargs)
        extra = doctor_module.DoctorCheck(
            name="injected",
            status="error",
            summary=f"cannot open {report.vault_root}/a.md and {outside_policy}",
            details={"policy_path": outside_policy},
        )
        return dataclasses.replace(report, checks=(*report.checks, extra))

    monkeypatch.setattr(doctor_module, "run_doctor_async", inject)
    bundle = _salt_bundle(vault)

    doctor_tag = bundle["doctor"]["vault_root"]
    assert doctor_tag.startswith("<path:")
    assert bundle["stats"]["vault_root"] == doctor_tag
    injected = next(c for c in bundle["doctor"]["checks"] if c["name"] == "injected")
    assert injected["summary"].startswith("cannot open ")
    policy_tag = injected["details"]["policy_path"]
    assert policy_tag.startswith("<path:")
    assert injected["summary"].endswith(f"and {policy_tag}")
    actors = bundle["stats"]["audit"]["operations_by_actor"]
    assert len(actors) == 1
    actor_tag = next(iter(actors))
    assert actor_tag.startswith("<actor:")
    assert "stable-actor" not in json.dumps(bundle)


def test_support_bundle_actor_tag_is_shared_across_sections() -> None:
    from datacron.doctor import _anonymize_value, _Pseudonymizer

    pseudonymizer = _Pseudonymizer(bytes(range(32)))
    anonymized = _anonymize_value(
        {
            "first": {"operations_by_actor": {"stable-actor": 1}},
            "second": {"operations_by_actor": {"stable-actor": 2, "other": 3}},
        },
        replacements=[],
        pseudonymizer=pseudonymizer,
    )
    first = set(anonymized["first"]["operations_by_actor"])
    second = set(anonymized["second"]["operations_by_actor"])
    assert first <= second
    assert len(second) == 2


def test_support_bundle_text_tail_tag_ignores_separator_spelling() -> None:
    from datacron.doctor import _Pseudonymizer, _scrub_roots

    pseudonymizer = _Pseudonymizer(bytes(range(32)))
    replacements = [("/root/vault", "<vault>")]
    posix = _scrub_roots("cannot open '<vault>/Sub/a.md'", replacements, pseudonymizer)
    windows = _scrub_roots("cannot open '<vault>\\Sub\\a.md'", replacements, pseudonymizer)
    assert posix.split("/", 1)[-1] == windows.split("/", 1)[-1]
    assert "Sub" not in posix
    assert "Sub" not in windows


def test_support_bundle_pseudonymizes_the_vault_id(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    initialize_vault(vault)
    config_check = next(
        c
        for c in run_doctor(vault, settings=Settings(vault_root=vault)).checks
        if c.details.get("vault_id")
    )
    raw_id = str(config_check.details["vault_id"])

    first = _salt_bundle(vault)
    second = _salt_bundle(vault)

    assert raw_id not in json.dumps(first)
    assert raw_id not in json.dumps(second)

    def tag(bundle: dict[str, Any]) -> str:
        found = next(c for c in bundle["doctor"]["checks"] if "vault_id" in c["details"])
        return str(found["details"]["vault_id"])

    assert tag(first).startswith("<vault_id:")
    assert tag(first) != tag(second)


def test_support_bundle_never_exports_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64

    import datacron.doctor as doctor_module

    key = bytes(range(32))
    monkeypatch.setattr(
        doctor_module, "_new_pseudonymizer", lambda: doctor_module._Pseudonymizer(key)
    )
    vault = tmp_path / "vault"
    initialize_vault(vault)

    bundle = _salt_bundle(vault)

    dumped = json.dumps(bundle)
    assert key.hex() not in dumped
    assert base64.b64encode(key).decode("ascii") not in dumped
    assert base64.urlsafe_b64encode(key).decode("ascii") not in dumped
    assert bundle["pseudonymization"] == "hmac-sha256-per-bundle"
    assert bundle["doctor"]["vault_root"] == doctor_module._Pseudonymizer(key).path(
        str(vault.resolve())
    )
