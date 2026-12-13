## 2026-12-06 — Rebuilds no longer trip fail2ban before bootstrap, and bootstrap sets the host name

Auto-apply: yes

During rebuild drill 2 fail2ban banned the laptop: a dry run and the real
run each tried to sign in as `deploy` before bootstrap had made the account,
and fail2ban, which bootstrap starts, counted the six failures. `restore.sh`
now records that it has bootstrapped the box and signs in as `deploy` only
afterwards; a dry run signs in to nothing before bootstrap. `provision.sh`
remembers a refused sign-in for the rest of the run, and its dry run no
longer tries root's key. A refusal after bootstrap names the wait-out and
the unban command.

The controller's address is deliberately not added to fail2ban's
`ignoreip`. A laptop's public address is usually shared (a home router, a
carrier's NAT or an organisation's egress), so exempting it would exempt everyone
behind it, and a temporary exemption is a step that is easily left behind.
With the stray sign-ins gone, a correct run makes none to exempt.

Bootstrap now sets the host name to the inventory's name for the server (or
`vps_hostname`). It runs only on a new box, so nothing changes on a running
server.

**Operator actions.** None.
