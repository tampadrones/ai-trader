"""Credential-free cache and checksum metadata helpers."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class FetchProvenance:
    provider: str
    endpoint: str
    symbol: str
    requested_start: str
    requested_end: str
    retrieved_at_utc: str
    feed: str | None
    adjustment_mode: str
    raw_sha256: str
    normalized_sha256: str | None
    code_revision: str

    @classmethod
    def for_bytes(cls, *, provider: str, endpoint: str, symbol: str, requested_start: str, requested_end: str, feed: str | None, adjustment_mode: str, raw: bytes, code_revision: str, normalized: bytes | None = None) -> "FetchProvenance":
        return cls(provider, endpoint, symbol, requested_start, requested_end, datetime.now(timezone.utc).isoformat(), feed, adjustment_mode, hashlib.sha256(raw).hexdigest(), hashlib.sha256(normalized).hexdigest() if normalized is not None else None, code_revision)

    def as_dict(self) -> dict[str, str | None]:
        return asdict(self)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
