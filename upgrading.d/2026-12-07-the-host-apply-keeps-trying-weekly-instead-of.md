## 2026-12-07 — The host apply keeps trying weekly instead of giving up

Auto-apply: yes

`vps-host-apply` used to stop trying after three failed nights (seven for a
failure that looked transient) until a newer scaffold arrived or a person ran
`--retry`. It now tries again once a week after the nightly retries are
spent, for as long as the same scaffold is deployed, because the play is
idempotent and runs in check mode first. Alerts follow the kind of failure
(its phase and failing tasks): the first of each kind is alerted, a repeat is
written to the journal only, and one "Host play still failing" alert is sent
when the nightly retries run out. The failure record keeps its format.
