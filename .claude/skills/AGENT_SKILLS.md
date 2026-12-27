# Process skills (vendored from agent-skills)

Sixteen engineering-process skills come from [SrejonKhan/agent-skills](https://github.com/SrejonKhan/agent-skills) at commit `109cdfc` (MIT, see `AGENT_SKILLS_LICENSE`). Each `SKILL.md` keeps the upstream text unchanged under an **InfraMind adaptation** block that maps the generic npm/TypeScript commands to this repo's gates and says which project rules take precedence.

Project skills (the other folders here) own the domain: what a collector, a detector or an RCA score must be. These process skills own the *how*: spec, plan, slice, test, review, simplify. When the two disagree, the project skill and `docs/standards/` win.

| Phase | Skill | Use when |
|---|---|---|
| Route | `using-agent-skills` | Unsure which skill applies; read first for a non-trivial task |
| Define | `spec-driven-development` | A new feature or change without a written spec |
| Plan | `planning-and-task-breakdown` | A spec exists and needs small verifiable tasks |
| Plan | `context-engineering` | Starting a session or switching modules |
| Build | `incremental-implementation` | Any multi-file change: thin slices, gates green after each |
| Build | `api-and-interface-design` | Changing a stream payload, a FastAPI route or a public module API |
| Build | `code-simplification` | Code works but is harder to read than it needs to be |
| Build | `optimize_codebase` | A file grows past its natural size or duplicates another |
| Verify | `test-driven-development` | Writing a fix or a feature: failing test first |
| Verify | `debugging-and-error-recovery` | A gate, a smoke target or a replay run fails |
| Review | `code-review-and-quality` | Reviewing a diff (with `code-reviewer` + `pr-protocol`) |
| Review | `security-and-hardening` | Webhook auth, redaction (D9), secrets, dependencies |
| Review | `performance-optimization` | A collector, the bus or RCA is measurably slow |
| Ship | `documentation-and-adrs` | Recording a decision (`docs/decision-tree.md` is the ADR log) |
| Ship | `deprecation-and-migration` | Removing a module, stream field or Make target |
| Ship | `ci-cd-and-automation` | Changing `.github/workflows/ci.yml` or the pre-commit hooks |

Not vendored, on purpose: `git-workflow-and-versioning` (conflicts with the fixed branches and D25; use `commit-protocol` / `pr-protocol`), the duplicate short variants (`code_review`, `debug_issue`, `test_runner`, `scaffold_tests`, `security_audit`), the Antigravity/Cursor guides, and the UI/design skills and Impeccable agents (this repo has no frontend; the docs site lives in `../InfraMind-System-design-and-docs`).

Refactor recipe used on this repo (2026-12-16): `using-agent-skills` -> `context-engineering` -> `optimize_codebase` (weigh-in) -> `code-simplification` per module, `incremental-implementation` one package at a time, gates + a replay-eval diff after each slice -> `code-review-and-quality`.
