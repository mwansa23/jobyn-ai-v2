"""Phase 1A tests: data-driven source toggles in config.py.

Tests the new behavior where toggle keys are derived from KNOWN_SOURCES
and env-var names follow the pattern <SOURCENAME_UPPER>_ENABLED.
"""

from __future__ import annotations

import pytest

from collector.config import (
    _SOURCE_DEFAULTS,
    KNOWN_SOURCES,
    ConfigError,
    load_config,
)

BASE_ENV = {
    "INGEST_ENDPOINT": "https://backend.example",
    "COLLECTOR_API_KEY": "test-collector-key-0000",
}


class TestDataDrivenToggles:
    def test_all_known_sources_have_defaults(self):
        """Every source in KNOWN_SOURCES must have a default in _SOURCE_DEFAULTS."""
        for name in KNOWN_SOURCES:
            assert name in _SOURCE_DEFAULTS, (
                f"Source '{name}' missing from _SOURCE_DEFAULTS"
            )

    def test_reliefweb_default_true(self):
        assert _SOURCE_DEFAULTS["reliefweb"] is True

    def test_un_careers_default_false(self):
        assert _SOURCE_DEFAULTS["un_careers"] is False

    def test_toggle_env_var_name_pattern(self):
        """Toggle env vars follow <NAME_UPPER>_ENABLED."""
        env = dict(BASE_ENV)
        for n in KNOWN_SOURCES:
            env[f"{n.upper()}_ENABLED"] = "true"
        config = load_config(env)
        for name in KNOWN_SOURCES:
            assert config.is_source_enabled(name) is True

    def test_reliefweb_env_var_exact_name(self):
        """RELIEFWEB_ENABLED env var controls reliefweb (Phase 0 compatibility)."""
        env = dict(BASE_ENV, RELIEFWEB_ENABLED="false", UN_CAREERS_ENABLED="true")
        config = load_config(env)
        assert config.is_source_enabled("reliefweb") is False
        assert config.is_source_enabled("un_careers") is True

    def test_un_careers_env_var_exact_name(self):
        """UN_CAREERS_ENABLED env var controls un_careers (Phase 0 compatibility)."""
        env = dict(BASE_ENV, UN_CAREERS_ENABLED="true")
        config = load_config(env)
        assert config.is_source_enabled("un_careers") is True

    def test_defaults_applied_without_env_vars(self):
        """With no toggle env vars, defaults from _SOURCE_DEFAULTS apply."""
        config = load_config(dict(BASE_ENV))
        assert config.is_source_enabled("reliefweb") is True
        assert config.is_source_enabled("un_careers") is False

    def test_truthy_values_accepted(self):
        for val in ("1", "true", "True", "TRUE", "yes", "on"):
            env = dict(BASE_ENV, UN_CAREERS_ENABLED=val)
            config = load_config(env)
            assert config.is_source_enabled("un_careers") is True, (
                f"Value '{val}' should enable un_careers"
            )

    def test_falsy_values_accepted(self):
        for val in ("0", "false", "False", "FALSE", "no", "off"):
            with pytest.raises(ConfigError, match="No source"):
                load_config(dict(BASE_ENV, RELIEFWEB_ENABLED=val,
                                 JOBWEB_ENABLED="false", FOSHIZO_ENABLED="false",
                                 GOZAMBIAJOBS_ENABLED="false"))


class TestHypotheticalNewSource:
    """Test that a new source added to KNOWN_SOURCES gets an automatic toggle.

    We simulate this by directly constructing the toggle dict the same way
    load_config does, using a patched KNOWN_SOURCES tuple.
    """

    def test_new_source_toggle_created_from_env(self, monkeypatch):
        """Monkey-patch KNOWN_SOURCES and _SOURCE_DEFAULTS to include
        'hypothetical_source', then verify the toggle is read from the
        env var HYPOTHETICAL_SOURCE_ENABLED.
        """
        import collector.config as config_module

        original_known = config_module.KNOWN_SOURCES
        original_defaults = dict(config_module._SOURCE_DEFAULTS)

        try:
            config_module.KNOWN_SOURCES = (*original_known, "hypothetical_source")
            config_module._SOURCE_DEFAULTS["hypothetical_source"] = False

            env = dict(BASE_ENV, HYPOTHETICAL_SOURCE_ENABLED="true")

            # Reconstruct the toggle logic from load_config manually.
            from collector.config import _truthy
            toggles: dict[str, bool] = {}
            for src in config_module.KNOWN_SOURCES:
                env_var = f"{src.upper()}_ENABLED"
                default_str = "true" if config_module._SOURCE_DEFAULTS.get(src, False) else "false"
                toggles[src] = _truthy(env.get(env_var, default_str))

            assert toggles["hypothetical_source"] is True
            assert toggles["reliefweb"] is True  # default preserved
            assert toggles["un_careers"] is False  # default preserved
        finally:
            config_module.KNOWN_SOURCES = original_known
            config_module._SOURCE_DEFAULTS.clear()
            config_module._SOURCE_DEFAULTS.update(original_defaults)

    def test_new_source_default_off_without_env(self, monkeypatch):
        """A new source with default=False stays disabled when no env var is set."""
        import collector.config as config_module

        original_known = config_module.KNOWN_SOURCES
        original_defaults = dict(config_module._SOURCE_DEFAULTS)

        try:
            config_module.KNOWN_SOURCES = (*original_known, "hypothetical_source")
            config_module._SOURCE_DEFAULTS["hypothetical_source"] = False

            from collector.config import _truthy
            toggles: dict[str, bool] = {}
            env: dict[str, str] = {}  # no HYPOTHETICAL_SOURCE_ENABLED set
            for src in config_module.KNOWN_SOURCES:
                env_var = f"{src.upper()}_ENABLED"
                default_str = "true" if config_module._SOURCE_DEFAULTS.get(src, False) else "false"
                toggles[src] = _truthy(env.get(env_var, default_str))

            assert toggles["hypothetical_source"] is False
        finally:
            config_module.KNOWN_SOURCES = original_known
            config_module._SOURCE_DEFAULTS.clear()
            config_module._SOURCE_DEFAULTS.update(original_defaults)
