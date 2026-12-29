#!/usr/bin/env python3
"""Tests for scripts/complexity-ledger.py (run: python3 scripts/tests/test_complexity_ledger.py).

The fixture below is a small repository whose every count was decided by hand
before the ledger was written. A change to a rule in the ledger shows up here
as a changed number."""

import importlib.util
import json
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "complexity-ledger.py")
spec = importlib.util.spec_from_file_location("ledger", SCRIPT)
ledger = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ledger)

PIN_A = "a" * 64
PIN_B = "b" * 64
PIN_C = "c" * 64
SHAPES = "docker/tests/fixtures/server-shapes"

FIXTURE = {
    # The scaffold's own Caddy: one init that exits and one proxy that stays.
    "docker/caddy.base.yml": f"""
services:
  caddy-init:
    image: caddy:2@sha256:{PIN_A}
    restart: "no"
  caddy:
    image: caddy:2@sha256:{PIN_A}
    restart: unless-stopped
""",
    # An image without a digest outside the tests counts as unpinned.
    "docker/egress-proxy.yml": """
services:
  egress:
    image: nginx:1
    restart: unless-stopped
  egress-two:
    image: ${EGRESS_IMAGE}
    restart: unless-stopped
""",
    # Markers and headers the renderer reads: two markers, two headers.
    "docker/render-caddy-routes.sh": """
# scaffold-app: names the app; scaffold-lint: public -- why
grep 'scaffold-lint:' "$f"
# strips Remote-User and Remote-Email from the client
""",
    # A marker in a test is not a contract.
    "docker/tests/test-render.sh": f"echo 'scaffold-other:' Remote-Groups caddy@sha256:{PIN_C}\n",
    f"{SHAPES}/alpha/docker-compose.yml": """
include:
  - scaffold/docker/caddy.base.yml
  - .generated/caddy/networks.yml
  - apps/web/docker-compose.yml
  - apps/gone/docker-compose.yml
""",
    f"{SHAPES}/alpha/.scaffold-server.yml": "first_party_owners: [someone]\nname: alpha\n",
    # Two persistent services through an anchor, one more through a nested
    # include, a migration that exits, and a service behind a profile.
    f"{SHAPES}/alpha/apps/web/docker-compose.yml": """
include:
  - extra.yml
x-base: &base
  restart: unless-stopped
services:
  web:
    <<: *base
    image: registry.example/web:1
  worker:
    <<: *base
    image: registry.example/web:1
  migrate:
    image: registry.example/web:1
  debug:
    image: registry.example/web:1
    restart: always
    profiles: [debug]
""",
    # An app may add volumes to the scaffold's Caddy; Caddy stays persistent.
    f"{SHAPES}/alpha/apps/web/extra.yml": """
services:
  caddy:
    volumes:
      - ./web.caddy:/etc/web.caddy:ro
  cache:
    image: registry.example/cache:1
    restart: always
""",
    f"{SHAPES}/alpha/apps/web/.env.example": "A=1\nB=\n# a comment\n\nexport C=2\n",
    f"{SHAPES}/beta/docker-compose.yml": "include:\n  - scaffold/docker/caddy.base.yml\n",
    # Go: two direct requirements, one indirect, four modules in go.sum.
    "deployd/go.mod": """module example.invalid/deployd

go 1.24

require (
\tgithub.com/a/one v1.0.0
\tgithub.com/b/two v1.0.0 // indirect
)

require github.com/c/three v1.2.0
""",
    "deployd/go.sum": """github.com/a/one v1.0.0 h1:x=
github.com/a/one v1.0.0/go.mod h1:x=
github.com/b/two v1.0.0 h1:x=
github.com/c/three v1.2.0 h1:x=
github.com/d/four v0.1.0/go.mod h1:x=
""",
    "deployd/engine_test.go": "// scaffold-test: Remote-Test\n",
    "scripts/tool/go.mod": "module example.invalid/tool\n\ngo 1.24\n",
    "requirements.txt": "# pinned\nansible-lint==1.0\nmolecule==2.0\n",
    "scripts/lab/requirements-browser.txt": "playwright==1.0\n",
    "ansible/requirements.yml": """
collections:
  - name: ansible.posix
    version: "1"
  - name: devsec.hardening
    version: "2"
""",
    "ansible/roles/a/defaults/main.yml": "a_one: 1\na_two: [x]\n",
    "ansible/roles/b/defaults/main.yml": "---\nb_one: true\n",
    "ansible/group_vars/all.yml": "os_setting: 1\n",
    # One setuid grant, and three sudoers rules naming two commands.
    "ansible/roles/a/tasks/main.yml": """
- name: A setuid helper
  ansible.builtin.file:
    path: /usr/local/bin/helper
    mode: "4755"
- name: AIDE rules name the setgid attribute, which is not a grant
  ansible.builtin.copy:
    content: |
      /usr/sbin/auditctl p+i+n+u+g+s+b+acl+xattrs+sha512
- name: An ordinary script
  ansible.builtin.copy:
    dest: /usr/local/bin/other
    mode: "0755"
- name: A unit written inline, run as root
  ansible.builtin.copy:
    dest: /etc/systemd/system/fw.service
    content: |
      [Service]
      Type=oneshot
      ExecStart=/usr/local/sbin/fw
- name: A drop-in is not a unit
  ansible.builtin.copy:
    dest: /etc/systemd/system/fw.service.d/x.conf
    content: |
      [Service]
      Nice=19
- name: Admin sudo
  ansible.builtin.copy:
    dest: /etc/sudoers.d/admin
    content: "{{ admin_user }} ALL=(ALL) NOPASSWD:ALL\\n"
""",
    "ansible/roles/b/templates/sudoers-deploy.j2": """# Managed
{% if restricted %}
{{ deploy_user }} ALL=(root) NOPASSWD:/usr/local/sbin/vps-deploy ""
{{ deploy_user | user_name }} ALL=(root) NOPASSWD:/usr/local/sbin/vps-app-logs *
{% else %}
{{ deploy_user }} ALL=(ALL) NOPASSWD:ALL
{% endif %}
Defaults logfile=/var/log/sudo.log
""",
    # Units: a root one-shot, a daemon as another user, a root daemon.
    "ansible/roles/a/files/a.service": "[Service]\nType=oneshot\nExecStart=/usr/local/bin/a\n",
    "ansible/roles/b/templates/b.service.j2": "[Service]\nType=simple\nUser=nobody\nExecStart=/usr/local/bin/b\n",
    "ansible/roles/b/files/c.service": "[Service]\nExecStart=/usr/local/sbin/c\n",
    "ansible/host-expectations.tsv": """# timer when max_age
a.timer   always   1h
b.timer   var:x    2h
exempt c.timer reason
""",
    # A probe's fixture builds a local image; fixtures are not counted.
    "scripts/containment/fixture/apps/x/docker-compose.yml": "services:\n  x:\n    image: probe:local\n",
    ".github/workflows/ci.yml": f"      image: ghcr.io/x/tool:1@sha256:{PIN_B}\n",
    "server-files/MANIFEST": "# header\nexact    scripts/a.sh\nref      .github/workflows/ci.yml\nretired  scripts/old.sh\n",
    "docs/01-prerequisites.md": """# Prerequisites

## What a person sets up outside the laptop

- **A GitHub account** that holds the repo.
- **A domain** whose records you can change.
- **A VPS** at a provider.

## 1. SSH key pair
- **Not a service** in another section.
""",
    "docs/09-recovery.md": """# Recovery

## What a rebuild needs

1. **The server repo**.

## The rebuild drill

1. Create a fresh VPS.
2. Recover the inventory.
   1. An indented sub-step is not a step.
3. Verify.

### RTO log

## Failure modes
1. Not a step.
""",
    "upgrading.d/2026-01-01-one.md": "## 2026-01-01 One\n\nAuto-apply: yes\n",
    "upgrading.d/2026-01-02-two.md": "## 2026-01-02 Two\n\nAuto-apply: no — run the play\n",
    "upgrading.d/2026-01-03-three.md": "## 2026-01-03 Three\n\nAuto-apply: no — re-render\n",
}


def tree(files):
    root = tempfile.mkdtemp()
    for path, text in files.items():
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
    # A link to a device in a pull request's tree must not hang the ledger.
    os.symlink("/dev/zero", os.path.join(root, "docker", "zero.yml"))
    os.symlink("/dev/zero", os.path.join(root, "docs", "09-recovery-link.md"))
    return root


class Counts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = ledger.measure(tree(FIXTURE))
        cls.counts = dict((key, value) for key, _label, value in cls.result["counts"])

    def test_persistent_services_per_shape(self):
        self.assertEqual(self.counts["services.persistent.alpha"], 4)  # caddy, web, worker, cache
        self.assertEqual(self.counts["services.persistent.beta"], 1)   # caddy
        alpha = self.result["details"]["shapes"]["alpha"]
        self.assertEqual(alpha["persistent"], ["cache", "caddy", "web", "worker"])
        self.assertEqual(alpha["one_shot"], ["caddy-init", "migrate"])
        self.assertEqual(alpha["profile_only"], ["debug"])
        self.assertEqual(alpha["missing_includes"], ["apps/gone/docker-compose.yml"])

    def test_host_units_and_timers(self):
        self.assertEqual(self.counts["services.host_daemons"], 2)
        self.assertEqual(self.counts["services.host_timers"], 2)

    def test_dependencies(self):
        self.assertEqual(self.counts["deps.go.direct"], 2)
        self.assertEqual(self.counts["deps.go.modules"], 4)
        self.assertEqual(self.counts["deps.python.direct"], 3)
        self.assertEqual(self.counts["deps.ansible.collections"], 2)
        self.assertEqual(self.counts["deps.images.pinned"], 2)
        self.assertEqual(self.counts["deps.images.unpinned"], 1)
        self.assertEqual(self.result["details"]["images_from_variables"], 1)
        mods = {m["path"]: m for m in self.result["details"]["go_modules"]}
        self.assertEqual(mods["deployd"], {"path": "deployd", "direct": 2, "indirect": 1, "go_sum_modules": 4})
        self.assertEqual(mods["scripts/tool"]["go_sum_modules"], 0)

    def test_privileged(self):
        self.assertEqual(self.counts["privileged.setuid"], 1)
        self.assertEqual(self.counts["privileged.sudoers_rules"], 4)
        self.assertEqual(self.counts["privileged.sudo_commands"], 2)
        self.assertEqual(self.counts["privileged.sudo_unrestricted"], 2)
        self.assertEqual(self.counts["privileged.root_units"], 3)  # a, c and the inline fw
        self.assertIn("fw.service", self.result["details"]["root_units"])

    def test_configuration(self):
        self.assertEqual(self.counts["config.inventory_variables"], 3)
        self.assertEqual(self.counts["config.group_vars"], 1)
        self.assertEqual(self.counts["config.app_settings.alpha"], 3)
        self.assertEqual(self.counts["config.app_settings.beta"], 0)
        self.assertEqual(self.counts["config.server_settings.alpha"], 2)

    def test_contracts(self):
        self.assertEqual(self.counts["contracts.caddy_markers"], 2)
        self.assertEqual(self.counts["contracts.identity_headers"], 2)
        self.assertEqual(self.counts["contracts.server_files"], 2)
        self.assertEqual(self.result["details"]["caddy_markers"], ["scaffold-app", "scaffold-lint"])

    def test_external_recovery_and_interventions(self):
        self.assertEqual(self.counts["external.services"], 3)
        self.assertEqual(self.counts["recovery.rebuild_steps"], 3)
        self.assertEqual(self.counts["upgrades.auto_apply_no"], 2)
        self.assertEqual(self.counts["upgrades.notes"], 3)

    def test_uncounted_measures_carry_a_reason(self):
        names = {label: reason for label, reason in self.result["not_counted"]}
        self.assertIn("1 image line", names["Images set from a variable"])
        for label in ("Backwards-compatibility modes", "Python transitive dependencies",
                      "Packaged host daemons", "Identity claims", "Images set from a variable"):
            self.assertIn(label, names)
            self.assertTrue(names[label])

    def test_the_result_is_json(self):
        json.loads(json.dumps(self.result))


class Diff(unittest.TestCase):
    def ledger_with(self, **values):
        base = [["a", "Measure A", 1], ["b", "Measure B", 2]]
        return {"counts": [[k, label, values.get(k, v)] for k, label, v in base], "not_counted": []}

    def test_no_change_gives_no_comment(self):
        self.assertEqual(ledger.diff(self.ledger_with(), self.ledger_with()), "")

    def test_a_change_lists_only_the_changed_rows(self):
        text = ledger.diff(self.ledger_with(), self.ledger_with(b=5))
        self.assertIn("| Measure B | 2 | 5 | +3 |", text)
        self.assertNotIn("Measure A", text)
        self.assertIn(ledger.MARKER, text)

    def test_a_new_or_removed_measure_is_shown(self):
        head = self.ledger_with()
        head["counts"].append(["c", "Measure C", 4])
        self.assertIn("| Measure C | – | 4 | new |", ledger.diff(self.ledger_with(), head))
        self.assertIn("| Measure C | 4 | – | removed |", ledger.diff(head, self.ledger_with()))


class ThisRepository(unittest.TestCase):
    def test_the_real_repository_measures(self):
        result = ledger.measure(os.path.join(HERE, "..", ".."))
        counts = dict((k, v) for k, _l, v in result["counts"])
        self.assertGreater(counts["services.persistent.server1"], 0)
        self.assertGreater(counts["recovery.rebuild_steps"], 0)
        self.assertGreater(counts["external.services"], 0)
        self.assertGreater(counts["deps.images.pinned"], 0)
        self.assertGreater(counts["privileged.sudoers_rules"], 0)


if __name__ == "__main__":
    unittest.main()
