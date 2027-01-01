#!/usr/bin/env python3
"""GitHub Actions updates are high risk: the scaffold's Renovate config and
check-renovate-config.py's warning about a server's config.

  python3 scripts/tests/test_check_renovate_config.py

1. The scaffold's renovate.json5, with its packageRules applied in order as
   Renovate applies them (a later matching rule overrides an earlier one),
   stages GitHub Actions releases and releases of the images workflows run:
   each waits at least 14 days and then automerges in a pull request of its
   own. An Actions digest update is not automerged, and an image's is not
   proposed until Renovate has a date for it that is 14 days old.
2. check-renovate-config.py warns, on stderr and without failing, about a
   rule that automerges Actions digest updates or Actions releases after less
   than 14 days, and stays quiet about rules that do neither.
"""
import fnmatch
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHECKER = ROOT / "scripts/server/check-renovate-config.py"

spec = importlib.util.spec_from_file_location("check_renovate_config", CHECKER)
crc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(crc)

fails = 0


def report(ok, label, detail=""):
    global fails
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        fails += 1
        if detail:
            print("  " + detail.replace("\n", "\n  "))


def effective(config, manager, update_type, file_name):
    """The automerge and minimumReleaseAge Renovate would apply to one update."""
    out = {"automerge": config.get("automerge", False),
           "minimumReleaseAge": config.get("minimumReleaseAge"), "minimumReleaseAgeBehaviour": None, "groupName": None, "addLabels": []}
    for rule in config.get("packageRules", []):
        if "matchManagers" in rule and manager not in rule["matchManagers"]:
            continue
        if "matchUpdateTypes" in rule and update_type not in rule["matchUpdateTypes"]:
            continue
        if "matchFileNames" in rule and not any(
                fnmatch.fnmatch(file_name, g.replace("**", "*")) for g in rule["matchFileNames"]):
            continue
        if any(k in rule for k in ("matchDatasources", "matchPackageNames", "matchCategories")):
            continue  # none of the scaffold's Actions rules use these
        for key in ("automerge", "minimumReleaseAge", "minimumReleaseAgeBehaviour", "groupName"):
            if key in rule:
                out[key] = rule[key]
        out["addLabels"] = out["addLabels"] + rule.get("addLabels", [])
    return out


config = json.loads(crc.strip_json5((ROOT / "renovate.json5").read_text()))
WORKFLOWS = (".github/workflows/ci.yml", "server-files/.github/workflows/ci.yml")
for manager in ("github-actions", "custom.regex"):
    what = "GitHub Actions" if manager == "github-actions" else "workflow tool image"
    for wf in WORKFLOWS:
        for update_type in ("major", "minor", "patch"):
            e = effective(config, manager, update_type, wf)
            days = crc.age_days(e["minimumReleaseAge"])
            report(e["automerge"] is True and days is not None and days >= 14 and e["groupName"] is None,
                   f"scaffold config: a {what} {update_type} release in {wf} waits 14 days, then "
                   "automerges in a pull request of its own", str(e))
        for update_type in ("digest", "pin", "pinDigest"):
            e = effective(config, manager, update_type, wf)
            if manager == "github-actions":
                report(e["automerge"] is False,
                       f"scaffold config: a {what} {update_type} update in {wf} is read by a person", str(e))
            else:
                report(e["automerge"] is False and crc.age_days(e["minimumReleaseAge"]) == 14 and not e["addLabels"]
                       and e["minimumReleaseAgeBehaviour"] == "timestamp-required",
                       f"scaffold config: a {what} {update_type} update in {wf} waits for a date that is "
                       "14 days old, and for a person", str(e))
e = effective(config, "custom.regex", "digest", "ansible/roles/vuln-scan/defaults/main.yml")
report(e["automerge"] is True and e["minimumReleaseAge"] is None, "scaffold config: an Ansible-pinned image digest still automerges", str(e))
e = effective(config, "docker-compose", "digest", "docker/caddy.base.yml")
report(e["automerge"] is True, "scaffold config: the Caddy base digest still automerges", str(e))
report(config.get("automergeType") == "pr-comment"
       and not any(r.get("automergeType") not in (None, "pr-comment") for r in config.get("packageRules", [])),
       "scaffold config: Renovate only comments; the named-check gate is the only merge path")


def run(cfg_text):
    with tempfile.TemporaryDirectory() as tmp:
        p = pathlib.Path(tmp) / "renovate.json5"
        p.write_text(cfg_text)
        return subprocess.run([sys.executable, "-I", str(CHECKER), str(p)], capture_output=True, text=True)


def rules(*rs):
    return json.dumps({"automergeType": "pr-comment", "packageRules": list(rs)})


GA = ["github-actions"]
table = [
    ("the instance template's rules (digest automerge, 3-day releases)",
     rules({"description": "digests", "matchManagers": GA, "matchUpdateTypes": ["digest", "pin", "pinDigest"], "automerge": True},
           {"description": "releases", "matchManagers": GA, "matchUpdateTypes": ["major", "minor", "patch"],
            "minimumReleaseAge": "3 days", "automerge": True}),
     ["'digests' automerges GitHub Actions digest updates", "'releases' automerges GitHub Actions updates after \"3 days\""]),
    ("releases automerged after 14 days",
     rules({"description": "r", "matchManagers": GA, "matchUpdateTypes": ["major", "minor", "patch"],
            "minimumReleaseAge": "14 days", "automerge": True}), []),
    ("releases automerged after 2 weeks",
     rules({"description": "r", "matchManagers": GA, "matchUpdateTypes": ["minor"],
            "minimumReleaseAge": "2 weeks", "automerge": True}), []),
    ("releases automerged after 10 days",
     rules({"description": "r", "matchManagers": GA, "matchUpdateTypes": ["minor"],
            "minimumReleaseAge": "10 days", "automerge": True}), ["after \"10 days\""]),
    ("an age Renovate's format allows but this check cannot read",
     rules({"description": "r", "matchManagers": GA, "matchUpdateTypes": ["minor"],
            "minimumReleaseAge": "soon", "automerge": True}), ["after \"soon\""]),
    ("every Actions update automerged with no types named",
     rules({"description": "all", "matchManagers": GA, "automerge": True}),
     ["automerges GitHub Actions digest updates", "after \"no wait\""]),
    ("Actions updates not automerged",
     rules({"description": "r", "matchManagers": GA, "automerge": False}), []),
    ("an image digest rule that automerges",
     rules({"description": "img", "matchManagers": ["docker-compose"], "matchUpdateTypes": ["digest"], "automerge": True}), []),
]
PRC = {"automergeType": "pr-comment"}
table += [
    ("automerge with Renovate allowed to merge by itself",
     json.dumps({"packageRules": [{"matchManagers": ["docker-compose"], "matchUpdateTypes": ["digest"],
                                   "automerge": True}]}),
     ["Renovate may merge by itself"]),
    ("automerge with pr-comment at the top",
     json.dumps({**PRC, "packageRules": [{"matchManagers": ["docker-compose"], "matchUpdateTypes": ["digest"],
                                          "automerge": True}]}), []),
    ("pr-comment at the top but a rule sets pr",
     json.dumps({**PRC, "packageRules": [{"description": "x", "matchManagers": ["docker-compose"],
                                          "automerge": True, "automergeType": "pr"}]}),
     ["also set in: x"]),
    ("nothing automerged, no pr-comment needed",
     json.dumps({"packageRules": [{"matchManagers": ["docker-compose"], "automerge": False}]}), []),
]
for label, cfg, expected in table:
    proc = run(cfg)
    warnings = [l for l in proc.stderr.splitlines() if "warning:" in l]
    ok = proc.returncode == 0 and len(warnings) == len(expected) and all(
        any(x in w for w in warnings) for x in expected)
    report(ok, f"server config, {label}: {len(expected)} warning(s), exit 0",
           f"rc={proc.returncode}\n{proc.stderr}{proc.stdout}")

proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(ROOT / "renovate.json5")], capture_output=True, text=True)
report(proc.returncode == 0 and not proc.stderr.strip(), "the scaffold's renovate.json5 passes with no warning",
       proc.stderr + proc.stdout)

# --- The shared server preset (renovate/server.json5) -------------------------
TAG = "v2026.12.09.6"
PRESET_REF = "github>backbar-dev/machine//renovate/server.json5#" + TAG
preset_text = (ROOT / "renovate/server.json5").read_text()
preset = json.loads(crc.strip_json5(preset_text))
report(preset.get("automergeType") == "pr-comment"
       and not any(r.get("automergeType") not in (None, "pr-comment") for r in preset["packageRules"]),
       "server preset: Renovate only comments; the named-check gate is the only merge path")

# A server that extends the preset and holds only its first-party rule. The
# rule leaves the gateway out with a leading "!", as the server template does.
LOCAL = {
    "extends": ["config:recommended", PRESET_REF],
    "packageRules": [{
        "description": "First-party app images update in their own group",
        "matchDatasources": ["docker"],
        "matchPackageNames": ["ghcr.io/uppertoe/**", "!ghcr.io/uppertoe/vps-scaffold-auth"],
        "matchUpdateTypes": ["digest", "pin", "pinDigest"],
        "minimumReleaseAge": "0 days",
        "groupName": "first-party image digests",
        "automerge": True,
        "rebaseWhen": "conflicted",
    }],
}


def rule_applies(rule, package, manager, update_type, datasource="docker", file_name="", version=None):
    """Whether one packageRule matches one update, for the matchers these configs use."""
    def glob(pattern, name):
        if pattern.startswith("/") and pattern.endswith("/"):
            return re.search(pattern[1:-1], name) is not None
        return fnmatch.fnmatch(name, pattern.replace("**", "*"))
    if "matchCurrentVersion" in rule and (version is None or not glob(rule["matchCurrentVersion"], version)):
        return False
    if "matchDepNames" in rule and package not in rule["matchDepNames"]:
        return False
    if "matchCurrentValue" in rule and version != rule["matchCurrentValue"]:
        return False
    if "matchFileNames" in rule and not any(glob(g, file_name) for g in rule["matchFileNames"]):
        return False
    if "matchManagers" in rule and manager not in rule["matchManagers"]:
        return False
    if "matchUpdateTypes" in rule:
        types = rule["matchUpdateTypes"]
        if "!" + update_type in types or (any(not u.startswith("!") for u in types) and update_type not in types):
            return False
    if "matchDatasources" in rule and datasource not in rule["matchDatasources"]:
        return False
    if "matchCategories" in rule:
        category = {"docker-compose": "docker", "dockerfile": "docker", "github-actions": "ci"}.get(manager)
        if category not in rule["matchCategories"]:
            return False
    if "matchPackageNames" in rule:
        names = rule["matchPackageNames"]
        positive = [n for n in names if not n.startswith("!")]
        negative = [n[1:] for n in names if n.startswith("!")]
        if positive and not any(glob(n, package) for n in positive):
            return False
        if any(glob(n, package) for n in negative):
            return False
    return True


def applied(config, package, manager, update_type, datasource="docker", file_name="", version=None):
    out = {}
    for rule in with_effective_rules(config):
        if rule_applies(rule, package, manager, update_type, datasource, file_name, version):
            for key in ("automerge", "minimumReleaseAge", "minimumReleaseAgeBehaviour", "allowedVersions", "groupName", "enabled", "pinDigests", "rebaseWhen"):
                if key in rule:
                    out[key] = rule[key]
    return out


def with_effective_rules(config):
    return crc.with_presets(config)["packageRules"]


GATEWAY = "ghcr.io/uppertoe/vps-scaffold-auth"

# What Machine itself pins and every server runs.
for name, manager, source, path in (
        ("caddy", "docker-compose", "docker", "docker/caddy.base.yml"),
        ("nginx", "docker-compose", "docker", "docker/egress-proxy.yml"),
        ("restic/restic", "custom.regex", "github-release-attachments", "pins/host-tools.yml"),
        ("getsops/sops", "custom.regex", "github-release-attachments", "pins/host-tools.yml"),
        ("FiloSottile/age", "custom.regex", "github-release-attachments", "pins/host-tools.yml")):
    for update in ("major", "minor", "patch"):
        e = applied(config, name, manager, update, source, path)
        if update == "major":
            report(not e.get("automerge"), f"scaffold config: a person merges a major version of {name}", str(e))
        else:
            report(e.get("automerge") is True and e.get("minimumReleaseAge") == "3 days"
                   and e.get("minimumReleaseAgeBehaviour") == "timestamp-required",
                   f"scaffold config: a {update} version of {name} waits 3 days from its date, then automerges", str(e))
patterns = [p[1:-1] for p in config["docker-compose"]["managerFilePatterns"]]
for path in ("docker/caddy.base.yml", "docker/egress-proxy.yml"):
    report(any(re.search(p, path) for p in patterns), f"scaffold config: Renovate reads {path}", str(patterns))
nginx = applied(config, "nginx", "docker-compose", "minor", "docker", "docker/egress-proxy.yml")["allowedVersions"]
report([v for v in ("1.30.9-alpine-slim", "1.31.2-alpine-slim", "1.32.0-alpine-slim", "2.0.0-alpine-slim")
        if re.search(nginx[1:-1], v)] == ["1.30.9-alpine-slim", "1.32.0-alpine-slim", "2.0.0-alpine-slim"],
       "scaffold config: nginx is offered its stable versions only", nginx)
# The jobs that test a server's scripts stay on the servers' Ubuntu.
ci = (ROOT / ".github/workflows/ci.yml").read_text()
images = re.findall(r"\bubuntu:(\S+?)@", ci)
runners = re.findall(r"runs-on: ubuntu-(\d\S*)", ci)
report(set(images) == {"24.04"} and len(images) >= 5 and set(runners) == {"24.04"} and len(runners) >= 5,
       "CI tests the servers' scripts on Ubuntu 24.04", f"images {images}, runners {runners}")
for manager, source in (("github-actions", "github-runners"), ("custom.regex", "docker")):
    for now, held in (("24.04", True), ("26.04", False)):
        e = applied(config, "ubuntu", manager, "major", source, ".github/workflows/ci.yml", now)
        report(("allowedVersions" in e) is held and (not held or [v for v in ("24.04", "24.10", "26.04", "28.04")
               if re.search(e["allowedVersions"][1:-1], v)] == ["24.04"]),
               f"scaffold config: Ubuntu {now} from {source} {'stays' if held else 'may move'}", str(e))
for image in (GATEWAY, "ghcr.io/backbar-dev/interlock"):
    for update in ("digest", "major"):
        bridge = applied(LOCAL, image, "docker-compose", update)
        report(bridge.get("automerge") is False and bridge.get("groupName") == "sign-in gateway",
               f"server preset: {image} {update} stays held", str(bridge))
e = applied(LOCAL, GATEWAY, "docker-compose", "digest")
report(e.get("automerge") is False and e.get("groupName") == "sign-in gateway",
       "server preset: a gateway digest is held, in its own pull request, behind the first-party rule", str(e))
e = applied(LOCAL, GATEWAY, "docker-compose", "major")
report(e.get("automerge") is False and e.get("groupName") == "sign-in gateway",
       "server preset: a gateway release is held too", str(e))
e = applied(LOCAL, "ghcr.io/uppertoe/sample-worker", "docker-compose", "digest")
report(e.get("automerge") is True and e.get("groupName") == "first-party image digests"
       and e.get("minimumReleaseAge") == "0 days",
       "server preset: a first-party digest automerges at once in the first-party group", str(e))
e = applied(LOCAL, "caddy", "docker-compose", "digest")
report(e.get("automerge") is True and e.get("groupName") == "docker image digests"
       and e.get("minimumReleaseAge") == "3 days",
       "server preset: a third-party digest waits 3 days and joins the digest group", str(e))
# The same digest appears in the decisions file and the generated Compose file.
# A branch that changes only one of them fails the server's render check.
decisions = "apps/notices/backbar-decisions.yaml"
yaml_images = [m for m in preset["customManagers"] if m["customType"] == "jsonata" and m.get("fileFormat") == "yaml"]
report(len(yaml_images) == 1 and yaml_images[0].get("datasourceTemplate") == "docker"
       and yaml_images[0].get("managerFilePatterns") == ["apps/*/backbar-decisions.yaml"]
       and any("[image, services.*]" in query for query in yaml_images[0]["matchStrings"]),
       "server preset: read image decisions in the copy folder")
for image in ("caddy", "ghcr.io/uppertoe/sample-worker", GATEWAY, "ghcr.io/backbar-dev/interlock"):
    pin = applied(LOCAL, image, "custom.jsonata", "digest", file_name=decisions)
    render = applied(LOCAL, image, "docker-compose", "digest", file_name="apps/notices/docker-compose.yml")
    for key in ("groupName", "minimumReleaseAge", "automerge"):
        report(pin.get(key) == render.get(key), f"server preset: {image} shares {key} across both files",
               f"decisions {pin}, Compose {render}")
for update in ("major", "minor", "patch", "rollback"):
    tag = applied(LOCAL, "caddy", "custom.jsonata", update, file_name=decisions)
    report(tag.get("enabled") is False, f"server preset: decisions keep the declared tag on {update}", str(tag))
other = applied(LOCAL, "caddy", "custom.jsonata", "digest", file_name="inventory.yaml")
report(not other.get("automerge") and "minimumReleaseAge" not in other,
       "server preset: leave unrelated YAML managers alone", str(other))

# Versions of third-party images: (image, the version pinned now, updates that
# merge by themselves, updates a person merges).
for image, now, alone, person in (
        ("binwiederhier/ntfy", "v2.38.3", ("minor", "patch"), ("major",)),
        ("caddy", "2.11.9-alpine", ("minor", "patch"), ("major",)),
        ("postgres", "18.1-alpine", ("minor", "patch"), ("major",)),
        ("example/tool", "0.9.1", (), ("major", "minor", "patch")),
        ("example/calendar", "2026.12.1", (), ("major", "minor", "patch")),
        ("ubuntu", "26.04", (), ("major", "minor", "patch")),
        ("ubuntu", "24.10", (), ("major", "minor", "patch")),
        ("clickhouse/clickhouse-server", "25.3.1", (), ("major", "minor", "patch")),
        ("example/date", "20.261201.1", (), ("major", "minor", "patch")),
        ("grafana/grafana", "12.1.0", ("minor", "patch"), ("major",)),
        ("example/moving", "latest", (), ("major", "minor", "patch")),
        ("ghcr.io/example/tool", "1.2.3", (), ("major", "minor", "patch")),
        ("quay.io/example/tool", "1.2.3", (), ("major", "minor", "patch")),
        ("registry.example.org:5000/tool", "1.2.3", (), ("major", "minor", "patch")),
        ("ghcr.io/uppertoe/sample-worker", "1.2.3", (), ("major", "minor", "patch")),
        (GATEWAY, "1.2.3", (), ("major", "minor", "patch")),
        ("ghcr.io/backbar-dev/interlock", "1.2.3", (), ("major", "minor", "patch"))):
    for update in alone:
        e = applied(LOCAL, image, "docker-compose", update, version=now)
        report(e.get("automerge") is True and e.get("minimumReleaseAge") == "3 days"
               and e.get("minimumReleaseAgeBehaviour") == "timestamp-required",
               f"server preset: {image} {now} takes a {update} version by itself, 3 days after its date", str(e))
    for update in person:
        e = applied(LOCAL, image, "docker-compose", update, version=now)
        report(not e.get("automerge"), f"server preset: a person merges a {update} version of {image} {now}", str(e))
e = applied(LOCAL, "postgres", "docker-compose", "major")
report(e.get("enabled") is False, "server preset: no Postgres major update", str(e))
e = applied(LOCAL, "postgres", "docker-compose", "minor")
report(e.get("enabled") is not False, "server preset: a Postgres minor update is still proposed", str(e))
e = applied(LOCAL, "actions/checkout", "github-actions", "digest", "github-tags")
report(e.get("automerge") is False, "server preset: an Actions digest update is read by a person", str(e))
for ut in ("major", "minor", "patch", "replacement"):
    e = applied(LOCAL, "actions/checkout", "github-actions", ut, "github-tags")
    report(e.get("automerge") is True and crc.age_days(e.get("minimumReleaseAge")) >= 14,
           f"server preset: an Actions {ut} release waits 14 days, then automerges", str(e))
report(preset["git-submodules"] == {"enabled": False} and preset["cloneSubmodules"] is True
       and preset["cloneSubmodulesFilter"] == ["scaffold"],
       "server preset: Renovate's own submodule lookup is off, and the scaffold is cloned for the update step",
       str(preset.get("git-submodules")))
bump = [r for r in preset["packageRules"] if "postUpgradeTasks" in r]
report(len(bump) == 1 and bump[0].get("matchDatasources") == ["github-releases"]
       and bump[0].get("matchDepNames") == ["backbar-dev/machine"]
       and bump[0].get("minimumReleaseAge") == "3 days"
       and bump[0].get("minimumReleaseAgeBehaviour") == "timestamp-required"
       and bump[0].get("automerge") is True and bump[0].get("groupName") == "scaffold",
       "server preset: the Machine release tag is the one scaffold update, 3 days old with a required timestamp",
       str(bump))
image_wait = next(r for r in preset["packageRules"] if r.get("matchDatasources") == ["docker"] and "minimumReleaseAge" in r)
report(image_wait["minimumReleaseAge"] == bump[0]["minimumReleaseAge"],
       "server preset: Machine releases wait as long as third-party images", str(image_wait))
report(not [m for m in preset["customManagers"] if m.get("datasourceTemplate") == "git-refs"],
       "server preset: nothing looks the scaffold up on main", str(preset["customManagers"]))
bump = bump[0]
cmd = bump["postUpgradeTasks"]["commands"][0]
report("exec bash scaffold/scripts/server/check-server-files.sh --fix" in cmd and "merge-base --is-ancestor HEAD FETCH_HEAD" in cmd
       and bump["postUpgradeTasks"]["executionMode"] == "branch",
       "server preset: the scaffold bump runs the verified command, never the server's shim", cmd)
documented = (ROOT / "docs/12-applying-scaffold-updates.md").read_text().split("<!-- scaffold-bump-command:begin -->\n```\n")[1].split("\n")[0]
report(cmd == documented, "server preset: the command is the one in docs/12, character for character", cmd)

# The reason for the "!": without it the later first-party rule takes the gateway back.
unsafe = json.loads(json.dumps(LOCAL))
unsafe["packageRules"][0]["matchPackageNames"] = ["ghcr.io/uppertoe/**"]
e = applied(unsafe, GATEWAY, "docker-compose", "digest")
report(e.get("automerge") is True and e.get("groupName") == "first-party image digests",
       "server preset: without the leading ! a first-party rule would automerge the gateway (why the template has it)", str(e))

# The checks hold the assembled config, and the preset is enough for ignorePaths.
manifest = [l.split() for l in (ROOT / "server-files/MANIFEST").read_text().splitlines()
            if l.strip() and not l.startswith("#")]
def has_actions(p):
    return any(l.lstrip(" -").startswith("uses:") for l in (ROOT / "server-files" / p).read_text().splitlines())
# A ref workflow names the scaffold commit, which the scaffold update writes,
# so it is not ignored; the others are.
bumped = [p for k, p in manifest if p.startswith(".github/workflows/") and k == "ref"]
live = [p for k, p in manifest if p.startswith(".github/workflows/") and k in ("exact", "optional") and has_actions(p)]
retired = [p for k, p in manifest if p.startswith(".github/workflows/") and k == "retired"]
report(bool(bumped), "server preset: the MANIFEST names ref workflows that carry the scaffold commit", str(bumped))
ignored = preset["ignorePaths"]
report(not any(p in ignored for p in bumped),
       "server preset: ignorePaths leaves the scaffold callers alone",
       str([p for p in bumped if p in ignored]))
report(all(p in ignored for p in live + retired),
       "server preset: ignorePaths holds every workflow the MANIFEST names with an action reference, and every retired one",
       str([p for p in live + retired if p not in ignored]))
proc = subprocess.run(
    [sys.executable, "-I", str(CHECKER), str(ROOT / "renovate/server.json5")]
    + [a for p in live for a in ("--managed-workflow", p)],
    capture_output=True, text=True)
report(proc.returncode == 0 and not proc.stderr.strip(), "server preset: the checker passes it with every managed workflow, and no warning",
       proc.stderr + proc.stdout)
with tempfile.TemporaryDirectory() as tmp:
    cfg = pathlib.Path(tmp) / "renovate.json5"
    cfg.write_text(json.dumps(LOCAL))
    both = ([a for p in live for a in ("--managed-workflow", p)]
            + [a for p in bumped for a in ("--bumped-workflow", p)])
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg)] + both, capture_output=True, text=True)
    report(proc.returncode == 0 and not proc.stderr.strip(),
           "server preset: a server that only extends it passes the checker, ignorePaths taken from the preset",
           proc.stderr + proc.stdout)
    # The Machine update and its 3-day wait belong to the preset alone. The
    # reviewer's probe p2: a server rule that turns the wait off is refused.
    p2 = {"matchDepNames": ["backbar-dev/machine"], "matchDatasources": ["github-releases"],
          "minimumReleaseAge": "0 days", "minimumReleaseAgeBehaviour": "timestamp-optional",
          "postUpgradeTasks": {"commands": []}}
    overrides = [
        ("p2", {"packageRules": LOCAL["packageRules"] + [p2]}),
        ("a wait on every update", {"packageRules": [{"minimumReleaseAge": "0 days"}]}),
        ("the scaffold submodule", {"packageRules": [{"matchManagers": ["git-submodules"], "enabled": True}]}),
        ("a negated datasource", {"packageRules": [{"matchDatasources": ["!docker"], "minimumReleaseAge": "0 days"}]}),
        ("a regex that finds Machine", {"packageRules": [{"matchPackageNames": ["/machine/"], "automerge": False}]}),
        ("the submodule lookup", {"git-submodules": {"enabled": True}}),
        ("the submodule clone", {"cloneSubmodules": False}),
    ]
    # Renovate ignores case in globs. A selector we cannot interpret does
    # not establish that a rule only applies to other dependencies.
    for key, value in (
        ("matchDepNames", "Backbar-Dev/Machine"),
        ("matchPackageNames", "Backbar-Dev/Mach*"),
        ("matchManagers", "Custom.Regex"),
        ("matchDatasources", "GitHub-Releases"),
        ("matchDepNames", "/MACHINE/i"),
        ("matchPackageNames", r"/^backbar-dev\/machine$/"),
        ("matchDepNames", "{backbar-dev,other}/machine"),
        ("matchDepNames", "[Bb]ackbar-dev/machine"),
        ("matchDepNames", "backbar-dev/**/machine"),
        ("matchDepPatterns", "machine"),
    ):
        overrides.append((f"{key} {value}", {"packageRules": [{key: [value], "minimumReleaseAge": "0 days"}]}))
    overrides.append(("preset in a rule", {"packageRules": [{
        "extends": "local>me/presets:fast", "matchDatasources": ["docker"]}]}))
    for label, extra in overrides:
        cfg.write_text(json.dumps({**LOCAL, **extra}))
        proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg)], capture_output=True, text=True)
        report(proc.returncode == 1 and ("belong to the shared preset alone" in proc.stdout
                                         or "is set by the shared preset alone" in proc.stdout),
               f"server config: an override of the Machine update is refused ({label})", proc.stdout)
    # The platform's demo server extends server-demo.json5 in place of
    # server.json5, and is held to the same refusals; extending both is refused.
    DEMO_REF = "github>backbar-dev/machine//renovate/server-demo.json5#" + TAG
    demo = {**LOCAL, "extends": ["config:recommended", DEMO_REF]}
    cfg.write_text(json.dumps(demo))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg)] + both, capture_output=True, text=True)
    report(proc.returncode == 0 and not proc.stderr.strip(),
           "demo preset: a server that extends server-demo.json5 alone passes", proc.stderr + proc.stdout)
    cfg.write_text(json.dumps({**LOCAL, "extends": ["config:recommended", PRESET_REF, DEMO_REF]}))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg)], capture_output=True, text=True)
    report(proc.returncode == 1 and "a server extends exactly one shared preset" in proc.stdout,
           "demo preset: a config that extends both shared presets is refused", proc.stdout)
    for label, extra in overrides:
        cfg.write_text(json.dumps({**demo, **extra}))
        proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg)], capture_output=True, text=True)
        report(proc.returncode == 1 and ("belong to the shared preset alone" in proc.stdout
                                         or "is set by the shared preset alone" in proc.stdout),
               f"demo preset: an override of the Machine update is still refused ({label})", proc.stdout)
    for base in (LOCAL, demo):
        pin = base["extends"][-1]
        for extra in ({"extends": [*base["extends"], "local>me/presets:fast"]},
                      {"ignorePresets": [pin]}, {"ignorePresets": [PRESET_REF]}):
            report(bool(crc.machine_override_problems("server", {**base, **extra})),
                   f"server preset: cannot replace or ignore {pin} ({extra})", "")
        report(not crc.machine_override_problems("server", {**base, "ignorePresets": ["workarounds:javaLTSVersions"]}),
               f"server preset: may ignore an unrelated preset beside {pin}", "")
    # The demo preset is server.json5 plus one rule: the Machine release waits 0 days.
    prod, dem = crc.with_presets({"extends": [PRESET_REF]}), crc.with_presets({"extends": [DEMO_REF]})
    extra = dem["packageRules"][len(prod["packageRules"]):]
    report({k: v for k, v in dem.items() if k not in ("packageRules", "description")}
           == {k: v for k, v in prod.items() if k not in ("packageRules", "description")}
           and dem["packageRules"][:len(prod["packageRules"])] == prod["packageRules"]
           and len(extra) == 1 and extra[0]["minimumReleaseAge"] == "0 days"
           and extra[0]["matchDepNames"] == ["backbar-dev/machine"]
           and set(extra[0]) == {"description", "matchManagers", "matchDepNames", "matchDatasources", "minimumReleaseAge"},
           "demo preset: it changes only the Machine release wait, to 0 days", json.dumps(extra))
    narrow = {"matchDatasources": ["docker"], "matchPackageNames": ["postgres"], "minimumReleaseAge": "7 days"}
    cfg.write_text(json.dumps({**LOCAL, "packageRules": LOCAL["packageRules"] + [narrow]}))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg)], capture_output=True, text=True)
    report(proc.returncode == 0, "server config: a rule for its own images may set a wait", proc.stdout)
    for rule in (
        {"matchPackageNames": ["postgres"], "matchUpdateTypes": ["major"], "enabled": False},
        {"matchDatasources": ["docker"], "matchPackageNames": ["postgres"], "matchUpdateTypes": ["major"],
         "enabled": False},
        {"matchDatasources": ["docker"], "matchPackageNames": ["/POSTGRES/i"], "enabled": False},
    ):
        cfg.write_text(json.dumps({**LOCAL, "packageRules": LOCAL["packageRules"] + [rule]}))
        proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg)], capture_output=True, text=True)
        report(proc.returncode == 0, f"server config: postgres hold is independent of Machine ({rule})", proc.stdout)
    # A server that does not extend the preset has no scaffold update at all.
    cfg.write_text(json.dumps({"extends": ["config:recommended"], "ignorePaths": []}))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--bumped-workflow", bumped[0]],
                          capture_output=True, text=True)
    report(proc.returncode == 1 and "does not extend the shared preset" in proc.stdout,
           "server config: a config without the preset is refused", proc.stdout)
    cfg.write_text(json.dumps({"extends": ["config:recommended"]}))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--managed-workflow", live[0]],
                          capture_output=True, text=True)
    report(proc.returncode == 1 and "ignorePaths does not list" in proc.stdout,
           "server preset: a server that does not extend it is still held to ignorePaths", proc.stdout)
    # Renovate joins packageRules and customManagers but replaces ignorePaths, so a
    # server that sets its own ignorePaths loses the preset's and the checker says so.
    cfg.write_text(json.dumps({**LOCAL, "ignorePaths": ["extra/**"], "customManagers": [{"customType": "regex"}]}))
    merged = crc.with_presets(json.loads(cfg.read_text()))
    base = crc.with_presets({"extends": [PRESET_REF]})
    report(merged["ignorePaths"] == ["extra/**"] and len(merged["packageRules"]) == len(base["packageRules"]) + 1
           and len(merged["customManagers"]) == len(base["customManagers"]) + 1,
           "server preset: packageRules and customManagers are joined with the preset's, ignorePaths is replaced (as in Renovate)",
           str(merged["ignorePaths"]))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--managed-workflow", live[0]],
                          capture_output=True, text=True)
    report(proc.returncode == 1 and "ignorePaths does not list" in proc.stdout,
           "server preset: a server that replaces ignorePaths is held to the managed workflows", proc.stdout)
    # a hostile local rule that automerges Actions digests is still warned about
    cfg.write_text(json.dumps({**LOCAL, "packageRules": LOCAL["packageRules"] + [
        {"description": "oops", "matchManagers": GA, "matchUpdateTypes": ["digest"], "automerge": True}]}))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg)], capture_output=True, text=True)
    report(proc.returncode == 0 and "'oops' automerges GitHub Actions digest updates" in proc.stderr,
           "server preset: the checker still warns about a local rule that automerges Actions digests", proc.stderr)
    # a scaffold preset the scaffold does not hold fails, rather than being skipped
    cfg.write_text(json.dumps({"extends": ["github>backbar-dev/machine//renovate/nope.json5#" + TAG]}))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg)], capture_output=True, text=True)
    report(proc.returncode == 1 and "nope.json5, which this scaffold does not hold" in proc.stdout,
           "server preset: a preset the scaffold does not hold is a problem, not skipped", proc.stderr + proc.stdout)

# --- The release tag on a scaffold preset ---------------------------------------
def check(extends, *args):
    cfg.write_text(json.dumps({"extends": extends}))
    return subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), *args], capture_output=True, text=True)

SRV = "github>backbar-dev/machine//renovate/server.json5"
with tempfile.TemporaryDirectory() as tmp:
    cfg = pathlib.Path(tmp) / "renovate.json5"
    for label, ref in [("no tag", SRV), ("a branch", SRV + "#main"), ("a sha", SRV + "#4e565d60"),
                       ("an empty tag", SRV + "#"), ("a tag-like branch name", SRV + "#v1")]:
        proc = check(["config:recommended", ref])
        report(proc.returncode == 1 and "without a release tag" in proc.stdout,
               f"tag pin: a preset named with {label} is refused", proc.stdout)
    proc = check(["config:recommended", SRV + "#v2026.12.09"])
    report(proc.returncode == 0, "tag pin: a vYYYY.MM.DD tag is accepted", proc.stdout)
    proc = check(["config:recommended", SRV + "#v2026.12.09.12"])
    report(proc.returncode == 0, "tag pin: a vYYYY.MM.DD.N tag is accepted", proc.stdout)
    proc = check(["config:recommended", PRESET_REF, "github>backbar-dev/machine//renovate/server-demo.json5"])
    report(proc.returncode == 1 and "server-demo.json5 is named without a release tag" in proc.stdout,
           "tag pin: the demo preset also needs a release tag", proc.stdout)

    # The scaffold checkout: A (tagged v2026.12.01), B (untagged, HEAD); a later tag on a branch HEAD does not contain.
    sc = pathlib.Path(tmp) / "scaffold"
    def git(*a):
        return subprocess.run(["git", "-C", str(sc), "-c", "user.name=t", "-c", "user.email=t@example.org",
                               "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *a],
                              capture_output=True, text=True, check=True).stdout
    subprocess.run(["git", "init", "-q", "-b", "main", str(sc)], check=True)
    (sc / "renovate").mkdir()
    (sc / "renovate/server.json5").write_text('{"ignorePaths": ["at-tag-a/**"]}')
    (sc / "a").write_text("a"); git("add", "a", "renovate"); git("commit", "-q", "-m", "a")
    git("tag", "v2026.12.01"); git("tag", "v2026.12.09.9"); git("tag", "v2026.12.09.10"); git("tag", "not-a-release")
    (sc / "renovate/server.json5").write_text('{"ignorePaths": ["at-head/**"]}')
    (sc / "b").write_text("b"); git("add", "b", "renovate"); git("commit", "-q", "-m", "b")
    git("checkout", "-q", "-b", "other"); (sc / "c").write_text("c"); git("add", "c"); git("commit", "-q", "-m", "c")
    git("tag", "v2026.12.20"); git("checkout", "-q", "main")
    report(crc.scaffold_release_tag(str(sc)) == "v2026.12.09.10",
           "tag pin: the scaffold's tag is the newest release tag it contains (numeric order, merged only)",
           str(crc.scaffold_release_tag(str(sc))))
    proc = check(["config:recommended", SRV + "#v2026.12.09.10"], "--scaffold-dir", str(sc))
    report(proc.returncode == 0, "tag pin: a tag equal to the scaffold's passes", proc.stdout)
    for stale in ("v2026.12.09.9", "v2026.12.20", "v2026.12.01"):
        proc = check(["config:recommended", SRV + "#" + stale], "--scaffold-dir", str(sc))
        report(proc.returncode == 1 and "the scaffold is at v2026.12.09.10" in proc.stdout,
               f"tag pin: a tag that differs from the scaffold's ({stale}) fails", proc.stdout)
    proc = check(["config:recommended", SRV + "#v2026.12.20"], "--scaffold-dir", str(sc), "--fix")
    report(proc.returncode == 0 and "#v2026.12.09.10" in cfg.read_text() and "v2026.12.20" not in cfg.read_text(),
           "tag pin: --fix writes the scaffold's tag", proc.stdout + cfg.read_text())
    cfg.write_text('{"extends": ["config:recommended", "%s"]}' % SRV)
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--scaffold-dir", str(sc), "--fix"],
                          capture_output=True, text=True)
    report(proc.returncode == 0 and SRV + "#v2026.12.09.10" in cfg.read_text(),
           "tag pin: --fix adds a tag to a preset named without one", proc.stdout + cfg.read_text())
    before = cfg.read_text()
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--scaffold-dir", str(sc), "--fix"],
                          capture_output=True, text=True)
    report(cfg.read_text() == before and proc.returncode == 0, "tag pin: --fix leaves a correct file alone", proc.stdout)
    # --fix writes through no symbolic link
    real = pathlib.Path(tmp) / "real.json5"; real.write_text(json.dumps({"extends": [SRV + "#v2026.12.01"]}))
    link = pathlib.Path(tmp) / "link.json5"; link.symlink_to(real)
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(link), "--scaffold-dir", str(sc), "--fix"],
                          capture_output=True, text=True)
    report("v2026.12.01" in real.read_text() and proc.returncode == 1,
           "tag pin: --fix does not write through a symbolic link", proc.stdout + real.read_text())
    # --fix touches only the tag on scaffold presets
    other = {"extends": ["github>other/repo//preset#v1", SRV + "#v2026.12.01"], "labels": ["x"]}
    cfg.write_text(json.dumps(other))
    subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--scaffold-dir", str(sc), "--fix"], capture_output=True, text=True)
    got = json.loads(cfg.read_text())
    report(got["extends"][0] == "github>other/repo//preset#v1" and got["labels"] == ["x"] and got["extends"][1].endswith("#v2026.12.09.10"),
           "tag pin: --fix leaves every other extends entry and setting alone", cfg.read_text())
    # Renovate reads the preset at the pinned tag, so the check must too (not at the checkout's HEAD)
    cfg.write_text(json.dumps({"extends": [SRV + "#v2026.12.09.10"]}))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--scaffold-dir", str(sc),
                           "--managed-workflow", "at-tag-a/x.yml"], capture_output=True, text=True)
    report(proc.returncode == 0 and not proc.stdout,
           "tag pin: the preset is judged as the pinned tag holds it, not as the checkout's HEAD does",
           proc.stdout + proc.stderr)
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--scaffold-dir", str(sc),
                           "--managed-workflow", "at-head/x.yml"], capture_output=True, text=True)
    report(proc.returncode == 1 and "ignorePaths does not list" in proc.stdout,
           "tag pin: what only HEAD holds is not credited to the pinned tag", proc.stdout)
    cfg.write_text(json.dumps({"extends": [SRV + "#v2026.12.09.10"]}))
    # a tag the checkout does not hold is a problem, not a silent pass
    cfg.write_text(json.dumps({"extends": [SRV + "#v2026.12.30"]}))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--scaffold-dir", str(sc)], capture_output=True, text=True)
    report(proc.returncode == 1 and "does not hold at v2026.12.30" in proc.stdout,
           "tag pin: a preset at a tag the checkout lacks is a problem", proc.stdout)
    # a failed fetch of the tags is said, not passed over silently
    import contextlib, io
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        got = crc.scaffold_release_tag(str(sc), url="file:///nonexistent/repository")
    report(got == "v2026.12.09.10" and "tags could not be fetched" in err.getvalue(),
           "tag pin: a failed tag fetch warns and falls back to the tags held", err.getvalue())
    # a scaffold with no release tag: the tag shape is still required, and the missing tag is said, not guessed
    bare = pathlib.Path(tmp) / "bare"; subprocess.run(["git", "init", "-q", "-b", "main", str(bare)], check=True)
    cfg.write_text(json.dumps({"extends": [SRV + "#v2026.12.01"]}))
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(cfg), "--scaffold-dir", str(bare)], capture_output=True, text=True)
    report(proc.returncode == 0 and "no release tag could be read" in proc.stderr,
           "tag pin: with no readable scaffold tag the comparison is skipped with a warning", proc.stderr + proc.stdout)

# A preset that extends another scaffold preset without a tag is refused.
with tempfile.TemporaryDirectory() as tmp:
    old_dir = crc.PRESET_DIR
    crc.PRESET_DIR = pathlib.Path(tmp)
    try:
        (pathlib.Path(tmp) / "outer.json5").write_text(json.dumps(
            {"extends": ["github>backbar-dev/machine//renovate/inner.json5"]}))
        (pathlib.Path(tmp) / "inner.json5").write_text("{}")
        problems = []
        crc.with_presets({"extends": ["github>backbar-dev/machine//renovate/outer.json5#" + TAG]}, (), problems)
        report(len(problems) == 1 and "without a release tag" in problems[0],
               "tag pin: a preset that extends another scaffold preset without a tag is a problem", str(problems))
        (pathlib.Path(tmp) / "outer.json5").write_text(json.dumps(
            {"extends": ["github>backbar-dev/machine//renovate/inner.json5#" + TAG]}))
        problems = []
        crc.with_presets({"extends": ["github>backbar-dev/machine//renovate/outer.json5#" + TAG]}, (), problems)
        report(not problems, "tag pin: a pinned nested preset is not a problem", str(problems))
        (pathlib.Path(tmp) / "outer.json5").write_text(json.dumps({"extends": ["./inner.json5"]}))
        problems = []
        crc.with_presets({"extends": ["github>backbar-dev/machine//renovate/outer.json5#" + TAG]}, (), problems)
        report(not problems, "tag pin: a relative nested preset takes its parent's tag", str(problems))
        report(crc.with_presets({"extends": ["./inner.json5"]}) == {},
               "tag pin: a relative preset in a server's own config is not read as a scaffold preset")
    finally:
        crc.PRESET_DIR = old_dir

# No shipped preset may import another preset from a moving branch.
for f in sorted((ROOT / "renovate").glob("*.json5")):
    problems = []
    crc.with_presets({"extends": ["github>backbar-dev/machine//renovate/%s#%s" % (f.name, TAG)]}, (), problems)
    report(not problems, f"shipped preset {f.name}: no unpinned nested scaffold preset", str(problems))
srv = json.loads(crc.strip_json5((ROOT / "renovate/server.json5").read_text()))
report("extends" not in srv, "server preset: it extends nothing, so nothing in it is read from a moving branch", str(srv.get("extends")))
report(srv["minimumReleaseAgeBehaviour"] == "timestamp-optional",
       "server preset: missing registry timestamps do not stall image updates")
for manager in ("docker-compose", "dockerfile", "custom.regex"):
    for update in ("digest", "pin", "pinDigest"):
        effect = applied(LOCAL, "caddy", manager, update)
        report(effect.get("minimumReleaseAge") == "3 days",
               f"server preset: a third-party {manager} {update} waits 3 days", str(effect))

# Platform removes this temporary Theatre contract and the extra manager
# together at the first authenticated protected calendar release.
def theatre_trial():
    import contextlib
    import io
    from unittest.mock import patch

    rev = "a" * 40
    staged = "b" * 40
    callers = [".github/workflows/ci.yml", ".github/workflows/secret-scan.yml"]
    previous = "c" * 40
    plan = [dict(path=f, group="scaffold", to=rev, writer=manager, **{"from": previous})
            for f, manager in [(".gitmodules", "git-submodules"), (callers[0], "custom.regex"),
                               (callers[1], "custom.regex"), ("renovate.json5", "custom.regex")]]
    raw = r'''{
  "extends": [
    "config:recommended",
    "github>backbar-dev/machine//renovate/server.json5#MACHINE_REVISION"
  ],
  "packageRules": [
    {
      "description": "First-party app images update in their own group",
      "matchDatasources": [
        "docker"
      ],
      "matchPackageNames": [
        "ghcr.io/uppertoe/**",
        "!ghcr.io/backbar-dev/interlock"
      ],
      "matchUpdateTypes": [
        "digest",
        "pin",
        "pinDigest"
      ],
      "groupName": "first-party image digests",
      "automerge": true,
      "rebaseWhen": "conflicted",
      "minimumReleaseAge": "0 days"
    }
  ],
  "customManagers": [
    {
      "customType": "regex",
      "description": "Theatre only. Remove with the first authenticated protected Machine calendar tag.",
      "managerFilePatterns": [
        "/^renovate\\.json5$/"
      ],
      "matchStrings": [
        "github>(?<depName>backbar-dev/machine)//renovate/server\\.json5#(?<currentDigest>[0-9a-f]{40})\""
      ],
      "datasourceTemplate": "git-refs",
      "packageNameTemplate": "https://github.com/{{{depName}}}",
      "currentValueTemplate": "main"
    }
  ]
}
'''.replace("MACHINE_REVISION", rev).encode()
    records = {
        "resolved_default_head": rev, "previous_group_revision": previous,
        "first_protected_calendar_tag": "never-issued",
        "repository": "backbar-dev/theatre", "theatre_tree": staged,
        "machine": "backbar-dev/machine", "verified_main": rev,
        "verified_signed_commit": rev, "anonymous_machine": rev,
        "default_branch": "main", "fetched_preset_sha256": crc.THEATRE_PRESET,
        "window": "approved-before-first-release", "calendar_releases": "never",
        "ring": "none", "resolution": "unambiguous", "reviewed_tree": staged,
        "grouped_digest_plan": plan,
    }
    fixture = {
        ".gitmodules": b'[submodule "scaffold"]\n\tpath = scaffold\n\turl = https://github.com/backbar-dev/machine.git\n',
        "renovate.json5": raw,
    }
    for f in callers + [".github/workflows/renovate-automerge.yml"]:
        fixture[f] = (ROOT / "server-files" / f).read_bytes().replace(
            b"SCAFFOLD_REPO", b"backbar-dev/machine").replace(b"SCAFFOLD_COMMIT", rev.encode())

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp).resolve()
        (root / "scaffold").mkdir()
        for name, data in fixture.items():
            f = root / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)

        def read(repo, cmd, *args):
            if cmd == "write-tree":
                return staged.encode()
            if cmd == "rev-parse":
                return rev.encode()
            if cmd in ("status", "diff-files", "for-each-ref"):
                return b""
            if cmd == "ls-tree":
                if args[-1] == "scaffold":
                    return f"160000 commit {rev}\tscaffold\n".encode()
                return b"100644 blob "
            if cmd != "cat-file":
                raise AssertionError(cmd)
            name = args[-1].split(":", 1)[1]
            return (ROOT / name).read_bytes() if repo == root / "scaffold" else (root / name).read_bytes()

        def trial(data):
            with contextlib.redirect_stderr(io.StringIO()):
                return crc.check_theatre(root, lambda tree, sha, nonce:
                                         None if data is None else {"challenge": nonce, **data})

        with patch.object(crc, "theatre_git", read):
            report(trial(records) == 0, "Theatre complete independent observation")
            report(trial(None) == 1, "Theatre absent observation refused")
            for field, wrong in (("from", rev), ("to", previous), ("writer", "github-actions"),
                                 ("group", "other"), ("path", ".gitmodules")):
                bad = [*plan[:-1], {**plan[-1], field: wrong}]
                report(trial({**records, "grouped_digest_plan": bad}) == 1, "Theatre rejects split " + field)
            for key, value in (("challenge", "replayed"), ("resolved_default_head", previous),
                               ("first_protected_calendar_tag", "issued"), ("previous_group_revision", rev),
                               ("repository", "another/server"), ("window", "retired"),
                               ("ring", "ring-3"), ("calendar_releases", "released"),
                               ("grouped_digest_plan", plan[:-1]), ("verified_main", "main"),
                               ("verified_signed_commit", None), ("fetched_preset_sha256", None)):
                report(trial({**records, key: value}) == 1, "Theatre rejects changed " + key)
            for f in callers + ["renovate.json5"]:
                (root / f).write_bytes(fixture[f].replace(rev.encode(), b"main"))
                report(trial(records) == 1, "Theatre rejects split " + f)
                (root / f).write_bytes(fixture[f])
        report(bool(crc.pin_problems("renovate.json5", json.loads(raw), None)),
               "ordinary servers still require release tags")


theatre_trial()


if fails:
    print(f"{fails} failure(s)")
    sys.exit(1)
print("all Renovate config tests passed")
