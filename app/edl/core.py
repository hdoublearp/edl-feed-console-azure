"""EDL feed core: validation, feed blobs, ledger, expiry.

Everything that decides what may enter a feed lives here and is shared by the HTTP API
(edl/api.py) and the hourly timer. Request bodies are untrusted input.

This is the authoritative validator. web/validate.js mirrors it for instant feedback in
the browser; both are tested against tests/vectors.json.
"""
import datetime as dt
import hashlib
import ipaddress
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = APP_ROOT / "policy.json"
ACCESS_PATH = APP_ROOT / "access.json"
log = logging.getLogger("edl")
# Where the console keeps what it adds to storage beyond the feeds and the ledger. All of
# it is in the ledger container, except imported and ASN feed blobs, which go in the feed
# container under flat names so the firewall fetches them like any other feed.
POLICY_FILE, POLICY_HISTORY = "policy/policy.json", "policy/history/"   # edl/policy_edit.py
SOURCE_CONFIG = "sources/sources.json"                                  # edl/sources.py
METRICS_FILE = "metrics/feeds.json"                                     # edl/metrics.py
POLICY_CACHE_SECONDS = 15
MAX_BODY = 60_000
MAX_EDIT_OPS = 300
V4_RE = re.compile(r"(0|[1-9]\d{0,2})(\.(0|[1-9]\d{0,2})){3}")
PREFIX_RE = re.compile(r"0|[1-9]\d{0,2}")


# --------------------------------------------------------------------------- validation

_shipped_feeds = None


def inherit_feed_options(data):
    """A policy saved from the policy editor keeps the feeds as they were when it was
    saved. What the shipped policy gained later is taken from there: `permanent_option`
    and `override` for feeds that do not say, optional targets a feed lacks, and whole
    feeds that are missing. A new feed's exemptions are copied from the saved feed that had the same
    exemptions in the shipped policy (Perimeter follows Isolation), and never name a
    range that is not on this policy's never-block list."""
    global _shipped_feeds
    if _shipped_feeds is None:
        try:
            _shipped_feeds = json.loads(POLICY_PATH.read_text())["feeds"]
        except Exception:
            _shipped_feeds = []
    feeds = data.get("feeds")
    if not isinstance(feeds, list):
        return
    mine = {f.get("id"): f for f in feeds if isinstance(f, dict)}
    listed = {p.get("cidr") for p in data.get("protected", []) if isinstance(p, dict)}
    for shipped in _shipped_feeds:
        feed = mine.get(shipped["id"])
        if feed is None:
            feed = json.loads(json.dumps(shipped))
            if shipped.get("exempt"):
                like = next((mine[o["id"]] for o in _shipped_feeds if o["id"] in mine and o is not shipped
                             and sorted(o.get("exempt", [])) == sorted(shipped["exempt"])), None)
                exempt = [c for c in (like.get("exempt", []) if like else shipped["exempt"]) if c in listed]
                if exempt:
                    feed["exempt"] = exempt
                else:
                    feed.pop("exempt", None)
            feeds.append(feed)
            continue
        if "permanent_option" not in feed and shipped.get("permanent_option"):
            feed["permanent_option"] = True
        if "override" not in feed and shipped.get("override"):      # saved policies keep the key, even empty
            feed["override"] = [c for c in shipped["override"] if c in listed]
        if isinstance(feed.get("targets"), list):
            have = {t.get("id") for t in feed["targets"] if isinstance(t, dict)}
            feed["targets"] += [dict(t) for t in shipped.get("targets", []) if t.get("optional") and t["id"] not in have]


class Policy:
    def __init__(self, data):
        self.data = data
        inherit_feed_options(data)
        self.protected = [(ipaddress.ip_network(p["cidr"]), p["label"]) for p in data["protected"]]
        self.feeds = {f["id"]: f for f in data["feeds"]}
        # Per feed: protected ranges that do not apply to it (e.g. the organization's own ranges for isolation).
        self.exempt = {f["id"]: {ipaddress.ip_network(c) for c in f.get("exempt", [])} for f in data["feeds"]}
        # Per feed: protected ranges one request may override, when it says so (Isolation: private ranges).
        self.override = {f["id"]: {ipaddress.ip_network(c) for c in f.get("override", [])} for f in data["feeds"]}
        self.ttls = {t["hours"]: t["label"] for t in data["ttl_hours"]}

    _cached = (0.0, None)

    @classmethod
    def load(cls, fresh=False):
        """The policy saved from the console's policy editor if there is one, else the
        packaged policy.json. In Azure the saved policy is a blob, so it is re-read at
        most every 15 seconds per instance; saving always reads it fresh."""
        cache = not os.environ.get("EDL_LOCAL_DIR")
        at, policy = cls._cached
        if cache and not fresh and policy is not None and time.time() - at < POLICY_CACHE_SECONDS:
            return policy
        policy = None
        try:
            # No storage configured (a bare import, the validator tests): only the packaged policy exists.
            configured = os.environ.get("EDL_LOCAL_DIR") or os.environ.get("EDL_STORAGE_ACCOUNT")
            text = get_store().read(ledger_location()[0], POLICY_FILE)[0] if configured else None
            if text:
                policy = cls(json.loads(text))
        except Exception:
            log.exception("The saved policy could not be read; using the packaged policy.json.")
        if policy is None:
            policy = cls(json.loads(POLICY_PATH.read_text()))
        if cache:
            cls._cached = (time.time(), policy)
        return policy

    @classmethod
    def forget(cls):
        cls._cached = (0.0, None)

    def validate(self, raw, feed_id=None, override=False):
        """Return (True, canonical_value) or (False, code, message). With `override`, the
        ranges the feed lists under `override` do not apply either: a one-time exception
        that a request has to ask for."""
        exempt = self.exempt.get(feed_id, ())
        if override:
            exempt = set(exempt) | self.override.get(feed_id, set())
        if not isinstance(raw, str):
            return (False, "syntax", "Not an IP address or CIDR")
        s = raw.strip().lower()
        if not s or len(s) > 64 or not re.fullmatch(r"[0-9a-f.:/]+", s):
            return (False, "syntax", "Not an IP address or CIDR")
        addr_s, sep, pfx_s = s.partition("/")
        bad = (False, "syntax", "Not a valid IP address or CIDR")
        if sep and not PREFIX_RE.fullmatch(pfx_s):
            return bad
        if ":" in addr_s:
            if "." in addr_s:
                return bad
        elif not V4_RE.fullmatch(addr_s):
            return bad
        try:
            addr = ipaddress.ip_address(addr_s)
        except ValueError:
            return bad
        bits = addr.max_prefixlen
        prefix = int(pfx_s) if sep else bits
        if prefix > bits:
            return bad
        if addr.version == 6 and not self.data.get("allow_ipv6", False):
            return (False, "ipv6_disabled", "IPv6 entries are not enabled")
        try:
            net = ipaddress.ip_network(f"{addr}/{prefix}", strict=True)
        except ValueError:
            fixed = ipaddress.ip_network(f"{addr}/{prefix}", strict=False)
            return (False, "hostbits", f"Host bits set; did you mean {fixed}?")
        minimum = self.data["min_prefix"]["v6" if addr.version == 6 else "v4"]
        if prefix < minimum:
            return (False, "too_broad", f"Range too broad; /{minimum} is the widest allowed")
        for pnet, label in self.protected:
            if pnet in exempt:
                continue
            if pnet.version == net.version and pnet.overlaps(net):
                return (False, "protected", f"Protected: {label}")
        return (True, str(net.network_address) if prefix == bits else str(net))


def canon_line(line):
    """Canonical form of an existing feed line, for duplicate detection and removal."""
    token = line.split("#", 1)[0].strip().split()
    if not token:
        return None
    try:
        net = ipaddress.ip_network(token[0], strict=False)
    except ValueError:
        return token[0].lower()
    return str(net.network_address) if net.prefixlen == net.max_prefixlen else str(net)


def feed_add(text, values):
    lines = text.splitlines()
    present = {canon_line(l) for l in lines}
    added = [v for v in values if v not in present]
    already = [v for v in values if v in present]
    if not added:
        return text, added, already
    return "\n".join(lines + added) + "\n", added, already


def feed_remove(text, values):
    drop = set(values)
    lines = text.splitlines()
    kept = [l for l in lines if canon_line(l) not in drop]
    removed = sorted(drop & {canon_line(l) for l in lines})
    if not removed:
        return text, removed
    return ("\n".join(kept) + "\n") if kept else "", removed


# --------------------------------------------------------------------------- storage

class Conflict(Exception):
    pass


class AzureStore:
    """Blob access through the Function App's managed identity (no keys, no SAS)."""

    def __init__(self):
        from azure.identity import ManagedIdentityCredential
        from azure.storage.blob import BlobServiceClient
        account = os.environ["EDL_STORAGE_ACCOUNT"]
        client_id = os.environ.get("AZURE_CLIENT_ID")
        self.credential = ManagedIdentityCredential(client_id=client_id) if client_id else ManagedIdentityCredential()
        self.svc = BlobServiceClient(f"https://{account}.blob.core.windows.net", credential=self.credential)

    def read(self, container, name):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            dl = self.svc.get_blob_client(container, name).download_blob()
        except ResourceNotFoundError:
            return None, None
        return dl.readall().decode("utf-8"), dl.properties.etag

    def write(self, container, name, text, etag, content_type="text/plain; charset=utf-8"):
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceExistsError, ResourceModifiedError
        from azure.storage.blob import ContentSettings
        kwargs = {"content_settings": ContentSettings(content_type=content_type)}
        if etag is None:
            kwargs["overwrite"] = False
        else:
            kwargs.update(overwrite=True, etag=etag, match_condition=MatchConditions.IfNotModified)
        try:
            self.svc.get_blob_client(container, name).upload_blob(text.encode("utf-8"), **kwargs)
        except (ResourceExistsError, ResourceModifiedError) as e:
            raise Conflict() from e

    def list(self, container, prefix):
        return sorted(b.name for b in self.svc.get_container_client(container).list_blobs(name_starts_with=prefix))

    def delete(self, container, name):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            self.svc.get_blob_client(container, name).delete_blob(delete_snapshots="include")
        except ResourceNotFoundError:
            pass

    def modified(self, container, name):
        """When the blob last changed (ISO, UTC), or None if it does not exist."""
        from azure.core.exceptions import ResourceNotFoundError
        try:
            when = self.svc.get_blob_client(container, name).get_blob_properties().last_modified
        except ResourceNotFoundError:
            return None
        return when.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat()


class LocalStore:
    """Directory-backed store for tests (EDL_LOCAL_DIR)."""

    def __init__(self, root):
        self.root = Path(root)

    def read(self, container, name):
        p = self.root / container / name
        if not p.exists():
            return None, None
        data = p.read_text()
        return data, hashlib.sha1(data.encode()).hexdigest()

    def write(self, container, name, text, etag, content_type="text/plain; charset=utf-8"):
        if self.read(container, name)[1] != etag:
            raise Conflict()
        p = self.root / container / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    def list(self, container, prefix):
        base = self.root / container
        if not base.exists():
            return []
        return sorted(str(f.relative_to(base)) for f in base.rglob("*") if f.is_file()
                      and str(f.relative_to(base)).startswith(prefix))


    def delete(self, container, name):
        p = self.root / container / name
        if p.is_file():
            p.unlink()

    def modified(self, container, name):
        p = self.root / container / name
        if not p.is_file():
            return None
        return dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc).replace(microsecond=0).isoformat()


_store = None


def get_store():
    """One store per worker process; the SDK client is safe to reuse."""
    global _store
    local = os.environ.get("EDL_LOCAL_DIR")
    if local:
        return LocalStore(local)
    if _store is None:
        _store = AzureStore()
    return _store



def update_blob(store, container, name, fn, content_type, must_exist):
    """Read-modify-write guarded by the blob ETag, so concurrent runs never lose entries.

    A blob that does not exist is treated as empty and created by the first write.
    must_exist marks the feeds that used to have to be created by hand (Temporary and
    Permanent): those are now created here, empty if need be, so that the firewall gets
    a list from the moment the feed is first used."""
    for _ in range(8):
        text, etag = store.read(container, name)
        missing = text is None
        if missing:
            text = ""
        new_text, result = fn(text)
        if new_text == text and not (missing and must_exist):
            return result
        try:
            store.write(container, name, new_text, etag, content_type)
            if missing:
                log.info("Created %s/%s.", container, name)
            return result
        except Conflict:
            continue
    raise RuntimeError(f"Could not update {container}/{name}: too many concurrent writers.")


def ensure_feed_blobs(store, policy):
    """Create, empty, every feed blob that does not exist yet. Existing blobs are never
    touched. Returns the names created. Called by the timers and the health check, so a
    fresh deployment serves empty lists before anyone has made a request."""
    created = []
    for feed in policy.data["feeds"]:
        for target in [t["id"] for t in feed.get("targets", [])] or [None]:
            container, name = feed_location(feed["id"], target)
            if store.read(container, name)[0] is None:
                try:
                    store.write(container, name, "", None, "text/plain; charset=utf-8")
                except Conflict:      # another instance created it in the meantime
                    continue
                log.info("Created empty feed blob %s/%s.", container, name)
                created.append(name)
    return created


update_file = update_blob     # the name the modules shared with the local edition use


def cache_dir():
    """Scratch space on the instance's own disk for downloads that can be fetched again
    (the registry files ASN feeds are built from). Not shared between instances."""
    p = Path(os.environ.get("EDL_CACHE_DIR") or Path(tempfile.gettempdir()) / "edl-cache")
    p.mkdir(parents=True, exist_ok=True)
    return p


def __getattr__(name):
    """Container names come from app settings, so the locations the shared modules ask
    for are worked out when they are used, not when this module is imported."""
    if name in ("POLICY_DIR", "METRICS_DIR"):
        return ledger_location()[0]
    if name == "SOURCE_DIRS":
        feeds = os.environ["EDL_CONTAINER"]
        return {"import": feeds, "asn": feeds, "config": ledger_location()[0]}
    raise AttributeError(name)


FEED_BLOB_DEFAULTS = {"PERIMETER": "perimeter.txt", "ISOLATION_APPEXCEPTION": "appexception.txt"}


def feed_location(feed_id, target=None):
    key = f"EDL_BLOB_{feed_id.upper()}" + (f"_{target.upper()}" if target else "")
    # Feeds added after a deployment was set up have a default name, so an existing
    # deployment works without a new setting. An unset or empty setting means the default.
    name = os.environ.get(key) or FEED_BLOB_DEFAULTS.get(key[len("EDL_BLOB_"):])
    if not name:
        raise KeyError(key)
    return os.environ["EDL_CONTAINER"], name


def sync_targets(store, feed, ips):
    """A feed with targets (Isolation: inbound / outbound) has no blob of its own; each request
    names the target blobs its entries go to. Bring those blobs in line with the ledger for
    these indicators: present where an active entry asks for that target, absent otherwise.
    Returns {target: [indicators now listed there]}."""
    targets = [t["id"] for t in feed.get("targets", [])]
    ips = sorted(set(ips))
    if not targets or not ips:
        return {t: [] for t in targets}
    now = dt.datetime.now(dt.timezone.utc)

    def wanted(ledger):
        out = {t: set() for t in targets}
        for e in ledger["entries"]:
            if e["feed"] != feed["id"] or e.get("removed_at") or e["ip"] not in ips:
                continue
            if e.get("expires_at") and dt.datetime.fromisoformat(e["expires_at"]) <= now:
                continue
            for t in e.get("directions") or []:
                if t in out:
                    out[t].add(e["ip"])
        return out
    want = update_ledger(store, wanted)
    for t in targets:
        def change(text, t=t):
            text, _ = feed_remove(text, [ip for ip in ips if ip not in want[t]])
            text, _, _ = feed_add(text, [ip for ip in ips if ip in want[t]])
            return text, None
        update_blob(store, *feed_location(feed["id"], t), change, "text/plain; charset=utf-8", must_exist=False)
    return {t: sorted(want[t]) for t in targets}


def target_members(store, feed):
    """{target: set of indicators in that target's blob}, in target order."""
    out = {}
    for t in feed.get("targets", []):
        text, _ = store.read(*feed_location(feed["id"], t["id"]))
        out[t["id"]] = [ip for ip in dict.fromkeys(canon_line(l) for l in (text or "").splitlines()) if ip]
    return out


def ledger_location():
    return (os.environ.get("EDL_LEDGER_CONTAINER") or os.environ["EDL_CONTAINER"],
            os.environ.get("EDL_LEDGER_BLOB") or "edl-ledger.json")


def update_ledger(store, fn):
    def wrapped(text):
        ledger = json.loads(text) if text.strip() else {"version": 1, "entries": []}
        result = fn(ledger)
        return json.dumps(ledger, indent=1) + "\n", result
    container, name = ledger_location()
    return update_blob(store, container, name, wrapped, "application/json", must_exist=False)


# --------------------------------------------------------------------------- request handling

class Rejected(Exception):
    """A request that must not be applied. label is "rejected" (bad content) or "denied" (not allowed)."""

    def __init__(self, label, message):
        super().__init__(message)
        self.label, self.message = label, message


def parse_request(req, policy):
    """Validate a request object from the console. Returns the checked request or raises Rejected."""
    if not isinstance(req, dict) or req.get("v") != 1:
        raise Rejected("rejected", "Unsupported request format.")
    if req.get("action") == "purge":
        return {"action": "purge"}

    feed = policy.feeds.get(req.get("feed")) if isinstance(req.get("feed"), str) else None
    if not feed:
        raise Rejected("rejected", "Unknown feed.")
    if req.get("action") == "edit":
        return parse_edit(req, feed, policy)
    ttl = req.get("ttl_hours")
    if feed["ttl"]:
        # An expiring feed can offer "permanent" as one more duration (Isolation does):
        # the request then says so with an explicit null, and the entry never expires.
        permanent = feed.get("permanent_option") and "ttl_hours" in req and ttl is None
        if not permanent and (isinstance(ttl, bool) or not isinstance(ttl, int) or ttl not in policy.ttls):
            raise Rejected("rejected", "Block duration is not one of the allowed values.")
    else:
        ttl = None

    def text(key, limit, required=False):
        v = req.get(key, "")
        if not isinstance(v, str) or len(v) > limit or (required and not v.strip()):
            raise Rejected("rejected", f"Field `{key}` is missing or too long.")
        return " ".join(v.split())

    def choice(key, options):
        v = req.get(key)
        if v not in {o["id"] for o in options}:
            raise Rejected("rejected", f"Field `{key}` is not one of the allowed values.")
        return v

    entries = req.get("entries")
    limit = policy.data["max_entries"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= limit:
        raise Rejected("rejected", f"A request must carry between 1 and {limit} entries.")

    # A one-time policy override: the request asks for it, the feed's policy names the
    # never-block ranges it covers, and it is used only for entries that need it.
    override = req.get("override", False)
    if not isinstance(override, bool):
        raise Rejected("rejected", "Field `override` must be true or false.")
    if override and not feed.get("override"):
        raise Rejected("rejected", "The policy allows no override in this feed.")

    values, errors, overridden = [], [], []
    for e in entries:
        res = policy.validate(e, feed["id"])
        if not res[0] and res[1] == "protected" and override:
            again = policy.validate(e, feed["id"], override=True)
            if again[0]:
                res = again
                if again[1] not in overridden:
                    overridden.append(again[1])
        if res[0]:
            if res[1] not in values:
                values.append(res[1])
        else:
            shown = re.sub(r"[^0-9A-Za-z.:/\[\]]", "?", str(e))[:60]
            errors.append(f"- `{shown}`: {res[2]}")
    if errors:
        raise Rejected("rejected",
                       "Nothing was written. These entries violate the never-block policy or are malformed:\n\n"
                       + "\n".join(errors))
    if override and not overridden:
        raise Rejected("rejected", "The policy override was ticked, but no entry needs it. Untick it and submit again.")
    allowed = [t["id"] for t in feed.get("targets", [])]
    directions = req.get("directions", [])
    if (not isinstance(directions, list) or any(not isinstance(d, str) for d in directions)
            or any(d not in allowed for d in directions)):
        raise Rejected("rejected", "Field `directions` names something this feed does not have.")
    # Optional targets (Isolation: "Allow basic services") are extra lists the same entries
    # can also go to; they never satisfy the "choose at least one" rule by themselves.
    required = [t for t in feed.get("targets", []) if not t.get("optional")]
    if required and not any(t["id"] in directions for t in required):
        raise Rejected("rejected", "Choose at least one of: " + ", ".join(t["label"] for t in required) + ".")
    return {
        "action": "add", "feed": feed, "ttl_hours": ttl, "values": values,
        "directions": [t for t in allowed if t in directions],
        "overridden": overridden,
        "reason": text("reason", policy.data["max_reason_length"], required=True),
        "ticket": text("ticket", 60),
        "category": choice("category", policy.data["categories"]),
        "source": choice("source", policy.data["sources"]),
    }


def parse_edit(req, feed, policy):
    """A viewer edit: indicators to remove, indicators to add, and reasons to change."""
    limit = policy.data["max_reason_length"]

    def reason_of(v, required):
        if not isinstance(v, str) or len(v) > limit or (required and not v.strip()):
            raise Rejected("rejected", "Every added row needs a reason, and reasons must fit the length limit.")
        return " ".join(v.split())

    def existing(v):
        # Names a line already in the feed. Not checked against the never-block policy,
        # so a protected address that got in by hand can still be removed.
        if not isinstance(v, str) or not re.fullmatch(r"[0-9A-Za-z.:/_-]{1,64}", v.strip()):
            raise Rejected("rejected", "The edit names a malformed indicator.")
        return canon_line(v.strip())

    def items(key):
        v = req.get(key, [])
        if not isinstance(v, list):
            raise Rejected("rejected", f"Field `{key}` must be a list.")
        return v

    remove = list(dict.fromkeys(existing(v) for v in items("remove")))
    add, reasons, errors = {}, {}, []
    if feed.get("targets") and items("add"):
        raise Rejected("rejected", f"Rows cannot be added to the {feed['label']} feed from the viewer, "
                       "because each entry needs a direction. Use the request form.")
    for item in items("add"):
        if not isinstance(item, dict):
            raise Rejected("rejected", "Malformed added row.")
        res = policy.validate(item.get("ip"), feed["id"])
        if res[0]:
            add[res[1]] = reason_of(item.get("reason"), required=True)
        else:
            shown = re.sub(r"[^0-9A-Za-z.:/\[\]]", "?", str(item.get("ip")))[:60]
            errors.append(f"- `{shown}`: {res[2]}")
    for item in items("reasons"):
        if not isinstance(item, dict):
            raise Rejected("rejected", "Malformed reason change.")
        reasons[existing(item.get("ip"))] = reason_of(item.get("reason"), required=False)
    if errors:
        raise Rejected("rejected",
                       "Nothing was changed. These added rows violate the never-block policy or are malformed:\n\n"
                       + "\n".join(errors))
    if not 1 <= len(remove) + len(add) + len(reasons) <= MAX_EDIT_OPS:
        raise Rejected("rejected", f"An edit must carry between 1 and {MAX_EDIT_OPS} changes.")
    return {"action": "edit", "feed": feed, "remove": remove, "add": add, "reasons": reasons}



def apply_add(store, policy, rid, user, req):
    """Write a checked add request. Returns a summary for the console and the audit record."""
    feed, values = req["feed"], req["values"]
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    expires = now + dt.timedelta(hours=req["ttl_hours"]) if req["ttl_hours"] else None

    # Ledger first: if the feed write then fails, the worst case is a harmless expiry of an absent entry.
    def record(ledger):
        for v in values:
            ledger["entries"].append({
                "ip": v, "feed": feed["id"], "added_by": user, "added_at": now.isoformat(),
                "expires_at": expires.isoformat() if expires else None, "removed_at": None,
                "request": rid, "reason": req["reason"], "ticket": req["ticket"],
                "category": req["category"], "source": req["source"],
                **({"directions": req["directions"]} if feed.get("targets") else {}),
                **({"override": True} if v in req.get("overridden", ()) else {}),
            })
    update_ledger(store, record)

    summary = {"action": "add", "feed": feed["id"], "entries": values,
               "expires_at": expires.isoformat() if expires else None}
    if req.get("overridden"):
        summary["overridden"] = req["overridden"]
    if feed.get("targets"):
        sync_targets(store, feed, values)
        summary["listed_in"] = [t["label"] for t in feed["targets"] if t["id"] in req["directions"]]
        summary["added"], summary["already"] = len(values), 0
    else:
        container, blob = feed_location(feed["id"])
        added, already = update_blob(
            store, container, blob,
            lambda text: (lambda r: (r[0], (r[1], r[2])))(feed_add(text, values)),
            "text/plain; charset=utf-8", must_exist=not feed.get("create_if_missing"))
        summary["added"], summary["already"] = len(added), len(already)
    return summary


def apply_edit(store, policy, rid, login, req):
    """Apply a checked viewer edit. Returns a summary for the console and the audit record."""
    feed, remove, add, reasons = req["feed"], req["remove"], req["add"], req["reasons"]
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    expires = now + dt.timedelta(hours=policy.data["default_ttl_hours"]) if feed["ttl"] else None

    def entry(ip, reason, expires_at, **extra):
        return {"ip": ip, "feed": feed["id"], "added_by": login, "added_at": now.isoformat(),
                "expires_at": expires_at, "removed_at": None, "request": rid, "reason": reason,
                "ticket": "", "category": "other", "source": "other", **extra}

    members = target_members(store, feed)

    def record(ledger):
        active = [e for e in ledger["entries"] if e["feed"] == feed["id"] and not e.get("removed_at")]
        for e in active:
            if e["ip"] in remove:
                e["removed_at"], e["removed_by"] = now.isoformat(), login
        for ip, reason in reasons.items():
            hits = [e for e in active if e["ip"] == ip and not e.get("removed_at")]
            for e in hits:
                e["reason"], e["reason_edited_by"] = reason, login
            if not hits and ip not in remove:
                # A line added to the blob by hand: start tracking it, with no expiry.
                where = {"directions": [t for t in members if ip in members[t]]} if members else {}
                ledger["entries"].append(entry(ip, reason, None, adopted=True, **where))
        for ip, reason in add.items():
            ledger["entries"].append(entry(ip, reason, expires.isoformat() if expires else None))
    update_ledger(store, record)

    def change(text):
        text, removed = feed_remove(text, remove)
        text, added, already = feed_add(text, list(add))
        return text, (removed, added, already)
    if members:
        sync_targets(store, feed, remove)
        removed = [ip for ip in remove if any(ip in members[t] for t in members)]
        added, already = [], []
    else:
        container, blob = feed_location(feed["id"])
        removed, added, already = update_blob(store, container, blob, change, "text/plain; charset=utf-8",
                                              must_exist=not feed.get("create_if_missing"))

    return {"action": "edit", "feed": feed["id"], "removed": removed, "added": added,
            "already": len(already), "reasons_changed": len(reasons),
            "new_rows_expire_at": expires.isoformat() if added and expires else None}


def build_state(store, policy):
    """What each feed blob holds right now, joined with the ledger's reason and expiry."""
    text, _ = store.read(*ledger_location())
    ledger = json.loads(text) if text and text.strip() else {"entries": []}
    latest = {}
    for e in ledger["entries"]:
        if e.get("removed_at"):
            continue
        key = (e["feed"], e["ip"])
        cur = latest.get(key)
        if cur is None:
            latest[key] = dict(e)
            continue
        # Newest request supplies the details; the entry lives until its furthest expiry.
        never = cur.get("expires_at") is None or e.get("expires_at") is None
        furthest = None if never else max(cur["expires_at"], e["expires_at"])
        latest[key] = {**e, "expires_at": furthest}
    feeds = {}
    for f in policy.data["feeds"]:
        members = target_members(store, f)
        if members:
            lines = [ip for t in members for ip in members[t]]
        else:
            lines = (store.read(*feed_location(f["id"]))[0] or "").splitlines()
        rows, seen = [], set()
        for line in lines:
            ip = canon_line(line)
            if not ip or ip in seen:
                continue
            seen.add(ip)
            e = latest.get((f["id"], ip), {})
            rows.append({"ip": ip, "reason": e.get("reason", ""), "added_by": e.get("added_by", ""),
                         "added_at": e.get("added_at"), "expires_at": e.get("expires_at"),
                         "request": e.get("request") or e.get("issue"), "tracked": bool(e), **({"override": True} if e.get("override") else {}),
                         **({"directions": [t for t in members if ip in members[t]]} if members else {})})
        feeds[f["id"]] = rows
    return {"version": 1, "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
            "feeds": feeds}



def prune(store, policy):
    """Remove entries past their expiry from every expiring feed. Returns {feed_id: [removed]}."""
    now = dt.datetime.now(dt.timezone.utc)
    expiring = [f["id"] for f in policy.data["feeds"] if f["ttl"]]

    def active_and_expired(ledger):
        active, expired = set(), []
        for e in ledger["entries"]:
            if e["feed"] not in expiring or e.get("removed_at") or not e.get("expires_at"):
                continue
            if dt.datetime.fromisoformat(e["expires_at"]) <= now:
                expired.append(e)
            else:
                active.add((e["feed"], e["ip"]))
        return active, expired

    touched = set()

    def mark(ledger):
        active, expired = active_and_expired(ledger)
        touched.update((e["feed"], e["ip"]) for e in expired)
        for e in expired:
            e["removed_at"] = now.replace(microsecond=0).isoformat()
        return sorted({(e["feed"], e["ip"]) for e in expired} - active)

    to_remove = update_ledger(store, mark)
    result = {}
    for feed_id in expiring:
        values = [ip for f, ip in to_remove if f == feed_id]
        # A feed with targets lives only in its target blobs; an expired entry may also have been
        # the only one asking for a target while another request still covers the indicator.
        if policy.feeds[feed_id].get("targets"):
            sync_targets(store, policy.feeds[feed_id], [ip for f, ip in touched if f == feed_id])
            if values:
                result[feed_id] = values
            continue
        if not values:
            continue
        container, blob = feed_location(feed_id)
        must_exist = not policy.feeds[feed_id].get("create_if_missing")
        removed = update_blob(store, container, blob, lambda t: feed_remove(t, values),
                              "text/plain; charset=utf-8", must_exist)
        # A request may have renewed one of these while we were removing it; put those back.
        renewed = update_ledger(store, lambda ledger: sorted(
            ip for f, ip in active_and_expired(ledger)[0] if f == feed_id and ip in values))
        if renewed:
            update_blob(store, container, blob, lambda t: (lambda r: (r[0], r[1]))(feed_add(t, renewed)),
                        "text/plain; charset=utf-8", must_exist)
        gone = [v for v in removed if v not in renewed]
        if gone:
            result[feed_id] = gone
    return result

