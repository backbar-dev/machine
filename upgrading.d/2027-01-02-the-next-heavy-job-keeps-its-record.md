## 2027-01-02 — The next heavy job keeps its record

Auto-apply: yes

One heavy job at a time runs on a server, and a record names the job that holds
the lock. When a job ended while another waited, its clean-up could delete the
record of the job that had just taken the lock. That job then held the lock but
never started, and every deploy, backup and check waited until its time limit,
which could take hours. `sudo vps-heavy-lock status` said "held (holder not
recorded)". The clean-up now takes the lock before it deletes anything.

**Operator actions.** None.
