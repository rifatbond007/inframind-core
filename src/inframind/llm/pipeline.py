"""The end-to-end explainer: cache lookup, redacted prompt, provider call, validation.

`explain()` is the single entry point the RCA worker (or the evaluation harness) uses. It
composes the stages defined in standards 07.2-07.7 in the order the standard requires:

    cache lookup -> build prompt -> validate -> call provider -> validate (x2) -> cache set

Two invariants hold on every call:

* **D9** — the prompt is redacted by `prompt.build_prompt` before the adapter sees it. The
  adapter never redacts; a single choke point means there is exactly one place to audit.
* **D1** — the LLM never picks. The ranked candidate order is passed through untouched;
  validation only checks citations.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Sequence

from inframind.common.incident import Incident
from inframind.common.logging import get_logger
from inframind.metrics import observe_llm_call
from inframind.rca.evidence import Candidate

from .cache import SummaryCache, key_for_incident
from .client import (
    LLMAuthenticationError,
    LLMNetworkError,
    OllamaClient,
    OpenAIClient,
    with_fallback,
)
from .config import LLMParams, llm_api_key, load_llm_params, should_fallback_to_ollama
from .prompt import PROMPT_VERSION, build_prompt
from .types import LLMSummary
from .validator import ValidationResult, summarise_with_validation, template_summary

logger = get_logger(__name__)

# Process-wide cache. Standard 07.7 wants the same (scenario, version, bundle, model) to
# return the same summary; an evaluation run shares this across scenarios.
_CACHE = SummaryCache()


def explain(
    incident: Incident,
    candidates: Sequence[Candidate],
    *,
    scenario_id: str,
    params: LLMParams | None = None,
    cache: SummaryCache | None = None,
) -> tuple[LLMSummary, ValidationResult | None]:
    """Summarise `candidates` for `incident`, returning (summary, provenance).

    `provenance` is None when the summary came from the cache, else the `ValidationResult`
    describing what the provider returned and whether it passed. Callers that write the
    audit row (standard 07.4.5) store `provenance.raw` and its status.

    The returned summary is always valid: the accepted LLM summary, or the deterministic
    template summary if both attempts fail or the provider is unreachable.
    """
    params = params or load_llm_params()
    store = cache if cache is not None else _CACHE

    if not candidates:
        raise ValueError("explain requires at least one ranked candidate")

    model = params.ollama_model if should_fallback_to_ollama(params) else params.openai_model
    key = key_for_incident(
        scenario_id=scenario_id,
        prompt_version=PROMPT_VERSION,
        candidates=candidates,
        model=model,
    )

    cached = store.get(key)
    if cached is not None:
        logger.info("llm summary served from cache", extra={"key": key, "scenario": scenario_id})
        # A cache hit still consumes wall-clock time in this process, but it is not an LLM
        # call. Recording it here keeps the histogram's `_count` equal to "explain() calls",
        # not "provider round-trips", which is the number the paper's latency column reports.
        observe_llm_call(0.0)
        return cached, None

    call = _build_call(params)
    prompt = build_prompt(incident, candidates, top_k=params.top_k)

    # `summarise_with_validation` passes the prompt back with the retry hint; `build_prompt`
    # already ran, so the closure sends `prompt` plus the hint rather than rebuilding it.
    def call_with_hint(_prompt: str, hint: str | None) -> str:
        return call(prompt if hint is None else f"{prompt}\n\n{hint}")

    started = time.perf_counter()
    try:
        result = summarise_with_validation(
            call_with_hint,
            prompt,
            candidates,
            provider=params.provider,
        )
    except LLMNetworkError as e:
        # Every provider path failed (both adapters, or one with no fallback available).
        # Degrade to the template summary rather than dropping the explanation (07.4.4).
        logger.warning(
            "llm provider unreachable; using deterministic template summary",
            extra={"provider": params.provider, "error": str(e), "scenario": scenario_id},
        )
        result = ValidationResult(
            summary=template_summary(candidates),
            raw="",
            status="template_fallback",
        )

    store.set(key, result.summary)
    observe_llm_call(time.perf_counter() - started)
    return result.summary, result


def _build_call(params: LLMParams) -> Callable[[str], str]:
    """Return a callable `(prompt) -> str` honouring the D9 fallback.

    When the primary provider is the OpenAI-compatible API and the fallback condition holds
    (no API key), or the adapter fails at runtime, Ollama is attempted as fallback. When
    Ollama is also unavailable — or switched off with `ollama_fallback=False` — the error
    propagates as `LLMNetworkError` for `explain` to degrade to the template summary.
    """
    env = os.environ

    if params.provider == "OLLAMA":
        client = OllamaClient(params)
        return client.summarise

    api_key = llm_api_key(env)
    primary = OpenAIClient(params, api_key)
    if not params.ollama_fallback:
        if not api_key:
            # No key and no local model: never make a network call, go to the template.
            return _unavailable("no LLM_API_KEY configured and the Ollama fallback is off")
        return _network_errors_only(primary.summarise)
    if should_fallback_to_ollama(params, env):
        # No key configured: skip the doomed primary call entirely.
        logger.info("no LLM_API_KEY; using the Ollama fallback (standard 07.6)")
        return OllamaClient(params).summarise
    return with_fallback(primary.summarise, OllamaClient(params).summarise)


def _unavailable(reason: str) -> Callable[[str], str]:
    """A provider call that always fails as unreachable, so `explain` uses the template."""

    def call(prompt: str) -> str:
        raise LLMNetworkError(reason)

    return call


def _network_errors_only(call: Callable[[str], str]) -> Callable[[str], str]:
    """Map an auth failure to `LLMNetworkError` when there is no fallback to try.

    `explain` degrades to the template on `LLMNetworkError`; a rejected key must degrade the
    same way instead of escaping as an exception from the RCA worker.
    """

    def wrapped(prompt: str) -> str:
        try:
            return call(prompt)
        except LLMAuthenticationError as e:
            raise LLMNetworkError(f"LLM API rejected the key: {e}") from e

    return wrapped


__all__ = ["explain"]
