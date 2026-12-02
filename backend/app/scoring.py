"""Applying evaluators to runs, and rolling results up into metrics and scores."""

from collections import defaultdict
from datetime import timedelta
from statistics import mean
from typing import Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import evaluators as ev
from .models import Agent, Batch, EvalResult, Evaluator, GoldItem, Run, now


def evaluate_run(db: Session, run: Run, evals: List[Evaluator], keep_manual: bool = True) -> None:
    """(Re)score one run with the given evaluators. Manual QC entries are kept unless the evaluator changed."""
    expected = None
    if run.gold_item_id:
        gi = db.get(GoldItem, run.gold_item_id)
        expected = gi.expected if gi else None
    existing = {r.evaluator_id: r for r in run.results}
    ctx = {"latency_ms": run.latency_ms, "input": run.input, "meta": run.meta}
    for e in evals:
        if e.type in ev.GROUP_TYPES:  # scored across runs by evaluate_groups
            continue
        old = existing.get(e.id)
        if old is not None and keep_manual and old.manual_input is not None and old.evaluator_version == e.version:
            continue
        res = ev.run_evaluator(e.cfg(), run.output, expected, ctx)
        if old is None:
            old = EvalResult(run_id=run.id, evaluator_id=e.id)
            run.results.append(old)
        old.status, old.value, old.reason = res.status, res.value, res.reason
        old.detail = {k: res.detail[k] for k in ("tp", "fp", "fn") if k in res.detail} if res.detail else None
        old.evaluator_version = e.version
        old.manual_input = None
        old.created_at = now()


def evaluate_groups(db: Session, runs: List[Run], evals: List[Evaluator]) -> None:
    """Score consistency / stability evaluators over a set of runs (a QC run, or recent live runs): runs are
    grouped and compared with each other, and each run gets a result like any other evaluator."""
    group_evals = [e for e in evals if e.type in ev.GROUP_TYPES]
    if not group_evals or not runs:
        return
    gold = {gi.id: gi for gi in db.query(GoldItem).filter(GoldItem.id.in_([r.gold_item_id for r in runs if r.gold_item_id]))}
    items = [{"id": r.id, "key": r.key, "output": r.output, "input": r.input,
              "expected": gold[r.gold_item_id].expected if r.gold_item_id in gold else None,
              "gold_input": gold[r.gold_item_id].input if r.gold_item_id in gold else None} for r in runs]
    by_id = {r.id: r for r in runs}
    for e in group_evals:
        for rid, res in ev.group_outcomes(e.cfg(), items).items():
            run = by_id[rid]
            old = next((x for x in run.results if x.evaluator_id == e.id), None)
            if old is None:
                old = EvalResult(run_id=run.id, evaluator_id=e.id)
                run.results.append(old)
            old.status, old.value, old.reason, old.detail = res.status, res.value, res.reason, None
            old.evaluator_version = e.version
            old.manual_input = None
            old.created_at = now()


def live_group_runs(db: Session, agent: Agent, hours: int = 24, limit: int = 1000) -> List[Run]:
    """Recent live runs that consistency / stability compare with each other."""
    since = now() - timedelta(hours=hours)
    return (db.query(Run).filter(Run.agent_id == agent.id, Run.source == "sdk", Run.created_at >= since)
            .order_by(Run.id.desc()).limit(limit).all())


def metric_rows(db: Session, agent: Agent, run_filter) -> Dict[int, dict]:
    """Average each evaluator's value over the runs selected by run_filter (a SQLAlchemy criterion)."""
    q = (db.query(EvalResult.evaluator_id, EvalResult.status, func.count(), func.avg(EvalResult.value))
         .join(Run, Run.id == EvalResult.run_id)
         .filter(Run.agent_id == agent.id, run_filter)
         .group_by(EvalResult.evaluator_id, EvalResult.status))
    agg: Dict[int, dict] = defaultdict(lambda: {"counts": defaultdict(int), "sum": 0.0, "n": 0})
    for eid, status, n, avg in q:
        a = agg[eid]
        a["counts"][status] += n
        if avg is not None and status in ("pass", "fail"):
            a["sum"] += avg * n
            a["n"] += n
    pooled = pooled_values(db, agent, run_filter)
    out = {}
    for e in agent.evaluators:
        a = agg.get(e.id)
        value = round(a["sum"] / a["n"], 2) if a and a["n"] else None
        if e.id in pooled:
            value = pooled[e.id]
        counts = dict(a["counts"]) if a else {}
        out[e.id] = {
            "evaluator_id": e.id, "name": e.name, "type": e.type, "pillar": e.pillar,
            "target": e.target, "direction": e.direction, "in_score": e.in_score, "enabled": e.enabled, "run_batch": e.run_batch, "run_live": e.run_live,
            "unit": "count" if e.result_form == "count" else ev.TYPES.get(e.type, {}).get("unit", "%"),
            "result_form": e.result_form or "score", "component": e.component or "",
            "manual": bool(ev.TYPES.get(e.type, {}).get("manual")),
            "value": value, "scored": a["n"] if a else 0, "counts": counts,
            "status": "not_run" if value is None else ev.judge(value, e.target, e.direction),
        }
    return out


def pooled_values(db: Session, agent: Agent, run_filter) -> Dict[int, Optional[float]]:
    """For evaluators set to combine cases 'pooled': precision / recall / F1 from TP, FP and FN added up over
    all the runs, instead of the average of per-case values."""
    evs = {e.id: e for e in agent.evaluators if (e.params or {}).get("combine") == "pooled" and e.type in ev.POOLABLE
           and (e.result_form or "score") == "score"}
    if not evs:
        return {}
    totals: Dict[int, Dict[str, float]] = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    q = (db.query(EvalResult.evaluator_id, EvalResult.detail).join(Run, Run.id == EvalResult.run_id)
         .filter(Run.agent_id == agent.id, run_filter, EvalResult.evaluator_id.in_(list(evs)),
                 EvalResult.status.in_(("pass", "fail"))))
    for eid, d in q:
        for k in ("tp", "fp", "fn"):
            totals[eid][k] += (d or {}).get(k, 0)
    out = {}
    for eid, e in evs.items():
        v = ev.pooled_value(e.type, totals[eid]) if eid in totals else None
        out[eid] = round(v, 2) if v is not None else None
    return out


def _scorable(m: dict) -> bool:
    return m["in_score"] and m["enabled"] and m["value"] is not None and m["direction"] == "min" and m["unit"] == "%"


def health(agent: Agent, metrics: Dict[int, dict]) -> List[dict]:
    """Each health component's score: the mean of its in-score percentage metrics. Weights are relative, so a
    component with nothing scored yet is left out and the others share its weight."""
    out = []
    for c in agent.health_components or []:
        vals = [m["value"] for m in metrics.values() if _scorable(m) and m.get("component") == c["name"]]
        out.append({"name": c["name"], "weight": c.get("weight") or 0, "score": round(mean(vals), 2) if vals else None,
                    "metrics": len(vals), "defined": sum(1 for m in metrics.values() if m.get("component") == c["name"] and m["enabled"])})
    return out


def overall_score(agent: Agent, metrics: Dict[int, dict]) -> Optional[float]:
    """With health components: their weighted average. Without: the mean of the in-score, higher-is-better
    percentage metrics (same rule as the QC workbook)."""
    if agent.health_components:
        parts = [(c["weight"], c["score"]) for c in health(agent, metrics) if c["score"] is not None and c["weight"] > 0]
        total = sum(w for w, _ in parts)
        return round(sum(w * s for w, s in parts) / total, 2) if total else None
    vals = [m["value"] for m in metrics.values() if _scorable(m)]
    return round(mean(vals), 2) if vals else None


def batch_report(db: Session, agent: Agent, batch: Batch) -> dict:
    metrics = metric_rows(db, agent, Run.batch_id == batch.id)
    prev = (db.query(Batch).filter(Batch.agent_id == agent.id, Batch.id < batch.id)
            .order_by(Batch.id.desc()).first())
    prev_metrics = metric_rows(db, agent, Run.batch_id == prev.id) if prev else {}
    for eid, m in metrics.items():
        pm = prev_metrics.get(eid)
        m["earlier"] = pm["value"] if pm else None
        m["change"] = (round(m["value"] - pm["value"], 2) if pm and pm["value"] is not None and m["value"] is not None else None)
    score = overall_score(agent, metrics)
    prev_score = overall_score(agent, prev_metrics) if prev else None
    n_runs = db.query(func.count(Run.id)).filter(Run.batch_id == batch.id).scalar()
    pending = (db.query(func.count(EvalResult.id)).join(Run, Run.id == EvalResult.run_id)
               .filter(Run.batch_id == batch.id, EvalResult.status == "pending").scalar())
    return {
        "batch": batch_dict(batch), "previous_batch": batch_dict(prev) if prev else None,
        "score": score, "previous_score": prev_score, "health": health(agent, metrics),
        "change": round(score - prev_score, 2) if score is not None and prev_score is not None else None,
        "target": agent.overall_target, "runs": n_runs, "pending_manual": pending,
        "metrics": sorted(metrics.values(), key=lambda m: [e.id for e in agent.evaluators].index(m["evaluator_id"])),
    }


def batch_matrix(db: Session, agent: Agent, batch: Batch) -> dict:
    runs = db.query(Run).filter(Run.batch_id == batch.id).order_by(Run.id).all()
    evals = [e for e in agent.evaluators]
    rows = []
    for r in runs:
        by = {x.evaluator_id: x for x in r.results}
        rows.append({"run_id": r.id, "key": r.key, "cells": {
            str(e.id): ({"value": by[e.id].value, "status": by[e.id].status, "reason": by[e.id].reason}
                        if e.id in by else None) for e in evals}})
    return {"evaluators": [{"id": e.id, "name": e.name, "target": e.target, "direction": e.direction,
                            "unit": ev.TYPES.get(e.type, {}).get("unit", "%")} for e in evals], "rows": rows}


def live_summary(db: Session, agent: Agent, hours: int = 24) -> dict:
    since = now() - timedelta(hours=hours)
    flt = (Run.source == "sdk") & (Run.created_at >= since)
    metrics = metric_rows(db, agent, flt)
    n = db.query(func.count(Run.id)).filter(Run.agent_id == agent.id, flt).scalar()
    lat = [x for (x,) in db.query(Run.latency_ms).filter(Run.agent_id == agent.id, flt, Run.latency_ms.isnot(None))]
    lat.sort()
    p = (lambda q: round(lat[min(len(lat) - 1, int(q * len(lat)))], 1) if lat else None)
    # hourly (or daily for long windows) pass rate across all results
    bucket = "%Y-%m-%d %H:00" if hours <= 72 else "%Y-%m-%d"
    series = defaultdict(lambda: [0, 0])
    q = (db.query(Run.created_at, EvalResult.status).join(EvalResult, EvalResult.run_id == Run.id)
         .filter(Run.agent_id == agent.id, flt, EvalResult.status.in_(["pass", "fail"])))
    for ts, st in q:
        b = ts.strftime(bucket)
        series[b][1] += 1
        if st == "pass":
            series[b][0] += 1
    return {
        "hours": hours, "runs": n, "latency_p50": p(0.5), "latency_p95": p(0.95),
        "score": overall_score(agent, metrics), "health": health(agent, metrics), "live_enabled": agent.live_enabled,
        "metrics": list(metrics.values()),
        "series": [{"bucket": k, "pass_rate": round(100 * v[0] / v[1], 1), "checks": v[1]} for k, v in sorted(series.items())],
    }


def batch_dict(b: Optional[Batch]) -> Optional[dict]:
    if not b:
        return None
    return {"id": b.id, "agent_id": b.agent_id, "name": b.name, "agent_version": b.agent_version, "notes": b.notes,
            "gold_set_id": b.gold_set_id, "created_by": b.created_by, "created_at": b.created_at.isoformat() + "Z"}
