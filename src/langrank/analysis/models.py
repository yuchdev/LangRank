"""Value types produced by cross-rating normalization.

Every normalized value is derived: it is computed on read, never persisted, and always
carries ``is_derived=True`` plus a ``derivation_method`` that records how it was computed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any, Optional

from langrank.db.repository import AnalysisRow
from langrank.errors import AnalysisError
from langrank.models import Granularity


class MetricKind(StrEnum):
    """Which kind of source rows a normalization method accepts."""

    RANK = "rank"
    VALUE = "value"


class PopulationSource(StrEnum):
    """The rule that produced a ranked population ``n``."""

    OVERRIDE = "override"
    LIST_SIZE = "list_size"
    MAX_RANK = "max_rank"
    COMMON_TOP_N = "common_top_n"


@dataclass(frozen=True)
class NormalizationOptions:
    """User-supplied knobs for normalization, keyed by ``rating_id`` where relevant."""

    population_overrides: Mapping[str, int] = field(default_factory=dict)
    common_top_n: Optional[int] = None
    #: Metric ids whose ``higher_is_better`` is False; value methods negate them first.
    inverted_metrics: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.common_top_n is not None and self.population_overrides:
            raise AnalysisError(
                "--rank-population and --common-top are mutually exclusive: --common-top sets n "
                "for every rating and would silently override the per-rating populations."
            )
        if self.common_top_n is not None and self.common_top_n < 1:
            raise AnalysisError("--common-top must be positive.")
        for rating_id, population in self.population_overrides.items():
            if population < 1:
                raise AnalysisError(f"--rank-population for {rating_id} must be positive; got {population}.")


@dataclass(frozen=True)
class NormalizedPoint:
    """One derived, normalized score traceable to exactly one source observation."""

    rating_id: str
    metric_id: str
    language_id: str
    display_name: str
    period_start: date
    period_end: date
    period_label: str
    granularity: Granularity
    raw_rank: Optional[int]
    raw_value: Optional[float]
    score: float
    method_id: str
    population: Optional[int]
    population_source: Optional[PopulationSource]
    derivation_method: str
    source_is_derived: bool
    source_url: str
    is_derived: bool = True
    parser_version: str = ""
    source_document_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready dict (ISO dates, enum values as strings)."""
        return {
            "rating_id": self.rating_id,
            "metric_id": self.metric_id,
            "language_id": self.language_id,
            "display_name": self.display_name,
            "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
            "period_label": self.period_label,
            "granularity": self.granularity.value,
            "raw_rank": self.raw_rank,
            "raw_value": self.raw_value,
            "score": self.score,
            "method_id": self.method_id,
            "population": self.population,
            "population_source": self.population_source.value if self.population_source else None,
            "is_derived": self.is_derived,
            "derivation_method": self.derivation_method,
            "source_is_derived": self.source_is_derived,
            "source_url": self.source_url,
            "parser_version": self.parser_version,
            "source_document_id": self.source_document_id,
        }


@dataclass(frozen=True)
class ExcludedRow:
    """A source row that produced no point, and why (never silently dropped)."""

    row: AnalysisRow
    reason: str


@dataclass(frozen=True)
class NormalizationResult:
    """Output of one normalization call."""

    points: list[NormalizedPoint]
    excluded: list[ExcludedRow]
    warnings: list[str]
    periods: tuple[date, ...] = ()
