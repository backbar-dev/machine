## 2026-12-19 — The demo server takes releases first, and a release can be marked urgent

Auto-apply: yes

The platform's demo server now takes each Machine release as soon as it is
published, and every other server still waits 3 days. A server needs no
change. An upgrade note may now carry the line `Urgent: yes`, and a server
then takes the release that note belongs to without the wait (docs/12,
"How a server follows Machine").
