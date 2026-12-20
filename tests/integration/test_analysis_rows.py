from __future__ import annotations

from dataclasses import fields

import pytest

from langrank.db import Database
from langrank.db.repository import QueryRow
from langrank.models import Granularity

pytestmark = pytest.mark.integration


def test_query_analysis_rows_carries_provenance(multi_rating_database: Database) -> None:
    rows = multi_rating_database.query_analysis_rows(rating_id="tiobe", metric_id="tiobe-rank")
    assert rows
    for row in rows:
        assert isinstance(row.granularity, Granularity)
        assert isinstance(row.is_derived, bool)
        assert row.parser_version
        assert isinstance(row.metadata_json, dict)
    assert rows == sorted(rows, key=lambda row: (row.period_start, row.language_id))


def test_query_analysis_rows_requires_single_rating_metric(multi_rating_database: Database) -> None:
    rows = multi_rating_database.query_analysis_rows(
        rating_id="pypl", metric_id="pypl-rank", language_ids=["python", "java"]
    )
    assert rows
    assert {row.rating_id for row in rows} == {"pypl"}
    assert {row.metric_id for row in rows} == {"pypl-rank"}
    assert {row.language_id for row in rows} <= {"python", "java"}


def test_query_analysis_rows_window(multi_rating_database: Database) -> None:
    from datetime import date

    rows = multi_rating_database.query_analysis_rows(
        rating_id="tiobe", metric_id="tiobe-rank", since=date(2020, 1, 1), until=date(2021, 12, 31)
    )
    assert rows
    assert all(row.period_start >= date(2020, 1, 1) and row.period_end <= date(2021, 12, 31) for row in rows)


def test_query_rows_shape_unchanged() -> None:
    assert [field.name for field in fields(QueryRow)] == [
        "rating_id",
        "metric_id",
        "language_id",
        "display_name",
        "period_start",
        "period_end",
        "period_label",
        "rank",
        "value",
        "unit",
        "source_url",
    ]
