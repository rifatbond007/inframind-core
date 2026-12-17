"""Domain exception hierarchy. Service loops catch these at the boundary, log, and continue."""

from __future__ import annotations


class InfraMindError(Exception):
    """Base class for every InfraMind domain error."""


class BusError(InfraMindError):
    """The event bus could not publish or read a message."""
