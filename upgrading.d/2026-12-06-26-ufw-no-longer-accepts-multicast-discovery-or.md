## 2026-12-06 — UFW no longer accepts multicast discovery or surplus ICMPv6

Auto-apply: no — the access guard does not see ufw's before.rules, so a broken rule there would not trigger a revert. Apply it from a laptop with a second SSH session open

UFW's shipped `before.rules` and `before6.rules` accept mDNS (5353) and
UPnP/SSDP (1900) multicast inbound, and ICMPv6 types that only a router, a
multicast router, a mobile-IPv6 node or SEND needs. The firewall role now
comments those lines out, each under a note giving the reason
(`firewall_ufw_drop_default_lines`), and reloads ufw. ICMP errors, echo, DHCP
replies, neighbour discovery, router advertisements and multicast listener
queries stay. The SSH, HTTP and HTTPS rules are not touched, and a reload
keeps established connections. The live-state checks gain a firewall check.

**Operator actions.** Run the site play with a second SSH session open. When
it finishes, check that both sessions still respond, that a new SSH session
opens, and that `sudo ufw status verbose` shows the firewall active with deny
in, out and routed. If the server uses IPv6, check that it still answers on
its IPv6 address.

**Update, 2026-12-08.** The server applies most host changes itself under the access guard (docs/12, "The access guard"), but this one stays with a person until the guard can see the failure it could cause (docs/12 lists what the guard does not see).
