"""Threshold loading and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from pgscope.config import DEFAULT_THRESHOLDS, Thresholds


class TestMerge:
    def test_overrides_only_the_given_keys(self) -> None:
        merged = DEFAULT_THRESHOLDS.merge({"long_query_seconds": 900})
        assert merged.long_query_seconds == 900
        assert merged.dead_tuple_ratio_warn == DEFAULT_THRESHOLDS.dead_tuple_ratio_warn

    def test_does_not_mutate_the_original(self) -> None:
        before = DEFAULT_THRESHOLDS.long_query_seconds
        DEFAULT_THRESHOLDS.merge({"long_query_seconds": 1})
        assert DEFAULT_THRESHOLDS.long_query_seconds == before

    def test_accepts_an_int_for_a_float_threshold(self) -> None:
        assert DEFAULT_THRESHOLDS.merge({"cache_hit_ratio_warn": 1}).cache_hit_ratio_warn == 1.0

    def test_rejects_unknown_keys(self) -> None:
        with pytest.raises(ValueError, match="unknown threshold 'nope'"):
            DEFAULT_THRESHOLDS.merge({"nope": 1})

    def test_rejects_a_float_where_an_int_is_expected(self) -> None:
        with pytest.raises(ValueError, match="expects int"):
            DEFAULT_THRESHOLDS.merge({"long_query_seconds": 1.5})

    def test_rejects_bools_which_python_would_accept_as_ints(self) -> None:
        with pytest.raises(ValueError, match="expects a number"):
            DEFAULT_THRESHOLDS.merge({"long_query_seconds": True})

    def test_rejects_a_string(self) -> None:
        with pytest.raises(ValueError, match="expects int"):
            DEFAULT_THRESHOLDS.merge({"top_queries_limit": "10"})


class TestFromToml:
    def test_reads_the_thresholds_table(self, tmp_path: Path) -> None:
        path = tmp_path / "pgscope.toml"
        path.write_text(
            "[thresholds]\nlong_query_seconds = 30\ncache_hit_ratio_warn = 0.99\n",
            encoding="utf-8",
        )
        loaded = Thresholds.from_toml(path)
        assert loaded.long_query_seconds == 30
        assert loaded.cache_hit_ratio_warn == pytest.approx(0.99)

    def test_missing_table_yields_defaults(self, tmp_path: Path) -> None:
        path = tmp_path / "empty.toml"
        path.write_text("[other]\nx = 1\n", encoding="utf-8")
        assert Thresholds.from_toml(path) == DEFAULT_THRESHOLDS

    def test_reports_a_bad_key_from_file(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.toml"
        path.write_text("[thresholds]\nwrong_name = 1\n", encoding="utf-8")
        with pytest.raises(ValueError, match="unknown threshold"):
            Thresholds.from_toml(path)

    def test_missing_file_raises_os_error(self, tmp_path: Path) -> None:
        with pytest.raises(OSError):
            Thresholds.from_toml(tmp_path / "absent.toml")
