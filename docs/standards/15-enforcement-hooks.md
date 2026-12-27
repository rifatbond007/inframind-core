# 15. Enforcement hooks — making the standards enforceable
> standards · Process · InfraMind. Pairs with the `commit-protocol` skill in `.claude/skills/commit-protocol/SKILL.md` (the human-facing checklist this standard would automate). This file is a **specification**: it pins three pre-commit hooks, the `scripts/` directory they were to live in, and the rollout plan. D23-Scripts, D24-Hooks.

> **Status: specified, not implemented.** None of the three hook scripts exists. `scripts/`
> holds only the D31 remote-host helpers (`codespace.sh`, `codespace.mk`, `remote.mk`,
> `lib/log.sh`, `.keep`); there is no `check_*.py` in it. `.pre-commit-config.yaml` wires no
> `local` hook — its three `repo:` entries are ruff and pre-commit-hooks — and
> `.github/workflows/ci.yml` runs no hook script: its five jobs are `lint`, `test`,
> `dockerfile-lint`, `helm-lint` and `image-publish`. Read every "the hook enforces" below as
> "the hook **would** enforce". The rules themselves are real and are enforced **by review**
> and, for the DAG, by a test (15.1.1). See `docs/decision-tree.md` — D24-Hooks and the
> 2026-12-17 "D2/D21/D23/D24 wording corrected" change-log row.

## 15.1 Why this standard exists

The standards set is unusually thorough, but most rules are enforced by **human review**, not by tooling. Three rules have failed silently in past projects because of this:

1. **The dependency DAG** (`01-project-structure.md` section 1.3) — a hard rule. A reviewer has to read every PR's import block to catch a violation.
2. **The author-trailer ban** (`08-commit-protocol.md` section 8.2.1) — forbids `Co-authored-by:` for AI tools and any `GitHub-Author:` trailer. The current pre-commit config does not grep the commit message.
3. **The PROGRESS.md requirement** (`08-commit-protocol.md` section 8.4) — every session ends with a row in `docs/PROGRESS.md`. Nothing in the Makefile or pre-commit config enforces it.

D24 would turn these three rules from "good intentions" into "the commit fails." D23-Scripts created the directory the hook scripts were to live in.

### 15.1.1 What actually enforces each rule today

| Rule | Enforced today by | Hook (unwritten) |
|---|---|---|
| Dependency DAG | `tests/unit/test_module_dag.py` — 108 AST-parsed tests over the real tree, one per file, driven by `ALLOWED` and `ROOT_ALLOWED`. Runs in CI's `test` job. | `check_imports.py` |
| Trailer ban | Review. The `code-reviewer` agent's D25 checklist item 1 is `git log -1 --format='%an <%ae>'`. The same rule exists in code at the HTTP edge: `api/deps.py::get_actor` rejects an `X-Actor` that contains a space or any of `copilot`, `claude`, `gpt`, `cursor`, `codex`, `puku`, or ends in `[bot]`. | `check_commit_message.py` |
| PROGRESS.md row | Convention. The reviewer checks for the row; nothing fails if it is missing. | `check_progress.py` |

So the DAG does **not** depend on a hook — it is a test. The other two genuinely rest on review,
which is exactly the gap D24 was written to close and has not closed.

## 15.2 The three hooks (D24)

| Hook | Stage | What it enforces | Existing standard |
|---|---|---|---|
| `check_imports.py` | `pre-commit` (staged files) | The dependency DAG — forbidden import directions across the 10 subpackages | `01-project-structure.md` section 1.3 |
| `check_commit_message.py` | `commit-msg` (commit message) | The trailer ban — no `Co-authored-by:` for tools, no `GitHub-Author:` | `08-commit-protocol.md` section 8.2.1 |
| `check_progress.py` | `pre-commit` (staged files) | The PROGRESS.md row requirement — code-touching commits must touch `docs/PROGRESS.md` (or recent row) | `08-commit-protocol.md` section 8.4 |

When they are written, all three run **locally** before every commit, and again in **CI** as a second pass — local enforcement is the first line of defense, CI is the second. **Neither pass exists today.**

## 15.3 The `scripts/` directory (D23)

A top-level directory `scripts/` is permitted for dev-time tooling. It is **not part of the runtime**:

- Not in the Docker image — the `Dockerfile` never `COPY`s it, and the build context is narrowed by `.dockerignore`.
- Not in the package (not under `src/inframind/`).
- Not in the Helm chart (`deploy/helm/inframind/` does not mount it).
- Not in the testbed (not applied to the kind cluster).

What is actually in it:

```
scripts/
├── .keep           # D23 marker; names the real contents
├── codespace.sh    # D31: create / stop / delete a GitHub codespace
├── codespace.mk    # make include for the codespace targets
├── remote.mk       # make include written by `make remote-on`
└── lib/
    └── log.sh      # shared logging helper, sourced by testbed/ and codespace.sh
```

Per `01-project-structure.md` section 1.6 ("no new top-level directory without a D-number"), this directory requires D23-Scripts. The justification was that the hooks are real Python files with logic that deserves version control and a README; the alternative (inline them as bash in `.pre-commit-config.yaml`) is unmaintainable past ~30 lines. The directory landed for a different reason (D31's remote host), so the D-number still holds, but the hooks never followed.

The directory is owned by **testbed-engineer** (`Rifat`) by default, since it is dev-time tooling. A different owner can be set in `CODEOWNERS` if the team prefers.

## 15.4 Hook 1 — dependency DAG check

### 15.4.1 Behaviour

For each staged `.py` file under `src/inframind/`, walk the import statements. Fail the commit if a file in `subpackage X` imports anything from a forbidden subpackage.

### 15.4.2 The forbidden edges (from section 1.3)

Read this as the complement of the `ALLOWED` table in `tests/unit/test_module_dag.py`, which is
the authority — the table below is the same graph written as prohibitions.

| Source | May NOT import from |
|---|---|
| `common/` | anything in `inframind.*` |
| `ingestion/` | `detection`, `correlation`, `rca`, `llm`, `alerting`, `storage`, `api`, `evaluation` |
| `detection/` | `correlation`, `rca`, `llm`, `alerting`, `storage`, `api`, `evaluation` |
| `correlation/` | `rca`, `llm`, `alerting`, `storage`, `api`, `evaluation` |
| `rca/` | `llm`, `alerting`, `storage`, `api`, `evaluation` |
| `llm/` | `alerting`, `storage`, `api`, `evaluation` |
| `alerting/` | `storage`, `api`, `evaluation` |
| `storage/` | `alerting`, `api`, `evaluation` |
| `api/` | `evaluation` (it is the only FastAPI importer) |
| `evaluation/` | `alerting`, `storage`, `api` |

Root modules (`src/inframind/*.py`) sit outside that table and have their own `ROOT_ALLOWED`:
`__init__.py` imports nothing, `metrics.py` may reach `common`, and `main.py` — the D28
composition root — may reach `common`, `rca`, `llm`, `alerting`, `storage`.

### 15.4.3 Implementation outline

- Script: `scripts/check_imports.py`. Uses Python's `ast` module (stdlib).
- The script does NOT require the module to be importable — it parses the AST. This means it works on partial code, on broken code, and on staged-but-uncommitted code. `test_module_dag.py` already does exactly this, so the hook is a re-use of that walk over staged files rather than the whole tree.
- For each `import x` or `from x import y`, the script normalises `x` to a top-level subpackage (e.g. `inframind.rca.graph` -> `rca`) and checks against the table in section 15.4.2.
- Exemptions:
  - `__init__.py` files are skipped — re-exports across subpackages are allowed in `__init__.py`.
  - The script itself is skipped.
  - A line-level `# noqa: dag-violation` comment bypasses the check. This matches the existing `noqa` discipline in section 1.7 ("add a comment explaining the exception"). A `dag-violation` exemption is rare; the PR description should call it out.

### 15.4.4 Failure message

```
Forbidden import: src/inframind/ingestion/prometheus.py:42
   imports inframind.detection.zscore
See section 1.3 of docs/standards/01-project-structure.md.
To bypass (rare), add `# noqa: dag-violation` on the line and explain why in the PR description.
```

## 15.5 Hook 2 — forbidden commit trailers

### 15.5.1 Behaviour

Read the staged commit message from `.git/COMMIT_EDITMSG`. Fail if it contains any of:

- `Co-authored-by:` naming an AI tool.
- `GitHub-Author:` (any case).

### 15.5.2 The rule is a shape, not an allow-list

**An earlier draft of this section specified a per-person `Co-authored-by:` allow-list. That
contradicts D25 and must not be implemented.** D25 pins a *shape-based* rule precisely because a
per-person list would force a docs change every time the team rotates. The shape is:

1. The commit's `user.email` is `<username>@users.noreply.github.com` and `user.name` is that
   username — mechanically checkable as `user.name == email_localpart`, with no roster.
2. No `Co-authored-by:` trailer names an AI tool. The check is a **denylist of tool names** —
   `copilot`, `claude`, `gpt`, `cursor`, `codex`, `puku`, or anything ending in `[bot]` — plus
   any address matching `*<bot>*`.
3. A human pair-commit's `Co-authored-by:` is allowed, and its email must also be a
   `<username>@users.noreply.github.com` from the team.

`api/deps.py::get_actor` is the working implementation of that shape at the HTTP edge: it rejects
an `X-Actor` header longer than 39 characters, containing a space (a display name), or containing
any of the banned tool substrings. A hook would mirror it over the commit message.

### 15.5.3 Failure message

```
Forbidden trailer: 'Co-authored-by: Cursor <noreply@cursor.sh>'
See section 8.2.1 of docs/standards/08-commit-protocol.md.
Tools (Cursor, Copilot, Claude, etc.) must not appear as co-authors.
A human co-author is fine; their email must be <username>@users.noreply.github.com.
```

## 15.6 Hook 3 — PROGRESS.md row check

### 15.6.1 Behaviour

If the staged commit touches any path under `src/`, `tests/`, `evaluation/`, `testbed/`, or `deploy/`, the commit must also touch `docs/PROGRESS.md` in the same commit OR the most recent row in `docs/PROGRESS.md` must be dated within the last `PROGRESS_GRACE_DAYS` days (default 7).

### 15.6.2 Why a grace period

The standard says "every session appends a row". A session is not the same as a commit — a 5-commit session might add 1 row at the end. Enforcing per-commit is too strict; per-session is the intent. The grace period is a proxy for "did anyone in the team work on this in the last week? then a row is recent enough."

### 15.6.3 Implementation outline

- Script: `scripts/check_progress.py`. Stdlib only.
- Path patterns that trigger the check: `^(src|tests|evaluation|testbed|deploy)/.*`.
- If the trigger fires:
    - If `docs/PROGRESS.md` is in the staged files: pass.
    - Else, parse the most recent row of `docs/PROGRESS.md` (the file is a Markdown table). If the date in the first column is within `PROGRESS_GRACE_DAYS` of today: pass.
    - Else: fail.
- The 7-day threshold is configurable per-repo in `.pre-commit-config.yaml` (`PROGRESS_GRACE_DAYS` env var).

### 15.6.4 Failure message

```
This commit touches code (src/) but docs/PROGRESS.md was not updated
and the most recent row is older than PROGRESS_GRACE_DAYS (default 7).
See section 8.4 of docs/standards/08-commit-protocol.md.
To fix, add a row to docs/PROGRESS.md in this commit (or in a follow-up
if this is one of several commits in a session — the row can land at
the end of the session).
```

## 15.7 The rollout plan

**Not started.** A buggy hook is more painful than no hook, which is why the plan is staged —
and it is the plan to follow if the hooks are ever written:

1. Land `check_imports.py` in `--simulate` mode. Run for one week. Fix any false positives.
2. Land `check_commit_message.py` in `--simulate` mode. Same.
3. Land `check_progress.py` in `--simulate` mode. Same.
4. After one week of clean `--simulate` runs, flip all three to enforce (return non-zero on violation).
5. Wire the three scripts into `.pre-commit-config.yaml` as `local` hooks. Today the config has no `local` entry at all.
6. Add the same scripts to CI as a second pass — a PR that somehow slips past local hooks is still caught on `dev`.

`--simulate` mode prints what *would* fail without failing the commit. The first week of `--simulate` is the team's chance to tune the rules.

## 15.8 Trade-offs and limits

### 15.8.1 What these hooks do NOT catch

- **Type-hint lies.** `mypy` catches some of those — but note CI runs `mypy src` with
  `strict = false` (`pyproject.toml` `[tool.mypy]`), so it is not `--strict`. It checks `src`
  only, never `tests`.
- **The wrong owner branch.** The `no-commit-to-branch` pre-commit hook (already configured) catches `main`; it does not catch "committed to `dev-rifat` when you meant `dev-moneem`". That is a social contract, not a hook problem.
- **A passing local hook but failing CI.** CI would run the same hooks + `mypy`. Local enforcement is the first line of defense, not the only one.
- **A reviewer who approves a PR anyway.** The hooks make the *commit* fail; they do not make the *PR* fail. A bad PR can still slip through if the reviewer is asleep.

### 15.8.2 What could go wrong

- **False positives in the DAG check.** A circular-but-tolerated import (e.g. for type hints only) trips the check. The `__init__.py` exemption covers re-exports; the `# noqa: dag-violation` comment covers everything else.
- **The PROGRESS.md grace period masks missed updates.** A 7-day grace means a contributor who hasn't updated PROGRESS for a week can land code without updating it. This is the *intended* trade-off (per-commit is too strict). The default is tunable via `PROGRESS_GRACE_DAYS`.
- **The commit-message hook is local.** A force-push with `--no-verify` (banned per `08-commit-protocol.md` section 8.9, but possible) bypasses it. Note there is **no branch protection rule on `main`** to catch it — the GitHub API reports the branch as unprotected — so the local `no-commit-to-branch` hook is the only guard, which is why 8.9 forbids `--no-verify` rather than relying on the platform.
- **The hooks themselves can have bugs.** They run before every commit. A bug that incorrectly flags a legitimate import is more painful than no hook. The rollout plan (section 15.7) mitigates this.

## 15.9 Hard rules

- **D23-Scripts — `scripts/` is dev-time only.** It is not in the Docker image, not in the package, not in the Helm chart, not in the testbed.
- **D24-Hooks — the three hooks are required, and do not exist.** Writing one is not scope creep for the person who does it, but until they are written no commit is gated by them. Removing or weakening a written one is a D-change.
- **D24-Hooks — rollout is staged.** No hook enforces until one week of clean `--simulate` has elapsed.
- **D24-Hooks — CI runs the same hooks.** Local is first line, CI is second.
- **D25 — the trailer rule is a shape, not a roster.** A hook must implement the denylist-plus-noreply-email form of 15.5.2, never a per-person allow-list.
- **No force-push to bypass.** `08-commit-protocol.md` section 8.9 forbids `--no-verify` on `main` and `dev`. The hooks inherit that rule.

## 15.10 Tests

**None of these exist.**

```
scripts/test_check_imports.py            # unit tests for the DAG walker
scripts/test_check_commit_message.py    # unit tests for the trailer filter
scripts/test_check_progress.py          # unit tests for the date check

tests/integration/test_precommit_hooks.sh
    # end-to-end: a bad commit fails, a good commit passes
```

The DAG's coverage lives in `tests/unit/test_module_dag.py` instead (108 tests). The trailer
rule's coverage lives in the API tests for `get_actor`.

## 15.11 Cross-reference

- **Locked decision:** `docs/decision-tree.md` — D23-Scripts (the directory), D24-Hooks (the enforcement, marked specified-not-implemented), D25-Author (the shape-based trailer rule).
- **Enforces:** `01-project-structure.md` section 1.3 (DAG), `08-commit-protocol.md` section 8.2.1 (trailers), `08-commit-protocol.md` section 8.4 (PROGRESS.md).
- **Config:** `.pre-commit-config.yaml` (would wire the scripts — wires no `local` hook today), `.github/workflows/ci.yml` (would run them in CI — runs five unrelated jobs today).
- **Skill:** `.claude/skills/commit-protocol/SKILL.md` (the human-facing checklist this standard would automate).
