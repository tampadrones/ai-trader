"""Minimal JSON transport; request metadata never contains credentials."""

from __future__ import annotations

import json
from urllib.request import Request, urlopen


def get_json(url: str, *, headers: dict[str, str] | None = None, timeout: int = 30) -> dict:
    request = Request(url, headers=headers or {}, method="GET")
    with urlopen(request, timeout=timeout) as response:  # nosec B310: provider URL is configured code
        return json.load(response)
