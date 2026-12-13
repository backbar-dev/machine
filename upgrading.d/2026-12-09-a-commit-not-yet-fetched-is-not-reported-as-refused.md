## 2026-12-09 — A commit not yet fetched is no longer reported as refused

Auto-apply: yes

`vps-release check-commit` exited 1 both when the signature gate refused a
commit and when the mirror did not yet hold the commit, and the deploy poll
reads exit 1 as a refusal, so the second case sent a false alert and left the
commit unchecked from then on. The second case now exits 2, which the poll
treats as a check that did not finish, so it asks again at its next run without
an alert. No operator action is needed.
