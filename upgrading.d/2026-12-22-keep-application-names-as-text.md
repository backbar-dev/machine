## 2026-12-22 — Keep application names as text in Compose

Auto-apply: no — Review the change to `backbarlib.py` before applying the host update.

Machine now quotes names such as `null`, `true` and `on` in generated
Compose files. If Compose rejected one of these names, regenerate the
copy and its routes, then review the result. You can keep the existing
name.
