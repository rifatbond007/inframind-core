# Provenance of the final results

This directory is the **single scored run** of the evaluation (D6). Every number in the
paper comes from here. Do not regenerate it, tune against it, or edit it by hand.

- Date: 2026-12-07
- Code: commit `e3c7f48` on `dev-rifat` (clean working tree)
- Commands, both run once from the repository root:

  ```
  INFRAMIND_EVAL_RESULTS_DIR=evaluation/results/final INFRAMIND_EVAL_ALLOW_BLOCKED=1 make eval-all
  INFRAMIND_EVAL_RESULTS_DIR=evaluation/results/final make eval-soak
  ```

- `eval-all` = dev + test, InfraMind, the D7 baselines (`llm_only` not run: no LLM answers
  were recorded) and the four ablations. 550 rows. Blocked scenarios (Stress/NetworkChaos,
  test-02) have no fixtures and produce no rows.
- `soak.json` = the 45-minute fault-free window `soak-01-fault-free` r0.
- Aggregates: mean, sample std over runs, 95% cluster-bootstrap CI over scenarios
  (10,000 resamples, seed 20261207), `summary.json` `.aggregates`.

Known limits to report with these numbers (see `docs/PROGRESS.md`, 2026-12-07):

- Dev-only: dev-09/10/11 have no `changes.json` (recorded before D22); dev-09 has 2 clean
  repeats.
- Test: test-01/03/06/07 were recorded on the laptop, test-08/09 in the codespace (D31).
- test-09 was recorded right after test-08, and its 30-min change window carried over
  test-08's recommendationservice rollouts: r0 holds 4, r1 holds 2, r4 none. InfraMind
  ranked recommendationservice first in exactly r0 and r1 and was correct in r4; without
  change correlation all three are correct (r2/r3 are excluded: dirty baselines). So
  `no-change-correlation` scores 1.000 top-1 on test against 0.926. Not tuned (D6).
- `no-correlation` does not measure alert reduction (replay ranks all incidents together).
