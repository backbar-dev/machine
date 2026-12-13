## 2026-12-08 — Drill boxes keep a monthly spend ledger

Auto-apply: yes

`drillbox up` now keeps a ledger of what each drill box costs and refuses a
box that would take the month's spending past the budget of US$10, which is
set in `scripts/drillbox/budget.conf`. It warns at 80% of the budget, and for a
soak it prints the projected cost before it creates the box. `drillbox spend`
shows the month's total, each box and the budget remaining. This is laptop
tooling only; nothing on a server changes.

**Operator actions.** None.
