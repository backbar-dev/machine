## 2026-12-07 — Every snapshot family in a backup repository ages out, named or not

Auto-apply: yes

`backup.sh` applied the keep rules and the stopped-family expiry only to the
tags of the services in `/etc/restic/services/`. A family whose tag no
configured service names, such as the old tag of a renamed service or a
service that has left a shared repository, was never trimmed and waited for
a hand deletion. Each visited repository's other families now get the same
keep rules and the same expiry, selected by their own tags. A dated hand
deletion booked for such a family is no longer needed; a family of a service
whose `services/*.env` file has been removed is still not visited (keep the
file with `OPTIONAL=true` until its snapshots have aged out, as before).
