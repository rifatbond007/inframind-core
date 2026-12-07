# Results section — claim-to-source mapping

Standard 12 §12.2 requires a mapping from every numeric claim in `results.tex` to
its source. Sources are the single scored pass in `evaluation/results/final/`:
`summary.json` (`.aggregates[]`, keyed by `scenario_set` + `method`),
`soak.json` (`.aggregate`, `.runs[0]`), and the four tables under `paper/tables/`
(which are themselves derived from those files, with footnotes from
`PROVENANCE.md`). Numbers are quoted at the same rounding the tables use; no new
statistic was computed here.

## §6-A Overall accuracy vs. baselines (test split)

| Claim in results.tex | Value | Source file | Field / location |
|---|---|---|---|
| InfraMind Top-1 (test) | 0.926 ± 0.091 | summary.json | `.aggregates[] {scenario_set=test, method=infra}` `top1`, `top1_std`; also `tables/main-results.tex` |
| InfraMind Top-3 (test) | 1.000 | summary.json | same row `top3`; `tables/main-results.tex` |
| InfraMind MRR (test) | 0.963 ± 0.046 | summary.json | same row `mrr`, `mrr_std`; `tables/main-results.tex` |
| InfraMind detected rate (test) | 1.000 | summary.json | same row `detected_rate`; `tables/main-results.tex` |
| InfraMind median detection latency (test) | 15.0 s | tables/main-results.tex | `Med. lat.` cell (summary.json `median_latency_s` = 14.993076) |
| Deepest-error span Top-1 (test) | 0.519 ± 0.179 | summary.json | `{test, deepest_error_span}` `top1`, `top1_std`; `tables/main-results.tex` |
| Deepest-error span detected rate (test) | 0.704 | summary.json | same row `detected_rate`; `tables/main-results.tex` |
| PageRank Top-1 (test) | 0.222 | summary.json | `{test, pagerank}` `top1`; `tables/main-results.tex` |
| PageRank MRR (test) | 0.531 | summary.json | same row `mrr`; `tables/main-results.tex` |
| Raw Alertmanager detected rate (test) | 0.000 | summary.json | `{test, raw_alertmanager}` `detected_rate`; `tables/main-results.tex` |
| n = 27 scored repeats; 3 excluded (test-03 r3, test-09 r2/r3) | 27 / 3 | summary.json | `{test, infra}` `count`=27; exclusions from `tables/*` + PROVENANCE.md |
| 6 test scenarios | 6 | summary.json | `.coverage.test.scenario_count` / `{test, infra}` `scenarios` |
| InfraMind Top-1 CI (test) | [0.74, 1.00] | summary.json | `{test, infra}` `top1_ci95`; `tables/main-results.tex` |
| Deepest-error span Top-1 CI (test) | [0.18, 0.88] | summary.json | `{test, deepest_error_span}` `top1_ci95`; `tables/main-results.tex` |
| llm_only baseline not run | (absent) | PROVENANCE.md | "llm_only not run" note; `tables/main-results.tex` footnote |

## §6-B Ablations (test split)

| Claim | Value | Source file | Field / location |
|---|---|---|---|
| No RCA graph Top-1 (test) | 0.741 ± 0.146 | summary.json | `{test, no-rca}` `top1`, `top1_std`; `tables/ablations.tex` |
| No RCA graph MRR (test) | 0.833 | summary.json | `{test, no-rca}` `mrr`; `tables/ablations.tex` |
| No LLM Top-1 / MRR (test) | 0.926 / 0.963 | summary.json | `{test, no-llm}` `top1`, `mrr`; `tables/ablations.tex` |
| No correlation Top-1 (test) | 0.926 | summary.json | `{test, no-correlation}` `top1`; `tables/ablations.tex` |
| No change correlation Top-1 / MRR (test) | 1.000 / 1.000 | summary.json | `{test, no-change-correlation}` `top1`, `mrr`; `tables/ablations.tex` |
| test-09 change-window carryover (r0=4, r1=2, r4=0 changes) | 4 / 2 / 0 | PROVENANCE.md | test-09 carryover note; `tables/ablations.tex` footnote c |

## §6-C Per-scenario (test split)

| Claim | Value | Source file | Field / location |
|---|---|---|---|
| InfraMind Top-1 correct repeats | 25 / 27 | tables/per-scenario.tex | Total row (derived from `test_infra.csv` `top1_correct`) |
| test-09 (productcatalogservice) | 1/3 | tables/per-scenario.tex | per-scenario row (test_infra.csv) |
| Other five scenarios | 5/5 or 4/4 | tables/per-scenario.tex | per-scenario rows (test_infra.csv) |
| Missed repeats ranked recommendationservice | (service) | tables/per-scenario.tex | "Predicted when wrong" column |
| Top-3 = 1.000 across split | 1.000 | summary.json | `{test, infra}` `top3`; `tables/main-results.tex` |

## §6-D Development split and soak

| Claim | Value | Source file | Field / location |
|---|---|---|---|
| InfraMind Top-1 (dev) | 0.714 ± 0.099 | summary.json | `{dev, infra}` `top1`, `top1_std`; `tables/dev-and-soak.tex` |
| InfraMind MRR (dev) | 0.857 ± 0.049 | summary.json | `{dev, infra}` `mrr`, `mrr_std`; `tables/dev-and-soak.tex` |
| Deepest-error span Top-1 (dev) | 0.643 ± 0.213 | summary.json | `{dev, deepest_error_span}` `top1`, `top1_std`; `tables/dev-and-soak.tex` |
| Deepest-error span detected rate (dev) | 0.893 | summary.json | `{dev, deepest_error_span}` `detected_rate`; `tables/dev-and-soak.tex` |
| No RCA graph Top-1 (dev) | 0.393 | summary.json | `{dev, no-rca}` `top1`; `tables/dev-and-soak.tex` |
| n = 28 scored repeats (dev-09 = 2 clean) | 28 / 2 | summary.json | `{dev, infra}` `count`=28; `tables/dev-and-soak.tex` + PROVENANCE.md |
| 7 dev scenarios | 7 | summary.json | `.coverage.dev.scenario_count` |
| Soak window | 0.75 h (45 min) | soak.json | `.aggregate.hours`; `tables/dev-and-soak.tex` |
| Soak false alarms | 1 (on frontend) | soak.json | `.aggregate.false_alarms`; `.runs[0].false_alarms_by_service.frontend`=1 |
| Soak false alarms/h | 1.333 | soak.json | `.aggregate.false_alarms_per_hour`; `tables/dev-and-soak.tex` |
| Soak Alertmanager alerts/h | 0.000 | soak.json | `.aggregate.alertmanager_alerts_per_hour`; `tables/dev-and-soak.tex` |

## §6 narrative facts (non-numeric provenance)

| Claim | Source |
|---|---|
| Raw Alertmanager = standard kube-prometheus-stack rules (not strawman) | D7 (CLAUDE.md); `tables/main-results.tex` footnote a |
| LLM only summarises, never ranks (No LLM identical) | D1; `tables/ablations.tex` footnote b |
| No-correlation cannot show alert reduction in replay | PROVENANCE.md; `tables/ablations.tex` footnote a |
| test-09 recorded after test-08; stale change window | PROVENANCE.md |
| test-01/03/06/07 on laptop, test-08/09 in codespace | PROVENANCE.md |
| dev-09/10/11 recorded before change watcher (no changes.json) | PROVENANCE.md |
| Figure grafana-incidents-demo.png is a demo fault, not scored | paper/figures/README.md |

## TODOs left in results.tex

- `\ref{sec:discussion}` references the Discussion/Threats section, written
  elsewhere; resolve the label when that section is added.
- Section cross-references (`\ref{sec:results-*}`) assume `\section`/`\subsection`
  labels defined in this file; they resolve once the paper is assembled.
- No `% TODO(number)` comments were needed: every numeric claim had a source.
