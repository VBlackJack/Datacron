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
"""Which journaled content versions a revert may restore onto the note now at a path.

A path is not an identity: a note can leave a path (a move, possibly into a folder
this scope cannot read) and another note can then be created at the same path.
Matching revert targets by path alone let the second note be rewritten with the
first note's bytes. The lineage of a path is the run of journal records that
describe the note currently there, from its arrival to now.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Final

from datacron.core.operation_log import OperationRecord, relative_path_identity
from datacron.core.scope import MOVE_SOURCE_PARAMETER

__all__ = ["IDENTITY_TRANSITION_OPS", "revert_lineage_hashes"]

# Operations that rewrite a note's identity or content without making it a new
# arrival: the record before one of them may carry a different note id (a repaired
# or restored id) while still describing the same note.
IDENTITY_TRANSITION_OPS: Final[frozenset[str]] = frozenset(
    {"repair_id", "revert", "recovery_restore", "recovery_adopt"}
)


def revert_lineage_hashes(
    records: Sequence[OperationRecord],
    rel_path: str,
    current_bytes: bytes,
    *,
    fold_case: bool,
    resolve_note_id: Callable[[bytes, str], str | None],
) -> frozenset[str]:
    """Return the content hashes recorded for the note that currently occupies ``rel_path``.

    ``records`` is the whole journal in journal order, readable or not: a record
    that moved a note out of the path may sit in a folder the caller cannot read,
    and it is exactly the one that must be seen.

    - Departure boundary: the last record anywhere that names this path as its
      move source ends the lineage; nothing recorded at the path before it belongs
      to whatever occupies the path now.
    - The walk goes backwards from the newest record at the path, over the live
      occupant's identity taken from ``current_bytes`` (not from the latest record,
      which may describe a note that was since replaced outside Datacron).
    - The walk stops at the first record of another identity, and after the arrival
      of the note (a record with no before-hash, or a move-in), which is included.
    - A record of an identity-transition operation lets the record immediately before
      it carry another identity, so a journaled id repair does not cut the lineage.
      The admission lasts for that one record only and is cleared on every record,
      including one without an id, which is stricter than a sticky admission and fails
      closed: an id-less record between a repair and an older id ends the lineage there.
    """
    key = relative_path_identity(rel_path, fold_case=fold_case)
    departure = max(
        (
            index
            for index, record in enumerate(records)
            if (source := _move_source(record))
            and relative_path_identity(source, fold_case=fold_case) == key
        ),
        default=-1,
    )
    at_path = [
        record
        for index, record in enumerate(records)
        if index > departure and relative_path_identity(record.rel_path, fold_case=fold_case) == key
    ]
    live_id = resolve_note_id(current_bytes, rel_path)
    allowed: set[str] = {live_id} if live_id is not None else set()
    admit_previous = False
    lineage: set[str] = set()
    for record in reversed(at_path):
        if admit_previous and record.note_id:
            allowed.add(record.note_id)
        admit_previous = False
        if record.note_id and record.note_id not in allowed:
            break
        if not record.note_id and live_id is None and allowed:
            break
        lineage.update(
            value for value in (record.before_hash, record.after_hash) if value is not None
        )
        if record.before_hash is None or record.parameters.get(MOVE_SOURCE_PARAMETER):
            break
        if record.op in IDENTITY_TRANSITION_OPS:
            admit_previous = True
    return frozenset(lineage)


def _move_source(record: OperationRecord) -> str:
    source = record.parameters.get(MOVE_SOURCE_PARAMETER)
    return source if isinstance(source, str) else ""
