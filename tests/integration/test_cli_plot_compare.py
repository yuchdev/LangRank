from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from langrank.cli import app

pytestmark = pytest.mark.integration

runner = CliRunner()


def _base(tmp_path: Path) -> list[str]:
    return ["--db", str(tmp_path / "langrank.sqlite"), "--cache", str(tmp_path / "cache")]


@pytest.fixture()
def fetched(tmp_path: Path) -> list[str]:
    base = _base(tmp_path)
    for rating in ("tiobe", "pypl", "redmonk"):
        result = runner.invoke(app, [*base, "fetch", rating])
        assert result.exit_code == 0, result.output
    return base


def test_plot_compare_writes_png(fetched: list[str], tmp_path: Path) -> None:
    output = tmp_path / "x.png"
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe,pypl,redmonk", "--years", "10"]
    result = runner.invoke(app, [*fetched, *args, "--output", str(output)])
    assert result.exit_code == 0, result.output
    assert output.exists() and output.stat().st_size > 0
    assert "n inferred from max stored rank" in result.output


def test_plot_compare_rejects_normalize_none(fetched: list[str], tmp_path: Path) -> None:
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe,pypl", "--normalize", "none"]
    result = runner.invoke(app, [*fetched, *args, "--output", str(tmp_path / "x.png")])
    assert result.exit_code == 2
    assert "not comparable" in result.output
    assert not (tmp_path / "x.png").exists()


def test_plot_compare_rejects_unknown_method(fetched: list[str], tmp_path: Path) -> None:
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe,pypl", "--normalize", "bogus"]
    result = runner.invoke(app, [*fetched, *args, "--output", str(tmp_path / "x.png")])
    assert result.exit_code == 2
    assert "rank-percentile" in result.output


def test_plot_compare_requires_two_ratings(fetched: list[str], tmp_path: Path) -> None:
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe"]
    result = runner.invoke(app, [*fetched, *args, "--output", str(tmp_path / "x.png")], env={"COLUMNS": "200"})
    assert result.exit_code == 2
    assert "at least two ratings" in result.output
    assert not (tmp_path / "x.png").exists()


def test_plot_compare_rejects_population_with_common_top(fetched: list[str], tmp_path: Path) -> None:
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe,pypl"]
    extra = ["--rank-population", "tiobe=50", "--common-top", "20", "--output", str(tmp_path / "x.png")]
    result = runner.invoke(app, [*fetched, *args, *extra], env={"COLUMNS": "200"})
    assert result.exit_code == 2
    assert "mutually exclusive" in result.output


def test_plot_compare_rejects_inverted_window(fetched: list[str], tmp_path: Path) -> None:
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe,pypl", "--since", "2025", "--until", "2020"]
    result = runner.invoke(app, [*fetched, *args, "--output", str(tmp_path / "x.png")])
    assert result.exit_code != 0
    assert "is after" in str(result.exception)


def test_plot_compare_show_values_json_marks_derived(fetched: list[str], tmp_path: Path) -> None:
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe,redmonk", "--years", "2"]
    result = runner.invoke(
        app, [*fetched, *args, "--show-values", "--format", "json", "--output", str(tmp_path / "x.png")]
    )
    assert result.exit_code == 0, result.output
    items = json.loads(result.stdout)
    assert items
    assert {item["rating_id"] for item in items} == {"tiobe", "redmonk"}
    for item in items:
        assert item["is_derived"] is True
        assert item["derivation_method"].startswith("rank_percentile[")
        assert item["language_id"] == "python"


def test_plot_compare_show_values_table(fetched: list[str], tmp_path: Path) -> None:
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe,pypl", "--years", "1", "--show-values"]
    result = runner.invoke(app, [*fetched, *args, "--common-top", "5", "--output", str(tmp_path / "x.png")])
    assert result.exit_code == 0, result.output
    assert "Derived values" in result.stdout
    assert "1.0000" in result.stdout


def test_legacy_plot_invocation_unchanged(tmp_path: Path) -> None:
    base = _base(tmp_path)
    assert runner.invoke(app, [*base, "fetch", "demo"]).exit_code == 0
    output = tmp_path / "legacy.png"
    result = runner.invoke(
        app,
        [*base, "plot", "--rating", "demo", "--metric", "rating", "--languages", "python,java", "--years", "5"]
        + ["--output", str(output)],
    )
    assert result.exit_code == 0, result.output
    assert output.exists()


def test_legacy_plot_refuses_multiple_ratings(tmp_path: Path) -> None:
    base = _base(tmp_path)
    for rating in ("demo", "tiobe"):
        assert runner.invoke(app, [*base, "fetch", rating]).exit_code == 0
    # Force two ratings to share a metric id, which the legacy path would otherwise
    # draw on one axis.
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        connection.execute(
            "UPDATE observations SET rating_id = 'tiobe' WHERE rating_id = 'demo' AND language_id = 'java'"
        )
    output = tmp_path / "mixed.png"
    result = runner.invoke(
        app, [*base, "plot", "--metric", "rating", "--languages", "python,java", "--output", str(output)]
    )
    assert result.exit_code != 0
    assert "plot compare" in str(result.exception)
    assert not output.exists()


@pytest.mark.parametrize("method", ["minmax", "zscore"])
def test_plot_compare_accepts_value_methods(fetched: list[str], tmp_path: Path, method: str) -> None:
    output = tmp_path / f"{method}.png"
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe,pypl", "--normalize", method]
    result = runner.invoke(app, [*fetched, *args, "--years", "3", "--output", str(output)])
    assert result.exit_code == 0, result.output
    assert output.exists()
    assert "stored rows" in result.output


def test_plot_compare_show_values_table_keeps_bracketed_label(fetched: list[str], tmp_path: Path) -> None:
    args = ["plot", "compare", "--language", "python", "--ratings", "tiobe,pypl", "--years", "1", "--show-values"]
    result = runner.invoke(app, [*fetched, *args, "--output", str(tmp_path / "x.png")], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert "rank_percentile[n=5;n_source=max_rank]" in result.stdout


def test_plot_compare_reports_excluded_periods_on_stderr(fetched: list[str], tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        connection.execute(
            "UPDATE observations SET rank = 2 WHERE rating_id = 'tiobe' AND language_id = 'python' "
            "AND period_label = '2025-12'"
        )
    args = [
        "plot",
        "compare",
        "--language",
        "python",
        "--ratings",
        "tiobe,pypl",
        "--common-top",
        "1",
        "--show-values",
        "--format",
        "json",
        "--output",
        str(tmp_path / "x.png"),
    ]
    result = runner.invoke(app, [*fetched, *args])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)
    assert "excluded: python tiobe 2025-12" in result.stderr


def test_plot_compare_json_preserves_stored_provenance(fetched: list[str], tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        connection.execute(
            "UPDATE observations SET parser_version = 'old-parser', source_document_id = 'old-document' "
            "WHERE rating_id = 'tiobe'"
        )
    result = runner.invoke(
        app,
        [
            *fetched,
            "plot",
            "compare",
            "--ratings",
            "tiobe,pypl",
            "--language",
            "python",
            "--years",
            "1",
            "--show-values",
            "--format",
            "json",
            "--output",
            str(tmp_path / "x.png"),
        ],
    )
    assert result.exit_code == 0, result.output
    points = [point for point in json.loads(result.stdout) if point["rating_id"] == "tiobe"]
    assert points
    assert all(
        point["parser_version"] == "old-parser" and point["source_document_id"] == "old-document" for point in points
    )


@pytest.mark.parametrize(
    "command",
    [
        ["snapshot", "2020", "--ratings", "tiobe,pypl", "--languages", "python", "--top", "1"],
        ["plot", "compare", "--ratings", "tiobe,pypl", "--language", "not-a-language"],
        [
            "composite",
            "--ratings",
            "tiobe,pypl",
            "--metric",
            "rank",
            "--normalize",
            "rank-percentile",
            "--weights",
            "1,1",
            "--missing",
            "require-all",
            "--languages",
            "not-a-language",
        ],
    ],
)
def test_analysis_commands_do_not_overwrite_metadata(fetched: list[str], tmp_path: Path, command: list[str]) -> None:
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        connection.execute("UPDATE metrics SET higher_is_better = 0 WHERE id = 'tiobe-rating'")
        before = connection.execute("SELECT * FROM metrics ORDER BY id").fetchall()
    result = runner.invoke(app, [*fetched, *command])
    assert result.exit_code != 0
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        assert connection.execute("SELECT * FROM metrics ORDER BY id").fetchall() == before


def test_unfetched_ratings_resolve_without_persisting_metadata(tmp_path: Path) -> None:
    base = _base(tmp_path)
    result = runner.invoke(app, [*base, "snapshot", "2020", "--ratings", "tiobe,pypl", "--format", "json"])
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)["columns"]) == 2
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        assert connection.execute("SELECT COUNT(*) FROM ratings").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM metrics").fetchone()[0] == 0


def test_successful_analysis_preserves_stored_metric_orientation(fetched: list[str], tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        connection.execute("UPDATE metrics SET higher_is_better = 0 WHERE id = 'tiobe-rating'")
    result = runner.invoke(
        app,
        [
            *fetched,
            "plot",
            "compare",
            "--ratings",
            "tiobe,pypl",
            "--language",
            "python",
            "--normalize",
            "minmax",
            "--years",
            "1",
            "--show-values",
            "--format",
            "json",
            "--output",
            str(tmp_path / "value.png"),
        ],
    )
    assert result.exit_code == 0, result.output
    points = json.loads(result.stdout)
    assert all("inverted" in point["derivation_method"] for point in points if point["rating_id"] == "tiobe")
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        assert connection.execute("SELECT higher_is_better FROM metrics WHERE id = 'tiobe-rating'").fetchone()[0] == 0
