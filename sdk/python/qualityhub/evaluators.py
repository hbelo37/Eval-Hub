"""Rule-based evaluator engine.

Pure Python, no third-party imports, so the same file ships inside the Python SDK
and can run evaluators locally inside an agent.

Every evaluator returns an EvalOutcome with:
  value  - the metric value for this run (usually 0-100, or a raw count / ms / error rate)
  status - "pass", "fail", "error", "skipped" (missing gold) or "pending" (needs QC input)
  reason - a short human-readable explanation
Pass/fail is decided by comparing value with the evaluator's target in its direction
("min" means value >= target, "max" means value <= target).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse


class SkipEval(Exception):
    """Raised by an evaluator when it does not apply to this run (e.g. no latency was logged)."""


@dataclass
class EvalOutcome:
    value: Optional[float]
    status: str
    reason: str = ""
    detail: Optional[Dict[str, Any]] = None  # e.g. {tp, fp, fn, tp_items, ...} for precision / recall / F1

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# --------------------------------------------------------------------------- helpers

def get_path(obj: Any, path: Optional[str]) -> Any:
    """Read a dot path such as 'company.linkedin_url' or 'results.0.id'. Empty path = whole object.
    '*' takes every item of a list: 'conditions.*.fid' is the fid of each condition, as a list."""
    if not path:
        return obj
    cur = obj
    parts = path.split(".")
    for i, part in enumerate(parts):
        if cur is None:
            return None
        if isinstance(cur, str):
            try:
                cur = json.loads(cur)
            except (ValueError, TypeError):
                return None
        if part == "*":
            items = cur if isinstance(cur, list) else list(cur.values()) if isinstance(cur, dict) else []
            rest = ".".join(parts[i + 1:])
            out: List[Any] = []
            for x in items:
                v = get_path(x, rest)
                if v is None:
                    continue
                if isinstance(v, list) and "*" in rest:
                    out.extend(v)
                else:
                    out.append(v)
            return out
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


def is_blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and v.strip() == "") or (isinstance(v, (list, dict)) and len(v) == 0)


def to_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def norm_text(v: Any, case_sensitive: bool = False) -> str:
    s = re.sub(r"\s+", " ", to_text(v)).strip()
    return s if case_sensitive else s.lower()


def norm_url(v: Any, mode: str = "url") -> str:
    s = to_text(v).strip().lower()
    if not s:
        return ""
    if "://" not in s:
        s = "http://" + s
    p = urlparse(s)
    host = p.netloc.split("@")[-1].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    if mode == "domain":
        return host
    path = p.path.rstrip("/")
    return host + path


def to_list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, list):  # e.g. conditions.*.vals: one list per condition
                out.extend(to_list(x))
                continue
            if isinstance(x, dict):
                x = x.get("name") or x.get("id") or x.get("title") or json.dumps(x, sort_keys=True)
            out.append(str(x))
        return [x.strip() for x in out if str(x).strip()]
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("["):
            try:
                return to_list(json.loads(s))
            except ValueError:
                pass
        return [x.strip() for x in re.split(r"[,\n;|]", s) if x.strip()]
    return [str(v)]


LABELED = "Label: values (items split by |)"


def labeled_values(v: Any) -> List[str]:
    """The values in text such as 'Seniority Level: VP, Director | Department: Sales (All)': each '|' item without the
    label before its first ': ', split into values like to_list."""
    if isinstance(v, list):
        return [x for item in v for x in labeled_values(item)]
    if v is None:
        return []
    out = []
    for item in re.split(r"\s*\|\s*|\n", str(v)):
        label, sep, vals = item.partition(": ")
        out.extend(to_list(vals if sep else label))
    return out


def items_match(a: str, b: str, mode: str) -> bool:
    a2, b2 = norm_text(a), norm_text(b)
    if mode == "contains":
        return a2 in b2 or b2 in a2
    return a2 == b2


def to_float(v: Any) -> Optional[float]:
    try:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def judge(value: Optional[float], target: Optional[float], direction: str) -> str:
    if value is None:
        return "error"
    if target is None:
        return "pass"
    return "pass" if (value <= target if direction == "max" else value >= target) else "fail"


def word_error_rate(hyp: str, ref: str) -> float:
    r, h = norm_text(ref).split(), norm_text(hyp).split()
    if not r:
        return 0.0 if not h else 100.0
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = d[j]
            d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev = cur
    return 100.0 * d[len(h)] / len(r)


def char_error_rate(hyp: str, ref: str) -> float:
    r, h = norm_text(ref), norm_text(hyp)
    if not r:
        return 0.0 if not h else 100.0
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = d[j]
            d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev = cur
    return 100.0 * d[len(h)] / len(r)


# --------------------------------------------------------------------------- evaluator types
# Each type: label, description, needs_expected, manual, unit, default direction/target,
# params (for the UI form) and fn(out, exp, params, ctx) -> (value, reason)

TYPES: Dict[str, Dict[str, Any]] = {}


def evaluator(name: str, **meta: Any) -> Callable:
    def deco(fn: Callable) -> Callable:
        TYPES[name] = {"name": name, "fn": fn, **meta}
        return fn
    return deco


@evaluator("exact_match", label="Exact match", unit="%", needs_expected=True, direction="min", target=98,
           description="100 when the output equals the gold value after trimming spaces, otherwise 0.",
           params=[{"key": "case_sensitive", "label": "Case sensitive", "type": "bool", "default": False},
                   {"key": "match", "label": "Item match (against a list)", "type": "select", "options": ["exact", "contains"], "default": "exact"}])
def _exact(out, exp, p, ctx):
    ok = norm_text(out, p.get("case_sensitive", False)) == norm_text(exp, p.get("case_sensitive", False))
    return (100.0 if ok else 0.0), ("matches gold" if ok else f"expected '{to_text(exp)[:80]}', got '{to_text(out)[:80]}'")


@evaluator("url_match", label="URL / domain match", unit="%", needs_expected=True, direction="min", target=95,
           description="Compares URLs ignoring http/https, www, trailing slash and query string. Domain mode compares only the host.",
           params=[{"key": "mode", "label": "Compare", "type": "select", "options": ["url", "domain"], "default": "url"}])
def _url(out, exp, p, ctx):
    mode = p.get("mode", "url")
    a, b = norm_url(out, mode), norm_url(exp, mode)
    ok = bool(a) and a == b
    return (100.0 if ok else 0.0), ("matches gold" if ok else f"expected {b or '(blank)'}, got {a or '(blank)'}")


@evaluator("not_blank", label="Field is filled", unit="%", needs_expected=False, direction="min", target=98,
           description="100 when the field exists and is not empty.", params=[])
def _not_blank(out, exp, p, ctx):
    ok = not is_blank(out)
    return (100.0 if ok else 0.0), ("present" if ok else "missing or empty")


@evaluator("required_fields", label="Required fields present", unit="%", needs_expected=False, direction="min", target=98,
           description="Share of the listed fields that exist and are not empty in the output.",
           params=[{"key": "fields", "label": "Fields (comma separated dot paths)", "type": "list", "default": []}])
def _required(out, exp, p, ctx):
    fields = to_list(p.get("fields"))
    if not fields:
        return 100.0, "no fields configured"
    missing = [f for f in fields if is_blank(get_path(out, f))]
    return 100.0 * (len(fields) - len(missing)) / len(fields), ("all present" if not missing else "missing: " + ", ".join(missing))


@evaluator("valid_json", label="Valid JSON", unit="%", needs_expected=False, direction="min", target=99,
           description="100 when the output is a JSON object or array (or a string that parses as one).", params=[])
def _valid_json(out, exp, p, ctx):
    if isinstance(out, (dict, list)):
        return 100.0, "valid"
    try:
        json.loads(to_text(out))
        return 100.0, "valid"
    except ValueError as e:
        return 0.0, f"invalid JSON: {e}"


@evaluator("contains_all", label="Contains keywords", unit="%", needs_expected=False, direction="min", target=100,
           description="Share of the keywords that appear in the output (case-insensitive).",
           params=[{"key": "values", "label": "Keywords", "type": "list", "default": []}])
def _contains(out, exp, p, ctx):
    words = to_list(p.get("values")) or to_list(exp)
    if not words:
        return 100.0, "no keywords configured"
    text = norm_text(out)
    missing = [w for w in words if norm_text(w) not in text]
    return 100.0 * (len(words) - len(missing)) / len(words), ("all found" if not missing else "missing: " + ", ".join(missing))


@evaluator("not_contains", label="Must not contain", unit="%", needs_expected=False, direction="min", target=100,
           description="100 when none of the banned words or patterns appear. Use for PII, secrets or banned terms.",
           params=[{"key": "values", "label": "Banned words", "type": "list", "default": []},
                   {"key": "patterns", "label": "Banned regex patterns", "type": "list", "default": []}])
def _not_contains(out, exp, p, ctx):
    text = to_text(out)
    hits = [w for w in to_list(p.get("values")) if norm_text(w) in norm_text(text)]
    for pat in to_list(p.get("patterns")):
        try:
            if re.search(pat, text):
                hits.append(f"/{pat}/")
        except re.error:
            hits.append(f"bad pattern {pat}")
    return (0.0 if hits else 100.0), ("found: " + ", ".join(hits) if hits else "clean")


@evaluator("regex_match", label="Matches pattern", unit="%", needs_expected=False, direction="min", target=98,
           description="100 when the output matches the regular expression.",
           params=[{"key": "pattern", "label": "Regex", "type": "text", "default": ""},
                   {"key": "full_match", "label": "Whole value must match", "type": "bool", "default": False}])
def _regex(out, exp, p, ctx):
    pat = p.get("pattern") or ""
    try:
        f = re.fullmatch if p.get("full_match") else re.search
        ok = bool(f(pat, to_text(out).strip()))
    except re.error as e:
        raise ValueError(f"bad regex: {e}")
    return (100.0 if ok else 0.0), ("matches" if ok else "does not match")


def confusion(out: Any, exp: Any, match: str = "exact") -> Dict[str, Any]:
    """True positives (agent items that are correct), false positives (agent items that are not) and
    false negatives (correct items the agent missed), with the items themselves."""
    o, g = to_list(out), to_list(exp)
    tp = [x for x in o if any(items_match(x, y, match) for y in g)]
    fp = [x for x in o if x not in tp]
    fn = [y for y in g if not any(items_match(x, y, match) for x in o)]
    return {"tp": len(tp), "fp": len(fp), "fn": len(fn), "tp_items": tp[:10], "fp_items": fp[:10], "fn_items": fn[:10]}


def pooled_value(type_: str, totals: Dict[str, float]) -> Optional[float]:
    """Precision, recall or F1 from TP / FP / FN added up over all cases (pooled), instead of a per-case average."""
    tp, fp, fn = totals.get("tp", 0), totals.get("fp", 0), totals.get("fn", 0)
    if type_ == "list_precision":
        return 100.0 * tp / (tp + fp) if tp + fp else None
    if type_ == "list_recall":
        return 100.0 * tp / (tp + fn) if tp + fn else None
    if type_ == "list_f1":
        return 100.0 * 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None
    return None


POOLABLE = {"list_precision", "list_recall", "list_f1"}
MATCH_PARAM = [{"key": "match", "label": "Item match", "type": "select", "options": ["exact", "contains"], "default": "exact"}]


@evaluator("list_precision", label="Precision", unit="%", needs_expected=True, direction="min", target=80,
           description="Of what the agent returned, how much is correct: TP / (TP + FP).", params=MATCH_PARAM)
def _precision(out, exp, p, ctx):
    c = confusion(out, exp, p.get("match", "exact"))
    if not c["tp"] + c["fp"]:
        return 0.0, "the agent returned nothing", c
    return 100.0 * c["tp"] / (c["tp"] + c["fp"]), f"{c['tp']} of {c['tp'] + c['fp']} returned are correct" + \
        (f"; wrong: {', '.join(map(str, c['fp_items'][:5]))}" if c["fp"] else ""), c


@evaluator("list_recall", label="Recall", unit="%", needs_expected=True, direction="min", target=75,
           description="Of what is correct, how much the agent found: TP / (TP + FN).", params=MATCH_PARAM)
def _recall(out, exp, p, ctx):
    c = confusion(out, exp, p.get("match", "exact"))
    if not c["tp"] + c["fn"]:
        return 100.0, "nothing to find", c
    return 100.0 * c["tp"] / (c["tp"] + c["fn"]), f"found {c['tp']} of {c['tp'] + c['fn']}" + \
        (f"; missed: {', '.join(map(str, c['fn_items'][:5]))}" if c["fn"] else ""), c


@evaluator("list_f1", label="F1 score", unit="%", needs_expected=True, direction="min", target=80,
           description="Balance of precision and recall: 2·TP / (2·TP + FP + FN).", params=MATCH_PARAM)
def _f1(out, exp, p, ctx):
    c = confusion(out, exp, p.get("match", "exact"))
    d = 2 * c["tp"] + c["fp"] + c["fn"]
    if not d:
        return 100.0, "nothing to compare", c
    return 100.0 * 2 * c["tp"] / d, f"TP {c['tp']}, FP {c['fp']}, FN {c['fn']}", c


@evaluator("numeric_tolerance", label="Number within tolerance", unit="%", needs_expected=True, direction="min", target=95,
           description="100 when the number is within the tolerance of the gold number.",
           params=[{"key": "tolerance", "label": "Absolute tolerance", "type": "number", "default": 0},
                   {"key": "tolerance_pct", "label": "Percent tolerance", "type": "number", "default": 0}])
def _numeric(out, exp, p, ctx):
    a, b = to_float(out), to_float(exp)
    if a is None or b is None:
        return 0.0, "not a number"
    tol = max(float(p.get("tolerance") or 0), abs(b) * float(p.get("tolerance_pct") or 0) / 100)
    ok = abs(a - b) <= tol
    return (100.0 if ok else 0.0), f"{a} vs gold {b}"


@evaluator("length_range", label="Length in range", unit="%", needs_expected=False, direction="min", target=95,
           description="100 when the text length (characters) or list size is between min and max.",
           params=[{"key": "min", "label": "Min", "type": "number", "default": 1},
                   {"key": "max", "label": "Max", "type": "number", "default": 5000}])
def _length(out, exp, p, ctx):
    n = len(out) if isinstance(out, list) else len(to_text(out))
    lo, hi = float(p.get("min") or 0), float(p.get("max") or 1e12)
    ok = lo <= n <= hi
    return (100.0 if ok else 0.0), f"length {n}"


@evaluator("item_count", label="Item count", unit="count", needs_expected=False, direction="min", target=1,
           description="Number of items in a list field, e.g. offerings returned.", params=[])
def _count(out, exp, p, ctx):
    return float(len(to_list(out))), f"{len(to_list(out))} items"


@evaluator("latency", label="Latency", unit="ms", needs_expected=False, direction="max", target=3000,
           description="The run's latency in milliseconds, as logged by the SDK or the upload.", params=[])
def _latency(out, exp, p, ctx):
    ms = to_float((ctx or {}).get("latency_ms"))
    if ms is None:
        raise SkipEval("no latency logged for this run")
    return ms, f"{ms:.0f} ms"


@evaluator("word_error_rate", label="Word error rate", unit="%", needs_expected=True, direction="max", target=8,
           description="Speech to text: word edits needed to turn the transcript into the gold transcript, per gold word.", params=[])
def _wer(out, exp, p, ctx):
    v = word_error_rate(to_text(out), to_text(exp))
    return v, f"WER {v:.1f}%"


@evaluator("char_error_rate", label="Character error rate", unit="%", needs_expected=True, direction="max", target=5,
           description="Speech to text: character edits per gold character.", params=[])
def _cer(out, exp, p, ctx):
    v = char_error_rate(to_text(out), to_text(exp))
    return v, f"CER {v:.1f}%"


@evaluator("hit_at_k", label="Hit at K", unit="%", needs_expected=True, direction="min", target=80,
           description="Search: 100 when any gold result appears in the top K results.",
           params=[{"key": "k", "label": "K", "type": "number", "default": 1},
                   {"key": "match", "label": "Item match", "type": "select", "options": ["exact", "contains"], "default": "exact"}])
def _hit(out, exp, p, ctx):
    k = int(p.get("k") or 1)
    o, g = to_list(out)[:k], to_list(exp)
    ok = any(items_match(x, y, p.get("match", "exact")) for x in o for y in g)
    return (100.0 if ok else 0.0), ("gold in top %d" % k if ok else "gold not in top %d" % k)


@evaluator("reciprocal_rank", label="Reciprocal rank", unit="%", needs_expected=True, direction="min", target=70,
           description="Search: 100 divided by the position of the first gold result (0 if absent).",
           params=[{"key": "match", "label": "Item match", "type": "select", "options": ["exact", "contains"], "default": "exact"}])
def _rr(out, exp, p, ctx):
    o, g = to_list(out), to_list(exp)
    for i, x in enumerate(o, 1):
        if any(items_match(x, y, p.get("match", "exact")) for y in g):
            return 100.0 / i, f"first gold result at position {i}"
    return 0.0, "no gold result returned"


def _expand(obj: Any, parts: List[str], label: str, parent: Any):
    """Yield (value, the dict holding it, label) for a dot path that may contain '*' (every item of a list)."""
    if not parts:
        yield obj, parent, label
        return
    head, rest = parts[0], parts[1:]
    if head == "*":
        for i, x in enumerate(obj if isinstance(obj, list) else [], 1):
            yield from _expand(x, rest, f"{label}[{i}]", parent)
        return
    if isinstance(obj, dict):
        yield from _expand(obj.get(head), rest, f"{label}.{head}" if label else head, obj)


def _same(a: Any, b: Any) -> bool:
    return a == b and type(a) is type(b) if isinstance(a, bool) or isinstance(b, bool) else a == b or str(a) == str(b)


def _apply_rule(v: Any, rule: Any, item: Any, rules: Dict[str, Any], label: str) -> Optional[List[str]]:
    """Problems with one value under one rule; None when the rule does not apply. See rule_problems."""
    if isinstance(rule, list):
        rule = {"allowed": rule}
    if not isinstance(rule, dict):
        return None
    sib = item if isinstance(item, dict) else {}
    if "when" in rule and any(not _same(sib.get(k), w) for k, w in (rule["when"] or {}).items()):
        return None
    if "depends_on" in rule:
        d = rule["depends_on"]
        table = get_path(rules, d.get("table"))
        key = sib.get(d.get("field"))
        entry = next((e for e in (table if isinstance(table, list) else [])
                      if isinstance(e, dict) and _same(e.get(d.get("key", "id")), key)), None)
        sub = entry.get(d.get("rule")) if entry else None
        if sub is None:
            return None
        rest = {k: x for k, x in rule.items() if k not in ("depends_on", "when")}
        out = _apply_rule(v, sub, item, rules, f"{label} (for {key})")
        more = _apply_rule(v, rest, item, rules, label) if rest else None
        return None if out is None and more is None else (out or []) + (more or [])
    probs: List[str] = []
    if "requires_any" in rule:
        if all(is_blank(sib.get(k)) for k in rule["requires_any"]):
            probs.append(f"{label}: needs one of {', '.join(rule['requires_any'])}")
    if "any_of" in rule:
        subs = [_apply_rule(v, r, item, rules, label) for r in rule["any_of"]]
        if not any(x == [] for x in subs) and any(x is not None for x in subs):
            probs.append(f"{label}: {to_text(v)[:60]} matches none of the allowed forms")
    if is_blank(v):
        if rule.get("required"):
            probs.append(f"{label}: is empty")
        return probs
    values = v if isinstance(v, list) else [v]
    if rule.get("max_items") is not None and len(values) > int(rule["max_items"]):
        probs.append(f"{label}: {len(values)} values, at most {rule['max_items']} allowed")
    allowed = rule.get("allowed")
    if "allowed_from" in rule:
        allowed = list(allowed or []) + to_list(get_path(rules, rule["allowed_from"]))
    if allowed is not None:
        bad = [x for x in values if not any(_same(x, a) for a in allowed)]
        if bad:
            probs.append(f"{label}: {', '.join(to_text(x) for x in bad[:5])} not allowed")
    if rule.get("pattern"):
        bad = [x for x in values if not re.search(rule["pattern"], str(x))]
        if bad:
            probs.append(f"{label}: {', '.join(to_text(x) for x in bad[:5])} does not match {rule['pattern']}")
    t = rule.get("type")
    nums_needed = t in ("number", "integer") or any(k in rule for k in ("min", "max", "integer", "lte", "gte"))
    if nums_needed:
        for x in values:
            n = to_float(x) if not isinstance(x, bool) else None
            if n is None:
                probs.append(f"{label}: {to_text(x)[:40]} is not a number")
                continue
            if rule.get("min") is not None and n < float(rule["min"]):
                probs.append(f"{label}: {n:g} below {rule['min']}")
            if rule.get("max") is not None and n > float(rule["max"]):
                probs.append(f"{label}: {n:g} above {rule['max']}")
            if (rule.get("integer") or t == "integer") and not n.is_integer():
                probs.append(f"{label}: {n:g} is not a whole number")
            for op, other in (("lte", rule.get("lte")), ("gte", rule.get("gte"))):
                o = to_float(sib.get(other)) if other else None
                if o is not None and (n > o if op == "lte" else n < o):
                    probs.append(f"{label}: {n:g} {'>' if op == 'lte' else '<'} {other} {o:g}")
    elif t == "boolean":
        bad = [x for x in values if not isinstance(x, bool)]
        if bad:
            probs.append(f"{label}: {to_text(bad[0])} is not true/false")
    elif t == "text":
        bad = [x for x in values if not isinstance(x, str)]
        if bad:
            probs.append(f"{label}: {to_text(bad[0])[:40]} is not text")
    return probs


def rule_problems(output: Any, rules: Dict[str, Any], only: str = "") -> Dict[str, Any]:
    """Check an output against a rule file. Agent-neutral: the file says what to check.

    rules["fields"] maps an output path (dot path; '*' = every item of a list, e.g. 'conditions.*.fid') to a rule
    or a list of rules. A rule is an object with any of:
      allowed [..]          value (or each item of a list value) must be one of these
      allowed_from "path"   same, with the list read from elsewhere in the rule file (e.g. 'filters.*.fid')
      pattern "regex"       text must match
      type                  text | number | integer | boolean
      min, max, integer     number rules
      lte / gte "field"     compare with a sibling field of the same item (e.g. mn lte mx)
      required true         must not be empty
      requires_any [..]     at least one of these sibling fields must be filled
      when {field: value}   apply only when sibling fields have these values
      depends_on {table, key, field, rule}
                            take the rule from the entry of the rule file's list `table` whose `key` equals this
                            item's `field`, at the entry's `rule` (a rule object or a plain list of allowed values)
      any_of [rules]        passes when any one of these rules passes
      max_items n           a list value holds at most n items (e.g. a single-select filter)
    A plain list instead of a rule object means {"allowed": list}. Fields marked "deterministic": false are skipped.
    only: limit to one field path and the fields under it. Returns {checked, failed, problems}."""
    checked = failed = 0
    problems: List[str] = []
    for path, spec in (rules.get("fields") or {}).items():
        if only and not (path == only or path.startswith(only + ".")):
            continue
        specs = spec if isinstance(spec, list) and spec and isinstance(spec[0], dict) else [spec]
        for rule in specs:
            if isinstance(rule, dict) and rule.get("deterministic") is False:
                continue
            for v, item, label in _expand(output, path.split("."), "", None):
                res = _apply_rule(v, rule, item, rules, label)
                if res is None:
                    continue
                checked += 1
                if res:
                    failed += 1
                    problems.extend(res)
    return {"checked": checked, "failed": failed, "problems": problems}


def rules_from_table(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A rule file from a simple sheet, one row per field: field, required, type, allowed, pattern, min, max, integer.
    allowed: values separated by ';' or '|'."""
    def cell(r, *names):
        for n in names:
            for k, v in r.items():
                if str(k).strip().lower() == n:
                    return v
        return None

    def truthy(v):
        return str(v).strip().lower() in ("yes", "y", "true", "1", "x") if v is not None else False

    fields: Dict[str, Any] = {}
    for r in rows:
        path = str(cell(r, "field", "path") or "").strip()
        if not path:
            continue
        rule: Dict[str, Any] = {}
        det = cell(r, "deterministic")
        if det is not None and str(det).strip() and not truthy(det):
            rule["deterministic"] = False
        if truthy(cell(r, "required")):
            rule["required"] = True
        t = str(cell(r, "type") or "").strip().lower()
        if t in ("text", "number", "integer", "boolean"):
            rule["type"] = t
        allowed = cell(r, "allowed", "allowed values")
        if allowed is not None and str(allowed).strip():
            items = [x.strip() for x in re.split(r"[;|\n]", str(allowed)) if x.strip()]
            if t == "boolean":
                items = [x.lower() in ("true", "yes", "1") for x in items]
            elif t in ("number", "integer"):
                items = [to_float(x) if to_float(x) is not None else x for x in items]
            rule["allowed"] = items
        for k in ("pattern",):
            v = cell(r, k)
            if v is not None and str(v).strip():
                rule[k] = str(v).strip()
        for k in ("min", "max"):
            v = to_float(cell(r, k))
            if v is not None:
                rule[k] = int(v) if v.is_integer() else v
        if truthy(cell(r, "integer", "whole number")):
            rule["integer"] = True
        note = cell(r, "rule", "notes", "description")
        if note is not None and str(note).strip():
            rule["rule"] = str(note).strip()
        fields[path] = rule
    return {"fields": fields}


@evaluator("follows_rules", label="Follows the rule file", unit="%", needs_expected=True, direction="min", target=100,
           description="Checks the field (or the whole output) against the agent's rule file: allowed values, "
                       "formats, number rules and rules that depend on other fields. Share of rule checks passed.",
           params=[])
def _follows_rules(out, exp, p, ctx):
    if not isinstance(exp, dict) or "fields" not in exp:
        raise ValueError("no rule file for this agent")
    res = rule_problems(ctx.get("output") if ctx.get("output") is not None else out, exp, ctx.get("output_path") or "")
    n, bad = res["checked"], res["failed"]
    if not n:
        return 100.0, "no rules apply"
    return 100.0 * (n - bad) / n, ("all rules followed" if not bad else "; ".join(res["problems"][:6]))


# --------------------------------------------------------------------------- consistency across runs
# These compare runs with each other instead of one run with a gold value, so the hub scores them over a
# set of runs (a QC run, or recent live runs) with group_outcomes(); run_evaluator() skips them.
GROUP_TYPES = {"consistency", "stability"}


@evaluator("consistency", label="Consistency", unit="%", needs_expected=False, direction="min", target=95, group=True,
           description="Cases that belong together (same consistency group, e.g. paraphrases or typos) get answers that relate "
                       "the way their gold answers do: the same where the gold answers are the same, different where they differ.",
           params=[{"key": "group_path", "label": "Group field (in the case input)", "type": "text", "default": "meta.consistency_group"},
                   {"key": "mode", "label": "Answers in a group should", "type": "select", "options": ["like_gold", "same"], "default": "like_gold"},
                   {"key": "group_prefix", "label": "Only groups starting with (optional)", "type": "list", "default": []}])
def _consistency(out, exp, p, ctx):
    raise SkipEval("scored across the runs of a group")


@evaluator("stability", label="Stability", unit="%", needs_expected=False, direction="min", target=100, group=True,
           description="Running the same case (or the same prompt) again gives the same answer.",
           params=[{"key": "repeat_by", "label": "Repeats are runs with the same", "type": "select", "options": ["case", "input"], "default": "case"},
                   {"key": "repeat_path", "label": "Input field (when by input)", "type": "text", "default": "prompt"}])
def _stability(out, exp, p, ctx):
    raise SkipEval("scored across repeated runs")


def _canonical(v: Any) -> str:
    """One comparable form of a field value: lists compare as sets, text ignores case and spacing."""
    if isinstance(v, list):
        return json.dumps(sorted({_canonical(x) for x in v}))
    if isinstance(v, dict):
        return json.dumps({k: _canonical(x) for k, x in sorted(v.items())}, sort_keys=True)
    return norm_text(v)


def group_outcomes(cfg: Dict[str, Any], items: List[Dict[str, Any]]) -> Dict[Any, EvalOutcome]:
    """Score consistency / stability for a set of runs.

    items: [{id, key, output, expected, input, gold_input}]. Runs are grouped (consistency: the group field of the
    case input, from the gold item or the run; stability: the case key or an input field). Within a group every
    run is compared with every other run on the evaluated field: the pair is right when the answers are the same
    (stability, or mode 'same'), or when they are the same exactly where the gold answers are the same (mode
    'like_gold'). A run's value is the share of its pairs that are right."""
    p = cfg.get("params") or {}
    path = cfg.get("output_path") or ""
    exp_path = cfg.get("expected_path") or path
    where = p.get("where") or {}
    t = cfg.get("type")

    def group_of(it):
        if t == "stability":
            if p.get("repeat_by") == "input":
                v = get_path(it.get("input"), p.get("repeat_path") or "prompt")
                return norm_text(v) if not is_blank(v) else None
            return it.get("key") or None
        gp = p.get("group_path") or "meta.consistency_group"
        v = get_path(it.get("gold_input"), gp)
        if is_blank(v):
            v = get_path(it.get("input"), gp)
        if is_blank(v):
            return None
        prefixes = to_list(p.get("group_prefix"))
        if prefixes and not any(str(v).startswith(x) for x in prefixes):
            return None
        return str(v)

    def value_of(doc, pth):
        if doc is None:
            return None
        if where:
            doc = only_where(doc, pth, where)
        return _canonical(get_path(doc, pth))

    groups: Dict[str, List[Dict[str, Any]]] = {}
    out: Dict[Any, EvalOutcome] = {}
    for it in items:
        g = group_of(it)
        if g is None:
            out[it["id"]] = EvalOutcome(None, "skipped", "not in a group" if t == "consistency" else "no case id to repeat")
            continue
        groups.setdefault(g, []).append({**it, "_v": value_of(it.get("output"), path), "_e": value_of(it.get("expected"), exp_path)})
    like_gold = t == "consistency" and p.get("mode", "like_gold") == "like_gold"
    for g, members in groups.items():
        if len(members) < 2:
            for m in members:
                out[m["id"]] = EvalOutcome(None, "skipped", f"only one run in {'group ' + g if t == 'consistency' else 'this case'} so far")
            continue
        for m in members:
            # consistency compares different cases of a group; repeats of the same case are stability's job
            others = [o for o in members if o is not m and (t != "consistency" or o.get("key") != m.get("key"))]
            if not others:
                out[m["id"]] = EvalOutcome(None, "skipped", f"no other case of group {g} has run yet")
                continue
            right, issues = 0, []
            for o in others:
                same = m["_v"] == o["_v"]
                want_same = (m["_e"] == o["_e"]) if like_gold and m["_e"] is not None and o["_e"] is not None else True
                if same == want_same:
                    right += 1
                who = (o.get("key") or f"run {o['id']}") if t == "consistency" else f"run {o['id']}"
                if same == want_same:
                    pass
                elif want_same:
                    issues.append(f"differs from {who}")
                else:
                    issues.append(f"same as {who}, should differ")
            value = 100.0 * right / len(others)
            label = f"group {g}" if t == "consistency" else f"{len(members)} runs of this case"
            reason = f"{right} of {len(others)} agree in {label}" + ("; " + "; ".join(issues[:3]) if issues else "")
            if (cfg.get("result_form") or "score") == "pass_fail":
                value = 100.0 if not issues else 0.0
            out[m["id"]] = EvalOutcome(round(value, 4), judge(value, cfg.get("target"), "min"), reason)
    return out


@evaluator("same_items",label="Same items (any order)", unit="%", needs_expected=True, direction="min", target=100,
           description="100 when the output list has exactly the same items as the list it is checked against, in any order.",
           params=[])
def _same_items(out, exp, p, ctx):
    o, g = {norm_text(x) for x in to_list(out)}, {norm_text(x) for x in to_list(exp)}
    if o == g:
        return 100.0, "same items"
    missing, extra = sorted(g - o), sorted(o - g)
    parts = ([f"missing {', '.join(missing[:5])}"] if missing else []) + ([f"extra {', '.join(extra[:5])}"] if extra else [])
    return 0.0, "; ".join(parts)


@evaluator("in_list", label="Values are in list", unit="%", needs_expected=True, direction="min", target=100,
           description="Share of the output values that appear in the list it is checked against, e.g. every filter id "
                       "the agent used is a real filter. 100 when the output has no values.",
           params=[{"key": "match", "label": "Item match", "type": "select", "options": ["exact", "contains"], "default": "exact"},
                   {"key": "item_format", "label": "Output values are", "type": "select",
                    "options": ["List of values", LABELED], "default": "List of values"}])
def _in_list(out, exp, p, ctx):
    if out is None:
        raise SkipEval(f"the output has no {ctx.get('output_path') or 'value'}")
    o, g = (labeled_values(out) if p.get("item_format") == LABELED else to_list(out)), to_list(exp)
    if not o:
        return 100.0, "no values to check"
    bad = [x for x in o if not any(items_match(x, y, p.get("match", "exact")) for y in g)]
    return 100.0 * (len(o) - len(bad)) / len(o), ("all in list" if not bad else f"not in list: {', '.join(bad[:8])}")


# Manual types: value is entered by QC in the dashboard (or imported). The engine marks them pending.
@evaluator("rubric", label="QC rubric (1-5)", unit="%", needs_expected=False, manual=True, direction="min", target=80,
           description="QC rates the output 1 to 5 against the rubric; stored as rating x 20.",
           params=[{"key": "rubric", "label": "Rubric for QC", "type": "textarea", "default": ""}])
def _rubric(out, exp, p, ctx):
    return None, "waiting for QC rating"


@evaluator("manual_ratio", label="QC count ratio", unit="%", needs_expected=False, manual=True, direction="min", target=80,
           description="QC enters correct and total counts (e.g. correct customers / customers listed); stored as a percentage.",
           params=[{"key": "numerator_label", "label": "Numerator label", "type": "text", "default": "Correct"},
                   {"key": "denominator_label", "label": "Denominator label", "type": "text", "default": "Total"}])
def _ratio(out, exp, p, ctx):
    return None, "waiting for QC counts"


@evaluator("manual_count", label="QC count", unit="count", needs_expected=False, manual=True, direction="max", target=2,
           description="QC enters a count, e.g. hallucinated facts.", params=[])
def _mcount(out, exp, p, ctx):
    return None, "waiting for QC count"


# --------------------------------------------------------------------------- public API

def type_catalog() -> List[Dict[str, Any]]:
    return [{k: v for k, v in t.items() if k != "fn"} for t in TYPES.values()]


def resolve_expected(cfg: Dict[str, Any], expected: Any, ctx: Optional[Dict[str, Any]]) -> Any:
    """What the output is checked against, by cfg['expected_source']:
    gold (default) - expected_path (or output_path) in the gold item
    list / values  - cfg['expected_value'], filled in by the hub from a reference list or typed-in values
    rules          - cfg['expected_value'], the agent's rule file
    input          - expected_path in the run's input
    none           - nothing"""
    src = cfg.get("expected_source") or "gold"
    if src in ("list", "values", "rules"):
        return cfg.get("expected_value")
    if src == "input":
        return get_path((ctx or {}).get("input"), cfg.get("expected_path"))
    if src == "none" or expected is None:
        return None
    return get_path(expected, cfg.get("expected_path") or cfg.get("output_path"))


# Checks that compare one value with one value. Against a list (a reference column or fixed values) they
# pass when the output matches any one value in it.
MATCH_ANY = {"exact_match", "url_match", "numeric_tolerance"}


def split_values(v: Any) -> List[Any]:
    """The single values in a field: a list's items, or text holding several values separated by ';', '|' or
    new lines (e.g. 'Seniority Level; Department'). Commas are not split, so 'San Francisco, CA' stays one value."""
    if isinstance(v, list):
        out: List[Any] = []
        for x in v:
            out.extend(split_values(x))
        return out
    if isinstance(v, str):
        return [x.strip() for x in re.split(r"[;|\n]", v) if x.strip()]
    return [] if v is None else [v]


def _match_any(fn: Callable, out: Any, candidates: List[Any], p: Dict[str, Any], ctx: Dict[str, Any]):
    """Against a list of correct or allowed values: each value of the field (several when it is a list or text
    like 'A; B') must equal one of them. Item match 'contains' also accepts 'Location › By Region' for 'Location'."""
    if out is None:
        raise SkipEval(f"the output has no {ctx.get('output_path') or 'value'}")
    parts = split_values(out)
    if not parts:
        return 100.0, "no value to check"
    contains = p.get("match") == "contains"
    misses = []
    for part in parts:
        if contains:
            ok = any(items_match(part, c, "contains") for c in candidates)
        else:
            ok = any((fn(part, c, p, ctx) or (0,))[0] >= 100 for c in candidates)
        if not ok:
            misses.append(part)
    good = len(parts) - len(misses)
    if not misses:
        return 100.0, (f"'{to_text(parts[0])[:60]}' is in the list" if len(parts) == 1 else f"all {len(parts)} values are in the list")
    return 100.0 * good / len(parts), f"not in the list: {', '.join(to_text(x)[:50] for x in misses[:6])}" + \
        (f" ({good} of {len(parts)} found)" if len(parts) > 1 else "")


def run_evaluator(cfg: Dict[str, Any], output: Any, expected: Any = None, ctx: Optional[Dict[str, Any]] = None) -> EvalOutcome:
    """cfg keys: type, output_path, expected_path, expected_source, expected_value, params, target, direction,
    result_form (score | pass_fail | count)."""
    t = TYPES.get(cfg.get("type", ""))
    if not t:
        return EvalOutcome(None, "error", f"unknown evaluator type {cfg.get('type')}")
    if t.get("manual"):
        return EvalOutcome(None, "pending", "waiting for QC")
    params = cfg.get("params") or {}
    where = params.get("where") or {}
    if where:
        if params.get("where_side") != "gold":
            output = only_where(output, cfg.get("output_path") or "", where)
        if (cfg.get("expected_source") or "gold") == "gold" and expected is not None:
            expected = only_where(expected, cfg.get("expected_path") or cfg.get("output_path") or "", where)
            if params.get("where_side") == "gold":
                # the gold side decides which items count; keep the agent's items with the same compared keys
                keys = to_list(params.get("match_on"))
                gold_keys = {item_key(x, keys) for x in (get_path(expected, cfg.get("expected_path") or cfg.get("output_path")) or [])
                             if isinstance(x, dict)} if keys else None
                if gold_keys is not None:
                    lst = get_path(output, cfg.get("output_path"))
                    if isinstance(lst, list):
                        output = _replace_path(output, cfg.get("output_path"), [x for x in lst if isinstance(x, dict)
                                                                                and item_key(x, keys[:1]) in {k.split("|")[0] for k in gold_keys}])
    out = get_path(output, cfg.get("output_path"))
    exp = resolve_expected(cfg, expected, ctx)
    keys = to_list(params.get("match_on"))
    if keys:
        out = [item_key(x, keys) for x in out] if isinstance(out, list) and all(isinstance(x, dict) for x in out) else out
        exp = [item_key(x, keys) for x in exp] if isinstance(exp, list) and all(isinstance(x, dict) for x in exp) else exp
    if t.get("needs_expected") and is_blank(exp):
        src = cfg.get("expected_source") or "gold"
        if src == "list":
            return EvalOutcome(None, "error", "the reference list is missing or empty")
        if src == "rules":
            return EvalOutcome(None, "error", "this agent has no rule file")
        return EvalOutcome(None, "skipped", {"gold": "no gold value for this input", "values": "no values configured",
                                             "input": "the input field is empty"}.get(src, "nothing to compare against"))
    src = cfg.get("expected_source") or "gold"
    fctx = {**(ctx or {}), "output": output, "output_path": cfg.get("output_path")}
    try:
        if src in ("list", "values") and cfg.get("type") in MATCH_ANY and isinstance(exp, list):
            fctx["against_list"] = True
            res = _match_any(t["fn"], out, exp, cfg.get("params") or {}, fctx)
        else:
            res = t["fn"](out, exp, cfg.get("params") or {}, fctx)
        value, reason, detail = (res + (None,))[:3]
    except SkipEval as e:
        return EvalOutcome(None, "skipped", str(e))
    except Exception as e:  # an evaluator bug must never count as an agent failure
        return EvalOutcome(None, "error", str(e)[:300])
    value = None if value is None else round(float(value), 4)
    form = cfg.get("result_form") or "score"
    if value is not None and form != "score" and result_forms(cfg.get("type", "")) != ["score"]:
        if form == "pass_fail":
            # the case passes only when the check is fully met; averaged over cases this is the pass rate
            ok = value >= 100 - 1e-9
            return EvalOutcome(100.0 if ok else 0.0, judge(100.0 if ok else 0.0, cfg.get("target"), "min"), reason, detail)
        if form == "count":
            n = float(problem_count(cfg.get("type", ""), out, exp, cfg.get("params") or {}, fctx, value))
            return EvalOutcome(n, judge(n, cfg.get("target"), "max"), reason, detail)
    return EvalOutcome(value, judge(value, cfg.get("target"), cfg.get("direction") or t.get("direction", "min")), reason, detail)


def where_matches(item: Dict[str, Any], where: Dict[str, Any]) -> bool:
    """True when every field of `where` matches the item: one value (case-insensitive), a list of values (any of
    them), or "*" (any non-empty value)."""
    for k, want in where.items():
        v = item.get(k)
        if want == "*":
            if is_blank(v):
                return False
        elif isinstance(want, list):
            if norm_text(v) not in {norm_text(w) for w in want}:
                return False
        elif norm_text(v) != norm_text(want):
            return False
    return True


def only_where(obj: Any, path: str, where: Dict[str, Any]) -> Any:
    """A copy of obj where the list in front of the first '*' of path (or the list at path) keeps only items
    matching `where`, e.g. conditions.*.fid with {"status": "Applied"} -> only applied conditions."""
    if not isinstance(obj, (dict, list)) or not path:
        return obj
    parts = path.split(".")
    parent = parts[:parts.index("*")] if "*" in parts else parts
    import copy
    obj = copy.deepcopy(obj)
    holder, key = None, None
    cur = obj
    for p in parent:
        if not isinstance(cur, dict):
            return obj
        holder, key, cur = cur, p, cur.get(p)
    if not isinstance(cur, list):
        return obj
    kept = [x for x in cur if isinstance(x, dict) and where_matches(x, where)]
    if holder is None:
        return kept
    holder[key] = kept
    return obj


def item_key(item: Dict[str, Any], keys: List[str]) -> str:
    """One comparable label for a list item by some of its fields, e.g. 'fid=seniority|op=include'."""
    parts = []
    for k in keys:
        v = item.get(k)
        if isinstance(v, list):
            v = ", ".join(sorted(norm_text(x) for x in v))
        elif isinstance(v, float) and v.is_integer():
            v = int(v)
        parts.append(f"{k}={norm_text(v)}")
    return "|".join(parts)


def _replace_path(obj: Any, path: str, value: Any) -> Any:
    import copy
    obj = copy.deepcopy(obj)
    parts = path.split(".")
    cur = obj
    for k in parts[:-1]:
        if not isinstance(cur, dict):
            return obj
        cur = cur.setdefault(k, {})
    if isinstance(cur, dict):
        cur[parts[-1]] = value
    return obj


def result_forms(type_: str) -> List[str]:
    """How a check can report: score (0-100 %), pass_fail (100 / 0 per case) or count (number of problems).
    Only percentage checks where higher is better can be turned into pass/fail or a count."""
    t = TYPES.get(type_, {})
    if t.get("manual") or t.get("unit", "%") != "%" or t.get("direction", "min") != "min":
        return ["score"]
    if t.get("group"):
        return ["score", "pass_fail"]
    return ["score", "pass_fail", "count"]


def problem_count(type_: str, out: Any, exp: Any, p: Dict[str, Any], ctx: Dict[str, Any], value: float) -> int:
    """Number of problems in one output, for the 'count' result form: wrong, missing or extra items for list
    checks, broken rules for the rule file, otherwise 1 when the check is not fully met."""
    m = p.get("match", "exact")
    o, g = to_list(out), to_list(exp)
    if type_ == "in_list":
        return sum(1 for x in o if not any(items_match(x, y, m) for y in g))
    if type_ == "list_precision":
        return sum(1 for x in o if not any(items_match(x, y, m) for y in g))
    if type_ == "list_recall":
        return sum(1 for y in g if not any(items_match(x, y, m) for x in o))
    if type_ == "list_f1":
        c = confusion(out, exp, m)
        return c["fp"] + c["fn"]
    if type_ == "same_items":
        a, b = {norm_text(x) for x in o}, {norm_text(x) for x in g}
        return len(a ^ b)
    if type_ == "contains_all":
        words = to_list(p.get("values")) or g
        return sum(1 for w in words if norm_text(w) not in norm_text(out))
    if type_ == "required_fields":
        return sum(1 for f in to_list(p.get("fields")) if is_blank(get_path(out, f)))
    if type_ == "follows_rules" and isinstance(exp, dict):
        return rule_problems(ctx.get("output") if ctx.get("output") is not None else out, exp, ctx.get("output_path") or "")["failed"]
    if type_ in MATCH_ANY and isinstance(exp, list) and ctx.get("against_list"):
        parts = split_values(out)
        return round(len(parts) * (1 - value / 100)) if parts else 0
    return 0 if value >= 100 - 1e-9 else 1


def manual_value(cfg: Dict[str, Any], payload: Dict[str, Any]) -> float:
    """Turn what QC entered into a value. rubric: {rating 1-5}; manual_ratio: {numerator, denominator}; manual_count: {count}."""
    t = cfg.get("type")
    if t == "rubric":
        r = float(payload["rating"])
        if not 1 <= r <= 5:
            raise ValueError("rating must be 1 to 5")
        return r * 20
    if t == "manual_ratio":
        n, d = float(payload["numerator"]), float(payload["denominator"])
        if d <= 0:
            raise ValueError("denominator must be above 0")
        return max(0.0, min(100.0, 100 * n / d))
    if t == "manual_count":
        return float(payload["count"])
    if "value" in payload:
        return float(payload["value"])
    raise ValueError("this evaluator is not manual")
