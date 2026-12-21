"""Reference-period selection for same-point-in-time snapshots.

Pure functions: one reference period is chosen per ``(rating, metric)`` column, and
every language's value is read *at exactly that period*. Nothing is borrowed from an
adjacent period or year, and nothing is interpolated.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Optional

from langrank.db.repository import AnalysisRow
from langrank.errors import AnalysisError
from langrank.models import Granularity

_MIN_YEAR = 1990
_MAX_YEAR = 2100


class SnapshotTargetKind(StrEnum):
    """What point in time a snapshot targets."""

    YEAR = "year"
    LATEST = "latest"


@dataclass(frozen=True)
class SnapshotTarget:
    """A snapshot target; ``year`` is set iff ``kind is YEAR``."""

    kind: SnapshotTargetKind
    year: Optional[int] = None

    def __str__(self) -> str:
        return str(self.year) if self.kind is SnapshotTargetKind.YEAR else "latest"


@dataclass(frozen=True)
class ReferencePeriod:
    """The single stored period a column's values are read from."""

    rating_id: str
    metric_id: str
    period_start: date
    period_end: date
    period_label: str
    granularity: Granularity
    date_note: Optional[str]


def parse_snapshot_target(value: str) -> SnapshotTarget:
    """Parse ``latest`` (case-insensitive) or a four-digit year in 1990..2100.

    :param value: Raw CLI value.
    :returns: The parsed target.
    :raises AnalysisError: For anything else (``20``, ``2020-06``, ``next``...).
    """
    text = value.strip()
    if text.lower() == "latest":
        return SnapshotTarget(kind=SnapshotTargetKind.LATEST)
    if len(text) == 4 and text.isdigit() and _MIN_YEAR <= int(text) <= _MAX_YEAR:
        return SnapshotTarget(kind=SnapshotTargetKind.YEAR, year=int(text))
    raise AnalysisError(f"Invalid snapshot target {value!r}: expected 'latest' or a year {_MIN_YEAR}..{_MAX_YEAR}.")


def select_reference_period(rows: Sequence[AnalysisRow], target: SnapshotTarget) -> Optional[ReferencePeriod]:
    """Choose the reference period of one ``(rating, metric)`` column.

    YEAR ``Y``: the latest ``period_start`` within ``Y`` (never ``Y-1``/``Y+1``).
    LATEST: the latest ``period_start`` overall.

    :param rows: Rows of exactly one rating and metric (any number of periods).
    :param target: Snapshot target.
    :returns: The reference period, or ``None`` when no row qualifies (blank column).
    :raises AnalysisError: On rows mixing ratings/metrics or granularities at one period.
    """
    if not rows:
        return None
    series = {(row.rating_id, row.metric_id) for row in rows}
    if len(series) > 1:
        raise AnalysisError(f"Snapshot selection needs one rating/metric per call, got {sorted(series)}.")
    if target.kind is SnapshotTargetKind.YEAR:
        assert target.year is not None
        first, last = date(target.year, 1, 1), date(target.year, 12, 31)
        candidates = [row for row in rows if first <= row.period_start <= last]
    else:
        candidates = list(rows)
    if not candidates:
        return None
    reference_start = max(row.period_start for row in candidates)
    at_reference = [row for row in candidates if row.period_start == reference_start]
    granularities = {row.granularity for row in at_reference}
    if len(granularities) > 1:
        ((rating_id, metric_id),) = series
        raise AnalysisError(
            f"{rating_id}/{metric_id} has several granularities at {reference_start}: "
            f"{', '.join(sorted(g.value for g in granularities))}."
        )
    sample = at_reference[0]
    note: Optional[str] = None
    if target.kind is SnapshotTargetKind.LATEST:
        note = f"as of {sample.period_label}"
    elif sample.granularity is Granularity.MONTH and reference_start.month != 12:
        note = f"latest {sample.rating_id} observation in {target.year} is {sample.period_label}"
    return ReferencePeriod(
        rating_id=sample.rating_id,
        metric_id=sample.metric_id,
        period_start=sample.period_start,
        period_end=sample.period_end,
        period_label=sample.period_label,
        granularity=sample.granularity,
        date_note=note,
    )


def rows_at_period(rows: Sequence[AnalysisRow], period: ReferencePeriod) -> dict[str, AnalysisRow]:
    """Return the rows observed exactly at ``period``, keyed by ``language_id``.

    A language with no row at that period is absent (a blank cell); there is no fallback
    to any other period.
    """
    return {
        row.language_id: row
        for row in rows
        if row.period_start == period.period_start and row.granularity == period.granularity
    }


def latest_dates_disagree(periods: Sequence[ReferencePeriod]) -> bool:
    """True when the reference periods do not all fall in the same calendar year."""
    return len({period.period_start.year for period in periods}) > 1
