from __future__ import annotations

import calendar
import csv
import io
import json
import logging
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.text import Text

from langrank import __version__
from langrank.analysis import (
    DERIVED_COMPOSITE_LABEL,
    CompositeGap,
    CompositeResult,
    CompositeSpec,
    NormalizationOptions,
    NormalizedPoint,
    build_composite_spec,
    get_normalization_method,
    parse_int_map,
    parse_metric_map,
    parse_snapshot_target,
)
from langrank.config import AppConfig, resolve_config
from langrank.db import Database
from langrank.db.migrations import SCHEMA_VERSION
from langrank.errors import AnalysisError, LangRankError
from langrank.exports.csv_export import export_csv
from langrank.exports.json_export import (
    export_json_nested,
    export_json_records,
    write_metadata_sidecar,
)
from langrank.models import FetchRequest, FetchRunStatus, QueryFilters
from langrank.plotting.service import PlotService
from langrank.providers import ProviderRegistry
from langrank.providers.base import FetchPayload, SupportsRawImport
from langrank.services.comparison import ComparisonRequest, ComparisonService
from langrank.services.composite import CompositeRequest, CompositeService
from langrank.services.fetch import FetchService
from langrank.services.query import QueryService
from langrank.services.snapshot import SnapshotRequest, SnapshotService, SnapshotTable
from langrank.services.status import StatusService
from langrank.services.validation import ValidationService

app = typer.Typer(help="LangRank CLI", no_args_is_help=True)
ratings_app = typer.Typer(help="Inspect ratings/providers", invoke_without_command=True)
languages_app = typer.Typer(help="Inspect canonical languages", invoke_without_command=True)
export_app = typer.Typer(help="Export observations")
plot_app = typer.Typer(help="Plot rating history", invoke_without_command=True)
app.add_typer(ratings_app, name="ratings")
app.add_typer(languages_app, name="languages")
app.add_typer(export_app, name="export")
app.add_typer(plot_app, name="plot")
console = Console()
err_console = Console(stderr=True)


class AppState:
    def __init__(self, config: AppConfig, verbose: int, quiet: bool) -> None:
        self.config = config
        self.verbose = verbose
        self.quiet = quiet
        self.database = Database(config.db_path)
        self.providers = ProviderRegistry(config.cache_path)


def _parse_date(value: Optional[str], *, is_end: bool = False) -> Optional[date]:
    """Parse a ``--since``/``--until`` bound given as ``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD``.

    Year and month forms expand to the first day of the period for a start bound and
    to the last day for an end bound (``is_end``).
    """
    if value is None:
        return None
    try:
        if len(value) == 4 and value.isdigit():
            return date(int(value), 12 if is_end else 1, 31 if is_end else 1)
        if len(value) == 7 and value[4] == "-":
            year, month = int(value[:4]), int(value[5:])
            if not is_end:
                return date(year, month, 1)
            return date(year, month, calendar.monthrange(year, month)[1])
        return date.fromisoformat(value)
    except ValueError as exc:
        raise LangRankError(f"Invalid date {value!r}: expected YYYY, YYYY-MM or YYYY-MM-DD.") from exc


def _language_ids(state: AppState, names: Optional[str], rating_id: Optional[str]) -> list[str]:
    if not names:
        return []
    resolved: list[str] = []
    for name in [item.strip() for item in names.split(",") if item.strip()]:
        language_id = state.database.alias_to_language(name, rating_id) or state.database.alias_to_language(name)
        if language_id is None:
            if rating_id == "pypl" and name.lower() in {"c++", "c", "c/c++"}:
                raise LangRankError("PYPL reports C/C++ as a combined source category.\nUse canonical language: c-cpp")
            suggestions = state.database.language_suggestions(name)
            message = f"Unknown language '{name}'."
            if suggestions:
                message = f"{message}\n\nDid you mean:\n  " + "\n  ".join(suggestions)
            raise LangRankError(message)
        resolved.append(language_id)
    return resolved


def _build_filters(
    state: AppState,
    rating: Optional[str],
    metric: Optional[str],
    language: Optional[str],
    languages: Optional[str],
    all_languages: bool,
    since: Optional[str],
    until: Optional[str],
    years: Optional[int],
    year: Optional[int],
    top: Optional[int] = None,
    top_current: Optional[int] = None,
) -> QueryFilters:
    selected_names = ",".join(filter(None, [language, languages])) or None
    if rating is not None:
        provider_metrics = state.providers.get(rating).metadata().metrics
        available_ids = [definition.id for definition in provider_metrics]
        if metric is None:
            metric = state.providers.get(rating).metadata().default_metric
        elif metric not in available_ids:
            mapped = [item for item in available_ids if item.endswith(f"-{metric}")]
            if len(mapped) == 1:
                metric = mapped[0]
            else:
                available = "\n  ".join(sorted(available_ids))
                raise LangRankError(
                    f"Metric '{metric}' is not available for {rating}.\n\nAvailable metrics:\n  {available}"
                )
    return QueryFilters(
        rating_id=rating,
        metric_id=metric,
        language_ids=_language_ids(state, selected_names, rating),
        all_languages=all_languages,
        since=_parse_date(since),
        until=_parse_date(until, is_end=True),
        years=years,
        year=year,
        top=top,
        top_current=top_current,
    )


def _split_csv(value: Optional[str]) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def _render_normalized_points(points: list[NormalizedPoint], format_name: str) -> None:
    """Print derived points; JSON goes to stdout unadorned so it stays machine-readable."""
    if format_name == "json":
        typer.echo(json.dumps([point.to_dict() for point in points], indent=2))
        return
    table = Table(title="Derived values (not raw source data)")
    for column in [
        "rating",
        "metric",
        "period",
        "raw_rank",
        "raw_value",
        "n",
        "n_source",
        "score",
        "derivation_method",
    ]:
        table.add_column(column, overflow="fold")
    for point in points:
        table.add_row(
            point.rating_id,
            point.metric_id,
            point.period_label,
            "-" if point.raw_rank is None else str(point.raw_rank),
            "-" if point.raw_value is None else f"{point.raw_value:g}",
            "-" if point.population is None else str(point.population),
            point.population_source.value if point.population_source else "-",
            f"{point.score:.4f}",
            Text(point.derivation_method),
        )
    console.print(table)


def _render_rows(rows: list[Any], format_name: str) -> None:
    if format_name == "json":
        console.print_json(data=json.dumps([asdict(row) for row in rows]))
        return
    if format_name == "csv":
        headers = list(asdict(rows[0]).keys()) if rows else []
        console.print(",".join(headers))
        for row in rows:
            console.print(",".join(str(getattr(row, header)) for header in headers))
        return
    table = Table(title="Observations")
    for column in [
        "rating_id",
        "metric_id",
        "language_id",
        "period_label",
        "rank",
        "value",
        "unit",
    ]:
        table.add_column(column)
    for row in rows:
        table.add_row(
            row.rating_id,
            row.metric_id,
            row.language_id,
            row.period_label,
            str(row.rank),
            str(row.value),
            row.unit,
        )
    console.print(table)


@app.callback()
def main_callback(
    ctx: typer.Context,
    db: Annotated[Optional[Path], typer.Option("--db", help="Override database path")] = None,
    cache: Annotated[Optional[Path], typer.Option("--cache", help="Override cache path")] = None,
    config: Annotated[Optional[Path], typer.Option("--config", help="Override config path")] = None,
    verbose: Annotated[int, typer.Option("-v", count=True, help="Increase verbosity")] = 0,
    quiet: Annotated[bool, typer.Option("--quiet", help="Suppress non-essential output")] = False,
) -> None:
    level = (
        logging.ERROR if quiet else logging.DEBUG if verbose >= 2 else logging.INFO if verbose == 1 else logging.WARNING
    )
    logging.basicConfig(level=level)
    ctx.obj = AppState(resolve_config(cli_db=db, cli_cache=cache, cli_config=config), verbose, quiet)


@app.command()
def doctor(ctx: typer.Context) -> None:
    state: AppState = ctx.obj
    versions = {row["rating_id"]: row["parser_version"] for row in state.database.provider_versions()}
    table = Table(title="Doctor")
    table.add_column("Item")
    table.add_column("Value")
    rows = {
        "langrank version": __version__,
        "Python version": sys.version.split()[0],
        "DB path": str(state.config.db_path),
        "cache path": str(state.config.cache_path),
        "config path": str(state.config.config_path),
        "schema version": str(state.database.schema_version()),
        "expected schema version": str(SCHEMA_VERSION),
        "enabled providers": ", ".join(provider.provider_id for provider in state.providers.all()),
        "provider/parser versions": json.dumps(
            versions or {provider.provider_id: provider.metadata().parser_version for provider in state.providers.all()}
        ),
    }
    for key, value in rows.items():
        table.add_row(key, value)
    console.print(table)


def _render_ratings_table(state: AppState) -> None:
    for provider in state.providers.all():
        state.database.upsert_provider_metadata(provider.metadata())
    table = Table(title="Ratings")
    table.add_column("ID")
    table.add_column("Name")
    table.add_column("Granularity")
    table.add_column("Default metric")
    for row in state.database.list_ratings():
        table.add_row(row["id"], row["display_name"], row["native_granularity"], row["default_metric"])
    console.print(table)


@ratings_app.callback()
def ratings_list(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    state: AppState = ctx.obj
    _render_ratings_table(state)


@ratings_app.command("show")
def ratings_show(ctx: typer.Context, provider_id: str) -> None:
    state: AppState = ctx.obj
    provider = state.providers.get(provider_id)
    state.database.upsert_provider_metadata(provider.metadata())
    rating = state.database.get_rating(provider_id)
    assert rating is not None
    table = Table(title=f"Rating {provider_id}")
    table.add_column("Field")
    table.add_column("Value")
    metrics = ", ".join(metric.id for metric in state.database.list_metrics(provider_id))
    caveats = "; ".join(provider.metadata().caveats)
    for field, value in {
        "name": rating["display_name"],
        "description": rating["description"],
        "homepage": rating["homepage"] or "-",
        "native_granularity": rating["native_granularity"],
        "default_metric": rating["default_metric"],
        "available_metrics": metrics,
        "caveats": caveats,
    }.items():
        table.add_row(field, value)
    console.print(table)


def _render_languages_table(state: AppState) -> None:
    table = Table(title="Languages")
    table.add_column("Canonical")
    table.add_column("Display")
    for row in state.database.list_languages():
        table.add_row(row["canonical_name"], row["display_name"])
    console.print(table)


@languages_app.callback()
def languages_list(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    state: AppState = ctx.obj
    _render_languages_table(state)


@languages_app.command("show")
def languages_show(ctx: typer.Context, language: str) -> None:
    state: AppState = ctx.obj
    language_id = state.database.alias_to_language(language)
    if language_id is None:
        suggestions = state.database.language_suggestions(language)
        message = f"Unknown language '{language}'."
        if suggestions:
            message = f"{message}\n\nDid you mean:\n  " + "\n  ".join(suggestions)
        raise LangRankError(message)
    row = state.database.find_language(language_id)
    assert row is not None
    table = Table(title=f"Language {language}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("canonical_name", row["canonical_name"])
    table.add_row("display_name", row["display_name"])
    console.print(table)


@languages_app.command("aliases")
def languages_aliases(ctx: typer.Context, rating: Optional[str] = None) -> None:
    state: AppState = ctx.obj
    table = Table(title="Language aliases")
    table.add_column("Rating")
    table.add_column("Alias")
    table.add_column("Canonical")
    for alias in state.database.list_aliases(rating):
        table.add_row(alias.rating_id or "global", alias.source_name, alias.language_id)
    console.print(table)


@app.command()
def fetch(
    ctx: typer.Context,
    provider_id: str,
    since: Optional[str] = None,
    until: Optional[str] = None,
    years: Optional[int] = None,
    force: bool = False,
    refresh: bool = False,
    offline: bool = False,
    no_cache: bool = False,
    dry_run: bool = False,
    source: Optional[str] = None,
) -> None:
    state: AppState = ctx.obj
    if provider_id == "all":
        providers = state.providers.all()
    else:
        try:
            providers = [state.providers.get(provider_id)]
        except LangRankError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=2) from exc
    service = FetchService(state.database)
    failed = False
    for provider in providers:
        try:
            summary = service.fetch(
                provider,
                FetchRequest(
                    since=_parse_date(since),
                    until=_parse_date(until, is_end=True),
                    years=years,
                    force=force,
                    refresh=refresh,
                    offline=offline,
                    no_cache=no_cache,
                    dry_run=dry_run,
                    verbose=state.verbose,
                    source=source,
                ),
            )
            console.print(
                f"SUCCESS {summary.provider_id} seen={summary.records_seen} inserted={summary.records_inserted} updated={summary.records_updated}"
            )
            if summary.validation_report.issues:
                for issue in summary.validation_report.issues:
                    console.print(f"[{issue.severity.value}] {issue.code}: {issue.message}")
        except Exception as exc:
            failed = True
            console.print(f"FAILED  {provider.provider_id}: {exc}")
    if failed:
        raise typer.Exit(code=1)


@app.command("import")
def import_data(
    ctx: typer.Context,
    rating: str = typer.Option(..., "--rating"),
    path: Path = typer.Argument(...),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    state: AppState = ctx.obj
    provider = state.providers.get(rating)
    metadata = provider.metadata()
    state.database.upsert_provider_metadata(metadata)
    # A provider that supports streaming import (e.g. jetbrains raw-data) owns its own
    # capped, streamed read of the large untrusted file; every other provider keeps the
    # default whole-file bytes path. Dispatch only - parsing logic stays in the provider.
    if isinstance(provider, SupportsRawImport):
        records = provider.import_path(path)
    else:
        payload = FetchPayload(artifact=None, content=path.read_bytes())
        records = provider.parse(payload)
    observations = provider.normalize(records)
    report = provider.validate(observations)
    if report.ok and not dry_run:
        fetch_run_id = state.database.create_fetch_run(provider.provider_id)
        inserted, updated = state.database.upsert_observations(observations, fetch_run_id)
        state.database.finish_fetch_run(
            fetch_run_id,
            status=FetchRunStatus.SUCCESS,
            records_seen=len(records),
            records_inserted=inserted,
            records_updated=updated,
            warnings=[],
            error=None,
        )
        console.print(f"Imported {rating}: seen={len(records)} inserted={inserted} updated={updated}")
    else:
        console.print(f"Imported {rating}: seen={len(records)} dry_run={dry_run} ok={report.ok}")


@app.command()
def query(
    ctx: typer.Context,
    rating: Optional[str] = typer.Option(None, "--rating"),
    metric: Optional[str] = typer.Option(None, "--metric"),
    language: Optional[str] = typer.Option(None, "--language"),
    languages: Optional[str] = typer.Option(None, "--languages"),
    all_languages: bool = typer.Option(False, "--all-languages"),
    since: Optional[str] = typer.Option(None, "--since"),
    until: Optional[str] = typer.Option(None, "--until"),
    years: Optional[int] = typer.Option(None, "--years"),
    year: Optional[int] = typer.Option(None, "--year"),
    format_name: str = typer.Option("table", "--format"),
) -> None:
    state: AppState = ctx.obj
    service = QueryService(state.database)
    filters = _build_filters(state, rating, metric, language, languages, all_languages, since, until, years, year)
    rows = service.query(filters)
    _render_rows(rows, format_name)


@export_app.command("csv")
def export_csv_command(
    ctx: typer.Context,
    output: Path = typer.Option(..., "--output"),
    rating: Optional[str] = typer.Option(None, "--rating"),
    ratings: Optional[str] = typer.Option(None, "--ratings"),
    metric: Optional[str] = typer.Option(None, "--metric"),
    language: Optional[str] = typer.Option(None, "--language"),
    languages: Optional[str] = typer.Option(None, "--languages"),
    all_languages: bool = typer.Option(False, "--all-languages"),
    since: Optional[str] = typer.Option(None, "--since"),
    until: Optional[str] = typer.Option(None, "--until"),
    years: Optional[int] = typer.Option(None, "--years"),
    year: Optional[int] = typer.Option(None, "--year"),
    metadata_sidecar: bool = typer.Option(True, "--metadata-sidecar/--no-metadata-sidecar"),
) -> None:
    state: AppState = ctx.obj
    sidecar_filters: Optional[QueryFilters] = None
    provider_ids = [item.strip() for item in (ratings or "").split(",") if item.strip()]
    if rating:
        provider_ids.append(rating)
    rows = []
    if provider_ids:
        for provider_id in sorted(set(provider_ids)):
            filters = _build_filters(
                state,
                provider_id,
                metric,
                language,
                languages,
                all_languages,
                since,
                until,
                years,
                year,
            )
            sidecar_filters = filters
            rows.extend(QueryService(state.database).query(filters))
    else:
        filters = _build_filters(state, rating, metric, language, languages, all_languages, since, until, years, year)
        sidecar_filters = filters
        rows = QueryService(state.database).query(filters)
    export_csv(rows, output)
    if metadata_sidecar:
        versions = {provider.provider_id: provider.metadata().parser_version for provider in state.providers.all()}
        write_metadata_sidecar(output, asdict(sidecar_filters) if sidecar_filters else {}, versions)
    console.print(f"Wrote {output}")


@export_app.command("json")
def export_json_command(
    ctx: typer.Context,
    output: Path = typer.Option(..., "--output"),
    rating: Optional[str] = typer.Option(None, "--rating"),
    ratings: Optional[str] = typer.Option(None, "--ratings"),
    metric: Optional[str] = typer.Option(None, "--metric"),
    language: Optional[str] = typer.Option(None, "--language"),
    languages: Optional[str] = typer.Option(None, "--languages"),
    all_languages: bool = typer.Option(False, "--all-languages"),
    since: Optional[str] = typer.Option(None, "--since"),
    until: Optional[str] = typer.Option(None, "--until"),
    years: Optional[int] = typer.Option(None, "--years"),
    year: Optional[int] = typer.Option(None, "--year"),
    layout: str = typer.Option("records", "--layout"),
    metadata_sidecar: bool = typer.Option(True, "--metadata-sidecar/--no-metadata-sidecar"),
) -> None:
    state: AppState = ctx.obj
    sidecar_filters: Optional[QueryFilters] = None
    provider_ids = [item.strip() for item in (ratings or "").split(",") if item.strip()]
    if rating:
        provider_ids.append(rating)
    rows = []
    if provider_ids:
        for provider_id in sorted(set(provider_ids)):
            filters = _build_filters(
                state,
                provider_id,
                metric,
                language,
                languages,
                all_languages,
                since,
                until,
                years,
                year,
            )
            sidecar_filters = filters
            rows.extend(QueryService(state.database).query(filters))
    else:
        filters = _build_filters(state, rating, metric, language, languages, all_languages, since, until, years, year)
        sidecar_filters = filters
        rows = QueryService(state.database).query(filters)
    if layout == "nested":
        export_json_nested(rows, output)
    else:
        export_json_records(rows, output)
    if metadata_sidecar:
        versions = {provider.provider_id: provider.metadata().parser_version for provider in state.providers.all()}
        write_metadata_sidecar(output, asdict(sidecar_filters) if sidecar_filters else {}, versions)
    console.print(f"Wrote {output}")


@plot_app.callback()
def plot_callback(
    ctx: typer.Context,
    rating: Optional[str] = typer.Option(None, "--rating"),
    metric: str = typer.Option("rating", "--metric"),
    language: Optional[str] = typer.Option(None, "--language"),
    languages: Optional[str] = typer.Option(None, "--languages"),
    all_languages: bool = typer.Option(False, "--all-languages"),
    top: Optional[int] = typer.Option(None, "--top"),
    top_current: Optional[int] = typer.Option(None, "--top-current"),
    since: Optional[str] = typer.Option(None, "--since"),
    until: Optional[str] = typer.Option(None, "--until"),
    years: Optional[int] = typer.Option(None, "--years"),
    output: Optional[Path] = typer.Option(None, "--output"),
    title: Optional[str] = typer.Option(None, "--title"),
    width: float = typer.Option(10.0, "--width"),
    height: float = typer.Option(6.0, "--height"),
    dpi: int = typer.Option(100, "--dpi"),
    markers: bool = typer.Option(False, "--markers"),
    invert_rank: bool = typer.Option(True, "--invert-rank/--no-invert-rank"),
) -> None:
    """Plot one rating's raw history (or run a sub-command such as 'compare')."""
    if ctx.invoked_subcommand is not None:
        return
    state: AppState = ctx.obj
    filters = _build_filters(
        state,
        rating,
        metric,
        language,
        languages,
        all_languages,
        since,
        until,
        years,
        None,
        top,
        top_current,
    )
    rows = [row for row in QueryService(state.database).query(filters) if row.metric_id == metric]
    rating_ids = sorted({row.rating_id for row in rows})
    if len(rating_ids) > 1:
        raise LangRankError(
            "Refusing to plot raw values from several ratings on one axis "
            f"({', '.join(rating_ids)}): rating axes are not comparable. Use 'langrank plot compare' "
            "for a normalized cross-rating comparison, or pass --rating."
        )
    PlotService().plot(
        rows,
        metric_id=metric,
        output=output,
        title=title,
        width=width,
        height=height,
        dpi=dpi,
        markers=markers,
        invert_rank=invert_rank,
    )
    if output:
        console.print(f"Wrote {output}")


@plot_app.command("compare")
def plot_compare(
    ctx: typer.Context,
    language: str = typer.Option(..., "--language", help="Exactly one language to compare"),
    ratings: str = typer.Option(..., "--ratings", help="Comma-separated ratings (at least two)"),
    normalize: str = typer.Option("rank-percentile", "--normalize", help="Normalization method; 'none' is not allowed"),
    metric_map: Optional[str] = typer.Option(None, "--metric-map", help="rating=metric,... overrides"),
    rank_population: Optional[str] = typer.Option(
        None, "--rank-population", help="rating=N,... ranked population sizes"
    ),
    common_top: Optional[int] = typer.Option(
        None, "--common-top", min=1, help="Compare positions within a common top N"
    ),
    since: Optional[str] = typer.Option(None, "--since"),
    until: Optional[str] = typer.Option(None, "--until"),
    years: Optional[int] = typer.Option(None, "--years"),
    output: Optional[Path] = typer.Option(None, "--output"),
    title: Optional[str] = typer.Option(None, "--title"),
    width: float = typer.Option(10.0, "--width"),
    height: float = typer.Option(6.0, "--height"),
    dpi: int = typer.Option(100, "--dpi"),
    markers: bool = typer.Option(True, "--markers/--no-markers"),
    show_values: bool = typer.Option(False, "--show-values", help="Print the derived values"),
    format_name: str = typer.Option("table", "--format", help="table or json (for --show-values)"),
) -> None:
    """Compare one language across ratings on a normalized, explicitly derived axis."""
    state: AppState = ctx.obj
    try:
        get_normalization_method(normalize)
    except AnalysisError as exc:
        raise typer.BadParameter(str(exc), param_hint="--normalize") from exc
    if format_name not in {"table", "json"}:
        raise typer.BadParameter("expected 'table' or 'json'.", param_hint="--format")
    if "," in language:
        raise typer.BadParameter("exactly one language is supported.", param_hint="--language")
    rating_ids = _split_csv(ratings)
    if len(rating_ids) < 2:
        raise typer.BadParameter("cross-rating comparison needs at least two ratings.", param_hint="--ratings")
    try:
        metric_overrides = parse_metric_map(metric_map)
        options = NormalizationOptions(
            population_overrides=parse_int_map(rank_population, option_name="--rank-population"),
            common_top_n=common_top,
        )
    except AnalysisError as exc:
        raise typer.BadParameter(str(exc)) from exc
    metadata = {rating_id: state.providers.get(rating_id).metadata() for rating_id in rating_ids}
    language_ids = _language_ids(state, language, None)
    request = ComparisonRequest(
        language_ids=language_ids,
        rating_ids=rating_ids,
        method=normalize,
        metric_overrides=metric_overrides,
        options=options,
        since=_parse_date(since),
        until=_parse_date(until, is_end=True),
        years=years,
    )
    result = ComparisonService(state.database, metadata).compare(request)
    for warning in result.warnings:
        err_console.print(f"[yellow]warning: {escape(warning)}[/yellow]")
    for rating_id, language_id in result.missing:
        err_console.print(f"[yellow]no data: {language_id} has no {result.method_id} points in {rating_id}[/yellow]")
    for excluded in result.excluded:
        row = excluded.row
        err_console.print(
            f"excluded: {row.language_id} {row.rating_id} {row.period_label}: {excluded.reason}",
            markup=False,
        )
    if show_values:
        _render_normalized_points([p for s in result.series for p in s.points], format_name)
    language_row = state.database.find_language(language_ids[0])
    language_label = str(language_row["display_name"]) if language_row is not None else language_ids[0]
    PlotService().plot_compare(
        result,
        language_label=language_label,
        output=output,
        title=title,
        width=width,
        height=height,
        dpi=dpi,
        markers=markers,
    )
    if output:
        err_console.print(f"Wrote {output}")


_SNAPSHOT_RULE = "Cells are stored observations at each column's reference period; blanks are not filled."


def _snapshot_to_json(table: SnapshotTable) -> dict[str, Any]:
    """Serialise a snapshot; blank cells are ``null`` and every cell keeps its true date."""
    return {
        "target": {"kind": table.target.kind.value, "year": table.target.year},
        "columns": [
            {
                "rating_id": column.rating_id,
                "metric_id": column.metric_id,
                "period_label": column.reference.period_label if column.reference else None,
                "period_start": column.reference.period_start.isoformat() if column.reference else None,
                "date_note": column.reference.date_note if column.reference else None,
            }
            for column in table.columns
        ],
        "rows": [
            {
                "language_id": row.language_id,
                "display_name": row.display_name,
                "cells": {
                    rating_id: None
                    if cell is None
                    else {
                        "rank": cell.rank,
                        "value": cell.value,
                        "period_label": cell.period_label,
                        "period_start": cell.period_start.isoformat(),
                        "source_url": cell.source_url,
                        "is_derived": cell.is_derived,
                        "derivation_method": cell.derivation_method,
                        "parser_version": cell.parser_version,
                    }
                    for rating_id, cell in row.cells.items()
                },
            }
            for row in table.rows
        ],
        "notes": table.notes,
    }


def _snapshot_to_csv_rows(table: SnapshotTable) -> list[dict[str, str]]:
    """One dict per language with ``<rating>_rank``/``<rating>_period``; blanks are ``""``, never ``0``."""
    result: list[dict[str, str]] = []
    for row in table.rows:
        item = {"language_id": row.language_id, "display_name": row.display_name}
        for column in table.columns:
            cell = row.cells[column.rating_id]
            item[f"{column.rating_id}_rank"] = str(cell.rank) if cell is not None and cell.rank is not None else ""
            item[f"{column.rating_id}_period"] = cell.period_label if cell is not None else ""
            item[f"{column.rating_id}_is_derived"] = str(cell.is_derived).lower() if cell is not None else ""
            item[f"{column.rating_id}_derivation_method"] = (cell.derivation_method or "") if cell is not None else ""
        result.append(item)
    return result


def _snapshot_rich_table(table: SnapshotTable) -> tuple[Table, list[str]]:
    rich_table = Table(title=f"Snapshot {table.target} (stored ranks, not combined)")
    rich_table.add_column("language")
    for column in table.columns:
        period = column.reference.period_label if column.reference else "no data"
        rich_table.add_column(f"{column.rating_id}\n{column.metric_id}\n{period}", justify="right", overflow="fold")
    footnotes: dict[str, set[str]] = {}
    for row in table.rows:
        values = [row.display_name]
        for column in table.columns:
            cell = row.cells[column.rating_id]
            if cell is None or cell.rank is None:
                values.append("—")
                continue
            text = str(cell.rank)
            if cell.is_derived:
                text += "*"
                footnotes.setdefault(column.rating_id, set()).add(cell.derivation_method or "provider-derived")
            values.append(text)
        rich_table.add_row(*values)
    lines = [
        f"* {rating_id}: rank derived by the provider ({', '.join(sorted(methods))})"
        for rating_id, methods in footnotes.items()
    ]
    return rich_table, lines


@app.command()
def snapshot(
    ctx: typer.Context,
    when: str = typer.Argument(..., help="YYYY or 'latest'"),
    ratings: Optional[str] = typer.Option(None, "--ratings", help="Comma-separated ratings (default: all with data)"),
    metric_map: Optional[str] = typer.Option(None, "--metric-map", help="rating=metric,... overrides"),
    languages: Optional[str] = typer.Option(None, "--languages"),
    top: Optional[int] = typer.Option(None, "--top", min=1, help="Languages ranked <= N in any column"),
    sort_by: Optional[str] = typer.Option(None, "--sort-by", help="Sort by this rating's rank"),
    format_name: str = typer.Option("table", "--format", help="table, json or csv"),
    output: Optional[Path] = typer.Option(None, "--output"),
) -> None:
    """Show each rating's stored rank side by side at one point in time (no interpolation)."""
    state: AppState = ctx.obj
    try:
        target = parse_snapshot_target(when)
    except AnalysisError as exc:
        raise typer.BadParameter(str(exc), param_hint="WHEN") from exc
    if format_name not in {"table", "json", "csv"}:
        raise typer.BadParameter("expected 'table', 'json' or 'csv'.", param_hint="--format")
    rating_ids = _split_csv(ratings)
    metadata = {rating_id: state.providers.get(rating_id).metadata() for rating_id in rating_ids}
    request = SnapshotRequest(
        target=target,
        rating_ids=rating_ids,
        metric_overrides=parse_metric_map(metric_map),
        language_ids=_language_ids(state, languages, None),
        top=top,
        sort_by=sort_by,
    )
    table = SnapshotService(state.database, metadata).snapshot(request)
    if format_name == "json":
        text = json.dumps(_snapshot_to_json(table), indent=2)
    elif format_name == "csv":
        csv_rows = _snapshot_to_csv_rows(table)
        buffer = io.StringIO()
        headers = ["language_id", "display_name"] + [
            f"{column.rating_id}_{suffix}"
            for column in table.columns
            for suffix in ("rank", "period", "is_derived", "derivation_method")
        ]
        writer = csv.DictWriter(buffer, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        writer.writerows(csv_rows)
        text = buffer.getvalue()
    else:
        rich_table, footnotes = _snapshot_rich_table(table)
        target_console = console
        handle = None
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            handle = output.open("w", encoding="utf-8")
            target_console = Console(file=handle, width=200)
        try:
            target_console.print(rich_table)
            for line in [*footnotes, *table.notes, _SNAPSHOT_RULE]:
                target_console.print(line, markup=False)
        finally:
            if handle is not None:
                handle.close()
        if output is not None:
            err_console.print(f"Wrote {output}")
        return
    if output is None:
        typer.echo(text, nl=not text.endswith("\n"))
        for note in [*table.notes, _SNAPSHOT_RULE]:
            err_console.print(note, markup=False)
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    versions = {
        column.rating_id: sorted(
            {cell.parser_version for row in table.rows if (cell := row.cells[column.rating_id]) is not None}
        )
        for column in table.columns
    }
    columns = _snapshot_to_json(table)["columns"]
    write_metadata_sidecar(
        output,
        {"target": str(table.target), "columns": columns, "notes": [*table.notes, _SNAPSHOT_RULE]},
        versions,
    )
    err_console.print(f"Wrote {output}")


_COMPOSITE_BANNER = "DERIVED COMPOSITE - not a source rating"
_COMPOSITE_GRID = "annual grid; latest observation in each year per source"


def _composite_spec_dict(spec: CompositeSpec) -> dict[str, Any]:
    return {
        "rating_ids": list(spec.rating_ids),
        "metric": spec.metric_selector,
        "normalize": spec.method,
        "method_id": spec.method_id,
        "weights": spec.weights,
        "missing": spec.missing.value,
        "min_sources": spec.min_sources,
        "derivation_method": spec.describe(),
    }


def _composite_gap_dict(gap: CompositeGap) -> dict[str, Any]:
    return {
        "language_id": gap.language_id,
        "year": gap.year,
        "missing_ratings": list(gap.missing_ratings),
        "reason": gap.reason,
    }


def _composite_to_json(result: CompositeResult) -> dict[str, Any]:
    """Serialise a composite; every point carries its label and full contributions."""
    return {
        "label": DERIVED_COMPOSITE_LABEL,
        "spec": _composite_spec_dict(result.spec),
        "grid": "year",
        "grid_rule": _COMPOSITE_GRID,
        "points": [
            {
                "label": point.label,
                "is_derived": point.is_derived,
                "derivation_method": point.derivation_method,
                "year": point.year,
                "composite_rank": point.composite_rank,
                "language_id": point.language_id,
                "display_name": point.display_name,
                "score": point.score,
                "sources_present": point.sources_present,
                "sources_total": point.sources_total,
                "contributions": [
                    {
                        "rating_id": item.rating_id,
                        "metric_id": item.metric_id,
                        "source_period_label": item.source_period_label,
                        "source_period_start": item.source_period_start.isoformat(),
                        "raw_rank": item.raw_rank,
                        "raw_value": item.raw_value,
                        "normalized_score": item.normalized_score,
                        "normalization_label": item.normalization_label,
                        "weight": item.weight,
                        "effective_weight": item.effective_weight,
                        "parser_version": item.parser_version,
                        "source_document_id": item.source_document_id,
                    }
                    for item in point.contributions
                ],
            }
            for point in result.points
        ],
        "gaps": [_composite_gap_dict(gap) for gap in result.gaps],
        "dropped_languages": result.dropped_languages,
        "warnings": result.warnings,
    }


def _composite_csv_text(result: CompositeResult) -> str:
    """One row per point; per-rating columns are blank (never 0) when a rating was not used."""
    rating_ids = list(result.spec.rating_ids)
    headers = [
        "label",
        "year",
        "composite_rank",
        "language_id",
        "score",
        "sources_present",
        "sources_total",
        "derivation_method",
    ] + [
        f"{rating_id}_{suffix}"
        for rating_id in rating_ids
        for suffix in (
            "metric_id",
            "normalization_label",
            "normalized",
            "source_period",
            "effective_weight",
            "parser_version",
            "source_document_id",
        )
    ]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    for point in result.points:
        row: dict[str, Any] = {
            "label": point.label,
            "year": point.year,
            "composite_rank": point.composite_rank,
            "language_id": point.language_id,
            "score": f"{point.score:.6f}",
            "sources_present": point.sources_present,
            "sources_total": point.sources_total,
            "derivation_method": point.derivation_method,
        }
        contributions = {item.rating_id: item for item in point.contributions}
        for rating_id in rating_ids:
            item = contributions.get(rating_id)
            row[f"{rating_id}_metric_id"] = "" if item is None else item.metric_id
            row[f"{rating_id}_normalization_label"] = "" if item is None else item.normalization_label
            row[f"{rating_id}_normalized"] = "" if item is None else f"{item.normalized_score:.6f}"
            row[f"{rating_id}_source_period"] = "" if item is None else item.source_period_label
            row[f"{rating_id}_effective_weight"] = "" if item is None else f"{item.effective_weight:.6f}"
            row[f"{rating_id}_parser_version"] = "" if item is None else item.parser_version
            row[f"{rating_id}_source_document_id"] = "" if item is None else item.source_document_id or ""
        writer.writerow(row)
    return buffer.getvalue()


def _print_composite_table(result: CompositeResult, target: Console, explain: bool) -> None:
    target.print(f"[bold]{_COMPOSITE_BANNER}[/bold]")
    target.print(f"{result.spec.describe()}; {_COMPOSITE_GRID}; missing={result.spec.missing.value}", markup=False)
    table = Table(title="Composite index (derived)")
    for column in ["year", "composite_rank", "language", "score", "sources (k/m)", "label"]:
        table.add_column(column, overflow="fold")
    for point in result.points:
        table.add_row(
            str(point.year),
            str(point.composite_rank),
            point.display_name,
            f"{point.score:.4f}",
            f"{point.sources_present}/{point.sources_total}",
            Text(point.label),
        )
        if explain:
            for item in point.contributions:
                raw = item.raw_rank if result.spec.method_id == "rank_percentile" else item.raw_value
                table.add_row(
                    "",
                    "",
                    Text(f"  ↳ {item.rating_id}"),
                    f"{item.normalized_score:.4f}",
                    f"w={item.weight:g} ({item.effective_weight:.0%})",
                    Text(f"{item.metric_id} @ {item.source_period_label}, raw {raw}; {item.normalization_label}"),
                )
    target.print(table)
    for gap in result.gaps:
        target.print(
            f"gap: {gap.language_id} {gap.year}: missing {', '.join(gap.missing_ratings)} ({gap.reason})",
            markup=False,
        )
    if result.dropped_languages:
        target.print(f"dropped languages (drop-language): {', '.join(result.dropped_languages)}", markup=False)
    for warning in result.warnings:
        target.print(f"[yellow]warning: {escape(warning)}[/yellow]")


@app.command()
def composite(
    ctx: typer.Context,
    ratings: str = typer.Option(..., "--ratings", help="Comma-separated ratings to combine"),
    metric: str = typer.Option(..., "--metric", help="'rank' or rating=metric,... covering every rating"),
    normalize: str = typer.Option(..., "--normalize", help="Normalization method, e.g. rank-percentile"),
    weights: str = typer.Option(..., "--weights", help="One weight per rating, in --ratings order"),
    missing: str = typer.Option(..., "--missing", help="require-all | renormalize-weights | drop-language"),
    min_sources: Optional[int] = typer.Option(None, "--min-sources", help="Required with renormalize-weights"),
    languages: Optional[str] = typer.Option(None, "--languages"),
    top: Optional[int] = typer.Option(None, "--top", min=1, help="Top N by composite rank in the latest year"),
    since: Optional[str] = typer.Option(None, "--since"),
    until: Optional[str] = typer.Option(None, "--until"),
    years: Optional[int] = typer.Option(None, "--years"),
    rank_population: Optional[str] = typer.Option(None, "--rank-population", help="rating=N,..."),
    common_top: Optional[int] = typer.Option(None, "--common-top", min=1),
    explain: bool = typer.Option(False, "--explain", help="Show each score's contributions"),
    format_name: str = typer.Option("table", "--format", help="table, json or csv"),
    output: Optional[Path] = typer.Option(None, "--output"),
) -> None:
    """Combine ratings into an explicit, derived composite score (never a hidden average)."""
    state: AppState = ctx.obj
    try:
        spec = build_composite_spec(
            ratings=ratings,
            metric=metric,
            method=normalize,
            weights=weights,
            missing=missing,
            min_sources=min_sources,
        )
        options = NormalizationOptions(
            population_overrides=parse_int_map(rank_population, option_name="--rank-population"),
            common_top_n=common_top,
        )
    except AnalysisError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if format_name not in {"table", "json", "csv"}:
        raise typer.BadParameter("expected 'table', 'json' or 'csv'.", param_hint="--format")
    metadata = {rating_id: state.providers.get(rating_id).metadata() for rating_id in spec.rating_ids}
    request = CompositeRequest(
        spec=spec,
        language_ids=_language_ids(state, languages, None),
        top=top,
        since=_parse_date(since),
        until=_parse_date(until, is_end=True),
        years=years,
        options=options,
    )
    result = CompositeService(state.database, metadata).compute(request)
    if format_name == "table":
        if output is None:
            _print_composite_table(result, console, explain)
            return
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", encoding="utf-8") as handle:
            _print_composite_table(result, Console(file=handle, width=200), explain)
        err_console.print(f"Wrote {output}")
        return
    text = json.dumps(_composite_to_json(result), indent=2) if format_name == "json" else _composite_csv_text(result)
    if output is None:
        typer.echo(text, nl=not text.endswith("\n"))
        err_console.print(f"{_COMPOSITE_BANNER}: {result.spec.describe()}", markup=False)
        if format_name == "csv":
            for gap in result.gaps:
                err_console.print(
                    f"gap: {gap.language_id} {gap.year}: missing {', '.join(gap.missing_ratings)} ({gap.reason})",
                    markup=False,
                )
            if result.dropped_languages:
                err_console.print(
                    f"dropped languages (drop-language): {', '.join(result.dropped_languages)}", markup=False
                )
            for warning in result.warnings:
                err_console.print(f"warning: {warning}", markup=False)
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    versions = {
        rating_id: sorted(
            {
                item.parser_version
                for point in result.points
                for item in point.contributions
                if item.rating_id == rating_id
            }
        )
        for rating_id in result.spec.rating_ids
    }
    write_metadata_sidecar(
        output,
        {
            "label": DERIVED_COMPOSITE_LABEL,
            "spec": _composite_spec_dict(spec),
            "grid": _COMPOSITE_GRID,
            "gaps": [_composite_gap_dict(gap) for gap in result.gaps],
            "dropped_languages": result.dropped_languages,
            "warnings": result.warnings,
        },
        versions,
    )
    err_console.print(f"Wrote {output}")


@app.command()
def validate(ctx: typer.Context, rating: Optional[str] = typer.Option(None, "--rating"), strict: bool = False) -> None:
    state: AppState = ctx.obj
    report = ValidationService(state.database).validate()
    if rating is not None:
        report.issues = [
            issue
            for issue in report.issues
            if f"rating_id={rating}" in issue.message or "rating_id=" not in issue.message
        ]
    if not report.issues:
        console.print("Validation passed")
        return
    for issue in report.issues:
        console.print(f"[{issue.severity.value}] {issue.code}: {issue.message}")
    if strict:
        raise typer.Exit(code=1)


@app.command()
def coverage(ctx: typer.Context, language: Optional[str] = typer.Option(None, "--language")) -> None:
    state: AppState = ctx.obj
    language_id = state.database.alias_to_language(language) if language else None
    rows = state.database.coverage(language_id)
    table = Table(title="Coverage")
    table.add_column("Rating")
    table.add_column("Earliest")
    table.add_column("Latest")
    table.add_column("Points")
    table.add_column("Languages")
    for row in rows:
        table.add_row(
            row["rating_id"],
            row["earliest"] or "-",
            row["latest"] or "-",
            str(row["points"]),
            str(row["languages"]),
        )
    console.print(table)


@app.command()
def status(ctx: typer.Context) -> None:
    state: AppState = ctx.obj
    service = StatusService(state.database, state.providers)
    table = Table(title="Status")
    table.add_column("Provider")
    table.add_column("Latest local observation")
    table.add_column("Last fetch run")
    table.add_column("Last failed fetch")
    table.add_column("Records")
    table.add_column("Upstream latest")
    table.add_column("State")
    for item in service.statuses():
        table.add_row(
            item.provider_id,
            item.latest_local_observation or "-",
            item.last_fetch_status or "-",
            item.last_failed_fetch_at or "-",
            str(item.record_count),
            item.upstream_latest_period or "-",
            item.provider_state,
        )
    console.print(table)


def main() -> None:
    try:
        app()
    except LangRankError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
