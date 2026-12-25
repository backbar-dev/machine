#!/usr/bin/env python3
"""Tests for vps-access-guard, the revert net under the unattended host apply.

    python3 ansible/roles/host-apply/files/test_vps_access_guard.py

The guard is run against a directory standing in for the root file system
(VPS_GUARD_ROOT) with fake sshd, ssh, ufw, sudo and systemctl, so the
snapshot, restore and check logic run anywhere with Python. The same logic
meets real SSH, ufw, systemd and a reboot in the drill stage
(scripts/drillbox/drill-rebuild.sh, stage txn-change).
"""
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "vps-access-guard")
KEY_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA admin@laptop\n"
KEY_D = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB deploy@ci\n"
UFW_OK = textwrap.dedent("""\
    Status: active
    Logging: on (low)
    Default: deny (incoming), allow (outgoing), deny (routed)
    New profiles: skip

    To                         Action      From
    --                         ------      ----
    22/tcp                     ALLOW IN    Anywhere
    80/tcp                     ALLOW IN    Anywhere
    443/tcp                    ALLOW IN    Anywhere
    Anywhere on lo             ALLOW IN    Anywhere
    Anywhere                   DENY IN     127.0.0.0/8
    22/tcp (v6)                ALLOW IN    Anywhere (v6)
    """)

# One program behind every command name. Flags are files in $FAKE_FLAGS.
FAKE = textwrap.dedent("""\
    #!{py}
    import os, sys, time
    name = os.path.basename(sys.argv[0])
    a = sys.argv[1:]
    root = os.environ["VPS_GUARD_ROOT"]
    flags = os.path.join(root, "flags")
    def flag(n): return os.path.exists(os.path.join(flags, n))
    def log(s):
        with open(os.path.join(root, "calls.log"), "a") as f: f.write(s + "\\n")
    log(name + " " + " ".join(a))
    if name == "sshd":
        if a[:1] == ["-t"]:
            if flag("privsep") and not os.path.isdir(os.path.join(root, "run/sshd")):
                print("Missing privilege separation directory: /run/sshd", file=sys.stderr); sys.exit(255)
            cfg = open(os.path.join(root, "etc/ssh/sshd_config")).read()
            if "BROKEN" in cfg:
                print("sshd_config: line 3: Bad configuration option: BROKEN", file=sys.stderr); sys.exit(255)
            sys.exit(0)
        if a[:1] == ["-T"]:
            print("port 22"); print("authorizedkeysfile .ssh/authorized_keys /etc/ssh/vps-guard-probe/%u"); sys.exit(0)
    elif name == "ss":
        print("State Recv-Q Send-Q Local:Port\\nLISTEN 0 128 0.0.0.0:22"); sys.exit(1 if flag("nolisten") else 0)
        # (nolisten makes ss fail)
    elif name == "ssh":
        dest = [x for x in a if "@" in x][0]
        user = dest.split("@")[0]
        if user == "root" and flag("root-in"): print("root"); sys.exit(0)
        # An sshd that would admit root with a key of its own refuses this key and writes no such line.
        if user == "root" and not flag("root-open"):
            # What the running sshd writes: FROM-UNIT UID MESSAGE.
            line = "User root from 10.0.0.5 not allowed because not listed in AllowUsers"
            said = {{"journal-other-user": "user@1000.service 1000 " + line, "journal-other-address": "ssh.service 0 " + line.replace("0.5", "0.6"),
                    "journal-no-line": "ssh.service 0 Connection closed by authenticating user root 10.0.0.5 port 4 [preauth]"}}
            said = [v for k, v in said.items() if flag(k)] or ["ssh.service 0 " + line]
            if flag("journal-late") and os.fork() == 0:
                for fd in (0, 1, 2): os.close(fd)
                time.sleep(1.5)
            elif flag("journal-late"): said = []
            with open(os.path.join(root, "journal"), "a") as f: f.write("".join(s + "\\n" for s in said))
            print("root@10.0.0.5: Permission denied (" + ("publickey,password" if flag("password-offered") else "publickey") + ").", file=sys.stderr); sys.exit(255)
        if flag("ssh-slow"): time.sleep(1)
        if flag("ssh-fail-" + user): print("Permission denied (publickey).", file=sys.stderr); sys.exit(255)
        keyfile = os.path.join(root, "etc", "ssh", "vps-guard-probe", user)
        pub = open(os.environ["VPS_GUARD_ROOT"] + "/var/lib/vps-access-guard/probe_ed25519.pub").read().split()[1]
        lines = [l for l in open(keyfile)] if os.path.exists(keyfile) else []
        ok = any(pub in l and l.startswith('restrict,command="/usr/bin/id -un" ') for l in lines)
        if not ok: print("Permission denied (publickey).", file=sys.stderr); sys.exit(255)
        print(user); sys.exit(0)
    elif name == "journalctl":
        if flag("journal-broken"): print("No journal files were opened due to insufficient permissions.", file=sys.stderr); sys.exit(1)
        lines = open(os.path.join(root, "journal")).read().splitlines()
        if "--show-cursor" in a: print(lines[-1].split(" ", 2)[2]); print("-- cursor: %d" % len(lines)); sys.exit(0)
        after = [int(x.split("=")[1]) for x in a if x.startswith("--after-cursor=")][0]
        want = dict(x.split("=") for x in a if x.startswith("_"))
        for l in lines[after:]:
            unit, uid, text = l.split(" ", 2)
            if want.get("_SYSTEMD_UNIT", unit) == unit and want.get("_UID", uid) == uid: print(text)
        sys.exit(0)
    elif name == "ssh-keygen":
        f = a[a.index("-f") + 1]
        open(f, "w").write("PRIVATE\\n"); os.chmod(f, 0o600)
        open(f + ".pub", "w").write("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPROBEPROBEPROBEPROBEPROBEPROBEPROBEPROBEPR vps-access-guard-probe\\n")
        sys.exit(0)
    elif name == "runuser":
        user = a[a.index("-u") + 1]
        if user == "admin": sys.exit(1 if flag("nosudo-admin") else 0)
        sys.exit(0 if flag("deploy-all") else 1)
    elif name == "sudo":
        if flag("deploy-all"): print("(ALL) NOPASSWD: ALL")
        else: print("(root) NOPASSWD: /usr/local/sbin/vps-deploy \\"\\"")
        sys.exit(0)
    elif name == "ufw":
        if a[:1] == ["allow"] and flag("ufw-allow-fixes"):
            open(os.path.join(root, "etc/ufw/status.txt"), "w").write(open(os.path.join(root, "etc/ufw/status.ok")).read()); sys.exit(0)
        if a[:2] == ["status", "verbose"]:
            print(open(os.path.join(root, "etc/ufw/status.txt")).read(), end=""); sys.exit(0)
    elif name == "systemctl":
        if a[:1] == ["is-active"]: sys.exit(1 if flag("docker-down") else 0)
        sys.exit(0)
    elif name == "systemd-run": sys.exit(1 if flag("no-systemd-run") else 0)
    elif name == "curl": print("000" if flag("caddy-down") else "200"); sys.exit(0)
    elif name == "ip": print("1.1.1.1 via 10.0.0.1 dev eth0 src 10.0.0.5 uid 0"); sys.exit(0)
    elif name == "visudo":
        d = os.path.join(root, "etc/sudoers.d")
        bad = any("BAD" in open(os.path.join(d, n)).read() for n in os.listdir(d))
        sys.exit(1 if bad else 0)
    elif name == "vps-notify":
        open(os.path.join(root, "notes.log"), "a").write(a[0] + "\\n" + a[1] + "\\n--\\n"); sys.exit(0)
    sys.exit(0)
    """)


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class Box:
    def __init__(self):
        self.root = tempfile.mkdtemp()
        self.bin = os.path.join(self.root, "bin")
        os.makedirs(self.bin)
        fake = os.path.join(self.bin, "fake")
        with open(fake, "w") as f:
            f.write(FAKE.format(py=sys.executable))
        os.chmod(fake, 0o755)
        for n in ["sshd", "ss", "ssh", "ssh-keygen", "runuser", "sudo", "ufw", "systemctl", "systemd-run", "curl", "ip", "visudo", "vps-notify", "journalctl"]:
            os.symlink("fake", os.path.join(self.bin, n))
        uid, gid = os.getuid(), os.getgid()
        for d in ["etc/ssh/sshd_config.d", "etc/sudoers.d", "etc/pam.d", "etc/security", "etc/ufw", "etc/docker",
                  "etc/default", "var/lib", "flags", "home/admin/.ssh", "home/deploy/.ssh", "etc/vps-scaffold"]:
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        # A refusal of root that an earlier sshd wrote proves nothing.
        self.w("journal", "ssh.service 0 User root from 10.0.0.5 not allowed because not listed in AllowUsers\n")
        self.w("etc/passwd", f"root:x:0:0::/root:/bin/bash\nadmin:x:{uid}:{gid}::/home/admin:/bin/bash\ndeploy:x:{uid}:{gid}::/home/deploy:/bin/bash\n")
        self.w("etc/group", "sudo:x:27:admin\ndocker:x:999:\nadmin:x:1000:\ndeploy:x:1001:\nadm:x:4:\n")
        self.w("etc/shadow", "root:*:1:0:::::\nadmin:!:1:0:::::\ndeploy:!:1:0:::::\n")
        self.w("etc/gshadow", "sudo:!::admin\n")
        self.w("etc/ssh/sshd_config", "Port 22\nPermitRootLogin no\n")
        self.w("etc/ssh/sshd_config.d/10-local.conf", "AllowUsers admin deploy\n")
        self.w("etc/sudoers", "root ALL=(ALL:ALL) ALL\n")
        self.w("etc/sudoers.d/admin", "admin ALL=(ALL) NOPASSWD:ALL\n")
        self.w("etc/sudoers.d/deploy", 'deploy ALL=(root) NOPASSWD:/usr/local/sbin/vps-deploy ""\n')
        self.w("etc/pam.d/sshd", "auth required pam_unix.so\n")
        self.w("etc/security/faillock.conf", "deny = 5\n")
        self.w("etc/login.defs", "UMASK 027\n")
        self.w("etc/ufw/ufw.conf", "ENABLED=yes\n")
        self.w("etc/ufw/user.rules", "-A ufw-user-input -p tcp --dport 22 -j ACCEPT\n")
        self.w("etc/ufw/status.txt", UFW_OK)
        self.w("etc/ufw/status.ok", UFW_OK)
        self.w("etc/default/ufw", "IPV6=yes\n")
        self.w("etc/docker/daemon.json", '{"live-restore": true}\n')
        self.w("home/admin/.ssh/authorized_keys", KEY_A, 0o600)
        self.w("home/deploy/.ssh/authorized_keys", KEY_D, 0o600)
        self.w("var/lib/vps-site-applied", "a" * 40 + "\n")
        self.w("etc/vps-scaffold/host-apply.env", "HOST_APPLY_ADMIN_USER=admin\nHOST_APPLY_DEPLOY_USER=deploy\nHOST_APPLY_RESTRICTED=true\n")
        self.env = dict(os.environ, VPS_GUARD_ROOT=self.root, VPS_GUARD_PATH=self.bin,
                        VPS_GUARD_NOTIFY=os.path.join(self.bin, "vps-notify"), VPS_GUARD_SELF="/usr/local/sbin/vps-access-guard", VPS_GUARD_JOURNAL_WAIT="4")

    def w(self, rel, text, mode=0o644):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        os.chmod(p, mode)

    def r(self, rel):
        with open(os.path.join(self.root, rel)) as f:
            return f.read()

    def flag(self, name, on=True):
        p = os.path.join(self.root, "flags", name)
        if on:
            open(p, "w").close()
        elif os.path.exists(p):
            os.unlink(p)

    def guard(self, *args):
        p = subprocess.run([sys.executable, "-I", GUARD, *args], env=self.env, capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr

    def calls(self):
        p = os.path.join(self.root, "calls.log")
        if not os.path.exists(p):
            return []
        with open(p) as f:
            return f.read().splitlines()

    def notes(self):
        p = os.path.join(self.root, "notes.log")
        if not os.path.exists(p):
            return ""
        with open(p) as f:
            return f.read()

    def state(self):
        return os.path.exists(os.path.join(self.root, "var/lib/vps-access-guard/state.json"))

    def last(self):
        with open(os.path.join(self.root, "var/lib/vps-access-guard/last.json")) as f:
            return json.load(f)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.b = Box()
        self.addCleanup(self.b.cleanup)

    def tree_hash(self):
        out = {}
        for top in ["etc", "home", "var/lib/vps-site-applied"]:
            full = os.path.join(self.b.root, top)
            if os.path.isfile(full):
                out[top] = sha(full)
                continue
            for d, _, fs in os.walk(full):
                for f in fs:
                    p = os.path.join(d, f)
                    out[os.path.relpath(p, self.b.root)] = (sha(p), stat.S_IMODE(os.stat(p).st_mode))
        return out

    # The ordinary run: it applies, the checks pass, the guard disarms.
    def test_a_normal_apply_disarms(self):
        rc, out = self.b.guard("begin", "--minutes", "5", "--label", "scaffold abc1234")
        self.assertEqual(rc, 0, out)
        self.assertTrue(self.b.state())
        self.assertTrue(any(c.startswith("systemd-run") and "--on-active=300s" in c for c in self.b.calls()))
        # The play changes something harmless.
        self.b.w("etc/ssh/sshd_config.d/20-more.conf", "ClientAliveInterval 300\n")
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.b.state())
        self.assertEqual(self.b.last()["outcome"], "ok")
        self.assertEqual(self.b.r("etc/ssh/sshd_config.d/20-more.conf"), "ClientAliveInterval 300\n")
        self.assertEqual(self.b.notes(), "")
        # The probe key is never written into a home directory, and its file is gone.
        self.assertEqual(os.listdir(os.path.join(self.b.root, "etc/ssh/vps-guard-probe")), [])
        self.assertEqual(self.b.r("home/admin/.ssh/authorized_keys"), KEY_A)
        self.assertEqual(self.b.r("home/deploy/.ssh/authorized_keys"), KEY_D)
        self.assertFalse(os.path.exists(os.path.join(self.b.root, "var/lib/vps-access-guard/snap/last-reverted")))

    def set_deadline(self, st, value):
        with open(st) as f:
            d = json.load(f)
        d["deadline"] = value
        with open(st, "w") as f:
            json.dump(d, f)

    def broken(self, name, mutate, expect_failed):
        before = self.tree_hash()
        self.assertEqual(self.b.guard("begin")[0], 0)
        mutate()
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 64, out)
        self.assertFalse(self.b.state())
        last = self.b.last()
        self.assertEqual(last["outcome"], "reverted")
        for k in expect_failed:
            self.assertIn(k, last["failed"], last)
        self.assertEqual(self.tree_hash(), before, f"{name}: the configuration was not restored exactly")
        self.assertIn("Host apply reverted", self.b.notes())
        return last

    def test_a_broken_sshd_config_is_reverted(self):
        def m():
            self.b.w("etc/ssh/sshd_config", "Port 22\nBROKEN yes\n")
            self.b.w("etc/ssh/sshd_config.d/99-new.conf", "BROKEN\n")
        self.broken("sshd", m, ["sshd-config"])
        # sshd was validated, then restarted on the restored configuration.
        calls = self.b.calls()
        self.assertIn("systemctl restart ssh.service", calls)
        at = calls.index("systemctl restart ssh.service")
        self.assertIn("sshd -t", calls[at - 3:at], "sshd was restarted without being validated first")
        self.assertFalse(os.path.exists(os.path.join(self.b.root, "etc/ssh/sshd_config.d/99-new.conf")))

    def test_sshd_is_validated_and_restarted_though_run_sshd_is_gone(self):
        # Once sshd has stopped, /run/sshd is gone and sshd -t refuses even a good file.
        self.b.flag("privsep")
        os.makedirs(os.path.join(self.b.root, "run/sshd"))
        self.assertEqual(self.b.guard("begin")[0], 0)
        shutil.rmtree(os.path.join(self.b.root, "run/sshd"))
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        self.assertEqual(self.b.guard("finish")[0], 64)
        self.assertIn("systemctl restart ssh.service", self.b.calls())
        self.assertEqual(self.b.last()["still_failing"], [])

    def test_a_firewall_rule_that_blocks_ssh_is_reverted(self):
        def m():
            self.b.w("etc/ufw/status.txt", UFW_OK.replace("22/tcp                     ALLOW IN    Anywhere\n",
                     "22/tcp                     DENY IN     Anywhere\n22/tcp                     ALLOW IN    Anywhere\n", 1))
            self.b.w("etc/ufw/user.rules", "-A ufw-user-input -p tcp --dport 22 -j DROP\n")
        self.broken("firewall", m, ["firewall-ssh"])
        self.assertIn("systemctl restart ufw", self.b.calls())

    def test_a_wiped_authorized_keys_is_reverted(self):
        def m():
            open(os.path.join(self.b.root, "home/admin/.ssh/authorized_keys"), "w").close()
        self.broken("keys", m, ["keys-admin"])

    def test_a_dropped_sudo_rule_is_reverted(self):
        def m():
            os.unlink(os.path.join(self.b.root, "etc/sudoers.d/admin"))
            self.b.flag("nosudo-admin")
        self.assertEqual(self.b.guard("begin")[0], 0)
        m()
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 64, out)
        self.assertIn("sudo-admin", self.b.last()["failed"])
        self.assertTrue(os.path.exists(os.path.join(self.b.root, "etc/sudoers.d/admin")))

    def alert_only(self, mutate, expect):
        before = self.tree_hash()
        self.assertEqual(self.b.guard("begin")[0], 0)
        mutate()
        after_mutation = self.tree_hash()
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.b.state())
        self.assertEqual(self.b.last()["outcome"], "ok")
        self.assertIn(expect, self.b.last()["alerts"])
        self.assertIn("finished with a failing check", self.b.notes())
        self.assertNotEqual(after_mutation, before)
        self.assertEqual(self.tree_hash(), after_mutation, "an alert-only regression was reverted")

    def test_a_widened_deploy_sudo_is_alerted_and_kept_and_judged_against_the_old_posture(self):
        def m():
            self.b.w("etc/sudoers.d/deploy", "deploy ALL=(ALL) NOPASSWD:ALL\n")
            self.b.flag("deploy-all")
            # The play also rewrote the env file to say deploy is unrestricted:
            # the check must not agree with it.
            self.b.w("etc/vps-scaffold/host-apply.env", "HOST_APPLY_ADMIN_USER=admin\nHOST_APPLY_DEPLOY_USER=deploy\nHOST_APPLY_RESTRICTED=false\n")
        self.alert_only(m, "sudo-deploy")

    def test_an_opened_database_port_is_alerted_and_kept(self):
        def m():
            self.b.w("etc/ufw/status.txt", UFW_OK.replace("443/tcp ", "5432/tcp                   ALLOW IN    Anywhere\n443/tcp ", 1))
        self.alert_only(m, "firewall-closed")

    def test_docker_trouble_is_alerted_and_nothing_is_restored(self):
        def m():
            self.b.w("etc/docker/daemon.json", "{ not json\n")
            self.b.flag("docker-down")
        self.alert_only(m, "docker")
        self.assertNotIn("systemctl restart docker", self.b.calls())

    def test_a_key_rotation_followed_by_an_unrelated_caddy_failure_keeps_the_rotation(self):
        new = KEY_A.replace("AAAAIAAAA", "AAAAINEWNEWN").replace("admin@laptop", "admin@rotated")
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("home/admin/.ssh/authorized_keys", new, 0o600)
        self.b.flag("caddy-down")
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.b.r("home/admin/.ssh/authorized_keys"), new)
        self.assertIn("caddy", self.b.last()["alerts"])

    def test_a_sudoers_tightening_is_kept_though_caddy_fails(self):
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/sudoers.d/admin", "admin ALL=(ALL) NOPASSWD:/usr/bin/systemctl\n")
        self.b.flag("caddy-down")
        self.assertEqual(self.b.guard("finish")[0], 0)
        self.assertEqual(self.b.r("etc/sudoers.d/admin"), "admin ALL=(ALL) NOPASSWD:/usr/bin/systemctl\n")

    def test_a_revert_for_ssh_keeps_the_removal_of_another_key_and_a_firewall_tightening(self):
        old = KEY_A.replace("AAAAIAAAA", "AAAAIOLDOLDO").replace("admin@laptop", "admin@old")
        self.b.w("home/admin/.ssh/authorized_keys", KEY_A + old, 0o600)
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("home/admin/.ssh/authorized_keys", KEY_A, 0o600)   # the old key is removed
        self.b.w("etc/sudoers.d/deploy", 'deploy ALL=(root) NOPASSWD:/usr/local/sbin/vps-deploy "status"\n')  # a tightening
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        self.assertEqual(self.b.guard("finish")[0], 64)
        self.assertEqual(self.b.r("home/admin/.ssh/authorized_keys"), KEY_A)
        self.assertIn("status", self.b.r("etc/sudoers.d/deploy"))
        self.assertEqual(self.b.r("etc/ssh/sshd_config"), "Port 22\nPermitRootLogin no\n")

    def test_the_last_admin_key_removed_is_the_regression_and_comes_back(self):
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("home/admin/.ssh/authorized_keys", "")
        self.assertEqual(self.b.guard("finish")[0], 64)
        self.assertEqual(self.b.r("home/admin/.ssh/authorized_keys"), KEY_A)

    def test_sudo_group_lines_are_not_restored_whole(self):
        # The play adds a member to sudo and removes admin from it; only admin comes back.
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/group", "sudo:x:27:mallory\ndocker:x:999:\nadmin:x:1000:\ndeploy:x:1001:\nadm:x:4:\n")
        self.b.flag("nosudo-admin")
        self.assertEqual(self.b.guard("finish")[0], 64)
        self.assertIn("sudo:x:27:mallory,admin", self.b.r("etc/group"))

    # A server's first play: ufw is installed and off, and there is no Docker.
    def first_play(self, *args):
        self.b.w("etc/ufw/ufw.conf", "ENABLED=no\n")
        self.b.w("etc/ufw/user.rules", "")
        self.b.w("etc/ufw/status.txt", "Status: inactive\n")
        self.b.flag("docker-down")
        self.b.flag("caddy-down")
        self.assertEqual(self.b.guard("begin", *args)[0], 0)

    def firewall_on(self, status, rules="-A ufw-user-input -p tcp --dport 22 -j ACCEPT\n"):
        self.b.w("etc/ufw/ufw.conf", "ENABLED=yes\n")
        self.b.w("etc/ufw/user.rules", rules)
        self.b.w("etc/ufw/status.txt", status)

    NO_SSH = UFW_OK.replace("22/tcp                     ALLOW IN    Anywhere\n", "", 1)

    def test_a_first_play_that_turns_the_firewall_on_is_kept(self):
        self.first_play()
        self.firewall_on(UFW_OK)
        self.assertEqual(self.b.guard("finish")[0], 0)
        self.assertEqual(self.b.last()["outcome"], "ok")
        self.assertEqual(self.b.r("etc/ufw/ufw.conf"), "ENABLED=yes\n")

    def test_a_first_play_that_stops_before_the_firewall_is_not_reverted(self):
        self.first_play()
        self.assertEqual(self.b.guard("finish")[0], 0)
        self.assertEqual(self.b.last()["outcome"], "ok")

    def test_a_first_play_whose_firewall_shuts_ssh_out_is_reverted(self):
        self.first_play()
        self.firewall_on(self.NO_SSH, "")
        self.assertEqual(self.b.guard("finish")[0], 64)
        self.assertEqual(self.b.last()["failed"], ["firewall-ssh"])
        self.assertEqual(self.b.r("etc/ufw/ufw.conf"), "ENABLED=no\n")
        # With ENABLED=no, only this takes the loaded rules out again.
        self.assertIn("ufw --force disable", self.b.calls())
        self.assertNotIn("systemctl restart ufw", self.b.calls())
        self.assertEqual(self.b.last()["still_failing"], [])

    def test_a_reboot_in_a_first_play_restores_a_firewall_that_shuts_ssh_out(self):
        self.first_play()
        self.firewall_on(self.NO_SSH, "")
        self.assertEqual(self.b.guard("revert", "--reason", "boot", "--no-restart")[0], 0)
        self.assertEqual(self.b.r("etc/ufw/ufw.conf"), "ENABLED=no\n")

    def test_a_reboot_in_a_first_play_keeps_a_firewall_that_admits_ssh(self):
        self.first_play()
        self.firewall_on(UFW_OK)
        self.assertEqual(self.b.guard("revert", "--reason", "boot", "--no-restart")[0], 0)
        self.assertEqual(self.b.r("etc/ufw/ufw.conf"), "ENABLED=yes\n")

    def test_a_first_play_that_breaks_ssh_or_sudo_is_reverted(self):
        cases = [("nosudo-admin", "sudo-admin")]
        if os.geteuid() == 0:  # the probe key file belongs to root
            cases.append(("ssh-fail-admin", "ssh-admin"))
        for flag, check in cases:
            self.first_play()
            self.b.flag(flag)
            rc, out = self.b.guard("finish")
            self.assertEqual(rc, 64, f"{flag}: {out}")
            self.assertIn(check, self.b.last()["failed"])
            self.b.flag(flag, False)

    def test_a_firewall_that_shut_ssh_out_already_is_not_held_against_a_play(self):
        self.b.w("etc/ufw/status.txt", self.NO_SSH)
        self.assertEqual(self.b.guard("begin", "--minutes", "5")[0], 0)
        self.assertEqual(self.b.guard("finish")[0], 0)
        self.assertEqual(self.b.last()["outcome"], "ok")
        self.assertIn("firewall-ssh", self.b.last()["failed_before_and_after"])

    def test_a_reboot_keeps_a_firewall_that_was_off_and_still_is(self):
        # Rules that were loaded for later never shut SSH out while ufw is off.
        self.first_play()
        self.b.w("etc/ufw/user.rules", "-A ufw-user-input -p tcp --dport 443 -j ACCEPT\n")
        self.assertEqual(self.b.guard("revert", "--reason", "boot", "--no-restart")[0], 0)
        self.assertEqual(self.b.r("etc/ufw/user.rules"), "-A ufw-user-input -p tcp --dport 443 -j ACCEPT\n")

    def test_what_is_said_of_an_interrupted_first_play_names_the_command_that_works(self):
        for label, reason, works in [("the first site play", "boot", True), ("the first site play", "stale", True),
                                     ("scaffold abc1234", "boot", False), ("scaffold abc1234", "stale", False)]:
            with self.subTest(label=label, reason=reason):
                self.first_play("--label", label)
                if reason == "boot":
                    self.firewall_on(self.NO_SSH, "")
                    self.assertEqual(self.b.guard("revert", "--reason", "boot", "--no-restart")[0], 0)
                    d = os.path.join("var/spool/vps-notify", os.listdir(os.path.join(self.b.root, "var/spool/vps-notify"))[0])
                    said = self.b.r(d)
                else:
                    self.assertEqual(self.b.guard("begin", "--minutes", "5")[0], 0)
                    said = self.b.notes()
                self.assertEqual("sudo vps-host-apply --first-run --retry" in said, works, said)
                self.assertEqual("next maintenance window" in said, not works, said)
                self.b.cleanup()
                self.b = Box()
                self.addCleanup(self.b.cleanup)

    @unittest.skipUnless(os.geteuid() == 0, "the probe key file belongs to root")
    def test_the_sign_in_check_asks_the_running_sshd(self):
        def check():
            rc, out = self.b.guard("check", "--sign-in", "--json")
            return rc, sorted(k for k, v in json.loads(out).items() if not v["ok"])

        self.assertEqual(check(), (0, []))
        # One refused sign-in, and no key left behind.
        self.assertEqual(sum(" root@" in c for c in self.b.calls()), 1)
        self.assertEqual(os.listdir(os.path.join(self.b.root, "etc/ssh/vps-guard-probe")), [])
        self.b.env["VPS_GUARD_JOURNAL_WAIT"] = "0"
        for flag, failing in [("root-in", ["ssh-keys-only", "ssh-root-refused"]),
                              ("root-open", ["ssh-root-refused"]),
                              ("password-offered", ["ssh-keys-only"]),
                              ("ssh-fail-admin", ["ssh-admin"]),
                              ("journal-broken", ["ssh-root-refused"]),
                              ("journal-no-line", ["ssh-root-refused"]),
                              ("journal-other-user", ["ssh-root-refused"]),
                              ("journal-other-address", ["ssh-root-refused"]),
                              ("journal-late", ["ssh-root-refused"])]:
            self.b.flag(flag)
            self.assertEqual(check(), (1, failing), flag)
            self.b.flag(flag, False)
        # The file on the disk says nothing about it.
        self.b.w("etc/ssh/sshd_config", "PermitRootLogin yes\nPasswordAuthentication yes\n")
        self.assertEqual(check(), (0, []))
        # The line may take a moment.
        self.b.env["VPS_GUARD_JOURNAL_WAIT"] = "10"
        time.sleep(2)
        self.b.flag("journal-late")
        self.assertEqual(check(), (0, []))

    def probe_files(self):
        d = os.path.join(self.b.root, "etc/ssh/vps-guard-probe")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def start(self, *args):
        return subprocess.Popen([sys.executable, "-I", GUARD, *args], env=self.b.env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)

    def probing(self, *args):
        """Start a guard that is slow to sign in, and wait for its key file."""
        self.b.flag("ssh-slow")
        p = self.start(*args)
        for _ in range(200):
            if self.probe_files():
                return p
            time.sleep(0.02)
        self.fail("no probe key was written: " + p.communicate()[0])

    @unittest.skipUnless(os.geteuid() == 0, "the probe key file belongs to root")
    def test_no_key_is_ever_authorised_for_root(self):
        p = self.probing("check", "--sign-in")
        seen = set()
        while p.poll() is None:
            seen.update(self.probe_files())
        p.communicate()
        self.assertIn("admin", seen)
        self.assertEqual({n for n in seen if "root" in n}, set())

    @unittest.skipUnless(os.geteuid() == 0, "the probe key file belongs to root")
    def test_a_stop_signal_removes_the_probe_key(self):
        for args in (("check",), ("check", "--sign-in")):
            for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                with self.subTest(args=args, signal=sig):
                    p = self.probing(*args)
                    p.send_signal(sig)
                    p.communicate()
                    self.assertEqual((p.returncode, self.probe_files()), (-sig, []))

    @unittest.skipUnless(os.geteuid() == 0, "the probe key file belongs to root")
    def test_a_boot_removes_the_probe_key_that_a_kill_left(self):
        p = self.probing("check", "--sign-in")
        p.kill()
        p.communicate()
        self.assertEqual(self.probe_files(), ["admin"])
        self.assertEqual(self.b.guard("revert", "--reason", "boot", "--no-restart")[0], 0)
        self.assertEqual(self.probe_files(), [])
        with open(os.path.join(HERE, "../templates/vps-access-revert-boot.service.j2")) as f:
            conditions = [ln.strip() for ln in f if ln.startswith("Condition")]
        self.assertEqual(conditions, ["ConditionPathExists=|/var/lib/vps-access-guard/state.json",
                                      "ConditionDirectoryNotEmpty=|/etc/ssh/vps-guard-probe"])

    @unittest.skipUnless(os.geteuid() == 0, "the probe key file belongs to root")
    def test_a_probe_key_that_stays_fails_the_check(self):
        # A directory is what root cannot unlink.
        os.makedirs(os.path.join(self.b.root, "etc/ssh/vps-guard-probe/stuck"))
        for args in (("check",), ("check", "--sign-in")):
            rc, out = self.b.guard(*args)
            self.assertEqual(rc, 1, out)
            self.assertRegex(out, "FAIL probe-removed: .*vps-guard-probe/stuck")
            self.assertEqual(out.count("FAIL"), 1, out)
        self.assertEqual(self.b.guard("revert", "--reason", "boot", "--no-restart")[0], 1)

    @unittest.skipUnless(os.geteuid() == 0, "the probe key file belongs to root")
    def test_two_checks_at_once_wait_for_each_other(self):
        first = self.probing("check", "--sign-in")
        time.sleep(0.4)
        second = self.start("check", "--sign-in")
        for p in (first, second):
            out = p.communicate()[0]
            self.assertEqual(p.returncode, 0, out)
        self.assertEqual(self.probe_files(), [])

    def test_a_firewall_failure_re_adds_the_ssh_rule_and_keeps_the_rest(self):
        self.b.flag("ufw-allow-fixes")
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/ufw/status.txt", UFW_OK.replace("22/tcp                     ALLOW IN    Anywhere\n", "", 1))
        self.b.w("etc/ufw/user.rules", "-A ufw-user-input -p tcp --dport 80 -j ACCEPT\n")
        self.assertEqual(self.b.guard("finish")[0], 64)
        self.assertIn("ufw allow 22/tcp", self.b.calls())
        self.assertEqual(self.b.r("etc/ufw/user.rules"), "-A ufw-user-input -p tcp --dport 80 -j ACCEPT\n")

    def test_a_shadow_line_reaches_no_log_alert_record_or_manifest(self):
        h = "$6$saltsalt$SECRETHASHSECRETHASHSECRETHASH"
        self.b.w("etc/shadow", f"root:*:1:0:::::\nadmin:{h}:1:0:::::\ndeploy:!:1:0:::::\n")
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/shadow", "root:*:1:0:::::\nadmin:!:1:0:::::\ndeploy:!:1:0:::::\n")
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 64, out)
        self.assertIn(h, self.b.r("etc/shadow"), "the shadow line was not restored")
        seen = out + self.b.notes() + self.b.r("var/lib/vps-access-guard/last.json")
        snap = os.path.join(self.b.root, "var/lib/vps-access-guard/snap/last-reverted/manifest.json")
        seen += open(snap).read()
        self.assertNotIn("SECRETHASH", seen)

    def test_a_sudo_admin_failure_restores_admins_grant_and_keeps_deploys_tightening(self):
        self.assertEqual(self.b.guard("begin")[0], 0)
        os.unlink(os.path.join(self.b.root, "etc/sudoers.d/admin"))
        self.b.w("etc/sudoers.d/deploy", 'deploy ALL=(root) NOPASSWD:/usr/local/sbin/vps-deploy "status"\n')
        self.b.flag("nosudo-admin")
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 64, out)
        self.assertEqual(self.b.r("etc/sudoers.d/admin"), "admin ALL=(ALL) NOPASSWD:ALL\n")
        self.assertIn('"status"', self.b.r("etc/sudoers.d/deploy"))

    def test_an_invalid_sudoers_puts_the_whole_tree_back(self):
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/sudoers.d/zz-new", "BAD LINE\n")
        self.b.w("etc/sudoers.d/deploy", 'deploy ALL=(root) NOPASSWD:/usr/local/sbin/vps-deploy "status"\n')
        os.unlink(os.path.join(self.b.root, "etc/sudoers.d/admin"))
        self.b.flag("nosudo-admin")
        self.assertEqual(self.b.guard("finish")[0], 64)
        self.assertFalse(os.path.exists(os.path.join(self.b.root, "etc/sudoers.d/zz-new")))
        self.assertNotIn('"status"', self.b.r("etc/sudoers.d/deploy"))

    def test_a_symlinked_authorized_keys_is_not_followed(self):
        outside = os.path.join(self.b.root, "outside-keys")
        with open(outside, "w") as f:
            f.write(KEY_A)
        keys = os.path.join(self.b.root, "home/admin/.ssh/authorized_keys")
        os.unlink(keys)
        os.symlink(outside, keys)
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        self.assertEqual(self.b.guard("finish")[0], 64)
        with open(outside) as f:
            self.assertEqual(f.read(), KEY_A)
        self.assertTrue(os.path.islink(keys))

    def test_writes_go_through_the_directory_descriptor_not_the_path(self):
        import importlib.machinery, importlib.util
        os.environ["VPS_GUARD_ROOT"] = self.b.root
        loader = importlib.machinery.SourceFileLoader("guardmod", GUARD)
        spec = importlib.util.spec_from_loader("guardmod", loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        e = m.account_entry("admin")
        fd = m.open_ssh_dir(e)
        self.assertIsNotNone(fd)
        # The path is swapped for a link to a directory elsewhere after the descriptor was opened.
        real = os.path.join(self.b.root, "home/admin/.ssh")
        moved = real + ".moved"
        elsewhere = os.path.join(self.b.root, "elsewhere")
        os.makedirs(elsewhere)
        os.rename(real, moved)
        os.symlink(elsewhere, real)
        try:
            m.write_at(fd, "authorized_keys", b"NEW\n", 0o600, os.getuid(), os.getgid())
        finally:
            os.close(fd)
        self.assertEqual(os.listdir(elsewhere), [], "the write followed the swapped path")
        with open(os.path.join(moved, "authorized_keys")) as f:
            self.assertEqual(f.read(), "NEW\n")
        # And a descriptor is refused for the link that now stands in the path.
        self.assertIsNone(m.open_ssh_dir(e))

    def test_a_symlinked_dot_ssh_is_never_followed(self):
        outside = os.path.join(self.b.root, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "authorized_keys"), "w") as f:
            f.write(KEY_A)
        shutil.rmtree(os.path.join(self.b.root, "home/admin/.ssh"))
        os.symlink(outside, os.path.join(self.b.root, "home/admin/.ssh"))
        listing = lambda: sorted((n, os.stat(os.path.join(outside, n)).st_mtime_ns) for n in os.listdir(outside))
        before = listing()
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 64, out)
        self.assertEqual(listing(), before, "the guard wrote through a symlinked ~/.ssh")
        self.assertEqual(os.listdir(os.path.join(self.b.root, "etc/ssh/vps-guard-probe")), [])
        # The keys check does not count a file behind the link.
        self.assertEqual(self.b.guard("check", "--json")[0], 1)

    def test_a_lapsed_lease_with_access_intact_puts_nothing_back_but_the_marker(self):
        self.assertEqual(self.b.guard("begin", "--minutes", "5")[0], 0)
        self.b.w("var/lib/vps-site-applied", "b" * 40 + "\n")
        self.b.w("etc/ssh/sshd_config.d/20-more.conf", "ClientAliveInterval 300\n")
        with open(os.path.join(self.b.root, "var/lib/vps-access-guard/state.json")) as f:
            d = json.load(f)
        self.set_deadline(os.path.join(self.b.root, "var/lib/vps-access-guard/state.json"), 1)
        rc, out = self.b.guard("revert", "--reason", "timer", "--stop-play")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.b.last()["outcome"], "abandoned")
        self.assertEqual(self.b.r("var/lib/vps-site-applied"), "a" * 40 + "\n")
        self.assertEqual(self.b.r("etc/ssh/sshd_config.d/20-more.conf"), "ClientAliveInterval 300\n")
        self.assertFalse(self.b.state())

    def test_a_revert_puts_the_applied_marker_back(self):
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("var/lib/vps-site-applied", "b" * 40 + "\n")
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        self.assertEqual(self.b.guard("finish")[0], 64)
        self.assertEqual(self.b.r("var/lib/vps-site-applied"), "a" * 40 + "\n")

    def test_a_check_that_failed_before_is_not_held_against_the_change(self):
        self.b.flag("caddy-down")
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/ssh/sshd_config.d/20-more.conf", "ClientAliveInterval 300\n")
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 0, out)
        self.assertIn("caddy", out)
        # ... but a check that passed before and fails after is.
        self.b.flag("caddy-down", False)
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.flag("caddy-down")
        self.assertEqual(self.b.guard("finish")[0], 0)
        self.assertIn("caddy", self.b.last()["alerts"])

    def test_the_timer_waits_while_the_lease_is_current_and_reverts_when_it_lapses(self):
        self.assertEqual(self.b.guard("begin", "--minutes", "5")[0], 0)
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        rc, out = self.b.guard("revert", "--reason", "timer", "--stop-play")
        self.assertEqual(rc, 0, out)
        self.assertTrue(self.b.state(), "the timer reverted a change whose lease was current")
        self.assertEqual(self.b.r("etc/ssh/sshd_config"), "BROKEN\n")
        self.assertTrue(len([c for c in self.b.calls() if c.startswith("systemd-run")]) >= 2, "the timer did not re-arm itself")
        # The apply dies: no renewal, and the deadline passes.
        st = os.path.join(self.b.root, "var/lib/vps-access-guard/state.json")
        self.set_deadline(st, 1)
        rc, out = self.b.guard("revert", "--reason", "timer", "--stop-play")
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.b.state())
        self.assertEqual(self.b.r("etc/ssh/sshd_config"), "Port 22\nPermitRootLogin no\n")
        self.assertIn("systemctl stop vps-host-apply-run.service vps-host-apply-check.service vps-host-apply.service", self.b.calls())
        self.assertEqual(self.b.last()["reason"], "timer")

    def test_renew_moves_the_deadline(self):
        self.assertEqual(self.b.guard("begin", "--minutes", "5")[0], 0)
        st = os.path.join(self.b.root, "var/lib/vps-access-guard/state.json")
        self.set_deadline(st, 1)
        self.assertEqual(self.b.guard("renew")[0], 0)
        with open(st) as f:
            self.assertGreater(json.load(f)["deadline"], 1_000_000)

    def test_a_reboot_while_armed_restores_before_services_start(self):
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        n = len(self.b.calls())
        rc, out = self.b.guard("revert", "--reason", "boot", "--no-restart")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.b.r("etc/ssh/sshd_config"), "Port 22\nPermitRootLogin no\n")
        self.assertFalse(self.b.state())
        later = self.b.calls()[n:]
        self.assertFalse([c for c in later if c.startswith("systemctl restart")], "a boot revert restarted a service it is ordered before")
        self.assertEqual(self.b.last()["reason"], "boot")

    def test_revert_with_nothing_armed_does_nothing(self):
        rc, out = self.b.guard("revert", "--reason", "timer")
        self.assertEqual(rc, 0)
        self.assertEqual(self.b.guard("revert", "--reason", "boot", "--no-restart")[0], 0)

    def test_a_stale_arm_is_reverted_before_the_next_begin(self):
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/ssh/sshd_config.d/10-local.conf", "AllowUsers nobody\nBROKEN\n")
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        rc, out = self.b.guard("begin")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.b.r("etc/ssh/sshd_config.d/10-local.conf"), "AllowUsers admin deploy\n")
        self.assertEqual(self.b.guard("finish")[0], 0)

    def test_it_does_not_begin_when_the_timer_cannot_be_armed(self):
        self.b.flag("no-systemd-run")
        rc, out = self.b.guard("begin")
        self.assertEqual(rc, 65, out)
        self.assertFalse(self.b.state())

    def test_protect_runs_the_command_and_exits_with_its_status(self):
        rc, out = self.b.guard("protect", "--", sys.executable, "-c", "import sys; sys.exit(3)")
        self.assertEqual(rc, 3, out)
        self.assertFalse(self.b.state())
        self.assertEqual(self.b.last()["outcome"], "ok")
        script = f"open({os.path.join(self.b.root, 'etc/ssh/sshd_config')!r}, 'w').write('BROKEN')"
        rc, out = self.b.guard("protect", "--", sys.executable, "-c", script)
        self.assertEqual(rc, 64, out)
        self.assertEqual(self.b.r("etc/ssh/sshd_config"), "Port 22\nPermitRootLogin no\n")

    def test_only_the_accounts_own_lines_come_back(self):
        self.assertEqual(self.b.guard("begin")[0], 0)
        uid, gid = os.getuid(), os.getgid()
        # The play adds a system account (a package did) and changes deploy's shell.
        self.b.w("etc/passwd", f"root:x:0:0::/root:/bin/bash\nadmin:x:{uid}:{gid}::/home/admin:/bin/bash\n"
                 f"deploy:x:{uid}:{gid}::/home/deploy:/usr/sbin/nologin\nfoo:x:998:998::/nonexistent:/usr/sbin/nologin\n")
        self.b.w("etc/ssh/sshd_config", "BROKEN\n")
        self.assertEqual(self.b.guard("finish")[0], 64)
        pw = self.b.r("etc/passwd")
        self.assertIn(":/home/deploy:/bin/bash", pw)
        self.assertIn("foo:x:998", pw)

    def test_the_parts_of_the_firewall_parser(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("vag", GUARD)
        spec = importlib.util.spec_from_loader("vag", loader)
        m = importlib.util.module_from_spec(spec)
        os.environ["VPS_GUARD_ROOT"] = self.b.root
        loader.exec_module(m)
        fw = m.parse_ufw(UFW_OK)
        self.assertEqual([m.port_verdict(fw, p) for p in (22, 80, 443, 5432)], ["allow", "allow", "allow", "none"])
        fw = m.parse_ufw(UFW_OK.replace("22/tcp                     ALLOW IN    Anywhere\n",
                         "22/tcp                     DENY IN     Anywhere\n22/tcp                     ALLOW IN    Anywhere\n", 1))
        self.assertEqual(m.port_verdict(fw, 22), "deny")
        fw = m.parse_ufw(UFW_OK.replace("Anywhere on lo", "Anywhere                   DENY IN     Anywhere\nAnywhere on lo"))
        self.assertEqual(m.port_verdict(fw, 80), "allow")
        fw = m.parse_ufw("Status: active\nDefault: deny (incoming), allow (outgoing)\n\nTo  Action  From\n--  ------  ----\n"
                         "Anywhere                   DENY IN     Anywhere\n80/tcp                     ALLOW IN    Anywhere\n")
        self.assertEqual(m.port_verdict(fw, 80), "deny")
        fw = m.parse_ufw("Status: active\nDefault: deny (incoming)\n\nTo  Action  From\n--  ------  ----\n"
                         "6000:6010/tcp              ALLOW IN    Anywhere\n80,443/tcp                 ALLOW IN    Anywhere\n22/tcp                     ALLOW IN    10.0.0.0/8\n")
        self.assertEqual([m.port_verdict(fw, p) for p in (6005, 443, 22)], ["allow", "allow", "none"])
        self.assertEqual(m.valid_keys(os.path.join(self.b.root, "home/admin/.ssh/authorized_keys")), 1)

    def test_a_key_file_with_only_the_probe_has_no_key(self):
        self.b.w("home/admin/.ssh/authorized_keys",
                 'restrict,command="/usr/bin/id -un" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPROBEPROBEPROBEPROBEPROBEPR vps-access-guard-probe\n')
        self.assertEqual(self.b.guard("begin")[0], 0)
        self.b.w("etc/ssh/sshd_config.d/20-more.conf", "ClientAliveInterval 300\n")
        rc, out = self.b.guard("finish")
        self.assertEqual(rc, 0, out)
        self.assertIn("keys-admin", out)  # failed before and after: reported, not held against the change

    def test_the_state_directory_is_root_only_and_the_probe_key_private(self):
        self.assertEqual(self.b.guard("begin")[0], 0)
        d = os.path.join(self.b.root, "var/lib/vps-access-guard")
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, "probe_ed25519")).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, "state.json")).st_mode), 0o600)
        self.b.guard("finish")


if __name__ == "__main__":
    unittest.main(verbosity=1)
