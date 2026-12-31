"""The sec-ace grader's `chunk = 0` filter removal (benchmarks/sec-ace/chunk_filter.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "benchmarks" / "sec-ace" / "chunk_filter.py"
_spec = importlib.util.spec_from_file_location("sec_ace_chunk_filter", _PATH)
chunk_filter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chunk_filter)


@pytest.mark.parametrize(("query", "expected"), [
    # First of several conditions.
    ("SELECT host FROM logs WHERE chunk = 0 AND user = 'x'",
     "SELECT host FROM logs WHERE user = 'x'"),
    # Last of several conditions.
    ("SELECT host FROM logs WHERE user = 'x' AND chunk = 0 GROUP BY host",
     "SELECT host FROM logs WHERE user = 'x' GROUP BY host"),
    # The only condition: the WHERE goes too.
    ("SELECT host FROM logs WHERE chunk = 0 ORDER BY host",
     "SELECT host FROM logs ORDER BY host"),
    # In its own parentheses, which go with it.
    ("SELECT host FROM logs WHERE (chunk = 0) AND user = 'x'",
     "SELECT host FROM logs WHERE user = 'x'"),
    ("SELECT host FROM logs WHERE user = 'x' AND ( chunk = 0 )",
     "SELECT host FROM logs WHERE user = 'x'"),
    ("SELECT host FROM logs WHERE (chunk = 0)",
     "SELECT host FROM logs"),
    # Inside a group with other conditions: the group's parentheses stay.
    ("SELECT host FROM logs WHERE (chunk = 0 AND user = 'x') OR host = 'y'",
     "SELECT host FROM logs WHERE (user = 'x') OR host = 'y'"),
    ("SELECT host FROM logs WHERE (user = 'x' AND chunk = 0)",
     "SELECT host FROM logs WHERE (user = 'x')"),
    # Qualified, quoted and lower-case forms.
    ('select host from logs l where l."chunk" = 0 and user = \'x\'',
     "select host from logs l where user = 'x'"),
])
def test_without_chunk_takes_the_filter_out(query, expected):
    assert chunk_filter.without_chunk(query) == expected


@pytest.mark.parametrize("query", [
    "SELECT host FROM logs WHERE user = 'x'",
    "SELECT host FROM logs WHERE chunk = 01",
    "SELECT host FROM logs WHERE chunk_id = 0 AND user = 'x'",
    "SELECT host FROM logs WHERE chunk = 1 AND user = 'x'",
])
def test_without_chunk_leaves_other_queries_alone(query):
    assert chunk_filter.without_chunk(query) == query
