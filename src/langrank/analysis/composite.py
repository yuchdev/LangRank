"""Explicit, opt-in composite index over several ratings.

A composite is always derived: every ingredient (sources, metric, normalization, weights,
missing-data policy) is stated by the user and recorded in ``CompositeSpec.describe()``.
Nothing is defaulted, averaged behind the user's back, or imputed.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Optional, Union

from langrank.analysis.metrics import parse_metric_map
from langrank.analysis.models import MetricKind, NormalizedPoint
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


#: ``(language_id, year) -> {rating_id: point}``: one aligned normalized point per rating.
AlignedInputs = Mapping[tuple[str, int], Mapping[str, NormalizedPoint]]


@dataclass(frozen=True)
class Contribution:
    """One rating's share of a composite score, traceable to one stored observation."""

    rating_id: str
    metric_id: str
    source_period_label: str
    source_period_start: date
    raw_rank: Optional[int]
    raw_value: Optional[float]
    normalized_score: float
    normalization_label: str
    weight: float
    effective_weight: float
    parser_version: str = ""
    source_document_id: Optional[str] = None


@dataclass(frozen=True)
class CompositePoint:
    """A derived composite score for one language and year."""

    language_id: str
    display_name: str
    year: int
    score: float
    composite_rank: int
    sources_present: int
    sources_total: int
    contributions: tuple[Contribution, ...]
    derivation_method: str
    is_derived: bool = True
    label: str = DERIVED_COMPOSITE_LABEL


@dataclass(frozen=True)
class CompositeGap:
    """A language/year with no composite score, and why (never filled)."""

    language_id: str
    year: int
    missing_ratings: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class CompositeResult:
    """Composite points plus every gap, dropped language and warning."""

    spec: CompositeSpec
    points: list[CompositePoint]
    gaps: list[CompositeGap]
    dropped_languages: list[str]
    warnings: list[str]


def _weighted(
    spec: CompositeSpec, points: Mapping[str, NormalizedPoint], used: Sequence[str]
) -> Optional[tuple[float, tuple[Contribution, ...]]]:
    used_weights = [spec.weights[rating_id] for rating_id in used]
    scale = max(used_weights, default=0.0)
    if scale == 0:
        return None
    scaled_weights = [weight / scale for weight in used_weights]
    total = math.fsum(scaled_weights)
    if total == 0:
        return None
    contributions = tuple(
        Contribution(
            rating_id=rating_id,
            metric_id=points[rating_id].metric_id,
            source_period_label=points[rating_id].period_label,
            source_period_start=points[rating_id].period_start,
            raw_rank=points[rating_id].raw_rank,
            raw_value=points[rating_id].raw_value,
            normalized_score=points[rating_id].score,
            normalization_label=points[rating_id].derivation_method,
            weight=spec.weights[rating_id],
            effective_weight=scaled_weight / total,
            parser_version=points[rating_id].parser_version,
            source_document_id=points[rating_id].source_document_id,
        )
        for rating_id, scaled_weight in zip(used, scaled_weights, strict=True)
    )
    score = math.fsum(contribution.normalized_score * contribution.effective_weight for contribution in contributions)
    return score, contributions


def _assign_ranks(cells: list[tuple[str, int, float, tuple[Contribution, ...], int]]) -> dict[tuple[str, int], int]:
    """Competition ranking ("1, 2, 2, 4") per year by descending score."""
    ranks: dict[tuple[str, int], int] = {}
    by_year: dict[int, list[tuple[str, float]]] = {}
    for language_id, year, score, _contributions, _present in cells:
        by_year.setdefault(year, []).append((language_id, round(score, 12)))
    for year, entries in by_year.items():
        entries.sort(key=lambda item: (-item[1], item[0]))
        previous: Optional[float] = None
        rank = 0
        for position, (language_id, score) in enumerate(entries, start=1):
            if score != previous:
                rank = position
                previous = score
            ranks[(language_id, year)] = rank
    return ranks


def compute_composite(
    spec: CompositeSpec,
    inputs: AlignedInputs,
    *,
    languages: Sequence[str],
    years: Sequence[int],
    display_names: Mapping[str, str],
) -> CompositeResult:
    """Combine aligned normalized points into composite scores under ``spec``'s policy.

    ``score = sum(w_i * s_i) / sum(w_i)`` over the ratings used. No value is imputed:
    a cell that cannot be scored becomes an explicit :class:`CompositeGap` (or, under
    ``drop-language``, its whole language is removed and listed).

    :returns: Points ordered by ``(year, composite_rank, language_id)``.
    """
    dropped: list[str] = []
    if spec.missing is MissingDataPolicy.DROP_LANGUAGE:
        for language_id in languages:
            cells = (inputs.get((language_id, year), {}) for year in years)
            if any(set(spec.rating_ids) - set(cell) for cell in cells):
                dropped.append(language_id)
    scored: list[tuple[str, int, float, tuple[Contribution, ...], int]] = []
    gaps: list[CompositeGap] = []
    for language_id in languages:
        if language_id in dropped:
            continue
        for year in years:
            available = inputs.get((language_id, year), {})
            present = [rating_id for rating_id in spec.rating_ids if rating_id in available]
            missing = tuple(rating_id for rating_id in spec.rating_ids if rating_id not in available)
            if missing and spec.missing is MissingDataPolicy.REQUIRE_ALL:
                gaps.append(CompositeGap(language_id, year, missing, "require-all"))
                continue
            if spec.missing is MissingDataPolicy.RENORMALIZE_WEIGHTS and len(present) < (spec.min_sources or 0):
                gaps.append(CompositeGap(language_id, year, missing, "below min-sources"))
                continue
            outcome = _weighted(spec, available, present)
            if outcome is None:
                gaps.append(CompositeGap(language_id, year, missing, "present sources have zero total weight"))
                continue
            score, contributions = outcome
            scored.append((language_id, year, score, contributions, len(present)))
    ranks = _assign_ranks(scored)
    label = spec.describe()
    points = [
        CompositePoint(
            language_id=language_id,
            display_name=display_names.get(language_id, language_id),
            year=year,
            score=score,
            composite_rank=ranks[(language_id, year)],
            sources_present=present_count,
            sources_total=len(spec.rating_ids),
            contributions=contributions,
            derivation_method=label,
        )
        for language_id, year, score, contributions, present_count in scored
    ]
    points.sort(key=lambda point: (point.year, point.composite_rank, point.language_id))
    gaps.sort(key=lambda gap: (gap.year, gap.language_id))
    return CompositeResult(spec=spec, points=points, gaps=gaps, dropped_languages=dropped, warnings=list(spec.warnings))
