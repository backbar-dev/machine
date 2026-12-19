"""The suite's adapter for Interlock (backbar-dev/interlock)."""
import hashlib
import json
import os
import re
import secrets
import subprocess
import time
import urllib.parse
import urllib.request

from base import Base
from lib import COMPOSE, SIGNIN

MAIL = f"http://127.0.0.1:{os.environ['CONF_MAIL_PORT']}"


class Adapter(Base):
    name = "interlock"
    # "Keep me signed in" makes a kept session, which lasts until
    # SESSION_MAX_AGE with no idle limit (A10.4).
    variants = ("default", "remember")
    keep = "remember"
    FIXED = {"alpha-only": "bob@solo.example.test", "removable": "rex@solo.example.test",
             "mallory": "mallory@solo.example.test"}

    def __init__(self):
        self.n = 0

    def person(self, kind):
        if kind == "staff":
            self.n += 1
            return f"p{self.n}-{os.getpid()}@staff.example.test"
        return self.FIXED[kind]

    def _code(self, email, since):
        q = urllib.parse.quote(f'to:"{email}"')
        for _ in range(60):
            with urllib.request.urlopen(f"{MAIL}/api/v1/search?query={q}", timeout=10) as r:
                msgs = json.load(r).get("messages") or []
            for m in msgs:
                created = m.get("Created", "")
                if created and _epoch(created) >= since - 2:
                    with urllib.request.urlopen(f"{MAIL}/api/v1/message/{m['ID']}", timeout=10) as r:
                        text = json.load(r).get("Text", "")
                    c = re.search(r"\b(\d{6,10})\b", text)
                    if c:
                        return c.group(1)
            time.sleep(0.5)
        raise RuntimeError(f"no sign-in code arrived for {email}")

    def complete_sign_in(self, page, email, first_factor_only=False, variant="default"):
        self._email_code(page, email, variant)
        page.wait_for_url(lambda u: urllib.parse.urlsplit(u).hostname != SIGNIN
                          or urllib.parse.urlsplit(u).path in ("/totp", "/denied"), timeout=30000)
        if first_factor_only:
            return "asked" if urllib.parse.urlsplit(page.url).path == "/totp" else "done"
        return "done"

    def _email_code(self, page, email, variant="default"):
        page.wait_for_url(lambda u: urllib.parse.urlsplit(u).hostname == SIGNIN, timeout=15000)
        page.wait_for_selector("#email", timeout=15000)
        page.fill("#email", email)
        if variant == "remember":
            page.check("input[name=remember]")
        since = time.time()
        page.click("form[action='/request'] button[type=submit]")
        page.wait_for_selector("#code", timeout=20000)
        page.fill("#code", self._code(email, since))
        # The page sends the code by itself once it is complete.
        try:
            page.wait_for_url(lambda u: urllib.parse.urlsplit(u).path != "/request", timeout=5000)
        except Exception:
            page.click("form[action='/verify-code'] button[type=submit]")

    def set_data_class(self, cls):
        # Machine writes data.class as DATA_CLASS; a health-class Interlock
        # needs PASSKEYS_ENABLED, because its second factor is an approved
        # passkey. The gateway is recreated with the new settings.
        path = os.path.join(os.environ["CONF_SERVICE_DIR"], "signin.env")
        with open(path) as f:
            lines = [l for l in f if not l.startswith(("DATA_CLASS=", "PASSKEYS_ENABLED="))]
        if cls:
            lines += [f"DATA_CLASS={cls}\n", "PASSKEYS_ENABLED=true\n"]
        with open(path, "w") as f:
            f.writelines(lines)
        p = subprocess.run(COMPOSE + ["up", "-d", "--wait", "--force-recreate", "--no-deps", "signin"],
                           capture_output=True, text=True, timeout=240)
        if p.returncode != 0:
            raise RuntimeError(f"the gateway did not start with DATA_CLASS={cls}: {p.stderr[-400:]}")
        return True

    def second_factor_sign_in(self, suite, start, keep=False):
        # An administrator would create a passkey setup code on the admin
        # pages; the adapter stores one as those pages do, with only its
        # hash. The person signs in with an emailed code on a phone, enters
        # the setup code on Your passkeys, adds a passkey held by Chromium's
        # virtual authenticator, and then signs in again with the passkey.
        # A phone, because Interlock refuses a computer's passkey on a listed
        # network, and the suite's own address is on one.
        email = self.person("staff")
        code = secrets.token_hex(10).upper()
        now = int(time.time())
        sql = ("import sqlite3, sys; d = sqlite3.connect('/data/auth.db', timeout=30); "
               "d.execute('INSERT INTO passkey_setup_codes (email, code_hash, created_by, created_at, expires_at) "
               "VALUES (?, ?, ?, ?, ?) ON CONFLICT(email) DO UPDATE SET code_hash = excluded.code_hash, "
               "expires_at = excluded.expires_at', sys.argv[1:4] + [int(sys.argv[4]), int(sys.argv[5])]); d.commit()")
        p = subprocess.run(COMPOSE + ["--profile", "store", "exec", "-T", "store", "python", "-I", "-c", sql,
                                      email, hashlib.sha256(code.encode()).hexdigest(), "root@admins.example.test",
                                      str(now), str(now + 3600)], capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            return None, None, email, f"the setup code could not be stored: {p.stderr[-300:]}"
        cx = suite.browsers["chromium"].new_context(**suite.pw.devices["Pixel 7"], ignore_https_errors=True)
        page = cx.new_page()
        cdp = cx.new_cdp_session(page)
        cdp.send("WebAuthn.enable")
        cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
            "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True,
            "isUserVerified": True, "automaticPresenceSimulation": True}})
        steps = []
        try:
            page.goto(start, wait_until="load", timeout=30000)
            # On a phone, Interlock offers a passkey on the page that took
            # the code, and the browser stays there.
            self._email_code(page, email)
            page.wait_for_selector("#passkey-skip", timeout=15000)
            steps.append(f"emailed code, then {page.url}")
            page.goto(f"https://{SIGNIN}/passkeys", wait_until="load", timeout=30000)
            page.fill("#setup-code", code)
            page.click("form[action='/passkeys/setup-code'] button[type=submit]")
            page.wait_for_selector("#passkey-add", state="visible", timeout=15000)
            steps.append("setup code accepted")
            with page.expect_response(lambda r: urllib.parse.urlsplit(r.url).path == "/passkeys/register", timeout=30000) as rr:
                page.click("#passkey-add")
            steps.append(f"passkey added: {rr.value.status}")
            cx.clear_cookies()
            if keep:
                # A health-class page offers no box, so the choice is added
                # to the passkey sign-in's form as a browser could send it.
                def ask_to_keep(route):
                    body = urllib.parse.parse_qs(route.request.post_data or "", keep_blank_values=True)
                    body["remember"] = ["1"]
                    route.continue_(post_data=urllib.parse.urlencode(body, doseq=True))
                page.route("**/passkey/login", ask_to_keep)
                steps.append("asked to be kept")
            page.goto(start, wait_until="load", timeout=30000)
            # A phone's sign-in page offers the passkey by itself (conditional
            # mediation), which the virtual authenticator answers at once;
            # otherwise the button is pressed.
            try:
                page.wait_for_url(lambda u: urllib.parse.urlsplit(u).hostname != SIGNIN, timeout=5000)
            except Exception:
                page.click("#passkey-button", timeout=15000)
            page.wait_for_url(lambda u: urllib.parse.urlsplit(u).hostname != SIGNIN, timeout=30000)
            steps.append(f"signed in with the passkey, then {page.url}")
        except Exception as e:
            steps.append(f"stopped: {type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''} at {page.url}")
        return cx, page, email, "; ".join(steps)

    def is_denied_page(self, location):
        u = urllib.parse.urlsplit(location)
        return u.hostname == SIGNIN and u.path == "/denied"

    def delete_account(self, page, email):
        # Interlock's own page, Delete my account, on the sign-in host. It is
        # offered to a guest only; a person admitted through a domain group
        # has no account of their own to delete there.
        page.goto(f"https://{SIGNIN}/account/delete", wait_until="load", timeout=30000)
        if urllib.parse.urlsplit(page.url).path != "/account/delete":
            return None
        with page.expect_response(lambda r: urllib.parse.urlsplit(r.url).path == "/account/delete"
                                  and r.request.method == "POST", timeout=30000) as rr:
            page.click("form[action='/account/delete'] button[type=submit]")
        return f"Delete my account answered {rr.value.status}"

    def remove_role(self, email, copy, role):
        sql = ("import sqlite3; d = sqlite3.connect('/data/auth.db', timeout=30); "
               "d.execute(\"DELETE FROM role_assignments WHERE app = ? AND role = ? AND kind = 'person' AND ref = ?\", "
               f"({copy!r}, {role!r}, {email!r})); d.commit(); print(d.total_changes)")
        p = subprocess.run(COMPOSE + ["--profile", "store", "exec", "-T", "store", "python", "-I", "-c", sql],
                           capture_output=True, text=True, timeout=60)
        if p.returncode != 0 or p.stdout.strip() != "1":
            raise RuntimeError(f"could not remove the role: {p.stdout} {p.stderr[-300:]}")


def _epoch(s):
    from datetime import datetime
    s = re.sub(r"(\.\d{6})\d+", r"\1", s.replace("Z", "+00:00"))
    return datetime.fromisoformat(s).timestamp()
