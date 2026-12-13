## 2026-12-07 — An image with an unconfirmed hard-to-undo decision is held back

Auto-apply: yes

vps-deploy now holds back an image built while one of its app's
hard-to-undo decisions was still marked `provisional: HARD:` in the app's
source. The kit lists each such decision in the image's declaration as
`hard_unconfirmed`, and register-app already refuses a handover that lists
one; the hold covers an image that reaches the server another way, such as
a digest bump. No setting turns the hold off. The field is required, so a
declaration from a kit release without it is held back as unreadable until
the app moves to a newer kit (docs/04, "What an app may declare").

**Operator actions.** None are required. No production image carries a
declaration yet, so nothing is held back until an app adopts the kit
release that writes one.
