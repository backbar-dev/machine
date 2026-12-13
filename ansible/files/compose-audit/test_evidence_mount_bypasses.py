#!/usr/bin/env python3
"""Reviewer cases for uppertoe/vps-base-template#381: binds that reach the
Monitor collector's tree (/var/lib/backbar-monitor, /etc/backbar-monitor)
without naming it exactly. Each must be refused by control 5.31, except the
public folder read-only into the monitor service.

Run from the repository root, after copying this file next to
check-compose-hardening.py:
    python3 ansible/files/compose-audit/test_evidence_mount_bypasses.py
"""
import importlib.util
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("cch", os.path.join(_HERE, "check-compose-hardening.py"))
cch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cch)

PUB = "/var/lib/backbar-monitor/public"


def runtime(service, binds=(), mounts=()):
    return {"Config": {"Labels": {"com.docker.compose.service": service}},
            "HostConfig": {"Binds": list(binds)}, "Mounts": list(mounts)}


def bind_mount(src, rw):
    return {"Type": "bind", "Source": src, "RW": rw}


def compose(service, volumes, top_volumes=None):
    cfg = {"name": "deploy", "services": {service: {"image": "x", "volumes": volumes}}}
    if top_volumes:
        cfg["volumes"] = top_volumes
    cs = cch.inspected_from_compose(cfg, "deploy")
    return list(cs.values()) if isinstance(cs, dict) else list(cs)


def refused(containers):
    return any(cch.sensitive_mounts(c) for c in containers)


CASES = [
    # (name, containers, want_refused)
    # A parent of the tree exposes the state and configuration under it.
    ("parent /var/lib, read-only, another app", [runtime("app", mounts=[bind_mount("/var/lib", False)])], True),
    ("parent /var, another app", [runtime("app", binds=["/var:/host-var:ro"])], True),
    ("parent /var/lib into monitor", [runtime("monitor", binds=["/var/lib:/v:ro"])], True),
    ("compose: parent /var/lib", compose("app", [{"type": "bind", "source": "/var/lib", "target": "/v", "read_only": True}]), True),
    # Docker cleans a leading double slash to one.
    ("Binds: //var/lib/backbar-monitor", [runtime("app", binds=["//var/lib/backbar-monitor:/e:ro"])], True),
    ("Binds: //etc/backbar-monitor", [runtime("app", binds=["//etc/backbar-monitor:/c:ro"])], True),
    ("compose: //var/lib/backbar-monitor/state",
     compose("app", [{"type": "bind", "source": "//var/lib/backbar-monitor/state", "target": "/s"}]), True),
    # A named volume whose local driver binds the tree is a bind all the same.
    ("compose: driver_opts bind of the tree",
     compose("app", [{"type": "volume", "source": "ev", "target": "/ev"}],
             {"ev": {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": "/var/lib/backbar-monitor"}}}), True),
    ("compose: driver_opts bind of public, into monitor, writable",
     compose("monitor", [{"type": "volume", "source": "ev", "target": "/ev"}],
             {"ev": {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": PUB}}}), True),
    # The kernel's recursive bind (o: rbind) is a bind too; moby's local
    # driver passes it to mount(2) like bind.
    ("compose: driver_opts rbind of the tree",
     compose("app", [{"type": "volume", "source": "ev", "target": "/ev"}],
             {"ev": {"driver": "local", "driver_opts": {"type": "none", "o": "rbind,ro", "device": "/var/lib/backbar-monitor"}}}), True),
    ("compose: driver_opts rbind of /etc",
     compose("app", [{"type": "volume", "source": "ev", "target": "/ev"}],
             {"ev": {"driver": "local", "driver_opts": {"type": "none", "o": "rbind", "device": "/etc"}}}), True),
    # The one allowed bind stays allowed.
    ("monitor, public read-only", [runtime("monitor", binds=[f"{PUB}:/evidence:ro"], mounts=[bind_mount(PUB, False)])], False),
    ("compose: monitor, public read-only",
     compose("monitor", [{"type": "bind", "source": PUB, "target": "/evidence", "read_only": True}]), False),
    # Unrelated binds under /var/lib stay allowed.
    ("an app's own data dir", [runtime("app", binds=["/var/lib/app-data:/data"])], False),
]

failed = 0
for name, containers, want in CASES:
    got = refused(containers)
    ok = got == want
    failed += not ok
    print(f"[{'OK' if ok else 'FAIL'}] {name}: refused={got} (want {want})")
print(f"\n{len(CASES) - failed}/{len(CASES)} passed")
sys.exit(1 if failed else 0)
