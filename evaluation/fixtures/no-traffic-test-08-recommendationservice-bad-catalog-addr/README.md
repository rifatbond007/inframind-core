# test-08 (first attempt): recorded WITHOUT traffic

These five repeats were recorded on 2026-11-26/27 for
`test-config-08-recommendationservice-bad-catalog-addr` with Boutique's load generator at 0
replicas (its slim-profile default; earlier recordings ran with it scaled to 1 by hand). Every
fault was injected and confirmed, but the testbed saw almost no traffic: each `graph.json`
holds 1 edge (`frontend -> productcatalogservice`) where traffic-backed fixtures hold 5.

- Not comparable with the other fixtures, so not scored. This folder name is not a scenario
  id, so the runner never looks here.
- test-08 is re-recorded under its own id with the load generator on. The recorder now
  refuses to inject without traffic (`min_baseline_graph_updates`, `make loadgen-on`).
- Kept as evidence of the traffic problem (threats to validity).
