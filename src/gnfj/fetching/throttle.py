"""Per-host request spacing and 429 handling for the shared httpx client.

Requests to one host are spaced at least `delay` seconds apart, across threads (Workday
fetches details in parallel). A delay set for a domain also covers its subdomains
("myworkdayjobs.com" covers rand.wd5.myworkdayjobs.com), each spaced on its own.

A 429 with a short Retry-After is waited out and retried;
a long one fails fast with a readable message rather than hammering a blocked host.
A server that's briefly down (502, 503, 504) is tried again after a pause, a longer one
each time, before its error goes to the caller.
"""

import logging
import threading
import time
from collections import defaultdict

import httpx

log = logging.getLogger(__name__)

DEFAULT_DELAY = 0.5
# Hosts known to rate-limit hard. Workable blocked us for 24 hours after ~40 requests.
HOST_DELAYS = {"apply.workable.com": 3.0}
MAX_WAIT = 60  # longest Retry-After we'll sit through
RETRIES = 2
SERVER_DOWN = (502, 503, 504)  # tried again, after SERVER_WAIT seconds, then twice that
SERVER_WAIT = 5.0


class RateLimited(httpx.HTTPStatusError):
    pass


class Cancelled(Exception):
    """The fetch was stopped; requests not yet sent fail with this."""


class ThrottledTransport(httpx.BaseTransport):
    def __init__(self, delays: dict[str, float] | None = None, default: float = DEFAULT_DELAY,
                 sleep=None, clock=time.monotonic) -> None:
        self._inner = httpx.HTTPTransport()
        self._stop = threading.Event()
        self._delays = {**HOST_DELAYS, **(delays or {})}
        self._default = default
        self._sleep, self._clock = sleep or self._stop.wait, clock  # cancel() cuts waits short
        self._next: dict[str, float] = defaultdict(float)  # host -> earliest next start
        self._lock = threading.Lock()

    def _delay(self, host: str) -> float:
        parts = host.split(".")
        for i in range(len(parts)):  # most specific entry first
            if (delay := self._delays.get(".".join(parts[i:]))) is not None:
                return delay
        return self._default

    def _wait_turn(self, host: str) -> None:
        delay = self._delay(host)
        with self._lock:  # reserve a slot, then sleep outside the lock
            now = self._clock()
            start = max(now, self._next[host])
            self._next[host] = start + delay
        if start > now:
            self._sleep(start - now)

    def cancel(self) -> None:
        """Fail every request not yet sent, including ones waiting their turn."""
        self._stop.set()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        for attempt in range(RETRIES + 1):
            self._wait_turn(host)
            if self._stop.is_set():
                raise Cancelled("fetch stopped")
            response = self._inner.handle_request(request)
            if response.status_code in SERVER_DOWN and attempt < RETRIES:
                wait = SERVER_WAIT * (attempt + 1)
                log.info("%s: %d, trying again in %.0fs", host, response.status_code, wait)
                response.close()
                with self._lock:
                    self._next[host] = max(self._next[host], self._clock() + wait)
                continue
            if response.status_code != 429:
                return response
            wait = _retry_after(response)
            response.close()
            if wait > MAX_WAIT or attempt == RETRIES:
                hours = f" (blocked for {wait / 3600:.0f}h)" if wait >= 3600 else ""
                raise RateLimited(f"{host} rate-limited us{hours}; try again later",
                                  request=request, response=response)
            log.info("%s: 429, waiting %.0fs", host, wait)
            with self._lock:
                self._next[host] = max(self._next[host], self._clock() + wait)
        raise AssertionError("unreachable")

    def close(self) -> None:
        self._inner.close()


def _retry_after(response: httpx.Response) -> float:
    try:
        return float(response.headers.get("retry-after", 5))
    except ValueError:  # HTTP-date form; rare, treat as long
        return MAX_WAIT + 1
