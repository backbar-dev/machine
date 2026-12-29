#!/usr/bin/env bash
# check-inventory.sh -- check a server repo's tracked inventory.
#
# The server's inventory lives in the repo as ansible/inventory.yml (tracked,
# no secrets), with the play's secret variables in secrets/host/vars.env.sops
# (docs/05 "Where the inventory lives", docs/13). The box's own vps-host-apply
# runs the site play from both, so the checks here are the ones that would
# otherwise surface only as a failed play at night:
#
#   - ansible/ holds only the files listed in the check below. Ansible also
#     loads host_vars/ and group_vars/ from beside the inventory, and nothing
#     else here reads those, so every host setting stays in the one file that
#     is judged;
#   - the inventory is a plain file: not executable, and without a "#!" line;
#   - of Ansible's own ansible_* settings it holds only the ones a server needs
#     to be reached (ANSIBLE_NAMES below), wherever they are written;
#   - the inventory is a plain YAML inventory (no inventory plugin), and every
#     host has the variables the site play requires, or their explicit
#     opt-outs (the "fail-fast" list in docs/12), counting the names in the
#     secret file as set;
#   - every value is a literal: no Jinja lookup, query or template expression,
#     which would run on the box as root in an on-box play (the -c local
#     footgun in docs/05);
#   - every name and value is a single line and does not end in a backslash;
#   - no secret-shaped variable or value sits in the tracked file: a name such
#     as *_token, *_secret*, *_password, *_access_key*, or a value that looks
#     like a private key, an AWS key id, an ntfy or GitHub token, or a URL
#     with a password in it;
#   - the secret file holds only credentials and private addresses
#     (SECRET_FILE_NAMES below), and nothing the inventory also sets.
#
#   bash scripts/check-inventory.sh             check, exit 1 on a problem,
#                                               3 for one that no play may
#                                               run with, so that the box does
#                                               not let --notes-done waive it
#
# A repo without ansible/inventory.yml passes with a note: the inventory
# then lives on an operator's laptop and the box cannot apply its own host
# layer.
set -euo pipefail

ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
INV="$ROOT_DIR/ansible/inventory.yml"
SECRETS="$ROOT_DIR/secrets/host/vars.env.sops"

if [[ ! -f "$INV" ]]; then
  echo "check-inventory: no ansible/inventory.yml; the inventory is kept off the repo, so this server cannot apply its own host layer (docs/12)."
  exit 0
fi

# What a server repo may hold under ansible/: its inventory, the files the
# server template puts there, an operator's own ansible/hosts, a .bak of either
# inventory, and notes, none of which Ansible reads by itself. This is an
# allow list, so a place Ansible learns to load settings or code from later is
# refused too. A file counts by being there, whether or not it has changed.
python3 -I - "$ROOT_DIR/ansible" <<'PY' || exit 3
import os
import re
import stat
import sys

root = sys.argv[1]
ALLOWED = re.compile(r"(inventory\.yml|hosts)(\.bak|\.example)?|audit-exceptions\.yml|backup\.yml|[A-Za-z0-9_-]+\.md|\.gitkeep|\.gitignore|\.DS_Store")


def files(path):
    """The files under a directory (links are not followed), or the path."""
    found = []
    if os.path.isdir(path) and not os.path.islink(path):
        for base, dirs, names in os.walk(path):
            found += [os.path.join(base, n) for n in names + [d for d in dirs if os.path.islink(os.path.join(base, d))]]
    return sorted(found) or [path]


if os.path.islink(root):
    bad = [root]
else:
    bad = [f for name in sorted(os.listdir(root))
           if not (ALLOWED.fullmatch(name) and stat.S_ISREG(os.lstat(os.path.join(root, name)).st_mode))
           for f in files(os.path.join(root, name))]
if bad:
    # Printable ASCII only, and short: this line goes into an alert.
    shown = [re.sub(r"[^ -~]", "?", "ansible" + f[len(root):])[:120] for f in bad[:3]]
    more = f" and {len(bad) - 3} more" if len(bad) > 3 else ""
    print(f"check-inventory: the server repository holds {', '.join(shown)}{more}, which this check does not know, and Ansible could "
          "load host settings from there that nothing has judged. Move each setting into ansible/inventory.yml, where it is judged, "
          "and take everything else out of ansible/ (docs/05, \"Where the inventory lives\")", file=sys.stderr)
    sys.exit(1)
PY

# The mode itself is read, because -x is false on a filesystem mounted noexec.
if [[ -n "$(find "$INV" \( -perm -u+x -o -perm -g+x -o -perm -o+x \))" ]] || [[ "$(head -c 2 "$INV" | tr -d '\0')" == '#!' ]]; then
  echo "check-inventory: ansible/inventory.yml must be a plain YAML file. Remove its executable bit (git update-index --chmod=-x ansible/inventory.yml) and any first line that starts with #!" >&2
  exit 3
fi
# -I keeps Python from importing a module out of the current directory. It also
# hides PyYAML installed with pip --user on a laptop, so that is added back.
python3 -I -c 'import site, sys; sys.path.append(site.getusersitepackages()); import yaml' 2>/dev/null || { echo "check-inventory: python3 needs PyYAML (apt install python3-yaml)" >&2; exit 2; }

python3 -I - "$INV" "$SECRETS" <<'PY'
import datetime
import os
import re
import site
import sys

sys.path.append(site.getusersitepackages())
import yaml


def refuse(msg):
    print(f"check-inventory: {msg}", file=sys.stderr)
    sys.stderr.flush()
    os._exit(3)


# A check that stops part-way has judged nothing, so no play may run.
sys.excepthook = lambda kind, e, tb: refuse(
    f"the check could not finish reading ansible/inventory.yml ({kind.__name__}); compare its layout with the inventory example")

inv_path, secrets_path = sys.argv[1], sys.argv[2]
errors = []
never = []  # what no play may run with, even when a person asks for it

# Every name the inventory examples, the docs and provision.sh use.
ANSIBLE_NAMES = ("ansible_host", "ansible_user", "ansible_port", "ansible_ssh_private_key_file", "ansible_python_interpreter")
# Credentials and private addresses of the roles that take them.
SECRET_FILE_NAMES = re.compile(
    r"(notify|log_export|availability_fetch)_([a-z0-9_]+_)?(token|password|access_key_id|secret_access_key|url|s3_uri)"
    r"|deploy_push_trigger_(token|url)|log_export_s3_uri")


def err(msg):
    errors.append(msg)


class Loader(yaml.SafeLoader):
    pass


# Refuse YAML tags such as !vault or !unsafe: an inventory here is plain data.
def no_tags(loader, suffix, node):
    raise yaml.constructor.ConstructorError(None, None, f"YAML tag !{suffix} is not allowed", node.start_mark)


Loader.add_multi_constructor("!", no_tags)
# Accept only plain YAML values.
for _t in ("binary", "omap", "pairs", "set"):
    Loader.add_constructor("tag:yaml.org,2002:" + _t, lambda l, n: no_tags(l, "!" + n.tag.rsplit(":", 1)[1], n))

try:
    with open(inv_path, encoding="utf-8") as f:
        doc = yaml.load(f, Loader=Loader)
except (OSError, yaml.YAMLError) as e:
    print(f"check-inventory: ansible/inventory.yml is not readable YAML: {' '.join(str(e).split())}", file=sys.stderr)
    sys.exit(3)

if not isinstance(doc, dict):
    print("check-inventory: ansible/inventory.yml must be a YAML inventory (a mapping of groups)", file=sys.stderr)
    sys.exit(3)


def strings(v, within=()):
    """Every string in a value; only plain YAML values are accepted."""
    if isinstance(v, str):
        yield v
    elif isinstance(v, (dict, list)):
        if id(v) in within:
            refuse("ansible/inventory.yml has a value that contains itself; write the value out in full")
        within += (id(v),)
        for x in v:
            yield from strings(x, within)
            if isinstance(v, dict):
                yield from strings(v[x], within)
    elif v is not None and not isinstance(v, (bool, int, float, datetime.date)):
        refuse(f"ansible/inventory.yml has a value of a kind the check does not read ({type(v).__name__}); use text, numbers, lists and mappings")


for _ in strings(doc):  # the whole file, before anything else reads it
    pass

NOT_ONE_LINE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def single_lines(node, where=""):
    """Every name and value is one line, and none ends in a backslash. A block
    scalar's closing line break is allowed."""
    if isinstance(node, dict):
        for k, v in node.items():
            at = f"{where}.{str(k)[:80]}".lstrip(".")
            if NOT_ONE_LINE.search(str(k)):
                never.append(f"ansible/inventory.yml: the name {at!a} is not a single line; write it on one line, without control characters (docs/05)")
            if str(k).rstrip().endswith("\\"):
                never.append(f"ansible/inventory.yml: the name {at!a} may not end in a backslash (docs/05)")
            single_lines(v, at)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            single_lines(v, f"{where}[{i}]")
    elif isinstance(node, str):
        if NOT_ONE_LINE.search(node[:-1] if node.endswith("\n") else node):
            never.append(f"ansible/inventory.yml: the value of {where!a} is not a single line; write it on one line, without control characters (docs/05)")
        if node.rstrip().endswith("\\"):
            never.append(f"ansible/inventory.yml: the value of {where!a} may not end in a backslash (docs/05)")


single_lines(doc)


def ansible_names(node):
    """Refuse any ansible_* key a server does not need, at every level."""
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str) and k.strip().lower().lstrip("_").startswith("ansible_"):
                if k not in ANSIBLE_NAMES:
                    never.append(f"ansible/inventory.yml sets {k[:80]!a}. Of the ansible_* settings a server's inventory may hold only "
                                 f"{', '.join(ANSIBLE_NAMES)}; remove the others")
                elif k == "ansible_python_interpreter" and v != "/usr/bin/python3":
                    never.append("ansible/inventory.yml sets ansible_python_interpreter to something other than /usr/bin/python3; "
                                 "correct it or remove it")
            ansible_names(v)
    elif isinstance(node, list):
        for v in node:
            ansible_names(v)


ansible_names(doc)
if "plugin" in doc:
    never.append("ansible/inventory.yml names an inventory plugin; only a plain YAML inventory is allowed, since the box runs it as root")

# --- the secret file's variable names (plaintext in a SOPS dotenv file) ------
secret_names = set()
try:
    with open(secrets_path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            name = line.split("=", 1)[0].strip()
            if not name or name.startswith("#") or name.startswith("sops_") or "=" not in line:
                continue
            if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
                err(f"secrets/host/vars.env.sops line {n}: '{name}' is not a lower-case Ansible variable name")
            elif not SECRET_FILE_NAMES.fullmatch(name):
                err(f"secrets/host/vars.env.sops sets {name}, which is not one of the credentials or private addresses it may hold "
                    "(docs/05); a setting belongs in the tracked inventory, where it is judged")
            secret_names.add(name)
except FileNotFoundError:
    pass

# --- walk the groups ---------------------------------------------------------
hosts = {}  # host -> merged vars (group vars, then host vars)


def walk(name, group, inherited, seen):
    if name in seen:
        err(f"group {name} is its own descendant")
        return
    if group is None:
        group = {}
    if not isinstance(group, dict):
        err(f"group {name} is not a mapping")
        return
    for k in group:
        if k not in ("hosts", "vars", "children"):
            err(f"group {name} has an unknown key '{k}' (hosts, vars and children only)")
    gvars = group.get("vars") or {}
    if not isinstance(gvars, dict):
        err(f"group {name}: vars is not a mapping")
        gvars = {}
    merged = {**inherited, **gvars}
    for k in ("hosts", "children"):
        if not isinstance(group.get(k) or {}, dict):
            refuse(f"group {name}: {k} is not a mapping; write each name on its own line, followed by a colon")
    for h, hv in (group.get("hosts") or {}).items():
        hv = hv or {}
        if not isinstance(hv, dict):
            err(f"host {h} is not a mapping of variables")
            continue
        hosts[h] = {**hosts.get(h, {}), **merged, **hv}
    for c, cg in (group.get("children") or {}).items():
        walk(c, cg, merged, seen | {name})


for top, g in doc.items():
    if top != "plugin":
        walk(top, g, {}, set())

if not hosts:
    err("ansible/inventory.yml names no host")

# --- literal values, and nothing secret-shaped -------------------------------
SECRET_NAME = re.compile(r"(token|secret|password|passwd|passphrase|private_key|access_key|api_key|_key_id|credential)", re.I)
NOT_SECRET_NAME = re.compile(r"(_public_key|^ansible_ssh_private_key_file|_accept_none|_file)$")
SECRET_VALUE = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "a private key"),
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "an AWS access key id"),
    (re.compile(r"\btk_[a-z0-9]{29}\b"), "an ntfy access token"),
    (re.compile(r"\b(ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}"), "a GitHub token"),
    (re.compile(r"\bAGE-SECRET-KEY-(PQ-)?1[0-9A-Z]+"), "an age secret key"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), "a URL with a password in it"),
]
TEMPLATE = re.compile(r"\{\{|\{%|lookup\s*\(|query\s*\(|^\s*#jinja2:")


def scan_vars(where, vs):
    for k, v in vs.items():
        if not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            err(f"{where}: '{k}' is not a variable name")
            continue
        if SECRET_NAME.search(k) and not NOT_SECRET_NAME.search(k):
            err(f"{where}: {k} looks like a secret; move it to secrets/host/vars.env.sops")
        for s in strings(v):
            if TEMPLATE.search(s):
                never.append(f"{where}: {k} is a template or lookup; inventory values must be literal, because an on-box play would evaluate them as root")
            for rx, what in SECRET_VALUE:
                if rx.search(s):
                    err(f"{where}: the value of {k} looks like {what}; move it to secrets/host/vars.env.sops")


def scan_group(name, group):
    if not isinstance(group, dict):
        return
    if isinstance(group.get("vars"), dict):
        scan_vars(f"group {name}", group["vars"])
    for h, hv in (group.get("hosts") or {}).items():
        if isinstance(hv, dict):
            scan_vars(f"host {h}", hv)
    for c, cg in (group.get("children") or {}).items():
        scan_group(c, cg)


for top, g in doc.items():
    if top != "plugin":
        scan_group(top, g)

# --- the variables the site play needs ---------------------------------------
def val(vs, k, default=None):
    return vs.get(k, default)


def on(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("true", "yes", "1", "on")


ACCESS_EXCEPTIONS = ("unrestricted-deploy", "unsigned-deploy", "checkout-layout", "shared-admin-key")


def present(vs, k):
    if k in secret_names:
        return True
    v = vs.get(k)
    return v is not None and v != "" and v != []


for h, vs in sorted(hosts.items()):
    where = f"host {h}"
    both = sorted(secret_names & set(vs))
    for k in both:
        err(f"{where}: {k} is set both in the inventory and in secrets/host/vars.env.sops")
    if not present(vs, "ansible_host"):
        err(f"{where}: ansible_host is not set")
    if val(vs, "provision_data_class") not in ("public", "personal", "health"):
        err(f"{where}: provision_data_class must be public, personal or health (docs/03, Step 1)")
    key = val(vs, "deploy_user_public_key", "")
    if not (isinstance(key, str) and re.match(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-\S+|sk-\S+) \S+", key.strip())):
        err(f"{where}: deploy_user_public_key must be the literal deploy public key; its default reads a file on the controller, which an on-box play does not have")
    if (not present(vs, "notify_deadman_url") and not on(val(vs, "notify_heartbeat_cloudwatch", False))
            and not on(val(vs, "notify_deadman_accept_none", False))):
        err(f"{where}: set notify_heartbeat_cloudwatch: true (scripts/heartbeat-setup.py), or notify_deadman_url, "
            "or notify_deadman_accept_none: true")
    if on(val(vs, "notify_heartbeat_cloudwatch", False)):
        for k in ("notify_heartbeat_aws_access_key_id", "notify_heartbeat_aws_secret_access_key"):
            if not present(vs, k):
                err(f"{where}: notify_heartbeat_cloudwatch is true but {k} is not set (it belongs in secrets/host/vars.env.sops)")
    if not present(vs, "notify_ntfy_url") and not on(val(vs, "notify_alerts_accept_none", False)):
        err(f"{where}: set notify_ntfy_url, or notify_alerts_accept_none: true")
    if on(val(vs, "log_export_enabled", True)):
        if not present(vs, "log_export_s3_uri") and not on(val(vs, "log_export_accept_none", False)):
            err(f"{where}: set log_export_s3_uri, or log_export_accept_none: true")
        if present(vs, "log_export_s3_uri"):
            for k in ("log_export_aws_access_key_id", "log_export_aws_secret_access_key"):
                if not present(vs, k):
                    err(f"{where}: log_export_s3_uri is set but {k} is not (it belongs in secrets/host/vars.env.sops)")
    # The secure posture is the default; a weaker setting needs a named
    # exception with a reason (docs/08, "Declared access exceptions").
    restricted = on(val(vs, "deploy_restricted_mode", True))
    release_tree = on(val(vs, "deploy_release_tree", True))
    signed = on(val(vs, "deploy_verify_signature", True))
    declared = val(vs, "deploy_access_exceptions", []) or []
    names = set()
    if not isinstance(declared, list):
        err(f"{where}: deploy_access_exceptions must be a YAML list of entries with a name and a reason")
        declared = []
    for e in declared:
        n = e.get("name") if isinstance(e, dict) else None
        r = e.get("reason") if isinstance(e, dict) else None
        if n not in ACCESS_EXCEPTIONS:
            err(f"{where}: deploy_access_exceptions has an entry named {n!r}; the names are {', '.join(ACCESS_EXCEPTIONS)}")
        elif not (isinstance(r, str) and len(r.strip()) >= 10):
            err(f"{where}: the access exception {n} needs a reason of at least a short sentence")
        else:
            names.add(n)
    # No drill-box exemption: the inventory alone cannot say a server is
    # disposable, so a drill declares its exceptions like any other server.
    if on(val(vs, "vps_drill_box", False)) and str(val(vs, "deploy_branch", "main")) == "main":
        err(f"{where}: vps_drill_box is true on the main branch. A drill box deploys its own drill branch (deploy_branch), never main")
    for old in ("deploy_admin_key_allow_shared", "deploy_restricted_checkout_ok", "deploy_restricted_unsigned_ok"):
        if on(val(vs, old, False)):
            err(f"{where}: {old} no longer has any effect. Declare the matching exception in deploy_access_exceptions "
                "(shared-admin-key, checkout-layout or unsigned-deploy) with a reason, or remove it")
    admin = val(vs, "deploy_admin_public_key", "")
    admin = admin.strip() if isinstance(admin, str) else ""
    if not admin:
        err(f"{where}: set deploy_admin_public_key to a dedicated admin public key, one that differs from deploy_user_public_key")
    elif admin == key.strip() and "shared-admin-key" not in names:
        err(f"{where}: deploy_admin_public_key is the same key as deploy_user_public_key, so one stolen key is passwordless root. "
            "Set a dedicated admin key, or declare the exception shared-admin-key with a reason in deploy_access_exceptions")
    if not restricted and "unrestricted-deploy" not in names:
        err(f"{where}: deploy_restricted_mode is false, which leaves deploy with passwordless root and the docker group. "
            "Remove that setting, or declare the exception unrestricted-deploy with a reason in deploy_access_exceptions")
    if not release_tree and "checkout-layout" not in names:
        err(f"{where}: deploy_release_tree is false, which lets the deploy account steer what root runs. "
            "Remove that setting, or declare the exception checkout-layout with a reason in deploy_access_exceptions")
    if not signed and "unsigned-deploy" not in names:
        err(f"{where}: deploy_verify_signature is false, so root would run an unreviewed commit. "
            "Remove that setting, or declare the exception unsigned-deploy with a reason in deploy_access_exceptions")
    if restricted and val(vs, "ansible_user", "") == "deploy":
        err(f"{where}: in restricted mode the plays connect as admin; set ansible_user: admin")
    if release_tree and not present(vs, "deploy_repo_url"):
        err(f"{where}: the release tree needs deploy_repo_url, the server repo's SSH address")
    if signed:
        signers = val(vs, "deploy_allowed_signers", [])
        if not isinstance(signers, list):
            err(f"{where}: deploy_allowed_signers must be a YAML list of allowed-signers lines")

for e in list(dict.fromkeys(never)) + errors:
    print(f"check-inventory: {e}", file=sys.stderr)
if never:
    sys.exit(3)
if errors:
    sys.exit(1)
print(f"check-inventory: OK ({len(hosts)} host(s); {len(secret_names)} secret variable name(s))")
PY
