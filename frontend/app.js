'use strict';
/* Quality Hub dashboard: a small hash-routed app in plain JS. */

// ------------------------------------------------------------------ helpers
// let append/replaceChildren skip null/false so conditional children can be written inline
for (const m of ['append', 'replaceChildren']) {
  const orig = Element.prototype[m];
  Element.prototype[m] = function (...kids) { return orig.apply(this, kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false)); };
}
const $app = document.getElementById('app');
const $crumbs = document.getElementById('crumbs');
const $who = document.getElementById('who');
let TYPES = null;

try { $who.value = localStorage.getItem('qh-user') || ''; } catch (_) {}
$who.addEventListener('change', () => { try { localStorage.setItem('qh-user', $who.value.trim()); } catch (_) {} });

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'html') el.innerHTML = v;
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

// ---- sign-in (hosted Quality Hub: Supabase Auth). Off when the server has no Supabase settings.
// With admins set (AUTH.approval), anyone can ask for access by signing in, and an admin approves them on the Access page.
let AUTH = { enabled: false }, SB = null, TOKEN = '';
const setToken = (session) => {
  TOKEN = session ? session.access_token : '';
  // the cookie lets plain download links (exports, templates, SDK) carry the sign-in too
  const secure = location.protocol === 'https:' ? '; Secure' : '';
  document.cookie = TOKEN ? `qh_token=${TOKEN}; Path=/; SameSite=Strict; Max-Age=${Math.max(60, (session.expires_at || 0) - Math.floor(Date.now() / 1000))}${secure}`
    : `qh_token=; Path=/; SameSite=Strict; Max-Age=0${secure}`;
};

function signInScreen(message) {
  setCrumbs([]);
  const email = h('input', { id: 'signin-email', type: 'email', placeholder: 'you@company.com', autocomplete: 'email', required: true, style: { width: '100%' } });
  const note = h('p', { class: 'note' }, message || (AUTH.approval
    ? 'Enter your work email. If you have access we\'ll send you a sign-in link; if not, your request goes to an admin.'
    : 'Quality Hub is invite-only. Enter the email you were invited with and we\'ll send you a sign-in link.'));
  const btn = h('button', { class: 'primary', type: 'submit' }, 'Send sign-in link');
  $app.replaceChildren(h('form', { class: 'card stack signin', onsubmit: async (e) => {
    e.preventDefault();
    btn.disabled = true;
    // Quality Hub decides first: only people with access get an email; others become an access request for the admins
    let ask = { send_link: true };
    try {
      const r = await fetch('/api/auth/request', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: email.value.trim() }) });
      ask = await r.json();
      if (!r.ok) { btn.disabled = false; note.textContent = ask.detail || r.statusText; note.className = 'note warn-text'; return; }
    } catch (_) { /* server unreachable: let Supabase decide */ }
    if (!ask.send_link) {
      btn.disabled = false;
      note.textContent = {
        pending: `You don't have access yet. Your request has been sent to the admin; once they approve it, come back here and sign in with ${email.value.trim()}.`,
        rejected: `${email.value.trim()} does not have access to this Quality Hub. Contact the admin if you think this is a mistake.`,
        not_invited: `${email.value.trim()} has not been invited. Ask the admin to give you access.`,
      }[ask.access] || 'You do not have access to this Quality Hub.';
      note.className = 'note warn-text';
      return;
    }
    const { error } = await SB.auth.signInWithOtp({ email: email.value.trim(), options: { shouldCreateUser: !!AUTH.self_signup, emailRedirectTo: location.origin + location.pathname } });
    btn.disabled = false;
    note.textContent = !error ? `Check ${email.value.trim()} for a sign-in link (and the spam folder). You can close this tab.`
      : /signups? not allowed/i.test(error.message)
        ? (AUTH.self_signup
          ? 'No link sent: sign-ups are turned off in Supabase. Admin: turn on "Allow new users to sign up" (Supabase → Authentication → Sign In / Providers).'
          : 'That email has not been invited. Ask an admin to invite you.')
        : /rate limit/i.test(error.message) ? 'Too many sign-in emails were sent. Wait a few minutes and try again.'
        : /not authori[sz]ed/i.test(error.message)
          ? 'No link sent: Supabase\'s built-in email only reaches members of the Supabase team. Admin: set up your own email sender (Supabase → Authentication → Emails → SMTP Settings).'
          : 'No link sent: ' + error.message;
    note.className = error ? 'note warn-text' : 'note';
  } }, h('h1', {}, 'Sign in'), note, h('label', { class: 'field' }, h('span', {}, 'Work email'), email), h('div', {}, btn)));
}

function showSignedIn(emailAddr, me = {}) {
  const who = document.querySelector('.who');
  const access = me.is_admin ? h('a', { href: '#/access', class: 'access-link' }, 'Access',
    me.pending_requests ? h('span', { class: 'badge', title: 'People waiting for approval' }, me.pending_requests) : null) : null;
  who.replaceChildren(access, h('span', {}, emailAddr), h('button', { class: 'ghost', type: 'button', onclick: async () => { await SB.auth.signOut(); } }, 'Sign out'));
}

function waitingScreen(email, access) {
  setCrumbs([]);
  $app.replaceChildren(h('div', { class: 'card stack signin' },
    h('h1', {}, access === 'pending' ? 'Waiting for approval' : 'No access'),
    h('p', {}, access === 'pending'
      ? `Thanks, ${email}. An admin has been asked to approve your access. Come back to this page once they have; you stay signed in.`
      : `${email} does not have access to this Quality Hub. Ask an admin if you think this is a mistake.`),
    h('div', { class: 'row' },
      access === 'pending' ? h('button', { class: 'primary', type: 'button', onclick: () => location.reload() }, 'Check again') : null,
      h('button', { class: 'ghost', type: 'button', onclick: async () => { await SB.auth.signOut(); } }, 'Sign out'))));
}

async function start() {
  try { AUTH = await (await fetch('/api/auth/config')).json(); } catch (_) { AUTH = { enabled: false }; }
  if (!AUTH.enabled) return route();
  document.querySelector('.who').replaceChildren();  // the name comes from the sign-in instead of the "Signed as" box
  await new Promise((ok, fail) => {
    const sc = document.createElement('script');
    sc.src = 'https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.45.4/dist/umd/supabase.min.js';
    sc.onload = ok; sc.onerror = () => fail(new Error('Could not load the sign-in library'));
    document.head.append(sc);
  }).catch((e) => { $app.replaceChildren(h('div', { class: 'card empty' }, e.message)); throw e; });
  SB = window.supabase.createClient(AUTH.supabase_url, AUTH.anon_key);
  SB.auth.onAuthStateChange((event, session) => {
    setToken(session);
    if (event === 'SIGNED_OUT') { document.querySelector('.who').replaceChildren(); signInScreen('You are signed out.'); }
  });
  const { data } = await SB.auth.getSession();
  if (!data.session) { setToken(null); return location.hash.startsWith('#/guide') ? route() : signInScreen(); }
  setToken(data.session);
  if (location.hash.includes('access_token')) history.replaceState(null, '', location.pathname);
  const me = await api('/api/me').catch(() => ({}));
  showSignedIn(data.session.user.email, me);
  if (me.access && !['admin', 'approved'].includes(me.access)) return waitingScreen(data.session.user.email, me.access);
  route();
}

async function api(path, opts = {}) {
  const headers = AUTH.enabled ? { Authorization: `Bearer ${TOKEN}` } : { 'X-User': $who.value.trim() };
  let body = opts.body;
  if (body && !(body instanceof FormData)) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(body); }
  const res = await fetch(path, { method: opts.method || 'GET', headers, body });
  if (!res.ok) {
    let msg = res.statusText;
    let access = '';
    try { const j = await res.json(); msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); access = j.access || ''; } catch (_) {}
    if (res.status === 401 && AUTH.enabled) signInScreen(msg);
    if (res.status === 403 && access && AUTH.enabled) waitingScreen(msg.split(' ')[0], access);
    throw new Error(msg);
  }
  return res.json();
}

let toastTimer;
function toast(msg, err = false) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.className = 'toast' + (err ? ' err' : ''); t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, err ? 6000 : 2600);
}

const fmt = {
  n: (v, d = 2) => (v === null || v === undefined ? '—' : Number(v).toLocaleString('en', { maximumFractionDigits: d })),
  delta: (v) => (v === null || v === undefined ? '—' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toLocaleString('en', { maximumFractionDigits: 2 })),
  date: (s) => (s ? new Date(s).toLocaleString('en', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—'),
  day: (s) => (s ? new Date(s).toLocaleDateString('en', { day: 'numeric', month: 'short', year: 'numeric' }) : '—'),
  unit: (v, unit) => (v === null || v === undefined ? '—' : fmt.n(v) + (unit === '%' ? '%' : unit === 'ms' ? ' ms' : '')),
  target: (m) => (m.target === null || m.target === undefined ? '—' : (m.direction === 'max' ? '≤ ' : '≥ ') + fmt.unit(m.target, m.unit)
    + (m.result_form === 'count' ? ' problems' : m.result_form === 'pass_fail' ? ' of cases pass' : '')),
};
const STATUS_LABEL = { pass: 'Pass', fail: 'Fail', not_run: 'Not run', pending: 'Needs QC', skipped: 'Skipped', error: 'Error' };
const pill = (s, label) => h('span', { class: 'pill ' + s }, label || STATUS_LABEL[s] || s);
const deltaEl = (v, goodWhenUp = true) => h('span', { class: v === null || v === undefined || v === 0 ? '' : ((v > 0) === goodWhenUp ? 'up' : 'down') }, fmt.delta(v));
const switchEl = (checked, onchange, label) => h('label', { class: 'switch', title: label },
  h('input', { type: 'checkbox', checked, 'aria-label': label, onchange: (e) => onchange(e.target.checked, e) }), h('i'));

function setCrumbs(parts) {
  $crumbs.replaceChildren(...parts.flatMap((p, i) => [i ? h('span', { class: 'sep' }, '/') : null, p.href ? h('a', { href: p.href }, p.label) : h('span', {}, p.label)]));
}
const loading = () => $app.replaceChildren(h('div', { class: 'loading' }, 'Loading…'));
async function types() { if (!TYPES) TYPES = await api('/api/evaluator-types'); return TYPES; }
const typeOf = (name) => (TYPES || []).find((t) => t.name === name) || {};

function download(url) { const a = h('a', { href: url, download: '' }); document.body.append(a); a.click(); a.remove(); }

// ------------------------------------------------------------------ charts (plain SVG)
const NS = 'http://www.w3.org/2000/svg';
const s = (tag, attrs = {}) => { const el = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v); return el; };

function metricBars(metrics) {
  const rows = metrics.filter((m) => m.unit === '%' && m.value !== null);
  const wrap = h('div', { class: 'chart' });
  if (!rows.length) return h('p', { class: 'note' }, 'No percentage metrics scored yet.');
  const draw = () => {
    const W = Math.max(300, wrap.clientWidth || 700), rowH = 38, top = 4, H = top + rows.length * rowH + 22;
    const x = (v) => Math.max(0, Math.min(100, v)) / 100 * (W - 50);
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': 'Metric values against targets' });
    [0, 25, 50, 75, 100].forEach((t) => {
      svg.append(s('line', { x1: x(t), x2: x(t), y1: top, y2: H - 20, stroke: 'var(--chart-grid)' }));
      const tx = s('text', { x: x(t), y: H - 6, 'text-anchor': t === 0 ? 'start' : t === 100 ? 'end' : 'middle' }); tx.textContent = t; svg.append(tx);
    });
    rows.forEach((m, i) => {
      const y = top + i * rowH;
      const lbl = s('text', { x: 0, y: y + 11, class: 'lbl' }); lbl.textContent = m.name; svg.append(lbl);
      const bad = m.status === 'fail';
      svg.append(s('rect', { x: 0, y: y + 17, width: Math.max(1, x(m.value)), height: 11, rx: 3, fill: bad ? 'var(--chart-bad)' : 'var(--chart-ok)' }));
      const v = s('text', { x: x(m.value) + 6, y: y + 26 }); v.textContent = fmt.n(m.value); svg.append(v);
      if (m.target !== null) svg.append(s('line', { x1: x(m.target), x2: x(m.target), y1: y + 13, y2: y + 32, stroke: 'var(--ink)', 'stroke-width': 2 }));
      if (m.earlier !== null && m.earlier !== undefined) svg.append(s('circle', { cx: x(m.earlier), cy: y + 22.5, r: 4, fill: 'var(--panel)', stroke: 'var(--ink)', 'stroke-width': 1.5 }));
    });
    wrap.replaceChildren(svg);
  };
  requestAnimationFrame(draw);
  new ResizeObserver(() => draw()).observe(wrap);
  return wrap;
}

function lineChart(points, { y = 'pass_rate', label = 'Pass rate', unit = '%' } = {}) {
  const wrap = h('div', { class: 'chart' });
  if (!points.length) return h('p', { class: 'note' }, 'No live runs in this window yet.');
  const tip = h('div', { class: 'tip', hidden: true });
  const draw = () => {
    const W = Math.max(300, wrap.clientWidth || 700), H = 200, L = 34, R = 10, T = 10, B = 24;
    const xs = (i) => L + (points.length === 1 ? (W - L - R) / 2 : i / (points.length - 1) * (W - L - R));
    const ys = (v) => T + (1 - v / 100) * (H - T - B);
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': label + ' over time' });
    [0, 50, 100].forEach((t) => {
      svg.append(s('line', { x1: L, x2: W - R, y1: ys(t), y2: ys(t), stroke: 'var(--chart-grid)' }));
      const tx = s('text', { x: L - 6, y: ys(t) + 4, 'text-anchor': 'end' }); tx.textContent = t; svg.append(tx);
    });
    const first = s('text', { x: L, y: H - 6 }); first.textContent = points[0].bucket; svg.append(first);
    if (points.length > 1) { const last = s('text', { x: W - R, y: H - 6, 'text-anchor': 'end' }); last.textContent = points[points.length - 1].bucket; svg.append(last); }
    const d = points.map((p, i) => `${i ? 'L' : 'M'}${xs(i)},${ys(p[y])}`).join('');
    svg.append(s('path', { d, fill: 'none', stroke: 'var(--chart-line)', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
    points.forEach((p, i) => {
      const c = s('circle', { cx: xs(i), cy: ys(p[y]), r: points.length > 40 ? 0 : 3, fill: 'var(--chart-line)' });
      svg.append(c);
    });
    const hit = s('rect', { x: L, y: T, width: W - L - R, height: H - T - B, fill: 'transparent' });
    hit.addEventListener('mousemove', (ev) => {
      const box = wrap.getBoundingClientRect();
      const rel = (ev.clientX - box.left) / box.width * W;
      const i = Math.max(0, Math.min(points.length - 1, Math.round((rel - L) / Math.max(1, W - L - R) * (points.length - 1))));
      const p = points[i];
      tip.hidden = false;
      tip.replaceChildren(h('div', { class: 'note' }, p.bucket), h('div', {}, `${label}: ${fmt.n(p[y], 1)}${unit}`), h('div', { class: 'note' }, `${p.checks} checks`));
      tip.style.left = Math.min(box.width - tip.offsetWidth - 4, (xs(i) / W) * box.width + 10) + 'px';
      tip.style.top = (ys(p[y]) / H) * box.height - 10 + 'px';
    });
    hit.addEventListener('mouseleave', () => { tip.hidden = true; });
    svg.append(hit);
    wrap.replaceChildren(svg, tip);
  };
  requestAnimationFrame(draw);
  new ResizeObserver(() => draw()).observe(wrap);
  return wrap;
}

// ------------------------------------------------------------------ router
const routes = [
  [/^#?\/?$/, overviewPage],
  [/^#\/agent\/(\d+)(?:\/(\w+))?$/, agentPage],
  [/^#\/batch\/(\d+)(?:\/(\w+))?$/, batchPage],
  [/^#\/run\/(\d+)$/, runPage],
  [/^#\/new-agent$/, newAgentPage],
  [/^#\/access$/, accessPage],
  [/^#\/guide(?:\/([\w-]+))?(?:\/([\w-]+))?$/, guidePage],
];
async function route() {
  const hash = location.hash || '#/';
  for (const [re, fn] of routes) {
    const m = hash.match(re);
    if (m) {
      loading();
      try { await fn(...m.slice(1)); } catch (e) { $app.replaceChildren(h('div', { class: 'callout bad' }, 'Could not load this page: ' + e.message)); }
      window.scrollTo(0, 0);
      return;
    }
  }
  location.hash = '#/';
}
window.addEventListener('hashchange', () => {
  // signed out, only the guide opens; everything else stays on the sign-in screen
  if (AUTH.enabled && !TOKEN && !location.hash.startsWith('#/guide')) return signInScreen();
  route();
});

// ------------------------------------------------------------------ overview
async function overviewPage() {
  setCrumbs([{ label: 'All agents' }]);
  const rows = await api('/api/overview');
  const failing = rows.filter((r) => r.failing > 0).length;
  const scored = rows.filter((r) => r.score !== null).length;
  const head = h('div', { class: 'page-head' },
    h('div', {}, h('h1', {}, 'All agents'),
      h('p', { class: 'sub' }, `${rows.length} agents · ${scored} with a QC score · ${failing} with metrics below target. Scores use the latest QC run; live numbers cover runs logged by the SDK in the last 24 hours.`)),
    h('a', { class: 'btn primary', href: '#/new-agent' }, '+ Add agent'));
  const cards = rows.map((r) => {
    const a = r.agent;
    const below = r.score !== null && r.score < a.overall_target;
    return h('div', { class: 'card agent-card', tabindex: 0, role: 'link', onclick: () => { location.hash = `#/agent/${a.id}`; },
      onkeydown: (e) => { if (e.key === 'Enter') location.hash = `#/agent/${a.id}`; } },
      h('div', { class: 'card-head' }, h('h2', {}, a.name),
        r.latest_batch ? (r.failing ? pill('fail', `${r.failing} below target`) : pill('pass', 'All on target')) : pill('idle', 'No QC run yet')),
      h('p', { class: 'note' }, a.description || ''),
      h('div', { class: 'score-line' },
        h('span', { class: 'big' }, r.score === null ? '—' : fmt.n(r.score)),
        h('span', { class: 'note' }, 'QC score · target ≥ ' + fmt.n(a.overall_target)),
        r.change !== null ? deltaEl(r.change) : null),
      h('div', { class: 'meter' + (below ? ' bad' : '') },
        h('i', { style: { width: (r.score || 0) + '%' } }), h('b', { style: { left: a.overall_target + '%' } })),
      h('div', { class: 'row note' },
        h('span', {}, `${r.passing} pass · ${r.failing} fail · ${r.not_run} not run`),
        r.pending_manual ? pill('pending', `${r.pending_manual} need QC`) : null),
      h('div', { class: 'row note' },
        h('span', {}, `Live 24h: ${fmt.n(r.live_runs_24h, 0)} runs`),
        h('span', {}, r.live_score_24h === null ? '' : `score ${fmt.n(r.live_score_24h)}`),
        a.live_enabled ? null : pill('warn', 'Live checks paused')),
      h('div', { class: 'note' }, `${r.evaluators_enabled} of ${r.evaluators} evaluators on · ${r.gold_sets} gold set${r.gold_sets === 1 ? '' : 's'}` +
        (r.latest_batch ? ` · last QC ${fmt.day(r.latest_batch.created_at)}` : '')));
  });
  $app.replaceChildren(head, rows.length ? h('div', { class: 'grid' }, cards) : h('div', { class: 'card empty' }, 'No agents yet. Add one to start, or read ',
    h('a', { href: '#/guide' }, 'How to use'), ' for a step-by-step walk-through.'));
}

// ------------------------------------------------------------------ access (admins)
async function accessPage() {
  setCrumbs([{ label: 'All agents', href: '#/' }, { label: 'Access' }]);
  const data = await api('/api/access');
  const refresh = async () => {
    const me = await api('/api/me').catch(() => null);
    if (me && SB) showSignedIn(me.email, me);
    await accessPage();
  };
  const decide = async (r, status) => {
    await api(`/api/access/${r.id}`, { method: 'PATCH', body: { status } });
    toast(`${r.email}: ${status === 'approved' ? 'approved' : status === 'rejected' ? 'access removed' : status}`);
    refresh();
  };
  const pending = data.requests.filter((r) => r.status === 'pending');
  const decided = data.requests.filter((r) => r.status !== 'pending');
  const email = h('input', { type: 'email', placeholder: 'name@company.com', required: true, style: { width: '260px' } });
  $app.replaceChildren(
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, 'Access'),
      h('p', { class: 'sub' }, 'People who signed in for the first time wait here until you approve them. Approving or removing someone takes effect at once.'))),
    h('div', { class: 'card' }, h('h2', {}, `Waiting for approval (${pending.length})`),
      pending.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'access-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Email'), h('th', {}, 'Asked'), h('th', {}, ''))),
        h('tbody', {}, pending.map((r) => h('tr', {}, h('td', {}, r.email), h('td', {}, fmt.date(r.requested_at)),
          h('td', { class: 'n' }, h('button', { class: 'primary', onclick: () => decide(r, 'approved') }, 'Approve'), ' ',
            h('button', { class: 'ghost danger', onclick: () => decide(r, 'rejected') }, 'Reject'))))))) :
        h('p', { class: 'note' }, 'Nobody is waiting.')),
    h('div', { class: 'card' }, h('h2', {}, 'People'),
      h('form', { class: 'row', onsubmit: async (e) => {
        e.preventDefault();
        await api('/api/access', { method: 'POST', body: { email: email.value.trim(), status: 'approved' } });
        toast(`${email.value.trim()} approved`); refresh();
      } }, email, h('button', { type: 'submit' }, 'Approve in advance')),
      h('div', { class: 'table-wrap' }, h('table', { class: 'access-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Email'), h('th', {}, 'Access'), h('th', {}, 'Decided'), h('th', {}, ''))),
        h('tbody', {},
          data.admins.map((e) => h('tr', {}, h('td', {}, e), h('td', {}, pill('pass', 'Admin')), h('td', { class: 'note' }, 'ADMIN_EMAILS on the server'), h('td'))),
          data.preapproved.map((e) => h('tr', {}, h('td', {}, e), h('td', {}, pill('pass', 'Approved')), h('td', { class: 'note' }, 'ALLOWED_EMAILS on the server'), h('td'))),
          decided.map((r) => h('tr', {}, h('td', {}, r.email),
            h('td', {}, r.status === 'approved' ? pill('pass', 'Approved') : pill('fail', 'No access')),
            h('td', { class: 'note' }, `${fmt.date(r.decided_at)}${r.decided_by ? ' by ' + r.decided_by : ''}`),
            h('td', { class: 'n' }, r.status === 'approved'
              ? h('button', { class: 'ghost danger', onclick: () => { if (confirm(`Remove ${r.email}'s access?`)) decide(r, 'rejected'); } }, 'Remove access')
              : h('button', { class: 'ghost', onclick: () => decide(r, 'approved') }, 'Approve'))))))),
      h('p', { class: 'note' }, 'Admins and people in ALLOWED_EMAILS are set on the server (Render → Environment) and can\'t be removed here.')));
}

// ------------------------------------------------------------------ how to use
// The guides are the Markdown files at the repository root (HOW_TO_USE.md, RULES_FORMAT.md), rendered here
// with a small renderer for the parts they use: headings, lists, tables, code, bold, italics and links.
const GUIDE_TITLES = { 'how-to-use': 'How to use', 'rules-format': 'Rule file format' };
const GUIDE_LINKS = { 'HOW_TO_USE.md': '#/guide', 'RULES_FORMAT.md': '#/guide/rules-format' };
// the guide section for each agent tab
const TAB_GUIDE = { io: 'step-2', gold: 'step-3', lists: 'step-4', evaluators: 'step-5', connect: 'step-7', qc: 'step-8', live: 'step-9' };

const guideSlug = (text) => {
  const step = text.match(/^(\d+)\./);
  return step ? 'step-' + step[1] : text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
};

function mdInline(text) {
  const out = [];
  const re = /`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*|\[([^\]]+)\]\(([^)]+)\)/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1] !== undefined) out.push(h('code', {}, m[1]));
    else if (m[2] !== undefined) out.push(h('strong', {}, mdInline(m[2])));
    else if (m[3] !== undefined) out.push(h('em', {}, mdInline(m[3])));
    else {
      const target = GUIDE_LINKS[m[5]] || (/^https?:\/\//.test(m[5]) ? m[5] : null);
      out.push(target ? h('a', { href: target, target: target.startsWith('#') ? null : '_blank', rel: 'noopener' }, mdInline(m[4])) : mdInline(m[4]));
    }
    last = re.lastIndex;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const MD_BLOCK_START = /^(#|\||\s*```|-{3,}|\s*(-|\d+\.) )/;

function mdBlocks(lines) {
  const out = [];
  const indent = (l) => l.match(/^ */)[0].length;
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    let m;
    if ((m = line.match(/^(#{1,4}) (.*)$/))) {
      const level = Math.max(m[1].length, 2);   // the page's own title is the only h1
      out.push(h('h' + level, { id: 'g-' + guideSlug(m[2].replace(/\*/g, '')) }, mdInline(m[2])));
      i++;
    } else if (/^-{3,}\s*$/.test(line)) {
      out.push(h('hr')); i++;
    } else if (line.trim().startsWith('```')) {
      const pad = indent(line), code = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith('```'); i++) code.push(lines[i].slice(pad));
      i++;
      out.push(h('pre', { class: 'guide-code' }, h('code', {}, code.join('\n'))));
    } else if (line.startsWith('|')) {
      const rows = [];
      for (; i < lines.length && lines[i].startsWith('|'); i++) rows.push(lines[i]);
      const cells = (r) => r.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
      const body = rows.slice(2).map(cells);
      out.push(h('div', { class: 'table-wrap' }, h('table', { class: 'guide-table' },
        h('thead', {}, h('tr', {}, cells(rows[0]).map((c) => h('th', {}, mdInline(c))))),
        h('tbody', {}, body.map((r) => h('tr', {}, r.map((c) => h('td', {}, mdInline(c)))))))));
    } else if ((m = line.match(/^( *)(-|\d+\.) /))) {
      const ordered = m[2] !== '-', base = m[1].length, items = [];
      while (i < lines.length) {
        const im = lines[i].match(/^( *)(-|\d+\.) (.*)$/);
        if (!im || im[1].length !== base || (im[2] !== '-') !== ordered) break;
        const inner = base + im[2].length + 1, sub = [im[3]];
        for (i++; i < lines.length; i++) {
          const l = lines[i];
          if (l.trim() && indent(l) < inner) break;
          if (!l.trim() && !(lines[i + 1] && lines[i + 1].trim() && indent(lines[i + 1]) >= inner)) break;
          sub.push(l.slice(inner));
        }
        items.push(sub);
      }
      out.push(h(ordered ? 'ol' : 'ul', {}, items.map((sub) => {
        // the item's own text runs on until a blank line or a nested block
        let j = 1;
        while (j < sub.length && sub[j].trim() && !MD_BLOCK_START.test(sub[j])) j++;
        return h('li', {}, mdInline(sub.slice(0, j).map((l) => l.trim()).join(' ')), mdBlocks(sub.slice(j)));
      })));
    } else {
      const para = [lines[i++].trim()];   // always take one line, so an odd line can't stall the loop
      for (; i < lines.length && lines[i].trim() && !MD_BLOCK_START.test(lines[i]); i++) para.push(lines[i].trim());
      out.push(h('p', {}, mdInline(para.join(' '))));
    }
  }
  return out;
}

async function guidePage(name = 'how-to-use', section) {
  if (!GUIDE_TITLES[name]) { section = name; name = 'how-to-use'; }
  setCrumbs([{ label: 'All agents', href: '#/' }, { label: GUIDE_TITLES[name] }]);
  const r = await fetch(`/api/guides/${name}`, { headers: TOKEN ? { Authorization: 'Bearer ' + TOKEN } : {} });
  if (!r.ok) throw new Error(r.status === 404 ? 'the guide is missing on this server' : r.statusText);
  const lines = (await r.text()).split('\n');
  const titleAt = lines.findIndex((l) => l.startsWith('# '));
  const title = titleAt >= 0 ? lines.splice(titleAt, 1)[0].slice(2) : GUIDE_TITLES[name];
  const blocks = mdBlocks(lines);
  const sections = blocks.filter((b) => b.tagName === 'H2');
  const toc = sections.length > 3 ? h('nav', { class: 'card guide-toc', 'aria-label': 'Contents' }, h('h3', {}, 'Contents'),
    h('ol', {}, sections.map((s) => h('li', {}, h('a', { href: '#', onclick: (e) => { e.preventDefault(); s.scrollIntoView({ behavior: 'smooth' }); } }, s.textContent))))) : null;
  $app.replaceChildren(h('div', { class: toc ? 'guide-layout' : '' }, toc,
    h('article', { class: 'card guide' }, h('h1', {}, title), blocks)));
  const target = section && document.getElementById('g-' + section);
  if (target) requestAnimationFrame(() => target.scrollIntoView());
}

async function newAgentPage() {
  setCrumbs([{ label: 'All agents', href: '#/' }, { label: 'New agent' }]);
  const form = h('form', { class: 'card stack', onsubmit: async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    if (!f.get('name').trim()) return toast('Give the agent a name', true);
    try {
      const a = await api('/api/agents', { method: 'POST', body: { name: f.get('name').trim(), description: f.get('description'), owner: f.get('owner'), overall_target: Number(f.get('target') || 75) } });
      toast('Agent created'); location.hash = `#/agent/${a.id}/evaluators`;
    } catch (err) { toast(err.message, true); }
  } },
  h('h2', {}, 'Add an agent'),
  h('div', { class: 'form' },
    h('label', { class: 'field' }, h('span', {}, 'Name'), h('input', { name: 'name', id: 'na-name', required: true, placeholder: 'e.g. AI Search' })),
    h('label', { class: 'field' }, h('span', {}, 'Owner'), h('input', { name: 'owner', id: 'na-owner', placeholder: 'team or person' })),
    h('label', { class: 'field' }, h('span', {}, 'Overall score target'), h('input', { name: 'target', id: 'na-target', type: 'number', value: 75, min: 0, max: 100 })),
    h('label', { class: 'field wide' }, h('span', {}, 'What it does'), h('input', { name: 'description', id: 'na-desc' }))),
  h('div', { class: 'row' }, h('button', { class: 'primary', type: 'submit' }, 'Create agent'), h('a', { href: '#/' }, 'Cancel')));
  $app.replaceChildren(form);
}

// ------------------------------------------------------------------ agent page
// Set-up order first (gold set → reference data → input & output → evaluators → QC runs → activity);
// connecting the agent and watching it live sit apart at the right end.
const AGENT_TABS = [['gold', 'Gold sets'], ['lists', 'Reference data'], ['io', 'Input & output'], ['evaluators', 'Evaluators'], ['qc', 'QC runs'], ['activity', 'Activity']];
const AGENT_TABS_RIGHT = [['connect', 'Connect agent (SDK)'], ['live', 'Live monitoring']];

async function agentPage(id, tab = 'qc') {
  await types();
  const a = await api(`/api/agents/${id}`);
  setCrumbs([{ label: 'All agents', href: '#/' }, { label: a.name }]);
  const body = h('div', { class: 'stack' });
  $app.replaceChildren(
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, a.name), h('p', { class: 'sub' }, a.description || '')),
      h('div', { class: 'row note' }, h('span', {}, 'Overall target ≥ ' + fmt.n(a.overall_target)),
        h('a', { href: TAB_GUIDE[tab] ? '#/guide/' + TAB_GUIDE[tab] : '#/guide', title: 'Step-by-step guide for this tab' }, 'How to use this tab'))),
    h('nav', { class: 'tabs' }, AGENT_TABS.map(([k, l]) => h('a', { href: `#/agent/${id}/${k}`, class: k === tab ? 'on' : '' }, l)),
      h('span', { class: 'tabs-gap', 'aria-hidden': 'true' }),
      AGENT_TABS_RIGHT.map(([k, l]) => h('a', { href: `#/agent/${id}/${k}`, class: k === tab ? 'on' : '' }, l))),
    body);
  const fn = { qc: qcTab, live: liveTab, io: ioTab, evaluators: evaluatorsTab, gold: goldTab, lists: listsTab, connect: connectTab, activity: activityTab }[tab] || qcTab;
  await fn(a, body);
}

// ---- QC runs
async function qcTab(a, body) {
  const [batches, golds] = await Promise.all([api(`/api/agents/${a.id}/batches`), api(`/api/agents/${a.id}/goldsets`)]);
  const result = h('div');
  const form = h('form', { class: 'card stack', onsubmit: async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    if (!f.get('file') || !f.get('file').name) return toast('Choose the outputs file', true);
    const btn = e.target.querySelector('button[type=submit]'); btn.disabled = true; btn.textContent = 'Scoring…';
    try {
      const r = await api(`/api/agents/${a.id}/batches`, { method: 'POST', body: f });
      toast(`Scored ${r.runs} outputs`);
      if (r.unmatched_keys.length || r.missing_from_outputs.length) {
        result.replaceChildren(h('div', { class: 'callout' },
          r.unmatched_keys.length ? h('div', {}, `${r.unmatched_keys.length} output rows had no matching gold key, so gold-based checks were skipped for them: ${r.unmatched_keys.slice(0, 8).join(', ')}`) : null,
          r.missing_from_outputs.length ? h('div', {}, `${r.missing_from_outputs.length} gold items had no output: ${r.missing_from_outputs.slice(0, 8).join(', ')}`) : null,
          h('a', { href: `#/batch/${r.id}` }, 'Open the run report →')));
      } else location.hash = `#/batch/${r.id}`;
    } catch (err) { toast(err.message, true); } finally { btn.disabled = false; btn.textContent = 'Upload and score'; }
  } },
  h('div', { class: 'card-head' }, h('h2', {}, 'New QC run'), h('a', { href: `/api/templates/outputs.csv?agent_id=${a.id}` }, 'Download outputs template (CSV)')),
  h('p', { class: 'note' }, 'Upload the agent\'s outputs for a gold set. Each row needs the gold item\'s key; rule-based evaluators score immediately and rubric items go to the QC queue.'),
  golds.length ? h('div', { class: 'form' },
    h('label', { class: 'field' }, h('span', {}, 'Run name'), h('input', { name: 'name', id: 'qc-name', required: true, value: `QC ${new Date().toLocaleDateString('en', { day: 'numeric', month: 'short' })}` })),
    h('label', { class: 'field' }, h('span', {}, 'Agent version'), h('input', { name: 'agent_version', id: 'qc-version', placeholder: 'e.g. prompt v12' })),
    h('label', { class: 'field' }, h('span', {}, 'Gold set'), h('select', { name: 'gold_set_id', id: 'qc-gold' }, golds.map((g) => h('option', { value: g.id }, `${g.name} (${g.items})`)))),
    h('label', { class: 'field' }, h('span', {}, 'Outputs file'), h('input', { name: 'file', id: 'qc-file', type: 'file', accept: '.csv,.tsv,.xlsx,.json,.jsonl' }),
      h('small', {}, 'CSV, Excel, JSON or JSONL. Columns: key, output.<field>, optional latency_ms.')),
    h('label', { class: 'field wide' }, h('span', {}, 'Notes'), h('input', { name: 'notes', id: 'qc-notes', placeholder: 'what changed in this version' })))
    : h('div', { class: 'callout' }, 'Upload a gold set first. ', h('a', { href: `#/agent/${a.id}/gold` }, 'Go to gold sets →')),
  golds.length ? h('div', {}, h('button', { class: 'primary', type: 'submit' }, 'Upload and score')) : null,
  result);

  const table = batches.length ? h('div', { class: 'table-wrap' }, h('table', {},
    h('thead', {}, h('tr', {}, ['Run', 'Agent version', 'Date', 'By'].map((t) => h('th', {}, t)), ['Outputs', 'Score', 'Pass', 'Fail', 'Needs QC'].map((t) => h('th', { class: 'n' }, t)))),
    h('tbody', {}, batches.map((b) => h('tr', { class: 'click', onclick: () => { location.hash = `#/batch/${b.id}`; } },
      h('td', {}, h('a', { href: `#/batch/${b.id}` }, b.name)), h('td', {}, b.agent_version || '—'), h('td', {}, fmt.date(b.created_at)), h('td', {}, b.created_by || '—'),
      h('td', { class: 'n' }, b.runs), h('td', { class: 'n' + (b.score !== null && b.score < a.overall_target ? ' miss' : '') }, fmt.n(b.score)),
      h('td', { class: 'n' }, b.passing), h('td', { class: 'n' + (b.failing ? ' miss' : '') }, b.failing), h('td', { class: 'n' }, b.pending_manual || '—'))))))
    : h('div', { class: 'card empty' }, 'No QC runs yet.');
  body.replaceChildren(form, h('h2', {}, 'QC run history'), table);
}

// ---- batch report
async function batchPage(id, view = 'report') {
  await types();
  const rep = await api(`/api/batches/${id}/report`);
  const b = rep.batch;
  const agent = await api(`/api/agents/${b.agent_id}`);
  const qcMetrics = rep.metrics.filter((m) => m.enabled && (m.run_batch || m.scored || Object.keys(m.counts).length));
  setCrumbs([{ label: 'All agents', href: '#/' }, { label: agent.name, href: `#/agent/${agent.id}/qc` }, { label: b.name }]);
  const tiles = h('div', { class: 'tiles' },
    h('div', { class: 'tile' }, h('span', { class: 'label' }, 'Overall score'), h('span', { class: 'big' + (rep.score !== null && rep.score < rep.target ? ' down' : '') }, fmt.n(rep.score)),
      h('span', { class: 'note' }, 'target ≥ ', fmt.n(rep.target), ' · ', deltaEl(rep.change), rep.previous_batch ? ' vs ' + rep.previous_batch.name : '')),
    h('div', { class: 'tile' }, h('span', { class: 'label' }, 'Metrics on target'), h('span', { class: 'big' }, `${qcMetrics.filter((m) => m.status === 'pass').length} of ${qcMetrics.length}`),
      h('span', { class: 'note' }, `${qcMetrics.filter((m) => m.status === 'not_run').length} not scored yet`)),
    h('div', { class: 'tile' }, h('span', { class: 'label' }, 'Outputs scored'), h('span', { class: 'big' }, fmt.n(rep.runs, 0)), h('span', { class: 'note' }, b.agent_version || 'no version noted')),
    h('div', { class: 'tile' }, h('span', { class: 'label' }, 'Waiting for QC'), h('span', { class: 'big' + (rep.pending_manual ? ' down' : '') }, fmt.n(rep.pending_manual, 0)),
      rep.pending_manual ? h('a', { href: `#/batch/${id}/qc` }, 'Score them →') : h('span', { class: 'note' }, 'all manual checks done')));

  const tabs = h('nav', { class: 'tabs' }, [['report', 'Report'], ['qc', `QC scoring${rep.pending_manual ? ` (${rep.pending_manual})` : ''}`], ['items', 'By item']].map(([k, l]) => h('a', { href: `#/batch/${id}/${k}`, class: k === view ? 'on' : '' }, l)));
  const body = h('div', { class: 'stack' });
  $app.replaceChildren(
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, b.name),
      h('p', { class: 'sub' }, `${agent.name} · ${fmt.date(b.created_at)}${b.created_by ? ' · by ' + b.created_by : ''}${b.notes ? ' · ' + b.notes : ''}`)),
      h('div', { class: 'row' },
        h('button', { onclick: async () => { try { await api(`/api/batches/${id}/rescore`, { method: 'POST' }); toast('Re-scored with the current evaluators'); route(); } catch (e) { toast(e.message, true); } } }, 'Re-score with current evaluators'),
        h('button', { class: 'danger', onclick: async () => { if (!confirm(`Delete QC run "${b.name}" and its results?`)) return; await api(`/api/batches/${id}`, { method: 'DELETE' }); location.hash = `#/agent/${agent.id}/qc`; } }, 'Delete'))),
    tiles, tabs, body);
  if (view === 'qc') return qcScoring(id, body);
  if (view === 'items') return itemsMatrix(rep, body);

  const mt = h('div', { class: 'table-wrap' }, h('table', {},
    h('thead', {}, h('tr', {}, h('th', {}, 'Metric'), h('th', {}, 'Health component'), h('th', {}, 'Type'), ['Target', 'Earlier', 'Latest', 'Change', 'Scored'].map((t) => h('th', { class: 'n' }, t)), h('th', {}, 'Status'), h('th', {}, 'In score'))),
    h('tbody', {}, qcMetrics.map((m) => h('tr', {},
      h('td', { class: 'wrap' }, m.name), h('td', {}, m.component || '—'), h('td', {}, typeOf(m.type).label || m.type),
      h('td', { class: 'n' }, fmt.target(m)), h('td', { class: 'n' }, fmt.unit(m.earlier, m.unit)),
      h('td', { class: 'n' + (m.status === 'fail' ? ' miss' : '') }, fmt.unit(m.value, m.unit)),
      h('td', { class: 'n' }, deltaEl(m.change, m.direction !== 'max')),
      h('td', { class: 'n' }, m.scored + (m.counts.pending ? ` (+${m.counts.pending} QC)` : '') + (m.counts.skipped ? ` (${m.counts.skipped} skipped)` : '')),
      h('td', {}, pill(m.status)), h('td', {}, m.in_score ? 'Yes' : '—'))))));
  body.replaceChildren(
    h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, 'Latest value against target'),
      h('div', { class: 'legend' }, h('span', {}, h('i', { style: { background: 'var(--chart-ok)' } }), 'On target'), h('span', {}, h('i', { style: { background: 'var(--chart-bad)' } }), 'Below target'), h('span', {}, '| target · ○ earlier run'))),
      metricBars(qcMetrics)),
    healthCard(rep.health, rep.score),
    h('div', { class: 'card-head' }, h('h2', {}, 'Scorecard'), h('span', { class: 'note' }, rep.health && rep.health.length
      ? 'Overall score = weighted average of the health components; each component is the average of its "In score" percentage metrics.'
      : 'Overall score = average of the "In score" percentage metrics where higher is better.')),
    mt);
}

// Overall health: weighted average of the agent's health components (one table for reports and live monitoring)
function healthCard(health, score, note) {
  if (!health || !health.length) return null;
  const total = health.reduce((t, c) => t + (c.weight || 0), 0);
  const counted = health.filter((c) => c.score !== null && c.weight > 0).reduce((t, c) => t + c.weight, 0);
  return h('div', { class: 'card stack' },
    h('div', { class: 'card-head' }, h('h2', {}, 'Overall health'), h('span', { class: 'note' }, note || 'Weighted average of the components below')),
    h('div', { class: 'table-wrap' }, h('table', {},
      h('thead', {}, h('tr', {}, h('th', {}, 'Component'), h('th', { class: 'n' }, 'Weight'), h('th', { class: 'n' }, 'Share'), h('th', { class: 'n' }, 'Score'), h('th', { class: 'n' }, 'Metrics scored'))),
      h('tbody', {}, health.map((c) => h('tr', {},
        h('td', {}, c.name),
        h('td', { class: 'n' }, fmt.n(c.weight, 2)),
        h('td', { class: 'n' }, total ? fmt.n(100 * c.weight / total, 1) + '%' : '—'),
        h('td', { class: 'n' }, c.score === null ? h('span', { class: 'note' }, 'not scored yet') : fmt.n(c.score)),
        h('td', { class: 'n' }, `${c.metrics} of ${c.defined}`))),
        h('tr', {}, h('td', {}, h('b', {}, 'Overall health')), h('td', { class: 'n' }, fmt.n(total, 2)), h('td', { class: 'n' }, '100%'),
          h('td', { class: 'n' }, h('b', {}, fmt.n(score))), h('td', { class: 'n note' }, counted < total ? 'unscored components share their weight' : ''))))));
}

function itemsMatrix(rep, body) {
  const search = h('input', { type: 'search', id: 'item-search', placeholder: 'Search items', style: { width: '240px' } });
  const evs = rep.evaluators.filter((e) => rep.rows.some((r) => r.cells[e.id]));
  const tbody = h('tbody');
  const render = () => {
    const q = search.value.trim().toLowerCase();
    tbody.replaceChildren(...rep.rows.filter((r) => !q || r.key.toLowerCase().includes(q)).map((r) => h('tr', {},
      h('td', {}, h('a', { href: `#/run/${r.run_id}` }, r.key)),
      evs.map((e) => {
        const c = r.cells[e.id];
        if (!c) return h('td', { class: 'n' }, '');
        const cls = c.status === 'pass' ? 'cell-pass' : c.status === 'fail' ? 'cell-fail' : c.status === 'pending' ? 'cell-pending' : '';
        return h('td', { class: 'n ' + cls, title: c.reason || '' }, c.value === null ? STATUS_LABEL[c.status] || '' : fmt.n(c.value, 1));
      }))));
  };
  search.addEventListener('input', render);
  render();
  body.replaceChildren(
    h('div', { class: 'row' }, search, h('span', { class: 'note' }, 'Hover a cell for the reason. Green meets the target, red misses it, amber waits for QC.')),
    h('div', { class: 'table-wrap tall' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Item'), evs.map((e) => h('th', { class: 'n', title: fmt.target(e) }, e.name)))), tbody)));
}

async function qcScoring(batchId, body) {
  const showDone = h('input', { type: 'checkbox', id: 'qc-done' });
  const evSel = h('select', { id: 'qc-ev' }, h('option', { value: '' }, 'All QC checks'));
  const list = h('div', { class: 'stack' });
  const load = async () => {
    const items = await api(`/api/batches/${batchId}/manual-queue?include_done=${showDone.checked}${evSel.value ? '&evaluator_id=' + evSel.value : ''}`);
    const evs = new Map(items.map((i) => [i.evaluator.id, i.evaluator]));
    if (evSel.options.length === 1) evs.forEach((e) => evSel.append(h('option', { value: e.id }, e.name)));
    if (!items.length) { list.replaceChildren(h('div', { class: 'card empty' }, showDone.checked ? 'No manual checks in this run.' : 'Nothing waiting for QC in this run.')); return; }
    list.replaceChildren(...items.map(qcItem));
  };
  const show = (v) => (v === null || v === undefined ? '(empty)' : typeof v === 'string' ? v : JSON.stringify(v, null, 2));
  function qcItem(it) {
    const e = it.evaluator;
    const box = h('div', { class: 'qc-item card' + (it.status !== 'pending' ? ' done' : '') });
    const save = async (payload) => {
      try {
        const r = await api(`/api/results/${it.result_id}/manual`, { method: 'POST', body: payload });
        box.classList.add('done');
        status.replaceChildren(pill(r.status), h('span', { class: 'note' }, ' ' + fmt.unit(r.value, e.unit)));
      } catch (err) { toast(err.message, true); }
    };
    const status = h('span', {}, it.status === 'pending' ? pill('pending') : [pill(it.status), h('span', { class: 'note' }, ' ' + fmt.unit(it.value, e.unit))]);
    let actions;
    if (e.type === 'rubric') {
      const cur = it.manual_input && it.manual_input.rating;
      actions = [h('span', { class: 'note' }, 'Rating'), [1, 2, 3, 4, 5].map((n) => h('button', { class: 'rate' + (cur === n ? ' on' : ''), type: 'button', onclick: (ev) => {
        box.querySelectorAll('.rate').forEach((x) => x.classList.toggle('on', x === ev.target)); save({ rating: n });
      } }, n))];
    } else if (e.type === 'manual_ratio') {
      const num = h('input', { type: 'number', min: 0, style: { width: '80px' }, 'aria-label': e.params.numerator_label || 'Correct', value: it.manual_input ? it.manual_input.numerator : '' });
      const den = h('input', { type: 'number', min: 1, style: { width: '80px' }, 'aria-label': e.params.denominator_label || 'Total', value: it.manual_input ? it.manual_input.denominator : '' });
      actions = [h('span', { class: 'note' }, e.params.numerator_label || 'Correct'), num, h('span', { class: 'note' }, 'of ' + (e.params.denominator_label || 'total').toLowerCase()), den,
        h('button', { type: 'button', onclick: () => { if (num.value === '' || !Number(den.value)) return toast('Enter both counts; the total must be above 0', true); save({ numerator: Number(num.value), denominator: Number(den.value) }); } }, 'Save')];
    } else {
      const cnt = h('input', { type: 'number', min: 0, style: { width: '80px' }, 'aria-label': 'Count', value: it.manual_input ? it.manual_input.count : '' });
      actions = [h('span', { class: 'note' }, 'Count'), cnt, h('button', { type: 'button', onclick: () => { if (cnt.value === '') return toast('Enter a count', true); save({ count: Number(cnt.value) }); } }, 'Save')];
    }
    box.append(
      h('div', { class: 'head' }, h('h3', {}, `${it.key} · ${e.name}`), status),
      h('div', { class: 'stack', style: { gap: '4px' } }, h('span', { class: 'label' }, 'Gold'), h('div', { class: 'val' }, show(it.gold_value))),
      h('div', { class: 'stack', style: { gap: '4px' } }, h('span', { class: 'label' }, 'Agent output'), h('div', { class: 'val' }, show(it.output_value))),
      e.params.rubric ? h('details', { style: { gridColumn: '1 / -1' } }, h('summary', {}, 'Rubric'), h('p', { class: 'note' }, e.params.rubric)) : null,
      h('div', { class: 'actions' }, actions, h('a', { href: `#/run/${it.run_id}`, style: { marginLeft: 'auto' } }, 'Full run →')));
    return box;
  }
  showDone.addEventListener('change', load);
  evSel.addEventListener('change', load);
  body.replaceChildren(h('div', { class: 'row' }, evSel, h('label', { class: 'check' }, showDone, 'Show already scored')), list);
  await load();
}

// ---- live
async function liveTab(a, body) {
  const win = h('select', { id: 'live-window' }, [[24, 'Last 24 hours'], [168, 'Last 7 days'], [720, 'Last 30 days']].map(([v, l]) => h('option', { value: v }, l)));
  const content = h('div', { class: 'stack' });
  const load = async () => {
    const [d, runs] = await Promise.all([api(`/api/agents/${a.id}/live?hours=${win.value}`), api(`/api/agents/${a.id}/runs?source=sdk&limit=25`)]);
    const metrics = d.metrics.filter((m) => m.enabled && !m.manual && (m.run_live || m.scored));
    content.replaceChildren(
      d.live_enabled ? null : h('div', { class: 'callout bad' }, 'Live evaluation is paused for this agent. Runs are still logged but not scored.'),
      h('div', { class: 'tiles' },
        h('div', { class: 'tile' }, h('span', { class: 'label' }, 'Runs logged'), h('span', { class: 'big' }, fmt.n(d.runs, 0))),
        h('div', { class: 'tile' }, h('span', { class: 'label' }, d.health && d.health.length ? 'Live health' : 'Live score'), h('span', { class: 'big' }, fmt.n(d.score)), h('span', { class: 'note' }, 'same rule as the QC score')),
        h('div', { class: 'tile' }, h('span', { class: 'label' }, 'Latency p50'), h('span', { class: 'big' }, fmt.unit(d.latency_p50, 'ms'))),
        h('div', { class: 'tile' }, h('span', { class: 'label' }, 'Latency p95'), h('span', { class: 'big' }, fmt.unit(d.latency_p95, 'ms')))),
      healthCard(d.health, d.score, 'Live runs in this window'),
      h('div', { class: 'card' }, h('h2', {}, 'Share of checks passing'), h('p', { class: 'note' }, 'All live rule-based checks combined, per hour (per day for 30 days).'), lineChart(d.series)),
      h('div', { class: 'table-wrap' }, h('table', {},
        h('thead', {}, h('tr', {}, h('th', {}, 'Evaluator'), ['Target', 'Value', 'Checked', 'Skipped', 'Errors'].map((t) => h('th', { class: 'n' }, t)), h('th', {}, 'Status'))),
        h('tbody', {}, metrics.map((m) => h('tr', {}, h('td', {}, m.name), h('td', { class: 'n' }, fmt.target(m)),
          h('td', { class: 'n' + (m.status === 'fail' ? ' miss' : '') }, fmt.unit(m.value, m.unit)), h('td', { class: 'n' }, m.scored),
          h('td', { class: 'n' }, m.counts.skipped || 0), h('td', { class: 'n' }, m.counts.error || 0), h('td', {}, pill(m.status))))))),
      h('h2', {}, 'Latest logged runs'),
      runs.runs.length ? h('div', { class: 'table-wrap' }, h('table', {},
        h('thead', {}, h('tr', {}, h('th', {}, 'Run'), h('th', {}, 'Gold key'), h('th', {}, 'Version'), h('th', {}, 'Time'), ['Latency', 'Pass', 'Fail', 'Errors'].map((t) => h('th', { class: 'n' }, t)))),
        h('tbody', {}, runs.runs.map((r) => h('tr', { class: 'click', onclick: () => { location.hash = `#/run/${r.id}`; } },
          h('td', {}, h('a', { href: `#/run/${r.id}` }, '#' + r.id)), h('td', {}, r.key || '—'), h('td', {}, r.agent_version || '—'), h('td', {}, fmt.date(r.created_at)),
          h('td', { class: 'n' }, fmt.unit(r.latency_ms, 'ms')), h('td', { class: 'n' }, r.pass), h('td', { class: 'n' + (r.fail ? ' miss' : '') }, r.fail), h('td', { class: 'n' }, r.error))))))
        : h('div', { class: 'card empty' }, 'No runs logged yet. Install the SDK from the "Connect agent" tab and every run will appear here.'));
  };
  win.addEventListener('change', load);
  const toggle = switchEl(a.live_enabled, async (on, e) => {
    try { await api(`/api/agents/${a.id}`, { method: 'PATCH', body: { live_enabled: on } }); a.live_enabled = on; toast(on ? 'Live evaluation on' : 'Live evaluation paused'); load(); }
    catch (err) { e.target.checked = !on; toast(err.message, true); }
  }, 'Evaluate live runs');
  body.replaceChildren(h('div', { class: 'row' }, win, h('label', { class: 'check' }, toggle, 'Evaluate every logged run'),
    h('button', { class: 'ghost', onclick: load }, 'Refresh')), content);
  await load();
}

// ---- evaluators
function checkedAgainst(e) {
  if (!e.needs_expected && e.type !== 'contains_all') return '—';
  const src = e.expected_source || 'gold';
  if (src === 'list') return h('span', { class: 'wrap' }, e.type === 'follows_rules' ? 'Rule file: ' : '', h('b', {}, e.reference_list_name || '(deleted file)'),
    e.type !== 'follows_rules' && e.reference_column ? h('span', {}, ' → ', h('code', {}, e.reference_column.replace(/^\*\./, ''))) : '');
  if (src === 'values') return h('span', { class: 'wrap' }, 'Values: ', h('code', {}, (e.expected_values || []).slice(0, 4).join(', ') + ((e.expected_values || []).length > 4 ? ', …' : '')));
  if (src === 'input') return h('span', {}, 'Input: ', h('code', {}, e.expected_path || '(whole input)'));
  if (src === 'none') return '—';
  return h('span', {}, 'Gold: ', h('code', {}, e.expected_path || e.output_path || '(whole)'));
}

// Health components and weights for an agent (e.g. Filter & Value Accuracy 0.25), edited on the Evaluators tab
function healthEditor(a, evs) {
  const rows = (a.health_components || []).map((c) => ({ name: c.name, weight: c.weight, old_name: c.name }));
  const box = h('div', { class: 'stack' });
  const totalEl = h('span', { class: 'note' });
  const draw = () => {
    const total = rows.reduce((t, r) => t + (Number(r.weight) || 0), 0);
    totalEl.textContent = rows.length ? `Weights add up to ${fmt.n(total, 2)}` + (Math.abs(total - 1) > 1e-6 && Math.abs(total - 100) > 1e-6
      ? ' (not 1 or 100: each weight is divided by the total, so the shares below still add up to 100%)' : '') : '';
    box.replaceChildren(rows.length ? h('div', { class: 'table-wrap' }, h('table', {},
      h('thead', {}, h('tr', {}, h('th', {}, 'Component'), h('th', { class: 'n' }, 'Weight'), h('th', { class: 'n' }, 'Share'), h('th', { class: 'n' }, 'Evaluators'), h('th', {}, ''))),
      h('tbody', {}, rows.map((r, i) => h('tr', {},
        h('td', {}, h('input', { value: r.name, placeholder: 'e.g. Filter & Value Accuracy', style: { width: '100%' }, oninput: (ev) => { r.name = ev.target.value; } })),
        h('td', { class: 'n' }, h('input', { type: 'number', step: 'any', min: 0, value: r.weight, style: { width: '90px' }, oninput: (ev) => { r.weight = ev.target.value === '' ? 0 : Number(ev.target.value); draw(); } })),
        h('td', { class: 'n' }, total ? fmt.n(100 * (Number(r.weight) || 0) / total, 1) + '%' : '—'),
        h('td', { class: 'n' }, evs.filter((e) => e.component === r.old_name && e.enabled).length),
        h('td', {}, h('button', { class: 'ghost danger', title: 'Remove', onclick: () => { rows.splice(i, 1); draw(); } }, '✕'))))))) : h('p', { class: 'note' }, 'No components yet: the overall score is the plain average of the "In score" metrics.'),
      h('div', { class: 'row' }, h('button', { onclick: () => { rows.push({ name: '', weight: 0 }); draw(); } }, '+ Add component'), totalEl,
        h('button', { class: 'primary', onclick: async () => {
          try { await api(`/api/agents/${a.id}/health`, { method: 'PUT', body: { components: rows.filter((r) => r.name.trim()).map((r) => ({ name: r.name.trim(), weight: Number(r.weight) || 0, old_name: r.old_name || null })) } }); toast('Health weights saved'); route(); }
          catch (err) { toast(err.message, true); }
        } }, 'Save weights')));
  };
  draw();
  return h('details', { class: 'card', open: !!rows.length }, h('summary', {}, 'Overall health: components and weights'),
    h('p', { class: 'note', style: { margin: '8px 0' } }, 'The agent\'s overall health is the weighted average of these components. Each component\'s score is the average of the "In score" evaluators placed in it (choose the component in the evaluators table or form).'),
    box);
}

async function evaluatorsTab(a, body) {
  const [evs, lists, { fields, inputs = [] }] = await Promise.all([api(`/api/agents/${a.id}/evaluators`), api(`/api/agents/${a.id}/lists`), api(`/api/agents/${a.id}/fields`)]);
  const patch = async (e, change, msg) => {
    try { await api(`/api/evaluators/${e.id}`, { method: 'PATCH', body: change }); toast(msg); return true; }
    catch (err) { toast(err.message, true); return false; }
  };
  const componentSelect = (e) => (a.health_components || []).length ? h('select', { 'aria-label': 'Health component', onchange: async (ev) => {
    if (await patch(e, { component: ev.target.value }, `${e.name}: ${ev.target.value || 'no component'}`)) e.component = ev.target.value; else ev.target.value = e.component || '';
  } }, h('option', { value: '' }, '—'), a.health_components.map((c) => h('option', { value: c.name, selected: c.name === e.component }, c.name))) : h('span', { class: 'note' }, '—');
  const tog = (e, key, label) => switchEl(e[key], async (on, ev) => {
    if (!(await patch(e, { [key]: on }, `${e.name}: ${label} ${on ? 'on' : 'off'}`))) ev.target.checked = !on; else e[key] = on;
  }, label);
  const table = evs.length ? h('div', { class: 'table-wrap' }, h('table', {},
    h('thead', {}, h('tr', {}, h('th', {}, 'On'), h('th', {}, 'Evaluator'), h('th', {}, 'Metric'), h('th', {}, 'Field tested'), h('th', {}, 'Checked against'), h('th', { class: 'n' }, 'Target'),
      h('th', {}, 'Health component'), h('th', { title: 'Run on every SDK-logged run' }, 'Live'), h('th', { title: 'Run on QC uploads' }, 'QC runs'), h('th', { title: 'Counts toward the overall score' }, 'In score'), h('th', { class: 'n' }, 'Ver.'), h('th', {}, ''))),
    h('tbody', {}, evs.map((e) => h('tr', {},
      h('td', {}, tog(e, 'enabled', 'Enabled')),
      h('td', { class: 'wrap' }, h('div', {}, e.name), h('div', { class: 'note' }, e.pillar || '')),
      h('td', {}, metricFor(e).name, h('div', { class: 'note' }, metricFor(e).area + (e.manual ? ' · QC enters' : ''))),
      h('td', {}, h('code', {}, e.output_path || '(whole output)')),
      h('td', {}, checkedAgainst(e)),
      h('td', { class: 'n' }, fmt.target(e)),
      h('td', {}, componentSelect(e)),
      h('td', {}, e.manual ? '—' : tog(e, 'run_live', 'Live')),
      h('td', {}, tog(e, 'run_batch', 'QC runs')),
      h('td', {}, tog(e, 'in_score', 'In score')),
      h('td', { class: 'n' }, 'v' + e.version),
      h('td', {}, h('div', { class: 'row', style: { gap: '4px', flexWrap: 'nowrap' } },
        h('button', { class: 'ghost', onclick: () => openBuilder(e) }, 'Edit'),
        h('button', { class: 'ghost danger', onclick: async () => { if (!confirm(`Delete evaluator "${e.name}" and all its results?`)) return; await api(`/api/evaluators/${e.id}`, { method: 'DELETE' }); toast('Deleted'); route(); } }, 'Delete'))))))))
    : h('div', { class: 'card empty' }, 'No evaluators yet. Add the first one below.');
  const builderSlot = h('div');
  const show = (el) => { builderSlot.replaceChildren(el); builderSlot.scrollIntoView({ behavior: 'smooth', block: 'start' }); };
  function openBuilder(existing) { show(evaluatorForm(a, existing, fields, lists, () => route(), inputs)); }
  body.replaceChildren(
    h('div', { class: 'page-head' }, h('div', {}, h('h2', {}, 'Evaluators'),
      h('p', { class: 'note' }, 'Rule-based checks run automatically on QC uploads and, when "Live" is on, on every run the SDK logs. Turning one off stops new scoring; past results stay. Editing the logic creates a new version.')),
      h('div', { class: 'row' }, h('a', { class: 'btn', href: `/api/agents/${a.id}/evaluators/export` }, 'Export JSON'),
        h('label', { class: 'btn', title: 'Load an evaluation plan (health weights and evaluators), e.g. an Export JSON from another agent' }, 'Import plan',
          h('input', { type: 'file', accept: '.json', hidden: true, onchange: async (ev) => {
            const f = ev.target.files[0]; if (!f) return;
            const fd = new FormData(); fd.append('file', f);
            try { const r = await api(`/api/agents/${a.id}/evaluators/import`, { method: 'POST', body: fd }); toast(`Plan imported: ${r.created} evaluators added, ${r.updated} updated`); route(); }
            catch (err) { toast(err.message, true); } finally { ev.target.value = ''; }
          } })), h('button', { class: 'primary', onclick: () => openBuilder(null) }, '+ Add evaluator'))),
    healthEditor(a, evs), table, builderSlot);
}

// Evaluator form. The user picks a ready-made metric from an eval area, then maps it: which field, and where
// the correct or allowed values come from. Each metric is a preset over the rule-based check types.
// fields: 'single' one value | 'number' | 'list' a list or each item of a list | 'any' | 'whole' the whole output
// source: 'answer' gold set | 'allowed' reference file column or typed values | 'rules' a rule file | 'none'
const METRICS = [
  { id: 'accuracy', area: 'Correctness', name: 'Accuracy', type: 'exact_match', fields: 'any', source: 'answer', form: 'pass_fail', target: 90,
    desc: 'The value equals the correct answer: the gold answer for the case, or any value of a reference column (e.g. a filter that exists in your schema).',
    formula: 'correct cases / all cases' },
  { id: 'precision', area: 'Correctness', name: 'Precision', type: 'list_precision', fields: 'list', source: 'answer', form: 'score', target: 90,
    desc: 'Of what the agent returned, how much is correct.', formula: 'TP / (TP + FP)' },
  { id: 'recall', area: 'Correctness', name: 'Recall', type: 'list_recall', fields: 'list', source: 'answer', form: 'score', target: 90,
    desc: 'Of what is correct, how much the agent found.', formula: 'TP / (TP + FN)' },
  { id: 'f1', area: 'Correctness', name: 'F1 score', type: 'list_f1', fields: 'list', source: 'answer', form: 'score', target: 90,
    desc: 'Balance of precision and recall.', formula: '2·TP / (2·TP + FP + FN)' },
  { id: 'exact_set', area: 'Correctness', name: 'Exact set', type: 'same_items', fields: 'list', source: 'answer', form: 'pass_fail', target: 90,
    desc: 'All the right items and nothing else, in any order.', formula: 'cases with exactly the right items / all cases' },
  { id: 'numeric', area: 'Correctness', name: 'Numeric accuracy', type: 'numeric_tolerance', fields: 'number', source: 'answer', form: 'pass_fail', target: 90,
    desc: 'The number is within a tolerance of the correct number.', formula: '|value − correct| ≤ tolerance' },
  { id: 'url', area: 'Correctness', name: 'URL / domain accuracy', type: 'url_match', fields: 'single', source: 'answer', form: 'pass_fail', target: 95,
    desc: 'The URL or domain equals the correct one (ignores http/https, www, trailing slash).' },
  { id: 'valid_values', area: 'Validity', name: 'Valid values', type: 'in_list', fields: 'any', source: 'allowed', form: 'score', target: 100,
    desc: 'Every value is one of the allowed values.', formula: 'valid values / all values' },
  { id: 'hallucination', area: 'Validity', name: 'Hallucinations', type: 'in_list', fields: 'any', source: 'allowed', form: 'count', target: 0,
    desc: 'Values that do not exist in the reference: made up by the agent.', formula: 'number of values not in the reference' },
  { id: 'rules', area: 'Validity', name: 'Follows the rule file', type: 'follows_rules', fields: 'whole', source: 'rules', form: 'score', target: 100,
    desc: 'The output follows every rule of a rule file: allowed values, formats, number limits.', formula: 'rules met / rules checked' },
  { id: 'format', area: 'Validity', name: 'Correct format', type: 'regex_match', fields: 'any', source: 'none', form: 'score', target: 98,
    desc: 'The value matches a pattern (regular expression), e.g. an email or a 5-digit code.' },
  { id: 'json', area: 'Validity', name: 'Valid JSON', type: 'valid_json', fields: 'whole', source: 'none', form: 'score', target: 99,
    desc: 'The output is valid JSON.' },
  { id: 'filled', area: 'Completeness', name: 'Field filled', type: 'not_blank', fields: 'any', source: 'none', form: 'score', target: 98,
    desc: 'The field is present and not empty.', formula: 'cases with the field filled / all cases' },
  { id: 'required', area: 'Completeness', name: 'Required fields present', type: 'required_fields', fields: 'whole', source: 'none', form: 'score', target: 98,
    desc: 'Share of the listed fields that are present and not empty.' },
  { id: 'item_count', area: 'Completeness', name: 'Number of items', type: 'item_count', fields: 'list', source: 'none', form: 'score', target: 1,
    desc: 'How many items a list has, e.g. offerings returned.' },
  { id: 'keywords', area: 'Content', name: 'Mentions keywords', type: 'contains_all', fields: 'any', source: 'none', form: 'score', target: 100,
    desc: 'Share of the keywords that appear in the value.' },
  { id: 'banned', area: 'Content', name: 'Must not contain', type: 'not_contains', fields: 'any', source: 'none', form: 'score', target: 100,
    desc: 'None of the banned words or patterns appear, e.g. PII or secrets.' },
  { id: 'length', area: 'Content', name: 'Length in range', type: 'length_range', fields: 'any', source: 'none', form: 'score', target: 95,
    desc: 'The text length or list size is between a min and a max.' },
  { id: 'hit_at_k', area: 'Search ranking', name: 'Hit @ K', type: 'hit_at_k', fields: 'list', source: 'answer', form: 'score', target: 80,
    desc: 'A correct result appears in the top K results.' },
  { id: 'mrr', area: 'Search ranking', name: 'Reciprocal rank', type: 'reciprocal_rank', fields: 'list', source: 'answer', form: 'score', target: 70,
    desc: '100 divided by the position of the first correct result.', formula: '100 / rank of first correct result' },
  { id: 'wer', area: 'Speech to text', name: 'Word error rate', type: 'word_error_rate', fields: 'single', source: 'answer', target: 8,
    desc: 'Word edits needed to turn the transcript into the correct one, per correct word.', formula: 'word edits / correct words' },
  { id: 'cer', area: 'Speech to text', name: 'Character error rate', type: 'char_error_rate', fields: 'single', source: 'answer', target: 5,
    desc: 'Character edits per correct character.' },
  { id: 'consistency', area: 'Consistency', name: 'Consistency', type: 'consistency', fields: 'any', source: 'none', form: 'score', target: 95,
    desc: 'Cases that belong together (paraphrases, typos, other languages: the same consistency group) get answers that relate the way their gold answers do: the same where the gold answers are the same, different where they differ (e.g. “more than 10” vs “at least 10”).',
    formula: 'pairs in the group that agree / all pairs' },
  { id: 'stability', area: 'Consistency', name: 'Stability', type: 'stability', fields: 'any', source: 'none', form: 'score', target: 100,
    desc: 'Running the same case again gives the same answer. Run cases more than once, e.g. run_cases.py --repeat 3.',
    formula: 'repeats with the same answer / all repeats' },
  { id: 'latency', area: 'Performance', name: 'Latency', type: 'latency', fields: 'whole', source: 'none', target: 3000,
    desc: 'How long the run took, in milliseconds.' },
  { id: 'rubric', area: 'QC review', name: 'QC rating (1–5)', type: 'rubric', fields: 'any', source: 'none', target: 80,
    desc: 'QC rates the output 1 to 5 against a rubric.' },
  { id: 'qc_ratio', area: 'QC review', name: 'QC ratio', type: 'manual_ratio', fields: 'any', source: 'none', target: 80,
    desc: 'QC enters correct and total counts, e.g. correct customers / customers listed.' },
  { id: 'qc_count', area: 'QC review', name: 'QC count', type: 'manual_count', fields: 'any', source: 'none', target: 2,
    desc: 'QC enters a count, e.g. hallucinated facts.' },
];
const AREAS = [...new Set(METRICS.map((m) => m.area))];
const AREA_PILLAR = { Consistency: 'Consistency', Correctness: 'Accuracy', Validity: 'Validity', Completeness: 'Completeness', Content: 'Content', 'Search ranking': 'Ranking accuracy',
  'Speech to text': 'Transcription accuracy', Performance: 'Operational', 'QC review': 'QC review' };
const POOLABLE = ['list_precision', 'list_recall', 'list_f1'];
const OPTION_LABELS = { like_gold: 'relate like their gold answers (same where the gold is the same, different where it differs)', same: 'all be the same',
  case: 'case id', input: 'input field', exact: 'exact', contains: 'contains' };
const FORMS = [['score', 'Score %', 'how much of the check is met'], ['pass_fail', 'Pass / Fail', 'each case passes only when fully met; reported as % of cases passing'],
  ['count', 'Count', 'number of problems per case']];
const ADVANCED_PARAMS = ['match', 'case_sensitive'];
const ANY_OF_LIST = ['exact_match', 'url_match', 'numeric_tolerance'];  // against a list: equal to any value in it  // shown under "More options"; the rest are settings of the metric

function metricFor(e) {
  const p = e.params || {};
  return METRICS.find((m) => m.id === p.metric) || METRICS.find((m) => m.type === e.type && (m.form || 'score') === (e.result_form || 'score'))
    || METRICS.find((m) => m.type === e.type) || { id: 'other', area: 'Other', name: typeOf(e.type).label || e.type, type: e.type, fields: 'any', source: 'answer', desc: typeOf(e.type).description || '' };
}

function fieldFits(f, kind) {
  if (f.kind === 'object') return false;
  if (kind === 'single') return !f.each_item && ['text', 'number', 'bool'].includes(f.kind);
  if (kind === 'number') return f.kind === 'number';
  // lists, every item of a list, and text holding several values ("Seniority Level; Department" is split on ; , |)
  if (kind === 'list') return f.kind === 'list' || f.kind === 'text' || (f.each_item && f.kind !== 'list_objects');
  return f.kind !== 'list_objects' || kind === 'any';
}

function evaluatorForm(a, existing, fields, lists, done, inputs = []) {
  const comps = a.health_components || [];
  const isNew = !existing;
  const e = existing || { name: '', type: '', output_path: '', expected_path: '', expected_source: 'gold', reference_list_id: null, reference_column: '',
    expected_values: [], params: {}, target: null, result_form: 'score', in_score: true, run_live: true, run_batch: true };
  let m = isNew ? null : metricFor(e);
  let nameTouched = !isNew;
  const ruleFiles = lists.filter((l) => l.is_rules);
  const goldPaths = [...new Set(fields.filter((f) => f.kind !== 'object' && f.sources.includes('gold')).map((f) => f.path))];
  const custom = '__custom__';

  // 1. metric picker: eval areas with their metrics
  const picker = h('div', { class: 'metric-areas' });
  const drawPicker = () => picker.replaceChildren(...AREAS.map((area) => h('div', { class: 'metric-area' }, h('div', { class: 'label' }, area),
    h('div', { class: 'metric-chips' }, METRICS.filter((x) => x.area === area && typeOf(x.type).name).map((x) =>
      h('button', { type: 'button', class: 'metric-chip' + (m && m.id === x.id ? ' on' : ''), disabled: !isNew && m && x.type !== m.type, title: x.desc,
        onclick: () => { m = x; drawPicker(); applyMetric(true); } }, x.name))))));
  const metricInfo = h('div', { class: 'metric-info' });

  // 2. field
  const evaluated = h('select', { id: 'ef-out' });
  const outCustom = h('input', { id: 'ef-out-custom', placeholder: 'e.g. conditions.*.fid', hidden: true });
  const fieldWarn = h('small', { class: 'warn-text', hidden: true });
  const fieldNote = h('small', { hidden: true }, 'No agent outputs and no output definition yet, so these are the gold set\'s fields. Define what the agent returns on the ',
    h('a', { href: `#/agent/${a.id}/io` }, 'Input & output'), ' tab.');
  const fieldStep = h('label', { class: 'field' }, h('span', {}, '2. Which field of the agent\'s output?'), evaluated, outCustom, fieldWarn, fieldNote);
  const hasOutputs = fields.some((f) => f.sources.includes('output'));
  const outPath = () => (evaluated.value === custom ? outCustom.value.trim() : evaluated.value);

  // 3. where the correct / allowed values come from
  const srcSel = h('select', { id: 'ef-against' });
  const srcText = h('input', { id: 'ef-against-text', hidden: true });
  const colSel = h('select', { id: 'ef-col' });
  const colHint = h('small', {});
  const colField = h('label', { class: 'field' }, h('span', {}, 'Column / field of the file'), colSel, colHint);
  const srcLabel = h('span', {});
  const srcStep = h('div', { class: 'stack', style: { gap: '10px' } }, h('label', { class: 'field' }, srcLabel, srcSel, srcText), colField);
  const fillColumns = (keep) => {
    const l = srcSel.value.startsWith('list:') ? lists.find((x) => 'list:' + x.id === srcSel.value) : null;
    colSel.replaceChildren(...(l ? l.columns : []).map((c) => h('option', { value: c.path }, `${c.label} · ${c.count} value${c.count === 1 ? '' : 's'}, e.g. ${c.examples.slice(0, 3).join(', ')}`.slice(0, 120))));
    if (keep && l && l.columns.some((c) => c.path === keep)) colSel.value = keep;
  };

  // settings of the metric (K, tolerance, keywords ...) and more options
  const settings = h('div', { class: 'form' });
  const advancedParams = h('div', { class: 'form' });
  const paramInputs = {};
  const where0 = Object.entries((e.params || {}).where || {})[0] || ['', ''];
  const whereField = h('select', { id: 'ef-where-field' });
  const whereValue = h('input', { id: 'ef-where-value', value: where0[1], placeholder: 'value', list: 'ef-where-values', style: { width: '180px' } });
  const whereValues = h('datalist', { id: 'ef-where-values' });
  const whereRow = h('div', { class: 'row' }, h('span', { class: 'label' }, 'Count only items where'), whereField, h('span', { class: 'note' }, '='), whereValue, whereValues);
  let combine = (e.params || {}).combine || 'average';
  const combineRow = h('div', { class: 'stack', style: { gap: '6px' } }, h('span', { class: 'label' }, 'Combine cases'),
    ...[['average', 'Average per case', 'each case scores on its own, then the scores are averaged'],
        ['pooled', 'Pooled', 'TP, FP and FN are added up over all cases, then the formula is applied once']].map(([k, l, hint]) =>
      h('label', { class: 'check' }, h('input', { type: 'radio', name: 'ef-combine', value: k, checked: combine === k, onchange: () => { combine = k; } }), h('b', {}, l), h('span', { class: 'note' }, ' – ' + hint))));
  const more = h('details', { class: 'more' }, h('summary', {}, 'More options'), h('div', { class: 'stack', style: { gap: '10px', marginTop: '10px' } }, advancedParams, whereRow, combineRow));
  const fillWhere = () => {
    const p = outPath(), cut = p.indexOf('.*.');
    whereRow.hidden = cut < 0;
    if (cut < 0) return;
    const prefix = p.slice(0, cut + 3);
    const sibs = fields.filter((f) => f.path.startsWith(prefix) && f.path !== p && !f.path.slice(prefix.length).includes('.') && ['text', 'bool', 'number'].includes(f.kind));
    const keep = whereField.value || where0[0];
    whereField.replaceChildren(h('option', { value: '' }, '(all items)'), ...sibs.map((f) => h('option', { value: f.path.slice(prefix.length) }, f.path.slice(prefix.length))));
    if (sibs.some((f) => f.path.slice(prefix.length) === keep)) whereField.value = keep;
    const sel = sibs.find((f) => f.path.slice(prefix.length) === whereField.value);
    whereValues.replaceChildren(...(sel ? sel.examples : []).map((x) => h('option', { value: String(x) })));
    whereValue.disabled = !whereField.value;
  };
  whereField.addEventListener('change', () => { whereValue.value = ''; fillWhere(); });

  // 4. result
  let form = e.result_form || 'score';
  const formBox = h('div', { class: 'stack', style: { gap: '6px' } });
  const formStep = h('div', { class: 'field' }, h('span', {}, '4. Result as'), formBox);
  const target = h('input', { id: 'ef-target', type: 'number', step: 'any', value: e.target ?? '', style: { width: '110px' } });
  const passWord = h('span', { class: 'note' }), passUnit = h('span', { class: 'note' });
  const name = h('input', { id: 'ef-name', value: e.name, placeholder: 'Name' });
  const componentSel = h('select', { id: 'ef-component' }, h('option', { value: '' }, 'No component'),
    comps.map((c) => h('option', { value: c.name, selected: c.name === e.component }, `${c.name} (weight ${c.weight})`)));
  name.addEventListener('input', () => { nameTouched = true; });
  const result = h('div', { class: 'note' });
  const sampleSel = h('select', { id: 'ef-sample', 'aria-label': 'Test on' },
    [['auto', 'latest outputs'], ['qc', 'the latest QC run'], ['live', 'recent live runs'], ['agent', 'gold cases, running the agent now'], ['gold', 'the gold answers (sanity check)']]
      .map(([v, l]) => h('option', { value: v }, l)));
  const sampleN = h('input', { id: 'ef-sample-n', type: 'number', min: 1, max: 20, value: 5, style: { width: '64px' }, title: 'How many gold cases', hidden: true });
  sampleSel.addEventListener('change', () => { sampleN.hidden = sampleSel.value !== 'agent'; });
  const formsFor = () => { const t = typeOf(m.type); return t.manual || (t.unit || '%') !== '%' || (t.direction || 'min') !== 'min' ? ['score'] : FORMS.map((f) => f[0]); };
  const drawForms = () => formBox.replaceChildren(...FORMS.filter(([k]) => formsFor().includes(k)).map(([k, label, hint]) =>
    h('label', { class: 'check' }, h('input', { type: 'radio', name: 'ef-form', value: k, checked: form === k, onchange: () => { form = k; setTargetDefault(); refresh(); } }),
      h('b', {}, label), h('span', { class: 'note' }, ' – ' + hint))));
  const setTargetDefault = () => {
    target.value = form === (m.form || 'score') ? (m.target ?? typeOf(m.type).target ?? '') : form === 'count' ? 0 : form === 'pass_fail' ? 90 : typeOf(m.type).target ?? '';
  };

  const body = h('div', { class: 'stack', hidden: true });

  // fill everything that depends on the metric
  const applyMetric = (fresh) => {
    const t = typeOf(m.type);
    body.hidden = false;
    metricInfo.replaceChildren(h('b', {}, m.name), ' – ', m.desc, m.formula ? h('span', { class: 'formula' }, m.formula) : null);
    // fields that suit the metric
    // the agent's output fields: seen in its runs or defined on the Input & output tab (not gold-only fields)
    const outputFields = fields.filter((f) => f.sources.includes('output') || f.sources.includes('defined'));
    const fits = (outputFields.length ? outputFields : fields).filter((f) => fieldFits(f, m.fields))
      .sort((x, y) => (m.fields === 'list' ? (x.kind === 'text') - (y.kind === 'text') : 0));
    fieldNote.hidden = !!outputFields.length;
    const ruleFieldPaths = m.type === 'follows_rules' ? ruleFiles.flatMap((l) => l.rule_fields.map((f) => f.path)) : [];
    const options = [...new Set([...fits.map((f) => f.path), ...ruleFieldPaths])];
    const cur = fresh ? '' : e.output_path || '';
    evaluated.replaceChildren(
      m.fields === 'whole' || !options.length ? h('option', { value: '' }, '(whole output)') : null,
      options.map((p) => h('option', { value: p }, p)),
      cur && !options.includes(cur) ? h('option', { value: cur }, cur) : null,
      h('option', { value: custom }, 'Other field…'));
    if (!fresh) evaluated.value = cur;
    // whole-output metrics have no field to pick, except the rule file, which can also be limited to one field
    fieldStep.hidden = m.fields === 'whole' && m.type !== 'follows_rules';
    // sources that suit the metric
    const opts = [];
    if (m.source === 'answer') {
      opts.push(h('optgroup', { label: 'Gold set (correct answer per case)' }, goldPaths.map((p) => h('option', { value: 'gold:' + p }, 'gold.' + p)), h('option', { value: 'gold:' + custom }, 'Other gold field…')));
      if (ANY_OF_LIST.includes(m.type)) {
        opts.push(h('optgroup', { label: 'Reference data (any value in the column is correct; no gold set needed)' },
          lists.length ? lists.map((l) => h('option', { value: 'list:' + l.id }, `${l.name} (${l.source_file || 'pasted'})`)) : h('option', { value: '', disabled: true }, 'None yet: upload a file on the Reference data tab')));
        opts.push(h('optgroup', { label: 'Other' }, h('option', { value: 'values' }, 'Type the correct values…'), h('option', { value: 'input' }, 'Run input field…')));
      } else {
        opts.push(h('optgroup', { label: 'Other' }, h('option', { value: 'input' }, 'Run input field…')));
      }
      srcLabel.textContent = '3. Correct answer comes from';
    } else if (m.source === 'allowed') {
      opts.push(h('optgroup', { label: 'Reference data' }, lists.length ? lists.map((l) => h('option', { value: 'list:' + l.id }, `${l.name} (${l.source_file || 'pasted'})`))
        : h('option', { value: '', disabled: true }, 'None yet: upload a file on the Reference data tab')));
      opts.push(h('optgroup', { label: 'Other' }, h('option', { value: 'values' }, 'Type the allowed values…'), h('option', { value: 'gold:' + custom }, 'A gold set field…')));
      srcLabel.textContent = '3. Allowed values come from';
    } else if (m.source === 'rules') {
      opts.push(...(ruleFiles.length ? ruleFiles.map((l) => h('option', { value: 'list:' + l.id }, `${l.name} (${l.rule_fields.length} field rules)`))
        : [h('option', { value: '' }, 'No rule file yet: upload one on the Reference data tab')]));
      srcLabel.textContent = '3. Rule file';
    }
    srcSel.replaceChildren(...opts);
    srcStep.hidden = m.source === 'none' || t.manual;
    if (!fresh) {
      const src = e.expected_source || 'gold';
      const want = src === 'list' ? 'list:' + e.reference_list_id : src === 'values' ? 'values' : src === 'input' ? 'input' : 'gold:' + (e.expected_path || e.output_path || '');
      if ([...srcSel.options].some((o) => o.value === want)) srcSel.value = want;
      else if (src === 'gold' && m.source !== 'rules') { srcSel.value = 'gold:' + custom; srcText.value = e.expected_path || e.output_path || ''; }
      if (src === 'values') srcText.value = (e.expected_values || []).join(', ');
      if (src === 'input') srcText.value = e.expected_path || '';
      fillColumns(e.reference_column);
    } else {
      fillColumns();
    }
    // metric settings and advanced options
    settings.replaceChildren(); advancedParams.replaceChildren();
    for (const k of Object.keys(paramInputs)) delete paramInputs[k];
    (t.params || []).forEach((p) => {
      const curv = !fresh && e.params && e.params[p.key] !== undefined ? e.params[p.key] : p.default;
      let input;
      if (p.type === 'bool') input = h('input', { type: 'checkbox', checked: !!curv });
      else if (p.type === 'select') input = h('select', {}, p.options.map((o) => h('option', { value: o, selected: o === curv }, OPTION_LABELS[o] || o)));
      else if (p.type === 'textarea') input = h('textarea', {}, curv || '');
      else if (p.type === 'list') input = h('input', { value: Array.isArray(curv) ? curv.join(', ') : curv || '', placeholder: 'comma separated' });
      else input = h('input', { type: p.type === 'number' ? 'number' : 'text', step: 'any', value: curv ?? '', list: p.key === 'group_path' || p.key === 'repeat_path' ? 'ef-input-paths' : null });
      paramInputs[p.key] = [p, input];
      const el = p.type === 'bool' ? h('label', { class: 'check' }, input, p.label) : h('label', { class: 'field' + (p.type === 'textarea' ? ' wide' : '') }, h('span', {}, p.label), input);
      (ADVANCED_PARAMS.includes(p.key) ? advancedParams : settings).append(el);
    });
    if (fresh) { form = m.form && formsFor().includes(m.form) ? m.form : 'score'; setTargetDefault(); }
    combine = fresh ? 'average' : combine;
    [...more.querySelectorAll('input[name=ef-combine]')].forEach((r) => { r.checked = r.value === combine; });
    refresh();
  };

  // everything that depends on the field / source / result choices
  const refresh = () => {
    if (!m) return;
    const t = typeOf(m.type);
    outCustom.hidden = evaluated.value !== custom;
    const sv = srcSel.value;
    srcText.hidden = !(sv === 'gold:' + custom || sv === 'values' || sv === 'input');
    srcText.placeholder = sv === 'values' ? 'Comma separated, e.g. Lead, Account' : sv === 'input' ? 'Input field, e.g. prompt' : 'Gold field, e.g. conditions.*.fid';
    colField.hidden = srcStep.hidden || m.source === 'rules' || !sv.startsWith('list:');
    colHint.textContent = m.type === 'in_list' ? 'Every value of the field must be one of the values in this column.'
      : 'The value counts as correct when it equals any value in this column. Text holding several values (“A; B”) is split and each is checked; for shorter names in the file (“Location” for “Location › By Region”) set More options → Item match: contains.';
    const fp = outPath(), fi = fields.find((f) => f.path === fp);
    fieldWarn.hidden = !(hasOutputs && fi && !fi.sources.includes('output'));
    fieldWarn.textContent = 'None of the agent\'s recent runs have this field yet, so cases will be skipped until it does.';
    drawForms();
    formStep.hidden = formsFor().length < 2;
    fillWhere();
    combineRow.hidden = !(POOLABLE.includes(m.type) && form === 'score');
    more.hidden = whereRow.hidden && combineRow.hidden && !advancedParams.children.length;
    passWord.textContent = form === 'count' ? 'at most' : t.direction === 'max' ? 'at most' : 'at least';
    passUnit.textContent = form === 'count' ? 'problems per case' : form === 'pass_fail' ? '% of cases pass' : t.unit === 'count' ? '' : t.unit || '%';
    if (!nameTouched) {
      const p = outPath();
      const label = p ? p.split('.').filter((x) => x !== '*').slice(-2).join(' ').replace(/_/g, ' ') : '';
      name.value = (label ? label.charAt(0).toUpperCase() + label.slice(1) + ' ' : '') + (label ? m.name.toLowerCase() : m.name);
    }
  };
  evaluated.addEventListener('change', () => {
    if (m && m.source === 'answer' && evaluated.value && evaluated.value !== custom && goldPaths.includes(evaluated.value)) srcSel.value = 'gold:' + evaluated.value;
    refresh();
  });
  outCustom.addEventListener('input', refresh);
  srcSel.addEventListener('change', () => { if (srcSel.value === 'gold:' + custom && !srcText.value) srcText.value = outPath(); fillColumns(); refresh(); });

  const collect = () => {
    const t = typeOf(m.type);
    const params = { metric: m.id };
    for (const [k, [p, input]] of Object.entries(paramInputs)) {
      if (p.type === 'bool') params[k] = input.checked;
      else if (p.type === 'number') params[k] = input.value === '' ? null : Number(input.value);
      else if (p.type === 'list') params[k] = input.value.split(',').map((x) => x.trim()).filter(Boolean);
      else params[k] = input.value;
    }
    if (!whereRow.hidden && whereField.value && whereValue.value.trim()) params.where = { [whereField.value]: whereValue.value.trim() };
    if (POOLABLE.includes(m.type) && form === 'score') params.combine = combine;
    let source = 'none', expected_path = '', reference_list_id = null, reference_column = '', expected_values = [];
    const sv = srcSel.value;
    if (!srcStep.hidden && m.source !== 'none') {
      if (sv.startsWith('gold:')) { source = 'gold'; expected_path = sv === 'gold:' + custom ? srcText.value.trim() : sv.slice(5); }
      else if (sv.startsWith('list:')) { source = 'list'; reference_list_id = Number(sv.slice(5)); reference_column = m.source === 'rules' ? '' : colSel.value; }
      else if (sv === 'values') { source = 'values'; expected_values = srcText.value.split(',').map((x) => x.trim()).filter(Boolean); }
      else if (sv === 'input') { source = 'input'; expected_path = srcText.value.trim(); }
    }
    return { name: name.value.trim(), type: m.type, pillar: (!isNew && e.pillar) || AREA_PILLAR[m.area] || '', output_path: fieldStep.hidden ? '' : outPath(), expected_path,
      expected_source: source, reference_list_id, reference_column, expected_values, params, result_form: formsFor().includes(form) ? form : 'score',
      target: target.value === '' ? null : Number(target.value), direction: form === 'count' ? 'max' : t.direction || 'min',
      in_score: e.in_score, run_live: t.manual ? false : e.run_live, run_batch: e.run_batch, component: componentSel.value };
  };

  const test = async () => {
    if (!m) return;
    const agentRun = sampleSel.value === 'agent';
    result.textContent = agentRun ? `Running the agent on ${sampleN.value || 5} gold cases… (a few seconds each)` : 'Testing…';
    try {
      const d = collect();
      const r = await api(`/api/agents/${a.id}/evaluators/preview`, { method: 'POST', body: { ...d, sample: sampleSel.value, n: Number(sampleN.value) || 5 } });
      if (!r.cases) { result.textContent = r.message || 'Nothing to test on yet: upload a gold set or log some runs.'; return; }
      const fails = r.examples.filter((x) => x.status === 'fail' || x.status === 'error');
      const judged = r.counts.pass + r.counts.fail;
      const head = !judged ? 'No case could be checked'
        : d.params.combine === 'pooled' && r.pooled != null ? `Pooled ${m.name.toLowerCase()} ${fmt.n(r.pooled)}%`
        : r.result_form === 'count' ? `${fmt.n(r.total)} problem${r.total === 1 ? '' : 's'} in ${judged} cases · ${r.zero} with none`
        : r.result_form === 'pass_fail' ? `${r.counts.pass} of ${judged} cases pass (${judged ? Math.round(100 * r.counts.pass / judged) : 0}%)`
        : `${m.name} ${fmt.n(r.average)}${typeOf(m.type).unit === 'ms' ? ' ms' : '%'} · ${r.counts.pass} of ${judged} cases reach the pass mark`;
      const pooledLine = r.totals && r.pooled != null ? h('div', {}, `Pooled ${fmt.n(r.pooled)}% (TP ${r.totals.tp}, FP ${r.totals.fp}, FN ${r.totals.fn} over all cases) · per-case average ${fmt.n(r.average)}%`) : null;
      const ex = r.examples.find((x) => x.detail && (x.detail.fp || x.detail.fn)) || r.examples.find((x) => x.detail);
      const list = (xs) => (xs && xs.length ? xs.join(', ') : '—');
      const worked = ex && ex.detail ? h('div', { class: 'worked' }, h('b', {}, `How it's calculated, case ${ex.key}:`),
        h('div', {}, 'Agent returned: ', h('code', {}, list([...ex.detail.tp_items, ...ex.detail.fp_items]))),
        h('div', {}, 'Correct: ', h('code', {}, list([...ex.detail.tp_items, ...ex.detail.fn_items]))),
        h('div', {}, `TP ${ex.detail.tp} (${list(ex.detail.tp_items)}) · FP ${ex.detail.fp} (${list(ex.detail.fp_items)}) · FN ${ex.detail.fn} (${list(ex.detail.fn_items)})`),
        h('div', {}, `${m.name} = ${m.formula || ''} = ${fmt.n(ex.value)}%`)) : null;
      result.replaceChildren(h('b', {}, head), ` on ${r.sample}`, pooledLine, worked,
        r.counts.skipped ? h('div', {}, `${r.counts.skipped} skipped` + (r.skip_reason ? ` (e.g. ${r.skip_reason})` : '')) : null,
        fails.length ? h('div', {}, 'e.g. ', fails.slice(0, 3).map((x) => h('div', {}, h('code', {}, x.key), ' ', x.reason))) : null);
    } catch (err) { result.textContent = err.message; }
  };
  const save = async (ev) => {
    ev.preventDefault();
    if (!m) return toast('Pick a metric', true);
    const d = collect();
    if (!d.name) return toast('Name the evaluator', true);
    try {
      if (isNew) await api(`/api/agents/${a.id}/evaluators`, { method: 'POST', body: d });
      else { delete d.type; await api(`/api/evaluators/${e.id}`, { method: 'PATCH', body: d }); }
      toast((isNew ? 'Evaluator added' : 'Evaluator saved') + '. It runs on QC uploads and live runs; agents using the SDK pick it up automatically.'); done();
    } catch (err) { toast(err.message, true); }
  };

  body.append(
    fieldStep, srcStep, settings, more, formStep,
    h('div', { class: 'row' }, h('span', { class: 'label' }, 'Pass mark'), passWord, target, passUnit),
    h('label', { class: 'field' }, h('span', {}, 'Name'), name),
    comps.length ? h('label', { class: 'field' }, h('span', {}, 'Counts toward (overall health)'), componentSel) : null,
    h('span', { class: 'label' }, '5. Test it, then save'),
    h('div', { class: 'row' }, h('button', { type: 'button', class: 'ghost', onclick: () => done() }, 'Cancel'),
      h('button', { type: 'button', onclick: test }, 'Test'), h('span', { class: 'note' }, 'on'), sampleSel, sampleN,
      h('button', { class: 'primary', type: 'submit' }, isNew ? 'Save' : 'Save changes')),
    result);
  drawPicker();
  if (m) applyMetric(false);
  return h('form', { class: 'card stack ev-form', onsubmit: save },
    h('h2', {}, isNew ? 'New evaluator' : `Edit ${e.name}`),
    h('datalist', { id: 'ef-input-paths' }, inputs.map((p) => h('option', { value: p }))),
    h('div', { class: 'field' }, h('span', {}, '1. What do you want to measure?'), picker, metricInfo),
    body);
}

// ---- input & output: what the agent receives and returns, editable any time, plus trying the agent
const IO_TYPES = [['text', 'text'], ['number', 'number'], ['boolean', 'yes / no'], ['list', 'list'], ['list_objects', 'list of items'], ['object', 'object']];

async function ioTab(a, body) {
  const data = await api(`/api/agents/${a.id}/io`);
  const schema = { input: (data.schema.input || []).map((f) => ({ ...f })), output: (data.schema.output || []).map((f) => ({ ...f })) };
  let dirty = false;
  const showEx = (v) => (v === null || v === undefined ? '' : typeof v === 'string' ? v : JSON.stringify(v));
  const readEx = (s) => { const t = s.trim(); if (!t) return null; try { return JSON.parse(t); } catch (_) { return t; } };
  const saveBtn = h('button', { class: 'primary', onclick: () => save() }, 'Save');
  const markDirty = () => { dirty = true; saveBtn.textContent = 'Save changes'; };

  const section = (side) => {
    const wrap = h('div', { class: 'stack' });
    const seen = data.seen[side] || {};
    const runs = data.seen.runs;
    const draw = () => {
      const detectedNew = (data.detected[side] || []).filter((d) => !schema[side].some((f) => f.path === d.path));
      const fromRuns = detectedNew.filter((d) => d.from !== 'gold'), fromGold = detectedNew.filter((d) => d.from === 'gold');
      const addRows = (rows) => { schema[side].push(...rows.map((d) => ({ path: d.path, type: d.type, required: false, description: '', example: d.example }))); markDirty(); draw(); };
      const rows = schema[side].map((f, i) => {
        const n = seen[f.path] || 0;
        const seenCell = side === 'output' && runs ? (n ? h('span', { class: 'note' }, `${n} / ${runs}`) : pill('warn', `0 / ${runs} · not in recent runs`)) : h('span', { class: 'note' }, runs ? `${n} / ${runs}` : '—');
        return h('tr', {},
          h('td', {}, h('input', { value: f.path, placeholder: 'e.g. conditions.*.fid', style: { width: '100%' }, oninput: (e) => { f.path = e.target.value; markDirty(); } })),
          h('td', {}, h('select', { onchange: (e) => { f.type = e.target.value; markDirty(); } }, IO_TYPES.map(([v, l]) => h('option', { value: v, selected: v === (f.type || 'text') }, l)))),
          h('td', {}, h('input', { type: 'checkbox', checked: !!f.required, 'aria-label': 'Required', onchange: (e) => { f.required = e.target.checked; markDirty(); } })),
          h('td', {}, h('input', { value: f.description || '', placeholder: 'what it means', style: { width: '100%' }, oninput: (e) => { f.description = e.target.value; markDirty(); } })),
          h('td', {}, h('input', { value: showEx(f.example), placeholder: 'example', style: { width: '100%' }, oninput: (e) => { f.example = readEx(e.target.value); markDirty(); } })),
          h('td', { class: 'n' }, seenCell),
          h('td', {}, h('button', { class: 'ghost danger', title: 'Remove', onclick: () => { schema[side].splice(i, 1); markDirty(); draw(); } }, '✕')));
      });
      wrap.replaceChildren(
        schema[side].length ? h('div', { class: 'table-wrap' }, h('table', { class: 'io-table' },
          h('thead', {}, h('tr', {}, h('th', {}, 'Field'), h('th', {}, 'Type'), h('th', {}, 'Required'), h('th', {}, 'Description'), h('th', {}, 'Example'),
            h('th', { class: 'n', title: 'How many of the latest runs have this field' }, 'Seen in runs'), h('th', {}, ''))),
          h('tbody', {}, rows))) : h('p', { class: 'note' }, `No ${side} fields defined yet.`),
        h('div', { class: 'row' },
          h('button', { onclick: () => { schema[side].push({ path: '', type: 'text', required: false, description: '', example: null }); markDirty(); draw(); } }, '+ Add field'),
          fromRuns.length ? h('button', { onclick: () => addRows(fromRuns) }, `Add ${fromRuns.length} field${fromRuns.length === 1 ? '' : 's'} ${side === 'output' ? 'the agent returns' : 'the agent receives'}`) : null,
          fromGold.length ? h('button', { class: 'ghost', title: side === 'output' ? 'In the gold set but not in any recent run of the agent' : '', onclick: () => addRows(fromGold) },
            `Add ${fromGold.length} field${fromGold.length === 1 ? '' : 's'} only in the gold set`) : null));
    };
    draw();
    wrap.redraw = draw;
    return wrap;
  };
  const inSec = section('input'), outSec = section('output');

  // paste an example
  const exIn = h('textarea', { id: 'io-ex-in', placeholder: '{"prompt": "Find VPs in Germany", "search_tab": "Leads"}' });
  const exOut = h('textarea', { id: 'io-ex-out', placeholder: '{"primary_entity": "Lead", "conditions": [{"fid": "seniority", "vals": ["VP"]}]}' });
  const addFromExample = async () => {
    const parse = (t) => { if (!t.trim()) return undefined; try { return JSON.parse(t); } catch (_) { throw new Error('The example must be JSON'); } };
    try {
      const r = await api('/api/io/detect', { method: 'POST', body: { input: parse(exIn.value), output: parse(exOut.value) } });
      let added = 0;
      for (const side of ['input', 'output']) for (const d of r[side] || []) {
        if (!schema[side].some((f) => f.path === d.path)) { schema[side].push({ path: d.path, type: d.type, required: false, description: '', example: d.example }); added++; }
      }
      markDirty(); inSec.redraw(); outSec.redraw(); toast(added ? `Added ${added} fields from the example` : 'Every field of the example is already defined');
    } catch (err) { toast(err.message, true); }
  };

  async function save() {
    try {
      await api(`/api/agents/${a.id}/io`, { method: 'PUT', body: { input: schema.input.filter((f) => f.path.trim()), output: schema.output.filter((f) => f.path.trim()) } });
      toast('Input & output saved. Evaluators now offer these fields.'); dirty = false; route();
    } catch (err) { toast(err.message, true); }
  }

  // try the agent
  const exampleInput = () => {
    const o = {};
    for (const f of schema.input) if (!f.path.includes('*')) {
      let cur = o; const parts = f.path.split('.');
      parts.slice(0, -1).forEach((p) => { cur = cur[p] = cur[p] || {}; });
      cur[parts[parts.length - 1]] = f.example ?? (f.type === 'number' ? 0 : f.type === 'boolean' ? false : '');
    }
    return Object.keys(o).length ? o : { prompt: '' };
  };
  const url = h('input', { id: 'io-url', value: data.endpoint_url || '', placeholder: 'http://localhost:8787/api/interpret', style: { flex: '1 1 320px' } });
  const tryIn = h('textarea', { id: 'io-try-in' }, JSON.stringify(exampleInput(), null, 2));
  const tryOut = h('div', { class: 'stack' });
  const runTry = async () => {
    let input;
    try { input = JSON.parse(tryIn.value); } catch (_) { return toast('The input must be JSON', true); }
    tryOut.replaceChildren(h('p', { class: 'note' }, 'Calling the agent…'));
    try {
      const r = await api(`/api/agents/${a.id}/try`, { method: 'POST', body: { input, url: url.value.trim() } });
      const got = new Set((r.fields || []).map((f) => f.path));
      const defined = schema.output.filter((f) => f.path.trim());
      const missing = defined.filter((f) => !got.has(f.path));
      const extra = (r.fields || []).filter((f) => !defined.some((d) => d.path === f.path));
      tryOut.replaceChildren(
        h('div', { class: 'row' }, pill(r.status < 400 ? 'pass' : 'fail', `HTTP ${r.status}`), h('span', { class: 'note' }, `${fmt.n(r.latency_ms)} ms`)),
        defined.length ? h('div', {}, missing.length
          ? h('span', {}, pill(missing.some((f) => f.required) ? 'fail' : 'warn', `${missing.length} defined field${missing.length === 1 ? '' : 's'} missing`), ' ', h('code', {}, missing.map((f) => f.path).join(', ')))
          : pill('pass', 'Has every defined output field')) : null,
        extra.length ? h('div', { class: 'row' }, h('span', { class: 'note' }, `${extra.length} field${extra.length === 1 ? '' : 's'} in this answer ${extra.length === 1 ? 'is' : 'are'} not defined yet: `),
          h('code', {}, extra.slice(0, 8).map((f) => f.path).join(', ') + (extra.length > 8 ? ', …' : '')),
          h('button', { class: 'ghost', onclick: () => { schema.output.push(...extra.map((d) => ({ path: d.path, type: d.type, required: false, description: '', example: d.example }))); markDirty(); outSec.redraw(); toast(`Added ${extra.length} output fields; Save to keep them`); } }, 'Add to output')) : null,
        h('pre', { class: 'json' }, typeof r.output === 'string' ? r.output : JSON.stringify(r.output, null, 2)));
    } catch (err) { tryOut.replaceChildren(h('p', { class: 'note' }, err.message)); }
  };

  body.replaceChildren(
    h('div', { class: 'page-head' }, h('div', {}, h('h2', {}, 'Input & output'),
      h('p', { class: 'note' }, 'What this agent receives and what it returns. Change it whenever the agent changes: evaluators pick their fields from the output list, and “Seen in runs” shows how many of the latest runs actually have each field, so a renamed or dropped field shows up straight away.')),
      saveBtn),
    h('div', { class: 'card stack' }, h('h3', {}, 'Input'), inSec),
    h('div', { class: 'card stack' }, h('h3', {}, 'Output'), outSec),
    h('details', { class: 'card' }, h('summary', {}, 'Fill in from an example input and output'),
      h('div', { class: 'grid-2', style: { marginTop: '10px' } },
        h('label', { class: 'field' }, h('span', {}, 'Example input (JSON)'), exIn), h('label', { class: 'field' }, h('span', {}, 'Example output (JSON)'), exOut)),
      h('div', { style: { marginTop: '10px' } }, h('button', { onclick: addFromExample }, 'Add fields from example'))),
    h('div', { class: 'card stack' }, h('h3', {}, 'Try the agent'),
      h('p', { class: 'note' }, 'Send an input to the agent and see what it returns, checked against the output fields above. The hub makes the call, so the agent only needs to accept a JSON POST.'),
      h('div', { class: 'row' }, h('span', { class: 'label' }, 'Agent URL'), url),
      h('label', { class: 'field' }, h('span', {}, 'Input (JSON)'), tryIn),
      h('div', {}, h('button', { class: 'primary', onclick: runTry }, 'Run agent')), tryOut));
}

// ---- gold sets
async function goldTab(a, body) {
  const golds = await api(`/api/agents/${a.id}/goldsets`);
  const preview = h('div');
  const form = h('form', { class: 'card stack', onsubmit: async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    if (!f.get('file') || !f.get('file').name) return toast('Choose a file', true);
    try { const r = await api(`/api/agents/${a.id}/goldsets`, { method: 'POST', body: f }); const rc = r.rule_check; toast(`Uploaded ${r.items} gold items` + (rc ? (rc.failing ? ` · ${rc.failing} break the rule file ${rc.rule_file} (see Reference data)` : ' · all follow the rule file') : ''), rc && rc.failing > 0); route(); }
    catch (err) { toast(err.message, true); }
  } },
  h('div', { class: 'card-head' }, h('h2', {}, 'Upload a gold set'), h('a', { href: `/api/templates/gold.csv?agent_id=${a.id}` }, 'Download gold template (CSV)')),
  h('p', { class: 'note' }, 'One row per test input with the correct answer. Columns: key (unique id such as the company name), input or input.<field>, and expected.<field> for each gold value. Excel, CSV, JSON and JSONL work.'),
  h('div', { class: 'form' },
    h('label', { class: 'field' }, h('span', {}, 'Name'), h('input', { name: 'name', id: 'gold-name', required: true, placeholder: 'e.g. 49 companies, Nov 2026' })),
    h('label', { class: 'field' }, h('span', {}, 'File'), h('input', { name: 'file', id: 'gold-file', type: 'file', accept: '.csv,.tsv,.xlsx,.json,.jsonl' }))),
  h('div', {}, h('button', { class: 'primary', type: 'submit' }, 'Upload gold set')));
  const table = golds.length ? h('div', { class: 'table-wrap' }, h('table', {},
    h('thead', {}, h('tr', {}, h('th', {}, 'Gold set'), h('th', { class: 'n' }, 'Items'), h('th', {}, 'File'), h('th', {}, 'Uploaded'), h('th', { title: 'Live runs whose gold_key matches an item here get gold-based checks' }, 'Used for live runs'), h('th', {}, ''))),
    h('tbody', {}, golds.map((g) => h('tr', {},
      h('td', {}, g.name), h('td', { class: 'n' }, g.items), h('td', {}, g.source_file || '—'), h('td', {}, fmt.date(g.created_at)),
      h('td', {}, h('input', { type: 'radio', name: 'live-gold', checked: a.live_gold_set_id === g.id, 'aria-label': 'Use for live runs', onchange: async () => {
        await api(`/api/agents/${a.id}`, { method: 'PATCH', body: { live_gold_set_id: g.id } }); a.live_gold_set_id = g.id; toast('Live runs will match against ' + g.name);
      } })),
      h('td', {}, h('div', { class: 'row', style: { gap: '4px', flexWrap: 'nowrap' } },
        h('button', { class: 'ghost', onclick: () => showGold(g.id) }, 'View'),
        h('button', { class: 'ghost danger', onclick: async () => { if (!confirm(`Delete gold set "${g.name}"? QC runs keep their scores.`)) return; await api(`/api/goldsets/${g.id}`, { method: 'DELETE' }); route(); } }, 'Delete'))))))))
    : h('div', { class: 'card empty' }, 'No gold sets yet.');
  async function showGold(id) {
    const g = await api(`/api/goldsets/${id}`);
    const flat = (o, p = '') => Object.entries(o || {}).flatMap(([k, v]) => (v && typeof v === 'object' && !Array.isArray(v) ? flat(v, p + k + '.') : [[p + k, v]]));
    const cols = [...new Set(g.items.flatMap((i) => flat(i.expected).map(([k]) => k)))];
    preview.replaceChildren(h('div', { class: 'card stack' }, h('div', { class: 'card-head' }, h('h2', {}, g.name), h('button', { class: 'ghost', onclick: () => preview.replaceChildren() }, 'Close')),
      h('div', { class: 'table-wrap tall' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'key'), cols.map((c) => h('th', {}, 'expected.' + c)))),
        h('tbody', {}, g.items.map((i) => { const m = Object.fromEntries(flat(i.expected)); return h('tr', {}, h('td', {}, i.key), cols.map((c) => h('td', { class: 'wrap' }, m[c] === undefined || m[c] === null ? '' : typeof m[c] === 'string' ? m[c] : JSON.stringify(m[c])))); }))))));
    preview.scrollIntoView({ behavior: 'smooth' });
  }
  body.replaceChildren(form, h('h2', {}, 'Gold sets'), table, preview);
}

// ---- reference data
const KIND = { table: 'Sheet', json: 'JSON', rules: 'Rule file', list: 'List' };

async function listsTab(a, body) {
  const lists = await api(`/api/agents/${a.id}/lists`);
  const preview = h('div');
  const form = h('form', { class: 'card stack', onsubmit: async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const hasFile = f.get('file') && f.get('file').name;
    if (!hasFile) f.delete('file');
    if (!hasFile && !String(f.get('text') || '').trim()) return toast('Choose a file or paste values', true);
    try {
      const r = await api(`/api/agents/${a.id}/lists`, { method: 'POST', body: f });
      const gc = r.gold_check;
      toast(`Added ${r.name}: ${r.columns.length} column${r.columns.length === 1 ? '' : 's'}` + (r.is_rules ? `, ${r.rule_fields.length} field rules` : '')
        + (gc ? (gc.failing ? ` · ${gc.failing} gold answers break it` : ' · gold set follows it') : ''), gc && gc.failing > 0);
      route();
    } catch (err) { toast(err.message, true); }
  } },
  h('div', { class: 'card-head' }, h('h2', {}, 'Add reference data'), h('a', { href: '/api/rules/template.csv' }, 'Rule sheet template')),
  h('p', { class: 'note' }, 'Upload any CSV, Excel or JSON file as it is: a list of allowed values, a product catalogue, a filter sheet, a rule file. You pick which column to use when you build an evaluator (“Against → file → column”). A file with a “fields” section, or a sheet with field / allowed / pattern / min / max columns, is a rule file for the “Follows the rule file” metric.'),
  h('div', { class: 'form' },
    h('label', { class: 'field' }, h('span', {}, 'File'), h('input', { name: 'file', id: 'list-file', type: 'file', accept: '.csv,.tsv,.xlsx,.json' })),
    h('label', { class: 'field' }, h('span', {}, 'Name'), h('input', { name: 'name', id: 'list-name', placeholder: 'optional: file name is used' }))),
  h('details', {}, h('summary', { class: 'note' }, 'Or paste a short list of values'),
    h('textarea', { name: 'text', id: 'list-text', placeholder: 'One value per line', style: { marginTop: '8px' } })),
  h('details', {}, h('summary', { class: 'note' }, 'Rule file format'),
    h('div', { class: 'stack note', style: { marginTop: '8px' } },
      h('p', {}, h('b', {}, 'Sheet: '), 'one row per output field. Columns: field (dot path, * = every item of a list), required, type (text / number / integer / boolean), allowed (separated by ;), pattern, min, max, integer, deterministic (no = not checked), rule (a note).'),
      h('p', {}, h('b', {}, 'JSON: '), 'a “fields” object mapping each field to a rule. Besides the sheet columns a rule can use allowed_from (a list elsewhere in the file), lte / gte (compare with a sibling field), requires_any, when, depends_on (take the rule from a table in the file, picked by a sibling field) and any_of. See RULES_FORMAT.md.'))),
  h('div', {}, h('button', { class: 'primary', type: 'submit' }, 'Upload')));
  const table = lists.length ? h('div', { class: 'table-wrap' }, h('table', {},
    h('thead', {}, h('tr', {}, h('th', {}, 'Reference data'), h('th', {}, 'Type'), h('th', {}, 'Columns'), h('th', {}, 'File'), h('th', {}, 'Added'), h('th', {}, ''))),
    h('tbody', {}, lists.map((l) => h('tr', {},
      h('td', { class: 'wrap' }, h('div', {}, l.name), h('div', { class: 'note' }, l.description || '')),
      h('td', {}, KIND[l.kind] || l.kind, l.rows != null ? h('div', { class: 'note' }, `${l.rows} rows`) : null),
      h('td', { class: 'wrap' }, h('code', {}, l.columns.slice(0, 5).map((c) => c.label).join(', ') + (l.columns.length > 5 ? `, … (${l.columns.length})` : ''))),
      h('td', {}, l.source_file || 'pasted'), h('td', {}, fmt.date(l.created_at)),
      h('td', {}, h('div', { class: 'row', style: { gap: '4px', flexWrap: 'nowrap' } },
        h('button', { class: 'ghost', onclick: () => showList(l.id) }, 'View'),
        h('button', { class: 'ghost danger', onclick: async () => {
          if (!confirm(`Delete “${l.name}”?`)) return;
          try { await api(`/api/lists/${l.id}`, { method: 'DELETE' }); route(); } catch (err) { toast(err.message, true); }
        } }, 'Delete'))))))))
    : h('div', { class: 'card empty' }, 'No reference data yet.');
  async function showList(id) {
    const l = await api(`/api/lists/${id}`);
    const gc = l.gold_check;
    preview.replaceChildren(h('div', { class: 'card stack' },
      h('div', { class: 'card-head' }, h('h2', {}, `${l.name}`), h('button', { class: 'ghost', onclick: () => preview.replaceChildren() }, 'Close')),
      h('p', { class: 'note' }, `${KIND[l.kind] || l.kind} · ${l.source_file || 'pasted'}${l.rows != null ? ` · ${l.rows} rows` : ''} · ${l.columns.length} columns`),
      l.is_rules ? h('div', { class: 'stack' }, h('h3', {}, 'Field rules'),
        gc ? h('div', { class: 'row' }, pill(gc.failing ? 'fail' : 'pass', gc.failing ? `${gc.failing} gold answers break a rule` : 'Gold set follows every rule'),
          h('span', { class: 'note' }, `${gc.checked - gc.failing} of ${gc.checked} answers in the live gold set follow these rules`)) : null,
        gc && gc.failing ? h('div', { class: 'table-wrap' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Case'), h('th', {}, 'Rule broken'))),
          h('tbody', {}, gc.examples.map((x) => h('tr', {}, h('td', {}, x.key), h('td', { class: 'wrap' }, x.problems.join('; '))))))) : null,
        h('div', { class: 'table-wrap tall' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Field'), h('th', {}, 'Rule'))),
          h('tbody', {}, l.rule_fields.map((f) => h('tr', {}, h('td', {}, h('code', {}, f.path)), h('td', { class: 'wrap' + (f.checked ? '' : ' note') }, f.rule || '—'))))))) : null,
      h('h3', {}, 'Columns an evaluator can check against'),
      h('div', { class: 'table-wrap tall' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Column / field'), h('th', { class: 'n' }, 'Values'), h('th', {}, 'Examples'))),
        h('tbody', {}, l.columns.map((c) => h('tr', {}, h('td', {}, h('code', {}, c.label)), h('td', { class: 'n' }, c.count), h('td', { class: 'wrap' }, c.examples.join(', ')))))))));
    preview.scrollIntoView({ behavior: 'smooth' });
  }
  body.replaceChildren(form, h('h2', {}, 'Reference data'), table, preview);
}

// ---- connect
async function connectTab(a, body) {
  const url = h('input', { id: 'hub-url', value: location.origin, style: { width: '280px' } });
  const keyEl = h('code', {}, a.api_key);
  const copy = async (text) => { try { await navigator.clipboard.writeText(text); toast('Copied'); } catch (_) { toast('Copy failed; select the text instead', true); } };
  const py = `from qualityhub import QualityHub

qh = QualityHub()   # reads qualityhub/qualityhub.json from the download

# after each agent call
qh.log(output=result,                 # dict, list or text the agent returned
       input={"company": company},
       gold_key=company,              # optional: matches a gold item for gold-based checks
       latency_ms=elapsed_ms)

# or wrap the function once
@qh.trace(gold_key=lambda company, **kw: company)
def generate_context(company): ...

# optional guardrail: run the same rules inside the agent
checks = qh.evaluate_local(result)`;
  const js = `const { QualityHub } = require('qualityhub');
const qh = new QualityHub();   // reads qualityhub.json from the download

qh.log({ input: { query }, output: results, goldKey: query, latencyMs });

// or wrap the function once
const tracedSearch = qh.trace(search, { goldKey: (query) => query });`;
  const curl = `curl -X POST ${location.origin}/api/ingest \\
  -H "X-API-Key: ${a.api_key}" -H "Content-Type: application/json" \\
  -d '{"runs":[{"input":{"company":"HubSpot"},"output":{"company":{"name":"HubSpot"}},"gold_key":"HubSpot","latency_ms":800}]}'`;
  body.replaceChildren(
    h('div', { class: 'card stack' }, h('h2', {}, '1. Download the SDK for this agent'),
      h('p', { class: 'note' }, 'The download includes this agent\'s API key and hub address, plus a snapshot of its evaluators. Changes you make to evaluators here apply to the agent automatically; no new download needed.'),
      h('div', { class: 'row' }, h('label', { class: 'field' }, h('span', {}, 'Hub address the agent will call'), url)),
      h('div', { class: 'row' },
        h('button', { class: 'primary', onclick: () => download(`/api/agents/${a.id}/sdk/python?api_url=${encodeURIComponent(url.value)}`) }, 'Download Python SDK'),
        h('button', { class: 'primary', onclick: () => download(`/api/agents/${a.id}/sdk/js?api_url=${encodeURIComponent(url.value)}`) }, 'Download JavaScript SDK')),
      h('ul', { class: 'hint-list' }, h('li', {}, 'Python: unzip, then ', h('code', {}, 'pip install ./qualityhub-python')), h('li', {}, 'JavaScript: unzip, then ', h('code', {}, 'npm install ./qualityhub-js')))),
    h('div', { class: 'grid-2' },
      h('div', { class: 'card stack' }, h('div', { class: 'card-head' }, h('h2', {}, '2. Log every run (Python)'), h('button', { class: 'ghost', onclick: () => copy(py) }, 'Copy')), h('pre', { class: 'json' }, py)),
      h('div', { class: 'card stack' }, h('div', { class: 'card-head' }, h('h2', {}, '2. Log every run (JavaScript)'), h('button', { class: 'ghost', onclick: () => copy(js) }, 'Copy')), h('pre', { class: 'json' }, js))),
    h('div', { class: 'card stack' }, h('div', { class: 'card-head' }, h('h2', {}, 'Any other language: plain HTTP'), h('button', { class: 'ghost', onclick: () => copy(curl) }, 'Copy')), h('pre', { class: 'json' }, curl)),
    h('div', { class: 'card stack' }, h('h2', {}, 'API key'),
      h('p', { class: 'note' }, 'Identifies this agent when it logs runs. Keep it out of source control; the SDK also reads QH_API_KEY from the environment.'),
      h('div', { class: 'row' }, keyEl, h('button', { class: 'ghost', onclick: () => copy(a.api_key) }, 'Copy'),
        h('button', { class: 'ghost danger', onclick: async () => { if (!confirm('Rotate the key? Agents using the old key stop logging until updated.')) return; const r = await api(`/api/agents/${a.id}/rotate-key`, { method: 'POST' }); a.api_key = r.api_key; keyEl.textContent = r.api_key; toast('New key created'); } }, 'Rotate key'))));
}

// ---- activity
async function activityTab(a, body) {
  const rows = await api(`/api/agents/${a.id}/audit`);
  body.replaceChildren(h('p', { class: 'note' }, 'Who changed evaluators, gold sets and QC runs, newest first. Set your name at the top right so changes are attributed.'),
    rows.length ? h('div', { class: 'table-wrap' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'When'), h('th', {}, 'Who'), h('th', {}, 'What'))),
      h('tbody', {}, rows.map((r) => h('tr', {}, h('td', {}, fmt.date(r.at)), h('td', {}, r.actor || '—'), h('td', {}, r.action)))))) : h('div', { class: 'card empty' }, 'No changes recorded yet.'));
}

// ------------------------------------------------------------------ run detail
async function runPage(id) {
  const r = await api(`/api/runs/${id}`);
  setCrumbs([{ label: 'All agents', href: '#/' }, { label: 'Run #' + id }]);
  const j = (v) => h('pre', { class: 'json' }, v === null || v === undefined ? '—' : typeof v === 'string' ? v : JSON.stringify(v, null, 2));
  $app.replaceChildren(
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, `Run #${r.id}${r.key ? ' · ' + r.key : ''}`),
      h('p', { class: 'sub' }, `${r.source === 'sdk' ? 'Logged by SDK' : 'QC upload'} · ${fmt.date(r.created_at)}${r.latency_ms !== null ? ' · ' + fmt.unit(r.latency_ms, 'ms') : ''}${r.agent_version ? ' · ' + r.agent_version : ''}`)),
      h('button', { onclick: () => history.back() }, '← Back')),
    h('div', { class: 'table-wrap' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Evaluator'), h('th', {}, 'Status'), h('th', { class: 'n' }, 'Value'), h('th', {}, 'Reason'), h('th', { class: 'n' }, 'Ver.'))),
      h('tbody', {}, r.results.map((x) => h('tr', {}, h('td', {}, x.evaluator), h('td', {}, pill(x.status)), h('td', { class: 'n' }, fmt.n(x.value)), h('td', { class: 'wrap' }, x.reason || ''), h('td', { class: 'n' }, 'v' + x.evaluator_version)))))),
    h('div', { class: 'grid-2' },
      h('div', { class: 'card' }, h('h2', {}, 'Agent output'), j(r.output)),
      h('div', { class: 'card' }, h('h2', {}, 'Gold'), r.expected ? j(r.expected) : h('p', { class: 'note' }, 'Not linked to a gold item. Pass gold_key when logging to enable gold-based checks.'))),
    h('div', { class: 'grid-2' },
      h('div', { class: 'card' }, h('h2', {}, 'Input'), j(r.input)),
      h('div', { class: 'card' }, h('h2', {}, 'Metadata'), j(r.metadata))));
}

start();
