from __future__ import annotations

import logging
import time
from typing import Any

import requests

log = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_DELAY_SECONDS = 30.0


class HttpError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _delay(response: requests.Response | None, attempt: int) -> float:
    if response is not None:
        try:
            return min(
                max(float(response.headers.get("Retry-After", "")), 0),
                MAX_DELAY_SECONDS,
            )
        except ValueError:
            pass
    return min(2.0 ** (attempt - 1), MAX_DELAY_SECONDS)


def request_json(
    session: requests.Session,
    method: str,
    url: str,
    *,
    attempts: int = 3,
    timeout: float = 60,
    **kwargs: Any,
) -> Any:
    """Return the JSON body of a 2xx answer. Retry network errors, 429 and 5xx."""
    name = f"{method} {url.split('?', 1)[0]}"
    for attempt in range(1, attempts + 1):
        response = None
        try:
            response = session.request(
                method, url, timeout=timeout, allow_redirects=False, **kwargs
            )
        except requests.RequestException as error:
            failure = HttpError(f"{name} failed: {type(error).__name__}")
        else:
            if 200 <= response.status_code < 300:
                try:
                    return response.json()
                except ValueError:
                    raise HttpError(
                        f"{name} did not return JSON", response.status_code
                    ) from None
            failure = HttpError(
                f"{name} returned HTTP {response.status_code}: {response.text[:300]}",
                response.status_code,
            )
            if response.status_code not in RETRYABLE_STATUS:
                raise failure
        if attempt == attempts:
            raise failure
        delay = _delay(response, attempt)
        log.warning("%s, retrying in %.0fs", failure, delay)
        time.sleep(delay)
    raise AssertionError("unreachable")
