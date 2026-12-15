# test-09 (first attempt, r0 only): recorded WITHOUT traffic

This repeat (r0) was recorded on 2026-11-26 for
`test-podchaos-09-productcatalogservice-pod-failure` with Boutique's load generator at 0
replicas (its slim-profile default; earlier recordings ran with it scaled to 1 by hand). The
fault was injected and confirmed, but the testbed saw almost no traffic: its `graph.json`
holds 1 edge (`frontend -> productcatalogservice`) where traffic-backed fixtures hold 5.

- Not comparable with the other fixtures, so not scored. This folder name is not a scenario
  id, so the runner never looks here.
- test-09 is re-recorded under its own id with the load generator on. The recorder now
  refuses to inject without traffic (`min_baseline_graph_updates`, `make loadgen-on`).
- Kept as evidence of the traffic problem (threats to validity).
