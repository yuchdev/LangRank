"""Composite index service: normalize per rating, align to an annual grid, combine.

Each rating is normalized on its native periods (so ``n`` is that publication's
population), then one normalized point per rating per year is taken from the latest
period in that year - the same rule as snapshot selection. Months are never averaged
into a year, and nothing is interpolated or persisted.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Optional

from langrank.analysis.composite import CompositeResult, CompositeSpec, compute_composite
from langrank.analysis.models import NormalizationOptions, NormalizedPoint
from langrank.analysis.normalization import get_normalization_method
from langrank.db.repository import Database
from langrank.errors import AnalysisError
from langrank.services.comparison import (
    normalize_rating,
    resolve_metric,
    resolve_rating_window,
    validate_ratings,
    with_orientation,
)
from langrank.services.query import QueryService

_PYPL_C = {"c", "c++"}


@dataclass(frozen=True)
class CompositeRequest:
    """A validated spec plus the language selection, window and normalization options."""

    spec: CompositeSpec
    language_ids: list[str] = field(default_factory=list)
    top: Optional[int] = None
    since: Optional[date] = None
    until: Optional[date] = None
    years: Optional[int] = None
    options: NormalizationOptions = field(default_factory=NormalizationOptions)


def _align_by_year(points: Sequence[NormalizedPoint], years: Sequence[int]) -> dict[tuple[str, int], NormalizedPoint]:
    """Pick one point per language per year from a single rating's points.

    Same rule as ``select_reference_period`` with a YEAR target: the reference period is
    the latest normalized ``period_start`` within the year, and a language's point is
    taken only from that period - never from an earlier month, never an average.
    """
    wanted = set(years)
    by_year: dict[int, list[NormalizedPoint]] = {}
    for point in points:
        if point.period_start.year in wanted:
            by_year.setdefault(point.period_start.year, []).append(point)
    aligned: dict[tuple[str, int], NormalizedPoint] = {}
    for year, year_points in by_year.items():
        reference = max(point.period_start for point in year_points)
        for point in year_points:
            if point.period_start == reference:
                aligned[(point.language_id, year)] = point
    return aligned


class CompositeService:
    """Computes an explicit, derived composite index. Read-only."""

    def __init__(self, database: Database) -> None:
        self._database = database
        self._query = QueryService(database)

    def compute(self, request: CompositeRequest) -> CompositeResult:
        """Compute composite points for the requested languages on an annual grid.

        Composite ranks are computed over every language with stored data, then the
        result is filtered to the requested languages (no re-ranking within a subset).

        :raises AnalysisError: On an invalid request.
        """
        spec = request.spec
        if request.language_ids and request.top is not None:
            raise AnalysisError("Use either --languages or --top, not both.")
        if request.since is not None and request.until is not None and request.since > request.until:
            raise AnalysisError(f"--since {request.since} is after --until {request.until}.")
        rating_ids = list(spec.rating_ids)
        validate_ratings(self._database, rating_ids, {})
        method = get_normalization_method(spec.method)
        options = with_orientation(self._database, request.options, rating_ids)
        selector = spec.metric_selector
        warnings: list[str] = []
        per_rating: dict[str, list[NormalizedPoint]] = {}
        grid: set[int] = set()
        for rating_id in rating_ids:
            override = None if isinstance(selector, str) else selector[rating_id]
            metric_id = resolve_metric(self._database, rating_id, method, override)
            since, until = resolve_rating_window(
                self._query, rating_id, metric_id, request.since, request.until, request.years
            )
            result = normalize_rating(
                self._database,
                rating_id=rating_id,
                metric_id=metric_id,
                method=method,
                options=options,
                since=since,
                until=until,
            )
            warnings.extend(result.warnings)
            per_rating[rating_id] = result.points
            data_years = [point.period_start.year for point in result.points]
            if not data_years and (since is None or until is None):
                continue
            low = since.year if since is not None else min(data_years)
            high = until.year if until is not None else max(data_years)
            grid.update(range(low, high + 1))
        if request.since is not None:
            grid = {year for year in grid if year >= request.since.year}
        if request.until is not None:
            grid = {year for year in grid if year <= request.until.year}
        years = sorted(grid)
        inputs: dict[tuple[str, int], dict[str, NormalizedPoint]] = {}
        display_names: dict[str, str] = {}
        for rating_id, points in per_rating.items():
            for key, point in _align_by_year(points, years).items():
                inputs.setdefault(key, {})[rating_id] = point
                display_names.setdefault(point.language_id, point.display_name)
        population = sorted({language_id for language_id, _year in inputs})
        for language_id in request.language_ids:
            if language_id not in display_names:
                language = self._database.find_language(language_id)
                display_names[language_id] = str(language["display_name"]) if language is not None else language_id
        result = compute_composite(
            spec,
            inputs,
            languages=sorted(set(population) | set(request.language_ids)),
            years=years,
            display_names=display_names,
        )
        selected = self._select_languages(request, result, years)
        if selected is not None:
            result = replace(
                result,
                points=[point for point in result.points if point.language_id in selected],
                gaps=[gap for gap in result.gaps if gap.language_id in selected],
                dropped_languages=(
                    [language_id for language_id in result.dropped_languages if language_id in selected]
                    if request.language_ids
                    else result.dropped_languages
                ),
            )
        if "pypl" in rating_ids and _PYPL_C & set(request.language_ids):
            warnings.append("pypl reports C/C++ as combined category 'c-cpp'; it is not split.")
        merged = list(dict.fromkeys([*warnings, *result.warnings]))
        return replace(result, warnings=merged)

    @staticmethod
    def _select_languages(request: CompositeRequest, result: CompositeResult, years: list[int]) -> Optional[set[str]]:
        if request.language_ids:
            return set(request.language_ids)
        if request.top is not None:
            if not years:
                return set()
            latest = years[-1]
            return {
                point.language_id
                for point in result.points
                if point.year == latest and point.composite_rank <= request.top
            }
        return None
