## 2026-12-23 — Nobody declares that an update is safe for an app's data

Auto-apply: no — remove `deploy.migration` from the server repo, then run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

**`backbar.yaml`.** The key `deploy.migration` is refused, whatever its value:
"Remove deploy.migration from backbar.yaml and delete deploy if it is empty."
An image whose `run.backbar.declaration` label still holds the key is refused
too, so the app needs a new build. A handover file for `register-app.py` no
longer has `migration`. The decisions file is unchanged.

**A server with the shell engine** (`deploy_engine: shell`, the default). Machine
now writes the label `vps-scaffold.deploy.migration: "incompatible"` for every
copy that it renders from `backbar.yaml`. **An app that declared `none` or
`compatible` stops updating by itself.** Each new image of that app waits for a
person to run `sudo vps-deploy`, and a deploy of it that fails does not go back
by itself. A Compose file that is written by hand is not changed, and its label
works as before.

**A server with `deploy_engine: deployd`.** The engine ignores the label,
including one in a Compose file that is written by hand. It judges each update
from the images and the data. An app updates by itself if it can write to no
volume, if both images carry the same data fingerprint, or if the new version
can be tried on a copy of the data first. This now includes a vendor's app,
which is closed for a short time while its data is copied. Any other update
waits for a person, for example that of an app with its own database container.
docs/deploy-engine.md, section 7, "Updates that change data", gives the rules.

**A one-shot service in a Compose file that is written by hand.** If another
service waits for it, each change of its image, settings or mounted files waits
for a person. If it uses `configs`, `secrets` or another setting whose contents
the engine does not compare, every unattended deploy of the server waits. Mount
a file of the repository instead, and not a symbolic link. An init should not
mount a file that changes often, such as a list of sites, because each change of
it waits for a person's `sudo vps-deploy`. An init that only sets the owner of a volume often uses the app's
own image, as `ntfy-init` does, so every update of that app would wait. Give
such an init an image of its own, pinned to a digest, such as `busybox`.

A person's own `sudo vps-deploy` of an update that waited now takes a snapshot
of the app's data first, with the app stopped. If the engine cannot copy all of
the data, it does not deploy the update. The alert gives the reason, and the
command that deploys that one commit without the snapshots of the services it
names: `sudo vps-deploy --no-snapshot=<commit>:<service>[,<service>]...`. An update that waits, of an app with
its own database container, always needs that command.
