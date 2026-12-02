import io
import json
import os
import tempfile
import zipfile

os.environ["QH_DATA_DIR"] = tempfile.mkdtemp()

from fastapi.testclient import TestClient  # noqa: E402

from app import evaluators as ev  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)


# ------------------------------------------------------------------ evaluator engine

def run(type_, out, exp=None, **kw):
    return ev.run_evaluator({"type": type_, "params": kw.pop("params", {}), "target": kw.pop("target", None),
                             "direction": kw.pop("direction", "min"), **kw}, out, exp)


def test_url_match_ignores_scheme_www_and_slash():
    r = run("url_match", "https://www.linkedin.com/company/hubspot", "http://linkedin.com/company/hubspot/", target=95)
    assert r.value == 100 and r.status == "pass"
    assert run("url_match", "linkedin.com/company/dell", "linkedin.com/company/dell-technologies").value == 0


def test_domain_mode():
    assert run("url_match", "https://hubspot.com/products", "hubspot.com", params={"mode": "domain"}).value == 100


def test_exact_match_case_and_spaces():
    assert run("exact_match", "  hubspot ", "HubSpot").value == 100
    assert run("exact_match", "hubspot", "HubSpot", params={"case_sensitive": True}).value == 0


def test_paths_and_gold_paths():
    r = run("exact_match", {"company": {"name": "Okta"}}, {"company": {"name": "Okta"}}, output_path="company.name")
    assert r.value == 100
    r = run("exact_match", {"company": {"name": "Okta"}}, {}, output_path="company.name")
    assert r.status == "skipped"


def test_precision_recall():
    assert run("list_precision", ["Reddit", "Nike"], ["Reddit", "Shopify"]).value == 50
    assert run("list_recall", "Reddit, Shopify, DoorDash", ["Reddit", "Shopify", "WWF", "Eventbrite"]).value == 50


def test_wer():
    assert round(run("word_error_rate", "the cat sat", "the cat sat on").value, 1) == 25.0


def test_search_metrics():
    assert run("hit_at_k", ["b", "a"], ["a"], params={"k": 1}).value == 0
    assert run("hit_at_k", ["b", "a"], ["a"], params={"k": 2}).value == 100
    assert run("reciprocal_rank", ["b", "a"], ["a"]).value == 50


def test_not_contains_and_regex():
    r = run("not_contains", "call me at 555-123-4567", params={"patterns": [r"\d{3}-\d{3}-\d{4}"]})
    assert r.value == 0
    assert run("regex_match", "https://x.com", params={"pattern": r"^https://"}).value == 100


def test_evaluator_crash_is_error_not_fail():
    r = run("regex_match", "x", params={"pattern": "("})
    assert r.status == "error"


def test_latency_without_value_is_skipped():
    assert run("latency", "x").status == "skipped"


def test_manual_values():
    assert ev.manual_value({"type": "rubric"}, {"rating": 4}) == 80
    assert ev.manual_value({"type": "manual_ratio"}, {"numerator": 3, "denominator": 4}) == 75


def test_sdk_copy_is_in_sync():
    here = os.path.dirname(__file__)
    a = open(os.path.join(here, "..", "app", "evaluators.py")).read()
    b = open(os.path.join(here, "..", "..", "sdk", "python", "qualityhub", "evaluators.py")).read()
    assert a == b, "copy backend/app/evaluators.py to sdk/python/qualityhub/evaluators.py"


# ------------------------------------------------------------------ API flow

def test_full_flow():
    a = c.post("/api/agents", json={"name": "Test agent"}).json()
    aid, key = a["id"], a["api_key"]
    e1 = c.post(f"/api/agents/{aid}/evaluators", json={"name": "Name", "type": "exact_match", "output_path": "name"}).json()
    e2 = c.post(f"/api/agents/{aid}/evaluators", json={"name": "Quality", "type": "rubric", "output_path": "name"}).json()
    e3 = c.post(f"/api/agents/{aid}/evaluators", json={"name": "Has name", "type": "not_blank", "output_path": "name"}).json()
    assert e1["target"] == 98 and e1["direction"] == "min"

    gold = "key,input.company,expected.name\nAcme,Acme,Acme Inc\nGlobex,Globex,Globex\n"
    g = c.post(f"/api/agents/{aid}/goldsets", data={"name": "g1"}, files={"file": ("g.csv", gold)}).json()
    assert g["items"] == 2

    outs = "key,output.name,latency_ms\nAcme,Acme Inc,120\nGlobex,Globex Corp,90\nUnknown,X,10\n"
    b = c.post(f"/api/agents/{aid}/batches", data={"name": "run 1", "gold_set_id": g["id"]},
               files={"file": ("o.csv", outs)}).json()
    assert b["runs"] == 3 and b["unmatched_keys"] == ["Unknown"]

    rep = c.get(f"/api/batches/{b['id']}/report").json()
    name = next(m for m in rep["metrics"] if m["evaluator_id"] == e1["id"])
    assert name["value"] == 50 and name["status"] == "fail"
    assert rep["pending_manual"] == 3

    q = c.get(f"/api/batches/{b['id']}/manual-queue").json()
    assert len(q) == 3 and q[0]["gold_value"] == "Acme Inc"
    r = c.post(f"/api/results/{q[0]['result_id']}/manual", json={"rating": 4}, headers={"X-User": "qc"}).json()
    assert r["value"] == 80
    assert c.post(f"/api/results/{q[1]['result_id']}/manual", json={"rating": 9}).status_code == 400

    # live ingest via SDK key, linked to gold by gold_key
    res = c.post("/api/ingest", headers={"X-API-Key": key}, json={"runs": [
        {"output": {"name": "Acme Inc"}, "gold_key": "acme", "latency_ms": 50},
        {"output": {"name": ""}}]}).json()
    assert res["accepted"] == 2
    live = c.get(f"/api/agents/{aid}/live").json()
    assert live["runs"] == 2
    has = next(m for m in live["metrics"] if m["evaluator_id"] == e3["id"])
    assert has["value"] == 50
    assert c.post("/api/ingest", headers={"X-API-Key": "nope"}, json={"runs": []}).status_code == 401

    # toggle off -> not evaluated on new runs
    c.patch(f"/api/evaluators/{e3['id']}", json={"enabled": False})
    cfg = c.get("/api/sdk/config", headers={"X-API-Key": key}).json()
    assert [x["name"] for x in cfg["evaluators"]] == ["Name"]  # rubric is manual, Has name is off

    # changing logic bumps the version
    v = c.patch(f"/api/evaluators/{e1['id']}", json={"target": 90}).json()
    assert v["version"] == 2

    # SDK downloads contain config with the key
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/api/agents/{aid}/sdk/python").content))
    cfg = json.loads(z.read("qualityhub-python/qualityhub/qualityhub.json"))
    assert cfg["api_key"] == key and "qualityhub-python/qualityhub/evaluators.py" in z.namelist()
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/api/agents/{aid}/sdk/js").content))
    assert "qualityhub-js/index.js" in z.namelist()

    ov = c.get("/api/overview").json()
    assert any(o["agent"]["id"] == aid for o in ov)


# ------------------------------------------------------------------ check against: lists, values, input

def test_star_path_collects_every_item():
    out = {"conditions": [{"fid": "seniority", "vals": ["VP"]}, {"fid": "industry", "vals": ["Banking", "Retail"]}]}
    assert ev.get_path(out, "conditions.*.fid") == ["seniority", "industry"]
    assert ev.get_path(out, "conditions.*.vals.*") == ["VP", "Banking", "Retail"]
    assert ev.get_path({"conditions": []}, "conditions.*.fid") == []


def test_in_list_against_fixed_values_and_input():
    out = {"conditions": [{"fid": "seniority"}, {"fid": "made_up"}]}
    r = run("in_list", out, None, output_path="conditions.*.fid", expected_source="values",
            expected_value=["seniority", "industry"], target=100)
    assert r.value == 50 and r.status == "fail" and "made_up" in r.reason
    assert run("in_list", {"conditions": []}, None, output_path="conditions.*.fid", expected_source="values",
               expected_value=["seniority"]).value == 100
    r = ev.run_evaluator({"type": "exact_match", "output_path": "query", "expected_source": "input", "expected_path": "prompt",
                          "params": {}}, {"query": "Find VPs"}, None, {"input": {"prompt": "find vps"}})
    assert r.value == 100


def test_in_list_with_labeled_values():
    out = {"Values": "Seniority Level: VP, Director | Department: Sales (All) | Total Years of Experience: Min 11"}
    assert ev.labeled_values(out["Values"]) == ["VP", "Director", "Sales (All)", "Min 11"]
    r = run("in_list", out, None, output_path="Values", expected_source="values",
            expected_value=["VP", "Director", "Sales (All)"], params={"item_format": ev.LABELED}, target=100)
    assert r.value == 75 and "Min 11" in r.reason and "Seniority" not in r.reason
    # without the option the labels are part of each value, so nothing matches
    assert run("in_list", out, None, output_path="Values", expected_source="values",
               expected_value=["VP", "Director", "Sales (All)"]).value < 75
    assert run("in_list", {"Values": ""}, None, output_path="Values", expected_source="values", expected_value=["VP"],
               params={"item_format": ev.LABELED}).value == 100


def test_reference_file_mapped_to_a_column():
    a = c.post("/api/agents", json={"name": "List check agent"}).json()
    schema = {"filters": [{"fid": "seniority", "name": "Seniority Level"}, {"fid": "industry", "name": "Industry"},
                          {"fid": "department", "name": "Department"}]}
    r = c.post(f"/api/agents/{a['id']}/lists", files={"file": ("schema.json", json.dumps(schema), "application/json")})
    assert r.status_code == 200 and r.json()["name"] == "schema"
    cols = {x["path"]: x for x in r.json()["columns"]}
    assert cols["filters.*.fid"]["count"] == 3 and cols["filters.*.name"]["examples"][0] == "Seniority Level"
    sheet = "Filter,Group\nSeniority Level,Lead\nIndustry,Account\n"
    t = c.post(f"/api/agents/{a['id']}/lists", files={"file": ("filters.csv", sheet, "text/csv")}).json()
    assert t["kind"] == "table" and [x["label"] for x in t["columns"]] == ["Filter", "Group"]
    pasted = c.post(f"/api/agents/{a['id']}/lists", data={"name": "Entities", "text": "Lead\nAccount\nLead"}).json()
    assert pasted["columns"][0]["count"] == 2
    lid = r.json()["id"]

    no_col = c.post(f"/api/agents/{a['id']}/evaluators", json={"name": "x", "type": "in_list", "expected_source": "list", "reference_list_id": lid})
    assert no_col.status_code == 400 and "column" in no_col.json()["detail"]
    e = c.post(f"/api/agents/{a['id']}/evaluators", json={
        "name": "Filters are real", "type": "in_list", "output_path": "conditions.*.fid",
        "expected_source": "list", "reference_list_id": lid, "reference_column": "filters.*.fid", "target": 100}).json()
    assert e["reference_list_name"] == "schema" and e["reference_column"] == "filters.*.fid"

    t = c.post("/api/evaluators/test", json={"type": "in_list", "output_path": "conditions.*.fid", "expected_source": "list",
                                             "reference_list_id": lid, "reference_column": "filters.*.fid",
                                             "output": {"conditions": [{"fid": "industry"}]}}).json()
    assert t["value"] == 100

    key = c.get(f"/api/agents/{a['id']}").json()["api_key"]
    ing = c.post("/api/ingest", headers={"X-API-Key": key}, json={"runs": [{"output": {"conditions": [{"fid": "industry"}, {"fid": "nope"}]}}]})
    res = c.get(f"/api/runs/{ing.json()['run_ids'][0]}").json()["results"]
    assert res[0]["value"] == 50 and "nope" in res[0]["reason"]

    assert c.delete(f"/api/lists/{lid}").status_code == 400  # still used
    cfg = c.get("/api/sdk/config", headers={"X-API-Key": key}).json()
    assert cfg["evaluators"][0]["expected_value"] == ["seniority", "industry", "department"]


def test_same_items_ignores_order():
    assert run("same_items", ["b", "a"], ["A", "B"]).value == 100
    r = run("same_items", ["a", "c"], ["a", "b"])
    assert r.value == 0 and "missing b" in r.reason and "extra c" in r.reason


def test_fields_and_preview_use_gold_when_no_runs():
    a = c.post("/api/agents", json={"name": "Guided builder agent"}).json()
    gold = [{"key": "G1", "input": {"prompt": "Find VPs"}, "expected": {"primary_entity": "Lead", "conditions": [{"fid": "seniority", "vals": ["VP"]}]}},
            {"key": "G2", "input": {"prompt": "Find banks"}, "expected": {"primary_entity": "Account", "conditions": [{"fid": "industry", "vals": ["Banking"]}]}}]
    c.post(f"/api/agents/{a['id']}/goldsets", data={"name": "g"}, files={"file": ("g.json", json.dumps(gold), "application/json")})
    fields = {f["path"]: f for f in c.get(f"/api/agents/{a['id']}/fields").json()["fields"]}
    assert fields["primary_entity"]["kind"] == "text" and fields["conditions"]["kind"] == "list_objects"
    assert fields["conditions.*.fid"]["each_item"] and fields["conditions.*.vals"]["kind"] == "list"
    p = c.post(f"/api/agents/{a['id']}/evaluators/preview", json={
        "type": "in_list", "output_path": "conditions.*.fid", "expected_source": "values", "expected_values": ["seniority"]}).json()
    assert p["cases"] == 2 and p["counts"] == {"pass": 1, "fail": 1, "skipped": 0, "error": 0, "pending": 0}
    assert "gold answers" in p["sample"] and p["examples"][0]["status"] == "fail"
    # a check against the gold set cannot be tried on the gold answers themselves
    g = c.post(f"/api/agents/{a['id']}/evaluators/preview", json={"type": "exact_match", "output_path": "primary_entity"}).json()
    assert g["cases"] == 0 and "No agent outputs yet" in g["message"]


# ------------------------------------------------------------------ rule files (any agent)

def test_rule_engine_generic_rules():
    rules = {"fields": {
        "status": {"required": True, "allowed": ["Approved", "Rejected"]},
        "score": {"type": "number", "min": 0, "max": 100},
        "items.*.code": {"pattern": r"^[A-Z]{3}$"},
        "items.*.qty": [{"type": "integer", "min": 1}, {"when": {"kind": "bulk"}, "min": 10}],
        "items.*.lo": {"lte": "hi"},
        "items.*.unit": {"depends_on": {"table": "catalog", "key": "code", "field": "code", "rule": "units"}},
        "note": {"deterministic": False, "required": True},
    }, "catalog": [{"code": "ABC", "units": ["kg", "g"]}]}
    good = {"status": "Approved", "score": 80, "items": [{"code": "ABC", "qty": 2, "lo": 1, "hi": 2, "unit": "kg"}]}
    assert ev.rule_problems(good, rules)["problems"] == []
    bad = {"status": "Maybe", "score": 120, "items": [{"code": "abc", "qty": 1.5, "lo": 3, "hi": 2},
                                                      {"code": "ABC", "qty": 5, "kind": "bulk", "unit": "lb"}]}
    probs = " | ".join(ev.rule_problems(bad, rules)["problems"])
    for bit in ("Maybe not allowed", "120 above 100", "abc does not match", "1.5 is not a whole number",
                "items[2].qty: 5 below 10", "3 > hi 2", "lb not allowed"):
        assert bit in probs, bit
    assert ev.rule_problems(bad, rules, only="status")["checked"] == 1


def test_rules_from_sheet_and_follows_rules_evaluator():
    a = c.post("/api/agents", json={"name": "Invoice checker"}).json()
    sheet = "field,required,type,allowed,min,max\nstatus,yes,text,Approved; Rejected,,\nscore,,number,,0,100\n"
    r = c.post(f"/api/agents/{a['id']}/lists", files={"file": ("invoice-rules.csv", sheet, "text/csv")}).json()
    assert r["is_rules"] and [f["path"] for f in r["rule_fields"]] == ["status", "score"]
    assert "one of Approved, Rejected" in r["rule_fields"][0]["rule"]

    gold = [{"key": "I1", "expected": {"status": "Approved", "score": 90}}, {"key": "I2", "expected": {"status": "Paid", "score": 50}}]
    g = c.post(f"/api/agents/{a['id']}/goldsets", data={"name": "g"}, files={"file": ("g.json", json.dumps(gold), "application/json")}).json()
    assert g["rule_check"]["failing"] == 1 and g["rule_check"]["examples"][0]["key"] == "I2"

    e = c.post(f"/api/agents/{a['id']}/evaluators", json={"name": "Follows rules", "type": "follows_rules",
                                                         "expected_source": "list", "reference_list_id": r["id"]})
    assert e.status_code == 200
    key = c.get(f"/api/agents/{a['id']}").json()["api_key"]
    run_id = c.post("/api/ingest", headers={"X-API-Key": key}, json={"runs": [{"output": {"status": "Paid", "score": 150}}]}).json()["run_ids"][0]
    res = c.get(f"/api/runs/{run_id}").json()["results"][0]
    assert res["status"] == "fail" and res["value"] == 0 and "Paid not allowed" in res["reason"]
    assert c.delete(f"/api/lists/{r['id']}").status_code == 400  # in use

    plain = c.post(f"/api/agents/{a['id']}/lists", files={"file": ("x.json", json.dumps({"codes": ["A", "B"]}), "application/json")}).json()
    bad = c.post(f"/api/agents/{a['id']}/evaluators", json={"name": "y", "type": "follows_rules", "expected_source": "list",
                                                           "reference_list_id": plain["id"]})
    assert bad.status_code == 400 and "not a rule file" in bad.json()["detail"]


def test_single_value_checks_match_any_value_of_a_column():
    names = ["Seniority Level", "Industry", "Department"]
    r = run("exact_match", {"f": "industry"}, None, output_path="f", expected_source="list", expected_value=names, target=98)
    assert r.status == "pass" and "is in the list" in r.reason
    r = run("exact_match", {"f": "Persona"}, None, output_path="f", expected_source="values", expected_value=names, target=98)
    assert r.status == "fail" and "not in the list: Persona" in r.reason
    assert run("exact_match", {"f": ""}, None, output_path="f", expected_source="list", expected_value=names).value == 100
    assert run("exact_match", {}, None, output_path="f", expected_source="list", expected_value=names).status == "skipped"
    r = run("exact_match", {"f": "Industry; Persona; Department"}, None, output_path="f", expected_source="list", expected_value=names)
    assert round(r.value, 1) == 66.7 and "not in the list: Persona" in r.reason
    r = run("exact_match", {"f": "Industry › Sub; Department"}, None, output_path="f", expected_source="list", expected_value=names,
            params={"match": "contains"})
    assert r.value == 100
    assert run("url_match", "https://www.hubspot.com/", None, expected_source="values",
               expected_value=["salesforce.com", "hubspot.com"], params={"mode": "domain"}).value == 100


def test_result_forms_score_pass_fail_count():
    a = c.post("/api/agents", json={"name": "Result form agent"}).json()
    base = {"type": "in_list", "output_path": "f", "expected_source": "values", "expected_values": ["a", "b"]}
    out = {"f": ["a", "x", "y"]}
    for form, value, status in (("score", 33.3333, "fail"), ("pass_fail", 0, "fail"), ("count", 2, "fail")):
        r = c.post("/api/evaluators/test", json={**base, "result_form": form, "output": out}).json()
        assert (round(r["value"], 4), r["status"]) == (value, status), form
    e = c.post(f"/api/agents/{a['id']}/evaluators", json={**base, "name": "Wrong values", "result_form": "count"}).json()
    assert e["direction"] == "max" and e["target"] == 0 and e["unit"] == "count"
    bad = c.post(f"/api/agents/{a['id']}/evaluators", json={"name": "l", "type": "latency", "result_form": "count"})
    assert bad.status_code == 400


def test_precision_pooled_vs_average_and_only_where():
    a = c.post("/api/agents", json={"name": "Pooling agent"}).json()
    gold = [{"key": "A", "expected": {"conditions": [{"fid": "x", "status": "Applied"}]}},
            {"key": "B", "expected": {"conditions": [{"fid": f, "status": "Applied"} for f in "pqrstu"]}}]
    g = c.post(f"/api/agents/{a['id']}/goldsets", data={"name": "g"}, files={"file": ("g.json", json.dumps(gold), "application/json")}).json()
    # A: 1 predicted, wrong (0%). B: 6 predicted, all right, plus one unresolved condition (100% when only Applied count)
    outs = [{"key": "A", "output": {"conditions": [{"fid": "y", "status": "Applied"}]}},
            {"key": "B", "output": {"conditions": [{"fid": f, "status": "Applied"} for f in "pqrstu"] + [{"fid": "zz", "status": "Unresolved"}]}}]
    base = {"type": "list_precision", "output_path": "conditions.*.fid", "target": 80}
    e_avg = c.post(f"/api/agents/{a['id']}/evaluators", json={**base, "name": "avg", "params": {"where": {"status": "Applied"}}}).json()
    e_pool = c.post(f"/api/agents/{a['id']}/evaluators", json={**base, "name": "pooled", "params": {"where": {"status": "Applied"}, "combine": "pooled"}}).json()
    e_all = c.post(f"/api/agents/{a['id']}/evaluators", json={**base, "name": "all conditions", "params": {"combine": "pooled"}}).json()
    b = c.post(f"/api/agents/{a['id']}/batches", data={"name": "run 1", "gold_set_id": g["id"]},
               files={"file": ("o.json", json.dumps(outs), "application/json")}).json()
    metrics = {m["evaluator_id"]: m["value"] for m in c.get(f"/api/batches/{b['id']}/report").json()["metrics"]}
    assert metrics[e_avg["id"]] == 50            # (0% + 100%) / 2
    assert round(metrics[e_pool["id"]], 2) == 85.71  # 6 TP / (6 TP + 1 FP)
    assert metrics[e_all["id"]] == 75             # 6 / (6 + 2): the unresolved 'zz' counts when not filtered
    p = c.post(f"/api/agents/{a['id']}/evaluators/preview", json={**base, "params": {"where": {"status": "Applied"}}}).json()
    assert p["totals"] is not None


def test_missing_field_is_skipped_not_passed():
    r = run("in_list", {"other": 1}, None, output_path="log.Filters", expected_source="values", expected_value=["a"])
    assert r.status == "skipped" and "no log.Filters" in r.reason
    assert run("in_list", {"log": {"Filters": ""}}, None, output_path="log.Filters", expected_source="values", expected_value=["a"]).value == 100


def test_input_output_definition_and_try_agent():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Fake(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"primary_entity": "Lead", "conditions": [{"fid": "seniority", "vals": ["VP"]}], "echo": body["prompt"]}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/api/interpret"

    a = c.post("/api/agents", json={"name": "IO agent"}).json()
    d = c.post("/api/io/detect", json={"input": {"prompt": "Find VPs"}, "output": {"conditions": [{"fid": "x"}]}}).json()
    assert [r["path"] for r in d["input"]] == ["prompt"] and "conditions.*.fid" in [r["path"] for r in d["output"]]

    io = c.put(f"/api/agents/{a['id']}/io", json={"input": [{"path": "prompt", "required": True}],
                                                  "output": [{"path": "primary_entity", "required": True},
                                                             {"path": "log.Filters", "type": "text"}]}).json()
    assert [f["path"] for f in io["schema"]["output"]] == ["primary_entity", "log.Filters"]
    assert c.put(f"/api/agents/{a['id']}/io", json={"output": [{"path": "x"}, {"path": "x"}]}).status_code == 400

    t = c.post(f"/api/agents/{a['id']}/try", json={"input": {"prompt": "Find VPs"}, "url": url}).json()
    assert t["status"] == 200 and t["output"]["echo"] == "Find VPs" and any(f["path"] == "conditions.*.fid" for f in t["fields"])
    assert c.get(f"/api/agents/{a['id']}").json()["endpoint_url"] == url

    # defined fields come first in the evaluator form's field list, even with no runs yet
    fields = c.get(f"/api/agents/{a['id']}/fields").json()["fields"]
    assert [f["path"] for f in fields[:2]] == ["primary_entity", "log.Filters"] and "defined" in fields[0]["sources"]
    srv.shutdown()


def test_consistency_on_qc_run_and_stability_on_live_runs():
    a = c.post("/api/agents", json={"name": "Consistency agent"}).json()
    gold = [{"key": "G1", "input": {"prompt": "Find VPs", "meta": {"consistency_group": "PARA-1"}}, "expected": {"q": "VP"}},
            {"key": "P1", "input": {"prompt": "Show me vice presidents", "meta": {"consistency_group": "PARA-1"}}, "expected": {"q": "VP"}},
            {"key": "N1", "input": {"prompt": "more than 10 years", "meta": {"consistency_group": "NUM-1"}}, "expected": {"q": "Min 11"}},
            {"key": "N2", "input": {"prompt": "at least 10 years", "meta": {"consistency_group": "NUM-1"}}, "expected": {"q": "Min 10"}},
            {"key": "X1", "input": {"prompt": "alone"}, "expected": {"q": "A"}}]
    g = c.post(f"/api/agents/{a['id']}/goldsets", data={"name": "g"}, files={"file": ("g.json", json.dumps(gold), "application/json")}).json()
    e = c.post(f"/api/agents/{a['id']}/evaluators", json={"name": "Consistency", "type": "consistency", "output_path": "q", "target": 100}).json()
    outs = [{"key": "G1", "output": {"q": "VP"}}, {"key": "P1", "output": {"q": "Director"}},      # paraphrase answered differently
            {"key": "N1", "output": {"q": "Min 11"}}, {"key": "N2", "output": {"q": "Min 10"}},   # boundary pair, correctly different
            {"key": "X1", "output": {"q": "A"}}]
    b = c.post(f"/api/agents/{a['id']}/batches", data={"name": "r", "gold_set_id": g["id"]},
               files={"file": ("o.json", json.dumps(outs), "application/json")}).json()
    runs = c.get(f"/api/agents/{a['id']}/runs?batch_id={b['id']}").json()["runs"]
    res = {r["key"]: c.get(f"/api/runs/{r['id']}").json()["results"][0] for r in runs}
    assert res["G1"]["status"] == "fail" and "differs from P1" in res["G1"]["reason"]
    assert res["N1"]["status"] == "pass" and res["N2"]["status"] == "pass" and res["X1"]["status"] == "skipped"
    metric = next(m for m in c.get(f"/api/batches/{b['id']}/report").json()["metrics"] if m["evaluator_id"] == e["id"])
    assert metric["value"] == 50  # G1, P1 wrong; N1, N2 right

    s = c.post(f"/api/agents/{a['id']}/evaluators", json={"name": "Stability", "type": "stability", "output_path": "q", "target": 100}).json()
    key = c.get(f"/api/agents/{a['id']}").json()["api_key"]
    for q in ("VP", "VP", "Director"):
        c.post("/api/ingest", headers={"X-API-Key": key}, json={"runs": [{"gold_key": "G1", "output": {"q": q}}]})
    live = c.get(f"/api/agents/{a['id']}/runs?source=sdk").json()["runs"]
    vals = sorted(next(x["value"] for x in c.get(f"/api/runs/{r['id']}").json()["results"] if x["evaluator_id"] == s["id"]) for r in live)
    assert vals == [0, 50, 50]
    p = c.post(f"/api/agents/{a['id']}/evaluators/preview", json={"type": "consistency", "output_path": "q", "target": 100}).json()
    assert p["counts"]["fail"] == 2 and p["counts"]["pass"] == 2


def test_weighted_health_components():
    a = c.post("/api/agents", json={"name": "Health agent"}).json()
    gold = [{"key": "K1", "expected": {"e": "Lead", "f": ["a", "b"]}}, {"key": "K2", "expected": {"e": "Account", "f": ["c"]}}]
    g = c.post(f"/api/agents/{a['id']}/goldsets", data={"name": "g"}, files={"file": ("g.json", json.dumps(gold), "application/json")}).json()
    c.put(f"/api/agents/{a['id']}/health", json={"components": [{"name": "Entity", "weight": 0.15}, {"name": "Filters", "weight": 0.25}, {"name": "Unused", "weight": 0.6}]})
    c.post(f"/api/agents/{a['id']}/evaluators", json={"name": "Entity accuracy", "type": "exact_match", "output_path": "e", "component": "Entity"})
    c.post(f"/api/agents/{a['id']}/evaluators", json={"name": "Filter recall", "type": "list_recall", "output_path": "f", "component": "Filters"})
    outs = [{"key": "K1", "output": {"e": "Lead", "f": ["a"]}}, {"key": "K2", "output": {"e": "Lead", "f": ["c"]}}]
    b = c.post(f"/api/agents/{a['id']}/batches", data={"name": "r", "gold_set_id": g["id"]}, files={"file": ("o.json", json.dumps(outs), "application/json")}).json()
    rep = c.get(f"/api/batches/{b['id']}/report").json()
    comp = {h["name"]: h["score"] for h in rep["health"]}
    assert comp == {"Entity": 50, "Filters": 75, "Unused": None}
    assert rep["score"] == round((0.15 * 50 + 0.25 * 75) / 0.40, 2)  # empty components share their weight
    # renaming a component keeps its evaluators; removing one clears them
    c.put(f"/api/agents/{a['id']}/health", json={"components": [{"name": "Entity & intent", "weight": 0.15, "old_name": "Entity"}]})
    evs = {e["name"]: e["component"] for e in c.get(f"/api/agents/{a['id']}/evaluators").json()}
    assert evs == {"Entity accuracy": "Entity & intent", "Filter recall": ""}


def test_preview_on_gold_answers_and_by_running_the_agent():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Agent(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"e": "Lead" if "VP" in body["prompt"] else "Account"}).encode()  # wrong for "Find banks"? no: right
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Agent)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    a = c.post("/api/agents", json={"name": "Preview agent"}).json()
    gold = [{"key": "A", "input": {"prompt": "Find VPs"}, "expected": {"e": "Lead"}},
            {"key": "B", "input": {"prompt": "Find banks"}, "expected": {"e": "Account"}},
            {"key": "C", "input": {"prompt": "Find VPs at banks"}, "expected": {"e": "Account"}}]
    c.post(f"/api/agents/{a['id']}/goldsets", data={"name": "g"}, files={"file": ("g.json", json.dumps(gold), "application/json")})
    body = {"type": "exact_match", "output_path": "e"}
    auto = c.post(f"/api/agents/{a['id']}/evaluators/preview", json=body).json()
    assert auto["cases"] == 0 and "Run the agent" in auto["message"]
    sanity = c.post(f"/api/agents/{a['id']}/evaluators/preview", json={**body, "sample": "gold"}).json()
    assert sanity["counts"]["pass"] == 3 and "sanity check" in sanity["sample"]
    assert c.post(f"/api/agents/{a['id']}/evaluators/preview", json={**body, "sample": "agent"}).status_code == 400  # no URL yet
    c.patch(f"/api/agents/{a['id']}", json={"endpoint_url": f"http://127.0.0.1:{srv.server_port}/api/interpret"})
    real = c.post(f"/api/agents/{a['id']}/evaluators/preview", json={**body, "sample": "agent", "n": 3}).json()
    assert real["cases"] == 3 and real["counts"]["pass"] == 2 and real["counts"]["fail"] == 1
    assert real["examples"][0]["key"] == "C" and "just run through the agent" in real["sample"]
    srv.shutdown()


def test_long_text_fits_columns():
    a = c.post("/api/agents", json={"name": "Long text agent"}).json()
    long_key = "K" * 400
    gold = [{"key": long_key, "expected": {"x": "a"}}]
    g = c.post(f"/api/agents/{a['id']}/goldsets", data={"name": "n" * 300}, files={"file": ("g.json", json.dumps(gold), "application/json")})
    assert g.status_code == 200
    e = c.post(f"/api/agents/{a['id']}/evaluators", json={"name": "E" * 300, "type": "exact_match", "output_path": "x"})
    assert e.status_code == 200 and len(e.json()["name"]) == 160
    key = c.get(f"/api/agents/{a['id']}").json()["api_key"]
    r = c.post("/api/ingest", headers={"X-API-Key": key}, json={"runs": [{"gold_key": long_key, "output": {"x": "a"}, "agent_version": "v" * 400}]})
    run = c.get(f"/api/runs/{r.json()['run_ids'][0]}").json()
    assert run["expected"] == {"x": "a"} and run["results"][0]["status"] == "pass"  # still matched to its gold case


def test_supabase_sign_in_invited_only(monkeypatch):
    import time
    import jwt as pyjwt
    secret = "test-secret-at-least-32-characters-long!!"
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-public-key")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", secret)
    monkeypatch.setenv("ALLOWED_EMAILS", "qc@example.com, lead@example.com")

    def token(email, exp=3600):
        return pyjwt.encode({"email": email, "aud": "authenticated", "exp": int(time.time()) + exp}, secret, algorithm="HS256")

    cfg = c.get("/api/auth/config").json()
    assert cfg == {"enabled": True, "supabase_url": "https://example.supabase.co", "anon_key": "anon-public-key", "approval": False, "self_signup": True}
    assert c.get("/api/health").status_code == 200
    assert c.get("/").status_code == 200                       # the page itself loads (it shows the sign-in screen)
    assert c.get("/api/agents").status_code == 401             # data needs a sign-in
    assert c.get("/api/guides/how-to-use").status_code == 200  # the guide doesn't
    ok = {"Authorization": f"Bearer {token('QC@example.com')}"}
    assert c.get("/api/agents", headers=ok).status_code == 200
    assert c.get("/api/agents", cookies={"qh_token": token("lead@example.com")}).status_code == 200
    stranger = c.get("/api/agents", headers={"Authorization": f"Bearer {token('someone@gmail.com')}"})
    assert stranger.status_code == 403 and "not invited" in stranger.json()["detail"]
    expired = c.get("/api/agents", headers={"Authorization": f"Bearer {token('qc@example.com', -10)}"})
    assert expired.status_code == 401 and "expired" in expired.json()["detail"]
    forged = pyjwt.encode({"email": "qc@example.com", "aud": "authenticated", "exp": int(time.time()) + 60}, "wrong-secret-wrong-secret-wrong-secret!", algorithm="HS256")
    assert c.get("/api/agents", headers={"Authorization": f"Bearer {forged}"}).status_code == 401

    a = c.post("/api/agents", headers={**ok, "X-User": "pretend"}, json={"name": "Signed-in agent"}).json()
    assert c.get(f"/api/agents/{a['id']}/audit", headers=ok).json()[0]["actor"] == "qc@example.com"  # from the login, not X-User
    key = a["api_key"]
    assert c.post("/api/ingest", headers={"X-API-Key": key}, json={"runs": [{"output": {"x": 1}}]}).status_code == 200  # agents use their key
    assert c.get("/api/me", headers=ok).json()["email"] == "qc@example.com"



def test_admin_approves_new_people(monkeypatch):
    import time
    import jwt as pyjwt
    secret = "test-secret-at-least-32-characters-long!!"
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", secret)
    monkeypatch.setenv("ADMIN_EMAILS", "boss@example.com")
    monkeypatch.delenv("ALLOWED_EMAILS", raising=False)

    def as_(email):
        t = pyjwt.encode({"email": email, "aud": "authenticated", "exp": int(time.time()) + 3600}, secret, algorithm="HS256")
        return {"Authorization": f"Bearer {t}"}

    boss, new = as_("boss@example.com"), as_("new.person@example.com")
    assert c.get("/api/auth/config").json()["approval"] is True
    # the sign-in screen asks first: no email for people without access; their request goes to the admin
    ask = c.post("/api/auth/request", json={"email": "Asker@Example.com"}).json()
    assert ask == {"send_link": False, "access": "pending"}
    assert c.post("/api/auth/request", json={"email": "boss@example.com"}).json()["send_link"] is True
    assert c.post("/api/auth/request", json={"email": "not-an-email"}).status_code == 400
    asked = [x["email"] for x in c.get("/api/access", headers=boss).json()["requests"]]
    assert "asker@example.com" in asked
    assert c.get("/api/agents", headers=boss).status_code == 200            # admins always get in
    r = c.get("/api/agents", headers=new)                                    # first sign-in asks for access
    assert r.status_code == 403 and r.json()["access"] == "pending"
    me = c.get("/api/me", headers=new).json()
    assert me["access"] == "pending" and not me["is_admin"]
    assert c.get("/api/access", headers=new).status_code == 403             # only admins manage access

    me = c.get("/api/me", headers=boss).json()
    assert me["is_admin"] and me["pending_requests"] >= 1
    req = next(x for x in c.get("/api/access", headers=boss).json()["requests"] if x["email"] == "new.person@example.com")
    assert req["status"] == "pending"
    assert c.patch(f"/api/access/{req['id']}", headers=boss, json={"status": "approved"}).json()["decided_by"] == "boss@example.com"
    assert c.get("/api/agents", headers=new).status_code == 200             # in once approved

    c.patch(f"/api/access/{req['id']}", headers=boss, json={"status": "rejected"})
    r = c.get("/api/agents", headers=new)                                    # removing access works at once
    assert r.status_code == 403 and r.json()["access"] == "rejected"

    c.post("/api/access", headers=boss, json={"email": "Later@Example.com"})  # approve before they sign in
    assert c.post("/api/auth/request", json={"email": "later@example.com"}).json()["send_link"] is True
    assert c.get("/api/agents", headers=as_("later@example.com")).status_code == 200


def test_supabase_url_keeps_only_the_project_address(monkeypatch):
    from app import auth
    for given in ("https://abcd1234.supabase.co", "https://abcd1234.supabase.co/", "https://abcd1234.supabase.co/rest/v1/",
                  "abcd1234.supabase.co", " https://abcd1234.supabase.co/auth/v1 ",
                  "https://supabase.com/dashboard/project/abcd1234/settings/api"):
        monkeypatch.setenv("SUPABASE_URL", given)
        assert auth.supabase_url() == "https://abcd1234.supabase.co", given
    monkeypatch.setenv("SUPABASE_URL", "https://auth.mycompany.com/some/path")   # a custom domain stays
    assert auth.supabase_url() == "https://auth.mycompany.com"


def test_upload_size_limit():
    from app import main
    old = main.MAX_UPLOAD_MB
    main.MAX_UPLOAD_MB = 0.001
    try:
        r = c.post("/api/io/detect", content=b"x" * 5000, headers={"Content-Type": "application/json"})
        assert r.status_code == 413
    finally:
        main.MAX_UPLOAD_MB = old


def test_hosted_hub_refuses_private_agent_urls(monkeypatch):
    from app import main
    monkeypatch.setenv("BLOCK_PRIVATE_AGENT_URLS", "1")
    a = c.post("/api/agents", json={"name": "Private URL agent"}).json()
    for url in ("http://localhost:8787/api/interpret", "http://127.0.0.1/x", "http://169.254.169.254/latest/meta-data", "http://10.0.0.5/x"):
        r = c.post(f"/api/agents/{a['id']}/try", json={"input": {"prompt": "x"}, "url": url})
        assert r.status_code == 400 and "private or local address" in r.json()["detail"], url
    assert main._private_address("https://example.com/api") is None


def test_guides_are_served_for_the_how_to_use_page():
    r = c.get("/api/guides/how-to-use")
    assert r.status_code == 200 and r.text.startswith("# How to use Quality Hub")
    assert c.get("/api/guides/rules-format").status_code == 200
    assert c.get("/api/guides/README").status_code == 404
