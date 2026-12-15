#!/usr/bin/env python3
"""Writes Interlock's settings for the fixture server: the environment, the
roles manifest, the seed and the mail certificates. Usage:
prepare.py FIXTURE OUTDIR, with CONF_DOMAIN, CONF_NET and
CONF_CLIENT_ADDR set by run.sh.

What the platform would pass to a conforming service, and Interlock cannot
read, is written in the form Interlock reads where one exists:
  sign_in.idle      -> SESSION_TTL, and SESSION_REMEMBER_TTL capped at absolute
  sign_in.absolute  -> SESSION_MAX_AGE
  data.class        -> DATA_CLASS, which the adapter sets for case 13 only
  each copy's grants -> '@network-grant' lines in the roles manifest
  sign_in.role_change has no setting in Interlock."""
import ipaddress
import json
import os
import secrets
import subprocess
import sys

fx = json.load(open(sys.argv[1]))
out = sys.argv[2]
os.makedirs(out, mode=0o700, exist_ok=True)
os.umask(0o077)
domain = os.environ["CONF_DOMAIN"]
net, client = os.environ["CONF_NET"], os.environ["CONF_CLIENT_ADDR"]
si = fx["server"]["sign_in"]
# 'dock' is the probe's own address only. The proxy may see the suite at the
# gateway of the probe's Docker network, so a wider 'dock' could hold 'here'.
networks = {"here": f"{client}/32", "far": fx["networks"]["far"], "dock": f"{net}.20/32"}
if client == f"{net}.20" or ipaddress.ip_address(client) in ipaddress.ip_network(fx["networks"]["far"]):
    sys.exit(f"prepare.py: the suite's address {client} falls in another listed network")

env = {
    "DOMAIN": domain,
    "AUTH_PUBLIC_URL": f"https://auth.{domain}",
    "ADMIN_EMAILS": "root@admins.example.test",
    "TOTP_ENABLED": "true",
    "SESSION_SECRET": secrets.token_hex(32),
    "DATA_ENCRYPTION_KEY": secrets.token_hex(32),
    "EMAIL_BACKEND": "smtp",
    "SMTP_HOST": "mailpit",
    "SMTP_PORT": "1025",
    "EMAIL_FROM": "Conformance sign-in <signin@example.test>",
    "APP_ROLES_FILE": "/etc/vps-auth/app-roles.tsv",
    "RESTORE_GUARD_DIR": "/guard",
    "NETWORK_RANGES": ";".join(f"{k}={v}" for k, v in networks.items()),
    "SESSION_TTL": si["idle"],
    "SESSION_RENEW_AFTER": "20s",
    "SESSION_REMEMBER_TTL": si["absolute"],
    "SESSION_MAX_AGE": si["absolute"],
    "RATELIMIT_PER_EMAIL": "100/15m",
    "RATELIMIT_PER_EMAIL_CEILING": "100/1h",
    "RATELIMIT_PER_IP": "1000/15m",
    "RATELIMIT_SENDS_PER_IP": "1000/1h",
    "LOG_DECISIONS": "all",
}
with open(os.path.join(out, "signin.env"), "w") as f:
    f.writelines(f"{k}={v}\n" for k, v in env.items())

m = ["# Rendered for the sign-in conformance suite.", "@contract\t3", ""]
for c in fx["copies"]:
    host = c["host"] + ".{$DOMAIN}"
    for r in c["roles"]:
        m.append(f"{c['name']}\t{r}\t{r.capitalize()}\t{host}")
    m.append(f"@label\t{c['name']}\t{c['name'].capitalize()}")
    m.append(f"@path\t{c['name']}\t*\tuser")
    for r in c["routes"]:
        if r["who"] not in ("user", "public", "webhook") and r["path"].endswith("/**"):
            m.append(f"@path\t{c['name']}\t{r['path'][:-2]}*\t{r['who']}")
        if r.get("card_page"):
            m.append(f"@card-page\t{c['name']}\t{r['path']}\t{r['card_page']}")
    if c["networks"]:
        m.append(f"@network-grant\t{c['name']}\t{','.join(c['networks'])}")
    m.append("")
with open(os.path.join(out, "app-roles.tsv"), "w") as f:
    f.write("\n".join(m))

grants = []
for copy, roles in fx["people"]["staff"]["roles"].items():
    grants += [{"app": copy, "role": r, "kind": "domain", "ref": "staff"} for r in roles]
for name, copies in fx["network_roles"].items():
    if name == "comment":
        continue
    for copy, roles in copies.items():
        grants += [{"app": copy, "role": r, "kind": "network", "ref": name} for r in roles]
people = []
for kind, who in (("alpha-only", "bob"), ("removable", "rex"), ("mallory", "mallory")):
    people.append({"email": f"{who}@solo.example.test",
                   "roles": [{"app": a, "role": r} for a, rs in fx["people"][kind]["roles"].items() for r in rs]})
seed = {"domain_groups": [{"name": "staff", "label": "Staff", "domains": ["staff.example.test"]}],
        "people": people, "grants": grants}
with open(os.path.join(out, "seed.json"), "w") as f:
    json.dump(seed, f, indent=1)

# Mailpit's certificate, from a certificate authority made for this run.
def run(*a):
    subprocess.run(a, check=True, cwd=out, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
    "-keyout", "mail-ca-key.pem", "-out", "mail-ca.pem", "-days", "2", "-subj", "/CN=conformance mail CA")
run("openssl", "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
    "-keyout", "mail-key.pem", "-out", "mail.csr", "-subj", "/CN=mailpit")
with open(os.path.join(out, "san.ext"), "w") as f:
    f.write("subjectAltName=DNS:mailpit\n")
run("openssl", "x509", "-req", "-in", "mail.csr", "-CA", "mail-ca.pem", "-CAkey", "mail-ca-key.pem",
    "-CAcreateserial", "-out", "mail-cert.pem", "-days", "2", "-extfile", "san.ext")
# Compose alone reads the environment file, and nothing reads the CA's key
# after this, so both are private. The containers read the mounted files under
# their own user, so those stay readable, inside run.sh's private directory.
for n in ("signin.env", "mail-ca-key.pem"):
    os.chmod(os.path.join(out, n), 0o600)
for n in ("mail-key.pem", "mail-cert.pem", "mail-ca.pem", "app-roles.tsv", "seed.json"):
    os.chmod(os.path.join(out, n), 0o644)
