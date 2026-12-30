## 2026-12-30 — The auto-deploy alert names the commit that runs

Auto-apply: yes

- The alert after an automatic deploy counted every commit since the last
  deploy as applied, also one that the server had refused or gone back from.
  Its title now names the commit that the server runs. The list below it is
  introduced as the commits since the previous one, of which a later one can
  replace an earlier one.
- The outbound proxy moves to nginx 1.30.9.

**Operator actions.** None.
