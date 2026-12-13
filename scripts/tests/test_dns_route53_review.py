#!/usr/bin/env python3
"""Independent review tests for scripts/dns-route53.py, written from the
commissioning design before the code existed.

Run: python3 scripts/tests/test_dns_route53.py
     (DNS_ROUTE53=/path/to/dns-route53.py names another script.)

The script is run as a subprocess with a fake `aws` first on PATH. The fake
logs every call (argv, the change batch or input JSON it was given, and the
region it would act in) as JSON lines and answers from canned JSON that each
test chooses. No network is used.

CONTRACT (choices where the design leaves a detail open):

 1. Every subcommand calls `aws configure export-credentials --format process`
    before any other aws call. Credentials are refused unless AccessKeyId
    starts with ASIA and Expiration is present; the refusal says
    "aws login", exits non-zero and makes no route53 or route53domains call.
 2. Credentials never appear in the script's output, and the secret key and
    session token are never passed on a later aws command line.
 3. The change batch reaches aws through --change-batch (inline JSON or
    file://PATH) or --cli-input-json (inline or file://); the fake reads
    either. A refusal exits non-zero.
 4. The wanted CAA record is `0 issue "letsencrypt.org"` at the apex; A and
    AAAA have TTL 300.
 5. A CNAME at a wanted name refuses the batch even with --replace, because
    replacing it would need a DELETE, which is never sent.
 6. "Not a global unicast address" is read as Python's ipaddress is_global
    being false, so the tests use real global addresses (documentation
    ranges such as 203.0.113.0/24 and 2001:db8::/32 are not global).
 7. `zone` matches a hosted zone whose name is exactly D (with or without the
    trailing dot) and is public (Config.PrivateZone false); a private zone of
    the same name is ignored.
 8. `register`: the .org.au / .asn.au refusal comes before the terminal check
    (it buys nothing) and names an Australian registrar; otherwise the
    terminal check comes before any route53domains call that buys anything.
    The confirmation is read from the controlling terminal or stdin, both of
    which are the pty in the pty tests. Route 53 Domains calls act in
    us-east-1 (--region us-east-1, or AWS_REGION / AWS_DEFAULT_REGION).
 9. The contact file is JSON in Route 53's ContactDetail shape, with AU_*
    settings in ExtraParams; an AU_ID_TYPE outside ABN, ACN, TM is refused
    before register-domain.
10. The script runs from a scratch working directory; the tests always pass
    --host, so the default host list (.generated/caddy/route-access.tsv) is
    not exercised here.
"""

import json
import os
import pathlib
import pty
import select
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SCRIPT = pathlib.Path(os.environ.get("DNS_ROUTE53") or ROOT / "scripts" / "server" / "dns-route53.py")

SECRET = "wJalrXUtnFEMIK7MDENGbPxRfiCYzz9q8Rb3KeyX"  # gitleaks:allow (a made-up test value)
SESSION = "IQoJb3JpZ2luX2VjEXAMPLEsessionTOKENvalue1234567890abcdefXYZ"
GOOD_CREDS = {"Version": 1, "AccessKeyId": "ASIAQEXAMPLE7EXAMPLE", "SecretAccessKey": SECRET,
              "SessionToken": SESSION, "Expiration": "2026-12-07T10:00:00+00:00"}

V4 = "45.124.52.10"
V4_OTHER = "45.124.52.99"
V6 = "2404:9400:1:2::7"
DOMAIN = "example.com"
ZONE_ID = "/hostedzone/Z0123456789ABC"
CAA = '0 issue "letsencrypt.org"'

FAKE_AWS = r'''#!/usr/bin/env python3
import json, os, sys
VALUED = {"--region", "--output", "--profile", "--endpoint-url", "--query", "--color",
          "--ca-bundle", "--cli-read-timeout", "--cli-connect-timeout", "--cli-binary-format"}
argv = sys.argv[1:]
words, i = [], 0
while i < len(argv):
    a = argv[i]
    if a.startswith("--"):
        if a in VALUED and "=" not in a:
            i += 1
        i += 1
        continue
    words.append(a)
    i += 1
op = " ".join(words[:2])

def opt(name):
    for j, a in enumerate(argv):
        if a == name and j + 1 < len(argv):
            return argv[j + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None

def load(v):
    if v is None:
        return None
    if v.startswith("file://"):
        with open(v[len("file://"):]) as f:
            v = f.read()
    try:
        return json.loads(v)
    except ValueError:
        return {"unparsed": v}

entry = {"argv": argv, "op": op,
         "region": opt("--region") or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")}
cb = load(opt("--change-batch"))
ci = load(opt("--cli-input-json"))
if cb is not None:
    entry["batch"] = cb
if ci is not None:
    entry["input"] = ci
    if isinstance(ci, dict) and "ChangeBatch" in ci:
        entry["batch"] = ci["ChangeBatch"]
with open(os.environ["FAKE_AWS_LOG"], "a") as f:
    f.write(json.dumps(entry) + "\n")
with open(os.environ["FAKE_AWS_STATE"]) as f:
    state = json.load(f)
fail = state.get("fail", {}).get(op)
if fail:
    sys.stderr.write(fail[1] + "\n")
    sys.exit(fail[0])
resp = state.get("responses", {}).get(op)
if resp is None:
    sys.stderr.write("fake aws: no canned answer for %r\n" % op)
    sys.exit(254)
sys.stdout.write(json.dumps(resp) + "\n")
'''


def rr(name, typ, *values, ttl=300):
    return {"Name": name, "Type": typ, "TTL": ttl, "ResourceRecords": [{"Value": v} for v in values]}


BASE_RECORDS = [
    rr("example.com.", "NS", "ns-1.awsdns-01.org.", "ns-2.awsdns-02.co.uk.", ttl=172800),
    rr("example.com.", "SOA", "ns-1.awsdns-01.org. awsdns-hostmaster.amazon.com. 1 7200 900 1209600 86400", ttl=900),
    rr("example.com.", "MX", "10 mail.example.net."),
    rr("example.com.", "TXT", '"v=spf1 -all"'),
]
WANTED = [
    rr("example.com.", "A", V4), rr("example.com.", "AAAA", V6), rr("example.com.", "CAA", CAA),
    rr("www.example.com.", "A", V4), rr("www.example.com.", "AAAA", V6),
]


def zone(zid=ZONE_ID, name="example.com.", private=False):
    return {"Id": zid, "Name": name, "CallerReference": "x", "ResourceRecordSetCount": 4,
            "Config": {"PrivateZone": private, "Comment": ""}}


def default_state(records=None, zones=None):
    zones = [zone()] if zones is None else zones
    return {"responses": {
        "configure export-credentials": GOOD_CREDS,
        "sts get-caller-identity": {"UserId": "AROAEXAMPLE:me", "Account": "111122223333",
                                    "Arn": "arn:aws:sts::111122223333:assumed-role/x/me"},
        "route53 list-hosted-zones-by-name": {"HostedZones": zones, "IsTruncated": False, "MaxItems": "100"},
        "route53 list-hosted-zones": {"HostedZones": zones, "IsTruncated": False, "MaxItems": "100"},
        "route53 get-hosted-zone": {"HostedZone": zones[0] if zones else zone(),
                                    "DelegationSet": {"NameServers": ["ns-1.awsdns-01.org", "ns-2.awsdns-02.co.uk"]}},
        "route53 list-resource-record-sets": {"ResourceRecordSets": BASE_RECORDS + (records or []),
                                              "IsTruncated": False, "MaxItems": "300"},
        "route53 wait": {},
        "route53 change-resource-record-sets": {"ChangeInfo": {"Id": "/change/C1", "Status": "PENDING",
                                                               "SubmittedAt": "2026-12-07T09:00:00Z"}},
        "route53 get-change": {"ChangeInfo": {"Id": "/change/C1", "Status": "INSYNC",
                                              "SubmittedAt": "2026-12-07T09:00:00Z"}},
        "route53 create-hosted-zone": {"HostedZone": zone(), "ChangeInfo": {"Id": "/change/C2", "Status": "PENDING"},
                                       "DelegationSet": {"NameServers": ["ns-1.awsdns-01.org"]}},
        "route53domains check-domain-availability": {"Availability": "AVAILABLE"},
        "route53domains list-prices": {"Prices": [{"Name": "com.au",
                                                   "RegistrationPrice": {"Price": 19.0, "Currency": "USD"},
                                                   "RenewalPrice": {"Price": 19.0, "Currency": "USD"}}]},
        "route53domains get-domain-detail": {},
        "route53domains list-domains": {"Domains": []},
        "route53domains register-domain": {"OperationId": "op-0001"},
        "route53domains get-operation-detail": {"OperationId": "op-0001", "Status": "IN_PROGRESS"},
    }}


CONTACT = {
    "FirstName": "Pat", "LastName": "Secretary", "ContactType": "COMPANY",
    "OrganizationName": "Example Sailing Club Ltd", "AddressLine1": "1 Harbour Rd", "City": "Sydney",
    "State": "NSW", "CountryCode": "AU", "ZipCode": "2000", "PhoneNumber": "+61.299999999",
    "Email": "secretary@example.com",
    "ExtraParams": [{"Name": "AU_ID_TYPE", "Value": "ABN"}, {"Name": "AU_ID_NUMBER", "Value": "51824753556"},
                    {"Name": "AU_ELIGIBILITY_TYPE", "Value": "COMPANY"}],
}


class Base(unittest.TestCase):
    def setUp(self):
        if not SCRIPT.is_file():
            self.fail(f"{SCRIPT} does not exist")
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        (self.d / "bin").mkdir()
        fake = self.d / "bin" / "aws"
        fake.write_text(FAKE_AWS)
        fake.chmod(0o755)
        self.log = self.d / "aws.log"
        self.state = self.d / "state.json"
        self.work = self.d / "repo"
        self.work.mkdir()
        self.set_state(default_state())
        (self.d / "contact.json").write_text(json.dumps(CONTACT))

    def tearDown(self):
        self.tmp.cleanup()

    def set_state(self, state):
        self.state.write_text(json.dumps(state))

    def env(self):
        e = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
        e.update({"PATH": f"{self.d / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                  "FAKE_AWS_LOG": str(self.log), "FAKE_AWS_STATE": str(self.state),
                  "HOME": str(self.d / "home")})
        return e

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]

    def ops(self):
        return [c["op"] for c in self.calls()]

    def batches(self):
        return [c.get("batch") for c in self.calls() if c["op"] == "route53 change-resource-record-sets"]

    def check_no_leak(self, text):
        for s in (SECRET, SESSION):
            self.assertNotIn(s, text, "the script printed a credential")
        for c in self.calls():
            if c["op"] == "configure export-credentials":
                continue
            joined = " ".join(c["argv"])
            self.assertNotIn(SECRET, joined, "the secret key was passed on an aws command line")
            self.assertNotIn(SESSION, joined, "the session token was passed on an aws command line")

    def run_script(self, *args, stdin=subprocess.DEVNULL, input_text=None):
        kw = {"input": input_text} if input_text is not None else {"stdin": stdin}
        p = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.work, env=self.env(),
                           capture_output=True, text=True, timeout=120, **kw)
        self.check_no_leak(p.stdout + p.stderr)
        return p

    def assert_no_route53(self):
        bad = [o for o in self.ops() if o.split(" ")[0] in ("route53", "route53domains")]
        self.assertEqual(bad, [], "a Route 53 call was made after refused credentials")

    def changes(self):
        out = []
        for b in self.batches():
            self.assertIsInstance(b, dict, "the change batch could not be read")
            out.extend(b.get("Changes", []))
        return out

    def assert_batch_shape(self):
        for ch in self.changes():
            self.assertIn(ch.get("Action"), ("CREATE", "UPSERT"), f"change action {ch.get('Action')}")
            typ = ch["ResourceRecordSet"]["Type"]
            self.assertIn(typ, ("A", "AAAA", "CAA"), f"a {typ} record was in a change batch")
            self.assertNotIn(typ, ("NS", "SOA", "MX", "TXT"))


def records_args(*extra):
    return ["records", "--domain", DOMAIN, "--ipv4", V4, "--ipv6", V6, "--host", "www.example.com", *extra]


class Credentials(Base):
    def refused(self, creds=None, fail=None):
        st = default_state()
        if creds is not None:
            st["responses"]["configure export-credentials"] = creds
        if fail:
            st["fail"] = {"configure export-credentials": fail}
        self.set_state(st)
        for args in (records_args(), ["zone", "--domain", DOMAIN], ["zone", "--domain", DOMAIN, "--create"],
                     ["verify", "--domain", DOMAIN, "--ipv4", V4, "--host", "www.example.com"],
                     ["register", "--domain", "example.com.au", "--contact", str(self.d / "contact.json")]):
            if self.log.exists():
                self.log.unlink()
            p = self.run_script(*args)
            self.assertNotEqual(p.returncode, 0, f"{args[0]} ran with refused credentials")
            self.assertIn("aws login", p.stdout + p.stderr, f"{args[0]} did not say to sign in with aws login")
            self.assertIn("configure export-credentials", self.ops(), "the credentials were not checked")
            self.assert_no_route53()

    def test_long_lived_key_refused(self):
        self.refused(dict(GOOD_CREDS, AccessKeyId="AKIAQEXAMPLE7EXAMPLE"))

    def test_no_expiration_refused(self):
        c = dict(GOOD_CREDS)
        del c["Expiration"]
        self.refused(c)

    def test_long_lived_without_session_refused(self):
        self.refused({"Version": 1, "AccessKeyId": "AKIAQEXAMPLE7EXAMPLE", "SecretAccessKey": SECRET})

    def test_no_credentials_refused(self):
        self.refused(fail=[255, "Unable to locate credentials. You can configure credentials by running \"aws login\"."])

    def test_checked_first(self):
        self.set_state(default_state(records=WANTED))
        p = self.run_script(*records_args())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.ops()[0], "configure export-credentials")


class Records(Base):
    def test_missing_records_created(self):
        # --caa: the fixture zone holds other records, and the apex CAA is
        # added to such a zone only when asked for (final review, 2026-12-07).
        p = self.run_script(*records_args(), "--caa")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.batches()), 1, "want exactly one change call")
        self.assert_batch_shape()
        got = set()
        for ch in self.changes():
            self.assertEqual(ch["Action"], "CREATE")
            rs = ch["ResourceRecordSet"]
            vals = tuple(sorted(r["Value"] for r in rs["ResourceRecords"]))
            got.add((rs["Name"].rstrip(".").lower(), rs["Type"], vals))
            if rs["Type"] in ("A", "AAAA"):
                self.assertEqual(rs.get("TTL"), 300)
        want = {("example.com", "A", (V4,)), ("example.com", "AAAA", (V6,)), ("example.com", "CAA", (CAA,)),
                ("www.example.com", "A", (V4,)), ("www.example.com", "AAAA", (V6,))}
        self.assertEqual(got, want)

    def test_matching_records_left_alone(self):
        self.set_state(default_state(records=WANTED))
        p = self.run_script(*records_args())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.batches(), [], "records changed what already matched")

    def test_partial_creates_only_missing(self):
        self.set_state(default_state(records=WANTED[:3]))
        p = self.run_script(*records_args())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assert_batch_shape()
        names = {(c["ResourceRecordSet"]["Name"].rstrip(".").lower(), c["ResourceRecordSet"]["Type"])
                 for c in self.changes()}
        self.assertEqual(names, {("www.example.com", "A"), ("www.example.com", "AAAA")})

    def differing(self):
        recs = [rr("example.com.", "A", V4_OTHER)] + WANTED[1:]
        self.set_state(default_state(records=recs))

    def test_different_value_refuses_whole_batch(self):
        # The apex A differs and everything else is missing: nothing may change.
        self.set_state(default_state(records=[rr("example.com.", "A", V4_OTHER)]))
        p = self.run_script(*records_args())
        self.assertNotEqual(p.returncode, 0, "records went ahead over a record with another value")
        self.assertEqual(self.batches(), [], "a refused batch still sent a change")
        self.assertIn(V4_OTHER, p.stdout + p.stderr, "the refusal does not show the value it found")

    def test_replace_upserts_only(self):
        self.differing()
        p = self.run_script(*records_args("--replace"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assert_batch_shape()
        ups = [c for c in self.changes() if c["Action"] == "UPSERT"]
        self.assertTrue(ups, "--replace sent no UPSERT")
        for c in ups:
            self.assertIn(c["ResourceRecordSet"]["Type"], ("A", "AAAA", "CAA"))
        apex_a = [c for c in self.changes() if c["ResourceRecordSet"]["Name"].rstrip(".") == DOMAIN
                  and c["ResourceRecordSet"]["Type"] == "A"]
        self.assertEqual(len(apex_a), 1)
        self.assertEqual(apex_a[0]["Action"], "UPSERT")
        self.assertEqual([r["Value"] for r in apex_a[0]["ResourceRecordSet"]["ResourceRecords"]], [V4])

    def test_cname_refuses_even_with_replace(self):
        recs = WANTED[:3] + [rr("www.example.com.", "CNAME", "elsewhere.example.net.")]
        self.set_state(default_state(records=recs))
        for extra in ((), ("--replace",)):
            if self.log.exists():
                self.log.unlink()
            p = self.run_script(*records_args(*extra))
            self.assertNotEqual(p.returncode, 0, f"records {extra} went ahead over a CNAME")
            self.assertEqual(self.batches(), [], f"records {extra} sent a change over a CNAME")

    def test_never_delete_or_foreign_types(self):
        # Across every scenario, the batch shape holds.
        for recs, extra in ((None, ()), ([rr("example.com.", "CAA", '0 issue "digicert.com"')], ("--replace",)),
                            ([rr("example.com.", "AAAA", "2404:9400:1:2::8")], ("--replace",))):
            if self.log.exists():
                self.log.unlink()
            self.set_state(default_state(records=recs))
            self.run_script(*records_args(*extra))
            self.assert_batch_shape()

    def test_host_outside_domain_refused(self):
        for host in ("www.example.org", "evil-example.com", "example.com.evil.net", "wwwexample.com",
                     "*.example.com", "www.example.com/", "..example.com"):
            if self.log.exists():
                self.log.unlink()
            p = self.run_script("records", "--domain", DOMAIN, "--ipv4", V4, "--host", host)
            self.assertNotEqual(p.returncode, 0, f"host {host} was accepted")
            self.assertEqual(self.batches(), [], f"host {host} sent a change")

    def test_non_global_addresses_refused(self):
        for v4 in ("10.0.0.5", "127.0.0.1", "192.168.1.1", "172.16.0.1", "100.64.0.1", "169.254.1.1",
                   "0.0.0.0", "203.0.113.7", "224.0.0.1", "not-an-ip", "45.124.52.10/32"):
            if self.log.exists():
                self.log.unlink()
            p = self.run_script("records", "--domain", DOMAIN, "--ipv4", v4, "--host", "www.example.com")
            self.assertNotEqual(p.returncode, 0, f"ipv4 {v4} was accepted")
            self.assertEqual(self.batches(), [], f"ipv4 {v4} sent a change")
        for v6 in ("::1", "fe80::1", "fd00::1", "2001:db8::7", "::ffff:10.0.0.1", V4):
            if self.log.exists():
                self.log.unlink()
            p = self.run_script("records", "--domain", DOMAIN, "--ipv4", V4, "--ipv6", v6, "--host", "www.example.com")
            self.assertNotEqual(p.returncode, 0, f"ipv6 {v6} was accepted")
            self.assertEqual(self.batches(), [], f"ipv6 {v6} sent a change")

    def test_dry_run_changes_nothing(self):
        p = self.run_script(*records_args("--dry-run"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.batches(), [], "--dry-run sent a change")
        self.differing()
        p = self.run_script(*records_args("--dry-run", "--replace"))
        self.assertEqual(self.batches(), [], "--dry-run --replace sent a change")


class Zone(Base):
    def test_two_public_zones_is_an_error(self):
        self.set_state(default_state(zones=[zone("/hostedzone/ZAAA"), zone("/hostedzone/ZBBB")]))
        for extra in ((), ("--create",)):
            p = self.run_script("zone", "--domain", DOMAIN, *extra)
            self.assertNotEqual(p.returncode, 0, f"zone {extra} accepted two public zones named {DOMAIN}")
        self.assertNotIn("route53 create-hosted-zone", self.ops())
        p = self.run_script(*records_args())
        self.assertNotEqual(p.returncode, 0, "records picked one of two public zones")
        self.assertEqual(self.batches(), [])

    def test_private_and_similar_zones_ignored(self):
        self.set_state(default_state(zones=[zone(), zone("/hostedzone/ZPRIV", private=True),
                                            zone("/hostedzone/ZSIM", name="example.com.au."),
                                            zone("/hostedzone/ZSUB", name="www.example.com.")]))
        p = self.run_script("zone", "--domain", DOMAIN)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ns-1.awsdns-01.org", p.stdout, "zone did not print the name servers")
        self.assertNotIn("route53 create-hosted-zone", self.ops())

    def test_create_only_when_missing(self):
        self.set_state(default_state(zones=[zone("/hostedzone/ZSIM", name="example.com.au.")]))
        p = self.run_script("zone", "--domain", DOMAIN, "--create", "--dry-run")
        self.assertNotIn("route53 create-hosted-zone", self.ops(), "--dry-run created a zone")
        p = self.run_script("zone", "--domain", DOMAIN)
        self.assertNotIn("route53 create-hosted-zone", self.ops(), "zone without --create created a zone")
        p = self.run_script("zone", "--domain", DOMAIN, "--create")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.ops().count("route53 create-hosted-zone"), 1)
        if self.log.exists():
            self.log.unlink()
        self.set_state(default_state())
        p = self.run_script("zone", "--domain", DOMAIN, "--create")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("route53 create-hosted-zone", self.ops(), "zone --create made a second zone")

    def test_no_delete_ops(self):
        for args in (["zone", "--domain", DOMAIN, "--create"], records_args("--replace")):
            self.run_script(*args)
        for op in self.ops():
            self.assertNotIn("delete", op, f"the script called {op}")


class Register(Base):
    def setUp(self):
        super().setUp()
        self.contact = self.d / "contact.json"
        self.contact.write_text(json.dumps(CONTACT))

    def test_refuses_without_terminal(self):
        for kw in ({"stdin": subprocess.DEVNULL}, {"input_text": "example.com.au\n"}):
            if self.log.exists():
                self.log.unlink()
            p = self.run_script("register", "--domain", "example.com.au", "--contact", str(self.contact), **kw)
            self.assertNotEqual(p.returncode, 0, "register went ahead without a terminal")
            self.assertNotIn("route53domains register-domain", self.ops())

    def test_org_au_refused_with_guidance(self):
        for name in ("club.org.au", "club.asn.au", "CLUB.ORG.AU"):
            if self.log.exists():
                self.log.unlink()
            p = self.run_script("register", "--domain", name, "--contact", str(self.contact))
            self.assertNotEqual(p.returncode, 0, f"register accepted {name}")
            self.assertIn("registrar", (p.stdout + p.stderr).lower(),
                          f"the refusal for {name} does not explain using an Australian registrar")
            self.assertNotIn("route53domains register-domain", self.ops())

    # The pty tests make the pty the script's controlling terminal and its
    # stdin, stdout and stderr, then type the given answer once the script
    # has gone quiet (its prompt).
    def run_pty(self, args, answer, timeout=60):
        pid, fd = pty.fork()
        if pid == 0:  # child
            try:
                os.chdir(self.work)
                os.execve(sys.executable, [sys.executable, str(SCRIPT), *args], self.env())
            finally:
                os._exit(127)
        out, typed, last, start = b"", False, time.time(), time.time()
        while time.time() - start < timeout:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
                last = time.time()
            elif not typed and out and time.time() - last > 0.8:
                os.write(fd, answer.encode() + b"\r")
                typed = True
            elif not typed and not out and time.time() - start > 5:
                os.write(fd, answer.encode() + b"\r")
                typed = True
        # The script may still be exiting when the pty reports end of file, so
        # give it a moment before calling it hung.
        for _ in range(100):
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            time.sleep(0.05)
        if done == 0:
            os.kill(pid, 9)
            _, status = os.waitpid(pid, 0)
            self.fail(f"the script was still running after {timeout}s; output:\n{out.decode(errors='replace')}")
        os.close(fd)
        text = out.decode(errors="replace")
        self.check_no_leak(text)
        return os.waitstatus_to_exitcode(status), text

    def register_call(self):
        calls = [c for c in self.calls() if c["op"] == "route53domains register-domain"]
        return calls

    def normalise(self, call):
        """The register-domain settings, from flags or --cli-input-json."""
        argv, inp = call["argv"], call.get("input") or {}
        def val(flag):
            for j, a in enumerate(argv):
                if a == flag and j + 1 < len(argv):
                    return argv[j + 1]
                if a.startswith(flag + "="):
                    return a.split("=", 1)[1]
            return None
        def flag(pos, neg, key):
            if pos in argv:
                return True
            if neg in argv:
                return False
            return inp.get(key)
        dur = val("--duration-in-years")
        return {
            "duration": int(dur) if dur is not None else inp.get("DurationInYears"),
            "auto_renew": flag("--auto-renew", "--no-auto-renew", "AutoRenew"),
            "privacy": [flag(f"--privacy-protect-{k}-contact", f"--no-privacy-protect-{k}-contact",
                             f"PrivacyProtect{k.capitalize()}Contact") for k in ("admin", "registrant", "tech")],
            "domain": val("--domain-name") or inp.get("DomainName"),
            "region": call.get("region"),
        }

    def test_register_with_terminal(self):
        code, text = self.run_pty(["register", "--domain", "example.com.au", "--contact", str(self.contact)],
                                  "example.com.au")
        calls = self.register_call()
        self.assertEqual(len(calls), 1, f"want one register-domain call; output:\n{text}")
        n = self.normalise(calls[0])
        self.assertEqual(n["duration"], 5)
        self.assertIs(n["auto_renew"], True)
        self.assertEqual(n["privacy"], [True, True, True])
        self.assertEqual(n["domain"], "example.com.au")
        self.assertEqual(n["region"], "us-east-1")
        self.assertIn("19", text, "the price was not shown before the purchase")
        self.assertEqual(code, 0, text)

    def test_wrong_answer_buys_nothing(self):
        code, text = self.run_pty(["register", "--domain", "example.com.au", "--contact", str(self.contact)],
                                  "example.com")
        self.assertNotEqual(code, 0)
        self.assertEqual(self.register_call(), [], "a mistyped confirmation bought the domain")

    def test_dry_run_buys_nothing(self):
        self.run_pty(["register", "--domain", "example.com.au", "--contact", str(self.contact), "--dry-run"],
                     "example.com.au")
        self.assertEqual(self.register_call(), [], "--dry-run bought the domain")

    def test_unavailable_buys_nothing(self):
        st = default_state()
        st["responses"]["route53domains check-domain-availability"] = {"Availability": "UNAVAILABLE"}
        self.set_state(st)
        code, _ = self.run_pty(["register", "--domain", "example.com.au", "--contact", str(self.contact)],
                               "example.com.au")
        self.assertNotEqual(code, 0)
        self.assertEqual(self.register_call(), [])

    def test_au_id_type_allow_list(self):
        bad = json.loads(json.dumps(CONTACT))
        bad["ExtraParams"][0]["Value"] = "PASSPORT"
        self.contact.write_text(json.dumps(bad))
        code, _ = self.run_pty(["register", "--domain", "example.com.au", "--contact", str(self.contact)],
                               "example.com.au")
        self.assertNotEqual(code, 0, "an AU_ID_TYPE outside ABN, ACN and TM was accepted")
        self.assertEqual(self.register_call(), [])


if __name__ == "__main__":
    unittest.main()
