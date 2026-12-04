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
"""Runbook domains: config validation, root validation and the per-domain write boundary."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from datacron.core import runbook_scope
from datacron.core.config import RUNBOOK_DEFAULT_DOMAIN, RunbooksConfig
from datacron.core.runbook_scope import (
    RunbookScopeError,
    admit_runbook_write,
    resolve_runbook_domains,
    runbook_vault_folder,
)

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
    "labels": {"symptom": "Symptom"},
    "routing": {"error_fix": "troubleshooting"},
}
_WORK: dict[str, Any] = {"root": "CPDC", "directory_naming": "{slug}-runbook"}
_PERSONAL: dict[str, Any] = {"root": "projects", "members": ["datacron", "heimdall"]}


def _block(**overrides: Any) -> dict[str, Any]:
    block: dict[str, Any] = {"templates": {"infra": copy.deepcopy(_TEMPLATE)}}
    block.update(overrides)
    return block


def _domains(**extra: Any) -> dict[str, Any]:
    return _block(domains={"work": dict(_WORK), "personal": dict(_PERSONAL), **extra})


def _config(**overrides: Any) -> RunbooksConfig:
    return RunbooksConfig.model_validate(_domains(**overrides))


def _refused(block: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ValidationError) as caught:
        RunbooksConfig.model_validate(block)
    assert fragment in str(caught.value)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    (root / "CPDC" / "mail-runbook").mkdir(parents=True)
    (root / "projects" / "datacron").mkdir(parents=True)
    (root / "projects" / "skills-rework").mkdir(parents=True)
    return root


def _admit(vault: Path, rel_path: str, *, domain: str | None = None, **block: Any) -> Any:
    return admit_runbook_write(
        rel_path,
        vault_root=vault,
        runbook_vault=vault,
        runbooks=RunbooksConfig.model_validate(_domains(**block)),
        domain=domain,
    )


# --- config ------------------------------------------------------------------


def test_without_domains_there_is_one_implicit_domain_over_the_runbook_vault() -> None:
    config = RunbooksConfig.model_validate(_block(assignments={"mail": "infra"}))

    specs = config.domain_specs()

    assert list(specs) == [RUNBOOK_DEFAULT_DOMAIN]
    assert specs[RUNBOOK_DEFAULT_DOMAIN].root == ""
    assert specs[RUNBOOK_DEFAULT_DOMAIN].directory_naming == "{slug}-runbook"
    assert specs[RUNBOOK_DEFAULT_DOMAIN].assignments == {"mail": "infra"}


def test_domains_load_with_naming_and_members() -> None:
    specs = _config().domain_specs()

    assert specs["work"].directory_slug("mail-runbook") == "mail"
    assert specs["work"].directory_slug("projects") is None
    assert specs["personal"].directory_slug("datacron") == "datacron"
    assert specs["personal"].directory_slug("skills-rework") is None
    assert specs["personal"].directory_slug("DataCron", fold_case=True) == "datacron"
    assert specs["personal"].directory_slug("DataCron") is None


@pytest.mark.parametrize(
    "field",
    ["directory_naming", "default_template", "assignments", "protected_paths"],
)
def test_a_top_level_domain_field_beside_domains_is_refused(field: str) -> None:
    values: dict[str, Any] = {
        "directory_naming": "{slug}-book",
        "default_template": "infra",
        "assignments": {},
        "protected_paths": ["secret"],
    }

    block = _domains()
    block[field] = values[field]
    _refused(block, "must be set inside each domain")


def test_a_domain_declares_exactly_one_membership_rule() -> None:
    _refused(
        _block(domains={"both": {"root": "a", "directory_naming": "{slug}-x", "members": ["b"]}}),
        "exactly one of directory_naming and members",
    )
    _refused(_block(domains={"neither": {"root": "a"}}), "exactly one of directory_naming")


@pytest.mark.parametrize("naming", ["{slug}", "runbook", "{slug}-{slug}"])
def test_a_domain_naming_needs_a_literal_part_and_one_slug(naming: str) -> None:
    _refused(_block(domains={"d": {"root": "a", "directory_naming": naming}}), "directory_naming")


@pytest.mark.parametrize(
    "members",
    [[], ["a", "A"], ["a/b"], [".."], [".git"], ["confluence-source"], [""], "a"],
)
def test_domain_members_are_non_empty_unique_single_folder_names(members: Any) -> None:
    _refused(_block(domains={"d": {"root": "a", "members": members}}), "member")


@pytest.mark.parametrize("root", ["", "/abs", "C:/abs", "../up", "a/../b", "./a"])
def test_a_domain_root_is_a_plain_relative_path(root: str) -> None:
    _refused(_block(domains={"d": {"root": root, "members": ["a"]}}), "root")


def test_a_domain_root_is_normalized() -> None:
    block = _block(domains={"d": {"root": "work\\sub/", "members": ["a"]}})

    assert RunbooksConfig.model_validate(block).domain_specs()["d"].root == "work/sub"


def test_a_domain_name_follows_the_runbook_name_pattern() -> None:
    _refused(_block(domains={"Bad-Name": dict(_WORK)}), "runbook domain name")
    _refused(_block(domains={}), "non-empty mapping")


def test_domain_templates_must_be_declared() -> None:
    _refused(
        _block(domains={"d": {**_WORK, "default_template": "ghost"}}),
        "undeclared template",
    )
    _refused(
        _block(domains={"d": {**_WORK, "assignments": {"mail": "ghost"}}}),
        "undeclared template",
    )


def test_a_domain_default_template_is_required_with_several_templates() -> None:
    block = _domains()
    block["templates"]["other"] = copy.deepcopy(_TEMPLATE)

    _refused(block, "default_template is required")
    block["domains"]["work"]["default_template"] = "infra"
    block["domains"]["personal"]["default_template"] = "other"
    assert RunbooksConfig.model_validate(block).domain_specs()["personal"].template_for("x")


def test_domain_assignments_and_protected_paths_are_per_domain() -> None:
    block = _domains()
    block["domains"]["work"]["assignments"] = {"mail": "infra"}
    block["domains"]["work"]["protected_paths"] = ["mail-runbook/secrets"]
    specs = RunbooksConfig.model_validate(block).domain_specs()

    assert specs["work"].protects(["mail-runbook", "secrets", "a.md"])
    assert not specs["personal"].protects(["mail-runbook", "secrets", "a.md"])


# --- root validation ---------------------------------------------------------


def test_valid_domains_resolve_with_their_vault_folders(vault: Path) -> None:
    roots = resolve_runbook_domains(vault, vault, _config())

    assert roots["work"].folder == "CPDC"
    assert roots["personal"].folder == "projects"
    assert roots["work"].path == (vault / "CPDC").resolve()


def test_without_domains_the_runbook_vault_need_not_exist_yet(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()

    roots = resolve_runbook_domains(vault, vault / "Ops", RunbooksConfig.model_validate(_block()))

    assert roots[RUNBOOK_DEFAULT_DOMAIN].folder == "Ops"


def test_a_missing_domain_root_is_refused(vault: Path) -> None:
    config = RunbooksConfig.model_validate(
        _block(domains={"ghost": {"root": "nowhere", "members": ["a"]}})
    )

    with pytest.raises(RunbookScopeError, match="not an existing folder"):
        resolve_runbook_domains(vault, vault, config)


@pytest.mark.parametrize("excluded", [".git", "confluence-source", "confluence-updates", ".GIT"])
def test_a_domain_root_in_an_excluded_directory_is_refused(vault: Path, excluded: str) -> None:
    (vault / excluded / "inner").mkdir(parents=True)
    for root in (excluded, f"{excluded}/inner", f"CPDC/{excluded}"):
        (vault / root).mkdir(parents=True, exist_ok=True)
        config = RunbooksConfig.model_validate(
            _block(domains={"d": {"root": root, "members": ["a"]}})
        )
        with pytest.raises(RunbookScopeError, match="never write into"):
            resolve_runbook_domains(vault, vault, config)


@pytest.mark.parametrize("excluded", [".git", "confluence-source", "confluence-updates"])
def test_a_single_runbook_vault_in_an_excluded_directory_is_refused(
    vault: Path, excluded: str
) -> None:
    (vault / excluded / "inner").mkdir(parents=True)

    with pytest.raises(RunbookScopeError, match="never write into"):
        runbook_vault_folder(vault, vault / excluded)
    with pytest.raises(RunbookScopeError, match="never write into"):
        runbook_vault_folder(vault, vault / excluded / "inner")
    with pytest.raises(RunbookScopeError, match="never write into"):
        resolve_runbook_domains(
            vault, vault / excluded / "inner", RunbooksConfig.model_validate(_block())
        )


def test_the_vault_root_is_still_a_valid_runbook_vault(vault: Path) -> None:
    assert runbook_vault_folder(vault, vault) == ""


def test_a_domain_root_masked_by_the_memory_vault_or_an_extra_vault_is_refused(
    vault: Path, tmp_path: Path
) -> None:
    memory = tmp_path / "memory"
    (memory / "_memory").mkdir(parents=True)
    (vault / "_memory").mkdir()
    masked = RunbooksConfig.model_validate(
        _block(domains={"d": {"root": "_memory", "members": ["a"]}})
    )
    with pytest.raises(RunbookScopeError, match="masked by the memory vault"):
        resolve_runbook_domains(vault, vault, masked, memory_root=memory)
    extra = RunbooksConfig.model_validate(
        _block(domains={"d": {"root": "projects", "members": ["a"]}})
    )
    with pytest.raises(RunbookScopeError, match="masked by extra read vault"):
        resolve_runbook_domains(
            vault, vault, extra, extra_read_vaults={"projects": tmp_path / "other"}
        )


def test_a_domain_root_outside_the_runbook_vault_is_refused(vault: Path) -> None:
    (vault / "Ops").mkdir()
    config = _config()

    with pytest.raises(RunbookScopeError, match="not an existing folder"):
        resolve_runbook_domains(vault, vault / "Ops", config)


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")


def test_a_linked_domain_root_is_refused(vault: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _symlink_or_skip(vault / "linked", elsewhere)
    config = RunbooksConfig.model_validate(
        _block(domains={"d": {"root": "linked", "members": ["a"]}})
    )

    with pytest.raises(RunbookScopeError, match=r"symlink|leaves the runbook vault"):
        resolve_runbook_domains(vault, vault, config)


def test_a_link_inside_a_domain_root_path_is_refused(vault: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "deep").mkdir(parents=True)
    _symlink_or_skip(vault / "hop", elsewhere)
    config = RunbooksConfig.model_validate(
        _block(domains={"d": {"root": "hop/deep", "members": ["a"]}})
    )

    with pytest.raises(RunbookScopeError):
        resolve_runbook_domains(vault, vault, config)


@pytest.mark.parametrize(
    ("first", "second"),
    [("projects", "projects"), ("projects", "projects/inner"), ("projects/inner", "projects")],
)
def test_overlapping_domain_roots_are_refused(vault: Path, first: str, second: str) -> None:
    (vault / "projects" / "inner").mkdir(exist_ok=True)
    config = RunbooksConfig.model_validate(
        _block(
            domains={
                "one": {"root": first, "members": ["a"]},
                "two": {"root": second, "members": ["b"]},
            }
        )
    )

    with pytest.raises(RunbookScopeError, match="overlap"):
        resolve_runbook_domains(vault, vault, config)


def test_case_variant_roots_overlap_on_a_filesystem_that_folds_case(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = RunbooksConfig.model_validate(
        _block(
            domains={
                "one": {"root": "projects", "members": ["a"]},
                "two": {"root": "Projects", "members": ["b"]},
            }
        )
    )
    monkeypatch.setattr(runbook_scope, "filesystem_folds_case", lambda _root: True)
    # The second root must exist as a folder: a real case-folding volume would resolve it
    # onto the first; on a case-sensitive host the folder is created beside it.
    (vault / "Projects").mkdir(exist_ok=True)

    with pytest.raises(RunbookScopeError, match="overlap"):
        resolve_runbook_domains(vault, vault, config)


def test_case_variant_roots_are_separate_on_a_case_sensitive_filesystem(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (vault / "Projects").mkdir(exist_ok=True)
    if os.path.samefile(vault / "projects", vault / "Projects"):
        pytest.skip("this volume folds case")
    config = RunbooksConfig.model_validate(
        _block(
            domains={
                "one": {"root": "projects", "members": ["a"]},
                "two": {"root": "Projects", "members": ["b"]},
            }
        )
    )
    monkeypatch.setattr(runbook_scope, "filesystem_folds_case", lambda _root: False)

    assert set(resolve_runbook_domains(vault, vault, config)) == {"one", "two"}


def test_sibling_roots_with_a_shared_prefix_do_not_overlap(vault: Path) -> None:
    (vault / "projects-old").mkdir()
    config = RunbooksConfig.model_validate(
        _block(
            domains={
                "one": {"root": "projects", "members": ["a"]},
                "two": {"root": "projects-old", "members": ["b"]},
            }
        )
    )

    assert set(resolve_runbook_domains(vault, vault, config)) == {"one", "two"}


# --- write boundary ----------------------------------------------------------


def test_a_naming_domain_admits_its_runbook_files(vault: Path) -> None:
    target = _admit(vault, "CPDC/mail-runbook/50-troubleshooting.md")

    assert target.domain == "work"
    assert target.slug == "mail"
    assert target.directory == "CPDC/mail-runbook"
    assert target.relative == "50-troubleshooting.md"


def test_a_member_folder_is_writable_and_its_receipt_names_the_domain(vault: Path) -> None:
    target = _admit(vault, "projects/datacron/README.md")

    assert target.domain == "personal"
    assert target.slug == "datacron"
    assert target.directory == "projects/datacron"


def test_a_member_folder_that_does_not_exist_yet_is_admitted(vault: Path) -> None:
    assert _admit(vault, "projects/heimdall/README.md").slug == "heimdall"


def test_a_non_member_sibling_folder_is_never_writable(vault: Path) -> None:
    with pytest.raises(RunbookScopeError, match="not a member"):
        _admit(vault, "projects/skills-rework/README.md")
    with pytest.raises(RunbookScopeError, match="not a member"):
        _admit(vault, "projects/skills-rework/sub/deeper.md")


def test_a_naming_domain_refuses_a_folder_not_named_like_a_runbook(vault: Path) -> None:
    with pytest.raises(RunbookScopeError, match="not named like a runbook"):
        _admit(vault, "CPDC/notes/README.md")


def test_a_file_directly_under_a_domain_root_is_refused(vault: Path) -> None:
    with pytest.raises(RunbookScopeError, match="not inside a runbook folder"):
        _admit(vault, "projects/README.md")


def test_a_path_outside_every_domain_is_refused(vault: Path) -> None:
    with pytest.raises(RunbookScopeError, match="outside every runbook domain"):
        _admit(vault, "elsewhere/mail-runbook/README.md")
    with pytest.raises(RunbookScopeError, match="outside every runbook domain"):
        _admit(vault, "CPDC.md")


def test_a_path_in_another_domain_is_refused_through_a_domain_writer(vault: Path) -> None:
    with pytest.raises(RunbookScopeError, match="outside the runbook domain 'work'"):
        _admit(vault, "projects/datacron/README.md", domain="work")
    with pytest.raises(RunbookScopeError, match="outside the runbook domain 'personal'"):
        _admit(vault, "CPDC/mail-runbook/README.md", domain="personal")
    assert _admit(vault, "CPDC/mail-runbook/README.md", domain="work").domain == "work"


def test_an_unknown_domain_is_refused(vault: Path) -> None:
    with pytest.raises(RunbookScopeError, match="unknown runbook domain"):
        _admit(vault, "CPDC/mail-runbook/README.md", domain="ghost")


def test_the_member_check_follows_the_filesystem_case_rule(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runbook_scope, "filesystem_folds_case", lambda _root: False)
    with pytest.raises(RunbookScopeError, match="not a member"):
        _admit(vault, "projects/Heimdall/README.md")
    monkeypatch.setattr(runbook_scope, "filesystem_folds_case", lambda _root: True)
    assert _admit(vault, "projects/Heimdall/README.md").slug == "heimdall"


@pytest.mark.parametrize("excluded", [".git", "confluence-source", "confluence-updates"])
def test_excluded_directories_are_refused_inside_a_domain_runbook(
    vault: Path, excluded: str
) -> None:
    with pytest.raises(RunbookScopeError, match="never write into"):
        _admit(vault, f"projects/datacron/{excluded}/page.md")


def test_markdown_only_and_protected_paths_hold_in_a_domain(vault: Path) -> None:
    with pytest.raises(RunbookScopeError, match="not a Markdown file"):
        _admit(vault, "projects/datacron/run.ps1")
    block = _domains()["domains"]
    block["personal"]["protected_paths"] = ["datacron/secrets"]
    config = RunbooksConfig.model_validate(_block(domains=block))
    with pytest.raises(RunbookScopeError, match="protected path"):
        admit_runbook_write(
            "projects/datacron/secrets/x.md",
            vault_root=vault,
            runbook_vault=vault,
            runbooks=config,
        )


def test_a_link_on_the_path_of_a_domain_write_is_refused(vault: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _symlink_or_skip(vault / "projects" / "heimdall", elsewhere)

    with pytest.raises(RunbookScopeError, match="symlink"):
        _admit(vault, "projects/heimdall/README.md")


def test_without_domains_the_old_boundary_is_unchanged(vault: Path) -> None:
    config = RunbooksConfig.model_validate(_block())

    target = admit_runbook_write(
        "CPDC/mail-runbook/README.md",
        vault_root=vault,
        runbook_vault=vault / "CPDC",
        runbooks=config,
    )

    assert target.domain == RUNBOOK_DEFAULT_DOMAIN
    assert target.directory == "CPDC/mail-runbook"
    with pytest.raises(RunbookScopeError, match="not named like a runbook"):
        admit_runbook_write(
            "projects/datacron/README.md",
            vault_root=vault,
            runbook_vault=vault / "projects",
            runbooks=config,
        )


def test_a_root_spelled_differently_from_its_folder_is_matched_by_the_resolved_folder(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The boundary compares the validated, resolved root, not the configured spelling."""
    (vault / "Spelled" / "datacron").mkdir(parents=True)
    if not (vault / "spelled").exists():
        pytest.skip("this volume is case sensitive")
    if (vault / "spelled").resolve().name != "Spelled":
        pytest.skip("path resolution does not canonicalise case on this host")
    monkeypatch.setattr(runbook_scope, "filesystem_folds_case", lambda _root: False)
    config = RunbooksConfig.model_validate(
        _block(domains={"d": {"root": "spelled", "members": ["datacron"]}})
    )

    target = admit_runbook_write(
        "Spelled/datacron/README.md", vault_root=vault, runbook_vault=vault, runbooks=config
    )

    assert target.domain == "d"
    assert target.directory == "Spelled/datacron"
