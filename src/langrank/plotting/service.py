from __future__ import annotations

import statistics
from bisect import bisect_right
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any, Optional

import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from langrank.analysis.models import NormalizedPoint
from langrank.db.repository import QueryRow
from langrank.services.comparison import ComparisonResult

#: Y-axis label and limits per normalization method. ``None`` limits mean unbounded.
_COMPARE_AXES: dict[str, tuple[str, Optional[tuple[float, float]]]] = {
    "rank_percentile": ("rank percentile (derived; 1.0 = best)", (-0.02, 1.02)),
    "minmax": ("min-max score (derived; 1.0 = highest stored value)", (-0.02, 1.02)),
    "zscore": ("z-score (derived)", None),
}


def _split_on_gaps(points: Sequence[NormalizedPoint], periods: Sequence[date] = ()) -> list[list[NormalizedPoint]]:
    """Split a series at missing publications in the rating's full timeline.

    Without a timeline, use twice the median point spacing as a legacy heuristic.

    :param points: Points of one series, in any order.
    :param periods: All published periods, including those excluded from normalization.
    :returns: Consecutive segments, each sorted by ``period_start``.
    """
    ordered = sorted(points, key=lambda point: point.period_start)
    if len(ordered) < 2:
        return [ordered] if ordered else []
    if periods:
        timeline = sorted(set(periods))
        segments: list[list[NormalizedPoint]] = [[ordered[0]]]
        for previous, current in zip(ordered, ordered[1:], strict=False):
            next_index = bisect_right(timeline, previous.period_start)
            if next_index < len(timeline) and timeline[next_index] < current.period_start:
                segments.append([current])
            else:
                segments[-1].append(current)
        return segments
    if len(ordered) < 3:
        return [ordered]
    spacings = [(b.period_start - a.period_start).days for a, b in zip(ordered, ordered[1:], strict=False)]
    threshold = 2 * statistics.median(spacings)
    segments = [[ordered[0]]]
    for current, spacing in zip(ordered[1:], spacings, strict=True):
        if spacing > threshold:
            segments.append([current])
        else:
            segments[-1].append(current)
    return segments


def _footer(result: ComparisonResult) -> str:
    parts: list[str] = []
    missing_ratings = {rating_id for rating_id, _ in result.missing}
    for series in result.series:
        if not series.points:
            parts.append(f"{series.rating_id}: no data")
            continue
        populations: dict[str, set[int]] = {}
        for point in series.points:
            if point.population is not None and point.population_source is not None:
                populations.setdefault(point.population_source.value, set()).add(point.population)
        if populations:
            used = ", ".join(
                f"{source}({','.join(str(n) for n in sorted(values))})"
                for source, values in sorted(populations.items())
            )
            text = f"{series.rating_id}: n={used}"
        else:
            labels = sorted({point.derivation_method for point in series.points})
            text = f"{series.rating_id}: {', '.join(labels)}"
        if series.rating_id in missing_ratings:
            text += " (some languages: no data)"
        parts.append(text)
    return " · ".join(parts)


class PlotService:
    @staticmethod
    def plot(
        rows: list[QueryRow],
        *,
        metric_id: str,
        output: Optional[Path],
        title: Optional[str],
        width: float,
        height: float,
        dpi: int,
        markers: bool,
        invert_rank: bool,
    ) -> None:
        fig, ax = plt.subplots(figsize=(width, height), dpi=dpi)
        grouped: dict[str, list[QueryRow]] = {}
        for row in rows:
            grouped.setdefault(row.language_id, []).append(row)
        for language_id, values in grouped.items():
            values = sorted(values, key=lambda r: r.period_start)
            points = [(row.period_start, row.value) for row in values if row.value is not None]
            if not points:
                continue
            x_values: Any = [date.fromisoformat(point[0]) for point in points]
            ax.plot(
                x_values,
                [point[1] for point in points],
                marker="o" if markers else None,
                label=language_id,
            )
        ax.set_xlabel("Period")
        ax.set_ylabel(metric_id)
        ax.set_title(title or f"{metric_id} history")
        if grouped:
            ax.legend()
        if metric_id == "rank" and invert_rank:
            ax.invert_yaxis()
        fig.tight_layout()
        if output is None:
            plt.show()
        else:
            output.parent.mkdir(parents=True, exist_ok=True)
            fig.savefig(output)
        plt.close(fig)

    @staticmethod
    def render_compare_figure(
        result: ComparisonResult,
        *,
        language_label: str,
        title: Optional[str],
        width: float,
        height: float,
        dpi: int,
        markers: bool,
    ) -> tuple[Figure, Axes]:
        """Draw derived cross-rating series on one normalized axis (never raw values).

        :returns: The figure and its axes; the caller saves/shows and closes it.
        """
        fig, ax = plt.subplots(figsize=(width, height), dpi=dpi)
        y_label, y_limits = _COMPARE_AXES.get(result.method_id, (f"{result.method_id} (derived)", None))
        drawn = False
        for series in result.series:
            by_language: dict[str, list[NormalizedPoint]] = {}
            for point in series.points:
                by_language.setdefault(point.language_id, []).append(point)
            for language_id, points in by_language.items():
                label = f"{series.rating_id} ({series.metric_id})"
                if len(by_language) > 1:
                    label = f"{label} {language_id}"
                color: Optional[Any] = None
                for segment in _split_on_gaps(points, series.periods):
                    x_values: Any = [point.period_start for point in segment]
                    (line,) = ax.plot(
                        x_values,
                        [point.score for point in segment],
                        marker="o" if markers or len(segment) == 1 else None,
                        label=label if color is None else "_nolegend_",
                        color=color,
                    )
                    color = line.get_color()
                    drawn = True
        ax.set_xlabel("Period")
        ax.set_ylabel(y_label)
        if y_limits is not None:
            ax.set_ylim(*y_limits)
        ax.set_title(title or f"{language_label}: cross-rating comparison (derived: {result.method_id})")
        if drawn:
            ax.legend()
        fig.text(0.01, 0.01, _footer(result), fontsize=7, ha="left", va="bottom")
        fig.tight_layout(rect=(0, 0.04, 1, 1))
        return fig, ax

    @staticmethod
    def plot_compare(
        result: ComparisonResult,
        *,
        language_label: str,
        output: Optional[Path],
        title: Optional[str],
        width: float,
        height: float,
        dpi: int,
        markers: bool,
    ) -> None:
        """Render a :class:`ComparisonResult` and save it to ``output`` (or show it)."""
        fig, _ = PlotService.render_compare_figure(
            result,
            language_label=language_label,
            title=title,
            width=width,
            height=height,
            dpi=dpi,
            markers=markers,
        )
        if output is None:
            plt.show()
        else:
            output.parent.mkdir(parents=True, exist_ok=True)
            fig.savefig(output)
        plt.close(fig)
