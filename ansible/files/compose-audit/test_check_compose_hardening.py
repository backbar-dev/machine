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
from pathlib import Path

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
    ("a setting the check does not know", dict(HARDENED, a_later_setting=False), "settings_known", False),
    ("known settings", dict(HARDENED, logging={"driver": "local"}, privileged=False), "settings_known", True),
    ("a logging driver the check does not know", dict(HARDENED, logging={"driver": "other"}), "settings_known", False),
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
    for name, svc, key, expected in STATIC_CASES:
        results = static_results(svc)
        keys = [k for _, k in cch.CONTROLS + cch.TIER_CONTROLS + cch.WEB_CONTROLS] if key is None else [key]
        for k in keys:
            got = results[k]
            # A file alone has no processes, and without --release no copies.
            if key is None and k in ("binds_in_release", "granted_no_binds", "copy_compose_allowed", "processes_confined"):
                want = None
            else:
                want = expected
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
    if set(named) != {"ci-caddy-1", "ci-app-1"}:
        fails += 1
        print(f"[FAIL] static naming: {sorted(named)}")
    else:
        print("[OK] static naming: <project>-<service>-1, whatever the service calls its container")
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
    # A container's uid and app label agree with app-uids.tsv.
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

    # A user name says nothing about the uid: only the running process does.
    old_real, by_name = cch.real_uid, []
    def running(uid, c):
        cch.real_uid = lambda _: uid
        return c
    def compose(c):
        return dict(c, _compose={})
    for label, uid, c, want in [
        ("a name, on a stopped container", None, uc("node"), None),
        ("a name that runs as an unlisted uid", "1001", uc("node"), True),
        ("a name that runs as an app's uid", "60579", uc("node"), False),
        ("a name with an app's label, on a stopped container", None, uc("node", "beta"), False),
        ("a name with an app's label, as the app's uid", "60579", uc("node", "beta"), False),
        ("a name in a compose file", None, compose(uc("node")), None),
        ("a name with an app's label in a compose file", None, compose(uc("node", "beta")), False),
        ("no user in a compose file", None, compose(uc("")), None),
        ("no user on a container, which is root", None, uc(""), True),
        ("an init as a name nobody can look up", None, uc("node", "beta", init=True), None),
        ("an init as root by name", None, uc("root", "beta", init=True), True),
    ]:
        by_name.append((f"uid_matches_app: {label}", cch.uid_matches_app(running(uid, c), uids), want))
    for uid, name, want in [("60579", "alpha-x", False), (None, "alpha-x", None), ("60579", "beta", False)]:
        got = cch.uid_matches_app(running(uid, svc(uc("node"), name)), uids, {"beta": "beta"})
        by_name.append((f"uid_matches_app with app-users.yml: a name as {uid} in {name}", got, want))
    for label, uid, user, granted, want in [
        ("a name nobody can look up", None, "node", (), None),
        ("a name that runs as root", "0", "node", (), False),
        ("a name that runs as an ordinary uid", "1001", "node:node", (), True),
        ("a number whose process runs as root", "0", "10001", (), False),
        ("a number, on a stopped container", None, "10001:10001", (), True),
        ("root, on a stopped container", None, "root", (), False),
        ("a name that runs as root, where root is allowed", "0", "node", ("root",), True),
    ]:
        by_name.append((f"user_ok: {label}", cch.user_ok(user, granted, running(uid, {})), want))
    # Docker reads a sign and leading zeros in a number, so only plain numbers
    # and names pass, in a compose file and on a stopped container alike.
    running(None, {})
    for user, plain in [
        ("", True), ("0", True), ("0:0", True), ("1000", True), ("65532:65532", True), ("node", True), ("root:root", True),
        ("nonroot:nonroot", True), ("www-data", True), ("_apt:nogroup", True), ("1000:staff", True), ("app.v2", True),
        ("00", False), ("+0", False), ("-0", False), ("-1", False), (" 0", False), ("0 ", False), ("0x0", False), ("0o0", False),
        ("01000", False), ("+1000", False), ("00:0", False), ("1000:00", False), ("1000:+0", False), ("1000:", False),
        (":1000", False), (":", False), ("1000:1000:0", False), ("\u0660", False), ("\u00b2", False), ("1000\n", False), (" node", False),
    ]:
        by_name.append((f"the spelling of user {user!r}", cch.user_spelt_plainly(user), plain))
        if not plain:
            by_name.append((f"user_ok: {user!r}", cch.user_ok(user, (), {}), False))
            by_name.append((f"user_ok: {user!r}, where root is allowed", cch.user_ok(user, ("root",), {}), False))
            by_name.append((f"uid_matches_app: {user!r}", cch.uid_matches_app(uc(user), uids), False))
        said = [s for s, _ in cch.settings_refusals(dict(uc(user), _compose={"user": user}), {"no_sensitive_mounts": True})]
        by_name.append((f"the setting user: {user!r}", all("must be plain numbers or names" in s for s in said) and len(said) == (not plain), True))
    old_argv, sys.argv = sys.argv, ["x", "--forbid-uid", "01000", "--compose-config", "/nonexistent"]
    old_err, sys.stderr = sys.stderr, __import__("io").StringIO()
    try:
        cch.main()
        code = 0
    except SystemExit as e:
        code = e.code
    except OSError:
        code = "read the file"
    said = sys.stderr.getvalue()
    sys.argv, sys.stderr = old_argv, old_err
    by_name.append(("a reserved uid that is not a plain number stops the check", code == 2 and "plain number" in said, True))
    # --images: a compose file's user name is looked up in the image.
    asked, there = [], {"zero": 0, "app": 1500, "deploy": 1000}
    class Lib:
        NO_PLAIN_UID = "the image does not say"
        @staticmethod
        def passwd_uid(image, name):
            asked.append((image, name))
            if name == "slow":
                return None, "Docker did not answer in time"
            return there.get(name), "" if name in there else Lib.NO_PLAIN_UID
    old_lib, cch._backbarlib = cch._backbarlib, lambda: Lib
    def looked_up(user, granted=(), images=True, forbid=(), server=True, **more):
        cch.LOOK_UP[:] = [True] if images else []
        cch.NOT_THE_SERVER[:] = [] if server else [True]
        cch.NAMED_UIDS.clear()
        cch.FORBIDDEN_UIDS.update(forbid)
        c = {"Config": {"Image": "x:1", "User": user}, "_compose": {}, **more}
        got = cch.user_ok(user, granted, c)
        cch.FORBIDDEN_UIDS.clear()
        cch.LOOK_UP.clear()
        cch.NOT_THE_SERVER.clear()
        return got, c.get("_user_note", "")
    for label, got, want in [
        ("a name for root", looked_up("zero")[0], False),
        ("a name for root, with a group", looked_up("zero:1000")[0], False),
        ("a name for root, where root is allowed", looked_up("zero", ("root",))[0], True),
        ("a name for an ordinary uid", looked_up("app")[0], True),
        ("a name for a reserved uid", looked_up("deploy", forbid=["1000"])[0], False),
        ("a name the image does not have", looked_up("ghost")[0], False),
        ("a name for root, without --images", looked_up("zero", images=False)[0], None),
        ("a look-up that Docker did not answer", looked_up("slow")[0], False),
        ("a look-up that Docker did not answer, away from the server", looked_up("slow", server=False)[0], None),
        ("its note says why", "Docker did not answer in time" in looked_up("slow", server=False)[1], True),
        ("a name for root, away from the server", looked_up("zero", server=False)[0], False),
        ("a name the image does not have, away from the server", looked_up("ghost", server=False)[0], False),
        ("the note for root", looked_up("zero")[1], 'its user "zero" stands for root in the image'),
        ("the note for a missing name", "could not be looked up" in looked_up("ghost")[1], True),
    ]:
        by_name.append((f"--images: {label}", got if isinstance(got, bool) or got is None else got == want,
                        want if isinstance(want, bool) or want is None else True))
    # No user: in the file, so the image decides, if it is here.
    old_docker = cch.docker
    def by_image(user, server=True):
        def inspect(_):
            if user is None:
                raise OSError
            return __import__("json").dumps([{"Config": {"User": user}}])
        cch.docker = inspect
        cch.NOT_THE_SERVER[:] = [] if server else [True]
        cch.NAMED_UIDS.clear()
        cch.LOOK_UP[:] = [True]
        c = {"Name": "/x", "Config": {"Image": "x:1"}, "HostConfig": {}, "State": {}, "_compose": {}}
        got = cch.evaluate(c)["non_root"], c.get("_user_note", "")
        cch.LOOK_UP.clear(), cch.NOT_THE_SERVER.clear()
        cch.docker = old_docker
        return got
    for label, got, want, note in [
        ("an absent image", by_image(None), False, "not on this computer"),
        ("an absent image, away from the server", by_image(None, server=False), None, "The server looks it up"),
        ("an image with no user", by_image(""), False, "the image runs as root"),
        ("an image whose name stands for root", by_image("zero"), False, "stands for root"),
        ("an image with an ordinary name", by_image("app"), True, ""),
    ]:
        by_name += [(f"no user: {label}", got[0], want),
                    (f"no user: the note for {label}", note in got[1] and (bool(note) or not got[1]), True)]
    asked.clear()
    for user in ("10001:10001", "0", "root", ""):
        looked_up(user)
    looked_up("zero", ("root",))
    by_name.append(("--images: a number, root and a service with the grant are not looked up", asked == [], True))
    cch._backbarlib = old_lib
    cch.real_uid = old_real
    for label, got, want in by_name:
        if got is want:
            print(f"[OK] {label}")
        else:
            fails += 1
            print(f"[FAIL] {label}: {got} (want {want})")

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

    total = len(CASES) + 3 + len(by_name)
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
        # A copy: its backbar.yaml, which declares db, and the compose file
        # that defines cat--db.
        with open(os.path.join(rel, "apps", "cat", "backbar.yaml"), "w") as fh:
            fh.write("backbar: 1\nservices:\n  - { name: db, image: mongo:8.0 }\n")
        with open(os.path.join(rel, "apps", "cat", "docker-compose.yml"), "w") as fh:
            fh.write("services:\n  cat:\n    image: x\n\n  cat--db:\n    image: y\n")

        def grant(relax):
            # relax is revision 16's grant less its service and why, such as
            # "relax: [root], capabilities: [KILL]".
            with open(dec, "w") as fh:
                fh.write(f"backbar-decisions: 1\nimage: x\nservices: {{ db: \"{pin}\" }}\n"
                         + (f"grants:\n  relax: [{{ service: db, {relax}, why: x }}]\n" if relax else ""))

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

        both = "relax: [root], capabilities: [CHOWN, KILL]"
        cases = [
            ("granted root, CHOWN and KILL", both, svc(), True, True),
            ("the same without --release", both, svc(), False, False),
            ("no label", both, svc(label=None), True, False),
            ("a label wider than the grant", "relax: [root], capabilities: [CHOWN]", svc(), True, False),
            ("a capability the label and grant omit", both, svc(caps=("CHOWN", "KILL", "FSETID")), True, False),
            ("a capability outside the seven", both, svc(caps=("CHOWN", "KILL", "NET_RAW")), True, False),
            ("another image than the pin", both, svc(image="mongo:7.0@sha256:" + "2" * 64), True, False),
            ("no grant for the service", "", svc(), True, False),
            ("capabilities without root", "relax: [writable_root], capabilities: [CHOWN, KILL]",
             svc(label="CHOWN KILL writable_root"), True, False),
            ("revision 15's form of the grant", "relax: [root, { capabilities: [CHOWN, KILL] }]", svc(), True, False),
            ("a service that is not a copy's", both, svc(name="db"), True, False),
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
        # A service whose backbar.yaml declares no health command gets none
        # from Machine, with no grant (A5); one that declares a command, or a
        # postgres image, must carry its check.
        grant("relax: [writable_root]")
        decl = os.path.join(rel, "apps", "cat", "backbar.yaml")
        for label, text, release, want in [
            ("declared without health", "  - { name: db, image: mongo:8.0 }\n", True, True),
            ("declared without health, without --release", "  - { name: db, image: mongo:8.0 }\n", False, False),
            ("declared with a health command", "  - { name: db, image: mongo:8.0, health: { command: [CMD, x] } }\n",
             True, False),
            ("a postgres image, which Machine checks", "  - { name: db, image: postgres:17 }\n", True, False),
        ]:
            with open(decl, "w") as fh:
                fh.write("backbar: 1\nservices:\n" + text)
            cch.RELEASE[:] = [rel] if release else []
            c = svc(label="writable_root", caps=(), user="65532:65532")
            c["HostConfig"]["ReadonlyRootfs"] = False
            c["Config"]["Healthcheck"] = {"Test": []}
            r = cch.evaluate(c)
            total += 1
            if r["healthcheck"] != want or r["read_only"] != release:
                fails += 1
                print(f"[FAIL] no health check: {label}: {r['healthcheck']} (want {want})")
            else:
                print(f"[OK] no health check: {label}")
        with open(decl, "w") as fh:
            fh.write("backbar: 1\nservices:\n  - { name: db, image: mongo:8.0 }\n")
        cch.RELEASE[:] = []

    # Root's checker allows a copy's container only what Machine's renderer
    # writes, and refuses for every container a
    # profile of its own, another container's namespaces and an OOM exemption
    # beyond the gateway's.
    with tempfile.TemporaryDirectory() as rel:
        os.makedirs(os.path.join(rel, "apps", "cat"))
        with open(os.path.join(rel, "apps", "cat", "backbar.yaml"), "w") as fh:
            fh.write("backbar: 1\n")
        envf = os.path.join(rel, "apps", "cat", "cat--db.environment")
        open(envf, "w").close()

        def copy_cfg(name="cat--db", vols=None, others=None, nets=None, **over):
            body = {"image": pin, "restart": "unless-stopped", "user": "65532:65532", "cap_drop": ["ALL"],
                    "security_opt": ["no-new-privileges:true"], "read_only": True,
                    "cgroup_parent": "vps-noswap.slice", "mem_limit": "268435456", "pids_limit": 128,
                    "tmpfs": ["/tmp:size=64m"], "command": None, "entrypoint": None,
                    "env_file": [{"path": envf, "format": "raw"}],
                    "environment": {"TZ": "UTC"},
                    "volumes": [{"type": "volume", "source": "cat_db_data", "target": "/data", "volume": {"nocopy": True}}],
                    "networks": {"cat_private": {"aliases": ["db"]}},
                    "healthcheck": {"test": ["CMD", "true"], "interval": "30s", "timeout": "5s", "retries": 3,
                                    "start_period": "2m0s"},
                    "labels": {"vps-scaffold.egress": "enforced"}}
            for k, v in over.items():
                if v is None:
                    body.pop(k, None)
                else:
                    body[k] = v
            cfg = {"services": {name: body, **(others or {})},
                   "volumes": vols if vols is not None else {"cat_db_data": {"name": "deploy_cat_db_data"},
                                                             "victim_data": {"name": "deploy_victim_data"}},
                   "networks": {"cat_private": {"internal": True},
                                "cat_egress": {"ipam": {"config": [{"subnet": "10.231.0.0/28"}]}},
                                **(nets or {})}}
            return cch.inspected_from_compose(cfg, "deploy")[f"deploy-{name}-1"]

        steal = [{"type": "volume", "source": "victim_data", "target": "/steal"}]
        bindvol = {"cat_db_data": {"name": "deploy_cat_db_data",
                                   "driver_opts": {"type": "none", "o": "bind", "device": "/"}}}
        copy_cases = [
            ("Machine's own output", copy_cfg(), True),
            ("the web service", copy_cfg(name="cat"), True),
            ("the egress proxy's host entry", copy_cfg(extra_hosts=["api.example.org=10.231.0.2"]), True),
            ("another app's volume (N1)", copy_cfg(volumes=steal), False),
            ("Caddy's data volume", copy_cfg(volumes=[{"type": "volume", "source": "caddy_data", "target": "/x"}]), False),
            ("a volume with bind driver_opts (round 17)", copy_cfg(vols=bindvol), False),
            ("an external volume", copy_cfg(vols={"cat_db_data": {"name": "deploy_cat_db_data", "external": True}}), False),
            ("a volume named for another", copy_cfg(vols={"cat_db_data": {"name": "deploy_victim_data"}}), False),
            ("a bind mount", copy_cfg(volumes=[{"type": "bind", "source": rel, "target": "/x"}]), False),
            ("ports", copy_cfg(ports=[{"target": 80, "published": "8080"}]), False),
            ("pid: service:x (round 17)", copy_cfg(pid="service:caddy"), False),
            ("ipc: service:x (round 17)", copy_cfg(ipc="service:caddy"), False),
            ("cgroup: host (round 17)", copy_cfg(cgroup="host"), False),
            ("userns_mode: host (round 17)", copy_cfg(userns_mode="host"), False),
            ("a negative oom_score_adj (round 17)", copy_cfg(oom_score_adj=-100), False),
            ("cgroup_parent outside the tier slices", copy_cfg(cgroup_parent="-.slice"), False),
            ("a seccomp profile of its own (N2)", copy_cfg(security_opt=["no-new-privileges:true", "seccomp=/x.json"]), False),
            ("an env_file outside the copy", copy_cfg(env_file=[{"path": "/etc/vps-scaffold/deploy-key"}]), False),
            ("a network of another app", copy_cfg(networks={"victim_proxy": None}), False),
            ("a fixed address", copy_cfg(networks={"cat_private": {"ipv4_address": "10.0.0.2"}}), False),
            ("extra_hosts to the host", copy_cfg(extra_hosts=["x=host-gateway"]), False),
            ("a label of its own", copy_cfg(labels={"traefik.enable": "true"}), False),
            ("a shm_size", copy_cfg(shm_size="1g"), False),
            ("a uid with a leading zero", copy_cfg(user="065532:65532"), False),
            ("a gid with a leading zero", copy_cfg(user="65532:065532"), False),
        ]
        # The raw renderer writes only internal. Compose resolves the name
        # and may add an empty ipam map. Neither form permits a custom network.
        for label, net, want in [
            ("resolved", {"internal": True, "name": "deploy_cat_private", "ipam": {}}, True),
            ("explicit bridge", {"internal": True, "driver": "bridge"}, True),
            ("missing", None, False),
            ("no isolation", {}, False),
            ("internal off", {"internal": False}, False),
            ("non-boolean", {"internal": 1}, False),
            ("macvlan", {"internal": True, "driver": "macvlan"}, False),
            ("driver options", {"internal": True, "driver_opts": {"parent": "eth0"}}, False),
            ("custom subnet", {"internal": True, "ipam": {"config": [{"subnet": "10.1.0.0/16"}]}}, False),
            ("external", {"internal": True, "external": True}, False),
            ("cross-project name", {"internal": True, "name": "other_cat_private"}, False),
            ("another copy", {"internal": True, "name": "deploy_fox_private"}, False),
            ("attachable", {"internal": True, "attachable": True}, False),
        ]:
            copy_cases.append(("private network " + label, copy_cfg(nets={"cat_private": net}), want))
        # The copy's own compose file defines only its own containers.
        with open(os.path.join(rel, "apps", "cat", "docker-compose.yml"), "w") as fh:
            fh.write("services:\n  cat:\n    image: x\n  cat--db:\n    image: y\nvolumes:\n  cat_db_data: {}\n")
        cch.RELEASE[:] = [rel]
        for label, c, want in copy_cases:
            got = cch.evaluate(c)["copy_compose_allowed"]
            total += 1
            if got != want:
                fails += 1
                print(f"[FAIL] copy allow-list: {label}: {got} (want {want}) {c.get('_copy_refusal', '')}")
            else:
                print(f"[OK] copy allow-list: {label}")
        # init: true, the data tier and the members network, in exactly the
        # form render-backbar-compose.py and render-caddy-routes.sh write
        # them, and only where backbar.yaml and the owner's decisions ask for
        # them (A5, A7, A10.5). Every near miss is refused.
        cat = os.path.join(rel, "apps", "cat")
        decl_file, dec_file, snip_file = (os.path.join(cat, f) for f in
                                          ("backbar.yaml", "backbar-decisions.yaml", "cat.caddy"))
        decl_db = "backbar: 1\nservices:\n  - { name: db, image: postgres:17 }\n"
        decl_init = "backbar: 1\nrun: { init: true }\nservices:\n  - { name: db, image: postgres:17, init: true }\n"
        decl_web_init = "backbar: 1\nrun: { init: true }\nservices:\n  - { name: db, image: postgres:17 }\n"
        dec_data = "backbar-decisions: 1\ndeploy: { tiers: { db: data } }\n"
        dec_dir = "backbar-decisions: 1\ngrants:\n  directory: [{ group: volunteers, why: the weekly roster }]\n"
        marker = "# scaffold-members: volunteers -- granted in backbar-decisions.yaml\nx.example.org {\n}\n"
        members_net = {"cat_members": {"internal": True, "name": "deploy_cat_members", "ipam": {}}}
        gateway = {"auth": {"image": pin, "networks": {"auth_proxy": None,
                                                       "cat_members": {"aliases": ["auth-members"]}}}}

        def web_members(body=None, others=None, nets=None, **over):
            return copy_cfg(name="cat", networks={"cat_members": body, "cat_private": None, "cat_proxy": None},
                            others=gateway if others is None else others,
                            nets=members_net if nets is None else nets, **over)

        rendered_cases = [
            # (label, backbar.yaml, decisions, snippet, container, want)
            ("init: true on the web service that run.init asks for", decl_init, "", "",
             copy_cfg(name="cat", init=True), True),
            ("init: true on a service whose own init asks for it", decl_init, "", "", copy_cfg(init=True), True),
            ("init: true that backbar.yaml does not ask for", decl_db, "", "", copy_cfg(init=True), False),
            ("init: true on a service when only run.init asks", decl_web_init, "", "", copy_cfg(init=True), False),
            ("init: true on the web service when no run.init asks", decl_db, "", "",
             copy_cfg(name="cat", init=True), False),
            ("init: false, which Machine never writes", decl_init, "", "", copy_cfg(init=False), False),
            ("init as a string", decl_init, "", "", copy_cfg(init="true"), False),
            ("a declared service in the data tier the owner chose", decl_db, dec_data, "",
             copy_cfg(cgroup_parent="vps-data.slice"), True),
            ("the data tier without deploy.tiers", decl_db, "backbar-decisions: 1\n", "",
             copy_cfg(cgroup_parent="vps-data.slice"), False),
            ("the data tier that names another service", decl_db,
             "backbar-decisions: 1\ndeploy: { tiers: { cache: data } }\n", "",
             copy_cfg(cgroup_parent="vps-data.slice"), False),
            ("the data tier for a service backbar.yaml does not declare", "backbar: 1\n", dec_data, "",
             copy_cfg(cgroup_parent="vps-data.slice"), False),
            ("the web service in the data tier", decl_db, dec_data, "",
             copy_cfg(name="cat", cgroup_parent="vps-data.slice"), False),
            ("the batch tier, which Machine no longer writes", decl_db, dec_data, "",
             copy_cfg(cgroup_parent="vps-batch.slice"), False),
            ("the members network as the directory grant renders it", decl_db, dec_dir, marker, web_members(), True),
            ("the members network as an empty map", decl_db, dec_dir, marker,
             web_members(body={}), True),
            ("the members network without the directory grant", decl_db, "backbar-decisions: 1\n", marker,
             web_members(), False),
            ("the members network without the snippet's marker", decl_db, dec_dir, "x.example.org {\n}\n",
             web_members(), False),
            ("the members network on a service, not the web service", decl_db, dec_dir, marker,
             copy_cfg(networks={"cat_private": {"aliases": ["db"]}, "cat_members": None},
                      others=gateway, nets=members_net), False),
            ("the members network with an alias for the copy", decl_db, dec_dir, marker,
             web_members(body={"aliases": ["auth-members"]}), False),
            ("a members network that is not internal", decl_db, dec_dir, marker,
             web_members(nets={"cat_members": {"name": "deploy_cat_members"}}), False),
            ("a members network named for another", decl_db, dec_dir, marker,
             web_members(nets={"cat_members": {"internal": True, "name": "deploy_victim_members"}}), False),
            ("a members network with an address pool", decl_db, dec_dir, marker,
             web_members(nets={"cat_members": {"internal": True, "name": "deploy_cat_members",
                                               "ipam": {"config": [{"subnet": "10.0.9.0/24"}]}}}), False),
            ("a members network with no gateway", decl_db, dec_dir, marker, web_members(others={}), False),
            ("a members network whose gateway takes another alias", decl_db, dec_dir, marker,
             web_members(others={"auth": {"image": pin, "networks": {"cat_members": {"aliases": ["victim"]}}}}),
             False),
            ("a members network another app joins", decl_db, dec_dir, marker,
             web_members(others={**gateway, "victim": {"image": pin, "networks": ["cat_members"]}}), False),
            ("a members network two gateways join", decl_db, dec_dir, marker,
             web_members(others={**gateway, "auth-two": {"image": pin, "networks": {
                 "cat_members": {"aliases": ["auth-members"]}}}}), False),
            ("another copy's members network", decl_db, dec_dir, marker,
             copy_cfg(name="cat", networks={"victim_members": None}, others=gateway,
                      nets={"victim_members": {"internal": True, "name": "deploy_victim_members"}}), False),
        ]
        for label, decl, dec, snip, c, want in rendered_cases:
            for path, text in ((decl_file, decl), (dec_file, dec), (snip_file, snip)):
                if text:
                    with open(path, "w") as fh:
                        fh.write(text)
                elif os.path.exists(path):
                    os.remove(path)
            got = cch.evaluate(c)["copy_compose_allowed"]
            total += 1
            if got != want:
                fails += 1
                print(f"[FAIL] copy rendered form: {label}: {got} (want {want}) {c.get('_copy_refusal', '')}")
            else:
                print(f"[OK] copy rendered form: {label}")
        with open(decl_file, "w") as fh:
            fh.write("backbar: 1\n")
        for path in (dec_file, snip_file):
            if os.path.exists(path):
                os.remove(path)

        for label, text in (
                ("a copy file that defines another app's init",
                 "services:\n  cat:\n    image: x\n  victim-init:\n    image: y\n"),
                ("a copy file that includes another file", "include:\n  - ../victim/docker-compose.yml\nservices:\n  cat:\n    image: x\n"),
                ("a copy file that declares another app's volume", "services:\n  cat:\n    image: x\nvolumes:\n  victim_data: {}\n")):
            with open(os.path.join(rel, "apps", "cat", "docker-compose.yml"), "w") as fh:
                fh.write(text)
            cch._COPY_FILES.clear()
            total += 1
            if cch.evaluate(copy_cfg())["copy_compose_allowed"]:
                fails += 1
                print(f"[FAIL] copy allow-list: {label} passed")
            else:
                print(f"[OK] copy allow-list: {label}")
        cch._COPY_FILES.clear()

        # A scaffold init that changes a copy's volumes is the copy's own
        # <copy>-uid-init, in exactly the shape render-app-uids.py writes.
        busybox = "busybox:1.38.0@sha256:" + "a" * 64

        def init_cfg(name="cat-uid-init", uid="60578", vols=("cat_db_data",), cmd=None, app="cat", **over):
            roots = " ".join(f"/v/{v}" for v in vols)
            want = (f"c=$$(find {roots} -xdev '(' ! -user {uid} -o ! -group {uid} ')' -exec chown -h {uid}:{uid} {{}} + "
                    f"-print) || exit 1; echo {app}-uid-init: gave $$(printf '%s' \"$$c\" | grep -c .) files to uid {uid}")
            init = {"image": busybox, "restart": "no", "user": "0:0", "cap_drop": ["ALL"], "cap_add": ["CHOWN", "DAC_OVERRIDE"],
                    "security_opt": ["no-new-privileges:true"], "read_only": True, "network_mode": "none",
                    "mem_limit": "33554432", "pids_limit": 16, "command": ["/bin/sh", "-c", cmd or want],
                    "volumes": [{"type": "volume", "source": v, "target": f"/v/{v}", "volume": {}} for v in vols],
                    "labels": {"vps-scaffold.audit": "init-volume-owner", "vps-scaffold.app": app}}
            init.update(over)
            db = {"image": pin, "user": "60578:60578", "labels": {"vps-scaffold.app": "cat"},
                  "volumes": [{"type": "volume", "source": "cat_db_data", "target": "/data"}]}
            vic = {"image": "v:1", "user": "1000:1000", "volumes": [{"type": "volume", "source": "victim_data", "target": "/d"}]}
            cfg = {"services": {name: init, "cat--db": db, "victim": vic},
                   "volumes": {"cat_db_data": {"name": "deploy_cat_db_data"}, "victim_data": {"name": "deploy_victim_data"}}}
            return cch.inspected_from_compose(cfg, "deploy")[f"deploy-{name}-1"]

        hand = {"labels": {"vps-scaffold.audit": "init-volume-owner"}, "command": None,
                "entrypoint": ["/bin/sh", "-c", "chown -R 0:0 /v"]}
        init_cases = [
            ("the copy's own init as the scaffold writes it", init_cfg(), True),
            ("an init that names another uid in its command", init_cfg(cmd="chown -R 0:0 /v/cat_db_data"), False),
            ("an init that adds another app's volume", init_cfg(vols=("cat_db_data", "victim_data")), False),
            ("an init under another name", init_cfg(name="cat-init"), False),
            ("an init with another image", init_cfg(image="alpine:3@sha256:" + "b" * 64), False),
            ("an init for a uid the copy's services do not run as", init_cfg(uid="1000"), False),
            ("a hand-written init that changes a copy's volume", init_cfg(name="victim-init", **hand), False),
            ("a hand-written init of another app's own volume", init_cfg(name="victim-init", vols=("victim_data",), **hand), True),
        ]
        for label, c, want in init_cases:
            r = cch.evaluate(c)
            got = r["init_shape"]
            total += 1
            if got != want:
                fails += 1
                print(f"[FAIL] scaffold init: {label}: {got} (want {want}) {c.get('_copy_refusal', '')}")
            else:
                print(f"[OK] scaffold init: {label}")
        cch.RELEASE[:] = []
        total += 1
        if cch.evaluate(copy_cfg(volumes=steal))["copy_compose_allowed"] is not None:
            fails += 1
            print("[FAIL] copy allow-list: judged without --release, which names the copies")
        else:
            print("[OK] copy allow-list: not checked without --release")

    # Each network a container joins is its own by its effective name, not
    # only by its compose key: no name: that takes another key's name in the
    # project, no external network, no two keys with one name.
    def joins(nets, top, who="evil"):
        services = {"cat": {"image": "app:1", "networks": {"cat_members": None, "cat_private": None}},
                    "auth": {"image": "app:1", "networks": {"cat_members": {"aliases": ["auth-members"]}}},
                    who: {"image": "app:1", "networks": nets}}
        base = {"cat_members": {"internal": True, "name": "deploy_cat_members"},
                "cat_private": {"internal": True}}
        c = cch.inspected_from_compose({"services": services, "networks": {**base, **top}}, "deploy")
        return c[f"deploy-{who}-1"]

    name_cases = [
        ("a network under its own key", joins({"evil_private": None}, {"evil_private": {"internal": True}}), True),
        ("a network named <project>_<key>",
         joins({"evil_private": None}, {"evil_private": {"name": "deploy_evil_private"}}), True),
        ("a network named outside the project", joins({"w1_internal": None}, {"w1_internal": {"name": "w1_internal"}}),
         True),
        ("networks in list form", joins(["evil_private"], {"evil_private": {}}), True),
        ("the copy beside a gateway on its members network", joins({"cat_members": None}, {}, who="cat"), True),
        ("another copy's members network by name:",
         joins({"evil_private": None}, {"evil_private": {"internal": True, "name": "deploy_cat_members"}}), False),
        ("another copy's private network by name:",
         joins({"evil_proxy": None}, {"evil_proxy": {"name": "deploy_cat_private"}}), False),
        ("Caddy's network by name:", joins({"evil_x": None}, {"evil_x": {"name": "deploy_caddy_data"}}), False),
        ("an external network under another's name",
         joins({"evil_private": None}, {"evil_private": {"external": True, "name": "deploy_cat_members"}}), False),
        ("an external network under its own name", joins({"evil_private": None}, {"evil_private": {"external": True}}),
         False),
        ("Docker's host network by name:", joins({"evil_x": None}, {"evil_x": {"name": "host"}}), False),
        ("two keys outside the project with one name",
         joins({"evil_a": None}, {"evil_a": {"name": "shared"}, "evil_b": {"name": "shared"}}), False),
        ("the victim, whose name another key takes",
         joins({"cat_members": None}, {"evil_private": {"name": "deploy_cat_members"}}, who="cat"), False),
    ]
    for label, c, want in name_cases:
        got = cch.evaluate(c)["networks_own_names"]
        total += 1
        if got != want:
            fails += 1
            print(f"[FAIL] network names: {label}: {got} (want {want}) {c.get('_network_refusal', '')}")
        else:
            print(f"[OK] network names: {label}")
    total += 1
    live = {"Name": "/x", "Config": {}, "HostConfig": {}, "NetworkSettings": {"Networks": {"deploy_cat_members": {}}}}
    if cch.networks_own_names(live) is not None:
        fails += 1
        print("[FAIL] network names: a live container, which shows no keys, is judged")
    else:
        print("[OK] network names: a live container is judged by the isolation controls")

    # Every container, a copy's or not.
    def plain(**over):
        body = {"image": "app:1", "user": "1000:1000", "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"]}
        body.update(over)
        return cch.evaluate(cch.inspected_from_compose({"services": {"web": body}}, "deploy")["deploy-web-1"])
    every = [
        ("pid: service:x", plain(pid="service:caddy"), "no_host_namespaces", False),
        ("ipc: container:x", plain(ipc="container:caddy"), "no_host_namespaces", False),
        ("cgroup: host", plain(cgroup="host"), "no_host_namespaces", False),
        ("userns_mode: host", plain(userns_mode="host"), "no_host_namespaces", False),
        ("ipc: shareable", plain(ipc="shareable"), "no_host_namespaces", True),
        ("oom_score_adj -800 on an app", plain(oom_score_adj=-800), "oom_score_bounded", False),
        ("oom_score_adj -1000", plain(oom_score_adj=-1000), "oom_score_bounded", False),
        ("oom_kill_disable", plain(oom_kill_disable=True), "oom_score_bounded", False),
        ("oom_score_adj -799 on an app", plain(oom_score_adj=-799), "oom_score_bounded", True),
        ("no cgroup_parent", plain(), "cgroup_parent_tier", True),
        ("cgroup_parent vps-batch.slice", plain(cgroup_parent="vps-batch.slice"), "cgroup_parent_tier", True),
        ("cgroup_parent system.slice", plain(cgroup_parent="system.slice"), "cgroup_parent_tier", False),
        ("cgroup_parent -.slice", plain(cgroup_parent="-.slice"), "cgroup_parent_tier", False),
        ("cgroup_parent /docker", plain(cgroup_parent="/docker"), "cgroup_parent_tier", False),
        ("cgroup_parent vps-data.slice", plain(cgroup_parent="vps-data.slice"), "cgroup_parent_tier", True),
        ("cgroup_parent vps-noswap-front.slice", plain(cgroup_parent="vps-noswap-front.slice"), "cgroup_parent_tier", True),
        ("cgroup_parent vps.slice", plain(cgroup_parent="vps.slice"), "cgroup_parent_tier", False),
        ("cgroup_parent vps-other.slice", plain(cgroup_parent="vps-other.slice"), "cgroup_parent_tier", False),
        ("cgroup_parent vps-noswap-x.slice", plain(cgroup_parent="vps-noswap-x.slice"), "cgroup_parent_tier", False),
        ("seccomp=unconfined", plain(security_opt=["no-new-privileges:true", "seccomp=unconfined"]), "confined", False),
        ("a seccomp profile path", plain(security_opt=["no-new-privileges:true", "seccomp:/x.json"]), "confined", False),
        ("an AppArmor profile", plain(security_opt=["no-new-privileges:true", "apparmor=other"]), "confined", False),
        ("an SELinux label", plain(security_opt=["no-new-privileges:true", "label=type:spc_t"]), "confined", False),
        ("no profile named", plain(), "confined", True),
    ]
    for label, r, key, want in every:
        total += 1
        if r[key] != want:
            fails += 1
            print(f"[FAIL] every container: {label}: {key} {r[key]} (want {want})")
        else:
            print(f"[OK] every container: {label}")
    # Caddy and the gateway alone may go to -800, and nothing below it.
    def named(service, **over):
        body = {"image": "app:1", "user": "1000:1000", "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"]}
        body.update(over)
        return cch.evaluate(cch.inspected_from_compose({"services": {service: body}}, "deploy")[f"deploy-{service}-1"])
    for service, adj, want in (("caddy", -800, True), ("auth", -800, True), ("auth-staff", -800, True),
                               ("caddy", -801, False), ("auth", -1000, False), ("authx", -800, False),
                               ("web", -800, False)):
        total += 1
        got = named(service, oom_score_adj=adj)["oom_score_bounded"]
        if got != want:
            fails += 1
            print(f"[FAIL] OOM floor: {service} at {adj}: {got} (want {want})")
        else:
            print(f"[OK] OOM floor: {service} at {adj}")

    # A copy's volumes (<copy>_*) and Caddy's (caddy_*) are mounted by their own
    # containers alone, hand-written inits included, judged from names alone.
    with tempfile.TemporaryDirectory() as rel:
        os.makedirs(os.path.join(rel, "apps", "cat"))
        with open(os.path.join(rel, "apps", "cat", "backbar.yaml"), "w") as fh:
            fh.write("backbar: 1\n")

        def mounting(service, source, vols=None, init=False):
            body = {"image": "app:1", "user": "1000:1000", "volumes": [{"type": "volume", "source": source, "target": "/v"}]}
            if init:
                body["labels"] = {"vps-scaffold.audit": "init-volume-owner"}
            cfg = {"services": {service: body}, "volumes": vols or {source: {"name": f"deploy_{source}"}}}
            return cch.evaluate(cch.inspected_from_compose(cfg, "deploy")[f"deploy-{service}-1"])["volumes_owned"]

        cch.RELEASE[:] = [rel]
        vol_cases = [
            ("the copy's web service, its own volume", mounting("cat", "cat_data"), True),
            ("a service of the copy, its own volume", mounting("cat--db", "cat_db_data"), True),
            ("the copy's own init", mounting("cat-uid-init", "cat_data", init=True), True),
            ("Caddy, its own volume", mounting("caddy", "caddy_data"), True),
            ("caddy-init, Caddy's volume", mounting("caddy-init", "caddy_logs", init=True), True),
            ("an app, its own volume", mounting("notes", "notes_data"), True),
            ("an app, a copy's volume", mounting("notes", "cat_data"), False),
            ("a hand-written init, a copy's volume", mounting("notes-init", "cat_data", init=True), False),
            ("an app, Caddy's volume", mounting("notes", "caddy_logs"), False),
            ("a hand-written init, Caddy's volume", mounting("notes-init", "caddy_data", init=True), False),
            ("an app's volume named for a copy's", mounting("notes", "mine", {"mine": {"name": "deploy_cat_data"}}), False),
            ("an app's volume named for Caddy's", mounting("notes", "mine", {"mine": {"name": "deploy_caddy_data", "external": True}}), False),
            ("a copy, another copy's volume", mounting("dog", "cat_data"), False),
        ]
        cch.RELEASE[:] = []
        vol_cases.append(("an app, Caddy's volume, without --release", mounting("notes", "caddy_data"), False))
        for label, got, want in vol_cases:
            total += 1
            if got != want:
                fails += 1
                print(f"[FAIL] volume owners: {label}: {got} (want {want})")
            else:
                print(f"[OK] volume owners: {label}")

    # A named volume whose driver_opts bind a host folder is a bind, for every container.
    cfg = {"services": {"web": {"image": "app:1", "user": "1000:1000",
                                "volumes": [{"type": "volume", "source": "v", "target": "/h"}]}},
           "volumes": {"v": {"driver_opts": {"type": "none", "o": "bind", "device": "/etc"}}}}
    r = cch.evaluate(cch.inspected_from_compose(cfg, "deploy")["deploy-web-1"])
    total += 1
    if r["no_sensitive_mounts"]:
        fails += 1
        print("[FAIL] every container: a volume that binds /etc through driver_opts passed")
    else:
        print("[OK] every container: a volume that binds /etc through driver_opts")

    # A running container: Docker's own runtime, and its processes' capabilities.
    # The main process may have given up capabilities that the container has.
    live = {"Name": "/web", "State": {"Pid": 12}, "Config": {},
            "HostConfig": {"Runtime": "runc", "CapDrop": ["ALL"], "CapAdd": ["NET_BIND_SERVICE"]}}
    status = {"/proc/10/status": "CapBnd:\t0000000000000400\n", "/proc/11/status": "CapBnd:\t000001ffffffffff\n",
              "/proc/12/status": "CapBnd:\t0000000000000000\n"}
    import io
    cch.open = lambda path, **_: io.StringIO(status[path])
    old, results = cch.docker, []
    for pids, runtime, want in (("10 12", "runc", (True, True)), ("10 11", "runc", (False, True)), ("10", "x", (True, False))):
        cch.docker = lambda _, pids=pids: "PID\n" + pids.replace(" ", "\n")
        live["HostConfig"]["Runtime"] = runtime
        r = cch.evaluate(live)
        results.append((r["processes_confined"], r["default_runtime"]) == want)
    allowed = cch.allowed_capabilities
    results.append(allowed({}) == 0xa80425fb and allowed({"CapDrop": ["CAP_CHOWN"]}) == 0xa80425fa
                   and allowed({"CapDrop": ["ALL"], "CapAdd": ["cap_kill"]}) == 0x20
                   and allowed({"CapAdd": ["ALL"], "CapDrop": ["CHOWN"]}) == ~1 and allowed({"Privileged": True}) == -1)
    cch.docker = old
    del cch.open
    total += 1
    if all(results):
        print("[OK] a running container's processes and runtime")
    else:
        fails += 1
        print(f"[FAIL] a running container's processes and runtime: {results}")

    # What could not be read is None, and never a pass.
    def unread(status_of, pids="10", pid=12):
        def fake_open(path, **_):
            if isinstance(status_of, Exception):
                raise status_of
            return io.StringIO(status_of)
        cch.open = fake_open
        cch.docker = lambda _: "PID\n" + pids
        c = {"Name": "/web", "State": {"Pid": pid}, "Config": {}, "HostConfig": {"CapDrop": ["ALL"]}}
        try:
            return cch.evaluate(c)["processes_confined"]
        finally:
            cch.docker = old
            del cch.open

    def top_fails(_):
        raise cch.subprocess.CalledProcessError(1, "docker top")
    unread_cases = [
        ("a stopped container's processes", unread("CapBnd:\t0\n", pid=0), None),
        ("a process that may not be read", unread(PermissionError()), None),
        ("a process whose file has no such line", unread("Name: x\n"), None),
        ("processes that have all ended", unread(FileNotFoundError()), None),
        ("no processes listed", unread("CapBnd:\t0\n", pids=""), None),
        ("a process with no capability", unread("CapBnd:\t0000000000000000\n"), True),
        ("a process with one too many", unread("CapBnd:\t0000000000000001\n"), False),
    ]
    cch.docker = top_fails
    unread_cases.append(("docker top fails", cch.processes_confined({"State": {"Pid": 1}}), None))
    cch.docker = old
    bare = {"Name": "/x", "Config": {"User": "node", "Image": "x"}, "HostConfig": {}, "State": {}}
    cch.FORBIDDEN_UIDS.add("1000")
    unread_cases.append(("a user known by name alone, with a reserved uid", cch.evaluate(bare)["non_root"], None))
    cch.FORBIDDEN_UIDS.clear()
    r = cch.evaluate(bare)
    unread_cases += [(f"{k} of a running container", r[k], None) for k in (
        "binds_in_release", "networks_own_names", "settings_known", "granted_no_binds", "copy_compose_allowed")]
    label = {"com.docker.compose.service": "web", "com.docker.compose.project": "deploy"}
    for vol, want in (("deploy_web_data", True), ("deploy_cat_data", None), ("deploy_caddy_data", False)):
        c = {"Config": {"Labels": label}, "HostConfig": {}, "Mounts": [{"Type": "volume", "Name": vol}]}
        unread_cases.append((f"the volume {vol}, with no release to name the copies", cch.volumes_owned(c), want))
    init = {"Config": {"Labels": {"vps-scaffold.audit": "init-volume-owner"}}, "HostConfig": {}}
    unread_cases.append(("the shape of a running init", cch.init_shape_ok(init), None))
    alone = {"db": {"Config": {"Image": "postgres:17"}, "HostConfig": {}, "NetworkSettings": {"Networks": {"n": {}}}}}
    unread_cases += [("proxy networks without a Caddy", cch.network_controls(alone)["db"]["proxy_network_exclusive"], None),
                     ("a database's networks without a Caddy", cch.evaluate_db(alone["db"], set())["db_off_proxy_network"], None)]
    for label, got, want in unread_cases:
        total += 1
        if got is want:
            print(f"[OK] not read: {label}")
        else:
            fails += 1
            print(f"[FAIL] not read: {label}: {got} (want {want})")

    # The report says so, and an unread control alone is no finding.
    import contextlib
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        cfg_file, out_file = Path(d, "c.json"), Path(d, "o.json")
        cfg_file.write_text(__import__("json").dumps(compose_cfg(web=dict(HARDENED))))
        argv, sys.argv = sys.argv, ["x", "--compose-config", str(cfg_file), "--compose-project", "ci", "--json", str(out_file)]
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            cch.main()
        sys.argv = argv
        doc = __import__("json").loads(out_file.read_text())
        got = doc["containers"]["ci-web-1"]["processes_confined"], doc["summary"]["not_checked"] > 0, \
            "[NOT CHECKED] ci-web-1: 5.x no process" in said.getvalue(), "processes_confined" in str(said.getvalue().split("[NEED]")[1:])
    total += 1
    if got == ("NOT CHECKED", True, True, False):
        print("[OK] not read: the report lists it as not checked")
    else:
        fails += 1
        print(f"[FAIL] not read: the report: {got}")

    # The play lets the inventory name what this check can excuse, no more and no less.
    defaults = (Path(__file__).resolve().parents[2] / "roles/deploy-user/defaults/main.yml").read_text()
    listed = defaults.split("\ndeploy_stack_exception_controls:\n", 1)[1]
    listed = [ln[4:] for ln in listed.split("\n\n", 1)[0].splitlines() if ln.startswith("  - ")]
    total += 1
    if sorted(listed) == sorted(cch.EXCEPTABLE):
        print("[OK] the play's list of controls that can be excepted")
    else:
        fails += 1
        print(f"[FAIL] the play's list of controls that can be excepted: {set(listed) ^ cch.EXCEPTABLE}")

    print(f"\n{total - fails}/{total} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
