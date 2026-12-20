"""Explicit, opt-in composite index over several ratings.

A composite is always derived: every ingredient (sources, metric, normalization, weights,
missing-data policy) is stated by the user and recorded in ``CompositeSpec.describe()``.
Nothing is defaulted, averaged behind the user's back, or imputed.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Optional, Union

from langrank.analysis.metrics import parse_metric_map
from langrank.analysis.models import MetricKind
from langrank.analysis.normalization import get_normalization_method
from langrank.errors import AnalysisError

#: The single source of the label every composite output unit carries.
DERIVED_COMPOSITE_LABEL = "derived composite"

MetricSelector = Union[str, dict[str, str]]


class MissingDataPolicy(StrEnum):
    """How a composite treats a rating with no point for a language/year. Never imputes."""

    REQUIRE_ALL = "require-all"
    RENORMALIZE_WEIGHTS = "renormalize-weights"
    DROP_LANGUAGE = "drop-language"


@dataclass(frozen=True)
class CompositeSpec:
    """Every user-stated ingredient of a composite; build it with :func:`build_composite_spec`."""

    rating_ids: tuple[str, ...]
    metric_selector: MetricSelector
    method: str
    weights: dict[str, float]
    missing: MissingDataPolicy
    min_sources: Optional[int]
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def method_id(self) -> str:
        """The normalization method's id (e.g. ``rank_percentile``)."""
        return get_normalization_method(self.method).method_id

    def describe(self) -> str:
        """A stable, human-readable derivation label naming every ingredient."""
        weights = ",".join(f"{rating_id}:{self.weights[rating_id]:g}" for rating_id in self.rating_ids)
        text = f"composite[method={self.method_id};weights={weights};missing={self.missing.value}"
        if self.min_sources is not None:
            text += f";min_sources={self.min_sources}"
        return text + "]"


def parse_weights(value: str, rating_ids: Sequence[str]) -> dict[str, float]:
    """Parse a positional weight list aligned with ``rating_ids`` (``"1,1,2"``).

    :raises AnalysisError: On a count mismatch, non-finite/negative weight, or all-zero weights.
    """
    items = [item.strip() for item in value.split(",")]
    if len(items) != len(rating_ids):
        raise AnalysisError(
            f"--weights has {len(items)} value(s) but --ratings has {len(rating_ids)}; give one weight per rating."
        )
    weights: dict[str, float] = {}
    for rating_id, item in zip(rating_ids, items, strict=True):
        try:
            weight = float(item)
        except ValueError as exc:
            raise AnalysisError(f"--weights: {item!r} for {rating_id} is not a number.") from exc
        if not math.isfinite(weight):
            raise AnalysisError(f"--weights: weight for {rating_id} must be finite, got {item!r}.")
        if weight < 0:
            raise AnalysisError(f"--weights: weight for {rating_id} must not be negative, got {item!r}.")
        weights[rating_id] = weight
    if all(weight == 0 for weight in weights.values()):
        raise AnalysisError("--weights: all weights are zero; at least one rating must carry weight.")
    return weights


def parse_metric_selector(value: str, rating_ids: Sequence[str]) -> MetricSelector:
    """Parse ``--metric``: the literal ``rank`` or a map covering exactly the listed ratings.

    :raises AnalysisError: If a map misses or adds a rating.
    """
    text = value.strip()
    if text == "rank":
        return "rank"
    if "=" not in text:
        raise AnalysisError(f"--metric must be 'rank' or rating=metric,... covering every rating; got {value!r}.")
    mapping = parse_metric_map(text, option_name="--metric")
    missing = [rating_id for rating_id in rating_ids if rating_id not in mapping]
    extra = sorted(set(mapping) - set(rating_ids))
    if missing or extra:
        details = []
        if missing:
            details.append(f"missing {', '.join(missing)}")
        if extra:
            details.append(f"not in --ratings: {', '.join(extra)}")
        raise AnalysisError(f"--metric map must cover exactly the listed ratings ({'; '.join(details)}).")
    return mapping


def build_composite_spec(
    *,
    ratings: str,
    metric: str,
    method: str,
    weights: str,
    missing: str,
    min_sources: Optional[int],
) -> CompositeSpec:
    """Validate every composite ingredient and build an immutable spec.

    :raises AnalysisError: With a distinct message for each missing/contradictory ingredient.
    """
    rating_ids = [item.strip() for item in ratings.split(",") if item.strip()]
    if len(rating_ids) < 2:
        raise AnalysisError("A composite needs at least two ratings (--ratings a,b).")
    if len(set(rating_ids)) != len(rating_ids):
        raise AnalysisError(f"Duplicate rating in --ratings: {', '.join(rating_ids)}.")
    parsed_weights = parse_weights(weights, rating_ids)
    selector = parse_metric_selector(metric, rating_ids)
    normalization = get_normalization_method(method)
    if selector == "rank" and normalization.applies_to is not MetricKind.RANK:
        raise AnalysisError(
            f"--normalize {normalization.cli_name} applies to value metrics; '--metric rank' selects rank "
            "metrics. Pass an explicit --metric rating=metric,... map of value metrics."
        )
    try:
        policy = MissingDataPolicy(missing.strip())
    except ValueError as exc:
        allowed = ", ".join(policy.value for policy in MissingDataPolicy)
        raise AnalysisError(f"--missing must be one of: {allowed}; got {missing!r}.") from exc
    if policy is MissingDataPolicy.RENORMALIZE_WEIGHTS:
        if min_sources is None or not 1 <= min_sources <= len(rating_ids):
            raise AnalysisError(
                f"--missing renormalize-weights requires --min-sources K with 1 <= K <= {len(rating_ids)}."
            )
    elif min_sources is not None:
        raise AnalysisError(f"--min-sources only applies to --missing renormalize-weights, not {policy.value}.")
    warnings = tuple(
        f"rating {rating_id} has weight 0 and does not affect the score"
        for rating_id in rating_ids
        if parsed_weights[rating_id] == 0
    )
    return CompositeSpec(
        rating_ids=tuple(rating_ids),
        metric_selector=selector,
        method=normalization.cli_name,
        weights=parsed_weights,
        missing=policy,
        min_sources=min_sources,
        warnings=warnings,
    )
