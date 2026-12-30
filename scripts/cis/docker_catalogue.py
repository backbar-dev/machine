#!/usr/bin/env python3
"""docker_catalogue: the texts that Monitor shows beside Docker's own benchmark.

    docker_catalogue.py write DIR   regenerate ansible/cis/catalogue/docker-host.json
    docker_catalogue.py check       fail when the file belongs to another commit
                                    or lacks one of the texts below

DIR is docker-bench-security at the commit that ansible/docker-bench.yml pins.
Its scripts hold the title and the repair of each check, under the Apache
licence. They do not say why a check matters, so the reasons are Machine's own
words, as is how Machine meets each check. A check without a reason here stops
"write".
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ANSIBLE = os.path.join(HERE, "../../ansible")
OUT = os.path.join(ANSIBLE, "cis/catalogue/docker-host.json")

SECTIONS = {
    "1": "The server", "1.1": "Accounts and audit records", "1.2": "General", "2": "Docker's settings",
    "3": "Permissions of Docker's files", "4": "Images", "5": "Running containers", "6": "Tidiness",
    "7": "Swarm, Docker's mode for several servers",
}

AUDIT = "The audit log records every change to this file or folder. After an intrusion, that record shows what was changed and when."
OWNER = "Whoever can change this file or folder can change what Docker does, and Docker has full rights on the server. Only root may do so."
SWARM = "Swarm joins several servers into one. This server stands alone and does not use it, so nothing of it should be reachable."
CONTAINER = "The containers suite shows the setting for each container."

WHY = {
    "1.1.1": "If the containers fill the disk they share with the system, the logs and SSH can stop as well.",
    "1.1.2": "Whoever may give Docker commands has full rights on the server.",
    "1.2.1": "A container is only as safe as the server under it.",
    "1.2.2": "Known faults in Docker are corrected in newer versions.",
    "2.1": "A fault in Docker would then no longer give full rights on the server.",
    "2.2": "Containers on Docker's default network could otherwise reach one another without a decision.",
    "2.3": "With fewer messages a fault is hard to trace, and with more the log fills with detail that nobody reads.",
    "2.4": "Docker keeps the containers' networks apart with firewall rules. Without them the separation is gone.",
    "2.5": "An image from a registry without encryption could be exchanged on its way.",
    "2.6": "aufs is an old way to store images that is no longer maintained.",
    "2.7": "If Docker listens on the network without certificates, anyone who reaches it controls the server.",
    "2.8": "A limit on open files and processes keeps one container from using up what all of them share.",
    "2.9": "Root in a container would then be an ordinary number on the server, with no rights there.",
    "2.10": "A group of another choosing could pass over the limits for memory and processor time.",
    "2.11": "A larger base size lets one container take more of the disk.",
    "2.12": "Docker by itself knows only all or nothing. An additional program can allow single commands.",
    "2.13": "An intruder who deletes the logs on the server cannot delete the copy elsewhere.",
    "2.14": "A program in a container could otherwise gain more rights than the app was given.",
    "2.15": "The containers keep running while Docker itself is restarted, for example for an update.",
    "2.16": "The additional program for open ports is not needed, and each program less is one less to attack.",
    "2.17": "A profile of one's own can forbid still more calls to the kernel than Docker's does.",
    "2.18": "Experimental functions are less tested than the others.",
    "4.1": "Root in a container is the same number as root on the server.",
    "4.2": "An image contains whole programs from someone else. It should come from a source that is known.",
    "4.3": "Each additional program can have faults and can serve an intruder as a tool.",
    "4.4": "Known faults are corrected only when an image is built again with the corrected packages.",
    "4.5": "A signature shows that an image is really from its maker.",
    "4.6": "Docker can then tell whether the app still works, and not only whether it still runs.",
    "4.7": "Otherwise a stored result of an old update may be used again, and corrections are missing.",
    "4.8": "Programs that run with their owner's rights can help an intruder to more rights.",
    "4.9": "ADD can load files from the internet or unpack archives without anyone noticing.",
    "4.10": "Everyone who has the image can read whatever was written into it.",
    "4.11": "A package that nobody checked can hold foreign code.",
    "4.12": "A signature that nobody checks protects from nothing.",
    "5.1": SWARM,
    "5.2": "AppArmor forbids a container certain actions even when the app itself is taken over.",
    "5.3": "SELinux does the same on other systems. Ubuntu uses AppArmor in its place.",
    "5.4": "Each kernel capability left over is a tool for an intruder.",
    "5.5": "A privileged container has nearly every right that the server's administrator has.",
    "5.6": "System folders can hold passwords and keys, and changes to them affect the whole server.",
    "5.7": "SSH in a container is a further way in that nobody watches.",
    "5.8": "Ports below 1024 belong to the well-known services, so only the web server should have them.",
    "5.9": "Each open port is a way in.",
    "5.10": "On the server's network an app could reach services that listen for the server alone.",
    "5.11": "One app with a fault could otherwise use all the memory of the server.",
    "5.12": "When the processor is busy, the priority decides which app goes first.",
    "5.13": "An intruder can then neither change the app's program nor leave tools behind.",
    "5.14": "A port that is bound to every address is also open on networks nobody thought of.",
    "5.15": "A container that fails at every start would otherwise start again without end.",
    "5.16": "The app could otherwise see and stop the server's own processes.",
    "5.17": "The app could otherwise read memory that programs of the server share.",
    "5.18": "With access to the disk, an app could read every file on the server.",
    "5.19": "An app that needs other limits should have them on purpose.",
    "5.20": "A folder mounted in the container would otherwise appear on the server as well.",
    "5.21": "The app could otherwise change the server's host name.",
    "5.22": "The profile stops calls to the kernel that an app does not need.",
    "5.23": "Such a command gives a process in the container full rights, past all its limits.",
    "5.24": "Such a command works as root in a container that otherwise does without root.",
    "5.25": "A group of another choosing could pass over the limits for memory and processor time.",
    "5.26": "A program in the container could otherwise gain more rights than the app was given.",
    "5.27": "A process can be running and yet answer nobody.",
    "5.28": "An old copy of an image can lack corrections.",
    "5.29": "An app that starts processes without end could otherwise stop the whole server.",
    "5.30": "On Docker's default network, apps that have nothing to do with one another would meet.",
    "5.31": "Containers with the server's account numbers lose a part of their separation.",
    "5.32": "Whoever can write to Docker's socket controls the server.",
    "6.1": "Old images take up space, and one with known faults could be started again by mistake.",
    "6.2": "Stopped and forgotten containers are looked after by nobody.",
}

# The Apache licence asks that changed files say so (section 4b).
CHANGED = ("Machine changed these texts. The titles and the corrections come from docker-bench-security, with the check's number, "
           "marks such as (Automated) and commands inside a text taken out or rewritten. The section labels, the reasons and "
           "the notes on how Machine meets a check are Machine's own.")

# How Machine meets a check, or why the server does not pass it. A check that is
# not here has no more to say than its result.
MET = {
    "1.1.1": ("open", "Docker shares a file system with the rest of the server. Machine warns before the disk is full, and removes images that are no longer needed."),
    "1.1.8": ("open", "This socket does not exist yet when the audit rules are loaded at the start of the server, and a rule for it would stop every rule after it. Machine watches containerd's program and settings instead."),
    "1.2.1": ("machine", "The CIS host suite shows each rule for the server itself."),
    "2.2": ("machine", "Machine sets icc to false in Docker's settings."),
    "2.7": ("machine", "Docker does not listen on the network at all, so it needs no certificates."),
    "2.9": ("open", "Machine does not set this. The apps run under ordinary account numbers of their own instead, which the containers suite checks."),
    "2.12": ("open", "Machine does not use an additional program for this. Only root and the accounts in Docker's group may give Docker commands."),
    "2.13": ("machine", "Machine's log export copies each container's lines off the server, where the export is set up."),
    "2.14": ("machine", "Machine sets no-new-privileges in Docker's settings, and each app's Compose file sets it again."),
    "2.15": ("machine", "Machine sets live-restore in Docker's settings."),
    "2.16": ("machine", "Machine sets userland-proxy to false in Docker's settings."),
    "4.4": ("machine", "Trivy looks through the images every day. The list of known vulnerabilities shows what it found."),
    "4.5": ("open", "Machine does not use Docker's older signatures. It pins each image by its digest instead, so that no other image can take its place."),
    "4.6": ("open", "The benchmark looks at the image. Machine asks for the health check in the app's Compose file, which the containers suite checks."),
    "5.3": ("not applicable", "Ubuntu uses AppArmor and not SELinux."),
    "5.8": ("open", "Caddy is the public web server, so it publishes ports 80 and 443. No other container of Machine's uses a port below 1024."),
    "5.9": ("open", "Caddy publishes ports 80 and 443. Where ntfy is installed, it publishes one port on the loopback address, which only the server itself can reach. Apps need no published port, because Caddy reaches them on private networks."),
    "5.12": ("open", "Machine gives no container a CPU priority of its own, and accepts this gap. Only groups of containers have a priority: Caddy's group goes ahead of the apps, and batch work comes last."),
    "5.14": ("open", "Caddy is a public web server and has to listen on every address of the server."),
    "5.25": ("open", "The check fails as soon as a container names a group. Machine puts containers in its own memory groups on purpose, because the groups limit the memory that the apps use together. The containers suite checks that no container names another group."),
}
for _id in ("5.2", "5.4", "5.5", "5.6", "5.10", "5.11", "5.13", "5.16", "5.17", "5.18", "5.21", "5.22", "5.26", "5.27",
            "5.29", "5.32"):
    MET[_id] = ("machine", CONTAINER)


def why(cid: str, title: str) -> str | None:
    if cid in WHY:
        return WHY[cid]
    if cid.startswith("1.1.") and "auditing" in title:
        return AUDIT
    if cid.startswith("3."):
        return OWNER
    if cid.startswith("7."):
        return SWARM
    return None


def met(cid: str) -> tuple:
    if cid in MET:
        return MET[cid]
    if cid.startswith("7."):
        return ("not applicable", "This server does not use Swarm.")
    if cid.startswith("1.1.") and cid != "1.1.2":
        return ("machine", "Machine's role baseline-hardening watches Docker's programs, folders and settings that exist on the server.")
    return (None, None)


def commit() -> str:
    with open(os.path.join(ANSIBLE, "docker-bench.yml"), encoding="utf-8") as f:
        return re.search(r'^docker_bench_commit: "([0-9a-f]{40})"', f.read(), re.M).group(1)


def write(folder: str) -> None:
    checks, bad = {}, []
    for path in sorted(glob.glob(os.path.join(folder, "tests", "[1-7]_*.sh"))):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        for body in re.findall(r"^check_[0-9_]+\(\) \{\n(.*?)^\}", text, re.M | re.S):
            got = dict((k, v) for k, v in
                       re.findall(r'^  (?:local )?(id|desc|remediation|remediationImpact)="(.*)"$', body, re.M)
                       if not v.startswith("$desc"))
            if "remediation" not in got:
                continue  # the heading of a section
            cid = got["id"]
            title = re.sub(r"^[\d.]+ | \((Automated|Manual|Scored|Not Scored)\)$", "", got["desc"])
            fix = re.sub(r"\$\(get_service_file ([\w.-]+)\)", r"the path of \1", got["remediation"]).replace('\\"', '"').strip()
            impact = got.get("remediationImpact", "").replace('\\"', '"').strip()
            if impact.rstrip(".").lower() not in ("", "none"):
                fix += "\n\nWhat it changes: " + impact
            reason = why(cid, title)
            if not reason:
                bad.append(cid)
            by, how = met(cid)
            section = cid.rsplit(".", 1)[0]
            checks[cid] = {"title": title, "section": section, "severity": None, "requires": title + ".", "why": reason,
                           "fix": fix, "met_by": by, "met_by_text": how}
            if section not in SECTIONS:
                bad.append(f"no label for section {section}")
    if bad or len(checks) < 100:
        sys.exit(f"docker_catalogue: {len(checks)} checks; without a reason: {', '.join(bad)}")
    with open(os.path.join(ANSIBLE, "cis/LICENSE.docker-bench-security"), encoding="utf-8") as f:
        licence = CHANGED + "\n\n" + f.read().strip()
    doc = {"schema": "backbar.check-catalogue/1", "suite": "docker-host", "version": commit(),
           "source": {"name": "docker-bench-security", "version": commit(), "licence": "Apache-2.0", "notice": licence,
                      "url": "https://github.com/docker/docker-bench-security"},
           "sections": SECTIONS, "checks": checks, "left_out": []}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"docker_catalogue: wrote {len(checks)} checks")


def check() -> None:
    with open(OUT, encoding="utf-8") as f:
        doc = json.load(f)
    bad = [] if doc["version"] == commit() else [f"the texts are from {doc['version']}, and the pin is {commit()}"]
    for cid, c in doc["checks"].items():
        if c["why"] != why(cid, c["title"]) or (c["met_by"], c["met_by_text"]) != met(cid) or c["section"] not in SECTIONS:
            bad.append(f"{cid} differs from this script")
    bad += [f"{cid} is not a check of the benchmark" for cid in {*WHY, *MET} - set(doc["checks"])]
    if not doc["source"]["notice"].startswith(CHANGED):
        bad.append("the notice does not say that Machine changed the texts")
    if doc["sections"] != SECTIONS:
        bad.append("the section labels differ from this script")
    if bad:
        sys.exit("docker_catalogue: run write again:\n" + "\n".join(bad))
    print("docker_catalogue: ok")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "write":
        write(sys.argv[2])
    elif sys.argv[1:] == ["check"]:
        check()
    else:
        sys.exit(__doc__)
