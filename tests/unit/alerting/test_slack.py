"""The Slack sink: what the message says, what it refuses to carry, and how it is delivered."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from inframind.alerting.config import AlertingParams, load_alerting_params
from inframind.alerting.payload import build_payload
from inframind.alerting.router import AlertRouter
from inframind.alerting.sinks import slack

from .test_router import _candidate, _incident

URL = "https://hooks.slack.test/services/T/B/x"


def _payload(**overrides: Any) -> dict[str, Any]:
    payload = build_payload(_incident(), [_candidate()], summary_text="paymentservice is down.")
    return {**payload, **overrides}


def _all_text(message: dict[str, Any]) -> str:
    return json.dumps(message, ensure_ascii=False)


def _patched_client(handler: Any) -> Any:
    real = httpx.AsyncClient
    return patch(
        "inframind.alerting.sinks.webhook.httpx.AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )


def _fields(message: dict[str, Any]) -> dict[str, str]:
    """The fact grid as `{label: value}`."""
    grid = message["attachments"][0]["blocks"][0]["fields"]
    return dict(f["text"].removeprefix("*").split("*\n", 1) for f in grid)


def test_message_has_a_headline_facts_summary_and_footer() -> None:
    message = slack.render(_payload(title="frontend: error_spike anomaly"))
    assert message["text"] == ":large_orange_circle: *WARNING  |  frontend: error spike anomaly*"
    blocks = message["attachments"][0]["blocks"]
    assert [b["type"] for b in blocks] == ["section", "divider", "section", "context"]
    facts = _fields(message)
    assert facts["Likely root cause"] == "`paymentservice`"
    assert facts["RCA score"] == "0.91"
    assert facts["Affected services"] == "frontend"
    assert facts["Severity"] == "Warning"
    assert facts["Status"] == "Open"
    assert facts["Started"].endswith("|2026-10-21 12:00 UTC>")
    assert blocks[2]["text"]["text"] == "*Summary*\npaymentservice is down."
    assert "`inc_abc`" in blocks[3]["elements"][0]["text"]


def test_each_severity_has_its_own_colour() -> None:
    colours = {
        slack.render(_payload(severity=s))["attachments"][0]["color"]
        for s in ("info", "warning", "critical")
    }
    assert len(colours) == 3


def test_message_without_ranking_or_summary() -> None:
    message = slack.render(_payload(top_candidate=None, summary_text=None, services=[]))
    facts = _fields(message)
    assert facts["Likely root cause"] == "Not ranked"
    assert facts["RCA score"] == "n/a"
    assert facts["Affected services"] == "Unknown"
    assert [b["type"] for b in message["attachments"][0]["blocks"]] == ["section", "context"]


@pytest.mark.parametrize("field", ["title", "summary_text"])
def test_telemetry_cannot_forge_a_mention_or_a_link(field: str) -> None:
    text = _all_text(
        slack.render(_payload(**{field: "<!channel> <https://evil.test|login> & *x*"}))
    )
    assert "<!channel>" not in text
    assert "<https://evil.test" not in text
    assert "&lt;!channel&gt;" in text
    assert "*x*" not in text


def test_a_service_name_is_escaped_too() -> None:
    top = {"service": "<!here>", "score": 0.5}
    assert "<!here>" not in _all_text(
        slack.render(_payload(top_candidate=top, services=["<!here>"]))
    )


def test_every_part_stays_under_slacks_limits() -> None:
    big = "&" * 9000
    top = {"service": big, "score": 0.5}
    message = slack.render(_payload(title=big, summary_text=big, services=[big], top_candidate=top))
    grid, _, summary, _ = message["attachments"][0]["blocks"]
    assert len(grid["fields"]) <= 10
    assert all(len(f["text"]) <= 2000 for f in grid["fields"])
    assert len(summary["text"]["text"]) <= 3000


@pytest.mark.parametrize(
    ("status_code", "expected"), [(200, "delivered"), (400, "queued"), (404, "queued")]
)
async def test_send_maps_slacks_answer(status_code: int, expected: str) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == URL
        bodies.append(json.loads(request.content))
        return httpx.Response(status_code)

    with _patched_client(handler):
        alert_id, status = await slack.send(_payload(), url=URL)
    assert status == expected
    assert alert_id
    assert set(bodies[0]) == {"text", "attachments"}


async def test_send_reports_a_transport_error_as_failed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with _patched_client(handler):
        _, status = await slack.send(_payload(), url=URL)
    assert status == "failed"


async def test_router_sends_to_slack_only_when_configured() -> None:
    calls: list[str] = []

    async def fake(payload: dict[str, Any], *, url: str, timeout_s: float) -> tuple[str, str]:
        calls.append(url)
        return "al_s", "delivered"

    with patch("inframind.alerting.sinks.slack.send", fake):
        off = AlertRouter(AlertingParams(console_enabled=False))
        assert (await off.dispatch(_incident(), [_candidate()])).outcomes == []
        on = AlertRouter(AlertingParams(console_enabled=False, slack_webhook_url=URL))
        first = await on.dispatch(_incident(), [_candidate()])
        second = await on.dispatch(_incident(), [_candidate()])
    assert first.outcomes == [("al_s", "slack", "delivered")]
    assert second.alerted is False  # the same dedup as every other sink
    assert calls == [URL]


def test_url_comes_from_the_environment() -> None:
    env = {"INFRAMIND_ALERTING_SLACK_WEBHOOK_URL": URL}
    assert load_alerting_params(env).slack_webhook_url == URL
    assert load_alerting_params({}).slack_webhook_url == ""
