from __future__ import annotations

from datetime import date

import pytest
from _analysis_factory import make_row

from langrank.analysis import (
    SnapshotTarget,
    SnapshotTargetKind,
    latest_dates_disagree,
    parse_snapshot_target,
    rows_at_period,
    select_reference_period,
)
from langrank.errors import AnalysisError
from langrank.models import Granularity

Y2020 = SnapshotTarget(kind=SnapshotTargetKind.YEAR, year=2020)
LATEST = SnapshotTarget(kind=SnapshotTargetKind.LATEST)


def _monthly(language: str, year: int, month: int, rank: int = 1, rating_id: str = "tiobe"):
    return make_row(
        language,
        rank=rank,
        rating_id=rating_id,
        metric_id=f"{rating_id}-rank",
        period_start=date(year, month, 1),
        granularity=Granularity.MONTH,
    )


def test_parse_snapshot_target_year_and_latest() -> None:
    assert parse_snapshot_target("2020") == Y2020
    assert parse_snapshot_target("LATEST") == LATEST
    assert str(parse_snapshot_target(" latest ")) == "latest"


@pytest.mark.parametrize("value", ["20", "2020-06", "next", "1989", "2101", ""])
def test_parse_snapshot_target_rejects_garbage(value: str) -> None:
    with pytest.raises(AnalysisError, match="Invalid snapshot target"):
        parse_snapshot_target(value)


def test_select_year_picks_latest_period_in_year() -> None:
    rows = [_monthly("python", 2020, month) for month in range(1, 13)] + [_monthly("python", 2021, 1)]
    period = select_reference_period(rows, Y2020)
    assert period is not None
    assert period.period_start == date(2020, 12, 1)
    assert period.date_note is None


def test_select_year_semiannual_notes_date() -> None:
    rows = [_monthly("python", 2020, 1, rating_id="redmonk"), _monthly("python", 2020, 6, rating_id="redmonk")]
    period = select_reference_period(rows, Y2020)
    assert period is not None
    assert period.period_start == date(2020, 6, 1)
    assert period.date_note == "latest redmonk observation in 2020 is 2020-06-01"


def test_select_year_annual_source() -> None:
    rows = [make_row("python", rank=2, period_start=date(year, 1, 1)) for year in (2019, 2020, 2021)]
    period = select_reference_period(rows, Y2020)
    assert period is not None
    assert period.period_start == date(2020, 1, 1)
    assert period.granularity is Granularity.YEAR
    assert period.date_note is None


def test_select_year_never_borrows_adjacent_year() -> None:
    rows = [_monthly("python", 2019, 12), _monthly("python", 2021, 1)]
    assert select_reference_period(rows, Y2020) is None
    assert select_reference_period([], Y2020) is None


def test_rows_at_period_leaves_missing_language_blank() -> None:
    rows = [_monthly("python", 2020, 11), _monthly("rust", 2020, 11, rank=2), _monthly("python", 2020, 12)]
    period = select_reference_period(rows, Y2020)
    assert period is not None
    assert set(rows_at_period(rows, period)) == {"python"}


def test_select_latest_always_has_date_note() -> None:
    rows = [_monthly("python", 2020, 1), _monthly("python", 2024, 12)]
    period = select_reference_period(rows, LATEST)
    assert period is not None
    assert period.period_start == date(2024, 12, 1)
    assert period.date_note == "as of 2024-12-01"


def test_select_rejects_mixed_rating_rows() -> None:
    with pytest.raises(AnalysisError, match="one rating/metric"):
        select_reference_period([_monthly("python", 2020, 1), _monthly("python", 2020, 1, rating_id="pypl")], Y2020)


def test_select_rejects_mixed_granularity_at_reference() -> None:
    rows = [_monthly("python", 2020, 1), make_row("rust", rank=2, period_start=date(2020, 1, 1))]
    with pytest.raises(AnalysisError, match="granularities"):
        select_reference_period(rows, Y2020)


def test_latest_dates_disagree() -> None:
    a = select_reference_period([_monthly("python", 2024, 3)], LATEST)
    b = select_reference_period([_monthly("python", 2025, 1, rating_id="pypl")], LATEST)
    assert a is not None and b is not None
    assert latest_dates_disagree([a, b])
    assert not latest_dates_disagree([a, a])
