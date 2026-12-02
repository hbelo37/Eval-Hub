"""Quality Hub Python SDK.

    from qualityhub import QualityHub
    qh = QualityHub()                      # reads qualityhub.json, or QH_API_URL / QH_API_KEY
    qh.log(input={"company": "HubSpot"}, output=result, gold_key="HubSpot", latency_ms=812)

    @qh.trace(gold_key=lambda company, **_: company)
    def generate_context(company): ...

Logging never blocks or raises: runs are queued and sent in the background in batches.
If the hub is unreachable, runs are retried a few times and then dropped with a warning,
so the agent keeps working.
"""

from __future__ import annotations

import atexit
import functools
import json
import logging
import os
import queue
import random
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger("qualityhub")


def _load_config(path: Optional[str]) -> Dict[str, Any]:
    candidates = [path] if path else [os.environ.get("QH_CONFIG"), "qualityhub.json",
                                      os.path.join(os.path.dirname(__file__), "qualityhub.json")]
    for p in candidates:
        if p and os.path.exists(p):
            with open(p) as f:
                return json.load(f)
    return {}


def _jsonable(v: Any) -> Any:
    try:
        json.dumps(v)
        return v
    except (TypeError, ValueError):
        if hasattr(v, "model_dump"):
            return v.model_dump()
        if hasattr(v, "dict"):
            try:
                return v.dict()
            except Exception:
                pass
        if hasattr(v, "__dict__"):
            return {k: _jsonable(x) for k, x in vars(v).items() if not k.startswith("_")}
        return str(v)


class QualityHub:
    def __init__(self, api_url: Optional[str] = None, api_key: Optional[str] = None, *,
                 config_path: Optional[str] = None, agent_version: Optional[str] = None,
                 sample_rate: float = 1.0, enabled: Optional[bool] = None,
                 batch_size: int = 50, flush_interval: float = 2.0, max_queue: int = 10000,
                 timeout: float = 5.0):
        cfg = _load_config(config_path)
        self.api_url = (api_url or os.environ.get("QH_API_URL") or cfg.get("api_url") or "http://localhost:8100").rstrip("/")
        self.api_key = api_key or os.environ.get("QH_API_KEY") or cfg.get("api_key") or ""
        self.agent = cfg.get("agent", "")
        self.agent_version = agent_version or os.environ.get("QH_AGENT_VERSION") or ""
        self.sample_rate = sample_rate
        env_enabled = os.environ.get("QH_ENABLED")
        self.enabled = enabled if enabled is not None else (env_enabled not in ("0", "false", "False") if env_enabled else True)
        self.batch_size, self.flush_interval, self.timeout = batch_size, flush_interval, timeout
        self._q: "queue.Queue[dict]" = queue.Queue(maxsize=max_queue)
        self._stop = threading.Event()
        self._flushed = threading.Condition()
        self._pending = 0
        self._evaluators: Optional[List[dict]] = None
        self._evaluators_at = 0.0
        if not self.api_key:
            log.warning("qualityhub: no API key configured; runs will not be logged")
            self.enabled = False
        self._thread = threading.Thread(target=self._worker, name="qualityhub", daemon=True)
        self._thread.start()
        atexit.register(self.shutdown)

    # ------------------------------------------------------------------ logging
    def log(self, output: Any, input: Any = None, *, gold_key: Optional[str] = None,
            latency_ms: Optional[float] = None, metadata: Optional[Dict[str, Any]] = None,
            agent_version: Optional[str] = None) -> None:
        """Queue one agent run. Returns immediately."""
        if not self.enabled or (self.sample_rate < 1 and random.random() > self.sample_rate):
            return
        run = {"input": _jsonable(input), "output": _jsonable(output), "gold_key": gold_key,
               "latency_ms": latency_ms, "metadata": _jsonable(metadata or {}),
               "agent_version": agent_version or self.agent_version,
               "ts": datetime.now(timezone.utc).isoformat()}
        try:
            self._q.put_nowait(run)
            with self._flushed:
                self._pending += 1
        except queue.Full:
            log.warning("qualityhub: queue full, dropping a run")

    def trace(self, gold_key: Optional[Callable[..., Optional[str]]] = None,
              metadata: Optional[Dict[str, Any]] = None) -> Callable:
        """Decorator: logs the call's arguments as input, the return value as output, and the latency.
        gold_key, if given, is called with the same arguments and returns the gold item key."""
        def deco(fn: Callable) -> Callable:
            @functools.wraps(fn)
            def wrapper(*args, **kwargs):
                t0 = time.perf_counter()
                result = fn(*args, **kwargs)
                try:
                    key = gold_key(*args, **kwargs) if gold_key else None
                    inp = {"args": list(args), "kwargs": kwargs} if args else kwargs
                    self.log(result, inp, gold_key=key, latency_ms=(time.perf_counter() - t0) * 1000,
                             metadata={"function": fn.__name__, **(metadata or {})})
                except Exception as e:  # never break the agent
                    log.warning("qualityhub: could not log run: %s", e)
                return result
            return wrapper
        return deco

    # ------------------------------------------------------------------ local evaluation
    def evaluators(self, refresh_after: float = 60.0) -> List[dict]:
        """Enabled evaluators for this agent, fetched from the hub and cached."""
        if self._evaluators is None or time.time() - self._evaluators_at > refresh_after:
            data = self._request("GET", "/api/sdk/config")
            if data and "evaluators" in data:
                self._evaluators = data["evaluators"]
                self._evaluators_at = time.time()
            elif self._evaluators is None:
                snap = os.path.join(os.path.dirname(__file__), "evaluators.json")
                if os.path.exists(snap):  # hub unreachable: use the snapshot shipped with the download
                    with open(snap) as f:
                        self._evaluators = json.load(f).get("evaluators", [])
        return self._evaluators or []

    def evaluate_local(self, output: Any, expected: Any = None, latency_ms: Optional[float] = None,
                       only_types: Optional[List[str]] = None, input: Any = None) -> List[dict]:
        """Run the hub's rule-based evaluators inside the agent, e.g. as a guardrail before returning.
        Returns one dict per evaluator: name, status, value, reason."""
        from . import evaluators as ev
        out = []
        for e in self.evaluators():
            if only_types and e["type"] not in only_types:
                continue
            r = ev.run_evaluator(e, _jsonable(output), expected, {"latency_ms": latency_ms, "input": _jsonable(input)})
            out.append({"name": e["name"], "type": e["type"], **r.to_dict()})
        return out

    # ------------------------------------------------------------------ transport
    def flush(self, timeout: float = 10.0) -> bool:
        """Block until queued runs are sent (or timeout). Returns True when the queue is empty."""
        end = time.time() + timeout
        with self._flushed:
            while self._pending > 0 and time.time() < end:
                self._flushed.wait(timeout=min(0.5, max(0.0, end - time.time())))
            return self._pending == 0

    def shutdown(self) -> None:
        if not self._stop.is_set():
            self.flush(timeout=5.0)
            self._stop.set()

    def _worker(self) -> None:
        while not self._stop.is_set():
            batch: List[dict] = []
            try:
                batch.append(self._q.get(timeout=self.flush_interval))
                while len(batch) < self.batch_size:
                    batch.append(self._q.get_nowait())
            except queue.Empty:
                pass
            if batch:
                self._send(batch)
                with self._flushed:
                    self._pending -= len(batch)
                    self._flushed.notify_all()

    def _send(self, batch: List[dict]) -> None:
        for attempt in range(3):
            if self._request("POST", "/api/ingest", {"runs": batch}) is not None:
                return
            time.sleep(0.5 * (2 ** attempt))
        log.warning("qualityhub: dropped %d runs after retries", len(batch))

    def _request(self, method: str, path: str, body: Any = None) -> Optional[dict]:
        req = urllib.request.Request(self.api_url + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-API-Key": self.api_key})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            log.warning("qualityhub: %s %s -> HTTP %s %s", method, path, e.code, e.read()[:200])
            if 400 <= e.code < 500 and e.code != 429:
                return {}  # don't retry a request the hub rejected
        except Exception as e:
            log.warning("qualityhub: %s %s failed: %s", method, path, e)
        return None
