"""The contract between the LLM stage and the rest of InfraMind (standard 07.3, 07.4).

`LLMSummary` is what the LLM is expected to produce; every `LLMClaim.text` MUST cite an
`evidence_id` that appears in the bundle. The validator (see `validator.py`) enforces that
on the wire — a model whose schema is too lax would let the rule slip.

The models are frozen pydantic, matching the rest of `common/` and `rca/`. The shape is
deliberately small: a single summary string and a list of cited claims. Anything richer
(lists of mitigation steps, suggested runbook links, etc.) belongs in a later phase and
should land as additional fields, not as untyped strings.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from inframind.common.validation import clean_text

MAX_SUMMARY_CHARS = 4000
MAX_CLAIM_CHARS = 1000
MAX_CLAIMS = 50

#: Text from the provider. Characters Postgres refuses are replaced: a NUL in a reply used to
#: make the summary write fail, and the alert with it.
ProviderText = Annotated[str, AfterValidator(clean_text)]


class LLMClaim(BaseModel):
    """One factual statement in the LLM summary, grounded in an evidence item.

    `evidence_id` must reference an evidence item the validator can find in the bundle
    that was sent to the LLM. A claim without a resolvable ID is rejected (standard 07.4).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: ProviderText = Field(min_length=1, max_length=MAX_CLAIM_CHARS)
    evidence_id: ProviderText = Field(min_length=1, max_length=100)


class LLMSummary(BaseModel):
    """The structured output of an LLM summary call.

    `summary_text` is the human-readable narrative (markdown is fine but not required);
    `claims` is the list of cited facts the validator pinned it to.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    summary_text: ProviderText = Field(min_length=1, max_length=MAX_SUMMARY_CHARS)
    claims: list[LLMClaim] = Field(default_factory=list, max_length=MAX_CLAIMS)


__all__ = ["MAX_CLAIM_CHARS", "MAX_SUMMARY_CHARS", "LLMClaim", "LLMSummary"]
