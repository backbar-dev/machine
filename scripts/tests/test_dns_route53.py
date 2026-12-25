#!/usr/bin/env python3
"""Tests for scripts/server/dns-route53.py.

Each test runs the script in a temporary server repo with a fake "aws" first
on PATH. The fake writes every argument list it receives as one JSON line to
a log and answers from a state file, which it updates when a zone or a record
is created, so that a second run sees the first run's work. The verify tests
answer DNS queries from a small resolver on the loopback address, named
through BACKBAR_DNS_RESOLVERS.

Run: python3 scripts/tests/test_dns_route53.py
"""
import json
import os
import runpy
import pty
import select
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "server" / "dns-route53.py"
DOMAIN = "club.com.au"
IPV4 = "8.8.4.4"
IPV6 = "2606:4700:4700::1111"
NS = ["ns-1.awsdns-01.com", "ns-2.awsdns-02.net"]
SECRET = "wJalrXUtnFEMIK7MDENGbPxRfiCYSECRETKEY"  # gitleaks:allow (a made-up test value)
TEMP_CREDS = {"Version": 1, "AccessKeyId": "ASIAEXAMPLEEXAMPLE", "SecretAccessKey": SECRET,
              "SessionToken": "FwoGZXIvYXdzSESSIONTOKEN", "Expiration": "2026-12-07T12:00:00+00:00"}

FAKE_AWS = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_AWS_LOG"], "a") as f:
    f.write(json.dumps(argv) + "\n")
state_path = os.environ["FAKE_AWS_STATE"]
st = json.load(open(state_path))
def opt(name):
    return argv[argv.index(name) + 1] if name in argv else None
def done(obj=None, code=0, err=""):
    json.dump(st, open(state_path, "w"))
    if obj is not None:
        print(json.dumps(obj))
    if err:
        print(err, file=sys.stderr)
    sys.exit(code)
svc, op = argv[0], argv[1]
if (svc, op) == ("configure", "export-credentials"):
    if st["creds"] is None:
        done(code=255, err="Unable to locate credentials")
    print(json.dumps(st["creds"])); sys.exit(0)
if svc == "route53":
    if op == "list-hosted-zones-by-name":
        done({"HostedZones": [{k: v for k, v in z.items() if k != "ns"} for z in st["zones"]]})
    if op == "create-hosted-zone":
        zid = "Z%d" % (len(st["zones"]) + 1)
        st["zones"].append({"Id": "/hostedzone/" + zid, "Name": opt("--name"), "Config": {"PrivateZone": False},
                            "ns": st.get("new_ns", [])})
        st["records"][zid] = []
        done({"HostedZone": {"Id": "/hostedzone/" + zid}, "DelegationSet": {"NameServers": st.get("new_ns", [])}})
    if op == "get-hosted-zone":
        z = next(z for z in st["zones"] if z["Id"].endswith("/" + opt("--id")))
        done({"HostedZone": {"Id": z["Id"]}, "DelegationSet": {"NameServers": z["ns"]}})
    if op == "list-resource-record-sets":
        done({"ResourceRecordSets": st["records"][opt("--hosted-zone-id")]})
    if op == "change-resource-record-sets":
        rrs = st["records"][opt("--hosted-zone-id")]
        for c in json.loads(opt("--change-batch"))["Changes"]:
            r = c["ResourceRecordSet"]
            same = [x for x in rrs if x["Name"] == r["Name"] and x["Type"] == r["Type"]]
            if c["Action"] == "CREATE" and same:
                done(code=254, err="InvalidChangeBatch: record already exists")
            if c["Action"] == "DELETE":
                done(code=254, err="the fake refuses DELETE")
            for x in same:
                rrs.remove(x)
            rrs.append(r)
        done({"ChangeInfo": {"Id": "/change/C1", "Status": "PENDING"}})
    if op == "wait":
        done()
if svc == "route53domains":
    if op == "list-domains":
        done({"Domains": st.get("domains", [])})
    if op == "check-domain-availability":
        done({"Availability": st.get("availability", "AVAILABLE")})
    if op == "list-prices":
        done({"Prices": [{"Name": opt("--tld"), "RegistrationPrice": {"Price": 15.0, "Currency": "USD"}}]})
    if op == "register-domain":
        for role in ("--admin-contact", "--registrant-contact", "--tech-contact"):
            path = opt(role)[len("file://"):]
            st.setdefault("contacts_seen", []).append(json.load(open(path)).get("Email"))
        done({"OperationId": "op-1"})
done(code=252, err="fake aws: unknown call " + " ".join(argv[:2]))
'''


def contact(**extra):
    c = {"FirstName": "Pat", "LastName": "Mariner", "ContactType": "ASSOCIATION",
         "OrganizationName": "Sample Sailing Club", "AddressLine1": "1 Jetty Road", "City": "Sampleton",
         "State": "VIC", "CountryCode": "AU", "ZipCode": "3999", "PhoneNumber": "+61.399999999",
         "Email": "secretary@sailing.invalid",
         "ExtraParams": [{"Name": "AU_ID_TYPE", "Value": "ABN"}, {"Name": "AU_ID_NUMBER", "Value": "51824753556"},
                         {"Name": "AU_ELIGIBILITY_TYPE", "Value": "NON_PROFIT_ORGANIZATION"}]}
    c.update(extra)
    return c


class FakeResolver:
    """A loopback DNS server answering from a dictionary."""

    def __init__(self, answers):
        self.answers = answers
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.stop = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while not self.stop:
            try:
                msg, addr = self.sock.recvfrom(512)
            except socket.timeout:
                continue
            qid = struct.unpack("!H", msg[:2])[0]
            off, labels = 12, []
            while msg[off]:
                labels.append(msg[off + 1:off + 1 + msg[off]].decode())
                off += 1 + msg[off]
            qtype = struct.unpack("!H", msg[off + 1:off + 3])[0]
            question = msg[12:off + 5]
            name = ".".join(labels).lower()
            kind = {1: "A", 28: "AAAA", 2: "NS", 5: "CNAME", 15: "MX", 16: "TXT"}[qtype]
            rrs = b""
            values = self.answers.get((name, kind), [])
            for v in values:
                if kind == "A":
                    rdata = socket.inet_pton(socket.AF_INET, v)
                elif kind == "AAAA":
                    rdata = socket.inet_pton(socket.AF_INET6, v)
                elif kind == "TXT":  # in two strings, as a long record is
                    rdata = b"".join(bytes([len(p)]) + p.encode() for p in (v[:5], v[5:]))
                elif kind == "MX":
                    rdata = struct.pack("!H", int(v.split()[0])) + b"".join(
                        bytes([len(l)]) + l.encode() for l in v.split()[1].split(".")) + b"\0"
                else:
                    rdata = b"".join(bytes([len(l)]) + l.encode() for l in v.split(".")) + b"\0"
                rrs += b"\xc0\x0c" + struct.pack("!HHIH", qtype, 1, 300, len(rdata)) + rdata
            header = struct.pack("!HHHHHH", qid, 0x8180, 1, len(values), 0, 0)
            self.sock.sendto(header + question + rrs, addr)

    def close(self):
        self.stop = True
        self.thread.join()
        self.sock.close()


class DnsRoute53(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "server"
        (self.repo / ".generated" / "caddy").mkdir(parents=True)
        (self.repo / ".generated" / "caddy" / "route-access.tsv").write_text(
            "# Generated by scaffold/docker/render-caddy-routes.sh; do not edit.\n"
            "auth.{$DOMAIN}\tpublic\tthe sign-in service itself\n"
            "{$DOMAIN}\tpublic\tthe homepage\n"
            "rota.{$DOMAIN}\tgated\tstaff\n"
            "elsewhere.example.net\tpublic\tanother domain\n"
            "*.{$DOMAIN}\tpublic\ta wildcard\n")
        bin_dir = base / "bin"
        bin_dir.mkdir()
        (bin_dir / "aws").write_text(FAKE_AWS.replace("#!/usr/bin/env python3", "#!" + sys.executable, 1))
        (bin_dir / "aws").chmod(0o755)
        self.log = base / "aws.log"
        self.state_path = base / "state.json"
        self.env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_AWS_LOG=str(self.log),
                        FAKE_AWS_STATE=str(self.state_path))
        self.resolver = FakeResolver({})
        self.env["BACKBAR_DNS_RESOLVERS"] = f"127.0.0.1:{self.resolver.port}"
        self.set_state()

    def tearDown(self):
        self.resolver.close()
        self.tmp.cleanup()

    def set_state(self, **kw):
        st = {"creds": TEMP_CREDS, "zones": [], "records": {}, "new_ns": NS}
        st.update(kw)
        self.state_path.write_text(json.dumps(st))

    def state(self):
        return json.loads(self.state_path.read_text())

    def with_zone(self, records=()):
        self.set_state(zones=[{"Id": "/hostedzone/Z1", "Name": DOMAIN + ".", "Config": {"PrivateZone": False},
                               "ns": NS}],
                       records={"Z1": [
                           {"Name": DOMAIN + ".", "Type": "NS", "TTL": 172800,
                            "ResourceRecords": [{"Value": n + "."} for n in NS]},
                           {"Name": DOMAIN + ".", "Type": "SOA", "TTL": 900, "ResourceRecords": [{"Value": "soa"}]},
                           {"Name": DOMAIN + ".", "Type": "MX", "TTL": 300, "ResourceRecords": [{"Value": "10 mx.example.net."}]},
                           {"Name": DOMAIN + ".", "Type": "TXT", "TTL": 300, "ResourceRecords": [{"Value": '"v=spf1 -all"'}]},
                           *records]})

    def run_script(self, *args, stdin=subprocess.DEVNULL):
        self.log.write_text("")
        proc = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, stdin=stdin, timeout=60)
        return proc

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines() if l.strip()]

    def ops(self):
        return [c[1] for c in self.calls()]

    def batches(self):
        return [json.loads(c[c.index("--change-batch") + 1]) for c in self.calls()
                if c[1] == "change-resource-record-sets"]

    def evidence(self, step):
        return json.loads((self.repo / "commissioning" / "evidence" / f"{step}.json").read_text())

    def assert_no_secret(self, proc):
        for text in (proc.stdout, proc.stderr):
            self.assertNotIn(SECRET, text)
            self.assertNotIn("SESSIONTOKEN", text)
            self.assertNotIn("ASIAEXAMPLE", text)

    # Credentials -------------------------------------------------------------

    def test_long_lived_key_is_refused_before_any_route53_call(self):
        self.set_state(creds=dict(TEMP_CREDS, AccessKeyId="AKIAEXAMPLEEXAMPLE"))
        for args in (["zone", "--domain", DOMAIN, "--create"],
                     ["records", "--domain", DOMAIN, "--ipv4", IPV4],
                     ["verify", "--domain", DOMAIN, "--ipv4", IPV4]):
            proc = self.run_script(*args, "--json")
            self.assertEqual(proc.returncode, 1)
            self.assertIn("aws login", proc.stderr)
            self.assertEqual(self.ops(), ["export-credentials"])
            self.assertNotIn("AKIAEXAMPLE", proc.stdout + proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["step"], "aws-session")

    def test_credentials_without_expiry_or_missing_are_refused(self):
        creds = dict(TEMP_CREDS)
        del creds["Expiration"]
        self.set_state(creds=creds)
        proc = self.run_script("zone", "--domain", DOMAIN)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.ops(), ["export-credentials"])
        self.assert_no_secret(proc)
        self.set_state(creds=None)
        proc = self.run_script("zone", "--domain", DOMAIN, "--profile", "club")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("aws login", proc.stderr)
        self.assertEqual(self.calls()[0][-2:], ["--profile", "club"])

    # zone ----------------------------------------------------------------------

    def test_zone_is_not_created_without_create(self):
        proc = self.run_script("zone", "--domain", DOMAIN)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("create-hosted-zone", self.ops())

    def test_zone_create_dry_run_creates_nothing(self):
        proc = self.run_script("zone", "--domain", DOMAIN, "--create", "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("create-hosted-zone", self.ops())
        self.assertFalse((self.repo / "commissioning").exists())

    def test_zone_create_is_idempotent_and_prints_name_servers(self):
        proc = self.run_script("zone", "--domain", DOMAIN, "--create")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.ops().count("create-hosted-zone"), 1)
        for n in NS:
            self.assertIn(n, proc.stdout)
        self.assertFalse(self.evidence("zone")["holds"])
        self.resolver.answers[(DOMAIN, "NS")] = NS
        proc = self.run_script("zone", "--domain", DOMAIN, "--create", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("create-hosted-zone", self.ops())
        self.assertEqual(json.loads(proc.stdout)["state"], "done")
        ev = self.evidence("zone")
        self.assertTrue(ev["holds"])
        self.assertEqual(ev["schema"], 1)
        self.assert_no_secret(proc)

    def test_two_zones_with_the_name_are_an_error(self):
        z = {"Name": DOMAIN + ".", "Config": {"PrivateZone": False}, "ns": NS}
        self.set_state(zones=[dict(z, Id="/hostedzone/Z1"), dict(z, Id="/hostedzone/Z2")])
        proc = self.run_script("zone", "--domain", DOMAIN, "--create")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("create-hosted-zone", self.ops())

    # records -------------------------------------------------------------------

    def test_no_caa_on_a_zone_that_serves_other_things(self):
        # The fixture's zone holds other records, so without --caa the apex CAA
        # is left out: it would govern every other provider's certificates.
        self.with_zone()
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        (batch,) = self.batches()
        self.assertNotIn("CAA", [c["ResourceRecordSet"]["Type"] for c in batch["Changes"]])
        self.assertIn("--caa", proc.stdout + proc.stderr)

    def test_records_creates_in_one_batch_then_changes_nothing(self):
        self.with_zone()
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4, "--ipv6", IPV6, "--caa")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        (batch,) = self.batches()
        got = sorted((c["Action"], c["ResourceRecordSet"]["Name"], c["ResourceRecordSet"]["Type"])
                     for c in batch["Changes"])
        want = sorted([("CREATE", h + ".", t) for h in (DOMAIN, "auth." + DOMAIN, "rota." + DOMAIN)
                       for t in ("A", "AAAA")] + [("CREATE", DOMAIN + ".", "CAA")])
        self.assertEqual(got, want)
        for c in batch["Changes"]:
            self.assertEqual(c["ResourceRecordSet"]["TTL"], 300)
        caa = [c for c in batch["Changes"] if c["ResourceRecordSet"]["Type"] == "CAA"][0]
        self.assertEqual(caa["ResourceRecordSet"]["ResourceRecords"], [{"Value": '0 issue "letsencrypt.org"'}])
        self.assertIn("wait", self.ops())
        self.assertTrue(self.evidence("dns")["holds"])
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4, "--ipv6", IPV6)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("change-resource-record-sets", self.ops())
        types = {r["Type"] for r in self.state()["records"]["Z1"]}
        self.assertTrue({"NS", "SOA", "MX", "TXT"} <= types)

    def email_records(self, *rows):
        path = self.repo / "records.json"
        path.write_text(json.dumps({"records": [dict(zip(("type", "name", "value"), r)) for r in rows]}))
        return self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4, "--email-records", str(path))

    def test_email_records_go_in_the_same_batch_and_an_existing_dmarc_policy_is_kept(self):
        self.with_zone([{"Name": "_dmarc." + DOMAIN + ".", "Type": "TXT", "TTL": 300,
                         "ResourceRecords": [{"Value": '"v=DMARC1; p=reject"'}]}])
        rows = (("CNAME", "k1._domainkey." + DOMAIN, "k1.dkim.amazonses.com"),
                ("MX", "mail." + DOMAIN, "10 feedback-smtp.eu-north-1.amazonses.com"),
                ("TXT", "_dmarc." + DOMAIN, "v=DMARC1; p=none"))
        proc = self.email_records(*rows)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        (batch,) = self.batches()
        got = {(c["ResourceRecordSet"]["Name"], c["ResourceRecordSet"]["Type"]) for c in batch["Changes"]}
        self.assertIn(("k1._domainkey." + DOMAIN + ".", "CNAME"), got)
        self.assertIn(("mail." + DOMAIN + ".", "MX"), got)
        self.assertNotIn(("_dmarc." + DOMAIN + ".", "TXT"), got)
        proc = self.email_records(*rows)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("change-resource-record-sets", self.ops())

    def test_the_email_records_file_cannot_change_anything_else(self):
        self.with_zone()
        for row in (("A", "www." + DOMAIN, "192.0.2.1"), ("MX", DOMAIN, "10 mx.other.test"),
                    ("TXT", "_dmarc.other.test", "v=DMARC1; p=none"), ("NS", "x." + DOMAIN, "ns.other.test")):
            proc = self.email_records(row)
            self.assertEqual(proc.returncode, 1, row)
            self.assertNotIn("change-resource-record-sets", self.ops())

    def test_records_dry_run_prints_the_batch_and_changes_nothing(self):
        self.with_zone()
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("change-resource-record-sets", self.ops())
        self.assertIn('"CREATE"', proc.stdout)
        self.assertFalse((self.repo / "commissioning").exists())

    def test_no_wait_skips_the_wait(self):
        self.with_zone()
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4, "--no-wait")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("change-resource-record-sets", self.ops())
        self.assertNotIn("wait", self.ops())

    def test_a_differing_value_refuses_the_whole_batch_unless_replace(self):
        self.with_zone([{"Name": "auth." + DOMAIN + ".", "Type": "A", "TTL": 300,
                         "ResourceRecords": [{"Value": "1.1.1.1"}]}])
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4, "--json")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("change-resource-record-sets", self.ops())
        self.assertEqual(json.loads(proc.stdout)["state"], "blocked-on-human")
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4, "--replace")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        (batch,) = self.batches()
        actions = {(c["ResourceRecordSet"]["Name"], c["Action"]) for c in batch["Changes"]}
        self.assertIn(("auth." + DOMAIN + ".", "UPSERT"), actions)
        self.assertIn((DOMAIN + ".", "CREATE"), actions)
        for c in batch["Changes"]:
            self.assertIn(c["Action"], ("CREATE", "UPSERT"))
            self.assertIn(c["ResourceRecordSet"]["Type"], ("A", "AAAA", "CAA"))

    def test_a_cname_at_a_wanted_name_is_refused_even_with_replace(self):
        self.with_zone([{"Name": "rota." + DOMAIN + ".", "Type": "CNAME", "TTL": 300,
                         "ResourceRecords": [{"Value": "elsewhere.example.net"}]}])
        for extra in ([], ["--replace"]):
            proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4, *extra)
            self.assertEqual(proc.returncode, 1)
            self.assertNotIn("change-resource-record-sets", self.ops())

    def test_a_differing_caa_is_refused(self):
        self.with_zone([{"Name": DOMAIN + ".", "Type": "CAA", "TTL": 300,
                         "ResourceRecords": [{"Value": '0 issue "digicert.com"'}]}])
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("change-resource-record-sets", self.ops())

    def test_hosts_outside_the_domain_and_private_addresses_are_refused(self):
        self.with_zone()
        cases = [["--ipv4", IPV4, "--host", "www.example.net"],
                 ["--ipv4", IPV4, "--host", "notclub.com.au"],
                 ["--ipv4", "10.0.0.7"], ["--ipv4", "203.0.113.7"], ["--ipv4", "127.0.0.1"],
                 ["--ipv4", IPV4, "--ipv6", "2001:db8::1"], ["--ipv4", IPV4, "--ipv6", "fe80::1"],
                 ["--ipv4", IPV6], ["--ipv4", "not-an-address"]]
        for extra in cases:
            proc = self.run_script("records", "--domain", DOMAIN, *extra)
            self.assertEqual(proc.returncode, 1, extra)
            self.assertNotIn("change-resource-record-sets", self.ops(), extra)

    def test_explicit_hosts_replace_the_route_bundle(self):
        self.with_zone()
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4, "--host", "www." + DOMAIN)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        names = {c["ResourceRecordSet"]["Name"] for c in self.batches()[0]["Changes"]}
        self.assertEqual(names, {DOMAIN + ".", "www." + DOMAIN + "."})

    def test_records_without_a_zone_are_refused(self):
        proc = self.run_script("records", "--domain", DOMAIN, "--ipv4", IPV4)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("change-resource-record-sets", self.ops())

    # register -------------------------------------------------------------------

    def write_contact(self, c):
        path = self.repo / "contact.json"
        path.write_text(json.dumps(c))
        return str(path)

    def test_register_refuses_without_a_terminal(self):
        path = self.write_contact(contact())
        proc = self.run_script("register", "--domain", DOMAIN, "--contact", path)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("register-domain", self.ops())
        self.assertIn("check-domain-availability", self.ops())
        self.assertIn("15.00", proc.stdout)
        self.assertNotIn("secretary@", proc.stdout + proc.stderr)

    def test_register_dry_run_shows_the_price_and_buys_nothing(self):
        path = self.write_contact(contact())
        proc = self.run_script("register", "--domain", DOMAIN, "--contact", path, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("75.00", proc.stdout)
        self.assertNotIn("register-domain", self.ops())
        list_prices = next(c for c in self.calls() if c[1] == "list-prices")
        self.assertEqual(list_prices[list_prices.index("--tld") + 1], "com.au")
        self.assertIn("us-east-1", list_prices)

    def test_org_au_and_asn_au_are_sent_elsewhere(self):
        path = self.write_contact(contact())
        for d in ("club.org.au", "club.asn.au"):
            proc = self.run_script("register", "--domain", d, "--contact", path)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("Australian registrar", proc.stderr)
            self.assertIn("zone --create", proc.stderr)
            self.assertEqual(self.ops(), ["export-credentials"])

    def test_contact_extra_params_are_checked_without_echoing_values(self):
        bad = [contact(ExtraParams=[{"Name": "AU_ID_TYPE", "Value": "ABN"},
                                    {"Name": "AU_ELIGIBILITY_TYPE", "Value": "CLUB"},
                                    {"Name": "AU_SNEAKY", "Value": "x"}]),
               contact(ExtraParams=[{"Name": "AU_ID_TYPE", "Value": "PASSPORT-SECRETVALUE"},
                                    {"Name": "AU_ELIGIBILITY_TYPE", "Value": "CLUB"}]),
               contact(ExtraParams=[{"Name": "AU_ID_TYPE", "Value": "ABN"}]),
               contact(Nickname="x")]
        for c in bad:
            proc = self.run_script("register", "--domain", DOMAIN, "--contact", self.write_contact(c))
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(self.ops(), ["export-credentials"])
            for value in ("secretary@", "Jetty", "51824753556", "SECRETVALUE"):
                self.assertNotIn(value, proc.stdout + proc.stderr)

    def test_register_when_listed_buys_nothing(self):
        self.set_state(domains=[{"DomainName": DOMAIN, "AutoRenew": True}])
        proc = self.run_script("register", "--domain", DOMAIN, "--contact", self.write_contact(contact()), "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.ops(), ["export-credentials", "list-domains"])
        self.assertEqual(json.loads(proc.stdout)["state"], "done")
        self.assertTrue(self.evidence("domain")["holds"])

    def run_with_tty(self, args, typed):
        """Run the script with a pseudo-terminal as stdin and type a line once it asks."""
        self.log.write_text("")
        master, slave = pty.openpty()
        proc = subprocess.Popen([sys.executable, str(SCRIPT), *args], cwd=self.repo, env=self.env,
                                stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        os.close(slave)
        deadline = time.time() + 30
        while time.time() < deadline and proc.poll() is None:
            # The script prompts on stderr; type once the purchase is being approved.
            if "register-domain" in self.log.read_text() or "check-domain-availability" in self.log.read_text():
                time.sleep(0.5)
                os.write(master, (typed + "\n").encode())
                break
            time.sleep(0.05)
        out, err = proc.communicate(timeout=30)
        os.close(master)
        return proc.returncode, out, err

    def test_register_buys_after_the_name_is_typed(self):
        path = self.write_contact(contact())
        code, out, err = self.run_with_tty(["register", "--domain", DOMAIN, "--contact", path], "club.com.au")
        self.assertEqual(code, 0, err)
        (call,) = [c for c in self.calls() if c[1] == "register-domain"]
        self.assertEqual(call[call.index("--duration-in-years") + 1], "5")
        for flag in ("--auto-renew", "--privacy-protect-admin-contact", "--privacy-protect-registrant-contact",
                     "--privacy-protect-tech-contact"):
            self.assertIn(flag, call)
        self.assertIn("us-east-1", call)
        self.assertNotIn("secretary@sailing.invalid", json.dumps(call))
        self.assertEqual(self.state()["contacts_seen"], ["secretary@sailing.invalid"] * 3)
        self.assertNotIn("secretary@", out + err)
        ev = self.evidence("domain")
        self.assertFalse(ev["holds"])
        self.assertNotIn("secretary", json.dumps(ev))

    def test_register_refuses_a_mistyped_name(self):
        path = self.write_contact(contact())
        code, out, err = self.run_with_tty(["register", "--domain", DOMAIN, "--contact", path], "club.com")
        self.assertEqual(code, 1)
        self.assertNotIn("register-domain", self.ops())

    # verify ---------------------------------------------------------------------

    def test_the_records_that_show_a_name_is_in_use_are_read(self):
        self.resolver.answers.update({("www.example.com", "CNAME"): ["old.example.net"], ("mail.example.com", "MX"): ["10 mx.example.net"],
                                      ("_dmarc.example.com", "TXT"): ["v=DMARC1; p=none"]})
        dns = runpy.run_path(str(SCRIPT))
        for strict in (False, True):
            for (name, kind), want in self.resolver.answers.items():
                self.assertEqual(dns["resolve"](f"127.0.0.1:{self.resolver.port}", name, kind, strict=strict), want)
            self.assertEqual(dns["resolve"](f"127.0.0.1:{self.resolver.port}", "free.example.com", "TXT", strict=strict), [])

    def test_verify_writes_evidence_from_the_resolvers(self):
        for h in (DOMAIN, "auth." + DOMAIN, "rota." + DOMAIN):
            self.resolver.answers[(h, "A")] = [IPV4]
        proc = self.run_script("verify", "--domain", DOMAIN, "--ipv4", IPV4, "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"step": "dns", "state": "done", "missing": [], "command": None})
        ev = self.evidence("dns")
        self.assertTrue(ev["holds"])
        self.assertEqual(ev["step"], "dns")
        a = [o for o in ev["observations"] if o["type"] == "A"]
        self.assertEqual({o["name"] for o in a}, {DOMAIN, "auth." + DOMAIN, "rota." + DOMAIN})
        self.assertTrue(all(o["got"] == [IPV4] and o["want"] == IPV4 for o in a))
        self.assertEqual(self.ops(), ["export-credentials"])

    def test_verify_fails_on_a_wrong_or_stray_answer(self):
        for h in (DOMAIN, "auth." + DOMAIN, "rota." + DOMAIN):
            self.resolver.answers[(h, "A")] = [IPV4]
        self.resolver.answers[("rota." + DOMAIN, "AAAA")] = [IPV6]
        proc = self.run_script("verify", "--domain", DOMAIN, "--ipv4", IPV4)
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(self.evidence("dns")["holds"])
        self.resolver.answers[("rota." + DOMAIN, "AAAA")] = []
        self.resolver.answers[("auth." + DOMAIN, "A")] = ["1.1.1.1"]
        proc = self.run_script("verify", "--domain", DOMAIN, "--ipv4", IPV4)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("1.1.1.1", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=1)
