"""Same-point-in-time snapshot: one row per language, one column per rating.

Every cell is a stored observation at its column's reference period, or ``None``. Ranks
are shown side by side and never combined, normalized, re-ranked or interpolated.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from langrank.analysis.metrics import resolve_rank_metric
from langrank.analysis.selection import (
    ReferencePeriod,
    SnapshotTarget,
    SnapshotTargetKind,
    latest_dates_disagree,
    rows_at_period,
    select_reference_period,
)
from langrank.db.repository import AnalysisRow, Database
from langrank.errors import AnalysisError
from langrank.models import ProviderMetadata
from langrank.services.comparison import rating_definitions

_PYPL_C_FAMILY = {"c", "c++", "c-cpp"}


@dataclass(frozen=True)
class SnapshotRequest:
    """What to snapshot; ``rating_ids`` empty means every rating with stored data."""

    target: SnapshotTarget
    rating_ids: list[str] = field(default_factory=list)
    metric_overrides: dict[str, str] = field(default_factory=dict)
    language_ids: list[str] = field(default_factory=list)
    top: Optional[int] = None
    sort_by: Optional[str] = None


@dataclass(frozen=True)
class SnapshotColumn:
    """One rating column; ``reference is None`` means no observation for the target."""

    rating_id: str
    metric_id: str
    reference: Optional[ReferencePeriod]


@dataclass(frozen=True)
class SnapshotCell:
    """A stored observation copied verbatim, with its true period."""

    rank: Optional[int]
    value: Optional[float]
    period_label: str
    period_start: date
    source_url: str
    parser_version: str
    is_derived: bool
    derivation_method: Optional[str]


@dataclass(frozen=True)
class SnapshotRow:
    """One language; ``cells`` has a key for every column (``None`` = blank)."""

    language_id: str
    display_name: str
    cells: dict[str, Optional[SnapshotCell]]


@dataclass(frozen=True)
class SnapshotTable:
    """The rendered-ready snapshot."""

    target: SnapshotTarget
    columns: list[SnapshotColumn]
    rows: list[SnapshotRow]
    notes: list[str]


def _cell(row: AnalysisRow) -> SnapshotCell:
    return SnapshotCell(
        rank=row.rank,
        value=row.value,
        period_label=row.period_label,
        period_start=row.period_start,
        source_url=row.source_url,
        parser_version=row.parser_version,
        is_derived=row.is_derived,
        derivation_method=row.derivation_method,
    )


class SnapshotService:
    """Builds a language × rating table of stored ranks at one reference period per rating."""

    def __init__(self, database: Database, provider_metadata: Optional[Mapping[str, ProviderMetadata]] = None) -> None:
        self._database = database
        self._provider_metadata = provider_metadata or {}

    def snapshot(self, request: SnapshotRequest) -> SnapshotTable:
        """Build the snapshot table.

        :param request: Target, ratings, language selection and ordering.
        :returns: Columns with their reference periods, rows of stored cells, and notes.
        :raises AnalysisError: On an invalid request.
        """
        if request.language_ids and request.top is not None:
            raise AnalysisError("Use either --languages or --top, not both.")
        if request.top is not None and request.top < 1:
            raise AnalysisError("--top must be positive.")
        notes: list[str] = []
        rating_ids = self._ratings(request, notes)
        columns: list[SnapshotColumn] = []
        cells_by_rating: dict[str, dict[str, AnalysisRow]] = {}
        for rating_id in rating_ids:
            metric_id = resolve_rank_metric(
                rating_id,
                rating_definitions(self._database, rating_id, self._provider_metadata)[0],
                request.metric_overrides.get(rating_id),
            )
            rows = self._database.query_analysis_rows(rating_id=rating_id, metric_id=metric_id)
            reference = select_reference_period(rows, request.target)
            columns.append(SnapshotColumn(rating_id=rating_id, metric_id=metric_id, reference=reference))
            if reference is None:
                when = request.target.year if request.target.kind is SnapshotTargetKind.YEAR else "any period"
                notes.append(f"{rating_id}: no observation in {when}")
                cells_by_rating[rating_id] = {}
                continue
            if reference.date_note:
                notes.append(f"{rating_id}: {reference.date_note}")
            cells_by_rating[rating_id] = rows_at_period(rows, reference)
        references = [column.reference for column in columns if column.reference is not None]
        if request.target.kind is SnapshotTargetKind.LATEST and latest_dates_disagree(references):
            notes.append("dates differ between columns")
        language_ids = self._languages(request, cells_by_rating)
        table_rows = [self._row(language_id, rating_ids, cells_by_rating) for language_id in language_ids]
        table_rows = self._sort(table_rows, rating_ids, request.sort_by)
        if "pypl" in rating_ids and any(row.language_id in _PYPL_C_FAMILY for row in table_rows):
            notes.append("pypl reports C and C++ as the combined category c-cpp")
        return SnapshotTable(target=request.target, columns=columns, rows=table_rows, notes=notes)

    def _ratings(self, request: SnapshotRequest, notes: list[str]) -> list[str]:
        if request.rating_ids:
            if len(set(request.rating_ids)) != len(request.rating_ids):
                raise AnalysisError(f"Duplicate ratings: {', '.join(request.rating_ids)}.")
            unknown = [
                rating_id
                for rating_id in request.rating_ids
                if self._database.get_rating(rating_id) is None and rating_id not in self._provider_metadata
            ]
            if unknown:
                raise AnalysisError(f"Unknown rating(s): {', '.join(unknown)}.")
            stray = sorted(set(request.metric_overrides) - set(request.rating_ids))
            if stray:
                raise AnalysisError(f"--metric-map names rating(s) not in --ratings: {', '.join(stray)}.")
            return list(request.rating_ids)
        selected: list[str] = []
        stored_ratings = self._database.list_ratings()
        stray = sorted(set(request.metric_overrides) - {str(rating["id"]) for rating in stored_ratings})
        if stray:
            raise AnalysisError(f"--metric-map names rating(s) not in --ratings: {', '.join(stray)}.")
        for rating in stored_ratings:
            rating_id = str(rating["id"])
            if self._database.count_observations(rating_id) == 0:
                continue
            try:
                resolve_rank_metric(
                    rating_id, self._database.list_metrics(rating_id), request.metric_overrides.get(rating_id)
                )
            except AnalysisError as exc:
                notes.append(f"{rating_id}: skipped ({exc})")
                continue
            selected.append(rating_id)
        if not selected:
            raise AnalysisError("No rating with stored rank observations. Run 'langrank fetch <rating>' first.")
        return selected

    @staticmethod
    def _languages(request: SnapshotRequest, cells_by_rating: dict[str, dict[str, AnalysisRow]]) -> list[str]:
        if request.language_ids:
            return list(dict.fromkeys(request.language_ids))
        if request.top is not None:
            top = request.top
            return sorted(
                {
                    language_id
                    for cells in cells_by_rating.values()
                    for language_id, row in cells.items()
                    if row.rank is not None and row.rank <= top
                }
            )
        return sorted({language_id for cells in cells_by_rating.values() for language_id in cells})

    def _row(
        self, language_id: str, rating_ids: list[str], cells_by_rating: dict[str, dict[str, AnalysisRow]]
    ) -> SnapshotRow:
        display_name: Optional[str] = None
        cells: dict[str, Optional[SnapshotCell]] = {}
        for rating_id in rating_ids:
            row = cells_by_rating[rating_id].get(language_id)
            cells[rating_id] = None if row is None else _cell(row)
            if row is not None and display_name is None:
                display_name = row.display_name
        if display_name is None:
            language = self._database.find_language(language_id)
            display_name = str(language["display_name"]) if language is not None else language_id
        return SnapshotRow(language_id=language_id, display_name=display_name, cells=cells)

    @staticmethod
    def _sort(rows: list[SnapshotRow], rating_ids: list[str], sort_by: Optional[str]) -> list[SnapshotRow]:
        if sort_by is None:
            return sorted(rows, key=lambda row: (row.display_name.lower(), row.language_id))
        if sort_by not in rating_ids:
            raise AnalysisError(f"--sort-by {sort_by!r} is not a column. Columns: {', '.join(rating_ids)}.")

        def key(row: SnapshotRow) -> tuple[int, int, str]:
            cell = row.cells[sort_by]
            if cell is None or cell.rank is None:
                return (1, 0, row.display_name.lower())
            return (0, cell.rank, row.display_name.lower())

        return sorted(rows, key=key)
