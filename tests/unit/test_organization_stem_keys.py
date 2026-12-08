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
"""Pure series and name-cluster keys derived from filename stems."""

from __future__ import annotations

import pytest

from datacron.organization.rules import strip_iso_date_prefix
from datacron.organization.stem_keys import (
    ClusterAssignment,
    cluster_assignments,
    is_number_token,
    match_registered_subject,
    registered_subject,
    series_key,
    stem_tokens,
)


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        ("2026-11-12-epoxy-release-v2-32-0", "epoxy-release"),
        ("2026-11-23-epoxy-release-2-40-0", "epoxy-release"),
        ("2026-11-20-epoxy-cc2-wave-23", "epoxy-cc2-wave"),
        ("2026-11-24-epoxy-cc2-wave-35-held", "epoxy-cc2-wave"),
        ("2026-12-05-epoxy-mechanics-round-2", "epoxy-mechanics-round"),
        ("2026-11-04-magnashot-v1.11.0-release", "magnashot"),
        ("magnashot-v1-36-0-release", "magnashot"),
        ("2026-11-04-magnashot-release-1-10-0", "magnashot-release"),
        ("2026-12-07-media-harvest-v1.9.3-release", "media-harvest"),
        ("Media-Harvest-V2", "media-harvest"),
    ],
)
def test_series_key_is_the_name_before_the_first_number(stem: str, expected: str) -> None:
    assert series_key(stem) == expected


@pytest.mark.parametrize(
    "stem",
    [
        "2026-12-07-no-number-here",
        "2026-12-07-12-leading-number",
        "2026-12-07",
        "plain",
        "",
    ],
)
def test_stem_without_a_leading_name_and_a_number_is_in_no_series(stem: str) -> None:
    assert series_key(stem) is None


@pytest.mark.parametrize(
    "token", ["cc2", "cc3d", "bevy015", "zabbix6", "3e", "0x80070228", "pr532"]
)
def test_tokens_that_merely_contain_digits_are_not_numbers(token: str) -> None:
    assert is_number_token(token) is False


@pytest.mark.parametrize("token", ["7", "v2", "V2", "1.11.0", "v1.9.3", "015"])
def test_version_and_counter_tokens_are_numbers(token: str) -> None:
    assert is_number_token(token) is True


def test_a_name_with_digits_does_not_end_the_series_name() -> None:
    assert series_key("2026-11-20-bevy015-upgrade-3") == "bevy015-upgrade"


def test_invalid_date_prefix_is_not_stripped() -> None:
    assert strip_iso_date_prefix("2026-13-45-foo-1") == "2026-13-45-foo-1"
    assert stem_tokens("2026-13-45-foo-1") == ("2026", "13", "45", "foo", "1")
    assert series_key("2026-13-45-foo-1") is None


def test_valid_date_prefix_is_stripped_once() -> None:
    assert strip_iso_date_prefix("2026-12-07-foo-1") == "foo-1"
    assert strip_iso_date_prefix("2026-12-07") == "2026-12-07"
    assert stem_tokens("2026-12-07-2026-12-08-foo") == ("2026", "12", "08", "foo")


def test_tokens_are_casefolded_and_empty_tokens_dropped() -> None:
    assert stem_tokens("Foo--BAR-") == ("foo", "bar")


def test_unregistered_cluster_key_stops_where_members_diverge() -> None:
    assignments = cluster_assignments(["media-harvest-a", "media-harvest-b"])

    assert assignments == (
        ClusterAssignment(key="media-harvest", subject=None),
        ClusterAssignment(key="media-harvest", subject=None),
    )


def test_unregistered_cluster_key_can_be_a_single_token() -> None:
    assignments = cluster_assignments(["atlas-core-x", "atlas-desktop-y"])

    assert [item.key for item in assignments if item is not None] == ["atlas", "atlas"]


def test_unregistered_cluster_key_extends_over_the_dated_prefix() -> None:
    assignments = cluster_assignments(
        ["2026-11-01-media-harvest-v1", "2026-11-02-media-harvest-v2", "2026-11-03-other"]
    )

    assert [item.key if item else None for item in assignments] == [
        "media-harvest",
        "media-harvest",
        "other",
    ]


def test_cluster_extension_stops_when_a_member_runs_out_of_tokens() -> None:
    assignments = cluster_assignments(["alpha-beta", "alpha-beta-gamma"])

    assert [item.key for item in assignments if item is not None] == ["alpha-beta", "alpha-beta"]


def test_stem_with_no_token_has_no_cluster() -> None:
    assert cluster_assignments(["2026-12-07-", "--"]) == (None, None)


def test_registered_subject_groups_by_its_leaf_and_carries_the_tag() -> None:
    heimdall = registered_subject("project/heimdall")

    assignments = cluster_assignments(
        ["heimdall-release-1", "2026-11-02-heimdall-audit", "other-thing"], [heimdall]
    )

    assert assignments[0] == ClusterAssignment(key="heimdall", subject="project/heimdall")
    assert assignments[1] == ClusterAssignment(key="heimdall", subject="project/heimdall")
    assert assignments[2] == ClusterAssignment(key="other-thing", subject=None)


def test_longest_registered_name_wins_over_a_shorter_one() -> None:
    heimdall = registered_subject("project/heimdall")
    heimdall_rs = registered_subject("project/rust-port", ["project/heimdall-rs"])
    tokens = stem_tokens("2026-11-02-heimdall-rs-audit")

    winner = match_registered_subject(tokens, [heimdall, heimdall_rs])

    assert winner is heimdall_rs
    assert winner is not None
    assert winner.key == "rust-port"
    assert match_registered_subject(stem_tokens("heimdall-audit"), [heimdall, heimdall_rs]) is (
        heimdall
    )


def test_equal_length_match_between_two_subjects_is_no_match() -> None:
    first = registered_subject("project/alpha", ["project/shared"])
    second = registered_subject("project/beta", ["project/shared"])

    assert match_registered_subject(("shared", "x"), [first, second]) is None
    assignments = cluster_assignments(["shared-x", "shared-y"], [first, second])
    assert assignments == (
        ClusterAssignment(key="shared", subject=None),
        ClusterAssignment(key="shared", subject=None),
    )


def test_one_subject_matching_through_its_tag_and_its_alias_is_not_a_tie() -> None:
    subject = registered_subject("project/alpha", ["old/alpha"])

    assert match_registered_subject(("alpha", "x"), [subject]) is subject


def test_a_name_longer_than_the_stem_never_matches() -> None:
    subject = registered_subject("project/alpha-beta-gamma")

    assert match_registered_subject(("alpha", "beta"), [subject]) is None


@pytest.mark.parametrize(
    "stems",
    [
        ["2026-12-01", "2026-12-02"],
        ["2026-13-45-foo", "2026-13-45-bar"],
        ["7-seven", "v2-two"],
    ],
)
def test_number_led_stems_are_in_no_cluster(stems: list[str]) -> None:
    assert cluster_assignments(stems) == (None,) * len(stems)


def test_a_name_with_a_dot_matches_a_stem_that_starts_with_it() -> None:
    subject = registered_subject("project/foo", ["project/foo.bar"])

    assert match_registered_subject(stem_tokens("foo.bar-notes"), [subject]) is subject
    assignments = cluster_assignments(["foo.bar-notes", "2026-12-01-foo.bar-more"], [subject])
    assert assignments == (ClusterAssignment(key="foo", subject="project/foo"),) * 2


def test_a_registered_subject_whose_name_starts_with_a_number_gets_no_cluster() -> None:
    subject = registered_subject("project/7-seas")

    assert cluster_assignments(["7-seas-notes", "7-seas-more"], [subject]) == (None, None)
