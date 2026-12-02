# Rule file format

A rule file says what valid output looks like for **every** case of an agent: allowed values, formats,
number limits, rules that depend on other fields. The gold set says what the right answer is **per case**.
Quality Hub knows nothing about any particular agent; the rule file says what to check.

Upload it on the agent's *Reference data* tab, like any other reference file. Then:

- the **Follows the rule file** metric (Against → the rule file) checks outputs against it, on QC runs and
  on live runs (no gold answer needed), either the whole output or one field;
- its columns can also be used like any reference file, e.g. *Values are in list* against
  `rules.json → filters.*.fid`;
- every gold set upload is checked against it, so a gold answer that breaks a rule (a misspelled value,
  an unknown id) shows up with its case id before it causes confusing failures;
- the SDK's `evaluate_local` applies the same rules inside the agent.

When an agent has several rule files, gold sets are checked against the newest one.

## Simple: a sheet

CSV or Excel, one row per deterministic field (download the template from the *Reference data* tab).
A sheet with a `field` column and any of `allowed`, `pattern`, `min`, `max`, `type`, `required` is read as a rule file:

| field | required | type | allowed | pattern | min | max | integer | deterministic | rule |
|---|---|---|---|---|---|---|---|---|---|
| status | yes | text | Approved; Rejected; Needs review | | | | | yes | |
| score | yes | number | | | 0 | 100 | | yes | |
| country_code | | text | | `^[A-Z]{2}$` | | | | yes | two-letter ISO code |
| items.\*.category | yes | text | Hardware; Software; Services | | | | | yes | \* = every item of a list |
| summary | | text | | | | | | no | free text, not checked |

- `field`: dot path in the agent output. `*` means every item of a list.
- `type`: `text`, `number`, `integer` or `boolean`.
- `allowed`: values separated by `;` or `|`.
- `deterministic`: `no` keeps the field documented but not checked.

## Full: JSON

```json
{
  "name": "Invoice agent rules",
  "fields": {
    "status":            {"required": true, "allowed": ["Approved", "Rejected"]},
    "score":             {"type": "number", "min": 0, "max": 100},
    "items.*.code":      {"allowed_from": "catalog.*.code"},
    "items.*.qty":       [{"type": "integer", "min": 1},
                          {"when": {"kind": "bulk"}, "min": 10}],
    "items.*.lo":        {"lte": "hi"},
    "items.*.unit":      {"depends_on": {"table": "catalog", "key": "code", "field": "code", "rule": "units"}},
    "summary":           {"deterministic": false}
  },
  "catalog": [
    {"code": "ABC", "name": "Widget", "units": ["kg", "g"]}
  ]
}
```

`fields` maps each output path to a rule, or to a list of rules that all apply. A rule can use:

| Key | Meaning |
|---|---|
| `allowed` | the value (or each item of a list value) must be one of these |
| `allowed_from` | same, with the list read from elsewhere in the file, e.g. `catalog.*.code` |
| `pattern` | text must match this regular expression |
| `type` | `text`, `number`, `integer`, `boolean` |
| `min`, `max`, `integer` | number rules |
| `lte`, `gte` | compare with a sibling field of the same item, e.g. `lo` ≤ `hi` |
| `required` | must not be empty |
| `requires_any` | at least one of these sibling fields must be filled |
| `when` | apply the rule only when sibling fields have these values |
| `depends_on` | take the rule from a table in the file: the entry of `table` whose `key` equals this item's `field`, at the entry's `rule` (a rule object, or a plain list of allowed values) |
| `any_of` | passes when any one of these rules passes |
| `deterministic: false` | documented, not checked |
| `rule` | a note for people; not checked |

A plain list instead of a rule object means `{"allowed": [...]}`. Any other sections of the file (tables
such as `catalog`, notes, decision rules) are kept with it; `depends_on` and `allowed_from` can read them.

The AI Search agent's `rules.json` (in the ai-search-agent project) is a full example: its `filters` table
gives each filter's operators and a `value_rule`, and `conditions.*.vals` uses `depends_on` so each
condition's values are checked against the rule of the filter it uses.
