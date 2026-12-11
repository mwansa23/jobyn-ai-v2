"""Config validation tests (no secrets echoed)."""

from __future__ import annotations

import pytest

from collector.config import ConfigError, load_config

BASE_ENV = {
    "INGEST_ENDPOINT": "https://backend.example",
    "COLLECTOR_API_KEY": "test-collector-key-0000",
}


class TestLoadConfig:
    def test_valid(self):
        config = load_config(dict(BASE_ENV))
        assert config.ingest_url == "https://backend.example/api/v1/collector/jobs"
        # UN Careers is disabled by default (feed returns 403).
        # Jobweb, Foshizo, and GoZambiaJobs are enabled by default.
        assert config.enabled_source_names() == [
            "reliefweb", "jobweb", "foshizo", "gozambiajobs",
        ]
        assert config.max_batch == 200

    def test_un_careers_disabled_by_default(self):
        """With no UN_CAREERS_ENABLED set, the source must be off."""
        config = load_config(dict(BASE_ENV))
        assert config.is_source_enabled("un_careers") is False
        assert "un_careers" not in config.enabled_source_names()

    def test_un_careers_reenable_via_env(self):
        """UN_CAREERS_ENABLED=true must restore the source (no code change
        or adapter removal needed to re-enable later)."""
        env = dict(BASE_ENV, UN_CAREERS_ENABLED="true")
        config = load_config(env)
        assert config.is_source_enabled("un_careers") is True
        assert config.enabled_source_names() == [
            "reliefweb", "un_careers", "jobweb", "foshizo", "gozambiajobs",
        ]

    def test_un_careers_explicit_false_stays_disabled(self):
        env = dict(BASE_ENV, UN_CAREERS_ENABLED="false")
        config = load_config(env)
        assert config.is_source_enabled("un_careers") is False

    def test_un_careers_not_initialized_when_disabled(self):
        """The main loop skips disabled sources: a disabled source is
        never fetched. main.build/selection is driven by
        enabled_source_names(), so simulate the selection here."""
        env = dict(BASE_ENV, UN_CAREERS_ENABLED="false")
        config = load_config(env)
        from collector.sources import build_sources

        selected = [
            s for s in build_sources() if s.is_enabled(config)
        ]
        names = [s.name for s in selected]
        assert "reliefweb" in names
        assert "jobweb" in names
        assert "un_careers" not in names

    def test_reliefweb_disabled_raises_when_only_source(self):
        """Disabling all default-enabled sources must raise ConfigError."""
        env = dict(BASE_ENV, RELIEFWEB_ENABLED="false", JOBWEB_ENABLED="false",
                   FOSHIZO_ENABLED="false", GOZAMBIAJOBS_ENABLED="false")
        with pytest.raises(ConfigError, match="No source is enabled"):
            load_config(env)

    def test_missing_endpoint(self):
        env = dict(BASE_ENV)
        del env["INGEST_ENDPOINT"]
        with pytest.raises(ConfigError, match="INGEST_ENDPOINT is not set"):
            load_config(env)

    def test_missing_key(self):
        env = dict(BASE_ENV)
        del env["COLLECTOR_API_KEY"]
        with pytest.raises(ConfigError, match="COLLECTOR_API_KEY is not set"):
            load_config(env)
        # The error must not echo a key value (there is none, but also
        # never include the endpoint secret-ish value in the key error).
        env["COLLECTOR_API_KEY"] = ""
        with pytest.raises(ConfigError) as excinfo:
            load_config(env)
        assert "test-collector-key" not in str(excinfo.value)

    def test_relative_endpoint_rejected(self):
        env = dict(BASE_ENV, INGEST_ENDPOINT="backend.example")
        with pytest.raises(ConfigError, match="absolute http"):
            load_config(env)

    def test_no_sources_enabled(self):
        env = dict(
            BASE_ENV,
            RELIEFWEB_ENABLED="false",
            UN_CAREERS_ENABLED="false",
            JOBWEB_ENABLED="false",
            FOSHIZO_ENABLED="false",
            GOZAMBIAJOBS_ENABLED="false",
        )
        with pytest.raises(ConfigError, match="No source is enabled"):
            load_config(env)

    def test_no_sources_enabled_reliefweb_only(self):
        """Disabling reliefweb, jobweb, foshizo and gozambiajobs (all default-enabled) with
        un_careers off by default leaves no enabled source."""
        env = dict(BASE_ENV, RELIEFWEB_ENABLED="false", JOBWEB_ENABLED="false",
                   FOSHIZO_ENABLED="false", GOZAMBIAJOBS_ENABLED="false")
        with pytest.raises(ConfigError, match="No source is enabled"):
            load_config(env)

    def test_sources_filter(self):
        env = dict(BASE_ENV, SOURCES="reliefweb")
        assert load_config(env).enabled_source_names() == ["reliefweb"]

    def test_sources_filter_unknown(self):
        env = dict(BASE_ENV, SOURCES="gov_pdf")
        with pytest.raises(ConfigError, match="Unknown source"):
            load_config(env)
