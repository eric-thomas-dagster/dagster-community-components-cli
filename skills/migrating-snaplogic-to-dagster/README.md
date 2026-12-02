# snaplogic-to-dagster

Foundation for migrating SnapLogic pipelines to Dagster. **Status: foundation only. There is no converter yet.** What exists:

- `loader`: parses a `.slp` export (JSON) into a small typed model (pipeline, snaps with `class_id` and settings, links, parameters). Written against real exports; see `docs/DESIGN.md` for the observed file shape.
- `inventory`: counts snap classes across a directory of `.slp` files and writes `reference/snap-frequency.md`.
- `reference/mapping.md`: for the most frequent snap classes, the Dagster target, tier and verdict, with what was run against the installed registry versus only read.
- `SKILL.md`: how to use all of this (tiers, phases, hard rules).

```bash
uv run --extra dev pytest -q                                    # tests (two real Apache-2.0 samples are committed; the rest of the corpus is optional)
uv run snaplogic-to-dagster show path/to/pipeline.slp
uv run snaplogic-to-dagster inventory ~/snaplogic-corpus/files --out reference/snap-frequency.md
```

The corpus is NOT in this directory (most sources declare no license); `docs/corpus.md` says how it was gathered and how to rebuild it. Set `SNAPLOGIC_CORPUS` to point the corpus test at another directory.

## Layout

| Path | What |
|---|---|
| `SKILL.md` | the skill |
| `src/snaplogic_to_dagster/` | `model.py`, `loader.py`, `inventory.py`, `cli.py` |
| `tests/` | loader and inventory tests; `fixtures/` (see `fixtures/NOTICE.md` for provenance) |
| `docs/DESIGN.md` | observed `.slp` shape, design decisions, what is not modelled |
| `docs/corpus.md` | how the corpus was gathered, caps, licensing, held-out plan |
| `docs/migration-intake.md` | what to ask a customer for |
| `reference/mapping.md` | snap class to Dagster target, tier, verdict |
| `reference/snap-frequency.md` | generated frequency table |
| `reference/component-wishlist-open.md` | open asks for the components registry (gaps only) |
