"""Reading gold sets and agent outputs from CSV, Excel, JSON or JSONL uploads.

Column rules (case-insensitive):
  key                      identifies the gold item (company name, query id, clip id...)
  input / input.<field>    what the agent was given
  expected.<field>         gold values (gold uploads)       } unprefixed columns go here
  output.<field>           agent output (output uploads)    } by default
  latency_ms               optional, for output uploads
Dots nest fields: expected.company.linkedin -> {"company": {"linkedin": ...}}.
Cells that look like JSON lists or objects are parsed.
"""

import csv
import io
import json
from typing import Any, Dict, List, Tuple


def _cell(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if s == "":
            return None
        if (s.startswith("[") and s.endswith("]")) or (s.startswith("{") and s.endswith("}")):
            try:
                return json.loads(s)
            except ValueError:
                return s
        return s
    return v


def _set(d: Dict[str, Any], path: str, value: Any) -> None:
    parts = [p for p in path.split(".") if p]
    cur = d
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    if parts:
        cur[parts[-1]] = value


def read_table(filename: str, data: bytes) -> List[Dict[str, Any]]:
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        header = [str(h).strip() if h is not None else "" for h in next(it)]
        rows = []
        for r in it:
            if r is None or all(c is None for c in r):
                continue
            rows.append({header[i]: _cell(c) for i, c in enumerate(r) if i < len(header) and header[i]})
        return rows
    text = data.decode("utf-8-sig")
    if name.endswith(".jsonl"):
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    if name.endswith(".json"):
        obj = json.loads(text)
        if isinstance(obj, dict):
            obj = obj.get("rows") or obj.get("data") or obj.get("items") or []
        return obj
    dialect = "excel-tab" if name.endswith(".tsv") else "excel"
    return [{k.strip(): _cell(v) for k, v in r.items() if k} for r in csv.DictReader(io.StringIO(text), dialect=dialect)]


def _split(row: Dict[str, Any], default_bucket: str) -> Tuple[str, Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """Return key, input, bucket (expected/output) and extras for one row."""
    if any(k in row for k in ("input", "expected", "output")) and not any("." in k for k in row):
        # already nested (JSON upload)
        key = str(row.get("key") or row.get("id") or "")
        return key, row.get("input") or {}, row.get(default_bucket) or {}, {"latency_ms": row.get("latency_ms")}
    key, inp, bucket, extra = "", {}, {}, {}
    for col, val in row.items():
        c = col.strip()
        low = c.lower()
        if low in ("key", "id"):
            key = "" if val is None else str(val)
        elif low == "latency_ms":
            extra["latency_ms"] = val
        elif low == "input":
            inp = val if isinstance(val, dict) else {"text": val}
        elif low.startswith("input."):
            _set(inp, c[6:], val)
        elif low.startswith(default_bucket + "."):
            _set(bucket, c[len(default_bucket) + 1:], val)
        elif low == default_bucket:
            bucket = val if isinstance(val, dict) else {"value": val} if val is not None else {}
        else:
            _set(bucket, c, val)
    return key, inp, bucket, extra


def parse_gold(filename: str, data: bytes) -> List[Dict[str, Any]]:
    items = []
    for row in read_table(filename, data):
        key, inp, exp, _ = _split(row, "expected")
        if key:
            items.append({"key": key, "input": inp, "expected": exp})
    if not items:
        raise ValueError("No rows with a 'key' column were found. Add a column named key that identifies each gold item.")
    return items


def parse_outputs(filename: str, data: bytes) -> List[Dict[str, Any]]:
    out = []
    for row in read_table(filename, data):
        key, inp, output, extra = _split(row, "output")
        if key:
            out.append({"key": key, "input": inp, "output": output, "latency_ms": extra.get("latency_ms")})
    if not out:
        raise ValueError("No rows with a 'key' column were found. Each output row needs the gold item's key.")
    return out


def flat_values(v: Any) -> List[str]:
    """Distinct non-empty values, flattening nested lists (e.g. one list of values per row)."""
    out: List[Any] = []

    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
        elif x is not None and not isinstance(x, dict):
            out.append(x)
    walk(v)
    return unique_values(out)


def discover_columns(doc: Any, limit_rows: int = 500) -> List[Dict[str, Any]]:
    """Columns an evaluator can map to: sheet columns, fields of objects in JSON lists ('filters.*.fid'),
    and plain JSON lists of values. Each: path, label, count of distinct values, a few examples."""
    from .evaluators import get_path
    paths: List[str] = []

    def add(p):
        if p not in paths:
            paths.append(p)

    def scan(obj, prefix, depth):
        if depth > 3:
            return
        if isinstance(obj, list):
            dicts = [x for x in obj[:limit_rows] if isinstance(x, dict)]
            if dicts:
                for d in dicts:
                    for k, v in d.items():
                        p = f"{prefix}*.{k}"
                        if isinstance(v, dict) and len(v) > 8:
                            add(f"{p}.*")  # a lookup map (many keys): one column of all its values
                        elif isinstance(v, dict):
                            scan(v, f"{p}.", depth + 1)
                        elif isinstance(v, list) and any(isinstance(x, dict) for x in v):
                            scan(v, f"{p}.", depth + 1)
                        else:
                            add(p)
            elif obj:
                add(prefix.rstrip("."))
        elif isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, dict) and len(v) > 8 and not any(isinstance(x, (dict, list)) for x in v.values()):
                    add(f"{prefix}{k}.*")
                elif isinstance(v, (list, dict)):
                    scan(v, f"{prefix}{k}.", depth + 1)

    scan(doc, "", 0)
    out = []
    for p in paths:
        vals = flat_values(get_path(doc, p) if p else doc)
        if vals:
            label = p[2:] if p.startswith("*.") else p or "(values)"
            out.append({"path": p, "label": label, "count": len(vals), "examples": vals[:4]})
    return out


def looks_like_rule_sheet(rows: List[Dict[str, Any]]) -> bool:
    cols = {str(k).strip().lower() for r in rows[:5] for k in r}
    return "field" in cols and bool(cols & {"allowed", "pattern", "min", "max", "type", "required"})


def parse_reference(filename: str, data: bytes) -> Tuple[str, Any]:
    """(kind, document) for an uploaded reference file: table (sheet rows), json, or rules (a rule file)."""
    from .evaluators import rules_from_table
    name = filename.lower()
    if name.endswith(".json"):
        doc = json.loads(data.decode("utf-8-sig"))
        kind = "rules" if isinstance(doc, dict) and isinstance(doc.get("fields"), dict) and doc["fields"] else "json"
        return kind, doc
    rows = read_table(filename, data)
    if looks_like_rule_sheet(rows):
        return "rules", {**rules_from_table(rows), "rows": rows}
    return "table", rows


def parse_list_text(text: str) -> List[str]:
    """Values typed or pasted in: one per line (commas also separate when there is a single line)."""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    if len(lines) == 1 and "," in lines[0]:
        lines = [x.strip() for x in lines[0].split(",")]
    return unique_values(lines)


def unique_values(vals) -> List[str]:
    out, seen = [], set()
    for v in vals:
        if v is None or isinstance(v, (dict, list)):
            continue
        s = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out
