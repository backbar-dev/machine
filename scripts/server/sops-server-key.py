#!/usr/bin/env python3
"""sops-server-key.py — put a server's age key on every server rule in .sops.yaml.

Usage: sops-server-key.py SOPS_YAML NEW_SERVER_PUBLIC_KEY

provision.sh and restore.sh call this through rekey_secrets_to_box
(lib/orchestrate.sh) once bootstrap has made the box's age key. Every rule
except the recovery rule is a server rule: the general secrets rule, and the
secrets/host/ rule that newer repos carry. The recovery rule names the owner
and recovery keys and never the server's, so a key on a server rule that the
recovery rule does not carry is the old server's key.

On each server rule the script:
  - replaces a "<server public key>" placeholder with the new key (a new repo);
  - replaces the old server's key with the new key (a rebuild);
  - adds the new key in front of the others when the rule has no server key
    yet (a new repo whose rules name only the owner and recovery keys).
It also updates the abbreviated key in the header comment ("age1krx8gn…").

It prints one word (present, placeholder, replaced or added, joined with
"+" when rules differ) or a line starting "error:" and leaves the file
unchanged. The exit status is 0 either way; the caller reads the word.
"""
import re
import sys

# An age public key: a hybrid post-quantum key (age1pq1..., about 1,960
# characters) or a classical X25519 key (62 characters). The hybrid form is
# tried first, and a classical match must end where the key ends, so the
# first 62 characters of a hybrid key are never read as a classical one.
KEY = re.compile(r"age1pq1[02-9ac-hj-np-z]{1000,}|age1[02-9ac-hj-np-z]{58}(?![0-9a-z])")
RULE = re.compile(r"(?m)^\s*-\s+path_regex:")
PLACEHOLDER = "<server public key>"


def main(argv):
    if len(argv) != 2:
        print("error: usage: sops-server-key.py SOPS_YAML NEW_SERVER_PUBLIC_KEY")
        return
    path, pub = argv
    if not KEY.fullmatch(pub):
        print("error: the new server key is not an age public key")
        return
    text = open(path).read()

    starts = [m.start() for m in RULE.finditer(text)] + [len(text)]
    rules = [(starts[i], starts[i + 1]) for i in range(len(starts) - 1)]
    if not rules:
        print("error: .sops.yaml has no creation rules")
        return

    def head(r):
        return text[r[0]:r[1]].split("\n", 1)[0]

    def keys(seg):
        # Comment lines are skipped: the header names keys by their first
        # characters only, and a rule's comment may quote one.
        body = "\n".join(l for l in seg.splitlines() if not l.lstrip().startswith("#"))
        return KEY.findall(body)

    recovery = [r for r in rules if "recovery" in head(r)]
    servers = [r for r in rules if "recovery" not in head(r)]
    if not servers:
        print("error: .sops.yaml has no secrets rule besides the recovery rule")
        return
    rec_keys = set()
    for r in recovery:
        rec_keys |= set(keys(text[r[0]:r[1]]))

    old = set()
    for r in servers:
        old |= {k for k in keys(text[r[0]:r[1]]) if k not in rec_keys and k != pub}
    if not recovery and old:
        print("error: .sops.yaml has no recovery rule, so the server key cannot be told from the owner and recovery keys")
        return
    if len(old) > 1:
        print("error: the secrets rules carry more than one key that is not on the recovery rule, so the old server key cannot be told apart")
        return
    old_key = next(iter(old), None)

    hows = []
    out = []
    pos = 0
    for r in servers:
        seg = text[r[0]:r[1]]
        if PLACEHOLDER in seg:
            seg = seg.replace(PLACEHOLDER, pub, 1)
            how = "placeholder"
        elif pub in keys(seg) and old_key and old_key in seg:
            print(f"error: the rule '{head(r).strip()}' names both the new and the old server key")
            return
        elif pub in keys(seg):
            how = "present"
        elif old_key and old_key in seg:
            seg = seg.replace(old_key, pub)
            how = "replaced"
        else:
            ks = keys(seg)
            if not ks:
                print(f"error: the rule '{head(r).strip()}' names no keys")
                return
            i = seg.index(ks[0])
            line_start = seg.rfind("\n", 0, i) + 1
            indent = seg[line_start:i]
            sep = ",\n" + indent if indent.strip() == "" else ","
            seg = seg[:i] + pub + sep + seg[i:]
            how = "added"
        out.append(text[pos:r[0]])
        out.append(seg)
        pos = r[1]
        hows.append(how)
    out.append(text[pos:])
    new = "".join(out)

    # The header comment names each key by its first ten characters.
    if old_key:
        first = starts[0]
        new = new[:first].replace(old_key[:10] + "…", pub[:10] + "…") + new[first:]

    if new != text:
        open(path, "w").write(new)
    print("+".join(sorted(set(hows))))


if __name__ == "__main__":
    main(sys.argv[1:])
