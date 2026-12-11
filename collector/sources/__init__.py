"""Source registry for the Zambia vacancy collector.

``REGISTRY`` maps source name -> ``SourceSpec`` (name, source_class,
normalizer_fn, default_enabled).  This is the single authoritative
place to register a source: adding an entry here automatically wires
up the source class, its normalizer, and its default enabled state.

Fail-fast: if a registered source has no normalizer the module raises
``AssertionError`` at import time so the error surfaces immediately
during tests and startup, not silently at normalization time.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from collector.config import KNOWN_SOURCES
from collector.normalize import (
    normalize_foshizo,
    normalize_gozambiajobs,
    normalize_jobweb,
    normalize_reliefweb,
    normalize_un_careers,
)
from collector.sources.base import Source
from collector.sources.foshizo import FoshizoSource
from collector.sources.gozambiajobs import GoZambiaJobsSource
from collector.sources.jobweb import JobwebSource
from collector.sources.reliefweb import ReliefWebSource
from collector.sources.un_careers import UNCareersSource


@dataclass(frozen=True)
class SourceSpec:
    """Full descriptor for one registered vacancy source."""

    name: str
    source_class: type  # concrete Source implementation
    normalizer_fn: Callable[[dict[str, Any]], Any]  # raw record -> CollectedVacancy|None
    default_enabled: bool = True
    request_delay: float = 0.0  # per-request politeness delay in seconds


REGISTRY: dict[str, SourceSpec] = {
    "reliefweb": SourceSpec(
        name="reliefweb",
        source_class=ReliefWebSource,
        normalizer_fn=normalize_reliefweb,
        default_enabled=True,
        request_delay=0.0,
    ),
    "un_careers": SourceSpec(
        name="un_careers",
        source_class=UNCareersSource,
        normalizer_fn=normalize_un_careers,
        default_enabled=False,
        request_delay=0.0,
    ),
    "jobweb": SourceSpec(
        name="jobweb",
        source_class=JobwebSource,
        normalizer_fn=normalize_jobweb,
        default_enabled=True,
        request_delay=0.5,
    ),
    "foshizo": SourceSpec(
        name="foshizo",
        source_class=FoshizoSource,
        normalizer_fn=normalize_foshizo,
        default_enabled=True,
        request_delay=1.0,
    ),
    "gozambiajobs": SourceSpec(
        name="gozambiajobs",
        source_class=GoZambiaJobsSource,
        normalizer_fn=normalize_gozambiajobs,
        default_enabled=True,
        request_delay=1.0,
    ),
}

# ---------------------------------------------------------------------------
# Fail-fast consistency check: every KNOWN_SOURCE must be in REGISTRY and
# have a normalizer.  This runs once at module import time.
# ---------------------------------------------------------------------------
for _name in KNOWN_SOURCES:
    assert _name in REGISTRY, (
        f"Source '{_name}' is listed in KNOWN_SOURCES but has no entry in "
        "REGISTRY.  Add a SourceSpec to collector/sources/__init__.py."
    )
    assert REGISTRY[_name].normalizer_fn is not None, (
        f"Source '{_name}' is registered but its normalizer_fn is None.  "
        "Every registered source must have a normalizer."
    )


def build_sources() -> list[Source]:
    """Instantiate every known source (enablement checked per config)."""
    return [REGISTRY[name].source_class() for name in KNOWN_SOURCES]


__all__ = [
    "KNOWN_SOURCES",
    "REGISTRY",
    "FoshizoSource",
    "GoZambiaJobsSource",
    "Source",
    "SourceSpec",
    "build_sources",
]
