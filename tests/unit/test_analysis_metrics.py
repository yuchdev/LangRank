from __future__ import annotations

from pathlib import Path

import pytest

from langrank.analysis import parse_int_map, parse_metric_map, resolve_rank_metric
from langrank.errors import AnalysisError
from langrank.models import MetricDefinition
from langrank.providers import ProviderRegistry


def _metric(metric_id: str, unit: str) -> MetricDefinition:
    return MetricDefinition(
        id=metric_id,
        rating_id="x",
        display_name=metric_id,
        unit=unit,
        higher_is_better=True,
        description="",
    )


@pytest.mark.parametrize(
    ("rating_id", "expected"),
    [
        ("tiobe", "tiobe-rank"),
        ("pypl", "pypl-rank"),
        ("redmonk", "redmonk-rank"),
        ("stackoverflow-survey", "stackoverflow-survey-rank"),
        ("demo", "rank"),
    ],
)
def test_resolve_rank_metric_picks_unique_rank_unit(tmp_path: Path, rating_id: str, expected: str) -> None:
    metrics = ProviderRegistry(tmp_path).get(rating_id).metadata().metrics
    assert resolve_rank_metric(rating_id, metrics) == expected


def test_resolve_rank_metric_override_must_exist() -> None:
    metrics = [_metric("a-rank", "rank"), _metric("a-share", "percent")]
    assert resolve_rank_metric("a", metrics, "a-share") == "a-share"
    with pytest.raises(AnalysisError, match="a-rank, a-share"):
        resolve_rank_metric("a", metrics, "nope")


def test_resolve_rank_metric_no_rank_metric_raises() -> None:
    with pytest.raises(AnalysisError, match="--metric-map"):
        resolve_rank_metric("a", [_metric("a-share", "percent")])


def test_resolve_rank_metric_ambiguous_raises() -> None:
    metrics = [_metric("a-rank", "rank"), _metric("a-other-rank", "rank")]
    with pytest.raises(AnalysisError, match="a-other-rank, a-rank"):
        resolve_rank_metric("a", metrics)


def test_parse_metric_map_valid_and_empty() -> None:
    assert parse_metric_map(None) == {}
    assert parse_metric_map("") == {}
    assert parse_metric_map(" tiobe = tiobe-rank , pypl=pypl-rank ") == {
        "tiobe": "tiobe-rank",
        "pypl": "pypl-rank",
    }
    with pytest.raises(AnalysisError, match="malformed"):
        parse_metric_map("tiobe")


@pytest.mark.parametrize("value", ["tiobe=0", "tiobe=-3", "tiobe=x", "tiobe=5,tiobe=6", "=5"])
def test_parse_int_map_rejects_non_positive(value: str) -> None:
    with pytest.raises(AnalysisError, match="--rank-population"):
        parse_int_map(value, option_name="--rank-population")


def test_parse_int_map_valid() -> None:
    assert parse_int_map("tiobe=50, pypl=28", option_name="--rank-population") == {"tiobe": 50, "pypl": 28}


def test_resolve_value_metric_rules() -> None:
    from langrank.analysis import resolve_value_metric

    metrics = [_metric("a-rank", "rank"), _metric("a-share", "percent"), _metric("a-count", "count")]
    assert resolve_value_metric("a", metrics, "a-share") == "a-share"
    assert resolve_value_metric("a", metrics, "a-rank", "a-count") == "a-count"
    with pytest.raises(AnalysisError, match="not available"):
        resolve_value_metric("a", metrics, "a-share", "nope")
    with pytest.raises(AnalysisError, match="is a rank metric"):
        resolve_value_metric("a", metrics, "a-share", "a-rank")
    with pytest.raises(AnalysisError, match="several value metrics"):
        resolve_value_metric("a", metrics, "a-rank")
    assert resolve_value_metric("a", metrics[:2], "a-rank") == "a-share"
    with pytest.raises(AnalysisError, match="no value metric"):
        resolve_value_metric("a", metrics[:1], "a-rank")
