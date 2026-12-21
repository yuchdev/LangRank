from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

import langrank.services.composite as composite_service
from langrank.analysis import NormalizationOptions, RankPercentile, build_composite_spec
from langrank.analysis.models import ExcludedRow, NormalizationResult
from langrank.db import Database
from langrank.errors import AnalysisError
from langrank.models import Granularity, MetricDefinition, ProviderMetadata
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


def _metadata(rating_id: str, metric_id: str) -> ProviderMetadata:
    return ProviderMetadata(
        provider_id=rating_id,
        display_name=rating_id,
        description="test provider",
        homepage=None,
        default_metric=metric_id,
        native_granularity=Granularity.MONTH,
        caveats=[],
        metrics=[
            MetricDefinition(
                id=metric_id,
                rating_id=rating_id,
                display_name=metric_id,
                unit="rank",
                higher_is_better=False,
                description="test metric",
            )
        ],
        parser_version="test",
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


def test_composite_uses_metadata_only_for_unfetched_ratings(multi_rating_database: Database) -> None:
    metadata = {
        "tiobe": _metadata("tiobe", "stale-tiobe-rank"),
        "unfetched": _metadata("unfetched", "unfetched-rank"),
    }
    spec = _spec(
        ratings="tiobe,unfetched",
        weights="1,1",
        missing="renormalize-weights",
        min_sources=1,
    )
    result = CompositeService(multi_rating_database, provider_metadata=metadata).compute(
        CompositeRequest(spec=spec, language_ids=["python"])
    )
    assert result.points
    assert multi_rating_database.get_rating("unfetched") is None


def test_composite_grid_includes_periods_without_normalized_points(
    multi_rating_database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def excluded_period(*args, **kwargs):
        return NormalizationResult(points=[], excluded=[], warnings=[], periods=(date(2024, 6, 1),))

    monkeypatch.setattr(composite_service, "normalize_rating", excluded_period)
    result = CompositeService(multi_rating_database).compute(CompositeRequest(spec=_spec(), language_ids=["python"]))
    assert {(gap.language_id, gap.year) for gap in result.gaps} == {("python", 2024)}


def test_composite_alignment_does_not_fall_back_before_excluded_latest_period(
    multi_rating_database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    normalize = composite_service.normalize_rating

    def exclude_tiobe_latest_period(*args, **kwargs):
        result = normalize(*args, **kwargs)
        if kwargs["rating_id"] == "tiobe":
            result = replace(
                result,
                points=[point for point in result.points if point.period_start != date(2025, 12, 1)],
            )
        return result

    monkeypatch.setattr(composite_service, "normalize_rating", exclude_tiobe_latest_period)
    result = CompositeService(multi_rating_database).compute(
        CompositeRequest(
            spec=_spec(ratings="tiobe,redmonk", weights="1,1"),
            language_ids=["python"],
        )
    )
    assert not any(point.year == 2025 for point in result.points)
    assert any(gap.year == 2025 and "tiobe" in gap.missing_ratings for gap in result.gaps)


def test_composite_population_includes_languages_from_excluded_rows(
    multi_rating_database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_row = next(
        row
        for row in multi_rating_database.query_analysis_rows(rating_id="tiobe", metric_id="tiobe-rank")
        if row.language_id == "rust"
    )
    captured_display_names: dict[str, str] = {}

    def excluded_source(*args, **kwargs):
        excluded = (
            [ExcludedRow(row=source_row, reason="outside common top-N")] if kwargs["rating_id"] == "tiobe" else []
        )
        return NormalizationResult(points=[], excluded=excluded, warnings=[], periods=(source_row.period_start,))

    compute = composite_service.compute_composite

    def capture_population(spec, inputs, *, languages, years, display_names):
        captured_display_names.update(display_names)
        return compute(spec, inputs, languages=languages, years=years, display_names=display_names)

    monkeypatch.setattr(composite_service, "normalize_rating", excluded_source)
    monkeypatch.setattr(composite_service, "compute_composite", capture_population)
    result = CompositeService(multi_rating_database).compute(
        CompositeRequest(spec=_spec(ratings="tiobe,redmonk", weights="1,1"))
    )
    assert any(gap.language_id == "rust" for gap in result.gaps)
    assert captured_display_names["rust"] == source_row.display_name


def test_composite_population_includes_languages_with_only_pre_reference_points(
    multi_rating_database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_rows = multi_rating_database.query_analysis_rows(rating_id="tiobe", metric_id="tiobe-rank")
    all_periods = sorted({row.period_start for row in source_rows})
    baseline = normalize_rating(
        multi_rating_database,
        rating_id="tiobe",
        metric_id="tiobe-rank",
        method=RankPercentile(),
        options=NormalizationOptions(),
        since=None,
        until=None,
    )
    early_point = next(
        point
        for point in baseline.points
        if point.language_id == "rust"
        and any(period.year == point.period_start.year and period > point.period_start for period in all_periods)
    )
    reference = max(period for period in all_periods if period.year == early_point.period_start.year)
    captured_display_names: dict[str, str] = {}

    def pre_reference_source(*args, **kwargs):
        points = [early_point] if kwargs["rating_id"] == "tiobe" else []
        return NormalizationResult(
            points=points,
            excluded=[],
            warnings=[],
            periods=(early_point.period_start, reference),
        )

    compute = composite_service.compute_composite

    def capture_population(spec, inputs, *, languages, years, display_names):
        captured_display_names.update(display_names)
        return compute(spec, inputs, languages=languages, years=years, display_names=display_names)

    monkeypatch.setattr(composite_service, "normalize_rating", pre_reference_source)
    monkeypatch.setattr(composite_service, "compute_composite", capture_population)
    result = CompositeService(multi_rating_database).compute(
        CompositeRequest(spec=_spec(ratings="tiobe,redmonk", weights="1,1"))
    )
    assert any(gap.language_id == "rust" for gap in result.gaps)
    assert captured_display_names["rust"] == early_point.display_name


def test_composite_top_warns_when_latest_year_has_no_scores(
    multi_rating_database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    normalize = composite_service.normalize_rating

    def add_empty_latest_period(*args, **kwargs):
        result = normalize(*args, **kwargs)
        return replace(result, periods=(*result.periods, date(2026, 1, 1)))

    monkeypatch.setattr(composite_service, "normalize_rating", add_empty_latest_period)
    result = CompositeService(multi_rating_database).compute(CompositeRequest(spec=_spec(), top=1))
    assert result.points == []
    assert any("No composite points for latest year 2026" in warning for warning in result.warnings)


def test_composite_rejects_population_overrides_for_unrequested_ratings(multi_rating_database: Database) -> None:
    request = CompositeRequest(spec=_spec(), options=NormalizationOptions(population_overrides={"demo": 10}))
    with pytest.raises(AnalysisError, match="--rank-population.*not in --ratings"):
        CompositeService(multi_rating_database).compute(request)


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
