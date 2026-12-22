"""Saving the policy from the console's policy editor.

The editor sends the whole policy as plain values. check() rebuilds it field by field,
so nothing the editor does not offer can be changed, and refuses anything that would
leave the validator unable to run. save() writes it as the next version and keeps
every earlier version, so any of them can be brought back.

Who may save is decided by the API (the EDL.Admin app role in this edition).
"""
import datetime as dt
import ipaddress
import json
import re

from . import core

ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,29}")
MAX_PROTECTED = 2000


class PolicyError(Exception):
    """The submitted policy was refused; the message is shown to the user."""


def _text(value, what, limit, required=True):
    if value is None and not required:
        return ""
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        raise PolicyError(f"{what} must be plain text on one line.")
    value = value.strip()
    if required and not value:
        raise PolicyError(f"{what} cannot be empty.")
    if len(value) > limit:
        raise PolicyError(f"{what} is longer than {limit} characters.")
    return value


def _number(value, what, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PolicyError(f"{what} must be a whole number from {low} to {high}.")
    return value


def _rows(value, what, low, high):
    if not isinstance(value, list) or not low <= len(value) <= high or not all(isinstance(r, dict) for r in value):
        raise PolicyError(f"{what} needs between {low} and {high} rows.")
    return value


def canonical(value, what="Range"):
    """An address or CIDR in the form the validators compare against."""
    if not isinstance(value, str) or not value.strip():
        raise PolicyError(f"{what} cannot be empty.")
    try:
        net = ipaddress.ip_network(value.strip(), strict=True)
    except ValueError:
        try:
            fixed = ipaddress.ip_network(value.strip(), strict=False)
        except ValueError:
            raise PolicyError(f"{value.strip()[:60]!r} is not an IP address or CIDR.")
        raise PolicyError(f"{value.strip()} has host bits set; did you mean {fixed}?")
    return str(net.network_address) if net.prefixlen == net.max_prefixlen else str(net)


def _ids(value, what):
    out, seen = [], set()
    for r in _rows(value, what, 1, 50):
        ident = r.get("id")
        if not isinstance(ident, str) or not ID_RE.fullmatch(ident.strip().lower()):
            raise PolicyError(f"{what}: a short name may use lower-case letters, digits, hyphens and underscores (at most 30).")
        ident = ident.strip().lower()
        if ident in seen:
            raise PolicyError(f"{what}: {ident} is listed twice.")
        seen.add(ident)
        out.append({"id": ident, "label": _text(r.get("label"), f"{what}: the label of {ident}", 60)})
    return out


def check(new, current):
    """Return the cleaned policy (without a version), or raise PolicyError."""
    if not isinstance(new, dict):
        raise PolicyError("The policy must be sent as an object.")
    out = dict(current)        # anything the editor does not offer stays as it is
    for key in ("updated_at", "updated_by"):
        out.pop(key, None)

    out["max_entries"] = _number(new.get("max_entries"), "Entries per request", 1, 5000)
    out["max_reason_length"] = _number(new.get("max_reason_length"), "Longest reason", 20, 2000)
    if not isinstance(new.get("allow_ipv6"), bool):
        raise PolicyError("Allow IPv6 must be on or off.")
    out["allow_ipv6"] = new["allow_ipv6"]
    widest = new.get("min_prefix") if isinstance(new.get("min_prefix"), dict) else {}
    out["min_prefix"] = {"v4": _number(widest.get("v4"), "Widest IPv4 range", 1, 32),
                         "v6": _number(widest.get("v6"), "Widest IPv6 range", 1, 128)}

    protected, seen = [], set()
    for r in _rows(new.get("protected"), "The never-block list", 1, MAX_PROTECTED):
        cidr = canonical(r.get("cidr"), "A never-block range")
        if cidr in seen:
            raise PolicyError(f"{cidr} is on the never-block list twice.")
        seen.add(cidr)
        protected.append({"group": _text(r.get("group"), f"The group of {cidr}", 60, required=False) or "Other",
                          "cidr": cidr, "label": _text(r.get("label"), f"The description of {cidr}", 120)})
    out["protected"] = protected

    hours, ttls = set(), []
    for r in _rows(new.get("ttl_hours"), "Block durations", 1, 30):
        h = _number(r.get("hours"), "A block duration (hours)", 1, 87600)
        if h in hours:
            raise PolicyError(f"The {h}-hour duration is listed twice.")
        hours.add(h)
        ttls.append({"hours": h, "label": _text(r.get("label"), f"The label of the {h}-hour duration", 40)})
    out["ttl_hours"] = sorted(ttls, key=lambda t: t["hours"])
    out["default_ttl_hours"] = _number(new.get("default_ttl_hours"), "The default duration", 1, 87600)
    if out["default_ttl_hours"] not in hours:
        raise PolicyError("The default duration must be one of the block durations.")

    out["categories"] = _ids(new.get("categories"), "Threat categories")
    out["sources"] = _ids(new.get("sources"), "Detection sources")

    # Feeds: names and exemptions can change; which feeds exist, whether they expire and
    # their lists cannot, because feed files and the ledger are tied to them.
    sent = {f.get("id"): f for f in new.get("feeds", []) if isinstance(f, dict)} if isinstance(new.get("feeds"), list) else {}
    feeds = []
    for f in current["feeds"]:
        s = sent.get(f["id"], f)
        feed = dict(f)
        feed["label"] = _text(s.get("label"), f"The name of the {f['id']} feed", 40)
        feed["hint"] = _text(s.get("hint"), f"The description of the {f['id']} feed", 120, required=False)
        exempt = s.get("exempt") or []
        if not isinstance(exempt, list):
            raise PolicyError(f"The exemptions of the {f['id']} feed must be a list of ranges.")
        clean = []
        for e in exempt:
            c = canonical(e, f"An exemption of the {f['id']} feed")
            if c not in seen:
                raise PolicyError(f"{c} is exempt in the {feed['label']} feed but is not on the never-block list. "
                                  "An exemption must match a never-block range exactly.")
            if c not in clean:
                clean.append(c)
        if clean:
            feed["exempt"] = clean
        else:
            feed.pop("exempt", None)
        # Ranges one request may override in this feed. The key is always kept, even empty,
        # so that an emptied list is not filled in again from the shipped policy.
        over = s.get("override") or []
        if not isinstance(over, list):
            raise PolicyError(f"The overridable ranges of the {f['id']} feed must be a list of ranges.")
        feed["override"] = []
        for e in over:
            c = canonical(e, f"An overridable range of the {f['id']} feed")
            if c not in seen:
                raise PolicyError(f"{c} can be overridden in the {feed['label']} feed but is not on the never-block list. "
                                  "It must match a never-block range exactly.")
            if c in clean:
                raise PolicyError(f"{c} is already allowed in the {feed['label']} feed; it cannot also need an override.")
            if c not in feed["override"]:
                feed["override"].append(c)
        if f.get("targets"):
            # Which lists a feed has cannot change. An optional one is a checkbox on the
            # request form; its name and the help text beside it can.
            sent_targets = s.get("targets") if isinstance(s.get("targets"), list) else []
            sent_targets = {t.get("id"): t for t in sent_targets if isinstance(t, dict)}
            targets = []
            for t in f["targets"]:
                t = dict(t)
                if t.get("optional"):
                    st = sent_targets.get(t["id"], t)
                    t["label"] = _text(st.get("label"), f"The name of the {t['id']} option", 40)
                    t["help"] = _text(st.get("help"), f"The help text of the {t['id']} option", 300, required=False)
                targets.append(t)
            feed["targets"] = targets
        feeds.append(feed)
    out["feeds"] = feeds
    try:
        core.Policy({**out, "version": 0})      # must load: the validator is built from it
    except Exception as e:
        raise PolicyError(f"The policy could not be loaded: {e}")
    return out


def _history_name(version):
    return f"{core.POLICY_HISTORY}v{int(version):06d}.json"


def history(store):
    """Saved versions, newest first: [{"version", "saved_by", "saved_at"}]."""
    out = []
    for name in store.list(core.POLICY_DIR, core.POLICY_HISTORY):
        try:
            rec = json.loads(store.read(core.POLICY_DIR, name)[0])
            out.append({"version": rec["version"], "saved_by": rec.get("saved_by", ""), "saved_at": rec.get("saved_at")})
        except (ValueError, TypeError, KeyError):
            continue
    return sorted(out, key=lambda r: -r["version"])[:200]


def version(store, number):
    """The policy as it was at one version, or None."""
    try:
        text = store.read(core.POLICY_DIR, _history_name(number))[0]
        return json.loads(text)["policy"] if text else None
    except (ValueError, TypeError, KeyError):
        return None


def _keep(store, data, saved_by, saved_at):
    name = _history_name(data["version"])
    if store.read(core.POLICY_DIR, name)[0] is None:
        record = {"version": data["version"], "saved_by": saved_by, "saved_at": saved_at, "policy": data}
        try:
            store.write(core.POLICY_DIR, name, json.dumps(record, indent=1) + "\n", None, "application/json")
        except core.Conflict:
            pass


def save(store, new, base_version, user):
    """Check and store `new` as the next version. base_version is the version the
    editor started from; if someone else saved in the meantime the save is refused."""
    current = core.Policy.load(fresh=True).data
    if base_version != current.get("version"):
        raise PolicyError(f"The policy was changed to version {current.get('version')} while you were editing. "
                          "Close the editor, open it again and repeat your changes.")
    data = check(new, current)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    data["version"] = int(current.get("version", 0)) + 1
    data["updated_at"], data["updated_by"] = now, user
    # Keep the version being replaced (the shipped policy the first time), then the new one.
    _keep(store, current, current.get("updated_by", "shipped with the console"), current.get("updated_at"))
    text = json.dumps(data, indent=1) + "\n"
    etag = store.read(core.POLICY_DIR, core.POLICY_FILE)[1]
    try:
        store.write(core.POLICY_DIR, core.POLICY_FILE, text, etag, "application/json")
    except core.Conflict:
        raise PolicyError("Someone else saved the policy at the same moment. Open the editor again and repeat your changes.")
    _keep(store, data, user, now)
    return data


def summary(old, new):
    """What changed, in counts, for the audit record."""
    before = {p["cidr"] for p in old["protected"]}
    after = {p["cidr"] for p in new["protected"]}
    other = [k for k in ("max_entries", "max_reason_length", "allow_ipv6", "min_prefix", "ttl_hours", "default_ttl_hours",
                         "categories", "sources", "feeds") if old.get(k) != new.get(k)]
    return {"action": "policy-save", "version": new["version"], "from_version": old.get("version"),
            "protected_added": sorted(after - before)[:200], "protected_removed": sorted(before - after)[:200],
            "settings_changed": other}
