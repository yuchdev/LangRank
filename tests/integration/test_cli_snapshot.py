from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from langrank.cli import app

pytestmark = pytest.mark.integration

runner = CliRunner()


@pytest.fixture()
def base(tmp_path: Path) -> list[str]:
    args = ["--db", str(tmp_path / "langrank.sqlite"), "--cache", str(tmp_path / "cache")]
    for rating in ("tiobe", "pypl", "redmonk", "stackoverflow-survey"):
        result = runner.invoke(app, [*args, "fetch", rating])
        assert result.exit_code == 0, result.output
    return args


def test_cli_snapshot_year_table(base: list[str]) -> None:
    result = runner.invoke(app, [*base, "snapshot", "2020"])
    assert result.exit_code == 0, result.output
    assert "2020-12" in result.stdout
    assert "2020-06" in result.stdout
    assert "blanks are not" in result.stdout
    assert "2021" not in result.stdout


def test_cli_snapshot_latest_prints_dates(base: list[str]) -> None:
    result = runner.invoke(app, [*base, "snapshot", "latest"])
    assert result.exit_code == 0, result.output
    for label in ("2025-12", "2025-06", "as of 2025"):
        assert label in result.stdout


def test_cli_snapshot_blank_cell_rendered_dash(base: list[str]) -> None:
    result = runner.invoke(app, [*base, "snapshot", "2020", "--languages", "c++", "--ratings", "pypl,tiobe"])
    assert result.exit_code == 0, result.output
    row = next(line for line in result.stdout.splitlines() if "C++" in line)
    assert "—" in row


def test_cli_snapshot_json_null_cells(base: list[str]) -> None:
    result = runner.invoke(
        app, [*base, "snapshot", "2020", "--languages", "c++", "--ratings", "pypl,tiobe", "--format", "json"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    cells = data["rows"][0]["cells"]
    assert cells["pypl"] is None
    assert cells["tiobe"]["period_start"].startswith("2020-")
    assert cells["tiobe"]["rank"] >= 1
    assert data["columns"][0]["rating_id"] == "pypl"
    assert data["target"] == {"kind": "year", "year": 2020}


def test_cli_snapshot_csv_blank_not_zero(base: list[str], tmp_path: Path) -> None:
    output = tmp_path / "snap.csv"
    args = ["snapshot", "2020", "--languages", "c++,python", "--ratings", "pypl,tiobe", "--format", "csv"]
    result = runner.invoke(app, [*base, *args, "--output", str(output)])
    assert result.exit_code == 0, result.output
    rows = {row["language_id"]: row for row in csv.DictReader(io.StringIO(output.read_text(encoding="utf-8")))}
    assert rows["c++"]["pypl_rank"] == ""
    assert rows["c++"]["pypl_period"] == ""
    assert rows["python"]["pypl_period"].startswith("2020-")
    sidecar = json.loads((tmp_path / "snap.metadata.json").read_text(encoding="utf-8"))
    assert any("blanks are not filled" in note for note in sidecar["filters"]["notes"])


def test_cli_snapshot_table_to_file(base: list[str], tmp_path: Path) -> None:
    output = tmp_path / "snap.txt"
    result = runner.invoke(app, [*base, "snapshot", "latest", "--top", "2", "--output", str(output)])
    assert result.exit_code == 0, result.output
    assert "stackoverflow-survey-rank" in output.read_text(encoding="utf-8")


def test_cli_snapshot_invalid_when_exits_2(base: list[str]) -> None:
    result = runner.invoke(app, [*base, "snapshot", "20x0"])
    assert result.exit_code == 2


def test_cli_snapshot_service_error_is_non_zero(base: list[str]) -> None:
    result = runner.invoke(app, [*base, "snapshot", "2020", "--languages", "python", "--top", "3"])
    assert result.exit_code != 0
    assert "either" in str(result.exception)


def test_snapshot_csv_preserves_derivation_and_stored_versions(base: list[str], tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "langrank.sqlite") as connection:
        connection.execute(
            "UPDATE observations SET is_derived = 1, derivation_method = 'test-method', "
            "parser_version = CASE language_id WHEN 'python' THEN 'old-a' ELSE 'old-b' END "
            "WHERE rating_id = 'tiobe' AND period_label = '2020-12' AND language_id IN ('python', 'java')"
        )
    output = tmp_path / "snap.csv"
    result = runner.invoke(
        app,
        [
            *base,
            "snapshot",
            "2020",
            "--languages",
            "python,java,c++",
            "--ratings",
            "tiobe,pypl",
            "--format",
            "csv",
            "--output",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    rows = {row["language_id"]: row for row in csv.DictReader(io.StringIO(output.read_text()))}
    assert rows["python"]["tiobe_is_derived"] == "true"
    assert rows["python"]["tiobe_derivation_method"] == "test-method"
    assert rows["c++"]["pypl_is_derived"] == ""
    sidecar = json.loads(output.with_suffix(".metadata.json").read_text())
    assert set(sidecar["provider_versions"]["tiobe"]) >= {"old-a", "old-b"}
