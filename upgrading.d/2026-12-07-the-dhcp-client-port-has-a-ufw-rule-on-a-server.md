## 2026-12-07 — The DHCP client port has a ufw rule on a server that takes its address by DHCP

Auto-apply: yes

The first drill on a Hetzner Cloud box (2026-12-07) found the CIS rule
`ufw_rules_for_open_ports` failing, because the box takes its address by
DHCP and systemd-networkd listens on UDP 68 with no ufw rule naming it. The
weekly scan would have reported the same difference on every server whose
provider uses DHCP. The firewall role now adds `allow in` for UDP from port
67 to port 68 over IPv4 when the server holds a DHCPv4 lease. ufw's
before.rules already accept those replies, so the rule opens nothing new. A
server with a static address, such as a budget provider's server, is unchanged.
