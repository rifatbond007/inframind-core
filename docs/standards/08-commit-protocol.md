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
   instead of the email's local-part rejects the PR. The
   `check_commit_message.py` hook (D24) verifies `user.name == email_localpart`
   before the commit lands.

3. **No `Co-authored-by:` trailer for any AI tool or agent.** Tooling that
   auto-appends `Co-Authored-By:` trailers (Claude Code, Puku-CLI, Cursor,
   GitHub Copilot, Codex, JetBrains AI, or any other name matching `*<bot>*`)
   must have the trailer removed before commit. The hook rejects any
   `Co-authored-by:` whose local-part matches a known AI tool name, a
   `*<bot>*` pattern, or any address other than a `<username>@users.noreply.github.com`
   from the same team. This overrides any harness or tool default that would
   append such a trailer.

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

**Per-author setup, once per machine per repo:**

```bash
git config --local user.name "<github-username>"
git config --local user.email "<github-username>@users.noreply.github.com"
```

The local-only form is preferred; the global form is acceptable but
overrides per-repo, and other repos on the same machine may want a different
identity.

## 8.3 Before every commit — the local pre-flight

**Do not commit until every applicable gate is green** (see §8.5). A failing gate is fixed
before commit, not bypassed with `--no-verify`.

```bash
pre-commit run --all-files
make lint
make test
```

`pre-commit` runs:

1. `ruff format` and `ruff check` (the two-step on touched files).
2. Trailing-whitespace fixer.
3. End-of-file fixer.
4. `check-yaml`, `check-toml`.
5. `no-commit-to-branch --branch=main` (blocks direct commits to `main`).

CI runs the same plus `mypy src/`. A red CI blocks merge.

## 8.4 After every commit — update `docs/PROGRESS.md`

Every work session ends with a row in `docs/PROGRESS.md` — date, who, done, next, blockers. The
row is the smallest possible summary that lets the next contributor pick up without
re-deriving the context. See the `progress` skill / `docs-writer` agent for the row format.

## 8.5 The five gates

Before any claim of "done":

1. `make lint` — ruff + mypy clean.
2. `make test` — unit tests pass.
3. `make test-all` — adds integration/e2e (each skips when its backend is not up).
4. `pre-commit run --all-files` — clean.
5. `docs/PROGRESS.md` updated.

These are the `phase-gates` skill's per-PR version.

## 8.6 What never goes in a commit

| Forbidden | Why |
|---|---|
| `.env`, `*.env`, `*.env.local` | Real secrets. |
| `*.pem`, `*.key`, `*.kubeconfig` | Keys and credentials. |
| `kubeconfig*` | Even copies. `.gitignore` blocks these. |
| Datasets > 5 MB | Bloats the repo. Put them in `data/` and gitignore. |
| `__pycache__/`, `.mypy_cache/`, `.pytest_cache/`, `.ruff_cache/`, `.coverage*` | Generated. |
| `paper/build/`, `*.aux`, `*.bbl`, `*.blg`, `*.log`, `*.out`, `*.toc` | LaTeX build output. |
| `evaluation/results/*.csv` | Generated. Only `.gitkeep` is committed. |
| `node_modules/` | JavaScript deps. Not used by InfraMind. |
| Images, models, binaries > 1 MB | Use a release artifact, not git. |

The `.gitignore` blocks the obvious cases; you are the last line of defense.

## 8.7 The pre-commit hook that matters

`no-commit-to-branch --branch=main` is the most important pre-commit hook. It refuses to
let a `git commit` land on `main` even by accident. The team's flow is:

1. Check out your `dev-rifat`, `dev-moneem`, or `dev-prome` branch (or `dev` for shared integration).
2. Commit only after §8.5 gates are green.
3. Push and open a PR toward `dev` (or `dev` → `main` for milestones).
4. CI runs on the PR.
5. Squash-merge after CI green + approvals.

## 8.8 Merging

- **Linear history** is enforced. No merge commits on `main`; only fast-forward or squash.
- **Squash-merge** is the default for PRs into `dev` and `main`. The PR title becomes the
  conventional-commits-formatted commit subject. The body becomes the body.
- **At least one approval** from a CODEOWNER on the touched area.
- **`main` is protected.** Force-push, direct push, and deletion are blocked.

## 8.9 Hard rules

- **No direct commits to `main`.** The pre-commit hook blocks; the branch protection rule
  enforces.
- **No `--no-verify`.** If a hook fails, fix the cause, do not bypass.
- **No force-push to `main` or `dev`.** On your own `dev-*` branch, avoid force-push after
  others have pulled; prefer revert commits.
- **No `git commit --amend` on a pushed commit.** New commits only. A pre-commit hook failure
  is fixed in a new commit, not an amend.
- **The commit message body explains why**, not what. The diff shows what.

## 8.10 Cross-reference

- **Skill:** `.claude/skills/commit-protocol/SKILL.md`.
- **PR skill:** `.claude/skills/pr-protocol/SKILL.md` — open, review, squash-merge, resync (sections 8.7 and 8.8 as a checklist).
- **Pre-commit config:** `.pre-commit-config.yaml` at the repo root.
- **CI:** `.github/workflows/ci.yml` — runs the same checks as the local pre-flight.
- **CODEOWNERS:** `.github/CODEOWNERS` — auto-requested reviewers per directory.
- **Phase gates:** `.claude/skills/phase-gates/SKILL.md` — per-phase exit criteria.
