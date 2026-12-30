"""Take Infino's `chunk = 0` filter out of a detection query.

Infino stores an event whose text is long as several rows, numbered in a
`chunk` column that Cisco's copy of the events does not have, so a query that
keeps one row per event with `chunk = 0` fails there on the missing column.
"""
import re

_BARE = r'(?:\w+\.)?"?chunk"?\s*=\s*0\b'
# The filter alone, or wrapped in its own parentheses, which go with it.
CHUNK = rf"(?:\(\s*{_BARE}\s*\)|{_BARE})"


def without_chunk(query):
    """The query with its `chunk = 0` filter taken out, and its WHERE if that was all it held."""
    query = re.sub(rf"(?i){CHUNK}\s+AND\s+", "", query)
    query = re.sub(rf"(?i)\s+AND\s+{CHUNK}", "", query)
    return re.sub(rf"(?i)\s+WHERE\s+{CHUNK}", "", query)
