'use strict';
/**
 * Quality Hub JavaScript SDK (Node 18+, also works in modern browsers/edge runtimes with fetch).
 *
 *   const { QualityHub } = require('qualityhub');      // or: import { QualityHub } from 'qualityhub'
 *   const qh = new QualityHub();                        // reads qualityhub.json or QH_API_URL / QH_API_KEY
 *   qh.log({ input: { query }, output: results, goldKey: query, latencyMs: 412 });
 *
 *   const search = qh.trace(async (query) => runSearch(query), { goldKey: (query) => query });
 *
 * Logging never throws and never blocks: runs are queued and posted in batches in the background.
 */

function loadConfig(path) {
  try {
    const fs = require('fs');
    const p = require('path');
    const candidates = path ? [path] : [process.env.QH_CONFIG, 'qualityhub.json', p.join(__dirname, 'qualityhub.json')];
    for (const c of candidates) if (c && fs.existsSync(c)) return JSON.parse(fs.readFileSync(c, 'utf8'));
  } catch (_) { /* not in Node, or no file */ }
  return {};
}

const env = (k) => (typeof process !== 'undefined' && process.env ? process.env[k] : undefined);

function jsonable(v) {
  try { JSON.stringify(v); return v; } catch (_) { return String(v); }
}

class QualityHub {
  constructor(opts = {}) {
    const cfg = loadConfig(opts.configPath);
    this.apiUrl = (opts.apiUrl || env('QH_API_URL') || cfg.api_url || 'http://localhost:8100').replace(/\/$/, '');
    this.apiKey = opts.apiKey || env('QH_API_KEY') || cfg.api_key || '';
    this.agentVersion = opts.agentVersion || env('QH_AGENT_VERSION') || '';
    this.sampleRate = opts.sampleRate ?? 1;
    this.batchSize = opts.batchSize || 50;
    this.flushIntervalMs = opts.flushIntervalMs || 2000;
    this.maxQueue = opts.maxQueue || 10000;
    this.timeoutMs = opts.timeoutMs || 5000;
    this.enabled = opts.enabled ?? !['0', 'false'].includes(String(env('QH_ENABLED')));
    this.queue = [];
    this.sending = null;
    if (!this.apiKey) {
      console.warn('qualityhub: no API key configured; runs will not be logged');
      this.enabled = false;
    }
    this.timer = setInterval(() => this.flush().catch(() => {}), this.flushIntervalMs);
    if (this.timer.unref) this.timer.unref();
    if (typeof process !== 'undefined' && process.once) {
      process.once('beforeExit', () => this.flush().catch(() => {}));
    }
  }

  /** Queue one run. { output, input, goldKey, latencyMs, metadata, agentVersion } */
  log({ output, input = null, goldKey = null, latencyMs = null, metadata = {}, agentVersion } = {}) {
    if (!this.enabled || (this.sampleRate < 1 && Math.random() > this.sampleRate)) return;
    if (this.queue.length >= this.maxQueue) { console.warn('qualityhub: queue full, dropping a run'); return; }
    this.queue.push({
      input: jsonable(input), output: jsonable(output), gold_key: goldKey, latency_ms: latencyMs,
      metadata: jsonable(metadata), agent_version: agentVersion || this.agentVersion, ts: new Date().toISOString(),
    });
    if (this.queue.length >= this.batchSize) this.flush().catch(() => {});
  }

  /** Wrap a sync or async function so each call is logged with its arguments, result and latency. */
  trace(fn, { goldKey, metadata = {} } = {}) {
    const self = this;
    return async function traced(...args) {
      const t0 = Date.now();
      const result = await fn.apply(this, args);
      try {
        self.log({
          input: args.length === 1 ? args[0] : args, output: result,
          goldKey: goldKey ? goldKey(...args) : null, latencyMs: Date.now() - t0,
          metadata: { function: fn.name || 'anonymous', ...metadata },
        });
      } catch (e) { console.warn('qualityhub: could not log run', e); }
      return result;
    };
  }

  /** Send everything queued now. Resolves when done; never rejects. */
  async flush() {
    if (this.sending) await this.sending;
    while (this.queue.length) {
      const batch = this.queue.splice(0, this.batchSize);
      this.sending = this._send(batch);
      await this.sending;
      this.sending = null;
    }
  }

  async shutdown() { clearInterval(this.timer); await this.flush(); }

  /** Enabled evaluators configured in the hub for this agent. */
  async evaluators() {
    return (await this._request('GET', '/api/sdk/config'))?.evaluators || [];
  }

  async _send(batch) {
    for (let attempt = 0; attempt < 3; attempt++) {
      const ok = await this._request('POST', '/api/ingest', { runs: batch });
      if (ok) return;
      await new Promise((r) => setTimeout(r, 500 * 2 ** attempt));
    }
    console.warn(`qualityhub: dropped ${batch.length} runs after retries`);
  }

  async _request(method, path, body) {
    const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const t = ctrl ? setTimeout(() => ctrl.abort(), this.timeoutMs) : null;
    try {
      const res = await fetch(this.apiUrl + path, {
        method, signal: ctrl?.signal,
        headers: { 'Content-Type': 'application/json', 'X-API-Key': this.apiKey },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (res.ok) return await res.json().catch(() => ({}));
      console.warn(`qualityhub: ${method} ${path} -> HTTP ${res.status}`);
      if (res.status >= 400 && res.status < 500 && res.status !== 429) return {}; // rejected: don't retry
    } catch (e) {
      console.warn(`qualityhub: ${method} ${path} failed: ${e.message}`);
    } finally { if (t) clearTimeout(t); }
    return null;
  }
}

module.exports = { QualityHub };
module.exports.default = QualityHub;
