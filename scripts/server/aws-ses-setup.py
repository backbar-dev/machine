#!/usr/bin/env python3
"""Provision AWS SES for a domain, end to end and idempotently:

  * domain identity + Easy DKIM + custom MAIL FROM (deliverability)
  * a scoped IAM user with SES SMTP credentials (send only as *@<domain>)
  * a bounce/complaint -> SNS -> Lambda -> ntfy pipeline (push alerts)
  * a configuration set wired as the identity default so all sends emit events

It prints the DNS records to add and writes the email settings, the SMTP
credentials among them, straight into the app's encrypted settings
(secrets/apps/<app>/.env.sops, the gateway's by default) through
set-app-secret.sh. No secret is printed or written to a plaintext file. Safe to
re-run: existing resources are detected and reused (a new SMTP access key is
only minted with --rotate-smtp-key).

The ntfy token the bounce alerts use is read from stdin, never from the
command line, because a command line is kept in shell history and in the
server's audit log. Requires boto3 and AWS creds:
    pip install boto3
    ssh <admin alias> 'sudo docker exec deploy-ntfy-1 ntfy token add admin' \
      | grep -o 'tk_[A-Za-z0-9]*' \
      | python3 scripts/aws-ses-setup.py \
          --profile my-admin --region ap-southeast-2 \
          --domain example.org \
          --ntfy-url https://ntfy.example.org/alerts --ntfy-token-stdin

The Lambda posts from AWS, so --ntfy-url must be reachable from the internet
(apps/ntfy with ntfy.caddy enabled, or a hosted ntfy topic), not the
loopback address the server's own alerts use.

A new server has no public ntfy address yet, so scripts/new-server leaves the
bounce alerts out:

    python3 scripts/aws-ses-setup.py --profile my-admin --region eu-north-1 \
        --domain example.org --no-bounce-alerts --verify-address owner@example.org

--verify-address asks Amazon to verify one address, so that the administrator
can receive sign-in codes while the account is in the sandbox. Amazon emails
that address a link, which its owner opens. --report-json FILE writes the DNS
records and the sending status to FILE, which holds no secret. Run the script
again without --no-bounce-alerts to add the bounce alerts later.

A new SES account sends only to verified addresses (the "sandbox"), so sign-in
codes would reach nobody else. Production access is account and region level
and is requested once in the SES console (Account dashboard, "Request
production access"); this script reports whether the account has it but
does not request it.
"""
import argparse
import base64
import getpass
import hashlib
import hmac
import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

try:
    import boto3
    from botocore.exceptions import ClientError
except ImportError:
    sys.exit("boto3 required: pip install boto3")

LAMBDA_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ses-bounce-lambda")


def smtp_password(secret_access_key: str, region: str) -> str:
    """Derive an SES SMTP password from an IAM secret access key (SigV4)."""
    def sign(key, msg):
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    sig = sign(("AWS4" + secret_access_key).encode("utf-8"), "11111111")
    sig = sign(sig, region)
    sig = sign(sig, "ses")
    sig = sign(sig, "aws4_request")
    sig = sign(sig, "SendRawEmail")
    return base64.b64encode(bytes([0x04]) + sig).decode("utf-8")


def server_root() -> Path:
    env = os.environ.get("SERVER_ROOT")
    return Path(env) if env else Path(__file__).resolve().parents[3]


def sops_not_ready(root: Path, app: str):
    """Why the app's encrypted settings cannot be written yet, or None."""
    sops_yaml = root / ".sops.yaml"
    if not sops_yaml.is_file():
        return f"{root} has no .sops.yaml; set up SOPS first (secrets/README.md)."
    live = "\n".join(l for l in sops_yaml.read_text().splitlines() if not l.lstrip().startswith("#"))
    holders = sorted(set(re.findall(r"<[a-z ]*public key>", live)))
    if holders:
        return ".sops.yaml still holds placeholder recipients (" + ", ".join(holders) + ")."
    if not (root / "apps" / app).is_dir():
        return f"there is no apps/{app}/ folder in {root}; pass --app with the app that sends the email."
    return None


def sops_set(root: Path, app: str, key: str, value: str) -> None:
    helper = Path(__file__).resolve().parent / "set-app-secret.sh"
    proc = subprocess.run(["bash", str(helper), app, key], input=value, text=True,
                          env=dict(os.environ, SERVER_ROOT=str(root)), capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"set-app-secret.sh {app} {key} failed: {proc.stderr.strip()}")


def read_ntfy_token(from_stdin: bool) -> str:
    if from_stdin:
        token = sys.stdin.read().strip()
    elif sys.stdin.isatty():
        token = getpass.getpass("ntfy token for bounce alerts (not shown): ").strip()
    else:
        sys.exit("Pass the ntfy token on stdin with --ntfy-token-stdin, or run in a terminal to type it unseen.")
    if not token or "\n" in token:
        sys.exit("The ntfy token is empty or spans several lines; nothing was changed.")
    return token


def zip_lambda() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(os.path.join(LAMBDA_SRC, "lambda_function.py"), "lambda_function.py")
    return buf.getvalue()


def set_up_bounce_alerts(s, ses, iam, acct, args, ntfy_token, topic_name, fn_name, cs_name):
    """SES events -> SNS -> Lambda -> ntfy, for bounces and complaints."""
    sns, lam, logs = (s.client(x) for x in ("sns", "lambda", "logs"))
    # 4) SNS topic + policy allowing SES to publish
    topic = sns.create_topic(Name=topic_name)["TopicArn"]
    sns.set_topic_attributes(TopicArn=topic, AttributeName="Policy", AttributeValue=json.dumps({
        "Version": "2012-10-17", "Statement": [
            {"Sid": "owner", "Effect": "Allow", "Principal": {"AWS": "*"},
             "Action": ["SNS:Publish", "SNS:Subscribe", "SNS:GetTopicAttributes", "SNS:SetTopicAttributes",
                        "SNS:ListSubscriptionsByTopic"], "Resource": topic,
             "Condition": {"StringEquals": {"AWS:SourceOwner": acct}}},
            {"Sid": "sespub", "Effect": "Allow", "Principal": {"Service": "ses.amazonaws.com"},
             "Action": "sns:Publish", "Resource": topic,
             "Condition": {"StringEquals": {"AWS:SourceAccount": acct}}}]}))

    # 5) Lambda role + function + log retention
    role_name = f"{fn_name}-role"
    try:
        role_arn = iam.create_role(RoleName=role_name, AssumeRolePolicyDocument=json.dumps({
            "Version": "2012-10-17", "Statement": [{"Effect": "Allow",
                "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]}))["Role"]["Arn"]
        iam.attach_role_policy(RoleName=role_name,
                               PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole")
        time.sleep(12)  # role propagation
    except ClientError as e:
        if e.response["Error"]["Code"] != "EntityAlreadyExists":
            raise
        role_arn = iam.get_role(RoleName=role_name)["Role"]["Arn"]
    env = {"Variables": {"NTFY_URL": args.ntfy_url, "NTFY_TOKEN": ntfy_token}}
    code = zip_lambda()
    try:
        fn_arn = lam.create_function(FunctionName=fn_name, Runtime="python3.13", Architectures=["arm64"],
            Handler="lambda_function.lambda_handler", Role=role_arn, Timeout=10, MemorySize=128,
            Code={"ZipFile": code}, Environment=env)["FunctionArn"]
        print("lambda: created")
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceConflictException":
            raise
        lam.update_function_code(FunctionName=fn_name, ZipFile=code)
        lam.update_function_configuration(FunctionName=fn_name, Environment=env)
        fn_arn = lam.get_function(FunctionName=fn_name)["Configuration"]["FunctionArn"]
        print("lambda: updated")
    try:
        logs.create_log_group(logGroupName=f"/aws/lambda/{fn_name}")
    except ClientError:
        pass
    logs.put_retention_policy(logGroupName=f"/aws/lambda/{fn_name}", retentionInDays=14)

    # 6) SNS -> Lambda
    try:
        lam.add_permission(FunctionName=fn_name, StatementId="sns-invoke",
                           Action="lambda:InvokeFunction", Principal="sns.amazonaws.com", SourceArn=topic)
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceConflictException":
            raise
    subs = sns.list_subscriptions_by_topic(TopicArn=topic)["Subscriptions"]
    if not any(x["Endpoint"] == fn_arn for x in subs):
        sns.subscribe(TopicArn=topic, Protocol="lambda", Endpoint=fn_arn)

    # 7) configuration set -> SNS, default on identity
    try:
        ses.create_configuration_set(ConfigurationSetName=cs_name)
    except ClientError as e:
        if e.response["Error"]["Code"] != "AlreadyExistsException":
            raise
    try:
        ses.create_configuration_set_event_destination(ConfigurationSetName=cs_name, EventDestinationName="to-sns",
            EventDestination={"Enabled": True, "MatchingEventTypes": ["BOUNCE", "COMPLAINT"],
                              "SnsDestination": {"TopicArn": topic}})
    except ClientError as e:
        if e.response["Error"]["Code"] != "AlreadyExistsException":
            raise
    ses.put_email_identity_configuration_set_attributes(EmailIdentity=args.domain, ConfigurationSetName=cs_name)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile")
    ap.add_argument("--region", default="ap-southeast-2")
    ap.add_argument("--domain", required=True)
    ap.add_argument("--mail-from-subdomain", default="mail")
    ap.add_argument("--ntfy-url", help="ntfy topic URL the Lambda posts to")
    ap.add_argument("--no-bounce-alerts", action="store_true",
                    help="set up sending only, without the bounce and complaint alerts")
    ap.add_argument("--verify-address", metavar="ADDRESS",
                    help="ask Amazon to verify this address, which can then receive email in the sandbox")
    ap.add_argument("--report-json", metavar="FILE", help="write the DNS records and the sending status here")
    ap.add_argument("--ntfy-token", help=argparse.SUPPRESS)
    ap.add_argument("--ntfy-token-stdin", action="store_true",
                    help="read the ntfy write token for that topic from stdin (otherwise typed unseen)")
    ap.add_argument("--app", default="auth",
                    help="the app whose encrypted settings get the email values (default: auth)")
    ap.add_argument("--smtp-user", default=None, help="IAM user name (default <domain>-ses-smtp)")
    ap.add_argument("--sns-topic", default=None, help="SNS topic name (default <slug>-ses-events)")
    ap.add_argument("--lambda-name", default=None, help="Lambda name (default <slug>-ses-ntfy)")
    ap.add_argument("--config-set", default=None, help="config set (default <slug>-events)")
    ap.add_argument("--rotate-smtp-key", action="store_true", help="mint a new SMTP access key")
    args = ap.parse_args()
    if args.ntfy_token:
        sys.exit("--ntfy-token is refused: a token on the command line is kept in shell history. "
                 "Pipe it in with --ntfy-token-stdin, or omit both to type it unseen.")
    if args.no_bounce_alerts == bool(args.ntfy_url):
        sys.exit("Give --ntfy-url for the bounce alerts, or --no-bounce-alerts to leave them out.")
    root = server_root()
    not_ready = sops_not_ready(root, args.app)
    if not_ready:
        sys.exit(f"Not changed anything in AWS: {not_ready}")
    ntfy_token = "" if args.no_bounce_alerts else read_ntfy_token(args.ntfy_token_stdin)

    slug = args.domain.replace(".", "-")
    smtp_user = args.smtp_user or f"{slug}-ses-smtp"
    topic_name = args.sns_topic or f"{slug}-ses-events"
    fn_name = args.lambda_name or f"{slug}-ses-ntfy"
    cs_name = args.config_set or f"{slug}-events"
    mail_from = f"{args.mail_from_subdomain}.{args.domain}"

    s = boto3.Session(profile_name=args.profile, region_name=args.region)
    acct = s.client("sts").get_caller_identity()["Account"]
    ses, iam = s.client("sesv2"), s.client("iam")
    print(f"account={acct} region={args.region} domain={args.domain}\n")

    # 1) identity + Easy DKIM
    try:
        ses.create_email_identity(EmailIdentity=args.domain)
        print("identity: created")
    except ClientError as e:
        if e.response["Error"]["Code"] != "AlreadyExistsException":
            raise
        print("identity: exists")
    ident = ses.get_email_identity(EmailIdentity=args.domain)
    tokens = ident.get("DkimAttributes", {}).get("Tokens", [])

    # 2) custom MAIL FROM. One that the domain already has is the owner's.
    current = ident.get("MailFromAttributes") or {}
    if current.get("MailFromDomain"):
        mail_from = current["MailFromDomain"]
        print(f"mail from: {mail_from} is kept")
    else:
        ses.put_email_identity_mail_from_attributes(
            EmailIdentity=args.domain, MailFromDomain=mail_from, BehaviorOnMxFailure="USE_DEFAULT_VALUE")

    # Amazon emails the address a link each time it is asked, so an address
    # that is already listed is left alone.
    if args.verify_address:
        try:
            ses.create_email_identity(EmailIdentity=args.verify_address)
            print(f"address: Amazon has sent {args.verify_address} a link to open")
        except ClientError as e:
            if e.response["Error"]["Code"] != "AlreadyExistsException":
                raise
            print("address: exists")

    # 3) scoped SMTP IAM user
    try:
        iam.create_user(UserName=smtp_user, Tags=[{"Key": "purpose", "Value": "ses-smtp"}])
    except ClientError as e:
        if e.response["Error"]["Code"] != "EntityAlreadyExists":
            raise
    iam.put_user_policy(UserName=smtp_user, PolicyName="ses-send", PolicyDocument=json.dumps({
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Action": ["ses:SendRawEmail", "ses:SendEmail"],
                       "Resource": "*", "Condition": {"StringLike": {"ses:FromAddress": f"*@{args.domain}"}}}]}))
    smtp_creds = None
    keys = iam.list_access_keys(UserName=smtp_user)["AccessKeyMetadata"]
    if args.rotate_smtp_key or not keys:
        ak = iam.create_access_key(UserName=smtp_user)["AccessKey"]
        smtp_creds = (ak["AccessKeyId"], smtp_password(ak["SecretAccessKey"], args.region))
    if not args.no_bounce_alerts:
        set_up_bounce_alerts(s, ses, iam, acct, args, ntfy_token, topic_name, fn_name, cs_name)

    # ---- report ----
    records = [{"type": "CNAME", "name": f"{t}._domainkey.{args.domain}", "value": f"{t}.dkim.amazonses.com"}
               for t in tokens]
    mail_from_records = [
        {"type": "MX", "name": mail_from, "value": f"10 feedback-smtp.{args.region}.amazonses.com"},
        {"type": "TXT", "name": mail_from, "value": '"v=spf1 include:amazonses.com ~all"'}]
    if current.get("MailFromDomainStatus") == "SUCCESS":
        print("\n=== DNS records that Amazon already finds, so there is nothing to add for them ===")
        for r in mail_from_records:
            print(f"  {r['type']:<5}  {r['name']}")
    else:
        records += mail_from_records
    records += [
        {"type": "TXT", "name": f"_dmarc.{args.domain}",
         "value": f'"v=DMARC1; p=none; rua=mailto:dmarc@{args.domain}"'}]
    print("\n=== DNS records to add ===")
    for r in records:
        print(f"  {r['type']:<5}  {r['name']}  ->  {r['value']}")
    settings = [
        ("EMAIL_BACKEND", "smtp"),
        ("EMAIL_FROM", f"Login <auth@{args.domain}>"),
        ("SMTP_HOST", f"email-smtp.{args.region}.amazonaws.com"),
        ("SMTP_PORT", "587"),
    ]
    if smtp_creds:
        settings += [("SMTP_USERNAME", smtp_creds[0]), ("SMTP_PASSWORD", smtp_creds[1])]
    try:
        for key, value in settings:
            sops_set(root, args.app, key, value)
    except RuntimeError as exc:
        hint = ""
        if smtp_creds:
            hint = (f"\nThe new SMTP key {smtp_creds[0]} could not be saved and its password is not shown. "
                    f"Delete that key on the IAM user {smtp_user} in AWS, fix the cause above, and re-run "
                    "with --rotate-smtp-key.")
        sys.exit(f"{exc}{hint}")
    print(f"\n=== secrets/apps/{args.app}/.env.sops (encrypted; commit it) ===")
    for key, value in settings:
        shown = "(set, not shown)" if key == "SMTP_PASSWORD" else value
        print(f"  {key}={shown}")
    if not smtp_creds:
        print("  SMTP_USERNAME/SMTP_PASSWORD unchanged (an SMTP key already exists; --rotate-smtp-key mints a new one)")

    print("\n=== Sending status ===")
    production = None
    try:
        production = bool(ses.get_account().get("ProductionAccessEnabled"))
        if production:
            print(f"  production access: yes ({args.region})")
        else:
            print(f"  production access: NO. SES in {args.region} sends only to verified addresses, so")
            print("  sign-in codes will reach nobody else. Request production access in the SES console")
            print("  (Account dashboard, 'Request production access') and wait for approval.")
    except ClientError as e:
        print(f"  production access: could not be read ({e.response['Error']['Code']})")
    status = ses.get_email_identity(EmailIdentity=args.domain).get("VerifiedForSendingStatus")
    print(f"  domain verified for sending: {'yes' if status else 'not yet (add the DNS records above, then re-run)'}")
    address_ok = None
    if args.verify_address:
        address_ok = bool(ses.get_email_identity(EmailIdentity=args.verify_address).get("VerifiedForSendingStatus"))
        print(f"  {args.verify_address} verified: {'yes' if address_ok else 'not yet (open the link Amazon sent)'}")
    if args.report_json:
        with open(args.report_json, "w", encoding="utf-8") as f:
            json.dump({"records": records, "domain_verified": bool(status), "address_verified": address_ok,
                       "production_access": production}, f)
    if args.no_bounce_alerts:
        return
    print(f"\nBounce/complaint pipeline: {cs_name} -> {topic_name} -> {fn_name} -> ntfy")
    print("Test:  send to bounce@simulator.amazonses.com / complaint@simulator.amazonses.com")


if __name__ == "__main__":
    main()
