## 2026-12-08 — The version manifest also cleans an image's source address that has extra slashes

Auto-apply: yes

`vps-version-manifest` now drops the credentials from an image source
address written with extra slashes after `scheme://`, such as
`https:///token@host/path`, which a browser reads as host `host`. The next
site play installs the new script. No operator action is needed.
