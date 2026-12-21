from __future__ import annotations

from dataclasses import replace

import pytest
from _analysis_factory import make_row

from langrank.analysis import MinMax, NormalizationOptions, RankPercentile, ZScore, get_normalization_method
from langrank.db import Database
from langrank.errors import AnalysisError
from langrank.services.comparison import ComparisonRequest, ComparisonService

DEFAULTS = NormalizationOptions()


def _values(values: list[float], metric_id: str = "tiobe-rating") -> list:
    return [make_row(f"l{i}", value=v, unit="percent", metric_id=metric_id) for i, v in enumerate(values)]


def test_minmax_known_values() -> None:
    result = MinMax().normalize(_values([10, 20, 30]), DEFAULTS)
    assert [p.score for p in result.points] == pytest.approx([0.0, 0.5, 1.0])
    assert all(p.is_derived and p.population is None for p in result.points)
    assert result.points[0].derivation_method == "minmax[population=stored_rows;k=3]"
    assert len(result.warnings) == 1 and "stored rows" in result.warnings[0]


def test_minmax_zero_range_excludes() -> None:
    result = MinMax().normalize(_values([5, 5]), DEFAULTS)
    assert result.points == []
    assert {item.reason for item in result.excluded} == {"zero range"}


def test_zscore_known_values() -> None:
    result = ZScore().normalize(_values([1, 2, 3]), DEFAULTS)
    assert [p.score for p in result.points] == pytest.approx([-1.2247, 0.0, 1.2247], abs=1e-4)


def test_zscore_zero_variance_excludes() -> None:
    result = ZScore().normalize(_values([4, 4, 4]), DEFAULTS)
    assert result.points == []
    assert {item.reason for item in result.excluded} == {"zero variance"}


def test_value_methods_missing_value_excluded() -> None:
    rows = [*_values([1, 3]), make_row("gap", value=None, unit="percent", metric_id="tiobe-rating")]
    result = MinMax().normalize(rows, DEFAULTS)
    assert len(result.points) == 2
    assert [(item.row.language_id, item.reason) for item in result.excluded] == [("gap", "no value")]


def test_value_methods_invert_lower_is_better() -> None:
    options = NormalizationOptions(inverted_metrics=frozenset({"tiobe-rating"}))
    result = MinMax().normalize(_values([10, 20, 30]), options)
    assert [p.score for p in result.points] == pytest.approx([1.0, 0.5, 0.0])
    assert all("orientation=inverted" in p.derivation_method for p in result.points)


def test_value_methods_reject_rank_rows() -> None:
    for method in (MinMax(), ZScore()):
        with pytest.raises(AnalysisError, match="value metrics only"):
            method.normalize([make_row("a", rank=1)], DEFAULTS)


def test_value_methods_reject_rank_only_population_options() -> None:
    for method in (MinMax(), ZScore()):
        with pytest.raises(AnalysisError, match="rank-only options"):
            method.normalize(_values([1.0, 2.0]), NormalizationOptions(common_top_n=10))


def test_value_methods_preserve_source_provenance() -> None:
    row_a = replace(
        make_row("a", value=1.0, unit="percent"),
        parser_version="parser-42",
        source_document_id="document-2024",
    )
    row_b = make_row("b", value=2.0, unit="percent")
    point = next(p for p in MinMax().normalize([row_a, row_b], DEFAULTS).points if p.language_id == "a")
    assert point.parser_version == "parser-42"
    assert point.source_document_id == "document-2024"
    assert point.to_dict()["parser_version"] == "parser-42"
    assert point.to_dict()["source_document_id"] == "document-2024"


def test_value_methods_registered_without_changing_rank_percentile() -> None:
    assert isinstance(get_normalization_method("minmax"), MinMax)
    assert isinstance(get_normalization_method("zscore"), ZScore)
    assert isinstance(get_normalization_method("rank-percentile"), RankPercentile)


def test_compare_with_minmax_reads_value_metrics(multi_rating_database: Database) -> None:
    result = ComparisonService(multi_rating_database).compare(
        ComparisonRequest(language_ids=["python"], rating_ids=["tiobe", "pypl"], method="minmax", years=2)
    )
    assert result.method_id == "minmax"
    assert [series.metric_id for series in result.series] == ["tiobe-rating", "pypl-share"]
    assert all(0.0 <= p.score <= 1.0 for s in result.series for p in s.points)
