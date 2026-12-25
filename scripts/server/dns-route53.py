#!/usr/bin/env python3
"""dns-route53.py: the domain, its hosted zone and its records in Route 53.

Commissioning steps zone, dns and domain (docs/maintainers commissioning
design, "2. DNS and the domain"). Run it from the server repo root. It uses
the Python standard library and the AWS CLI v2, and it reads
.generated/caddy/route-access.tsv for the site hosts.

    dns-route53.py zone     --domain D [--create] [--dry-run]
    dns-route53.py records  --domain D --ipv4 X [--ipv6 Y] [--host H ...]
                            [--replace] [--dry-run] [--no-wait]
    dns-route53.py register --domain D --contact FILE [--dry-run]
    dns-route53.py verify   --domain D --ipv4 X [--ipv6 Y] [--host H ...]

Every subcommand takes --profile P (the AWS CLI profile) and --json, which
prints the step's state as one JSON object on stdout, with the messages on
stderr.

Every subcommand first asks the AWS CLI for the session's credentials with
"aws configure export-credentials --format process". A long-lived access key
(one that does not begin with ASIA) or credentials without an expiry are
refused, and no Route 53 call is made. The credentials are never printed.

zone finds the public hosted zone named exactly D, and --create makes it when
it is missing. The command prints the zone's name servers and checks, through
public resolvers, whether the registry delegates the domain to them.

records keeps an A record (and an AAAA record with --ipv6) with a TTL of 300
at the apex and at each host, and a CAA record at the apex that allows
letsencrypt.org. The hosts default to the site hosts in the route bundle. A
missing record is added with CREATE, and a record that already holds the
wanted value is left alone. A record with another value refuses the whole
change unless --replace is given, in which case the record is replaced with
UPSERT. A CNAME at a wanted name is always refused, because replacing it
would need a DELETE. The command never sends a DELETE and never touches NS,
SOA, MX or TXT records.

register buys the domain through Route 53 Domains for five years, with
auto-renew and privacy protection. The person must type the domain name at a
terminal to approve the purchase, so the command refuses when stdin is not a
terminal. Route 53 does not sell .org.au or .asn.au names; for those the
command explains how to register the name elsewhere.

verify resolves the apex and each host through 1.1.1.1 and 8.8.8.8 and
records what it saw.

Each command that changes or verifies something writes
commissioning/evidence/<step>.json, which never holds a credential or a
personal detail. A --dry-run writes nothing and changes nothing.

Exit status: 0 when the command did its work and nothing is refused, 1 when
the command refused or the check does not hold.
"""
import argparse
import datetime
import http.client
import ipaddress
import json
import os
import secrets
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROUTE_ACCESS = Path(".generated/caddy/route-access.tsv")
EVIDENCE_DIR = Path("commissioning/evidence")
TTL = 300
CAA_VALUE = '0 issue "letsencrypt.org"'
PUBLIC_HTTPS = {"1.1.1.1": "cloudflare-dns.com", "8.8.8.8": "dns.google"}
PUBLIC_RESOLVERS = list(PUBLIC_HTTPS)
DOMAINS_REGION = "us-east-1"
DURATION_YEARS = 5
NOT_SOLD = (".org.au", ".asn.au")
LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")

CONTACT_FIELDS = {
    "FirstName", "LastName", "ContactType", "OrganizationName", "AddressLine1",
    "AddressLine2", "City", "State", "CountryCode", "ZipCode", "PhoneNumber",
    "Email", "Fax", "ExtraParams",
}
CONTACT_REQUIRED = {
    "FirstName", "LastName", "ContactType", "AddressLine1", "City",
    "CountryCode", "ZipCode", "PhoneNumber", "Email",
}
CONTACT_ROLES = ("AdminContact", "RegistrantContact", "TechContact")
EXTRA_PARAMS = {
    "AU_ID_NUMBER", "AU_ID_TYPE", "AU_ELIGIBILITY_TYPE", "AU_POLICY_REASON",
    "AU_REGISTRANT_NAME", "AU_PRIORITY_TOKEN",
}
AU_ID_TYPES = {"ABN", "ACN", "TM"}
AU_REQUIRED = ("AU_ID_TYPE", "AU_ELIGIBILITY_TYPE")


class Refused(Exception):
    """The command refuses; nothing further is changed."""

    def __init__(self, message, state="todo", missing=None, command=None):
        super().__init__(message)
        self.state = state
        self.missing = missing or []
        self.command = command


class Ctx:
    def __init__(self, args):
        self.args = args
        self.json = bool(args.json)
        self.profile = args.profile

    def say(self, *parts):
        print(*parts, file=sys.stderr if self.json else sys.stdout)

    def aws(self, *argv, region=None, output=True):
        cmd = ["aws", *argv]
        if output:
            cmd += ["--output", "json"]
        if region:
            cmd += ["--region", region]
        if self.profile:
            cmd += ["--profile", self.profile]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            # The AWS CLI's own error text names the operation and the reason;
            # it never holds the credentials.
            err = proc.stderr.strip().splitlines()
            if argv[:2] == ("route53domains", "register-domain"):
                # The error may quote a contact detail, which is never shown.
                err = [f"exit {proc.returncode}; see the Route 53 console for the reason"]
            raise Refused("The AWS CLI call " + " ".join(argv[:2]) + " failed: "
                          + (err[-1] if err else f"exit {proc.returncode}"))
        out = proc.stdout.strip()
        return json.loads(out) if out else {}


# Credentials ----------------------------------------------------------------

def check_credentials(ctx):
    cmd = ["aws", "configure", "export-credentials", "--format", "process"]
    if ctx.profile:
        cmd += ["--profile", ctx.profile]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        raise Refused("The AWS CLI v2 is not installed; install it, then sign in with aws login.",
                      state="blocked-on-human", missing=["the AWS CLI v2"], command="aws login")
    refusal = Refused("There are no temporary AWS credentials for this session; sign in with aws login, "
                      "then run the command again.", state="blocked-on-human",
                      missing=["temporary AWS credentials"], command="aws login")
    if proc.returncode != 0:
        raise refusal
    try:
        creds = json.loads(proc.stdout)
    except ValueError:
        raise refusal
    key_id = creds.get("AccessKeyId") if isinstance(creds, dict) else None
    if not isinstance(key_id, str) or not key_id.startswith("ASIA") or not creds.get("Expiration"):
        raise Refused("The AWS credentials are a long-lived access key, which these commands refuse; "
                      "sign in with aws login, then run the command again.", state="blocked-on-human",
                      missing=["temporary AWS credentials"], command="aws login")


# Names and addresses --------------------------------------------------------

def norm_domain(text):
    d = (text or "").strip().lower().rstrip(".")
    labels = d.split(".")
    if len(labels) < 2 or not all(LABEL.match(l) for l in labels):
        raise Refused(f"{text!r} is not a domain name.")
    return d


def in_domain(host, domain):
    return host == domain or host.endswith("." + domain)


def norm_host(text, domain):
    h = (text or "").strip().lower().rstrip(".")
    labels = h.split(".")
    if not h or not all(LABEL.match(l) for l in labels):
        raise Refused(f"{text!r} is not a host name.")
    if not in_domain(h, domain):
        raise Refused(f"The host {h} is outside {domain}, so this command will not manage it.")
    return h


def site_hosts(domain):
    """The site hosts in the route bundle, with {$DOMAIN} filled in, as site_hosts() in orchestrate.sh."""
    if not ROUTE_ACCESS.is_file():
        return None
    hosts = set()
    for line in ROUTE_ACCESS.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        h = line.split("\t", 1)[0]
        h = h.split("://", 1)[-1].split(":", 1)[0]
        h = h.replace("{$DOMAIN}", domain)
        if not h or "{" in h or "*" in h:
            continue
        hosts.add(h.lower().rstrip("."))
    return sorted(hosts)


def wanted_names(ctx, domain, explicit):
    if explicit:
        hosts = [norm_host(h, domain) for h in explicit]
    else:
        hosts = site_hosts(domain)
        if hosts is None:
            ctx.say(f"There is no {ROUTE_ACCESS}, so only the apex is managed; render the routes first "
                    "or name the hosts with --host.")
            hosts = []
        outside = [h for h in hosts if not in_domain(h, domain)]
        for h in outside:
            ctx.say(f"The site host {h} is outside {domain}; its records belong to another zone and are not managed here.")
        hosts = [norm_host(h, domain) for h in hosts if in_domain(h, domain)]
    return sorted({domain, *hosts}, key=lambda n: (n != domain, n))


def global_address(text, version):
    try:
        ip = ipaddress.ip_address((text or "").strip())
    except ValueError:
        raise Refused(f"{text!r} is not an IPv{version} address.")
    if ip.version != version:
        raise Refused(f"{text} is not an IPv{version} address.")
    if not ip.is_global or ip.is_multicast:
        raise Refused(f"{ip} is not a global unicast address, so no record will point at it.")
    return str(ip)


# Evidence and state -----------------------------------------------------------

def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_evidence(step, holds, method, observations):
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    doc = {"schema": 1, "step": step, "checked_at": now_utc(), "holds": bool(holds),
           "method": method, "observations": observations}
    path = EVIDENCE_DIR / f"{step}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def state(step, st, missing=None, command=None, **extra):
    out = {"step": step, "state": st, "missing": missing or [], "command": command}
    out.update(extra)
    return out


# Route 53: zone ---------------------------------------------------------------

def find_zone(ctx, domain):
    """The public hosted zone named exactly domain, or None; two are an error."""
    resp = ctx.aws("route53", "list-hosted-zones-by-name", "--dns-name", domain + ".")
    zones = [z for z in resp.get("HostedZones", [])
             if z.get("Name", "").lower().rstrip(".") == domain
             and not (z.get("Config") or {}).get("PrivateZone")]
    if len(zones) > 1:
        raise Refused(f"There are {len(zones)} public hosted zones named {domain} ("
                      + ", ".join(z["Id"].split("/")[-1] for z in zones)
                      + "); remove the unused one in the Route 53 console, then run the command again.",
                      state="blocked-on-human", missing=["one hosted zone for " + domain])
    if zones:
        return zones[0]["Id"].split("/")[-1]
    return None


def zone_name_servers(ctx, zone_id):
    resp = ctx.aws("route53", "get-hosted-zone", "--id", zone_id)
    return sorted(n.lower().rstrip(".") for n in (resp.get("DelegationSet") or {}).get("NameServers", []))


def cmd_zone(ctx, a):
    domain = norm_domain(a.domain)
    zone_id = find_zone(ctx, domain)
    if zone_id is None:
        if not a.create:
            raise Refused(f"There is no public hosted zone for {domain}; run zone --create to make it.",
                          missing=["a public hosted zone for " + domain],
                          command=f"dns-route53.py zone --domain {domain} --create")
        if a.dry_run:
            ctx.say(f"Dry run: a public hosted zone for {domain} would be created. Nothing was changed.")
            return 0, state("zone", "todo", ["a public hosted zone for " + domain],
                            f"dns-route53.py zone --domain {domain} --create")
        ref = f"backbar-{domain}-{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S')}"
        resp = ctx.aws("route53", "create-hosted-zone", "--name", domain + ".", "--caller-reference", ref,
                       "--hosted-zone-config", "Comment=Backbar commissioning,PrivateZone=false")
        zone_id = resp["HostedZone"]["Id"].split("/")[-1]
        ctx.say(f"Created the public hosted zone {zone_id} for {domain}.")
    else:
        ctx.say(f"The public hosted zone for {domain} is {zone_id}.")
    ns = zone_name_servers(ctx, zone_id)
    ctx.say("Its name servers are:")
    for n in ns:
        ctx.say("  " + n)
    if a.dry_run:
        return 0, state("zone", "todo", ["delegation not checked in a dry run"], None, zone_id=zone_id, name_servers=ns)
    by_resolver = {r: sorted(resolve(r, domain, "NS")) for r in resolvers()}
    delegated = all(got == ns for got in by_resolver.values())
    got = sorted({n for v in by_resolver.values() for n in v})
    write_evidence("zone", delegated, "found the public hosted zone in Route 53 and resolved the domain's NS "
                   "records through " + " and ".join(by_resolver),
                   [{"name": domain, "type": "NS", "want": ns, "got": got, "by_resolver": by_resolver}])
    if delegated:
        ctx.say(f"The registry delegates {domain} to these name servers.")
        return 0, state("zone", "done", zone_id=zone_id, name_servers=ns)
    ctx.say(f"The registry does not yet delegate {domain} to these name servers. If the domain is registered "
            "elsewhere, set the name servers above at the registrar; a change can take up to two days to be seen.")
    return 0, state("zone", "blocked-on-human", ["delegation to the zone's name servers"],
                    f"dns-route53.py zone --domain {domain}", zone_id=zone_id, name_servers=ns)


# Route 53: records ------------------------------------------------------------

def rr_values(rrset):
    if rrset.get("AliasTarget"):
        return ["alias to " + rrset["AliasTarget"].get("DNSName", "?")]
    return [r.get("Value", "") for r in rrset.get("ResourceRecords", [])]


def norm_value(rtype, value):
    if rtype in ("A", "AAAA"):
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            return value
    return " ".join(value.lower().split())


def holds_value(rrset, rtype, want):
    if rrset.get("AliasTarget") or rrset.get("SetIdentifier"):
        return False
    got = {norm_value(rtype, v) for v in rr_values(rrset)}
    if rtype == "CAA":
        return norm_value("CAA", want[0]) in got
    return got == {norm_value(rtype, v) for v in want}


def list_records(ctx, zone_id):
    resp = ctx.aws("route53", "list-resource-record-sets", "--hosted-zone-id", zone_id)
    by_name = {}
    for rr in resp.get("ResourceRecordSets", []):
        name = rr.get("Name", "").lower().rstrip(".")
        by_name.setdefault(name, {})[rr.get("Type")] = rr
    return by_name


def wanted_records(domain, names, ipv4, ipv6, caa=True):
    want = []
    for n in names:
        want.append((n, "A", [ipv4]))
        if ipv6:
            want.append((n, "AAAA", [ipv6]))
    if caa:
        want.append((domain, "CAA", [CAA_VALUE]))
    return want


def extra_records(path, domain, existing):
    """The email records in the file aws-ses-setup.py --report-json writes. A
    DMARC policy that the domain already has is the owner's, so it is kept."""
    try:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)["records"]
        want = [(str(r["name"]).lower(), str(r["type"]), [str(r["value"])]) for r in rows]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Refused(f"The records in {path} could not be read ({type(exc).__name__}).") from None
    for name, rtype, _ in want:
        if rtype not in ("CNAME", "MX", "TXT") or not in_domain(name, domain) or name == domain:
            raise Refused(f"{path} holds a record that is not an email record under {domain}.")
    return [w for w in want if not (w[0] == f"_dmarc.{domain}" and existing.get(w[0]))]


def fresh_zone(existing, domain):
    """True when the zone holds nothing but its own NS and SOA records."""
    for name, types in existing.items():
        for rtype in types:
            if not (name == domain and rtype in ("NS", "SOA")):
                return False
    return True


def plan_changes(existing, want, replace):
    """The change list and the conflicts; a conflict --replace cannot settle is returned as hard."""
    changes, conflicts, hard = [], [], []
    for name in sorted({n for n, rtype, _ in want if rtype != "CNAME"}):
        cname = existing.get(name, {}).get("CNAME")
        if cname:
            hard.append(f"{name} is a CNAME to {', '.join(rr_values(cname))}")
    for name, rtype, values in want:
        cur = existing.get(name, {}).get(rtype)
        if cur is None:
            action = "CREATE"
        elif holds_value(cur, rtype, values):
            continue
        else:
            desc = f"{name} {rtype} holds {', '.join(rr_values(cur)) or 'nothing'}, not {', '.join(values)}"
            if cur.get("SetIdentifier"):
                hard.append(desc + " (a routing-policy record set)")
                continue
            conflicts.append(desc)
            action = "UPSERT"
        changes.append({"Action": action, "ResourceRecordSet": {
            "Name": name + ".", "Type": rtype, "TTL": TTL,
            "ResourceRecords": [{"Value": v} for v in values]}})
    return changes, conflicts, hard


def cmd_records(ctx, a):
    domain = norm_domain(a.domain)
    ipv4 = global_address(a.ipv4, 4)
    ipv6 = global_address(a.ipv6, 6) if a.ipv6 else None
    names = wanted_names(ctx, domain, a.host)
    zone_id = find_zone(ctx, domain)
    if zone_id is None:
        raise Refused(f"There is no public hosted zone for {domain}; run zone --create first.",
                      missing=["a public hosted zone for " + domain],
                      command=f"dns-route53.py zone --domain {domain} --create")
    existing = list_records(ctx, zone_id)
    # A CAA record at the apex governs certificates for every name in the
    # zone, so it is added only to a fresh zone or when --caa asks for it. On a
    # zone that already serves other things, another provider's certificate
    # renewals could otherwise fail months later.
    caa = bool(a.caa) or fresh_zone(existing, domain) or "CAA" in existing.get(domain, {})
    if not caa:
        ctx.say(f"{domain} already holds other records, so no CAA record was added. If every certificate for "
                f"{domain} comes from Let's Encrypt, run the command again with --caa to add "
                f"CAA {CAA_VALUE} at the apex.")
    want = wanted_records(domain, names, ipv4, ipv6, caa)
    if a.email_records:
        want += extra_records(a.email_records, domain, existing)
    changes, conflicts, hard = plan_changes(existing, want, a.replace)
    if not ipv6:
        for n in names:
            if "AAAA" in existing.get(n, {}):
                ctx.say(f"{n} has an AAAA record but no --ipv6 was given; the record is left alone, and verify "
                        "will report it until it points at the server or is removed in the Route 53 console.")
    if hard:
        for c in hard:
            ctx.say("Refused: " + c + ".")
        raise Refused("Nothing was changed, because a record at a hostname that the server needs cannot be replaced without a "
                      "DELETE. Remove it in the Route 53 console, then run the command again.",
                      state="blocked-on-human", missing=hard)
    if conflicts and not a.replace:
        for c in conflicts:
            ctx.say("Differs: " + c + ".")
        cmd = f"dns-route53.py records --domain {domain} --ipv4 {ipv4}" + (f" --ipv6 {ipv6}" if ipv6 else "") + " --replace"
        raise Refused("Nothing was changed, because some records hold other values. If those values are "
                      "no longer wanted, run the command again with --replace.",
                      state="blocked-on-human", missing=conflicts, command=cmd)
    if not changes:
        ctx.say(f"Every record for {domain} already holds the wanted value; nothing was changed.")
    else:
        batch = {"Comment": "Backbar commissioning: site records", "Changes": changes}
        if a.dry_run:
            ctx.say("Dry run: this change batch would be sent. Nothing was changed.")
            ctx.say(json.dumps(batch, indent=2))
            return 0, state("dns", "todo", [f"{c['ResourceRecordSet']['Name'].rstrip('.')} "
                                             f"{c['ResourceRecordSet']['Type']}" for c in changes],
                            None, change_batch=batch)
        resp = ctx.aws("route53", "change-resource-record-sets", "--hosted-zone-id", zone_id,
                       "--change-batch", json.dumps(batch))
        change_id = (resp.get("ChangeInfo") or {}).get("Id", "").split("/")[-1]
        ctx.say(f"Sent {len(changes)} record changes to Route 53 (change {change_id}).")
        if a.no_wait:
            ctx.say("The command did not wait for Route 53 to apply the change, because --no-wait was given.")
        elif change_id:
            ctx.aws("route53", "wait", "resource-record-sets-changed", "--id", change_id, output=False)
            ctx.say("Route 53 has applied the change on all its name servers.")
    if a.dry_run:
        return 0, state("dns", "todo", ["public resolution not checked"],
                        f"dns-route53.py verify --domain {domain} --ipv4 {ipv4}" + (f" --ipv6 {ipv6}" if ipv6 else ""))
    after = list_records(ctx, zone_id) if changes else existing
    obs, ok = [], True
    for name, rtype, values in want:
        cur = after.get(name, {}).get(rtype)
        held = cur is not None and holds_value(cur, rtype, values)
        ok = ok and held
        obs.append({"name": name, "type": rtype, "want": values[0] if len(values) == 1 else values,
                    "got": rr_values(cur) if cur else []})
    write_evidence("dns", ok, "read the A, AAAA and CAA records from the Route 53 hosted zone"
                   + ("" if not changes or a.no_wait else " after the change was applied")
                   + "; public resolution is checked by verify", obs)
    verify_cmd = f"dns-route53.py verify --domain {domain} --ipv4 {ipv4}" + (f" --ipv6 {ipv6}" if ipv6 else "")
    ctx.say(f"To confirm that the names resolve publicly, run {verify_cmd}.")
    return 0, state("dns", "todo", ["public resolution not yet verified"], verify_cmd)


# Route 53 Domains: register ---------------------------------------------------

def load_contacts(path, domain):
    """The three contacts from the contact file, validated without echoing any value."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refused(f"The contact file {path} does not exist.")
    except ValueError:
        raise Refused(f"The contact file {path} is not valid JSON.")
    if not isinstance(raw, dict):
        raise Refused("The contact file must hold one JSON object.")
    if any(r in raw for r in CONTACT_ROLES):
        missing = [r for r in CONTACT_ROLES if r not in raw]
        extra = sorted(set(raw) - set(CONTACT_ROLES))
        if missing or extra:
            raise Refused("The contact file must hold AdminContact, RegistrantContact and TechContact, or one "
                          "contact used for all three" + (f"; it lacks {', '.join(missing)}" if missing else "")
                          + (f"; it has unknown keys {', '.join(extra)}" if extra else "") + ".")
        contacts = {r: raw[r] for r in CONTACT_ROLES}
    else:
        contacts = {r: raw for r in CONTACT_ROLES}
    is_au = domain.endswith(".au")
    for role, c in contacts.items():
        if not isinstance(c, dict):
            raise Refused(f"{role} in the contact file must be a JSON object.")
        unknown = sorted(set(c) - CONTACT_FIELDS)
        if unknown:
            raise Refused(f"{role} in the contact file has unknown fields: {', '.join(unknown)}.")
        lacking = sorted(f for f in CONTACT_REQUIRED if not isinstance(c.get(f), str) or not c.get(f).strip())
        if lacking:
            raise Refused(f"{role} in the contact file lacks {', '.join(lacking)}.")
        extras = c.get("ExtraParams", [])
        if not isinstance(extras, list) or not all(isinstance(e, dict) and set(e) == {"Name", "Value"}
                                                   and isinstance(e["Name"], str) and isinstance(e["Value"], str)
                                                   for e in extras):
            raise Refused(f"ExtraParams in {role} must be a list of objects with Name and Value.")
        names = [e["Name"] for e in extras]
        bad = sorted({n for n in names if n not in EXTRA_PARAMS})
        if bad:
            raise Refused(f"ExtraParams in {role} names parameters that are not allowed: {', '.join(bad)}. "
                          f"The allowed names are {', '.join(sorted(EXTRA_PARAMS))}.")
        if len(names) != len(set(names)):
            raise Refused(f"ExtraParams in {role} names a parameter twice.")
        values = {e["Name"]: e["Value"] for e in extras}
        if "AU_ID_TYPE" in values and values["AU_ID_TYPE"] not in AU_ID_TYPES:
            raise Refused(f"AU_ID_TYPE in {role} must be ABN, ACN or TM.")
        if names and not is_au:
            raise Refused(f"ExtraParams in {role} are AU_* parameters, which apply only to .au names.")
        if is_au and role == "RegistrantContact":
            lacking = [n for n in AU_REQUIRED if not values.get(n, "").strip()]
            if lacking:
                raise Refused(f"A .au name needs {', '.join(lacking)} in the registrant's ExtraParams.")
    return contacts


def tld_of(domain):
    return domain.split(".", 1)[1]


def find_registered(ctx, domain):
    resp = ctx.aws("route53domains", "list-domains", region=DOMAINS_REGION)
    for d in resp.get("Domains", []):
        if d.get("DomainName", "").lower().rstrip(".") == domain:
            return d
    return None


def cmd_register(ctx, a):
    domain = norm_domain(a.domain)
    if domain.endswith(NOT_SOLD):
        suffix = next(s for s in NOT_SOLD if domain.endswith(s))
        raise Refused(
            f"Route 53 does not sell {suffix} names, so {domain} must be registered with an Australian "
            "registrar. Once the name is registered, run zone --create, which prints the zone's name "
            "servers, then set those name servers for the domain at the registrar.",
            state="blocked-on-human", missing=[f"{domain} registered with an Australian registrar"],
            command=f"dns-route53.py zone --domain {domain} --create")
    contacts = load_contacts(a.contact, domain)
    listed = find_registered(ctx, domain)
    if listed is not None:
        auto = bool(listed.get("AutoRenew"))
        if not a.dry_run:
            write_evidence("domain", auto, "listed the account's domains in Route 53 Domains",
                           [{"name": domain, "type": "registration", "want": "listed with auto-renew on",
                             "got": "listed with auto-renew " + ("on" if auto else "off")}])
        if auto:
            ctx.say(f"{domain} is registered in this account with auto-renew on; nothing was changed.")
            return 0, state("domain", "done")
        cmd = f"aws route53domains enable-domain-auto-renew --region {DOMAINS_REGION} --domain-name {domain}"
        ctx.say(f"{domain} is registered in this account, but auto-renew is off. To turn it on, run {cmd}.")
        return 1, state("domain", "blocked-on-human", ["auto-renew"], cmd)
    avail = ctx.aws("route53domains", "check-domain-availability", "--domain-name", domain,
                    region=DOMAINS_REGION).get("Availability")
    if avail != "AVAILABLE":
        raise Refused(f"Route 53 reports {domain} as {avail or 'unknown'}, so it cannot be bought here. If the "
                      "organisation already holds the name elsewhere, run zone --create and set the printed "
                      "name servers at that registrar.", state="blocked-on-human",
                      missing=[f"{domain} registered"], command=f"dns-route53.py zone --domain {domain} --create")
    tld = tld_of(domain)
    prices = ctx.aws("route53domains", "list-prices", "--tld", tld, region=DOMAINS_REGION).get("Prices", [])
    price = next((p for p in prices if p.get("Name", "").lower() == tld), None)
    reg = (price or {}).get("RegistrationPrice") or {}
    if not reg.get("Price"):
        raise Refused(f"Route 53 Domains gave no registration price for .{tld}, so nothing was bought.")
    each = float(reg["Price"])
    currency = reg.get("Currency", "USD")
    ctx.say(f"{domain} is available. Registration costs {currency} {each:.2f} a year, "
            f"{currency} {each * DURATION_YEARS:.2f} for {DURATION_YEARS} years, and renews automatically.")
    if a.dry_run:
        ctx.say(f"Dry run: {domain} would be registered for {DURATION_YEARS} years with auto-renew and privacy "
                "protection. Nothing was bought.")
        return 0, state("domain", "blocked-on-human", ["approval of the purchase"],
                        f"dns-route53.py register --domain {domain} --contact {a.contact}")
    if not sys.stdin.isatty():
        raise Refused("A purchase must be approved by a person typing the domain name at a terminal, and "
                      "stdin is not a terminal, so nothing was bought.", state="blocked-on-human",
                      missing=["approval of the purchase"],
                      command=f"dns-route53.py register --domain {domain} --contact {a.contact}")
    sys.stderr.write(f"To buy {domain}, type the domain name and press Return: ")
    sys.stderr.flush()
    typed = sys.stdin.readline().strip().lower().rstrip(".")
    if typed != domain:
        raise Refused("The typed name does not match the domain, so nothing was bought.",
                      state="blocked-on-human", missing=["approval of the purchase"])
    with tempfile.TemporaryDirectory(prefix="dns-route53-") as tmp:
        os.chmod(tmp, 0o700)
        files = {}
        for role, c in contacts.items():
            p = Path(tmp) / f"{role}.json"
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(c, f)
            files[role] = "file://" + str(p)
        resp = ctx.aws("route53domains", "register-domain", "--domain-name", domain,
                       "--duration-in-years", str(DURATION_YEARS), "--auto-renew",
                       "--admin-contact", files["AdminContact"],
                       "--registrant-contact", files["RegistrantContact"],
                       "--tech-contact", files["TechContact"],
                       "--privacy-protect-admin-contact", "--privacy-protect-registrant-contact",
                       "--privacy-protect-tech-contact", region=DOMAINS_REGION)
    ctx.say(f"Route 53 Domains accepted the registration of {domain} (operation {resp.get('OperationId', '?')}). "
            "The registrant will receive a verification email, and the link in it must be clicked within 15 days.")
    write_evidence("domain", False, "submitted the registration to Route 53 Domains",
                   [{"name": domain, "type": "registration", "want": "listed with auto-renew on",
                     "got": "registration submitted"}])
    return 0, state("domain", "blocked-on-human", ["the registrant's verification email"],
                    f"dns-route53.py register --domain {domain} --contact {a.contact}")


# Public resolution --------------------------------------------------------------

QTYPES = {"A": 1, "NS": 2, "CNAME": 5, "MX": 15, "TXT": 16, "AAAA": 28}


def resolvers():
    """1.1.1.1 and 8.8.8.8, or loopback resolvers named by BACKBAR_DNS_RESOLVERS for the tests."""
    env = os.environ.get("BACKBAR_DNS_RESOLVERS", "").strip()
    if not env:
        return list(PUBLIC_RESOLVERS)
    out = []
    for item in env.split(","):
        host = item.strip().rsplit(":", 1)[0] if item.count(":") == 1 else item.strip()
        if not ipaddress.ip_address(host).is_loopback:
            raise Refused("BACKBAR_DNS_RESOLVERS may name only loopback resolvers.")
        out.append(item.strip())
    return out


def _encode_name(name):
    return b"".join(bytes([len(l)]) + l.encode("ascii") for l in name.split(".") if l) + b"\0"


def _read_name(msg, off, *, mailbox=False):
    labels, end, length = [], None, 1
    for _ in range(128):
        if off >= len(msg):
            raise ValueError("incomplete name")
        n = msg[off]
        if n & 0xC0 == 0xC0:
            if off + 2 > len(msg):
                raise ValueError("short name pointer")
            end = end or off + 2
            target = ((n & 0x3F) << 8) | msg[off + 1]
            if not 12 <= target < off:
                raise ValueError("invalid name pointer")
            off = target
            continue
        if n == 0:
            return ".".join(labels).lower(), end or off + 1
        label = msg[off + 1:off + 1 + n]
        length += n + 1
        # The SOA mailbox may contain a literal dot inside one label.
        if n > 63 or len(label) != n or length > 255 or (not mailbox and b"." in label):
            raise ValueError("invalid DNS label")
        labels.append(label.decode("ascii"))
        off += 1 + n
    raise ValueError("name too long")


def _parse(msg, qid, qtype, expected=None):
    rid, flags, qd, an, ns, ar = struct.unpack("!6H", msg[:12])
    if rid != qid:
        raise ValueError("mismatched id")
    if flags & 0x000F not in (0, 3):  # NOERROR or NXDOMAIN
        raise ValueError(f"rcode {flags & 0xF}")
    strict = expected is not None
    # Both public resolvers must answer a recursive lookup successfully.
    if strict and (flags & 0xF880 != 0x8080 or qd != 1):
        raise ValueError("expected one successful DNS question")
    off = 12
    for _ in range(qd):
        name, off = _read_name(msg, off)
        if strict and (name != expected or struct.unpack("!HH", msg[off:off + 4]) != (qtype, 1)):
            raise ValueError("mismatched question")
        off += 4
    if flags & 0x0200:
        return [], True

    # During cutover even an empty AAAA answer is evidence. Consume every
    # advertised record before accepting it. Glue is never an answer.
    out, aliases, owners = [], {}, set()
    zone = None
    for i in range(an + ns + ar):
        owner, off = _read_name(msg, off)
        rtype, rclass, ttl, size = struct.unpack("!HHIH", msg[off:off + 10])
        off += 10
        end = off + size
        if end > len(msg):
            raise ValueError("short DNS record")
        if strict:
            if rtype == 41:  # OPT may carry an extended failure code.
                if i < an + ns or owner or ttl >> 24:
                    raise ValueError("invalid OPT record")
            elif rclass != 1 or (rtype == 1 and size != 4) or (rtype == 28 and size != 16):
                raise ValueError("invalid internet record")
            if rtype == 6:  # SOA: primary server, mailbox and five integers.
                primary, pos = _read_name(msg, off)
                mailbox, pos = _read_name(msg, pos, mailbox=True)
                if not primary or not mailbox or pos + 20 != end or zone is not None or not an <= i < an + ns:
                    raise ValueError("invalid SOA")
                zone = owner
            if rtype in (2, 5):  # NS and CNAME each hold one name.
                target, pos = _read_name(msg, off)
                if pos != end or not target:
                    raise ValueError("invalid target name")
            if i < an:
                if rtype == 5 and qtype != 5:
                    if owner in aliases:
                        raise ValueError("invalid CNAME")
                    aliases[owner] = target
                elif rtype == qtype:
                    owners.add(owner)
                else:
                    raise ValueError("wrong answer type")
        if i < an and rtype == qtype:
            if rtype in (1, 28):
                out.append(str(ipaddress.ip_address(msg[off:end])))
            elif rtype in (2, 5):
                out.append(_read_name(msg, off)[0])
            elif rtype == 15:
                out.append(f"{struct.unpack('!H', msg[off:off + 2])[0]} {_read_name(msg, off + 2)[0]}")
            elif rtype == 16:  # strings of up to 255 bytes, which belong together
                text, pos = b"", off
                while pos < end:
                    text += msg[pos + 1:pos + 1 + msg[pos]]
                    pos += 1 + msg[pos]
                out.append(text.decode("ascii", "replace"))
        off = end
    if strict:
        seen = set()
        while expected in aliases:
            if expected in seen:
                raise ValueError("CNAME cycle")
            seen.add(expected)
            expected = aliases[expected]
        if len(seen) != len(aliases) or owners - {expected} or off != len(msg):
            raise ValueError("unrelated or incomplete DNS response")
        # A recursive, empty direct answer can have no authority section.
        # An alias or referral alone says nothing about the final address.
        if not out and (aliases or ns):
            if not zone or not (expected == zone or expected.endswith("." + zone)):
                raise ValueError("missing negative answer for the final name")
        # NXDOMAIN, whole and for the name that was asked. It is no successful
        # answer during a cutover, so only a caller that asks for it takes it.
        if flags & 0x000F == 3:
            if out:
                raise ValueError("records for a name that does not exist")
            raise NoSuchName(f"{expected} does not exist.")
    return out, False


class NoSuchName(Refused):
    """The resolver says that the name does not exist."""


class Unreachable(Refused):
    """The resolver could not be reached over the normal DNS transport."""


def _question(qid, name, qtype):
    return struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0) + _encode_name(name) + struct.pack("!HH", qtype, 1)


def resolve(server, name, rtype, *, strict=False):
    """The answers of one resolver for one name and type, over UDP with a TCP retry when truncated."""
    host, port = server, 53
    if server.count(":") == 1:
        host, port = server.split(":")[0], int(server.split(":")[1])
    qtype = QTYPES[rtype]
    expected = name.rstrip(".").lower() if strict else None
    invalid = False
    for _attempt in range(2):
        qid = secrets.randbelow(65536)
        query = _question(qid, name, qtype)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(3)
                s.connect((host, port))
                s.send(query)
                msg = s.recv(4096)
            answers, truncated = _parse(msg, qid, qtype, expected)
            if truncated:
                with socket.create_connection((host, port), timeout=5) as t:
                    t.sendall(struct.pack("!H", len(query)) + query)
                    data = b""
                    while len(data) < 2 or len(data) < 2 + struct.unpack("!H", data[:2])[0]:
                        chunk = t.recv(4096)
                        if not chunk:
                            raise ValueError("short TCP reply")
                        data += chunk
                if len(data) != 2 + struct.unpack("!H", data[:2])[0]:
                    raise ValueError("unexpected DNS frame length")
                answers, truncated = _parse(data[2:], qid, qtype, expected)
                if truncated:
                    raise ValueError("truncated TCP reply")
            return sorted(set(answers))
        except OSError:
            continue
        except (ValueError, struct.error, IndexError):
            invalid = True
    if strict:
        # dig +short cannot distinguish an empty answer from a failed lookup.
        if not invalid:
            raise Unreachable(f"Cannot reach {server} on port 53.")
        raise Refused(f"{server} could not verify {name} {rtype}.")
    return dig(host, port, name, rtype)


def dig(host, port, name, rtype):
    """A fallback through dig, when it is installed, for a resolver the socket could not reach."""
    if not shutil.which("dig"):
        return []
    try:
        proc = subprocess.run(["dig", "+short", "+time=3", "+tries=1", "-p", str(port), f"@{host}", name, rtype],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in proc.stdout.split():
        v = line.strip().rstrip(".").lower()
        try:
            ip = ipaddress.ip_address(v)
            if (rtype == "A" and ip.version == 4) or (rtype == "AAAA" and ip.version == 6):
                out.append(str(ip))
        except ValueError:
            if rtype == "NS" and v and not v.startswith(";"):
                out.append(v)
    return sorted(set(out))


def _resolve_https(server, name, rtype):
    """RFC 8484 fallback to the same public resolver, with the same DNS checks."""
    qtype = QTYPES[rtype]
    conn = http.client.HTTPSConnection(PUBLIC_HTTPS[server], timeout=5)
    try:
        conn.request("POST", "/dns-query", _question(0, name, qtype),
                     {"Content-Type": "application/dns-message", "Accept": "application/dns-message"})
        r = conn.getresponse()
        if r.status != 200 or r.headers.get_content_type() != "application/dns-message":
            raise ValueError("not a DNS reply")
        reply = r.read(65536)
        if len(reply) > 65535 or r.length:
            raise ValueError("incomplete or oversized reply")
        addresses, truncated = _parse(reply, 0, qtype, name.rstrip(".").lower())
        if truncated:
            raise ValueError("truncated reply")
        return sorted(set(addresses))
    except (OSError, http.client.HTTPException, ValueError, struct.error, IndexError) as exc:
        raise Refused(f"{server} could not verify {name} {rtype} on port 53 or over HTTPS.") from exc
    finally:
        conn.close()


def check_cutover(domain, ip4, ip6, hosts):
    """Require the new A and no conflicting AAAA through both public resolvers."""
    ipv4 = str(ipaddress.IPv4Address(ip4))
    ipv6 = str(ipaddress.IPv6Address(ip6)) if ip6 else None
    names = {norm_domain(name) for name in hosts.splitlines()}
    if not names:
        raise Refused("No deployed site hosts.")
    sites = sorted(names | {norm_domain(domain)})

    def verify(server, lookup):
        for name in sites:
            a = lookup(server, name, "A")
            aaaa = lookup(server, name, "AAAA") if a == [ipv4] else []
            if a != [ipv4] or aaaa not in ([], [ipv6]):
                found = ", ".join([f"A {v}" for v in a] + [f"AAAA {v}" for v in aaaa]) or "no A record"
                raise Refused(f"{name} does not resolve only to {' and '.join(filter(None, (ipv4, ipv6)))}: "
                              f"{server} returned {found}.")

    for server in PUBLIC_RESOLVERS:
        try:
            verify(server, lambda s, n, t: resolve(s, n, t, strict=True))
        except Unreachable:
            # Recheck the whole set once. A stale or malformed answer never
            # causes a retry against another resolver or transport.
            verify(server, _resolve_https)


def cmd_verify(ctx, a):
    domain = norm_domain(a.domain)
    ipv4 = global_address(a.ipv4, 4)
    ipv6 = global_address(a.ipv6, 6) if a.ipv6 else None
    names = wanted_names(ctx, domain, a.host)
    servers = resolvers()
    obs, failing = [], []
    for name in names:
        for rtype, want in (("A", ipv4), ("AAAA", ipv6)):
            by_resolver = {r: resolve(r, name, rtype) for r in servers}
            want_set = [want] if want else []
            ok = all(got == want_set for got in by_resolver.values())
            got = sorted({v for vs in by_resolver.values() for v in vs})
            obs.append({"name": name, "type": rtype, "want": want, "got": got, "by_resolver": by_resolver})
            if not ok:
                failing.append(f"{name} {rtype}")
                ctx.say(f"{name} {rtype}: wanted {want or 'no record'}, "
                        + "; ".join(f"{r} answered {', '.join(v) or 'nothing'}" for r, v in by_resolver.items()) + ".")
            else:
                ctx.say(f"{name} {rtype}: {want or 'no record'}, as wanted.")
    holds = not failing
    write_evidence("dns", holds, "resolved every site host through " + " and ".join(servers), obs)
    if holds:
        ctx.say("Every name resolves to the server through the public resolvers.")
        return 0, state("dns", "done")
    cmd = f"dns-route53.py records --domain {domain} --ipv4 {ipv4}" + (f" --ipv6 {ipv6}" if ipv6 else "")
    ctx.say("Some names do not yet resolve as wanted. A new record can take a few minutes to be seen, "
            "because resolvers keep a missing answer for the zone's negative-cache time.")
    return 1, state("dns", "todo", failing, cmd)


# Main ---------------------------------------------------------------------------

def parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="print the step's state as JSON on stdout")
    common.add_argument("--profile", default=argparse.SUPPRESS, help="the AWS CLI profile")
    ap = argparse.ArgumentParser(prog="dns-route53.py", description=__doc__.split("\n\n")[0],
                                 parents=[common])
    ap.set_defaults(json=False, profile=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    z = sub.add_parser("zone", parents=[common], help="find or create the public hosted zone")
    z.add_argument("--domain", required=True)
    z.add_argument("--create", action="store_true")
    z.add_argument("--dry-run", action="store_true")

    for name, helptext in (("records", "add the site records"), ("verify", "resolve the site names publicly")):
        p = sub.add_parser(name, parents=[common], help=helptext)
        p.add_argument("--domain", required=True)
        p.add_argument("--ipv4", required=True)
        p.add_argument("--ipv6")
        p.add_argument("--host", action="append", default=[])
        if name == "records":
            p.add_argument("--replace", action="store_true")
            p.add_argument("--caa", action="store_true",
                           help="add a CAA record for Let's Encrypt even though the zone holds other records")
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--no-wait", action="store_true")
            p.add_argument("--email-records", metavar="FILE",
                           help="also keep the email records in this file (aws-ses-setup.py --report-json)")

    r = sub.add_parser("register", parents=[common], help="buy the domain through Route 53 Domains")
    r.add_argument("--domain", required=True)
    r.add_argument("--contact", required=True, help="JSON file with the registrant details (never printed)")
    r.add_argument("--dry-run", action="store_true")
    return ap


STEP_OF = {"zone": "zone", "records": "dns", "verify": "dns", "register": "domain"}


def main(argv=None):
    a = parser().parse_args(argv)
    # The server repo's shim sets SERVER_ROOT; the route bundle and the
    # evidence are read and written relative to it.
    root = os.environ.get("SERVER_ROOT")
    if root:
        os.chdir(root)
    ctx = Ctx(a)
    try:
        check_credentials(ctx)
        code, st = {"zone": cmd_zone, "records": cmd_records, "register": cmd_register,
                    "verify": cmd_verify}[a.cmd](ctx, a)
    except Refused as e:
        print(f"dns-route53: {e}", file=sys.stderr)
        step = "aws-session" if e.command == "aws login" else STEP_OF[a.cmd]
        code, st = 1, state(step, e.state, e.missing, e.command, refused=str(e))
    if ctx.json:
        print(json.dumps(st))
    return code


if __name__ == "__main__":
    sys.exit(main())
