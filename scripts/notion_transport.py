"""Pace all Notion requests and retry only responses that are safe to repeat."""

import json
import math
import os
import random
import re
import time

import httpx
from notion_client import Client
from notion_client.errors import HTTPResponseError, RequestTimeoutError


def error_details(error):
    if isinstance(error, HTTPResponseError):
        code = getattr(error.code, "value", error.code)
        request_id = error.headers.get("x-request-id", "unavailable")
        message = f"Notion HTTP {error.status}, code={code}, request_id={request_id}: {error}"
    else:
        message = str(error) if isinstance(error, (ValueError, RuntimeError)) else type(error).__name__
    for name in ("JWT", "NOTION_TOKEN"):
        secret = os.getenv(name)
        if secret:
            message = message.replace(secret, "[REDACTED]")
    message = re.sub(r"(?:ntn_|secret_)[A-Za-z0-9_-]+", "[REDACTED]", message)
    return message[:1500]


class PacedNotionClient(Client):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._last_request = None

    def request(self, path, method, **kwargs):
        read_only = method.upper() == "GET" or (method.upper() == "POST" and path.endswith("/query"))
        for attempt in range(6):
            if self._last_request is not None:
                time.sleep(max(0, 0.4 - (time.monotonic() - self._last_request)))
            self._last_request = time.monotonic()
            try:
                return super().request(path=path, method=method, **kwargs)
            except HTTPResponseError as error:
                try:
                    body = json.loads(error.body)
                except (ValueError, TypeError):
                    body = {}
                blocked = (body.get("additional_data") or {}).get("rate_limit_reason") == "public_api_request_blocked"
                retryable = not blocked and (
                    error.status in (429, 529)
                    or (read_only and error.status in (500, 502, 503, 504))
                )
                if not retryable or attempt == 5:
                    print(f"Notion request failed: {method.upper()} {path}; {error_details(error)}")
                    raise
                try:
                    delay = float(error.headers["Retry-After"])
                    if not math.isfinite(delay) or delay < 0:
                        raise ValueError("invalid retry delay")
                except (KeyError, ValueError):
                    delay = min(2 ** attempt, 30)
                delay += random.uniform(0, 0.25)
                print(f"Notion HTTP {error.status}: retry {attempt + 1}/5 after {delay:.1f}s")
                # Keep each individual wait short, including long workspace cooldowns.
                while delay > 0:
                    wait = min(delay, 30)
                    time.sleep(wait)
                    delay -= wait
            except (RequestTimeoutError, httpx.TransportError):
                if not read_only or attempt == 5:
                    print(f"Notion request interrupted: {method.upper()} {path}; rerun to reconcile saved records")
                    raise
                time.sleep(min(2 ** attempt, 30))
