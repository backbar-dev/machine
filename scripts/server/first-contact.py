#!/usr/bin/env python3
"""first-contact.py: record a server's SSH host keys the first time that this
computer meets the server, and refuse a changed key afterwards.

    first-contact.py [--port PORT] ADDRESS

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
address ("ssh -G"), because an ssh_config can move both.

The reason or the result is one line on standard output. Exit status: 0
recorded or already known, 1 changed, 2 the server or ssh gave no answer.
"""

import argparse
import base64
import hashlib
import os
import shlex
import subprocess
import sys

KINDS = "ed25519,ecdsa,rsa"


def run(*cmd):
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: {e}")


def keys_in(text):
    """The "type key" of every entry that ssh-keyscan or ssh-keygen -F prints."""
    rows = [ln.split() for ln in text.splitlines() if ln and not ln.startswith(("#", "@"))]
    return [" ".join(r[1:3]) for r in rows if len(r) >= 3]


def fingerprint(key):
    digest = hashlib.sha256(base64.b64decode(key.split()[1])).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def shown(keys):
    """The fingerprints, each with its kind, ED25519 first."""
    names = {"ssh-ed25519": "ED25519", "ssh-rsa": "RSA"}
    kinds = sorted((names.get(k.split()[0], "ECDSA"), fingerprint(k)) for k in set(keys))
    return ", ".join(f"{fp} ({kind})" for kind, fp in sorted(kinds, key=lambda k: k[0] != "ED25519"))


def place(address, port):
    """The host and port that ssh connects to for the address, and the file
    and the name that it looks the server's key up by."""
    p = run("ssh", "-G", *(["-p", port] if port else []), address)
    if p.returncode != 0:
        raise OSError(f"ssh cannot read its settings on this computer: {p.stderr.strip()}")
    conf = {}
    for line in p.stdout.splitlines():
        key, _, value = line.partition(" ")
        conf.setdefault(key.lower(), value.strip())
    host = conf.get("hostname") or address
    port = port or conf.get("port") or "22"
    name = conf.get("hostkeyalias", "")
    if name.lower() in ("", "none"):
        name = host if port == "22" else f"[{host}]:{port}"
    # ssh prints its files unquoted, so a path with a space is the first run of
    # words that names a file.
    words = (conf.get("userknownhostsfile") or "~/.ssh/known_hosts").split(" ")
    runs = [os.path.expanduser(" ".join(words[:n])) for n in range(1, len(words) + 1)]
    path = next((r for r in runs if os.path.isfile(r)), runs[0])
    if words[0].lower() == "none" or os.path.realpath(path) == os.path.realpath(os.devnull):
        raise OSError(f"ssh keeps no known_hosts file for {address} on this computer (UserKnownHostsFile {words[0]})")
    return host, port, path, name


def main(argv):
    ap = argparse.ArgumentParser(prog="first-contact.py")
    ap.add_argument("--port", default="")
    ap.add_argument("address")
    args = ap.parse_args(argv)
    try:
        host, port, path, name = place(args.address, args.port)
    except OSError as e:
        print(e)
        return 2
    recorded = keys_in(run("ssh-keygen", "-F", name, "-f", path).stdout) if os.path.isfile(path) else []
    scan = run("ssh-keyscan", "-T", "5", *(["-p", port] if port != "22" else []), "-t", KINDS, host)
    presented = keys_in(scan.stdout)
    if not presented:
        print(f"The server at {host} presented no SSH host key on port {port}.")
        return 2
    if recorded and not set(recorded) & set(presented):
        print(f"{path} holds an SSH host key for {name} with the fingerprint {shown(recorded)}, "
              f"and the server now presents {shown(presented)}. If you have reinstalled the server, or rented a new "
              f"one at the same address, run ssh-keygen -R {shlex.quote(name)} -f {shlex.quote(path)}, and then run "
              "the same command again. Otherwise do not continue, and ask your provider which server answers.")
        return 1
    if recorded:
        print(f"The server at {host} presents the SSH host key that {path} holds for it: "
              f"{shown([k for k in recorded if k in presented])}.")
        return 0
    os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
    with open(os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600), "a+", encoding="utf-8") as f:
        f.seek(0)
        text = f.read()
        if text and not text.endswith("\n"):
            f.write("\n")
        f.writelines(f"{name} {k}\n" for k in presented)
    print(f"The SSH host key of the server at {host} is recorded in {path} on first contact: {shown(presented)}. "
          "Compare it with the fingerprint that your provider shows, if it shows one.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
