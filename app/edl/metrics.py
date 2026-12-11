"""Feed statistics for the overview page, and the stored feed metrics.

feed_stats() describes every feed file as it is now: how many entries, how many are
waiting to expire, when the next one goes. sample() stores each feed's entry count
every 15 minutes (a week is kept) and adds up how often each feed has been fetched,
so the overview can draw a trend that survives a restart. Session and request
figures are not stored; they come from edl/live.py.
"""
import datetime as dt
import json
import threading
import time

from . import core, live, sources

SAMPLE_SECONDS = 15 * 60
MAX_SAMPLES = 7 * 24 * 4          # one week
TREND_POINTS = 56                 # points sent to the page per feed
_last_sample = 0.0
_sample_lock = threading.Lock()


def _when(text):
    try:
        return dt.datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None


def _describe(rows, now):
    """Counts for one feed file from its rows (see core.build_state)."""
    soon = now + dt.timedelta(hours=24)
    future = sorted(w for w in (_when(r.get("expires_at")) for r in rows) if w and w > now)
    expired = sum(1 for r in rows if (_when(r.get("expires_at")) or soon) <= now)
    return {"entries": len(rows), "pending": len(future), "expiring_24h": sum(1 for w in future if w <= soon),
            "expired": expired, "next_expiry": future[0].isoformat() if future else None,
            "untracked": sum(1 for r in rows if not r.get("tracked"))}


def feed_stats(store, policy):
    """One record per feed file: the console's own feeds, then imported and ASN feeds."""
    now = dt.datetime.now(dt.timezone.utc)
    state = core.build_state(store, policy)["feeds"]
    out = []
    for feed in policy.data["feeds"]:
        rows = state.get(feed["id"], [])
        targets = feed.get("targets") or [None]
        for t in targets:
            folder, name = core.feed_location(feed["id"], t["id"] if t else None)
            mine = [r for r in rows if t["id"] in r.get("directions", [])] if t else rows
            out.append({"file": name, "kind": "console", "label": feed["label"] + (f" · {t['label']}" if t else ""),
                        "expires": bool(feed.get("ttl")), "updated": _modified(store, folder, name), "error": "",
                        **_describe(mine, now)})
    listing = sources.listing(store)
    for kind, items in (("imported", listing["imports"]), ("asn", listing["asns"])):
        for i in items:
            label = i.get("label") or (i["url"] if kind == "imported" else f"AS{i['asn']}")
            out.append({"file": i["file"], "kind": kind, "label": label, "expires": False, "updated": i.get("last_ok"),
                        "error": i.get("error", ""), "entries": i.get("count", 0), "pending": 0, "expiring_24h": 0,
                        "expired": 0, "next_expiry": None, "untracked": 0})
    return out


def _modified(store, folder, name):
    try:
        return store.modified(folder, name)
    except Exception:
        return None


def _load(store):
    try:
        data = json.loads(store.read(core.METRICS_DIR, core.METRICS_FILE)[0] or "{}")
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("samples", [])
    data.setdefault("fetches", {})
    return data


def sample(store, policy, force=False):
    """Store the current entry counts if the last sample is 15 minutes old. Called
    from the five-minute timer trigger; cheap to call often."""
    global _last_sample
    now = time.time()
    with _sample_lock:
        if not force and now - _last_sample < SAMPLE_SECONDS:
            return False
        counts = {f["file"]: f["entries"] for f in feed_stats(store, policy)}
        fetched = live.take_unsaved()

        def fn(text):
            try:
                data = json.loads(text or "{}")
            except ValueError:
                data = {}
            samples = data.get("samples", []) if isinstance(data, dict) else []
            fetches = data.get("fetches", {}) if isinstance(data, dict) else {}
            if not force and samples and now - samples[-1][0] < SAMPLE_SECONDS - 30:
                counts_new = samples          # another process sampled recently; only add the fetch counts
            else:
                counts_new = (samples + [[int(now), counts]])[-MAX_SAMPLES:]
            for name, n in fetched.items():
                fetches[name] = fetches.get(name, 0) + n
            return json.dumps({"samples": counts_new, "fetches": fetches}, separators=(",", ":")) + "\n", None
        core.update_file(store, core.METRICS_DIR, core.METRICS_FILE, fn, "application/json", False)
        _last_sample = now
        return True


def trends(store):
    """({file: [counts, oldest first]}, {file: stored fetch count}, span in hours)."""
    data = _load(store)
    samples = data["samples"]
    step = max(1, len(samples) // TREND_POINTS)
    picked = samples[::-1][::step][::-1]          # always ends on the newest sample
    names = {n for _, counts in picked for n in counts}
    span = round((picked[-1][0] - picked[0][0]) / 3600, 1) if len(picked) > 1 else 0
    return {n: [counts.get(n) for _, counts in picked] for n in names}, data["fetches"], span


def overview(store, policy):
    """Feeds, totals and trends. Server and session details are added by the API."""
    feeds = feed_stats(store, policy)
    trend, stored, span = trends(store)
    since_start, unsaved = live.feed_fetches(), live.peek_unsaved()
    for f in feeds:
        seen = since_start.get(f["file"], {})
        f["trend"] = trend.get(f["file"], [])
        f["fetches"] = stored.get(f["file"], 0) + unsaved.get(f["file"], 0)
        f["last_fetch"] = seen.get("last")
        f["last_client"] = seen.get("client", "")
    totals = {k: sum(f[k] for f in feeds) for k in ("entries", "pending", "expiring_24h", "expired")}
    totals["feeds"] = len(feeds)
    totals["problems"] = sum(1 for f in feeds if f["error"])
    return {"feeds": feeds, "totals": totals, "trend_hours": span}
