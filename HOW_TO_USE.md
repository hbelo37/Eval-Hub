# How to use Quality Hub

A step-by-step guide for QC and product people. No code is needed except for one short step where a developer
connects the agent (step 7).

Quality Hub answers one question for every AI agent: **how good are its answers, and is that getting better or worse?**
You tell it what a correct answer looks like (a gold set, a list of allowed values, or rules), pick the checks you want
(evaluators), and it scores every answer the agent gives: answers you upload, and answers the agent sends live.

The example used throughout: an **AI Search** agent that turns a question such as *"CFOs at fintech companies in
London"* into search filters (`job_title`, `industry`, `location`, …).

---

## The words used

| Word | Meaning |
|---|---|
| **Agent** | One AI feature you want to evaluate, e.g. AI Search. Everything below belongs to one agent. |
| **Gold set** | Test cases with the correct answer for each: "for this question the right filters are …". |
| **Reference data** | Any file of allowed or known values, uploaded as it is: a filter list, a product catalogue, a rule file. |
| **Rule file** | Reference data that says what a valid answer looks like: allowed values, formats, number limits, rules between fields. |
| **Evaluator** | One check, e.g. "Filter precision ≥ 90%". Built from a ready-made metric, no code. |
| **QC run** | A batch of the agent's answers you upload and score together, e.g. "Release 2.3 test". |
| **Live run** | One answer the agent sent by itself through the SDK while people were using it. |
| **Overall health** | One number per agent: a weighted average of groups of evaluators (components). |

---

## 1. Sign in and add the agent

1. Open Quality Hub. On the hosted version, enter your work email:
   - **you have access**: you get an email with a sign-in link; click it and you're in;
   - **you don't yet**: no email is sent, and your request goes to the admin. Once they approve it, enter your email
     again to get the link.

   Running it on your own laptop needs no sign-in.
   - **Admins** see **Access** in the top bar, with the number of people waiting. Approve or reject them there, approve
     someone in advance, or remove someone's access.
2. Click **+ Add agent**, give it a name (e.g. *AI Search*) and a short description, and **Create agent**.

The agent's page has these tabs, in the order you normally use them:

**Gold sets · Reference data · Input & output · Evaluators · QC runs · Activity** and, on the right,
**Connect agent (SDK) · Live monitoring**.

---

## 2. Describe what the agent receives and returns: *Input & output*

This tells Quality Hub which fields exist, so evaluators can offer them in a list.

- The quickest way: **Fill in from an example input and output**, paste one real request and one real answer, then
  **Add fields from example**.
- Or add fields by hand: name, type, required or not, a description and an example.
- Each output field shows how many recent runs actually contained it, so a renamed or missing field stands out.
- If the agent has a URL, put it in **Agent URL** and use **Try the agent** to send a test input and see the answer
  checked against these fields. (The hosted version can only call agents at a public address.)

Change this page whenever the agent's output changes.

---

## 3. Upload the correct answers: *Gold sets* (optional)

Skip this if you only want rule checks ("is every filter a real filter?"); those need no gold set.

1. Click **Download gold template (CSV)**. It has the right columns for this agent:
   - `key`: a unique name for each case (e.g. the question itself),
   - `input.<field>`: what the agent is given (e.g. `input.prompt`),
   - `expected.<field>`: the correct answer (e.g. `expected.industry`).
2. Fill it in (CSV, Excel or JSON all work) and **Upload gold set**.
3. Tick **Use for live runs** if live answers should also be compared with it (live answers are matched by their key).

If a rule file is already uploaded, the gold set is checked against it on upload, and you are told how many gold answers
break the rules. Wrong gold answers make every score wrong, so fix those first.

---

## 4. Upload lists and rules: *Reference data* (optional)

Upload any CSV, Excel or JSON file **as it is**: a filter sheet, a list of industries, a product catalogue. You don't
reshape it; when you build an evaluator you just pick the file and the column ("Against → file → column").

A **rule file** describes what a valid answer looks like, for every case:

- allowed values (typed in, or taken from a column of another file),
- formats (a pattern, a number between min and max, a whole number),
- relations ("`max_employees` must be ≥ `min_employees`", "if `seniority` is set, `job_title` must be set too").

You can write it as a sheet (one row per field, columns `field / allowed / pattern / min / max …`) or as JSON. The
**Rule file format** link on the tab and [RULES_FORMAT.md](RULES_FORMAT.md) show every option.

---

## 5. Choose what to check: *Evaluators*

Click **+ Add evaluator**. Everything is on one form, top to bottom:

1. **Pick a metric.** Metrics are grouped by area, and each shows what it means and its formula:
   - *Correctness*: Accuracy, Precision, Recall, F1, Exact set, numbers within tolerance, URL match
   - *Validity*: Valid values, Hallucinations, Follows the rule file, Correct format, Valid JSON
   - *Completeness*, *Content* (keywords, banned words, length), *Search ranking*, *Speech to text*
   - *Consistency & stability*: similar questions get matching answers; the same question asked again gets the same answer
   - *Performance* (latency) and *QC review* (ratings people enter by hand)
2. **What's evaluated**: the output field to check, e.g. `filters`. Only fields that suit the metric are listed.
3. **Against**: where the correct or allowed values come from:
   - a **gold set field** (e.g. `expected.filters`),
   - **reference data**: a file and the column to use,
   - **fixed values** you type in,
   - a field of the **input** (e.g. the prompt, to check the answer mentions it),
   - or **nothing** (e.g. "is the field filled?").
4. **Result as**:
   - **Score %**: how much of the check is met (e.g. 4 of 5 filters right = 80%),
   - **Pass / Fail**: a case passes only if fully met; reported as the % of cases passing,
   - **Count**: the number of problems per case (e.g. made-up filters).
5. **Pass mark**: the target, e.g. 90%.
6. **Counts toward (overall health)**: which group this check belongs to (see step 6).
7. **Test on**: try it before saving: on the latest QC run, recent live runs, the gold answers, or by running the agent
   on gold cases now. You see the score and the cases that failed.
8. **Save**.

Some examples for AI Search:

| You want to know | Metric | What's evaluated | Against | Result as |
|---|---|---|---|---|
| Are the filters it picks right? | Precision | `filters` | gold `expected.filters` | Score % |
| Does it miss filters it should pick? | Recall | `filters` | gold `expected.filters` | Score % |
| Does it invent filters that don't exist? | Valid values | `filters` | Reference data → filter sheet → `Filter` column | Count |
| Is every answer valid? | Follows the rule file | whole output | your rule file | Pass / Fail |
| Is it fast enough? | Latency | `latency_ms` | nothing | Score % |

Each evaluator has four switches in the table:

- **On**: off stops it everywhere (past results stay),
- **Live**: run it on every live answer,
- **QC runs**: run it on uploaded batches,
- **In score**: count it in the overall score.

Changing an evaluator's logic or target creates a new version; the **Activity** tab shows who changed what and when.

---

## 6. Weight what matters: *Overall health*

On the Evaluators tab, open **Overall health: components and weights**:

1. Add components, e.g. *Filter accuracy 0.4*, *Validity 0.3*, *Speed 0.1*, … and **Save weights**.
   Weights are relative; they don't have to add up to 1.
2. Put each evaluator in a component (the *Counts toward* column or the form field).

A component's score is the average of its evaluators; the overall health is the weighted average of the components.
A component with nothing scored yet is left out and the others share its weight.

**Export JSON** saves the whole plan (components, weights, evaluators) to a file; **Import plan** loads it into another
agent or another Quality Hub. Upload the reference files it uses first, since evaluators find them by file name.

---

## 7. Connect the agent for live scoring: *Connect agent (SDK)*

This step is for the developer who owns the agent.

1. On the **Connect agent (SDK)** tab, **Download Python SDK** or **Download JavaScript SDK**. The download contains
   this agent's API key and the hub's address. (**Rotate key** makes a new key and stops the old one.)
2. Install it and add one line where the agent produces its answer:

   ```python
   from qualityhub import QualityHub
   qh = QualityHub()
   qh.log(input={"prompt": prompt}, output=answer, gold_key=prompt, latency_ms=elapsed_ms)
   ```
   ```js
   const { QualityHub } = require('qualityhub');
   const qh = new QualityHub();
   qh.log({ input: { prompt }, output: answer, goldKey: prompt, latencyMs });
   ```
   Any other language can send the same JSON with a plain HTTP POST; the tab shows a `curl` example.
3. Logging never slows or breaks the agent: answers are sent in the background, and if the hub is down they are
   retried and then dropped. `QH_ENABLED=0` turns it off.

`gold_key` is optional. When it matches a gold case, the gold checks run too; otherwise only checks that need no
gold set run.

---

## 8. Score a batch before a release: *QC runs*

1. Run the agent on your test questions and save its answers as CSV or Excel: a `key` column (the same keys as the
   gold set) and `output.<field>` columns, plus `latency_ms` if you have it.
2. On **QC runs**, give the run a name (e.g. *Release 2.3*) and **Upload and score**.
3. The report shows:
   - every metric against its pass mark, and the change since the previous run,
   - the overall health and each component,
   - a grid of every case × every evaluator: green meets the pass mark, red misses it, amber waits for QC. Hover a cell
     for the reason; click a case's key to see its input, expected answer, actual answer and every check.
4. Checks people must judge (1–5 ratings, counts) wait in **QC scoring**: the gold and the answer side by side, you enter
   the rating.
5. Changed an evaluator? **Re-score with current evaluators** applies the change to an existing run.

---

## 9. Watch it in use: *Live monitoring*

Shows the answers the agent logs, for the last 24 hours, 7 days or 30 days: runs logged, live health and its
components, each evaluator's share of checks passing, latency (p50 / p95), errors, and the latest logged runs (click one
to see its checks). Use it to spot a drop right after a release. Live evaluation can be paused here without stopping
the logging.

---

## Quick recipes

**"Is the agent inventing filters?"** Upload your filter sheet on *Reference data* → evaluator *Valid values*, field
`filters`, against the sheet's filter column, result as *Count*, switch **Live** on. No gold set needed.

**"Did the new version get better?"** Upload its answers as a new QC run. The report shows the change against the
previous run for every metric.

**"Does it answer the same question the same way?"** Evaluator *Stability*, then run the same cases several times (or
watch live runs). For paraphrases and typos, give related cases the same consistency group in the gold set's input
(e.g. `input.meta.consistency_group`) and use *Consistency*.

**"Same checks for another agent?"** *Export JSON* on the first agent, *Import plan* on the second.

---

## When something looks wrong

| You see | Usually means |
|---|---|
| The field you want isn't in the evaluator's list | It isn't on *Input & output* yet, or the metric doesn't suit that field type. Add the field, or pick another metric. |
| A gold check shows "Not run" on live runs | The live answer had no `gold_key`, or it matched no gold case, or **Use for live runs** isn't ticked. |
| Scores are 0% everywhere for one evaluator | The field name doesn't match the agent's output (e.g. `filters` vs `log.Filters`). Use **Test on** to see what it read. |
| Nothing appears under Live monitoring | The agent's API key or hub address is wrong, or `QH_ENABLED=0` is set. |
| "Break the rule file" when uploading a gold set | Some gold answers don't follow your rules. Fix the gold set or the rule, whichever is wrong. |

Running it yourself or putting it live: see [README.md](README.md) and [DEPLOY.md](DEPLOY.md).
