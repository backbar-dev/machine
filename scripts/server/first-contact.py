#!/usr/bin/env python3
"""first-contact.py: record a server's SSH host keys the first time that this
computer meets the server, and refuse a changed key afterwards.

    first-contact.py [--port PORT] ADDRESS [ALIAS]

provision.sh and restore.sh run it before anything else connects to the server
(first_contact in lib/orchestrate.sh). Ansible asks a person to accept an
unknown host key, which it cannot do inside a play, so the key must be in
known_hosts before the first play. The rule is new-server's:

  - no key is recorded for the address: every key that the server presents is
    recorded, and its fingerprint is printed, so that a person can compare it
    with the one that the provider shows;
  - a recorded key is among those that the server presents: nothing changes;
  - keys are recorded and the server presents none of them: nothing is changed,
    and the run stops. Only a person can say that the server was reinstalled.

The keys go into the file, and under the name, that ssh itself uses for the
address ("ssh -G"), because an ssh_config can move both. ALIAS is a name in the
ssh_config that stands for the same server. The keys are recorded for it as well
when ssh looks them up elsewhere for that name.

The server is asked with ssh-keyscan, which uses no ProxyJump or ProxyCommand,
so it is not used for an address that has one: another server could answer
there. Without an answer nothing is recorded, and a person makes the first
connection by hand.

The reason or the result is one line on standard output. Exit status: 0
recorded or already known, 1 changed, 2 no key could be read or recorded.
"""

import argparse
import base64
import hashlib
import os
import shlex
import subprocess
import sys

KINDS = "ed25519,ecdsa,rsa"


class Unrecorded(Exception):
    """No key could be read or recorded; the text says why."""


def run(*cmd):
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                              errors="surrogateescape", timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: {e}")


def keys_in(text):
    """The "type key" of every entry that ssh-keyscan or ssh-keygen -F prints."""
    rows = [ln.split() for ln in text.splitlines() if ln and not ln.startswith(("#", "@"))]
    return [" ".join(r[1:3]) for r in rows if len(r) >= 3]


def fingerprint(key):
    try:
        digest = hashlib.sha256(base64.b64decode(key.split()[1])).digest()
    except ValueError:
        return "that cannot be read"
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def shown(keys):
    """The fingerprints, each with its kind, ED25519 first."""
    names = {"ssh-ed25519": "ED25519", "ssh-rsa": "RSA"}
    kinds = sorted((names.get(k.split()[0], "ECDSA"), fingerprint(k)) for k in set(keys))
    return ", ".join(f"{fp} ({kind})" for kind, fp in sorted(kinds, key=lambda k: k[0] != "ED25519"))


def place(address, port):
    """The host and port that ssh connects to for the address, and the file
    and the name that it looks the server's key up by. Last, whether ssh
    connects through a proxy."""
    p = run("ssh", "-G", *(["-p", port] if port else []), address)
    if p.returncode != 0:
        raise Unrecorded(f"ssh cannot read its settings on this computer: {p.stderr.strip()}")
    conf = {}
    for line in p.stdout.splitlines():
        key, _, value = line.partition(" ")
        conf.setdefault(key.lower(), value.strip())
    host = conf.get("hostname") or address
    port = port or conf.get("port") or "22"
    name = conf.get("hostkeyalias", "")
    if name.lower() in ("", "none"):
        name = host if port == "22" else f"[{host}]:{port}"
    # ssh prints its files unquoted. Each one starts with / or ~, so a word that
    # does not is the rest of a path with a space in it.
    files = []
    for word in (conf.get("userknownhostsfile") or "~/.ssh/known_hosts").split(" "):
        if files and not word.startswith(("/", "~")):
            files[-1] += " " + word
        else:
            files.append(word)
    path = os.path.expanduser(files[0])
    if files[0].lower() == "none" or os.path.realpath(path) == os.path.realpath(os.devnull):
        raise Unrecorded(f"ssh keeps no known_hosts file for {address} on this computer (UserKnownHostsFile {files[0]}), "
                         "so its host key cannot be recorded. Name a file there, and then run the same command again.")
    proxied = any(conf.get(k, "none").lower() != "none" for k in ("proxyjump", "proxycommand"))
    return host, port, path, name, proxied


def recorded_for(path, name):
    """The keys that the file holds for the name. No file holds none."""
    try:
        with open(path, "rb") as f:
            f.read(1)
    except FileNotFoundError:
        return []
    except OSError as e:
        raise Unrecorded(f"{path} cannot be read ({e.strerror}), so the server's SSH host key cannot be compared. "
                         "Correct that, and then run the same command again.") from e
    return keys_in(run("ssh-keygen", "-F", name, "-f", path).stdout)


def record(path, name, keys):
    try:
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        with open(os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600), "r+b") as f:
            f.seek(max(f.seek(0, os.SEEK_END) - 1, 0))
            start = "" if f.read(1) in (b"", b"\n") else "\n"
            f.write((start + "".join(f"{name} {k}\n" for k in keys)).encode("utf-8", "surrogateescape"))
    except OSError as e:
        raise Unrecorded(f"The server's SSH host key cannot be recorded in {path} ({e.strerror}). "
                         "Correct that, and then run the same command again.") from e


def contact(address, host, port, path, name, proxied):
    """The exit status and the line to show for one name."""
    recorded = recorded_for(path, name)
    presented = []
    if not proxied:
        scan = run("ssh-keyscan", "-T", "5", *(["-p", port] if port != "22" else []), "-t", KINDS, host)
        presented = keys_in(scan.stdout)
    if not presented and recorded:
        return 0, (f"{path} holds an SSH host key for {name}: {shown(recorded)}. The server's own key could not be read "
                   "before the first connection, so ssh compares the two when it connects, and refuses another key.")
    by_hand = (f"run ssh {f'-p {port} ' if port != '22' else ''}root@{address}, compare the fingerprint with the one that your provider shows, and accept it. "
               "Then run the same command again.")
    if proxied:
        raise Unrecorded(f"ssh reaches {address} through another host (ProxyJump or ProxyCommand), so its SSH host key "
                         "cannot be read beforehand. None is recorded, and every connection to the server is refused until "
                         f"one is. To record it, {by_hand}")
    if not presented:
        raise Unrecorded(f"ssh-keyscan got no SSH host key from {host} on port {port}, so none is recorded, and every "
                         "connection to the server is refused until one is. Check the address, that the server is running, "
                         f"and the provider's firewall. If ssh itself reaches the server, {by_hand}")
    if recorded and not set(recorded) & set(presented):
        return 1, (f"{path} holds an SSH host key for {name} with the fingerprint {shown(recorded)}, "
                   f"and the server now presents {shown(presented)}. If you have reinstalled the server, or rented a new "
                   f"one at the same address, or if this run has just replaced the server's keys, run ssh-keygen -R {shlex.quote(name)} -f {shlex.quote(path)}, and then run "
                   "the same command again. Otherwise do not continue, and ask your provider which server answers.")
    if recorded:
        return 0, (f"The server at {host} presents the SSH host key that {path} holds for {name}: "
                   f"{shown([k for k in recorded if k in presented])}.")
    record(path, name, presented)
    return 0, (f"The SSH host key of the server at {host} is recorded in {path} for {name} on first contact: "
               f"{shown(presented)}. Compare it with the fingerprint that your provider shows, if it shows one.")


def main(argv):
    ap = argparse.ArgumentParser(prog="first-contact.py")
    ap.add_argument("--port", default="")
    ap.add_argument("address")
    ap.add_argument("alias", nargs="?")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")
    try:
        first = place(args.address, args.port)
        rc, line = contact(args.address, *first)
        if rc == 0 and args.alias:
            other = place(args.alias, "")
            if other[0] == first[0] and other[2:4] != first[2:4]:
                rc, more = contact(args.alias, *other)
                line = more if rc else f"{line} {more}"
    except Unrecorded as e:
        rc, line = 2, " ".join(str(e).split())
    print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
