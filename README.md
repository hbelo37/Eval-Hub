# Quality Hub

One place to evaluate every AI agent: QC uploads gold sets, builds rule-based evaluators, and sees
scores per agent and per run, without spreadsheets. Agents install a small SDK that logs every run,
and enabled evaluators score each run as it arrives.

```
agent + SDK ──► POST /api/ingest ──► evaluator engine ──► scores ──► dashboard
QC: gold set + outputs file ──────────┘                    ▲
QC: rubric ratings and counts in the dashboard ────────────┘
```

**New here?** [HOW_TO_USE.md](HOW_TO_USE.md) walks through it step by step, from adding an agent to live monitoring. The same guide is in the app
(**How to use** in the top bar, and *How to use this tab* on each agent page), so a deployed hub shows it too.

## Put it live

See [DEPLOY.md](DEPLOY.md): Supabase (Postgres and invite-only sign-in) plus Render (the server, from the `Dockerfile`).

## Run it

Requirements: Python 3.9+ (and Node 18+ only if you use the JavaScript SDK).

```bash
./run.sh
```

Open http://localhost:8100. The first start creates an empty database in `backend/data/qualityhub.db`:
add your first agent with **+ Add agent**, then its gold set, reference data and evaluators.

To start again from scratch: stop the server, delete `backend/data/`, and run `./run.sh` again.
Use `RELOAD=1 ./run.sh` while editing the code and `PORT=9000 ./run.sh` to change the port.

## How QC uses it

0. **Input & output**: on the agent's *Input & output* tab, define what the agent receives and returns (field,
   type, required, description, example). Fill it in by hand, from a pasted example, or from the fields found in
   runs and the gold set, and change it whenever the agent changes. Each output field shows how many of the latest
   runs have it, so a renamed or dropped field is visible at once. *Try the agent* sends an input to the agent's
   URL (a JSON POST, e.g. `http://localhost:8787/api/interpret`) and checks the answer against the definition.
   Evaluators pick their fields from this list.

1. **Gold set**: on an agent's *Gold sets* tab, upload a CSV or Excel file with one row per test input:
   a `key` column (e.g. company name), optional `input.<field>` columns, and `expected.<field>` columns
   for the correct values. The *Download gold template* link gives the right columns for that agent.
2. **Evaluators**: on the *Evaluators* tab, *+ Add evaluator* starts from a catalog of ready-made metrics
   grouped by eval area: **Correctness** (Accuracy, Precision, Recall, F1, Exact set, Numeric and URL accuracy),
   **Validity** (Valid values, Hallucinations, Follows the rule file, Correct format, Valid JSON), **Completeness**,
   **Content**, **Search ranking**, **Speech to text**, **Performance** and **QC review**. Each shows what it means
   and its formula. Then map it: pick the **field** (only fields that suit the metric are offered) and where the
   correct or allowed values come from:
   - a **gold set field**,
   - **reference data**: any CSV, Excel or JSON file uploaded as it is on the *Reference data* tab; the form
     then asks which **column / field** of the file to use (e.g. `Filters sheet → Filter`, `rules.json → filters.*.fid`),
   - **fixed values** typed into the form,
   - a field of the **run's input** (e.g. `prompt`), or nothing.

   Choose how the result is reported (**Result as**): *Score %* (how much of the check is met), *Pass / Fail*
   (each case passes only when fully met; reported as % of cases passing) or *Count* (number of problems per case).
   Set the pass mark, optionally *Test on real cases* (the latest QC run, or the gold answers when there are
   no outputs yet), and save. The same form edits an evaluator.
   A **rule file** says what valid output looks like for every case: allowed values, formats, number limits,
   rules that depend on other fields. Upload it on the *Reference data* tab as a sheet (one row per field) or JSON; see
   [RULES_FORMAT.md](RULES_FORMAT.md). The *Follows the rule file* metric checks outputs against it, and gold
   sets are checked against it on upload.

   Checks against a list or fixed values need no gold set, so they also run on live runs without a gold key.
   Each evaluator has switches for:
   - **On**: turns the evaluator off everywhere. Past results stay.
   - **Live**: runs it on every run the SDK logs.
   - **QC runs**: runs it on QC uploads.
   - **In score**: counts it toward the overall score.

   Editing the logic or target creates a new version, and the Activity tab records who changed what.
3. **QC run**: on the *QC runs* tab, upload the agent's outputs (`key` + `output.<field>` columns,
   optional `latency_ms`). Rule-based checks score immediately. Rubric (1–5), count-ratio and count
   checks go to the **QC scoring** queue, where QC sees gold and output side by side and enters ratings.
4. **Report**: each QC run shows every metric against its target, the change from the previous run,
   a chart, and an item-by-evaluator grid. *Re-score with current evaluators* applies evaluator edits
   to an existing run.

The overall score is the average of the "In score" percentage metrics where higher is better,
the same rule the QC workbook used.

### Evaluator types

| Type | What it checks |
|---|---|
| Exact match | Output equals gold (case and spacing ignored by default) |
| URL / domain match | URLs equal ignoring http/https, www, trailing slash, query string |
| Field is filled, Required fields present, Valid JSON, Length in range, Item count | Shape of the output, no gold needed |
| Contains keywords, Must not contain, Matches pattern | Keywords, banned words or PII patterns, regex |
| Consistency | Cases of the same consistency group (paraphrases, typos, boundary pairs; e.g. `meta.consistency_group` in the case input) get answers that relate like their gold answers: the same where the gold is the same, different where it differs. Scored across the runs of a QC run, or recent live runs |
| Stability | The same case (or prompt) run several times gives the same answer |
| Precision, Recall, F1 | TP / (TP + FP), TP / (TP + FN), 2·TP / (2·TP + FP + FN) for lists, e.g. filters predicted vs gold. Options: *count only items where* (e.g. status = Applied) and *combine cases* per-case average or pooled |
| Follows the rule file | The output (or one field) follows the agent's rule file |
| Values are in list | Every output value is in the list it is checked against, e.g. only real filter ids |
| Number within tolerance | Numeric answers |
| Hit at K, Reciprocal rank | Search ranking |
| Word error rate, Character error rate | Speech to text |
| Latency | `latency_ms` from the SDK or upload |
| QC rubric (1–5), QC count ratio, QC count | Entered by QC in the dashboard |

New rule types are a small function in `backend/app/evaluators.py`. Copy that file to
`sdk/python/qualityhub/evaluators.py` afterwards; a test checks the two stay identical.

## Connecting an agent

On an agent's *Connect agent (SDK)* tab, download the Python or JavaScript SDK. The download contains
that agent's API key, the hub address and a snapshot of its evaluators.

**Python**

```bash
pip install ./qualityhub-python
```
```python
from qualityhub import QualityHub
qh = QualityHub()

qh.log(output=result, input={"company": company}, gold_key=company, latency_ms=elapsed_ms)

@qh.trace(gold_key=lambda company: company)      # or wrap the function
def generate_context(company): ...

checks = qh.evaluate_local(result)                # optional guardrail inside the agent
```

**JavaScript**

```bash
npm install ./qualityhub-js
```
```js
const { QualityHub } = require('qualityhub');
const qh = new QualityHub();
qh.log({ input: { query }, output: results, goldKey: query, latencyMs });
const tracedSearch = qh.trace(search, { goldKey: (q) => q });
```

Logging is non-blocking: runs are queued and sent in batches every 2 seconds. If the hub is down,
runs are retried and then dropped with a warning, so the agent keeps working. `QH_ENABLED=0` turns
logging off. `gold_key` is optional. When it matches an item in the agent's gold set (chosen on the
*Gold sets* tab), gold-based checks also run on that live run; otherwise only the checks that need
no gold run.

Other languages can post JSON directly; the Connect tab shows a curl example.

Try it with the demos: create an agent, copy its API key from the *Connect agent (SDK)* tab, then

```bash
pip install ./sdk/python
QH_API_KEY=... python examples/python_agent_demo.py     # a made-up company-lookup agent
cd sdk/js && npm link && cd ../.. && npm link qualityhub
QH_API_KEY=... node examples/js_agent_demo.js           # a made-up search agent
```

## Overall health and evaluation plans

Each agent can have **health components** with weights (Evaluators tab → *Overall health: components and weights*),
e.g. Filter & Value Accuracy 0.25. Put each evaluator in a component (column in the evaluators table, or *Counts toward*
in the form). A component's score is the average of its "In score" percentage evaluators; the overall health is the
weighted average of the components. Weights are relative (they need not add up to 1), and a component with nothing scored
yet shares its weight with the others. Reports and Live monitoring show the breakdown.

*Export JSON* / *Import plan* on the Evaluators tab move a whole evaluation plan (components, weights and evaluators)
between agents. Evaluators are matched by name; reference files by name, so upload them first.

## Look and feel

The frontend uses its own light theme: Inter, an indigo accent (`#4f46e5`) for primary actions and active states,
blue (`#2563eb`) for secondary actions, Tailwind-style grays, white panels (rounded-xl, gray-200 border) on a gray-50
page, a 64px top bar and 52px sub-tabs with an accent underline. The colour tokens are at the top of `frontend/styles.css`.

## Project layout

```
backend/app/main.py         API routes (FastAPI)
backend/app/evaluators.py   rule-based evaluator engine (shared with the Python SDK)
backend/app/scoring.py      applying evaluators, metrics, overall and live scores
backend/app/importers.py    CSV / Excel / JSON parsing for gold sets and outputs
backend/app/models.py       database tables (SQLite by default; set DATABASE_URL for Postgres)
backend/tests/              pytest suite: cd backend && python -m pytest
frontend/                   dashboard (plain HTML/JS/CSS, served by the API)
sdk/python, sdk/js          SDK sources (the dashboard zips these per agent)
examples/                   demo agents for both SDKs
```

## Before sharing beyond your laptop

This version is built to run locally. Before hosting it for the team:

- **Authentication**: there is no login. The "Signed as" name is only used for the activity log.
- **Postgres**: set `DATABASE_URL` to a Postgres database instead of using SQLite.
- **Queued live evaluation**: live checks run inside the ingest request. At high volume, move them
  to a queue and a worker.
- **HTTPS and key storage**: serve the hub over HTTPS, and keep agent API keys in a secrets manager.
