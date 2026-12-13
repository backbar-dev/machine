## 2026-12-07 — register-app takes a handover for any existing image

Auto-apply: yes

`register-app.py` now reads a hand-written `handover.yaml` as well as the
`handover.json` that an app made from the app template writes. The file
describes any existing container image: the image pinned by digest, its port,
the uid it runs as, its health check, the paths it writes, its memory and
process limits, its data class, who may reach each path, the outside hosts it
sends to, its settings and accounts, and whether an older version can read
what a newer one writes. The script refuses a file that cannot meet the CIS
Docker section 5 rules and names the fix, and otherwise writes `apps/<app>/`
with the whole hardening block, a one-shot init that gives the app's volumes
to its uid, and a snippet with its guard and markers. The format and the
recipe for hardening an existing image are in
`docs/adding-an-existing-image.md`, with Uptime Kuma as the worked example.

Nothing on a server changes, and no action is needed. The script runs on a
laptop, and an image handover needs PyYAML there, which the scaffold's
`requirements.txt` already installs.
