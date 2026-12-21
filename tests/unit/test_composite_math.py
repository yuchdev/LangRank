from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any, Optional

import pytest
from _analysis_factory import make_row

from langrank.analysis import (
    DERIVED_COMPOSITE_LABEL,
    NormalizationOptions,
    NormalizedPoint,
    RankPercentile,
    build_composite_spec,
    compute_composite,
)


def _point(language: str, rating: str, score: float, year: int = 2024) -> NormalizedPoint:
    # Build a real derived point, then override the score so the arithmetic is obvious.
    row = make_row(language, rank=1, rating_id=rating, metric_id=f"{rating}-rank", period_start=date(year, 1, 1))
    (point,) = RankPercentile().normalize([row], NormalizationOptions()).points
    return NormalizedPoint(**{**point.__dict__, "score": score})


def _spec(ratings: str = "a,b", weights: str = "1,1", missing: str = "require-all", min_sources: Optional[int] = None):
    return build_composite_spec(
        ratings=ratings,
        metric="rank",
        method="rank-percentile",
        weights=weights,
        missing=missing,
        min_sources=min_sources,
    )


def _inputs(**cells: dict[str, float]) -> dict[tuple[str, int], dict[str, Any]]:
    return {
        (language, 2024): {rating: _point(language, rating, score) for rating, score in ratings.items()}
        for language, ratings in cells.items()
    }


def _run(spec, inputs, languages, years=(2024,)):
    return compute_composite(spec, inputs, languages=languages, years=list(years), display_names={})


def test_composite_weighted_mean_known_values() -> None:
    result = _run(_spec(weights="1,3"), _inputs(py={"a": 1.0, "b": 0.5}), ["py"])
    (point,) = result.points
    assert point.score == pytest.approx(0.625)
    assert [c.effective_weight for c in point.contributions] == pytest.approx([0.25, 0.75])


def test_composite_require_all_gap() -> None:
    result = _run(_spec(), _inputs(py={"a": 1.0}), ["py"])
    assert result.points == []
    (gap,) = result.gaps
    assert (gap.language_id, gap.year, gap.missing_ratings, gap.reason) == ("py", 2024, ("b",), "require-all")


def test_composite_renormalize_rescales_weights() -> None:
    spec = _spec(ratings="a,b,c", weights="1,1,2", missing="renormalize-weights", min_sources=2)
    result = _run(spec, _inputs(py={"a": 1.0, "c": 0.4}), ["py"])
    (point,) = result.points
    assert sum(c.effective_weight for c in point.contributions) == pytest.approx(1.0)
    assert point.score == pytest.approx((1.0 + 2 * 0.4) / 3)
    assert (point.sources_present, point.sources_total) == (2, 3)


def test_composite_renormalize_below_min_sources_is_gap() -> None:
    spec = _spec(ratings="a,b,c", weights="1,1,1", missing="renormalize-weights", min_sources=2)
    result = _run(spec, _inputs(py={"a": 1.0}), ["py"])
    assert result.points == []
    assert result.gaps[0].reason == "below min-sources"


def test_composite_renormalize_zero_weight_present_is_gap() -> None:
    spec = _spec(ratings="a,b", weights="0,1", missing="renormalize-weights", min_sources=1)
    result = _run(spec, _inputs(py={"a": 1.0}), ["py"])
    assert result.points == []
    assert result.gaps[0].reason == "present sources have zero total weight"
    assert result.warnings == ["rating a has weight 0 and does not affect the score"]


def test_composite_drop_language_removes_whole_series() -> None:
    inputs = {
        ("py", 2023): {"a": _point("py", "a", 1.0, 2023), "b": _point("py", "b", 1.0, 2023)},
        ("py", 2024): {"a": _point("py", "a", 1.0)},
        ("rs", 2023): {"a": _point("rs", "a", 0.5, 2023), "b": _point("rs", "b", 0.5, 2023)},
        ("rs", 2024): {"a": _point("rs", "a", 0.5), "b": _point("rs", "b", 0.5)},
    }
    result = _run(_spec(missing="drop-language"), inputs, ["py", "rs"], years=(2023, 2024))
    assert result.dropped_languages == ["py"]
    assert {point.language_id for point in result.points} == {"rs"}
    assert len(result.points) == 2
    assert result.gaps == []


def test_composite_rank_competition_ties() -> None:
    inputs = _inputs(w={"a": 1.0, "b": 1.0}, x={"a": 0.5, "b": 0.5}, y={"a": 0.25, "b": 0.75}, z={"a": 0.0, "b": 0.0})
    result = _run(_spec(), inputs, ["w", "x", "y", "z"])
    assert [(p.language_id, p.composite_rank) for p in result.points] == [("w", 1), ("x", 2), ("y", 2), ("z", 4)]


def test_composite_points_carry_label_and_contributions() -> None:
    spec = _spec(ratings="a,b,c", weights="1,1,1", missing="renormalize-weights", min_sources=1)
    result = _run(spec, _inputs(py={"a": 1.0, "b": 0.0}), ["py"])
    (point,) = result.points
    assert point.label == DERIVED_COMPOSITE_LABEL == "derived composite"
    assert point.is_derived is True
    assert point.derivation_method == spec.describe()
    assert len(point.contributions) == point.sources_present == 2
    assert all(c.normalization_label.startswith("rank_percentile[") for c in point.contributions)
    assert point.contributions[0].source_period_label == "2024-01-01"


def test_composite_contributions_preserve_source_provenance() -> None:
    point_a = replace(_point("py", "a", 1.0), parser_version="parser-42", source_document_id="document-a")
    point_b = replace(_point("py", "b", 0.5), parser_version="parser-43", source_document_id="document-b")
    inputs = {("py", 2024): {"a": point_a, "b": point_b}}
    result = _run(_spec(), inputs, ["py"])
    (point,) = result.points
    assert [(c.parser_version, c.source_document_id) for c in point.contributions] == [
        ("parser-42", "document-a"),
        ("parser-43", "document-b"),
    ]


def test_composite_huge_weights_are_safe() -> None:
    spec = _spec(ratings="a,b", weights="1e308,1e308", missing="require-all")
    result = _run(spec, _inputs(py={"a": 1.0, "b": 0.0}), ["py"])
    (point,) = result.points
    assert point.score == pytest.approx(0.5)
    assert [c.effective_weight for c in point.contributions] == pytest.approx([0.5, 0.5])
