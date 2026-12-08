"""Source protocol: every collector source implements this interface."""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from collector.config import CollectorConfig


class Source(Protocol):
    """A vacancy source that yields raw (un-normalized) records."""

    @property
    def name(self) -> str: ...

    @property
    def attribution(self) -> str: ...

    def is_enabled(self, config: CollectorConfig) -> bool: ...

    def fetch(self, client: httpx.Client, config: CollectorConfig) -> list[dict[str, Any]]: ...
