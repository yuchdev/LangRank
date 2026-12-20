# Documentation Registry

## Architecture and design

- [architecture.md](/docs/architecture.md) - System architecture overview.
- [data-model.md](/docs/data-model.md) - Observation model, derived fields, provenance chain.
- [providers.md](/docs/providers.md) - Provider reference: demo, stackoverflow-tags, github, ieee-spectrum, jetbrains, and others.
- [cross-rating-analysis.md](/docs/cross-rating-analysis.md) - `plot compare`, `snapshot`, `composite`: normalization, `n` resolution, derived labelling.

## Source notes

Per-provider acquisition policy, quota limits, terms, and methodology gate verdicts.

- [source-notes/stackoverflow-tags.md](/docs/source-notes/stackoverflow-tags.md)
- [source-notes/tiobe.md](/docs/source-notes/tiobe.md)
- [source-notes/pypl.md](/docs/source-notes/pypl.md)
- [source-notes/redmonk.md](/docs/source-notes/redmonk.md)
- [source-notes/stackoverflow-survey.md](/docs/source-notes/stackoverflow-survey.md)
- [source-notes/github.md](/docs/source-notes/github.md)
- [source-notes/ieee-spectrum.md](/docs/source-notes/ieee-spectrum.md)
- [source-notes/jetbrains.md](/docs/source-notes/jetbrains.md)

## Security

- [security/2026-09-25-stackoverflow-tags-fetch.md](/docs/security/2026-09-25-stackoverflow-tags-fetch.md) - Threat model and re-audit for stackoverflow-tags fetch.
- [security/2026-09-25-github-fetch.md](/docs/security/2026-09-25-github-fetch.md) - Threat model and re-audit for github fetch (Innovation Graph and Octoverse).
- [security/2026-09-26-jetbrains-import.md](/docs/security/2026-09-26-jetbrains-import.md) - Threat model and re-audit for jetbrains raw-data import (JB-SEC-1..9).

## Testing

- [test/conventions.md](/docs/test/conventions.md) - Test markers (`integration`, `live`), golden-file workflow, and `LANGRANK_LIVE_TESTS` / `LANGRANK_UPDATE_GOLDEN` env vars.
- [test/code_test_coverage.md](/docs/test/code_test_coverage.md) - Coverage requirements and checklist.

## ADRs

- [adr/README.md](/docs/adr/README.md) - ADR index and conventions.
- [adr/0001-linear-provider-pipeline.md](/docs/adr/0001-linear-provider-pipeline.md) - Provider pipeline; providers never persist.
- [adr/0002-provenance-carrying-observations.md](/docs/adr/0002-provenance-carrying-observations.md) - Provenance fields, derived-value flags, no fabrication.
- [adr/0003-sqlite-storage-and-natural-key-upsert.md](/docs/adr/0003-sqlite-storage-and-natural-key-upsert.md) - SQLite, append-only migrations, natural-key upsert.
- [adr/0004-ratings-are-not-comparable-by-default.md](/docs/adr/0004-ratings-are-not-comparable-by-default.md) - No shared raw axis across ratings.
- [adr/0005-canonical-language-catalog-and-scoped-aliases.md](/docs/adr/0005-canonical-language-catalog-and-scoped-aliases.md) - Language catalog, scoped aliases, catalog principle.
- [adr/0006-source-acquisition-policy.md](/docs/adr/0006-source-acquisition-policy.md) - Policy gate, acquisition modes, offline tests.
- [adr/0007-config-resolution-precedence.md](/docs/adr/0007-config-resolution-precedence.md) - Config precedence and XDG defaults.

## Roadmap

- [roadmap/README.md](/docs/roadmap/README.md) - Milestone hierarchy and status.
