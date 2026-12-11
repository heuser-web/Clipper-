"""Pull the JSON that Next.js (app router) embeds in server-rendered pages.

Both marketplaces render their campaign lists on the server and ship the data to the browser as
`self.__next_f.push([1, "<escaped chunk>"])` script tags. Joined and unescaped, the chunks form
a "flight" stream of rows `<hex id>:<payload>`, where most payloads are JSON. We decode every
JSON row and walk the trees, so nothing depends on the (undocumented) page structure beyond the
field names we read.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Iterator

_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', re.S)
# A row starts at a line boundary with a hex id and a colon. Rows with a letter tag
# (I = module import, T = raw text, HL = hint, ...) are not JSON and are skipped.
_ROW = re.compile(r"(?:^|\n)[0-9a-f]+:(?=[\[{\"])")
_DECODER = json.JSONDecoder()


def flight_payload(html: str) -> str:
    """Concatenated, unescaped flight chunks. Empty string if the page has none."""
    out = []
    for raw in _CHUNK.findall(html):
        try:
            out.append(json.loads(f'"{raw}"'))
        except json.JSONDecodeError:
            continue
    return "".join(out)


_ROW_HEAD = re.compile(rb"([0-9a-f]*):([A-Z]*)")


def flight_values(payload: str) -> list[object]:
    """Every JSON value in the flight stream.

    Rows are `<hex id>:<tag><data>`. Most end with a newline; `T` rows are `T<hex byte
    length>,<text>` with no terminator, so the next row can start mid-line. We walk the stream
    in order (on bytes, since T lengths count UTF-8 bytes). If the format ever surprises us, the
    rest of the stream is scanned for line-start rows instead.
    """
    data = payload.encode("utf-8")
    values: list[object] = []
    pos, n = 0, len(data)
    while pos < n:
        if data[pos : pos + 1] == b"\n":
            pos += 1
            continue
        m = _ROW_HEAD.match(data, pos)
        if not m or not (m.group(1) or m.group(2)):  # hint rows (`:HL[...]`) have a tag but no id
            return values + _scan_rows(data[pos:].decode("utf-8", "replace"))
        tag = m.group(2)
        if tag == b"T":
            comma = data.find(b",", m.end())
            try:
                length = int(data[m.end() : comma], 16)
            except ValueError:
                return values + _scan_rows(data[pos:].decode("utf-8", "replace"))
            pos = comma + 1 + length
            continue
        end = data.find(b"\n", m.end())
        end = n if end < 0 else end
        if not tag:
            with contextlib.suppress(json.JSONDecodeError, UnicodeDecodeError):
                values.append(unescape(json.loads(data[m.end() : end])))
        pos = end + 1
    return values


def unescape(value: object) -> object:
    """Undo flight's string escaping: a literal string starting with "$" is sent as "$$...".

    (Other "$" strings - "$L6", "$undefined", "$42:props:..." - are references and stay as-is.)
    """
    if isinstance(value, str):
        return value[1:] if value.startswith("$$") else value
    if isinstance(value, list):
        return [unescape(v) for v in value]
    if isinstance(value, dict):
        return {k: unescape(v) for k, v in value.items()}
    return value


def _scan_rows(payload: str) -> list[object]:
    values = []
    for m in _ROW.finditer(payload):
        try:
            value, _ = _DECODER.raw_decode(payload, m.end())
        except json.JSONDecodeError:
            continue
        values.append(unescape(value))
    return values


def walk_dicts(value: object) -> Iterator[dict]:
    """Depth-first over every dict inside `value` (iterative: payloads nest deeply)."""
    stack = [value]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            yield v
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)


def page_dicts(html: str) -> Iterator[dict]:
    for value in flight_values(flight_payload(html)):
        yield from walk_dicts(value)


def dehydrated_queries(html: str) -> dict[str, object]:
    """TanStack Query cache the page was rendered with: {queryHash: state.data}.

    queryHash is the JSON-encoded key (e.g. '["campaigns","detail","<id>"]'). We key on it rather
    than queryKey because flight sometimes replaces a repeated queryKey with a "$ref" string.
    """
    out: dict[str, object] = {}
    for d in page_dicts(html):
        h = d.get("queryHash")
        if isinstance(h, str) and isinstance(d.get("state"), dict) and "data" in d["state"]:
            out[h] = d["state"]["data"]
    return out


def find_query(queries: dict[str, object], *prefix: str) -> object | None:
    """First cached query whose key starts with `prefix`, e.g. ("campaigns", "discover-card")."""
    want = json.dumps(list(prefix), separators=(",", ":"))[:-1]  # '["campaigns","discover-card"'
    for key, data in queries.items():
        if key.startswith(want):
            return data
    return None
