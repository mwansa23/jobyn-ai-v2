"""Environment-driven configuration for the Zambia vacancy collector.

All settings come from environment variables so the GitHub Actions
workflow can inject repository secrets.  Validation fails loudly and
early, and never echoes the collector key.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


class ConfigError(Exception):
    """Raised when required collector configuration is missing/invalid."""


INGEST_JOBS_PATH = "/api/v1/collector/jobs"

USER_AGENT = "Jobyn-AI-Collector/1.0 (+https://jobyn.ai)"

DEFAULT_TIMEOUT: float = 30.0
DEFAULT_MAX_BATCH: int = 200
DEFAULT_MAX_RETRIES: int = 3

KNOWN_SOURCES = ("reliefweb", "un_careers", "jobweb", "foshizo", "gozambiajobs")

# Default enabled/disabled per source.  Keys must match KNOWN_SOURCES.
_SOURCE_DEFAULTS: dict[str, bool] = {
    "reliefweb": True,
    # UN Careers is disabled by default: its official RSS feed currently
    # returns HTTP 403 and no alternate official interface exists.
    # Re-enable with UN_CAREERS_ENABLED=true if the feed returns.
    "un_careers": False,
    # Jobweb Zambia is approved and enabled by default.  All listings on
    # jobwebzambia.com are Zambia-based so the feed is immediately useful.
    "jobweb": True,
    # Foshizo Jobs is approved and enabled by default.  All listings on
    # jobs.foshizo.com are Zambia-based (HivePress, sitemap-first discovery).
    "foshizo": True,
    # GoZambiaJobs is approved and enabled by default.  robots.txt permits
    # scraping of job pages with Crawl-delay: 1; /rss/ is disallowed.
    "gozambiajobs": True,
}


def _truthy(raw: str | None) -> bool:
    return (raw or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class CollectorConfig:
    """Validated configuration for one collector run."""

    ingest_endpoint: str
    collector_api_key: str
    source_toggles: dict[str, bool] = field(default_factory=dict)
    sources_filter: list[str] = field(default_factory=list)  # empty = all enabled
    max_batch: int = DEFAULT_MAX_BATCH
    timeout: float = DEFAULT_TIMEOUT
    max_retries: int = DEFAULT_MAX_RETRIES
    user_agent: str = USER_AGENT
    # Jobweb Zambia has no declared crawl-delay; 0.5 s is a polite default.
    jobweb_request_delay: float = 0.5
    # Foshizo Jobs: 1.0 s conservative default (Cloudflare-fronted; no declared delay).
    foshizo_request_delay: float = 1.0
    foshizo_max_detail_pages: int = 100
    # GoZambiaJobs: 1.0 s (robots.txt declares Crawl-delay: 1).
    gozambiajobs_request_delay: float = 1.0
    gozambiajobs_max_detail_pages: int = 100

    @property
    def ingest_url(self) -> str:
        """Full ingest URL.

        ``INGEST_ENDPOINT`` may be the deployment origin (recommended) or
        already point at the collector route.  We accept both.
        """
        endpoint = self.ingest_endpoint.rstrip("/")
        if endpoint.endswith(INGEST_JOBS_PATH):
            return endpoint
        return endpoint + INGEST_JOBS_PATH

    def is_source_enabled(self, name: str) -> bool:
        if self.sources_filter and name not in self.sources_filter:
            return False
        return self.source_toggles.get(name, False)

    def enabled_source_names(self) -> list[str]:
        return [n for n in KNOWN_SOURCES if self.is_source_enabled(n)]


def load_config(env: dict[str, str] | None = None) -> CollectorConfig:
    """Load and validate configuration from the environment.

    Raises ``ConfigError`` with a clear, secret-free message when the
    endpoint or key is missing, or when no source would run.
    """
    e = dict(os.environ if env is None else env)

    ingest_endpoint = e.get("INGEST_ENDPOINT", "").strip()
    if not ingest_endpoint:
        raise ConfigError(
            "INGEST_ENDPOINT is not set. Provide the backend deployment "
            "origin, e.g. https://<your-deployment>.vercel.app"
        )
    if not ingest_endpoint.startswith(("http://", "https://")):
        raise ConfigError(
            "INGEST_ENDPOINT must be an absolute http(s) URL (got a value "
            "that does not start with http:// or https://)."
        )

    collector_api_key = e.get("COLLECTOR_API_KEY", "").strip()
    if not collector_api_key:
        raise ConfigError(
            "COLLECTOR_API_KEY is not set. Ask the backend operator for the "
            "X-Collector-Key value and configure it as a GitHub secret."
        )

    # Data-driven toggles: derived from KNOWN_SOURCES so that adding a
    # new entry to KNOWN_SOURCES automatically creates its toggle.
    # Each source reads env var <SOURCENAME_UPPER>_ENABLED; the default
    # comes from _SOURCE_DEFAULTS.
    toggles: dict[str, bool] = {}
    for src in KNOWN_SOURCES:
        env_var = f"{src.upper()}_ENABLED"
        default_str = "true" if _SOURCE_DEFAULTS.get(src, False) else "false"
        toggles[src] = _truthy(e.get(env_var, default_str))

    raw_filter = e.get("SOURCES", "").strip()
    sources_filter: list[str] = []
    if raw_filter:
        sources_filter = [s.strip().lower() for s in raw_filter.split(",") if s.strip()]
        unknown = [s for s in sources_filter if s not in KNOWN_SOURCES]
        if unknown:
            raise ConfigError(
                f"Unknown source(s) in SOURCES: {', '.join(unknown)}. "
                f"Known sources: {', '.join(KNOWN_SOURCES)}."
            )

    config = CollectorConfig(
        ingest_endpoint=ingest_endpoint,
        collector_api_key=collector_api_key,
        source_toggles=toggles,
        sources_filter=sources_filter,
        max_batch=int(e.get("MAX_BATCH", str(DEFAULT_MAX_BATCH))),
        timeout=float(e.get("HTTP_TIMEOUT", str(DEFAULT_TIMEOUT))),
        max_retries=int(e.get("HTTP_MAX_RETRIES", str(DEFAULT_MAX_RETRIES))),
        jobweb_request_delay=float(e.get("JOBWEB_REQUEST_DELAY", "0.5")),
        foshizo_request_delay=float(e.get("FOSHIZO_REQUEST_DELAY", "1.0")),
        foshizo_max_detail_pages=int(e.get("FOSHIZO_MAX_DETAIL_PAGES", "100")),
        gozambiajobs_request_delay=float(e.get("GOZAMBIAJOBS_REQUEST_DELAY", "1.0")),
        gozambiajobs_max_detail_pages=int(e.get("GOZAMBIAJOBS_MAX_DETAIL_PAGES", "100")),
    )

    if not config.enabled_source_names():
        toggle_hints = ", ".join(
            f"{s.upper()}_ENABLED=true" for s in KNOWN_SOURCES
        )
        raise ConfigError(
            f"No source is enabled. Set one of ({toggle_hints}) "
            "or check the SOURCES filter."
        )
    return config
