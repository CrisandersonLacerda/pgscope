"""Formatting helpers."""

from __future__ import annotations

import pytest

from pgscope.util import human_bytes, human_ms, human_seconds, percent, qualified, shorten_sql


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "-"),
        (0, "0 B"),
        (512, "512 B"),
        (1024, "1.0 kB"),
        (1536, "1.5 kB"),
        (1024**2, "1.0 MB"),
        (1024**3, "1.0 GB"),
        (1024**4, "1.0 TB"),
        (-2048, "-2.0 kB"),
    ],
)
def test_human_bytes(value: int | None, expected: str) -> None:
    assert human_bytes(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "-"),
        (0, "0s"),
        (45, "45s"),
        (60, "1m00s"),
        (3599, "59m59s"),
        (3600, "1h00m"),
        (90000, "1d01h"),
    ],
)
def test_human_seconds(value: int | None, expected: str) -> None:
    assert human_seconds(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "-"), (12.34, "12.3 ms"), (999.9, "999.9 ms"), (1500, "1s"), (65000, "1m05s")],
)
def test_human_ms(value: float | None, expected: str) -> None:
    assert human_ms(value) == expected


@pytest.mark.parametrize(
    ("value", "digits", "expected"),
    [(None, 1, "-"), (0.5, 1, "50.0%"), (0.9876, 2, "98.76%"), (1.0, 0, "100%")],
)
def test_percent(value: float | None, digits: int, expected: str) -> None:
    assert percent(value, digits) == expected


class TestShortenSql:
    def test_collapses_whitespace(self) -> None:
        assert shorten_sql("SELECT\n  a,\n  b\nFROM t") == "SELECT a, b FROM t"

    def test_truncates_with_an_ellipsis(self) -> None:
        result = shorten_sql("SELECT " + "x" * 300, limit=40)
        assert len(result) == 40
        assert result.endswith("...")

    def test_keeps_short_statements_intact(self) -> None:
        assert shorten_sql("SELECT 1") == "SELECT 1"

    def test_handles_none_and_empty(self) -> None:
        assert shorten_sql(None) == ""
        assert shorten_sql("") == ""


class TestQualified:
    def test_drops_a_redundant_public_prefix(self) -> None:
        assert qualified("public", "orders") == "orders"

    def test_keeps_other_schemas(self) -> None:
        assert qualified("5093", "fiscalsaida") == "5093.fiscalsaida"

    def test_tolerates_a_missing_schema(self) -> None:
        assert qualified(None, "orders") == "orders"
