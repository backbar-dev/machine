## 2026-12-06 — The OpenSCAP audit uses ComplianceAsCode 0.1.83, pinned, at Level 2

Auto-apply: yes

`audit-openscap.yml` now scans with ComplianceAsCode 0.1.83, downloaded from
the project's GitHub release and refused unless its SHA-256 matches the pin
in the play. The play no longer asks GitHub for the latest release, and it no
longer reads `reports/openscap-source.json` to choose one: each run writes
that file as a record of the release it used. The default profile is now the
tailored CIS Level 2 profile, the scaffold's target; pass
`-e openscap_tailoring_profile=xccdf_org.ssgproject.content_profile_cis_level1_server_cloud_vps`
for a Level 1 scan.

0.1.83 fixes two checks that failed through no fault of the servers.
`grub2_audit_backlog_limit_argument` now accepts the scaffold's backlog of
16384, and `aide_build_database` now reads AIDE 0.18's `database_in=`
directive, so the tailoring selects it again.

0.1.83 also checks that the console banner, `/etc/issue`, does not name the
operating system (`banner_etc_issue_cis`, CIS 1.7.5). Ubuntu's banner reads
"Ubuntu 24.04.5 LTS", which 0.1.81 did not catch. The SSH role now writes the
same warning text to `/etc/issue` as it writes to `/etc/issue.net`.

**Operator actions.** Run the site play, which rewrites `/etc/issue`; nothing
else on the server changes. The next audit reports against 0.1.83 at Level 2.
Compare it with the last report through the rule-level changes listed in the
pull request rather than through the totals alone.

**Update, 2026-12-08.** The server now applies this itself, in the nightly window, under the access guard (docs/12, "The access guard"), which restores the old settings if SSH, sudo or the firewall stop working. The operator action above is no longer needed.
