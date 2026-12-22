"""python3 tests/test_console.py  -- the overview (feed statistics, live requests, stored
metrics) and the policy editor, against a temporary directory in place of blob storage."""
import base64
import urllib.parse
import uuid
import copy
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from edl import api, core, live, metrics, policy_edit  # noqa: E402

failures = 0
HOST = "edl.example"
TENANT, CLIENT = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


def check(name, cond):
    global failures
    if not cond:
        failures += 1
        print("FAIL", name)


ACCOUNT_ID = "/subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/edl-console-rg/providers/Microsoft.Storage/storageAccounts/edlfeeds"
OWNER = "/subscriptions/11111111-1111-1111-1111-111111111111/providers/Microsoft.Authorization/roleDefinitions/8e3af657-a8ff-443c-a75c-2fe8c4bcb635"
DATA_OWNER = OWNER[:-36] + "b7e6dc6d-f1e8-4753-8033-0f276bb0955b"      # Storage Blob Data Owner: does not count
CONTRIBUTOR = OWNER[:-36] + "b24988ac-6180-42a0-ab88-20f7382dd24c"
arm = {"calls": 0, "fail": False, "assignments": {}}      # login -> [(role definition, scope)]


def oid_of(login):
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, login))


def fake_arm(url):
    """Stands in for Azure Resource Manager: role assignments for one user at the storage account."""
    arm["calls"] += 1
    if arm["fail"]:
        raise OSError("timed out")
    assert url.startswith("https://management.azure.com" + ACCOUNT_ID + "/providers/Microsoft.Authorization/roleAssignments?"), url
    who = [login for login in arm["assignments"] if oid_of(login) in urllib.parse.unquote(url)]
    rows = [{"properties": {"roleDefinitionId": role, "scope": scope}} for login in who for role, scope in arm["assignments"][login]]
    if "page=2" in url:
        return {"value": rows[1:]}
    return {"value": rows[:1], "nextLink": url + "&page=2"} if len(rows) > 1 else {"value": rows}


def principal_header(login, roles):
    claims = [{"typ": "preferred_username", "val": f"{login}@example.edu"}, {"typ": "oid", "val": oid_of(login)},
              {"typ": "tid", "val": TENANT}, {"typ": "aud", "val": CLIENT}] + [{"typ": "roles", "val": r} for r in roles]
    return base64.b64encode(json.dumps({"auth_typ": "aad", "claims": claims}).encode()).decode()


def call(method, path, body=None, headers=None, roles=("EDL.Admin",), login="alice"):
    h = {"X-MS-CLIENT-PRINCIPAL": principal_header(login, roles), "Host": HOST, "X-Forwarded-For": "192.0.2.10:50123"}
    if method == "POST":
        h.update({"Content-Type": "application/json", "X-EDL-Console": "1", "Origin": "https://" + HOST})
    h.update(headers or {})
    status, _, out = api.handle(method, path, h, json.dumps(body).encode() if body is not None else b"")
    try:
        return status, json.loads(out)
    except ValueError:
        return status, out.decode()


def add(feed, entries, ttl, **extra):
    return call("POST", "/api/requests", {"v": 1, "feed": feed, "ttl_hours": ttl, "category": "c2", "source": "siem",
                                          "ticket": "", "reason": "test", "entries": entries, **extra})


with tempfile.TemporaryDirectory() as d:
    os.environ.update(EDL_LOCAL_DIR=str(Path(d) / "store"), EDL_CONTAINER="ioc", EDL_LEDGER_CONTAINER="edl-ledger",
                      EDL_TENANT_ID=TENANT, EDL_AUTH_CLIENT_ID=CLIENT, EDL_BLOB_TEMP="temporary.txt", EDL_BLOB_PERM="permanent.txt",
                      EDL_BLOB_ISOLATION_INBOUND="isolationinbound.txt", EDL_BLOB_ISOLATION_OUTBOUND="isolationoutbound.txt",
                      EDL_CACHE_DIR=str(Path(d) / "cache"), EDL_STORAGE_ACCOUNT="edlconsolestorage", WEBSITE_HOSTNAME=HOST)
    os.environ["EDL_STORAGE_RESOURCE_ID"] = ACCOUNT_ID
    os.environ.pop("EDL_DEV_STORAGE_OWNER", None)
    api.arm_get = fake_arm
    os.environ.pop("EDL_DEV_USER", None)
    store = core.get_store()
    for feed in ("temp", "perm"):
        store.write(*core.feed_location(feed), "", None)
    api._cache.clear()

    # --- overview: feed statistics
    check("add to temp", add("temp", ["45.155.1.7", "45.155.9.0/24"], 1)[0] == 200)
    check("add to temp, longer", add("temp", ["45.155.3.3"], 72)[0] == 200)
    check("add to perm", add("perm", ["45.155.2.7"], None)[0] == 200)
    check("add to isolation", add("isolation", ["45.155.4.4"], 24, directions=["inbound"])[0] == 200)
    api._cache.clear()
    status, ov = call("GET", "/api/overview")
    by = {f["file"]: f for f in ov["feeds"]}
    check("overview answers", status == 200 and ov["server"]["edition"] == "azure" and ov["server"]["fetch_stats"] is False
          and ["Storage account", "edlconsolestorage"] in ov["server"]["rows"])
    check("overview needs the view permission", call("GET", "/api/overview", roles=())[0] == 403 and call("GET", "/api/live", roles=())[0] == 403)
    check("overview: every feed file listed", {"temporary.txt", "permanent.txt", "isolationinbound.txt", "isolationoutbound.txt"} <= set(by))
    t = by["temporary.txt"]
    check("overview: temp counts", t["entries"] == 3 and t["pending"] == 3 and t["expiring_24h"] == 2 and t["next_expiry"] and t["expires"])
    check("overview: perm never expires", by["permanent.txt"]["entries"] == 1 and by["permanent.txt"]["pending"] == 0 and not by["permanent.txt"]["expires"])
    check("overview: isolation follows the direction", by["isolationinbound.txt"]["entries"] == 1 and by["isolationoutbound.txt"]["entries"] == 0)
    check("overview: totals", ov["totals"]["entries"] == 5 and ov["totals"]["pending"] == 4 and ov["totals"]["expiring_24h"] == 3
          and ov["totals"]["feeds"] == len(ov["feeds"]))
    # an entry whose time has passed but has not been pruned yet, and a line added by hand
    ledger = json.loads(store.read(*core.ledger_location())[0])
    ledger["entries"][0]["expires_at"] = "2020-01-01T00:00:00+00:00"
    store.write(*core.ledger_location(), json.dumps(ledger), store.read(*core.ledger_location())[1])
    folder, name = core.feed_location("temp")
    store.write(folder, name, store.read(folder, name)[0] + "45.155.5.5\n", store.read(folder, name)[1])
    api._cache.clear()
    t = {f["file"]: f for f in call("GET", "/api/overview")[1]["feeds"]}["temporary.txt"]
    check("overview: due and hand-added entries counted apart", t["entries"] == 4 and t["expired"] == 1 and t["pending"] == 2 and t["untracked"] == 1)

    # --- live requests and sessions (memory only)
    before = live.snapshot()["seq"]
    call("GET", "/api/state")
    call("GET", "/api/live")
    call("GET", "/api/overview")
    snap = live.snapshot(before)
    check("live: request recorded with its address and user",
          [(r["path"], r["client"], r["status"], r["user"]) for r in snap["recent"]] == [("/api/state", "192.0.2.10", 200, "alice@example.edu")])
    check("live: the overview's own polling is not listed", all(r["path"] not in live.QUIET for r in live.snapshot()["recent"]))
    status, lv = call("GET", "/api/live?since=" + str(snap["seq"]))
    check("live: since returns only newer requests", status == 200 and lv["recent"] == [] and lv["seq"] == snap["seq"])
    check("live: the session count is the people seen on this instance", lv["sessions"]["count"] == 1
          and lv["sessions"]["list"][0]["user"] == "alice@example.edu" and lv["sessions"]["list"][0]["method"] == "entra")
    call("GET", "/api/state", login="bob", roles=("EDL.Operator",), headers={"X-Forwarded-For": "[2001:db8::7]:4431, 10.0.0.1"})
    snap2 = live.snapshot()
    check("live: a second person is counted, and an IPv6 address is read without its port",
          api.sessions_view(snap2)["count"] == 2 and snap2["recent"][-1]["client"] == "2001:db8::7")
    live.record("feeds", "198.51.100.5", "GET", "/temporary.txt", 200, 1, feed="temporary.txt")
    live.record("feeds", "198.51.100.5", "GET", "/nope.txt", 404, 1)
    check("live: feed fetch counted per file", live.feed_fetches()["temporary.txt"]["count"] == 1 and live.snapshot()["feed_clients"] == 1)
    for i in range(live.MAX_RECENT + 50):
        live.record("feeds", f"203.0.113.{i % 250}", "GET", "/temporary.txt\x00<script>" + "x" * 500, 200, 1, feed="temporary.txt")
    snap = live.snapshot(limit=1000)
    check("live: only the last requests are kept", len(snap["recent"]) == live.MAX_RECENT and len(live._recent) == live.MAX_RECENT)
    check("live: paths are cut and cleaned", all(len(r["path"]) <= 120 and "\x00" not in r["path"] for r in snap["recent"]))
    check("live: remembered addresses are bounded", all(len(v) <= live.MAX_CLIENTS for v in live._seen.values()))

    # --- stored feed metrics
    check("metrics: first sample stored", metrics.sample(store, core.Policy.load()) is True)
    check("metrics: not sampled again within 15 minutes", metrics.sample(store, core.Policy.load()) is False)
    saved = json.loads(store.read(core.METRICS_DIR, core.METRICS_FILE)[0])
    check("metrics: entry counts stored", saved["samples"][-1][1]["temporary.txt"] == 4)
    check("metrics: fetch counts stored and cleared", saved["fetches"]["temporary.txt"] == live.MAX_RECENT + 51 and live.peek_unsaved() == {})
    live.record("feeds", "198.51.100.5", "GET", "/temporary.txt", 200, 1, feed="temporary.txt")
    metrics.sample(store, core.Policy.load(), force=True)
    api._cache.clear()
    t = {f["file"]: f for f in call("GET", "/api/overview")[1]["feeds"]}["temporary.txt"]
    check("metrics: overview shows the stored total and a trend", t["fetches"] == live.MAX_RECENT + 52 and t["trend"] == [4, 4] and t["last_client"] == "198.51.100.5")
    big = {"samples": [[i * 900, {"temporary.txt": i}] for i in range(metrics.MAX_SAMPLES + 40)], "fetches": {}}
    store.write(core.METRICS_DIR, core.METRICS_FILE, json.dumps(big), store.read(core.METRICS_DIR, core.METRICS_FILE)[1])
    metrics.sample(store, core.Policy.load(), force=True)
    kept = json.loads(store.read(core.METRICS_DIR, core.METRICS_FILE)[0])["samples"]
    trend = metrics.trends(store)[0]["temporary.txt"]
    check("metrics: a week is kept", len(kept) == metrics.MAX_SAMPLES and kept[-1][1]["temporary.txt"] == 4)
    check("metrics: the trend is thinned and ends on the newest sample", len(trend) <= metrics.TREND_POINTS + 1 and trend[-1] == 4)

    # --- policy editor
    # Who may edit: the Azure role Owner on the feed storage account, not an app role.
    rg = ACCOUNT_ID.split("/providers/")[0]
    arm["assignments"] = {
        "alice": [(CONTRIBUTOR, ACCOUNT_ID), (OWNER, rg)],                    # Owner inherited from the resource group
        "olga": [(OWNER, ACCOUNT_ID)],                                        # Owner on the account itself, app role Operator
        "bob": [(CONTRIBUTOR, ACCOUNT_ID), (DATA_OWNER, ACCOUNT_ID)],         # data role only
        "dave": [(OWNER, ACCOUNT_ID + "/blobServices/default/containers/ioc"),  # Owner of something inside or beside it
                 (OWNER, rg.replace("edl-console-rg", "other-rg"))],
    }
    api._owners.clear()     # answers are remembered for two minutes; alice was asked before she was an owner
    status, pv = call("GET", "/api/policy")
    shipped = pv["policy"]
    check("policy: shown with who may edit", status == 200 and pv["can_edit"] is True and pv["history"] == [] and shipped["version"] == 1)
    check("me: an owner inherited from the resource group may edit", call("GET", "/api/me")[1]["can"]["policy"] is True)
    check("me: an owner of the account with the Operator role may edit", call("GET", "/api/me", roles=("EDL.Operator",), login="olga")[1]["can"]["policy"] is True)
    check("me: an administrator who is not an owner may not", call("GET", "/api/me", login="bob")[1]["can"]["policy"] is False
          and call("GET", "/api/policy", login="bob")[1]["can_edit"] is False and "Owner" in call("GET", "/api/policy", login="bob")[1]["why_not"])
    check("me: owning a container or another resource group does not count", call("GET", "/api/me", login="dave")[1]["can"]["policy"] is False)
    check("me: someone with no assignment may not", call("GET", "/api/me", login="erin")[1]["can"]["policy"] is False)
    before = arm["calls"]
    call("GET", "/api/me"), call("GET", "/api/policy")
    check("owner check is cached per user", arm["calls"] == before)

    # A policy saved before Perimeter and the optional list existed gains them when it loads.
    _old = copy.deepcopy(shipped)
    _old["feeds"] = [f for f in _old["feeds"] if f["id"] != "perimeter"]
    _iso = next(f for f in _old["feeds"] if f["id"] == "isolation")
    _iso["targets"] = [t for t in _iso["targets"] if not t.get("optional")]
    _iso["exempt"] = _iso["exempt"][:1]
    del _iso["permanent_option"]
    del _iso["override"]
    _got = core.Policy(_old).data["feeds"]
    check("an older saved policy gains the new feed and option",
          [f["id"] for f in _got] == ["temp", "perm", "isolation", "perimeter"] and _got[3]["exempt"] == _iso["exempt"] and _got[3]["ttl"] is False
          and [t["id"] for t in _got[2]["targets"]] == ["inbound", "outbound", "appexception"] and _got[2]["permanent_option"] is True
          and _got[2]["override"] == ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"])
    check("and is left alone when loaded again", core.Policy(_old).data["feeds"] == _got)

    # The checker and the one-time override list.
    def _with_override(ranges, exempt=None):
        sent = json.loads(json.dumps(shipped))
        for f in sent["feeds"]:
            if f["id"] == "isolation":
                f["override"] = ranges
                if exempt is not None:
                    f["exempt"] = exempt
        try:
            return {f["id"]: f.get("override") for f in policy_edit.check(sent, shipped)["feeds"]}
        except policy_edit.PolicyError as e:
            return str(e)
    check("policy: the override list is kept for every feed, even empty",
          _with_override(["192.168.0.0/16"]) == {"temp": [], "perm": [], "perimeter": [], "isolation": ["192.168.0.0/16"]}
          and _with_override([])["isolation"] == [])
    check("policy: an overridable range must be on the never-block list", "not on the never-block list" in _with_override(["45.0.0.0/24"]))
    check("policy: a range cannot be both allowed and overridable", "cannot also need an override" in _with_override(["10.0.0.0/8"], exempt=["10.0.0.0/8"]))

    def edited(**changes):
        p = copy.deepcopy(shipped)
        p.update(changes)
        return p

    def save(policy, base=1):
        return call("POST", "/api/policy", {"base_version": base, "policy": policy})

    more = shipped["protected"] + [{"group": "Partners", "cidr": "45.155.1.0/24", "label": "Partner network"}]
    for label, bad in (
            ("host bits", edited(protected=shipped["protected"] + [{"cidr": "45.155.1.7/24", "label": "x"}])),
            ("not an address", edited(protected=shipped["protected"] + [{"cidr": "example.com", "label": "x"}])),
            ("duplicate range", edited(protected=shipped["protected"] + [dict(shipped["protected"][0])])),
            ("no description", edited(protected=shipped["protected"] + [{"cidr": "45.155.1.0/24", "label": " "}])),
            ("empty list", edited(protected=[])),
            ("markup in a label is only text, control characters are refused", edited(protected=shipped["protected"] + [{"cidr": "45.155.1.0/24", "label": "a\nb"}])),
            ("prefix out of range", edited(min_prefix={"v4": 40, "v6": 64})),
            ("prefix not a number", edited(min_prefix={"v4": "24", "v6": 64})),
            ("ipv6 switch not on/off", edited(allow_ipv6="yes")),
            ("default duration not offered", edited(default_ttl_hours=5)),
            ("duplicate duration", edited(ttl_hours=shipped["ttl_hours"] + [dict(shipped["ttl_hours"][0])])),
            ("bad category name", edited(categories=[{"id": "Bad Name", "label": "x"}])),
            ("no sources", edited(sources=[])),
            ("exemption that is not a never-block range", edited(feeds=[{**f, "exempt": ["45.155.77.0/24"]} for f in shipped["feeds"]])),
            ("not an object", "policy")):
        status, out = save(bad)
        check(f"policy refused: {label} ({status})", status == 422 and out["code"] == "rejected")
    check("policy: refusals changed nothing", core.Policy.load().data["version"] == 1 and store.read(core.POLICY_DIR, core.POLICY_FILE)[0] is None)
    check("policy: change without the console header refused", call("POST", "/api/policy", {"base_version": 1, "policy": shipped}, {"X-EDL-Console": ""})[0] == 403)
    check("policy: an administrator who is not an owner cannot save", call("POST", "/api/policy", {"base_version": 1, "policy": shipped}, login="bob")[0] == 403)
    arm["fail"] = True
    status, out = call("POST", "/api/policy", {"base_version": 1, "policy": shipped}, login="frank")
    check("policy: refused when the owner check cannot be made", status == 403 and "could not check" in out["message"]
          and call("GET", "/api/me", login="frank")[1]["can"]["policy"] is False)
    arm["fail"] = False
    check("policy: a failed check is not remembered", call("GET", "/api/me", login="frank")[1]["can"]["policy"] is False and oid_of("frank") in api._owners)
    saved_id = os.environ.pop("EDL_STORAGE_RESOURCE_ID")
    api._owners.clear()
    check("policy: refused when the storage account is not configured", call("POST", "/api/policy", {"base_version": 1, "policy": shipped})[0] == 403)
    os.environ["EDL_STORAGE_RESOURCE_ID"] = saved_id
    check("policy: nothing was saved by any of these", store.read(core.POLICY_DIR, core.POLICY_FILE)[0] is None)

    check("before: the address is accepted", core.Policy.load().validate("45.155.1.9")[0] is True)
    renamed = [{**f, "label": "Short-term" if f["id"] == "temp" else f["label"], "ttl": False, "id": f["id"]} for f in shipped["feeds"]]
    for _f in renamed:
        if _f.get("targets"):      # an option's name and help text can change; which lists a feed has cannot
            _f["targets"] = [{**t, "label": "Keep basics", "help": " Web and DNS stay open. ", "optional": False} if t.get("optional")
                             else {**t, "label": "Sideways"} for t in _f["targets"]] + [{"id": "extra", "label": "Extra", "optional": True}]
    status, out = save(edited(protected=more, max_entries=250, feeds=renamed + [{"id": "extra", "label": "Extra", "ttl": True}],
                              version=99, something_else="ignored"))
    new = out.get("policy", {})
    check("policy saved as version 2", status == 200 and new["version"] == 2 and new["updated_by"] == "alice@example.edu" and new["max_entries"] == 250)
    check("policy: feeds can be renamed but not added or changed in kind",
          [f["id"] for f in new["feeds"]] == ["temp", "perm", "perimeter", "isolation"] and new["feeds"][0]["label"] == "Short-term" and new["feeds"][0]["ttl"] is True)
    _t = {t["id"]: t for t in next(f for f in new["feeds"] if f["id"] == "isolation")["targets"]}
    check("policy: an option's name and help text can change, nothing else about a feed's lists",
          list(_t) == ["inbound", "outbound", "appexception"] and _t["inbound"]["label"] == "Inbound"
          and _t["appexception"] == {"id": "appexception", "label": "Keep basics", "optional": True, "help": "Web and DNS stay open."})
    check("policy: fields the editor does not offer are not taken", "something_else" not in new)
    check("policy: the validator follows at once", core.Policy.load().validate("45.155.1.9")[:2] == (False, "protected"))
    check("policy: the page gets the new version", call("GET", "/policy.json")[1]["version"] == 2)
    check("policy: requests are checked against it", add("temp", ["45.155.1.9"], 1)[0] == 422)
    check("policy: both versions kept", [h["version"] for h in out["history"]] == [2, 1] and out["history"][1]["saved_by"] == "shipped with the console")
    check("policy: stored in the ledger container", store.read("edl-ledger", "policy/policy.json")[0] and store.read("edl-ledger", "policy/history/v000002.json")[0])
    check("policy: saving from a stale editor refused", save(edited(max_entries=50), base=1)[0] == 422)
    status, old = call("GET", "/api/policy?version=1")
    check("policy: an earlier version can be read", status == 200 and old["policy"]["protected"] == shipped["protected"])
    check("policy: a version that was never saved is not found", call("GET", "/api/policy?version=7")[0] == 404
          and call("GET", "/api/policy?version=x")[0] == 404)
    status, out = save(old["policy"], base=2)
    check("policy: bringing version 1 back makes version 3", status == 200 and out["policy"]["version"] == 3
          and core.Policy.load().validate("45.155.1.9")[0] is True)
    log = call("GET", "/api/log")[1]["records"]
    saves = [r for r in log if r["action"] == "policy-save"]
    check("policy: saves and refusals audited", sum(r["outcome"] == "applied" for r in saves) == 2
          and any(r["outcome"] == "rejected" for r in saves) and any(r["outcome"] == "denied" for r in saves))
    applied = [r for r in saves if r["outcome"] == "applied"][-1]["summary"]
    check("policy: audit says what changed", applied["protected_added"] == ["45.155.1.0/24"] and "max_entries" in applied["settings_changed"])
    store.write(core.POLICY_DIR, core.POLICY_FILE, "{not json", store.read(core.POLICY_DIR, core.POLICY_FILE)[1])
    check("policy: an unreadable saved policy falls back to the shipped one", core.Policy.load().data["version"] == 1)

print("console: all passed" if not failures else f"console: {failures} failed")
sys.exit(1 if failures else 0)
