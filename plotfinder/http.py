from __future__ import annotations

import logging
import time
from collections.abc import Callable

import httpx

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}


class PoliteClient:
    """HTTP client that waits `delay_seconds` between consecutive requests and backs off on errors."""

    def __init__(
        self,
        delay_seconds: float,
        user_agent: str,
        *,
        timeout: float = 30,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.delay_seconds = delay_seconds
        self.max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Language": "cs,en;q=0.8"},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def _wait_turn(self) -> None:
        if self._last_request is not None:
            remaining = self.delay_seconds - (self._clock() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)

    def _backoff(self, attempt: int, response: httpx.Response | None) -> float:
        retry_after = response.headers.get("Retry-After") if response is not None else None
        if retry_after and retry_after.isdigit():
            return float(retry_after)
        return max(self.delay_seconds, 10.0) * 2**attempt

    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        for attempt in range(self.max_retries + 1):
            last_attempt = attempt == self.max_retries
            self._wait_turn()
            try:
                response = self._client.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                self._last_request = self._clock()
                if last_attempt:
                    raise
                wait = self._backoff(attempt, None)
                log.warning("%s %s failed (%s); retrying in %.0f s", method, url, exc, wait)
                self._sleep(wait)
                continue
            self._last_request = self._clock()
            if response.status_code in RETRY_STATUSES and not last_attempt:
                wait = self._backoff(attempt, response)
                log.warning("%s %s -> %s; retrying in %.0f s", method, url, response.status_code, wait)
                self._sleep(wait)
                continue
            response.raise_for_status()
            return response
        raise AssertionError("unreachable")

    def get(self, url: str, **kwargs) -> httpx.Response:
        return self.request("GET", url, **kwargs)
