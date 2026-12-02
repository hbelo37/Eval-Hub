import io
import json
import os
import re
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import auth
from . import evaluators as ev
from . import importers, scoring
from .models import IS_SQLITE
from .models import (AccessRequest, Agent, AuditLog, Batch, EvalResult, Evaluator, GoldItem, GoldSet, ReferenceList, Run,
                     SessionLocal, init_db, new_key, now)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FRONTEND = os.path.join(ROOT, "frontend")
SDK_DIR = os.path.join(ROOT, "sdk")

app = FastAPI(title="Quality Hub", version="0.1.0")
init_db()


@app.middleware("http")
async def revalidate_frontend(request, call_next):
    """Browsers re-check the page and its files on every load, so an update shows up without a hard refresh."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


MAX_UPLOAD_MB = float(os.environ.get("MAX_UPLOAD_MB", "25"))


@app.middleware("http")
async def require_login(request: Request, call_next):
    """With Supabase sign-in on, /api calls need a signed-in, invited user (agent endpoints use their API key).
    Uploads larger than MAX_UPLOAD_MB are refused."""
    size = request.headers.get("content-length")
    if size and size.isdigit() and int(size) > MAX_UPLOAD_MB * 1024 * 1024:
        return JSONResponse({"detail": f"The upload is larger than {MAX_UPLOAD_MB:g} MB"}, status_code=413)
    path = request.url.path
    request.state.user = ""
    request.state.access = "open"
    if auth.enabled() and path.startswith("/api/") and not path.startswith(auth.OPEN_PATHS):
        try:
            email = auth.user_from_token(auth.token_from(request.headers, request.cookies))
        except auth.AuthError as e:
            return JSONResponse({"detail": str(e)}, status_code=e.status)
        status = access_status(email)
        request.state.user, request.state.access = email, status
        # /api/me still answers, so the browser can show "waiting for approval"
        if status not in ("admin", "approved") and path != "/api/me":
            return JSONResponse({"detail": ACCESS_MESSAGES[status].format(email=email), "access": status}, status_code=403)
    return await call_next(request)


ACCESS_MESSAGES = {"pending": "{email} is waiting for an admin to approve access",
                   "rejected": "{email} does not have access to this Quality Hub",
                   "not_invited": "{email} is not invited to this Quality Hub"}


def access_status(email: str) -> str:
    """admin | approved | pending | rejected | not_invited. In approval mode, the first sign-in of a new email
    records an access request for the admins."""
    if email in auth.admin_emails():
        return "admin"
    if email in auth.allowed_emails():
        return "approved"
    if not auth.approval_mode():
        return "not_invited" if auth.allowed_emails() else "approved"
    db = SessionLocal()
    try:
        row = db.query(AccessRequest).filter_by(email=email).first()
        if row:
            return row.status
        db.add(AccessRequest(email=email, status="pending"))
        try:
            db.commit()
        except IntegrityError:   # the same person's other tab got there first
            db.rollback()
            return db.query(AccessRequest).filter_by(email=email).one().status
        return "pending"
    finally:
        db.close()


def actor(request: Request, x_user: Optional[str] = Header(None)) -> str:
    """Who did it: the signed-in user, or (without sign-in) the name typed in the top bar."""
    return (getattr(request.state, "user", "") or x_user or "").strip()[:120]


@app.get("/api/auth/config")
def auth_config():
    return auth.public_config()


class SignInRequest(BaseModel):
    email: str = Field(..., max_length=255)


@app.post("/api/auth/request")
def request_sign_in(body: SignInRequest):
    """Asked by the sign-in screen before Supabase sends a link: people who may use the hub get a link; anyone else
    gets no email, and (with ADMIN_EMAILS) their access request goes to the admins' Access page."""
    email = body.email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(400, "Enter a valid email address")
    if not auth.enabled():
        return {"send_link": False, "access": "open"}
    status = access_status(email)
    return {"send_link": status in ("admin", "approved"), "access": status}


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("select 1"))
    return {"ok": True, "database": "postgres" if not IS_SQLITE else "sqlite", "sign_in": auth.enabled()}


@app.get("/api/me")
def me(request: Request, db: Session = Depends(get_db)):
    access = getattr(request.state, "access", "open")
    pending = db.query(AccessRequest).filter_by(status="pending").count() if access == "admin" else 0
    return {"email": getattr(request.state, "user", "") or None, "sign_in": auth.enabled(), "access": access,
            "is_admin": access == "admin", "pending_requests": pending}


# ---- access (approval mode): admins approve or reject the people who asked
def require_admin(request: Request):
    if getattr(request.state, "access", "") != "admin":
        raise HTTPException(403, "Only admins can manage access")


def access_row(r: AccessRequest) -> dict:
    return {"id": r.id, "email": r.email, "status": r.status, "requested_at": r.requested_at,
            "decided_at": r.decided_at, "decided_by": r.decided_by}


@app.get("/api/access", dependencies=[Depends(require_admin)])
def list_access(db: Session = Depends(get_db)):
    rows = db.query(AccessRequest).order_by(AccessRequest.requested_at.desc()).all()
    return {"requests": [access_row(r) for r in rows], "admins": sorted(auth.admin_emails()),
            "preapproved": sorted(auth.allowed_emails() - auth.admin_emails())}


class AccessIn(BaseModel):
    email: Optional[str] = None
    status: str = "approved"


def _decide(db: Session, row: AccessRequest, status: str, who: str):
    if status not in ("approved", "rejected", "pending"):
        raise HTTPException(400, "status must be approved, rejected or pending")
    row.status, row.decided_at, row.decided_by = status, now(), who
    audit(db, None, who, f"access {status}", email=row.email)


@app.post("/api/access", dependencies=[Depends(require_admin)])
def add_access(body: AccessIn, db: Session = Depends(get_db), who: str = Depends(actor)):
    """Approve an email before that person signs in."""
    email = (body.email or "").strip().lower()
    if "@" not in email:
        raise HTTPException(400, "Enter an email address")
    row = db.query(AccessRequest).filter_by(email=email).first()
    if not row:
        row = AccessRequest(email=email)
        db.add(row)
    _decide(db, row, body.status, who)
    db.commit()
    return access_row(row)


@app.patch("/api/access/{rid}", dependencies=[Depends(require_admin)])
def decide_access(rid: int, body: AccessIn, db: Session = Depends(get_db), who: str = Depends(actor)):
    row = db.get(AccessRequest, rid)
    if not row:
        raise HTTPException(404, "No such request")
    _decide(db, row, body.status, who)
    db.commit()
    return access_row(row)


@app.delete("/api/access/{rid}", dependencies=[Depends(require_admin)])
def delete_access(rid: int, db: Session = Depends(get_db), who: str = Depends(actor)):
    row = db.get(AccessRequest, rid)
    if row:
        audit(db, None, who, "access removed", email=row.email)
        db.delete(row)
        db.commit()
    return {"ok": True}


def audit(db: Session, agent_id: Optional[int], who: str, action: str, **detail):
    db.add(AuditLog(agent_id=agent_id, actor=who, action=action, detail=detail))


def get_agent(db: Session, agent_id: int) -> Agent:
    a = db.get(Agent, agent_id)
    if not a:
        raise HTTPException(404, "Agent not found")
    return a


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "agent"


# ============================================================== schemas

class AgentIn(BaseModel):
    name: str
    description: str = ""
    owner: str = ""
    overall_target: float = 75


class AgentPatch(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    owner: Optional[str] = None
    overall_target: Optional[float] = None
    live_enabled: Optional[bool] = None
    live_gold_set_id: Optional[int] = None
    endpoint_url: Optional[str] = None


class HealthComponent(BaseModel):
    name: str
    weight: float = 0
    old_name: Optional[str] = None  # set when a component is renamed, so its evaluators follow


class HealthIn(BaseModel):
    components: List[HealthComponent] = Field(default_factory=list)


class IOField(BaseModel):
    path: str
    type: str = "text"  # text | number | boolean | list | list_objects | object
    required: bool = False
    description: str = ""
    example: Any = None


class IOSchema(BaseModel):
    input: List[IOField] = Field(default_factory=list)
    output: List[IOField] = Field(default_factory=list)


class TryIn(BaseModel):
    input: Any = None
    url: str = ""


class EvaluatorIn(BaseModel):
    name: str
    type: str
    pillar: str = ""
    output_path: str = ""
    expected_path: str = ""
    expected_source: str = "gold"
    reference_list_id: Optional[int] = None
    reference_column: str = ""
    expected_values: List[str] = Field(default_factory=list)
    result_form: str = "score"
    component: str = ""
    params: Dict[str, Any] = Field(default_factory=dict)
    target: Optional[float] = None
    direction: Optional[str] = None
    in_score: bool = True
    enabled: bool = True
    run_live: bool = True
    run_batch: bool = True


class EvaluatorPatch(BaseModel):
    name: Optional[str] = None
    pillar: Optional[str] = None
    output_path: Optional[str] = None
    expected_path: Optional[str] = None
    expected_source: Optional[str] = None
    reference_list_id: Optional[int] = None
    reference_column: Optional[str] = None
    expected_values: Optional[List[str]] = None
    result_form: Optional[str] = None
    component: Optional[str] = None
    params: Optional[Dict[str, Any]] = None
    target: Optional[float] = None
    direction: Optional[str] = None
    in_score: Optional[bool] = None
    enabled: Optional[bool] = None
    run_live: Optional[bool] = None
    run_batch: Optional[bool] = None
    position: Optional[int] = None


class EvaluatorTest(BaseModel):
    type: str
    output_path: str = ""
    expected_path: str = ""
    expected_source: str = "gold"
    reference_list_id: Optional[int] = None
    reference_column: str = ""
    expected_values: List[str] = Field(default_factory=list)
    result_form: str = "score"
    component: str = ""
    params: Dict[str, Any] = Field(default_factory=dict)
    target: Optional[float] = None
    direction: Optional[str] = None
    output: Any = None
    expected: Any = None
    input: Any = None
    agent_id: Optional[int] = None
    latency_ms: Optional[float] = None


class ManualScore(BaseModel):
    rating: Optional[float] = None
    numerator: Optional[float] = None
    denominator: Optional[float] = None
    count: Optional[float] = None
    value: Optional[float] = None
    note: str = ""


class IngestRun(BaseModel):
    input: Any = None
    output: Any = None
    gold_key: Optional[str] = None
    latency_ms: Optional[float] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    agent_version: Optional[str] = ""
    ts: Optional[str] = None


class IngestBody(BaseModel):
    runs: List[IngestRun]


# ============================================================== serializers

def agent_dict(a: Agent, with_key: bool = False) -> dict:
    d = {"id": a.id, "slug": a.slug, "name": a.name, "description": a.description, "owner": a.owner,
         "overall_target": a.overall_target, "live_enabled": a.live_enabled, "live_gold_set_id": a.live_gold_set_id,
         "endpoint_url": a.endpoint_url or "", "health_components": a.health_components or [],
         "created_at": a.created_at.isoformat() + "Z"}
    if with_key:
        d["api_key"] = a.api_key
    return d


def evaluator_dict(e: Evaluator) -> dict:
    t = ev.TYPES.get(e.type, {})
    return {"id": e.id, "agent_id": e.agent_id, "name": e.name, "type": e.type, "type_label": t.get("label", e.type),
            "manual": bool(t.get("manual")), "unit": "count" if e.result_form == "count" else t.get("unit", "%"),
            "result_form": e.result_form or "score", "result_forms": ev.result_forms(e.type), "component": e.component or "", "needs_expected": bool(t.get("needs_expected")),
            "pillar": e.pillar, "output_path": e.output_path, "expected_path": e.expected_path,
            "expected_source": e.expected_source or "gold", "reference_list_id": e.reference_list_id,
            "reference_list_name": e.reference_list.name if e.reference_list else None,
            "reference_column": e.reference_column or "",
            "expected_values": e.expected_values or [], "params": e.params or {},
            "target": e.target, "direction": e.direction, "in_score": e.in_score, "enabled": e.enabled,
            "run_live": e.run_live, "run_batch": e.run_batch, "version": e.version, "position": e.position,
            "updated_at": e.updated_at.isoformat() + "Z"}


# ============================================================== agents

@app.get("/api/evaluator-types")
def evaluator_types():
    return ev.type_catalog()


@app.get("/api/agents")
def list_agents(db: Session = Depends(get_db)):
    return [agent_dict(a) for a in db.query(Agent).order_by(Agent.id)]


@app.post("/api/agents")
def create_agent(body: AgentIn, db: Session = Depends(get_db), who: str = Depends(actor)):
    slug, base, i = slugify(body.name), slugify(body.name), 2
    while db.query(Agent).filter_by(slug=slug).first():
        slug, i = f"{base}-{i}", i + 1
    a = Agent(slug=slug, **body.model_dump())
    db.add(a)
    db.flush()
    audit(db, a.id, who, "created agent")
    db.commit()
    return agent_dict(a, with_key=True)


@app.get("/api/agents/{agent_id}")
def get_agent_route(agent_id: int, db: Session = Depends(get_db)):
    return agent_dict(get_agent(db, agent_id), with_key=True)


@app.patch("/api/agents/{agent_id}")
def patch_agent(agent_id: int, body: AgentPatch, db: Session = Depends(get_db), who: str = Depends(actor)):
    a = get_agent(db, agent_id)
    changes = body.model_dump(exclude_unset=True)
    for k, v in changes.items():
        setattr(a, k, v)
    audit(db, a.id, who, "updated agent", **changes)
    db.commit()
    return agent_dict(a, with_key=True)


@app.put("/api/agents/{agent_id}/health")
def put_health(agent_id: int, body: HealthIn, db: Session = Depends(get_db), who: str = Depends(actor)):
    """The agent's health components and weights. Renamed components keep their evaluators; evaluators of a
    removed component no longer count toward health until they are given another one."""
    a = get_agent(db, agent_id)
    names = [c.name.strip() for c in body.components]
    if any(not n for n in names):
        raise HTTPException(400, "Every component needs a name")
    if len(set(names)) != len(names):
        raise HTTPException(400, "Two components have the same name")
    if any(c.weight < 0 for c in body.components):
        raise HTTPException(400, "Weights cannot be negative")
    renames = {c.old_name: c.name.strip() for c in body.components if c.old_name and c.old_name != c.name.strip()}
    for e in a.evaluators:
        if e.component in renames:
            e.component = renames[e.component]
        elif e.component and e.component not in names:
            e.component = ""
    a.health_components = [{"name": c.name.strip(), "weight": c.weight} for c in body.components]
    audit(db, a.id, who, "updated health weights", components={c.name: c.weight for c in body.components})
    db.commit()
    return agent_dict(a, with_key=True)


@app.post("/api/agents/{agent_id}/rotate-key")
def rotate_key(agent_id: int, db: Session = Depends(get_db), who: str = Depends(actor)):
    a = get_agent(db, agent_id)
    a.api_key = new_key()
    audit(db, a.id, who, "rotated API key")
    db.commit()
    return agent_dict(a, with_key=True)


@app.delete("/api/agents/{agent_id}")
def delete_agent(agent_id: int, db: Session = Depends(get_db)):
    db.delete(get_agent(db, agent_id))
    db.commit()
    return {"ok": True}


@app.get("/api/overview")
def overview(db: Session = Depends(get_db)):
    out = []
    for a in db.query(Agent).order_by(Agent.id):
        latest = db.query(Batch).filter_by(agent_id=a.id).order_by(Batch.id.desc()).first()
        rep = scoring.batch_report(db, a, latest) if latest else None
        live = scoring.live_summary(db, a, 24)
        mets = rep["metrics"] if rep else []
        out.append({
            "agent": agent_dict(a),
            "evaluators": len(a.evaluators), "evaluators_enabled": sum(1 for e in a.evaluators if e.enabled),
            "gold_sets": db.query(func.count(GoldSet.id)).filter_by(agent_id=a.id).scalar(),
            "latest_batch": rep["batch"] if rep else None,
            "score": rep["score"] if rep else None, "change": rep["change"] if rep else None,
            "passing": sum(1 for m in mets if m["status"] == "pass"),
            "failing": sum(1 for m in mets if m["status"] == "fail"),
            "not_run": sum(1 for m in mets if m["status"] == "not_run" and m["enabled"] and m["run_batch"]),
            "pending_manual": rep["pending_manual"] if rep else 0,
            "live_runs_24h": live["runs"], "live_score_24h": live["score"],
        })
    return out


@app.get("/api/agents/{agent_id}/audit")
def agent_audit(agent_id: int, db: Session = Depends(get_db)):
    rows = db.query(AuditLog).filter_by(agent_id=agent_id).order_by(AuditLog.id.desc()).limit(100)
    return [{"actor": r.actor, "action": r.action, "detail": r.detail, "at": r.created_at.isoformat() + "Z"} for r in rows]


# ============================================================== evaluators

@app.get("/api/agents/{agent_id}/evaluators")
def list_evaluators(agent_id: int, db: Session = Depends(get_db)):
    return [evaluator_dict(e) for e in get_agent(db, agent_id).evaluators]


SOURCES = ("gold", "list", "values", "input", "none")


def _validate_eval(type_: str, direction: Optional[str]):
    if type_ not in ev.TYPES:
        raise HTTPException(400, f"Unknown evaluator type '{type_}'")
    if direction and direction not in ("min", "max"):
        raise HTTPException(400, "direction must be 'min' (at least target) or 'max' (at most target)")


def _validate_form(type_: str, form: Optional[str]):
    if form and form not in ev.result_forms(type_):
        raise HTTPException(400, f"{ev.TYPES[type_]['label']} can report as: {', '.join(ev.result_forms(type_))}")


def _form_defaults(form: Optional[str], direction: str, target: Optional[float]):
    """(direction, default target) for a result form: a count passes at most N problems, pass/fail at least N% of cases."""
    if form == "count":
        return "max", 0
    if form == "pass_fail":
        return "min", 90
    return direction, target


def _validate_source(db: Session, agent_id: int, source: str, list_id: Optional[int], values: List[str],
                     type_: str = "", column: str = ""):
    if source not in SOURCES:
        raise HTTPException(400, f"Check against must be one of: {', '.join(SOURCES)}")
    if type_ == "follows_rules" and source != "list":
        raise HTTPException(400, "Pick the rule file to check against")
    if source == "list":
        rl = db.get(ReferenceList, list_id) if list_id else None
        if not rl or rl.agent_id != agent_id:
            raise HTTPException(400, "Pick reference data that belongs to this agent")
        if type_ == "follows_rules":
            if not rl.is_rules:
                raise HTTPException(400, f"“{rl.name}” is not a rule file (it has no 'fields' section)")
        elif rl.data is not None and not rl.values(column):
            raise HTTPException(400, f"Pick the column of “{rl.name}” to check against" if not column
                                else f"Column '{column}' of “{rl.name}” has no values")
    if source == "values" and not values:
        raise HTTPException(400, "Enter at least one value to check against")


@app.post("/api/agents/{agent_id}/evaluators")
def create_evaluator(agent_id: int, body: EvaluatorIn, db: Session = Depends(get_db), who: str = Depends(actor)):
    a = get_agent(db, agent_id)
    _validate_eval(body.type, body.direction)
    _validate_source(db, a.id, body.expected_source, body.reference_list_id, body.expected_values, body.type, body.reference_column)
    t = ev.TYPES[body.type]
    _validate_form(body.type, body.result_form)
    data = body.model_dump()
    if body.expected_source != "list":
        data["reference_list_id"] = None
    data["direction"], default = _form_defaults(body.result_form, body.direction or t.get("direction", "min"), t.get("target"))
    data["target"] = body.target if body.target is not None else default
    pos = (max([e.position for e in a.evaluators], default=0) + 1)
    e = Evaluator(agent_id=a.id, position=pos, **data)
    db.add(e)
    db.flush()
    audit(db, a.id, who, f"created evaluator {e.name}")
    db.commit()
    return evaluator_dict(e)


@app.patch("/api/evaluators/{eid}")
def patch_evaluator(eid: int, body: EvaluatorPatch, db: Session = Depends(get_db), who: str = Depends(actor)):
    e = db.get(Evaluator, eid)
    if not e:
        raise HTTPException(404, "Evaluator not found")
    changes = body.model_dump(exclude_unset=True)
    _validate_eval(e.type, changes.get("direction"))
    if "result_form" in changes:
        _validate_form(e.type, changes["result_form"])
        changes["direction"] = _form_defaults(changes["result_form"], ev.TYPES[e.type].get("direction", "min"), None)[0]
    src = changes.get("expected_source", e.expected_source or "gold")
    _validate_source(db, e.agent_id, src, changes.get("reference_list_id", e.reference_list_id),
                     changes.get("expected_values", e.expected_values or []), e.type,
                     changes.get("reference_column", e.reference_column or ""))
    if src != "list":
        changes["reference_list_id"] = None
    logic_changed = any(k in changes and changes[k] != getattr(e, k)
                        for k in ("output_path", "expected_path", "expected_source", "reference_list_id", "reference_column",
                                  "expected_values", "result_form", "params", "target", "direction"))
    for k, v in changes.items():
        setattr(e, k, v)
    if logic_changed:
        e.version += 1
    e.updated_at = now()
    if "enabled" in changes:
        audit(db, e.agent_id, who, f"{'enabled' if e.enabled else 'disabled'} evaluator {e.name}")
    else:
        audit(db, e.agent_id, who, f"edited evaluator {e.name}", **{k: v for k, v in changes.items() if k != 'params'})
    db.commit()
    return evaluator_dict(e)


@app.delete("/api/evaluators/{eid}")
def delete_evaluator(eid: int, db: Session = Depends(get_db), who: str = Depends(actor)):
    e = db.get(Evaluator, eid)
    if not e:
        raise HTTPException(404, "Evaluator not found")
    audit(db, e.agent_id, who, f"deleted evaluator {e.name}")
    db.delete(e)
    db.commit()
    return {"ok": True}


@app.post("/api/evaluators/test")
def test_evaluator(body: EvaluatorTest, db: Session = Depends(get_db)):
    _validate_eval(body.type, body.direction)
    cfg = _resolved_cfg(db, body)
    return ev.run_evaluator(cfg, body.output, body.expected, {"latency_ms": body.latency_ms, "input": body.input}).to_dict()


# ============================================================== guided builder: fields and preview

def _kind(v: Any) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, dict):
        return "object"
    if isinstance(v, list):
        return "list_objects" if any(isinstance(x, dict) for x in v) else "list"
    return "text"


def _walk(v: Any, path: str, acc: Dict[str, dict], source: str, depth: int = 0) -> None:
    if path:
        f = acc.setdefault(path, {"path": path, "kinds": {}, "examples": [], "sources": []})
        k = _kind(v)
        if v is not None and v != "" and v != []:
            f["kinds"][k] = f["kinds"].get(k, 0) + 1
            ex = v if k not in ("object", "list_objects") else None
            if ex is not None and ex not in f["examples"] and len(f["examples"]) < 3:
                f["examples"].append(ex)
        if source not in f["sources"]:
            f["sources"].append(source)
    if depth > 4:
        return
    if isinstance(v, dict):
        for k2, x in v.items():
            _walk(x, f"{path}.{k2}" if path else str(k2), acc, source, depth + 1)
    elif isinstance(v, list) and any(isinstance(x, dict) for x in v):
        for x in v[:20]:
            if isinstance(x, dict):
                for k2, y in x.items():
                    _walk(y, f"{path}.*.{k2}", acc, source, depth + 1)


@app.get("/api/agents/{agent_id}/fields")
def agent_fields(agent_id: int, db: Session = Depends(get_db)):
    """Fields seen in recent agent outputs and in the gold set, for picking what to evaluate."""
    a = get_agent(db, agent_id)
    acc: Dict[str, dict] = {}
    for r in db.query(Run).filter(Run.agent_id == a.id, Run.output.isnot(None)).order_by(Run.id.desc()).limit(30):
        _walk(r.output, "", acc, "output")
    gid = a.live_gold_set_id or (db.query(GoldSet.id).filter_by(agent_id=a.id).order_by(GoldSet.id.desc()).scalar())
    if gid:
        for gi in db.query(GoldItem).filter_by(gold_set_id=gid).limit(60):
            _walk(gi.expected, "", acc, "gold")
    fields = []
    for f in acc.values():
        kinds = f.pop("kinds")
        f["kind"] = max(kinds, key=kinds.get) if kinds else "text"
        f["each_item"] = "*" in f["path"]
        fields.append(f)
    # fields defined on the Input & output tab come first, even before any run has them
    defined = [x for x in ((a.io_schema or {}).get("output") or []) if x.get("path")]
    seen = {f["path"]: f for f in fields}
    out = []
    for x in defined:
        f = seen.pop(x["path"], None) or {"path": x["path"], "examples": [x["example"]] if x.get("example") not in (None, "") else [],
                                          "sources": [], "kind": IO_KIND.get(x.get("type"), "text"), "each_item": "*" in x["path"]}
        out.append({**f, "sources": sorted(set(f["sources"]) | {"defined"}), "description": x.get("description", "")})
    # input fields (case inputs in the gold set and run inputs), e.g. for grouping cases by meta.consistency_group
    inp: Dict[str, dict] = {}
    for r in db.query(Run).filter(Run.agent_id == a.id).order_by(Run.id.desc()).limit(30):
        _walk(r.input, "", inp, "input")
    if gid:
        for gi in db.query(GoldItem).filter_by(gold_set_id=gid).limit(60):
            _walk(gi.input, "", inp, "gold")
    inputs = [p for p, f in inp.items() if f["kinds"] and not set(f["kinds"]) <= {"object", "list_objects"}]
    return {"fields": out + list(seen.values()), "inputs": inputs}


# ============================================================== input & output definition

IO_KIND = {"text": "text", "number": "number", "boolean": "bool", "list": "list", "list_objects": "list_objects", "object": "object"}
KIND_IO = {v: k for k, v in IO_KIND.items()}


def _detect(sample: Any) -> List[dict]:
    """Fields of one example value, as Input & output rows."""
    acc: Dict[str, dict] = {}
    _walk(sample, "", acc, "example")
    rows = []
    for f in acc.values():
        kinds = f["kinds"]
        kind = max(kinds, key=kinds.get) if kinds else "text"
        rows.append({"path": f["path"], "type": KIND_IO.get(kind, "text"), "required": False, "description": "",
                     "example": f["examples"][0] if f["examples"] else None})
    return rows


def _seen_counts(db: Session, a: Agent, limit: int = 30) -> dict:
    """How many of the latest runs have each input / output path (non-empty)."""
    runs = db.query(Run).filter(Run.agent_id == a.id).order_by(Run.id.desc()).limit(limit).all()
    counts = {"input": {}, "output": {}, "runs": len(runs)}
    for r in runs:
        for side, doc in (("input", r.input), ("output", r.output)):
            acc: Dict[str, dict] = {}
            _walk(doc, "", acc, side)
            for p, f in acc.items():
                if f["kinds"]:
                    counts[side][p] = counts[side].get(p, 0) + 1
    return counts


@app.get("/api/agents/{agent_id}/io")
def get_io(agent_id: int, db: Session = Depends(get_db)):
    """The agent's input & output definition, what recent runs and the gold set actually contain, and how often."""
    a = get_agent(db, agent_id)
    detected = {"input": {}, "output": {}}
    for r in db.query(Run).filter(Run.agent_id == a.id).order_by(Run.id.desc()).limit(30):
        for row in _detect(r.input):
            detected["input"].setdefault(row["path"], row)
        for row in _detect(r.output):
            detected["output"].setdefault(row["path"], row)
    gid = a.live_gold_set_id or (db.query(GoldSet.id).filter_by(agent_id=a.id).order_by(GoldSet.id.desc()).scalar())
    if gid:
        for gi in db.query(GoldItem).filter_by(gold_set_id=gid).limit(60):
            for row in _detect(gi.input):
                detected["input"].setdefault(row["path"], {**row, "from": "gold"})
            for row in _detect(gi.expected):
                detected["output"].setdefault(row["path"], {**row, "from": "gold"})
    return {"schema": a.io_schema or {"input": [], "output": []}, "endpoint_url": a.endpoint_url or "",
            "detected": {k: list(v.values()) for k, v in detected.items()}, "seen": _seen_counts(db, a)}


@app.put("/api/agents/{agent_id}/io")
def put_io(agent_id: int, body: IOSchema, db: Session = Depends(get_db), who: str = Depends(actor)):
    a = get_agent(db, agent_id)
    for side in ("input", "output"):
        paths = [f.path.strip() for f in getattr(body, side)]
        if any(not p for p in paths):
            raise HTTPException(400, f"Every {side} field needs a name")
        dupes = sorted({p for p in paths if paths.count(p) > 1})
        if dupes:
            raise HTTPException(400, f"{side.capitalize()} field listed twice: {', '.join(dupes)}")
        bad = [f.type for f in getattr(body, side) if f.type not in IO_KIND]
        if bad:
            raise HTTPException(400, f"Unknown type {bad[0]}; use one of {', '.join(IO_KIND)}")
    old = a.io_schema or {}
    a.io_schema = {"input": [f.model_dump() for f in body.input], "output": [f.model_dump() for f in body.output]}
    oldp = {f["path"] for f in old.get("output") or []}
    newp = {f.path for f in body.output}
    audit(db, a.id, who, "updated input & output", added=sorted(newp - oldp), removed=sorted(oldp - newp),
          inputs=len(body.input), outputs=len(body.output))
    db.commit()
    return get_io(agent_id, db)


@app.post("/api/io/detect")
def detect_fields(body: Dict[str, Any]):
    """Rows for an example input and/or output pasted on the Input & output tab."""
    return {side: _detect(body.get(side)) for side in ("input", "output") if body.get(side) is not None}


def _private_address(url: str) -> Optional[str]:
    """Why a hosted Quality Hub must not call this URL (its own machine, a private network, cloud metadata), or None."""
    import ipaddress
    import socket
    from urllib.parse import urlparse
    host = urlparse(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return f"cannot find the host {host!r}"
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return (f"{host} is a private or local address ({ip}). The hosted Quality Hub cannot reach your machine or "
                    "office network: give the agent a public URL (e.g. deploy it), or have it send runs with the SDK.")
    return None


def _block_private() -> bool:
    """Hosted (sign-in on) or explicitly asked: refuse private addresses. On a laptop, localhost agents are fine."""
    v = os.environ.get("BLOCK_PRIVATE_AGENT_URLS", "")
    return v == "1" or (v != "0" and auth.enabled())


class _NoRedirect(__import__("urllib.request").request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect could lead to a private address


def _call_agent(url: str, payload: Any) -> tuple:
    """POST one input (JSON) to the agent and return (status, output, latency ms)."""
    import urllib.error
    import urllib.request
    if _block_private():
        why = _private_address(url)
        if why:
            return 400, why, 0
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "quality-hub"})
    t0 = datetime.now(timezone.utc)
    opener = urllib.request.build_opener(_NoRedirect) if _block_private() else urllib.request.build_opener()
    try:
        with opener.open(req, timeout=180) as r:
            raw, code = r.read().decode("utf-8", "replace"), r.status
    except urllib.error.HTTPError as e:
        raw, code = e.read().decode("utf-8", "replace"), e.code
    except Exception as e:
        return 502, f"could not reach the agent at {url}: {e}", 0
    ms = round((datetime.now(timezone.utc) - t0).total_seconds() * 1000)
    try:
        return code, json.loads(raw), ms
    except ValueError:
        return code, raw, ms


@app.post("/api/agents/{agent_id}/try")
def try_agent(agent_id: int, body: TryIn, db: Session = Depends(get_db)):
    """Send one input to the agent's URL (POST, JSON) and return what it answered. The call is made by the hub,
    so the agent does not need to allow browser requests."""
    a = get_agent(db, agent_id)
    url = (body.url or a.endpoint_url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "Set the agent's URL first, e.g. https://your-agent.example.com/api/interpret")
    if _block_private() and _private_address(url):
        raise HTTPException(400, _private_address(url))
    code, out, ms = _call_agent(url, body.input)
    if code == 502 and isinstance(out, str) and out.startswith("could not reach"):
        raise HTTPException(502, out[0].upper() + out[1:])
    if body.url and body.url != a.endpoint_url:
        a.endpoint_url = body.url.strip()
        db.commit()
    return {"status": code, "latency_ms": ms, "output": out, "fields": _detect(out) if code < 400 else []}


class PreviewIn(EvaluatorTest):
    limit: int = 50
    # what to try the draft on: auto (latest QC run, else live runs, else gold answers), qc, live,
    # gold (the gold answers themselves: a sanity check, they should pass) or agent (call the agent on n gold cases)
    sample: str = "auto"
    n: int = 5
    cases: List[str] = Field(default_factory=list)  # for sample=agent: these gold case ids instead of the first n


def _resolved_cfg(db: Session, body: BaseModel, agent_id: Optional[int] = None) -> dict:
    cfg = body.model_dump()
    cfg["direction"], default = _form_defaults(body.result_form, body.direction or ev.TYPES[body.type].get("direction", "min"),
                                               ev.TYPES[body.type].get("target"))
    if cfg.get("target") is None:
        cfg["target"] = default
    if body.expected_source == "list":
        rl = db.get(ReferenceList, body.reference_list_id) if body.reference_list_id else None
        cfg["expected_value"] = None if not rl else rl.data if body.type == "follows_rules" else rl.values(body.reference_column)
    elif body.expected_source == "values":
        cfg["expected_value"] = body.expected_values
    return cfg


@app.post("/api/agents/{agent_id}/evaluators/preview")
def preview_evaluator(agent_id: int, body: PreviewIn, db: Session = Depends(get_db)):
    """Try a draft evaluator on real cases: the latest QC run, else recent live runs, else the gold answers themselves."""
    a = get_agent(db, agent_id)
    _validate_eval(body.type, body.direction)
    cfg = _resolved_cfg(db, body, a.id)
    grouped = body.type in ev.GROUP_TYPES
    # consistency / stability compare runs with each other, so they need whole groups, not a sample of 50
    lim = 2000 if grouped else max(1, min(body.limit, 200))
    cases, sample = [], ""
    choice = body.sample if body.sample in ("auto", "qc", "live", "gold", "agent") else "auto"
    gid = a.live_gold_set_id or (db.query(GoldSet.id).filter_by(agent_id=a.id).order_by(GoldSet.id.desc()).scalar())

    def from_runs(runs):
        for r in runs:
            gi = db.get(GoldItem, r.gold_item_id) if r.gold_item_id else None
            cases.append((r.key or f"run {r.id}", r.output, gi.expected if gi else None, r.input, r.latency_ms, gi.input if gi else None, r.id))

    runs = []
    if choice in ("auto", "qc"):
        b = db.query(Batch).filter_by(agent_id=a.id).order_by(Batch.id.desc()).first()
        runs = db.query(Run).filter_by(batch_id=b.id).limit(lim).all() if b else []
        sample = f"QC run “{b.name}”" if runs else ""
    if not runs and choice in ("auto", "live"):
        runs = db.query(Run).filter(Run.agent_id == a.id, Run.source == "sdk").order_by(Run.id.desc()).limit(lim).all()
        sample = "recent live runs" if runs else ""
    if runs:
        from_runs(runs)
    elif choice in ("qc", "live"):
        return {"sample": "", "cases": 0, "counts": {}, "average": None, "examples": [],
                "message": "No QC run uploaded yet." if choice == "qc" else "No live runs logged yet."}
    elif choice == "agent":
        if not gid:
            raise HTTPException(400, "Upload a gold set first: the agent is run on its cases")
        url = (a.endpoint_url or "").strip()
        if not url:
            raise HTTPException(400, "Set the agent's URL on the Input & output tab (Try the agent) first")
        items = db.query(GoldItem).filter_by(gold_set_id=gid).order_by(GoldItem.id).all()
        pick = [x for x in items if x.key in set(body.cases)] if body.cases else items[:max(1, min(body.n, 20))]
        if grouped:  # bring in the other cases of each picked case's group, so there is something to compare
            gp = (body.params or {}).get("group_path") or "meta.consistency_group"
            groups = {str(ev.get_path(x.input, gp)) for x in pick if not ev.is_blank(ev.get_path(x.input, gp))}
            pick += [x for x in items if x not in pick and str(ev.get_path(x.input, gp)) in groups][:20]
        for gi in pick:
            code, out, ms = _call_agent(url, gi.input)
            if code >= 400 or not isinstance(out, dict):
                out = {"error": f"HTTP {code}: {str(out)[:200]}"}
            cases.append((gi.key, out, gi.expected, gi.input, ms, gi.input, gi.key))
        sample = f"{len(pick)} gold cases just run through the agent"
    elif body.type == "stability":
        return {"sample": "", "cases": 0, "counts": {}, "average": None, "examples": [],
                "message": "No agent runs yet. Stability compares repeated runs of the same case, so it can be tested once "
                           "the agent has run cases more than once (e.g. run_cases.py --repeat 3)."}
    elif (choice == "auto" and cfg.get("expected_source", "gold") == "gold" and ev.TYPES[body.type].get("needs_expected")
          and not grouped):
        # comparing the gold answers with themselves always passes, so do it only when asked for (sanity check)
        return {"sample": "", "cases": 0, "counts": {}, "average": None, "examples": [],
                "message": "No agent outputs yet. Choose “Run the agent on gold cases” to test this on real answers, or "
                           "“Gold answers” as a sanity check (they should all pass)."}
    else:
        if gid:
            sample = ("the gold answers themselves: a sanity check, they should pass" if choice == "gold"
                      else "the gold answers, standing in for agent outputs (none yet)")
            for gi in db.query(GoldItem).filter_by(gold_set_id=gid).limit(lim):
                cases.append((gi.key, gi.expected, gi.expected, gi.input, None, gi.input, gi.key))
    counts = {"pass": 0, "fail": 0, "skipped": 0, "error": 0, "pending": 0}
    values, examples = [], []
    pooled_totals = {"tp": 0, "fp": 0, "fn": 0}
    group_res = ev.group_outcomes(cfg, [{"id": c[6], "key": c[0], "output": c[1], "expected": c[2], "input": c[3],
                                          "gold_input": c[5]} for c in cases]) if grouped else {}
    for key, out, exp, inp, lat, gin, cid in cases:
        res = group_res[cid] if grouped else ev.run_evaluator(cfg, out, exp, {"latency_ms": lat, "input": inp})
        counts[res.status] = counts.get(res.status, 0) + 1
        if res.value is not None and res.status in ("pass", "fail"):
            values.append(res.value)
        if res.detail and res.status in ("pass", "fail"):
            for k in ("tp", "fp", "fn"):
                pooled_totals[k] += res.detail.get(k, 0)
        examples.append({"key": key, "status": res.status, "value": res.value, "reason": res.reason, "detail": res.detail,
                         "output": ev.get_path(out, cfg.get("output_path")),
                         "against": ev.resolve_expected(cfg, exp, {"input": inp}) if cfg.get("expected_source") not in ("list",) else None})
    order = {"fail": 0, "error": 1, "skipped": 2, "pass": 3, "pending": 4}
    examples.sort(key=lambda x: order.get(x["status"], 9))
    return {"sample": sample, "cases": len(cases), "counts": counts, "result_form": cfg.get("result_form") or "score",
            "average": round(sum(values) / len(values), 2) if values else None, "total": round(sum(values), 2),
            "zero": sum(1 for v in values if v == 0), "examples": examples[:8],
            "skip_reason": next((x["reason"] for x in examples if x["status"] == "skipped"), ""),
            "pooled": (round(ev.pooled_value(body.type, pooled_totals), 2) if body.type in ev.POOLABLE
                       and ev.pooled_value(body.type, pooled_totals) is not None else None),
            "totals": pooled_totals if body.type in ev.POOLABLE else None}


# ============================================================== reference data (lists, tables, rule files)

def _gold_rule_check(db: Session, rules: dict, gold_set_id: int) -> dict:
    """Gold answers that break the rule file, so gaps between the two show up when the data comes in."""
    failing, n = [], 0
    for gi in db.query(GoldItem).filter_by(gold_set_id=gold_set_id).order_by(GoldItem.id):
        n += 1
        probs = ev.rule_problems(gi.expected, rules)["problems"]
        if probs:
            failing.append({"key": gi.key, "problems": probs[:4]})
    return {"checked": n, "failing": len(failing), "examples": failing[:25]}


def _describe_rule(rule: Any) -> str:
    """A rule in a few plain words, for the dashboard."""
    if isinstance(rule, list) and rule and isinstance(rule[0], dict):
        return " · ".join(_describe_rule(r) for r in rule)
    if isinstance(rule, list):
        rule = {"allowed": rule}
    if not isinstance(rule, dict):
        return ""
    parts = []
    if rule.get("when"):
        parts.append("when " + ", ".join(f"{k} = {v}" for k, v in rule["when"].items()) + ":")
    if rule.get("required"):
        parts.append("required")
    if rule.get("type"):
        parts.append(rule["type"])
    if "allowed" in rule:
        vals = rule["allowed"]
        shown = [str(v) if v != "" else "(blank)" for v in vals[:6]]
        parts.append("one of " + ", ".join(shown) + (f" (+{len(vals) - 6})" if len(vals) > 6 else ""))
    if rule.get("allowed_from"):
        parts.append(f"one of {rule['allowed_from']}")
    if rule.get("pattern"):
        parts.append(f"matches {rule['pattern']}")
    for k, w in (("min", "≥"), ("max", "≤")):
        if rule.get(k) is not None:
            parts.append(f"{w} {rule[k]}")
    if rule.get("integer"):
        parts.append("whole number")
    if rule.get("lte"):
        parts.append(f"≤ {rule['lte']}")
    if rule.get("gte"):
        parts.append(f"≥ {rule['gte']}")
    if rule.get("requires_any"):
        parts.append("needs one of " + ", ".join(rule["requires_any"]))
    if rule.get("depends_on"):
        d = rule["depends_on"]
        parts.append(f"rule from {d.get('table')}[{d.get('key')} = {d.get('field')}].{d.get('rule')}")
    if rule.get("any_of"):
        parts.append("any of: " + " | ".join(_describe_rule(r) for r in rule["any_of"]))
    if rule.get("deterministic") is False:
        parts.append("not checked (not deterministic)")
    return " ".join(parts)


def list_dict(rl: ReferenceList, with_items: bool = False) -> dict:
    cols = rl.columns or ([{"path": "", "label": "(values)", "count": len(rl.items or []), "examples": (rl.items or [])[:4]}]
                          if rl.data is None else [])
    rows = len(rl.data) if isinstance(rl.data, list) else len(rl.items or []) if rl.data is None else None
    d = {"id": rl.id, "name": rl.name, "description": rl.description, "kind": rl.kind or "list", "is_rules": rl.is_rules,
         "rows": rows, "columns": cols, "count": len(rl.items or []) if rl.data is None else sum(c["count"] for c in cols[:1]),
         "preview": (rl.items or [])[:8] if rl.data is None else (cols[0]["examples"] if cols else []),
         "source_file": rl.source_file, "created_at": rl.created_at.isoformat() + "Z"}
    if rl.is_rules:
        d["rule_fields"] = [{"path": k, "rule": _describe_rule(v),
                             "checked": not (isinstance(v, dict) and v.get("deterministic") is False)}
                            for k, v in rl.data["fields"].items()]
    if with_items and rl.data is None:
        d["items"] = rl.items or []
    return d


@app.get("/api/agents/{agent_id}/lists")
def list_reference_lists(agent_id: int, db: Session = Depends(get_db)):
    get_agent(db, agent_id)
    return [list_dict(rl) for rl in db.query(ReferenceList).filter_by(agent_id=agent_id).order_by(ReferenceList.id)]


@app.post("/api/agents/{agent_id}/lists")
async def create_reference_list(agent_id: int, name: str = Form(""), description: str = Form(""), text: str = Form(""),
                                file: Optional[UploadFile] = File(None), db: Session = Depends(get_db),
                                who: str = Depends(actor)):
    """Upload any CSV, Excel or JSON file as reference data (kept whole), or paste values. Evaluators then map
    to one of its columns; a file with a 'fields' section (or a sheet with field/allowed/... columns) is a rule file."""
    a = get_agent(db, agent_id)
    fname = (file.filename or "") if file else ""
    try:
        if fname:
            kind, doc = importers.parse_reference(fname, await file.read())
        else:
            kind, doc = "list", importers.parse_list_text(text)
    except Exception as e:
        raise HTTPException(400, f"Could not read the file: {e}")
    cols = importers.discover_columns(doc.get("rows") if kind == "rules" and isinstance(doc, dict) and "rows" in doc else doc)
    if kind == "rules" and isinstance(doc, dict) and "rows" in doc:
        cols = [{**c, "path": "rows." + c["path"]} for c in cols]
    if not cols and kind != "rules":
        raise HTTPException(400, "No values found in that file" if fname else "Paste at least one value")
    title = name.strip() or (os.path.splitext(fname)[0] if fname else "Pasted values")
    rl = ReferenceList(agent_id=a.id, name=title, description=description, data=doc, columns=cols, kind=kind,
                       items=[], source_file=fname)
    db.add(rl)
    db.flush()
    audit(db, a.id, who, f"added reference data {rl.name}", kind=kind, columns=len(cols))
    db.commit()
    out = list_dict(rl)
    if rl.is_rules and a.live_gold_set_id:
        out["gold_check"] = _gold_rule_check(db, rl.data, a.live_gold_set_id)
    return out


@app.get("/api/lists/{list_id}")
def get_reference_list(list_id: int, db: Session = Depends(get_db)):
    rl = db.get(ReferenceList, list_id)
    if not rl:
        raise HTTPException(404, "Reference data not found")
    out = list_dict(rl, with_items=True)
    a = get_agent(db, rl.agent_id)
    if rl.is_rules and a.live_gold_set_id:
        out["gold_check"] = _gold_rule_check(db, rl.data, a.live_gold_set_id)
    return out


@app.get("/api/lists/{list_id}/values")
def reference_values(list_id: int, column: str = "", db: Session = Depends(get_db)):
    rl = db.get(ReferenceList, list_id)
    if not rl:
        raise HTTPException(404, "Reference data not found")
    vals = rl.values(column)
    return {"column": column, "count": len(vals), "values": vals[:2000]}


@app.delete("/api/lists/{list_id}")
def delete_reference_list(list_id: int, db: Session = Depends(get_db), who: str = Depends(actor)):
    rl = db.get(ReferenceList, list_id)
    if not rl:
        raise HTTPException(404, "Reference data not found")
    users = db.query(Evaluator).filter_by(reference_list_id=rl.id).all()
    if users:
        raise HTTPException(400, "Used by evaluators: " + ", ".join(e.name for e in users) + ". Change them first.")
    audit(db, rl.agent_id, who, f"deleted reference data {rl.name}")
    db.delete(rl)
    db.commit()
    return {"ok": True}


@app.get("/api/rules/template.csv")
def rules_template():
    body = ("field,required,type,allowed,pattern,min,max,integer,deterministic,rule\n"
            "status,yes,text,Approved; Rejected; Needs review,,,,,yes,\n"
            "score,yes,number,,,0,100,,yes,\n"
            "country_code,,text,,^[A-Z]{2}$,,,,yes,two-letter ISO code\n"
            "items.*.category,yes,text,Hardware; Software; Services,,,,,yes,\"* = every item of a list\"\n"
            "summary,,text,,,,,,no,free text - not checked\n")
    return Response(body, media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="rules-template.csv"'})


# ============================================================== gold sets

@app.get("/api/agents/{agent_id}/goldsets")
def list_goldsets(agent_id: int, db: Session = Depends(get_db)):
    get_agent(db, agent_id)
    rows = (db.query(GoldSet, func.count(GoldItem.id)).outerjoin(GoldItem)
            .filter(GoldSet.agent_id == agent_id).group_by(GoldSet.id).order_by(GoldSet.id.desc()))
    return [{"id": g.id, "name": g.name, "items": n, "source_file": g.source_file,
             "created_at": g.created_at.isoformat() + "Z"} for g, n in rows]


@app.post("/api/agents/{agent_id}/goldsets")
async def upload_goldset(agent_id: int, name: str = Form(...), file: UploadFile = File(...),
                         db: Session = Depends(get_db), who: str = Depends(actor)):
    a = get_agent(db, agent_id)
    try:
        items = importers.parse_gold(file.filename or "upload.csv", await file.read())
    except Exception as e:
        raise HTTPException(400, f"Could not read the gold set: {e}")
    keys = [i["key"] for i in items]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    if dupes:
        raise HTTPException(400, f"Each key must be unique. Repeated: {', '.join(dupes[:10])}")
    g = GoldSet(agent_id=a.id, name=name, source_file=file.filename or "")
    db.add(g)
    db.flush()
    db.add_all([GoldItem(gold_set_id=g.id, **i) for i in items])
    if a.live_gold_set_id is None:
        a.live_gold_set_id = g.id
    audit(db, a.id, who, f"uploaded gold set {name}", items=len(items))
    db.commit()
    out = {"id": g.id, "name": g.name, "items": len(items)}
    rf = a.rule_file
    if rf:
        out["rule_check"] = {**_gold_rule_check(db, rf.data, g.id), "rule_file": rf.name}
    return out


@app.get("/api/goldsets/{gid}")
def goldset_detail(gid: int, db: Session = Depends(get_db)):
    g = db.get(GoldSet, gid)
    if not g:
        raise HTTPException(404, "Gold set not found")
    return {"id": g.id, "name": g.name, "agent_id": g.agent_id,
            "items": [{"id": i.id, "key": i.key, "input": i.input, "expected": i.expected} for i in g.items]}


@app.delete("/api/goldsets/{gid}")
def delete_goldset(gid: int, db: Session = Depends(get_db), who: str = Depends(actor)):
    g = db.get(GoldSet, gid)
    if not g:
        raise HTTPException(404, "Gold set not found")
    audit(db, g.agent_id, who, f"deleted gold set {g.name}")
    db.delete(g)
    db.commit()
    return {"ok": True}


# ============================================================== QC runs (batches)

def _gold_lookup(db: Session, gold_set_id: Optional[int]) -> Dict[str, GoldItem]:
    if not gold_set_id:
        return {}
    return {norm_key(i.key): i for i in db.query(GoldItem).filter_by(gold_set_id=gold_set_id)}


def norm_key(k: Any) -> str:
    # keys are stored in a 255-character column, so compare at most that much
    return re.sub(r"\s+", " ", str(k or "")[:255]).strip().lower()


@app.get("/api/agents/{agent_id}/batches")
def list_batches(agent_id: int, db: Session = Depends(get_db)):
    a = get_agent(db, agent_id)
    out = []
    for b in db.query(Batch).filter_by(agent_id=agent_id).order_by(Batch.id.desc()):
        rep = scoring.batch_report(db, a, b)
        out.append({**rep["batch"], "score": rep["score"], "runs": rep["runs"], "pending_manual": rep["pending_manual"],
                    "passing": sum(1 for m in rep["metrics"] if m["status"] == "pass"),
                    "failing": sum(1 for m in rep["metrics"] if m["status"] == "fail")})
    return out


@app.post("/api/agents/{agent_id}/batches")
async def create_batch(agent_id: int, name: str = Form(...), gold_set_id: int = Form(...),
                       agent_version: str = Form(""), notes: str = Form(""), file: UploadFile = File(...),
                       db: Session = Depends(get_db), who: str = Depends(actor)):
    a = get_agent(db, agent_id)
    g = db.get(GoldSet, gold_set_id)
    if not g or g.agent_id != a.id:
        raise HTTPException(400, "Pick a gold set that belongs to this agent")
    try:
        rows = importers.parse_outputs(file.filename or "upload.csv", await file.read())
    except Exception as e:
        raise HTTPException(400, f"Could not read the outputs file: {e}")
    gold = _gold_lookup(db, g.id)
    b = Batch(agent_id=a.id, gold_set_id=g.id, name=name, agent_version=agent_version, notes=notes, created_by=who)
    db.add(b)
    db.flush()
    unmatched = []
    evals = [e for e in a.evaluators if e.enabled and e.run_batch]
    batch_runs = []
    for r in rows:
        gi = gold.get(norm_key(r["key"]))
        if not gi:
            unmatched.append(r["key"])
        run = Run(agent_id=a.id, batch_id=b.id, gold_item_id=gi.id if gi else None, source="upload", key=r["key"],
                  input=r["input"] or (gi.input if gi else None), output=r["output"],
                  latency_ms=importers._cell(r.get("latency_ms")) if r.get("latency_ms") is not None else None,
                  agent_version=agent_version)
        db.add(run)
        db.flush()
        scoring.evaluate_run(db, run, evals)
        batch_runs.append(run)
    scoring.evaluate_groups(db, batch_runs, evals)
    audit(db, a.id, who, f"created QC run {name}", runs=len(rows), unmatched=len(unmatched))
    db.commit()
    return {"id": b.id, "runs": len(rows), "unmatched_keys": unmatched[:50],
            "missing_from_outputs": [gi.key for k, gi in gold.items() if k not in {norm_key(r['key']) for r in rows}][:50]}


@app.get("/api/batches/{bid}/report")
def batch_report(bid: int, db: Session = Depends(get_db)):
    b = db.get(Batch, bid)
    if not b:
        raise HTTPException(404, "QC run not found")
    a = get_agent(db, b.agent_id)
    return {**scoring.batch_report(db, a, b), **scoring.batch_matrix(db, a, b)}


@app.post("/api/batches/{bid}/rescore")
def rescore_batch(bid: int, db: Session = Depends(get_db), who: str = Depends(actor)):
    b = db.get(Batch, bid)
    if not b:
        raise HTTPException(404, "QC run not found")
    a = get_agent(db, b.agent_id)
    evals = [e for e in a.evaluators if e.enabled and e.run_batch]
    runs = db.query(Run).filter_by(batch_id=b.id).all()
    stale = {e.id for e in a.evaluators if not (e.enabled and e.run_batch)}
    for r in runs:  # drop results of evaluators that are now off for QC runs
        for x in list(r.results):
            if x.evaluator_id in stale:
                r.results.remove(x)
    for r in runs:
        scoring.evaluate_run(db, r, evals)
    scoring.evaluate_groups(db, runs, evals)
    audit(db, a.id, who, f"re-scored QC run {b.name}")
    db.commit()
    return {"ok": True, "runs": len(runs)}


@app.delete("/api/batches/{bid}")
def delete_batch(bid: int, db: Session = Depends(get_db), who: str = Depends(actor)):
    b = db.get(Batch, bid)
    if not b:
        raise HTTPException(404, "QC run not found")
    audit(db, b.agent_id, who, f"deleted QC run {b.name}")
    db.delete(b)
    db.commit()
    return {"ok": True}


@app.get("/api/batches/{bid}/manual-queue")
def manual_queue(bid: int, evaluator_id: Optional[int] = None, include_done: bool = False, db: Session = Depends(get_db)):
    q = (db.query(EvalResult, Run).join(Run, Run.id == EvalResult.run_id).filter(Run.batch_id == bid))
    evs = {e.id: e for e in db.query(Evaluator).join(EvalResult, EvalResult.evaluator_id == Evaluator.id)
           .join(Run, Run.id == EvalResult.run_id).filter(Run.batch_id == bid)}
    manual_ids = [eid for eid, e in evs.items() if ev.TYPES.get(e.type, {}).get("manual")]
    q = q.filter(EvalResult.evaluator_id.in_(manual_ids))
    if evaluator_id:
        q = q.filter(EvalResult.evaluator_id == evaluator_id)
    if not include_done:
        q = q.filter(EvalResult.status == "pending")
    out = []
    for res, run in q.order_by(Run.id, EvalResult.evaluator_id).limit(500):
        e = evs[res.evaluator_id]
        gi = db.get(GoldItem, run.gold_item_id) if run.gold_item_id else None
        out.append({"result_id": res.id, "run_id": run.id, "key": run.key, "evaluator": evaluator_dict(e),
                    "status": res.status, "value": res.value, "manual_input": res.manual_input,
                    "output_value": ev.get_path(run.output, e.output_path),
                    "gold_value": ev.get_path(gi.expected, e.expected_path or e.output_path) if gi else None})
    return out


@app.post("/api/results/{rid}/manual")
def manual_score(rid: int, body: ManualScore, db: Session = Depends(get_db), who: str = Depends(actor)):
    r = db.get(EvalResult, rid)
    if not r:
        raise HTTPException(404, "Result not found")
    e = db.get(Evaluator, r.evaluator_id)
    payload = body.model_dump(exclude_none=True)
    try:
        value = ev.manual_value(e.cfg(), payload)
    except (KeyError, ValueError) as ex:
        raise HTTPException(400, f"Could not save the score: {ex}")
    r.value = round(value, 4)
    r.status = ev.judge(value, e.target, e.direction)
    r.manual_input = payload
    r.reason = body.note or "entered by QC"
    r.scored_by = who
    r.evaluator_version = e.version
    r.created_at = now()
    db.commit()
    return {"status": r.status, "value": r.value}


# ============================================================== runs & live monitoring

@app.get("/api/agents/{agent_id}/live")
def live(agent_id: int, hours: int = Query(24, ge=1, le=24 * 90), db: Session = Depends(get_db)):
    return scoring.live_summary(db, get_agent(db, agent_id), hours)


@app.get("/api/agents/{agent_id}/runs")
def list_runs(agent_id: int, source: Optional[str] = None, status: Optional[str] = None,
              evaluator_id: Optional[int] = None, batch_id: Optional[int] = None,
              limit: int = Query(50, le=500), offset: int = 0, db: Session = Depends(get_db)):
    q = db.query(Run).filter(Run.agent_id == agent_id)
    if source:
        q = q.filter(Run.source == source)
    if batch_id:
        q = q.filter(Run.batch_id == batch_id)
    if status or evaluator_id:
        sub = db.query(EvalResult.run_id)
        if status:
            sub = sub.filter(EvalResult.status == status)
        if evaluator_id:
            sub = sub.filter(EvalResult.evaluator_id == evaluator_id)
        q = q.filter(Run.id.in_(sub))
    total = q.count()
    runs = q.order_by(Run.id.desc()).offset(offset).limit(limit).all()
    return {"total": total, "runs": [{
        "id": r.id, "key": r.key, "source": r.source, "latency_ms": r.latency_ms, "agent_version": r.agent_version,
        "created_at": r.created_at.isoformat() + "Z",
        "pass": sum(1 for x in r.results if x.status == "pass"), "fail": sum(1 for x in r.results if x.status == "fail"),
        "error": sum(1 for x in r.results if x.status == "error"),
    } for r in runs]}


@app.get("/api/runs/{run_id}")
def run_detail(run_id: int, db: Session = Depends(get_db)):
    r = db.get(Run, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    gi = db.get(GoldItem, r.gold_item_id) if r.gold_item_id else None
    evs = {e.id: e for e in db.query(Evaluator).filter_by(agent_id=r.agent_id)}
    return {"id": r.id, "key": r.key, "source": r.source, "input": r.input, "output": r.output,
            "expected": gi.expected if gi else None, "latency_ms": r.latency_ms, "metadata": r.meta,
            "agent_version": r.agent_version, "created_at": r.created_at.isoformat() + "Z",
            "results": [{"id": x.id, "evaluator_id": x.evaluator_id, "evaluator": evs[x.evaluator_id].name if x.evaluator_id in evs else "?",
                         "status": x.status, "value": x.value, "reason": x.reason, "evaluator_version": x.evaluator_version}
                        for x in r.results]}


# ============================================================== SDK ingest & config

def agent_from_key(db: Session, key: Optional[str]) -> Agent:
    a = db.query(Agent).filter_by(api_key=key or "").first() if key else None
    if not a:
        raise HTTPException(401, "Invalid or missing X-API-Key")
    return a


def sdk_evaluators(a: Agent) -> List[dict]:
    return [{"id": e.id, "name": e.name, "version": e.version, **e.cfg()}
            for e in a.evaluators if e.enabled and not ev.TYPES.get(e.type, {}).get("manual")]


@app.get("/api/sdk/config")
def sdk_config(x_api_key: Optional[str] = Header(None), db: Session = Depends(get_db)):
    a = agent_from_key(db, x_api_key)
    return {"agent": a.slug, "live_enabled": a.live_enabled, "evaluators": sdk_evaluators(a)}


@app.post("/api/ingest")
def ingest(body: IngestBody, x_api_key: Optional[str] = Header(None), db: Session = Depends(get_db)):
    a = agent_from_key(db, x_api_key)
    if len(body.runs) > 500:
        raise HTTPException(413, "Send at most 500 runs per request")
    gold = _gold_lookup(db, a.live_gold_set_id)
    evals = [e for e in a.evaluators if e.enabled and e.run_live and not ev.TYPES.get(e.type, {}).get("manual")]
    ids = []
    for r in body.runs:
        gi = gold.get(norm_key(r.gold_key)) if r.gold_key else None
        created = now()
        if r.ts:
            try:
                t = datetime.fromisoformat(r.ts.replace("Z", "+00:00"))
                if t.tzinfo is not None:
                    t = t.astimezone(timezone.utc).replace(tzinfo=None)
                created = min(t, now())
            except ValueError:
                pass
        run = Run(agent_id=a.id, source="sdk", key=r.gold_key or "", gold_item_id=gi.id if gi else None,
                  input=r.input, output=r.output, latency_ms=r.latency_ms, meta=r.metadata,
                  agent_version=r.agent_version or "", created_at=created)
        db.add(run)
        db.flush()
        if a.live_enabled:
            scoring.evaluate_run(db, run, evals)
        ids.append(run.id)
    if a.live_enabled and any(e.type in ev.GROUP_TYPES for e in evals):
        db.flush()
        scoring.evaluate_groups(db, scoring.live_group_runs(db, a), evals)
    db.commit()
    return {"accepted": len(ids), "run_ids": ids, "evaluated": a.live_enabled}


# ============================================================== SDK downloads

def _sdk_readme(a: Agent, lang: str, api_url: str) -> str:
    if lang == "python":
        return f"""# Quality Hub SDK for {a.name} (Python)

Install into the agent's environment:

    pip install ./qualityhub-python

Log every run (non-blocking):

```python
from qualityhub import QualityHub

qh = QualityHub()   # uses qualityhub/qualityhub.json: hub {api_url}, agent "{a.slug}"

result = generate(company)                      # your agent call
qh.log(output=result, input={{"company": company}},
       gold_key=company,                        # optional: links the run to a gold item for gold-based checks
       latency_ms=elapsed_ms)
```

Or wrap the function:

```python
@qh.trace(gold_key=lambda company, **kw: company)
def generate(company): ...
```

Run the same rule-based evaluators inside the agent (e.g. as a guardrail):

```python
checks = qh.evaluate_local(result)
if any(c["status"] == "fail" for c in checks): ...
```

`evaluators.json` holds a snapshot of this agent's evaluators at download time; `evaluate_local`
uses the live config from the hub and falls back to the snapshot when the hub is unreachable.

Settings can also come from env vars: QH_API_URL, QH_API_KEY, QH_AGENT_VERSION, QH_ENABLED=0 to turn logging off.
Keep the API key out of source control.
"""
    return f"""# Quality Hub SDK for {a.name} (JavaScript / Node 18+)

Install into the agent's project:

    npm install ./qualityhub-js

Log every run (non-blocking):

```js
const {{ QualityHub }} = require('qualityhub');   // or: import {{ QualityHub }} from 'qualityhub'
const qh = new QualityHub();   // uses qualityhub.json: hub {api_url}, agent "{a.slug}"

const results = await search(query);
qh.log({{ input: {{ query }}, output: results, goldKey: query, latencyMs }});
```

Or wrap the function:

```js
const tracedSearch = qh.trace(search, {{ goldKey: (query) => query }});
```

Call `await qh.shutdown()` before a short-lived script exits so queued runs are sent.
Settings can also come from env vars: QH_API_URL, QH_API_KEY, QH_AGENT_VERSION, QH_ENABLED=0.
Keep the API key out of source control.
"""


@app.get("/api/agents/{agent_id}/sdk/{lang}")
def download_sdk(agent_id: int, lang: str, api_url: str = Query("http://localhost:8100"), db: Session = Depends(get_db)):
    a = get_agent(db, agent_id)
    if lang not in ("python", "js"):
        raise HTTPException(404, "lang must be python or js")
    cfg = json.dumps({"api_url": api_url, "api_key": a.api_key, "agent": a.slug}, indent=2)
    snapshot = json.dumps({"agent": a.slug, "exported_at": now().isoformat() + "Z", "evaluators": sdk_evaluators(a)}, indent=2)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if lang == "python":
            root = "qualityhub-python/"
            src = os.path.join(SDK_DIR, "python")
            z.write(os.path.join(src, "pyproject.toml"), root + "pyproject.toml")
            for f in ("__init__.py", "client.py"):
                z.write(os.path.join(src, "qualityhub", f), root + "qualityhub/" + f)
            z.write(os.path.join(os.path.dirname(__file__), "evaluators.py"), root + "qualityhub/evaluators.py")
            z.writestr(root + "qualityhub/qualityhub.json", cfg)
            z.writestr(root + "qualityhub/evaluators.json", snapshot)
        else:
            root = "qualityhub-js/"
            src = os.path.join(SDK_DIR, "js")
            for f in ("index.js", "index.d.ts", "package.json"):
                z.write(os.path.join(src, f), root + f)
            z.writestr(root + "qualityhub.json", cfg)
            z.writestr(root + "evaluators.json", snapshot)
        z.writestr(root + "README.md", _sdk_readme(a, lang, api_url))
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="qualityhub-{lang}-{a.slug}.zip"'})


PLAN_FIELDS = ("pillar", "output_path", "expected_path", "expected_source", "reference_column", "expected_values",
               "result_form", "component", "params", "target", "direction", "in_score", "enabled", "run_live", "run_batch")


@app.post("/api/agents/{agent_id}/evaluators/import")
async def import_evaluators(agent_id: int, file: UploadFile = File(...), db: Session = Depends(get_db), who: str = Depends(actor)):
    """Load an evaluation plan: health components with weights and evaluators, e.g. an Export JSON from another agent.
    Evaluators are matched by name: existing ones are updated (a new version when the logic changes), new ones are
    added, others are left alone. Reference files are matched by name ("reference_list_name"), so upload them first."""
    a = get_agent(db, agent_id)
    try:
        plan = json.loads((await file.read()).decode("utf-8-sig"))
    except Exception as e:
        raise HTTPException(400, f"Not a JSON file: {e}")
    if not isinstance(plan, dict) or not isinstance(plan.get("evaluators"), list):
        raise HTTPException(400, "An evaluation plan needs an 'evaluators' list (and optionally 'health_components')")
    lists = {rl.name.lower(): rl for rl in db.query(ReferenceList).filter_by(agent_id=a.id)}
    problems, rows = [], []
    for i, x in enumerate(plan["evaluators"], 1):
        name = str(x.get("name") or "").strip()
        if not name or x.get("type") not in ev.TYPES:
            problems.append(f"#{i} {name or '(no name)'}: unknown or missing type {x.get('type')!r}")
            continue
        d = {k: x[k] for k in PLAN_FIELDS if k in x}
        d.setdefault("expected_source", "gold")
        if d["expected_source"] == "list":
            rl = lists.get(str(x.get("reference_list_name") or "").lower())
            if not rl:
                problems.append(f"{name}: reference data “{x.get('reference_list_name')}” is not uploaded for this agent")
                continue
            d["reference_list_id"] = rl.id
        rows.append((name, x["type"], d))
    if problems:
        raise HTTPException(400, "Nothing was imported. " + " · ".join(problems[:12]))
    comps = plan.get("health_components")
    if isinstance(comps, list) and comps:
        a.health_components = [{"name": str(c["name"]).strip(), "weight": float(c.get("weight") or 0)} for c in comps if c.get("name")]
    names = {c["name"] for c in a.health_components or []}
    existing = {e.name: e for e in a.evaluators}
    created = updated = 0
    for name, type_, d in rows:
        if d.get("component") and d["component"] not in names:
            d["component"] = ""
        t = ev.TYPES[type_]
        d["direction"], default = _form_defaults(d.get("result_form"), d.get("direction") or t.get("direction", "min"), t.get("target"))
        if d.get("target") is None:
            d["target"] = default
        e = existing.get(name)
        if e is None:
            pos = max([x.position for x in a.evaluators], default=0) + 1
            e = Evaluator(agent_id=a.id, name=name, type=type_, position=pos)
            for k, v in d.items():
                setattr(e, k, v)
            db.add(e)
            a.evaluators.append(e)
            created += 1
        else:
            if e.type != type_:
                raise HTTPException(400, f"{name} already exists with another metric ({e.type}); rename one of them")
            if any(getattr(e, k) != v for k, v in d.items() if k not in ("in_score", "enabled", "run_live", "run_batch", "component", "pillar")):
                e.version += 1
            for k, v in d.items():
                setattr(e, k, v)
            e.updated_at = now()
            updated += 1
    audit(db, a.id, who, "imported evaluation plan", created=created, updated=updated,
          components=len(a.health_components or []))
    db.commit()
    return {"created": created, "updated": updated, "health_components": a.health_components or []}


@app.get("/api/agents/{agent_id}/evaluators/export")
def export_evaluators(agent_id: int, db: Session = Depends(get_db)):
    a = get_agent(db, agent_id)
    body = json.dumps({"agent": a.slug, "exported_at": now().isoformat() + "Z",
                       "health_components": a.health_components or [],
                       "evaluators": [evaluator_dict(e) for e in a.evaluators]}, indent=2)
    return Response(body, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="evaluators-{a.slug}.json"'})


@app.get("/api/templates/{kind}.csv")
def template(kind: str, agent_id: Optional[int] = None, db: Session = Depends(get_db)):
    """CSV template for a gold set or outputs upload, with one column per evaluator field."""
    fields: List[str] = []
    if agent_id:
        for e in get_agent(db, agent_id).evaluators:
            p = (e.expected_path or e.output_path) if kind == "gold" else e.output_path
            if p and p not in fields:
                fields.append(p)
    prefix = "expected." if kind == "gold" else "output."
    cols = ["key", "input"] + [prefix + f for f in (fields or ["value"])] + (["latency_ms"] if kind == "outputs" else [])
    return Response(",".join(cols) + "\n", media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{kind}-template.csv"'})


# ============================================================== frontend

# guides shown on the dashboard's "How to use" page; the Markdown files at the repository root are the source
GUIDES = {"how-to-use": "HOW_TO_USE.md", "rules-format": "RULES_FORMAT.md"}


@app.get("/api/guides/{name}")
def guide(name: str):
    if name not in GUIDES:
        raise HTTPException(404, "No such guide")
    path = os.path.join(ROOT, GUIDES[name])
    if not os.path.exists(path):
        raise HTTPException(404, "Guide not found")
    with open(path, encoding="utf-8") as f:
        return Response(f.read(), media_type="text/markdown; charset=utf-8")


@app.get("/")
def index():
    return FileResponse(os.path.join(FRONTEND, "index.html"))


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
