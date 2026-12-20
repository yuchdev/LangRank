from __future__ import annotations

from datetime import date

import matplotlib.pyplot as plt
from _analysis_factory import make_row

from langrank.analysis import NormalizationOptions, RankPercentile
from langrank.models import Granularity
from langrank.plotting.service import PlotService, _footer, _split_on_gaps
from langrank.services.comparison import ComparisonResult, ComparisonSeries


def _monthly(months: list[tuple[int, int]]) -> list[date]:
    return [date(year, month, 1) for year, month in months]


def _result() -> ComparisonResult:
    rows = [
        make_row(name, rank=rank, period_start=start, granularity=Granularity.MONTH)
        for start in _monthly([(2024, 1), (2024, 2), (2024, 3)])
        for name, rank in [("python", 1), ("java", 2), ("c", 3)]
    ]
    points = [p for p in RankPercentile().normalize(rows, NormalizationOptions()).points if p.language_id == "python"]
    return ComparisonResult(
        method_id="rank_percentile",
        series=[
            ComparisonSeries(rating_id="tiobe", metric_id="tiobe-rank", window=(None, None), points=points),
            ComparisonSeries(rating_id="pypl", metric_id="pypl-rank", window=(None, None), points=[]),
        ],
        excluded=[],
        warnings=[],
        missing=[("pypl", "python")],
    )


def test_plot_compare_axis_labelled_derived() -> None:
    fig, ax = PlotService.render_compare_figure(
        _result(), language_label="Python", title=None, width=6, height=4, dpi=50, markers=True
    )
    try:
        assert "derived" in ax.get_ylabel()
        assert ax.get_ylim() == (-0.02, 1.02)
        assert not ax.yaxis_inverted()
        assert "derived: rank_percentile" in ax.get_title()
        labels = [text.get_text() for text in ax.get_legend().get_texts()]
        assert labels == ["tiobe (tiobe-rank)"]
        footer = " ".join(text.get_text() for text in fig.texts)
        assert "tiobe: n=max_rank(3)" in footer
        assert "pypl: no data" in footer
    finally:
        plt.close(fig)


def test_split_on_gaps_breaks_long_gaps() -> None:
    months = [(2024, m) for m in range(1, 6)] + [(2024, 12), (2025, 1), (2025, 2)]
    rows = [make_row("python", rank=1, period_start=start, granularity=Granularity.MONTH) for start in _monthly(months)]
    points = RankPercentile().normalize(rows, NormalizationOptions()).points
    segments = _split_on_gaps(points)
    assert [len(segment) for segment in segments] == [5, 3]


def test_split_on_gaps_small_inputs() -> None:
    assert _split_on_gaps([]) == []
    rows = [make_row("python", rank=1, period_start=date(2020 + i, 1, 1)) for i in range(2)]
    points = RankPercentile().normalize(rows, NormalizationOptions()).points
    assert len(_split_on_gaps(points)) == 1


def test_footer_lists_each_rating() -> None:
    assert _footer(_result()).startswith("tiobe: n=max_rank(3)")
