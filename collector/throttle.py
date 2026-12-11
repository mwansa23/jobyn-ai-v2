"""Per-source politeness delay helper.

Provides :func:`sleep_between_requests` for use by source adapters that
need a configurable pause between successive requests to the same host.

The ``sleep_fn`` parameter makes the delay testable without real waiting:
inject a no-op callable (e.g. ``lambda s: None``) or a recording spy in
tests; production code uses the default ``time.sleep``.

Usage in a source adapter::

    from collector.throttle import sleep_between_requests

    sleep_between_requests("jobweb", 2.5)   # 2.5-second pause
    response = client.get(next_url, ...)
"""

from __future__ import annotations

import time
from collections.abc import Callable


def sleep_between_requests(
    source_name: str,
    delay_seconds: float,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Pause for ``delay_seconds`` before the next request to *source_name*.

    - If ``delay_seconds <= 0`` the call is a no-op (no sleep call made).
    - ``sleep_fn`` defaults to :func:`time.sleep`; pass a replacement in
      tests to avoid real waiting.
    - ``source_name`` is accepted for readability and future per-source
      rate-limiter extension but is not used by this implementation.
    """
    if delay_seconds > 0:
        sleep_fn(delay_seconds)
