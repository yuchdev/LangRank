"""Pure normalization methods that turn per-rating rows into comparable derived scores.

No I/O and no DB access: every method takes ``AnalysisRow``s and returns a
:class:`NormalizationResult`. Normalized values are compute-on-read and never persisted.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Optional, Protocol, runtime_checkable

from langrank.analysis.models import (
    ExcludedRow,
    MetricKind,
    NormalizationOptions,
    NormalizationResult,
    NormalizedPoint,
    PopulationSource,
)
from langrank.db.repository import AnalysisRow
from langrank.errors import AnalysisError
from langrank.models import Granularity

GroupKey = tuple[str, str, date, Granularity]


@runtime_checkable
class NormalizationMethod(Protocol):
    """A cross-rating normalization method."""

    method_id: str
    cli_name: str
    applies_to: MetricKind

    def normalize(self, rows: Sequence[AnalysisRow], options: NormalizationOptions) -> NormalizationResult:
        """Normalize ``rows`` into derived points."""
        ...


def rank_percentile_score(rank: int, population: int) -> float:
    """Return ``1 - (rank - 1) / max(population - 1, 1)``: 1.0 = best, 0.0 = worst.

    :param rank: 1-based rank within the population.
    :param population: Ranked population size ``n`` (``n = 1`` scores 1.0).
    :returns: The score in ``[0.0, 1.0]`` when ``1 <= rank <= population``.
    """
    return 1.0 - (rank - 1) / max(population - 1, 1)


def group_rows(rows: Sequence[AnalysisRow]) -> dict[GroupKey, list[AnalysisRow]]:
    """Group rows by ``(rating_id, metric_id, period_start, granularity)``.

    :param rows: Source rows, possibly spanning several ratings and periods.
    :returns: Groups in first-seen order.
    """
    groups: dict[GroupKey, list[AnalysisRow]] = defaultdict(list)
    for row in rows:
        groups[(row.rating_id, row.metric_id, row.period_start, row.granularity)].append(row)
    return groups


def chain_derivation(label: str, row: AnalysisRow) -> str:
    """Append the source row's own derivation, if any, to a derivation label."""
    if row.is_derived:
        return f"{label}<-{row.derivation_method or 'provider-derived'}"
    return label


def sort_points(points: list[NormalizedPoint]) -> list[NormalizedPoint]:
    """Deterministic output order: ``rating_id, period_start, language_id``."""
    return sorted(points, key=lambda point: (point.rating_id, point.period_start, point.language_id))


def publication_periods(rows: Sequence[AnalysisRow]) -> tuple[date, ...]:
    """Complete published timeline, including periods that produce no normalized point."""
    return tuple(sorted({row.period_start for row in rows}))


def make_point(
    row: AnalysisRow,
    *,
    score: float,
    method_id: str,
    derivation_method: str,
    population: Optional[int] = None,
    population_source: Optional[PopulationSource] = None,
) -> NormalizedPoint:
    """Build a derived point from its single source row (dates copied, never shifted)."""
    return NormalizedPoint(
        rating_id=row.rating_id,
        metric_id=row.metric_id,
        language_id=row.language_id,
        display_name=row.display_name,
        period_start=row.period_start,
        period_end=row.period_end,
        period_label=row.period_label,
        granularity=row.granularity,
        raw_rank=row.rank,
        raw_value=row.value,
        score=score,
        method_id=method_id,
        population=population,
        population_source=population_source,
        derivation_method=chain_derivation(derivation_method, row),
        source_is_derived=row.is_derived,
        source_url=row.source_url,
        parser_version=row.parser_version,
        source_document_id=row.source_document_id,
    )


class RankPercentile:
    """``rank_percentile``: position within a rating's ranked population, 1.0 = best."""

    method_id = "rank_percentile"
    cli_name = "rank-percentile"
    applies_to = MetricKind.RANK

    def normalize(self, rows: Sequence[AnalysisRow], options: NormalizationOptions) -> NormalizationResult:
        """Score every ranked row against its period's population ``n``.

        Callers must pass the full period population (not a language selection) so the
        ``max_rank`` fallback sees every stored rank.

        :param rows: Rank-unit rows; any number of ratings and periods.
        :param options: Population overrides and the optional common top-N.
        :returns: Derived points, excluded rows with reasons, and warnings.
        :raises AnalysisError: On non-rank rows, ``rank < 1``, or a rank above an explicit ``n``.
        """
        for row in rows:
            if row.unit != "rank":
                raise AnalysisError(
                    f"rank_percentile applies to rank metrics only; {row.rating_id} metric "
                    f"'{row.metric_id}' has unit '{row.unit}'."
                )
        points: list[NormalizedPoint] = []
        excluded: list[ExcludedRow] = []
        warnings: list[str] = []
        warned: set[str] = set()
        for (rating_id, _metric_id, _period, _granularity), group in group_rows(rows).items():
            assert len({row.rating_id for row in group}) == 1
            ranked: list[AnalysisRow] = []
            for row in group:
                if row.rank is None:
                    excluded.append(ExcludedRow(row=row, reason="no rank"))
                elif row.rank < 1:
                    raise AnalysisError(
                        f"{rating_id} {row.period_label}: invalid rank {row.rank} for {row.language_id}."
                    )
                else:
                    ranked.append(row)
            if not ranked:
                continue
            population, source = self._resolve_population(rating_id, ranked, options)
            if source is PopulationSource.MAX_RANK and rating_id not in warned:
                warned.add(rating_id)
                warnings.append(
                    f"{rating_id}: n inferred from max stored rank (lower bound); scores for "
                    "low-ranked languages are pessimistic. Pass --rank-population or --common-top."
                )
            label = f"{self.method_id}[n={population};n_source={source.value}]"
            for row in ranked:
                assert row.rank is not None
                if row.rank > population:
                    if source is PopulationSource.COMMON_TOP_N:
                        excluded.append(ExcludedRow(row=row, reason="outside common top-N"))
                        continue
                    raise AnalysisError(
                        f"{rating_id} {row.period_label}: rank {row.rank} exceeds population n={population}"
                    )
                points.append(
                    make_point(
                        row,
                        score=rank_percentile_score(row.rank, population),
                        method_id=self.method_id,
                        derivation_method=label,
                        population=population,
                        population_source=source,
                    )
                )
        return NormalizationResult(
            points=sort_points(points),
            excluded=excluded,
            warnings=warnings,
            periods=publication_periods(rows),
        )

    @staticmethod
    def _resolve_population(
        rating_id: str, rows: Sequence[AnalysisRow], options: NormalizationOptions
    ) -> tuple[int, PopulationSource]:
        if options.common_top_n is not None:
            return options.common_top_n, PopulationSource.COMMON_TOP_N
        if rating_id in options.population_overrides:
            return options.population_overrides[rating_id], PopulationSource.OVERRIDE
        list_sizes = {row.metadata_json.get("list_size") for row in rows}
        if len(list_sizes) == 1:
            (list_size,) = list_sizes
            if isinstance(list_size, int) and not isinstance(list_size, bool) and list_size > 0:
                return list_size, PopulationSource.LIST_SIZE
        return max(row.rank or 0 for row in rows), PopulationSource.MAX_RANK


class _ValueMethod:
    """Shared grouping/orientation logic for value-metric normalizations.

    The population is only the **stored rows** of each period (the tracked subset), not
    the source's full list; the derivation label and a per-rating warning say so.
    """

    method_id = ""
    cli_name = ""
    applies_to = MetricKind.VALUE
    degenerate_reason = ""

    def _scores(self, values: list[float]) -> Optional[list[float]]:
        raise NotImplementedError

    def normalize(self, rows: Sequence[AnalysisRow], options: NormalizationOptions) -> NormalizationResult:
        """Scale each period's stored values; degenerate periods are excluded, never filled.

        :param rows: Value-unit rows; any number of ratings and periods.
        :param options: ``inverted_metrics`` marks lower-is-better metrics.
        :returns: Derived points, excluded rows with reasons, and warnings.
        :raises AnalysisError: On rank-unit rows.
        """
        if options.population_overrides or options.common_top_n is not None:
            raise AnalysisError(
                f"{self.method_id} is a value-metric method; --rank-population and --common-top are rank-only options."
            )
        for row in rows:
            if row.unit == "rank":
                raise AnalysisError(
                    f"{self.method_id} applies to value metrics only; {row.rating_id} metric "
                    f"'{row.metric_id}' is a rank metric. Use rank-percentile."
                )
        points: list[NormalizedPoint] = []
        excluded: list[ExcludedRow] = []
        warnings: list[str] = []
        warned: set[str] = set()
        for (rating_id, metric_id, _period, _granularity), group in group_rows(rows).items():
            valued = [row for row in group if row.value is not None]
            excluded.extend(ExcludedRow(row=row, reason="no value") for row in group if row.value is None)
            if not valued:
                continue
            inverted = metric_id in options.inverted_metrics
            values = [float(row.value) for row in valued if row.value is not None]
            if inverted:
                values = [-value for value in values]
            scores = self._scores(values)
            if scores is None:
                excluded.extend(ExcludedRow(row=row, reason=self.degenerate_reason) for row in valued)
                continue
            if rating_id not in warned:
                warned.add(rating_id)
                warnings.append(
                    f"{rating_id}: {self.method_id} population is only the stored rows (tracked "
                    "subset), not every language the source lists."
                )
            label = f"{self.method_id}[population=stored_rows;k={len(valued)}"
            label += ";orientation=inverted]" if inverted else "]"
            points.extend(
                make_point(row, score=score, method_id=self.method_id, derivation_method=label)
                for row, score in zip(valued, scores, strict=True)
            )
        return NormalizationResult(
            points=sort_points(points),
            excluded=excluded,
            warnings=warnings,
            periods=publication_periods(rows),
        )


class MinMax(_ValueMethod):
    """``minmax``: ``(v - min) / (max - min)`` over a period's stored rows."""

    method_id = "minmax"
    cli_name = "minmax"
    degenerate_reason = "zero range"

    def _scores(self, values: list[float]) -> Optional[list[float]]:
        low, high = min(values), max(values)
        if high == low:
            return None
        return [(value - low) / (high - low) for value in values]


class ZScore(_ValueMethod):
    """``zscore``: ``(v - mean) / pstdev`` over a period's stored rows (unbounded)."""

    method_id = "zscore"
    cli_name = "zscore"
    degenerate_reason = "zero variance"

    def _scores(self, values: list[float]) -> Optional[list[float]]:
        deviation = statistics.pstdev(values)
        if deviation == 0:
            return None
        mean = statistics.fmean(values)
        return [(value - mean) / deviation for value in values]


NORMALIZATION_METHODS: Mapping[str, NormalizationMethod] = {
    RankPercentile.cli_name: RankPercentile(),
    MinMax.cli_name: MinMax(),
    ZScore.cli_name: ZScore(),
}


def get_normalization_method(cli_name: str) -> NormalizationMethod:
    """Look up a normalization method by its CLI name.

    :param cli_name: E.g. ``rank-percentile``; case-insensitive.
    :returns: The registered method.
    :raises AnalysisError: For ``none`` (raw cross-rating values are not comparable) or an
        unknown name.
    """
    key = cli_name.strip().lower()
    if key == "none":
        raise AnalysisError(
            "Normalization 'none' is not allowed: raw values from different ratings are not "
            "comparable and are never placed on a shared axis. Choose one of: " + ", ".join(NORMALIZATION_METHODS)
        )
    try:
        return NORMALIZATION_METHODS[key]
    except KeyError as exc:
        raise AnalysisError(
            f"Unknown normalization method '{cli_name}'. Available: {', '.join(NORMALIZATION_METHODS)}"
        ) from exc
