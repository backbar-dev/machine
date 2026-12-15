## 2026-12-15 — new-server sets up the laptop and guides a person step by step

Auto-apply: yes

`scripts/new-server setup-laptop` installs the tools new-server needs on a
Mac with Homebrew, and prints the install commands on Linux. `init` shows
where to find each answer that comes from outside, such as the Hetzner token
and the AWS profile. Every stop now ends with the exact command to run next.
`scripts/new-server guide` prints Theatre's `SETTING-UP.md`, the numbered
guide for a person. Nothing on a server changes, and no server needs any
action.
