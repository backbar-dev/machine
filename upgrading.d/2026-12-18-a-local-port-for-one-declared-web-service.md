## 2026-12-18 — A local port for one declared web service

Auto-apply: no — the host checks an additional network setting in the deploy gate. Review the change before applying it with `sudo vps-host-apply --notes-done`.

The server can grant one copy a local TCP port. Only the proxy publishes
that port, on 127.0.0.1. The web service stays on its own networks. The
host checks the copy's decisions, image, proxy binding and fixed address
before accepting the web service's address on its internal network.

Apply the host change before granting a port. This installs the updated
shell deploy and, on hosts that use it, vps-deployd 0.1.12. Each recreates
the web service and relay together when a network changes, including on
rollback. A held image keeps both services and the app's previous backup
plan. A change to the proxy configuration replaces the relay on the first
successful update, even after a hold.

Before granting a port, check that the host runs Docker 28 or newer.
Use the release tree with deploy_verify_signature and deploy_two_signature
enabled and the administrator's key in deploy_allowed_signers. The
unrestricted checkout cannot enforce this rule. With the two-signature
rule off, the release tree only logs the decision.

The grant is optional. Existing services keep their network settings.
