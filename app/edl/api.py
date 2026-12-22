"""HTTP surface of the EDL Feed Console, independent of the hosting framework.

handle() takes a method, a path, request headers and a body and returns
(status, headers, body bytes). function_app.py adapts it to Azure Functions and
dev_server.py to a local test server.

Who is calling is decided by App Service Authentication in front of the Function
App: it signs the user in with Microsoft Entra ID and passes the result in the
X-MS-CLIENT-PRINCIPAL header. This module never sees a password or a token. What
the caller may do is decided here from the app roles in that header and access.json.

Besides block requests this serves the overview (feed statistics and a live view of
the requests this instance has answered), the feed aggregator and ASN feeds
(edl/sources.py) and the policy editor (edl/policy_edit.py).
"""
import base64
import datetime as dt
import json
import logging
import os
import platform
import re
import secrets
import sys
import time
import urllib.parse
import urllib.request

from . import core, live, metrics, policy_edit, sources

log = logging.getLogger("edl")

WEB_ROOT = core.APP_ROOT / "web"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/validate.js": ("validate.js", "text/javascript; charset=utf-8"),
}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
ROLE_CLAIMS = {"roles", "http://schemas.microsoft.com/ws/2008/06/identity/claims/role"}
TENANT_CLAIMS = ("tid", "http://schemas.microsoft.com/identity/claims/tenantid")
OBJECT_CLAIMS = ("oid", "http://schemas.microsoft.com/identity/claims/objectidentifier")
NAME_CLAIMS = ("preferred_username", "upn", "email",
               "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/upn",
               "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress")
AUDIT_PREFIX = "audit/"
LOG_LIMIT = 50
MAX_POLICY_BODY = 400_000


class Principal:
    def __init__(self, user, oid, roles, display=""):
        self.user, self.oid, self.roles, self.display = user, oid, set(roles), display or user


class HttpError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# --------------------------------------------------------------------------- caller

def principal_from(headers):
    """The signed-in user, from the header App Service Authentication sets. Fails closed."""
    if os.environ.get("EDL_LOCAL_DIR") and os.environ.get("EDL_DEV_USER"):  # local test server only
        return Principal(os.environ["EDL_DEV_USER"], "dev", os.environ.get("EDL_DEV_ROLES", "").split(","))
    raw = headers.get("x-ms-client-principal")
    if not raw:
        raise HttpError(401, "unauthenticated", "Not signed in.")
    try:
        data = json.loads(base64.b64decode(raw))
        claims = data.get("claims") or []
    except (ValueError, AttributeError):
        raise HttpError(401, "unauthenticated", "Sign-in information is unreadable.")

    def first(names):
        for c in claims:
            if c.get("typ") in names and c.get("val"):
                return str(c["val"])
        return ""

    # Only accept sign-ins issued by this tenant for this application.
    tenant, client = os.environ.get("EDL_TENANT_ID", ""), os.environ.get("EDL_AUTH_CLIENT_ID", "")
    if not tenant or not client:
        raise HttpError(500, "misconfigured", "EDL_TENANT_ID and EDL_AUTH_CLIENT_ID must be set.")
    if first(TENANT_CLAIMS).lower() != tenant.lower() or first(("aud",)).lower() not in (client.lower(), f"api://{client}".lower()):
        raise HttpError(403, "denied", "This sign-in was not issued for the EDL Feed Console.")
    oid = first(OBJECT_CLAIMS)
    user = first(NAME_CLAIMS) or headers.get("x-ms-client-principal-name", "")
    if not oid or not user:
        raise HttpError(403, "denied", "The sign-in carries no user identity.")
    role_types = ROLE_CLAIMS | ({data["role_typ"]} if data.get("role_typ") else set())
    roles = [str(c["val"]) for c in claims if c.get("typ") in role_types and c.get("val")]
    return Principal(user.lower(), oid, roles, first(("name",)))


def allowed(principal, key):
    """Fail closed: the key must exist in access.json and name a role the caller holds
    (or list the caller's sign-in name)."""
    rule = json.loads(core.ACCESS_PATH.read_text()).get(key)
    if not isinstance(rule, dict):
        return False
    if principal.roles & set(rule.get("roles") or []):
        return True
    return principal.user in {u.lower() for u in rule.get("users") or []}


def permissions(principal, policy):
    # "sources": imported and ASN feeds. The policy editor is not an access.json key:
    # it goes to whoever owns the feed storage account (see can_edit_policy).
    keys = ["view", "purge", "sources", "override"] + [f["id"] for f in policy.data["feeds"]]
    return {**{k: allowed(principal, k) for k in keys}, "policy": can_edit_policy(principal)[0]}


# --------------------------------------------------------------------------- who may change the policy

# The built-in Azure role "Owner". Not "Storage Blob Data Owner" (a data role that says
# nothing about who is responsible for the account) and not Contributor.
OWNER_ROLE_ID = "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"
OWNER_CACHE_SECONDS = 120
ARM = "https://management.azure.com"
GUID_RE = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_owners = {}        # object ID -> (checked at, is owner)


class OwnerCheckFailed(Exception):
    """Azure could not be asked who owns the storage account."""


def arm_get(url):
    """GET an Azure Resource Manager URL as the app's managed identity. Tests replace this."""
    token = core.get_store().credential.get_token(ARM + "/.default").token
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as res:
        return json.loads(res.read().decode("utf-8"))


def is_storage_owner(principal):
    """Does the signed-in user hold the Owner role on the feed storage account: assigned
    directly, through a group, or inherited from the resource group, the subscription
    or a management group? Raises OwnerCheckFailed if Azure cannot be asked."""
    if os.environ.get("EDL_LOCAL_DIR") and "EDL_DEV_STORAGE_OWNER" in os.environ:   # local test server only
        return os.environ["EDL_DEV_STORAGE_OWNER"] == "1"
    account = os.environ.get("EDL_STORAGE_RESOURCE_ID", "").strip().rstrip("/")
    if not account.lower().startswith("/subscriptions/"):
        raise OwnerCheckFailed("EDL_STORAGE_RESOURCE_ID is not set to the storage account's resource ID.")
    if not GUID_RE.fullmatch(principal.oid or ""):
        raise OwnerCheckFailed("the sign-in carries no usable object ID.")
    hit = _owners.get(principal.oid)
    if hit and time.time() - hit[0] < OWNER_CACHE_SECONDS:
        return hit[1]
    # assignedTo() returns the user's own assignments and those of every group the user
    # is in, at this scope and inherited from above it.
    url = (f"{ARM}{account}/providers/Microsoft.Authorization/roleAssignments?api-version=2022-04-01"
           "&$filter=" + urllib.parse.quote(f"assignedTo('{principal.oid}')"))
    owner = False
    try:
        for _ in range(20):
            page = arm_get(url)
            for item in page.get("value") or []:
                props = item.get("properties") or {}
                scope = str(props.get("scope") or "").rstrip("/").lower()
                covers = scope == "" or account.lower() == scope or account.lower().startswith(scope + "/")
                if covers and str(props.get("roleDefinitionId") or "").lower().endswith("/" + OWNER_ROLE_ID):
                    owner = True
            url = page.get("nextLink")
            if owner or not url:
                break
            if not str(url).startswith(ARM + "/"):
                raise OwnerCheckFailed("Azure answered with an unexpected address.")
    except OwnerCheckFailed:
        raise
    except Exception as e:
        log.warning("Could not check who owns the storage account: %s: %s", type(e).__name__, str(e)[:300])
        raise OwnerCheckFailed(f"{type(e).__name__}: {str(e)[:160]}")
    if len(_owners) > 500:
        _owners.clear()
    _owners[principal.oid] = (time.time(), owner)
    return owner


def can_edit_policy(principal):
    """(may edit, why not). Only a signed-in user who owns the feed storage account may
    change the policy. If the check cannot be made, nobody may."""
    try:
        if is_storage_owner(principal):
            return True, ""
    except OwnerCheckFailed as e:
        return False, ("The console could not check who owns the storage account, so the policy cannot be changed "
                       f"right now ({e}). Its identity needs the Reader role on the storage account.")
    return False, (f"{principal.user} is not an owner of the feed storage account. Changing the policy takes the "
                   "Azure role Owner on the storage account (assigned there or inherited).")


# --------------------------------------------------------------------------- audit

def new_request_id(now):
    # Sorts by time, to the millisecond; the suffix keeps simultaneous requests apart.
    return now.strftime("%Y%m%d-%H%M%S") + f"{now.microsecond // 1000:03d}-" + secrets.token_hex(2)


def audit(store, rid, now, principal, action, feed, outcome, message="", summary=None, request=None):
    """One immutable record per request, applied or refused, next to the ledger."""
    record = {"id": rid, "at": now.replace(microsecond=0).isoformat(), "user": principal.user, "oid": principal.oid,
              "action": action, "feed": feed, "outcome": outcome, "message": message,
              "summary": summary, "request": request}
    container, _ = core.ledger_location()
    name = f"{AUDIT_PREFIX}{now:%Y/%m}/{rid}.json"
    try:
        store.write(container, name, json.dumps(record, indent=1) + "\n", None, "application/json")
    except Exception:  # the feed change already happened or was refused; do not turn that into an error
        log.exception("Could not write audit record %s", rid)
    log.info("edl request %s by %s: %s %s -> %s", rid, principal.user, action, feed or "-", outcome)


def recent_audit(store):
    container, _ = core.ledger_location()
    now = dt.datetime.now(dt.timezone.utc)
    last_month = (now.replace(day=1) - dt.timedelta(days=1))
    names = []
    for month in (last_month, now):
        names += store.list(container, f"{AUDIT_PREFIX}{month:%Y/%m}/")
    out = []
    for name in sorted(names, reverse=True)[:LOG_LIMIT]:
        text, _ = store.read(container, name)
        try:
            rec = json.loads(text)
        except (TypeError, ValueError):
            continue
        rec.pop("oid", None)
        out.append(rec)
    return out


# --------------------------------------------------------------------------- actions

def submit(store, policy, principal, body):
    """Check, authorize and apply one request. Every outcome is audited."""
    now = dt.datetime.now(dt.timezone.utc)
    rid = new_request_id(now)
    action = body.get("action", "add") if isinstance(body, dict) else "?"
    feed_id = body.get("feed") if isinstance(body, dict) and isinstance(body.get("feed"), str) else None
    shown = body if isinstance(body, dict) else None
    try:
        req = core.parse_request(body, policy)
        key = "purge" if req["action"] == "purge" else req["feed"]["id"]
        if not allowed(principal, key):
            what = "purge stale entries" if key == "purge" else f"change the {req['feed']['label']} feed"
            raise core.Rejected("denied", f"{principal.user} is not authorized to {what}. Nothing was changed.")
        if req.get("overridden") and not allowed(principal, "override"):
            raise core.Rejected("denied", f"{principal.user} is not authorized to override the never-block policy. Nothing was changed.")
    except core.Rejected as r:
        audit(store, rid, now, principal, action, feed_id, r.label, r.message, request=shown)
        raise HttpError(403 if r.label == "denied" else 422, r.label, r.message)
    try:
        if req["action"] == "purge":
            summary = {"action": "purge", "removed": core.prune(store, policy)}
        elif req["action"] == "edit":
            summary = core.apply_edit(store, policy, rid, principal.user, req)
        else:
            summary = core.apply_add(store, policy, rid, principal.user, req)
    except Exception as e:
        log.exception("Request %s failed", rid)
        audit(store, rid, now, principal, action, feed_id, "failed", storage_hint(e), request=shown)
        raise HttpError(502, "failed", "The feed may not have been updated: " + storage_hint(e))
    audit(store, rid, now, principal, req["action"], feed_id, "applied", summary=summary, request=shown)
    return {"ok": True, "id": rid, "summary": summary}


def storage_hint(e):
    code = getattr(e, "error_code", None) or type(e).__name__
    status = getattr(e, "status_code", None)
    if status == 403 and str(code) == "AuthorizationPermissionMismatch":
        return "the app's identity lacks Storage Blob Data Contributor on the container."
    if status == 403:
        return f"storage refused the app's network path ({code}). Check the network security perimeter rule."
    return f"{code}: {str(e)[:200]}"


def health(store):
    """Can the app's identity reach the feed and ledger containers?"""
    out = {}
    try:      # a feed blob that is missing is created here, empty; existing ones are left alone
        created = core.ensure_feed_blobs(store, core.Policy.load())
    except Exception as e:
        created = []
        log.warning("Could not create missing feed blobs: %s", storage_hint(e))
    for label, (container, name) in (("feed", core.feed_location("temp")), ("ledger", core.ledger_location())):
        try:
            text, _ = store.read(container, name)
            out[label] = {"ok": True, "container": container, "blob": name, "exists": text is not None}
        except Exception as e:
            out[label] = {"ok": False, "container": container, "blob": name, "error": storage_hint(e)}
    return {"ok": all(v["ok"] for v in out.values()), **out, "created": created}


# --------------------------------------------------------------------------- routing

def respond(status, payload, content_type="application/json"):
    body = payload if isinstance(payload, bytes) else (json.dumps(payload) + "\n").encode()
    return status, {**SECURITY_HEADERS, "Content-Type": content_type}, body


def same_origin(headers):
    """State-changing calls must come from the console itself, not from another site
    riding on the user's session."""
    if headers.get("x-edl-console") != "1":
        return False
    if not headers.get("content-type", "").lower().startswith("application/json"):
        return False
    origin = headers.get("origin")
    if origin:
        host = os.environ.get("WEBSITE_HOSTNAME") or headers.get("host", "")
        return origin.split("://", 1)[-1].lower() == host.lower()
    return True


# --------------------------------------------------------------------------- feeds kept up to date (aggregator, ASN)

SOURCE_ACTIONS = {
    "import-add": lambda store, policy, data, user: sources.add_import(store, set(policy_feed_files(policy)), data, user),
    "import-remove": lambda store, policy, data, user: sources.remove_import(store, data),
    "import-refresh": lambda store, policy, data, user: sources.refresh_import_now(store, data),
    "asn-add": lambda store, policy, data, user: sources.add_asn(store, data, user),
    "asn-remove": lambda store, policy, data, user: sources.remove_asn(store, data),
    "asn-refresh": lambda store, policy, data, user: sources.refresh_asns_now(store, data),
    "asn-time": lambda store, policy, data, user: sources.set_asn_time(store, data),
}


def policy_feed_files(policy):
    out = {}
    for feed in policy.data["feeds"]:
        for t in [t["id"] for t in feed.get("targets", [])] or [None]:
            try:
                container, name = core.feed_location(feed["id"], t)
            except KeyError:      # no blob name configured for this feed
                continue
            out[name] = (container, name)
    return out


def feed_files(policy):
    """{blob name: (container, blob name)} of every feed, for viewing from the console."""
    out = sources.files(core.get_store())   # imported and ASN feeds; the console's own feeds win a name clash
    out.update(policy_feed_files(policy))
    return out


def change_sources(store, policy, principal, data):
    """Add, remove or refresh an imported feed or an ASN feed. Every change is audited.
    An imported feed is fetched once here, so the caller sees the result; everything
    else happens on the five-minute timer."""
    now = dt.datetime.now(dt.timezone.utc)
    rid = new_request_id(now)
    action = data.get("action") if isinstance(data.get("action"), str) else "?"
    fn = SOURCE_ACTIONS.get(action)
    if not fn:
        raise HttpError(422, "rejected", "Unknown action.")
    shown = {k: v for k, v in data.items() if k in ("action", "name", "url", "interval", "asn", "label", "screen", "time")}
    if not allowed(principal, "sources"):
        message = f"{principal.user} is not authorized to change imported or ASN feeds. Nothing was changed."
        audit(store, rid, now, principal, action, None, "denied", message, request=shown)
        raise HttpError(403, "denied", message)
    try:
        summary = fn(store, policy, data, principal.user)
    except sources.SourceError as e:
        audit(store, rid, now, principal, action, None, "rejected", str(e), request=shown)
        raise HttpError(422, "rejected", str(e))
    except Exception as e:
        log.exception("Request %s failed", rid)
        audit(store, rid, now, principal, action, None, "failed", storage_hint(e), request=shown)
        raise HttpError(502, "failed", "The change may not have been saved: " + storage_hint(e))
    if not action.endswith("-refresh"):
        audit(store, rid, now, principal, action, None, "applied", summary=summary, request=shown)
    if action in ("import-add", "import-refresh"):
        try:
            sources.refresh_import(store, policy, summary["file"][:-len(".txt")])
        except Exception:      # recorded on the source by refresh_import; the timer tries again
            log.exception("First fetch of %s failed", summary["file"])
    _cache.pop("overview", None)
    return {"ok": True, "id": rid, "summary": summary, **sources_view(store)}


def sources_view(store):
    account = os.environ.get("EDL_STORAGE_ACCOUNT")
    base = f"https://{account}.blob.core.windows.net/{os.environ.get('EDL_CONTAINER', '')}/" if account else ""
    return {**sources.listing(store), "feeds": None, "feed_base": base,
            # Function Apps run on UTC unless a time zone was configured for the app.
            "clock": "UTC" if not time.localtime().tm_gmtoff else "by the app's clock (" + time.strftime("%Z") + ")",
            "asn_wait": "ASN feeds are built by a timer that runs every 5 minutes."}


def run_refresh():
    """Five-minute timer: fetch imported feeds that are due, rebuild ASN feeds when
    their daily time has come, and store the feed metrics every 15 minutes."""
    store, policy = core.get_store(), core.Policy.load()
    core.ensure_feed_blobs(store, policy)
    sources.run_due()
    metrics.sample(store, policy)


# --------------------------------------------------------------------------- overview

_cache = {}


def cached(key, seconds, fn):
    """Several open overview pages should not each make the app recount everything."""
    hit = _cache.get(key)
    now = time.time()
    if hit and now - hit[0] < seconds:
        return hit[1]
    value = fn()
    _cache[key] = (now, value)
    return value


def peak_memory():
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024      # macOS reports bytes, Linux kilobytes
    except Exception:
        return None


def client_address(headers):
    """The caller's address as the platform's front end reports it ("ip:port", or a
    list whose first item is the caller)."""
    raw = (headers.get("x-forwarded-for") or headers.get("x-client-ip") or headers.get("x-azure-clientip") or "").split(",")[0].strip()
    if raw.startswith("["):                      # [v6]:port
        return raw[1:].split("]", 1)[0]
    if raw.count(":") == 1:                      # v4:port
        return raw.split(":", 1)[0]
    return raw


def sessions_view(snap):
    """Who has used the console on this instance in the last 15 minutes. Sign-in is held
    by the platform, not by this app, so this is the nearest thing to a session count."""
    people = [{"user": u["user"], "method": "entra", "last_seen": u["last_seen"]} for u in snap["users"]]
    return {"count": len(people), "what": "active in the last 15 minutes", "list": people}


def live_view(since):
    snap = live.snapshot(since)
    return {**snap, "sessions": sessions_view(snap)}


def server_view(policy):
    env = os.environ.get
    rows = [("Edition", "Azure Function App"), ("Function app", env("WEBSITE_SITE_NAME")),
            ("Instance", (env("WEBSITE_INSTANCE_ID") or env("CONTAINER_NAME") or "")[:12]), ("Region", env("REGION_NAME")),
            ("Storage account", env("EDL_STORAGE_ACCOUNT")), ("Feed container", env("EDL_CONTAINER")),
            ("Ledger container", core.ledger_location()[0]),
            ("Expiry check", "every hour"), ("Feed refresh", "every 5 minutes")]
    host = env("WEBSITE_HOSTNAME")
    return {"edition": "azure", "rows": [r for r in rows if r[1]],
            "started": live.started, "uptime": int(time.time() - live.started),
            "python": platform.python_version(), "platform": platform.system(),
            "policy_version": policy.data.get("version"), "policy_updated_at": policy.data.get("updated_at"),
            "policy_updated_by": policy.data.get("updated_by"),
            "auth": "Microsoft Entra ID", "saml": False, "console": f"https://{host}" if host else "", "feeds": "",
            "peak_memory": peak_memory(),
            # Feed blobs are served by the storage account, not by this app, so fetches by firewalls are not seen here.
            "fetch_stats": False, "feed_link": "/feeds/",
            "live_note": "Requests to the console that reached this instance of the Function App, newest first, with "
                         "the address they came from. Each instance keeps its own last 250 in memory and loses them "
                         "when it is recycled or scaled away, so this is a recent sample, not a log. Firewalls fetch "
                         "the feeds from the storage account directly; those requests do not pass through the app "
                         "and are not shown."}


def overview(store, policy):
    stats = cached("overview", 5, lambda: metrics.overview(store, policy))
    return {**stats, "server": server_view(policy), "live": live_view(0)}


# --------------------------------------------------------------------------- policy editor

def policy_view(store, policy, principal, params):
    wanted = (params.get("version") or [None])[0]
    if wanted is not None:
        old = policy_edit.version(store, int(wanted)) if wanted.isdigit() else None
        if old is None:
            raise HttpError(404, "not_found", "That version is not kept.")
        return {"policy": old}
    can, why = can_edit_policy(principal)
    return {"policy": policy.data, "can_edit": can, "why_not": why, "history": policy_edit.history(store)}


def save_policy(store, policy, principal, data):
    now = dt.datetime.now(dt.timezone.utc)
    rid = new_request_id(now)
    can, message = can_edit_policy(principal)
    if not can:
        audit(store, rid, now, principal, "policy-save", None, "denied", message)
        raise HttpError(403, "denied", message)
    try:
        new = policy_edit.save(store, data.get("policy"), data.get("base_version"), principal.user)
    except policy_edit.PolicyError as e:
        audit(store, rid, now, principal, "policy-save", None, "rejected", str(e))
        raise HttpError(422, "rejected", str(e))
    except Exception as e:
        log.exception("Request %s failed", rid)
        audit(store, rid, now, principal, "policy-save", None, "failed", storage_hint(e))
        raise HttpError(502, "failed", "The policy may not have been saved: " + storage_hint(e))
    finally:
        core.Policy.forget()
    summary = policy_edit.summary(policy.data, new)
    audit(store, rid, now, principal, "policy-save", None, "applied", summary=summary)
    _cache.pop("overview", None)
    return {"ok": True, "id": rid, "policy": new, "can_edit": True, "history": policy_edit.history(store)}


def json_body(body, limit=core.MAX_BODY):
    if len(body) > limit:
        raise HttpError(413, "rejected", "Request body is too large.")
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        raise HttpError(400, "rejected", "The request is not valid JSON.")
    if not isinstance(data, dict):
        raise HttpError(422, "rejected", "The request must be a JSON object.")
    return data


def handle(method, path, headers, body=b"", client=None):
    """Answer one request, and note it for the overview's live view. path may carry a
    query string. client is the caller's address when the host knows it better than
    the request headers do (the local test server)."""
    began = time.time()
    path, _, query = path.partition("?")
    headers = {k.lower(): v for k, v in headers.items()}
    seen = {}
    status, out_headers, out = _handle(method, "/" + path.lstrip("/"), headers, body, urllib.parse.parse_qs(query), seen)
    live.record("console", client or client_address(headers), method, "/" + path.lstrip("/"), status,
                (time.time() - began) * 1000, seen.get("user", ""))
    return status, out_headers, out


def _handle(method, path, headers, body, params, seen):
    try:
        principal = principal_from(headers)
        seen["user"] = principal.user
        policy = core.Policy.load()
        if method == "GET" and path in STATIC:
            name, ctype = STATIC[path]
            return respond(200, (WEB_ROOT / name).read_bytes(), ctype)
        if method == "GET" and path == "/policy.json":
            return respond(200, policy.data)
        if method == "GET" and path == "/api/me":
            return respond(200, {"user": principal.user, "name": principal.display,
                                 "roles": sorted(principal.roles), "can": permissions(principal, policy)})
        if method == "GET" and path.startswith("/feeds/"):
            if not allowed(principal, "view"):
                raise HttpError(403, "denied", f"{principal.user} is not authorized to view the feeds.")
            location = feed_files(policy).get(path[len("/feeds/"):])
            if not location:
                raise HttpError(404, "not_found", "Not found.")
            try:
                text, _ = core.get_store().read(*location)
            except Exception as e:
                raise HttpError(502, "failed", "Could not read storage: " + storage_hint(e))
            return respond(200, (text or "").encode("utf-8"), "text/plain; charset=utf-8")
        if not path.startswith("/api/"):
            raise HttpError(404, "not_found", "Not found.")
        if method == "GET" and path in ("/api/state", "/api/log", "/api/health", "/api/overview", "/api/live",
                                        "/api/sources", "/api/policy"):
            if not allowed(principal, "view"):
                raise HttpError(403, "denied", f"{principal.user} is not authorized to view the feeds.")
            store = core.get_store()
            if path == "/api/health":
                return respond(200, health(store))
            if path == "/api/live":
                since = (params.get("since") or ["0"])[0]
                return respond(200, live_view(int(since) if since.isdigit() else 0))
            try:
                if path == "/api/state":
                    return respond(200, core.build_state(store, policy))
                if path == "/api/overview":
                    return respond(200, overview(store, policy))
                if path == "/api/sources":
                    return respond(200, sources_view(store))
                if path == "/api/policy":
                    return respond(200, policy_view(store, policy, principal, params))
                return respond(200, {"records": recent_audit(store)})
            except HttpError:
                raise
            except Exception as e:
                log.exception("Read failed")
                raise HttpError(502, "failed", "Could not read storage: " + storage_hint(e))
        if method == "POST" and path in ("/api/requests", "/api/sources", "/api/policy"):
            if not same_origin(headers):
                raise HttpError(403, "denied", "Requests must be sent by the console page.")
            if path == "/api/sources":
                return respond(200, change_sources(core.get_store(), policy, principal, json_body(body)))
            if path == "/api/policy":
                return respond(200, save_policy(core.get_store(), policy, principal, json_body(body, MAX_POLICY_BODY)))
            if len(body) > core.MAX_BODY:
                raise HttpError(413, "rejected", "Request body is too large.")
            try:
                data = json.loads(body.decode("utf-8"))
            except ValueError:
                raise HttpError(400, "rejected", "The request is not valid JSON.")
            return respond(200, submit(core.get_store(), policy, principal, data))
        raise HttpError(404, "not_found", "Not found.")
    except HttpError as e:
        return respond(e.status, {"ok": False, "code": e.code, "message": e.message})
    except Exception:
        log.exception("Unhandled error")
        return respond(500, {"ok": False, "code": "failed", "message": "Unexpected error. See the application log."})


def run_prune():
    """Hourly timer: remove expired entries."""
    store, policy = core.get_store(), core.Policy.load()
    core.ensure_feed_blobs(store, policy)
    removed = core.prune(store, policy)
    for feed_id, values in removed.items():
        log.info("Pruned %d expired entr%s from %s.", len(values), "y" if len(values) == 1 else "ies", feed_id)
    if not removed:
        log.info("Nothing to prune.")
    return removed
