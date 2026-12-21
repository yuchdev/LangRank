# Architecture

LangRank follows a provider-to-storage pipeline:

1. provider metadata and fetch request
2. raw artifact capture/cache
3. parser into source records
4. language normalization into canonical observations
5. validation
6. SQLite persistence
7. query/export/plot services
8. CLI presentation

The demo provider proves the architecture offline with deterministic synthetic data.

## Provider layer

All nine concrete providers inherit from `BaseRatingProvider` (`src/langrank/providers/base.py`),
the ABC that centralises shared lifecycle state (cache directory, language normalizer, acquisition
timestamp, unmapped-label accumulator) and boilerplate (request-window stashing and filtering,
unmapped-label recording, `upstream_latest_period()` without network). Concrete providers
implement only the five abstract pipeline methods.

`RatingProvider` is a separate `@runtime_checkable` `Protocol` — the type contract services and
the CLI program against. Because every `BaseRatingProvider` subclass carries all six protocol
methods it satisfies `RatingProvider` automatically.

For the full OOP design, helper catalogue, and step-by-step new-provider guide see
[/docs/providers.md#provider-contract](/docs/providers.md#provider-contract).

## Manual import path

`langrank import --rating <id> <file>` feeds a locally-supplied file into the pipeline,
bypassing the network fetch. The CLI checks whether the provider implements the optional
`SupportsRawImport` protocol (see [/docs/providers.md#optional-capability-supportsrawimport](/docs/providers.md#optional-capability-supportsrawimport)):

- **Provider implements `SupportsRawImport`:** `provider.import_path(path)` is called. The
  method streams the file under explicit byte and row caps and returns source records directly.
  The default `path.read_bytes()` path is not used.
- **Provider does not implement `SupportsRawImport`:** `path.read_bytes()` is called and the
  bytes are passed to `provider.parse()` (unchanged existing behaviour).

After records are returned, the pipeline continues from step 4 (normalize → validate →
persist) as normal.

## Cross-rating analysis layer

Cross-rating features read stored observations and never write to SQLite. Every value they
produce is derived and computed on read. They follow the same "pure core, thin orchestration"
split as providers:

- `src/langrank/analysis/` is **pure**: no DB and no I/O.
  - `metrics.py` resolves which metric is a rating's rank (or value) metric and parses the
    `rating=value` option maps.
  - `normalization.py` holds the `NormalizationMethod` protocol, `rank_percentile`, `minmax`,
    `zscore` and their registry.
  - `models.py` holds `NormalizedPoint`, `NormalizationResult` and `PopulationSource`.
- `Database.query_analysis_rows` (`db/repository.py`) returns provenance-complete `AnalysisRow`s
  for exactly one rating and one metric. `QueryRow`, which export serialises, is left unchanged.
- `src/langrank/services/comparison.py` (`ComparisonService`) resolves each rating's metric and
  window (via `QueryService`), normalizes the **full** per-period population, then keeps the
  requested languages. The CLI exposes it as `langrank plot compare`.
- `src/langrank/analysis/selection.py` + `services/snapshot.py` (`SnapshotService`) pick one
  reference period per rating, the latest in the target year or the latest overall, and copy
  stored ranks at exactly that period (`langrank snapshot`).
- `src/langrank/analysis/composite.py` + `services/composite.py` (`CompositeService`) validate an
  explicit `CompositeSpec`, normalize per rating on native periods, align to an annual grid
  (latest period in each year, no averaging) and combine (`langrank composite`).

See [/docs/cross-rating-analysis.md](/docs/cross-rating-analysis.md) for the user-facing rules.
