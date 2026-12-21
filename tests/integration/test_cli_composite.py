from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from langrank.cli import app

pytestmark = pytest.mark.integration

runner = CliRunner()

# Typer forces Rich terminal output when GITHUB_ACTIONS is set, which styles "--ratings" as two
# separately coloured segments ("-" + "-ratings"); strip ANSI codes before substring assertions.
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    return _ANSI.sub("", text)


REQUIRED = {
    "--ratings": "tiobe,pypl,redmonk,stackoverflow-survey",
    "--metric": "rank",
    "--normalize": "rank-percentile",
    "--weights": "1,1,1,2",
    "--missing": "require-all",
}


def _args(**overrides: str) -> list[str]:
    options = {**REQUIRED, **overrides}
    return ["composite", *[item for pair in options.items() for item in pair]]


@pytest.fixture()
def base(tmp_path: Path) -> list[str]:
    args = ["--db", str(tmp_path / "langrank.sqlite"), "--cache", str(tmp_path / "cache")]
    for rating in ("tiobe", "pypl", "redmonk", "stackoverflow-survey"):
        assert runner.invoke(app, [*args, "fetch", rating]).exit_code == 0
    return args


@pytest.mark.parametrize("omitted", list(REQUIRED))
def test_cli_composite_missing_required_option_exits_2(base: list[str], omitted: str) -> None:
    options = {key: value for key, value in REQUIRED.items() if key != omitted}
    result = runner.invoke(app, [*base, "composite", *[item for pair in options.items() for item in pair]])
    assert result.exit_code == 2
    assert omitted in _plain(result.output)


def test_cli_composite_plan_example_table(base: list[str]) -> None:
    result = runner.invoke(app, [*base, *_args(), "--years", "3", "--explain"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert "DERIVED COMPOSITE - not a source rating" in result.stdout
    assert "composite[method=rank_percentile;weights=tiobe:1,pypl:1,redmonk:1,stackoverflow-survey:2" in result.stdout
    point_rows = [line for line in result.stdout.splitlines() if "│ 202" in line]
    assert point_rows
    assert all("derived composite" in line for line in point_rows)
    assert "rank_percentile[n=" in result.stdout  # explain rows keep the full label
    assert "gap:" in result.stdout  # c/c++/c-cpp/javascript are missing in some rating


def test_cli_composite_json_contributions(base: list[str]) -> None:
    result = runner.invoke(app, [*base, *_args(), "--years", "2", "--format", "json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["label"] == "derived composite"
    assert data["grid"] == "year"
    assert data["points"]
    for point in data["points"]:
        assert point["label"] == "derived composite"
        assert point["is_derived"] is True
        assert len(point["contributions"]) == 4
        assert all(item["source_period_start"] for item in point["contributions"])
    assert data["gaps"]


def test_cli_composite_csv_sidecar_has_spec(base: list[str], tmp_path: Path) -> None:
    output = tmp_path / "composite.csv"
    args = _args(**{"--missing": "renormalize-weights"})
    result = runner.invoke(app, [*base, *args, "--min-sources", "3", "--format", "csv", "--output", str(output)])
    assert result.exit_code == 0, result.output
    rows = list(csv.DictReader(io.StringIO(output.read_text(encoding="utf-8"))))
    assert rows
    assert all(row["label"] == "derived composite" for row in rows)
    partial = [row for row in rows if row["sources_present"] == "3"]
    assert partial and all("" in {row[f"{r}_normalized"] for r in REQUIRED["--ratings"].split(",")} for row in partial)
    assert not any(row["pypl_normalized"] == "0" for row in rows)
    sidecar = json.loads((tmp_path / "composite.metadata.json").read_text(encoding="utf-8"))
    spec = sidecar["filters"]["spec"]
    assert spec["weights"] == {"tiobe": 1.0, "pypl": 1.0, "redmonk": 1.0, "stackoverflow-survey": 2.0}
    assert spec["missing"] == "renormalize-weights"
    assert spec["min_sources"] == 3


def test_cli_composite_renormalize_without_min_sources_exits_2(base: list[str]) -> None:
    result = runner.invoke(app, [*base, *_args(**{"--missing": "renormalize-weights"})])
    assert result.exit_code == 2
    assert "--min-sources" in _plain(result.output)


def test_cli_composite_invalid_weights_exits_2(base: list[str]) -> None:
    result = runner.invoke(app, [*base, *_args(**{"--weights": "1,x,1,1"})])
    assert result.exit_code == 2
    assert "not a number" in result.output


def test_cli_composite_top_and_languages(base: list[str]) -> None:
    top = runner.invoke(app, [*base, *_args(), "--top", "1", "--format", "json"])
    assert top.exit_code == 0, top.output
    latest = max(point["year"] for point in json.loads(top.stdout)["points"])
    assert {p["language_id"] for p in json.loads(top.stdout)["points"] if p["year"] == latest} == {"python"}
    langs = runner.invoke(app, [*base, *_args(), "--languages", "rust,python", "--format", "json"])
    assert langs.exit_code == 0, langs.output
    assert {p["language_id"] for p in json.loads(langs.stdout)["points"]} == {"rust", "python"}


def test_composite_csv_preserves_recipe_provenance_and_diagnostics(base: list[str], tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        connection.execute(
            "UPDATE observations SET parser_version = 'historical', source_document_id = 'document-old' "
            "WHERE rating_id = 'tiobe'"
        )
    result = runner.invoke(app, [*base, *_args(), "--format", "csv"])
    assert result.exit_code == 0, result.output
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert rows
    assert rows[0]["tiobe_metric_id"] == "tiobe-rank"
    assert rows[0]["tiobe_normalization_label"].startswith("rank_percentile[")
    assert rows[0]["tiobe_parser_version"] == "historical"
    assert rows[0]["tiobe_source_document_id"] == "document-old"
    assert "warning:" in result.stderr
    assert "gap:" in result.stderr
    result = runner.invoke(app, [*base, *_args(), "--format", "json"])
    assert result.exit_code == 0, result.output
    contribution = next(
        item for item in json.loads(result.stdout)["points"][0]["contributions"] if item["rating_id"] == "tiobe"
    )
    assert contribution["parser_version"] == "historical"
    assert contribution["source_document_id"] == "document-old"
    output = tmp_path / "index.csv"
    result = runner.invoke(app, [*base, *_args(), "--format", "csv", "--output", str(output)])
    assert result.exit_code == 0, result.output
    sidecar = json.loads(output.with_suffix(".metadata.json").read_text())
    assert sidecar["provider_versions"]["tiobe"] == ["historical"]


def test_composite_explain_uses_value_for_value_normalization(base: list[str]) -> None:
    args = _args(
        **{
            "--ratings": "tiobe,pypl",
            "--metric": "tiobe=tiobe-rating,pypl=pypl-share",
            "--normalize": "minmax",
            "--weights": "1,1",
        }
    )
    result = runner.invoke(
        app, [*base, *args, "--languages", "python", "--years", "1", "--explain"], env={"COLUMNS": "300"}
    )
    assert result.exit_code == 0, result.output
    data = runner.invoke(app, [*base, *args, "--languages", "python", "--years", "1", "--format", "json"])
    assert data.exit_code == 0, data.output
    contributions = json.loads(data.stdout)["points"][0]["contributions"]
    for item in contributions:
        assert item["raw_value"] != item["raw_rank"]
        assert f"raw {item['raw_value']}" in result.stdout
