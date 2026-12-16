#!/usr/bin/env python3
"""Unit checks for the runtime-audit controls that inspect synthetic
`docker inspect` output. Runs without Docker (pure logic). Exits non-zero on
any regression — wired into CI's Python checks.

Run: python3 ansible/files/compose-audit/test_check_compose_hardening.py
"""
import copy
import importlib.util
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "cch", os.path.join(_HERE, "check-compose-hardening.py")
)
cch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cch)


def mk(binds=None, mounts=None, capadd=None, netmode="bridge", sec=None, **host):
    return {
        "HostConfig": dict({
            "Binds": binds or [],
            "CapAdd": capadd or [],
            "NetworkMode": netmode,
            "SecurityOpt": sec if sec is not None else ["no-new-privileges:true"],
        }, **host),
        "Mounts": mounts or [],
        "Config": {},
    }


CASES = [
    # (name, container, control_key, expected)
    ("docker.sock bind", mk(binds=["/var/run/docker.sock:/var/run/docker.sock:ro"]), "no_sensitive_mounts", False),
    ("root bind /", mk(binds=["/:/host"]), "no_sensitive_mounts", False),
    ("/etc wholesale", mk(binds=["/etc:/etc:ro"]), "no_sensitive_mounts", False),
    ("benign /etc/localtime", mk(binds=["/etc/localtime:/etc/localtime:ro"]), "no_sensitive_mounts", True),
    ("named volume", mk(binds=["caddy_data:/data"]), "no_sensitive_mounts", True),
    ("app config subpath", mk(binds=["/opt/deploy/Caddyfile:/etc/caddy/Caddyfile:ro"]), "no_sensitive_mounts", True),
    ("docker.sock via Mounts", mk(mounts=[{"Type": "bind", "Source": "/run/docker.sock"}]), "no_sensitive_mounts", False),
    ("volume-type under /var/lib/docker", mk(mounts=[{"Type": "volume", "Source": "/var/lib/docker/volumes/x/_data"}]), "no_sensitive_mounts", True),
    ("cap_add SYS_ADMIN", mk(capadd=["SYS_ADMIN"]), "cap_add_minimal", False),
    ("cap_add CAP_NET_ADMIN prefix", mk(capadd=["CAP_NET_ADMIN"]), "cap_add_minimal", False),
    ("cap_add NET_BIND_SERVICE", mk(capadd=["NET_BIND_SERVICE"]), "cap_add_minimal", True),
    ("cap_add CHOWN+DAC_OVERRIDE", mk(capadd=["CHOWN", "DAC_OVERRIDE"]), "cap_add_minimal", True),
    ("no caps", mk(), "cap_add_minimal", True),
    ("host network", mk(netmode="host"), "no_host_network", False),
    ("bridge network", mk(netmode="bridge"), "no_host_network", True),
    ("no-new-privileges:true", mk(), "no_new_privileges", True),
    ("bare no-new-privileges", mk(sec=["no-new-privileges"]), "no_new_privileges", True),
    ("no-new-privileges:false", mk(sec=["no-new-privileges:false"]), "no_new_privileges", False),
    ("true then false", mk(sec=["no-new-privileges:true", "no-new-privileges:false"]), "no_new_privileges", False),
    ("no security options", mk(sec=[]), "no_new_privileges", False),
    ("default confinement", mk(), "confined", True),
    ("seccomp unconfined", mk(sec=["no-new-privileges:true", "seccomp=unconfined"]), "confined", False),
    ("apparmor unconfined", mk(sec=["apparmor:unconfined"]), "confined", False),
    ("label disable", mk(sec=["label:disable"]), "confined", False),
    ("userns host", mk(UsernsMode="host"), "no_host_namespaces", False),
    ("pid host", mk(PidMode="host"), "no_host_namespaces", False),
    ("private namespaces", mk(), "no_host_namespaces", True),
]


def netc(service, networks, image="app:1"):
    """Synthetic inspected container for network-topology tests."""
    return {
        "HostConfig": {},
        "Mounts": [],
        "Config": {
            "Image": image,
            "Labels": {"com.docker.compose.service": service},
        },
        "NetworkSettings": {"Networks": {n: {} for n in networks}},
    }


# (name, {container_name: container}, expected {name: {key: bool}})
NET_CASES = [
    (
        "an app shares its own members network with the gateway alone -> passes",
        {
            "caddy": netc("caddy", ["cases_proxy", "auth_proxy"], "caddy:2"),
            "cases": netc("cases", ["cases_proxy", "cases_members"]),
            "auth": netc("auth", ["auth_proxy", "cases_members", "rota_members"]),
            "rota": netc("rota", ["rota_proxy", "rota_members"]),
        },
        {
            "cases": {"proxy_network_exclusive": True, "internal_network_isolated": True},
            "rota": {"proxy_network_exclusive": True, "internal_network_isolated": True},
            "auth": {"proxy_network_exclusive": True, "internal_network_isolated": True},
        },
    ),
    (
        "a second app on another app's members network -> internal isolation fails",
        {
            "caddy": netc("caddy", ["cases_proxy", "rota_proxy", "auth_proxy"], "caddy:2"),
            "cases": netc("cases", ["cases_proxy", "cases_members"]),
            "rota": netc("rota", ["rota_proxy", "cases_members"]),
            "auth": netc("auth", ["auth_proxy", "cases_members"]),
        },
        {
            "cases": {"internal_network_isolated": False},
            "rota": {"internal_network_isolated": False},
        },
    ),
    (
        "the exemption is for the gateway only: another service named like it is not exempt elsewhere",
        {
            "caddy": netc("caddy", ["cases_proxy"], "caddy:2"),
            "cases": netc("cases", ["cases_proxy", "cases_internal"]),
            "auth": netc("auth", ["cases_internal"]),
        },
        {
            "cases": {"internal_network_isolated": False},
        },
    ),
    (
        "the egress proxy shares each app's own egress network with that app alone -> passes",
        {
            "caddy": netc("caddy", ["cases_proxy", "rota_proxy"], "caddy:2"),
            "cases": netc("cases", ["cases_proxy", "cases_egress"]),
            "rota": netc("rota", ["rota_proxy", "rota_egress"]),
            "egress-cases": netc("egress-cases", ["egress_out", "cases_egress"], "nginx:1"),
            "egress-rota": netc("egress-rota", ["egress_out", "rota_egress"], "nginx:1"),
        },
        {
            "cases": {"internal_network_isolated": True},
            "rota": {"internal_network_isolated": True},
            "egress-cases": {"internal_network_isolated": True},
        },
    ),
    (
        "one app's egress proxy on another app's egress network -> internal isolation fails",
        {
            "caddy": netc("caddy", ["cases_proxy", "rota_proxy"], "caddy:2"),
            "cases": netc("cases", ["cases_proxy", "cases_egress"]),
            "rota": netc("rota", ["rota_proxy", "rota_egress"]),
            "egress-cases": netc("egress-cases", ["egress_out", "cases_egress", "rota_egress"], "nginx:1"),
        },
        {
            "rota": {"internal_network_isolated": False},
        },
    ),
    (
        "a service named like a proxy, with another image, is not exempt",
        {
            "caddy": netc("caddy", ["cases_proxy"], "caddy:2"),
            "cases": netc("cases", ["cases_proxy", "cases_egress"]),
            "egress-cases": netc("egress-cases", ["egress_out", "cases_egress"], "alpine:3"),
        },
        {
            "cases": {"internal_network_isolated": False},
        },
    ),
    (
        "a second app on another app's egress network -> internal isolation fails",
        {
            "caddy": netc("caddy", ["cases_proxy", "rota_proxy"], "caddy:2"),
            "cases": netc("cases", ["cases_proxy", "cases_egress"]),
            "rota": netc("rota", ["rota_proxy", "cases_egress"]),
            "egress-cases": netc("egress-cases", ["egress_out", "cases_egress"], "nginx:1"),
        },
        {
            "cases": {"internal_network_isolated": False},
            "rota": {"internal_network_isolated": False},
        },
    ),
    (
        "healthy estate: each app on its own proxy net, planka+db on planka_internal",
        {
            "caddy": netc("caddy", ["planka_proxy", "auth_proxy"], "caddy:2"),
            "planka": netc("planka", ["planka_proxy", "planka_internal"]),
            "planka-db": netc("planka-db", ["planka_internal"], "postgres:18-alpine"),
            "auth": netc("auth", ["auth_proxy"]),
        },
        {
            "planka": {"proxy_network_exclusive": True, "internal_network_isolated": True},
            "planka-db": {"proxy_network_exclusive": True, "internal_network_isolated": True},
            "auth": {"proxy_network_exclusive": True, "internal_network_isolated": True},
        },
    ),
    (
        # The bug this control exists for: the invite portal put on Planka's
        # internal network can forge Remote-* straight to the Planka app.
        "portal shares planka_internal with the planka app -> internal isolation fails",
        {
            "caddy": netc("caddy", ["planka_proxy", "invite_proxy"], "caddy:2"),
            "planka": netc("planka", ["planka_proxy", "planka_internal"]),
            "planka-db": netc("planka-db", ["planka_internal"], "postgres:18-alpine"),
            "invite": netc("invite", ["invite_proxy", "planka_internal"]),
        },
        {
            "planka": {"internal_network_isolated": False},
            "invite": {"internal_network_isolated": False},
            "planka-db": {"internal_network_isolated": False},
        },
    ),
    (
        # The fix: a dedicated db-only network. Portal reaches the db; no app
        # peer shares an internal network.
        "portal on a dedicated invite_db with only planka-db -> passes",
        {
            "caddy": netc("caddy", ["planka_proxy", "invite_proxy"], "caddy:2"),
            "planka": netc("planka", ["planka_proxy", "planka_internal"]),
            "planka-db": netc("planka-db", ["planka_internal", "invite_db"], "postgres:18-alpine"),
            "invite": netc("invite", ["invite_proxy", "invite_db"]),
        },
        {
            "planka": {"internal_network_isolated": True},
            "invite": {"internal_network_isolated": True},
        },
    ),
    (
        "two apps share a proxy network -> proxy exclusivity fails",
        {
            "caddy": netc("caddy", ["shared_proxy"], "caddy:2"),
            "a": netc("a", ["shared_proxy"]),
            "b": netc("b", ["shared_proxy"]),
        },
        {
            "a": {"proxy_network_exclusive": False},
            "b": {"proxy_network_exclusive": False},
        },
    ),
]


# The slice is what actually keeps a user-facing app resident; being asked for it
# and not getting it is the failure mode worth a test, since Docker's
# memswap_limit silently does nothing under the systemd cgroup driver.
WEB_CASES = [
    (
        "app under the no-swap slice passes",
        {"HostConfig": {"CgroupParent": "vps-noswap.slice"}},
        True,
    ),
    (
        "Caddy under the front child of the no-swap slice passes",
        {"HostConfig": {"CgroupParent": "vps-noswap-front.slice"}},
        True,
    ),
    (
        "a look-alike that is not a child of the no-swap slice fails",
        {"HostConfig": {"CgroupParent": "vps-noswapfront.slice"}},
        False,
    ),
    (
        "app with no cgroup parent fails",
        {"HostConfig": {}},
        False,
    ),
    (
        "app under some other slice fails",
        {"HostConfig": {"CgroupParent": "system.slice"}},
        False,
    ),
]


# A container with no cgroup_parent lands in system.slice beneath no collective
# cap; the control exists so that omission is a finding rather than a silent
# landing. Any of the docker role's tiers (children of vps.slice) satisfies it.
TIER_CASES = [
    ("no-swap tier", {"HostConfig": {"CgroupParent": "vps-noswap.slice"}}, True),
    ("batch tier", {"HostConfig": {"CgroupParent": "vps-batch.slice"}}, True),
    ("data tier", {"HostConfig": {"CgroupParent": "vps-data.slice"}}, True),
    ("front child of the no-swap tier", {"HostConfig": {"CgroupParent": "vps-noswap-front.slice"}}, True),
    ("the parent itself", {"HostConfig": {"CgroupParent": "vps.slice"}}, True),
    ("no cgroup parent -> system.slice", {"HostConfig": {}}, False),
    ("system.slice named explicitly", {"HostConfig": {"CgroupParent": "system.slice"}}, False),
    ("look-alike outside the vps hierarchy", {"HostConfig": {"CgroupParent": "vpsdata.slice"}}, False),
    ("a nested path, not a slice name", {"HostConfig": {"CgroupParent": "vps.slice/vps-data.slice"}}, False),
]


# The static mode: a `docker compose config --format json` document is turned
# into inspect-shaped records and the same controls decide. The hardened
# service is the section 5 block every app carries; each other service drops
# one thing, and the control that notices it must be the one that fails.
HARDENED = {
    "image": "ghcr.io/x/app:1@sha256:" + "0" * 64,
    "user": "10001:10001",
    "cap_drop": ["ALL"],
    "security_opt": ["no-new-privileges:true"],
    "read_only": True,
    "mem_limit": "268435456",
    "pids_limit": 64,
    "cgroup_parent": "vps-noswap.slice",
    "healthcheck": {"test": ["CMD", "true"], "interval": "30s"},
    "volumes": [{"type": "volume", "source": "app_data", "target": "/data"}],
    "networks": {"app_proxy": None},
}


def compose_cfg(**services):
    cfg = {"services": {"caddy": dict(HARDENED, image="caddy:2.11.7-alpine", user="65531:65531",
                                      cap_add=["NET_BIND_SERVICE"], networks={"app_proxy": None})}}
    cfg["services"].update(services)
    return cfg


def without(key, **override):
    svc = {k: v for k, v in HARDENED.items() if k != key}
    svc.update(override)
    return svc


# (name, compose service, control key, expected)
STATIC_CASES = [
    ("hardened service passes every runtime control", dict(HARDENED), None, True),
    ("no cap_drop", without("cap_drop"), "cap_drop_all", False),
    ("no security_opt", without("security_opt"), "no_new_privileges", False),
    ("no-new-privileges:false", without("security_opt", security_opt=["no-new-privileges:false"]), "no_new_privileges", False),
    ("no read_only", without("read_only"), "read_only", False),
    ("no mem_limit", without("mem_limit"), "mem_limit", False),
    ("mem_limit in the deploy block", without("mem_limit", deploy={"resources": {"limits": {"memory": "67108864"}}}), "mem_limit", True),
    ("mem_limit written as 256m", without("mem_limit", mem_limit="256m"), "mem_limit", True),
    ("no pids_limit", without("pids_limit"), "pids_limit", False),
    ("root user", without("user", user="0:0"), "non_root", False),
    ("no healthcheck", without("healthcheck"), "healthcheck", False),
    ("healthcheck disabled", without("healthcheck", healthcheck={"disable": True}), "healthcheck", False),
    ("string healthcheck test", without("healthcheck", healthcheck={"test": "curl -f localhost"}), "healthcheck", True),
    ("docker.sock bind", without("volumes", volumes=[{"type": "bind", "source": "/var/run/docker.sock", "target": "/var/run/docker.sock"}]), "no_sensitive_mounts", False),
    ("short-form docker.sock bind", without("volumes", volumes=["/var/run/docker.sock:/var/run/docker.sock:ro"]), "no_sensitive_mounts", False),
    ("privileged", without("read_only", read_only=True, privileged=True), "privileged", False),
    ("cap_add SYS_ADMIN", dict(HARDENED, cap_add=["SYS_ADMIN"]), "cap_add_minimal", False),
    ("host network", dict(HARDENED, network_mode="host"), "no_host_network", False),
    ("pid host", dict(HARDENED, pid="host"), "no_host_namespaces", False),
    ("seccomp unconfined", dict(HARDENED, security_opt=["no-new-privileges:true", "seccomp:unconfined"]), "confined", False),
    ("no cgroup_parent", without("cgroup_parent"), "memory_tier", False),
    ("batch tier on a proxy network", dict(HARDENED, cgroup_parent="vps-batch.slice"), "web_no_swap", False),
    ("db with a published port", dict(HARDENED, image="postgres:18", ports=[{"target": 5432, "published": "5432", "protocol": "tcp"}]), "db_no_published_ports", False),
    ("db on a proxy network", dict(HARDENED, image="postgres:18"), "db_off_proxy_network", False),
    ("db kept off the proxy network", dict(HARDENED, image="postgres:18", networks={"app_internal": None}), "db_off_proxy_network", True),
]


def static_results(svc):
    inspected = cch.inspected_from_compose(compose_cfg(app=svc), "ci")
    c = inspected["ci-app-1"]
    results = cch.evaluate(c)
    results.update(cch.evaluate_tier(c))
    results.update(cch.evaluate_web(c))
    proxy = set(cch.container_networks(inspected["ci-caddy-1"]))
    results.update(cch.evaluate_db(c, proxy))
    results.update(cch.network_controls(inspected)["ci-app-1"])
    return results


def main():
    fails = 0
    for name, svc, key, want in STATIC_CASES:
        results = static_results(svc)
        keys = [k for _, k in cch.CONTROLS + cch.TIER_CONTROLS + cch.WEB_CONTROLS] if key is None else [key]
        for k in keys:
            got = results[k]
            if got is not want:
                fails += 1
                print(f"[FAIL] static {name}: {k}={got} (want {want})")
            else:
                print(f"[OK] static {name}: {k}={got}")

    # Monitor's evidence: only the public folder, read-only, into the
    # monitor service; any other bind of the collector's tree is refused.
    pub = "/var/lib/backbar-monitor/public"
    evidence_cases = [
        ("monitor, public read-only (short form)", "monitor", [f"{pub}:/evidence:ro"], True),
        ("monitor, public read-only (long form)", "monitor",
         [{"type": "bind", "source": pub, "target": "/evidence", "read_only": True}], True),
        ("monitor, public read-only with a trailing slash", "monitor", [f"{pub}/:/evidence:ro"], True),
        ("monitor, public writable", "monitor", [f"{pub}:/evidence"], False),
        ("monitor, public with rw", "monitor", [f"{pub}:/evidence:rw"], False),
        ("monitor, the state folder", "monitor", ["/var/lib/backbar-monitor/state:/s:ro"], False),
        ("monitor, the whole tree", "monitor", ["/var/lib/backbar-monitor:/e:ro"], False),
        ("monitor, a path that climbs out of public", "monitor", [f"{pub}/../state:/e:ro"], False),
        ("monitor, the configuration", "monitor", ["/etc/backbar-monitor:/c:ro"], False),
        ("another app, public read-only", "app", [f"{pub}:/evidence:ro"], False),
        ("another app, unrelated subpath", "app", ["/srv/app-data:/data"], True),
    ]
    for name, svc_name, vols, want in evidence_cases:
        svc = without("volumes", volumes=vols)
        inspected = cch.inspected_from_compose(compose_cfg(**{svc_name: svc}), "ci")
        got = cch.evaluate(inspected[f"ci-{svc_name}-1"])["no_sensitive_mounts"]
        if got is not want:
            fails += 1
            print(f"[FAIL] evidence {name}: no_sensitive_mounts={got} (want {want})")
        else:
            print(f"[OK] evidence {name}: no_sensitive_mounts={got}")
    # The same rule on a running container's inspect record.
    for name, c, want in [
        ("running monitor, public read-only", dict(mk(mounts=[{"Type": "bind", "Source": pub, "RW": False}]),
                                                   Config={"Labels": {"com.docker.compose.service": "monitor"}}), True),
        ("running monitor, public writable", dict(mk(mounts=[{"Type": "bind", "Source": pub, "RW": True}]),
                                                  Config={"Labels": {"com.docker.compose.service": "monitor"}}), False),
        ("running caddy, public read-only bind", dict(mk(binds=[f"{pub}:/e:ro"]),
                                                      Config={"Labels": {"com.docker.compose.service": "caddy"}}), False),
    ]:
        got = cch.evaluate(c)["no_sensitive_mounts"]
        if got is not want:
            fails += 1
            print(f"[FAIL] evidence {name}: no_sensitive_mounts={got} (want {want})")
        else:
            print(f"[OK] evidence {name}: no_sensitive_mounts={got}")

    # The exceptions register names containers as Compose does.
    named = cch.inspected_from_compose(compose_cfg(app=dict(HARDENED, container_name="my-app")), "ci")
    if set(named) != {"ci-caddy-1", "my-app"}:
        fails += 1
        print(f"[FAIL] static naming: {sorted(named)}")
    else:
        print("[OK] static naming: <project>-<service>-1, or the container_name")
    # An enforced app's container must join internal networks alone.
    enforced = {"Config": {"Labels": {"vps-scaffold.egress": "enforced"}}, "HostConfig": {"NetworkMode": "deploy_notes_proxy"},
                "NetworkSettings": {"Networks": {"deploy_notes_proxy": {}, "deploy_backend": {}}}}
    cases = [
        ("all internal", {"deploy_notes_proxy": True, "deploy_backend": True}, None, True),
        ("one network not internal", {"deploy_notes_proxy": True, "deploy_backend": False}, None, False),
        ("a network not inspected", {"deploy_notes_proxy": True}, None, False),
        ("network_mode service:caddy", {}, "service:caddy", False),
        ("network_mode container:x", {}, "container:x", False),
        ("network_mode host", {}, "host", False),
        ("network_mode none", {}, "none", True),
    ]
    for label, internal, mode, want in cases:
        c = copy.deepcopy(enforced)
        if mode:
            c["HostConfig"]["NetworkMode"] = mode
            c["NetworkSettings"]["Networks"] = {}
        got = cch.egress_internal(c, internal)
        if got != want:
            fails += 1
            print(f"[FAIL] egress_internal: {label}: {got} (want {want})")
        else:
            print(f"[OK] egress_internal: {label}")

    # Each volume of an app with a uid of its own is mounted by that app alone.
    def vc(app, vols):
        labels = {"vps-scaffold.app": app} if app else {}
        return {"Config": {"Labels": labels}, "Mounts": [{"Type": "volume", "Name": v} for v in vols]}
    for label, inspected, name, want in [
        ("an app and its init share its volume", {"a": vc("alpha", ["alpha_data"]), "a-init": vc("alpha", ["alpha_data"])}, "a", True),
        ("another app mounts it", {"a": vc("alpha", ["alpha_data"]), "b": vc("beta", ["alpha_data"])}, "a", False),
        ("an unlabelled container mounts it", {"a": vc("alpha", ["alpha_data"]), "x": vc(None, ["alpha_data"])}, "a", False),
        ("separate volumes", {"a": vc("alpha", ["alpha_data"]), "b": vc("beta", ["beta_data"])}, "a", True),
    ]:
        got = cch.volume_controls(inspected)[name]["volume_single_app"]
        if got != want:
            fails += 1
            print(f"[FAIL] volume_single_app: {label}: {got} (want {want})")
        else:
            print(f"[OK] volume_single_app: {label}")

    # An init container is recognised by the shape the renderers write, and
    # never by its label alone.
    def ic(**over):
        c = {"Config": {"User": "0:0", "Labels": {"vps-scaffold.audit": "init-volume-owner"}, "Image": "busybox"},
             "HostConfig": {"NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                            "CapAdd": ["CHOWN", "DAC_OVERRIDE"], "SecurityOpt": ["no-new-privileges:true"]},
             "Mounts": [{"Type": "volume", "Name": "v"}]}
        for k, v in over.items():
            if "__" in k:
                sect, key = k.split("__")
                c[sect][key] = v
            else:
                c[k] = v
        return c
    for label, c, want in [
        ("the scaffold's init shape", ic(), True),
        ("the label alone, on a bridge network", ic(HostConfig__NetworkMode="bridge"), False),
        ("the label with a further capability", ic(HostConfig__CapAdd=["CHOWN", "DAC_OVERRIDE", "SYS_ADMIN"]), False),
        ("the label with a bind mount", ic(Mounts=[{"Type": "bind", "Source": "/etc"}]), False),
        ("the label on a writable root", ic(HostConfig__ReadonlyRootfs=False), False),
        ("the label with no mounts", ic(Mounts=[]), False),
    ]:
        got = cch.is_scaffold_init(c)
        if got != want:
            fails += 1
            print(f"[FAIL] is_scaffold_init: {label}: {got} (want {want})")
        else:
            print(f"[OK] is_scaffold_init: {label}")
    # Review 2026-12-07, R3: a container's uid and app label agree with app-uids.tsv.
    uids = {60578: "alpha", 60579: "beta"}
    def uc(user, app=None, init=False):
        labels = {"vps-scaffold.app": app} if app else {}
        if init:
            labels["vps-scaffold.audit"] = "init-volume-owner"
        return {"Config": {"User": user, "Labels": labels}, "HostConfig": {"NetworkMode": "none" if init else "x"}}
    for label, c, want in [
        ("an app as its own uid, labelled", uc("60578:60578", "alpha"), True),
        ("another app's uid with its label", uc("60579:60579", "beta"), True),
        ("another app's uid, under its own label", uc("60579:60579", "alpha"), False),
        ("another app's uid, with no label", uc("60579:60579"), False),
        ("another app's label, as an unlisted uid", uc("65532:65532", "beta"), False),
        ("an unlisted app, unlabelled", uc("10011:10011"), True),
        ("an app's init, as root with its label", uc("0:0", "beta", init=True), True),
        ("an init labelled for an app with no uid", uc("0:0", "gamma", init=True), False),
    ]:
        got = cch.uid_matches_app(c, uids)
        if got != want:
            fails += 1
            print(f"[FAIL] uid_matches_app: {label}: {got} (want {want})")
        else:
            print(f"[OK] uid_matches_app: {label}")
    # With app-users.yml, a service that copies another app's uid and label
    # is still refused (the re-review's live case).
    moved = {"alpha": "alpha", "beta": "beta", "beta-uid-init": "beta"}
    def svc(c, name):
        c["Config"]["Labels"]["com.docker.compose.service"] = name
        return c
    for label, c, want in [
        ("the moved service", svc(uc("60579:60579", "beta"), "beta"), True),
        ("its init", svc(uc("0:0", "beta", init=True), "beta-uid-init"), True),
        ("a copy of uid and label", svc(uc("60579:60579", "beta"), "alpha-x"), False),
        ("a copy of the uid alone", svc(uc("60579:60579"), "alpha-x"), False),
        ("an unlisted app", svc(uc("10011:10011"), "ntfy"), True),
    ]:
        got = cch.uid_matches_app(c, uids, moved)
        if got != want:
            fails += 1
            print(f"[FAIL] uid_matches_app with app-users.yml: {label}: {got} (want {want})")
        else:
            print(f"[OK] uid_matches_app with app-users.yml: {label}")

    # The gateway's members network is not a peer app on the app's internal network.
    members = cch.inspected_from_compose(compose_cfg(
        app=dict(HARDENED, networks={"app_proxy": None, "app_members": None}),
        auth=dict(HARDENED, networks={"auth_proxy": None, "app_members": {"aliases": ["auth-members"]}}),
    ), "ci")
    members["ci-caddy-1"]["NetworkSettings"]["Networks"]["auth_proxy"] = {}
    isolated = cch.network_controls(members)["ci-app-1"]["internal_network_isolated"]
    if isolated is not True:
        fails += 1
        print("[FAIL] static members network: the gateway counted as a peer app")
    else:
        print("[OK] static members network: the gateway is not a peer app")
    # A second gateway (apps/auth-<name>) is not a peer app on its own apps'
    # members networks either; an ordinary app there still is.
    second = cch.inspected_from_compose(compose_cfg(
        app=dict(HARDENED, networks={"app_proxy": None, "app_members": None}),
        **{"auth-quizbot": dict(HARDENED, networks={"auth-quizbot_proxy": None, "app_members": {"aliases": ["auth-members"]}})},
    ), "ci")
    second["ci-caddy-1"]["NetworkSettings"]["Networks"]["auth-quizbot_proxy"] = {}
    peer = cch.inspected_from_compose(compose_cfg(
        app=dict(HARDENED, networks={"app_proxy": None, "app_members": None}),
        other=dict(HARDENED, networks={"other_proxy": None, "app_members": None}),
    ), "ci")
    if cch.network_controls(second)["ci-app-1"]["internal_network_isolated"] is not True:
        fails += 1
        print("[FAIL] static members network: a second gateway counted as a peer app")
    elif cch.network_controls(peer)["ci-app-1"]["internal_network_isolated"] is True:
        fails += 1
        print("[FAIL] static members network: an ordinary app on the members network was not counted")
    else:
        print("[OK] static members network: a second gateway is not a peer app; an ordinary app is")

    for name, container, key, want in CASES:
        got = cch.evaluate(container)[key]
        if got is not want:
            fails += 1
            print(f"[FAIL] {name}: {key}={got} (want {want})")
        else:
            print(f"[OK] {name}: {key}={got}")

    total = len(CASES) + 3
    for name, _, key, _ in STATIC_CASES:
        total += len(cch.CONTROLS + cch.TIER_CONTROLS + cch.WEB_CONTROLS) if key is None else 1
    for name, container, want in WEB_CASES:
        total += 1
        got = cch.evaluate_web(container)["web_no_swap"]
        if got is not want:
            fails += 1
            print(f"[FAIL] {name}: web_no_swap={got} (want {want})")
        else:
            print(f"[OK] {name}: web_no_swap={got}")

    for name, container, want in TIER_CASES:
        total += 1
        got = cch.evaluate_tier(container)["memory_tier"]
        if got is not want:
            fails += 1
            print(f"[FAIL] {name}: memory_tier={got} (want {want})")
        else:
            print(f"[OK] {name}: memory_tier={got}")

    for name, inspected, expected in NET_CASES:
        got = cch.network_controls(inspected)
        for cname, keys in expected.items():
            for key, want in keys.items():
                total += 1
                actual = got.get(cname, {}).get(key)
                if actual is not want:
                    fails += 1
                    print(f"[FAIL] {name}: {cname}.{key}={actual} (want {want})")
                else:
                    print(f"[OK] {name}: {cname}.{key}={actual}")

    # start_period advice: (name, healthcheck, advice expected)
    sp_cases = [
        ("no healthcheck: no advice (the healthcheck control reports it)", {}, False),
        ("no start_period", {"Test": ["CMD", "true"]}, True),
        ("compose 30s", {"Test": ["CMD", "true"], "StartPeriod": "30s"}, True),
        ("compose 1m", {"Test": ["CMD", "true"], "StartPeriod": "1m0s"}, False),
        ("compose 3m", {"Test": ["CMD", "true"], "StartPeriod": "3m"}, False),
        ("inspect 120 s in ns", {"Test": ["CMD", "true"], "StartPeriod": 120 * 10**9}, False),
        ("inspect 10 s in ns", {"Test": ["CMD", "true"], "StartPeriod": 10 * 10**9}, True),
        ("disabled healthcheck", {"Test": ["NONE"]}, False),
    ]
    for name, hc, want in sp_cases:
        total += 1
        got = cch.start_period_advice({"Config": {"Healthcheck": hc}}) is not None
        if got is not want:
            fails += 1
            print(f"[FAIL] start_period {name}: advice={got} (want {want})")
        else:
            print(f"[OK] start_period {name}: advice={got}")

    # The compose-config synthesis carries start_period through to the advice.
    synth = cch.inspected_from_compose({"services": {"web": {
        "image": "x", "healthcheck": {"test": ["CMD", "true"], "start_period": "2m0s"}}}}, "p")
    total += 1
    if cch.start_period_advice(synth["p-web-1"]) is not None:
        fails += 1
        print("[FAIL] compose synthesis: start_period 2m0s should give no advice")
    else:
        print("[OK] compose synthesis: start_period reaches the advice")

    # A backbar.yaml copy's granted relax (A5). The gate accepts root and a
    # capability from the seven only where the label, the release's
    # backbar-decisions.yaml and the pinned image agree; anything else, or
    # the same container without --release, is still refused.
    import tempfile
    pin = "mongo:8.0@sha256:" + "1" * 64
    with tempfile.TemporaryDirectory() as rel:
        os.makedirs(os.path.join(rel, "apps", "cat"))
        dec = os.path.join(rel, "apps", "cat", "backbar-decisions.yaml")
        # A copy: its backbar.yaml, and the compose file that defines cat--db.
        with open(os.path.join(rel, "apps", "cat", "backbar.yaml"), "w") as fh:
            fh.write("backbar: 1\n")
        with open(os.path.join(rel, "apps", "cat", "docker-compose.yml"), "w") as fh:
            fh.write("services:\n  cat:\n    image: x\n\n  cat--db:\n    image: y\n")

        def grant(relax):
            with open(dec, "w") as fh:
                fh.write(f"backbar-decisions: 1\nimage: x\nservices: {{ db: \"{pin}\" }}\n"
                         f"grants:\n  relax: [{{ service: db, relax: {relax}, why: x }}]\n")

        def svc(label="CHOWN KILL root", caps=("CHOWN", "KILL"), user="0:0", image=pin, name="cat--db"):
            body = {"image": image, "user": user, "cap_drop": ["ALL"], "cap_add": list(caps),
                    "security_opt": ["no-new-privileges:true"], "read_only": True,
                    "healthcheck": {"test": ["CMD", "true"]}}
            if label is not None:
                body["labels"] = {"vps-scaffold.relax": label}
            return cch.inspected_from_compose({"services": {name: body}}, "deploy")[f"deploy-{name}-1"]

        def privileged_ok(c):
            r = cch.evaluate(c)
            return r["non_root"] and r["cap_add_minimal"]

        cases = [
            ("granted root, CHOWN and KILL", "[root, { capabilities: [CHOWN, KILL] }]", svc(), True, True),
            ("the same without --release", "[root, { capabilities: [CHOWN, KILL] }]", svc(), False, False),
            ("no label", "[root, { capabilities: [CHOWN, KILL] }]", svc(label=None), True, False),
            ("a label wider than the grant", "[root, { capabilities: [CHOWN] }]", svc(), True, False),
            ("a capability the label and grant omit", "[root, { capabilities: [CHOWN, KILL] }]",
             svc(caps=("CHOWN", "KILL", "FSETID")), True, False),
            ("a capability outside the seven", "[root, { capabilities: [CHOWN, KILL] }]",
             svc(caps=("CHOWN", "KILL", "NET_RAW")), True, False),
            ("another image than the pin", "[root, { capabilities: [CHOWN, KILL] }]",
             svc(image="mongo:7.0@sha256:" + "2" * 64), True, False),
            ("no grant for the service", "[]", svc(), True, False),
            ("root without its grant", "[{ capabilities: [CHOWN, KILL] }]", svc(label="CHOWN KILL"), True, False),
            ("a service that is not a copy's", "[root, { capabilities: [CHOWN, KILL] }]", svc(name="db"), True, False),
        ]
        for label, relax, c, release, want in cases:
            grant(relax)
            cch.RELEASE[:] = [rel] if release else []
            got = privileged_ok(c)
            total += 1
            if got != want:
                fails += 1
                print(f"[FAIL] granted relax: {label}: {got} (want {want})")
            else:
                print(f"[OK] granted relax: {label}")
        grant("[writable_root, no_health]")
        cch.RELEASE[:] = [rel]
        c = svc(label="no_health writable_root", caps=(), user="65532:65532")
        c["HostConfig"]["ReadonlyRootfs"] = False
        c["Config"]["Healthcheck"] = {"Test": []}
        r = cch.evaluate(c)
        total += 1
        if not (r["read_only"] and r["healthcheck"]):
            fails += 1
            print("[FAIL] granted relax: writable_root and no_health")
        else:
            print("[OK] granted relax: writable_root and no_health")
        cch.RELEASE[:] = []
        r = cch.evaluate(c)
        total += 1
        if r["read_only"] or r["healthcheck"]:
            fails += 1
            print("[FAIL] granted relax: writable_root and no_health count without --release")
        else:
            print("[OK] granted relax: writable_root and no_health count only with --release")

    print(f"\n{total - fails}/{total} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
