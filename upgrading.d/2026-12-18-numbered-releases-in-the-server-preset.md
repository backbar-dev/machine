## 2026-12-18 — The server recognises numbered Machine releases in its Renovate presets

Auto-apply: no — the deploy-user role installs the change classifier and its preset reader as root. Review the scaffold bump and run `sudo vps-host-apply --notes-done` after the bump deploys.

The first release on a day has a date tag. Later releases add a number
such as `.2` or `.12`. The classifier used to leave the number behind when
comparing the two preset versions. A scaffold update could then need an
administrator’s signature just because the release number changed.

The publisher, the update checks and the classifier now read the same
tag format. The classifier uses the reader installed beside it in
`/usr/local/lib/vps-scaffold`. With a scaffold pin move, only the release
tags on the shared Machine presets in `extends` may change in
`renovate.json5`. A preset edit alone or a change to another setting still
needs an administrator’s signature when the two-signature rule applies.
