# Skills-driven refactor — Plan

Spec: [`../specs/2026-12-16-skills-refactor-design.md`](../specs/2026-12-16-skills-refactor-design.md).
Findings come from six read-only audits (security, performance, API + deprecation,
simplification, tests + CI, docs), each re-checked before acting. Ids below (F*, P*, A*, B*, S*,
C*, T*, D*) are the audit ids.

Gate after **every** task: ruff check, ruff format --check, mypy, unit pytest. Tasks marked
**[replay]** also need the replay diff (`--set all` and `--set all --ablation` against the
pre-refactor run) to be identical except `generated_at`.

## Skill -> outcome

| # | Skill | Outcome |
|---|---|---|
| 1 | using-agent-skills | Lifecycle order and assumptions fixed (spec "Objective") |
| 2 | context-engineering | PROGRESS, decision tree, standards 01/02/05/06 loaded before edits |
| 3 | spec-driven-development | The spec |
| 4 | planning-and-task-breakdown | This plan |
| 5 | optimize_codebase | Weigh-in: no file > 2k lines; complexity hot spots split (earlier slice) |
| 6 | code-simplification | Tasks 5-7 |
| 7 | api-and-interface-design | Task 8 |
| 8 | deprecation-and-migration | Task 4 |
| 9 | performance-optimization | Tasks 2-3 (measured) |
| 10 | security-and-hardening | Task 1 (B1 is a config defect); F1-F7 to the owner |
| 11 | test-driven-development | Task 1 red-first; task 9 gap tests |
| 12 | debugging-and-error-recovery | Applied to any red gate during tasks; root cause recorded |
| 13 | incremental-implementation | One task = one slice, gates green between slices |
| 14 | documentation-and-adrs | Task 10; locked-decision wording to the owner |
| 15 | ci-cd-and-automation | Audit only: all CI changes are "ask first" (owner list) |
| 16 | code-review-and-quality | Task 11: five-axis review of the whole diff |

## Tasks

1. **Defects, red test first.**
   - B1: `RCAParams.change_correlation_pre_window_s` is never passed to `change_correlation`. The
     documented `INFRAMIND_RCA_CHANGE_CORRELATION_PRE_WINDOW_S` (D22, standard 14) has no effect.
     Wire it into both rankers; the default 1800 s keeps results identical. **[replay]**
   - A1/F5: `GET /incidents?since=` passes a string to a TIMESTAMPTZ parameter. Verify against
     Postgres, then type it `datetime` (tz-aware, 422 otherwise, as `/change-events` does).
   - S10: `load_eval_params({})` reads `INFRAMIND_EVAL_SEED` from the real environment.
2. **P1 + P2 performance** (eval harness and signal parsing). Memoise `replay_trace` per
   `(fixture, detect_window_s, correlation params)` inside one run; fast path in
   `json_safe_attrs` for exact str/int/bool/None/finite float. **[replay]**
3. **P3** de-duplicate freeze renewals per `tracker.tick`. Read the freeze lease semantics first
   (D4); only if the equivalence holds. **[replay]**
4. **Dead code with zero callers** (deprecation skill): B2 `baselines.pagerank.rank`, B5
   `_LLM_ERRORS`, B6 `_debug_dump`, B7 `ResultRow.from_dict`, B8 `ReplayResult.as_tuple`, B9
   `Handler`. Anything with a caller, even test-only, goes to the owner list.
5. **Worker plumbing** (S2/S3): `common/lifecycle.py` with `stop_on_signals`, `wait_or_stop`,
   `redis_url`; `ingestion.runner.poll_until_stopped` behind the three collector `run()`s.
6. **Small duplicates** S4 (sink type aliases), S6 (live.py entry ids), S7 (fixture file
   constants + `_raw_meta`), C2/C4 (import `load_prefixed` / `_seconds` from `common.config`),
   S11 (unused `anomalies` column in `get_incident`), S5 (hoisted imports, docstrings that name
   `OPENAI_API_KEY` only).
7. **S8** split `ingestion.jaeger.trace_to_outputs` into span index / edge / error-signal helpers.
8. **Interfaces with no behaviour change**: A2 `PoolDep` typed `asyncpg.Pool`, A3
   `_incident_response(detail: IncidentDetail)`, A6 public `Any` -> real types, A7
   `metrics.__all__`, A11 stale package docstrings, DS1-DS4 missing docstrings.
9. **Tests** (TDD skill): direct tests for `common/validation`, `FreezeMixin`, `metric_sample`,
   `scored_candidate`; Loki / Prometheus publish-failure and Jaeger seen-set outage; redelivered
   `GraphUpdate` handled once; change event -> change evidence; `record_change_event` error
   wrap; `_seeded_change_log` survives a storage error. P4: the 4 s bus test uses a client
   without retry backoff.
10. **Docs drift** outside locked decisions: package READMEs, `docs/REPO_LAYOUT.md`,
    `docs/ARCHITECTURE.md`, `docs/surface-map.md`, standards text, `README.md`, broken links in
    `testbed/README.md`, `CLAUDE.md` facts (D31, CI jobs, layout, common modules).
11. **Review**: five-axis review of the full diff, final gates, integration suite with Redis +
    Postgres, final replay diff, `docs/PROGRESS.md` row.

## Owner decisions (not applied)

Security (behaviour or deployment changes):
- F1 redactor misses JSON-quoted keys (`"password": "x"`), `client_secret=`, `access_token=`,
  `AWS_SECRET_ACCESS_KEY=`, URL credentials and `Basic` auth; no LLM path carries log text today,
  so D9 holds, but stored signals keep the secret.
- F2 incident ack/resolve and reads have no authentication; `X-Actor` is self-asserted.
- F3 compose publishes Redis (no auth) and Postgres on 0.0.0.0; bind to 127.0.0.1.
- F4 RBAC grants `get/list/watch` on Secrets and unused resources to one SA mounted in all four
  Deployments; mount the token only in `rca`.
- F6 stored `summary_text` is not re-redacted (alerts are). F7 Postgres DSN sits in a ConfigMap.

Interfaces and dead code:
- A1 `?state=` accepts any string (empty list); A4 503 bodies echo raw asyncpg errors; A5
  `rank_with_ablation(rca=...)` naming; A8 `__all__` policy; A9 error base classes
  (`LLMError`, `LiveRunnerError`, `D1InvariantError` extend `RuntimeError`); A10
  `Incident.services` drops `unknown` where every other model rejects it.
- B3 unused `get_router` / `alerting_router` hook; B4 `detection.config.cooldown_s` (test-only);
  B10 unused `IngestionError` / `DetectionError` / `RcaError`; B11 test-only methods; C1
  `detection/anomaly.py` shim (named by standard 05).
- S1 `replay_run(on_llm_summary=...)` is never passed a value and its branch swallows
  exceptions (standard 2.11); removing the keyword touches one test.
- S12 LLM log events are sentences with `extra={}`; changing them changes log output.
- `llm.client.build_client` reads only `OPENAI_API_KEY` (pipeline uses `LLM_API_KEY` first);
  test-only caller.

CI (ask first): unit job runs integration tests that skip silently; no coverage gate (92% line
today); pre-commit never runs in CI; Python 3.11 only in CI vs 3.14 locally; unpinned dev
dependencies; `asyncio_default_fixture_loop_scope` unset; no Docker layer cache.

Locked-decision wording (needs a change-log row): D2/D21 and CLAUDE.md say "NetworkX DiGraph",
the code is a native `ServiceGraph`; D23/D24 and standards 08/15 describe three pre-commit hook
scripts that do not exist.

Production note from the audit: redis-py's default retry makes each `publish()` block about 4 s
while Redis is down (measured on a dead port). Not changed: it alters outage behaviour.

## Status (2026-12-16)

Tasks 1-11 done, every gate green after each task; replay diff identical except `generated_at`
after Task 3, after Task 9 and after the Task 11 review fixes. Deviations from the list above:

- Task 5 put `poll_until_stopped` in `common/lifecycle.py` (not `ingestion.runner`): the RCA
  snapshot loop and the collectors share it. `rca.worker.stop_on_signals` was removed instead of
  re-exported once `main.py` imported it from `common.lifecycle` (no other caller).
- Task 8 (A6): typing `live.py` against redis `Redis` showed two gaps `Any` hid; `_iter_stream`
  now yields `bytes | str` and skips an entry redis-py returns with no fields.
- Task 9: `FakeDetail` in the API tests gained `summary_text` / `alerts` so `_incident_response`
  can read the real `IncidentDetail` fields without `getattr` fallbacks.
- Task 11 review found the `json_safe_attrs` int fast path kept ints too long for JSON (fixed:
  ints over 10 000 bits take the slow path) and that `RCAParams` now read the undocumented
  `INFRAMIND_RCA_CHANGE_CORRELATION_PRE_WINDOW_S` (fixed: ignored, as before). Both have tests.
- Docs: NetworkX and D24-hook wording left untouched everywhere (owner list above).
