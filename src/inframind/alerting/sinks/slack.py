"""The Slack sink: one readable message per alert, through a Slack incoming webhook.

Slack refuses the generic webhook sink's JSON (it wants `text` or `blocks`), so this sink
renders the payload first and then delivers it exactly as `webhook` does: same deadline, same
`delivered` / `queued` / `failed` outcomes.

The title, service names and summary come from telemetry and from the LLM, so everything is
escaped: Slack reads `<!channel>` as a mention and `<url|text>` as a link, and neither may be
forged by a log line.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from inframind.common.ids import new_ulid

from .types import SinkStatus
from .webhook import post_json

_EMOJI = {"info": ":information_source:", "warning": ":warning:", "critical": ":rotating_light:"}

#: Slack rejects a section over 3000 characters. Escaping grows a character to at most five
#: ("&amp;"), so these raw limits keep every section below that.
_MAX_TITLE = 120
_MAX_SERVICES = 250
_MAX_SUMMARY = 550


def _escape(value: object, limit: int) -> str:
    """Return `value` cut to `limit` characters, on one line, with Slack's markup disabled."""
    text = " ".join(str(value).split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # A zero-width space stops `*`, `_`, `~` and backticks from pairing up as formatting.
    for mark in "*_~`":
        text = text.replace(mark, f"{mark}\u200b")
    return text


def _opened(value: object) -> str:
    """Return the opening time as a Slack date, which each reader sees in their own timezone."""
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return "unknown"
    fallback = moment.strftime("%Y-%m-%d %H:%M UTC")
    return f"<!date^{int(moment.timestamp())}^{{date_short_pretty}} {{time}}|{fallback}>"


def render(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return the Slack message for an alert payload (`alerting.payload.build_payload`)."""
    severity = str(payload.get("severity") or "warning")
    title = _escape(payload.get("title") or "incident", _MAX_TITLE)
    headline = f"{_EMOJI.get(severity, ':warning:')} *{_escape(severity.upper(), 20)}:* {title}"

    top = payload.get("top_candidate")
    cause = (
        f"{_escape(top['service'], _MAX_TITLE)} (score {float(top['score']):.2f})"
        if top
        else "not ranked"
    )
    services = _escape(", ".join(payload.get("services") or []) or "unknown", _MAX_SERVICES)
    lines = [headline, f"*Likely root cause:* {cause}", f"*Affected services:* {services}"]

    blocks: list[dict[str, Any]] = [_section("\n".join(lines))]
    if payload.get("summary_text"):
        blocks.append(_section(f"*Summary:* {_escape(payload['summary_text'], _MAX_SUMMARY)}"))
    footer = f"Opened {_opened(payload.get('opened_at'))} · {payload.get('incident_id')}"
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": footer}]})
    # `text` is what a phone notification shows; the blocks are the message itself.
    return {"text": f"{headline} (likely root cause: {cause})", "blocks": blocks}


def _section(text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


async def send(
    payload: dict[str, object],
    *,
    url: str,
    timeout_s: float = 5.0,
) -> tuple[str, SinkStatus]:
    """Post `payload` to the Slack webhook `url`. Returns `(alert_id, status)`."""
    return new_ulid(), await post_json(url, render(payload), timeout_s=timeout_s)


__all__ = ["SinkStatus", "render", "send"]
