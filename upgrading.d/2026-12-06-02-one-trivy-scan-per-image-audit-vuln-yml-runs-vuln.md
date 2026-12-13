## 2026-12-06 — One Trivy scan per image; audit-vuln.yml runs vuln-scan.sh

Auto-apply: yes

`vuln-scan.sh` scanned each running image twice a day, once for the table
and once for the JSON. It now scans once, to JSON, and makes the table from
that JSON with `trivy convert` in a container that has no Docker socket and
no network. The reports, their names and the summary line are as before.
`audit-vuln.yml` copies the same script to the box and runs it with a state
directory of its own instead of repeating the scan inline, so the two can no
longer drift apart; it still alerts on any fixable CRITICAL and fetches the
same files into `reports/`. The script gains `NOTIFY=0`, which the audit
uses so that it sends its own alert rather than the daily one.

CI now runs the play on the box's ansible-core (2.21.7) and Python (3.12),
with `ansible/requirements.yml` pinned to the collection versions the box
installs. A laptop's `provision.sh` installs the same pins.

**Operator actions.** None. The daily Trivy container still mounts the
Docker socket to read the images; removing it is a separate decision.
