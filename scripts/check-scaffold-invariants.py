#!/usr/bin/env python3
"""check-scaffold-invariants.py -- lessons from live faults, held by CI.

Each check below guards a fault that reached a production box once. The
fault's fix was a line in a role; this keeps the line from quietly going.
Run from the repository root (CI's lint job does):

    python3 scripts/check-scaffold-invariants.py

Exit 1 with one line per problem, each saying what to change.
"""
import hashlib
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
ROLES = ROOT / "ansible" / "roles"
problems = []


def problem(path, msg):
    problems.append(f"{path.relative_to(ROOT) if isinstance(path, pathlib.Path) else path}: {msg}")


def uncommented(text):
    return [(n, line) for n, line in enumerate(text.splitlines(), 1)
            if line.strip() and not line.lstrip().startswith("#")]


# --- fail2ban before its package ---------------------------------------------
# apt starts fail2ban as it installs it, and the stock jail reads the last ten
# minutes of the journal; the failed sign-ins from before a fresh server had
# its keys then banned the operator mid-bootstrap (2026-12-06, 2026-12-07). The
# SSH jail, with its ignoreip, must be written before any task installs
# fail2ban.
common_tasks = ROLES / "common" / "tasks" / "main.yml"
ctext = common_tasks.read_text()
jail_at = ctext.find("- name: Deploy fail2ban SSH jail config")
install_at = ctext.find("- name: Install common packages")
if jail_at < 0 or install_at < 0:
    problem(common_tasks, "the fail2ban jail task or the common package install was not found")
elif jail_at > install_at:
    problem(common_tasks, "the fail2ban SSH jail is written after the package install; move "
            "'Deploy fail2ban SSH jail config' above 'Install common packages', or a fresh "
            "server bans its operator during the bootstrap")
jail_tpl = ROLES / "common" / "templates" / "fail2ban-jail-ssh.conf.j2"
if not jail_tpl.exists() or "ignoreip" not in jail_tpl.read_text():
    problem(jail_tpl, "the SSH jail must set ignoreip from common_fail2ban_ignore")

# --- systemd timers -------------------------------------------------------
# Requires= in a timer starts the service whenever the timer starts, which is
# at every boot: every batch job ran at once after each reboot (2026-07-07).
# Persistent=true on the heavy weekly jobs fired them together with the first
# backup after an outage and raised a false BACKUP FAILED; a timer whose
# comment says "No Persistent=true" must keep it that way.
NO_PERSISTENT = {"backup-verify.timer.j2", "restore-drill.timer.j2", "docker-prune.timer"}
timers = sorted(p for p in ROLES.rglob("*") if re.search(r"\.timer(\.j2)?$", p.name))
if not timers:
    problem("ansible/roles", "no *.timer files found; the timer checks cannot run")
for t in timers:
    text = t.read_text()
    in_timer = False
    for n, line in uncommented(text):
        s = line.strip()
        if s.startswith("["):
            in_timer = s == "[Timer]"
        if re.match(r"(Requires|BindsTo)\s*=", s):
            problem(t, f"line {n}: '{s}' in a timer starts its service at every boot; "
                       "use Unit= in [Timer] (or nothing) and remove this line")
        if re.match(r"Persistent\s*=\s*(true|yes|1|on)\b", s, re.I):
            if t.name in NO_PERSISTENT or re.search(r"No Persistent=true", text):
                problem(t, f"line {n}: Persistent=true on a timer that must not catch up "
                           "after downtime (see its comment); remove the line")
    if not re.search(r"^\[Timer\]", text, re.M):
        problem(t, "has no [Timer] section")

# --- AIDE exclusions ------------------------------------------------------
# The exclusion list is a list of regexes AIDE matches from the start of the
# path. Two lessons: binaries and system config must never be excluded, even
# when an upgrade makes them noisy; and every state directory the scaffold
# itself rewrites daily needs an exclusion, because nothing re-baselines
# between plays any more (2026-11-05: backup stamps tripped the daily check).
defaults = ROLES / "baseline-hardening" / "defaults" / "main.yml"
text = defaults.read_text()
m = re.search(r"^baseline_aide_exclude_paths:\n((?:[ \t]*(?:-.*|#.*)?\n)+)", text, re.M)
excludes = []
if not m:
    problem(defaults, "baseline_aide_exclude_paths not found as a block list")
else:
    for line in m.group(1).splitlines():
        item = re.match(r"\s*-\s*(['\"]?)(.*?)\1\s*(?:#.*)?$", line)
        if item:
            excludes.append(item.group(2))

prot = re.search(r"^baseline_aide_protected_paths:\n((?:[ \t]*(?:-.*|#.*)?\n)+)", text, re.M)
protected = []
if not prot:
    problem(defaults, "baseline_aide_protected_paths not found; the role's own assertion needs it")
else:
    for line in prot.group(1).splitlines():
        item = re.match(r"\s*-\s*(['\"]?)(.*?)\1\s*(?:#.*)?$", line)
        if item:
            protected.append(item.group(2))
for must in ("/usr/bin/", "/usr/lib/", "/bin/", "/sbin/", "/lib/", "/boot/", "/etc/", "/var/spool/cron/"):
    if not any(p.startswith(must) for p in protected):
        problem(defaults, f"baseline_aide_protected_paths names no path under {must}; "
                          "keep one canary path in each protected tree")


def excluded(path):
    for e in excludes:
        try:
            if re.match(e, path):
                return e
        except re.error as exc:
            problem(defaults, f"exclusion '{e}' is not a valid regex ({exc})")
    return None


for p in protected:
    hit = excluded(p)
    if hit:
        problem(defaults, f"exclusion '{hit}' covers {p}; binaries and system config "
                          "stay monitored (re-baseline after a noisy upgrade instead), "
                          "so narrow or remove the exclusion")

# State directories under /var/lib and /var/spool that the roles write. Each
# is either excluded or named here with the reason it stays monitored.
MONITORED = {
    "/var/lib/dpkg": "maintainer scripts run as root; apt's re-baseline legitimises dpkg churn",
    "/var/lib/polkit-1": "authorisation policy",
    "/var/lib/systemd": "unit state; only its churny subtrees are excluded",
    "/var/lib/snapd": "the snaps themselves; state.json and maintenance.json are excluded",
    "/var/spool/cron": "cron persistence",
    "/var/lib/vps-site-applied": "written only by the site plays, which re-baseline AIDE after",
    "/var/lib/vps-site-applied-repo": "written only by the site plays, beside vps-site-applied, which re-baseline AIDE after",
}
seen = {}
for f in ROLES.rglob("*"):
    if not f.is_file() or "/molecule/" in str(f):
        continue
    try:
        body = f.read_text()
    except UnicodeDecodeError:
        continue
    for d in re.findall(r"/var/(?:lib|spool)/[A-Za-z0-9_][A-Za-z0-9_.-]*[A-Za-z0-9_]", body):
        seen.setdefault(d, f)
for d, f in sorted(seen.items()):
    if d in MONITORED or excluded(d + "/x") or excluded(d):
        continue
    problem(f, f"writes under {d}, which is neither in baseline_aide_exclude_paths "
               f"({defaults.relative_to(ROOT)}) nor in MONITORED in this script. If the "
               "scaffold rewrites it between plays, add it to the exclusions; if it should "
               "stay monitored, add it to MONITORED with the reason")

# --- background job priority ----------------------------------------------
# The hourly backup slowed pages on a single vCPU until it was capped
# (IOWeight does nothing under mq-deadline, so the bandwidth caps are what
# hold), and AIDE's scan did the same in the working day until it ran at
# idle priority.
backup_unit = ROLES / "backup" / "files" / "backup.service"
unit = backup_unit.read_text()
for line in ("Nice=19", "IOReadBandwidthMax=/ ", "IOWriteBandwidthMax=/ ", "MemoryHigh="):
    if not re.search(r"^" + re.escape(line), unit, re.M):
        problem(backup_unit, f"no '{line}...' line; the hourly backup must stay capped so it "
                             "cannot slow the apps (restore the line)")
aide_tasks = ROLES / "baseline-hardening" / "tasks" / "main.yml"
tasks = aide_tasks.read_text()
if len(re.findall(r"^\s*IOSchedulingClass=idle\s*$", tasks, re.M)) < 2 or \
        len(re.findall(r"^\s*Nice=19\s*$", tasks, re.M)) < 2:
    problem(aide_tasks, "the AIDE check and re-baseline drop-ins must both set Nice=19 and "
                        "IOSchedulingClass=idle, so a scan cannot slow the apps")

# --- one Ansible for CI and the box ----------------------------------------
# CI ran ansible-core 2.22 with collections floating at ">=", while the box
# applies the play unattended with 2.21 and checksum-pinned collections, so a
# green run did not show that the nightly apply would work. CI's ansible-core
# and ansible/requirements.yml must equal the box's pins.
ha_defaults = ROLES / "host-apply" / "defaults" / "main.yml"
ha = ha_defaults.read_text()
m = re.search(r'^host_apply_ansible_core_version:\s*"([^"]+)"', ha, re.M)
box_core = m.group(1) if m else None
box_colls = dict(re.findall(r'^\s*- name:\s*(\S+)\s*\n\s*version:\s*"([^"]+)"', ha, re.M))
if not box_core or not box_colls:
    problem(ha_defaults, "host_apply_ansible_core_version or host_apply_collections not found; "
                         "the CI pin check cannot run")
for wf in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
    for n, line in enumerate(wf.read_text().splitlines(), 1):
        for v in re.findall(r"ansible-core==([0-9][^\s\"']*)", line):
            if v != box_core:
                problem(wf, f"line {n}: ansible-core=={v}, but the box runs {box_core} "
                            f"({ha_defaults.relative_to(ROOT)}); pin CI to the box's version")
req = ROOT / "ansible" / "requirements.yml"
req_colls = dict(re.findall(r'^\s*- name:\s*(\S+)\s*\n\s*version:\s*"([^"]+)"', req.read_text(), re.M))
for name, version in box_colls.items():
    if req_colls.get(name) != version:
        problem(req, f"{name} is {req_colls.get(name, 'missing')!r}, but the box runs {version} "
                     f"({ha_defaults.relative_to(ROOT)}); pin it to the box's version")
for name in req_colls:
    if name not in box_colls:
        problem(req, f"{name} is not installed on the box (host_apply_collections); add it there "
                     "with its checksum, or remove it here")
# The archives are in the repository: each pin has its archive, no other archive
# is present, and an archive, SHA256SUMS and the box's checksum agree.
coll_dir = ROLES / "host-apply" / "files" / "collections"
box_sums = dict(re.findall(r'^\s*- name:\s*(\S+)\s*\n\s*version:.*\n\s*sha256:\s*"([0-9a-f]{64})"', ha, re.M))
mol_req = ROOT / "molecule" / "requirements.yml"
mol_colls = dict(re.findall(r'^\s*- name:\s*(\S+)\s*\n\s*version:\s*"([^"]+)"', mol_req.read_text(), re.M))
wanted = {f"{n.replace('.', '-')}-{v}.tar.gz": n for n, v in {**mol_colls, **box_colls}.items()}
listed = {line.split(None, 1)[1]: line.split()[0] for line in (coll_dir / "SHA256SUMS").read_text().splitlines()}
present = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in coll_dir.iterdir()
           if p.name not in ("README.md", "SHA256SUMS")}
for name in sorted(set(wanted) | set(listed) | set(present)):
    if name not in wanted:
        problem(coll_dir / name, "no requirements.yml pins this archive; remove it, or pin it")
    elif name not in present:
        problem(coll_dir / name, "the pinned archive is missing (scripts/move-collection-pin.py)")
    elif listed.get(name) != present[name] or box_sums.get(wanted[name], present[name]) != present[name]:
        problem(coll_dir / name, f"its checksum {present[name]} is not the one in SHA256SUMS and the box's pins")
for name in box_colls.keys() - box_sums.keys():
    problem(ha_defaults, f"{name} has no sha256")

# --- backup layer in the site plays ---------------------------------------
# The backup scripts ran only from each server repo's own backup.yml, so the
# nightly host apply never delivered a fix to them (2026-12-05). Both site
# plays carry the role, before notify (which wires OnFailure to the units it
# finds), and only where the server repo keeps its backup set in SOPS.
# Both entry playbooks run the one shared play, each with its own three settings.
for entry, mode, upgrade in (("site-quick.yml", "quick apply", "false"), ("site-first-run.yml", "first-run", "true")):
    text = (ROOT / "ansible" / entry).read_text()
    for needle in ("- import_playbook: site-common.yml", f"site_mode: {mode}", f"common_run_safe_upgrade: {upgrade}",
                   f"baseline_initialize_aide_database: {upgrade}"):
        if needle not in text:
            problem(ROOT / "ansible" / entry, f"must carry '{needle}' (it runs the shared play site-common.yml)")
for play in ("site-common.yml",):
    path = ROOT / "ansible" / play
    text = path.read_text()
    m = re.search(r"^    - role: backup\n((?:      .*\n)+)", text, re.M)
    if not m:
        problem(path, "has no backup role; the host layer must install the backup scripts "
                      "and units so a scaffold change reaches every server (restore it)")
        continue
    body = m.group(1)
    if not re.search(r"^        backup_require_sops_set: true$", body, re.M):
        problem(path, "runs the backup role without backup_require_sops_set: true, so it would "
                      "install backups on a server with no SOPS backup set (restore the line)")
    if '"{{ playbook_dir }}/../../backup"' not in body:
        problem(path, "the backup role's backup_config_src must be the server repo's backup/ "
                      '("{{ playbook_dir }}/../../backup")')
    notify_at = text.find("    - role: notify\n")
    if notify_at != -1 and notify_at < m.start():
        problem(path, "runs the backup role after notify, which then misses the backup units "
                      "when it wires OnFailure alerts; move backup above notify")

# --- audit rules ----------------------------------------------------------
# A watch on a runtime socket under /run aborts augenrules at boot (the path
# does not exist yet) and silently drops every later rule, the immutable flag
# included.
rules = ROLES / "baseline-hardening" / "templates" / "99-vps-scaffold.rules.j2"
for n, line in uncommented(rules.read_text()):
    if re.match(r"\s*-w\s+(/var)?/run/", line):
        problem(rules, f"line {n}: a watch under /run aborts augenrules at boot and drops "
                       "every later rule; watch the unit file or binary instead")

# --- SSH key exchange ------------------------------------------------------
# sshd offers a post-quantum hybrid first (docs/23). The list is pinned in
# group_vars so that a devsec or CIS change cannot drop it; this keeps the pin
# and its order. The live-state sshd check holds the same on the server.
PQ_KEX = {"sntrup761x25519-sha512@openssh.com", "sntrup761x25519-sha512", "mlkem768x25519-sha256"}
gv = ROOT / "ansible" / "group_vars" / "all.yml"
m = re.search(r"^ssh_kex:\s*\n((?:\s+-\s*\S+\s*\n)+)", gv.read_text(), re.M)
kex = re.findall(r"-\s*(\S+)", m.group(1)) if m else []
if not kex:
    problem(gv, "ssh_kex is not pinned; pin it with a post-quantum hybrid first "
                "(sntrup761x25519-sha512@openssh.com), so that devsec's default cannot change it")
elif kex[0] not in PQ_KEX:
    problem(gv, f"ssh_kex starts with {kex[0]}; put a post-quantum hybrid first "
                f"({', '.join(sorted(PQ_KEX))})")

# --- GitHub Actions pins -------------------------------------------------
# An action runs with the workflow's token and the repository's secrets, and
# a tag can be moved to another commit by whoever controls the action's
# repository (the tj-actions compromise, March 2025). Every action this repo
# runs, and every one it ships to the servers, is pinned by a full commit SHA.
# The server-files callers name the scaffold's reusable workflows as
# SCAFFOLD_REPO at SCAFFOLD_COMMIT, which check-server-files.sh turns into the
# repository in the server's .gitmodules and the submodule's commit; a local action ("./") and a digest-pinned docker:// image are
# pinned already.
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*['\"]?([^\s'\"#]+)")
workflow_files = sorted((ROOT / ".github" / "workflows").glob("*.y*ml")) + \
    sorted((ROOT / "server-files" / ".github" / "workflows").glob("*.y*ml"))
for wf in workflow_files:
    for n, line in uncommented(wf.read_text()):
        m = USES.match(line)
        if not m:
            continue
        ref = m.group(1)
        if ref.startswith("./") or re.fullmatch(r"docker://[^@\s]+@sha256:[0-9a-f]{64}", ref):
            continue
        if re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref):
            continue
        if (wf.parent.parent.parent.name == "server-files"
                and re.fullmatch(r"SCAFFOLD_REPO/\.github/workflows/[\w.-]+@SCAFFOLD_COMMIT", ref)):
            continue
        problem(wf, f"line {n}: '{ref}' is not pinned by a full commit SHA; pin it as "
                    "owner/repo@<40-hex commit> # <version>")

# --- sandbox paths in units -----------------------------------------------
# A path named in ReadWritePaths= (or the other *Paths= settings) that does
# not exist stops the unit from starting, with 226/NAMESPACE. vps-image-age
# and vps-job-freshness both named /var/spool/vps-notify, which exists only
# once vps-notify has spooled an alert (Lima VM, 2026-12-07). Each path must
# carry the "-" prefix, which tolerates a missing path, or be a directory
# that a role's tasks create.
created = set()
for t in ROLES.rglob("tasks/*.yml"):
    body = t.read_text()
    for m in re.finditer(r"^\s*path:\s*['\"]?(/[^\s'\"]+)['\"]?\s*$((?:\n\s{4,}\S.*){0,6})", body, re.M):
        if re.search(r"^\s*state:\s*directory\s*$", m.group(2), re.M):
            created.add(m.group(1).rstrip("/"))
PATHS = re.compile(r"^(?:ReadWrite|ReadOnly|Inaccessible|Exec|NoExec)Paths=(.*)$")
for unit in sorted(p for p in ROLES.rglob("*") if p.is_file() and re.search(r"\.(service|socket|mount)(\.j2)?$", p.name)):
    for n, line in uncommented(unit.read_text()):
        m = PATHS.match(line.strip())
        if not m:
            continue
        for entry in m.group(1).split():
            path = entry.lstrip("+")
            if path.startswith("-") or path.startswith("{{") or path.rstrip("/") in created:
                continue
            problem(unit, f"line {n}: {path} may not exist when the unit starts, which stops it "
                          "with 226/NAMESPACE; write it as -" + path + ", or create the directory "
                          "in the role's tasks")

# --- ufw comments hold no quote ----------------------------------------------
# community.general.ufw splits its command line like a shell, so a quote in a
# rule's comment fails the task ("No closing quotation"). The comment "this
# server's lease" (#348) did exactly that on every server that takes its
# address by DHCP, where the task runs, and stopped the first site play on
# Hetzner drill boxes (2026-12-07); Lima and CI hold no lease, so they never
# ran it.
ufw_comments = 0
for f in sorted(p for p in (ROOT / "ansible").rglob("*") if p.is_file() and p.suffix in (".yml", ".yaml")):
    in_ufw, indent = False, 0
    for n, line in enumerate(f.read_text().splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lead = len(line) - len(line.lstrip())
        if re.match(r"(community\.general\.)?ufw:\s*$", stripped):
            in_ufw, indent = True, lead
            continue
        if in_ufw and lead <= indent:
            in_ufw = False
        if in_ufw:
            m = re.match(r"comment:\s*(.*)$", stripped)
            if m:
                ufw_comments += 1
                value = m.group(1).strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                if "'" in value or '"' in value:
                    problem(f, f"line {n}: a ufw rule's comment holds a quote, which fails the task "
                               "(\"No closing quotation\"); reword the comment without ' or \"")

for p in problems:
    print(f"check-scaffold-invariants: {p}")
if problems:
    sys.exit(1)
print(f"check-scaffold-invariants: OK ({len(timers)} timers, {len(excludes)} AIDE exclusions, "
      f"{len(seen)} state directories)")
