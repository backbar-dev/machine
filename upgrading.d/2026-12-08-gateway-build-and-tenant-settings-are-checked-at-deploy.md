## 2026-12-08 — The gateway's build and an app's tenant settings are checked at deploy

Auto-apply: yes

`check-app-declarations.py`, which both deploy paths run before anything
changes, now holds an app back in two more cases (docs/04, "What an app may
declare"):

- The image is the sign-in gateway's demonstration build
  (`org.backbar.gateway.build=demo`) and `ansible/inventory.yml` does not set
  `provision_demo_server: true`, or whose `provision_data_class` lines name
  anything but `public`; or the image is the standard build on a server
  that is marked.
- A service sets `GATEWAY_SENDS_TENANT=true` without
  `GATEWAY_ASSERTION=enforce`. The kit refuses to start such an app as well;
  the deploy now refuses it earlier and names the setting to change.

The link renderer also refuses an app folder named `link_...`, because that
name is kept for the networks of declared links.

**Operator actions.** None on an ordinary server. A demonstration server adds
`provision_demo_server: true` to its host in `ansible/inventory.yml` before it
deploys the gateway's demonstration build.
