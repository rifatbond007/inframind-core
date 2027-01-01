"""Type names every sink and the router share. A separate module: `sinks/__init__` imports the
sinks themselves, so putting these there would be a cycle."""

from __future__ import annotations

from typing import Literal

#: A delivery channel. `console`, `webhook` and `slack` have sinks today (standard 06b).
ChannelName = Literal["console", "webhook", "slack", "email"]
#: What a sink reports for one alert.
SinkStatus = Literal["delivered", "queued", "failed"]

__all__ = ["ChannelName", "SinkStatus"]
