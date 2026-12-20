## 2026-12-19 — Check app and copy names before updating Machine

Auto-apply: no — Review the change to `scripts/server/backbarlib.py` and check the names below before deployment. After deployment, run `sudo vps-host-apply --notes-done`.

Machine reserves `egress` for its outbound proxy and names ending in
`-init` for services that prepare volumes. App and copy names must also
end in a letter or digit. Check the name in each `backbar.yaml` and
the name of each copy under `apps/`. Check `services[].name` for `uid-init`
or the suffix `-uid-init`. Machine now catches those conflicts with the
volume helper before rendering. Resolve any conflict before updating
the scaffold pin.

New image handovers name the volume owner `<app>--init`. Existing
Compose files can keep their service names.
