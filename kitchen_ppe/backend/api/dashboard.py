"""The dashboard (`/dashboard`): Live view and Violations.

* Live - the raw camera stream with a client-side canvas overlay (people, track ids, zones, and
  the latest hairnet/glove decision per person), polling `/api/people`, `/api/ppe/status` and
  `/api/zones` - the same canvas-over-raw-stream technique garment_cv's dashboard uses. A side
  list shows everyone in view, what they need, and whether they have it.
* Violations - today's counts and a filterable review table (ack / close / false alarm, evidence
  snapshot). A toast appears on the Live view when a new violation is logged.

When the PPE check is off (no trained model yet) a banner says why, instead of showing a status
nobody computed.
"""
from __future__ import annotations

from .pages import _SHELL_BOTTOM, _SHELL_TOP, _nav
from .ui import BASE_CSS, FAVICON, esc, fill, js

_CSS = r"""
.list { list-style: none; margin: 0; padding: 0; }
.list li { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 0; border-top: 1px solid var(--line); }
.list li:first-child { border-top: 0; padding-top: 0; }
.who { color: var(--ink); font-weight: 600; }
.where { color: var(--muted); font-size: 13px; }
.g-stats4 { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.thumb { width: 96px; height: 54px; object-fit: cover; border-radius: 6px; background: var(--sunken); display: block; }
@media (max-width: 900px) { .g-stats4 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
"""

_BODY = r"""
    <div class="tabs" role="tablist" aria-label="Dashboard sections">
      <button class="tab" role="tab" id="tab-live" aria-controls="view-live" aria-selected="true">Live</button>
      <button class="tab" role="tab" id="tab-viol" aria-controls="view-viol" aria-selected="false">Violations</button>
    </div>
    <div style="margin-top:24px">
    <section class="view active" id="view-live" role="tabpanel" aria-labelledby="tab-live">
      <div class="banner info" id="ppe-banner" style="margin-bottom:20px" hidden><span class="dot"></span><div id="ppe-banner-text"></div></div>
      <div class="grid g-live">
        <div class="card flush">
          <div class="frame"><img id="feed" src="/live.mjpg" alt="Live kitchen camera"><canvas id="overlay" aria-hidden="true"></canvas>
            <span class="frame-badge" id="feed-badge"><span class="dot"></span>Live</span></div>
          <div class="frame-bar"><span class="label">Show</span>
            <label class="toggle-chip"><input type="checkbox" id="show-boxes" checked> People</label>
            <label class="toggle-chip"><input type="checkbox" id="show-zones" checked> Zones</label>
          </div>
        </div>
        <div class="stack">
          <div class="card">
            <div class="card-head"><h2>People in view</h2><span class="sub" id="people-count"></span></div>
            <ul class="list" id="people"><li><span class="where">Waiting for the camera...</span></li></ul>
          </div>
          <div class="card">
            <div class="card-head"><h2>Person detection</h2></div>
            <p class="help" id="det-note">Loading...</p>
          </div>
        </div>
      </div>
    </section>

    <section class="view" id="view-viol" role="tabpanel" aria-labelledby="tab-viol">
      <div class="grid g-stats4" style="margin-bottom:20px">
        <div class="card stat"><div class="stat-value" id="s-total">-</div><div class="stat-label">Violations today</div></div>
        <div class="card stat"><div class="stat-value" id="s-open">-</div><div class="stat-label">Open (not reviewed)</div></div>
        <div class="card stat"><div class="stat-value" id="s-hairnet">-</div><div class="stat-label">No hairnet</div></div>
        <div class="card stat"><div class="stat-value" id="s-gloves">-</div><div class="stat-label">No gloves</div></div>
      </div>
      <div class="card flush">
        <div class="card-head"><h2>Violations</h2>
          <div class="seg" role="group" aria-label="Filter by status" id="filter">
            <button type="button" data-s="" aria-pressed="true">All</button>
            <button type="button" data-s="open" aria-pressed="false">Open</button>
            <button type="button" data-s="ack" aria-pressed="false">Acknowledged</button>
            <button type="button" data-s="closed" aria-pressed="false">Closed</button>
            <button type="button" data-s="false_alarm" aria-pressed="false">False alarms</button>
          </div></div>
        <div class="table-wrap"><table class="tbl"><thead><tr><th>Evidence</th><th>When</th><th>Person</th><th>Zone</th><th>Missing</th><th>Status</th><th class="r">Review</th></tr></thead>
          <tbody id="viol-body"><tr><td colspan="7"><div class="skel"></div></td></tr></tbody></table></div>
      </div>
    </section>
    </div>
"""

_SCRIPT = r"""<script>
(() => {
'use strict';
const CAMERA_ID = __CAMERA_ID_JS__;
const $ = s => document.querySelector(s);
const esc = v => String(v == null ? '' : v).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const ITEM = {hairnet: 'Hairnet', gloves: 'Gloves'};
const STATUS = {open: ['Open', 'b-red'], ack: ['Acknowledged', 'b-yellow'], closed: ['Closed', 'b-green'], false_alarm: ['False alarm', 'b-gray']};
function toast(msg, kind) {
  const el = document.createElement('div'); el.className = 'toast' + (kind === 'bad' ? ' bad' : ''); el.textContent = msg;
  $('#toasts').appendChild(el); setTimeout(() => el.remove(), kind === 'bad' ? 6000 : 3500);
}

// ---- tabs
document.querySelectorAll('.tab').forEach(t => t.addEventListener('click', () => {
  document.querySelectorAll('.tab').forEach(o => o.setAttribute('aria-selected', String(o === t)));
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === t.getAttribute('aria-controls')));
  if (t.id === 'tab-viol') loadViolations();
}));

// ---- live overlay
const img = $('#feed'), cv = $('#overlay');
let people = [], zones = [], frame = {width: 0, height: 0}, ppe = {enabled: false, live: {people: []}}, lastLogged = null;
const decisions = () => Object.fromEntries(((ppe.live && ppe.live.people) || []).map(d => [d.track_id, d]));
// A person's overall state: bad if any required item failed, ok if every required item was seen worn.
function verdict(d) {
  if (!d || !d.requires.length) return 'none';
  const s = d.requires.map(i => d.status[i]);
  if (s.some(x => x === 'missing' || x === 'not_seen')) return 'bad';
  return s.every(x => x === 'worn') ? 'ok' : 'unknown';
}
function badge(item, d) {
  const name = ITEM[item] || item, st = d && d.status ? d.status[item] : null, k = d && d.streak ? d.streak[item] : 0;
  if (!ppe.enabled || !st) return '<span class="badge b-yellow">' + esc(name) + ' needed</span>';
  if (st === 'worn') return '<span class="badge b-green">' + esc(name) + ' on</span>';
  if (st === 'missing' || st === 'not_seen') return '<span class="badge b-red">No ' + esc(name.toLowerCase()) + (k && k < ppe.confirm_checks ? ' ' + k + '/' + ppe.confirm_checks : '') + '</span>';
  return '<span class="badge b-gray">' + esc(name) + ': can\'t tell</span>';
}
const DPR = () => Math.min(window.devicePixelRatio || 1, 2);
function size() {
  const w = cv.clientWidth, h = cv.clientHeight, d = DPR(); if (!w || !h) return;
  const bw = Math.round(w * d), bh = Math.round(h * d);
  if (cv.width !== bw || cv.height !== bh) { cv.width = bw; cv.height = bh; }
  draw();
}
window.addEventListener('resize', size); img.addEventListener('load', size);
if ('ResizeObserver' in window) new ResizeObserver(size).observe($('.frame'));
img.addEventListener('error', () => $('#feed-badge').classList.add('off'));
function tag(ctx, text, x, y, W, bg) {
  ctx.font = '600 12px "Segoe UI", system-ui, sans-serif';
  const w = ctx.measureText(text).width + 14, h = 20, px = Math.max(2, Math.min(x, W - w - 2)), py = Math.max(2, y - h - 3);
  ctx.fillStyle = bg; ctx.beginPath(); if (ctx.roundRect) ctx.roundRect(px, py, w, h, 5); else ctx.rect(px, py, w, h); ctx.fill();
  ctx.fillStyle = '#fff'; ctx.textBaseline = 'middle'; ctx.fillText(text, px + 7, py + h / 2 + .5);
}
function draw() {
  const d = DPR(), W = cv.width / d, H = cv.height / d, ctx = cv.getContext('2d');
  ctx.setTransform(d, 0, 0, d, 0, 0); ctx.clearRect(0, 0, W, H);
  if ($('#show-zones').checked) zones.forEach(z => {
    ctx.beginPath(); z.points.forEach(([x, y], i) => i ? ctx.lineTo(x * W, y * H) : ctx.moveTo(x * W, y * H)); ctx.closePath();
    ctx.fillStyle = 'rgba(255,255,255,.07)'; ctx.fill();
    ctx.setLineDash([7, 6]); ctx.lineWidth = 1.5; ctx.strokeStyle = 'rgba(255,255,255,.9)'; ctx.stroke(); ctx.setLineDash([]);
    tag(ctx, z.name + (z.requires.length ? ' · ' + z.requires.join(' + ') : ''), z.points[0][0] * W + 4, z.points[0][1] * H + 26, W, 'rgba(17,17,17,.78)');
  });
  if ($('#show-boxes').checked && frame.width) {
    const sx = W / frame.width, sy = H / frame.height, dec = decisions();
    const COLOR = {bad: ['#E5534B', '#9F2F2D'], ok: ['#7CC48F', '#346538'], unknown: ['#E6A23C', '#A86B12'], none: ['#BFBFBF', '#555555']};
    people.forEach(p => {
      const d = ppe.enabled ? dec[p.track_id] : null, v = d ? verdict(d) : (p.requires.length ? 'unknown' : 'none');
      const req = d ? d.requires : p.requires, [stroke, fill] = COLOR[v];
      const [x1, y1, x2, y2] = p.box;
      ctx.lineWidth = 2; ctx.strokeStyle = stroke; ctx.strokeRect(x1 * sx, y1 * sy, (x2 - x1) * sx, (y2 - y1) * sy);
      if (d) {
        ctx.lineWidth = 1; ctx.strokeStyle = 'rgba(255,255,255,.75)';
        [d.head, ...(d.hand_boxes || [])].filter(Boolean).forEach(([a, b, c, e]) => ctx.strokeRect(a * sx, b * sy, (c - a) * sx, (e - b) * sy));
      }
      let label = p.track_id != null ? '#' + p.track_id : 'person';
      if (d && req.length) label += ' ' + req.map(i => (d.status[i] === 'worn' ? '' : d.status[i] === 'unknown' ? '? ' : 'no ') + i).join(', ');
      else if (req.length) label += ' needs ' + req.join(' + ');
      tag(ctx, label, x1 * sx, y1 * sy, W, fill);
    });
  }
}
$('#show-boxes').onchange = draw; $('#show-zones').onchange = draw;

async function pollLive() {
  try {
    const [pr, zr, qr] = await Promise.all([fetch('/api/people', {cache: 'no-store'}), fetch('/api/zones?camera_id=' + encodeURIComponent(CAMERA_ID), {cache: 'no-store'}),
                                            fetch('/api/ppe/status', {cache: 'no-store'})]);
    const st = await pr.json(); zones = zr.ok ? await zr.json() : [];
    if (qr.ok) ppe = await qr.json();
    const banner = $('#ppe-banner');
    if (!ppe.enabled) {
      banner.className = 'banner info'; banner.hidden = false;
      $('#ppe-banner-text').innerHTML = '<strong>Hairnet and glove checks are off.</strong> ' + esc(ppe.disabled_reason || '') +
        ' Until then this page shows who is in each zone and what they would need, not whether they are wearing it.';
    } else if (ppe.pose_note) {
      banner.className = 'banner warn'; banner.hidden = false;
      $('#ppe-banner-text').innerHTML = '<strong>Checks are running with reduced accuracy.</strong> ' + esc(ppe.pose_note);
    } else banner.hidden = true;
    if (lastLogged !== null && ppe.violations_logged > lastLogged) toast('New PPE violation logged. See the Violations tab.', 'bad');
    if (ppe.violations_logged != null) lastLogged = ppe.violations_logged;
    people = st.people || []; frame = st.frame || frame;
    $('#det-note').textContent = st.enabled
      ? 'Running on the ' + (String(st.device) === 'cpu' ? 'processor' : 'graphics card') + ', ' + st.infer_ms + ' ms per frame. People are followed between frames (' + String(st.tracker).replace('.yaml', '') + ').'
      : 'Off: ' + (st.disabled_reason || 'unknown reason');
    $('#people-count').textContent = people.length ? people.length + (people.length === 1 ? ' person' : ' people') : '';
    const dec = decisions();
    $('#people').innerHTML = people.length ? people.map(p => {
        const d = dec[p.track_id], req = d ? d.requires : p.requires, zs = d ? d.zones : p.zones;
        return '<li><div><div class="who">' + (p.track_id != null ? 'Person #' + p.track_id : 'Person (not yet tracked)') +
        '</div><div class="where">' + (zs.length ? esc(zs.join(', ')) : 'Not in any zone') + '</div></div><div class="btn-row" style="justify-content:flex-end">' +
        (req.length ? req.map(i => badge(i, d)).join('') : '<span class="badge b-gray">Nothing required</span>') + '</div></li>';
      }).join('')
      : '<li><div class="empty compact" style="width:100%"><strong>Nobody in view</strong>People will appear here as the camera sees them.</div></li>';
    draw();
  } catch (e) { $('#det-note').textContent = 'Could not reach the server.'; }
}

// ---- violations
let filter = '';
$('#filter').addEventListener('click', e => {
  const b = e.target.closest('button[data-s]'); if (!b) return;
  filter = b.dataset.s; document.querySelectorAll('#filter button').forEach(o => o.setAttribute('aria-pressed', String(o === b)));
  loadViolations();
});
async function loadViolations() {
  try {
    const [sr, lr] = await Promise.all([fetch('/api/violations/summary', {cache: 'no-store'}), fetch('/api/violations?limit=200' + (filter ? '&status=' + filter : ''), {cache: 'no-store'})]);
    const s = await sr.json(), rows = (await lr.json()).violations;
    $('#s-total').textContent = s.total; $('#s-open').textContent = s.by_status.open;
    $('#s-hairnet').textContent = s.by_item.hairnet; $('#s-gloves').textContent = s.by_item.gloves;
    $('#viol-body').innerHTML = rows.length ? rows.map(v => {
      const [label, cls] = STATUS[v.status] || [v.status, 'b-gray'];
      const snap = v.has_snapshot ? '<a href="/api/violations/' + v.id + '/snapshot" target="_blank" rel="noopener"><img class="thumb" loading="lazy" alt="Evidence for violation ' + v.id + '" src="/api/violations/' + v.id + '/snapshot"></a>' : '<span class="muted">None</span>';
      const acts = [['ack', 'Acknowledge'], ['closed', 'Close'], ['false_alarm', 'False alarm']].filter(([s]) => s !== v.status)
        .map(([s, l]) => '<button class="btn btn-sm" type="button" data-id="' + v.id + '" data-to="' + s + '">' + l + '</button>').join('');
      return '<tr><td>' + snap + '</td><td>' + new Date(v.created_at * 1000).toLocaleString() + '</td><td>' + (v.track_id != null ? '#' + v.track_id : '-') +
        '</td><td>' + esc(v.zone || '-') + '</td><td>' + v.items.map(i => '<span class="badge b-red">No ' + esc((ITEM[i] || i).toLowerCase()) + '</span>').join(' ') +
        '</td><td><span class="badge ' + cls + '">' + label + '</span></td><td class="r"><div class="btn-row" style="justify-content:flex-end">' + acts + '</div></td></tr>';
    }).join('') : '<tr><td colspan="7"><div class="empty"><strong>No violations' + (filter ? ' with this status' : '') + '</strong>' + (ppe.enabled ? 'Nobody has been caught without PPE so far.' : 'Violations are logged once the hairnet and glove checks are running.') + '</div></td></tr>';
  } catch (e) { toast('Could not load violations.', 'bad'); }
}
$('#viol-body').addEventListener('click', async e => {
  const b = e.target.closest('button[data-to]'); if (!b) return;
  try {
    const r = await fetch('/api/violations/' + b.dataset.id, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({status: b.dataset.to})});
    if (!r.ok) throw new Error(r.status);
  } catch (err) { toast('Could not update the violation.', 'bad'); }
  loadViolations();
});

size(); pollLive(); setInterval(pollLive, 700);
setInterval(() => { if ($('#tab-viol').getAttribute('aria-selected') === 'true') loadViolations(); }, 10000);
})();
</script>"""


def render_dashboard(camera_name: str, camera_id: str) -> str:
    page = _SHELL_TOP + _BODY + _SHELL_BOTTOM
    return fill(page, title=f"Kitchen PPE - {esc(camera_name)}", favicon=FAVICON, base_css=BASE_CSS, extra_css=_CSS,
                heading="Kitchen PPE", camera_name=esc(camera_name), nav=_nav("dashboard", True),
                script=fill(_SCRIPT, camera_id_js=js(camera_id)))
