(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const ICONS = {
    ok: 'M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4L9 16.2Z',
    bad: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm0 2a8 8 0 0 1 6.3 12.9L7.1 5.7A8 8 0 0 1 12 4ZM5.7 7.1l11.2 11.2A8 8 0 0 1 5.7 7.1Z',
    dup: 'M16 1H4a2 2 0 0 0-2 2v14h2V3h12V1Zm3 4H8a2 2 0 0 0-2 2v14c0 1.1.9 2 2 2h11a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2Zm0 16H8V7h11v14Z',
    caret: 'M7 10l5 5 5-5H7Z',
    over: 'M12 2 4 5v6c0 5 3.4 9.7 8 11 4.6-1.3 8-6 8-11V5l-8-3Zm-1 5h2v6h-2V7Zm0 8h2v2h-2v-2Z',
  };

  let policy = null;
  let armedFor = null;      // the feed and entries the one-time override was ticked for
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
    // Called again when the policy changes: drop the earlier dropdown first.
    if (select.nextElementSibling && select.nextElementSibling.classList.contains('select')) select.nextElementSibling.remove();
    select.textContent = '';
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

    // One-time policy override. It is offered only when the feed's policy names ranges that
    // can be overridden and an entry is refused by one of them alone, and it disarms itself
    // as soon as the entries or the feed are no longer the ones it was ticked for.
    const feedId = $('feed').value;
    const viaOverride = (t) => { const r = validator.validate(t, feedId, true); return r.ok && r.overridden ? r : null; };
    const candidates = tokens.filter((t) => { const r = validator.validate(t, feedId); return !r.ok && r.code === 'protected' && viaOverride(t); });
    const armKey = feedId + '|' + tokens.join(' ');
    if (!candidates.length || armedFor !== armKey) { $('overrideBox').checked = false; armedFor = null; }
    const armed = $('overrideBox').checked;
    const overridden = [], overHits = new Set(), overLabels = new Set();

    tokens.forEach((t) => {
      let r = validator.validate(t, feedId);
      let kind, shown, msg;
      if (!r.ok && r.code === 'protected') {
        const o = viaOverride(t);
        if (o && armed) r = o;
        else if (o) { r = Object.assign({}, r, { message: r.message + ' · needs the override' }); overLabels.add(o.overriddenLabel); }
      }
      if (!r.ok) { kind = 'bad'; shown = t; msg = r.message; rejected++; if (r.match) hits.add(r.match); }
      else if (seen.has(r.value)) { kind = 'dup'; shown = r.value; msg = 'Duplicate, sent once'; dup++; }
      else if (r.overridden) {
        seen.add(r.value); accepted.push(r.value); overridden.push(r.value); overHits.add(r.overridden); overLabels.add(r.overriddenLabel);
        kind = 'over'; shown = r.value; msg = 'Policy override · ' + r.overriddenLabel;
      }
      else { seen.add(r.value); accepted.push(r.value); kind = 'ok'; shown = r.value; msg = r.value.includes('/') ? 'Range' : 'Host'; }
      const li = el('li', 'result result--' + kind);
      li.append(icon(ICONS[kind]), el('span', 'result__ip', shown.slice(0, 80)), el('span', 'result__msg', msg));
      frag.appendChild(li);
    });
    list.appendChild(frag);
    // Light up the never-block entries that caused a rejection.
    $('policy').querySelectorAll('.chip').forEach((c) => {
      c.classList.toggle('chip--hit', hits.has(c.dataset.cidr));
      c.classList.toggle('chip--armed', overHits.has(c.dataset.cidr));
    });
    const n = candidates.length;
    $('overrideRow').hidden = n === 0;
    $('overrideRow').classList.toggle('is-armed', armed);
    $('overrideArmed').hidden = !armed;
    $('reviewBtn').classList.toggle('is-override', armed);
    if (n) {
      $('overrideText').textContent = n + (n === 1 ? ' entry is' : ' entries are') + ' on the never-block list ('
        + Array.from(overLabels).join(', ') + '). The policy lets this feed take ' + (n === 1 ? 'it' : 'them')
        + ' for one request.' + (armed ? '' : ' Tick to allow ' + (n === 1 ? 'it' : 'them') + ' this once.');
    }

    state = { accepted, rejected, dup, overridden };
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
    if (state.rejected) out.push($('overrideRow').hidden || $('overrideBox').checked ? 'Remove the rejected entries' : 'Remove the rejected entries, or tick the one-time override');
    if (state.accepted.length > policy.max_entries) out.push('At most ' + policy.max_entries + ' entries per request');
    if (!reason) out.push('Give a reason');
    if (reason.length > policy.max_reason_length) out.push('Reason is too long');
    if (isPermanent() && !$('permConfirm').checked) out.push('Confirm the permanent block');
    const targets = currentFeed().targets || [];
    const need = targets.filter((t) => !t.optional);
    if (need.length && !chosenTargets().some((id) => need.some((t) => t.id === id))) out.push('Choose ' + need.map((t) => t.label).join(' or '));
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

  // A request is permanent on a feed that never expires, or when "Permanent" is the chosen duration.
  const isPermanent = () => !currentFeed().ttl || $('ttl').value === 'permanent';

  function ttlOptions(feed) {
    const out = policy.ttl_hours.map((t) => ({ value: String(t.hours), label: t.label }));
    if (feed.ttl && feed.permanent_option) out.push({ value: 'permanent', label: 'Permanent', hint: 'Stays until someone removes it' });
    return out;
  }

  function onTtlChange() {
    const permanent = isPermanent();
    $('permConfirmRow').hidden = !permanent;
    if (!permanent) $('permConfirm').checked = false;
    $('feedTag').classList.toggle('is-perm', permanent);
    updateSubmit();
  }

  function onFeedChange() {
    const feed = currentFeed();
    $('ttlField').classList.toggle('is-disabled', !feed.ttl);
    // The durations on offer depend on the feed: one that allows it also lists "Permanent".
    const durations = ttlOptions(feed), chosen = $('ttl').value;
    enhanceSelect($('ttl'), durations).choose(durations.some((o) => o.value === chosen) ? chosen : policy.default_ttl_hours);
    renderTargets(feed);
    $('feedTag').textContent = feed.id.toUpperCase();
    onTtlChange();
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
    const extra = $('targetsExtra');
    extra.textContent = '';
    targets.forEach((t) => {
      const label = el('label', 'check check--opt');
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.value = t.id;
      input.addEventListener('change', updateSubmit);
      const mark = el('span', 'check__box');
      mark.setAttribute('aria-hidden', 'true');
      label.append(input, mark, el('span', null, t.label));
      if (!t.optional) { box.appendChild(label); return; }
      // An optional list: the same entries also go there. Its help text comes from the policy.
      const row = el('div', 'opt');
      row.appendChild(label);
      if (t.help) {
        const tip = el('span', 'tip');
        tip.tabIndex = 0;
        tip.setAttribute('role', 'note');
        tip.setAttribute('aria-label', 'About ' + t.label + ': ' + t.help);
        const icon = el('span', 'tip__icon', '?');
        icon.setAttribute('aria-hidden', 'true');
        const text = el('span', 'tip__text', t.help);
        text.setAttribute('aria-hidden', 'true');
        tip.append(icon, text);
        row.appendChild(tip);
      }
      extra.appendChild(row);
    });
    $('targetsHelp').textContent = targets.some((t) => !t.optional)
      ? 'Required. Tick one or both; the entries are written to each list you tick.'
      : '';
  }

  function chosenTargets() {
    return Array.from($('targetsRow').querySelectorAll('input:checked')).map((i) => i.value);
  }

  /* ---------- Request ---------- */
  function buildRequest() {
    const feed = currentFeed();
    const req = {
      v: 1,
      feed: feed.id,
      ttl_hours: isPermanent() ? null : Number($('ttl').value),
      category: $('category').value,
      source: $('source').value,
      ticket: $('ticket').value.trim(),
      reason: $('reason').value.trim(),
      entries: state.accepted,
    };
    if ((state.overridden || []).length) req.override = true;
    const targets = feed.targets || [];
    if (targets.length) req.directions = chosenTargets();
    const targetLabels = targets.filter((t) => (req.directions || []).includes(t.id)).map((t) => t.label);
    const ttlLabel = req.ttl_hours == null ? 'Permanent' : policy.ttl_hours.find((t) => t.hours === req.ttl_hours).label;
    const n = req.entries.length;
    const title = feed.label + ' · ' + n + (n === 1 ? ' entry' : ' entries') + ' · ' + ttlLabel;
    return { req, title, ttlLabel, feed, targetLabels, overridden: (state.overridden || []).slice() };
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
    const ov = pending.overridden;
    $('reviewOverride').hidden = ov.length === 0;
    $('reviewOverride').textContent = ov.length ? 'Policy override: ' + ov.join(', ') + (ov.length === 1 ? ' is' : ' are')
      + ' on the never-block list and will be added for this request only. The override is recorded with the request.' : '';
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
    $('overrideBox').checked = false;
    armedFor = null;
    $('targetsRow').querySelectorAll('input').forEach((i) => { i.checked = false; });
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
    const over = new Set(feed.override || []);
    document.querySelectorAll('#policy .chip').forEach((c) => {
      c.classList.toggle('chip--exempt', exempt.has(c.dataset.cidr));
      c.classList.toggle('chip--over', over.has(c.dataset.cidr));
    });
    $('exemptNote').hidden = exempt.size === 0;
    $('overrideNote').hidden = over.size === 0;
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
    $('aggBtn').disabled = !me.can.view;
    // Whoever may change the policy gets the editor: on hovering the version pill, and from the policy card.
    $('policyStatus').disabled = false;     // without the right to edit, selecting it says why
    $('policyStatus').classList.toggle('status--edit', !!me.can.policy);
    $('polEditBtn').hidden = !me.can.policy;
    $('asnBtn').disabled = !me.can.view;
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
      if (s.overridden) lines.push('Policy override: ' + s.overridden.join(', '));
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
          (s.listed_in ? ' · ' + s.listed_in.join(', ') : '') + (s.overridden ? ' · policy override' : '') + (s.expires_at ? ' · until ' + fmtWhen(s.expires_at) : ' · permanent');
        else if (s.action === 'edit') detail = s.removed.length + ' removed · ' + s.added.length + ' added · ' + s.reasons_changed + ' reasons changed';
        else if (s.action === 'policy-save') detail = 'version ' + s.from_version + ' → ' + s.version + ' · ' + s.protected_added.length + ' ranges added · ' + s.protected_removed.length + ' removed' + (s.settings_changed.length ? ' · ' + s.settings_changed.join(', ') : '');
        else if (/^(import|asn)-/.test(s.action || '')) detail = [s.file, s.url, s.interval ? 'every ' + fmtEvery(s.interval) : '', s.time].filter(Boolean).join(' · ');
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
    tr.classList.toggle('is-override', !!(o && o.override));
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
      if (o && o.override) tr.title = 'Added with a one-time policy override';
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

  /* ---------- Feed aggregator and BGP ASN ---------- */
  // Both dialogs show the same thing: feeds the server keeps up to date by itself.
  // The page only edits the list; the server fetches on its own timer.
  const src = { data: null, poll: null };
  const fmtEvery = (m) => (m % 1440 === 0 ? m / 1440 + (m === 1440 ? ' day' : ' days') : m % 60 === 0 ? m / 60 + (m === 60 ? ' hour' : ' hours') : m + ' min');
  const SKIP_WORDS = { protected: 'on the never-block policy', ipv6_disabled: 'IPv6 (not enabled)', syntax: 'not an IP or CIDR', too_many: 'over the size limit' };

  function feedUrl(file) {
    const f = src.data && src.data.feeds;
    if (src.data && src.data.feed_base) return src.data.feed_base + file;      // the blob's own address in the storage account
    return f ? f.scheme + '://' + location.hostname + ':' + f.port + '/' + file : location.origin + '/feeds/' + file;
  }

  function leftOutCell(skipped) {
    const keys = Object.keys(skipped || {});
    const td = el('td', 'n', String(keys.reduce((n, k) => n + skipped[k], 0)));
    if (keys.length) td.title = keys.map((k) => skipped[k] + ' ' + (SKIP_WORDS[k] || k)).join('\n');
    return td;
  }

  function statusCell(item) {
    const td = el('td');
    const pill = item.busy ? el('span', 'pill pill--busy', 'Updating') : item.error ? el('span', 'pill pill--bad', 'Problem') : el('span', 'pill pill--ok', 'Up to date');
    if (item.error) pill.title = item.error;
    td.appendChild(pill);
    return td;
  }

  function fileCell(file) {
    const td = el('td', 'file');
    const a = el('a', null, file);
    a.href = '/feeds/' + encodeURIComponent(file);
    a.target = '_blank';
    a.rel = 'noopener';
    a.title = 'Open the list';
    td.appendChild(a);
    return td;
  }

  function rowButton(text, title, cls, fn) {
    const b = el('button', 'rowbtn' + (cls ? ' ' + cls : ''), text);
    b.type = 'button';
    b.title = title;
    b.setAttribute('aria-label', title);
    b.addEventListener('click', fn);
    return b;
  }

  async function copyUrl(file) {
    const url = feedUrl(file);
    try { await navigator.clipboard.writeText(url); snack('Copied ' + url); } catch (e) { snack(url); }
  }

  function renderSources() {
    const d = src.data;
    if (!d) return;
    const can = !!me.can.sources;
    const agg = $('aggBody');
    agg.textContent = '';
    d.imports.forEach((i) => {
      const tr = document.createElement('tr');
      const url = el('td', 'url', i.url);
      url.title = i.url + (i.label ? '\n' + i.label : '');
      const acts = el('td', 'acts');
      acts.append(rowButton('⧉', 'Copy the address the firewall fetches', '', () => copyUrl(i.file)),
        rowButton('↻', 'Fetch now', '', () => changeSources({ action: 'import-refresh', name: i.name }, 'aggError')),
        rowButton('✕', 'Stop importing and delete the file', 'rowbtn--del', () => {
          if (confirm('Stop importing ' + i.file + '? The file is deleted and the firewall will get "not found" for it.')) changeSources({ action: 'import-remove', name: i.name }, 'aggError');
        }));
      tr.append(fileCell(i.file), url, el('td', null, fmtEvery(i.interval)), el('td', 'n', String(i.count)), leftOutCell(i.skipped),
        el('td', null, i.last_ok ? fmtDate(i.last_ok) : 'never'), statusCell(i), acts);
      agg.appendChild(tr);
      if (i.error) {
        const why = document.createElement('tr');
        const td = el('td', 'why', i.error);
        td.colSpan = 8;
        why.appendChild(td);
        agg.appendChild(why);
      }
    });
    $('aggEmpty').hidden = d.imports.length > 0;
    $('aggMeta').textContent = d.imports.length + (d.imports.length === 1 ? ' feed' : ' feeds');
    $('aggNote').textContent = 'The firewall fetches these at ' + feedUrl('<name>.txt') + '. If a fetch fails, the last good copy stays in place. Times are UTC.';
    $('aggAdd').disabled = !can;

    const asn = $('asnBody');
    asn.textContent = '';
    d.asns.forEach((a) => {
      const tr = document.createElement('tr');
      const note = el('td', 'note', a.label || '');
      note.title = a.label || '';
      const acts = el('td', 'acts');
      acts.append(rowButton('⧉', 'Copy the address the firewall fetches', '', () => copyUrl(a.file)),
        rowButton('✕', 'Stop following and delete the file', 'rowbtn--del', () => {
          if (confirm('Stop following AS' + a.asn + '? ' + a.file + ' is deleted and the firewall will get "not found" for it.')) changeSources({ action: 'asn-remove', asn: a.asn }, 'asnError');
        }));
      tr.append(fileCell(a.file), el('td', 'n', 'AS' + a.asn), note, el('td', null, (a.registry || '').toUpperCase()), el('td', 'n', String(a.count)),
        leftOutCell(a.skipped), el('td', null, a.last_ok ? fmtDate(a.last_ok) : 'never'), statusCell(a), acts);
      asn.appendChild(tr);
      if (a.error) {
        const why = document.createElement('tr');
        const td = el('td', 'why', a.error);
        td.colSpan = 9;
        why.appendChild(td);
        asn.appendChild(why);
      }
    });
    $('asnEmpty').hidden = d.asns.length > 0;
    $('asnMeta').textContent = d.asns.length + (d.asns.length === 1 ? ' AS number' : ' AS numbers');
    if (document.activeElement !== $('asnTime')) $('asnTime').value = d.asn_time;
    $('asnNote').textContent = 'Rebuilt every day at ' + d.asn_time + ' ' + (d.clock || "by this machine's clock") +
      (d.asn_last_run ? '; last run ' + fmtWhen(d.asn_last_run) : '') + '; next run ' + fmtWhen(d.asn_next_run) +
      '. The firewall fetches these at ' + feedUrl('as<number>.txt') + '.';
    $('asnRebuild').disabled = !d.asns.length || !can;
    $('asnAdd').disabled = !can;
    $('asnTimeSave').disabled = !can;
  }

  async function loadSources() {
    const res = await api('/api/sources');
    if (!res.ok) { snack(res.data.message || 'Could not load the feed list.'); return; }
    src.data = res.data;
    renderSources();
  }

  async function changeSources(payload, errorId) {
    $(errorId).hidden = true;
    const res = await api('/api/sources', payload);
    if (!res.ok) { $(errorId).textContent = res.data.message || 'Could not save.'; $(errorId).hidden = false; return false; }
    src.data = res.data;
    renderSources();
    return true;
  }

  function openSources(dialogId) {
    $('aggError').hidden = true;
    $('asnError').hidden = true;
    $(dialogId).showModal();
    loadSources();
    clearInterval(src.poll);
    src.poll = setInterval(loadSources, 4000);   // fetching happens on the server; keep the status current
  }

  function closeSources() {
    clearInterval(src.poll);
    src.poll = null;
  }

  async function addImport() {
    const ok = await changeSources({ action: 'import-add', name: $('aggName').value.trim().toLowerCase(), url: $('aggUrl').value.trim(),
      interval: Number($('aggInterval').value), screen: $('aggScreen').checked }, 'aggError');
    if (ok) { $('aggName').value = ''; $('aggUrl').value = ''; snack('Imported. It is fetched again at the interval you chose.'); }
  }

  async function addAsn() {
    const ok = await changeSources({ action: 'asn-add', asn: $('asnNumber').value.trim(), label: $('asnLabel').value.trim(),
      screen: $('asnScreen').checked }, 'asnError');
    if (ok) { $('asnNumber').value = ''; $('asnLabel').value = ''; snack('Following. ' + ((src.data && src.data.asn_wait) || 'The feed is built in the background.') + ' Until then the feed is empty.'); }
  }

  /* ---------- Views: Overview and Blocking ---------- */
  const VIEWS = { overview: 'viewOverview', blocking: 'viewBlocking' };
  let view = null;

  function showView(name) {
    if (!VIEWS[name]) name = 'overview';
    if (name === view) return;
    view = name;
    // Un-hiding a view restarts the cards' entrance animation (see app.css).
    Object.keys(VIEWS).forEach((k) => { $(VIEWS[k]).hidden = k !== name; });
    document.querySelectorAll('.btn--nav').forEach((b) => {
      if (b.dataset.view === name) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    });
    if (location.hash.slice(1) !== name) history.replaceState(null, '', '#' + name);
    window.scrollTo(0, 0);
    if (name === 'overview') startOverview(); else stopOverview();
  }

  /* ---------- Overview ---------- */
  // Feed figures are refreshed every 10 seconds, the request list every 2, and only
  // while this view is on screen and the tab is visible.
  const ov = { timer: null, liveTimer: null, seq: 0, paused: false, data: null };
  const fmtN = (n) => Number(n || 0).toLocaleString('en-US');

  function fmtSpan(seconds) {
    const s = Math.max(0, Math.round(seconds));
    if (s < 60) return s + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm ' + (s % 60) + 's';
    if (s < 86400) return Math.floor(s / 3600) + 'h ' + Math.floor((s % 3600) / 60) + 'm';
    return Math.floor(s / 86400) + 'd ' + Math.floor((s % 86400) / 3600) + 'h';
  }

  function fmtBytes(n) {
    if (n == null) return 'unknown';
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(1) + ' MB';
  }

  function setNum(id, value) {
    const n = $(id);
    const text = String(value);
    if (n.textContent === text) return;
    const first = n.textContent === '–';
    n.textContent = text;
    if (first) return;
    n.classList.remove('is-bumped');
    void n.offsetWidth;            // restart the animation
    n.classList.add('is-bumped');
  }

  function spark(values, kind) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'spark spark--' + kind);
    svg.setAttribute('viewBox', '0 0 96 22');
    svg.setAttribute('preserveAspectRatio', 'none');
    const pts = values.filter((v) => v != null);
    if (pts.length < 2) return svg;
    const max = Math.max.apply(null, pts), min = Math.min.apply(null, pts);
    const line = document.createElementNS(ns, 'polyline');
    line.setAttribute('points', pts.map((v, i) => (i * 96 / (pts.length - 1)).toFixed(1) + ',' +
      (max === min ? 11 : 20 - (v - min) * 18 / (max - min)).toFixed(1)).join(' '));
    svg.appendChild(line);
    const t = document.createElementNS(ns, 'title');
    t.textContent = 'From ' + fmtN(pts[0]) + ' to ' + fmtN(pts[pts.length - 1]) + ' entries (lowest ' + fmtN(min) + ', highest ' + fmtN(max) + ')';
    svg.appendChild(t);
    return svg;
  }

  function pill(kind, text) { return el('span', 'pill pill--' + kind, text); }

  function renderFeeds(d) {
    const body = $('ovFeeds');
    body.textContent = '';
    const fetched = d.server.fetch_stats;
    $('ovFetchHead').hidden = !fetched;
    $('ovFetchByHead').hidden = !fetched;
    const now = Date.now();
    d.feeds.forEach((f) => {
      const tr = document.createElement('tr');
      if (f.error) { tr.className = 'has-error'; tr.title = f.error; }
      const file = el('td', 'file');
      const a = el('a', null, f.file);
      a.href = d.server.feed_link ? d.server.feed_link + encodeURIComponent(f.file) : '#';
      a.target = '_blank'; a.rel = 'noopener'; a.title = f.label;
      file.appendChild(a);
      const kind = el('td');
      kind.appendChild(pill(f.kind, { console: 'Console', imported: 'Imported', asn: 'ASN' }[f.kind] || f.kind));
      const pending = f.expires ? el('td', f.expired ? 'warnish' : 'n', fmtN(f.pending) + (f.expired ? ' · ' + fmtN(f.expired) + ' due' : '')) : el('td', 'dim', '—');
      if (f.expires) pending.title = fmtN(f.expiring_24h) + ' in the next 24 hours' + (f.untracked ? '; ' + fmtN(f.untracked) + ' added by hand never expire' : '');
      const next = el('td', null, f.next_expiry ? 'in ' + fmtSpan((new Date(f.next_expiry) - now) / 1000) : '');
      if (f.next_expiry) next.title = fmtWhen(f.next_expiry);
      tr.append(file, kind, el('td', 'n', fmtN(f.entries)), pending, next, el('td', null, f.updated ? fmtDate(f.updated) : ''));
      if (fetched) {
        const by = el('td', null, f.last_fetch ? f.last_client + ' · ' + fmtSpan(now / 1000 - f.last_fetch) + ' ago' : '');
        tr.append(el('td', 'n', fmtN(f.fetches)), by);
      }
      const trend = el('td');
      trend.appendChild(spark(f.trend || [], f.kind));
      tr.appendChild(trend);
      body.appendChild(tr);
    });
    $('ovFeedsMeta').textContent = d.totals.problems ? d.totals.problems + (d.totals.problems === 1 ? ' feed has' : ' feeds have') + ' a problem' : '';
    $('ovFeedsNote').textContent = 'Pending expiration counts entries that will be removed when their block duration ends. ' +
      'The trend is the number of entries over the last ' + (d.trend_hours >= 48 ? Math.round(d.trend_hours / 24) + ' days' : Math.max(1, Math.round(d.trend_hours)) + ' hours') +
      ', stored every 15 minutes. Times are UTC.';
  }

  function renderServer(d) {
    const s = d.server, dl = $('ovServer');
    dl.textContent = '';
    const row = (k, v) => { if (v == null || v === '') return; dl.append(el('dt', null, k), el('dd', null, String(v))); };
    (s.rows || []).forEach((r) => row(r[0], r[1]));
    row('Started', new Date(s.started * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC');
    row('Running for', fmtSpan(s.uptime));
    row('Console', s.console);
    row('Feed listener', s.feeds || (s.edition === 'local' ? 'off' : ''));
    row('Sign-in', s.auth + (s.saml ? ', with single sign-on' : ''));
    row('Policy', 'version ' + s.policy_version + (s.policy_updated_by ? ', saved by ' + s.policy_updated_by + ' ' + fmtDate(s.policy_updated_at) : ''));
    row('Requests served', fmtN(d.live.totals.console) + ' console' + (s.fetch_stats ? ' · ' + fmtN(d.live.totals.feeds) + ' feed' : ''));
    if (s.peak_memory) row('Peak memory', fmtBytes(s.peak_memory));
    if (s.data) row('Data folder', fmtBytes(s.data.bytes) + ' in ' + fmtN(s.data.files) + ' files');
    row('Location', s.data_dir);
    if (s.prune_seconds) row('Expiry check', 'every ' + fmtSpan(s.prune_seconds));
    row('Runtime', s.python ? 'Python ' + s.python + (s.platform ? ' on ' + s.platform : '') : '');
  }

  function renderSessions(l) {
    const s = l.sessions, list = $('ovSessions');
    setNum('tSessions', fmtN(s.count));
    $('tSessionsSub').textContent = s.what;
    list.textContent = '';
    const now = Date.now() / 1000;
    (s.list || []).forEach((p) => {
      const li = document.createElement('li');
      const how = { entra: 'Microsoft Entra ID', saml: 'single sign-on', local: 'administrator', none: 'no sign-in' }[p.method] || p.method || '';
      const when = p.expires ? 'ends in ' + fmtSpan(p.expires - now) : p.last_seen ? 'seen ' + fmtSpan(now - p.last_seen) + ' ago' : '';
      li.append(el('span', null, p.user), el('small', null, [how, when].filter(Boolean).join(' · ')));
      list.appendChild(li);
    });
    $('ovSessEmpty').hidden = (s.list || []).length > 0;
    $('ovSessEmptyText').textContent = 'Nobody has used the console on this instance in the last 15 minutes.';
    $('ovSessMeta').textContent = fmtN(s.count) + ' ' + s.what;
    $('ovSessNote').textContent = fmtN(l.console_clients) + ' console ' + (l.console_clients === 1 ? 'address' : 'addresses') + ' in the last 5 minutes' +
      (l.feed_clients != null && ov.data && ov.data.server.fetch_stats ? ' · ' + fmtN(l.feed_clients) + ' feed ' + (l.feed_clients === 1 ? 'client' : 'clients') + ' in the last hour' : '') +
      '. Counted in memory on this instance of the app only; it starts again from zero when the instance is recycled.';
  }

  function renderRate(l) {
    const svg = $('ovRate');
    svg.textContent = '';
    const max = Math.max(1, Math.max.apply(null, l.rate));
    const w = 180 / l.rate.length;
    l.rate.forEach((v, i) => {
      if (!v) return;
      const r = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      const h = Math.max(2, v * 22 / max);
      r.setAttribute('x', (i * w).toFixed(2)); r.setAttribute('y', (24 - h).toFixed(2));
      r.setAttribute('width', Math.max(1, w - 1).toFixed(2)); r.setAttribute('height', h.toFixed(2));
      svg.appendChild(r);
    });
    setNum('tRate', fmtN(l.per_minute));
    $('tRateSub').textContent = fmtN(l.totals.console + l.totals.feeds) + ' since start';
  }

  function renderLive(l, fresh) {
    renderSessions(l);
    renderRate(l);
    if (ov.paused) return;
    const body = $('ovLive');
    if (fresh) body.textContent = '';
    l.recent.forEach((r) => {
      if (r.seq <= ov.seq && !fresh) return;
      const tr = document.createElement('tr');
      if (!fresh) tr.className = 'is-new';
      const listener = el('td');
      listener.appendChild(pill(r.listener, r.listener === 'feeds' ? 'Feeds' : 'Console'));
      const path = el('td', 'path', r.path);
      path.title = r.path;
      tr.append(el('td', null, new Date(r.at * 1000).toLocaleTimeString('en-GB')), listener, el('td', 'n', r.client),
        el('td', null, r.method), path, el('td', 'code--' + String(r.status)[0], String(r.status)), el('td', 'dim', String(r.ms)), el('td', null, r.user || ''));
      body.insertBefore(tr, body.firstChild);
    });
    while (body.rows.length > 100) body.deleteRow(-1);
    ov.seq = Math.max(ov.seq, l.seq);
    $('ovLiveEmpty').hidden = body.rows.length > 0;
    $('ovLiveMeta').textContent = fmtN(l.per_minute) + ' in the last minute';
  }

  function renderOverview(d) {
    ov.data = d;
    const t = d.totals;
    setNum('tFeeds', fmtN(t.feeds));
    const kinds = d.feeds.reduce((m, f) => { m[f.kind] = (m[f.kind] || 0) + 1; return m; }, {});
    $('tFeedsSub').textContent = [kinds.console ? kinds.console + ' console' : '', kinds.imported ? kinds.imported + ' imported' : '', kinds.asn ? kinds.asn + ' ASN' : ''].filter(Boolean).join(' · ');
    setNum('tEntries', fmtN(t.entries));
    $('tEntriesSub').textContent = 'across every feed';
    setNum('tPending', fmtN(t.pending));
    $('tPendingSub').textContent = t.expired ? fmtN(t.expired) + ' due for removal now' : 'will be removed on time';
    setNum('tSoon', fmtN(t.expiring_24h));
    const next = d.feeds.map((f) => f.next_expiry).filter(Boolean).sort()[0];
    $('tSoonSub').textContent = next ? 'next in ' + fmtSpan((new Date(next) - Date.now()) / 1000) : 'nothing scheduled';
    $('ovMeta').textContent = 'Updated ' + new Date().toLocaleTimeString('en-GB');
    renderFeeds(d);
    renderServer(d);
    $('ovLiveNote').textContent = d.server.live_note || '';
  }

  async function loadOverview() {
    const res = await api('/api/overview');
    if (!res.ok) { $('ovMeta').textContent = res.data.message || 'Could not load'; return; }
    const first = !ov.data;
    renderOverview(res.data);
    if (first || !ov.seq) renderLive(res.data.live, true);
  }

  async function loadLive() {
    if (!ov.data) return;
    const res = await api('/api/live?since=' + ov.seq);
    if (res.ok) renderLive(res.data, false);
  }

  function stopOverview() {
    clearInterval(ov.timer); clearInterval(ov.liveTimer);
    ov.timer = ov.liveTimer = null;
  }

  function startOverview() {
    stopOverview();
    if (document.hidden) return;
    loadOverview();
    ov.timer = setInterval(loadOverview, 10000);
    ov.liveTimer = setInterval(loadLive, 2000);
  }

  function togglePause() {
    ov.paused = !ov.paused;
    $('ovPause').textContent = ov.paused ? 'Resume' : 'Pause';
    $('ovLiveDot').classList.toggle('is-paused', ov.paused);
  }

  /* ---------- Policy: applying it to the page ---------- */
  function applyPolicy(p) {
    const keep = policy ? { feed: $('feed').value, ttl: $('ttl').value, category: $('category').value, source: $('source').value } : {};
    policy = p;
    validator = EDLValidate.createValidator(policy);
    const status = $('policyStatus');
    status.classList.remove('is-bad');
    status.classList.add('is-ok');
    $('policyStatusText').textContent = 'Policy v' + policy.version + ' active';
    $('policyStatusEditText').textContent = 'Edit policy v' + policy.version;
    status.title = policy.updated_by ? 'Version ' + policy.version + ', saved by ' + policy.updated_by + ' ' + fmtWhen(policy.updated_at) : 'Version ' + policy.version;
    enhanceSelect($('feed'), policy.feeds.map((f) => ({ value: f.id, label: f.label, hint: f.hint }))).choose(keep.feed);
    enhanceSelect($('ttl'), policy.ttl_hours.map((t) => ({ value: String(t.hours), label: t.label })))
      .choose(policy.ttl_hours.some((t) => String(t.hours) === keep.ttl) ? keep.ttl : policy.default_ttl_hours);
    enhanceSelect($('category'), policy.categories.map((c) => ({ value: c.id, label: c.label }))).choose(keep.category);
    enhanceSelect($('source'), policy.sources.map((s) => ({ value: s.id, label: s.label }))).choose(keep.source);
    $('purgeFeeds').textContent = policy.feeds.filter((f) => f.ttl).map((f) => f.label).join(', ');
    $('policy').textContent = '';
    renderPolicy();
    $('targets').dataset.feed = '';
    onFeedChange();
    runValidation();
  }

  /* ---------- Policy editor ---------- */
  // A table per part of the policy, edited in place like the IOC viewer. Nothing is
  // written until Save, which makes the next version; earlier versions stay available.
  const pe = { tab: 'protected', draft: null, orig: null, history: [], filter: '' };
  const idCols = [{ f: 'id', h: 'Short name (stored with each request)', c: 'cell--m' }, { f: 'label', h: 'Shown as', c: 'cell--l' }];
  const PTABS = [
    { id: 'protected', label: 'Never-block list', key: 'protected', blank: () => ({ group: 'Other', cidr: '', label: '' }),
      cols: [{ f: 'cidr', h: 'Address or range', c: 'cell--s' }, { f: 'label', h: 'What it is', c: 'cell--l' }, { f: 'group', h: 'Group', c: 'cell--m' }],
      note: 'Requests that touch any of these are refused. Enter one address or CIDR range per row.' },
    { id: 'limits', label: 'Limits', form: true, note: 'How much one request may block.' },
    { id: 'ttl', label: 'Durations', key: 'ttl_hours', blank: () => ({ hours: '', label: '' }),
      cols: [{ f: 'hours', h: 'Hours', c: 'cell--s', num: true }, { f: 'label', h: 'Shown as', c: 'cell--l' }],
      note: 'The block durations offered on the request form.' },
    { id: 'categories', label: 'Categories', key: 'categories', blank: () => ({ id: '', label: '' }), cols: idCols, note: 'The threat categories offered on the request form.' },
    { id: 'sources', label: 'Sources', key: 'sources', blank: () => ({ id: '', label: '' }), cols: idCols, note: 'The detection sources offered on the request form.' },
    { id: 'feeds', label: 'Feeds', key: 'feeds', fixed: true,
      cols: [{ f: 'id', h: 'Feed', ro: true }, { f: 'label', h: 'Name', c: 'cell--m' }, { f: 'hint', h: 'Description', c: 'cell--l' },
        { f: 'exempt', h: 'Never-block ranges allowed in this feed', c: 'cell--m', list: true },
        { f: 'override', h: 'Ranges one request may override', c: 'cell--m', list: true }],
      note: 'Feeds can be renamed here. A range allowed in a feed, or one that a request may override there with the one-time override, must match a never-block row exactly; separate several with commas.' },
    { id: 'options', label: 'Options', fixed: true, dirtyKey: 'feeds',
      rows: (d) => d.feeds.reduce((out, f) => out.concat((f.targets || []).filter((t) => t.optional)), []),
      cols: [{ f: 'id', h: 'Option', ro: true }, { f: 'label', h: 'Checkbox name', c: 'cell--m' }, { f: 'help', h: 'Help text shown beside it', c: 'cell--l' }],
      note: 'Extra checkboxes on the request form. The help text appears when the pointer rests on the ? beside the checkbox.' },
    { id: 'history', label: 'Versions', history: true, note: 'Every saved version is kept. Loading one puts it in the editor; it becomes active when you save.' },
  ];
  const copy = (o) => JSON.parse(JSON.stringify(o));
  const peDirty = () => JSON.stringify(pe.draft) !== JSON.stringify(pe.orig);

  function peTabs() {
    const tabs = $('polTabs');
    tabs.textContent = '';
    PTABS.forEach((t) => {
      const b = el('button', 'tab', t.label);
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', String(t.id === pe.tab));
      const n = t.rows ? t.rows(pe.draft).length : t.key ? pe.draft[t.key].length : t.history ? pe.history.length : null;
      if (n != null) b.appendChild(el('small', null, String(n)));
      if (t.key && JSON.stringify(pe.draft[t.key]) !== JSON.stringify(pe.orig[t.key])) b.classList.add('is-dirty');
      if (t.rows && JSON.stringify(t.rows(pe.draft)) !== JSON.stringify(t.rows(pe.orig))) b.classList.add('is-dirty');
      if (t.form && ['max_entries', 'max_reason_length', 'allow_ipv6', 'min_prefix', 'default_ttl_hours'].some((k) => JSON.stringify(pe.draft[k]) !== JSON.stringify(pe.orig[k]))) b.classList.add('is-dirty');
      b.addEventListener('click', () => { pe.tab = t.id; pe.filter = ''; $('polFilter').value = ''; renderEditor(); });
      tabs.appendChild(b);
    });
  }

  function peFooter() {
    const dirty = peDirty();
    $('polSave').disabled = !dirty;
    $('polDiscard').disabled = !dirty;
    $('polChanges').textContent = dirty ? 'Unsaved changes · saving makes version ' + (pe.orig.version + 1) : '';
    $('polDlgMeta').textContent = 'Version ' + pe.orig.version + ' is active' + (pe.orig.updated_by ? ' · saved by ' + pe.orig.updated_by + ' ' + fmtDate(pe.orig.updated_at) : '');
  }

  function peChanged() { peTabs(); peFooter(); }

  function renderEditor() {
    const tab = PTABS.find((t) => t.id === pe.tab);
    const head = $('polHead'), body = $('polBody');
    head.textContent = ''; body.textContent = '';
    $('polError').hidden = true;
    $('polForm').hidden = !tab.form;
    $('polAdd').hidden = !tab.key || !!tab.fixed;
    $('polFilter').hidden = !tab.key && !tab.rows;
    $('polNote').textContent = tab.note;
    $('polEmpty').hidden = true;
    peChanged();
    if (tab.form) {
      const d = pe.draft;
      $('polV4').value = d.min_prefix.v4; $('polV6').value = d.min_prefix.v6;
      $('polMax').value = d.max_entries; $('polReason').value = d.max_reason_length; $('polV6On').checked = !!d.allow_ipv6;
      const sel = $('polDefault');
      sel.textContent = '';
      d.ttl_hours.forEach((t) => { const o = el('option', null, t.label || t.hours + ' hours'); o.value = String(t.hours); sel.appendChild(o); });
      sel.value = String(d.default_ttl_hours);
      return;
    }
    const hr = document.createElement('tr');
    if (tab.history) {
      ['Version', 'Saved by', 'Saved (UTC)', ''].forEach((h) => hr.appendChild(el('th', null, h)));
      head.appendChild(hr);
      pe.history.forEach((h) => {
        const tr = document.createElement('tr');
        const act = el('td', 'act');
        if (h.version === pe.orig.version) act.appendChild(pill('ok', 'Active'));
        else {
          const b = el('button', 'linkbtn', 'Load into editor');
          b.type = 'button';
          b.addEventListener('click', () => loadVersion(h.version));
          act.appendChild(b);
        }
        tr.append(el('td', 'ro', 'Version ' + h.version), el('td', 'ro', h.saved_by || ''), el('td', null, h.saved_at ? fmtDate(h.saved_at) : ''), act);
        body.appendChild(tr);
      });
      $('polEmpty').hidden = pe.history.length > 0;
      $('polEmptyText').textContent = 'No earlier versions yet. The first save keeps the policy the console came with as version ' + pe.orig.version + '.';
      return;
    }
    hr.appendChild(el('th', null, '#'));
    tab.cols.forEach((c) => hr.appendChild(el('th', null, c.h)));
    hr.appendChild(el('th', null, ''));
    head.appendChild(hr);
    const rows = tab.rows ? tab.rows(pe.draft) : pe.draft[tab.key];
    const q = pe.filter.trim().toLowerCase();
    const seen = {};
    rows.forEach((r) => { const k = String(r[tab.cols[0].f]).trim().toLowerCase(); seen[k] = (seen[k] || 0) + 1; });
    let shown = 0;
    rows.forEach((row, i) => {
      if (q && !tab.cols.some((c) => String(row[c.f] == null ? '' : row[c.f]).toLowerCase().includes(q))) return;
      shown++;
      const tr = document.createElement('tr');
      tr.appendChild(el('td', 'num', String(i + 1)));
      tab.cols.forEach((c, ci) => {
        if (c.ro) { tr.appendChild(el('td', 'ro', row[c.f])); return; }
        const td = el('td', 'cell ' + (c.c || ''));
        const input = document.createElement('input');
        input.type = 'text';
        input.spellcheck = false;
        input.autocomplete = 'off';
        input.setAttribute('aria-label', c.h);
        input.value = c.list ? (row[c.f] || []).join(', ') : row[c.f] == null ? '' : row[c.f];
        const mark = () => {
          const v = String(row[c.f] == null ? '' : row[c.f]).trim();
          const first = ci === 0 && !c.list;
          td.classList.toggle('is-invalid', !!((!c.list && c.f !== 'group' && c.f !== 'hint' && c.f !== 'help' && !v) || (first && seen[v.toLowerCase()] > 1) || (c.num && !/^\d+$/.test(v))));
        };
        input.addEventListener('input', () => {
          const v = input.value;
          if (c.list) { const parts = v.split(/[\s,]+/).filter(Boolean); if (parts.length) row[c.f] = parts; else delete row[c.f]; }
          else row[c.f] = c.num && /^\d+$/.test(v.trim()) ? Number(v.trim()) : v;
          mark();
          peChanged();
        });
        mark();
        td.appendChild(input);
        tr.appendChild(td);
      });
      const act = el('td', 'act');
      if (!tab.fixed) {
        const del = el('button', 'rowbtn', '✕');
        del.type = 'button';
        del.title = 'Remove this row';
        del.setAttribute('aria-label', 'Remove this row');
        del.addEventListener('click', () => { rows.splice(i, 1); renderEditor(); });
        act.appendChild(del);
      }
      tr.appendChild(act);
      body.appendChild(tr);
    });
    $('polEmpty').hidden = shown > 0;
    $('polEmptyText').textContent = q ? 'No rows match the filter.' : 'No rows.';
  }

  async function loadVersion(n) {
    const res = await api('/api/policy?version=' + n);
    if (!res.ok) { snack(res.data.message || 'Could not load that version.'); return; }
    const old = res.data.policy;
    // Which feeds exist cannot change, so the current feeds keep their place and take the old names.
    const feeds = pe.orig.feeds.map((f) => Object.assign(copy(f), (old.feeds || []).filter((o) => o.id === f.id).map((o) => {
      const part = { label: o.label, hint: o.hint || '' };
      if (o.exempt) part.exempt = o.exempt;
      part.override = o.override || [];
      // An optional list keeps its place; it takes the old name and help text.
      if (f.targets) part.targets = f.targets.map((t) => {
        const was = (o.targets || []).find((x) => x.id === t.id);
        return t.optional && was ? Object.assign(copy(t), { label: was.label, help: was.help || '' }) : copy(t);
      });
      return part;
    })[0] || {}));
    pe.draft = Object.assign(copy(pe.orig), copy(old), { feeds, version: pe.orig.version, updated_at: pe.orig.updated_at, updated_by: pe.orig.updated_by });
    if (!pe.orig.updated_at) { delete pe.draft.updated_at; delete pe.draft.updated_by; }
    pe.tab = 'protected';
    renderEditor();
    snack('Version ' + n + ' is in the editor. Save to make it the active policy.');
  }

  async function openPolicyEditor() {
    const res = await api('/api/policy');
    if (!res.ok) { snack(res.data.message || 'Could not load the policy.'); return; }
    if (!res.data.can_edit) { snack(res.data.why_not || 'Only an owner of the feed storage account can change the policy.'); return; }
    pe.orig = res.data.policy;
    pe.draft = copy(pe.orig);
    pe.history = res.data.history || [];
    pe.tab = 'protected'; pe.filter = ''; $('polFilter').value = '';
    renderEditor();
    if (!$('polDialog').open) $('polDialog').showModal();
  }

  async function savePolicy() {
    $('polError').hidden = true;
    $('polSave').disabled = true;
    const res = await api('/api/policy', { base_version: pe.orig.version, policy: pe.draft });
    if (!res.ok) {
      $('polError').textContent = res.data.message || 'Could not save the policy.';
      $('polError').hidden = false;
      peFooter();
      return;
    }
    pe.orig = res.data.policy;
    pe.draft = copy(pe.orig);
    pe.history = res.data.history || [];
    applyPolicy(copy(pe.orig));      // the version on the header button and the request form follow at once
    renderEditor();
    snack('Policy version ' + pe.orig.version + ' is active.');
    if (view === 'overview') loadOverview();
  }

  function closePolicyEditor() {
    if (peDirty() && !confirm('Close without saving? Your changes to the policy will be lost.')) return;
    $('polDialog').close();
  }

  /* ---------- Boot ---------- */
  async function init() {
    const status = $('policyStatus');
    let loaded;
    try {
      const res = await fetch('policy.json', { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      loaded = await res.json();
      validator = EDLValidate.createValidator(loaded);
    } catch (e) {
      status.classList.add('is-bad');
      $('policyStatusText').textContent = 'Policy failed to load';
      snack('Could not load the never-block policy; submissions are disabled.');
      return;
    }

    $('feed').addEventListener('change', onFeedChange);
    $('ttl').addEventListener('change', onTtlChange);
    $('ips').addEventListener('input', runValidation);
    $('overrideBox').addEventListener('change', () => {
      armedFor = $('overrideBox').checked ? $('feed').value + '|' + EDLValidate.tokenize($('ips').value).join(' ') : null;
      runValidation();
    });
    $('reason').addEventListener('input', updateSubmit);
    $('permConfirm').addEventListener('change', updateSubmit);
    $('stripBtn').addEventListener('click', stripRejected);
    $('clearBtn').addEventListener('click', clearAll);
    $('reviewBtn').addEventListener('click', review);
    $('dlgCancel').addEventListener('click', () => $('reviewDialog').close());
    $('dlgSubmit').addEventListener('click', submit);
    $('purgeBtn').addEventListener('click', () => $('purgeDialog').showModal());
    $('purgeCancel').addEventListener('click', () => $('purgeDialog').close());
    $('purgeSubmit').addEventListener('click', purge);

    $('logBtn').addEventListener('click', openLog);
    $('logRefresh').addEventListener('click', loadLog);
    $('logClose').addEventListener('click', () => $('logDialog').close());
    $('progressClose').addEventListener('click', () => $('progressDialog').close());

    $('aggBtn').addEventListener('click', () => openSources('aggDialog'));
    $('asnBtn').addEventListener('click', () => openSources('asnDialog'));
    ['aggDialog', 'asnDialog'].forEach((id) => $(id).addEventListener('close', closeSources));
    $('aggClose').addEventListener('click', () => $('aggDialog').close());
    $('asnClose').addEventListener('click', () => $('asnDialog').close());
    $('aggRefresh').addEventListener('click', loadSources);
    $('asnRefresh').addEventListener('click', loadSources);
    $('aggAdd').addEventListener('click', addImport);
    $('asnAdd').addEventListener('click', addAsn);
    $('aggUrl').addEventListener('keydown', (e) => { if (e.key === 'Enter') addImport(); });
    $('asnNumber').addEventListener('keydown', (e) => { if (e.key === 'Enter') addAsn(); });
    $('asnRebuild').addEventListener('click', async () => {
      if (await changeSources({ action: 'asn-refresh' }, 'asnError')) snack('Every ASN feed will be rebuilt from freshly downloaded registry files. ' + ((src.data && src.data.asn_wait) || ''));
    });
    $('asnTimeSave').addEventListener('click', async () => {
      if (await changeSources({ action: 'asn-time', time: $('asnTime').value }, 'asnError')) snack('ASN feeds are rebuilt daily at ' + $('asnTime').value + '.');
    });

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
    document.querySelectorAll('.btn--nav').forEach((b) => b.addEventListener('click', () => showView(b.dataset.view)));
    window.addEventListener('hashchange', () => showView(location.hash.slice(1)));
    document.addEventListener('visibilitychange', () => { if (document.hidden) stopOverview(); else if (view === 'overview') startOverview(); });
    $('ovPause').addEventListener('click', togglePause);

    $('policyStatus').addEventListener('click', openPolicyEditor);
    $('polEditBtn').addEventListener('click', openPolicyEditor);
    $('polClose').addEventListener('click', closePolicyEditor);
    $('polDialog').addEventListener('cancel', (e) => { if (peDirty()) { e.preventDefault(); closePolicyEditor(); } });
    $('polSave').addEventListener('click', savePolicy);
    $('polDiscard').addEventListener('click', () => { pe.draft = copy(pe.orig); renderEditor(); });
    $('polFilter').addEventListener('input', (e) => { pe.filter = e.target.value; renderEditor(); });
    $('polAdd').addEventListener('click', () => {
      const tab = PTABS.find((t) => t.id === pe.tab);
      pe.filter = ''; $('polFilter').value = '';
      pe.draft[tab.key].push(tab.blank());
      renderEditor();
      const input = $('polBody').querySelector('tr:last-child input');
      if (input) { input.scrollIntoView({ block: 'nearest' }); input.focus(); }
    });
    const num = (id, set) => $(id).addEventListener('input', () => { const v = $(id).value.trim(); set(/^\d+$/.test(v) ? Number(v) : v); peChanged(); });
    num('polV4', (v) => { pe.draft.min_prefix.v4 = v; });
    num('polV6', (v) => { pe.draft.min_prefix.v6 = v; });
    num('polMax', (v) => { pe.draft.max_entries = v; });
    num('polReason', (v) => { pe.draft.max_reason_length = v; });
    $('polDefault').addEventListener('change', () => { pe.draft.default_ttl_hours = Number($('polDefault').value); peChanged(); });
    $('polV6On').addEventListener('change', () => { pe.draft.allow_ipv6 = $('polV6On').checked; peChanged(); });

    applyPolicy(loaded);
    loadMe();
    showView(location.hash.slice(1) || 'overview');
  }

  init();
})();
