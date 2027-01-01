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

#: Severity -> (emoji, colour of the bar beside the message).
_STYLE = {
    "info": (":large_blue_circle:", "#2F80ED"),
    "warning": (":large_orange_circle:", "#F2994A"),
    "critical": (":red_circle:", "#D7263D"),
}

#: Slack rejects a section over 3000 characters and a field over 2000. Escaping grows a character
#: to at most five ("&amp;"), so these raw limits keep every part below that.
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
    """Return the Slack message for an alert payload (`alerting.payload.build_payload`).

    A headline (also the phone notification), then a severity-coloured card: a grid of facts,
    the summary, and a footer with the incident id.
    """
    severity = str(payload.get("severity") or "warning")
    emoji, colour = _STYLE.get(severity, _STYLE["warning"])
    # Detector names (`error_spike`) read as words in a headline.
    title = _escape(str(payload.get("title") or "incident").replace("_", " "), _MAX_TITLE)

    top = payload.get("top_candidate")
    cause = f"`{_escape(top['service'], _MAX_TITLE)}`" if top else "Not ranked"
    facts = [
        ("Likely root cause", cause),
        ("RCA score", f"{float(top['score']):.2f}" if top else "n/a"),
        ("Affected services", _escape(", ".join(payload.get("services") or []), _MAX_SERVICES)),
        ("Severity", _escape(severity.capitalize(), 20)),
        ("Started", _opened(payload.get("opened_at"))),
        ("Status", _escape(str(payload.get("state") or "open").capitalize(), 20)),
    ]
    blocks: list[dict[str, Any]] = [
        {"type": "section", "fields": [_mrkdwn(f"*{k}*\n{v or 'Unknown'}") for k, v in facts]}
    ]
    if payload.get("summary_text"):
        summary = _escape(payload["summary_text"], _MAX_SUMMARY)
        blocks += [
            {"type": "divider"},
            {"type": "section", "text": _mrkdwn(f"*Summary*\n{summary}")},
        ]
    # An alert fires on an incident's first evidence, and later revisions may re-rank it.
    footer = f"InfraMind  |  Incident `{payload.get('incident_id')}`  |  Early ranking, may change"
    blocks.append({"type": "context", "elements": [_mrkdwn(footer)]})
    return {
        "text": f"{emoji} *{_escape(severity.upper(), 20)}  |  {title}*",
        "attachments": [{"color": colour, "blocks": blocks}],
    }


def _mrkdwn(text: str) -> dict[str, str]:
    return {"type": "mrkdwn", "text": text}


async def send(
    payload: dict[str, object],
    *,
    url: str,
    timeout_s: float = 5.0,
) -> tuple[str, SinkStatus]:
    """Post `payload` to the Slack webhook `url`. Returns `(alert_id, status)`."""
    return new_ulid(), await post_json(url, render(payload), timeout_s=timeout_s)


__all__ = ["SinkStatus", "render", "send"]
