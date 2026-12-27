---
name: signal-schema
description: The unified Signal Pydantic model. Source of truth for ingestion and downstream stages.
---

# Signal schema (skill entrypoint)

**Canonical rules:** [`docs/standards/03-signal-schema.md`](../../../docs/standards/03-signal-schema.md)

Before implementing or changing collectors, detectors, or bus payloads:

1. Read the standards file and [`docs/surface-map.md`](../../../docs/surface-map.md) for wire shapes.
2. Free text is cleaned (`validation.clean_text`) and lengths are capped at the model; keep that for any new field.
3. Add or update unit tests when the schema changes.

Implementation lives in `src/inframind/common/` (`signal.py`, `graph_update.py`, `redact.py`; Phase P2/P3).
