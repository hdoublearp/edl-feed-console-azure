/* IP / CIDR validation against the never-block policy.
 * Mirrors app/edl/core.py, which is the authoritative check. Both are
 * exercised against tests/vectors.json. Works in the browser and in Node. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.EDLValidate = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  function parseV4(s) {
    const parts = s.split('.');
    if (parts.length !== 4) return null;
    let n = 0n;
    for (const p of parts) {
      if (!/^(0|[1-9]\d{0,2})$/.test(p)) return null;
      const v = Number(p);
      if (v > 255) return null;
      n = (n << 8n) | BigInt(v);
    }
    return n;
  }

  function parseV6(s) {
    if (!/^[0-9a-f:]+$/.test(s)) return null;
    let groups;
    const dc = s.indexOf('::');
    if (dc !== -1) {
      if (s.indexOf('::', dc + 1) !== -1) return null;
      const head = s.slice(0, dc) ? s.slice(0, dc).split(':') : [];
      const tail = s.slice(dc + 2) ? s.slice(dc + 2).split(':') : [];
      if (head.length + tail.length > 7) return null;
      groups = head.concat(new Array(8 - head.length - tail.length).fill('0'), tail);
    } else {
      groups = s.split(':');
      if (groups.length !== 8) return null;
    }
    let n = 0n;
    for (const g of groups) {
      if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
      n = (n << 16n) | BigInt(parseInt(g, 16));
    }
    return n;
  }

  function formatV4(n) {
    return [24n, 16n, 8n, 0n].map((sh) => String((n >> sh) & 255n)).join('.');
  }

  // RFC 5952: lowercase, no leading zeros, compress the longest run (>= 2) of zero groups.
  function formatV6(n) {
    const g = [];
    for (let i = 7; i >= 0; i--) g.push(Number((n >> BigInt(i * 16)) & 0xffffn));
    let best = -1, bestLen = 0, cur = -1, curLen = 0;
    for (let i = 0; i < 8; i++) {
      if (g[i] === 0) {
        if (cur === -1) { cur = i; curLen = 0; }
        curLen++;
        if (curLen > bestLen) { best = cur; bestLen = curLen; }
      } else cur = -1;
    }
    const hex = g.map((x) => x.toString(16));
    if (bestLen < 2) return hex.join(':');
    return hex.slice(0, best).join(':') + '::' + hex.slice(best + bestLen).join(':');
  }

  function parseNet(s) {
    const slash = s.indexOf('/');
    const addrS = slash === -1 ? s : s.slice(0, slash);
    const pfxS = slash === -1 ? null : s.slice(slash + 1);
    if (pfxS !== null && !/^(0|[1-9]\d{0,2})$/.test(pfxS)) return null;
    const v6 = addrS.includes(':');
    if (v6 && addrS.includes('.')) return null;
    const addr = v6 ? parseV6(addrS) : parseV4(addrS);
    if (addr === null) return null;
    const bits = v6 ? 128 : 32;
    const prefix = pfxS === null ? bits : Number(pfxS);
    if (prefix > bits) return null;
    return { v: v6 ? 6 : 4, addr, prefix, bits };
  }

  function overlaps(a, b) {
    if (a.v !== b.v) return false;
    const shift = BigInt(a.bits - Math.min(a.prefix, b.prefix));
    return a.addr >> shift === b.addr >> shift;
  }

  function createValidator(policy) {
    const protectedNets = policy.protected.map((p) => {
      const net = parseNet(p.cidr.toLowerCase());
      if (!net) throw new Error('Bad protected CIDR in policy: ' + p.cidr);
      return { net, label: p.label, cidr: p.cidr };
    });

    const canon = (c) => { const n = parseNet(String(c).toLowerCase()); return n ? n.v + ':' + n.addr + '/' + n.prefix : c; };
    protectedNets.forEach((p) => { p.key = canon(p.cidr); });
    const exemptByFeed = {};
    const overrideByFeed = {};
    (policy.feeds || []).forEach((f) => {
      exemptByFeed[f.id] = new Set((f.exempt || []).map(canon));
      overrideByFeed[f.id] = new Set((f.override || []).map(canon));
    });

    // feedId selects which protected ranges do not apply (e.g. the organization's own ranges for isolation).
    // override: the request asks for its one-time exception, so the ranges the feed lists
    // under `override` do not apply either. The result names the range that was overridden.
    function validate(raw, feedId, override) {
      const exempt = exemptByFeed[feedId] || new Set();
      const over = override ? overrideByFeed[feedId] || new Set() : new Set();
      let used = null;
      const s = String(raw).trim().toLowerCase();
      const fail = (code, message) => ({ ok: false, input: raw, code, message });
      if (!s || s.length > 64 || !/^[0-9a-f.:/]+$/.test(s)) return fail('syntax', 'Not an IP address or CIDR');
      const net = parseNet(s);
      if (!net) return fail('syntax', 'Not a valid IP address or CIDR');
      if (net.v === 6 && !policy.allow_ipv6) return fail('ipv6_disabled', 'IPv6 entries are not enabled');
      const hostBits = BigInt(net.bits - net.prefix);
      if (((net.addr >> hostBits) << hostBits) !== net.addr) {
        const fixed = (net.addr >> hostBits) << hostBits;
        return fail('hostbits', 'Host bits set; did you mean ' +
          (net.v === 6 ? formatV6(fixed) : formatV4(fixed)) + '/' + net.prefix + '?');
      }
      const min = net.v === 6 ? policy.min_prefix.v6 : policy.min_prefix.v4;
      if (net.prefix < min) return fail('too_broad', 'Range too broad; /' + min + ' is the widest allowed');
      for (const p of protectedNets) {
        if (exempt.has(p.key)) continue;
        if (over.has(p.key)) { if (!used && overlaps(net, p.net)) used = p; continue; }
        // match names the policy entry that was hit, so the page can point at it.
        if (overlaps(net, p.net)) return Object.assign(fail('protected', 'Protected: ' + p.label), { match: p.cidr });
      }
      const base = net.v === 6 ? formatV6(net.addr) : formatV4(net.addr);
      const out = { ok: true, input: raw, value: net.prefix === net.bits ? base : base + '/' + net.prefix };
      if (used) { out.overridden = used.cidr; out.overriddenLabel = used.label; }
      return out;
    }

    return { validate };
  }

  // Split pasted text into candidate entries, undoing common defanging.
  function tokenize(text) {
    return String(text)
      .replace(/\[\.\]|\(\.\)|\{\.\}|\[dot\]/gi, '.')
      .replace(/\[:\]/g, ':')
      .split(/[\s,;|]+/)
      .map((t) => t.replace(/^["'<]+|["'>]+$/g, ''))
      .filter(Boolean);
  }

  return { createValidator, tokenize };
});
