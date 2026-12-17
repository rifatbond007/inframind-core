# Contributing

## Branching

Only **five** branch names are used. Do not create topic branches (`feat/…`, `fix/…`, etc.).

| Branch | Use |
|--------|-----|
| `main` | Protected; release / milestone snapshots. No direct commits. |
| `dev` | Team integration before `main`. |
| `dev-rifat` | Rifat — testbed, evaluation, packaging. |
| `dev-moneem` | Moneem — ingestion, detection, correlation. |
| `dev-prome` | Prome — RCA, LLM, alerting, storage, API. |

Work on your `dev-*` branch, open PRs to `dev`, then `dev` → `main` when ready. See
`.claude/skills/commit-protocol/SKILL.md` and `docs/standards/08-commit-protocol.md`.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/) format:

```
<type>(<scope>): <short summary>

<body (optional, wrap at 72 cols)>
```

Examples:

- `feat(rca): add personalized PageRank scoring`
- `fix(detection): freeze baseline while incident is open`
- `docs(progress): log Step 0 completion`

The author shown on GitHub is the commit author. Do not add `GitHub-Author:` or
`Co-authored-by:` trailers. No direct commits to `main` — the pre-commit hook blocks them.

## Pull requests

1. Push your `dev-*` (or `dev`) branch and open a PR toward `dev` or `main` as appropriate.
2. The `ci` workflow runs **five** jobs: `lint` (ruff check + ruff format --check + `mypy src`),
   `test` (`pytest -q`), `dockerfile-lint` (hadolint, blocking at warning severity),
   `helm-lint` (`tests/helm-lint.sh` + `helm package`) and `image-publish` (ghcr.io, only on
   the five fixed branches and only after the other four pass). It does **not** run
   `pre-commit`.
3. Auto-requested reviewers come from `.github/CODEOWNERS` — at least one approval
   from the relevant owner is required.
4. Address review comments in new commits (don't force-push to `dev`/`main` during review).
5. Squash-merge once CI is green and approvals are in. Linear history is the **intent**, not a
   platform setting: `main` already carries two merge commits and the repository allows merge,
   squash and rebase commits alike. Treat "no merge commits on `main`" as a review rule.
   `main` is also **not** branch-protected — the GitHub API reports no protection rule — so the
   local `no-commit-to-branch` pre-commit hook is the only guard against a direct commit, which
   is why `--no-verify` is forbidden.

## Local pre-flight

Before pushing, run:

```bash
pre-commit run --all-files
make lint
make test
```

`make lint` and `make test` are the same commands CI runs, so a green local run means a green
`lint` and `test` job. `pre-commit` is **not** in CI — it is a local convenience whose hooks
*fix* rather than check (ruff `--fix`, ruff-format, `mixed-line-ending --fix=lf`), so a hook run
can rewrite a file. The whole config excludes `^evaluation/results/final/`, so no hook may
rewrite the scored run's CSVs.

The full five-gate list is in `docs/standards/08-commit-protocol.md` §8.5.

## Coding standards

- Python 3.11+. Type hints on public functions. Docstrings on public functions.
- No new runtime dependency without a PR description that explains why.
- No `print()` for logging — use a structured logger (added in Step 2).
- Module-scope: every subpackage has a `README.md` describing what's in it and who owns it.

## What never goes in a commit

- Secrets, `.env`, kubeconfigs.
- Datasets larger than 5 MB.
- `__pycache__/`, `.mypy_cache/`, `.pytest_cache/`, `.ruff_cache/`, `.coverage*`.
- Build artifacts under `paper/build/`.

The `.gitignore` blocks the obvious cases, but you are the last line of defense.

## Working on RCA / evaluation

Per `CLAUDE.md` hard rules: anything that touches RCA, detection, or evaluation
**must be reproducible from a scenario id + seed**. The harness exists (P7 is done): add the
scenario under `evaluation/scenarios/{dev,test,soak}/`, record it with `make eval-live`, and
score it by replay. See `docs/standards/10-evaluation.md`.

Never hand-edit anything under `evaluation/results/final/` — it is the paper's number source and
`paper/tools/gen_results.py` reads it. Re-run the harness instead.
