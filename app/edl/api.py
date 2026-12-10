"""HTTP surface of the EDL Feed Console, independent of the hosting framework.

handle() takes a method, a path, request headers and a body and returns
(status, headers, body bytes). function_app.py adapts it to Azure Functions and
dev_server.py to a local test server.

Who is calling is decided by App Service Authentication in front of the Function
App: it signs the user in with Microsoft Entra ID and passes the result in the
X-MS-CLIENT-PRINCIPAL header. This module never sees a password or a token. What
the caller may do is decided here from the app roles in that header and access.json.
"""
import base64
import datetime as dt
import json
import logging
import os
import secrets

from . import core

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
    keys = ["view", "purge"] + [f["id"] for f in policy.data["feeds"]]
    return {k: allowed(principal, k) for k in keys}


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
    for label, (container, name) in (("feed", core.feed_location("temp")), ("ledger", core.ledger_location())):
        try:
            text, _ = store.read(container, name)
            out[label] = {"ok": True, "container": container, "blob": name, "exists": text is not None}
        except Exception as e:
            out[label] = {"ok": False, "container": container, "blob": name, "error": storage_hint(e)}
    return {"ok": all(v["ok"] for v in out.values()), **out}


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


def handle(method, path, headers, body=b""):
    headers = {k.lower(): v for k, v in headers.items()}
    path = "/" + path.lstrip("/")
    try:
        principal = principal_from(headers)
        policy = core.Policy.load()
        if method == "GET" and path in STATIC:
            name, ctype = STATIC[path]
            return respond(200, (WEB_ROOT / name).read_bytes(), ctype)
        if method == "GET" and path == "/policy.json":
            return respond(200, core.POLICY_PATH.read_bytes())
        if method == "GET" and path == "/api/me":
            return respond(200, {"user": principal.user, "name": principal.display,
                                 "roles": sorted(principal.roles), "can": permissions(principal, policy)})
        if not path.startswith("/api/"):
            raise HttpError(404, "not_found", "Not found.")
        if method == "GET" and path in ("/api/state", "/api/log", "/api/health"):
            if not allowed(principal, "view"):
                raise HttpError(403, "denied", f"{principal.user} is not authorized to view the feeds.")
            store = core.get_store()
            if path == "/api/health":
                return respond(200, health(store))
            try:
                return respond(200, core.build_state(store, policy) if path == "/api/state"
                               else {"records": recent_audit(store)})
            except Exception as e:
                log.exception("Read failed")
                raise HttpError(502, "failed", "Could not read storage: " + storage_hint(e))
        if method == "POST" and path == "/api/requests":
            if not same_origin(headers):
                raise HttpError(403, "denied", "Requests must be sent by the console page.")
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
    removed = core.prune(core.get_store(), core.Policy.load())
    for feed_id, values in removed.items():
        log.info("Pruned %d expired entr%s from %s.", len(values), "y" if len(values) == 1 else "ies", feed_id)
    if not removed:
        log.info("Nothing to prune.")
    return removed
