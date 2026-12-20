"""Metric resolution and option-map parsing for cross-rating analysis.

Pure helpers: no DB access, no I/O. Callers pass the metric definitions they read.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Optional

from langrank.errors import AnalysisError
from langrank.models import MetricDefinition


def resolve_rank_metric(
    rating_id: str,
    metrics: Sequence[MetricDefinition],
    override: Optional[str] = None,
) -> str:
    """Return the id of ``rating_id``'s rank metric.

    Interim rule. Replace the ``unit == 'rank'`` test with the metric-role lookup from
    Milestone 0006 Task 01.0 once it lands; callers must not re-implement this.

    :param rating_id: Rating whose rank metric is resolved (used in error messages).
    :param metrics: Every metric definition registered for the rating.
    :param override: Explicit metric id from ``--metric-map``; must exist for the rating.
    :returns: The resolved metric id.
    :raises AnalysisError: If the override is unknown, or zero/several rank metrics exist.
    """
    available = sorted(metric.id for metric in metrics)
    if override is not None:
        if override not in available:
            raise AnalysisError(
                f"Metric '{override}' is not available for {rating_id}. Available: {', '.join(available) or '(none)'}"
            )
        return override
    candidates = sorted(metric.id for metric in metrics if metric.unit == "rank")
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise AnalysisError(
            f"{rating_id} has no rank metric (unit 'rank'). "
            f"Pass --metric-map {rating_id}=<metric>. Available: {', '.join(available) or '(none)'}"
        )
    raise AnalysisError(
        f"{rating_id} has several rank metrics: {', '.join(candidates)}. "
        f"Choose one with --metric-map {rating_id}=<metric>."
    )


def resolve_value_metric(
    rating_id: str,
    metrics: Sequence[MetricDefinition],
    default_metric: str,
    override: Optional[str] = None,
) -> str:
    """Return the id of ``rating_id``'s value (non-rank) metric for value normalizations.

    Interim rule, same caveat as :func:`resolve_rank_metric`: replace with the metric-role
    lookup from Milestone 0006 Task 01.0 once it lands.

    Resolution: an explicit ``override`` wins (must exist and must not be rank-unit); else
    the provider's ``default_metric`` when its unit is not ``rank``; else the unique
    non-rank metric.

    :param rating_id: Rating whose value metric is resolved (used in error messages).
    :param metrics: Every metric definition registered for the rating.
    :param default_metric: The provider's declared default metric id.
    :param override: Explicit metric id from ``--metric-map``.
    :returns: The resolved metric id.
    :raises AnalysisError: If no single non-rank metric can be chosen.
    """
    by_id = {metric.id: metric for metric in metrics}
    available = sorted(by_id)
    if override is not None:
        if override not in by_id:
            raise AnalysisError(
                f"Metric '{override}' is not available for {rating_id}. Available: {', '.join(available) or '(none)'}"
            )
        if by_id[override].unit == "rank":
            raise AnalysisError(
                f"Metric '{override}' of {rating_id} is a rank metric; value normalizations need a value metric."
            )
        return override
    default = by_id.get(default_metric)
    if default is not None and default.unit != "rank":
        return default.id
    candidates = sorted(metric.id for metric in metrics if metric.unit != "rank")
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise AnalysisError(f"{rating_id} has no value metric; it can only be compared by rank.")
    raise AnalysisError(
        f"{rating_id} has several value metrics: {', '.join(candidates)}. "
        f"Choose one with --metric-map {rating_id}=<metric>."
    )


def _split_pairs(value: Optional[str], option_name: str) -> list[tuple[str, str]]:
    if value is None or not value.strip():
        return []
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in value.split(","):
        entry = entry.strip()
        if not entry:
            continue
        key, sep, item = entry.partition("=")
        key, item = key.strip(), item.strip()
        if not sep or not key or not item:
            raise AnalysisError(f"{option_name}: malformed entry {entry!r}; expected key=value.")
        if key in seen:
            raise AnalysisError(f"{option_name}: duplicate key {key!r}.")
        seen.add(key)
        pairs.append((key, item))
    return pairs


def parse_metric_map(value: Optional[str], *, option_name: str = "--metric-map") -> dict[str, str]:
    """Parse ``"tiobe=tiobe-rank,pypl=pypl-rank"`` into a dict.

    :param value: Raw option value; ``None`` or empty yields ``{}``.
    :param option_name: Option name used in error messages.
    :returns: Mapping of rating id to metric id.
    :raises AnalysisError: On a malformed pair or a duplicate key.
    """
    return dict(_split_pairs(value, option_name))


def parse_int_map(value: Optional[str], *, option_name: str) -> dict[str, int]:
    """Parse ``"tiobe=50,pypl=28"`` into a dict of positive integers.

    :param value: Raw option value; ``None`` or empty yields ``{}``.
    :param option_name: Option name used in error messages.
    :returns: Mapping of key to positive integer.
    :raises AnalysisError: On a malformed pair, duplicate key, or non-positive/non-integer value.
    """
    result: dict[str, int] = {}
    for key, item in _split_pairs(value, option_name):
        try:
            number = int(item)
        except ValueError as exc:
            raise AnalysisError(f"{option_name}: value for {key!r} must be an integer, got {item!r}.") from exc
        if number <= 0:
            raise AnalysisError(f"{option_name}: value for {key!r} must be positive, got {number}.")
        result[key] = number
    return result
