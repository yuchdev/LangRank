from __future__ import annotations

from typing import Any, Optional

import pytest

from langrank.analysis.composite import MissingDataPolicy, build_composite_spec
from langrank.errors import AnalysisError

PLAN_RATINGS = "tiobe,pypl,redmonk,github,stackoverflow-survey"


def _spec(**overrides: Any):
    kwargs: dict[str, Any] = {
        "ratings": "tiobe,pypl,redmonk",
        "metric": "rank",
        "method": "rank-percentile",
        "weights": "1,1,1",
        "missing": "require-all",
        "min_sources": None,
    }
    kwargs.update(overrides)
    return build_composite_spec(**kwargs)


def test_build_spec_valid_plan_example() -> None:
    spec = _spec(ratings=PLAN_RATINGS, weights="1,1,1,2,2")
    assert spec.rating_ids == ("tiobe", "pypl", "redmonk", "github", "stackoverflow-survey")
    assert spec.weights["github"] == 2.0
    assert spec.missing is MissingDataPolicy.REQUIRE_ALL
    assert spec.describe() == (
        "composite[method=rank_percentile;weights=tiobe:1,pypl:1,redmonk:1,github:2,"
        "stackoverflow-survey:2;missing=require-all]"
    )
    assert spec.warnings == ()


def test_build_spec_weight_count_mismatch() -> None:
    with pytest.raises(AnalysisError, match="2 value"):
        _spec(weights="1,1")


@pytest.mark.parametrize(
    ("weights", "match"),
    [
        ("1,-1,1", "negative"),
        ("1,nan,1", "finite"),
        ("1,inf,1", "finite"),
        ("0,0,0", "all weights are zero"),
        ("1,x,1", "not a number"),
    ],
)
def test_build_spec_rejects_negative_nan_and_all_zero(weights: str, match: str) -> None:
    with pytest.raises(AnalysisError, match=match):
        _spec(weights=weights)


@pytest.mark.parametrize(
    "metric",
    ["tiobe=tiobe-rank,pypl=pypl-rank", "tiobe=tiobe-rank,pypl=pypl-rank,redmonk=redmonk-rank,github=github-rank"],
)
def test_build_spec_metric_map_must_cover_ratings(metric: str) -> None:
    with pytest.raises(AnalysisError, match="cover exactly"):
        _spec(metric=metric)


def test_build_spec_metric_map_and_garbage() -> None:
    spec = _spec(metric="tiobe=tiobe-rank,pypl=pypl-rank,redmonk=redmonk-rank")
    assert spec.metric_selector == {"tiobe": "tiobe-rank", "pypl": "pypl-rank", "redmonk": "redmonk-rank"}
    with pytest.raises(AnalysisError, match="'rank' or"):
        _spec(metric="share")


def test_build_spec_rejects_normalize_none() -> None:
    with pytest.raises(AnalysisError, match="not allowed"):
        _spec(method="none")
    with pytest.raises(AnalysisError, match="Unknown normalization"):
        _spec(method="mean")


def test_build_spec_rejects_value_method_with_rank_metric() -> None:
    with pytest.raises(AnalysisError, match="value metrics"):
        _spec(method="minmax")


def test_build_spec_rejects_unknown_policy() -> None:
    with pytest.raises(AnalysisError, match="require-all, renormalize-weights, drop-language"):
        _spec(missing="impute")


@pytest.mark.parametrize("min_sources", [None, 0, 4])
def test_build_spec_renormalize_requires_min_sources(min_sources: Optional[int]) -> None:
    with pytest.raises(AnalysisError, match="--min-sources"):
        _spec(missing="renormalize-weights", min_sources=min_sources)


def test_build_spec_renormalize_valid() -> None:
    spec = _spec(missing="renormalize-weights", min_sources=2)
    assert spec.describe().endswith(";missing=renormalize-weights;min_sources=2]")


@pytest.mark.parametrize("missing", ["require-all", "drop-language"])
def test_build_spec_min_sources_with_other_policy_rejected(missing: str) -> None:
    with pytest.raises(AnalysisError, match="only applies"):
        _spec(missing=missing, min_sources=2)


def test_build_spec_rejects_few_or_duplicate_ratings() -> None:
    with pytest.raises(AnalysisError, match="at least two"):
        _spec(ratings="tiobe", weights="1")
    with pytest.raises(AnalysisError, match="Duplicate"):
        _spec(ratings="tiobe,tiobe,pypl")


def test_build_spec_zero_weight_warns() -> None:
    spec = _spec(weights="1,0,1")
    assert spec.warnings == ("rating pypl has weight 0 and does not affect the score",)
