# 2. Python standards — type hints, docstrings, logging, errors
> standards · Python conventions · InfraMind. Pairs with the `python-standards` skill in `.claude/skills/python-standards/SKILL.md` (the procedure). This file is the rationale and the rules on one screen.

## 2.1 Every rule on one screen

| Area | Rule |
|---|---|
| Version | Python 3.11+. `requires-python = ">=3.11,<3.15"` in `pyproject.toml`; CI runs on 3.11. |
| Future import | `from __future__ import annotations` at the top of every module. |
| Type hints | Required on every public function (parameters + return). |
| Union syntax | Modern: `int \| None`. Never `Optional[int]`. |
| Docstrings | Google-style. First line is a one-sentence summary. Args / Returns / Raises where applicable. |
| Logging | Structured JSON via `inframind.common.logging.get_logger(__name__)`. No `print()`. |
| Error handling | Raise a domain exception. Top-level service loops catch and log; they do not crash. |
| Dependencies | Added when code lands. Pinned lower bound. No upper bound without a real reason. |
| Formatting | `ruff format` + `ruff check` (run via `make format` / `make lint`). `ruff` is pinned to `0.17.1` in the `dev` extra and in `.pre-commit-config.yaml`, so local and hook agree. |
| Line length | 100. `E501` is in ruff's `ignore` list — the formatter owns line length. |
| Strings | Double-quoted (`[tool.ruff.format] quote-style = "double"`). |
| Imports | Sorted by ruff (`I` rule, `known-first-party = ["inframind"]`). Relative imports inside the package. |
| Forbidden | `print()` for logging, `assert` for validation, bare `except`, swallowed exceptions, `# noqa` without a reason. |

## 2.2 Why modern union syntax

`int | None` is the form the language ships in 3.10+. The `Optional[int]` form is a typing-only
notion and has to be imported. The new form is also forward-compatible with PEP 604 generics.
There is no upside to keeping the old form.

## 2.3 Why `from __future__ import annotations`

Postponed evaluation means the type hint does not run at module import. That matters when a hint
refers to a class defined later in the same module, or to a name that would otherwise force an
import order. The cost is zero.

## 2.4 Why Google-style docstrings

- Consistent section names (`Args`, `Returns`, `Raises`).
- Renders cleanly in Sphinx and in IDE tooltips.

A docstring is owed only where the name and signature do not already say it. A one-liner above
a `def` is a soft requirement; a full Args/Returns/Raises block is owed for any public function
that ships.

## 2.5 Why structured logging

- **Searchable.** JSON in Loki / Elasticsearch beats a wall of free text.
- **Structured for the agent team.** `docs-writer` reads log lines; a JSON `request_id` field
  makes correlation possible.
- **Honest level discipline.** `INFO` is for state changes. `DEBUG` is for per-signal detail.
  `WARNING` is for retries. `ERROR` is for failures.

The level guide:

| Level | Use when |
|---|---|
| `DEBUG` | Per-signal detail, e.g. `signal_received` for every `Signal` on the bus. Off by default. |
| `INFO` | State change, e.g. `incident_opened`, `collector_started`, `alert_sent`. |
| `WARNING` | Retry, e.g. `prometheus_query_timeout_retry`, `ollama_unavailable_fallback`. |
| `ERROR` | Failure, e.g. `postgres_unavailable`, `chart_lint_failed`. |
| `CRITICAL` | The process is about to exit. The on-call gets paged. |

## 2.6 Why no `assert`

`assert` is stripped under `python -O`. If you use it for input validation, the validation
disappears in optimised mode. Pydantic validators are the right tool for input shape; explicit
`if ... raise ValueError(...)` is the right tool for run-time guards.

## 2.7 Why top-level service loops catch and log

A long-lived worker in K8s should not crash. A crash restarts the pod; if the cause is a single
malformed payload, the restart loop continues until liveness probe fails. The discipline is:
**catch at the boundary, log with context, continue**. The crash-restart path is reserved for
configuration errors that cannot recover.

```python
# Good
async def run(self) -> None:
    while True:
        try:
            signal = await self.collect_one()
        except IngestionError as e:
            self.log.warning("ingestion_failed", service=self.service, error=str(e))
            continue
        await self._publish(signal)
```

```python
# Bad
async def run(self) -> None:
    while True:
        signal = await self.collect_one()  # unhandled -> pod crash -> restart loop
        await self._publish(signal)
```

## 2.8 Why no DL dependencies

D3. No PyTorch, no TensorFlow, no JAX. The detector layer is statistical (Z-score, EWMA,
percentile, error-rate spike). The LLM is a remote API call; the only local-fallback is Ollama.
Heavy deps bloat the image and have no role in the project.

## 2.9 What goes in `pyproject.toml`

- `dependencies` — what the runtime needs. Kept minimal: `pydantic`, `redis`, `httpx`,
  `fastapi`, `uvicorn`, `asyncpg`, `PyYAML`, `prometheus_client`, `openai`. Note `networkx` is
  **not** a dependency — `ServiceGraph` is native (standard 13).
- `[project.optional-dependencies]` — `dev` (pytest, pytest-cov, pytest-asyncio, fakeredis,
  `ruff==0.17.1`, mypy, pre-commit, types-setuptools).
- `requires-python` — `>=3.11,<3.15`. There **is** an upper bound: the classifiers advertise
  3.11–3.14.
- `[tool.ruff]` — `line-length = 100`, `src = ["src"]`, `target-version = "py311"`,
  `extend-exclude = ["build", "dist", ".venv", "evaluation/results"]`.
- `[tool.ruff.lint]` — `select = ["E", "F", "W", "I", "B", "UP", "SIM", "RUF"]`. There is **no**
  `N` (pep8-naming); the set is deliberately conservative. `ignore = ["E501"]` because the
  formatter owns line length. `per-file-ignores` allows `S101` in `tests/*`.
- `[tool.mypy]` — `python_version = "3.11"`, `files = ["src"]`, `strict = false`,
  `warn_unused_ignores = true`, `warn_redundant_casts = true`, `ignore_missing_imports = true`.
  mypy is **not** strict; it checks `src` only, never `tests`.
- `[tool.pytest.ini_options]` — `testpaths = ["tests"]`, `asyncio_mode = "auto"`,
  `addopts = ["-ra", "--strict-markers", "--strict-config"]`, markers `integration` and `e2e`.
  `testpaths` is the whole `tests/` tree, not `tests/unit`; the integration and e2e tests
  **self-skip** when their backend is unreachable, so a plain `pytest -q` is safe. `make test-all`
  passes `-m ""` to deselect nothing and force them to run.
- `[tool.setuptools.package-data]` — every non-Python file the code reads at runtime. Today that
  is `inframind.llm = ["prompts/*.j2"]`; without it the wheel (and so the image) shipped no
  prompt template and every LLM call fell back to the deterministic summary. Pinned by
  `tests/unit/test_packaging.py`.

## 2.10 The lint contract

Pre-commit runs `ruff-check --fix` and `ruff-format` on staged Python (both from
`astral-sh/ruff-pre-commit` v0.17.1), plus the generic hygiene hooks: `trailing-whitespace`,
`end-of-file-fixer`, `check-yaml`, `check-toml`, `check-merge-conflict`, `detect-private-key`,
`mixed-line-ending --fix=lf`, and `no-commit-to-branch --branch=main`. The whole config
`exclude`s `^evaluation/results/final/` — the scored run's CSVs are kept byte-for-byte as the
runner wrote them (they use `\r\n`, as Python's `csv` module does), so no hook may rewrite the
paper's number source.

The hooks **fix** rather than check. The check gate is CI: `ruff check src tests`,
`ruff format --check src tests`, `mypy src`. A red lint blocks merge.

`make lint` runs the same three commands locally; `make format` runs `ruff check --fix src tests`
then `ruff format src tests`. Before every commit, run `make lint` and `make test`. The gates
are listed in the `phase-gates` skill.

## 2.11 Hard rules

- No `print()`. No `assert`. No bare `except:`.
- No silent failure. Every `except` either re-raises, returns a domain exception, or logs with
  context. Catch-and-ignore is rejected.
- No `Optional[X]` — use `X | None`.
- No mutable default arguments. Use `field(default_factory=list)` in Pydantic; use `None` as the
  default and build inside the function for plain Python.
- No global state. Module-level constants are fine; module-level mutable state is not.

## 2.12 Cross-reference

- **Skill:** `.claude/skills/python-standards/SKILL.md` — the procedural how-to.
- **Locked decisions:** `docs/decision-tree.md` — D3 (no DL), D-Setup (no functional code in
  Step 0).
- **Linting / pre-commit:** `08-commit-protocol.md` in this set; `.pre-commit-config.yaml` is
  the authoritative hook list.
- **CI:** `.github/workflows/ci.yml` has five jobs — `lint` (ruff check + ruff format --check +
  `mypy src`), `test` (`pytest -q`), `dockerfile-lint` (hadolint, blocking at warning severity),
  `helm-lint` (`helm lint` + render + package), and `image-publish` (ghcr.io, only on the five
  fixed branches and only after the other four pass).
- **Test layout:** `tests/` mirrors `src/inframind/`. CI runs the whole tree; integration and e2e
  tests skip themselves when their backend is absent.
