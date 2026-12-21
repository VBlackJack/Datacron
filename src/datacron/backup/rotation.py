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
"""Which catalogued archives have aged out. Pure: names and dates only, no file access."""

from __future__ import annotations

from collections.abc import Hashable, Sequence
from datetime import datetime
from typing import Final

from datacron.backup.settings import ArchiveRecord

__all__ = ["DAILY_KEPT", "LOCAL_KEPT", "WEEKLY_KEPT", "expired"]

DAILY_KEPT: Final[int] = 7
WEEKLY_KEPT: Final[int] = 4
LOCAL_KEPT: Final[int] = 3


def _newest_per(
    ordered: Sequence[ArchiveRecord], periods: Sequence[Hashable], limit: int
) -> set[str]:
    """Return the newest archive of each of the ``limit`` most recent periods."""
    kept: dict[Hashable, str] = {}
    for record, period in zip(ordered, periods, strict=True):
        if period not in kept and len(kept) < limit:
            kept[period] = record.name
    return set(kept.values())


def expired(records: Sequence[ArchiveRecord], *, local: bool) -> list[ArchiveRecord]:
    """Return the archives of one folder that retention no longer keeps.

    Archives holding a pending operation or not verified are neither counted nor
    returned, and the newest verified one is always kept.
    """
    counted = sorted(
        (record for record in records if record.verified and not record.pending),
        key=lambda record: (datetime.fromisoformat(record.created), record.name),
        reverse=True,
    )
    if not counted:
        return []
    if local:
        kept = {record.name for record in counted[:LOCAL_KEPT]}
    else:
        dates = [datetime.fromisoformat(record.created).date() for record in counted]
        weeks = [date.isocalendar()[:2] for date in dates]
        kept = _newest_per(counted, dates, DAILY_KEPT) | _newest_per(counted, weeks, WEEKLY_KEPT)
    kept.add(counted[0].name)
    return [record for record in counted if record.name not in kept]
