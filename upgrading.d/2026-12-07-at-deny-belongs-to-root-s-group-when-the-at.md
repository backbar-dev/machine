## 2026-12-07 — at.deny belongs to root's group when the at package is installed

Auto-apply: yes

The first drill on a Hetzner Cloud box (2026-12-07) found the CIS rule
`file_groupowner_at_deny` failing. Hetzner's Ubuntu image installs the `at`
package, which ships `/etc/at.deny` as `root:daemon`; Ubuntu's minimal cloud
image, which earlier scans ran on, has no `at`. The baseline-hardening role
now sets `/etc/at.deny` to `root:root`, mode 0640, when the file exists.
`/etc/at.allow` already names only root, so the change takes nothing away
from anyone. A server without `at` is unchanged.
