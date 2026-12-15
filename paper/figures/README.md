# Figures

| File | What it shows |
|---|---|
| `grafana-signals-demo.png` | InfraMind / Signals dashboard, 2026-12-07 14:15-14:37 BST (UTC+6), codespace testbed, load generator on. |
| `grafana-incidents-demo.png` | InfraMind / Incidents dashboard, same window, with the demo incident selected. |

Both capture a **demonstration** fault, not a scored run: a 180 s PodChaos `pod-failure` on
productcatalogservice injected at 14:27:09 BST only to make these figures. InfraMind opened
the incident at 14:27:10 and ranked productcatalogservice first. The red/green dashed
markers are Chaos Mesh "applied"/"recovered" events; an earlier `make up` demo chaos run is
visible at the left. No number in the paper's results comes from these images; results come
only from `evaluation/results/final/`.
