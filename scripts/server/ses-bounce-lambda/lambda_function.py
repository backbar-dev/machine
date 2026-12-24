"""SES bounce/complaint -> ntfy.

Subscribed to an SNS topic that receives SES BOUNCE and COMPLAINT events (via a
SES configuration set event destination). Posts a concise alert to ntfy.

Env:
  NTFY_URL    full topic URL, e.g. https://ntfy.example.org/alerts
  NTFY_TOKEN  bearer token with write access to that topic

Dependency-free (urllib) so it needs no build step — just zip this file.

If ntfy does not accept an alert, the function fails, so that AWS runs it again:
by default twice, after one and then two more minutes. An alert that ntfy
accepted can come twice only if ntfy's answer was lost or came after 8 seconds.
The error names the kind of failure and nothing from the event or the settings.
"""
import json
import os
import urllib.error
import urllib.request


def lambda_handler(event, context):
    url = os.environ["NTFY_URL"]
    token = os.environ["NTFY_TOKEN"]
    for rec in event.get("Records", []):
        try:
            m = json.loads(rec["Sns"]["Message"])
        except Exception:
            continue
        t = m.get("eventType") or m.get("notificationType") or "Event"
        mail = m.get("mail", {})
        src = mail.get("source", "?")
        if t == "Bounce":
            b = m.get("bounce", {})
            rc = ", ".join(r.get("emailAddress", "?") for r in b.get("bouncedRecipients", []))
            title = "SES Bounce: %s/%s" % (b.get("bounceType"), b.get("bounceSubType"))
            body = "From %s\nTo: %s" % (src, rc)
            prio, tags = "high", "warning,email"
        elif t == "Complaint":
            c = m.get("complaint", {})
            rc = ", ".join(r.get("emailAddress", "?") for r in c.get("complainedRecipients", []))
            title = "SES Complaint"
            body = "From %s\nComplaint: %s" % (src, rc)
            prio, tags = "urgent", "rotating_light,email"
        else:
            title = "SES %s" % t
            body = json.dumps(m)[:600]
            prio, tags = "default", "email"
        failed = None
        try:
            req = urllib.request.Request(
                url,
                data=body.encode(),
                headers={
                    "Authorization": "Bearer %s" % token,
                    "Title": title,
                    "Priority": prio,
                    "Tags": tags,
                },
            )
            urllib.request.urlopen(req, timeout=8).close()
        except urllib.error.HTTPError as e:
            failed = "HTTP status %d" % e.code
        except Exception as e:  # noqa: BLE001 - its text may hold the token or the topic
            failed = type(e).__name__
        # Raised here and not in the handler above, so that the log does not
        # show the first error with it.
        if failed:
            raise RuntimeError("ntfy did not accept the alert: %s" % failed)
    return {"ok": True}
