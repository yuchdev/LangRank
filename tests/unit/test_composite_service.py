from __future__ import annotations

from datetime import date

import pytest

from langrank.analysis import NormalizationOptions, RankPercentile, build_composite_spec
from langrank.db import Database
from langrank.errors import AnalysisError
from langrank.services.comparison import ComparisonRequest, ComparisonService, normalize_rating
from langrank.services.composite import CompositeRequest, CompositeService

RATINGS = "tiobe,pypl,redmonk,stackoverflow-survey"


def _spec(ratings: str = RATINGS, weights: str = "1,1,1,2", missing: str = "require-all", min_sources=None):
    return build_composite_spec(
        ratings=ratings,
        metric="rank",
        method="rank-percentile",
        weights=weights,
        missing=missing,
        min_sources=min_sources,
    )


def test_composite_service_plan_example_runs(multi_rating_database: Database) -> None:
    result = CompositeService(multi_rating_database).compute(CompositeRequest(spec=_spec(), years=10))
    assert result.points
    assert {point.year for point in result.points} <= set(range(2016, 2026))
    for point in result.points:
        assert point.label == "derived composite"
        assert point.is_derived
        assert point.sources_present == point.sources_total == 4
        assert {c.rating_id for c in point.contributions} == {"tiobe", "pypl", "redmonk", "stackoverflow-survey"}
    assert any("n inferred from max stored rank" in warning for warning in result.warnings)


def test_composite_alignment_uses_latest_period_in_year(multi_rating_database: Database) -> None:
    result = CompositeService(multi_rating_database).compute(CompositeRequest(spec=_spec(), language_ids=["python"]))
    for point in result.points:
        contributions = {c.rating_id: c for c in point.contributions}
        assert contributions["tiobe"].source_period_label == f"{point.year}-12"
        assert contributions["tiobe"].source_period_start == date(point.year, 12, 1)
        assert contributions["stackoverflow-survey"].source_period_start.year == point.year


def test_composite_alignment_does_not_average_months(multi_rating_database: Database) -> None:
    result = CompositeService(multi_rating_database).compute(
        CompositeRequest(spec=_spec(), language_ids=["python"], years=2)
    )
    december = normalize_rating(
        multi_rating_database,
        rating_id="tiobe",
        metric_id="tiobe-rank",
        method=RankPercentile(),
        options=NormalizationOptions(),
        since=date(2025, 12, 1),
        until=date(2025, 12, 31),
    )
    expected = next(p.score for p in december.points if p.language_id == "python")
    point = next(p for p in result.points if p.year == 2025)
    tiobe = next(c for c in point.contributions if c.rating_id == "tiobe")
    assert tiobe.normalized_score == expected


def test_composite_cpp_with_pypl_require_all_is_gap(multi_rating_database: Database) -> None:
    result = CompositeService(multi_rating_database).compute(CompositeRequest(spec=_spec(), language_ids=["c++"]))
    assert result.points == []
    assert result.gaps
    assert all("pypl" in gap.missing_ratings and gap.reason == "require-all" for gap in result.gaps)
    assert any("c-cpp" in warning for warning in result.warnings)


def test_composite_renormalize_scores_cpp_without_pypl(multi_rating_database: Database) -> None:
    spec = _spec(missing="renormalize-weights", min_sources=3)
    result = CompositeService(multi_rating_database).compute(CompositeRequest(spec=spec, language_ids=["c++"], years=3))
    assert result.points
    assert all((p.sources_present, p.sources_total) == (3, 4) for p in result.points)


def test_composite_top_filters_by_latest_year_rank(multi_rating_database: Database) -> None:
    service = CompositeService(multi_rating_database)
    full = service.compute(CompositeRequest(spec=_spec(missing="drop-language")))
    top = service.compute(CompositeRequest(spec=_spec(missing="drop-language"), top=1))
    latest = max(point.year for point in full.points)
    leaders = {p.language_id for p in full.points if p.year == latest and p.composite_rank == 1}
    assert {p.language_id for p in top.points} == leaders
    assert full.dropped_languages  # c, c-cpp and javascript are missing from some rating


def test_composite_rejects_languages_and_top(multi_rating_database: Database) -> None:
    with pytest.raises(AnalysisError, match="either"):
        CompositeService(multi_rating_database).compute(CompositeRequest(spec=_spec(), language_ids=["python"], top=2))


def test_composite_service_does_not_persist(multi_rating_database: Database) -> None:
    before = {r: multi_rating_database.count_observations(r) for r in RATINGS.split(",")}
    CompositeService(multi_rating_database).compute(CompositeRequest(spec=_spec()))
    assert {r: multi_rating_database.count_observations(r) for r in RATINGS.split(",")} == before


def test_comparison_service_unchanged_after_refactor(multi_rating_database: Database) -> None:
    result = ComparisonService(multi_rating_database).compare(
        ComparisonRequest(language_ids=["python"], rating_ids=["tiobe", "redmonk"], method="rank-percentile", years=3)
    )
    for series in result.series:
        direct = normalize_rating(
            multi_rating_database,
            rating_id=series.rating_id,
            metric_id=series.metric_id,
            method=RankPercentile(),
            options=NormalizationOptions(),
            since=series.window[0],
            until=series.window[1],
        )
        assert series.points == [p for p in direct.points if p.language_id == "python"]
    # Golden values from the bundled CSVs (rank_percentile with the max_rank fallback).
    tiobe = result.series[0].points
    assert [(p.period_label, p.raw_rank, p.population, p.score) for p in tiobe[-1:]] == [("2025-12", 1, 5, 1.0)]


def test_composite_rejects_inverted_window(multi_rating_database: Database) -> None:
    with pytest.raises(AnalysisError, match="is after"):
        CompositeService(multi_rating_database).compute(
            CompositeRequest(spec=_spec(), since=date(2025, 1, 1), until=date(2020, 12, 31))
        )
