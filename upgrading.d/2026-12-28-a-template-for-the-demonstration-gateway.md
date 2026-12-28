## 2026-12-28 — A template for the demonstration gateway

Auto-apply: yes

- `docs/templates/auth-demo` is a ready folder for a demonstration gateway,
  and docs/07 gives the steps to set one up.
- `scripts/setup.sh gateway-keys` writes no `TOTP_SETUP_CODE` for a gateway
  with `DEMO_MODE`, because the demonstration build does not start with it.
- A deploy sends an alert when the server has a demonstration gateway and its
  reset is not installed yet. The host layer installs the reset, so
  `sudo vps-host-apply` ends this at once. The nightly run does so too, unless
  automatic host applies are off, on hold or waiting for a person.
- The reset leaves out an app that the last deploy held back and that has no
  container. Before, such an app kept the whole demonstration from being reset.
- Nothing changes on a server without a demonstration gateway.

**Operator actions.** None. When a demonstration gateway refuses to start
because of `TOTP_SETUP_CODE`, remove that line from
`secrets/apps/auth-demo/.env.sops` with `sops`, commit it signed and push.
