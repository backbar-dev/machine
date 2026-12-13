## 2026-12-08 — A new server ends restricted, signed and with a distinct admin key, with no setting changed

Auto-apply: yes

The role defaults now describe the secure posture: `deploy_restricted_mode: true`,
`deploy_release_tree: true` and `deploy_verify_signature: true`, and
`deploy_admin_public_key` has no default. Previously the admin key followed
the deploy key and the other three defaulted to off. A server that already
sets the three settings and a dedicated admin key behaves exactly as before.

**The site play and `check-inventory.sh` now refuse four things** unless the
inventory declares a named exception with a reason:

- `deploy_restricted_mode: false` needs the `unrestricted-deploy` exception.
- `deploy_verify_signature: false` needs `unsigned-deploy`.
- `deploy_release_tree: false` needs `checkout-layout`.
- An admin key equal to the deploy key needs `shared-admin-key`. An empty admin
  key is always refused.

```yaml
deploy_access_exceptions:
  - name: shared-admin-key
    reason: "One key for a single-operator public-data box, to be split by 2027-03-31."
```

The exceptions replace `deploy_admin_key_allow_shared`,
`deploy_restricted_checkout_ok` and `deploy_restricted_unsigned_ok`, which no
longer have any effect. The preflight also refuses `ansible_user: deploy`
while restricted mode is on. Each exception is listed in
`/etc/vps-scaffold/access-exceptions` on the server and in the register in
docs/08.

**Servers checked on 2026-12-08** against their tracked inventories:

- Three checked servers already satisfy the
  defaults and need nothing.
- One checked server runs unrestricted with one key for deploy and admin, and
  connects as `deploy`. Until the owner issues separate keys, add this to its
  inventory so that nothing changes:

  ```yaml
  deploy_restricted_mode: false
  deploy_access_exceptions:
    - name: unrestricted-deploy
      reason: "Default access model until the owner issues separate keys and restricted mode is switched on."
    - name: shared-admin-key
      reason: "One key for deploy and admin until the owner issues a separate admin key."
  ```

  Removing both exceptions, with a dedicated admin key and `ansible_user: admin`,
  moves it to the new default (docs/05, "Moving an older server to restricted mode").
- `backbar-run` shares one key under the old `deploy_admin_key_allow_shared`
  (which no longer has any effect). Replace that line with the
  `shared-admin-key` exception and the same kind of reason, until the owner
  issues a separate admin key.

A server applies this note by itself wherever its inventory passes
`check-inventory.sh`, which is every server that sets a dedicated admin key and
no weaker access setting. Where the inventory fails, `vps-host-apply` asks a
person, naming the failing line, and the server repo's CI fails so the
scaffold bump cannot merge; the site play also refuses before it narrows or
widens any access. Two checked servers fail today, so
they need the inventory change above before their bump; the owner will issue
them separate keys in due course.

**Three more changes in this note.** The deploy account may no longer enable
lingering for itself: the role installs a polkit rule and ends any lingering
it finds. After a server's first clean release-tree deploy, the play removes
the read-only deploy key and Docker login from the deploy account's home, and
removes `/opt/deploy-legacy`. Nothing in the scaffold refers to the legacy
checkout after the first switch (`vps-release` only renames to it, and refuses to
switch while it exists), and the play keeps the directory if any container still
mounts a path under it. `post-provision-smoke-test.sh --strict` now fails on the
unrestricted model, the checkout layout, a shared admin key, a stray
`/etc/sudoers.d` file or deploy lingering, unless the server declares the
matching exception; `restore.sh` stops on the same findings (`--access-only`).
`check-inventory.sh` refuses the three retired switches, and an unrestricted,
unsigned, checkout or shared-key setting without its exception. A drill box
has no exemption: `vps_drill_box` on the main branch is refused, and the
secrets file may not set `molecule_test` or any access setting.

Bootstrap runs as root and sets the same narrowed sudoers as the site play,
so no wider access from provisioning persists after it ends. The drill build
and `make cis-scan` now declare their own exceptions in place of the three
retired switches.
