# Milestone 0002 - Cross-Rating Analysis - Status

Tracks progress against [plan.md](/docs/roadmap/0002-cross-rating-analysis/plan.md).
Updated as each task lands.

## Current status

| Task | Name                                    | Status         | Tests |
|------|-----------------------------------------|----------------|-------|
| 01.0 | Cross-Rating Normalization & Comparison | ✅ Complete (6/6, 05 not deferred) | `test_analysis_metrics`, `test_analysis_rows`, `test_analysis_rank_percentile`, `test_analysis_value_methods`, `test_comparison_service`, `test_plot_compare_rendering`, `test_cli_plot_compare` |
| 02.0 | Composite Index                         | ✅ Complete (5/5) | `test_composite_spec`, `test_composite_math`, `test_composite_service`, `test_cli_composite` |
| 03.0 | Snapshot Comparison                     | ✅ Complete (4/4) | `test_analysis_selection`, `test_snapshot_service`, `test_cli_snapshot` |

**Legend:** ✅ Complete · 🔶 In progress / partial · ⬜ Not started

**Current gate status (2026-12-21):** ✅ Milestone complete. `uv run ruff check .`, `uv run ruff format --check .` and `uv run pytest` are green on Python 3.12 and 3.13 (600+ passed, 2 live tests skipped; total coverage 90.5 %, informational). `/verify-subtask` PASS for all 15 subtasks; feature review returned REQUEST_CHANGES with no blockers, and every finding was fixed in `4da83be`. `/link-check`: 0 problems. Not applicable: e2e provider acceptance run and migration replay (no provider, alias or schema change), and the security-auditor gate (no fetch-path, caching or new-source change). The equivalent CLI e2e (`fetch` → `plot compare` / `snapshot` / `composite`) was run on a throwaway DB.

## Notes & decisions

- **This milestone was split out of the original `0001-generic-implementation`
  umbrella document** (see [docs/roadmap/README.md](/docs/roadmap/README.md)
  for the full set of sibling milestones).
- **Soft dependency, not a hard gate:** this milestone does not strictly
  require [Milestone 0001](/docs/roadmap/0001-new-rating-providers/plan.md)
  to finish first — the existing `tiobe`/`pypl`/`redmonk`/
  `stackoverflow-survey` histories already qualify as "more than one reliable
  provider history." It does benefit from 0001's additional providers once
  they land.
- **Task 02.0 (Composite Index) depends on Task 01.0** within this milestone
  (shares the same normalization methods).
- **2026-12-21 - run decisions (implement-milestone).**
  - Phase R found no as-built divergence and no decomposition gaps.
  - The deferrable subtask 01.0/05 (`minmax`/`zscore`) was implemented rather than deferred.
  - Execution order followed the recommended order (01.0/01-05 → 03.0/01-03 → 02.0/01-04 → docs).
- **Rulings taken during implementation** (recommended defaults, no user fork needed):
  - `NormalizationOptions.inverted_metrics` carries lower-is-better orientation to the value
    methods.
  - `--common-top` and `--rank-population` are mutually exclusive, so one never silently
    overrides the other.
  - Composite ranks are computed over every language with data and then filtered by
    `--languages`/`--top`, with no re-ranking within a subset.
  - `--metric rank` with a value method is rejected.
  - Warnings and notes go to stderr, so JSON/CSV on stdout stays machine-readable.
  - Provenance strings are rendered as literal Rich `Text`, because bracketed labels such as
    `rank_percentile[n=..]` were otherwise swallowed as markup.
- **Open follow-ups (outside this milestone):**
  - `stackoverflow-survey-rank` is still stored with `is_derived=false` (0001/0003 provenance).
  - No provider populates `metadata_json["list_size"]` yet, so with bundled data `n` falls
    back to `max_rank`.
  - The legacy `plot --invert-rank` check only matches bare `rank` (0005 Task 02.0).
  - `github` needs `--metric-map` because it has two rank metrics (0006 Task 01.0 metric roles).

## Decomposition tree

Each task is decomposed into a task folder with a `README.md` (`## Subtasks` table) and one spec
per subtask, per [docs/roadmap/README.md](/docs/roadmap/README.md). All subtasks are ✅ Complete.

```
docs/roadmap/0002-cross-rating-analysis/
├── plan.md
├── status.md
├── 01.0-cross-rating-normalization/      (6 subtasks; 05 deferrable)
│   ├── README.md
│   ├── 01-analysis-data-access.md
│   ├── 02-rank-percentile.md
│   ├── 03-comparison-service.md
│   ├── 04-plot-compare-cli.md
│   ├── 05-minmax-zscore.md
│   └── 06-docs.md
├── 02.0-composite-index/                 (5 subtasks)
│   ├── README.md
│   ├── 01-composite-spec.md
│   ├── 02-composite-math.md
│   ├── 03-composite-service.md
│   ├── 04-composite-cli.md
│   └── 05-docs.md
└── 03.0-snapshot-comparison/             (4 subtasks)
    ├── README.md
    ├── 01-selection-rules.md
    ├── 02-snapshot-service.md
    ├── 03-snapshot-cli.md
    └── 04-docs.md
```

Cross-task subtask dependencies: `03.0/01 → 01.0/01`; `02.0/01 → 01.0/02`;
`02.0/03 → 01.0/03, 03.0/01`. Recommended order: 01.0/01-04 → 03.0/01-03 → 02.0/01-04 →
docs subtasks (01.0/06, 03.0/04, 02.0/05) → 01.0/05 (deferrable).

## Per-task detail

### Task 01.0 - Cross-Rating Normalization & Comparison (✅ 2026-12-21)

**Delivered:**
- `AnalysisRow` and `Database.query_analysis_rows`, a provenance-complete read path. `QueryRow`
  is unchanged.
- `AnalysisError`.
- The pure `analysis/` package:
  - `resolve_rank_metric`/`resolve_value_metric` (interim rule until 0006/01.0);
  - `parse_metric_map`/`parse_int_map`;
  - the `NormalizationMethod` protocol with `RankPercentile` (n rules
    `common_top_n` > `override` > `list_size` > `max_rank` with a warning), `MinMax` and
    `ZScore`.
- `ComparisonService`, plus the shared helpers `normalize_rating`, `resolve_rating_window` and
  `with_orientation`.
- `plot` turned into a Typer group: the legacy callback is unchanged but now refuses raw rows
  that span several ratings, and `plot compare` renders a derived axis with a gap-splitting,
  `n` footer.
- `docs/cross-rating-analysis.md`.

**Tests / gate:** unit tests for the math, n rules, ties, exclusions and value methods, plus
service and CLI acceptance tests. `/verify-subtask` PASS on 6/6.

### Task 03.0 - Snapshot Comparison (✅ 2026-12-21)

**Delivered:**
- `analysis/selection.py`: one reference period per column (latest in year, or latest
  overall), no borrowing, and date notes.
- `SnapshotService`: blank cells are `None`; `--top` takes any column; sort puts blanks last;
  notes cover PYPL `c-cpp`.
- `langrank snapshot {YYYY|latest}` in table (`—`), JSON (`null`) and CSV (`""` plus a
  metadata sidecar).
- Docs section.

**Tests / gate:** selection unit tests, service integration tests and CLI acceptance tests.
`/verify-subtask` PASS on 4/4.

### Task 02.0 - Composite Index (✅ 2026-12-21)

**Delivered:**
- `CompositeSpec`/`build_composite_spec`: all five ingredients required, distinct errors, and a
  zero-weight warning.
- `compute_composite`: `require-all` / `renormalize-weights` (with `--min-sources`) /
  `drop-language`, competition ranking, and `derived composite` labels with per-rating
  contributions.
- `CompositeService`: normalizes on native periods, then aligns to an annual grid using the
  latest period in each year (no averaging).
- `langrank composite`: table with banner and `--explain`, JSON, and CSV with a sidecar.
- Docs section with a worked policy table.

**Tests / gate:** spec, math, service and CLI acceptance tests. Each of the five required
options exits 2 when omitted. `/verify-subtask` PASS on 5/5.

**Reconciliation note:** all 15 subtask specs are *consumed* and still describe the code. Minor
supersets: `Contribution.raw_value`, `CompositeSpec.warnings`/`method_id`,
`NormalizationOptions.inverted_metrics`, and the `option_name` kwarg on `parse_metric_map`.
`ComparisonService` internals were moved to module-level helpers in 02.0/03, as that spec
prescribes.
