"""Tell "the internet is down" apart from every other kind of failure.

A dropped Wi-Fi connection must never turn songs into "not found". The search
and add paths use these helpers to recognise a network failure, check cheaply
whether connectivity is back, and wait for it.
"""

import logging
import socket
from typing import Optional

import requests
import urllib3

logger = logging.getLogger(__name__)

# Host and port used by the connectivity probe.
PROBE_HOST = "music.youtube.com"
PROBE_PORT = 443
PROBE_TIMEOUT_SECONDS = 3.0

_NETWORK_TYPES = (
    requests.exceptions.ConnectionError,   # includes NameResolutionError wrapping
    requests.exceptions.Timeout,
    urllib3.exceptions.HTTPError,          # MaxRetry, NewConnection, NameResolution, ReadTimeout
    socket.gaierror,
    socket.herror,
    socket.timeout,
    TimeoutError,
    ConnectionError,                       # builtin: reset, refused, aborted, broken pipe
)


def is_network_error(exc: Optional[BaseException]) -> bool:
    """True when ``exc`` (or anything it was raised from) is a connectivity
    failure: no route, DNS failure, connection reset, timeout."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, _NETWORK_TYPES):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def internet_reachable(timeout: float = PROBE_TIMEOUT_SECONDS) -> bool:
    """Cheap connectivity check: open a plain TCP connection to
    music.youtube.com:443 and close it at once.

    This sends no HTTP request and nothing reaches the YouTube Music API, so
    it does not go through the RateLimiter (it is not an API call). It talks
    only to the host the app already uses.
    """
    try:
        with socket.create_connection((PROBE_HOST, PROBE_PORT), timeout=timeout):
            return True
    except OSError:
        return False
