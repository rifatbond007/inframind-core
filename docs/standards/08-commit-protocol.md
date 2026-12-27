# 8. Commit protocol — branches, messages, pre-commit, what not to commit
> standards · Process · InfraMind. Pairs with the `commit-protocol` skill in `.claude/skills/commit-protocol/SKILL.md`. This file is the rationale.

## 8.1 Allowed branches (fixed set)

Only these branch names exist. **Do not** create `feat/`, `fix/`, topic branches, or forks of
the repo for routine work.

| Branch | Owner / audience | Role |
|--------|------------------|------|
| `main` | — | Protected default; thesis-ready snapshots. No direct commits. |
| `dev` | team | Integration before promotion to `main`. |
| `dev-rifat` | Md. Rifat Hossain | Testbed, chaos, evaluation, deploy. |
| `dev-moneem` | Abdullah All Moneem | Ingestion, detection, correlation. |
| `dev-prome` | Rayhan Islam Prome | RCA, LLM, alerting, storage, API. |

Feature vs fix vs docs is expressed with **Conventional Commits on the commit subject**, not
with branch prefixes.

Promotion path: `dev-<member>` → PR → `dev` → PR → `main` (squash-merge, CI green, CODEOWNER
approval). Personal `dev-*` branches are long-lived; do not delete them after each PR.

## 8.2 Commit message format

[Conventional Commits](https://www.conventionalcommits.org/):

```
<type>(<scope>): <short summary>

<body (optional, wrap at 72 cols)>

<footer (optional)>
```

The summary is imperative, present tense, no period. The body explains **why** — the diff
itself shows the what.

Examples:

- `feat(rca): add personalized PageRank scoring`
- `fix(detection): freeze baseline while incident is open`
- `docs(progress): log Step 0 completion`
- `eval(scenario): add 001-pod-kill-frontend`
- `chore(ruff): bump to 0.6.0`

### 8.2.1 Author — the rule, not the roster

The commit author is a **person**, identified by their **GitHub username**.
The roster is not pinned here; pinning a roster would force a docs change
every time someone joins or leaves. What is pinned is the shape of the
identity, which the email proves.

Rules:

1. **`git config user.email` is the GitHub `noreply` email** —
   `<username>@users.noreply.github.com`. This is the only acceptable author
   email on this repo, and it is what GitHub uses to attribute the commit on
   the PR, the contributor graph, and `git log`. A private email address is
   rejected.

2. **`git config user.name` is the GitHub username** — the local-part of
   that noreply email, lowercase, exactly as it appears on the user's GitHub
   profile. Not a display name. A reviewer who sees
   `git log -1 --format='%an <%ae>'` and reads a human-readable display name
   instead of the email's local-part rejects the PR.

   **This is a review rule, not a hook.** D24 specified a
   `scripts/check_commit_message.py` pre-commit hook that would verify
   `user.name == email_localpart` mechanically, but **the script was never
   written** — `scripts/` holds only `remote.mk`, `codespace.mk`,
   `codespace.sh` and `lib/`, and `.pre-commit-config.yaml` wires no `local`
   hook. Standard 15 carries the full specification and the rollout plan. Until
   one lands, the check is `git log -1 --format='%an <%ae>'` on the PR head,
   which is the first item on the `code-reviewer` agent's D25 checklist.

3. **No `Co-authored-by:` trailer for any AI tool or agent.** Tooling that
   auto-appends `Co-Authored-By:` trailers (Claude Code, Puku-CLI, Cursor,
   GitHub Copilot, Codex, JetBrains AI, or any other name matching `*<bot>*`)
   must have the trailer removed before commit. This overrides any harness or
   tool default that would append such a trailer.

   The rule is enforced by review, for the same reason as rule 2 — the hook
   does not exist. What *does* exist is the same rule in code at the HTTP edge:
   `api/deps.py::get_actor` rejects an `X-Actor` header that contains a space
   (a display name) or any of `copilot`, `claude`, `gpt`, `cursor`, `codex`,
   `puku`, or that ends in `[bot]`. It is a **denylist of tool names**, not a
   per-person allow-list — which is the shape D25 pins, and the shape the
   unwritten hook would have to take.

4. **No `Co-authored-by:` trailer for a second human without their consent.**
   If two humans genuinely co-authored a change, both names appear in the
   body of the message, not as a trailer. The trailer form is reserved for the
   rare case where GitHub's web UI adds it for a verified pair-commit, and
   even then the email must be a `<username>@users.noreply.github.com` from
   the team.

**Why this shape, not a roster:** GitHub's `noreply` email attests to the
username, not the display name. A display name can be changed in profile
settings at any time; a username cannot, and it is the identity the team
recognises in PRs, code review, and the audit log. Verifying
`user.name == email_localpart` is mechanical, has no per-person list to
maintain, and scales to any team size without touching this file.

**History predates the rule.** Commits already on `main` carry display names
and a personal email (`Md. Rifat Hossain <…@gmail.com>`); they cannot be
rewritten without a force-push, which section 8.9 forbids. D25 applies from
the commit that introduced it forward, not retroactively.

**Per-author setup, once per machine per repo:**

```bash
git config --local user.name "<github-username>"
git config --local user.email "<github-username>@users.noreply.github.com"
```

The local-only form is preferred; the global form is acceptable but
overrides per-repo, and other repos on the same machine may want a different
identity.

## 8.3 Before every commit — the local pre-flight

**Do not commit until every applicable gate is green** (see section 8.5). A failing gate is fixed
before commit, not bypassed with `--no-verify`.

```bash
pre-commit run --all-files
make lint
make test
```

`pre-commit` runs — `.pre-commit-config.yaml` is the authoritative list:

1. `ruff-check --fix` and `ruff-format` from `astral-sh/ruff-pre-commit` v0.17.1, on staged
   Python and `.pyi` only. Both **fix** rather than check, so a hook run can rewrite a file;
   the check gate is CI.
2. The generic hygiene hooks from `pre-commit-hooks` v4.6.0: `trailing-whitespace`,
   `end-of-file-fixer`, `check-yaml` (with an `exclude` for Go-template Helm manifests, the
   Boutique base/patch YAML and `paper/`, plus `--allow-multiple-documents`),
   `check-toml`, `check-merge-conflict`, `detect-private-key` and
   `mixed-line-ending --fix=lf`.
3. `no-commit-to-branch --branch=main` (blocks direct commits to `main`).

The whole config carries one top-level `exclude: ^evaluation/results/final/`, so no hook may
rewrite the scored run's CSVs — they are kept byte-for-byte as the runner wrote them.

**Pre-commit is not in CI.** `.github/workflows/ci.yml` runs `ruff check src tests`,
`ruff format --check src tests` and `mypy src` directly; it never invokes `pre-commit`. So the
hooks are a local convenience and `make lint` is the real gate.

## 8.4 After every commit — update `docs/PROGRESS.md`

Every work session ends with a row in `docs/PROGRESS.md` — date, who, done, next, blockers. The
row is the smallest possible summary that lets the next contributor pick up without
re-deriving the context. See the `docs-writer` agent for the row format; there is no `progress`
skill. The log is newest-first, under `## Log`, with the header
`| Date | Who | Done | Next | Blockers |`.

D24 specified a `scripts/check_progress.py` hook that would refuse a code-touching commit with no
`docs/PROGRESS.md` change. It was never written (see standard 15), so the row is a convention the
reviewer checks, not a gate.

## 8.5 The five gates

Before any claim of "done":

1. `make lint` — `ruff check src tests`, `ruff format --check src tests`, `mypy src`.
2. `make test` — `pytest -q` over the whole `tests/` tree; integration and e2e tests self-skip
   when their backend is absent.
3. `make test-all` — `pytest -q -m ""`, which deselects nothing and forces the integration and
   e2e tests to run.
4. `pre-commit run --all-files` — clean.
5. `docs/PROGRESS.md` updated.

These are the `phase-gates` skill's per-PR version. `make e2e` is named in the `commit-protocol`
skill's gate table but **is not a Makefile target**; the testbed gate is `make smoke-testbed` /
`make smoke-ingestion` / `make smoke-detection` (standard 09).

## 8.6 What never goes in a commit

| Forbidden | Why |
|---|---|
| `.env`, `*.env`, `*.env.local` | Real secrets. |
| `*.pem`, `*.key`, `*.kubeconfig` | Keys and credentials. |
| `kubeconfig*` | Even copies. `.gitignore` blocks these. |
| Datasets > 5 MB | Bloats the repo. Put them in `data/` and gitignore. |
| `__pycache__/`, `.mypy_cache/`, `.pytest_cache/`, `.ruff_cache/`, `.coverage*` | Generated. |
| `paper/build/`, `*.aux`, `*.bbl`, `*.blg`, `*.log`, `*.out`, `*.toc` | LaTeX build output. |
| `evaluation/results/*.csv` | Generated. `.gitignore` blocks `evaluation/results/*` and re-admits only `.gitkeep` and `final/`. |
| `node_modules/` | JavaScript deps. Not used by InfraMind. |
| Images, models, binaries > 1 MB | Use a release artifact, not git. |

The `.gitignore` blocks the obvious cases; you are the last line of defense.

**The one exception is `evaluation/results/final/`.** It is tracked on purpose — it is the paper's
number source (24 files: 20 per-`(split, method)` CSVs, `summary.json`, `soak.json`, a `README.md`
and a `PROVENANCE.md`), and `paper/tools/gen_results.py` reads it. Every other results directory is
gitignored. Never hand-edit a file under `final/`; re-run the harness instead, and expect the CSVs
to differ only where the corpus changed.

## 8.7 The pre-commit hook that matters

`no-commit-to-branch --branch=main` is the most important pre-commit hook. It refuses to
let a `git commit` land on `main` even by accident. The team's flow is:

1. Check out your `dev-rifat`, `dev-moneem`, or `dev-prome` branch (or `dev` for shared integration).
2. Commit only after the section 8.5 gates are green.
3. Push and open a PR toward `dev` (or `dev` → `main` for milestones).
4. CI runs on the PR.
5. Squash-merge after CI green + approvals.

## 8.8 Merging

- **Squash-merge** is the default for PRs into `dev` and `main`. The PR title becomes the
  conventional-commits-formatted commit subject. The body becomes the body.
- **Linear history is the intent, not a setting.** No GitHub rule enforces it: `main` carries
  two merge commits already, and the repository allows merge, squash and rebase commits alike.
  Treat "no merge commits on `main`" as a review rule.
- **At least one approval** from a CODEOWNER on the touched area. `.github/CODEOWNERS` names
  `@rifatbond007`, `@Moneemabdullah` and `@rayho30`; it auto-requests them per directory.
- **`main` is the default branch but is not protected.** The GitHub API reports no branch
  protection on `main`, so force-push, direct push and deletion are not blocked by the platform.
  The only thing standing between a commit and `main` is the local
  `no-commit-to-branch` hook — which is why section 8.9 forbids `--no-verify`.

## 8.9 Hard rules

- **No direct commits to `main`.** The pre-commit hook is the only enforcement; there is no
  branch protection rule behind it.
- **No `--no-verify`.** If a hook fails, fix the cause, do not bypass. On `main` the hook is the
  only guard there is.
- **No force-push to `main` or `dev`.** On your own `dev-*` branch, avoid force-push after
  others have pulled; prefer revert commits.
- **No `git commit --amend` on a pushed commit.** New commits only. A pre-commit hook failure
  is fixed in a new commit, not an amend.
- **The commit message body explains why**, not what. The diff shows what.

## 8.10 Cross-reference

- **Skill:** `.claude/skills/commit-protocol/SKILL.md`.
- **PR skill:** `.claude/skills/pr-protocol/SKILL.md` — open, review, squash-merge, resync
  (sections 8.7 and 8.8 as a checklist).
- **Pre-commit config:** `.pre-commit-config.yaml` at the repo root — the authoritative hook list.
- **CI:** `.github/workflows/ci.yml` — five jobs: `lint` (ruff check + ruff format --check +
  `mypy src`), `test` (`pytest -q`), `dockerfile-lint` (hadolint, blocking at warning severity),
  `helm-lint` (`tests/helm-lint.sh` + `helm package`) and `image-publish` (ghcr.io, only on the
  five fixed branches and only after the other four pass). It does **not** run `pre-commit`.
- **CODEOWNERS:** `.github/CODEOWNERS` — auto-requested reviewers per directory.
- **Phase gates:** `.claude/skills/phase-gates/SKILL.md` — per-phase exit criteria.
- **The unwritten hooks:** `15-enforcement-hooks.md` — the three D24 scripts this file refers to,
  with their specification and rollout plan. None of them exists.
- **Author rule:** `docs/decision-tree.md` D25 — why the rule is a shape, not a roster.
