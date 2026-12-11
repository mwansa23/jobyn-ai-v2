"""Tests for the unified SourceSpec registry (Phase 1B)."""

from __future__ import annotations

from collector.config import KNOWN_SOURCES
from collector.sources import REGISTRY, SourceSpec, build_sources


class TestRegistryStructure:
    def test_all_known_sources_in_registry(self):
        for name in KNOWN_SOURCES:
            assert name in REGISTRY, f"Source '{name}' missing from REGISTRY"

    def test_all_registry_entries_are_source_spec(self):
        for name, spec in REGISTRY.items():
            assert isinstance(spec, SourceSpec), (
                f"REGISTRY['{name}'] is not a SourceSpec"
            )

    def test_all_registered_sources_have_normalizer(self):
        for name, spec in REGISTRY.items():
            assert spec.normalizer_fn is not None, (
                f"Source '{name}' has no normalizer_fn"
            )
            assert callable(spec.normalizer_fn), (
                f"Source '{name}' normalizer_fn is not callable"
            )

    def test_all_registered_sources_have_source_class(self):
        for name, spec in REGISTRY.items():
            assert spec.source_class is not None, (
                f"Source '{name}' has no source_class"
            )

    def test_spec_name_matches_key(self):
        for key, spec in REGISTRY.items():
            assert spec.name == key, (
                f"SourceSpec name '{spec.name}' does not match key '{key}'"
            )

    def test_reliefweb_default_enabled(self):
        assert REGISTRY["reliefweb"].default_enabled is True

    def test_un_careers_default_disabled(self):
        assert REGISTRY["un_careers"].default_enabled is False


class TestBuildSources:
    def test_returns_list(self):
        sources = build_sources()
        assert isinstance(sources, list)

    def test_count_matches_known_sources(self):
        sources = build_sources()
        assert len(sources) == len(KNOWN_SOURCES)

    def test_source_names_match_known_sources(self):
        sources = build_sources()
        names = {s.name for s in sources}
        assert names == set(KNOWN_SOURCES)

    def test_sources_are_distinct_instances(self):
        sources_a = build_sources()
        sources_b = build_sources()
        for a, b in zip(sources_a, sources_b, strict=True):
            assert a is not b


class TestSourceSpecRequestDelay:
    def test_default_delay_is_zero(self):
        spec = SourceSpec(
            name="test",
            source_class=object,
            normalizer_fn=lambda x: None,
        )
        assert spec.request_delay == 0.0

    def test_custom_delay_stored(self):
        spec = SourceSpec(
            name="slow_source",
            source_class=object,
            normalizer_fn=lambda x: None,
            request_delay=2.5,
        )
        assert spec.request_delay == 2.5


class TestNormalizerLookup:
    def test_reliefweb_normalizer_callable(self):
        from collector.normalize import normalize_reliefweb
        assert REGISTRY["reliefweb"].normalizer_fn is normalize_reliefweb

    def test_un_careers_normalizer_callable(self):
        from collector.normalize import normalize_un_careers
        assert REGISTRY["un_careers"].normalizer_fn is normalize_un_careers

    def test_normalizer_returns_none_on_empty_input(self):
        for name, spec in REGISTRY.items():
            # An empty dict should not raise; return value may be None.
            result = spec.normalizer_fn({})
            assert result is None, (
                f"Normalizer for '{name}' should return None for empty input"
            )
