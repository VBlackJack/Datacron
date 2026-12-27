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
"""A read_only line in VAULT.yaml that protects nothing is said by doctor and the panel."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from datacron.companion.api import companion_i18n_bundle
from datacron.core.config import Settings, reset_settings_cache
from datacron.core.policy import ENV_POLICY_FILE
from datacron.doctor import run_doctor
from datacron.i18n import t

from .test_audit_20261221_companion import _run_page, needs_node


def _vault(root: Path, config: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if config is not None:
        (root / ".datacron").mkdir(exist_ok=True)
        (root / ".datacron" / "VAULT.yaml").write_text(config, encoding="utf-8")
    return root


def _config_check(vault: Path, **values: Any) -> dict[str, Any]:
    reset_settings_cache()
    settings = Settings(vault_root=vault, read_paths=[vault], write_paths=[], **values)
    report = run_doctor(vault, settings=settings, clients=(), locale="en")
    return next(row for row in report.to_dict()["checks"] if row["name"] == "vault_config")


@pytest.mark.parametrize("line", ["read_only: true\n", 'read_only: "yes"\n'])
def test_doctor_warns_of_a_read_only_line_that_protects_nothing(tmp_path: Path, line: str) -> None:
    check = _config_check(_vault(tmp_path / "vault", line))

    assert check["status"] == "warn"
    path = tmp_path.resolve() / "vault" / ".datacron" / "VAULT.yaml"
    assert check["summary"] == t("doctor_check.read_only_line_summary", locale="en", path=path)
    assert check["remediation"] == t("doctor_check.read_only_line_fix", locale="en")
    assert check["details"]["ineffective_read_only"] == str(path)


@pytest.mark.parametrize("line", ["read_only: false\n", "{}\n"])
def test_doctor_says_nothing_without_the_line(tmp_path: Path, line: str) -> None:
    check = _config_check(_vault(tmp_path / "vault", line))

    assert check["status"] == "ok"
    assert "ineffective_read_only" not in check["details"]


def test_doctor_says_nothing_when_the_real_switch_is_on(tmp_path: Path) -> None:
    check = _config_check(_vault(tmp_path / "vault", "read_only: true\n"), read_only=True)

    assert check["status"] == "ok"


def test_doctor_says_nothing_when_the_policy_forces_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text("policy_version: 1\nforce_read_only: true\n", encoding="utf-8")
    monkeypatch.setenv(ENV_POLICY_FILE, str(policy))

    check = _config_check(_vault(tmp_path / "vault", "read_only: true\n"))

    assert check["status"] == "ok"


@pytest.mark.parametrize("holder", ["docs", "memory"])
def test_doctor_looks_at_both_vaults(tmp_path: Path, holder: str) -> None:
    line = "read_only: true\n"
    docs = _vault(tmp_path / "docs", line if holder == "docs" else None)
    memory = _vault(tmp_path / "memory", line if holder == "memory" else None)
    reset_settings_cache()
    settings = Settings(
        vault_root=docs, memory_root=memory, read_paths=[docs, memory], write_paths=[]
    )

    report = run_doctor(docs, settings=settings, clients=(), locale="en")

    checks = {row["name"]: row for row in report.to_dict()["checks"]}
    assert checks["vault_config"]["status"] == "warn"
    held = {"docs": docs, "memory": memory}[holder].resolve() / ".datacron" / "VAULT.yaml"
    assert checks["vault_config"]["details"]["ineffective_read_only"] == str(held)


_BANNER: str = """
const line = byId("banner-read-only-ineffective");
const see = () => [byId("policy-banner").hidden, line.hidden,
  byId("banner-read-only-settings").hidden, byId("banner-policy-active").hidden,
  byId("btn-compact").disabled];
const before = see();
STATE.ineffective_read_only = "VAULT.yaml";
await click("btn-global-refresh");
out.before = before;
out.after = see();
activePage = { id: "tab-search" };
activateTab("search");
out.elsewhere = see();
"""


@needs_node
def test_the_banner_says_it_and_locks_nothing(tmp_path: Path) -> None:
    out = _run_page(tmp_path, _BANNER)

    assert out["before"][:2] == [True, True]
    assert out["after"][:4] == [False, False, True, True]
    assert out["after"][4] == out["before"][4]
    assert out["elsewhere"] == out["after"]


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_page_holds_the_sentence(language: str) -> None:
    words = companion_i18n_bundle(language)["app"]["banner_read_only_ineffective"]

    assert "{path}" in words
    assert "read_only" in words
