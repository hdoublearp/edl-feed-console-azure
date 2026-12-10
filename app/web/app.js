(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const ICONS = {
    ok: 'M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4L9 16.2Z',
    bad: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm0 2a8 8 0 0 1 6.3 12.9L7.1 5.7A8 8 0 0 1 12 4ZM5.7 7.1l11.2 11.2A8 8 0 0 1 5.7 7.1Z',
    dup: 'M16 1H4a2 2 0 0 0-2 2v14h2V3h12V1Zm3 4H8a2 2 0 0 0-2 2v14c0 1.1.9 2 2 2h11a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2Zm0 16H8V7h11v14Z',
    caret: 'M7 10l5 5 5-5H7Z',
  };

  let policy = null;
  let validator = null;
  let state = { accepted: [], rejected: 0, dup: 0 };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function icon(path) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const p = document.createElementNS(ns, 'path');
    p.setAttribute('d', path);
    svg.appendChild(p);
    return svg;
  }

  let snackTimer;
  function snack(msg) {
    const s = $('snackbar');
    s.textContent = msg;
    s.classList.add('is-shown');
    clearTimeout(snackTimer);
    snackTimer = setTimeout(() => s.classList.remove('is-shown'), 3800);
  }

  /* ---------- Material dropdown built over a native <select> ---------- */
  function enhanceSelect(select, options) {
    select.hidden = true;
    const wrap = el('div', 'select');
    const btn = el('button', 'select__btn');
    btn.type = 'button';
    btn.setAttribute('aria-haspopup', 'listbox');
    btn.setAttribute('aria-expanded', 'false');
    const label = el('span', 'field__label', select.dataset.label);
    label.id = select.id + '-label';
    btn.setAttribute('aria-labelledby', label.id + ' ' + select.id + '-value');
    const value = el('span');
    value.id = select.id + '-value';
    btn.appendChild(value);
    const menu = el('ul', 'select__menu');
    menu.setAttribute('role', 'listbox');
    menu.setAttribute('aria-labelledby', label.id);
    menu.tabIndex = -1;
    const caret = icon(ICONS.caret);
    caret.setAttribute('class', 'select__caret');

    let active = 0;
    const items = options.map((o, i) => {
      const opt = document.createElement('option');
      opt.value = o.value;
      opt.textContent = o.label;
      select.appendChild(opt);
      const li = el('li', 'select__opt');
      li.setAttribute('role', 'option');
      li.id = select.id + '-opt-' + i;
      li.appendChild(el('span', null, o.label));
      if (o.hint) li.appendChild(el('small', null, o.hint));
      li.addEventListener('mousedown', (e) => { e.preventDefault(); choose(i); close(); });
      li.addEventListener('mousemove', () => setActive(i));
      menu.appendChild(li);
      return li;
    });

    function setActive(i) {
      active = (i + items.length) % items.length;
      items.forEach((li, j) => li.classList.toggle('is-active', j === active));
      btn.setAttribute('aria-activedescendant', items[active].id);
      if (wrap.classList.contains('is-open')) items[active].scrollIntoView({ block: 'nearest' });
    }
    function choose(i, silent) {
      select.selectedIndex = i;
      value.textContent = options[i].label;
      items.forEach((li, j) => li.setAttribute('aria-selected', String(j === i)));
      if (!silent) select.dispatchEvent(new Event('change'));
    }
    function open() {
      wrap.classList.add('is-open');
      btn.setAttribute('aria-expanded', 'true');
      setActive(select.selectedIndex);
    }
    function close() {
      wrap.classList.remove('is-open');
      btn.setAttribute('aria-expanded', 'false');
    }
    const isOpen = () => wrap.classList.contains('is-open');

    btn.addEventListener('click', () => (isOpen() ? close() : open()));
    btn.addEventListener('blur', close);
    btn.addEventListener('keydown', (e) => {
      const k = e.key;
      if (k === 'ArrowDown' || k === 'ArrowUp') {
        e.preventDefault();
        if (!isOpen()) open(); else setActive(active + (k === 'ArrowDown' ? 1 : -1));
      } else if (k === 'Home' && isOpen()) { e.preventDefault(); setActive(0); }
      else if (k === 'End' && isOpen()) { e.preventDefault(); setActive(items.length - 1); }
      else if ((k === 'Enter' || k === ' ') && isOpen()) { e.preventDefault(); choose(active); close(); }
      else if (k === 'Escape' && isOpen()) { e.preventDefault(); close(); }
      else if (k.length === 1 && /\S/.test(k)) {
        const i = options.findIndex((o) => o.label.toLowerCase().startsWith(k.toLowerCase()));
        if (i !== -1) { if (isOpen()) setActive(i); else choose(i); }
      }
    });

    wrap.append(btn, label, caret, menu);
    select.after(wrap);
    choose(0, true);
    return { choose: (v) => choose(Math.max(0, options.findIndex((o) => o.value === String(v))), true) };
  }

  /* ---------- Validation ---------- */
  function runValidation() {
    const tokens = EDLValidate.tokenize($('ips').value);
    const list = $('results');
    list.textContent = '';
    const seen = new Set();
    const accepted = [];
    const hits = new Set();   // never-block entries that an entered indicator ran into
    let rejected = 0, dup = 0;
    const frag = document.createDocumentFragment();

    tokens.forEach((t) => {
      const r = validator.validate(t, $('feed').value);
      let kind, shown, msg;
      if (!r.ok) { kind = 'bad'; shown = t; msg = r.message; rejected++; if (r.match) hits.add(r.match); }
      else if (seen.has(r.value)) { kind = 'dup'; shown = r.value; msg = 'Duplicate, sent once'; dup++; }
      else { seen.add(r.value); accepted.push(r.value); kind = 'ok'; shown = r.value; msg = r.value.includes('/') ? 'Range' : 'Host'; }
      const li = el('li', 'result result--' + kind);
      li.append(icon(ICONS[kind]), el('span', 'result__ip', shown.slice(0, 80)), el('span', 'result__msg', msg));
      frag.appendChild(li);
    });
    list.appendChild(frag);
    // Light up the never-block entries that caused a rejection.
    $('policy').querySelectorAll('.chip').forEach((c) => c.classList.toggle('chip--hit', hits.has(c.dataset.cidr)));

    state = { accepted, rejected, dup };
    $('nOk').textContent = accepted.length;
    $('nBad').textContent = rejected;
    $('nDup').textContent = dup;
    $('empty').hidden = tokens.length > 0;
    $('stripBtn').hidden = rejected === 0;
    updateSubmit();
  }

  function stripRejected() {
    $('ips').value = state.accepted.join('\n') + (state.accepted.length ? '\n' : '');
    runValidation();
    $('ips').focus();
  }

  /* ---------- Form state ---------- */
  const currentFeed = () => policy.feeds.find((f) => f.id === $('feed').value);

  function problems() {
    const out = [];
    const reason = $('reason').value.trim();
    if (!state.accepted.length) out.push('Add at least one valid indicator');
    if (state.rejected) out.push('Remove the rejected entries');
    if (state.accepted.length > policy.max_entries) out.push('At most ' + policy.max_entries + ' entries per request');
    if (!reason) out.push('Give a reason');
    if (reason.length > policy.max_reason_length) out.push('Reason is too long');
    if (!currentFeed().ttl && !$('permConfirm').checked) out.push('Confirm the permanent block');
    const targets = currentFeed().targets || [];
    if (targets.length && !chosenTargets().length) out.push('Choose ' + targets.map((t) => t.label).join(' or '));
    return out;
  }

  function updateSubmit() {
    if (!policy) return;
    const p = problems();
    $('reviewBtn').disabled = p.length > 0;
    $('reviewBtn').title = p.join(' · ');
    const len = $('reason').value.trim().length;
    $('reasonCount').textContent = len ? len + '/' + policy.max_reason_length : '';
    $('reasonCount').classList.toggle('is-over', len > policy.max_reason_length);
  }

  function onFeedChange() {
    const feed = currentFeed();
    $('ttlField').classList.toggle('is-disabled', !feed.ttl);
    $('permConfirmRow').hidden = feed.ttl;
    if (feed.ttl) $('permConfirm').checked = false;
    renderTargets(feed);
    $('feedTag').textContent = feed.id.toUpperCase();
    $('feedTag').classList.toggle('is-perm', !feed.ttl);
    $('feedTag').classList.toggle('is-isolation', (feed.exempt || []).length > 0);
    markExempt(feed);
    runValidation();
  }

  // Optional extra lists a feed offers (Isolation: inbound / outbound), as checkboxes.
  function renderTargets(feed) {
    const targets = feed.targets || [];
    const box = $('targets');
    $('targetsRow').hidden = targets.length === 0;
    if (box.dataset.feed === feed.id) return;
    box.dataset.feed = feed.id;
    box.textContent = '';
    targets.forEach((t) => {
      const label = el('label', 'check check--opt');
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.value = t.id;
      input.addEventListener('change', updateSubmit);
      const mark = el('span', 'check__box');
      mark.setAttribute('aria-hidden', 'true');
      label.append(input, mark, el('span', null, t.label));
      box.appendChild(label);
    });
    $('targetsHelp').textContent = targets.length
      ? 'Required. Tick one or both; the entries are written to each list you tick.'
      : '';
  }

  function chosenTargets() {
    return Array.from($('targets').querySelectorAll('input:checked')).map((i) => i.value);
  }

  /* ---------- Request ---------- */
  function buildRequest() {
    const feed = currentFeed();
    const req = {
      v: 1,
      feed: feed.id,
      ttl_hours: feed.ttl ? Number($('ttl').value) : null,
      category: $('category').value,
      source: $('source').value,
      ticket: $('ticket').value.trim(),
      reason: $('reason').value.trim(),
      entries: state.accepted,
    };
    const targets = feed.targets || [];
    if (targets.length) req.directions = chosenTargets();
    const targetLabels = targets.filter((t) => (req.directions || []).includes(t.id)).map((t) => t.label);
    const ttlLabel = feed.ttl ? policy.ttl_hours.find((t) => t.hours === req.ttl_hours).label : 'Permanent';
    const n = req.entries.length;
    const title = feed.label + ' · ' + n + (n === 1 ? ' entry' : ' entries') + ' · ' + ttlLabel;
    return { req, title, ttlLabel, feed, targetLabels };
  }

  let pending = null;
  function review() {
    if (problems().length) return;
    pending = buildRequest();
    const label = (list, id) => (list.find((x) => x.id === id) || {}).label || id;
    const rows = [
      ['Feed', pending.feed.label],
      ['Duration', pending.ttlLabel],
      ...((pending.feed.targets || []).length ? [['Listed in', pending.targetLabels.join(', ')]] : []),
      ['Category', label(policy.categories, pending.req.category)],
      ['Source', label(policy.sources, pending.req.source)],
      ['Ticket', pending.req.ticket || 'None'],
      ['Reason', pending.req.reason],
      ['Entries', String(pending.req.entries.length)],
    ];
    const dl = $('summary');
    dl.textContent = '';
    rows.forEach(([k, v]) => dl.append(el('dt', null, k), el('dd', null, v)));
    $('preview').textContent = pending.req.entries.join('\n');
    $('reviewDialog').showModal();
  }

  function submit() {
    if (!pending) return;
    const req = pending;
    $('reviewDialog').close();
    sendRequest(req.title, req.req, clearAll);
  }

  function clearAll() {
    ['ips', 'reason', 'ticket'].forEach((id) => { $(id).value = ''; });
    $('permConfirm').checked = false;
    $('targets').querySelectorAll('input').forEach((i) => { i.checked = false; });
    runValidation();
  }

  /* ---------- Purge stale ---------- */
  function purge() {
    $('purgeDialog').close();
    sendRequest('Purge stale entries', { v: 1, action: 'purge' });
  }

  // Highlight protected ranges that the selected feed is allowed to contain.
  function markExempt(feed) {
    const exempt = new Set(feed.exempt || []);
    document.querySelectorAll('#policy .chip').forEach((c) => {
      c.classList.toggle('chip--exempt', exempt.has(c.dataset.cidr));
    });
    $('exemptNote').hidden = exempt.size === 0;
  }

  /* ---------- Policy panel ---------- */
  function renderPolicy() {
    const groups = new Map();
    policy.protected.forEach((p) => {
      if (!groups.has(p.group)) groups.set(p.group, []);
      groups.get(p.group).push(p);
    });
    const root = $('policy');
    groups.forEach((items, name) => {
      const box = el('div');
      box.appendChild(el('h3', null, name));
      const chips = el('div', 'chips');
      items.forEach((p) => {
        const c = el('span', 'chip', p.cidr.replace(p.cidr.includes(':') ? /\/128$/ : /\/32$/, ''));
        c.title = p.label;
        c.dataset.cidr = p.cidr;
        chips.appendChild(c);
      });
      box.appendChild(chips);
      root.appendChild(box);
    });
    $('polMeta').textContent = policy.protected.length + ' ranges · widest block /' +
      policy.min_prefix.v4 + ' (IPv4), /' + policy.min_prefix.v6 + ' (IPv6)';
  }

  /* ---------- API ---------- */
  // Calls go to this site only. Sign-in is handled by the platform in front of the app,
  // so there is no token here: the browser's session cookie identifies the user.
  let me = { user: '', name: '', roles: [], can: {} };

  async function api(path, payload) {
    const opts = { credentials: 'same-origin', redirect: 'manual', cache: 'no-store', headers: {} };
    if (payload !== undefined) {
      opts.method = 'POST';
      opts.headers = { 'Content-Type': 'application/json', 'X-EDL-Console': '1' };
      opts.body = JSON.stringify(payload);
    }
    let res;
    try { res = await fetch(path, opts); } catch (e) { return { ok: false, status: 0, data: { message: 'Could not reach the console service.' } }; }
    if (res.type === 'opaqueredirect' || res.status === 401) {
      return { ok: false, status: 401, data: { message: 'Your sign-in has expired. Reload the page to sign in again.' } };
    }
    let data = {};
    try { data = await res.json(); } catch (e) { data = { message: 'Unexpected answer from the console service (HTTP ' + res.status + ').' }; }
    return { ok: res.ok, status: res.status, data };
  }

  async function loadMe() {
    const res = await api('/api/me');
    if (!res.ok) { snack(res.data.message || 'Could not read your sign-in.'); return; }
    me = res.data;
    $('whoName').textContent = me.name || me.user;
    $('whoName').title = me.user + (me.roles.length ? ' · ' + me.roles.join(', ') : ' · no role assigned');
    $('who').hidden = false;
    $('viewerBtn').disabled = !me.can.view;
    $('logBtn').disabled = !me.can.view;
    $('purgeBtn').disabled = !me.can.purge;
    if (!Object.values(me.can).some(Boolean)) snack('You are signed in but have no role on this console. Ask an owner to assign one.');
  }

  /* ---------- Submitting a request ---------- */
  function progress(steps, active, failed) {
    const ol = $('progressSteps');
    ol.textContent = '';
    steps.forEach((text, i) => {
      const li = el('li', i < active ? 'is-done' : i === active ? (failed ? 'is-failed' : 'is-active') : '', text);
      ol.appendChild(li);
    });
  }

  const feedLabel = (id) => (policy.feeds.find((f) => f.id === id) || { label: id }).label;
  const fmtWhen = (iso) => (iso ? iso.slice(0, 16).replace('T', ' ') + ' UTC' : '');

  // The service's summary of an applied request, as plain text.
  function describe(id, s) {
    const lines = [];
    if (s.action === 'add') {
      lines.push('Applied to the ' + feedLabel(s.feed) + ' feed', '');
      if (s.listed_in) lines.push('Listed in: ' + s.listed_in.join(', '), 'Entries: ' + s.entries.length);
      else {
        lines.push('Added: ' + s.added);
        if (s.already) lines.push('Already present: ' + s.already + (s.expires_at ? ' (expiry extended)' : ''));
      }
      lines.push('Expires: ' + (s.expires_at ? fmtWhen(s.expires_at) : 'never (permanent)'), '', ...s.entries);
    } else if (s.action === 'edit') {
      lines.push(feedLabel(s.feed) + ' feed edited', '', 'Removed: ' + s.removed.length, 'Added: ' + s.added.length,
        'Reasons changed: ' + s.reasons_changed);
      if (s.already) lines.push('Already present: ' + s.already);
      if (s.new_rows_expire_at) lines.push('New rows expire: ' + fmtWhen(s.new_rows_expire_at));
      if (s.removed.length) lines.push('', 'Removed', ...s.removed);
      if (s.added.length) lines.push('', 'Added', ...s.added);
    } else {
      const feeds = Object.keys(s.removed);
      lines.push('Stale entries purged', '');
      if (!feeds.length) lines.push('Nothing had expired, so no feed was changed.');
      feeds.forEach((f) => lines.push(feedLabel(f) + ': ' + s.removed[f].length + ' removed', ...s.removed[f], ''));
    }
    lines.push('', 'Request ' + id);
    return lines.join('\n').replace(/\n{3,}/g, '\n\n').trim();
  }

  // Sends one request to the service, which authorizes, validates and writes it, and shows the outcome.
  async function sendRequest(title, payload, onApplied) {
    const steps = ['Authorizing and validating', 'Writing to storage', 'Done'];
    const result = $('progressResult');
    result.hidden = true; result.classList.remove('is-bad');
    $('progressTitle').textContent = title;
    progress(steps, 0);
    $('progressDialog').showModal();
    const res = await api('/api/requests', payload);
    if (res.ok && res.data.ok) {
      progress(steps, steps.length);
      result.textContent = describe(res.data.id, res.data.summary);
      result.hidden = false;
      if (onApplied) onApplied();
      return;
    }
    progress(steps, res.status === 502 ? 1 : 0, true);
    result.textContent = (res.data.message || 'The request was refused.').replace(/[`*]/g, '');
    result.classList.add('is-bad');
    result.hidden = false;
  }

  /* ---------- Request log ---------- */
  async function loadLog() {
    $('logMeta').textContent = 'Loading…';
    const body = $('logBody');
    body.textContent = '';
    const res = await api('/api/log');
    if (!res.ok) { $('logMeta').textContent = res.data.message || 'Could not load'; $('logEmpty').hidden = true; return; }
    const records = res.data.records || [];
    $('logMeta').textContent = records.length + (records.length === 1 ? ' request' : ' requests');
    $('logEmpty').hidden = records.length > 0;
    records.forEach((r) => {
      const s = r.summary || {};
      let detail = r.message || '';
      if (r.outcome === 'applied') {
        if (s.action === 'add') detail = (s.entries || []).length + ' entr' + ((s.entries || []).length === 1 ? 'y' : 'ies') +
          (s.listed_in ? ' · ' + s.listed_in.join(', ') : '') + (s.expires_at ? ' · until ' + fmtWhen(s.expires_at) : ' · permanent');
        else if (s.action === 'edit') detail = s.removed.length + ' removed · ' + s.added.length + ' added · ' + s.reasons_changed + ' reasons changed';
        else detail = Object.values(s.removed || {}).reduce((n, v) => n + v.length, 0) + ' expired entries removed';
      }
      const tr = document.createElement('tr');
      const outcome = el('td', 'nowrap ' + (r.outcome === 'applied' ? 'is-ok' : 'is-bad'), r.outcome);
      tr.append(el('td', 'nowrap', (r.at || '').slice(0, 16).replace('T', ' ')), el('td', 'nowrap', r.user || ''),
        el('td', 'nowrap', r.action || ''), el('td', 'nowrap', r.feed ? feedLabel(r.feed) : ''), outcome,
        el('td', null, detail.replace(/[`*]/g, '')), el('td', 'nowrap', r.id || ''));
      body.appendChild(tr);
    });
  }

  function openLog() {
    $('logDialog').showModal();
    loadLog();
  }

  /* ---------- IOC viewer ---------- */
  const viewer = { feed: null, state: null, rows: {}, filter: '' };

  const fmtDate = (iso) => (iso ? iso.slice(0, 16).replace('T', ' ') : '');
  function fmtExpiry(row, feed) {
    if (!feed.ttl) return 'never';
    if (!row.orig) return 'default (' + policy.ttl_hours.find((t) => t.hours === policy.default_ttl_hours).label + ')';
    if (!row.orig.expires_at) return row.orig.tracked ? 'never' : 'untracked';
    const ms = new Date(row.orig.expires_at) - Date.now();
    if (ms <= 0) return 'expired';
    const h = ms / 3600000;
    return 'in ' + (h < 1 ? Math.max(1, Math.round(h * 60)) + ' min' : h < 48 ? Math.round(h) + ' h' : Math.round(h / 24) + ' d');
  }

  function loadRows() {
    viewer.rows = {};
    policy.feeds.forEach((f) => {
      viewer.rows[f.id] = ((viewer.state && viewer.state.feeds[f.id]) || [])
        .map((o) => ({ orig: o, ip: o.ip, reason: o.reason || '', deleted: false }));
    });
  }

  // What Save would send for one feed, plus anything that blocks saving.
  function diffFeed(feedId) {
    const remove = [], add = [], reasons = [], errors = new Map();
    const seen = new Set();
    viewer.rows[feedId].forEach((row) => {
      const o = row.orig;
      if (row.deleted) { if (o) remove.push(o.ip); return; }
      const ip = row.ip.trim(), reason = row.reason.trim();
      if (o && ip === o.ip) {
        seen.add(o.ip);
        if (reason !== (o.reason || '')) {
          if (reason.length > policy.max_reason_length) errors.set(row, { reason: 'Reason is too long' });
          else reasons.push({ ip: o.ip, reason });
        }
        return;
      }
      if (!o && !ip && !reason) return; // untouched blank row
      const r = validator.validate(ip, feedId);
      const err = {};
      if (!r.ok) err.ip = r.message;
      else if (seen.has(r.value)) err.ip = 'Already in this feed';
      if (!reason) err.reason = 'A reason is required';
      else if (reason.length > policy.max_reason_length) err.reason = 'Reason is too long';
      if (err.ip || err.reason) { errors.set(row, err); return; }
      seen.add(r.value);
      if (o) remove.push(o.ip);
      add.push({ ip: r.value, reason });
    });
    return { remove, add, reasons, errors, count: remove.length + add.length + reasons.length };
  }

  function renderViewerChrome() {
    const tabs = $('viewerTabs');
    tabs.textContent = '';
    policy.feeds.forEach((f) => {
      const d = diffFeed(f.id);
      const b = el('button', 'tab' + (d.count || d.errors.size ? ' is-dirty' : ''), f.label);
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', String(f.id === viewer.feed));
      b.appendChild(el('small', null, String(viewer.rows[f.id].filter((r) => r.orig).length)));
      b.addEventListener('click', () => { viewer.feed = f.id; renderViewer(); });
      tabs.appendChild(b);
    });
    const d = diffFeed(viewer.feed);
    const parts = [];
    if (d.remove.length) parts.push(d.remove.length + ' removed');
    if (d.add.length) parts.push(d.add.length + ' added');
    if (d.reasons.length) parts.push(d.reasons.length + ' reason' + (d.reasons.length === 1 ? '' : 's') + ' changed');
    if (d.errors.size) parts.push(d.errors.size + ' row' + (d.errors.size === 1 ? '' : 's') + ' to fix');
    $('viewerChanges').textContent = parts.join(' · ');
    const tooMany = d.count > 300;
    $('viewerSave').disabled = !d.count || d.errors.size > 0 || tooMany;
    $('viewerSave').title = tooMany ? 'At most 300 changes per save' : '';
    $('viewerDiscard').disabled = !d.count && !d.errors.size && !viewer.rows[viewer.feed].some((r) => !r.orig);
    return d;
  }

  function markRow(tr, row, d) {
    const o = row.orig;
    const err = d.errors.get(row) || {};
    const changed = o && !row.deleted && (row.ip.trim() !== o.ip || row.reason.trim() !== (o.reason || ''));
    tr.className = row.deleted ? 'is-deleted' : !o ? 'is-new' : changed ? 'is-changed' : '';
    const cells = tr.querySelectorAll('td.cell');
    cells[0].classList.toggle('is-invalid', Boolean(err.ip));
    cells[0].title = err.ip || '';
    cells[1].classList.toggle('is-invalid', Boolean(err.reason));
    cells[1].title = err.reason || '';
  }

  function renderViewer() {
    const feed = policy.feeds.find((f) => f.id === viewer.feed);
    const targets = feed.targets || [];
    $('viewerDirHead').hidden = targets.length === 0;
    $('viewerAdd').hidden = targets.length > 0;
    const dirCell = (o) => el('td', null, !o ? '' : targets.filter((t) => (o.directions || []).includes(t.id)).map((t) => t.label).join(', '));
    const d = renderViewerChrome();
    const body = $('viewerBody');
    body.textContent = '';
    const q = viewer.filter.toLowerCase();
    const frag = document.createDocumentFragment();
    let shown = 0;
    viewer.rows[viewer.feed].forEach((row, i) => {
      const o = row.orig;
      if (q && !(row.ip + ' ' + row.reason + ' ' + ((o && o.added_by) || '')).toLowerCase().includes(q)) return;
      shown++;
      const tr = document.createElement('tr');
      const input = (key, label) => {
        const td = el('td', 'cell cell--' + (key === 'ip' ? 'ip' : 'reason'));
        const inp = document.createElement('input');
        inp.value = row[key];
        inp.spellcheck = false;
        inp.setAttribute('aria-label', label + ', row ' + (i + 1));
        inp.disabled = row.deleted;
        inp.addEventListener('input', () => { row[key] = inp.value; markRow(tr, row, renderViewerChrome()); });
        td.appendChild(inp);
        return td;
      };
      const expiry = el('td', null, fmtExpiry(row, feed));
      if (expiry.textContent === 'expired') expiry.className = 'expired';
      const req = el('td');
      if (o && o.request) req.textContent = String(o.request);
      const del = el('button', 'rowbtn', row.deleted ? '↺' : '✕');
      del.type = 'button';
      del.title = row.deleted ? 'Restore row' : 'Remove row';
      del.setAttribute('aria-label', del.title + ' ' + (i + 1));
      del.addEventListener('click', () => {
        if (!o) viewer.rows[viewer.feed].splice(viewer.rows[viewer.feed].indexOf(row), 1);
        else row.deleted = !row.deleted;
        renderViewer();
      });
      const last = el('td'); last.appendChild(del);
      tr.append(el('td', 'num', String(i + 1)), input('ip', 'Indicator'), input('reason', 'Reason'),
        ...(targets.length ? [dirCell(o)] : []), expiry,
        el('td', null, o ? (o.added_by || (o.tracked ? '' : 'manual')) : (me.user || 'you')),
        el('td', null, o ? fmtDate(o.added_at) : 'new'), req, last);
      markRow(tr, row, d);
      frag.appendChild(tr);
    });
    body.appendChild(frag);
    $('viewerEmpty').hidden = shown > 0;
    $('viewerEmptyText').textContent = !viewer.state ? 'No snapshot has been published yet. It appears after the first request or hourly cleanup.'
      : q ? 'No rows match the filter.' : 'This feed is empty.';
    $('viewerNote').textContent = (targets.length
      ? 'Add ' + feed.label + ' entries from the request form, where the direction is chosen. '
      : feed.ttl ? 'Rows added here expire after the default duration; use the request form to choose another. ' : '')
      + 'Removing a row deletes it from the feed. Changes are sent only when you press Save.';
  }

  async function loadViewer() {
    $('viewerMeta').textContent = 'Loading…';
    const res = await api('/api/state');
    if (res.ok) { viewer.state = res.data; $('viewerMeta').textContent = 'Read from storage ' + fmtDate(viewer.state.generated_at) + ' UTC'; }
    else { viewer.state = null; $('viewerMeta').textContent = res.data.message || 'Could not load'; }
    loadRows();
    renderViewer();
  }

  function openViewer() {
    viewer.feed = viewer.feed || $('feed').value;
    viewer.filter = ''; $('viewerFilter').value = '';
    loadRows(); renderViewer();
    $('viewerDialog').showModal();
    loadViewer();
  }

  function saveViewer() {
    const feed = policy.feeds.find((f) => f.id === viewer.feed);
    const d = diffFeed(feed.id);
    if (!d.count || d.errors.size) return;
    const payload = { v: 1, action: 'edit', feed: feed.id, remove: d.remove, add: d.add, reasons: d.reasons };
    if (JSON.stringify(payload).length > 55000) { snack('Too many changes for one save. Save in smaller batches.'); return; }
    $('viewerDialog').close();
    sendRequest('Edit ' + feed.label + ' · ' + d.count + ' change' + (d.count === 1 ? '' : 's'), payload, () => { loadViewer(); });
  }

  function downloadCsv() {
    const feed = policy.feeds.find((f) => f.id === viewer.feed);
    const q = (v) => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"';
    const withDirs = (feed.targets || []).length > 0;
    const lines = [['indicator', 'reason', ...(withDirs ? ['listed_in'] : []), 'expires_at', 'added_by', 'added_at', 'request'].join(',')];
    viewer.rows[feed.id].forEach((r) => {
      if (!r.orig) return;
      const o = r.orig;
      lines.push([o.ip, o.reason, ...(withDirs ? [(o.directions || []).join(' ')] : []), o.expires_at, o.added_by, o.added_at, o.request].map(q).join(','));
    });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([lines.join('\r\n') + '\r\n'], { type: 'text/csv' }));
    a.download = feed.id + '-feed.csv';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  /* ---------- Boot ---------- */
  async function init() {
    const status = $('policyStatus');
    try {
      const res = await fetch('policy.json', { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      policy = await res.json();
      validator = EDLValidate.createValidator(policy);
    } catch (e) {
      status.classList.add('is-bad');
      $('policyStatusText').textContent = 'Policy failed to load';
      snack('Could not load the never-block policy; submissions are disabled.');
      return;
    }
    status.classList.add('is-ok');
    $('policyStatusText').textContent = 'Policy v' + policy.version + ' active';

    enhanceSelect($('feed'), policy.feeds.map((f) => ({ value: f.id, label: f.label, hint: f.hint })));
    enhanceSelect($('ttl'), policy.ttl_hours.map((t) => ({ value: String(t.hours), label: t.label })))
      .choose(policy.default_ttl_hours);
    enhanceSelect($('category'), policy.categories.map((c) => ({ value: c.id, label: c.label })));
    enhanceSelect($('source'), policy.sources.map((s) => ({ value: s.id, label: s.label })));

    $('feed').addEventListener('change', onFeedChange);
    $('ips').addEventListener('input', runValidation);
    $('reason').addEventListener('input', updateSubmit);
    $('permConfirm').addEventListener('change', updateSubmit);
    $('stripBtn').addEventListener('click', stripRejected);
    $('clearBtn').addEventListener('click', clearAll);
    $('reviewBtn').addEventListener('click', review);
    $('dlgCancel').addEventListener('click', () => $('reviewDialog').close());
    $('dlgSubmit').addEventListener('click', submit);
    $('purgeFeeds').textContent = policy.feeds.filter((f) => f.ttl).map((f) => f.label).join(', ');
    $('purgeBtn').addEventListener('click', () => $('purgeDialog').showModal());
    $('purgeCancel').addEventListener('click', () => $('purgeDialog').close());
    $('purgeSubmit').addEventListener('click', purge);

    $('logBtn').addEventListener('click', openLog);
    $('logRefresh').addEventListener('click', loadLog);
    $('logClose').addEventListener('click', () => $('logDialog').close());
    $('progressClose').addEventListener('click', () => $('progressDialog').close());

    $('viewerBtn').addEventListener('click', openViewer);
    $('viewerClose').addEventListener('click', () => $('viewerDialog').close());
    $('viewerRefresh').addEventListener('click', loadViewer);
    $('viewerCsv').addEventListener('click', downloadCsv);
    $('viewerSave').addEventListener('click', saveViewer);
    $('viewerDiscard').addEventListener('click', () => { loadRows(); renderViewer(); });
    $('viewerFilter').addEventListener('input', (e) => { viewer.filter = e.target.value; renderViewer(); });
    $('viewerAdd').addEventListener('click', () => {
      viewer.filter = ''; $('viewerFilter').value = '';
      viewer.rows[viewer.feed].push({ orig: null, ip: '', reason: '', deleted: false });
      renderViewer();
      const inputs = $('viewerBody').querySelectorAll('tr:last-child input');
      if (inputs[0]) { inputs[0].scrollIntoView({ block: 'nearest' }); inputs[0].focus(); }
    });
    loadMe();

    renderPolicy();
    onFeedChange();
    runValidation();
  }

  init();
})();
