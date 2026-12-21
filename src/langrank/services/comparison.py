"""Cross-rating comparison: per-rating derived series for one or more languages.

Raw values from different ratings are never compared directly. Each rating's full
per-period population is normalized first (so population rules see every stored rank),
then the requested languages are picked out. Read-only against SQLite.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Optional

from langrank.analysis.metrics import resolve_rank_metric, resolve_value_metric
from langrank.analysis.models import (
    ExcludedRow,
    MetricKind,
    NormalizationOptions,
    NormalizationResult,
    NormalizedPoint,
)
from langrank.analysis.normalization import NormalizationMethod, get_normalization_method
from langrank.db.repository import Database
from langrank.errors import AnalysisError
from langrank.models import MetricDefinition, ProviderMetadata, QueryFilters
from langrank.services.query import QueryService

#: Languages PYPL folds into its combined ``c-cpp`` category.
_PYPL_COMBINED_C = {"c", "c++"}

Window = tuple[Optional[date], Optional[date]]


@dataclass(frozen=True)
class ComparisonRequest:
    """What to compare and how; every choice is explicit."""

    language_ids: list[str]
    rating_ids: list[str]
    method: str
    metric_overrides: dict[str, str] = field(default_factory=dict)
    options: NormalizationOptions = field(default_factory=NormalizationOptions)
    since: Optional[date] = None
    until: Optional[date] = None
    years: Optional[int] = None


@dataclass(frozen=True)
class ComparisonSeries:
    """The derived points of one rating, for the requested languages only."""

    rating_id: str
    metric_id: str
    window: Window
    points: list[NormalizedPoint]
    periods: tuple[date, ...] = ()


@dataclass(frozen=True)
class ComparisonResult:
    """Derived series per rating, plus everything that did not produce a point."""

    method_id: str
    series: list[ComparisonSeries]
    excluded: list[ExcludedRow]
    warnings: list[str]
    missing: list[tuple[str, str]]


def rating_definitions(
    database: Database,
    rating_id: str,
    provider_metadata: Optional[Mapping[str, ProviderMetadata]] = None,
) -> tuple[list[MetricDefinition], Optional[str]]:
    """Return stored definitions, falling back only when the rating is unfetched."""
    stored_rating = database.get_rating(rating_id)
    if stored_rating is not None:
        return database.list_metrics(rating_id), str(stored_rating["default_metric"])
    metadata = (provider_metadata or {}).get(rating_id)
    if metadata is None:
        return [], None
    return metadata.metrics, metadata.default_metric


def resolve_metric(
    database: Database,
    rating_id: str,
    method: NormalizationMethod,
    override: Optional[str],
    provider_metadata: Optional[Mapping[str, ProviderMetadata]] = None,
) -> str:
    """Resolve the metric a method should read for ``rating_id`` (rank or value kind).

    :param database: Source of metric definitions and the rating's default metric.
    :param rating_id: Rating to resolve.
    :param method: Normalization method; its ``applies_to`` selects rank vs value metrics.
    :param override: Explicit metric id from ``--metric-map``.
    :param provider_metadata: Optional metadata for unfetched ratings only.
    :returns: The metric id to read.
    """
    metrics, default_metric = rating_definitions(database, rating_id, provider_metadata)
    if method.applies_to is MetricKind.VALUE:
        return resolve_value_metric(rating_id, metrics, default_metric or "", override)
    return resolve_rank_metric(rating_id, metrics, override)


def validate_ratings(
    database: Database,
    rating_ids: list[str],
    metric_overrides: dict[str, str],
    provider_metadata: Optional[Mapping[str, ProviderMetadata]] = None,
) -> None:
    """Reject duplicate or unknown ratings and overrides for ratings not requested."""
    if len(set(rating_ids)) != len(rating_ids):
        raise AnalysisError(f"Duplicate ratings in request: {', '.join(rating_ids)}.")
    available_metadata = provider_metadata or {}
    unknown = [
        rating_id
        for rating_id in rating_ids
        if database.get_rating(rating_id) is None and rating_id not in available_metadata
    ]
    if unknown:
        raise AnalysisError(
            f"Unknown or never-fetched rating(s): {', '.join(unknown)}. Run 'langrank fetch <rating>' first."
        )
    stray = sorted(set(metric_overrides) - set(rating_ids))
    if stray:
        raise AnalysisError(f"--metric-map names rating(s) not in --ratings: {', '.join(stray)}.")


def normalize_rating(
    database: Database,
    *,
    rating_id: str,
    metric_id: str,
    method: NormalizationMethod,
    options: NormalizationOptions,
    since: Optional[date],
    until: Optional[date],
) -> NormalizationResult:
    """Normalize one rating's **full** per-period population within a window.

    Every language is read (no language filter) so population rules such as the
    ``max_rank`` fallback see every stored rank; callers filter points afterwards.
    """
    rows = database.query_analysis_rows(rating_id=rating_id, metric_id=metric_id, since=since, until=until)
    return method.normalize(rows, options)


def with_orientation(
    database: Database,
    options: NormalizationOptions,
    rating_ids: list[str],
    provider_metadata: Optional[Mapping[str, ProviderMetadata]] = None,
) -> NormalizationOptions:
    """Add lower-is-better metrics (from metric definitions) to ``inverted_metrics``."""
    inverted = {
        metric.id
        for rating_id in rating_ids
        for metric in rating_definitions(database, rating_id, provider_metadata)[0]
        if not metric.higher_is_better
    }
    return replace(options, inverted_metrics=options.inverted_metrics | frozenset(inverted))


def validate_population_overrides(options: NormalizationOptions, rating_ids: list[str]) -> None:
    """Reject population overrides for ratings outside the current analysis."""
    stray = sorted(set(options.population_overrides) - set(rating_ids))
    if stray:
        raise AnalysisError(f"--rank-population names rating(s) not in --ratings: {', '.join(stray)}.")


def resolve_rating_window(
    query: QueryService,
    rating_id: str,
    metric_id: str,
    since: Optional[date],
    until: Optional[date],
    years: Optional[int],
) -> Window:
    """Resolve ``since/until/years`` for one rating through ``QueryService`` (single source of truth)."""
    resolved = query.resolve_filters(
        QueryFilters(rating_id=rating_id, metric_id=metric_id, since=since, until=until, years=years)
    )
    return resolved.filters.since, resolved.filters.until


class ComparisonService:
    """Orchestrates metric resolution, window resolution and normalization per rating."""

    def __init__(self, database: Database, provider_metadata: Optional[Mapping[str, ProviderMetadata]] = None) -> None:
        self._database = database
        self._query = QueryService(database)
        self._provider_metadata = provider_metadata or {}

    def compare(self, request: ComparisonRequest) -> ComparisonResult:
        """Compare languages across ratings using one explicit normalization method.

        :param request: Languages, ratings (at least two), method and options.
        :returns: One derived series per rating, with warnings, exclusions and gaps.
        :raises AnalysisError: On an invalid request or a normalization failure.
        """
        if len(request.rating_ids) < 2:
            raise AnalysisError("Cross-rating comparison needs at least two ratings (--ratings a,b).")
        if not request.language_ids:
            raise AnalysisError("Cross-rating comparison needs at least one language.")
        if request.since is not None and request.until is not None and request.since > request.until:
            raise AnalysisError(f"--since {request.since} is after --until {request.until}.")
        validate_ratings(self._database, request.rating_ids, request.metric_overrides, self._provider_metadata)
        validate_population_overrides(request.options, request.rating_ids)
        method = get_normalization_method(request.method)
        options = with_orientation(self._database, request.options, request.rating_ids, self._provider_metadata)
        wanted = set(request.language_ids)
        series: list[ComparisonSeries] = []
        excluded: list[ExcludedRow] = []
        warnings: list[str] = []
        missing: list[tuple[str, str]] = []
        for rating_id in request.rating_ids:
            metric_id = resolve_metric(
                self._database,
                rating_id,
                method,
                request.metric_overrides.get(rating_id),
                self._provider_metadata,
            )
            window = self.resolve_window(rating_id, metric_id, request.since, request.until, request.years)
            result = normalize_rating(
                self._database,
                rating_id=rating_id,
                metric_id=metric_id,
                method=method,
                options=options,
                since=window[0],
                until=window[1],
            )
            points = [point for point in result.points if point.language_id in wanted]
            periods = tuple(
                sorted(
                    {
                        row.period_start
                        for row in self._database.query_analysis_rows(
                            rating_id=rating_id,
                            metric_id=metric_id,
                            since=window[0],
                            until=window[1],
                        )
                    }
                )
            )
            series.append(
                ComparisonSeries(
                    rating_id=rating_id,
                    metric_id=metric_id,
                    window=window,
                    points=points,
                    periods=periods,
                )
            )
            warnings.extend(result.warnings)
            excluded.extend(item for item in result.excluded if item.row.language_id in wanted)
            present = {point.language_id for point in points}
            for language_id in request.language_ids:
                if language_id in present:
                    continue
                missing.append((rating_id, language_id))
                if rating_id == "pypl" and language_id in _PYPL_COMBINED_C:
                    warnings.append("pypl reports C/C++ as combined category 'c-cpp'; it is not split.")
        return ComparisonResult(
            method_id=method.method_id, series=series, excluded=excluded, warnings=warnings, missing=missing
        )

    def resolve_window(
        self,
        rating_id: str,
        metric_id: str,
        since: Optional[date],
        until: Optional[date],
        years: Optional[int],
    ) -> Window:
        """Resolve the window of one rating (delegates to :func:`resolve_rating_window`)."""
        return resolve_rating_window(self._query, rating_id, metric_id, since, until, years)
