import os
import secrets
from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text,
                        create_engine, event, inspect, text)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

DATA_DIR = os.environ.get("QH_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data"))
os.makedirs(DATA_DIR, exist_ok=True)


def _database_url() -> str:
    """DATABASE_URL (e.g. Supabase Postgres), else a local SQLite file. Supabase / Heroku style postgres:// and
    postgresql:// URLs are pointed at the psycopg 3 driver."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return "sqlite:///" + os.path.abspath(os.path.join(DATA_DIR, "qualityhub.db"))
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


DATABASE_URL = _database_url()
IS_SQLITE = DATABASE_URL.startswith("sqlite")

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if IS_SQLITE else {"prepare_threshold": None},  # works behind Supabase's pooler
    pool_pre_ping=not IS_SQLITE,  # hosted databases drop idle connections
    pool_recycle=300 if not IS_SQLITE else -1,
)

if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(conn, _):
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
Base = declarative_base()


@event.listens_for(SessionLocal, "before_flush")
def _fit_text_to_columns(session, flush_context, instances):
    """Postgres rejects text longer than a VARCHAR column (SQLite does not): cut such values to fit, e.g. a very long
    case key or name. The same value is always cut the same way, so matching by key still works."""
    for obj in list(session.new) + list(session.dirty):
        for col in getattr(obj, "__table__", None).columns if hasattr(obj, "__table__") else []:
            n = getattr(col.type, "length", None)
            if n and isinstance(col.type, String):
                v = getattr(obj, col.key, None)
                if isinstance(v, str) and len(v) > n:
                    setattr(obj, col.key, v[:n])


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_key():
    return "qh_" + secrets.token_urlsafe(24)


class Agent(Base):
    __tablename__ = "agents"
    id = Column(Integer, primary_key=True)
    slug = Column(String(80), unique=True, nullable=False)
    name = Column(String(120), nullable=False)
    description = Column(Text, default="")
    owner = Column(String(120), default="")
    overall_target = Column(Float, default=75)
    api_key = Column(String(80), unique=True, default=new_key)
    live_enabled = Column(Boolean, default=True)  # pause all live evaluation for this agent
    live_gold_set_id = Column(Integer, ForeignKey("gold_sets.id", ondelete="SET NULL"), nullable=True)
    # what goes in and what comes out: {"input": [field], "output": [field]}, field = {path, type, required, description, example}
    io_schema = Column(JSON, nullable=True)
    endpoint_url = Column(String(500), default="")
    # overall health = weighted average of these components: [{"name": "Filter & Value Accuracy", "weight": 0.25}, ...]
    health_components = Column(JSON, nullable=True)  # where the agent can be called to try an input, e.g. http://localhost:8787/api/interpret
    created_at = Column(DateTime, default=now)

    evaluators = relationship("Evaluator", back_populates="agent", cascade="all, delete-orphan",
                              order_by="Evaluator.position")
    references = relationship("ReferenceList", cascade="all, delete-orphan", order_by="ReferenceList.id")

    @property
    def rule_file(self):
        """The newest uploaded reference file that is a rule file, or None."""
        files = [r for r in self.references if r.is_rules]
        return files[-1] if files else None


class Evaluator(Base):
    __tablename__ = "evaluators"
    id = Column(Integer, primary_key=True)
    agent_id = Column(Integer, ForeignKey("agents.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(160), nullable=False)
    type = Column(String(40), nullable=False)
    pillar = Column(String(80), default="")
    output_path = Column(String(200), default="")
    expected_path = Column(String(200), default="")
    # what the output field is checked against: gold (gold set field), list (reference list),
    # values (fixed values), input (a field of the run's input) or none
    expected_source = Column(String(10), default="gold")
    reference_list_id = Column(Integer, ForeignKey("reference_lists.id", ondelete="SET NULL"), nullable=True)
    reference_column = Column(String(300), default="")  # column / field of the reference file to check against
    expected_values = Column(JSON, default=list)
    result_form = Column(String(10), default="score")  # score | pass_fail | count
    component = Column(String(120), default="")  # health component this evaluator counts toward
    params = Column(JSON, default=dict)
    target = Column(Float, nullable=True)
    direction = Column(String(4), default="min")
    in_score = Column(Boolean, default=True)
    enabled = Column(Boolean, default=True)
    run_live = Column(Boolean, default=True)  # run on every SDK-logged run
    run_batch = Column(Boolean, default=True)  # run on QC uploads
    version = Column(Integer, default=1)
    position = Column(Integer, default=0)
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now)

    agent = relationship("Agent", back_populates="evaluators")
    reference_list = relationship("ReferenceList")

    def cfg(self):
        src = self.expected_source or "gold"
        d = {"type": self.type, "output_path": self.output_path, "expected_path": self.expected_path,
             "expected_source": src, "params": self.params or {}, "target": self.target, "direction": self.direction,
             "result_form": self.result_form or "score"}
        if src == "list":
            rl = self.reference_list
            # a rule check uses the whole rule file; other checks use the values of the mapped column
            d["expected_value"] = None if not rl else rl.data if self.type == "follows_rules" else rl.values(self.reference_column)
        elif src == "values":
            d["expected_value"] = self.expected_values or []
        return d


class ReferenceList(Base):
    """An uploaded reference file (CSV, Excel or JSON, kept whole). Evaluators map to one of its columns,
    or, when it has a 'fields' section, use it as a rule file."""
    __tablename__ = "reference_lists"
    id = Column(Integer, primary_key=True)
    agent_id = Column(Integer, ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(160), nullable=False)
    description = Column(Text, default="")
    items = Column(JSON, default=list)  # older uploads: a single list of values
    data = Column(JSON, nullable=True)  # the whole file: rows (sheet) or the JSON document
    columns = Column(JSON, default=list)  # [{path, label, count, examples}]
    kind = Column(String(20), default="list")  # table | json | rules | list
    source_file = Column(String(255), default="")
    created_at = Column(DateTime, default=now)

    @property
    def is_rules(self) -> bool:
        return isinstance(self.data, dict) and isinstance(self.data.get("fields"), dict) and bool(self.data["fields"])

    def values(self, column: str = "") -> list:
        """The distinct values of one column / field path (dot path, '*' = every row or item)."""
        if self.data is None:
            return list(self.items or [])
        from .evaluators import get_path
        from .importers import flat_values
        return flat_values(get_path(self.data, column) if column else self.data)


class GoldSet(Base):
    __tablename__ = "gold_sets"
    id = Column(Integer, primary_key=True)
    agent_id = Column(Integer, ForeignKey("agents.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(160), nullable=False)
    source_file = Column(String(255), default="")
    created_at = Column(DateTime, default=now)
    items = relationship("GoldItem", back_populates="gold_set", cascade="all, delete-orphan")


class GoldItem(Base):
    __tablename__ = "gold_items"
    id = Column(Integer, primary_key=True)
    gold_set_id = Column(Integer, ForeignKey("gold_sets.id", ondelete="CASCADE"), nullable=False, index=True)
    key = Column(String(255), nullable=False, index=True)
    input = Column(JSON, default=dict)
    expected = Column(JSON, default=dict)
    gold_set = relationship("GoldSet", back_populates="items")


class Batch(Base):
    """A QC evaluation run: one set of agent outputs scored against a gold set."""
    __tablename__ = "batches"
    id = Column(Integer, primary_key=True)
    agent_id = Column(Integer, ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True)
    gold_set_id = Column(Integer, ForeignKey("gold_sets.id", ondelete="SET NULL"), nullable=True)
    name = Column(String(160), nullable=False)
    agent_version = Column(String(160), default="")
    notes = Column(Text, default="")
    created_by = Column(String(120), default="")
    created_at = Column(DateTime, default=now)


class Run(Base):
    __tablename__ = "runs"
    id = Column(Integer, primary_key=True)
    agent_id = Column(Integer, ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True)
    batch_id = Column(Integer, ForeignKey("batches.id", ondelete="CASCADE"), nullable=True, index=True)
    gold_item_id = Column(Integer, ForeignKey("gold_items.id", ondelete="SET NULL"), nullable=True)
    source = Column(String(20), default="sdk")  # sdk | upload
    key = Column(String(255), default="")
    input = Column(JSON, nullable=True)
    output = Column(JSON, nullable=True)
    latency_ms = Column(Float, nullable=True)
    meta = Column(JSON, default=dict)
    agent_version = Column(String(160), default="")
    created_at = Column(DateTime, default=now, index=True)
    results = relationship("EvalResult", back_populates="run", cascade="all, delete-orphan")


class EvalResult(Base):
    __tablename__ = "eval_results"
    id = Column(Integer, primary_key=True)
    run_id = Column(Integer, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, index=True)
    evaluator_id = Column(Integer, ForeignKey("evaluators.id", ondelete="CASCADE"), nullable=False, index=True)
    evaluator_version = Column(Integer, default=1)
    status = Column(String(10), nullable=False)  # pass fail error skipped pending
    value = Column(Float, nullable=True)
    reason = Column(Text, default="")
    detail = Column(JSON, nullable=True)  # e.g. {tp, fp, fn} so precision / recall can be pooled over cases
    manual_input = Column(JSON, nullable=True)
    scored_by = Column(String(120), default="")
    created_at = Column(DateTime, default=now)
    run = relationship("Run", back_populates="results")


class AuditLog(Base):
    __tablename__ = "audit_log"
    id = Column(Integer, primary_key=True)
    agent_id = Column(Integer, ForeignKey("agents.id", ondelete="CASCADE"), nullable=True, index=True)
    actor = Column(String(120), default="")
    action = Column(String(200), nullable=False)
    detail = Column(JSON, default=dict)
    created_at = Column(DateTime, default=now)


class AccessRequest(Base):
    """Who may use the hosted Quality Hub when an admin approves people (ADMIN_EMAILS): one row per email that
    signed in, pending until an admin approves or rejects it."""
    __tablename__ = "access_requests"
    id = Column(Integer, primary_key=True)
    email = Column(String(255), nullable=False, unique=True, index=True)
    status = Column(String(12), default="pending")   # pending | approved | rejected
    requested_at = Column(DateTime, default=now)
    decided_at = Column(DateTime, nullable=True)
    decided_by = Column(String(120), default="")


# columns added after the first release; create_all does not add columns to existing tables
_ADDED_COLUMNS = {"agents": {"io_schema": "JSON", "endpoint_url": "VARCHAR(500) DEFAULT ''", "health_components": "JSON"},
                  "evaluators": {"expected_source": "VARCHAR(10) DEFAULT 'gold'",
                                 "reference_list_id": "INTEGER REFERENCES reference_lists(id) ON DELETE SET NULL",
                                 "expected_values": "JSON", "reference_column": "VARCHAR(300) DEFAULT ''",
                                 "result_form": "VARCHAR(10) DEFAULT 'score'", "component": "VARCHAR(120) DEFAULT ''"},
                  "eval_results": {"detail": "JSON"},
                  "reference_lists": {"data": "JSON", "columns": "JSON", "kind": "VARCHAR(20) DEFAULT 'list'"}}


def init_db():
    Base.metadata.create_all(engine)
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, cols in _ADDED_COLUMNS.items():
            have = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols.items():
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
