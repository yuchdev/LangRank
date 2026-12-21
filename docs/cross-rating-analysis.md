# Cross-Rating Analysis

LangRank stores each rating on its own terms: TIOBE measures search visibility, PYPL
tutorial-search interest, RedMonk GitHub + Stack Overflow activity, the Stack Overflow survey
self-reported usage (see the [README](/README.md#important-methodological-warning)). This page
documents the commands that look **across** ratings, and the rules that keep their output
honest:

- `langrank plot compare`: one language across several ratings, on a normalized axis.
- `langrank snapshot`: each rating's stored rank side by side at one point in time. Nothing is
  combined or normalized.
- `langrank composite`: an opt-in, fully explicit weighted combination, labelled
  `derived composite`.

Every value these commands produce from more than one rating is **derived**. It is computed when
you run the command and never written to SQLite, it carries `is_derived = true` and a
`derivation_method` label, and it is never presented as source data.

## Why raw values are never shared on one axis

A TIOBE rating of 8 % and a PYPL share of 8 % are not the same quantity, and rank 5 in a
top-20 list is not the same position as rank 5 in a top-50 list. Plotting raw values from
different ratings on one axis would suggest a comparability that does not exist (see
[ADR 0004](/docs/adr/0004-ratings-are-not-comparable-by-default.md)). LangRank therefore:

- refuses `plot compare --normalize none` (exit code 2);
- makes the legacy `langrank plot` refuse rows that span more than one rating, and point you
  to `plot compare`;
- converts every compared value to an explicitly derived score first.

## rank_percentile

The default and first normalization method. For a language at rank `r` among `n` ranked
languages in one rating and one period:

```
score = 1 - (r - 1) / max(n - 1, 1)
```

| r  | n  | score |
|----|----|-------|
| 1  | 20 | 1.0   |
| 20 | 20 | 0.0   |
| 3  | 5  | 0.5   |
| 1  | 1  | 1.0   |

- 1.0 is the best position in that rating's population and 0.0 the worst.
- **Ties** (common in RedMonk) get equal scores. There is no tie-breaking.
- **Absent languages** produce no point, which shows as a gap. They are never scored `0.0`.
- `n` is resolved once per `(rating, metric, period)`, from **every** stored row of that period,
  not only from the languages you asked about. Asking for one language or ten yields the same
  scores.

Each point's label records how it was computed, for example
`rank_percentile[n=20;n_source=list_size]`. If the source row was already derived by the
provider, its own derivation is chained on: `...<-<provider derivation>`.

### Value methods: minmax and zscore

For value metrics (shares, percentages) two further methods are available. They are additive
and do not replace `rank_percentile`.

- `minmax`: `(v - min) / (max - min)` per period. A period whose values are all equal is
  excluded (`zero range`) and is not scored 0.5.
- `zscore`: `(v - mean) / population stddev` per period. The score is unbounded, and a
  zero-variance period is excluded.

Both use only the **stored rows** of each period, which are the tracked subset and not the
source's full list. They say so in the label (`minmax[population=stored_rows;k=5]`) and in a
warning. Metrics declared `higher_is_better = false` are negated first
(`orientation=inverted` in the label). `--metric-map` chooses the value metric when a rating has
several. Otherwise the provider's default metric is used if it is not a rank.
`--rank-population` and `--common-top` apply only to rank normalization and are rejected for
value methods.

## How n is determined

`n` is the ranked population of a rating in one period. The first rule that applies wins, and
the rule used is recorded as `population_source` (`n_source` in labels):

| Precedence | `population_source` | Rule                                                                                                                      |
|------------|---------------------|---------------------------------------------------------------------------------------------------------------------------|
| 1          | `common_top_n`      | `--common-top N` was given: `n = N` for every rating. Rows ranked worse than `N` are excluded and reported, not scored 0. |
| 2          | `override`          | `--rank-population rating=N` was given for this rating.                                                                   |
| 3          | `list_size`         | Every stored row of the period carries the same integer `metadata_json["list_size"]`, the full published list length.    |
| 4          | `max_rank`          | Fallback: the largest stored rank of the period. This is a lower bound, and a warning is printed.                        |

`--common-top` and `--rank-population` are mutually exclusive, because the common top N would
override every per-rating population without telling you. An explicit `n` that is smaller than
a stored rank (rules 2 and 3) is an error. LangRank will
not quietly clip a rank to fit.

The `max_rank` fallback is a **lower bound**. If only the top few languages are stored, a
language at the bottom of the stored list scores 0.0 even though the real list continues below
it. The command warns once per rating:

```
warning: tiobe: n inferred from max stored rank (lower bound); scores for low-ranked
languages are pessimistic. Pass --rank-population or --common-top.
```

## Top-N sources and --common-top

Most sources publish a top-N list, so `rank_percentile` means "position within the published
list", not "position among all languages". Two lists of different lengths are not on equal
footing. Rank 10 in TIOBE's top 20 and rank 10 in PYPL's list of about 28 give:

| Rating | r  | n  | score                     |
|--------|----|----|---------------------------|
| TIOBE  | 10 | 20 | 1 - 9/19 = 0.526          |
| PYPL   | 10 | 28 | 1 - 9/27 = 0.667          |

The two positions are the same, but the scores differ only because the lists have different
lengths. `--common-top 20` sets `n = 20` for every rating, so both score 0.526. PYPL rows ranked
21 to 28 are then **excluded** and reported. They are not scored 0.

## plot compare

```bash
uv run langrank plot compare --language python --ratings tiobe,pypl,redmonk --years 10 \
    --output compare.png
```

| Option                        | Default           | Meaning                                                                    |
|-------------------------------|-------------------|----------------------------------------------------------------------------|
| `--language` (required)       | -                 | Exactly one language.                                                      |
| `--ratings` (required)        | -                 | Comma-separated ratings, at least two.                                     |
| `--normalize`                 | `rank-percentile` | `rank-percentile`, `minmax` or `zscore`. `none` is rejected.               |
| `--metric-map`                | -                 | `rating=metric,...` overrides of each rating's metric.                     |
| `--rank-population`           | -                 | `rating=N,...` ranked population sizes (rule 2 above).                     |
| `--common-top`                | -                 | Compare positions within a common top N (rule 1 above).                    |
| `--since` / `--until`         | -                 | Window bounds (`YYYY`, `YYYY-MM` or `YYYY-MM-DD`).                         |
| `--years`                     | -                 | Last N years, resolved **per rating** from that rating's latest data.      |
| `--output`                    | -                 | PNG path. Without it the plot opens in a window.                           |
| `--title`                     | derived title     | Plot title.                                                                |
| `--width` / `--height`        | `10.0` / `6.0`    | Figure size in inches.                                                     |
| `--dpi`                       | `100`             | Resolution.                                                                |
| `--markers` / `--no-markers`  | `--markers`       | Point markers (on by default because annual series are sparse).            |
| `--show-values`               | off               | Print the derived values.                                                  |
| `--format`                    | `table`           | `table` or `json`, for `--show-values`.                                    |

The rank metric of each rating is the one metric whose unit is `rank` (for example
`tiobe-rank`). Ratings with several rank metrics, such as `github`, need `--metric-map`.

**Rendering.** The y-axis reads `rank percentile (derived; 1.0 = best)` with limits
`[-0.02, 1.02]` and is not inverted. The title ends with `(derived: rank_percentile)`, and each
legend entry is `<rating> (<metric>)`. A line never bridges a gap longer than twice that series'
median period spacing. A footer lists the `n` rule and values used per rating, or `no data`.

**Output of `--show-values`.** The table has the columns `rating, metric, period, raw_rank,
raw_value, n, n_source, score, derivation_method`. `--format json` prints a JSON array to
stdout. Each item carries `is_derived: true`, `derivation_method`, `population`,
`population_source` and ISO dates. Warnings go to stderr, so the JSON stays parseable.

**Exit codes.**

| Code | When                                                                                           |
|------|------------------------------------------------------------------------------------------------|
| 0    | Plot written (or shown).                                                                       |
| 1    | Analysis error: unknown metric override, ambiguous rank metric, `--since` after `--until`, etc. |
| 2    | Usage error: missing `--language`/`--ratings`, fewer than two ratings, `--normalize none` or unknown, `--rank-population` with `--common-top`, bad `--format`. |

## Known caveats

- **PYPL `c-cpp`.** PYPL publishes C and C++ as one combined category, which LangRank stores
  as `c-cpp`. Comparing `c` or `c++` against `pypl` gives no PYPL line, plus a warning. The
  category is never split.
- **Stack Overflow survey rank is provider-computed.** `stackoverflow-survey-rank` is computed by
  the provider from `worked_with_percent` among the stored rows, but is currently stored with
  `is_derived = false` (a provenance follow-up outside this milestone). Normalized values copy
  the source row's own flag into `source_is_derived`.
- **Bundled CSVs are a subset.** The bundled provider data tracks about five languages per
  period, while the real published lists are longer. Without `--rank-population` or
  `--common-top`, `n` therefore falls back to `max_rank` (about 5), and the scores describe
  position among the *tracked* languages.

## Snapshots

```bash
uv run langrank snapshot 2020
uv run langrank snapshot latest --sort-by tiobe --format csv --output latest.csv
```

A snapshot has one row per language and one column per rating. Each cell is a **stored rank**,
copied verbatim, or is explicitly blank. Ranks sit side by side in a table and are never
combined, normalized, re-ranked or interpolated, so no derived value is involved.

| Option          | Default            | Meaning                                                                  |
|-----------------|--------------------|--------------------------------------------------------------------------|
| `WHEN` (arg)    | -                  | `YYYY` (1990 to 2100) or `latest`. Anything else exits 2.                |
| `--ratings`     | all with data      | Comma-separated ratings. Listed ratings always get a column, even blank. |
| `--metric-map`  | -                  | `rating=metric,...` overrides of each rating's rank metric.              |
| `--languages`   | -                  | Exactly these languages. Rows that are entirely blank are kept.          |
| `--top`         | -                  | Languages ranked `<= N` in **any** column. Cannot be used with `--languages`. |
| `--sort-by`     | display name       | Sort by this rating's rank, ascending, with blanks last.                 |
| `--format`      | `table`            | `table`, `json` or `csv`.                                                |
| `--output`      | stdout             | Write to a file. JSON/CSV also write a `.metadata.json` sidecar.         |

When `--ratings` is omitted, ratings with no stored observations or without a single rank
metric (for example `github`, which has two) are skipped, and the skip is listed in the notes.

### Selection rules

1. **One reference period per column.** For each rating, LangRank picks one stored period and
   reads every language's rank *at exactly that period*. A column is therefore always one
   publication.
2. **`YYYY`:** the reference period is the **latest** stored period within that calendar year.
   The same rule works for annual and monthly sources. Nothing is ever borrowed from the
   previous or next year. If a rating has nothing in that year, its column is blank and a note
   says `<rating>: no observation in <YYYY>`.
3. **`latest`:** the reference period is each rating's own latest period (latest-per-source),
   so columns can have different dates. The dates are always printed.
4. **Blanks are not filled.** A language absent at the reference period is blank, even if the
   rating listed it a month earlier.

**Worked example (semi-annual RedMonk).** RedMonk publishes about twice a year. LangRank stores
those rankings as `month` rows dated January and June. For `snapshot 2020` with the bundled
data, TIOBE and PYPL use `2020-12`, the Stack Overflow survey uses `2020`, and RedMonk uses its
last 2020 publication:

```
┃ language   ┃ pypl-rank 2020-12 ┃ redmonk-rank 2020-06 ┃ stackoverflow-survey-rank 2020 ┃ tiobe-rank 2020-12 ┃
│ C++        │                 — │                    4 │                              4 │                  4 │
│ C/C++      │                 3 │                    — │                              — │                  — │
│ Python     │                 1 │                    2 │                              2 │                  3 │
redmonk: latest redmonk observation in 2020 is 2020-06
pypl reports C and C++ as the combined category c-cpp
Cells are stored observations at each column's reference period; blanks are not filled.
```

### Reading dates and blanks

Each column header shows the rating, its metric and its reference period. A **date note**
appears below the table when the date could surprise a reader:

- `YYYY` target with a monthly source whose reference month is not December, for example
  `latest redmonk observation in 2020 is 2020-06`;
- `latest` target, always: `<rating>: as of <period>`, plus `dates differ between columns` when
  the columns' reference dates fall in different years.

| Format  | Blank cell                                     | Where the true date is                                              |
|---------|------------------------------------------------|---------------------------------------------------------------------|
| `table` | `—`                                            | Column header (reference period) and notes                          |
| `json`  | `null`                                         | `columns[].period_start` and every cell's `period_start`/`period_label` |
| `csv`   | `""` in `<rating>_rank` and `<rating>_period`. Never `0` | `<rating>_period` per cell. Notes go in the `.metadata.json` sidecar |

A rank marked `*` in the table comes from a stored row with `is_derived = true`, meaning the
provider computed it. A footnote names its `derivation_method`. Note that
`stackoverflow-survey-rank` is provider-computed but currently stored with
`is_derived = false` (see [Known caveats](#known-caveats)), so it shows no `*`.
CSV also includes `<rating>_is_derived` and `<rating>_derivation_method` for each cell.
The sidecar records the stored parser versions used by the selected cells, grouped by rating.

## Composite index

> **A composite is not a popularity score.** It is a derived number you built from your own
> choice of sources, weights, normalization and missing-data policy. Different choices give
> different rankings. Every output row carries the label `derived composite` and its full
> recipe. Do not present it as "the true popularity rating".

```bash
uv run langrank composite --ratings tiobe,pypl,redmonk,stackoverflow-survey --metric rank \
    --normalize rank-percentile --weights 1,1,1,2 --missing require-all --years 10 --explain
```

### Required ingredients

None of these five options has a default. Omitting any of them is a usage error (exit 2),
because a default would be a hidden choice about how popularity is measured:

| Option        | Values                                                     | Why it is required                                         |
|---------------|------------------------------------------------------------|------------------------------------------------------------|
| `--ratings`   | Two or more ratings, comma-separated                       | Which signals are combined                                 |
| `--metric`    | `rank`, or `rating=metric,...` covering exactly the ratings | Which series of each rating is used                        |
| `--normalize` | `rank-percentile`, `minmax`, `zscore` (`none` is rejected) | How incomparable scales become one scale                  |
| `--weights`   | One non-negative number per rating, in `--ratings` order   | How much each signal counts                                |
| `--missing`   | `require-all`, `renormalize-weights`, `drop-language`      | What happens when a rating has no value                    |

Related options are `--min-sources K` (required with, and only allowed with,
`renormalize-weights`), `--languages` or `--top N` (top N by composite rank in the latest
year), `--since`/`--until`/`--years`, `--rank-population`/`--common-top` (see
[How n is determined](#how-n-is-determined)), `--explain`, `--format table|json|csv` and
`--output`. Every weight must be finite and non-negative, and they must not all be zero. A
rating with weight 0 is kept, with a warning that it does not affect the score.
`--metric rank` requires a rank method (`rank-percentile`). Value methods need an explicit
map of value metrics.

### Formula

For one language and year, over the ratings used:

```
score = Σ wᵢ · sᵢ / Σ wᵢ          effective_weightᵢ = wᵢ / Σ wᵢ
```

`sᵢ` is the rating's normalized score. The **composite rank** per year uses competition
ranking (`1, 2, 2, 4`), so ties share a rank. The composite rank is itself derived and is
computed over every language with stored data, before `--languages` or `--top` filter the
output.

### Missing-data policies

None of the policies imputes a value. Worked example with illustrative normalized scores.
`tiobe` has weight 1 and `redmonk` has weight 3. Rust has no RedMonk point in this year:

| Language | tiobe `s` | redmonk `s` |
|----------|-----------|-------------|
| Python   | 1.0       | 0.5         |
| Rust     | 0.6       | (none)      |

| Policy                                   | Python (derived composite)               | Rust                                                                 |
|------------------------------------------|------------------------------------------|----------------------------------------------------------------------|
| `require-all`                            | (1·1.0 + 3·0.5) / 4 = **0.625**, 2/2     | gap: `missing redmonk (require-all)`                                 |
| `renormalize-weights --min-sources 1`    | **0.625**, 2/2                           | 1·0.6 / 1 = **0.6**, 1/2. tiobe's effective weight becomes 1.0       |
| `renormalize-weights --min-sources 2`    | **0.625**, 2/2                           | gap: `below min-sources`                                             |
| `drop-language`                          | **0.625**, 2/2                           | removed from every year and listed in `dropped_languages`            |

- `require-all` scores a cell only when every rating has a point.
- `renormalize-weights` uses the ratings that are present and rescales their weights to sum to
  1. Output shows `sources_present/sources_total`. A cell below `--min-sources`, or whose
  present ratings all have weight 0, is a gap.
- `drop-language` removes a language from the whole result if it is missing in any rating in
  any year of the grid.

### Year alignment

Ratings publish at different cadences: monthly (TIOBE, PYPL), semi-annual (RedMonk) and
annual (Stack Overflow survey). The composite uses an **annual grid**:

1. Each rating is normalized on its **native** periods, so `n` is that publication's
   population.
2. For each year, LangRank takes each rating's point from the **latest period in that year**.
   This is the same rule as [snapshots](#selection-rules). A language absent at that period has
   no point for that rating and year. Nothing is taken from an earlier month.
3. Monthly values are **never averaged** into a year, because averaging would be exactly the
   hidden aggregation this feature forbids.

The year grid is the union of the years in each rating's window, clipped to `--since`/`--until`.

### Reading the output

- **Table.** It starts with `DERIVED COMPOSITE - not a source rating`, followed by the recipe
  (`composite[method=rank_percentile;weights=tiobe:1,...;missing=require-all]`) and the grid
  rule. The columns are `year, composite_rank, language, score, sources (k/m), label`, and the
  label is `derived composite` on every row. `--explain` adds an indented row per contribution
  with the rating, normalized score, weight and effective weight, and the metric, source period,
  raw input and normalization label. Gaps, dropped languages and warnings follow the table.
- **JSON.** The top level has `label`, `spec`, `grid: "year"`, `points`, `gaps`,
  `dropped_languages` and `warnings`. Each point carries `label`, `is_derived`,
  `derivation_method` and its `contributions`. Each contribution includes `source_period_start`,
  `raw_rank`, `raw_value`, `normalized_score`, `normalization_label`, `weight`, `effective_weight`,
  `parser_version` and `source_document_id`.
- **CSV.** There is one row per point, with `label, year, composite_rank, language_id, score,
  sources_present, sources_total, derivation_method`. For each rating there are also
  `<rating>_metric_id`, `<rating>_normalization_label`, `<rating>_normalized`,
  `<rating>_source_period`, `<rating>_effective_weight`, `<rating>_parser_version` and
  `<rating>_source_document_id`, which are blank when the rating was not used. With `--output`,
  the `.metadata.json` sidecar records the full spec, gaps, dropped languages, warnings and stored
  parser versions. CSV on stdout reports gaps, dropped languages and warnings on stderr.
