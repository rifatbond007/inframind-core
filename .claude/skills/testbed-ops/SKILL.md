---
name: testbed-ops
description: Operational runbook for the InfraMind testbed — kind cluster, observability stack, Chaos Mesh, smoke checks.
---

# Testbed ops (skill entrypoint)

**Canonical procedure:** [`docs/standards/09-testbed-ops.md`](../../../docs/standards/09-testbed-ops.md)

Before touching `testbed/` or cluster commands:

1. Read [`docs/PROGRESS.md`](../../../docs/PROGRESS.md) — testbed is Phase P1.
2. Use `kubectl` / `helm` only against `kind-*` contexts (hard rule in `CLAUDE.md`).
3. Run the smoke checklist in the standards file after changes.
4. Chaos Mesh runs with the containerd runtime (D2-Chaos-runtime). Change its chart with `helm upgrade` alone; `make chaos` also re-applies five demo CRs that inject faults. Turn on traffic (`kubectl scale deploy/loadgenerator --replicas=1`) before any recording.
5. Passwords and logins are generated into `.env` by `make credentials`; ports bind to loopback. After a port change run `make kind-delete && make up` (`make down` also deletes the stored incidents).
6. Run `make smoke-ingestion` and `make smoke-detection` (about 8 minutes) one at a time.

Owner: testbed-engineer agent (`Rifat`).
