from __future__ import annotations

import pytest

from langrank.analysis import parse_snapshot_target
from langrank.db import Database
from langrank.errors import AnalysisError
from langrank.services.snapshot import SnapshotRequest, SnapshotService

Y2020 = parse_snapshot_target("2020")
LATEST = parse_snapshot_target("latest")


def test_snapshot_year_cells_come_from_that_year(multi_rating_database: Database) -> None:
    table = SnapshotService(multi_rating_database).snapshot(SnapshotRequest(target=Y2020))
    assert [column.rating_id for column in table.columns] == ["pypl", "redmonk", "stackoverflow-survey", "tiobe"]
    cells = [cell for row in table.rows for cell in row.cells.values() if cell is not None]
    assert cells
    assert all(cell.period_start.year == 2020 for cell in cells)
    for column in table.columns:
        assert column.reference is not None
        column_cells = [row.cells[column.rating_id] for row in table.rows]
        assert {cell.period_start for cell in column_cells if cell is not None} == {column.reference.period_start}


def test_snapshot_latest_uses_latest_per_source(multi_rating_database: Database) -> None:
    table = SnapshotService(multi_rating_database).snapshot(SnapshotRequest(target=LATEST))
    for column in table.columns:
        assert column.reference is not None
        latest = multi_rating_database.latest_observation_for_provider(column.rating_id)
        assert column.reference.period_start.isoformat() == latest
        assert any(note.startswith(f"{column.rating_id}: as of ") for note in table.notes)


def test_snapshot_missing_cell_is_none(multi_rating_database: Database) -> None:
    table = SnapshotService(multi_rating_database).snapshot(
        SnapshotRequest(target=Y2020, rating_ids=["pypl", "tiobe"], language_ids=["c++", "c-cpp"])
    )
    rows = {row.language_id: row for row in table.rows}
    assert rows["c++"].cells["pypl"] is None
    assert rows["c++"].cells["tiobe"] is not None
    pypl_cell = rows["c-cpp"].cells["pypl"]
    assert pypl_cell is not None and pypl_cell.rank is not None
    assert rows["c-cpp"].cells["tiobe"] is None
    assert "pypl reports C and C++ as the combined category c-cpp" in table.notes


def test_snapshot_explicit_rating_without_data_is_blank_column(multi_rating_database: Database) -> None:
    table = SnapshotService(multi_rating_database).snapshot(
        SnapshotRequest(target=parse_snapshot_target("1999"), rating_ids=["tiobe", "pypl"], language_ids=["python"])
    )
    assert [column.reference for column in table.columns] == [None, None]
    assert table.rows[0].cells == {"tiobe": None, "pypl": None}
    assert "tiobe: no observation in 1999" in table.notes


def test_snapshot_top_n_uses_any_column(multi_rating_database: Database) -> None:
    service = SnapshotService(multi_rating_database)
    full = service.snapshot(SnapshotRequest(target=Y2020))
    expected = {
        row.language_id for row in full.rows if any(cell is not None and cell.rank == 1 for cell in row.cells.values())
    }
    top = service.snapshot(SnapshotRequest(target=Y2020, top=1))
    assert {row.language_id for row in top.rows} == expected
    assert len(expected) >= 1


def test_snapshot_sort_by_rating_blanks_last(multi_rating_database: Database) -> None:
    table = SnapshotService(multi_rating_database).snapshot(
        SnapshotRequest(target=Y2020, rating_ids=["pypl", "tiobe"], sort_by="tiobe")
    )
    ranks = [row.cells["tiobe"].rank if row.cells["tiobe"] else None for row in table.rows]
    present = [rank for rank in ranks if rank is not None]
    assert present == sorted(present)
    assert ranks[len(present) :] == [None] * (len(ranks) - len(present))
    assert None in ranks  # c-cpp has no tiobe cell


def test_snapshot_rejects_languages_and_top_together(multi_rating_database: Database) -> None:
    with pytest.raises(AnalysisError, match="either"):
        SnapshotService(multi_rating_database).snapshot(SnapshotRequest(target=Y2020, language_ids=["python"], top=3))


@pytest.mark.parametrize(
    ("request_kwargs", "match"),
    [
        ({"sort_by": "redmonk", "rating_ids": ["tiobe", "pypl"]}, "not a column"),
        ({"rating_ids": ["tiobe", "nope"]}, "Unknown rating"),
        ({"rating_ids": ["tiobe", "tiobe"]}, "Duplicate"),
        ({"rating_ids": ["tiobe"], "metric_overrides": {"pypl": "pypl-rank"}}, "not in --ratings"),
    ],
)
def test_snapshot_request_validation(multi_rating_database: Database, request_kwargs: dict, match: str) -> None:
    with pytest.raises(AnalysisError, match=match):
        SnapshotService(multi_rating_database).snapshot(SnapshotRequest(target=Y2020, **request_kwargs))


def test_snapshot_is_read_only(multi_rating_database: Database) -> None:
    before = multi_rating_database.count_observations("tiobe")
    SnapshotService(multi_rating_database).snapshot(SnapshotRequest(target=LATEST))
    assert multi_rating_database.count_observations("tiobe") == before
