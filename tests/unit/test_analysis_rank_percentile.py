from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest
from _analysis_factory import make_row

from langrank.analysis import (
    NormalizationOptions,
    PopulationSource,
    RankPercentile,
    get_normalization_method,
    rank_percentile_score,
)
from langrank.errors import AnalysisError

METHOD = RankPercentile()
DEFAULTS = NormalizationOptions()


@pytest.mark.parametrize(
    ("rank", "population", "expected"),
    [(1, 20, 1.0), (20, 20, 0.0), (3, 5, 0.5), (1, 1, 1.0), (2, 3, 0.5)],
)
def test_rank_percentile_score_known_values(rank: int, population: int, expected: float) -> None:
    assert rank_percentile_score(rank, population) == pytest.approx(expected)


def test_rank_percentile_ties_share_score() -> None:
    rows = [make_row("a", rank=1), make_row("b", rank=4), make_row("c", rank=4), make_row("d", rank=7)]
    result = METHOD.normalize(rows, DEFAULTS)
    scores = {point.language_id: point.score for point in result.points}
    assert scores["b"] == scores["c"] == pytest.approx(0.5)


def test_rank_percentile_population_from_list_size() -> None:
    rows = [make_row(name, rank=rank, metadata_json={"list_size": 50}) for name, rank in [("a", 1), ("b", 5)]]
    result = METHOD.normalize(rows, DEFAULTS)
    assert {point.population for point in result.points} == {50}
    assert {point.population_source for point in result.points} == {PopulationSource.LIST_SIZE}
    assert not result.warnings


def test_rank_percentile_mixed_list_size_falls_through() -> None:
    rows = [make_row("a", rank=1, metadata_json={"list_size": 50}), make_row("b", rank=5)]
    result = METHOD.normalize(rows, DEFAULTS)
    assert {point.population_source for point in result.points} == {PopulationSource.MAX_RANK}


def test_rank_percentile_population_falls_back_to_max_rank_with_warning() -> None:
    rows = [
        make_row("a", rank=1),
        make_row("b", rank=5),
        make_row("a", rank=2, period_start=make_row("x").period_start.replace(year=2023)),
        make_row("a", rank=3, rating_id="pypl", metric_id="pypl-rank"),
    ]
    result = METHOD.normalize(rows, DEFAULTS)
    tiobe_2024 = [p for p in result.points if p.rating_id == "tiobe" and p.period_start.year == 2024]
    assert {point.population for point in tiobe_2024} == {5}
    assert {point.population_source for point in result.points} == {PopulationSource.MAX_RANK}
    assert len(result.warnings) == 2  # one per rating, not per period
    assert result.warnings[0].startswith("tiobe: n inferred from max stored rank")


def test_rank_percentile_override_wins_over_list_size() -> None:
    rows = [make_row("a", rank=5, metadata_json={"list_size": 50})]
    result = METHOD.normalize(rows, NormalizationOptions(population_overrides={"tiobe": 100}))
    (point,) = result.points
    assert point.population == 100
    assert point.population_source is PopulationSource.OVERRIDE
    assert point.score == pytest.approx(1 - 4 / 99)


def test_rank_percentile_override_smaller_than_rank_raises() -> None:
    with pytest.raises(AnalysisError, match="rank 5 exceeds population n=3"):
        METHOD.normalize([make_row("a", rank=5)], NormalizationOptions(population_overrides={"tiobe": 3}))


def test_rank_percentile_rank_below_one_raises() -> None:
    with pytest.raises(AnalysisError, match="invalid rank 0"):
        METHOD.normalize([make_row("a", rank=0)], DEFAULTS)


def test_rank_percentile_common_top_n_excludes_not_zeroes() -> None:
    rows = [make_row("a", rank=1), make_row("b", rank=25)]
    result = METHOD.normalize(rows, NormalizationOptions(common_top_n=20))
    assert [point.language_id for point in result.points] == ["a"]
    assert result.points[0].population_source is PopulationSource.COMMON_TOP_N
    assert [(excluded.row.language_id, excluded.reason) for excluded in result.excluded] == [
        ("b", "outside common top-N")
    ]


def test_rank_percentile_missing_rank_excluded() -> None:
    result = METHOD.normalize([make_row("a", rank=1), make_row("b", rank=None)], DEFAULTS)
    assert [point.language_id for point in result.points] == ["a"]
    assert [excluded.reason for excluded in result.excluded] == ["no rank"]


def test_rank_percentile_points_are_flagged_derived() -> None:
    result = METHOD.normalize([make_row("a", rank=1), make_row("b", rank=2)], DEFAULTS)
    for point in result.points:
        assert point.is_derived is True
        assert point.source_is_derived is False
        assert point.derivation_method == "rank_percentile[n=2;n_source=max_rank]"
        assert point.population_source is not None


def test_rank_percentile_chains_source_derivation() -> None:
    rows = [
        make_row("a", rank=1, is_derived=True, derivation_method="rank-by-share"),
        make_row("b", rank=2, is_derived=True),
    ]
    labels = {point.language_id: point.derivation_method for point in METHOD.normalize(rows, DEFAULTS).points}
    assert labels["a"].endswith("<-rank-by-share")
    assert labels["b"].endswith("<-provider-derived")


def test_rank_percentile_rejects_value_unit() -> None:
    with pytest.raises(AnalysisError, match="rank metrics only"):
        METHOD.normalize([make_row("a", value=3.0, unit="percent", metric_id="tiobe-rating")], DEFAULTS)


def test_rank_percentile_output_order_is_deterministic() -> None:
    rows = [
        make_row("z", rank=2),
        make_row("a", rank=1, rating_id="pypl", metric_id="pypl-rank"),
        make_row("b", rank=1),
    ]
    points = METHOD.normalize(rows, DEFAULTS).points
    assert [(point.rating_id, point.language_id) for point in points] == [("pypl", "a"), ("tiobe", "b"), ("tiobe", "z")]


def test_rank_percentile_preserves_source_provenance() -> None:
    row = replace(
        make_row("a", rank=1),
        parser_version="parser-42",
        source_document_id="document-2024",
    )
    (point,) = METHOD.normalize([row], DEFAULTS).points
    assert point.parser_version == "parser-42"
    assert point.source_document_id == "document-2024"


def test_normalization_periods_include_excluded_rows() -> None:
    result = METHOD.normalize(
        [
            make_row("a", rank=1, period_start=date(2024, 1, 1)),
            make_row("b", rank=25, period_start=date(2025, 1, 1)),
        ],
        NormalizationOptions(common_top_n=20),
    )
    assert result.periods == (date(2024, 1, 1), date(2025, 1, 1))


def test_get_normalization_method_none_is_rejected() -> None:
    with pytest.raises(AnalysisError, match="shared axis"):
        get_normalization_method("None")
    with pytest.raises(AnalysisError, match="rank-percentile"):
        get_normalization_method("bogus")
    assert get_normalization_method("Rank-Percentile").method_id == "rank_percentile"


def test_options_reject_population_override_with_common_top() -> None:
    with pytest.raises(AnalysisError, match="mutually exclusive"):
        NormalizationOptions(population_overrides={"tiobe": 50}, common_top_n=20)
    with pytest.raises(AnalysisError, match="positive"):
        NormalizationOptions(common_top_n=0)
