## 2026-12-21 — Hold volume setup with its app

Auto-apply: yes

When a pre-deploy check holds back a copy, its generated volume setup
service now stays behind too. Running that service on its own could
change a held copy’s files and cause Compose to retry unrelated apps.
The next deploy includes the service when the copy passes its checks.
