## 2026-12-14 — The image check trusts the new host keys before the server switches to them

Auto-apply: yes

Image verification now trusts a new server's staged host keys in the
laptop's `known_hosts` before the server switches to them, and drops the
image's keys only afterwards. A run that fails on the laptop part-way through
therefore no longer leaves `known_hosts` holding keys the server has stopped
presenting, and a re-run connects. The tasks that run on the laptop use an
absolute temporary directory, so root, which the image check connects as,
can no longer move that directory into root's home on a Mac.

The image check runs only on a new server, so servers that are already built
are not affected.
