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
        assert config.enabled_source_names() == ["reliefweb", "un_careers"]
        assert config.max_batch == 200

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
        env = dict(BASE_ENV, RELIEFWEB_ENABLED="false", UN_CAREERS_ENABLED="false")
        with pytest.raises(ConfigError, match="No source is enabled"):
            load_config(env)

    def test_sources_filter(self):
        env = dict(BASE_ENV, SOURCES="reliefweb")
        assert load_config(env).enabled_source_names() == ["reliefweb"]

    def test_sources_filter_unknown(self):
        env = dict(BASE_ENV, SOURCES="gov_pdf")
        with pytest.raises(ConfigError, match="Unknown source"):
            load_config(env)
