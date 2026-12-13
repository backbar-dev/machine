## 2026-12-08 — The DHCP client port rule's comment holds no quote

Auto-apply: yes

The ufw rule added on 2026-12-07 for a server that takes its address by DHCP
carried the comment "this server's lease". The ufw module splits its command
line like a shell, so the apostrophe failed the task, and with it the site
play, on every server that holds a DHCP lease. A server with a static
address, such as a budget provider's server, never ran the task. The comment now reads
"DHCPv4 replies to this server lease", and the scaffold's invariant check
fails on any ufw rule's comment that holds a quote. No operator action is
needed: the next site play adds the rule as intended.
