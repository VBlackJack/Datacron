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
"""Pipe table row upsert inside one Markdown section."""

from __future__ import annotations

import pytest

from datacron.core.markdown_sections import SectionStructureError
from datacron.core.markdown_tables import TableShapeError, section_own_text, upsert_table_row

_HEADER = ("Placeholder", "Meaning", "On site")
_VARIABLES = (
    "# Variables\n"
    "\n"
    "## Servers\n"
    "\n"
    "| Placeholder | Meaning | On site |\n"
    "|---|---|---|\n"
    "| `<UPSTREAM>` | Primary mail server | `srv-a01` |\n"
    "| `<REPLICA>` | Secondary mail server | `srv-b01` |\n"
    "\n"
    "## Network\n"
    "\n"
    "| Placeholder | Meaning | On site |\n"
    "|---|---|---|\n"
    "| `<DOMAIN>` | AD domain | `corp.example` |\n"
)


def test_a_row_is_replaced_by_its_first_cell() -> None:
    row = ("`<upstream>`", "Primary mail server", "`srv-a02` (measured 2026-10-29)")

    rendered, action = upsert_table_row(_VARIABLES, "Servers", row, _HEADER)

    assert action == "replaced"
    assert "| `<upstream>` | Primary mail server | `srv-a02` (measured 2026-10-29) |\n" in rendered
    assert "srv-a01" not in rendered
    assert rendered.count("\n") == _VARIABLES.count("\n")


def test_an_identical_row_is_unchanged() -> None:
    row = ("`<REPLICA>`", "Secondary mail server", "`srv-b01`")

    assert upsert_table_row(_VARIABLES, "Servers", row, _HEADER) == (_VARIABLES, "unchanged")


def test_a_new_row_follows_the_last_row_of_its_section_only() -> None:
    row = ("`<LB_A>`", "Load balancer", "`lb-a01`")

    rendered, action = upsert_table_row(_VARIABLES, "Servers", row, _HEADER)

    assert action == "appended"
    assert (
        "| `<REPLICA>` | Secondary mail server | `srv-b01` |\n"
        "| `<LB_A>` | Load balancer | `lb-a01` |\n\n## Network"
    ) in rendered
    assert section_own_text(rendered, "Network") == section_own_text(_VARIABLES, "Network")


def test_a_key_in_another_section_is_not_touched() -> None:
    row = ("`<DOMAIN>`", "AD domain", "`other`")

    rendered, action = upsert_table_row(_VARIABLES, "Servers", row, _HEADER)

    assert action == "appended"
    assert "`corp.example`" in rendered


def test_a_missing_section_is_created_with_its_header() -> None:
    row = ("`<VIP_A>`", "Virtual IP, site A", "`192.0.2.30`")

    rendered, action = upsert_table_row(_VARIABLES, "Load balancing", row, _HEADER)

    assert action == "created"
    assert rendered.endswith(
        "## Load balancing\n\n| Placeholder | Meaning | On site |\n| --- | --- | --- |\n"
        "| `<VIP_A>` | Virtual IP, site A | `192.0.2.30` |\n"
    )


def test_a_section_without_table_receives_one() -> None:
    body = "# Variables\n\n## Ports\n\nNo port recorded yet.\n"

    rendered, action = upsert_table_row(
        body, "Ports", ("`<HTTPS_PORT>`", "HTTPS", "`8531`"), _HEADER
    )

    assert action == "appended"
    assert "No port recorded yet.\n\n| Placeholder | Meaning | On site |" in rendered


def test_line_ends_of_the_note_are_kept() -> None:
    crlf = _VARIABLES.replace("\n", "\r\n")

    rendered, _action = upsert_table_row(crlf, "Servers", ("`<LB_A>`", "m", "v"), _HEADER)

    assert "| `<LB_A>` | m | v |\r\n" in rendered
    assert "\n" not in rendered.replace("\r\n", "")


def test_a_table_that_ends_the_note_without_a_line_end() -> None:
    body = "## Servers\n\n| A | B | C |\n|---|---|---|\n| `<X>` | x | x |"

    rendered, action = upsert_table_row(body, "Servers", ("`<Y>`", "y", "y"), _HEADER)

    assert action == "appended"
    assert rendered.endswith("| `<X>` | x | x |\n| `<Y>` | y | y |\n")


def test_an_escaped_pipe_stays_inside_its_cell() -> None:
    body = "## Servers\n\n| A | B | C |\n|---|---|---|\n| `<X>` | a \\| b | x |\n"

    rendered, action = upsert_table_row(body, "Servers", ("`<X>`", "a \\| b", "x"), _HEADER)

    assert (rendered, action) == (body, "unchanged")


def test_markup_inside_a_row_cannot_change_the_note_structure() -> None:
    """A line that starts with a pipe never opens a fence or a heading."""
    row = ("`<UPSTREAM>`", "``` <!-- ## not a heading", "x")

    rendered, action = upsert_table_row(_VARIABLES, "Servers", row, _HEADER)

    assert action == "replaced"
    assert section_own_text(rendered, "Network") == section_own_text(_VARIABLES, "Network")


def test_an_edit_that_hides_a_heading_is_refused() -> None:
    body = "## Servers\n\n| A | B | C |\n|---|---|---|\n| `<X>` | x | x |\n"

    with pytest.raises(SectionStructureError):
        upsert_table_row(body, "Servers", ("`<Y>`", "y", "y\n```"), _HEADER)


def test_a_row_must_fit_its_header() -> None:
    with pytest.raises(ValueError, match="as many cells"):
        upsert_table_row(_VARIABLES, "Servers", ("`<X>`",), _HEADER)


def test_section_own_text_stops_at_the_next_heading() -> None:
    assert section_own_text(_VARIABLES, "Missing") is None
    own = section_own_text(_VARIABLES, "Servers")
    assert own is not None
    assert own.startswith("\n| Placeholder")
    assert "## Network" not in own


_NARROW_HEADER = ("Placeholder", "Meaning")
_NARROW = (
    "# Variables\n\n## Servers\n\n| Placeholder | Meaning |\n|---|---|\n"
    "| `<UPSTREAM>` | Primary |\n"
)
_SHAPE_MESSAGE = (
    r"section 'Servers' holds a 2-column table; the captured row has 3 cells: "
    r"align the table or capture under another heading"
)


def test_a_row_replacing_into_a_narrower_table_is_refused() -> None:
    row = ("`<UPSTREAM>`", "Primary", "`srv-a02`")

    with pytest.raises(TableShapeError, match=_SHAPE_MESSAGE):
        upsert_table_row(_NARROW, "Servers", row, _HEADER)


def test_a_row_appended_to_a_narrower_table_is_refused() -> None:
    row = ("`<NEW>`", "Other", "`srv-a02`")

    with pytest.raises(TableShapeError, match=_SHAPE_MESSAGE):
        upsert_table_row(_NARROW, "Servers", row, _HEADER)


def test_a_row_appended_to_a_wider_table_is_refused() -> None:
    row = ("`<NEW>`", "Other")

    with pytest.raises(TableShapeError, match="3-column table; the captured row has 2 cells"):
        upsert_table_row(_VARIABLES, "Servers", row, _NARROW_HEADER)


def test_a_table_shape_error_is_a_value_error() -> None:
    assert issubclass(TableShapeError, ValueError)


def test_a_row_already_present_in_a_narrower_table_is_refused_not_unchanged() -> None:
    row = ("`<UPSTREAM>`", "Primary", "`srv-a02`")
    legacy = _NARROW.replace("| `<UPSTREAM>` | Primary |", "| `<UPSTREAM>` | Primary | `srv-a02` |")

    with pytest.raises(TableShapeError, match=_SHAPE_MESSAGE):
        upsert_table_row(legacy, "Servers", row, _HEADER)


def test_a_table_shape_error_carries_a_stable_code() -> None:
    assert TableShapeError.code == "table_shape_mismatch"


def test_a_row_of_the_table_width_still_works() -> None:
    rendered, action = upsert_table_row(_NARROW, "Servers", ("`<NEW>`", "Other"), _NARROW_HEADER)

    assert action == "appended"
    assert rendered.endswith("| `<UPSTREAM>` | Primary |\n| `<NEW>` | Other |\n")
