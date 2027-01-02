#!/usr/bin/env python3
"""check-ownership.py -- build a server's ownership register and check it.

Handing a Backbar estate over takes two steps: share one password-manager
vault with the successor, and make the successor an owner of the GitHub
organisation (docs/handover.md). The register says what the vault must
hold and what each app depends on. Nobody writes it by hand; this script
builds it from two kinds of file in the server repository.

  vault.yaml       at the root: which vault, who it is shared with, and the
                   vault item for each of the platform's fixed items (the
                   recovery key, the GitHub owner, the registrar, DNS, the
                   VPS provider, the cloud administrator, the signing key, the
                   admin SSH key, the gateway administrator and ntfy).
                   It also lists the estate's domains (domains:), the credentials
                   outside any app's file (secrets:, for secrets/host/,
                   secrets/backup/ and the like), and the GitHub Actions secrets
                   its workflows use (workflow_secrets:).
  apps/<app>/accounts.yaml
                   the app's outside accounts (provider, purpose, the
                   settings that hold the credential, who owns and pays for
                   it, and its vault item), and the secrets the app makes for
                   itself, which need no account.

Both name vault items by reference only, never a value. Everything else a
successor needs comes from the repository and the recovery key.

    python3 scaffold/scripts/server/check-ownership.py              check, warnings only
    python3 scaffold/scripts/server/check-ownership.py --register   print the register
    python3 scaffold/scripts/server/check-ownership.py --json       register and results, for a monitor
    python3 scaffold/scripts/server/check-ownership.py --strict     exit 1 on any finding
    python3 scaffold/scripts/server/check-ownership.py --enforce-secret-register
                                                                     the secret findings become errors

Errors are faults in the files: a missing or unknown field, a value outside
the allowed set, a malformed date or op:// reference, and anything that
looks like a credential's value. Errors exit 1.

Findings describe the estate: a fixed item with no vault item, a vault shared
with fewer than two people, an app secret in secrets/apps/ that no
accounts.yaml accounts for, a declared account with no vault item, an
account a person owns or pays for, a declared setting missing from the
secrets file, and a renewal date that has passed or falls due. Findings exit
0 unless --strict is given.

Every *.sops file under secrets/ is read, not only secrets/apps/<app>/.env.sops.
A credential-like setting in one that is not an app's .env.sops must appear in
vault.yaml under secrets (settings: names it, files: names a whole-file secret by
path). Every secrets.NAME a workflow in .github/workflows uses, other than
GITHUB_TOKEN, must appear in vault.yaml under workflow_secrets. Both findings
(undeclared-secret, undeclared-workflow-secret) are warnings for now, because
the server repositories have no registers yet; --enforce-secret-register turns
them into errors, and is the switch to use once they do.

No secrets file is decrypted: SOPS keeps the key names of a dotenv, YAML or JSON
file in the clear (NAME=ENC[...]), so the names are read as text. A whole-file
secret (SOPS binary format) has no key names, so its path stands for it. Nothing
in the files is evaluated or passed to a shell.

Exit status: 0 when there are no errors (and, with --strict, no findings),
1 when there are, 2 when a file cannot be read or PyYAML is missing.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - reported at run time
    yaml = None

# The vault items every Backbar estate has. A successor who holds these, and
# the repository, can regain everything else.
FIXED = (
    ("recovery-age-key", "The age recovery key, which opens every secret in the repository"),
    ("github-owner", "The GitHub organisation owner's login and its two-factor codes"),
    ("registrar", "The domain registrar's login"),
    ("dns", "The DNS provider's login"),
    ("vps-provider", "The VPS provider's login, which also opens the server's console"),
    ("cloud-admin", "The cloud account's root or administrator login, for backups, logs and email"),
    ("signing-key", "The deploy signing key, an SSH key listed in deploy_allowed_signers"),
    ("admin-ssh-key", "The SSH key for the server's admin account"),
    ("gateway-admin", "The sign-in gateway administrator's login and its TOTP"),
    ("ntfy", "The ntfy account or topic that receives the server's alerts"),
)
FIXED_IDS = [f[0] for f in FIXED]
OWNERS = ("organisation", "person", "unknown")
PAYERS = ("organisation", "person", "free", "unknown")
UNKNOWN = "unknown"

VAULT_TOP = {"version", "organisation", "vault", "reviewed", "items", "domains", "secrets", "workflow_secrets"}
VAULT_FIELDS = {"provider", "name", "shared_with"}
ITEM_FIELDS = {"vault", "op", "renews", "auto_renew", "totp", "reason", "notes"}
APP_TOP = {"accounts", "generated"}
ACCOUNT_FIELDS = {"provider", "purpose", "settings", "owner", "paid_by", "vault", "op", "renews", "auto_renew", "notes"}
SECRET_SETTING = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*\*?$")  # a YAML or JSON key may be lower case
ACCOUNT_REQUIRED = ("provider", "purpose", "settings", "owner", "paid_by")
DOMAIN_FIELDS = {"name", "renews", "auto_renew", "notes"}
SECRET_FIELDS = {"purpose", "settings", "files", "vault", "op", "renews", "auto_renew", "notes"}
WORKFLOW_SECRET_FIELDS = {"name", "purpose", "vault", "op", "renews", "auto_renew", "notes"}
DOMAIN_NAME = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
WORKFLOW_SECRET_USE = re.compile(r"\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)")
# The secrets a workflow always has, which no register needs to record.
BUILTIN_WORKFLOW_SECRETS = {"GITHUB_TOKEN"}
# Findings that --enforce-secret-register turns into errors.
SECRET_REGISTER_CODES = ("undeclared-secret", "undeclared-workflow-secret")
OP_REF = re.compile(r"^op://[^/]+/[^/]+(/[^/]+)+$")
SETTING = re.compile(r"^[A-Z_][A-Z0-9_]*\*?$")

# The shapes of credential values that must never reach these files. Public
# keys (age1..., ssh-ed25519 AAAA...) are not secret and are allowed.
CREDENTIAL_SHAPES = (
    ("an AWS access key id", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a GitHub token", re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("an age secret key", re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{20,}")),
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("an Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}")),
    ("a Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("an ntfy token", re.compile(r"\btk_[a-z0-9]{20,}")),
    ("a TOTP secret", re.compile(r"otpauth://|\bsecret=[A-Z2-7]{16,}")),
)
LONG_RUN = re.compile(r"[A-Za-z0-9+/=_-]{32,}")
PUBLIC_KEY = re.compile(r"^(age1[0-9a-z]{58}|AAAA[A-Za-z0-9+/]+=*)$")

# Key names in a SOPS dotenv file that hold a credential rather than a
# setting. Anything else (TZ, PUBLIC_URL, BACKUP_PATHS) is configuration.
CREDENTIAL_SETTING = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|_PASS$|_KEY$|_KEY_B64$|ACCESS_KEY_ID|API_KEY)", re.IGNORECASE)


def credential_shape(text: str) -> str | None:
    """Name the kind of credential value TEXT seems to contain, or None."""
    for label, pattern in CREDENTIAL_SHAPES:
        if pattern.search(text):
            return label
    for run in LONG_RUN.findall(text):
        if PUBLIC_KEY.match(run):
            continue
        if all(re.search(p, run) for p in (r"[a-z]", r"[A-Z]", r"[0-9]")):
            return "a long random-looking string"
    return None


def walk_strings(value, path):
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, inner in value.items():
            yield from walk_strings(inner, f"{path}.{key}")
    elif isinstance(value, list):
        for i, inner in enumerate(value):
            yield from walk_strings(inner, f"{path}[{i}]")


def as_date(value):
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value)
        except ValueError:
            return None
    return None


def sops_read(path: Path):
    """(names, whole_file) for a SOPS file: its key names, or True when it is a whole-file secret.

    A dotenv file keeps NAME=ENC[...] lines. A YAML or JSON file keeps its keys
    in the clear, under a sops: block of metadata that is left out. A file in
    SOPS binary format holds only a data key, so its path stands for it."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], False
    names = []
    for line in text.splitlines():
        m = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=", line)
        if m and not m.group(1).startswith("sops_"):
            names.append(m.group(1))
    if names or re.search(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*=", text, re.M):
        return names, False
    try:
        data = json.loads(text) if text.lstrip().startswith("{") else (yaml.safe_load(text) if yaml else None)
    except (ValueError, yaml.YAMLError if yaml else ValueError):
        data = None
    if not isinstance(data, dict):
        return [], False
    data = {k: v for k, v in data.items() if k != "sops"}

    def keys(value):
        if isinstance(value, dict):
            for k, v in value.items():
                if isinstance(k, str):
                    yield k
                yield from keys(v)
        elif isinstance(value, list):
            for v in value:
                yield from keys(v)

    found = list(dict.fromkeys(keys(data)))
    return ([], True) if found == ["data"] else (found, False)


def sops_names(path: Path):
    """The key names in a SOPS file, without its sops_ metadata."""
    return sops_read(path)[0]


def covers(patterns, name):
    """True when NAME is one of PATTERNS, where a trailing * matches a prefix."""
    return any(name == p or (p.endswith("*") and name.startswith(p[:-1])) for p in patterns)


class Report:
    def __init__(self):
        self.errors: list[str] = []
        self.findings: list[dict] = []

    def error(self, message):
        self.errors.append(message)

    def find(self, item, code, message):
        self.findings.append({"item": item, "code": code, "message": message})


def check_values(rep, where, data):
    for path, text in walk_strings(data, where):
        label = credential_shape(text)
        if label:
            rep.error(f"{path} looks like {label}. These files name vault items only; remove the value "
                      "and rotate the credential, because git history keeps it")


def names_vault_item(rep, label, entry):
    """Check an entry's vault and op fields; True when it names a vault item."""
    op = entry.get("op")
    if op is not None and (not isinstance(op, str) or not OP_REF.match(op)):
        rep.error(f"{label}: op must be a reference such as op://Vault/Item/field")
    vault = entry.get("vault")
    if vault in (None, "", UNKNOWN):
        return False
    if not isinstance(vault, str):
        rep.error(f"{label}: vault must be the vault item's title")
        return False
    return True


def check_renewal(rep, label, entry, today, days):
    renews = entry.get("renews")
    auto = entry.get("auto_renew", UNKNOWN)
    if auto not in (True, False, UNKNOWN):
        rep.error(f"{label}: auto_renew must be true, false or unknown")
    if renews is None or renews in ("never", UNKNOWN):
        return
    when = as_date(renews)
    if when is None:
        rep.error(f"{label}: renews must be a date (YYYY-MM-DD), never or unknown")
        return
    left = (when - today).days
    if left < 0:
        rep.find(label, "expired", f"{label} expired or was due for renewal on {when}.")
    elif left <= (7 if auto is True else days):
        how = "renews automatically" if auto is True else "must be renewed"
        rep.find(label, "renewal-due", f"{label} {how} on {when}, in {left} days.")


def entry_list(rep, label, value):
    """VALUE as a list of entries, or an error and an empty list."""
    if value is None:
        return []
    if not isinstance(value, list):
        rep.error(f"vault.yaml: {label} must be a list")
        return []
    return value


def check_domains(rep, value, today, days):
    """Check the domains: list. Each is a name or a mapping with name and renews."""
    out = []
    for i, e in enumerate(entry_list(rep, "domains", value)):
        where = f"vault.yaml domains[{i}]"
        entry = {"name": e} if isinstance(e, str) else e
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            rep.error(f"{where} must be a domain name, or a mapping with a name")
            continue
        for key in sorted(set(entry) - DOMAIN_FIELDS):
            rep.error(f"{where}: unknown field '{key}'")
        name = entry["name"].strip().lower()
        if not DOMAIN_NAME.match(name):
            rep.error(f"{where}: '{entry['name']}' is not a domain name")
            continue
        out.append({**entry, "name": name})
        label = f"domain {name}"
        # auDA publishes no expiry for .au names, so the watch needs the date from this file.
        if name.endswith(".au") and entry.get("renews") in (None, UNKNOWN):
            rep.find(label, "domain-needs-renews",
                     f"{label} is a .au name, whose registry publishes no expiry, so vault.yaml needs a renews: date for it.")
        check_renewal(rep, label, entry, today, days)
    return out


def check_outside_list(rep, value, today, days):
    """Check the secrets: list, which names credentials that live outside an app's file."""
    out = []
    for i, e in enumerate(entry_list(rep, "secrets", value)):
        where = f"vault.yaml secrets[{i}]"
        if not isinstance(e, dict):
            rep.error(f"{where} must be a mapping with purpose and settings or files")
            continue
        for key in sorted(set(e) - SECRET_FIELDS):
            rep.error(f"{where}: unknown field '{key}'")
        if not isinstance(e.get("purpose"), str) or not e["purpose"].strip():
            rep.error(f"{where}: 'purpose' is missing")
        settings, files = e.get("settings") or [], e.get("files") or []
        if not isinstance(settings, list) or not all(isinstance(x, str) and SECRET_SETTING.match(x) for x in settings):
            rep.error(f"{where}: settings must list setting names, such as AWS_SECRET_ACCESS_KEY")
            settings = []
        if not isinstance(files, list) or not all(isinstance(x, str) and x for x in files):
            rep.error(f"{where}: files must list paths, such as secrets/apps/authelia/config/oidc.pem.sops")
            files = []
        if not settings and not files:
            rep.error(f"{where}: name at least one setting or file")
        label = f"secrets: {e.get('purpose', i)}"
        if not names_vault_item(rep, where, e):
            rep.find(label, "no-vault-item", f"{label} names no vault item, so a successor cannot reach what it is for.")
        check_renewal(rep, label, e, today, days)
        out.append({**e, "settings": settings, "files": files})
    return out


def check_actions_list(rep, value, today, days):
    """Check the workflow_secrets: list of GitHub Actions secrets, each a name or a mapping."""
    out = []
    for i, e in enumerate(entry_list(rep, "workflow_secrets", value)):
        where = f"vault.yaml workflow_secrets[{i}]"
        entry = {"name": e} if isinstance(e, str) else e
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not SETTING.match(entry["name"]):
            rep.error(f"{where} must be a secret's name, or a mapping with a name such as RENOVATE_DISPATCH_TOKEN")
            continue
        for key in sorted(set(entry) - WORKFLOW_SECRET_FIELDS):
            rep.error(f"{where}: unknown field '{key}'")
        label = f"workflow secret {entry['name']}"
        if isinstance(e, dict) and not names_vault_item(rep, where, entry):
            rep.find(label, "no-vault-item", f"{label} names no vault item, so a successor cannot reach where it came from.")
        check_renewal(rep, label, entry, today, days)
        out.append(entry)
    return out


# The lists vault.yaml may carry beyond its fixed items: the key, then the
# function that checks it. The result is kept under the same key.
REGISTER_LISTS = (
    ("domains", check_domains),
    ("secrets", check_outside_list),
    ("workflow_secrets", check_actions_list),
)


def check_vault(rep, data, today, days):
    if not isinstance(data, dict):
        rep.error("vault.yaml must be a mapping with version, organisation, vault and items")
        return {"items": {}}
    check_values(rep, "vault.yaml", data)
    for key in sorted(set(data) - VAULT_TOP):
        rep.error(f"vault.yaml: unknown field '{key}'")
    if data.get("version") != 1:
        rep.error("vault.yaml: version must be 1")
    if not isinstance(data.get("organisation"), str) or not data["organisation"].strip():
        rep.error("vault.yaml: organisation must name the organisation the estate belongs to")

    vault = data.get("vault")
    if not isinstance(vault, dict):
        rep.error("vault.yaml: vault must give the password manager (provider), the vault's name and shared_with")
        vault = {}
    for key in sorted(set(vault) - VAULT_FIELDS):
        rep.error(f"vault.yaml: vault has an unknown field '{key}'")
    for key in ("provider", "name"):
        if not isinstance(vault.get(key), str) or not vault[key].strip():
            rep.error(f"vault.yaml: vault.{key} is missing")
    shared = vault.get("shared_with")
    if not isinstance(shared, list) or not all(isinstance(s, str) for s in shared):
        rep.error("vault.yaml: vault.shared_with must list the roles the vault is shared with")
        shared = []
    if len(shared) < 2:
        rep.find("vault", "single-holder",
                 "The vault is shared with fewer than two people, so the estate depends on one person.")

    reviewed = data.get("reviewed")
    if reviewed is not None and reviewed != UNKNOWN and as_date(reviewed) is None:
        rep.error("vault.yaml: reviewed must be a date (YYYY-MM-DD) or unknown")
    when = as_date(reviewed)
    if when is None:
        rep.find("vault", "not-reviewed", "Nobody has recorded checking the vault against vault.yaml (reviewed).")
    elif (today - when).days > 365:
        rep.find("vault", "review-stale",
                 f"The vault was last checked against vault.yaml on {when}, more than a year ago.")

    items = data.get("items")
    if not isinstance(items, dict):
        rep.error("vault.yaml: items must map each fixed item to its vault item")
        items = {}
    for key in sorted(set(items) - set(FIXED_IDS)):
        rep.error(f"vault.yaml: '{key}' is not one of the fixed items ({', '.join(FIXED_IDS)}); "
                  "an app's account belongs in apps/<app>/accounts.yaml")
    for fid in FIXED_IDS:
        entry = items.get(fid)
        if entry is None:
            rep.find(fid, "missing-vault-item", f"{fid}: vault.yaml names no vault item for it.")
            continue
        if not isinstance(entry, dict):
            rep.error(f"vault.yaml: {fid} must be a mapping with vault")
            continue
        for key in sorted(set(entry) - ITEM_FIELDS):
            rep.error(f"vault.yaml: {fid} has an unknown field '{key}'")
        if entry.get("vault") == "none":
            if not entry.get("reason"):
                rep.error(f"vault.yaml: {fid} says vault: none, which needs a reason")
            continue
        if not names_vault_item(rep, fid, entry):
            rep.find(fid, "missing-vault-item", f"{fid}: vault.yaml names no vault item for it.")
        if fid == "gateway-admin" and entry.get("totp") is not True:
            rep.find(fid, "no-totp",
                     "gateway-admin: vault.yaml does not record that the vault item holds the TOTP (totp: true).")
        check_renewal(rep, fid, entry, today, days)
    out = {"organisation": data.get("organisation"), "vault": vault, "items": items}
    for section, checker in REGISTER_LISTS:
        out[section] = checker(rep, data.get(section), today, days)
    return out


def check_app(rep, app, data, sops_file, today, days):
    label = f"apps/{app}/accounts.yaml"
    empty = {"accounts": [], "generated": [], "declared": []}
    if not isinstance(data, dict):
        rep.error(f"{label} must be a mapping with accounts and generated")
        return empty
    check_values(rep, label, data)
    for key in sorted(set(data) - APP_TOP):
        rep.error(f"{label}: unknown field '{key}'")
    accounts = data.get("accounts") or []
    generated = data.get("generated") or []
    if not isinstance(accounts, list):
        rep.error(f"{label}: accounts must be a list")
        accounts = []
    if not isinstance(generated, list) or not all(isinstance(g, str) and SETTING.match(g) for g in generated):
        rep.error(f"{label}: generated must list setting names, such as SECRET_KEY")
        generated = []
    present = sops_names(sops_file) if sops_file is not None else None
    declared = list(generated)
    for i, acct in enumerate(accounts):
        where = f"{label} accounts[{i}]"
        if not isinstance(acct, dict):
            rep.error(f"{where} must be a mapping")
            continue
        name = f"{app}: {acct.get('provider', f'accounts[{i}]')}"
        for key in sorted(set(acct) - ACCOUNT_FIELDS):
            rep.error(f"{where}: unknown field '{key}'")
        missing = [k for k in ACCOUNT_REQUIRED if k not in acct]
        for key in missing:
            rep.error(f"{where}: '{key}' is missing (write unknown if it is not known)")
        if missing:
            continue
        settings = acct["settings"]
        if not isinstance(settings, list) or not all(isinstance(s, str) and SETTING.match(s) for s in settings):
            rep.error(f"{where}: settings must list setting names, such as API_KEY")
            settings = []
        declared.extend(settings)
        if acct["owner"] not in OWNERS:
            rep.error(f"{where}: owner must be one of {', '.join(OWNERS)}")
        if acct["paid_by"] not in PAYERS:
            rep.error(f"{where}: paid_by must be one of {', '.join(PAYERS)}")
        if not names_vault_item(rep, where, acct):
            rep.find(name, "no-vault-item", f"{name} names no vault item, so a successor cannot reach the account.")
        if acct["owner"] == "person" or acct["paid_by"] == "person":
            rep.find(name, "held-by-person", f"{name} is owned or paid for by a person, so it leaves with that person.")
        elif UNKNOWN in (acct["owner"], acct["paid_by"]):
            rep.find(name, "unknown", f"{name}: nobody has recorded who owns or pays for it.")
        check_renewal(rep, name, acct, today, days)
        if present is not None:
            for s in settings:
                if not any(covers([s], p) for p in present):
                    rep.find(name, "missing-setting",
                             f"{name} declares {s}, which secrets/apps/{app}/.env.sops does not set.")
    return {"accounts": accounts, "generated": generated, "declared": declared}


# new-server's copies of a person's own keys (docs/09, "A lost computer").
SAVED_KEYS = {"ADMIN_SSH_KEY_B64", "SIGNING_SSH_KEY_B64", "OWNER_AGE_KEY_B64"}


def scan_other_secrets(rep, repo: Path, declared):
    """Every *.sops file under secrets/ except an app's .env.sops, against vault.yaml's secrets list."""
    root = repo / "secrets"
    if not root.is_dir():
        return
    patterns = [x for d in declared for x in d["settings"]]
    paths = [x for d in declared for x in d["files"]]
    for path in sorted(root.rglob("*.sops")):
        rel = path.relative_to(repo).as_posix()
        if re.fullmatch(r"secrets/apps/[^/]+/\.env\.sops", rel):
            continue
        names, whole = sops_read(path)
        if whole:
            if not covers(paths, rel):
                rep.find(rel, "undeclared-secret",
                         f"{rel} is a whole-file secret that vault.yaml lists nowhere under secrets (files).")
            continue
        for key in names:
            if CREDENTIAL_SETTING.search(key) and key not in SAVED_KEYS and not covers(patterns, key):
                rep.find(rel, "undeclared-secret",
                         f"{rel} sets {key}, which vault.yaml lists nowhere under secrets (settings).")


def scan_workflow_secrets(rep, repo: Path, declared):
    """Every secrets.NAME a workflow uses, against vault.yaml's workflow_secrets list."""
    wf = repo / ".github" / "workflows"
    if not wf.is_dir():
        return
    names = [w["name"] for w in declared]
    used: dict[str, str] = {}
    for path in sorted(list(wf.glob("*.yml")) + list(wf.glob("*.yaml"))):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            code = line.split("#", 1)[0]
            for name in WORKFLOW_SECRET_USE.findall(code):
                if name not in BUILTIN_WORKFLOW_SECRETS:
                    used.setdefault(name, path.name)
    for name, where in sorted(used.items()):
        if not covers(names, name):
            rep.find(name, "undeclared-workflow-secret",
                     f".github/workflows/{where} uses the secret {name}, which vault.yaml lists nowhere under workflow_secrets.")


def build(repo: Path, today: dt.date, days: int):
    rep = Report()
    register = {"organisation": None, "vault": {}, "fixed": [], "apps": {}}
    vpath = repo / "vault.yaml"
    if vpath.is_file():
        vault = check_vault(rep, yaml.safe_load(vpath.read_text(encoding="utf-8")), today, days)
        register["organisation"] = vault.get("organisation")
        register["vault"] = vault.get("vault", {})
    else:
        rep.find("vault", "no-vault-file",
                 "vault.yaml is missing, so nothing records where the estate's fixed items are kept.")
        vault = {"items": {}}
    register["domains"] = [d["name"] for d in vault.get("domains", [])]
    outside, actions = vault.get(REGISTER_LISTS[1][0], []), vault.get(REGISTER_LISTS[2][0], [])
    register["outside_apps"] = [{"purpose": e.get("purpose"), "names": e["settings"] + e["files"]} for e in outside]
    register["workflow_names"] = [w["name"] for w in actions]
    for fid, what in FIXED:
        entry = vault["items"].get(fid)
        register["fixed"].append({"id": fid, "what": what, **(entry if isinstance(entry, dict) else {})})

    apps = set()
    if (repo / "apps").is_dir():
        apps |= {p.parent.name for p in (repo / "apps").glob("*/accounts.yaml")}
    if (repo / "secrets/apps").is_dir():
        apps |= {p.parent.name for p in (repo / "secrets/apps").glob("*/.env.sops")}
    for app in sorted(apps):
        apath = repo / "apps" / app / "accounts.yaml"
        spath = repo / "secrets/apps" / app / ".env.sops"
        sfile = spath if spath.is_file() else None
        if apath.is_file():
            result = check_app(rep, app, yaml.safe_load(apath.read_text(encoding="utf-8")), sfile, today, days)
        else:
            result = {"accounts": [], "generated": [], "declared": []}
        register["apps"][app] = {"accounts": result["accounts"], "generated": result["generated"]}
        if sfile is None:
            continue
        for key in sops_names(sfile):
            if CREDENTIAL_SETTING.search(key) and not covers(result["declared"], key):
                rep.find(app, "undeclared-secret",
                         f"secrets/apps/{app}/.env.sops sets {key}, which apps/{app}/accounts.yaml "
                         "lists neither under an account's settings nor under generated.")
    scan_other_secrets(rep, repo, outside)
    scan_workflow_secrets(rep, repo, actions)
    return rep, register


def print_register(register):
    print(f"Ownership register for {register['organisation'] or 'an unnamed organisation'}")
    v = register["vault"]
    print(f"Vault: {v.get('name', '?')} ({v.get('provider', '?')}), shared with "
          f"{', '.join(v.get('shared_with') or []) or 'nobody recorded'}")
    print("\nFixed items")
    for f in register["fixed"]:
        ref = f.get("vault") or "NO VAULT ITEM"
        extra = f" (renews {f['renews']})" if f.get("renews") not in (None, "never") else ""
        print(f"  {f['id']:<17} {ref}{extra}")
        print(f"  {'':<17} {f['what']}")
    if register.get("domains"):
        print("\nDomains: " + ", ".join(register["domains"]))
    if register.get("workflow_names"):
        print("Workflow settings: " + ", ".join(register["workflow_names"]))
    for entry in register.get("outside_apps") or []:
        print(f"Held outside the apps: {entry['purpose']} ({', '.join(entry['names'])})")
    print("\nApps")
    for app, entry in register["apps"].items():
        accts = [a for a in entry["accounts"] if isinstance(a, dict)]
        if not accts and not entry["generated"]:
            print(f"  {app}: nothing declared")
        for a in accts:
            print(f"  {app}: {a.get('provider')} ({a.get('purpose')}); owner {a.get('owner')}, "
                  f"paid by {a.get('paid_by')}; vault {a.get('vault') or 'NO VAULT ITEM'}; "
                  f"settings {', '.join(a.get('settings') or [])}")
        if entry["generated"]:
            print(f"  {app}: made by the server: {', '.join(entry['generated'])}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("repo", nargs="?", default=".", help="the server repository (default: the current directory)")
    ap.add_argument("--register", action="store_true", help="print the register before the results")
    ap.add_argument("--json", action="store_true", help="print the register and the results as JSON")
    ap.add_argument("--strict", action="store_true", help="exit 1 on any finding, not only on errors")
    ap.add_argument("--enforce-secret-register", action="store_true",
                    help="turn the undeclared-secret and undeclared-workflow-secret findings into errors")
    ap.add_argument("--days", type=int, default=30, help="report renewals due within this many days (default 30)")
    ap.add_argument("--today", help="the date to judge expiry against (default: today, UTC)")
    args = ap.parse_args(argv)

    if yaml is None:
        print("check-ownership: PyYAML is not installed (pip3 install pyyaml, or apt install python3-yaml)",
              file=sys.stderr)
        return 2
    try:
        today = dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(dt.timezone.utc).date()
    except ValueError:
        print("check-ownership: --today must be YYYY-MM-DD", file=sys.stderr)
        return 2
    repo = Path(args.repo)
    if not repo.is_dir():
        print(f"check-ownership: {repo} is not a directory", file=sys.stderr)
        return 2
    try:
        rep, register = build(repo, today, args.days)
    except (OSError, yaml.YAMLError) as exc:
        print(f"check-ownership: cannot read the register's files: {exc}", file=sys.stderr)
        return 2

    if args.enforce_secret_register:
        for f in [f for f in rep.findings if f["code"] in SECRET_REGISTER_CODES]:
            rep.findings.remove(f)
            rep.error(f"{f['message']} (--enforce-secret-register)")
    codes = {}
    for f in rep.findings:
        codes[f["code"]] = codes.get(f["code"], 0) + 1
    summary = {
        "apps": len(register["apps"]),
        "accounts": sum(len(a["accounts"]) for a in register["apps"].values()),
        "findings": codes,
        "errors": len(rep.errors),
    }
    if args.json:
        print(json.dumps({"register": register, "errors": rep.errors, "findings": rep.findings,
                          "summary": summary}, indent=2, default=str))
    else:
        if args.register:
            print_register(register)
            print()
        for e in rep.errors:
            print(f"check-ownership: error: {e}")
        for f in rep.findings:
            print(f"check-ownership: {f['code']}: {f['message']}")
        print(f"check-ownership: {summary['apps']} apps, {summary['accounts']} accounts, "
              f"{len(rep.errors)} errors, {len(rep.findings)} findings")
    if rep.errors:
        return 1
    return 1 if args.strict and rep.findings else 0


if __name__ == "__main__":
    sys.exit(main())
