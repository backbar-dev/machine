## 2026-12-07 — DNS and the domain through Route 53

Auto-apply: yes

`scripts/server/dns-route53.py` settles the commissioning steps `zone`,
`dns` and `domain` through the AWS CLI. `zone --create` makes the public
hosted zone and prints its name servers. `records` adds the A, AAAA and CAA
records for the apex and the site hosts in the route bundle, leaves a record
alone when it already holds the wanted value, and refuses the whole change
when a record holds another value, unless `--replace` is given. `register`
buys the domain through Route 53 Domains once a person types its name at a
terminal, and it sends `.org.au` and `.asn.au` names to an Australian
registrar. `verify` resolves every site host through 1.1.1.1 and 8.8.8.8.
Each command refuses a long-lived AWS access key, never deletes a record,
and writes what it observed to `commissioning/evidence/<step>.json`.

This is tooling that runs on a laptop with the short-lived credentials of
`aws login`. Nothing on a server changes.

**Operator actions.** None.
