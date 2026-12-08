"""Source registry for the Zambia vacancy collector."""

from __future__ import annotations

from collector.config import KNOWN_SOURCES
from collector.sources.base import Source
from collector.sources.reliefweb import ReliefWebSource
from collector.sources.un_careers import UNCareersSource

REGISTRY: dict[str, type[Source]] = {
    "reliefweb": ReliefWebSource,
    "un_careers": UNCareersSource,
}


def build_sources() -> list[Source]:
    """Instantiate every known source (enablement checked per config)."""
    return [REGISTRY[name]() for name in KNOWN_SOURCES]


__all__ = ["Source", "REGISTRY", "build_sources", "KNOWN_SOURCES"]
