A server repo with a demonstration gateway beside the standard one
(docs/07-auth.md), for scripts/tests/test_demogateway.py and
scripts/tests/test_demogateway_live.py. Both add apps/auth from the
containment suite's fixture and apps/auth-demo from docs/templates. The images of apps/auth and apps/auth-demo are the
two builds of one Interlock commit, so move them together.
apps/requests is what Requests publishes, with the marker, a host and a digest.
