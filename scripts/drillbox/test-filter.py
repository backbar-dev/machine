#!/usr/bin/env python3
"""Choose which files `drillbox test` may send to a test box.

Reads NUL-separated repository-relative paths on stdin and writes the
permitted ones, NUL-separated, to stdout. Each refused path goes to stderr
with its reason. Usage: test-filter.py ROOT

A path is refused when it is, or sits under, anything that holds a secret:
.env files, SOPS files, a secrets/ directory, SSH, cloud and GnuPG
directories, key and certificate files, credential files, and a file that
begins with a private-key header. A symlink that points outside ROOT is
refused too. The one exception is .drillbox-allow in ROOT: it lists exact
paths of tracked test fixtures (a throwaway key a test needs, for example),
one a line, with # comments. It cannot allow a .env file or anything under
.ssh, .aws or .gnupg.
"""
import fnmatch
import os
import sys

DIRS = {"secrets", ".ssh", ".aws", ".gnupg", ".claude", ".git", ".kube", ".docker"}
NAMES = [
    ".env", ".env.*", "*.sops", "*.sops.*", "*.pem", "*.key", "*.p12", "*.pfx",
    "*.age", "*.kdbx", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    "keys.txt", ".netrc", "_netrc", ".git-credentials", ".npmrc", ".pypirc",
    "credentials", "credentials.json", "hcloud-token*", "*.tfstate", "*.tfvars",
]
HARMLESS = {".env.example", ".env.sample", ".env.template", ".env.dist"}
NEVER_ALLOWED_DIRS = {".ssh", ".aws", ".gnupg"}
PEM = (b"-----BEGIN OPENSSH PRIVATE KEY", b"-----BEGIN RSA PRIVATE KEY", b"-----BEGIN EC PRIVATE KEY",
       b"-----BEGIN DSA PRIVATE KEY", b"-----BEGIN PRIVATE KEY", b"-----BEGIN ENCRYPTED PRIVATE KEY",
       b"-----BEGIN PGP PRIVATE KEY")


def reason(rel, root):
    parts = rel.split("/")
    for d in parts[:-1]:
        if d in DIRS:
            return "under a %s/ directory" % d
    base = parts[-1]
    if base in HARMLESS:
        pass
    else:
        for pat in NAMES:
            if fnmatch.fnmatch(base, pat):
                return "its name matches %s" % pat
    full = os.path.join(root, rel)
    if os.path.islink(full):
        target = os.path.realpath(full)
        if not (target == root or target.startswith(root + os.sep)):
            return "a symlink that points outside the repository"
        return None
    try:
        with open(full, "rb") as f:
            head = f.read(64)
    except OSError:
        return None
    if head.startswith(PEM):
        return "it begins with a private-key header"
    return None


def load_allow(root):
    allowed = set()
    try:
        lines = open(os.path.join(root, ".drillbox-allow"), encoding="utf-8").read().splitlines()
    except OSError:
        return allowed
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split("/")
        base = parts[-1]
        if (line.startswith("/") or ".." in parts or any(c in line for c in "*?[")
                or base == ".env" or (base.startswith(".env.") and base not in HARMLESS)
                or any(d in NEVER_ALLOWED_DIRS for d in parts[:-1])):
            sys.stderr.write("drillbox: .drillbox-allow entry %r is not allowed and is ignored\n" % line)
            continue
        allowed.add(line)
    return allowed


def main():
    root = os.path.realpath(sys.argv[1])
    allow = load_allow(root)
    for raw in sys.stdin.buffer.read().split(b"\0"):
        if not raw:
            continue
        rel = os.fsdecode(raw)
        if rel in allow:
            sys.stdout.buffer.write(raw + b"\0")
            continue
        why = reason(rel, root)
        if why:
            sys.stderr.write("refused\t%s\t%s\n" % (rel, why))
        elif os.path.lexists(os.path.join(root, rel)):
            sys.stdout.buffer.write(raw + b"\0")


main()
