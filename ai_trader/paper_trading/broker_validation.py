"""Persistence isolated from the operational strategy database."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class ValidationOrderStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data: dict[str, Any] = {"correlation_id": None, "orders": {}}
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
            self.data.setdefault("orders", {})

    def get_by_client_order_id(self, client_order_id: str) -> dict | None:
        return self.data["orders"].get(client_order_id)

    def save(self, client_order_id: str, state: dict) -> None:
        self.data["orders"][client_order_id] = state
        self.path.write_text(json.dumps(self.data, indent=2, sort_keys=True))
