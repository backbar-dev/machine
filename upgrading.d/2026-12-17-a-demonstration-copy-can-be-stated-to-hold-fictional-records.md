## 2026-12-17 — A demonstration copy can be stated to hold fictional records

Auto-apply: yes

`check-app-declarations.py` reads a new server-owner marker in an app's
`.caddy` snippet (a compose file may not carry it):

    # scaffold-data-fictional: personal -- <why>

It admits an image that declares personal information on a server whose
`provision_data_class` is `public` and which sets
`provision_demo_server: true`, and nowhere else. It never admits health
information, and a marker without a reason is refused as malformed. The check
prints the statement as an A line with the class the image declares
(docs/04, "What an app may declare"). Adding or changing the marker is
widening under the two-signature rule.

**Operator actions.** None. A server without the marker behaves as before.
