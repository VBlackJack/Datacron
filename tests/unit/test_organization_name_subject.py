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
"""A stem that starts with a registered subject, on a note that carries no subject tag."""

from __future__ import annotations

from typing import Any

from datacron.core.config import OrganizationConfig
from datacron.organization.stem_keys import untagged_name_subject

_STEM = "2026-09-25-heimdall-release"
_FACT = ["memory/fact"]


def _organization(*subjects: dict[str, Any]) -> OrganizationConfig:
    return OrganizationConfig.model_validate(
        {
            "scope": "_memory",
            "rules": [{"tag": "memory/fact", "folder": "_memory/facts"}],
            "tags": {
                "placement_namespace": "memory",
                "subject_namespace": "project",
                "subjects": list(subjects),
            },
        }
    )


_HEIMDALL = {"tag": "project/heimdall", "aliases": ["heimdall.next"]}
_RUST = {"tag": "project/heimdall-rs"}


def test_a_stem_starting_with_a_subject_leaf_names_the_subject() -> None:
    assert untagged_name_subject(_STEM, _FACT, _organization(_HEIMDALL)) == "project/heimdall"


def test_a_stem_starting_with_an_alias_leaf_names_the_subject() -> None:
    result = untagged_name_subject("heimdall.next-x", _FACT, _organization(_HEIMDALL))

    assert result == "project/heimdall"


def test_a_note_carrying_the_subject_tag_gets_no_hint() -> None:
    tags = [*_FACT, "project/heimdall"]

    assert untagged_name_subject(_STEM, tags, _organization(_HEIMDALL)) is None


def test_a_note_carrying_an_unregistered_tag_of_the_subject_namespace_gets_no_hint() -> None:
    tags = [*_FACT, "project/other"]

    assert untagged_name_subject(_STEM, tags, _organization(_HEIMDALL)) is None


def test_the_longest_registered_name_wins() -> None:
    organization = _organization(_HEIMDALL, _RUST)

    assert untagged_name_subject("heimdall-rs-build", _FACT, organization) == "project/heimdall-rs"


def test_a_longer_unregistered_name_falls_back_to_the_shorter_subject_known_limit() -> None:
    # Pinned on purpose: with only ``heimdall`` registered, ``heimdall-rs-build``
    # still starts with that subject, although it may be another project.
    result = untagged_name_subject("heimdall-rs-build", _FACT, _organization(_HEIMDALL))

    assert result == "project/heimdall"


def test_two_subjects_matching_at_the_same_length_are_no_match() -> None:
    organization = _organization(
        {"tag": "project/heimdall"},
        {"tag": "project/other", "aliases": ["heimdall"]},
    )

    assert untagged_name_subject(_STEM, _FACT, organization) is None


def test_a_stem_matching_no_subject_gets_no_hint() -> None:
    assert untagged_name_subject("2026-09-25-rust", _FACT, _organization(_HEIMDALL)) is None


def test_a_stem_without_a_leading_name_gets_no_hint() -> None:
    organization = _organization({"tag": "project/v2"})

    assert untagged_name_subject("2026-09-25", _FACT, organization) is None
    assert untagged_name_subject("2026-09-25-v2-notes", _FACT, organization) is None
    assert untagged_name_subject("7-heimdall", _FACT, _organization(_HEIMDALL)) is None


def test_no_organization_or_no_tag_policy_gets_no_hint() -> None:
    without_policy = OrganizationConfig.model_validate(
        {"scope": "_memory", "rules": [{"tag": "memory/fact", "folder": "_memory/facts"}]}
    )

    assert untagged_name_subject(_STEM, _FACT, None) is None
    assert untagged_name_subject(_STEM, _FACT, without_policy) is None


def test_the_stem_is_compared_casefolded() -> None:
    result = untagged_name_subject("Heimdall-Release", _FACT, _organization(_HEIMDALL))

    assert result == "project/heimdall"
