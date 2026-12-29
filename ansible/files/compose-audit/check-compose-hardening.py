#!/usr/bin/env python3
"""Assert CIS Docker Benchmark section 5 (container runtime) controls against the
running stack.

docker-bench-security checks the daemon (sections 1-4); nothing in the scaffold
verified the per-container §5 controls that the compose files declare. This does:
it inspects every running container and checks the controls the scaffold expects
every app to carry, then prints docker-bench-style [PASS]/[WARN] lines and writes
a JSON + Markdown report.

Usage:
  check-compose-hardening.py [--json OUT.json] [--md OUT.md] [--exceptions FILE]
  check-compose-hardening.py --compose-config CONFIG.json --compose-project NAME ...

With --compose-config the same controls run against the output of
`docker compose config --format json` before anything is started: each
service is turned into the shape `docker inspect` would report for it, and
the same evaluate() functions decide. CI runs this over every app's compose
file so a service that lacks the section 5 block fails the pull request
rather than the first audit after deploy. The two modes share one control
list, so they cannot disagree about what "hardened" means.

Exit code: 0 if every (non-excepted) control passes, 1 otherwise — so the audit
playbook fails loudly on a regression. Finding nothing to audit is also a
failure: a filter that matches no container, or a config with no services,
means the audit did not look at the stack it was asked about.

A control that this run cannot judge gives None and is listed as NOT CHECKED,
never as passed: a stopped container has no processes to look at, and a running
one does not show what only its Compose file says. It does not change the exit
code, because nothing was found wrong.
"""
import argparse
import ipaddress
import os
import json
import re
import stat
import subprocess
import sys

sys.dont_write_bytecode = True  # a release stays as its manifest lists it

# CIS Docker Benchmark §5 controls we assert from `docker inspect`.
CONTROLS = [
    ("5.4 not privileged", "privileged"),
    ("5.3 cap_drop ALL", "cap_drop_all"),
    ("5.25 no-new-privileges", "no_new_privileges"),
    ("5.12 read-only rootfs", "read_only"),
    ("5.10 memory limit", "mem_limit"),
    ("5.28 pids limit", "pids_limit"),
    ("5.x non-root user (and not a reserved host uid)", "non_root"),
    ("5.26 healthcheck", "healthcheck"),
    ("5.31 no docker.sock / sensitive host mounts", "no_sensitive_mounts"),
    ("5.3 minimal cap_add (allowlist)", "cap_add_minimal"),
    ("5.9 no host network namespace", "no_host_network"),
    ("5.21-5.22 default seccomp and AppArmor confinement", "confined"),
    ("5.16-5.20 no host user, PID, IPC or UTS namespace", "no_host_namespaces"),
    ("5.17 no host devices", "no_devices"),
    ("5.31 binds only from within the release", "binds_in_release"),
    ("5.x no group_add", "no_group_add"),
    ("5.x no sysctls beyond net.ipv4.ip_forward=0", "sysctls_minimal"),
    ("5.x no volumes_from", "no_volumes_from"),
    ("backbar relax: no bind or group_add on a granted service", "granted_no_binds"),
    ("5.x no OOM-kill exemption beyond the gateway's", "oom_score_bounded"),
    ("5.x cgroup_parent absent or one of the memory tiers", "cgroup_parent_tier"),
    ("5.x a copy's or Caddy's volumes mounted by their own containers alone", "volumes_owned"),
    ("backbar copy: only the keys and values Machine's renderer writes", "copy_compose_allowed"),
    ("5.x each network is its own: not external, and named for its own key", "networks_own_names"),
    ("only Compose settings that this check knows", "settings_known"),
    ("5.x Docker's own runtime", "default_runtime"),
    ("5.x no process with more capabilities than its container", "processes_confined"),
]

INIT_CONTROLS = [
    ("5.4 init: not privileged", "privileged"),
    ("5.3 init: cap_drop ALL", "cap_drop_all"),
    ("5.25 init: no-new-privileges", "no_new_privileges"),
    ("5.12 init: read-only rootfs", "read_only"),
    ("5.10 init: memory limit", "mem_limit"),
    ("5.28 init: pids limit", "pids_limit"),
    ("scaffold init: no network", "network_none"),
    ("5.31 init: no sensitive host mounts", "no_sensitive_mounts"),
    ("5.3 init: minimal cap_add", "cap_add_minimal"),
    ("5.21-5.22 init: default confinement", "confined"),
    ("5.16-5.20 init: no host namespaces", "no_host_namespaces"),
    ("5.17 init: no host devices", "no_devices"),
    ("5.31 init: binds only from within the release", "binds_in_release"),
    ("5.x init: no group_add, sysctls or volumes_from", "init_extras"),
    ("5.x init: no OOM-kill exemption", "oom_score_bounded"),
    ("5.x init: cgroup_parent absent or one of the memory tiers", "cgroup_parent_tier"),
    ("5.x init: a copy's or Caddy's volumes changed by their own init alone", "volumes_owned"),
    ("scaffold init: exactly the shape render-app-uids.py writes", "init_shape"),
    ("init: only Compose settings that this check knows", "settings_known"),
    ("5.x init: Docker's own runtime", "default_runtime"),
]

# The controls that stand between a compose file and root on the host. The
# stack gate (ansible/roles/deploy-user/files/vps-deploy-stack-gate) runs
# exactly these before a deploy, from a root-owned copy of this script, with
# the exceptions the inventory declares (--only privilege). Everything else
# here is hardening that CI and the audit judge after the fact. An init
# container is root by design and has no network, so network_none stands in
# for its non_root.
PRIVILEGE_KEYS = {
    "privileged", "cap_drop_all", "cap_add_minimal", "non_root", "confined",
    "no_devices", "network_none",
    # What a container shares with the host or with other containers: these
    # are judged here too, from root's own copy, so that no release's
    # scaffold can turn them off.
    "no_new_privileges", "no_sensitive_mounts", "no_host_network", "no_host_namespaces",
    "binds_in_release", "no_group_add", "sysctls_minimal", "no_volumes_from", "granted_no_binds",
    "oom_score_bounded", "copy_compose_allowed", "init_extras", "init_shape",
    "cgroup_parent_tier", "volumes_owned", "networks_own_names",
}

# The controls that deploy_stack_exceptions may name, which are those of
# deploy_stack_exception_controls in the deploy-user role's defaults. The rest
# have no exception.
EXCEPTABLE = frozenset({
    "privileged", "cap_drop_all", "cap_add_minimal", "non_root", "confined", "no_devices", "network_none",
})

# CIS 5.31 / host-fs escapes: a bind of the Docker socket (full daemon = host
# root) or of a top-level system directory turns cap_drop/read-only into
# theatre. Exact-root match only — a benign subpath bind like
# /etc/localtime:ro or an app data dir under /srv is NOT flagged; wholesale
# roots are. Read-only does not help: a ro docker.sock still drives the API,
# a ro / still leaks every host secret.
SENSITIVE_BIND_ROOTS = {
    "/", "/etc", "/proc", "/sys", "/dev", "/boot", "/root", "/home",
    "/run", "/var/run", "/var/lib/docker", "/usr", "/bin", "/sbin", "/lib",
}

# CIS 5.3: with cap_drop ALL, the only capabilities an app may add back. Init
# volume-owners need CHOWN/DAC_OVERRIDE; Caddy needs NET_BIND_SERVICE. Anything
# else (SYS_ADMIN, NET_ADMIN, SYS_PTRACE, DAC_READ_SEARCH, …) alongside a
# cap_drop ALL is the classic "looks hardened, isn't" pattern.
ALLOWED_CAP_ADD = {
    "CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID", "NET_BIND_SERVICE",
}


def _clean_path(src):
    """A host path as Docker resolves it: dots and repeated slashes removed,
    including a leading //, which os.path.normpath keeps."""
    return "/" + os.path.normpath(src).lstrip("/") if src.startswith("/") else src


def _is_sensitive_source(src):
    if not src.startswith("/"):
        return False  # named volume, not a host path
    norm = _clean_path(src).rstrip("/") or "/"
    if norm.rsplit("/", 1)[-1] == "docker.sock":
        return True
    return norm in SENSITIVE_BIND_ROOTS


# Monitor's evidence (the monitor-collector role): the collector writes its
# public snapshot to EVIDENCE_PUBLIC and keeps private state and its
# configuration beside it. Exactly one bind of that tree is allowed: the
# public folder, read-only, into the service named EVIDENCE_SERVICE. Any
# other bind of it, into any container, would expose the collector's state
# or configuration, or let a container write what Monitor publishes.
EVIDENCE_ROOTS = ("/var/lib/backbar-monitor", "/etc/backbar-monitor")
EVIDENCE_PUBLIC = "/var/lib/backbar-monitor/public"
EVIDENCE_SERVICE = "monitor"


def _evidence_bind_refused(src, read_only, service):
    """True when src is inside the collector's tree and is not exactly the
    public folder, read-only, into Monitor's service."""
    if not src.startswith("/"):
        return False
    norm = _clean_path(src)
    # A parent of the tree (/var/lib, /var, /) exposes all of it.
    if any(r.startswith(norm.rstrip("/") + "/") for r in EVIDENCE_ROOTS):
        return True
    if not any(norm == r or norm.startswith(r + "/") for r in EVIDENCE_ROOTS):
        return False
    return not (norm == EVIDENCE_PUBLIC and read_only and service == EVIDENCE_SERVICE)


def device_bind_source(spec):
    """The host path a top-level volume binds through driver_opts, or None:
    the local driver (the default) with type: none and o: bind or rbind, or
    any absolute device. docker/stacklib.py holds the same definition
    (device_bind); docker/tests/test_stack_gate_evidence.py fails if the two
    differ."""
    spec = spec or {}
    if spec.get("driver") not in (None, "", "local"):
        return None
    opts = spec.get("driver_opts") or {}
    device = str(opts.get("device") or "")
    if not device:
        return None
    o = [x.strip() for x in str(opts.get("o") or "").split(",")]
    if str(opts.get("type") or "") == "none" or "bind" in o or "rbind" in o or device.startswith("/"):
        return device
    return None


def device_bind_refused(src):
    """True when a volume's driver_opts bind src, which is allowed only inside
    an apps/<app>/ folder (the stack gate judges it against the real server
    root; this audit knows no root, so it asks for the path to run through
    apps/<app>/). Monitor's evidence exception never applies to a device."""
    if not src.startswith("/"):
        return True
    return re.search(r"/apps/[^/]+/.", _clean_path(src)) is None or ".." in src.split("/")


def sensitive_mounts(c):
    """Host-path bind sources that must never be mounted. Named volumes and
    benign subpath binds are ignored; docker.sock, top-level system
    directories and any bind of the Monitor collector's tree other than its
    public folder, read-only, into the monitor service are flagged."""
    host = c.get("HostConfig") or {}
    service = ((c.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.service", "")
    bad = []
    for b in host.get("Binds") or []:
        # "src:dst[:mode]" — src is everything before the first colon.
        parts = b.split(":")
        opts = parts[2].split(",") if len(parts) > 2 else []
        if _is_sensitive_source(parts[0]) or _evidence_bind_refused(parts[0], "ro" in opts, service):
            bad.append(b)
    for m in c.get("Mounts") or []:
        if m.get("Type") != "bind":
            continue
        src = m.get("Source", "")
        if _is_sensitive_source(src) or _evidence_bind_refused(src, m.get("RW") is False, service):
            bad.append(src)
        elif m.get("DeviceBind") and device_bind_refused(src):
            bad.append(src)
    return bad


def devices_ok(c):
    """True when the service maps no host device and sets no device cgroup rule."""
    host = c.get("HostConfig") or {}
    return not (host.get("Devices") or host.get("DeviceCgroupRules"))


def cap_add_ok(c, granted=frozenset()):
    """With a grant, cap_add is a subset of the granted capabilities, and the
    general allow-list does not apply; without one, the
    allow-list."""
    host = c.get("HostConfig") or {}
    added = [x.upper().replace("CAP_", "") for x in (host.get("CapAdd") or [])]
    if granted:
        return all(cap in RELAX_CAPABILITIES and cap in granted for cap in added)
    return all(cap in ALLOWED_CAP_ADD for cap in added)


def bind_sources(c):
    """Every host path the container mounts: Binds, bind mounts and volumes
    whose driver binds a device."""
    host = c.get("HostConfig") or {}
    out = [b.split(":")[0] for b in host.get("Binds") or []]
    out += [m.get("Source", "") for m in c.get("Mounts") or [] if m.get("Type") == "bind"]
    return out


def binds_in_release(c):
    """With --release, every bind source resolves, links followed, inside the
    release directory, apart from Monitor's evidence mount. Without it (the
    audit of running containers) nothing says where the release is, and the
    sensitive-mount control stands alone."""
    if not RELEASE:
        return None
    root = os.path.realpath(RELEASE[0])
    service = ((c.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.service", "")
    ro = {m.get("Source", ""): m.get("RW") is False for m in c.get("Mounts") or []}
    for src in bind_sources(c):
        if src.startswith("/") and _clean_path(src) == EVIDENCE_PUBLIC and ro.get(src, False) \
                and service == EVIDENCE_SERVICE:
            continue
        real = os.path.realpath(src) if src.startswith("/") else ""
        if not real or not (real == root or real.startswith(root + "/")):
            return False
    return True


def sysctls_minimal(c):
    """Only net.ipv4.ip_forward=0, which Caddy and the egress proxy set."""
    sysctls = (c.get("HostConfig") or {}).get("Sysctls") or {}
    return all(k == "net.ipv4.ip_forward" and str(v) == "0" for k, v in sysctls.items())


# A container of a backbar.yaml copy may keep what the owner granted it in
# the copy's backbar-decisions.yaml (grants.relax, A5): root, a writable root,
# and any of seven capabilities that act inside the
# container. A grant with no service is the web service's, which a service
# with image: app shares. render-backbar-compose.py writes the grant as the
# label below. With --release, a grant counts only when the label, the
# release's backbar-decisions.yaml and the image pinned there all agree; nothing else
# (privileged mode, devices, other capabilities, unconfined profiles) can be
# granted this way. Without --release, as in the audit of running
# containers, no grant counts.
RELAX_LABEL = "vps-scaffold.relax"
RELAX_CAPABILITIES = frozenset({"CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "SETUID", "SETGID"})
RELAX_WORDS = frozenset({"root", "writable_root"})
_PART = r"[a-z](?:[a-z0-9]|-(?!-))*[a-z0-9]|[a-z]"
RELAX_SERVICE = re.compile(rf"({_PART})(?:--({_PART}))?")
RELEASE = []   # the release directory, when --release names one


def _backbarlib():
    """backbarlib, whose strict loader reads the grant: root's own copy beside
    this script on a server (the deploy-user role installs both), else the
    repository's, for the tests. Never the release's."""
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (here, os.path.join(here, "..", "..", "..", "scripts", "server")):
        path = os.path.join(d, "backbarlib.py")
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("backbarlib_root", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise ImportError("backbarlib.py is not installed beside the checker")


def _read_regular(dir_fd, name, limit=256 * 1024):
    """A regular file's bytes, opened without following a link, or None."""
    try:
        f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
    except OSError:
        return None
    with os.fdopen(f, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            return None
        text = fh.read(limit + 1)
    return None if len(text) > limit else text


def decisions_grant(copy, service):
    """(the relax the copy's backbar-decisions.yaml grants the container, the
    image pinned for it), or None. service is None for the web service. The
    copy must be one: apps/<copy>/ holds a backbar.yaml, and its
    docker-compose.yml defines the container, so no other app can borrow its
    grant. A service with image: app takes the web service's grant and pin.
    Both files are read with backbarlib's strict loader, which refuses
    anchors, tags, merge keys and duplicate keys. Capabilities without root
    are no grant."""
    try:
        lib = _backbarlib()
        apps = os.open(os.path.join(RELEASE[0], "apps"), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            d = os.open(copy, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=apps)
        finally:
            os.close(apps)
        try:
            declared = _read_regular(d, "backbar.yaml")
            compose = _read_regular(d, "docker-compose.yml", 1024 * 1024)
            text = _read_regular(d, "backbar-decisions.yaml")
        finally:
            os.close(d)
        if declared is None or compose is None or text is None:
            return None
        name = copy if service is None else f"{copy}--{service}"
        if not re.search(rb"(?m)^  " + re.escape(name.encode()) + rb":[ \t]*$", compose):
            return None
        decl = lib.load_yaml(declared.decode("utf-8"))
        x = lib.load_yaml(text.decode("utf-8"))
        if service is not None:
            found = [s for s in decl.get("services") or [] if isinstance(s, dict) and s.get("name") == service]
            if len(found) != 1:
                return None
            if found[0].get("image") == "app":
                service = None
        entries = [e for e in (x.get("grants") or {}).get("relax") or []
                   if isinstance(e, dict) and e.get("service") == service]
        pin = x.get("image") if service is None else (x.get("services") or {}).get(service)
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        return None
    if len(entries) != 1 or not isinstance(pin, str):
        return None
    relax, caps = entries[0].get("relax"), entries[0].get("capabilities", [])
    if not (isinstance(relax, list) and relax and all(isinstance(w, str) and w in RELAX_WORDS for w in relax)):
        return None
    if not (isinstance(caps, list) and all(isinstance(c, str) and c in RELAX_CAPABILITIES for c in caps)):
        return None
    if caps and "root" not in relax:
        return None
    return frozenset(relax) | frozenset(caps), pin


def relax_granted(c):
    """What the owner granted this container, as described above: the empty
    set unless the label, the grant and the pinned image agree."""
    if not RELEASE:
        return frozenset()
    cfg = c.get("Config") or {}
    labels = cfg.get("Labels") or {}
    label = labels.get(RELAX_LABEL)
    m = RELAX_SERVICE.fullmatch(labels.get("com.docker.compose.service", ""))
    if not label or not m:
        return frozenset()
    found = decisions_grant(m.group(1), m.group(2))
    if found is None:
        return frozenset()
    grant, pin = found
    if frozenset(label.split()) != grant or cfg.get("Image") != pin:
        return frozenset()
    return grant

# Data-tier separation (ISM-1269/1270/1271): a database container must not be
# reachable except from its own app — no published host ports, and never on
# a reverse-proxy network where Caddy can reach it.
DB_IMAGE_MARKERS = ("postgres", "mysql", "mariadb", "mongo", "redis", "valkey")
DB_CONTROLS = [
    ("ISM-1271 db: no published ports", "db_no_published_ports"),
    ("ISM-1270 db: off reverse-proxy networks", "db_off_proxy_network"),
]

# App isolation: each Caddy-reachable (proxy) network must contain exactly one
# app container. Two apps on one proxy network can reach each other's backends
# directly and forge the Remote-* identity headers, bypassing forward_auth.
# The scaffold generates exclusive per-app networks (render-caddy-routes.sh);
# this asserts nothing reintroduced a shared one. Document deliberate pairs in
# the exceptions file.
PROXY_CONTROLS = [
    ("scaffold app: sole app on its proxy networks", "proxy_network_exclusive"),
]

# Internal-tier isolation: a NON-proxy (internal) network is meant to connect
# ONE app to its own database tier and nothing else. Two apps sharing an
# internal network can reach each other's backends directly and forge the
# Remote-* identity headers, bypassing forward_auth — exactly the risk
# proxy_network_exclusive guards against, but on a network Caddy is NOT on, so
# that check never examines it (its blind spot). DB-image containers on the
# network don't count as apps (a shared db tier is the whole point); the
# invariant is at most one NON-db app per internal network. Document a
# deliberate multi-app internal network in the exceptions file.
# The slice the docker role installs with MemorySwapMax=0. A container placed
# beneath it cannot be paged out, because cgroup v2 enforces the smallest limit
# along the path.
NOSWAP_SLICE = "vps-noswap.slice"
# Children of the no-swap slice (vps-noswap-front.slice for Caddy and the
# gateway) inherit its MemorySwapMax=0, so they keep the control too.
NOSWAP_CHILD_RE = re.compile(r"^vps-noswap(-[a-z0-9]+)+\.slice$")

# These hosts are small and their swap is dm-crypt, so a page faulted back costs
# a decrypt on one vCPU. An app that sits idle between visitors gets evicted by
# whatever runs in the meantime — the hourly backup, apt, a deploy — and the next
# visitor waits seconds for it. Anything Caddy can reach is by definition
# something a person waits on, so it belongs in the slice; where a host cannot
# afford to pin it (they are 1-2 GB), record it in audit_compose_exceptions with
# the reason rather than leaving the omission silent. Forgetting is the normal
# failure here: an app was fixed on one host and left slow on its sibling for
# a fortnight because nothing said so.
WEB_CONTROLS = [
    ("scaffold app: user-facing tier kept out of swap", "web_no_swap"),
]

INTERNAL_NET_CONTROLS = [
    ("scaffold app: sole app on its internal networks", "internal_network_isolated"),
]

# Every long-running container must sit in one of the memory tiers the docker
# role installs (vps-noswap.slice, vps-batch.slice, vps-data.slice, all children
# of vps.slice). A container with no cgroup_parent lands in system.slice beside
# dockerd and sshd, beneath no collective cap, and its mem_limit is then the
# only thing between it and the host. web_no_swap asks this only of the
# Caddy-reachable tier, so five containers (two Postgres, a Redis and two apps
# excepted from web_no_swap, 1696 MiB of ceilings) sat outside every tier on a
# live host without a finding. One-shot init containers are
# exempt: they run for seconds with network_mode none and a 64 MiB limit.
TIER_SLICE_RE = re.compile(r"^vps(-[a-z0-9]+)*\.slice$")
TIER_CONTROLS = [
    ("scaffold app: placed in a memory tier (vps*.slice)", "memory_tier"),
]


def is_db_container(c):
    image = ((c.get("Config") or {}).get("Image") or "").lower()
    base = image.split("@")[0].rsplit(":", 1)[0].rsplit("/", 1)[-1]
    return any(m in base for m in DB_IMAGE_MARKERS)


def evaluate_db(c, proxy_networks):
    host = c.get("HostConfig") or {}
    bindings = host.get("PortBindings") or {}
    published = any(v for v in bindings.values())
    networks = set(((c.get("NetworkSettings") or {}).get("Networks") or {}).keys())
    return {
        "db_no_published_ports": not published,
        # With no Caddy to look at, nothing says which networks are its own.
        "db_off_proxy_network": not (networks & proxy_networks) if proxy_networks else None,
    }


def evaluate_web(c):
    host = c.get("HostConfig") or {}
    parent = host.get("CgroupParent") or ""
    return {"web_no_swap": parent == NOSWAP_SLICE or bool(NOSWAP_CHILD_RE.match(parent))}


def evaluate_tier(c):
    host = c.get("HostConfig") or {}
    parent = host.get("CgroupParent") or ""
    return {"memory_tier": bool(TIER_SLICE_RE.match(parent))}


def docker(args):
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=True
    ).stdout


def image_user(image):
    """Effective USER baked into the image (for containers that don't override
    it), or None when the image is not here."""
    try:
        out = docker(["image", "inspect", image])
        return (json.loads(out)[0].get("Config") or {}).get("User", "") or ""
    except Exception:
        return None


FORBIDDEN_UIDS = set()
LOOK_UP = []   # --images: look up in its image a user name that a compose file gives
NOT_THE_SERVER = []   # --not-the-server: a look-up that Docker did not answer is no finding
SERVER_DECIDES = "The server looks it up when it deploys."
NAMED_UIDS = {}

# A user is uid, uid:gid, name or name:group. Docker reads a number more
# freely than this check does: it takes a sign and leading zeros. So a number
# has the one spelling that reads the same everywhere.
PLAIN_ID = r"(?:0|[1-9][0-9]*)"
PLAIN_USER = re.compile(rf"(?:{PLAIN_ID}|[A-Za-z_][A-Za-z0-9_.-]*)(?::(?:{PLAIN_ID}|[A-Za-z_][A-Za-z0-9_.-]*))?")


def user_spelt_plainly(user):
    """Whether the user and group are plain numbers or names. An empty user
    is none at all: the image's applies."""
    return not user or PLAIN_USER.fullmatch(user) is not None


def is_root(user):
    u = (user or "").split(":")[0].strip()
    return u in ("", "0", "root")


def real_uid(c):
    """The uid the container's main process actually runs as, read from the
    host's /proc, or None when the container is not running or /proc is not
    readable. Needed because a compose `user:` or image USER may be a NAME
    (node, weroster, app) that only resolves inside the image."""
    pid = ((c.get("State") or {}).get("Pid") or 0)
    if not pid:
        return None
    try:
        return str(os.stat(f"/proc/{pid}").st_uid)
    except OSError:
        return None


def named_uid(user, c):
    """The uid that a user name stands for in the service's image, or None,
    then the reason, and whether the image itself is the reason. Each name is
    looked up once."""
    key = (str((c.get("Config") or {}).get("Image") or ""), user.split(":")[0])
    if key not in NAMED_UIDS:
        lib = _backbarlib()
        uid, why = lib.passwd_uid(*key)
        NAMED_UIDS[key] = None if uid is None else str(uid), why, why == lib.NO_PLAIN_UID
    return NAMED_UIDS[key]


def is_forbidden_uid(user, c=None, real=None):
    """True when the container's uid is one the deployment has reserved for a
    host account, and None when only a name is known (typically 1000, the deploy user). Sharing a uid with a host
    account means the container's processes own that account's files. Checks
    the configured user string and, when available, the real uid of the
    running process, since a named user hides the number."""
    if not FORBIDDEN_UIDS:
        return False
    u = (user or "").split(":")[0].strip()
    if u in FORBIDDEN_UIDS:
        return True
    r = real or (real_uid(c) if c is not None else None)
    if r is None and not u.isdigit() and not is_root(u):
        return None  # a name, and nothing says which uid it stands for
    return r is not None and r in FORBIDDEN_UIDS


def user_ok(user, granted, c):
    """Whether the container runs neither as root nor as a reserved uid, or
    None when it cannot be told which uid it runs as. A name says nothing
    about the number: an image may give the name `app` the uid 0. A user that
    is not spelt plainly is refused, whatever the service is granted. With
    --images the name is looked up in the image: one that stands for root is
    judged like root, and so is one that cannot be looked up."""
    if not user_spelt_plainly(user):
        return False
    real = None
    if "root" not in granted:
        uid = (user or "").split(":")[0].strip()
        real = real_uid(c)
        if real is None and LOOK_UP and "_compose" in c and not is_root(user) and not uid.isdigit():
            real, why, by_image = named_uid(user, c)
            if real is None and NOT_THE_SERVER and not by_image:
                c["_user_note"] = f'its user "{uid}" was not looked up, because {why}. {SERVER_DECIDES}'
                return None
            if real in (None, "0"):
                c["_user_note"] = f'its user "{uid}" ' + (
                    "stands for root in the image" if real else
                    f"could not be looked up: {why}. Give a number, for example 10001:10001")
                return False
        if is_root(user) or real == "0":
            return False
        if real is None and not uid.isdigit():
            return None
    forbidden = is_forbidden_uid(user, c, real)
    return None if forbidden is None else not forbidden


def no_new_privileges(sec):
    """True only when no-new-privileges is set on and never set off.

    A substring test passed "no-new-privileges:false".
    """
    on = {"no-new-privileges", "no-new-privileges:true", "no-new-privileges=true"}
    vals = [s.strip().lower() for s in sec]
    if any(v.startswith("no-new-privileges") and v not in on for v in vals):
        return False
    return any(v in on for v in vals)


def confined(sec):
    """False when security_opt sets any seccomp, AppArmor, SELinux label or
    systempaths value at all: Docker's defaults are the only confinement a
    container may have, and a profile of the compose file's own choosing can
    allow as much as unconfined does."""
    for s in sec:
        v = s.strip().lower().replace("=", ":")
        if v.split(":", 1)[0] in ("seccomp", "apparmor", "label", "systempaths"):
            return False
    return True


# Caddy and the gateway carry oom_score_adj -800, so that the kernel kills an
# app before them. No other container may go below -799, nothing may go below
# -800, and nothing may turn the OOM killer off.
OOM_SCORE_FLOOR = -800
OOM_SCORE_FLOOR_OTHERS = -799


def oom_score_bounded(c):
    host = c.get("HostConfig") or {}
    try:
        adj = int(host.get("OomScoreAdj") or 0)
    except (TypeError, ValueError):
        return False
    svc = compose_service(c) or ""
    floor = OOM_SCORE_FLOOR if svc == "caddy" or GATEWAY_SERVICE.fullmatch(svc) else OOM_SCORE_FLOOR_OTHERS
    return adj >= floor and not host.get("OomKillDisable")


# The memory tiers the docker role installs under vps.slice: apps,
# Caddy's and the gateway's own, batch work, and databases.
TIER_SLICES = frozenset({"vps-noswap.slice", "vps-noswap-front.slice", "vps-batch.slice", "vps-data.slice"})


def cgroup_parent_tier(c):
    """A cgroup_parent places a container under a slice of the host: it is
    absent, or exactly one of the memory tiers the docker role installs."""
    parent = str((c.get("HostConfig") or {}).get("CgroupParent") or "")
    return not parent or parent in TIER_SLICES


# The scaffold's own services, which alone may mount Caddy's volumes.
SCAFFOLD_SERVICES = frozenset({"caddy", "caddy-init"})


def foreign_volume(c):
    """A named volume of a copy (<copy>_*) or of the scaffold (caddy_*) that
    this container mounts without being that copy's or the scaffold's, or "".
    Judged from names alone: the volume's key, and the name its top-level
    entry gives it, less the project's prefix."""
    svc = compose_service(c) or ""
    project = ((c.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.project") or ""
    top = (c.get("_top") or {}).get("volumes") or {}
    for m in c.get("Mounts") or []:
        if m.get("Type") != "volume":
            continue
        key = m.get("Name") or m.get("Source") or ""
        names = {key}
        body = top.get(key) if isinstance(top, dict) else None
        if isinstance(body, dict) and isinstance(body.get("name"), str):
            names.add(body["name"])
        for n in list(names):
            if project and n.startswith(project + "_"):
                names.add(n[len(project) + 1:])
        for n in sorted(names):
            if n.startswith("caddy_"):
                if svc not in SCAFFOLD_SERVICES:
                    return n
                continue
            owner = n.split("_", 1)[0] if "_" in n else ""
            if owner and is_copy(owner) and copy_of(c) != owner and svc != f"{owner}-uid-init":
                return n
    return ""


def volumes_owned(c):
    n = foreign_volume(c)
    if n:
        c["_volume_refusal"] = f"the volume {n}, which belongs to another copy or to Caddy"
        return False
    # Which names are copies is only known from the release. A volume that is
    # named after another service may then be a copy's.
    if not RELEASE:
        own = (compose_service(c) or "").split("--", 1)[0].removesuffix("-uid-init")
        project = _project(c)
        for v in named_volumes(c):
            key = v[len(project) + 1:] if project and v.startswith(project + "_") else v
            if "_" in key and key.split("_", 1)[0] not in (own, "caddy"):
                return None
    return True


def shares_namespace(mode):
    """True for a namespace mode that joins the host's or another container's."""
    mode = str(mode or "").strip().lower()
    return mode == "host" or mode.startswith(("container:", "service:"))


# A backbar.yaml copy's containers are written by render-backbar-compose.py,
# so with --release root's checker allows a copy's container only the keys
# and values that renderer and the scaffold's overlays (render-app-uids.py,
# render-egress.py, the proxy networks) write, and refuses everything else:
# a list of refusals always missed a key that reaches the host (round 17).
COPY_KEYS = frozenset({
    "image", "restart", "command", "entrypoint", "user", "cap_drop", "cap_add", "security_opt", "read_only",
    "cgroup_parent", "mem_limit", "pids_limit", "tmpfs", "env_file", "environment", "volumes", "networks",
    "healthcheck", "labels", "depends_on", "extra_hosts", "init",
})
COPY_LABELS = frozenset({
    "vps-scaffold.app", "vps-scaffold.egress", RELAX_LABEL, "vps-scaffold.deploy.migration",
    "vps-scaffold.deploy.strategy", "vps-scaffold.deploy.readiness", "vps-scaffold.deploy.port",
    "vps-scaffold.deploy.answers",
})
# The tiers render-backbar-compose.py writes (SLICES there, A7): every
# container in the no-swap tier, unless the owner puts a declared service,
# never the web service, in the data tier with deploy.tiers.
COPY_NOSWAP = "vps-noswap.slice"
COPY_DATA = "vps-data.slice"
COPY_TMPFS = re.compile(r"/[A-Za-z0-9._/-]*:size=[0-9]+[kmg]?")
COPY_HEALTH = frozenset({"test", "interval", "timeout", "retries", "start_period", "start_interval"})


def copy_of(c):
    """The copy a container belongs to, when --release names a release, the
    container came from a compose file, and its service is <copy> or
    <copy>--<service> for a folder apps/<copy>/ that holds a backbar.yaml."""
    if not RELEASE or "_compose" not in c:
        return None
    m = RELAX_SERVICE.fullmatch(compose_service(c) or "")
    return m.group(1) if m and is_copy(m.group(1)) else None


def _copy_file(copy, name, limit=256 * 1024):
    """A regular file of apps/<copy>/ in the release, opened without
    following a link, or None."""
    try:
        apps = os.open(os.path.join(RELEASE[0], "apps"), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            d = os.open(copy, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=apps)
        finally:
            os.close(apps)
        try:
            return _read_regular(d, name, limit)
        finally:
            os.close(d)
    except OSError:
        return None


def declared_without_health(c):
    """True when the container is a copy's, and its backbar.yaml declares no
    health check for it, so Machine writes none (A2.1, A5): the web service
    without site.health.command, or a service without health.command whose
    image repository is not postgres. The deploy then waits for the app to
    answer, or for the service to run. Without --release this is never so."""
    copy = copy_of(c)
    if not copy:
        return False
    service = RELAX_SERVICE.fullmatch(compose_service(c) or "").group(2)
    try:
        lib = _backbarlib()
        text = _copy_file(copy, "backbar.yaml")
        decl = lib.load_yaml(text.decode("utf-8")) if text is not None else None
        if not isinstance(decl, dict):
            return False
        if service is None:
            return "command" not in ((decl.get("site") or {}).get("health") or {})
        found = [s for s in decl.get("services") or [] if isinstance(s, dict) and s.get("name") == service]
        return len(found) == 1 and "health" not in found[0] and \
            lib.repository_name(str(found[0].get("image", ""))) != "postgres"
    except Exception:  # noqa: BLE001 - an unreadable declaration declares nothing
        return False


def is_copy(name):
    """True when --release names a release whose apps/<name>/ holds a
    backbar.yaml: name is a copy of a backbar.yaml app."""
    return bool(RELEASE) and bool(re.fullmatch(_PART, name or "")) and _copy_file(name, "backbar.yaml") is not None


_COPY_FILES = {}


def copy_file_refusal(copy):
    """Why apps/<copy>/docker-compose.yml defines more than the copy's own
    containers, volumes and networks, or "". The merged configuration cannot
    say which file defined a service, so the copy's own file is read."""
    if copy not in _COPY_FILES:
        why = ""
        text = _copy_file(copy, "docker-compose.yml", 1024 * 1024)
        try:
            doc = _backbarlib().load_yaml(text.decode("utf-8")) if text is not None else None
        except Exception:  # noqa: BLE001 - an unreadable file is refused
            doc = None
        if not isinstance(doc, dict):
            why = f"apps/{copy}/docker-compose.yml, which root cannot read strictly"
        elif set(doc) - {"services", "volumes", "networks"}:
            why = f"apps/{copy}/docker-compose.yml with a top-level key other than services, volumes and networks"
        elif any(not (n == copy or (RELAX_SERVICE.fullmatch(n) and n.startswith(f"{copy}--")))
                 for n in (doc.get("services") or {})):
            why = f"apps/{copy}/docker-compose.yml defining a service that is not the copy's own"
        elif any(not str(n).startswith(f"{copy}_") for k in ("volumes", "networks") for n in (doc.get(k) or {})):
            why = f"apps/{copy}/docker-compose.yml defining a volume or network that is not the copy's own"
        _COPY_FILES[copy] = why
    return _COPY_FILES[copy]


def _strings(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _egress_proxy(top, copy):
    """The address of the copy's egress proxy: the second host of its egress
    network's subnet, as render-egress.py allocates it."""
    net = (top.get("networks") or {}).get(f"{copy}_egress") or {}
    for conf in ((net.get("ipam") or {}).get("config") or []):
        try:
            return str(list(ipaddress.ip_network(conf.get("subnet", "")).hosts())[1])
        except (ValueError, IndexError):
            return None
    return None


def _local_web_address(c, copy, body):
    """Only the web service named in a local port grant can use the third
    address of its own internal /28. Read the signed decision independently
    of the release's renderer. A second service cannot borrow the address."""
    if compose_service(c) != copy or not isinstance(body, dict) or set(body) != {"ipv4_address"}:
        return False
    try:
        top = c["_top"]
        name = f"{copy}_egress"
        net = top["networks"][name]
        if (net.get("internal") is not True or net.get("external") or net.get("driver", "bridge") != "bridge"
                or net.get("name") != f"{top['project']}_{name}"):
            return False
        pool, = net["ipam"]["config"]
        subnet = ipaddress.IPv4Network(pool["subnet"])
        if (subnet.prefixlen != 28 or body["ipv4_address"] != str(subnet[3])
                or pool["ip_range"] != str(list(subnet.subnets())[1])):
            return False
        text = _copy_file(copy, "backbar-decisions.yaml")
        if text is None:
            return False
        x = _backbarlib().load_yaml(text.decode("utf-8"))
        grant = x["grants"]["loopback"]
        if (type(x["backbar-decisions"]) is not int or x["backbar-decisions"] != 1
                or set(grant) != {"copy", "port", "why"} or grant["copy"] != copy
                or type(grant["port"]) is not int or not 1024 <= grant["port"] <= 65535
                or not isinstance(grant["why"], str) or not 1 <= len(grant["why"]) <= 200
                or x["image"] != c["_compose"]["image"]):
            return False
        relay = top["relays"][f"egress-{copy}"]
        binding, = relay["ports"]
        return (relay["networks"][name]["ipv4_address"] == str(subnet[2])
                and binding.get("host_ip") == "127.0.0.1" and binding.get("target") == 8082
                and binding.get("protocol", "tcp") == "tcp" and str(binding["published"]) == str(grant["port"]))
    except Exception:  # noqa: BLE001 - an unreadable grant or network gives no authority
        return False


def _copy_doc(copy, name):
    """apps/<copy>/<name> of the release, read strictly, or None."""
    text = _copy_file(copy, name)
    try:
        doc = _backbarlib().load_yaml(text.decode("utf-8")) if text is not None else None
    except Exception:  # noqa: BLE001 - an unreadable file declares nothing
        return None
    return doc if isinstance(doc, dict) else None


def _declared_service(copy, service):
    """The one services[] entry of the copy's backbar.yaml named service, or None."""
    decl = _copy_doc(copy, "backbar.yaml")
    found = [s for s in (decl or {}).get("services") or [] if isinstance(s, dict) and s.get("name") == service]
    return found[0] if len(found) == 1 else None


def _init_declared(c, copy):
    """True when backbar.yaml asks for an init process in this container, so
    that render-backbar-compose.py writes init: true (A5, CV-435): run.init for
    the web service, or the service's own init for <copy>--<service>."""
    service = RELAX_SERVICE.fullmatch(compose_service(c) or "").group(2)
    if service is None:
        run = (_copy_doc(copy, "backbar.yaml") or {}).get("run")
        return isinstance(run, dict) and run.get("init") is True
    return (_declared_service(copy, service) or {}).get("init") is True


def _data_tier_granted(c, copy):
    """True when the owner puts this declared service in the data tier with
    deploy.tiers in backbar-decisions.yaml (A7, CV-436). The web service,
    which Caddy reaches, always stays out of swap."""
    service = RELAX_SERVICE.fullmatch(compose_service(c) or "").group(2)
    if service is None or _declared_service(copy, service) is None:
        return False
    tiers = ((_copy_doc(copy, "backbar-decisions.yaml") or {}).get("deploy") or {}).get("tiers")
    return isinstance(tiers, dict) and tiers.get(service) == "data"


MEMBERS_MARKER = re.compile(rb"(?m)^[ \t]*#[ \t]*scaffold-members:[ \t]*[a-z0-9]")


def _private_network(top, key):
    """The internal bridge shared by a copy and its services (A5).
    Compose supplies the project name and can add an empty IPAM map."""
    networks = top.get("networks")
    net = networks.get(key) if isinstance(networks, dict) else None
    name = f"{top.get('project')}_{key}"
    return (isinstance(net, dict) and not set(net) - {"internal", "name", "driver", "ipam"}
            and net.get("internal") is True and net.get("driver", "bridge") == "bridge"
            and net.get("name", name) == name and net.get("ipam", {}) == {})


def _members_network(c, copy, body):
    """True when <copy>_members is the network render-caddy-routes.sh writes
    for a copy granted the directory (A10.5, CV-300): the web service joins it
    with no settings of its own, the network is internal and named for the
    project, one gateway alone shares it, as auth-members, and the copy's
    decisions grant the directory, whose marker its snippet carries."""
    if compose_service(c) != copy or body not in (None, {}):
        return False
    top, name = c.get("_top") or {}, f"{copy}_members"
    net = (top.get("networks") or {}).get(name)
    if (not isinstance(net, dict) or set(net) - {"internal", "name", "ipam"} or net.get("internal") is not True
            or net.get("name") != f"{top.get('project')}_{name}" or net.get("ipam", {}) != {}):
        return False
    gateways = 0
    for other, svc in (c.get("_services") or {}).items():
        nets = (svc or {}).get("networks") if isinstance(svc, dict) else None
        if isinstance(nets, list):
            nets = {n: None for n in nets}
        if other == copy or not isinstance(nets, dict) or name not in nets:
            continue
        if not GATEWAY_SERVICE.fullmatch(other) or nets[name] != {"aliases": ["auth-members"]}:
            return False
        gateways += 1
    if gateways != 1:
        return False
    groups = ((_copy_doc(copy, "backbar-decisions.yaml") or {}).get("grants") or {}).get("directory")
    snippet = _copy_file(copy, f"{copy}.caddy")
    return isinstance(groups, list) and bool(groups) and snippet is not None \
        and MEMBERS_MARKER.search(snippet) is not None


def copy_compose_refusal(c):
    """Why a copy's container holds something Machine does not write, or ""."""
    copy = copy_of(c)
    if copy is None:
        return ""
    why = copy_file_refusal(copy)
    if why:
        return why
    svc, top = c["_compose"], c.get("_top") or {}
    for key in sorted(set(svc) - COPY_KEYS):
        return f"the key {key}, which Machine does not write"
    if svc.get("restart") != "unless-stopped":
        return "restart other than unless-stopped"
    for key in ("command", "entrypoint"):
        if svc.get(key) is not None and not _strings(svc.get(key)):
            return f"{key} that is not a list of strings"
    if not re.fullmatch(rf"{PLAIN_ID}:{PLAIN_ID}", str(svc.get("user") or "")):
        return "a user that is not uid:gid"
    if svc.get("cap_drop") != ["ALL"]:
        return "cap_drop other than [ALL]"
    if "cap_add" in svc and not _strings(svc["cap_add"]):
        return "cap_add that is not a list of names"
    if svc.get("security_opt") != ["no-new-privileges:true"]:
        return "security_opt other than [no-new-privileges:true]"
    if not isinstance(svc.get("read_only", False), bool):
        return "read_only that is not true or false"
    if "init" in svc and (svc["init"] is not True or not _init_declared(c, copy)):
        return "init other than the true that backbar.yaml asks for"
    tier = svc.get("cgroup_parent")
    if tier == COPY_DATA and not _data_tier_granted(c, copy):
        return f"cgroup_parent {COPY_DATA} without the owner's deploy.tiers for a declared service"
    if tier not in (COPY_NOSWAP, COPY_DATA):
        return f"cgroup_parent other than {COPY_NOSWAP} or {COPY_DATA}"
    if not re.fullmatch(r"[0-9]+[kmg]?", str(svc.get("mem_limit") or "")):
        return "no mem_limit"
    if not isinstance(svc.get("pids_limit"), int):
        return "no pids_limit"
    if "tmpfs" in svc and not (_strings(svc["tmpfs"]) and all(COPY_TMPFS.fullmatch(t) for t in svc["tmpfs"])):
        return "a tmpfs other than <folder>:size=<size>"
    root = os.path.realpath(os.path.join(RELEASE[0], "apps", copy))
    for f in svc.get("env_file") or []:
        path = f.get("path") if isinstance(f, dict) else f
        if not isinstance(path, str) or (isinstance(f, dict) and set(f) - {"path", "format", "required"}):
            return "an env_file entry Machine does not write"
        real = os.path.realpath(os.path.join(root, path))
        if not real.startswith(root + "/"):
            return f"an env_file outside apps/{copy}/"
    env = svc.get("environment") or {}
    if not isinstance(env, dict) or not all(isinstance(v, (str, type(None))) for v in env.values()):
        return "an environment that is not a map of strings"
    vols = top.get("volumes") or {}
    for v in svc.get("volumes") or []:
        if not isinstance(v, dict) or set(v) - {"type", "source", "target", "volume", "read_only"}:
            return "a volume entry Machine does not write"
        if v.get("type") != "volume" or set(v.get("volume") or {}) - {"nocopy"}:
            return "a mount other than a plain named volume"
        src = v.get("source")
        if not isinstance(src, str) or not src.startswith(f"{copy}_") or src not in vols:
            return f"the volume {src}, which is not one of the copy's own"
        if set(vols[src] or {}) - {"name"} or (vols[src] or {}).get("name") != f"{top.get('project')}_{src}":
            return f"the volume {src} with a driver, options, an external source or a name of its own"
    nets = svc.get("networks") or {}
    if not isinstance(nets, dict):
        return "networks that are not a map"
    for n, body in nets.items():
        if n == f"{copy}_members":
            if _members_network(c, copy, body):
                continue
            return f"the network {n} other than as the directory grant renders it"
        if n not in (f"{copy}_private", f"{copy}_proxy", f"{copy}_egress"):
            return f"the network {n}, which is not one of the copy's own"
        if n == f"{copy}_private" and not _private_network(top, n):
            return f"the network {n} other than the copy's own internal bridge"
        if n == f"{copy}_egress" and _local_web_address(c, copy, body):
            continue
        if body is not None and (not isinstance(body, dict) or set(body) - {"aliases"}
                                 or not _strings(body.get("aliases", []))):
            return f"network settings on {n} other than aliases"
    hc = svc.get("healthcheck")
    if hc is not None and (not isinstance(hc, dict) or set(hc) - COPY_HEALTH):
        return "healthcheck settings Machine does not write"
    labels = svc.get("labels") or {}
    if not isinstance(labels, dict) or set(labels) - COPY_LABELS:
        return "a label Machine does not write"
    deps = svc.get("depends_on") or {}
    if not isinstance(deps, dict) or any(not (d == copy or d.startswith((f"{copy}--", f"{copy}-uid-init")))
                                         or set(body or {}) - {"condition", "required", "restart"}
                                         for d, body in deps.items()):
        return "depends_on outside the copy"
    hosts = svc.get("extra_hosts") or []
    pairs = list(hosts.items()) if isinstance(hosts, dict) else \
        [tuple(re.split(r"[=:]", h, maxsplit=1)) if isinstance(h, str) else (None, None) for h in hosts]
    if pairs:
        proxy = _egress_proxy(top, copy)
        for _, addr in pairs:
            addrs = addr if isinstance(addr, list) else [addr]
            if not proxy or any(a != proxy for a in addrs):
                return "extra_hosts other than the copy's egress proxy"
    return ""


# A scaffold init (render-app-uids.py) runs as root with CHOWN and
# DAC_OVERRIDE, so the label alone must not make one: from a compose file,
# root's checker takes it only in the exact shape that renderer writes, as
# <app>-uid-init, giving <app>'s uid the volumes that <app>'s own services
# mount as that uid, and nothing else.
INIT_KEYS = frozenset({"image", "restart", "user", "cap_drop", "cap_add", "security_opt", "read_only",
                       "network_mode", "mem_limit", "pids_limit", "command", "entrypoint", "volumes", "labels"})
INIT_IMAGE = re.compile(r"busybox:[A-Za-z0-9_.-]+@sha256:[0-9a-f]{64}")


def init_shape_refusal(c):
    """Why a container labelled as a scaffold init is not one, or ""."""
    if "_compose" not in c or not is_init_container(c):
        return ""
    svc, top = c["_compose"], c.get("_top") or {}
    labels = svc.get("labels") or {}
    app = labels.get("vps-scaffold.app") if isinstance(labels, dict) else None
    sources = [v.get("source") if isinstance(v, dict) else str(v).split(":", 1)[0] for v in svc.get("volumes") or []]
    touched = {v.split("_", 1)[0] for v in sources if isinstance(v, str) and "_" in v and is_copy(v.split("_", 1)[0])}
    if app is None and not touched:
        # An init an app's own compose file writes by hand, such as Caddy's:
        # the mount, namespace and privilege controls judge it.
        return ""
    if touched and touched != {app}:
        return "a copy's volume, which only that copy's own <copy>-uid-init may change"
    if not isinstance(app, str) or compose_service(c) != f"{app}-uid-init":
        return "a name other than <app>-uid-init for the app its label names"
    if set(labels) != {"vps-scaffold.audit", "vps-scaffold.app"}:
        return "labels other than the scaffold's two"
    if set(svc) - INIT_KEYS or svc.get("entrypoint") is not None:
        return "a key that render-app-uids.py does not write"
    if not INIT_IMAGE.fullmatch(str(svc.get("image") or "")) or svc.get("restart") != "no" \
            or svc.get("user") != "0:0" or svc.get("network_mode") != "none" \
            or sorted(svc.get("cap_add") or []) != sorted(INIT_CAPS):
        return "an image, user, network or capability other than the scaffold's"
    vols = []
    for v in svc.get("volumes") or []:
        src = v.get("source") if isinstance(v, dict) else None
        if not isinstance(src, str) or v.get("type") != "volume" or v.get("target") != f"/v/{src}" \
                or set(v) - {"type", "source", "target", "volume"} or (v.get("volume") or {}):
            return "a mount other than a named volume at /v/<volume>"
        vols.append(src)
    if not vols or vols != sorted(set(vols)):
        return "no volumes, or volumes out of the renderer's order"
    cmd = svc.get("command")
    m = re.fullmatch(r"c=\$\$\(find (.+?) -xdev '\(' ! -user ([0-9]+) -o .*", cmd[2]) \
        if isinstance(cmd, list) and len(cmd) == 3 and cmd[:2] == ["/bin/sh", "-c"] and isinstance(cmd[2], str) else None
    uid = m.group(2) if m else ""
    roots = " ".join(f"/v/{v}" for v in vols)
    want = (f"c=$$(find {roots} -xdev '(' ! -user {uid} -o ! -group {uid} ')' -exec chown -h {uid}:{uid} {{}} + "
            f"-print) || exit 1; echo {app}-uid-init: gave $$(printf '%s' \"$$c\" | grep -c .) files to uid {uid}")
    if not m or cmd[2] != want:
        return "a command other than the scaffold's change of owner"
    # Each volume belongs to the app: one of its own services mounts it as the uid.
    owners = {}
    for name, other in (c.get("_services") or {}).items():
        ol = (other or {}).get("labels") or {}
        if name == compose_service(c) or not isinstance(ol, dict) or ol.get("vps-scaffold.app") != app \
                or ol.get("vps-scaffold.audit") or (other or {}).get("user") != f"{uid}:{uid}":
            continue
        for v in (other or {}).get("volumes") or []:
            if isinstance(v, dict) and v.get("type") == "volume":
                owners.setdefault(v.get("source"), name)
    for v in vols:
        if v not in owners:
            return f"the volume {v}, which no service of {app} mounts as uid {uid}"
        if is_copy(app):
            body = (top.get("volumes") or {}).get(v)
            if not v.startswith(f"{app}_") or not isinstance(body, dict) or set(body) - {"name"} \
                    or body.get("name") != f"{top.get('project')}_{v}":
                return f"the volume {v}, which is not a plain volume of the copy {app}"
    return ""


def init_shape_ok(c):
    if "_compose" not in c and is_init_container(c):
        return None  # only the Compose file has the shape
    why = init_shape_refusal(c)
    if why:
        c["_copy_refusal"] = why
    return not why


def copy_compose_allowed(c):
    if not RELEASE or "_compose" not in c:
        return None  # which services are copies, and what their file says, is not known
    why = copy_compose_refusal(c)
    if why:
        c["_copy_refusal"] = why
    return not why


# The Compose settings a service may have, in the names that docker compose
# config prints. Everything else is refused by name, so a setting that a later
# Compose adds is refused until someone has looked at it. The stack gate runs
# this check in every mode (--only settings).
#
# Harmless whatever the value, or in use on servers and judged by no rule here:
SETTINGS_PLAIN = frozenset({
    "command", "cpus", "entrypoint", "environment", "expose", "extra_hosts", "hostname", "image", "init", "labels",
    "mem_limit", "mem_reservation", "pids_limit", "profiles", "read_only", "restart", "shm_size",
    "stop_grace_period", "stop_signal", "tmpfs", "working_dir",
})
# Judged by the controls above, in every mode but for a service's user, whose
# spelling alone settings_refusals() judges:
SETTINGS_CONTROLLED = frozenset({
    "cap_add", "cap_drop", "cgroup_parent", "network_mode", "oom_score_adj", "security_opt", "sysctls", "user",
})
# Reach the host, or another container, when their value is not a safe one.
# Refused unless the control passes or the inventory excepts it:
SETTINGS_EXCEPTABLE = {
    "privileged": "privileged", "devices": "no_devices", "device_cgroup_rules": "no_devices",
    "group_add": "no_group_add", "volumes_from": "no_volumes_from", "oom_kill_disable": "oom_score_bounded",
    "pid": "no_host_namespaces", "ipc": "no_host_namespaces", "uts": "no_host_namespaces",
    "userns_mode": "no_host_namespaces", "cgroup": "no_host_namespaces",
}
# These logging drivers write to Docker's own files or the journal. Others
# send the logs to an address or a socket that the options name.
LOG_DRIVERS = frozenset({"json-file", "local", "journald", "none"})
PULL_POLICIES = frozenset({"always", "missing", "if_not_present", "never"})
_LIMITS = {"memory": None, "cpus": None, "pids": None}
# Settings with settings of their own: None accepts any value, a dict names
# the keys, a one-element list judges each entry, and a function returns
# whether it accepts the value.
SETTINGS_NESTED = {
    "logging": {"driver": lambda v: v in LOG_DRIVERS, "options": None},
    "pull_policy": lambda v: v in PULL_POLICIES,
    "healthcheck": {"test": None, "interval": None, "timeout": None, "retries": None, "start_period": None,
                    "start_interval": None, "disable": None},
    "depends_on": {"*": {"condition": None, "required": None, "restart": None}},
    "deploy": {"resources": {"limits": _LIMITS, "reservations": _LIMITS}},
    "networks": {"*": {"aliases": None, "ipv4_address": None}},
    "ports": [{"mode": None, "host_ip": None, "target": None, "published": None, "protocol": None, "name": None,
               "app_protocol": None}],
    "volumes": [{"type": lambda v: v in ("volume", "bind", "tmpfs"), "source": None, "target": None, "read_only": None,
                 "bind": {"create_host_path": None, "propagation": lambda v: v in ("private", "rprivate")},
                 "volume": {"nocopy": None}, "tmpfs": {"size": None, "mode": None}}],
}
TOP_NETWORK = {"name": None, "internal": None, "external": None, "labels": None, "driver": lambda v: v == "bridge",
               # The renderer writes false for an app with a subnet of its own.
               "enable_ipv6": lambda v: v is False,
               "driver_opts": {"com.docker.network.bridge.enable_icc": None},
               "ipam": {"driver": lambda v: v == "default",
                        "config": [{"subnet": None, "ip_range": None, "gateway": None}]}}
TOP_VOLUME = {"name": None, "external": None, "labels": None, "driver": lambda v: v == "local"}


def _empty(v):
    """What Compose prints for a setting that is not there. false is not
    empty: a later setting may be one that false makes dangerous."""
    return v is None or v == "" or v == [] or v == {}


def unknown_settings(value, known, path):
    """The settings under value that known does not accept, by name."""
    if known is None or _empty(value):
        return []
    if callable(known):
        return [] if isinstance(value, (str, bool)) and known(value) else [f"{path}: {str(value)[:60]}"]
    if isinstance(known, list):
        if not isinstance(value, list):
            return [path]
        return [x for v in value for x in unknown_settings(v, known[0], path)]
    if not isinstance(value, dict):
        return [path]
    out = []
    for k, v in sorted(value.items()):
        rule = known.get(k, known.get("*", False))
        if rule is not False:
            out += unknown_settings(v, rule, path if "*" in known else f"{path}.{k}")
        elif not _empty(v):
            out.append(f"{path}.{k}")
    return out


def settings_refusals(c, results, excepted=frozenset()):
    """[(setting, control)]: the settings of a service that are refused, and
    the control whose exception would excuse each, or None. results is what
    evaluate() found for the service."""
    svc = c.get("_compose")
    if svc is None:
        return []
    out = []
    if not user_spelt_plainly(str(svc.get("user") or "")):
        out.append((f"user {json.dumps(str(svc['user']))} (user and group must be plain numbers or names, "
                    "for example 10001:10001)", None))
    for key, value in sorted(svc.items()):
        if key in SETTINGS_PLAIN or key in SETTINGS_CONTROLLED or _empty(value):
            continue
        if key in SETTINGS_EXCEPTABLE:
            control = SETTINGS_EXCEPTABLE[key]
            if results[control] is not None and not results[control] and control not in excepted:
                out.append((key, control))
        elif key in SETTINGS_NESTED:
            out += [(p, None) for p in unknown_settings(value, SETTINGS_NESTED[key], key)]
        else:
            out.append((key, None))
    if "no_sensitive_mounts" not in excepted and not results["no_sensitive_mounts"]:
        out.append(("volumes: a system directory, Docker's socket or Monitor's own folder", "no_sensitive_mounts"))
    return out


def top_level_refusals(cfg):
    """The settings outside the services that are refused, by name."""
    out = []
    for key, value in sorted(cfg.items()):
        if key in ("name", "services") or key.startswith("x-") or _empty(value):
            continue
        if key not in ("networks", "volumes"):
            out.append(key)
            continue
        for name, body in sorted(value.items()):
            body = dict(body or {})
            if key == "volumes":
                opts = body.pop("driver_opts", None)
                if not _empty(opts):
                    # Only a bind of a folder of the app: any other mount the
                    # local driver can make may show the host's files.
                    device = device_bind_source({**body, "driver_opts": opts})
                    if set(opts) - {"type", "o", "device"} or opts.get("type", "none") != "none" \
                            or device is None or device_bind_refused(device):
                        out.append(f"volumes.{name}.driver_opts")
            out += unknown_settings(body, TOP_VOLUME if key == "volumes" else TOP_NETWORK, f"{key}.{name}")
    return out


# The names Docker gives the runtime it comes with.
DEFAULT_RUNTIMES = frozenset({"", "runc", "io.containerd.runc.v2"})


# The kernel's capabilities, by their number.
CAPABILITIES = (
    "CHOWN DAC_OVERRIDE DAC_READ_SEARCH FOWNER FSETID KILL SETGID SETUID SETPCAP LINUX_IMMUTABLE NET_BIND_SERVICE "
    "NET_BROADCAST NET_ADMIN NET_RAW IPC_LOCK IPC_OWNER SYS_MODULE SYS_RAWIO SYS_CHROOT SYS_PTRACE SYS_PACCT SYS_ADMIN "
    "SYS_BOOT SYS_NICE SYS_RESOURCE SYS_TIME SYS_TTY_CONFIG MKNOD LEASE AUDIT_WRITE AUDIT_CONTROL SETFCAP MAC_OVERRIDE "
    "MAC_ADMIN SYSLOG WAKE_ALARM BLOCK_SUSPEND AUDIT_READ PERFMON BPF CHECKPOINT_RESTORE").split()
# What Docker gives a container that neither adds nor drops any.
DEFAULT_CAPABILITIES = frozenset({
    "CHOWN", "DAC_OVERRIDE", "FSETID", "FOWNER", "MKNOD", "NET_RAW", "SETGID", "SETUID", "SETFCAP", "SETPCAP",
    "NET_BIND_SERVICE", "SYS_CHROOT", "KILL", "AUDIT_WRITE",
})


def allowed_capabilities(host):
    """The capabilities that Docker lets a container have, as the kernel's
    bit mask."""
    add, drop = ({str(x).upper().removeprefix("CAP_") for x in host.get(k) or []} for k in ("CapAdd", "CapDrop"))
    if host.get("Privileged"):
        return -1
    if "ALL" in add:
        return ~sum(1 << CAPABILITIES.index(x) for x in drop if x in CAPABILITIES)
    own = add | (frozenset() if "ALL" in drop else DEFAULT_CAPABILITIES - drop)
    return sum(1 << CAPABILITIES.index(x) for x in own if x in CAPABILITIES)


def processes_confined(c):
    """For a running container: no process in it may hold a capability that
    the container was not given. None when the container does not run, or when
    its processes could not be read."""
    if not (c.get("State") or {}).get("Pid"):
        return None
    try:
        pids = docker(["top", (c.get("Name") or "").lstrip("/"), "-eo", "pid"]).split()[1:]
    except (OSError, subprocess.CalledProcessError):
        return None
    allowed = allowed_capabilities(c.get("HostConfig") or {})
    read, unread = 0, 0
    for pid in pids:
        try:
            with open(f"/proc/{pid}/status", encoding="ascii", errors="replace") as fh:
                held = next(int(line.split()[1], 16) for line in fh if line.startswith("CapBnd:"))
        except (FileNotFoundError, ProcessLookupError):
            continue  # the process has ended
        except (OSError, StopIteration, ValueError, IndexError):
            unread += 1
            continue
        if held & ~allowed:
            return False
        read += 1
    return True if read and not unread else None


def evaluate(c):
    host = c.get("HostConfig") or {}
    cfg = c.get("Config") or {}
    sec = host.get("SecurityOpt") or []
    cap_drop = [x.upper() for x in (host.get("CapDrop") or [])]
    user = cfg.get("User") or image_user(cfg.get("Image", ""))
    if user is None and "_compose" in c:
        c["_user_note"] = "its compose file sets no user:, and the image is not on this computer. " + (
            SERVER_DECIDES if NOT_THE_SERVER else "Declare user: in the compose file")
    elif user == "" and "_compose" in c:
        c["_user_note"] = "its compose file sets no user:, and the image runs as root"
    user_absent, user = user is None, user or ""
    hc = cfg.get("Healthcheck") or {}
    hc_test = hc.get("Test") or []
    granted = relax_granted(c)
    net_mode = str(host.get("NetworkMode") or "")

    results = {
        "privileged": not host.get("Privileged", False),
        "cap_drop_all": "ALL" in cap_drop,
        "no_new_privileges": no_new_privileges(sec),
        "read_only": bool(host.get("ReadonlyRootfs", False)) or "writable_root" in granted,
        "mem_limit": (host.get("Memory") or 0) > 0,
        "pids_limit": (host.get("PidsLimit") or 0) > 0,
        "non_root": None if user_absent and NOT_THE_SERVER else user_ok(user, granted, c),
        "healthcheck": len([t for t in hc_test if t not in ("", "NONE")]) > 0 or declared_without_health(c),
        "network_none": host.get("NetworkMode") == "none",
        "no_sensitive_mounts": not sensitive_mounts(c),
        "cap_add_minimal": cap_add_ok(c, granted),
        "no_host_network": net_mode != "host" and not net_mode.startswith(("container:", "service:")),
        "binds_in_release": binds_in_release(c),
        "no_group_add": not host.get("GroupAdd"),
        "sysctls_minimal": sysctls_minimal(c),
        "no_volumes_from": not host.get("VolumesFrom"),
        # Without --release no grant is known, so nothing was looked at.
        "granted_no_binds": not (granted and (bind_sources(c) or host.get("GroupAdd"))) if RELEASE else None,
        "confined": confined(sec),
        "no_devices": devices_ok(c),
        "no_host_namespaces": not any(
            shares_namespace(host.get(k)) for k in ("UsernsMode", "PidMode", "IpcMode", "UTSMode", "CgroupnsMode")
        ),
        "oom_score_bounded": oom_score_bounded(c),
        "cgroup_parent_tier": cgroup_parent_tier(c),
        "volumes_owned": volumes_owned(c),
        "copy_compose_allowed": copy_compose_allowed(c),
        "networks_own_names": networks_own_names(c),
        "init_extras": not (host.get("GroupAdd") or host.get("VolumesFrom")) and sysctls_minimal(c),
        "init_shape": init_shape_ok(c),
        "default_runtime": (host.get("Runtime") or "") in DEFAULT_RUNTIMES,
        "processes_confined": processes_confined(c),
    }
    results["settings_known"] = not settings_refusals(c, results) if "_compose" in c else None
    return results


def is_init_container(c):
    labels = ((c.get("Config") or {}).get("Labels") or {})
    return labels.get("vps-scaffold.audit") == "init-volume-owner"


# The shape of the volume-owner init containers the scaffold itself writes
# (docker/render-app-uids.py, docker/caddy.base.yml, scripts/server/
# register-app.py): root with exactly CHOWN and DAC_OVERRIDE, no network, a
# read-only rootfs, and only named volumes (the image is the app's own, or
# busybox, or caddy's, so it is not part of the shape). A label is
# not evidence of any of this, because anyone can write it; a service is an
# init container, and so may run as root, only when it has this shape.
INIT_CAPS = {"CHOWN", "DAC_OVERRIDE"}


def is_scaffold_init(c):
    if not is_init_container(c):
        return False
    host = c.get("HostConfig") or {}
    cfg = c.get("Config") or {}
    caps = {x.upper().replace("CAP_", "") for x in (host.get("CapAdd") or [])}
    mounts = c.get("Mounts") or []
    return bool(
        (cfg.get("User") or "") in ("0:0", "0", "root", "root:root")
        and [x.upper() for x in (host.get("CapDrop") or [])] == ["ALL"]
        and caps == INIT_CAPS
        and host.get("NetworkMode") == "none"
        and host.get("ReadonlyRootfs")
        and not host.get("Privileged")
        and confined(host.get("SecurityOpt") or [])
        and devices_ok(c)
        and mounts
        and all(m.get("Type") == "volume" for m in mounts)
    )


def image_repository(c):
    """The image's repository: its reference without the digest and the tag."""
    image = ((c.get("Config") or {}).get("Image") or "").split("@")[0]
    last = image.rsplit("/", 1)[-1]
    if ":" in last:
        image = image[: len(image) - len(last)] + last.split(":", 1)[0]
    return image


# Docker's own networks, which no compose network may take the name of.
DOCKER_NETWORKS = frozenset({"bridge", "host", "none"})


def network_name_refusal(c):
    """Why a network the container joins is not its own, or "". The other
    network controls compare compose keys, but Docker joins a container to a
    network's effective name: its name:, or <project>_<key>. A key that
    borrows another key's name with name:, or an external network, would put
    the container on a network that a copy, a gateway or Caddy owns (review of
    #87). No renderer writes name: or external: for a network, so each network
    in the project must be <project>_<key>, or a name of its own outside the
    project, and no two keys may share a name. Without a compose file (a live
    container), Docker reports the effective names, so this holds."""
    if "_compose" not in c:
        return ""
    top = c.get("_top") or {}
    project, nets = top.get("project") or "", top.get("networks") or {}
    if not isinstance(nets, dict):
        return "top-level networks that are not a map"
    joined = (c["_compose"] or {}).get("networks") or {}
    if isinstance(joined, list):
        joined = {n: None for n in joined}
    if not isinstance(joined, dict):
        return "networks that are not a map"

    def effective(key):
        body = nets.get(key) or {}
        name = body.get("name") if isinstance(body, dict) else None
        return name if isinstance(name, str) and name else f"{project}_{key}"

    for key in sorted(joined):
        body = nets.get(key) or {}
        if not isinstance(body, dict):
            return f"the network {key}, which is not a map"
        if body.get("external"):
            return f"the external network {key}, which no renderer writes"
        eff = effective(key)
        if eff in DOCKER_NETWORKS:
            return f"the network {key} named {eff}, one of Docker's own"
        if eff != f"{project}_{key}" and eff.startswith(f"{project}_"):
            return f"the network {key} named {eff}, a name in the project that is not its own key's"
        others = sorted(k for k in nets if k != key and effective(k) == eff)
        if others:
            return f"the network {key} named {eff}, which {others[0]} also resolves to"
    return ""


def networks_own_names(c):
    if "_compose" not in c:
        return None  # a running container shows only the networks' final names
    why = network_name_refusal(c)
    if why:
        c["_network_refusal"] = why
    return not why


def compose_service(c):
    labels = ((c.get("Config") or {}).get("Labels") or {})
    return labels.get("com.docker.compose.service")


def container_networks(c):
    return set(((c.get("NetworkSettings") or {}).get("Networks") or {}).keys())


# The gateways: apps/auth, and a second gateway in apps/auth-<name> (docs/07).
GATEWAY_SERVICE = re.compile(r"^auth(-[a-z0-9][a-z0-9-]*)?$")


def is_members_gateway(c, net):
    """True for a gateway on an <app>_members network (render-caddy-routes.sh)."""
    return bool(GATEWAY_SERVICE.match(compose_service(c) or "")) and net.endswith("_members")


# Outbound access (render-egress.py): a container of an app whose outbound
# access is enforced carries the label below, and must be on internal networks
# alone, with no network_mode that would lend it another container's or the
# host's network. The deploy refuses such a stack before it starts
# (render-egress.py --verify); this checks what is actually running.
EGRESS_LABEL = "vps-scaffold.egress"
EGRESS_CONTROLS = [
    ("scaffold app: enforced outbound access, internal networks only", "egress_internal"),
]


def egress_enforced(c):
    return ((c.get("Config") or {}).get("Labels") or {}).get(EGRESS_LABEL) == "enforced"


def egress_internal(c, internal):
    """True when an enforced container joins only internal networks.
    internal maps each network name, as the container lists it, to its
    Internal flag."""
    mode = str((c.get("HostConfig") or {}).get("NetworkMode") or "")
    if mode == "none":
        return True
    if mode in ("host",) or mode.startswith(("container:", "service:")):
        return False
    nets = container_networks(c)
    return bool(nets) and all(internal.get(n) is True for n in nets)


def is_egress_proxy(c, net):
    """True for an app's own egress proxy, egress-<app>, on that app's
    <app>_egress network (render-egress.py)."""
    svc = compose_service(c) or ""
    if not svc.startswith("egress-"):
        return False
    # The scaffold's proxies run the nginx official image (docker/egress-
    # proxy.yml); a service an app names egress-<x> with another image is
    # not exempt.
    image = str((c.get("Config") or {}).get("Image") or "")
    if not re.match(r"^(docker\.io/)?(library/)?nginx:", image):
        return False
    own = svc[len("egress-"):] + "_egress"
    project = ((c.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.project", "")
    # egress_out is shared by the proxies alone, with inter-container traffic
    # switched off on its bridge (enable_icc false).
    return net in (own, f"{project}_{own}", "egress_out", f"{project}_egress_out")


# Declared links between two apps (render-app-links.py): an internal network
# link_<a>_<b> that only the two apps' web services join, never Caddy. The
# server's .generated/caddy/app-links.tsv lists them (--app-links); without
# that file a link network fails internal_network_isolated, as any shared
# network does.
LINK_CONTROLS = [
    ("scaffold app: its link networks declared, internal, two apps, no Caddy", "link_network_declared"),
]
LINK_APP_SUFFIXES = ("proxy", "members", "egress", "private")


def read_app_links(path):
    """{network key: {compose services}} from app-links.tsv, whose rows are
    network<TAB>caller<TAB>listener<TAB>port<TAB>purpose."""
    links = {}
    for line in open(path, encoding="utf-8"):
        if line.startswith("#") or not line.strip():
            continue
        parts = line.rstrip("\n").split("\t")
        if len(parts) != 5:
            continue
        links.setdefault(parts[0], set()).update(parts[1:3])
    return links


def _project(c):
    return ((c.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.project", "")


def link_key(c, net, links):
    """The declared link key a container's network is, or None."""
    project = _project(c)
    for key in links or {}:
        if net in (key, f"{project}_{key}"):
            return key
    return None


def link_shaped(c, net):
    """True for a network named like a link: link_... or <project>_link_...,
    other than the networks the scaffold renders for an app."""
    project = _project(c)
    if project and net.startswith(f"{project}_link_"):
        net = net[len(project) + 1:]
    return net.startswith("link_") and not any(net.endswith(f"_{s}") for s in LINK_APP_SUFFIXES)


def link_controls(inspected, links, internal):
    """{name: {"link_network_declared": bool}} for every container on a
    declared or link-shaped network. It passes only when each such network is
    declared for the container's compose service, holds the two declared
    services alone (one container each), is not joined by Caddy, and is
    internal. internal maps a network name, as containers list it, to its
    Internal flag."""
    on = {}
    for name, c in inspected.items():
        for net in container_networks(c):
            on.setdefault(net, []).append(c)
    out = {}
    for name, c in inspected.items():
        if compose_service(c) == "caddy" or is_scaffold_init(c):
            continue
        nets = [n for n in container_networks(c) if link_key(c, n, links) or link_shaped(c, n)]
        if not nets:
            continue
        ok = True
        for net in nets:
            key = link_key(c, net, links)
            allowed = (links or {}).get(key, set())
            members = [compose_service(m) or "" for m in on.get(net, [])]
            if (key is None or compose_service(c) not in allowed or internal.get(net) is not True
                    or "caddy" in members or sorted(members) != sorted(allowed)):
                ok = False
        out[name] = {"link_network_declared": ok}
    return out


# A uid for each app (render-app-uids.py): an app's volume-owner init changes
# the owner of the volumes it is given, so each volume of an app labelled
# vps-scaffold.app must be mounted by that app's containers alone. Another
# app mounting it would read its files, and would lose them at the next
# change of owner.
APP_LABEL = "vps-scaffold.app"
VOLUME_CONTROLS = [
    ("scaffold app: its volumes mounted by this app alone", "volume_single_app"),
]


def app_label(c):
    return ((c.get("Config") or {}).get("Labels") or {}).get(APP_LABEL)


def named_volumes(c):
    return {m.get("Name") or m.get("Source") for m in (c.get("Mounts") or [])
            if m.get("Type") == "volume" and (m.get("Name") or m.get("Source"))}


def volume_controls(inspected):
    """{name: {"volume_single_app": bool}} for every container labelled with
    its app: False when a named volume it mounts is also mounted by a
    container labelled with another app, or by one with no label."""
    users = {}
    for name, c in inspected.items():
        for v in named_volumes(c):
            users.setdefault(v, []).append(app_label(c))
    out = {}
    for name, c in inspected.items():
        app = app_label(c)
        if not app:
            continue
        out[name] = {"volume_single_app": all(all(a == app for a in users[v]) for v in named_volumes(c))}
    return out


UID_CONTROLS = [
    ("scaffold app: its uid and app label are its own (app-services.tsv)", "uid_matches_app"),
]


def read_app_services(path):
    """The server repo's .generated/caddy/app-services.tsv, written by
    render-app-uids.py: ({service: app}, {uid: app}). The inits run as 0 and
    are listed with it; they do not count among the apps' uids."""
    moved, uids = {}, {}
    for line in open(path, encoding="utf-8"):
        if line.startswith("#") or not line.strip():
            continue
        svc, app, uid = line.rstrip("\n").split("\t")
        moved[svc] = app
        if int(uid):
            uids[int(uid)] = app
    return moved, uids


def uid_matches_app(c, uids, moved=None):
    """False when a container runs as an app's uid without that app's label,
    or carries an app's label while running as another uid. A labelled init
    runs as root and is checked by its label alone. With the rendered
    app-services.tsv (moved), a container that runs as an app's uid or carries
    its label must also be a service that file moved for that app, or that
    app's init: a service that copies both uid and label is still refused.
    A user name is looked up in the running process, and the answer is None
    when nothing says which uid it stands for. An app's label needs the
    number itself in the compose file, so a name there is refused."""
    user = str((c.get("Config") or {}).get("User") or "")
    if not user_spelt_plainly(user):
        return False
    user = user.split(":", 1)[0]
    label = app_label(c)
    named = not user.isdigit()
    if named:
        # An empty user is root on a container, and the image's in a file.
        user = real_uid(c) or ("0" if is_root(user) and (user or "_compose" not in c) else "")
    claimed = label if label is not None else (uids.get(int(user)) if user.isdigit() else None)
    if moved is not None and claimed is not None and moved.get(compose_service(c) or "") != claimed:
        return False
    app_uid = {a: u for u, a in uids.items()}
    if user.isdigit() and int(user) in uids and uids[int(user)] != label:
        return False
    if label is not None and not is_init_container(c):
        return not named and app_uid.get(label) == int(user)
    if label is not None and label not in app_uid:
        return False
    return True if user.isdigit() else None


def network_controls(inspected, links=None):
    """Cross-container network-topology controls (pure — no docker calls).

    Given {name: inspected_container}, returns {name: {control_key: bool}} for
    every app container (Caddy and one-shot init containers excluded):

    - proxy_network_exclusive: no Caddy-reachable (proxy) network this app is
      on also carries another app container.
    - internal_network_isolated: no NON-proxy (internal) network this app is on
      carries another NON-db app container.

    Both defend the same invariant (an app's peers on a shared network can
    forge Remote-* past forward_auth) on the two network classes.

    links ({key: {services}}, from --app-links) names the declared link
    networks: there, each of the two declared services does not count as the
    other's peer. link_controls() checks those networks themselves.
    """
    proxy_networks = set()
    for c in inspected.values():
        if compose_service(c) == "caddy":
            proxy_networks.update(container_networks(c))

    # apps_per_net counts every app container (db included) — for the proxy
    # check, where a shared proxy network is always wrong. nondb_apps_per_net
    # excludes db images — for the internal check, where an app sharing a
    # network with its OWN db tier is expected and fine.
    apps_per_net = {}
    nondb_apps_per_net = {}
    for c in inspected.values():
        if compose_service(c) == "caddy" or is_scaffold_init(c):
            continue
        for net in container_networks(c):
            apps_per_net[net] = apps_per_net.get(net, 0) + 1
            # The gateway is the one service every <app>_members network is
            # meant to share: it serves group members to that app alone, and
            # each app's token limits it to its own groups. It does not count
            # as the app's peer there; a second app on the network still does.
            if is_members_gateway(c, net):
                continue
            # The egress proxy shares each <app>_egress network with that app
            # alone, as Caddy shares each proxy network; it forwards only to
            # the hosts the app is granted, and is not the app's peer.
            if is_egress_proxy(c, net):
                continue
            # A declared link network holds two apps' web services by design;
            # link_controls() holds it to exactly those two.
            key = link_key(c, net, links)
            if key is not None and compose_service(c) in links[key]:
                continue
            if not is_db_container(c):
                nondb_apps_per_net[net] = nondb_apps_per_net.get(net, 0) + 1

    out = {}
    for name, c in inspected.items():
        if compose_service(c) == "caddy" or is_scaffold_init(c):
            continue
        nets = container_networks(c)
        out[name] = {
            # With no Caddy to look at, nothing says which networks are its own.
            "proxy_network_exclusive": not any(
                apps_per_net.get(net, 0) > 1 for net in nets & proxy_networks
            ) if proxy_networks else None,
            "internal_network_isolated": not any(
                nondb_apps_per_net.get(net, 0) > 1 for net in nets - proxy_networks
            ),
        }
    return out


# A healthcheck's start_period is the grace before failures count. On a
# 1 vCPU host a deploy that recreates several services at once starved
# planka, worker apps, mail tools and web services past theirs, and `up --wait`
# marked the deploy failed. A user-facing service
# whose start_period is missing or under this many seconds is reported as
# ADVICE: it does not fail the audit, because a compiled app that answers in
# a second is right to keep it short (the owner's rule: warn about an app's
# design choices, never gate them).
START_PERIOD_ADVICE_SECS = 60


def _duration_secs(value):
    """A compose or inspect duration as seconds: '1m30s', '90s', '500ms', or
    nanoseconds as an integer (docker inspect's StartPeriod). None if unset."""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        return value / 1e9
    total, found = 0.0, False
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h)", str(value)):
        found = True
        total += float(num) * {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3,
                                "s": 1, "m": 60, "h": 3600}[unit]
    return total if found else None


def start_period_advice(c):
    """None when the service's healthcheck allows START_PERIOD_ADVICE_SECS or
    more to start (or it has no healthcheck, which the healthcheck control
    reports), else a sentence saying what to change."""
    hc = (c.get("Config") or {}).get("Healthcheck") or {}
    if not [t for t in (hc.get("Test") or []) if t not in ("", "NONE")]:
        return None
    secs = _duration_secs(hc.get("StartPeriod"))
    if secs is not None and secs >= START_PERIOD_ADVICE_SECS:
        return None
    have = "no start_period" if secs is None else f"start_period {secs:g}s"
    return (f"its healthcheck has {have}. On a 1 vCPU host a deploy that recreates "
            f"several services can delay start-up past that, and the deploy is then "
            f"marked failed; set healthcheck.start_period to {START_PERIOD_ADVICE_SECS}s "
            f"or more unless the app answers its healthcheck within a few seconds "
            f"of starting")


def _mem_bytes(value):
    """A compose memory value as bytes. `docker compose config` normalises
    mem_limit and deploy.resources.limits.memory to a byte count in a string;
    a raw file may still say 256m or 1g."""
    if value in (None, ""):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmg]?)(?:i?b)?\s*", str(value).lower())
    if not m:
        return 0
    mult = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[m.group(2)]
    return int(float(m.group(1)) * mult)


def inspected_from_compose(cfg, project):
    """Synthesise `docker inspect` records from `docker compose config
    --format json`, keyed by <project>-<service>-1, which is how the exceptions
    register names them: one record for each service, whatever name a service
    gives its container. Only the fields the controls read are
    filled in. A service with no `user:` carries an empty User, as a running
    container does when the image's USER applies; evaluate() then asks
    `docker image inspect`, which answers only for an image already present,
    so a compose file that relies on the image USER passes the static check
    only where CI has pulled that image."""
    # A top-level volume declared with a device (the local driver's bind or
    # rbind options) mounts that device, though the service sees a volume;
    # the mount controls then check the device as the bind's source. An
    # external volume made with `docker volume create --opt device=...` is
    # not visible here and needs `docker volume inspect` to check.
    bind_devices = {}
    for vname, vol in (cfg.get("volumes") or {}).items():
        opts = (vol or {}).get("driver_opts") or {}
        # Any absolute device: o may say bind, rbind or anything the local
        # driver accepts; a block device is in neither rule's roots.
        device = device_bind_source(vol)
        if device is not None:
            bind_devices[vname] = device
    out = {}
    top = {"volumes": cfg.get("volumes") or {}, "networks": cfg.get("networks") or {}, "project": project}
    services = cfg.get("services") or {}
    top["relays"] = {n: svc for n, svc in services.items() if n.startswith("egress-")}
    for svc_name, svc in sorted(services.items()):
        svc = svc or {}
        name = f"{project}-{svc_name}-1"
        labels = svc.get("labels") or {}
        if isinstance(labels, list):
            labels = dict(item.split("=", 1) if "=" in item else (item, "") for item in labels)
        labels = dict(labels)
        labels["com.docker.compose.service"] = svc_name
        labels["com.docker.compose.project"] = project
        limits = ((svc.get("deploy") or {}).get("resources") or {}).get("limits") or {}
        mem = _mem_bytes(svc.get("mem_limit")) or _mem_bytes(limits.get("memory"))
        pids = svc.get("pids_limit") or limits.get("pids") or 0
        hc = svc.get("healthcheck") or {}
        test = [] if hc.get("disable") else (hc.get("test") or [])
        if isinstance(test, str):
            test = ["CMD-SHELL", test]
        mounts = []
        for v in svc.get("volumes") or []:
            if isinstance(v, str):
                parts = v.split(":")
                src = parts[0] if len(parts) > 1 else ""
                opts = parts[2].split(",") if len(parts) > 2 else []
                kind = "bind" if src.startswith(("/", ".", "~")) else "volume"
                if kind == "volume" and src in bind_devices:
                    kind, src = "bind", bind_devices[src]
                mounts.append({"Type": kind, "Source": src, "RW": "ro" not in opts,
                               "DeviceBind": parts[0] in bind_devices and parts[0] != src})
            elif isinstance(v, dict):
                kind, src = v.get("type") or "volume", v.get("source") or ""
                if kind == "volume" and src in bind_devices:
                    kind, src = "bind", bind_devices[src]
                mounts.append({"Type": kind, "Source": src, "RW": not v.get("read_only", False),
                               "DeviceBind": (v.get("source") or "") in bind_devices and v.get("source") != src})
        ports = {}
        for p in svc.get("ports") or []:
            if isinstance(p, dict):
                key = f"{p.get('target')}/{p.get('protocol') or 'tcp'}"
                ports[key] = [{"HostPort": str(p.get("published") or "")}]
            else:
                ports[str(p)] = [{"HostPort": str(p)}]
        net_mode = svc.get("network_mode") or "bridge"
        networks = svc.get("networks")
        if isinstance(networks, list):
            networks = {n: {} for n in networks}
        if not networks and net_mode == "bridge":
            # Compose puts a service that names no network on the project's
            # default network, which `config` leaves implicit.
            networks = {"default": {}}
        out[name] = {
            "Name": "/" + name,
            "Config": {
                "Image": str(svc.get("image") or ""),
                "User": str(svc.get("user") or ""),
                "Labels": labels,
                "Healthcheck": {"Test": [str(t) for t in test],
                                "StartPeriod": hc.get("start_period") or ""},
            },
            "HostConfig": {
                "Privileged": bool(svc.get("privileged")),
                "CapDrop": [str(c) for c in (svc.get("cap_drop") or [])],
                "CapAdd": [str(c) for c in (svc.get("cap_add") or [])],
                "Devices": [str(d) for d in (svc.get("devices") or [])],
                "DeviceCgroupRules": [str(d) for d in (svc.get("device_cgroup_rules") or [])],
                "SecurityOpt": [str(s) for s in (svc.get("security_opt") or [])],
                "ReadonlyRootfs": bool(svc.get("read_only")),
                "Memory": mem,
                "PidsLimit": int(pids or 0),
                "NetworkMode": net_mode,
                "CgroupParent": str(svc.get("cgroup_parent") or ""),
                "PortBindings": ports,
                "Binds": [],
                "UsernsMode": str(svc.get("userns_mode") or ""),
                "PidMode": str(svc.get("pid") or ""),
                "IpcMode": str(svc.get("ipc") or ""),
                "UTSMode": str(svc.get("uts") or ""),
                "CgroupnsMode": str(svc.get("cgroup") or ""),
                "GroupAdd": [str(g) for g in (svc.get("group_add") or [])],
                "Sysctls": dict(svc.get("sysctls") or {}) if isinstance(svc.get("sysctls"), dict)
                else dict(str(x).split("=", 1) if "=" in str(x) else (str(x), "") for x in (svc.get("sysctls") or [])),
                "VolumesFrom": [str(v) for v in (svc.get("volumes_from") or [])],
                "OomScoreAdj": svc.get("oom_score_adj") or 0,
                "OomKillDisable": bool(svc.get("oom_kill_disable")),
            },
            "Mounts": mounts,
            "NetworkSettings": {"Networks": {n: {} for n in (networks or {})}},
            "State": {"Pid": 0},
            # The service as compose wrote it, for the copy allow-list.
            "_compose": svc,
            "_top": top,
            "_services": services,
        }
    return out


# Characters that YAML readers may treat differently: control characters, the
# line breaks of Unicode, a byte order mark that is not the first character, and
# a carriage return on its own.
ODD_CHARACTER = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\ufffe\uffff]|(?<!^)\ufeff|\r(?!\n)")


def read_compose_file(path):
    """The documents of a Compose file, with every value as it is written.
    Raises ValueError for a file that cannot be read as YAML, and for one with
    a tag, a directive or a character that Compose may read in another way."""
    import yaml  # python3-yaml, on every server (the host-apply role)

    class Loader(yaml.SafeLoader):
        pass

    def plain(loader, node):
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node, deep=True)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node, deep=True)
        return loader.construct_scalar(node)
    # Whatever its type is: a date is of no interest here.
    Loader.yaml_constructors = {None: plain}
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            text = fh.read()
        odd = ODD_CHARACTER.search(text)
        if odd:
            raise ValueError(f"line {text.count(chr(10), 0, odd.start()) + 1} holds the character "
                             f"U+{ord(odd.group()):04X}, which is not accepted")
        for event in yaml.parse(text, Loader=Loader):
            what = getattr(event, "tag", None) or getattr(event, "tags", None) or getattr(event, "version", None)
            if what:
                raise ValueError(f"line {event.start_mark.line + 1} holds a YAML tag or directive, "
                                 "which is not accepted; write the value without it")
        return [d for d in yaml.load_all(text, Loader=Loader) if isinstance(d, dict)]  # noqa: S506 - only plain values
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise ValueError(f"it cannot be read as YAML ({' '.join(str(e).split())[:200]})") from None


def _list(value):
    return value if isinstance(value, list) else [value] if value else []


def _dict(value):
    return value if isinstance(value, dict) else {}


def _volume_source(mount):
    """What a mount in its short or its long form names before the first
    colon, with each variable as a single $."""
    if isinstance(mount, dict):
        return str(mount.get("source") or mount.get("src") or "")
    text, before = str(mount), None
    while text != before:
        before, text = text, re.sub(r"\$\{[^{}]*\}", "$", text)
    return text.split(":", 1)[0]


# What a deploy reads by its name, wherever it is.
READ_BY_NAME = re.compile(r"(docker-)?compose[^/]*\.ya?ml|\.env|deploy\.sh|[^/]*\.caddy")


def path_refusals(release, inspected=()):
    """The paths by which the release's Compose files name other files. Each
    is written out, passes no link and stays in the folder of the app that names
    it, or in the release for the files that belong to no app; so the files that
    are judged are the release's own. No container of inspected may write to
    them, or put a link in the place of a mount's source, because Compose reads
    the files, and Docker the sources, again after this check."""
    root, out, seen, reads = os.path.realpath(release), [], set(), set()

    def link(path):
        """Whether a part of path below the release is a link, which is then
        refused. The path is read as it is written, before .. is reduced."""
        at = "/"
        for part in path.split("/"):
            at = os.path.dirname(at) if part == ".." else os.path.join(at, part) if part not in ("", ".") else at
            if at.startswith(root + os.sep) and os.path.islink(at):
                out.append(f"'{os.path.relpath(at, root)}' is a link. Name the file or folder itself.")
                return True
        return False

    def visit(path, workdir):
        if (path, workdir) in seen:
            return
        seen.add((path, workdir))
        reads.add(path)
        rel = os.path.relpath(path, root)
        if not os.path.isfile(path):
            out.append(f"{rel}: a Compose file names it, and it is not there")
            return
        parts = rel.split(os.sep)
        folder = os.path.join(*parts[:2]) if parts[0] == "apps" and len(parts) > 2 else "."
        own = os.path.normpath(os.path.join(root, folder))
        try:
            documents = read_compose_file(path)
        except ValueError as e:
            out.append(f"{rel}: {e}")
            return

        def judged(what, value):
            """The path in full, or None when it is refused."""
            value = str(value)
            full = os.path.normpath(os.path.join(workdir, value))
            if "$" not in value and not os.path.isabs(value) and not value.startswith("~") \
                    and (full + os.sep).startswith(own + os.sep):
                if link(os.path.join(workdir, value)):
                    return None
                reads.add(full)
                return full
            where = "the release" if folder == "." else folder
            out.append(f"{rel}: the {what} path {value[:120]}, which must be written out and stay in {where}")
            return None

        for doc in documents:
            for entry in _list(doc.get("include")):
                entry = entry if isinstance(entry, dict) else {"path": entry}
                files = [judged("include", p) for p in _list(entry.get("path"))]
                for p in _list(entry.get("env_file")):
                    judged("include env_file", p)
                base = os.path.dirname(files[0]) if files and files[0] else None
                if entry.get("project_directory"):
                    base = judged("include project_directory", entry["project_directory"])
                if base:
                    judged(".env", os.path.relpath(os.path.join(base, ".env"), workdir))
                for f in files:
                    if f and base:
                        visit(f, base)
            for service in _dict(doc.get("services")).values():
                service = _dict(service)
                extended = _dict(service.get("extends")).get("file")
                extended = judged("extends", extended) if extended else None
                if extended:
                    visit(extended, os.path.dirname(extended))
                for key in ("env_file", "label_file"):
                    for p in _list(service.get(key)):
                        judged(key, p.get("path") if isinstance(p, dict) else p)
                for m in _list(service.get("volumes")):
                    source = _volume_source(m)
                    if "$" in source:
                        out.append(f"{rel}: a volume whose source is a variable; write the source out")
                    elif source.startswith((".", "/")) or _dict(m).get("type") == "bind":
                        link(os.path.join(workdir, source))
            for name, volume in _dict(doc.get("volumes")).items():
                if "$" in json.dumps(_dict(volume).get("driver_opts") or ""):
                    out.append(f"{rel}: volumes.{name}.driver_opts holds a variable; write the value out")
                elif device_bind_source(_dict(volume)):
                    link(os.path.join(workdir, device_bind_source(volume)))

    main_file = next((f for f in ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")
                      if os.path.isfile(os.path.join(root, f))), None)
    if main_file is None:
        return ["the release has no Compose file"]
    for name in (".env", main_file):
        link(os.path.join(root, name))
    visit(os.path.join(root, main_file), root)

    binds = []
    for c in dict(inspected).values():
        for m in c["Mounts"]:
            if m["Type"] == "bind":
                inside = os.path.relpath(m["Source"], os.path.abspath(release))
                source = m["Source"] if inside.startswith("..") else os.path.normpath(os.path.join(root, inside))
                link(source)
                binds.append((compose_service(c), source, m["RW"]))
    for service, own, writable in binds:
        if not writable:
            continue
        named = [os.path.join(d, n) for d, folders, files in os.walk(own) for n in folders + files]
        read = [p for p in [own, *named, *sorted(reads)] if (p + os.sep).startswith(own + os.sep)
                and (p in reads or READ_BY_NAME.fullmatch(os.path.basename(p)))]
        if read:
            out.append(f"{service} may write to {os.path.relpath(read[0], root)}, which the deploy reads; add read_only to the "
                       "mount, or mount a folder that holds no such file")
        # The container could put a link in that source's place, and the
        # mount would follow it at the next start.
        for other, source, _ in binds:
            if source.startswith(own + os.sep):
                out.append(f"{service} may write to {os.path.relpath(own, root)}, which holds {os.path.relpath(source, root)}, "
                           f"and {other} mounts that; add read_only to the mount, or keep the two folders apart")
    return list(dict.fromkeys(out))


# Where a control leaves the reason for its refusal.
REFUSAL_REASONS = {"copy_compose_allowed": "_copy_refusal", "init_shape": "_copy_refusal",
                   "networks_own_names": "_network_refusal", "volumes_owned": "_volume_refusal"}


def report_settings(inspected, stack_refused, exceptions, exception_key):
    """--only settings: a [REFUSE] line for each setting that is refused, and
    a [NEED] line with the entry that would excuse the service."""
    lines, need = [f"[REFUSE] the stack: {s}" for s in stack_refused], {}
    for name, c in sorted(inspected.items()):
        ekey = f"{name}@{image_repository(c)}" if exception_key == "image" else name
        results, excepted = evaluate(c), EXCEPTABLE & set(exceptions.get(ekey, []))
        refused = settings_refusals(c, results, excepted)
        named = {control for _, control in refused}
        # The user is not judged here: when the file names none, only the
        # image says which it is. The gate's mode governs that one.
        for label, control in INIT_CONTROLS if is_scaffold_init(c) else CONTROLS:
            if control in PRIVILEGE_KEYS - {"non_root"} - excepted - named and results[control] is not None and not results[control]:
                why = c.get(REFUSAL_REASONS.get(control, ""))
                refused.append((f"{label} ({control})" + (f": {why}" if why else ""), control))
        for setting, control in refused:
            lines.append(f"[REFUSE] {compose_service(c)}: {setting}")
            if control in EXCEPTABLE and control not in need.setdefault(ekey, []):
                need[ekey].append(control)
    lines += [f'[NEED] {json.dumps(k)}: [{", ".join(v)}]' for k, v in need.items() if v]
    print("\n".join(lines) or "Every Compose setting is known.")
    return 1 if lines else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--md")
    ap.add_argument("--compose-project", help="Only audit containers from this Compose project")
    ap.add_argument(
        "--compose-config",
        help="Audit the services in this `docker compose config --format json` output "
        "instead of the running containers (names them <project>-<service>-1)",
    )
    ap.add_argument(
        "--app-services",
        help="The server repo's .generated/caddy/app-services.tsv: a container that runs as an "
        "app's uid or carries its vps-scaffold.app label must be a service that file gives that app",
    )
    ap.add_argument(
        "--app-links",
        help="The server repo's .generated/caddy/app-links.tsv: the declared links between two apps, "
        "whose internal networks the two web services alone may share",
    )
    ap.add_argument(
        "--exceptions",
        help="JSON: {container_name: [control_key, ...]} to accept as documented exceptions",
    )
    ap.add_argument(
        "--only",
        choices=["privilege", "settings"],
        help="privilege: judge only the controls that stand between a compose file and root on the host "
        "(privileged, capabilities, devices, root user, unconfined profiles, cap_drop ALL). "
        "settings: refuse every Compose setting that this check does not know, every privilege but the root user, and, "
        "with --release, a path by which its Compose files leave their own folder and a writable mount of a file that the deploy reads or of a folder that holds another mount's source. "
        "The stack gate runs the audit both ways before a deploy.",
    )
    ap.add_argument(
        "--exception-key",
        choices=["name", "image"],
        default="name",
        help="How --exceptions names a container: by its name (the audit's register, the default), "
        "or by name and image repository, deploy-web-1@ghcr.io/org/web (the stack gate), so that "
        "a service renamed or given another image does not inherit an exception. With image, each "
        "refusal is followed by a [NEED] line giving the exact entry it would take.",
    )
    ap.add_argument(
        "--release",
        help="The release directory: a backbar.yaml copy's service may keep what its "
        "backbar-decisions.yaml grants it (grants.relax), as its vps-scaffold.relax label says",
    )
    ap.add_argument(
        "--forbid-uid",
        action="append",
        default=[],
        help="uid that no container may run as (repeatable), e.g. the deploy user's 1000; "
        "fails the non-root control for containers using it",
    )
    ap.add_argument("--images", action="store_true",
                    help="with --compose-config: look up in the service's image, which must be here, a user given by name")
    ap.add_argument("--not-the-server", action="store_true",
                    help="this computer may lack an image that the server has: a user that cannot be read here is noted and "
                    "not judged")
    args = ap.parse_args()
    NOT_THE_SERVER[:] = [True] if args.not_the_server else []
    LOOK_UP[:] = [True] if args.images else []
    args.forbid_uid = [u.strip() for u in args.forbid_uid]
    for u in args.forbid_uid:
        if not re.fullmatch(PLAIN_ID, u):
            ap.error(f"--forbid-uid {u!r}: a uid must be a plain number, for example 1000")
    if args.release:
        RELEASE.append(args.release)
    FORBIDDEN_UIDS.update(args.forbid_uid)

    exceptions = {}
    if args.exceptions:
        with open(args.exceptions) as fh:
            exceptions = json.load(fh)

    links = (read_app_links(args.app_links)
             if args.app_links and os.path.isfile(args.app_links) else {})
    internal = {}
    if args.compose_config:
        if not args.compose_project:
            ap.error("--compose-config needs --compose-project to name the containers")
        with open(args.compose_config) as fh:
            cfg = json.load(fh)
        inspected = inspected_from_compose(cfg, args.compose_project)
        internal = {k: bool((v or {}).get("internal")) for k, v in (cfg.get("networks") or {}).items()}
        names = list(inspected)
        if not names:
            print(f"[FAIL] {args.compose_config} declares no services; nothing was audited")
            return 1
        print(f"[INFO] auditing {len(names)} services declared in {args.compose_config}")
    else:
        ps_args = ["ps", "-a", "--format", "{{.Names}}"]
        if args.compose_project:
            ps_args[2:2] = ["--filter", f"label=com.docker.compose.project={args.compose_project}"]
        names = [n for n in docker(ps_args).splitlines() if n]
        if not names:
            where = f"in compose project {args.compose_project}" if args.compose_project else "on this host"
            print(f"[FAIL] no containers {where}; nothing was audited")
            return 1
        inspected = {name: json.loads(docker(["inspect", name]))[0] for name in names}
        seen = set()
        for c in inspected.values():
            if egress_enforced(c):
                seen |= container_networks(c)
            seen |= {n for n in container_networks(c) if link_key(c, n, links) or link_shaped(c, n)}
        for net in sorted(seen):
            try:
                internal[net] = bool(json.loads(docker(["network", "inspect", net]))[0].get("Internal"))
            except Exception:  # noqa: BLE001 - an unreadable network counts as not internal
                internal[net] = False
    if args.only == "settings" and not args.compose_config:
        ap.error("--only settings needs --compose-config")
    top_refused = top_level_refusals(cfg) if args.compose_config and args.only != "privilege" else []
    if args.only == "settings":
        paths = path_refusals(args.release, inspected) if args.release else []
        return report_settings(inspected, paths + top_refused, exceptions, args.exception_key)
    report = {"containers": {}, "summary": {"pass": 0, "warn": 0, "excepted": 0, "not_checked": 0}, "advice": {}}
    failed = bool(top_refused)
    for setting in top_refused:
        print(f"[WARN] the stack: the setting {setting}, which this check does not accept")
    need = {}
    proxy_networks = set()
    for c in inspected.values():
        if compose_service(c) == "caddy":
            proxy_networks.update(container_networks(c))

    # Cross-container network-topology controls (proxy + internal isolation).
    net_controls = network_controls(inspected, links)
    lnk_controls = link_controls(inspected, links, internal)
    vol_controls = volume_controls(inspected)
    app_users, app_uids = (read_app_services(args.app_services)
                           if args.app_services and os.path.isfile(args.app_services) else (None, None))

    for name in names:
        c = inspected[name]
        results = evaluate(c)
        controls = list(INIT_CONTROLS if is_scaffold_init(c) else CONTROLS)
        if not is_scaffold_init(c):
            results.update(evaluate_tier(c))
            controls += TIER_CONTROLS
        if not is_scaffold_init(c) and compose_service(c) != "caddy":
            results.update(net_controls[name])
            controls += PROXY_CONTROLS + INTERNAL_NET_CONTROLS
            if container_networks(c) & proxy_networks:
                results.update(evaluate_web(c))
                controls += WEB_CONTROLS
                advice = start_period_advice(c)
                if advice:
                    report["advice"].setdefault(name, []).append(advice)
                    print(f"[ADVICE] {name}: {advice}")
                    if os.environ.get("GITHUB_ACTIONS") == "true":
                        print(f"::warning title=Short healthcheck start_period ({name})::{advice}")
        if is_db_container(c):
            results.update(evaluate_db(c, proxy_networks))
            controls += DB_CONTROLS
        if name in lnk_controls:
            results.update(lnk_controls[name])
            controls += LINK_CONTROLS
        if name in vol_controls:
            results.update(vol_controls[name])
            controls += VOLUME_CONTROLS
        if app_uids is not None:
            results["uid_matches_app"] = uid_matches_app(c, app_uids, app_users)
            controls += UID_CONTROLS
        if egress_enforced(c):
            results["egress_internal"] = egress_internal(c, internal)
            controls += EGRESS_CONTROLS
        if args.only == "privilege":
            controls = [(label, key) for label, key in controls if key in PRIVILEGE_KEYS]
        ekey = f"{name}@{image_repository(c)}" if args.exception_key == "image" else name
        excepted = set(exceptions.get(ekey, []))
        if args.only != "privilege":
            refused = settings_refusals(c, results, excepted)
            results["settings_known"] = not refused if "_compose" in c else None
            for setting, _ in refused:
                print(f"[NOTE] {name}: the setting {setting}, which this check does not accept")
        report["containers"][name] = {}
        for label, key in controls:
            ok = results[key]
            if ok is None:
                status = "NOT CHECKED"
                report["summary"]["not_checked"] += 1
            elif ok:
                status = "PASS"
                report["summary"]["pass"] += 1
            elif key in excepted:
                status = "EXCEPTED"
                report["summary"]["excepted"] += 1
            else:
                status = "WARN"
                report["summary"]["warn"] += 1
                failed = True
                need.setdefault(ekey, []).append(key)
            report["containers"][name][key] = status
            print(f"[{status}] {name}: {label}")
            if key == "non_root" and status in ("WARN", "NOT CHECKED") and "_user_note" in c:
                print(f"[NOTE] {name}: {c['_user_note']}")
            if key in ("copy_compose_allowed", "init_shape") and status == "WARN":
                print(f"[NOTE] {name}: its compose file holds {c.get('_copy_refusal', 'something')}")
            if key == "networks_own_names" and status == "WARN":
                print(f"[NOTE] {name}: it joins {c.get('_network_refusal', 'a network of another')}")
            if key == "volumes_owned" and status == "WARN":
                print(f"[NOTE] {name}: it mounts {c.get('_volume_refusal', 'a volume of another')}")

    if args.exception_key == "image":
        for ekey, keys in need.items():
            keys = [k for k in keys if k in EXCEPTABLE or args.only is None]
            if not keys:
                continue
            print(f'[NEED] {json.dumps(ekey)}: [{", ".join(keys)}]')
    s = report["summary"]
    print(f"\nSummary: {s['pass']} pass, {s['warn']} warn, {s['excepted']} excepted, {s['not_checked']} not checked")

    if args.json:
        with open(args.json, "w") as fh:
            json.dump(report, fh, indent=2)
    if args.md:
        with open(args.md, "w") as fh:
            fh.write("# Container runtime (CIS Docker §5) audit\n\n")
            fh.write(f"{s['pass']} pass, {s['warn']} warn, {s['excepted']} excepted, {s['not_checked']} not checked\n\n")
            cols = []
            for _, k in (
                CONTROLS + INIT_CONTROLS + TIER_CONTROLS + PROXY_CONTROLS
                + INTERNAL_NET_CONTROLS + WEB_CONTROLS + DB_CONTROLS + EGRESS_CONTROLS + LINK_CONTROLS + VOLUME_CONTROLS + UID_CONTROLS
            ):
                if k not in cols:
                    cols.append(k)
            fh.write("| container | " + " | ".join(cols) + " |\n")
            fh.write("|" + "---|" * (len(cols) + 1) + "\n")
            for name, res in report["containers"].items():
                fh.write(
                    f"| {name} | "
                    + " | ".join(res.get(k, "-") for k in cols)
                    + " |\n"
                )

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
