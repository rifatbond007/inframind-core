"""Domain exception hierarchy. Service loops catch these at the boundary, log, and continue."""

from __future__ import annotations


class InfraMindError(Exception):
    """Base class for every InfraMind domain error."""

    #: True when the same call can succeed later without any change (a backend is down). The bus
    #: retries such an entry for as long as it takes instead of dead-lettering it (D20).
    transient = False


class BusError(InfraMindError):
    """The event bus could not publish or read a message."""

    transient = True
