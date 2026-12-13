## 2026-12-08 — The version manifest drops credentials from an image's source address

Auto-apply: yes

`vps-version-manifest` now removes any user name, password or token from
an image's `org.opencontainers.image.source` address before it writes the
manifest. Only root and Monitor's collector read the manifest, but the
label is set by whoever built the image, so the address is cleaned anyway.
An address that does not start with `scheme://` and holds an `@` is
replaced by a fixed placeholder, and one bad label no longer stops the
manifest being written. The next site play installs the new script. No
operator action is needed.
