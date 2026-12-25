#!/usr/bin/env python3
"""backbar_report.py -- print the A11 report for a copy.

The report tells the owner, for one copy, what the platform enforces (E),
what it only states (S) and what it leaves to the app (A), one line each,
in the words of A11 in spec/backbar-yaml/v1/README.md.

    backbar_report.py backbar.yaml [backbar-decisions.yaml] [--runtime FILE]
                      [--format text|json] [--copy NAME]
    backbar_report.py --summary backbar.yaml backbar-decisions.yaml
                      [--previous backbar.yaml [backbar-decisions.yaml]]
    backbar_report.py --summary --old-root DIR --new-root DIR

--runtime names a JSON file with the facts only a running server knows (the
keys are listed in spec/backbar-yaml/v1/REPORT.md). A row that needs one of
them says NOT_KNOWN when the file does not carry it. --summary prints the
one line the hold alert carries (A7.1, step 3).

The two files are read and checked by backbarlib.py, the reader that
check-backbar.py uses. Exit status: 0 on success, 1 when a file is refused,
2 when the report cannot run.
"""
import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

NOT_KNOWN = "Not known yet: the running server has not supplied this."
JSON_VERSION = 1
SOURCE_DECLARATION, SOURCE_DECISIONS, SOURCE_RUNTIME = "backbar.yaml", "backbar-decisions.yaml", "runtime"

# Two lines the owner approved on 17 December 2026 (round 23). Each is written here and nowhere else in the code.
DIRECTORY_LINE = "Reads the members of these groups even when nobody is signed in: {groups}."
MEMORY_LINE = "Memory each container may use: {ceilings}."  # the ceilings are MiB, printed as MB as approved

# Each report line, in A11's order, with the machine name of its row.
ROWS = (
    "waiting-change", "no-administrator-key", "health-information", "missing-feature", "nothing-kept",
    "not-backed-up", "trusts-every-container", "data-class", "who-may-reach", "identity-source",
    "within-the-site", "public-parts", "openings", "loopback", "network-readers", "emergency-cards", "framing", "webhooks",
    "outbound", "refused-outbound", "browser", "email", "directory", "retention", "storage-and-backup",
    "own-image-files", "health", "memory", "protections-without", "sign-in-limits", "login", "declaration-writer",
    "approval", "cookies",
)

CAPABILITY_LINES = {
    "CHOWN": "can change the owner of files in its own folders",
    "DAC_OVERRIDE": "can read and change any file in its own folders, whoever owns the file",
    "FOWNER": "can change the permissions of any file in its own folders",
    "FSETID": "can keep special permission marks on files it changes in its own folders; "
              "under no-new-privileges the marks grant nothing",
    "KILL": "can stop any of its own processes",
    "SETUID": "can run its own processes as another user inside its container",
    "SETGID": "can run its own processes in another group inside its container",
}
MARKS = {"E", "S", "A", "E/A", "E/S"}


# The settings known to restrict a product's header sign-in to one source address (A4).
SOURCE_SETTINGS = {"GF_AUTH_PROXY_WHITELIST"}


def load_lib():
    path = Path(__file__).resolve().parent / "backbarlib.py"
    spec = importlib.util.spec_from_file_location("backbarlib", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lib = load_lib()


ABSENT = object()  # a key a row does not carry, as distinct from null (a grant the row needs and lacks)


class Row:
    def __init__(self, row, subject, line, mark, partial=False, known=True, request=ABSENT, grant=ABSENT,
                 observed=None, source=None):
        assert mark in MARKS, mark
        self.row, self.subject, self.line, self.mark, self.partial, self.known = row, subject, line, mark, partial, known
        self.request, self.grant, self.observed, self.source = request, grant, observed or {}, source
        self.has_decisions = False

    def sources(self):
        """The inputs the row reads: the copy's backbar.yaml, the decisions file when the row carries a grant and
        there is one, and the runtime file when the row used a value from it or needed one it lacked."""
        if self.source is not None:
            return list(self.source)
        out = [SOURCE_DECLARATION]
        if self.grant is not ABSENT and self.has_decisions:
            out.append(SOURCE_DECISIONS)
        if self.observed or not self.known:
            out.append(SOURCE_RUNTIME)
        return out

    def as_json(self):
        out = {"row": self.row, "subject": self.subject, "line": self.line, "mark": self.mark,
               "partial": self.partial, "known": self.known}
        if self.request is not ABSENT:
            out["request"] = self.request
        if self.grant is not ABSENT:
            out["grant"] = self.grant
        if self.observed:
            out["observed"] = self.observed
        out["source"] = self.sources()
        return out

    def as_text(self):
        mark = self.mark + (", partial" if self.partial else "")
        return f"[{mark}] {self.line}"


def unknown(row, subject, mark, partial=False, **kw):
    return Row(row, subject, f"{subject}: {NOT_KNOWN}", mark, partial, known=False, **kw)


# --- small helpers over the declaration and decisions --------------------------------

def join(items):
    return ", ".join(items)


def containers(d):
    """(name, services entry or None) for the web service and each service."""
    out = [("web", None)]
    out += [(s["name"], s) for s in d.get("services", [])]
    return out


def folders(d):
    """(container, folder entry, own_image) for every folder the copy declares. A third-party product's main
    container counts as a container with its own image (A4); a service with its own image does too."""
    for e in d.get("storage", []):
        yield "web", e
    for s in d.get("services", []):
        for e in s.get("storage", []):
            yield s["name"], e


def container_image(d, name):
    if name == "web":
        return None
    for s in d.get("services", []):
        if s["name"] == name:
            return s["image"]


def reader_routes(d, kind):
    return [r["path"] for r in d.get("routes", []) if kind in r.get("readers", ["person"])]


def who_phrase(who):
    if who == "public":
        return "everyone"
    if who == "user":
        return "everyone with the app's user role"
    return f"the {who} role"


def needs_phrase(who):
    return "no sign-in" if who == "public" else f"the {who} role"


def memory_phrase(size):
    """A memory size (A2.6) as the report writes it, always in MiB and printed as MB, as the owner approved: 256m is
    256 MB, 1g is 1024 MB and 16384k is 16 MB. A ceiling that is not a whole MiB is rounded up to two decimal places,
    so the line never shows less than the ceiling (round 24, I1)."""
    hundredths = -(-lib.memory_bytes(size) * 100 // (1 << 20))
    whole, frac = divmod(hundredths, 100)
    return f"{whole} MB" if not frac else f"{whole}.{frac:02d}".rstrip("0") + " MB"


def container_word(name):
    return f"container {name}"


def day(date):
    y, m, dd = date.split("-")
    months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December"]
    return f"{int(dd)} {months[int(m) - 1]} {y}"


def whole_site_route(d):
    for r in d.get("routes", []):
        if r["path"] == "/**" and r["methods"] == ["any"]:
            return r


def opening_context(d, x):
    """(route, enclosing route) for each opening that is not public or a webhook (those have rows of their own)."""
    routes = d.get("routes", [])
    flags = lib.openings(routes, x)
    out = []
    for r, is_open in zip(routes, flags):
        if not is_open or r["who"] in ("public", "webhook"):
            continue
        around = [c for c in routes if c is not r and c["who"] != r["who"]
                  and (c["path"] == r["path"] or lib._contains_written(c["path"], r["path"]))]
        if around:
            out.append((r, max(around, key=lambda c: len(c["path"]))))
    return out


def folder_name(path):
    return path[:-3] if path.endswith("/**") else path


def grant_objects(x):
    """Every grant of a decisions file as plain JSON: its kind, the target it names (null when it names none),
    its reason, and the few extra values that tell two grants of one kind apart."""
    g = (x or {}).get("grants", {})
    out = []

    def put(kind, target, e, **extra):
        out.append({"kind": kind, "target": target, "why": e.get("why", ""), **extra})

    if "data" in g:
        put("data", g["data"].get("class"), g["data"])
    if "loopback" in g:
        put("loopback", g["loopback"]["copy"], g["loopback"], port=g["loopback"]["port"])
    for e in g.get("public", []):
        put("public", e["path"], e, methods=e.get("methods", []))
    for e in g.get("webhooks", []):
        put("webhook", e["path"], e, methods=e.get("methods", []))
    if "network" in g.get("readers", {}):
        put("network-readers", g["readers"]["network"]["networks"], g["readers"]["network"])
    if "card" in g.get("readers", {}):
        put("card-readers", None, g["readers"]["card"])
    ob = g.get("outbound")
    if isinstance(ob, dict):
        put("outbound", "any", ob)
    for e in ob if isinstance(ob, list) else []:
        put("outbound", e["host"], e)
    b = g.get("browser", {})
    for e in b.get("hosts", []):
        put("browser-host", e["host"], e)
    if "inline_scripts" in b:
        put("inline-scripts", None, b["inline_scripts"])
    if "inline_styles" in b:
        put("inline-styles", None, b["inline_styles"])
    if "framable" in b:
        put("framing", b["framable"].get("copies", []), b["framable"])
    if "email" in g:
        put("email", None, g["email"])
    for e in g.get("directory", []):
        put("directory", e["group"], e)
    for e in g.get("max_body", []):
        put("max-body", e["path"], e, size=e.get("size"))
    res = g.get("resources", {})
    if "memory" in res:
        put("memory", "web", res, size=res["memory"])
    for name, size in res.get("services", {}).items():
        put("memory", name, res, size=size)
    if "third_party" in g:
        put("third-party", None, g["third_party"])
    for e in g.get("relax", []):
        put("relax", e.get("service", "web"), e, relax=e.get("relax", []), capabilities=e.get("capabilities", []))
    for e in g.get("unbacked", []):
        put("unbacked", e["path"], e, container="web" if e["service"] == "app" else e["service"])
    return out


def observe(rt, *keys):
    """The runtime values among keys that the file carries."""
    return {k: rt[k] for k in keys if k in rt}


def service_scope(name, **parts):
    """A request drawn from one container's part of backbar.yaml: the service's name, when it is a service."""
    return ({"service": name} if name != "web" else {}) | parts


# --- the rows ------------------------------------------------------------------------------

def build_rows(d, x, rt):
    has_decisions = x is not None
    x = x or {}
    grants = x.get("grants", {})
    G = grant_objects(x)

    def pick(kind, pred=lambda g: True):
        return [g for g in G if g["kind"] == kind and pred(g)]

    def need(*found):
        """The grants a row needs, as a list, or null when it needs some and none exists."""
        flat = [g for f in found for g in f]
        return flat or None
    third = lib.is_third_party(x)
    verified = bool(rt.get("verified", False))
    rows = []

    def add(*args, **kw):
        rows.append(Row(*args, **kw))

    def route_grant(r, third_party=False, site_wide=False):
        """The grants one route asks for, null when it asks and none exists, and absent when it asks for none."""
        asks, found = third_party, [pick("third-party")] if third_party else []
        if r["who"] in ("public", "webhook"):
            asks = True
            found.append(pick("public" if r["who"] == "public" else "webhook", lambda g: g["target"] == r["path"]))
        if "network" in r.get("readers", []):
            asks = True
            found.append(pick("network-readers"))
        size = r.get("max_body") or (d.get("max_body") if site_wide else None)
        if size and lib.size_bytes(size) > lib.MAX_BODY_UNGRANTED:
            asks = True
            found.append(pick("max-body", lambda g: g["target"] == r["path"]))
        return need(*found) if asks else ABSENT

    cls = d["data"]["class"]
    if cls == "health" and not verified:
        why = grants.get("data", {}).get("why", "")
        add("health-information", "Health information in an app that is not verified", f"Holds health information without record-level checks. "
            f"Reason: {why}", "E", request={"data": {"class": cls}}, grant=need(pick("data")),
            observed=observe(rt, "verified"))

    for feature in rt.get("missing_features", []):
        if feature == "network_readers":
            paths = reader_routes(d, "network")
            add("missing-feature", "A feature the app depends on is missing",
                "Running without network readers, which it depends on. Readers on a granted network are shown "
                f"the sign-in page at: {join(paths)}.", "E",
                request={"routes": [r for r in d.get("routes", []) if "network" in r.get("readers", ["person"])]},
                grant=need(pick("network-readers")), observed=observe(rt, "missing_features"))
        elif feature == "cards":
            paths = [r["path"] for r in d.get("routes", []) if "card_page" in r]
            add("missing-feature", "A feature the app depends on is missing",
                "Running without emergency cards, which it depends on. Card holders are shown the sign-in page "
                f"at: {join(paths)}.", "E",
                request={"routes": [r for r in d.get("routes", []) if "card_page" in r],
                         "roles": [r for r in d.get("roles", []) if r.get("card")]},
                grant=need(pick("card-readers")), observed=observe(rt, "missing_features"))
        elif feature == "directory":
            groups = [e["group"] for e in d.get("directory", [])]
            add("missing-feature", "A feature the app depends on is missing",
                f"Running without the directory, which it depends on. The groups it reads are: {join(groups)}.",
                "E", request={"directory": d.get("directory", [])}, grant=need(pick("directory")),
                observed=observe(rt, "missing_features"))

    for name, s in containers(d):
        image = container_image(d, name)
        if image and lib.is_database_engine(image) and not any(e["kind"] == "data" for e in s.get("storage", [])):
            add("nothing-kept", "Nothing kept", f"Container {name} keeps nothing between restarts.", "E",
                request=service_scope(name, image=image))

    unbacked = {("web" if u["service"] == "app" else u["service"], u["path"]): u["why"]
                for u in grants.get("unbacked", [])}
    for name, e in folders(d):
        if e["kind"] == "data" and e.get("backup") == "none":
            why = unbacked.get((name, e["path"]), "")
            add("not-backed-up", "Data not backed up",
                f"The platform does not back up {e['path']} of container {name}. Reason: {why}", "E",
                request=service_scope(name, storage=[e]),
                grant=need(pick("unbacked", lambda g: g["container"] == name and g["target"] == e["path"])))

    env = (d.get("run") or {}).get("environment", {})
    reads_header = any(str(v).lower() in ("remote-user", "remote-email") for v in env.values())
    # Only a setting known to restrict the product's header sign-in to a source counts (round 20, T1):
    # Gitea's REVERSE_PROXY_TRUSTED_PROXIES names an address and restricts nothing.
    # The value must be exactly the proxy's address: "${BACKBAR_PROXY_ADDRESS}/0" or a list beside 0.0.0.0/0 widens it.
    names_proxy = any(k in SOURCE_SETTINGS and str(v).strip() == "${BACKBAR_PROXY_ADDRESS}" for k, v in env.items())
    if third and reads_header and d.get("services") and not names_proxy:
        add("trusts-every-container", "A product that trusts headers from every container",
            "Every container of this copy can sign in to the product as any person.", "A",
            request={"run": {"environment": {k: v for k, v in env.items()
                                             if str(v).lower() in ("remote-user", "remote-email")}}},
            grant=need(pick("third-party")))

    if cls == "none":
        add("data-class", "Data class", "Holds no personal information.", "E", request={"data": {"class": cls}})
    elif cls == "personal":
        add("data-class", "Data class", "Holds personal information.", "E", request={"data": {"class": cls}},
            grant=need(pick("data")))
    elif verified:
        add("data-class", "Data class", "Holds health information.", "E", request={"data": {"class": cls}},
            grant=need(pick("data")), observed=observe(rt, "verified"))

    # Who may reach it.
    whole = whole_site_route(d)
    if third and whole is not None:
        if whole["who"] == "public":
            add("who-may-reach", "Who may reach it", "The whole site is public.", "E", request={"routes": [whole]},
                grant=route_grant(whole, third_party=True, site_wide=True))
        else:
            role = "the user role" if whole["who"] == "user" else f"the {whole['who']} role"
            add("who-may-reach", "Who may reach it",
                f"Everyone with {role} may reach the whole site; the product decides access within it.", "E",
                request={"routes": [whole]}, grant=route_grant(whole, third_party=True, site_wide=True))
    for r in d.get("routes", []):
        if r is whole or r["who"] in ("public", "webhook"):
            continue
        extra = ""
        if r.get("readers") and r["readers"] != ["person"]:
            extra = f", also to readers from: {join(r['readers'])}"
        add("who-may-reach", "Who may reach it",
            f"{r['path']} is for {who_phrase(r['who'])}, with {join(r['methods'])}{extra}.", "E",
            request={"routes": [r]}, grant=route_grant(r))

    # Where identity comes from (A3, A4): only a copy that takes the proxy's sign-in and receives
    # BACKBAR_PROXY_ADDRESS has this line.
    # A copy that is not rendered from its backbar.yaml never receives that address, so it has no line; the
    # runtime file must say that the copy was rendered from it.
    takes_proxy = rt.get("rendered_from_backbar_yaml") is True \
        and any(r["who"] not in ("public", "webhook") for r in d.get("routes", [])) \
        and d.get("login") != "own"
    if third:
        takes_proxy = takes_proxy and names_proxy
    if takes_proxy:
        identity = {"request": {"routes": [r for r in d.get("routes", []) if r["who"] not in ("public", "webhook")]},
                    "observed": observe(rt, "rendered_from_backbar_yaml", "proxy_address")}
        if third:
            identity["grant"] = need(pick("third-party"))
        mark = "E" if verified and not third else "A"
        if "proxy_address" in rt:
            add("identity-source", "Where identity comes from",
                f"The app accepts the sign-in only from the proxy at {rt['proxy_address']}.", mark, **identity)
        else:
            rows.append(unknown("identity-source", "Where identity comes from", mark, **identity))

    # Within the site, record access.
    if third:
        add("within-the-site", "Within the site", "Decides its own access within the site.", "A",
            grant=need(pick("third-party")))
    elif verified:
        add("within-the-site", "Record access", "Who may read each record is checked.", "E",
            observed=observe(rt, "verified"))
    else:
        add("within-the-site", "Within the site", "Who may read each record is not checked.", "A",
            observed=observe(rt, "verified"))

    # Public parts.
    publics = [r for r in d.get("routes", []) if r["who"] == "public" and r is not whole]
    if publics:
        # Several methods at one address can have separate approved reasons.
        public_grants = {r["path"]: [] for r in publics}
        for grant in pick("public"):
            if grant["target"] in public_grants:
                public_grants[grant["target"]].append(grant)
        reasons = []
        for path, matching in public_grants.items():
            if not matching:
                reasons.append(path)
            for grant in matching:
                scope = path if len(matching) == 1 else f"{path}, {join(grant['methods'])}"
                reasons.append(f"{grant['why']} ({scope})" if grant["why"] else scope)
        add("public-parts", "Public parts",
            f"These parts are public: {join(public_grants)}, because {'; '.join(reasons)}. Only the exact "
            "spelling of each path is public.", "E", request={"routes": publics},
            grant=need(*public_grants.values()))

    for r, c in opening_context(d, x):
        add("openings", "Openings for a role",
            f"{r['path']} is open to {who_phrase(r['who'])} inside {folder_name(c['path'])}, which needs "
            f"{needs_phrase(c['who'])}. Only the exact spelling is open.", "E", request={"routes": [r, c]})

    if "loopback" in grants:
        local = grants["loopback"]
        # Provisional wording for approval before activation.
        add("loopback", "Local port",
            f"Programs on this server may reach {local['copy']} on 127.0.0.1:{local['port']} "
            f"without passing through the proxy's sign-in check. The reason is {local['why']}.", "E",
            grant=need(pick("loopback")), source=[SOURCE_DECISIONS])

    readers = grants.get("readers", {})
    if "network" in readers:
        add("network-readers", "Network readers",
            f"Admits readers from these networks, on every route that admits network readers: "
            f"{join(readers['network']['networks'])}.", "E",
            request={"routes": [r for r in d.get("routes", []) if "network" in r.get("readers", ["person"])]},
            grant=need(pick("network-readers")))
    if "card" in readers:
        pages = [r["path"] for r in d.get("routes", []) if "card_page" in r]
        for role in d.get("roles", []):
            if role.get("card"):
                add("emergency-cards", "Emergency cards",
                    f"An emergency card with the role {role['name']} reaches every page that role reaches in "
                    f"this app, its forms included. A scan lands on: {join(pages)}.", "E",
                    request={"roles": [role], "routes": [r for r in d.get("routes", []) if "card_page" in r]},
                    grant=need(pick("card-readers")))

    # Framing.
    framable = grants.get("browser", {}).get("framable")
    asks_frame = bool(d.get("browser", {}).get("framable"))
    frame = {}
    if asks_frame:
        frame = {"request": {"browser": {"framable": d["browser"]["framable"]}}, "grant": need(pick("framing"))}
    # A third-party product keeps its own frame headers, and the proxy adds X-Frame-Options: DENY to every
    # answer that carries none, public parts included, so the product's own policy decides wherever the
    # proxy lets a frame load through (A2.5; round 22, T1). A product cannot ask framable (owner,
    # 17 December 2026), so the proxy refuses another site's frame load and a same-site one on every part
    # that is not public (A9).
    if third and whole is not None and whole["who"] == "public":
        add("framing", "Framing", "May be framed wherever the product's own policy allows.", "A",
            request={"routes": [whole]}, grant=need(pick("public", lambda g: g["target"] == whole["path"])))
    elif third and publics:
        add("framing", "Framing", "Its sign-in parts cannot be framed by another site in browsers that send "
            "fetch metadata; its public parts may be framed wherever the product's own policy allows.", "E/A",
            request={"routes": publics}, grant=need(*public_grants.values()))
    elif framable:
        add("framing", "Framing", f"May be framed by: {join(framable['copies'])}.", "E",
            **(frame or {"grant": need(pick("framing"))}))
    else:
        add("framing", "Framing", "Cannot be framed by another site in browsers that send fetch metadata.", "E",
            **frame)

    # Webhooks.
    for r in d.get("routes", []):
        if r["who"] == "webhook":
            add("webhooks", "Webhooks",
                f"Accepts deliveries at {r['path']}; the sender is not checked by the platform.", "A",
                request={"routes": [r]}, grant=route_grant(r))

    # Outbound.
    outbound = d.get("outbound")
    if outbound == "any":
        out_ask = {"request": {"outbound": outbound}, "grant": need(pick("outbound", lambda g: g["target"] == "any"))}
    elif outbound:
        out_ask = {"request": {"outbound": outbound},
                   "grant": need(*[pick("outbound", lambda g, h=h: g["target"] == h["host"]) for h in outbound])}
    else:
        out_ask = {}
    # Only the web service and the services that run the app's own image
    # receive the outbound grant (A5); a service with its own image has none.
    names = [n for n, s in containers(d) if s is None or s.get("image") == "app"]
    if outbound == "any":
        add("outbound", "Outbound", "Unrestricted network access, not seen by the platform.", "S", **out_ask)
    elif outbound:
        who = f"Container {names[0]} reaches" if len(names) == 1 else \
            f"Containers {join(names[:-1])} and {names[-1]} reach"
        add("outbound", "Outbound", f"{who} only: {join(h['host'] for h in outbound)}.", "E", **out_ask)
    else:
        add("outbound", "Outbound", "Reaches no outside host.", "E", **out_ask)
    if isinstance(outbound, list):
        if "refused_outbound_week" in rt:
            n = rt["refused_outbound_week"]
            add("refused-outbound", "Refused outbound",
                f"{n} attempts to other names were refused this week at the egress proxy. A name the app could "
                "not look up is not counted.", "E", partial=True, **out_ask,
                observed=observe(rt, "refused_outbound_week"))
        else:
            rows.append(unknown("refused-outbound", "Refused outbound", "E", partial=True, **out_ask))

    # Browser.
    if third:
        # The product grant alone settles who sets policy. Record any
        # separate requests and grants without claiming the proxy enforces them.
        details = {"request": {"browser": d["browser"]}} if "browser" in d else {"source": [SOURCE_DECISIONS]}
        add("browser", "Browser", "Sets its own browser policy; not checked.", "A",
            grant=need(pick("third-party"), pick("browser-host"), pick("inline-scripts"), pick("inline-styles")),
            **details)
    else:
        b = d.get("browser", {})
        hosts = [f"{h['host']} ({join(h['use'])})" for h in b.get("hosts", [])] or ["its own address only"]
        add("browser", "Browser", f"Pages may load from: {join(hosts)}. A page can still send data elsewhere by "
            "navigating or through WebRTC.", "E",
            **({"request": {"browser": {"hosts": b["hosts"]}},
                "grant": need(*[pick("browser-host", lambda g, h=h: g["target"] == h["host"]) for h in b["hosts"]])}
               if b.get("hosts") else {}))
        if b.get("inline_scripts"):
            add("browser", "Browser", "Inline script is allowed on every page of the app.", "E",
                request={"browser": {"inline_scripts": b["inline_scripts"]}}, grant=need(pick("inline-scripts")))
        if b.get("inline_styles"):
            add("browser", "Browser", "Inline style is allowed on every page of the app.", "E",
                request={"browser": {"inline_styles": b["inline_styles"]}}, grant=need(pick("inline-styles")))

    if d.get("email"):
        add("email", "Email", f"Sends email: {d['email']['purpose']}", "E/S",
            request={"email": d["email"]}, grant=need(pick("email")))
    # The directory, when it is granted and the running server offers it (round 23, T1).
    groups = [e["group"] for e in grants.get("directory", [])]
    if groups and "directory" not in rt.get("missing_features", []):
        add("directory", "Directory", DIRECTORY_LINE.format(groups=join(groups)), "E",
            request={"directory": d.get("directory", [])}, grant=need(pick("directory")),
            observed=observe(rt, "missing_features"))
    if "retention" in d["data"]:
        add("retention", "Retention", f"Says it keeps records for {d['data']['retention'][:-1]} days.", "S",
            request={"data": {"retention": d["data"]["retention"]}})

    # Storage and backup.
    for name, e in folders(d):
        path, kind, backup = e["path"], e["kind"], e.get("backup", "files")
        image = container_image(d, name)
        own = third if name == "web" else image != "app"
        if kind == "cache":
            add("storage-and-backup", "Storage and backup", f"The folder {path} of {container_word(name)} keeps "
                "its files between restarts and is not backed up.", "E", request=service_scope(name, storage=[e]))
        elif kind == "temp":
            add("storage-and-backup", "Storage and backup",
                f"The folder {path} of {container_word(name)} is emptied at each start.", "E", request=service_scope(name, storage=[e]))
        elif backup == "postgres":
            add("storage-and-backup", "Storage and backup",
                f"The database in {path} of container {name} is dumped each night.", "E", request=service_scope(name, storage=[e]))
        elif backup == "sqlite":
            where = f" of container {name}" if own else ""
            add("storage-and-backup", "Storage and backup", f"The SQLite databases in {path}{where} are copied "
                "each night, each at its own moment; a night with none to copy is reported as a failure.", "E", request=service_scope(name, storage=[e]))
        elif backup == "files" and own:
            add("own-image-files", "Files of a container with its own image",
                f"The files in {path} of container {name} are copied each night while it runs, with any SQLite "
                "database in them copied safely, each at its own moment. The platform cannot tell whether "
                "another kind of database is kept there.", "A", request=service_scope(name, storage=[e]))
        elif backup == "files":
            add("storage-and-backup", "Storage and backup",
                f"The files in {path} are copied each night, with any SQLite database in them copied safely. "
                "Each database is copied at its own moment, so databases the app writes together may not agree "
                "with each other in a copy.", "E", request=service_scope(name, storage=[e]))

    # Health.
    site_health = d.get("site", {}).get("health", {})
    web_health = {"request": {"site": {"health": site_health}}} if site_health else {}
    if "command" not in site_health:
        path = site_health.get("path", "/")
        add("health", "Health", "Docker runs any health check built into the app image. "
            f"The Go deploy engine waits until the app answers {path} with a status below 500.", "E", **web_health)
    for s in d.get("services", []):
        # An image whose repository is exactly postgres gets a check from Machine (A5), so it needs no line.
        if "health" not in s and lib.repository_name(s["image"]) != "postgres":
            add("health", "Health", f"Docker runs any health check built into the image for container {s['name']}.", "E",
                request=service_scope(s["name"], image=s["image"]))

    # Memory: every container's ceiling, at the default or above it (round 23, L4).
    ceilings, mem_request, above = [], {}, False
    for name, s in containers(d):
        declared = (s or d.get("resources", {})).get("memory")
        size = declared or lib.DEFAULT_MEMORY
        ceilings.append(f"{name} {memory_phrase(size)}")
        if declared:
            above = above or lib.memory_bytes(declared) > lib.memory_bytes(lib.DEFAULT_MEMORY)
            if s is None:
                mem_request["resources"] = {"memory": declared}
            else:
                mem_request.setdefault("services", []).append({"name": name, "memory": declared})
    add("memory", "Memory", MEMORY_LINE.format(ceilings=join(ceilings)), "E",
        **({"request": mem_request} if mem_request else {}),
        **({"grant": need(pick("memory"))} if above else {}))

    # Protections a container goes without.
    for name, s in containers(d):
        c = s or d
        relax = c.get("relax", [])
        if "root" in relax:
            add("protections-without", "Each protection a container goes without",
                f"Container {name} runs as root inside its own container. Only Docker's isolation separates it "
                "from the server.", "E", request=service_scope(name, relax=["root"]),
                grant=need(pick("relax", lambda g: g["target"] == name and "root" in g["relax"])))
        if "writable_root" in relax:
            add("protections-without", "Each protection a container goes without",
                f"Container {name} can write anywhere in its own file system, which the platform does not back "
                "up.", "E", request=service_scope(name, relax=["writable_root"]),
                grant=need(pick("relax", lambda g: g["target"] == name and "writable_root" in g["relax"])))
        for cap in CAPABILITY_LINES:
            if cap in c.get("capabilities", []):
                add("protections-without", "Each protection a container goes without",
                    f"Container {name} {CAPABILITY_LINES[cap]}, and nothing outside its container.", "E",
                    request=service_scope(name, capabilities=[cap]),
                    grant=need(pick("relax", lambda g, cap=cap: g["target"] == name and cap in g["capabilities"])))

    if cls == "health":
        if "elevated_access_limit" in rt:
            add("sign-in-limits", "Sign-in service limits", "The sign-in service ends an administrator's "
                f"elevated access {rt['elevated_access_limit']} after the last second factor.", "S",
                request={"data": {"class": cls}}, observed=observe(rt, "elevated_access_limit"))
        else:
            rows.append(unknown("sign-in-limits", "Sign-in service limits", "S", request={"data": {"class": cls}}))
    if d.get("login") == "own":
        add("login", "Login", "Has its own sign-in.", "S", request={"login": d["login"]},
            grant=need(pick("third-party")))
    if rt.get("declaration_written_by_administrator"):
        add("declaration-writer", "Declaration", "Its declaration was written by the server's administrator, "
            "not by the app's author.", "E", source=[SOURCE_RUNTIME],
            observed=observe(rt, "declaration_written_by_administrator"))

    approval = rt.get("approval")
    if approval:
        text = f"Its grants were approved with the administrator's key on {day(approval['date'])}."
        if approval.get("image_updates_since"):
            text += " Updates to its image since then were accepted automatically."
        add("approval", "Approval", text, "E", source=[SOURCE_RUNTIME], observed=observe(rt, "approval"))
    else:
        rows.append(unknown("approval", "Approval", "E", source=[SOURCE_RUNTIME]))

    add("cookies", "Cookies", "The app's cookies are kept to its own host. A cookie its own pages' script sets "
        "is not. Its cookies are low priority, so Chromium removes them before a sign-in cookie when one site "
        "holds too many. Firefox ignores the priority.", "E", partial=True)

    for r in rows:
        r.has_decisions = has_decisions
    order = {name: i for i, name in enumerate(ROWS)}
    top = {"health-information", "missing-feature", "nothing-kept", "not-backed-up", "trusts-every-container"}
    rows.sort(key=lambda r: (order[r.row]))  # stable: the first five already sit first in the table order
    assert all(order[r] < order["data-class"] for r in top)
    return rows


def server_rows(rt):
    rows = []
    w = rt.get("waiting_change")
    if w:
        rows.append(Row("waiting-change", "A widening change waiting for the administrator's key",
                        waiting_line(w), "E", source=[SOURCE_RUNTIME],
                        observed=observe(rt, "waiting_change")))
    if rt.get("administrator_key") is False:
        rows.append(Row("no-administrator-key", "No administrator key", "No administrator signing key is listed, "
                        "so this server accepts no new app, grant or setting.", "E", source=[SOURCE_RUNTIME],
                        observed=observe(rt, "administrator_key")))
    return rows


def report(d, x, rt, copy):
    return {"report": JSON_VERSION, "copy": copy, "title": d["title"],
            "server": [r.as_json() for r in server_rows(rt)],
            "rows": [r.as_json() for r in build_rows(d, x, rt)]}


def release_copies(root, schemas):
    """Report the selected release's decisions, without inferring enforcement.

    Use the host's reader, schemas and formatter. The release supplies only
    data. Keep a refused or unreadable copy visible without printing its input.
    """
    apps = root / "apps"
    if apps.is_symlink():
        return None
    validator = lib.Validator(schemas)
    copies = []
    for folder in sorted(apps.iterdir()) if apps.exists() else []:
        if folder.is_symlink() or lib.app_name_issue(folder.name):
            continue
        declaration = folder / lib.DECLARATION
        if not declaration.is_file() and not declaration.is_symlink():
            continue
        item = {"copy": folder.name, "image_digest": None, "report": None}
        copies.append(item)
        try:
            c = lib.check_copy(root, folder.name, validator)
            if c.ok:
                image = c.decisions["image"]
                item["report"] = report(c.declaration, c.decisions, {}, folder.name)
                item["image_digest"] = image.rsplit("@", 1)[-1] if "@" in image else None
        except Exception as exc:
            # Preserve other copies and keep free-text input out of job logs.
            print(type(exc).__name__, file=sys.stderr)
    return copies


def render_text(rep):
    out = []
    if rep["server"]:
        out.append("Whole server")
        out += [f"  [{r['mark']}{', partial' if r['partial'] else ''}] {r['line']}" for r in rep["server"]]
        out.append("")
    out.append(f"Copy {rep['copy']}: {rep['title']}")
    for r in rep["rows"]:
        out.append(f"  [{r['mark']}{', partial' if r['partial'] else ''}] {r['line']}")
    return "\n".join(out) + "\n"


# --- the hold alert's summary (A7.1, step 3) ------------------------------------------------

def waiting_line(parts):
    return f"A change is waiting for your approval: {'; '.join(parts)}. Nothing in it is live yet."


def summary_container(service):
    """The summary calls the app web. Give a service named web a distinct
    label that cannot itself be a service name."""
    if service == "web":
        return "the service named web"
    return service or "web"


def grant_items(x):
    """Each grant of a decisions file: a plain name for what it grants, and the whole grant (its reason
    included), so that two files can be compared for a grant added, changed or removed."""
    g = (x or {}).get("grants", {})
    out = {}

    def put(name, detail):
        out[name] = json.dumps(detail, sort_keys=True)

    if "data" in g:
        put("data class", g["data"])
    if "loopback" in g:
        put("local port", g["loopback"])
    for key, label in (("public", "public"), ("webhooks", "deliveries at")):
        by_path = {}
        for e in g.get(key, []):
            by_path.setdefault(e["path"], []).append(e)
        for path, entries in by_path.items():
            put(f"{label} {path}", entries)
    if "network" in g.get("readers", {}):
        put("network readers", g["readers"]["network"])
    if "card" in g.get("readers", {}):
        put("emergency cards", g["readers"]["card"])
    ob = g.get("outbound")
    if isinstance(ob, dict):
        put("unrestricted network access", ob)
    for e in ob if isinstance(ob, list) else []:
        put(f"outbound to {e['host']}", e)
    b = g.get("browser", {})
    for e in b.get("hosts", []):
        put(f"pages loading from {e['host']}", e)
    for k, name in (("inline_scripts", "inline script"), ("inline_styles", "inline style"), ("framable", "framing")):
        if k in b:
            put(name, b[k])
    if "email" in g:
        put("email", g["email"])
    for e in g.get("directory", []):
        put(f"the directory group {e['group']}", e)
    for e in g.get("max_body", []):
        put(f"bodies at {e['path']}", e)
    if "resources" in g:
        put("memory", g["resources"])
    if "third_party" in g:
        put("third-party treatment", g["third_party"])
    for e in g.get("relax", []):
        # The capabilities are named on their own, so a grant is not "changed" by them alone.
        put(f"{summary_container(e.get('service'))} going without " + join(e["relax"]),
            {k: v for k, v in e.items() if k != "capabilities"})
    for e in g.get("unbacked", []):
        put(f"no backup of {e['path']} of container {'web' if e['service'] == 'app' else e['service']}", e)
    return out


def memory_ceilings(d, x):
    """Every memory ceiling that the copy's two files set, in bytes: the web service's, each service's,
    and what the grant names."""
    default = lib.memory_bytes(lib.DEFAULT_MEMORY)
    out = {"web": lib.memory_bytes(d.get("resources", {}).get("memory", lib.DEFAULT_MEMORY))}
    for sv in d.get("services", []):
        out[f"service:{sv['name']}"] = lib.memory_bytes(sv.get("memory", lib.DEFAULT_MEMORY))
    res = (x or {}).get("grants", {}).get("resources", {})
    if "memory" in res:
        out["grant:web"] = lib.memory_bytes(res["memory"])
    for name, size in res.get("services", {}).items():
        out[f"grant:service:{name}"] = lib.memory_bytes(size)
    return default, out


def capabilities_of(d, x):
    out = {("web", c) for c in d.get("capabilities", [])}
    for sv in d.get("services", []):
        out |= {(summary_container(sv["name"]), c) for c in sv.get("capabilities", [])}
    for e in (x or {}).get("grants", {}).get("relax", []):
        out |= {(summary_container(e.get("service")), c) for c in e.get("capabilities", [])}
    return out


def repository_and_tag(image):
    return image.split("@", 1)[0]


def without(d, *keys):
    return {k: v for k, v in d.items() if k not in keys}


def pair_parts(name, new, old):
    """The phrases that name what a change to one copy widens: A7.1's kinds, one phrase each. old is None for
    a new copy and new is None for a removed one."""
    if old is None:
        d, x = new
        keys = sorted(grant_items(x))
        return [f"adds the app {name}"] + ([f"grants {join(keys)}"] if keys else [])
    if new is None:
        return [f"removes the app {name}"]
    (d, x), (od, ox) = new, old
    x, ox = x or {}, ox or {}
    parts = []
    # Image repositories and tags, not digests (a new digest of the same tag is routine).
    images = [(x.get("image", ""), ox.get("image", ""))]
    for sv in sorted(set(x.get("services", {})) | set(ox.get("services", {}))):
        images.append((x.get("services", {}).get(sv, ""), ox.get("services", {}).get(sv, "")))
    if any(repository_and_tag(a) != repository_and_tag(b) for a, b in images):
        parts.append("a new tag or repository for an image")
    if x.get("subdomain") != ox.get("subdomain"):
        parts.append("subdomain")
    if x.get("deploy") != ox.get("deploy"):
        parts.append("deploy")
    if d.get("routes") != od.get("routes"):
        parts.append("a change to the routes in backbar.yaml")
    default, ceilings = memory_ceilings(d, x)
    _, old_ceilings = memory_ceilings(od, ox)
    raised = {k for k, v in ceilings.items() if v > old_ceilings.get(k, default)}
    caps_added = sorted(capabilities_of(d, x) - capabilities_of(od, ox))
    new_items, old_items = grant_items(x), grant_items(ox)
    moved = set()
    if raised:
        parts.append("a raised memory ceiling")
        # One raise need not account for the whole grant. Keep reductions
        # and removals visible, even when a different limit increased.
        if not any(k.startswith("grant:") and ceilings.get(k, 0) < v for k, v in old_ceilings.items()):
            moved.add("memory")
    if caps_added:
        parts.append(f"added capabilities: {join(f'{c} of {n}' for n, c in caps_added)}")
    added = [k for k in new_items if k not in old_items]
    removed = [k for k in old_items if k not in new_items]
    changed = [k for k in new_items if k in old_items and new_items[k] != old_items[k] and k not in moved]
    if added:
        parts.append(f"grants {join(added)}")
    if changed:
        parts.append(f"changes the grant {join(changed)}")
    if removed:
        parts.append(f"removes the grant {join(removed)}")

    def other_settings(dd):
        # Only a raise already has a phrase. Keep lower ceilings in the comparison.
        web = dd.get("resources", {})
        services = [without(sv, "capabilities") for sv in dd.get("services", [])]
        for sv in services:
            if f"service:{sv['name']}" in raised:
                sv.pop("memory", None)
        return (without(dd, "routes", "capabilities", "resources", "services"),
                without(web, "memory") if "web" in raised else web, services)

    if other_settings(d) != other_settings(od):
        parts.append("a change to backbar.yaml")
    return parts


def read_unchecked(path):
    return lib.read_file(path)


# A path the summary may name as it stands: no space, control character, ";" or other mark that could
# change the line's sense. Any other path is "another file".
MAX_NAMED, MAX_PATH = 3, 120
PLAIN_PATH = re.compile(r"[A-Za-z0-9._@+-]+(/[A-Za-z0-9._@+-]+)*")


def tree_parts(old_root, new_root):
    """What a change widens between two server repositories: each copy added or removed, each copy's two files,
    backbar-server.yaml, secrets and each other file by its path."""
    old_root, new_root = Path(old_root), Path(new_root)

    def files(root):
        return {p.relative_to(root).as_posix(): p for p in root.rglob("*")
                if p.is_file() and ".git" not in p.relative_to(root).parts}

    old, new = files(old_root), files(new_root)
    parts, copies, named = [], set(), 0
    for rel in sorted(set(old) | set(new)):
        if rel in old and rel in new and old[rel].read_bytes() == new[rel].read_bytes():
            continue
        segs = rel.split("/")
        if segs[0] == "apps" and len(segs) == 3 and segs[2] in (lib.DECLARATION, lib.DECISIONS):
            copies.add(segs[1])
        elif rel == "backbar-server.yaml":
            parts.append("a change to backbar-server.yaml")
        elif segs[0] == "secrets":
            parts.append("a change to secrets")
        elif PLAIN_PATH.fullmatch(rel) and len(rel) <= MAX_PATH and named < MAX_NAMED:
            # The approval names the file it covers (round 20, L4), up to three short paths.
            parts.append(f"a change to {rel}")
            named += 1
        else:
            parts.append("a change to another file")
    out = []
    for c in sorted(copies):
        sides = []
        for root in (old_root, new_root):
            decl = root / "apps" / c / lib.DECLARATION
            dec = root / "apps" / c / lib.DECISIONS
            sides.append((read_unchecked(decl), read_unchecked(dec) if dec.exists() else None)
                         if decl.exists() else None)
        out += pair_parts(c, sides[1], sides[0])
    return list(dict.fromkeys(out + parts))


def summary(copy, new, old=None):
    """The hold alert's line, or "" when nothing widens (a new digest of the same tag is routine)."""
    parts = pair_parts(copy, new, old)
    return waiting_line(parts) if parts else ""


# --- command line ------------------------------------------------------------------------------

def read_pair(files):
    decl = Path(files[0])
    decisions = Path(files[1]) if len(files) > 1 else None
    c = lib.check_files(decl, decisions)
    return c


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("files", nargs="*", metavar="FILE", help="backbar.yaml and, optionally, backbar-decisions.yaml")
    ap.add_argument("--runtime", metavar="FILE", help="JSON of the facts only a running server knows")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument("--copy", help="the copy's name (default: name in backbar.yaml)")
    ap.add_argument("--summary", action="store_true", help="print the hold alert's one line")
    ap.add_argument("--previous", nargs="+", metavar="FILE", help="with --summary: the last accepted pair")
    ap.add_argument("--old-root", metavar="DIR", help="with --summary: the last accepted server repository")
    ap.add_argument("--new-root", metavar="DIR", help="with --summary: the server repository now waiting")
    args = ap.parse_args(argv)
    if args.old_root or args.new_root:
        if not (args.summary and args.old_root and args.new_root and not args.files):
            ap.error("--old-root and --new-root go together, with --summary and no files")
        try:
            parts = tree_parts(args.old_root, args.new_root)
            if parts:
                print(waiting_line(parts))
        except (OSError, lib.Refused) as e:
            print(f"backbar_report: the repositories cannot be read: {e}", file=sys.stderr)
            return 2
        return 0
    if not args.files:
        ap.error("give backbar.yaml")
    if len(args.files) > 2:
        ap.error("give backbar.yaml and at most one decisions file")
    rt = {}
    if args.runtime:
        try:
            rt = json.loads(Path(args.runtime).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"backbar_report: the runtime file cannot be read: {e}", file=sys.stderr)
            return 2
    copies = [read_pair(args.files)]
    if args.summary and args.previous:
        copies.append(read_pair(args.previous))
    bad = [c for c in copies if not c.ok]
    for c in bad:
        for e in c.errors:
            print(f"backbar_report: refused: {lib.clean(e)}", file=sys.stderr)
    if bad:
        return 1
    new = copies[0]
    local = (new.decisions or {}).get("grants", {}).get("loopback", {})
    name = args.copy or local.get("copy") or new.declaration["name"]
    if local and local["copy"] != name:
        print("backbar_report: refused: grants.loopback must name this copy (A7).", file=sys.stderr)
        return 1
    if args.summary:
        old = (copies[1].declaration, copies[1].decisions) if len(copies) > 1 else None
        line = summary(name, (new.declaration, new.decisions), old)
        if line:
            print(line)
        return 0
    rep = report(new.declaration, new.decisions, rt, name)
    if args.format == "json":
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render_text(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
