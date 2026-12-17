#!/usr/bin/env python3
"""backbar_report.py -- print the A11 report for a copy.

The report tells the owner, for one copy, what the platform enforces (E),
what it only states (S) and what it leaves to the app (A), one line each,
in the words of A11 in spec/backbar-yaml/v1/README.md.

    backbar_report.py backbar.yaml [backbar-decisions.yaml] [--runtime FILE]
                      [--format text|json] [--copy NAME]
    backbar_report.py --summary backbar.yaml backbar-decisions.yaml
                      [--previous backbar.yaml [backbar-decisions.yaml]]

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

# Each report line, in A11's order, with the machine name of its row.
ROWS = (
    "waiting-change", "no-administrator-key", "health-information", "missing-feature", "nothing-kept",
    "not-backed-up", "trusts-every-container", "data-class", "who-may-reach", "identity-source",
    "within-the-site", "public-parts", "openings", "network-readers", "emergency-cards", "framing", "webhooks",
    "outbound", "refused-outbound", "browser", "email", "retention", "storage-and-backup",
    "own-image-files", "health", "protections-without", "sign-in-limits", "login", "declaration-writer",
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


def load_lib():
    path = Path(__file__).resolve().parent / "backbarlib.py"
    spec = importlib.util.spec_from_file_location("backbarlib", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lib = load_lib()


class Row:
    def __init__(self, row, subject, line, mark, partial=False, known=True):
        assert mark in MARKS, mark
        self.row, self.subject, self.line, self.mark, self.partial, self.known = row, subject, line, mark, partial, known

    def as_json(self):
        return {"row": self.row, "subject": self.subject, "line": self.line, "mark": self.mark,
                "partial": self.partial, "known": self.known}

    def as_text(self):
        mark = self.mark + (", partial" if self.partial else "")
        return f"[{mark}] {self.line}"


def unknown(row, subject, mark, partial=False):
    return Row(row, subject, f"{subject}: {NOT_KNOWN}", mark, partial, known=False)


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


# --- the rows ------------------------------------------------------------------------------

def build_rows(d, x, rt):
    x = x or {}
    grants = x.get("grants", {})
    third = lib.is_third_party(x)
    verified = bool(rt.get("verified", False))
    rows = []

    def add(*args, **kw):
        rows.append(Row(*args, **kw))

    cls = d["data"]["class"]
    if cls == "health" and not verified:
        why = grants.get("data", {}).get("why", "")
        add("health-information", "Health information", f"Holds health information without record-level checks. "
            f"Reason: {why}", "E")

    for feature in rt.get("missing_features", []):
        if feature == "network_readers":
            paths = reader_routes(d, "network")
            add("missing-feature", "A feature the app depends on is missing",
                "Running without network readers, which it depends on. Readers on a granted network are shown "
                f"the sign-in page at: {join(paths)}.", "E")
        elif feature == "cards":
            paths = [r["path"] for r in d.get("routes", []) if "card_page" in r]
            add("missing-feature", "A feature the app depends on is missing",
                "Running without emergency cards, which it depends on. Card holders are shown the sign-in page "
                f"at: {join(paths)}.", "E")
        elif feature == "directory":
            groups = [e["group"] for e in d.get("directory", [])]
            add("missing-feature", "A feature the app depends on is missing",
                f"Running without the directory, which it depends on. The groups it reads are: {join(groups)}.",
                "E")

    for name, s in containers(d):
        image = container_image(d, name)
        if image and lib.is_database_engine(image) and not any(e["kind"] == "data" for e in s.get("storage", [])):
            add("nothing-kept", "Nothing kept", f"Container {name} keeps nothing between restarts.", "E")

    unbacked = {("web" if u["service"] == "app" else u["service"], u["path"]): u["why"]
                for u in grants.get("unbacked", [])}
    for name, e in folders(d):
        if e["kind"] == "data" and e.get("backup") == "none":
            why = unbacked.get((name, e["path"]), "")
            add("not-backed-up", "Data not backed up",
                f"The platform does not back up {e['path']} of container {name}. Reason: {why}", "E")

    env = (d.get("run") or {}).get("environment", {})
    reads_header = any(str(v).lower() in ("remote-user", "remote-email") for v in env.values())
    names_proxy = any("${BACKBAR_PROXY_ADDRESS}" in str(v) for v in env.values())
    if third and reads_header and d.get("services") and not names_proxy:
        add("trusts-every-container", "A product that trusts headers from every container",
            "Every container of this copy can sign in to the product as any person.", "A")

    if cls == "none":
        add("data-class", "Data class", "Holds no personal information.", "E")
    elif cls == "personal":
        add("data-class", "Data class", "Holds personal information.", "E")
    elif verified:
        add("data-class", "Data class", "Holds health information.", "E")

    # Who may reach it.
    whole = whole_site_route(d)
    if third and whole is not None:
        if whole["who"] == "public":
            add("who-may-reach", "Who may reach it", "The whole site is public.", "E")
        else:
            role = "the user role" if whole["who"] == "user" else f"the {whole['who']} role"
            add("who-may-reach", "Who may reach it",
                f"Everyone with {role} may reach the whole site; the product decides access within it.", "E")
    for r in d.get("routes", []):
        if r is whole or r["who"] in ("public", "webhook"):
            continue
        extra = ""
        if r.get("readers") and r["readers"] != ["person"]:
            extra = f", also to readers from: {join(r['readers'])}"
        add("who-may-reach", "Who may reach it",
            f"{r['path']} is for {who_phrase(r['who'])}, with {join(r['methods'])}{extra}.", "E")

    # Where identity comes from.
    if "proxy_address" in rt:
        add("identity-source", "Where identity comes from",
            f"The app accepts the sign-in only from the proxy at {rt['proxy_address']}.",
            "E" if verified else "A")
    else:
        rows.append(unknown("identity-source", "Where identity comes from", "E" if verified else "A"))

    # Within the site, record access.
    if third:
        add("within-the-site", "Within the site", "Decides its own access within the site.", "A")
    elif verified:
        add("within-the-site", "Record access", "Who may read each record is checked.", "E")
    else:
        add("within-the-site", "Within the site", "Who may read each record is not checked.", "A")

    # Public parts.
    publics = [r for r in d.get("routes", []) if r["who"] == "public" and r is not whole]
    if publics:
        why = {e["path"]: e["why"] for e in grants.get("public", [])}
        paths = [r["path"] for r in publics]
        because = "; ".join(f"{why.get(p, '')} ({p})" if why.get(p) else p for p in paths)
        add("public-parts", "Public parts",
            f"These parts are public: {join(paths)}, because {because}. Only the exact spelling of each path "
            "is public.", "E")

    for r, c in opening_context(d, x):
        add("openings", "Openings for a role",
            f"{r['path']} is open to {who_phrase(r['who'])} inside {folder_name(c['path'])}, which needs "
            f"{needs_phrase(c['who'])}. Only the exact spelling is open.", "E")

    readers = grants.get("readers", {})
    if "network" in readers:
        add("network-readers", "Network readers",
            f"Admits readers from these networks, on every route that admits network readers: "
            f"{join(readers['network']['networks'])}.", "E")
    if "card" in readers:
        pages = [r["path"] for r in d.get("routes", []) if "card_page" in r]
        for role in d.get("roles", []):
            if role.get("card"):
                add("emergency-cards", "Emergency cards",
                    f"An emergency card with the role {role['name']} reaches every page that role reaches in "
                    f"this app, its forms included. A scan lands on: {join(pages)}.", "E")

    # Framing.
    framable = grants.get("browser", {}).get("framable")
    if framable:
        add("framing", "Framing", f"May be framed by: {join(framable['copies'])}.", "E")
    elif third and publics:
        add("framing", "Framing", "Its sign-in parts cannot be framed by another site in browsers that send "
            "fetch metadata; its public parts can be.", "E")
    else:
        add("framing", "Framing", "Cannot be framed by another site in browsers that send fetch metadata.", "E")

    # Webhooks.
    checks = {}
    for e in grants.get("webhooks", []):
        checks[e["path"]] = e["check"]
    for r in d.get("routes", []):
        if r["who"] != "webhook":
            continue
        check = checks.get(r["path"])
        if isinstance(check, dict):
            add("webhooks", "Webhooks", f"Accepts deliveries at {r['path']} checked by a shared header.", "E")
        else:
            add("webhooks", "Webhooks",
                f"Accepts deliveries at {r['path']}; the sender is not checked by the platform.", "A")

    # Outbound.
    outbound = d.get("outbound")
    names = [n for n, _ in containers(d)]
    if outbound == "any":
        add("outbound", "Outbound", "Unrestricted network access, not seen by the platform.", "S")
    elif outbound:
        who = f"Container {names[0]} reaches" if len(names) == 1 else \
            f"Containers {join(names[:-1])} and {names[-1]} reach"
        add("outbound", "Outbound", f"{who} only: {join(h['host'] for h in outbound)}.", "E")
    else:
        add("outbound", "Outbound", "Reaches no outside host.", "E")
    if isinstance(outbound, list):
        if "refused_outbound_week" in rt:
            n = rt["refused_outbound_week"]
            add("refused-outbound", "Refused outbound",
                f"{n} attempts to other names were refused this week at the egress proxy. A name the app could "
                "not look up is not counted.", "E", partial=True)
        else:
            rows.append(unknown("refused-outbound", "Refused outbound", "E", partial=True))

    # Browser.
    if third:
        add("browser", "Browser", "Sets its own browser policy; not checked.", "A")
    else:
        b = d.get("browser", {})
        hosts = [f"{h['host']} ({join(h['use'])})" for h in b.get("hosts", [])] or ["its own address only"]
        add("browser", "Browser", f"Pages may load from: {join(hosts)}. A page can still send data elsewhere by "
            "navigating or through WebRTC.", "E")
        if b.get("inline_scripts"):
            add("browser", "Browser", "Inline script is allowed on every page of the app.", "E")
        if b.get("inline_styles"):
            add("browser", "Browser", "Inline style is allowed on every page of the app.", "E")

    if d.get("email"):
        add("email", "Email", f"Sends email: {d['email']['purpose']}", "E/S")
    if "retention" in d["data"]:
        add("retention", "Retention", f"Says it keeps records for {d['data']['retention'][:-1]} days.", "S")

    # Storage and backup.
    for name, e in folders(d):
        path, kind, backup = e["path"], e["kind"], e.get("backup", "files")
        own = name != "web" or third
        if kind == "cache":
            add("storage-and-backup", "Storage and backup", f"The folder {path} of {container_word(name)} keeps "
                "its files between restarts and is not backed up.", "E")
        elif kind == "temp":
            add("storage-and-backup", "Storage and backup",
                f"The folder {path} of {container_word(name)} is emptied at each start.", "E")
        elif backup == "postgres":
            add("storage-and-backup", "Storage and backup",
                f"The database in {path} of container {name} is dumped each night.", "E")
        elif backup == "sqlite":
            where = f" of container {name}" if name != "web" or third else ""
            add("storage-and-backup", "Storage and backup", f"The SQLite databases in {path}{where} are copied "
                "each night, each at its own moment; a night with none to copy is reported as a failure.", "E")
        elif backup == "files" and own:
            add("own-image-files", "Files of a container with its own image",
                f"The files in {path} of container {name} are copied each night while it runs, with any SQLite "
                "database in them copied safely, each at its own moment. The platform cannot tell whether "
                "another kind of database is kept there.", "A")
        elif backup == "files":
            add("storage-and-backup", "Storage and backup",
                f"The files in {path} are copied each night, with any SQLite database in them copied safely. "
                "Each database is copied at its own moment, so databases the app writes together may not agree "
                "with each other in a copy.", "E")

    # Health.
    site_health = d.get("site", {}).get("health", {})
    if "command" not in site_health:
        path = site_health.get("path", "/")
        add("health", "Health", "Docker does not check whether the app is healthy. The deploy waits until the "
            f"app answers {path} with a status below 500.", "E")
    for s in d.get("services", []):
        # An image whose repository is exactly postgres gets a check from Machine (A5), so it needs no line.
        if "health" not in s and lib.repository_name(s["image"]) != "postgres":
            add("health", "Health", f"Docker does not check whether container {s['name']} is healthy.", "E")

    # Protections a container goes without.
    for name, s in containers(d):
        c = s or d
        relax = c.get("relax", [])
        if "root" in relax:
            add("protections-without", "Each protection a container goes without",
                f"Container {name} runs as root inside its own container. Only Docker's isolation separates it "
                "from the server.", "E")
        if "writable_root" in relax:
            add("protections-without", "Each protection a container goes without",
                f"Container {name} can write anywhere in its own file system, which the platform does not back "
                "up.", "E")
        for cap in CAPABILITY_LINES:
            if cap in c.get("capabilities", []):
                add("protections-without", "Each protection a container goes without",
                    f"Container {name} {CAPABILITY_LINES[cap]}, and nothing outside its container.", "E")

    if cls == "health":
        if "elevated_access_limit" in rt:
            add("sign-in-limits", "Sign-in service limits", "The sign-in service ends an administrator's "
                f"elevated access {rt['elevated_access_limit']} after the last second factor.", "S")
        else:
            rows.append(unknown("sign-in-limits", "Sign-in service limits", "S"))
    if d.get("login") == "own":
        add("login", "Login", "Has its own sign-in.", "S")
    if rt.get("declaration_written_by_administrator"):
        add("declaration-writer", "Declaration", "Its declaration was written by the server's administrator, "
            "not by the app's author.", "E")

    approval = rt.get("approval")
    if approval:
        text = f"Its grants were approved with the administrator's key on {day(approval['date'])}."
        if approval.get("image_updates_since"):
            text += " Updates to its image since then were accepted automatically."
        add("approval", "Approval", text, "E")
    else:
        rows.append(unknown("approval", "Approval", "E"))

    add("cookies", "Cookies", "The app's cookies are kept to its own address. A cookie its own pages' script sets "
        "is not. Its cookies are low priority, so Chromium removes them before a sign-in cookie when one site "
        "holds too many. Firefox ignores the priority.", "E", partial=True)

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
                        f"A change is waiting for your approval: adds the app {w['adds']}; grants {w['grants']}. "
                        "Nothing in it is live yet.", "E"))
    if rt.get("administrator_key") is False:
        rows.append(Row("no-administrator-key", "No administrator key", "No administrator signing key is listed, "
                        "so this server accepts no new app, grant or setting.", "E"))
    return rows


def report(d, x, rt, copy):
    return {"report": JSON_VERSION, "copy": copy, "title": d["title"],
            "server": [r.as_json() for r in server_rows(rt)],
            "rows": [r.as_json() for r in build_rows(d, x, rt)]}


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

def grant_phrases(x):
    """Each grant of a decisions file in plain words, so two files can be compared."""
    g = (x or {}).get("grants", {})
    out = set()
    if "data" in g:
        out.add(f"data class {g['data']['class']}")
    for e in g.get("public", []):
        out.add(f"public {join(e['methods'])} {e['path']}")
    for e in g.get("webhooks", []):
        out.add(f"deliveries at {e['path']}")
    if "network" in g.get("readers", {}):
        out.add("network readers " + join(g["readers"]["network"]["networks"]))
    if "card" in g.get("readers", {}):
        out.add("emergency cards")
    ob = g.get("outbound")
    if isinstance(ob, dict):
        out.add("unrestricted network access")
    for e in ob if isinstance(ob, list) else []:
        out.add(f"outbound to {e['host']}")
    b = g.get("browser", {})
    for e in b.get("hosts", []):
        out.add(f"pages loading from {e['host']}")
    if "inline_scripts" in b:
        out.add("inline script")
    if "inline_styles" in b:
        out.add("inline style")
    if "framable" in b:
        out.add("framing by " + join(b["framable"]["copies"]))
    if "email" in g:
        out.add("email")
    for e in g.get("directory", []):
        out.add(f"the directory group {e['group']}")
    for e in g.get("max_body", []):
        out.add(f"bodies up to {e['size']} at {e['path']}")
    if "resources" in g:
        out.add("a larger memory ceiling")
    if "third_party" in g:
        out.add("third-party treatment")
    for e in g.get("relax", []):
        out.add(f"container {e.get('service', 'app')} going without " + join(e["relax"]))
    for e in g.get("unbacked", []):
        out.add(f"no backup of {e['path']} of container {e['service']}")
    return out


def summary(copy, new, old=None):
    d, x = new
    old_x = old[1] if old else None
    added = sorted(grant_phrases(x) - grant_phrases(old_x))
    removed = sorted(grant_phrases(old_x) - grant_phrases(x))
    parts = []
    if old is None:
        parts.append(f"adds the app {copy}")
    if added:
        parts.append(f"grants {join(added)}")
    if removed:
        parts.append(f"removes {join(removed)}")
    if not parts:
        parts.append("changes the copy's image or settings")
    return f"A change is waiting for your approval: {'; '.join(parts)}. Nothing in it is live yet."


# --- command line ------------------------------------------------------------------------------

def read_pair(files):
    decl = Path(files[0])
    decisions = Path(files[1]) if len(files) > 1 else None
    c = lib.check_files(decl, decisions)
    return c


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("files", nargs="+", metavar="FILE", help="backbar.yaml and, optionally, backbar-decisions.yaml")
    ap.add_argument("--runtime", metavar="FILE", help="JSON of the facts only a running server knows")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument("--copy", help="the copy's name (default: name in backbar.yaml)")
    ap.add_argument("--summary", action="store_true", help="print the hold alert's one line")
    ap.add_argument("--previous", nargs="+", metavar="FILE", help="with --summary: the last accepted pair")
    args = ap.parse_args(argv)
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
    name = args.copy or new.declaration["name"]
    if args.summary:
        old = (copies[1].declaration, copies[1].decisions) if len(copies) > 1 else None
        print(summary(name, (new.declaration, new.decisions), old))
        return 0
    rep = report(new.declaration, new.decisions, rt, name)
    if args.format == "json":
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render_text(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
