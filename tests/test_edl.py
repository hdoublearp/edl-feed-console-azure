"""python3 tests/test_edl.py  -- validator vectors plus an end-to-end run of the API against a local directory."""
import base64
import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from edl import api, core as edl  # noqa: E402

TENANT, CLIENT = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
policy = edl.Policy.load()
failures = 0


def check(name, cond):
    global failures
    if not cond:
        failures += 1
        print("FAIL", name)


vectors = json.loads((ROOT / "tests" / "vectors.json").read_text())
for raw, want, *feed in vectors:
    res = policy.validate(raw, *feed)
    check(f"vector {raw!r}: want {want}, got {res[1]}", res[1] == want)
print(f"py vectors: {len(vectors)} checked")


ROLES = {"write": ["EDL.Operator"], "admin": ["EDL.Admin"]}


def principal_header(login, roles, tenant=TENANT, aud=CLIENT):
    claims = [{"typ": "preferred_username", "val": f"{login}@example.edu"}, {"typ": "oid", "val": f"oid-{login}"},
              {"typ": "tid", "val": tenant}, {"typ": "aud", "val": aud}] + [{"typ": "roles", "val": r} for r in roles]
    return base64.b64encode(json.dumps({"auth_typ": "aad", "claims": claims}).encode()).decode()


def call(method, path, login="alice", roles=("EDL.Operator",), body=None, headers=None):
    h = {"X-MS-CLIENT-PRINCIPAL": principal_header(login, roles), "Host": "edl.example"}
    if method == "POST":
        h.update({"Content-Type": "application/json", "X-EDL-Console": "1", "Origin": "https://edl.example"})
    h.update(headers or {})
    raw = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b""
    status, _, out = api.handle(method, path, h, raw)
    return status, out


def run(cmd, tmp, login, request, body=None, perm=None):
    """check: would this request be accepted (nothing written)?  apply: send it through the API."""
    os.environ.update(EDL_LOCAL_DIR=str(tmp / "store"), EDL_CONTAINER="edl", EDL_TENANT_ID=TENANT,
                      EDL_AUTH_CLIENT_ID=CLIENT, EDL_BLOB_TEMP="temp.txt", EDL_BLOB_PERM="perm.txt",
                      EDL_BLOB_ISOLATION_INBOUND="isolationinbound.txt", EDL_BLOB_ISOLATION_OUTBOUND="isolationoutbound.txt")
    roles = ROLES.get(perm or {"alice": "write", "carol": "admin"}.get(login, "none"), [])
    payload = body if body is not None else request
    if cmd == "check":
        who = api.Principal(f"{login}@example.edu", f"oid-{login}", roles)
        try:
            req = edl.parse_request(payload, policy)
            ok = api.allowed(who, "purge" if req["action"] == "purge" else req["feed"]["id"])
        except edl.Rejected:
            ok = False
        return "proceed=true" if ok else "proceed=false"
    return call("POST", "/api/requests", login, roles, payload)[0]


with tempfile.TemporaryDirectory() as d:
    tmp = Path(d)
    store = tmp / "store" / "edl"
    store.mkdir(parents=True)
    (store / "temp.txt").write_text("198.51.100.7\n45.9.148.3/32  # old\n")
    (store / "perm.txt").write_text("")
    access = tmp / "access.json"
    BOTH = {"roles": ["EDL.Operator", "EDL.Admin"]}
    ACCESS = {"view": BOTH, "temp": BOTH, "perm": {"roles": ["EDL.Admin"]}, "perimeter": BOTH, "isolation": BOTH, "purge": BOTH, "override": BOTH}
    access.write_text(json.dumps(ACCESS))
    edl.ACCESS_PATH = access
    base = {"v": 1, "feed": "temp", "ttl_hours": 24, "category": "c2", "source": "siem", "ticket": "", "reason": "test"}
    temp = lambda: (store / "temp.txt").read_text()

    one = {**base, "entries": ["45.155.205.233"]}
    check("operator proceeds", run("check", tmp, "alice", one, perm="write") == "proceed=true")
    check("admin proceeds", run("check", tmp, "alice", one, perm="admin") == "proceed=true")
    check("no role denied", run("check", tmp, "mallory", one, perm="none") == "proceed=false")
    check("operator denied on admin-only feed", run("check", tmp, "alice", {**one, "feed": "perm", "ttl_hours": None}, perm="write") == "proceed=false")
    edl.ACCESS_PATH.write_text(json.dumps({"temp": {}, "perm": {}}))
    check("a feed with no roles listed admits nobody", run("check", tmp, "alice", one, perm="admin") == "proceed=false")
    edl.ACCESS_PATH.write_text(json.dumps({"perm": BOTH}))
    check("a feed missing from access.json admits nobody", run("check", tmp, "alice", one, perm="admin") == "proceed=false")
    edl.ACCESS_PATH.write_text(json.dumps({"temp": {"users": ["Mallory@example.edu"]}}))
    check("a listed user is admitted without a role", run("check", tmp, "mallory", one, perm="none") == "proceed=true")
    edl.ACCESS_PATH.write_text(json.dumps(ACCESS))
    check("protected entry refuses whole request", run("check", tmp, "alice", {**base, "entries": ["45.155.205.233", "198.51.100.1"]}) == "proceed=false")
    check("bad ttl refused", run("check", tmp, "alice", {**base, "ttl_hours": 99999, "entries": ["45.155.205.233"]}) == "proceed=false")
    check("non-json refused", run("apply", tmp, "alice", None, body=b"{oops") == 400)
    check("non-object refused", run("apply", tmp, "alice", None, body=["hello"]) == 422)
    check("oversized body refused", run("apply", tmp, "alice", None, body=b" " * 70000) == 413)

    # Who is calling: only the platform's sign-in header for this tenant and application counts.
    check("no sign-in header is refused", api.handle("GET", "/api/me", {})[0] == 401)
    check("unreadable sign-in header is refused", api.handle("GET", "/api/me", {"X-MS-CLIENT-PRINCIPAL": "%%%"})[0] == 401)
    for label, hdr in (("another tenant", principal_header("alice", ["EDL.Admin"], tenant="9" * 8 + TENANT[8:])),
                       ("another application", principal_header("alice", ["EDL.Admin"], aud="3" * 8 + CLIENT[8:]))):
        check(f"sign-in for {label} is refused", api.handle("GET", "/api/me", {"X-MS-CLIENT-PRINCIPAL": hdr})[0] == 403)
    status, out = call("GET", "/api/me")
    me = json.loads(out)
    check("me reports user and permissions", status == 200 and me["user"] == "alice@example.edu"
          and me["can"] == {"view": True, "purge": True, "temp": True, "perm": False, "perimeter": True, "isolation": True,
                          "sources": False, "override": True, "policy": False})
    check("page is served to a signed-in user", call("GET", "/")[0] == 200 and b"EDL" in call("GET", "/")[1])
    check("policy is served", json.loads(call("GET", "/policy.json")[1])["feeds"][0]["id"] == "temp")
    check("unknown path is 404", call("GET", "/access.json")[0] == 404 and call("GET", "/../access.json")[0] == 404)
    check("viewing needs a role", call("GET", "/api/state", "mallory", [])[0] == 403 and call("GET", "/api/log", "mallory", [])[0] == 403)
    # Another site must not be able to ride on the user's session.
    check("post without the console header is refused", call("POST", "/api/requests", body=one, headers={"X-EDL-Console": ""})[0] == 403)
    check("post from another origin is refused", call("POST", "/api/requests", body=one, headers={"Origin": "https://evil.example"})[0] == 403)
    check("post as a form is refused", call("POST", "/api/requests", body=one, headers={"Content-Type": "text/plain"})[0] == 403)
    check("nothing written by check", temp() == "198.51.100.7\n45.9.148.3/32  # old\n")

    check("denied apply answers 403", run("apply", tmp, "mallory", {**base, "entries": ["45.155.205.233"]}) == 403)
    check("denied apply writes nothing", "45.155.205.233" not in temp())
    check("protected apply answers 422", run("apply", tmp, "alice", {**base, "entries": ["10.0.0.1"]}) == 422)

    status, out = call("POST", "/api/requests", body={**base, "entries": ["45.155.205.233", "45.9.148.3", "45.155.206.0/24", "45.155.205.233"]})
    applied = json.loads(out)
    check("apply answers with a summary", status == 200 and applied["ok"] and applied["summary"]["added"] == 2
          and applied["summary"]["already"] == 1)
    check("apply appends, keeps existing lines, skips duplicates",
          temp() == "198.51.100.7\n45.9.148.3/32  # old\n45.155.205.233\n45.155.206.0/24\n")
    ledger_path = store / "edl-ledger.json"
    ledger = json.loads(ledger_path.read_text())
    check("ledger records 3 entries", len(ledger["entries"]) == 3 and ledger["entries"][0]["added_by"] == "alice@example.edu"
          and ledger["entries"][0]["request"] == applied["id"])

    run("apply", tmp, "carol", {**base, "feed": "perm", "ttl_hours": None, "entries": ["185.220.101.4"]})
    check("perm apply", (store / "perm.txt").read_text() == "185.220.101.4\n")

    api.run_prune()
    check("prune keeps unexpired", "45.155.205.233" in temp())

    # Expire the first request, then renew one of its IPs: only the un-renewed ones should go.
    past = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).isoformat()
    ledger = json.loads(ledger_path.read_text())
    for e in ledger["entries"]:
        if e["feed"] == "temp":
            e["expires_at"] = past
    ledger_path.write_text(json.dumps(ledger))
    run("apply", tmp, "alice", {**base, "ttl_hours": 1, "entries": ["45.155.206.0/24"]})
    api.run_prune()
    check("prune removes expired, keeps renewed and untracked", temp() == "198.51.100.7\n45.155.206.0/24\n")
    check("perm untouched by prune", (store / "perm.txt").read_text() == "185.220.101.4\n")
    api.run_prune()
    check("prune is idempotent", temp() == "198.51.100.7\n45.155.206.0/24\n")

    # Isolation: organization addresses allowed there and nowhere else. It has no blob of its own:
    # every entry goes to the inbound list, the outbound list or both, created on first use.
    def blob(name):
        f = store / name
        return f.read_text() if f.exists() else ""
    iso = {**base, "feed": "isolation", "ttl_hours": 1, "directions": ["inbound"]}
    PURGE = {"v": 1, "action": "purge"}
    check("organization IP refused on temp", run("check", tmp, "alice", {**base, "entries": ["198.51.100.20"]}) == "proceed=false")
    check("organization IP accepted on isolation", run("check", tmp, "alice", {**iso, "entries": ["198.51.100.20"]}) == "proceed=true")
    check("private IP refused on isolation", run("check", tmp, "alice", {**iso, "entries": ["10.1.2.3"]}) == "proceed=false")
    check("isolation can be permanent", run("check", tmp, "alice", {**iso, "ttl_hours": None, "entries": ["45.155.1.7"]}) == "proceed=true")
    check("isolation without a duration is refused", run("check", tmp, "alice", {k: v for k, v in {**iso, "entries": ["45.155.1.7"]}.items() if k != "ttl_hours"}) == "proceed=false")
    check("temporary cannot be permanent", run("check", tmp, "alice", {**base, "ttl_hours": None, "entries": ["45.155.1.7"]}) == "proceed=false")
    check("isolation needs a direction",
          run("check", tmp, "alice", {**iso, "directions": [], "entries": ["198.51.100.20"]}) == "proceed=false"
          and run("check", tmp, "alice", {k: v for k, v in iso.items() if k != "directions"} | {"entries": ["198.51.100.20"]}) == "proceed=false")
    check("unknown direction refused",
          run("check", tmp, "alice", {**iso, "directions": ["sideways"], "entries": ["203.0.113.7"]}) == "proceed=false")
    check("directions refused on a feed without them",
          run("check", tmp, "alice", {**base, "directions": ["inbound"], "entries": ["45.9.9.9"]}) == "proceed=false")
    check("isolation blobs absent before first use", not blob("isolationinbound.txt") and not blob("isolationoutbound.txt"))
    run("apply", tmp, "alice", {**iso, "entries": ["198.51.100.20", "203.0.113.99"]})
    check("inbound blob created", blob("isolationinbound.txt") == "198.51.100.20\n203.0.113.99\n")
    check("outbound untouched by an inbound request", blob("isolationoutbound.txt") == "")
    check("no single isolation blob is written", not (store / "isolation.txt").exists())

    # Purge: only entries past their expiry go; active, permanent and hand-added entries stay.
    check("purge needs write", run("check", tmp, "mallory", None, body=PURGE, perm="read") == "proceed=false")
    check("purge authorized", run("check", tmp, "alice", None, body=PURGE) == "proceed=true")
    run("apply", tmp, "alice", None, body=PURGE)
    check("purge leaves unexpired entries", blob("isolationinbound.txt") == "198.51.100.20\n203.0.113.99\n")
    ledger = json.loads(ledger_path.read_text())
    for e in ledger["entries"]:
        if e["ip"] == "203.0.113.99":
            e["expires_at"] = past
    ledger_path.write_text(json.dumps(ledger))
    before_temp, before_perm = temp(), (store / "perm.txt").read_text()
    run("apply", tmp, "alice", None, body=PURGE)
    check("purge removes only the stale isolation entry", blob("isolationinbound.txt") == "198.51.100.20\n")
    check("purge leaves other feeds alone", temp() == before_temp and (store / "perm.txt").read_text() == before_perm)

    # Viewer edits: remove, add (validated), change reasons; then the snapshot the viewer reads.
    def edit(feed, **ops):
        return {"v": 1, "action": "edit", "feed": feed, **ops}
    (store / "perm.txt").write_text("185.220.101.4\n10.9.9.9\n203.0.113.50\n")
    check("edit needs feed permission", run("check", tmp, "alice", None, body=edit("perm", remove=["10.9.9.9"])) == "proceed=false")
    check("edit with protected add refused", run("check", tmp, "carol", None, body=edit("perm", add=[{"ip": "8.8.8.8", "reason": "x"}])) == "proceed=false")
    check("edit add needs a reason", run("check", tmp, "carol", None, body=edit("perm", add=[{"ip": "45.1.2.3", "reason": " "}])) == "proceed=false")
    check("empty edit refused", run("check", tmp, "carol", None, body=edit("perm")) == "proceed=false")
    check("malformed remove refused", run("check", tmp, "carol", None, body=edit("perm", remove=["1.2.3.4; rm"])) == "proceed=false")
    run("apply", tmp, "carol", None, body=edit(
        "perm", remove=["10.9.9.9", "203.0.113.50/32"], add=[{"ip": "45.1.2.3", "reason": "new row"}],
        reasons=[{"ip": "185.220.101.4", "reason": "tor exit, confirmed"}]))
    check("edit removes protected hand-added lines and adds the new row",
          (store / "perm.txt").read_text() == "185.220.101.4\n45.1.2.3\n")
    state = edl.build_state(edl.get_store(), policy)
    rows = {r["ip"]: r for r in state["feeds"]["perm"]}
    check("snapshot lists blob contents with reasons",
          list(rows) == ["185.220.101.4", "45.1.2.3"] and rows["185.220.101.4"]["reason"] == "tor exit, confirmed"
          and rows["45.1.2.3"]["reason"] == "new row" and rows["45.1.2.3"]["added_by"] == "carol@example.edu")
    check("snapshot marks hand-added lines untracked",
          [r["tracked"] for r in state["feeds"]["temp"]] == [False, True] and state["feeds"]["temp"][0]["reason"] == "")
    run("apply", tmp, "alice", None, body=edit("temp", reasons=[{"ip": "198.51.100.7", "reason": "legacy entry"}]))
    state = edl.build_state(edl.get_store(), policy)
    check("reason on a hand-added line adopts it without expiry",
          state["feeds"]["temp"][0] | {} == {**state["feeds"]["temp"][0], "reason": "legacy entry", "tracked": True, "expires_at": None})
    api.run_prune()
    check("adopted line is never pruned", "198.51.100.7" in temp())
    check("viewer cannot add rows to isolation",
          run("check", tmp, "alice", None, body=edit("isolation", add=[{"ip": "203.0.113.1", "reason": "x"}])) == "proceed=false")

    # Isolation directions end to end.
    run("apply", tmp, "alice", {**iso, "directions": ["outbound", "inbound"], "entries": ["203.0.113.7"]})
    run("apply", tmp, "alice", {**iso, "directions": ["inbound"], "entries": ["203.0.113.8"]})
    run("apply", tmp, "alice", {**iso, "directions": ["outbound"], "entries": ["203.0.113.9"]})
    check("inbound blob holds the inbound ones", blob("isolationinbound.txt") == "198.51.100.20\n203.0.113.7\n203.0.113.8\n")
    check("outbound blob holds the outbound ones", blob("isolationoutbound.txt") == "203.0.113.7\n203.0.113.9\n")
    ledger = json.loads(ledger_path.read_text())
    by_ip = {e["ip"]: e for e in ledger["entries"]}
    check("ledger records directions", by_ip["203.0.113.7"]["directions"] == ["inbound", "outbound"]
          and by_ip["203.0.113.9"]["directions"] == ["outbound"])
    check("ledger has no directions outside isolation",
          all("directions" not in e for e in ledger["entries"] if e["feed"] != "isolation"))
    state = edl.build_state(edl.get_store(), policy)
    rows = {r["ip"]: r for r in state["feeds"]["isolation"]}
    check("snapshot lists each isolation entry once, with directions",
          len(rows) == len(state["feeds"]["isolation"]) == 4
          and rows["203.0.113.7"]["directions"] == ["inbound", "outbound"] and rows["203.0.113.7"]["reason"] == "test"
          and rows["203.0.113.8"]["directions"] == ["inbound"] and rows["203.0.113.9"]["directions"] == ["outbound"])
    check("snapshot has no directions on other feeds", all("directions" not in r for r in state["feeds"]["temp"]))
    # A line put into a target blob by hand: a reason adopts it where it is; removal takes it out.
    (store / "isolationoutbound.txt").write_text(blob("isolationoutbound.txt") + "203.0.113.50\n")
    run("apply", tmp, "alice", None, body=edit("isolation", reasons=[{"ip": "203.0.113.50", "reason": "legacy"}]))
    check("adopting a hand-added line keeps it in its list", "203.0.113.50" in blob("isolationoutbound.txt")
          and "203.0.113.50" not in blob("isolationinbound.txt"))
    run("apply", tmp, "alice", None, body=edit("isolation", remove=["203.0.113.8", "203.0.113.50"]))
    check("viewer removal clears both lists",
          blob("isolationinbound.txt") == "198.51.100.20\n203.0.113.7\n" and blob("isolationoutbound.txt") == "203.0.113.7\n203.0.113.9\n")
    ledger = json.loads(ledger_path.read_text())
    for e in ledger["entries"]:
        if e["ip"] == "203.0.113.7":
            e["expires_at"] = past
    ledger_path.write_text(json.dumps(ledger))
    api.run_prune()
    check("expiry clears both lists",
          blob("isolationinbound.txt") == "198.51.100.20\n" and blob("isolationoutbound.txt") == "203.0.113.9\n")

    # Audit trail: one record per request, applied or refused, newest first.
    status, out = call("GET", "/api/log")
    records = json.loads(out)["records"]
    outcomes = {r["outcome"] for r in records}
    check("log lists applied, rejected and denied requests", status == 200 and {"applied", "rejected", "denied"} <= outcomes)
    check("log is newest first and hides object ids",
          [r["id"] for r in records] == sorted((r["id"] for r in records), reverse=True) and all("oid" not in r for r in records))
    check("log records who and what", any(r["user"] == "carol@example.edu" and r["action"] == "edit" and r["feed"] == "perm" for r in records))
    check("state is served", json.loads(call("GET", "/api/state")[1])["feeds"].keys() == {"temp", "perm", "perimeter", "isolation"})
    check("health reports storage", json.loads(call("GET", "/api/health")[1])["ok"] is True)

    # A feed blob that does not exist yet is created, by a request or by the health check and timers.

    # One-time policy override: private ranges into Isolation, only when the request asks for it.
    ovr = {**iso, "entries": ["10.20.30.40", "45.155.99.1"]}
    check("private address refused on isolation without the override", run("check", tmp, "alice", ovr) == "proceed=false")
    check("and accepted with it", run("check", tmp, "alice", {**ovr, "override": True}) == "proceed=true")
    check("override refused where the policy offers none",
          run("check", tmp, "alice", {**base, "override": True, "entries": ["10.20.30.40"]}) == "proceed=false")
    check("override does not reach other never-block ranges",
          run("check", tmp, "alice", {**iso, "override": True, "entries": ["8.8.8.8"]}) == "proceed=false")
    check("override refused when no entry needs it",
          run("check", tmp, "alice", {**iso, "override": True, "entries": ["45.155.99.1"]}) == "proceed=false")
    check("override must be true or false", run("check", tmp, "alice", {**ovr, "override": "yes"}) == "proceed=false")
    access.write_text(json.dumps({**ACCESS, "override": {"roles": ["EDL.Admin"]}}))
    check("the override has its own permission",
          run("apply", tmp, "alice", {**ovr, "override": True}) == 403 and "10.20.30.40" not in blob("isolationinbound.txt")
          and run("check", tmp, "alice", {**iso, "entries": ["45.155.99.1"]}) == "proceed=true")
    access.write_text(json.dumps(ACCESS))
    run("apply", tmp, "alice", {**ovr, "override": True})
    _led = {e["ip"]: e for e in json.loads(ledger_path.read_text())["entries"] if e["ip"] in ovr["entries"]}
    check("the ledger marks only the entry that needed the override",
          _led["10.20.30.40"].get("override") is True and "override" not in _led["45.155.99.1"] and "10.20.30.40" in blob("isolationinbound.txt"))
    run("apply", tmp, "alice", None, body=edit("isolation", remove=ovr["entries"]))
    check("an overridden entry is removed like any other", "10.20.30.40" not in blob("isolationinbound.txt"))

    # Perimeter: a permanent feed of its own, where the organization's ranges are allowed.
    # Isolation's optional list ("Allow basic services"): the same entries, same expiry, in appexception.txt.
    import ipaddress as _ip
    _feeds = {f["id"]: f for f in json.loads((ROOT / "app/policy.json").read_text())["feeds"]}
    org = [str(_ip.ip_network(_feeds["isolation"]["exempt"][0]).network_address + n) for n in (61, 62, 63)]
    check("perimeter and the optional list are in the policy", _feeds["perimeter"]["ttl"] is False
          and _feeds["perimeter"]["exempt"] == _feeds["isolation"]["exempt"]
          and [t["id"] for t in _feeds["isolation"]["targets"] if t.get("optional")] == ["appexception"])
    run("apply", tmp, "alice", {**base, "feed": "perimeter", "entries": [org[0], "45.155.88.1"]})
    check("perimeter takes organization and outside addresses", blob("perimeter.txt") == org[0] + "\n45.155.88.1\n")
    check("perimeter still refuses private ranges", run("check", tmp, "alice", {**base, "feed": "perimeter", "entries": ["10.1.2.3"]}) == "proceed=false")
    check("the optional list alone is not a direction",
          run("check", tmp, "alice", {**iso, "directions": ["appexception"], "entries": [org[1]]}) == "proceed=false")
    check("the optional list is refused on other feeds",
          run("check", tmp, "alice", {**base, "directions": ["appexception"], "entries": ["45.155.88.2"]}) == "proceed=false")
    inbound_before = blob("isolationinbound.txt")
    run("apply", tmp, "alice", {**iso, "directions": ["appexception", "inbound"], "entries": [org[1]]})
    run("apply", tmp, "alice", {**iso, "directions": ["outbound"], "entries": [org[2]]})
    check("ticked: listed in the direction and in appexception.txt",
          blob("appexception.txt") == org[1] + "\n" and org[1] in blob("isolationinbound.txt") and org[1] not in blob("isolationoutbound.txt"))
    check("not ticked: not in appexception.txt", org[2] in blob("isolationoutbound.txt") and org[2] not in blob("appexception.txt"))
    _entry = [e for e in json.loads(ledger_path.read_text())["entries"] if e["ip"] == org[1]][-1]
    check("the ledger records it with the same expiry", _entry["directions"] == ["inbound", "appexception"] and _entry["expires_at"])
    run("apply", tmp, "alice", None, body=edit("isolation", remove=[org[1], org[2]]))
    check("removing the entry removes it from appexception.txt too",
          blob("appexception.txt") == "" and blob("isolationinbound.txt") == inbound_before)

    os.environ["EDL_BLOB_TEMP"] = "missing.txt"
    status, out = call("POST", "/api/requests", body={**base, "entries": ["45.155.205.233"]})
    check("missing feed blob is created by the request", status == 200 and (store / "missing.txt").read_text() == "45.155.205.233\n")
    os.environ["EDL_BLOB_TEMP"], os.environ["EDL_BLOB_PERM"] = "fresh-temp.txt", "fresh-perm.txt"
    before = (store / "missing.txt").read_text()
    health = json.loads(call("GET", "/api/health")[1])
    check("health creates the missing feed blobs, empty", health["ok"] and set(health["created"]) >= {"fresh-temp.txt", "fresh-perm.txt"}
          and (store / "fresh-temp.txt").read_text() == "" and (store / "fresh-perm.txt").read_text() == "")
    check("existing blobs are left alone", (store / "missing.txt").read_text() == before
          and json.loads(call("GET", "/api/health")[1])["created"] == [])
    os.environ["EDL_BLOB_TEMP"] = "pruned.txt"
    api.run_prune()
    check("the timer creates a missing feed blob too", (store / "pruned.txt").read_text() == "")

print("FAILED" if failures else "py: all passed")
sys.exit(1 if failures else 0)
