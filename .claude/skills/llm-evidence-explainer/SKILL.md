---
name: llm-evidence-explainer
description: How to use the LLM to explain RCA results. The LLM summarizes evidence; it never picks the root cause.
---

# LLM evidence explainer (skill entrypoint)

**Canonical procedure:** [`docs/standards/07-llm-explainer.md`](../../../docs/standards/07-llm-explainer.md)

Before changing prompts, validators, or adapters:

1. Read [`docs/PROGRESS.md`](../../../docs/PROGRESS.md) — LLM explainer is Phase P5b.
2. Enforce D1 and D9 (redaction before any external LLM call; Ollama fallback).
3. Keep the content rules (name the top-ranked service, cite evidence, no links or markup) and the deadline and hourly cap; every refusal falls back to the template.
4. Log the session in `docs/PROGRESS.md` when done.

Owner: llm-explainer agent (`Rifat`, from P5b onward — Prome owns P5 RCA and P6 alerting/storage).
