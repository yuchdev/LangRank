from __future__ import annotations

from datetime import date

import pytest

from langrank.analysis import NormalizationOptions
from langrank.db import Database
from langrank.errors import AnalysisError
from langrank.models import Granularity, MetricDefinition, ProviderMetadata
from langrank.services.comparison import ComparisonRequest, ComparisonSeries, ComparisonService, with_orientation


def _request(languages: list[str], ratings: list[str], **kwargs: object) -> ComparisonRequest:
    return ComparisonRequest(language_ids=languages, rating_ids=ratings, method="rank-percentile", **kwargs)  # type: ignore[arg-type]


def _derived_count(database: Database) -> int:
    with database.connect() as connection:
        return int(connection.execute("SELECT COUNT(*) FROM observations WHERE is_derived = 1").fetchone()[0])


def _metadata(rating_id: str, metric_id: str, *, higher_is_better: bool = True) -> ProviderMetadata:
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
                higher_is_better=higher_is_better,
                description="test metric",
            )
        ],
        parser_version="test",
    )


def test_compare_returns_one_derived_series_per_rating(multi_rating_database: Database) -> None:
    result = ComparisonService(multi_rating_database).compare(_request(["python"], ["tiobe", "pypl", "redmonk"]))
    assert result.method_id == "rank_percentile"
    assert [series.rating_id for series in result.series] == ["tiobe", "pypl", "redmonk"]
    assert [series.metric_id for series in result.series] == ["tiobe-rank", "pypl-rank", "redmonk-rank"]
    for series in result.series:
        assert series.points
        assert all(point.is_derived and point.language_id == "python" for point in series.points)
        assert all(0.0 <= point.score <= 1.0 for point in series.points)
    assert not result.missing


def test_comparison_periods_keep_full_publication_timeline(multi_rating_database: Database) -> None:
    result = ComparisonService(multi_rating_database).compare(
        _request(["rust"], ["tiobe", "redmonk"], options=NormalizationOptions(common_top_n=1))
    )
    for series in result.series:
        rows = multi_rating_database.query_analysis_rows(
            rating_id=series.rating_id,
            metric_id=series.metric_id,
            since=series.window[0],
            until=series.window[1],
        )
        assert series.periods == tuple(sorted({row.period_start for row in rows}))
        assert series.periods
        assert series.periods != tuple(sorted({point.period_start for point in series.points}))
    assert ComparisonSeries("tiobe", "tiobe-rank", (None, None), []).periods == ()


def test_compare_rejects_population_overrides_for_unrequested_ratings(multi_rating_database: Database) -> None:
    request = _request(
        ["python"],
        ["tiobe", "redmonk"],
        options=NormalizationOptions(population_overrides={"pypl": 10}),
    )
    with pytest.raises(AnalysisError, match="--rank-population.*not in --ratings"):
        ComparisonService(multi_rating_database).compare(request)


def test_comparison_uses_provider_metadata_only_for_unfetched_ratings(multi_rating_database: Database) -> None:
    metadata = {
        "unfetched": _metadata("unfetched", "unfetched-rank", higher_is_better=False),
        "tiobe": _metadata("tiobe", "stale-tiobe-rank"),
    }
    service = ComparisonService(multi_rating_database, provider_metadata=metadata)
    result = service.compare(_request(["python"], ["tiobe", "unfetched"]))
    assert result.series[0].metric_id == "tiobe-rank"
    assert result.series[1].metric_id == "unfetched-rank"
    options = with_orientation(multi_rating_database, NormalizationOptions(), ["tiobe", "unfetched"], metadata)
    assert "unfetched-rank" in options.inverted_metrics
    assert "stale-tiobe-rank" not in options.inverted_metrics
    assert multi_rating_database.get_rating("unfetched") is None


def test_compare_population_uses_all_languages_not_selection(multi_rating_database: Database) -> None:
    service = ComparisonService(multi_rating_database)
    alone = service.compare(_request(["python"], ["tiobe", "redmonk"]))
    many = service.compare(_request(["python", "java", "rust", "javascript"], ["tiobe", "redmonk"]))
    for alone_series, many_series in zip(alone.series, many.series, strict=True):
        alone_scores = {(p.period_start, p.population): p.score for p in alone_series.points}
        many_scores = {(p.period_start, p.population): p.score for p in many_series.points if p.language_id == "python"}
        assert alone_scores == many_scores


def test_compare_resolves_window_per_rating(multi_rating_database: Database) -> None:
    result = ComparisonService(multi_rating_database).compare(
        _request(["python"], ["tiobe", "stackoverflow-survey"], years=3)
    )
    for series in result.series:
        _, latest = multi_rating_database.resolve_year_bounds(series.rating_id)
        assert latest is not None
        assert series.window == (date(latest - 2, 1, 1), date(latest, 12, 31))
        assert all(series.window[0] <= p.period_start <= series.window[1] for p in series.points)  # type: ignore[operator]


def test_compare_missing_language_is_reported_not_zeroed(multi_rating_database: Database) -> None:
    result = ComparisonService(multi_rating_database).compare(_request(["c++"], ["tiobe", "pypl"]))
    pypl = next(series for series in result.series if series.rating_id == "pypl")
    assert pypl.points == []
    assert ("pypl", "c++") in result.missing
    assert any("c-cpp" in warning for warning in result.warnings)


def test_compare_rejects_single_rating(multi_rating_database: Database) -> None:
    with pytest.raises(AnalysisError, match="at least two ratings"):
        ComparisonService(multi_rating_database).compare(_request(["python"], ["tiobe"]))


@pytest.mark.parametrize(
    ("languages", "ratings", "overrides", "match"),
    [
        ([], ["tiobe", "pypl"], {}, "at least one language"),
        (["python"], ["tiobe", "tiobe"], {}, "Duplicate"),
        (["python"], ["tiobe", "nope"], {}, "nope"),
        (["python"], ["tiobe", "pypl"], {"redmonk": "redmonk-rank"}, "not in --ratings"),
        (["python"], ["tiobe", "pypl"], {"tiobe": "missing"}, "not available"),
    ],
)
def test_compare_request_validation(
    multi_rating_database: Database,
    languages: list[str],
    ratings: list[str],
    overrides: dict[str, str],
    match: str,
) -> None:
    with pytest.raises(AnalysisError, match=match):
        ComparisonService(multi_rating_database).compare(_request(languages, ratings, metric_overrides=overrides))


def test_compare_common_top_reports_exclusions_for_requested_language(multi_rating_database: Database) -> None:
    result = ComparisonService(multi_rating_database).compare(
        _request(["rust"], ["tiobe", "redmonk"], options=NormalizationOptions(common_top_n=3))
    )
    assert all(point.population == 3 for series in result.series for point in series.points)
    assert result.excluded
    assert {item.row.language_id for item in result.excluded} == {"rust"}
    assert all(item.reason == "outside common top-N" for item in result.excluded)


def test_compare_does_not_persist_normalized_values(multi_rating_database: Database) -> None:
    ratings = ["tiobe", "pypl", "redmonk", "stackoverflow-survey"]
    before = {rating: multi_rating_database.count_observations(rating) for rating in ratings}
    derived_before = _derived_count(multi_rating_database)
    ComparisonService(multi_rating_database).compare(_request(["python", "java"], ratings))
    assert {rating: multi_rating_database.count_observations(rating) for rating in ratings} == before
    assert _derived_count(multi_rating_database) == derived_before
