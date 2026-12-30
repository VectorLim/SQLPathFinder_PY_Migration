"""SQLite scalar functions for exported computed expressions."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
from pathlib import Path


def json_pair(key: object, value: object) -> str:
    """Serialize a JSON member without surrounding object braces."""
    return f"{json.dumps(key)}:{json.dumps(value)}"


def regex_search(pattern: str, value: str, flags: int) -> str | None:
    """Return the first matching substring or SQL NULL."""
    if not pattern:
        return value
    if int(flags) not in (0, re.I):
        raise ValueError("SPFRegexSearch expects flag 0 or 2")
    match = re.search(pattern, value, int(flags))
    return match.group() if match else None


def regex_replace(pattern: str, value: str, replacement: str, count: int, flags: int) -> str:
    """Replace up to count matches, with zero selecting all matches."""
    if not pattern:
        return value
    return re.sub(pattern, replacement, value, count=count, flags=flags)


def prep_like(value: str | None) -> str | None:
    """Append a prefix wildcard unless the value already has an unescaped wildcard."""
    if not isinstance(value, str) or re.search(r"(?<!\\)[%_]", value):
        return value
    return value + "%"


def register_expressions(conn: sqlite3.Connection) -> None:
    """Expose the scalar expression functions to this query only."""
    conn.create_function("JsonValue", 1, json.dumps)
    conn.create_function("JsonKeyValPair", 2, json_pair)
    conn.create_function("SPFRegexSearch", 3, regex_search)
    conn.create_function("SPFRegexReplace", 5, regex_replace)
    conn.create_function("SPFPrepLikeValue", 1, prep_like)


def register_lob(conn: sqlite3.Connection, *, work: Path) -> None:
    """Allow base64 exports only within the current run directory."""

    def write_lob(encoded: str, filename: str) -> str:
        """Return the requested name on success or a failure string like the source utility."""
        try:
            target = (work / filename.replace("\\", "/")).resolve()
            target.relative_to(work.resolve())
            target.write_bytes(base64.b64decode(encoded))
        except (OSError, TypeError, ValueError) as exc:
            return f"Fail : '{filename}' -- Error : {exc}"
        return filename

    conn.create_function("SPFWriteLOBToFile", 2, write_lob)
