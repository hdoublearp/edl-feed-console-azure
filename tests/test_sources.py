"""python3 tests/test_sources.py  -- the feed aggregator and the BGP ASN feeds, against a
temporary directory in place of blob storage. Nothing is fetched from the network: sources.http_get is replaced."""
import base64
import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from edl import api, core, sources  # noqa: E402

failures = 0
HOST = "edl.example"
TENANT, CLIENT = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


def check(name, cond):
    global failures
    if not cond:
        failures += 1
        print("FAIL", name)


def principal_header(login, roles):
    claims = [{"typ": "preferred_username", "val": f"{login}@example.edu"}, {"typ": "oid", "val": f"oid-{login}"},
              {"typ": "tid", "val": TENANT}, {"typ": "aud", "val": CLIENT}] + [{"typ": "roles", "val": r} for r in roles]
    return base64.b64encode(json.dumps({"auth_typ": "aad", "claims": claims}).encode()).decode()


def call(method, path, body=None, headers=None, roles=("EDL.Operator",), login="alice"):
    h = {"X-MS-CLIENT-PRINCIPAL": principal_header(login, roles), "Host": HOST, "X-Forwarded-For": "192.0.2.10:50123"}
    if method == "POST":
        h.update({"Content-Type": "application/json", "X-EDL-Console": "1", "Origin": "https://" + HOST})
    h.update(headers or {})
    status, _, out = api.handle(method, path, h, json.dumps(body).encode() if body is not None else b"")
    try:
        return status, json.loads(out)
    except ValueError:
        return status, out.decode()


# Two registries. In "arin", AS64500 and the range AS64510-64513 belong to organization
# aaaa; AS64501 belongs to bbbb. In "ripencc" the same ID text aaaa is a different
# organization, so its blocks must not leak into AS64500.
ARIN = """2.3|arin|1|9|19700101|20261210|-0500
arin|*|asn|*|3|summary
arin|US|asn|64500|1|20010920|assigned|aaaa
arin|US|asn|64501|1|20010920|assigned|bbbb
arin|US|asn|64510|4|20010920|assigned|aaaa
arin|US|asn|64520|1|20010920|reserved|aaaa
arin|US|ipv4|192.0.2.0|256|20010920|assigned|aaaa
arin|US|ipv4|100.20.0.0|768|20010920|allocated|aaaa
arin|US|ipv4|8.8.8.0|256|20010920|allocated|aaaa
arin|US|ipv4|44.0.0.0|16777216|20010920|allocated|aaaa
arin|US|ipv4|45.1.0.0|256|20010920|reserved|aaaa
arin|US|ipv4|46.1.0.0|256|20010920|assigned|bbbb
arin|US|ipv6|2001:db8::|32|20010920|allocated|aaaa
arin|US|ipv6|2600:1f00::|40|20010920|allocated|aaaa
arin||ipv4|47.0.0.0|256||available|
"""
RIPE = """2|ripencc|1|3|19700101|20261210|+0100
ripencc|NL|asn|64600|1|20010920|allocated|aaaa
ripencc|NL|ipv4|51.10.0.0|65536|20010920|allocated|aaaa
"""
web = {}        # url -> text, or an exception to raise


def fake_get(url, limit, dest=None):
    body = web.get(url)
    if body is None:
        raise sources.SourceError("The server answered HTTP 404.")
    if isinstance(body, Exception):
        raise body
    if dest:
        Path(dest).write_text(body)
        return None
    return body


with tempfile.TemporaryDirectory() as d:
    os.environ.update(EDL_LOCAL_DIR=str(Path(d) / "store"), EDL_CONTAINER="ioc", EDL_LEDGER_CONTAINER="edl-ledger",
                      EDL_TENANT_ID=TENANT, EDL_AUTH_CLIENT_ID=CLIENT, EDL_BLOB_TEMP="temporary.txt", EDL_BLOB_PERM="permanent.txt",
                      EDL_BLOB_ISOLATION_INBOUND="isolationinbound.txt", EDL_BLOB_ISOLATION_OUTBOUND="isolationoutbound.txt",
                      EDL_CACHE_DIR=str(Path(d) / "cache"), EDL_STORAGE_ACCOUNT="edlconsolestorage",
                      EDL_ASN_REGISTRIES="https://reg.example/arin,https://down.example/ripe|https://reg.example/ripe")
    os.environ.pop("EDL_SOURCES_ALLOW_LOCAL", None)
    os.environ.pop("EDL_DEV_USER", None)
    sources.http_get = fake_get
    store, policy = core.get_store(), core.Policy.load()
    protected = policy.data["protected"][0]["cidr"]

    # --- destinations the fetcher refuses
    for bad in ("http://127.0.0.1/x", "http://localhost:8766/api/state", "http://169.254.169.254/latest", "http://[::1]/x", "ftp://example.com/x"):
        try:
            sources.check_destination(bad)
            check(f"destination {bad} refused", False)
        except sources.SourceError:
            pass
    os.environ["EDL_SOURCES_ALLOW_LOCAL"] = "1"
    sources.check_destination("http://127.0.0.1/x")
    os.environ.pop("EDL_SOURCES_ALLOW_LOCAL")

    # --- importing: what is refused
    good = {"action": "import-add", "name": "drop", "url": "https://lists.example/drop.txt", "interval": 60}
    for label, change in (("bad name", {"name": "Drop List"}), ("path in name", {"name": "../x"}), ("asn-like name", {"name": "as64500"}),
                          ("own feed name", {"name": "temporary"}), ("no url", {"url": ""}), ("file url", {"url": "file:///etc/passwd"}),
                          ("credentials in url", {"url": "https://u:p@lists.example/x"}), ("interval too short", {"interval": 1}),
                          ("interval not a number", {"interval": "60"}), ("interval too long", {"interval": 999999})):
        status, out = call("POST", "/api/sources", {**good, **change})
        check(f"import refused: {label} ({status})", status == 422 and out["code"] == "rejected")
    check("change without console header refused", call("POST", "/api/sources", good, {"X-EDL-Console": ""})[0] == 403)
    check("unknown action refused", call("POST", "/api/sources", {"action": "nope"})[0] == 422)

    # --- importing: add, fetch, serve
    status, out = call("POST", "/api/sources", good)
    check("import added and fetched at once (the address answers 404 so far)", status == 200 and out["imports"][0]["file"] == "drop.txt"
          and "404" in out["imports"][0]["error"])
    check("people without a role on sources cannot change them", call("POST", "/api/sources", good, roles=())[0] == 403)
    check("settings are kept in the ledger container, feeds in the feed container",
          store.read("edl-ledger", "sources/sources.json")[0] and store.read("ioc", "sources/sources.json")[0] is None)
    check("duplicate import refused", call("POST", "/api/sources", good)[0] == 422)
    check("new import served empty before first fetch", store.read("ioc", "drop.txt")[0] == "")
    check("import is a feed file", api.feed_files(policy).get("drop.txt") == ("ioc", "drop.txt"))
    check("own feeds still listed", "temporary.txt" in api.feed_files(policy))
    web[good["url"]] = "\n".join([
        "﻿# a comment", "; another", "// and another", "",
        "45.155.1.7", "45.155.1.7", "45.155.2.9 ; SBL123", "5.6.7.9/24", "45.155.3.0/24,note", "11.0.0.0-11.0.0.255",
        "12.0.0.0/8", f"{protected}", "2001:db8:1::/48", "not-an-ip", "300.1.1.1", "<html>"]) + "\n"
    sources.change(store, lambda c: c["imports"][0].update(last_run=None))
    sources.run_due()
    text = store.read("ioc", "drop.txt")[0]
    imp = sources.load(store)["imports"][0]
    lines = text.split()
    check("import: plain entries kept, duplicates dropped", lines.count("45.155.1.7") <= 1 and "45.155.3.0/24" in lines)
    check("import: host bits normalized", "5.6.7.0/24" in lines)
    check("import: range turned into a CIDR", "11.0.0.0/24" in lines)
    check("import: broad range kept (no width limit for imported lists)", "12.0.0.0/8" in lines)
    check("import: never-block entry left out", protected not in lines and imp["skipped"].get("protected", 0) >= 1)
    check("import: junk counted", imp["skipped"].get("syntax") == 3)
    check("import: status recorded", imp["count"] == len(lines) and imp["last_ok"] and not imp["error"])
    check("import served through the console", call("GET", "/feeds/drop.txt")[1] == text)

    # a failing fetch keeps the last good copy; so does an answer with nothing usable in it
    def backdate(minutes):
        def fn(cfg):
            cfg["imports"][0]["last_run"] = sources.stamp(sources.now_utc() - dt.timedelta(minutes=minutes))
        sources.change(store, fn)
    sources.run_due()
    check("not fetched again before the interval", sources.load(store)["imports"][0]["last_run"] == imp["last_run"])
    backdate(61)
    web[good["url"]] = sources.SourceError("Could not fetch it: timed out")
    sources.run_due()
    imp = sources.load(store)["imports"][0]
    check("failed fetch: error recorded", "timed out" in imp["error"])
    check("failed fetch: last good copy kept", store.read("ioc", "drop.txt")[0] == text)
    backdate(61)
    web[good["url"]] = "<html><body>Sign in</body></html>\n"
    sources.run_due()
    check("unusable answer: last good copy kept", store.read("ioc", "drop.txt")[0] == text
          and "previous list was kept" in sources.load(store)["imports"][0]["error"])
    backdate(61)
    web[good["url"]] = "# nothing listed today\n"
    sources.run_due()
    check("empty list is a valid update", store.read("ioc", "drop.txt")[0] == "" and not sources.load(store)["imports"][0]["error"])

    # screening off: the never-block entry is kept
    web["https://lists.example/raw.txt"] = f"{protected}\n45.155.1.7\n"
    call("POST", "/api/sources", {**good, "name": "raw", "url": "https://lists.example/raw.txt", "screen": False})
    sources.run_due()
    check("screening off keeps everything", store.read("ioc", "raw.txt")[0].split() == [protected, "45.155.1.7"])

    # refresh now, then remove
    web[good["url"]] = "45.155.1.50\n"
    check("refresh accepted", call("POST", "/api/sources", {"action": "import-refresh", "name": "drop"})[0] == 200)
    check("refresh fetched", store.read("ioc", "drop.txt")[0] == "45.155.1.50\n")
    check("remove", call("POST", "/api/sources", {"action": "import-remove", "name": "drop"})[0] == 200)
    check("removed file is gone", store.read("ioc", "drop.txt")[0] is None and "drop.txt" not in api.feed_files(policy))
    check("remove twice refused", call("POST", "/api/sources", {"action": "import-remove", "name": "drop"})[0] == 422)

    # --- ASN feeds
    for bad in ("", "AS", "64500x", 0, 4294967295, True, None, "AS-64500"):
        check(f"asn refused: {bad!r}", call("POST", "/api/sources", {"action": "asn-add", "asn": bad})[0] == 422)
    web["https://reg.example/arin"], web["https://reg.example/ripe"] = ARIN, RIPE
    status, out = call("POST", "/api/sources", {"action": "asn-add", "asn": "AS64500", "label": "Example Org"})
    check("asn added", status == 200 and out["asns"][0]["file"] == "as64500.txt" and out["asns"][0]["busy"])
    check("asn duplicate refused", call("POST", "/api/sources", {"action": "asn-add", "asn": 64500})[0] == 422)
    for n in (64512, 64501, 64600, 64520, 65000):
        call("POST", "/api/sources", {"action": "asn-add", "asn": n})
    check("asn feed served empty before the first build", store.read("ioc", "as64500.txt")[0] == "")
    sources.run_due()
    cfg = sources.load(store)
    by = {a["asn"]: a for a in cfg["asns"]}
    feed = store.read("ioc", "as64500.txt")[0].split()
    check("asn: registered blocks listed", "192.0.2.0/24" in feed or by[64500]["skipped"].get("protected"))
    check("asn: address count that is not one CIDR is split", "100.20.0.0/23" in feed and "100.20.2.0/24" in feed)
    check("asn: broad block kept", "44.0.0.0/8" in feed)
    check("asn: ipv6 block listed", "2600:1f00::/40" in feed)
    check("asn: never-block overlap left out", "8.8.8.0/24" not in feed and by[64500]["skipped"].get("protected", 0) >= 1)
    check("asn: reserved block not listed", "45.1.0.0/24" not in feed)
    check("asn: other organization's block not listed", "46.1.0.0/24" not in feed)
    check("asn: same ID at another registry is another organization", "51.10.0.0/16" not in feed)
    check("asn: IPv4 before IPv6", feed.index("44.0.0.0/8") < feed.index("2600:1f00::/40"))
    check("asn: status", by[64500]["registry"] == "arin" and by[64500]["count"] == len(feed) and not by[64500]["error"])
    check("asn in a range record gets the same blocks", store.read("ioc", "as64512.txt")[0].split() == feed)
    check("asn: second organization", store.read("ioc", "as64501.txt")[0].split() == ["46.1.0.0/24"])
    check("asn: mirror used when the first address fails", store.read("ioc", "as64600.txt")[0].split() == ["51.10.0.0/16"] and by[64600]["registry"] == "ripencc")
    check("asn: reserved AS number is not followed", store.read("ioc", "as64520.txt")[0] == "" and "No registry" in by[64520]["error"])
    check("asn: unknown AS number is empty with a reason", store.read("ioc", "as65000.txt")[0] == "" and "No registry" in by[65000]["error"])
    check("asn feeds are feed files", api.feed_files(policy).get("as64500.txt") == ("ioc", "as64500.txt"))

    # nothing more to do until the daily time comes round; a download failure keeps the lists
    web["https://reg.example/arin"] = sources.SourceError("Could not fetch it: timed out")
    sources.run_due()
    check("asn: not rebuilt twice in a day", sources.load(store)["asn_last_run"] == cfg["asn_last_run"])
    for name in os.listdir(Path(d) / "cache"):
        os.remove(Path(d) / "cache" / name)       # no older copy to fall back on
    check("rebuild accepted", call("POST", "/api/sources", {"action": "asn-refresh"})[0] == 200)
    sources.run_due()
    by = {a["asn"]: a for a in sources.load(store)["asns"]}
    check("asn: failed download keeps the list", store.read("ioc", "as64500.txt")[0].split() == feed and "previous list was kept" in by[64500]["error"])
    check("asn: the registry that answered is still applied", not by[64600]["error"])
    web["https://reg.example/arin"] = ARIN.replace("arin|US|ipv4|100.20.0.0|768|", "arin|US|ipv4|100.30.0.0|256|")
    sources.change(store, lambda c: c.update(asn_last_run=sources.stamp(sources.now_utc() - dt.timedelta(days=2))))
    sources.run_due()
    feed = store.read("ioc", "as64500.txt")[0].split()
    check("asn: daily run picks up changes", "100.30.0.0/24" in feed and "100.20.0.0/23" not in feed)

    # daily time
    noon = dt.datetime(2026, 12, 10, 12, 0).astimezone()
    check("daily: earlier today", sources.last_daily("00:00", noon) == noon.replace(hour=0))
    check("daily: later today means yesterday", sources.last_daily("18:30", noon) == noon.replace(hour=18, minute=30) - dt.timedelta(days=1))
    check("daily: next", sources.next_daily("18:30", noon) == noon.replace(hour=18, minute=30))
    for bad in ("24:00", "7:00", "noon", 0):
        check(f"time refused: {bad!r}", call("POST", "/api/sources", {"action": "asn-time", "time": bad})[0] == 422)
    status, out = call("POST", "/api/sources", {"action": "asn-time", "time": "03:15"})
    check("time saved", status == 200 and out["asn_time"] == "03:15")

    check("asn removed", call("POST", "/api/sources", {"action": "asn-remove", "asn": "as64500"})[0] == 200
          and store.read("ioc", "as64500.txt")[0] is None)

    # --- listing and audit
    status, out = call("GET", "/api/sources")
    check("listing", status == 200 and out["feeds"] is None and out["feed_base"] == "https://edlconsolestorage.blob.core.windows.net/ioc/" and out["clock"] and len(out["asns"]) == 5)
    actions = [r["action"] for r in call("GET", "/api/log")[1]["records"]]
    for want in ("import-add", "import-remove", "asn-add", "asn-remove", "asn-time"):
        check(f"audited: {want}", want in actions)
    check("refused changes audited", any(r["outcome"] == "rejected" and r["action"] == "import-add" for r in call("GET", "/api/log")[1]["records"]))

print("sources: all passed" if not failures else f"sources: {failures} failed")
sys.exit(1 if failures else 0)
