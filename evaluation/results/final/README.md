# Phase 7 results

These numbers were produced by `make eval`. No number in this directory was written by hand.

Every row carries a `run_id` of the form `<scenario_id>@<seed>r<repeat>:<method>`, which ties
it back to the fixture it came from. A row without one is rejected by `report.py` before it
reaches this directory.

Aggregate accuracy lives in `summary.json` under `.aggregates`. P9's `results-to-latex`
reads these fields verbatim — do not rename them here without changing the paper writer.

This directory starts empty on purpose (D6, PUKU.md: never invent a number). The first real
run populates it.
