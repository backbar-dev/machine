## 2026-12-07 — An app can ask the deploy to check its settings before its containers are replaced

Auto-apply: yes

On 2026-10-31 a gateway setting written `RATELIMIT_PER_EMAIL_CEILING=6/h`
(the gateway needs `6/1h`) crash-looped the sign-in gateway, and every gated
site with it, for about eight minutes. The gateway has had `-check-config`
since vps-scaffold-auth 5dac9d0 (2026-12-05), but no deploy ran it, so the
gateway session ran it by hand before each pin.

`vps-deploy` now runs an app's own settings check before it replaces the
app's containers, when the app asks for one with a label on its service in
the server repo:

```yaml
    labels:
      vps-scaffold.deploy.precheck: "-check-config"
```

The new `vps-deploy-precheck` runs the check in a one-off container of the
service, with the image just pulled and the settings, mounts and volumes the
new container would have, after the app hooks and before `compose up`. When
the check fails or runs past 60 seconds, the deploy does not replace any of
that app's containers, brings up the rest of the stack without them, sends
one alert with the last lines of the check (values that look secret are
redacted), records the result in `/var/lib/vps-deploy/prechecks.jsonl` and
exits 4. `auto-deploy` treats exit 4 as a deploy that has already alerted,
so its unit does not fail into a second alert, and its "applied" notice says
that an app was held back. docs/04, "A pre-deploy check", has the detail.

A server without the label deploys exactly as before. The host change
applies by itself; the label is the server's own choice:

- Add the label to `apps/auth/docker-compose.yml`, and to a second gateway
  such as `apps/auth-second/docker-compose.yml` (docs/07). The
  server-instance-template carries it from its next release.
- The check runs only with a gateway image from vps-scaffold-auth 5dac9d0 or
  later. An older pinned image answers `flag provided but not defined:
  -check-config`, which the deploy logs as a warning and then deploys as
  though there were no label, so the label can go in before the pin moves.
- A newer gateway image also refuses settings the old one accepted (it
  requires `DATA_ENCRYPTION_KEY`, for example). With the label in place, the
  pin bump that brings such an image is held back with an alert instead of
  crash-looping, until the settings are complete.

What this does not cover: a hand-run `./deploy` on a default-mode server in
the checkout layout does not go through the wrapper and runs no checks. In
the checkout layout a held app's bind-mounted directories show the new files
at once, because the checkout has already moved; its image and settings stay
as they were. A service on a network whose definition changed is recreated
unchecked, with a warning, because the check would have to recreate the
network under the running container.
