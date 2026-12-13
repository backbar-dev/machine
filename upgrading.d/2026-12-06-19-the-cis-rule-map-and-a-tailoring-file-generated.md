## 2026-12-06 — The CIS rule map, and a tailoring file generated from it

Auto-apply: yes

`ansible/cis/rule-map.tsv` now records how the scaffold answers each of the
510 rules in the CIS Level 2 Server profile: implemented by a role, met by
Ubuntu's defaults, excepted, not applicable, or open. Every hardening task
that implements a rule carries the tag `cis:<rule>`. CI fails when a selected
rule is missing from the map, when a tag names a rule the map does not list,
or when an implemented rule has no tagged task. The OpenSCAP tailoring file
and the exceptions in docs/08 are now generated from the map
(`python3 scripts/cis/rule-map.py write`) and must not be edited by hand.

The Level 2 tailoring deselects the same 17 rules as before. The Level 1
profile no longer deselects ten mount-option rules for partitions the servers
do not have, nor three stand-alone nftables rules; a Level 1 scan now reports
them as not applicable (or, for `set_nftables_base_chain`, as a scanner
error) rather than as deselected. No rule changes from pass to fail.

**Operator actions.** Run the site play when convenient. The tags change
nothing that a play does, so it should report the same changes as any routine
run.

**Update, 2026-12-08.** The server now applies this itself, in the nightly window, under the access guard (docs/12, "The access guard"), which restores the old settings if SSH, sudo or the firewall stop working. The operator action above is no longer needed.
