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

from collections.abc import Collection, Hashable, Sequence
from datetime import datetime
from typing import Final

from datacron.backup.settings import ArchiveRecord

__all__ = ["DAILY_KEPT", "INCOMPLETE_KEPT", "LOCAL_KEPT", "WEEKLY_KEPT", "expired"]

DAILY_KEPT: Final[int] = 7
WEEKLY_KEPT: Final[int] = 5
LOCAL_KEPT: Final[int] = 3
INCOMPLETE_KEPT: Final[int] = 3


def _newest_per(
    ordered: Sequence[ArchiveRecord], periods: Sequence[Hashable], limit: int
) -> set[str]:
    """Return the newest archive of each of the ``limit`` most recent periods."""
    kept: dict[Hashable, str] = {}
    for record, period in zip(ordered, periods, strict=True):
        if period not in kept and len(kept) < limit:
            kept[period] = record.name
    return set(kept.values())


def _daily_and_weekly(ordered: Sequence[ArchiveRecord]) -> set[str]:
    """Return the newest archive of each of the latest local days and weeks."""
    dates = [datetime.fromisoformat(record.created).astimezone().date() for record in ordered]
    weeks = [date.isocalendar()[:2] for date in dates]
    return _newest_per(ordered, dates, DAILY_KEPT) | _newest_per(ordered, weeks, WEEKLY_KEPT)


def expired(
    records: Sequence[ArchiveRecord], *, local: bool, protected: Collection[str] = ()
) -> list[ArchiveRecord]:
    """Return the archives of one folder that retention no longer keeps.

    Order is that of the catalog, not of the clock. Archives that are incomplete or
    hold a pending operation have their own small allowance and never push a complete
    one out; at a destination, those newer than every complete one also get its days
    and weeks. Neither ``protected`` names, the newest complete archive, nor an archive
    that failed verification is ever returned.
    """
    ordered = sorted(
        (record for record in records if record.verified),
        key=lambda record: record.sequence,
        reverse=True,
    )
    good = [record for record in ordered if record.complete and not record.pending]
    apart = [record for record in ordered if not record.complete or record.pending]
    if local:
        kept = {record.name for record in good[:LOCAL_KEPT]}
    else:
        # What is set apart and newer than every good archive is all there is since.
        since = good[0].sequence if good else None
        fresh = [record for record in apart if since is None or record.sequence > since]
        kept = _daily_and_weekly(good) | _daily_and_weekly(fresh)
    kept.update(record.name for record in good[:1])
    kept.update(record.name for record in apart[:INCOMPLETE_KEPT])
    kept.update(protected)
    return [record for record in ordered if record.name not in kept]
