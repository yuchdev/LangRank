"""Literal ``AnalysisRow`` builder shared by the Milestone 0002 analysis unit tests."""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from langrank.db.repository import AnalysisRow
from langrank.models import Granularity


def make_row(
    language_id: str,
    *,
    rank: Optional[int] = None,
    value: Optional[float] = None,
    rating_id: str = "tiobe",
    metric_id: str = "tiobe-rank",
    unit: str = "rank",
    period_start: date = date(2024, 1, 1),
    granularity: Granularity = Granularity.YEAR,
    is_derived: bool = False,
    derivation_method: Optional[str] = None,
    metadata_json: Optional[dict[str, Any]] = None,
) -> AnalysisRow:
    """Build one ``AnalysisRow`` with sensible defaults for math tests."""
    period_end = date(period_start.year, 12, 31) if granularity is Granularity.YEAR else period_start
    return AnalysisRow(
        rating_id=rating_id,
        metric_id=metric_id,
        language_id=language_id,
        display_name=language_id.title(),
        period_start=period_start,
        period_end=period_end,
        period_label=period_start.isoformat(),
        granularity=granularity,
        rank=rank,
        value=value,
        unit=unit,
        source_url="https://example.invalid/source",
        is_derived=is_derived,
        derivation_method=derivation_method,
        parser_version="test-1",
        source_document_id=None,
        metadata_json=metadata_json or {},
    )
