"""What this Function App instance is doing right now, for the overview page.

In Azure each instance of the app has its own copy of this, and an instance that is
scaled away takes its copy with it: the overview shows a recent sample, not a log.
Feed blobs are served by storage, not by this app, so fetches by firewalls never
pass through here.

Everything here lives in memory and is gone when the server restarts: the last few
hundred HTTP requests, who has been seen recently, and request counts in five-second
buckets. It is sized to cost next to nothing: one short tuple per request in a
fixed-length queue, and a few small dictionaries that are trimmed as they grow.

The only thing that outlives a restart is the per-feed fetch count, which
edl/metrics.py collects from here and stores with the feed metrics.
"""
import collections
import threading
import time

MAX_RECENT = 250          # requests kept for the live view
MAX_CLIENTS = 512         # addresses and users remembered per kind
BUCKET = 5                # seconds per rate bucket
RATE_WINDOW = 300         # seconds of rate history kept
QUIET = ("/api/live", "/api/overview")   # the overview page's own polling is not shown

started = time.time()
_lock = threading.Lock()
_recent = collections.deque(maxlen=MAX_RECENT)
_seq = 0
_totals = collections.Counter()                       # listener -> requests since start
_buckets = {}                                         # int(time / BUCKET) -> requests
_seen = {"console": {}, "feeds": {}, "users": {}}     # address or user -> last seen
_feeds = {}                                           # feed file -> [fetches since start, last time, last client]
_unsaved = collections.Counter()                      # feed file -> fetches not yet stored


def _clean(text, limit):
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in str(text or ""))[:limit]


def _remember(kind, key, now):
    seen = _seen[kind]
    seen[key] = now
    if len(seen) > MAX_CLIENTS:      # drop the half not seen for longest
        for k, _ in sorted(seen.items(), key=lambda kv: kv[1])[:MAX_CLIENTS // 2]:
            del seen[k]


def record(listener, client, method, path, status, ms, user="", feed=None):
    """Note one finished request. listener is "console" or "feeds"."""
    global _seq
    if path in QUIET:
        return
    now = time.time()
    client = _clean(client, 64)
    with _lock:
        _seq += 1
        _recent.append((_seq, round(now, 3), listener, client, _clean(method, 8), _clean(path, 120),
                        int(status), int(ms), _clean(user, 80)))
        _totals[listener] += 1
        bucket = int(now) // BUCKET
        _buckets[bucket] = _buckets.get(bucket, 0) + 1
        if len(_buckets) > RATE_WINDOW // BUCKET + 2:
            for b in [b for b in _buckets if b < bucket - RATE_WINDOW // BUCKET]:
                del _buckets[b]
        _remember(listener, client, now)
        if user:
            _remember("users", _clean(user, 80), now)
        if feed and 200 <= int(status) < 300:
            f = _feeds.setdefault(feed, [0, 0, ""])
            f[0], f[1], f[2] = f[0] + 1, now, client
            _unsaved[feed] += 1


def _since(kind, seconds, now):
    return {k: t for k, t in _seen[kind].items() if now - t <= seconds}


def snapshot(since=0, limit=100):
    """Requests newer than sequence number `since` (newest last), and the counters."""
    now = time.time()
    with _lock:
        rows = [r for r in _recent if r[0] > since][-limit:]
        bucket = int(now) // BUCKET
        n = RATE_WINDOW // BUCKET
        rate = [_buckets.get(b, 0) for b in range(bucket - n + 1, bucket + 1)]
        users = _since("users", 900, now)
        out = {
            "seq": _seq,
            "recent": [{"seq": r[0], "at": r[1], "listener": r[2], "client": r[3], "method": r[4], "path": r[5],
                        "status": r[6], "ms": r[7], "user": r[8]} for r in rows],
            "totals": {"console": _totals["console"], "feeds": _totals["feeds"]},
            "per_minute": sum(rate[-60 // BUCKET:]),
            "rate": rate,
            "console_clients": len(_since("console", 300, now)),
            "feed_clients": len(_since("feeds", 3600, now)),
            "users": [{"user": u, "last_seen": round(t, 0)} for u, t in sorted(users.items(), key=lambda kv: -kv[1])][:50],
        }
    return out


def feed_fetches():
    """{feed file: {"count", "last", "client"}} since the server started."""
    with _lock:
        return {k: {"count": v[0], "last": v[1], "client": v[2]} for k, v in _feeds.items()}


def take_unsaved():
    """Fetch counts not stored yet; the caller stores them. Clears them here."""
    with _lock:
        out = dict(_unsaved)
        _unsaved.clear()
    return out


def peek_unsaved():
    with _lock:
        return dict(_unsaved)
