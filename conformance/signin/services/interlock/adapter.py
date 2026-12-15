"""The suite's adapter for Interlock (backbar-dev/interlock)."""
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request

from base import Base
from lib import COMPOSE, SIGNIN

MAIL = f"http://127.0.0.1:{os.environ['CONF_MAIL_PORT']}"


class Adapter(Base):
    name = "interlock"
    # Interlock has no way to declare a feature to the platform.
    declared = None
    # Network readers and break-glass cards. Its directory is a separate
    # listener with other setting names, which the suite does not test.
    extensions = {"network", "card"}
    # "Keep me signed in" lifts a session to SESSION_REMEMBER_TTL.
    variants = ("default", "remember")
    FIXED = {"alpha-only": "bob@solo.example.test", "removable": "rex@solo.example.test"}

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
        page.wait_for_url(lambda u: urllib.parse.urlsplit(u).hostname != SIGNIN
                          or urllib.parse.urlsplit(u).path in ("/totp", "/denied"), timeout=30000)
        if first_factor_only:
            return "asked" if urllib.parse.urlsplit(page.url).path == "/totp" else "done"
        return "done"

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
