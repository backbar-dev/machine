#!/usr/bin/env python3
"""Independent review tests for cloudformation/heartbeat.yaml, written from
the commissioning design before the template existed.

Run: python3 cloudformation/tests/test_heartbeat_template.py
     (HEARTBEAT_TEMPLATE=/path/to/heartbeat.yaml names another file.)

Needs PyYAML. The template is parsed with a loader that turns CloudFormation
short tags (!Ref, !Sub, !GetAtt ...) into their long forms.

CONTRACT (choices where the design leaves a detail open):

 1. The heartbeat user's permissions are inline Policies on the
    AWS::IAM::User, or AWS::IAM::Policy / AWS::IAM::ManagedPolicy resources
    attached to it. Every statement allows exactly cloudwatch:PutMetricData,
    with the condition StringEquals cloudwatch:namespace = Backbar/Heartbeat;
    the user has no ManagedPolicyArns, Groups or LoginProfile.
 2. The ntfy topic URL parameter is called NtfyTopicUrl. It has NoEcho, no
    Default, and an AllowedPattern that CloudFormation applies as a whole
    match: https://ntfy.sh/ followed by at least 24 URL-safe characters.
 3. NtfyTopicUrl is referenced only by the subscription's Endpoint, so the
    topic URL cannot surface in an output, a tag, a description or an alarm.
 4. The alarm evaluates three periods (EvaluationPeriods 3; DatapointsToAlarm
    3 or absent), per "alarming after three missing periods".
 5. Every Allow statement in the SNS topic policy names only the service
    principal cloudwatch.amazonaws.com and carries an aws:SourceAccount
    condition.
"""

import os
import pathlib
import re
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
TEMPLATE = pathlib.Path(os.environ.get("HEARTBEAT_TEMPLATE") or HERE.parent / "heartbeat.yaml")


class CfnLoader(yaml.SafeLoader):
    pass


def _construct(tag):
    def f(loader, node):
        if isinstance(node, yaml.ScalarNode):
            value = loader.construct_scalar(node)
        elif isinstance(node, yaml.SequenceNode):
            value = loader.construct_sequence(node, deep=True)
        else:
            value = loader.construct_mapping(node, deep=True)
        if tag == "Ref":
            return {"Ref": value}
        if tag == "Condition":
            return {"Condition": value}
        if tag == "GetAtt" and isinstance(value, str):
            value = value.split(".", 1)
        return {"Fn::" + tag: value}
    return f


for _tag in ("Ref", "Sub", "GetAtt", "Join", "If", "Equals", "Not", "And", "Or", "Select", "Split",
             "FindInMap", "ImportValue", "Base64", "Cidr", "GetAZs", "Condition", "Transform", "Length",
             "ToJsonString"):
    CfnLoader.add_constructor("!" + _tag, _construct(_tag))


def load():
    return yaml.load(TEMPLATE.read_text(), Loader=CfnLoader)


def as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def truthy(v):
    return v is True or (isinstance(v, str) and v.lower() == "true")


def walk(node):
    yield node
    if isinstance(node, dict):
        for v in node.values():
            yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)


def references(node, name):
    """True when NODE refers to the parameter or resource NAME."""
    for n in walk(node):
        if isinstance(n, dict):
            if n.get("Ref") == name:
                return True
            ga = n.get("Fn::GetAtt")
            if isinstance(ga, list) and ga and ga[0] == name:
                return True
            sub = n.get("Fn::Sub")
            text = sub if isinstance(sub, str) else (sub[0] if isinstance(sub, list) and sub else "")
            if isinstance(text, str) and re.search(r"\$\{" + re.escape(name) + r"(\.[^}]*)?\}", text):
                return True
    return False


class Template(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not TEMPLATE.is_file():
            raise AssertionError(f"{TEMPLATE} does not exist")
        cls.t = load()
        cls.res = cls.t.get("Resources", {})

    def of_type(self, typ):
        return {k: v for k, v in self.res.items() if v.get("Type") == typ}

    def one(self, typ):
        found = self.of_type(typ)
        self.assertEqual(len(found), 1, f"want exactly one {typ}, found {sorted(found)}")
        return next(iter(found.items()))

    # --- IAM ---------------------------------------------------------------

    def test_no_access_key_in_template(self):
        self.assertEqual(self.of_type("AWS::IAM::AccessKey"), {}, "the template makes an access key")
        for typ in ("AWS::IAM::Role", "AWS::IAM::Group", "AWS::IAM::UserToGroupAddition", "AWS::IAM::InstanceProfile"):
            self.assertEqual(self.of_type(typ), {}, f"the template makes a {typ}")

    def test_user_may_only_put_one_metric_namespace(self):
        uid, user = self.one("AWS::IAM::User")
        props = user.get("Properties", {})
        for k in ("ManagedPolicyArns", "Groups", "LoginProfile"):
            self.assertNotIn(k, props, f"the heartbeat user has {k}")
        name = props.get("UserName")
        self.assertTrue(name is not None and "backbar-heartbeat-" in yaml.safe_dump(name),
                        f"UserName {name!r} is not backbar-heartbeat-<server>")

        docs = [p.get("PolicyDocument") for p in as_list(props.get("Policies"))]
        for pid, pol in {**self.of_type("AWS::IAM::Policy"), **self.of_type("AWS::IAM::ManagedPolicy")}.items():
            pp = pol.get("Properties", {})
            self.assertTrue(references(pp.get("Users"), uid),
                            f"{pid} is attached to something other than the heartbeat user")
            for k in ("Roles", "Groups"):
                self.assertFalse(pp.get(k), f"{pid} is attached to {k}")
            docs.append(pp.get("PolicyDocument"))
        self.assertTrue(docs, "the heartbeat user has no policy")
        statements = [s for d in docs for s in as_list((d or {}).get("Statement"))]
        self.assertTrue(statements)
        for s in statements:
            self.assertEqual(s.get("Effect"), "Allow")
            for bad in ("NotAction", "NotResource", "NotPrincipal"):
                self.assertNotIn(bad, s)
            self.assertEqual([a.lower() for a in as_list(s.get("Action"))], ["cloudwatch:putmetricdata"],
                             f"the heartbeat policy allows {s.get('Action')}")
            cond = s.get("Condition") or {}
            self.assertEqual(list(cond), ["StringEquals"], f"want a StringEquals namespace condition, got {cond}")
            self.assertEqual(as_list(cond["StringEquals"].get("cloudwatch:namespace")), ["Backbar/Heartbeat"])

    # --- the ntfy parameter ------------------------------------------------

    def test_topic_url_parameter(self):
        p = self.t.get("Parameters", {}).get("NtfyTopicUrl")
        self.assertIsNotNone(p, "no NtfyTopicUrl parameter")
        self.assertTrue(truthy(p.get("NoEcho")), "NtfyTopicUrl is not NoEcho")
        self.assertNotIn("Default", p, "NtfyTopicUrl has a default, which would commit a topic")
        pattern = p.get("AllowedPattern")
        self.assertIsInstance(pattern, str, "NtfyTopicUrl has no AllowedPattern")
        rx = re.compile(pattern)
        good = ["https://ntfy.sh/" + "a" * 24, "https://ntfy.sh/" + "Ab3_-" * 8,
                "https://ntfy.sh/" + "x9" * 20]
        bad = ["https://ntfy.sh/" + "a" * 23, "https://ntfy.sh/", "http://ntfy.sh/" + "a" * 30,
               "https://ntfy.sh.evil.example/" + "a" * 30, "https://evil.example/https://ntfy.sh/" + "a" * 30,
               "https://user@ntfy.sh/" + "a" * 30, "https://ntfy.shx/" + "a" * 30,
               "https://ntfy.sh/" + "a" * 30 + " ", " https://ntfy.sh/" + "a" * 30,
               "https://example.com/" + "a" * 40]
        for g in good:
            self.assertTrue(rx.fullmatch(g), f"AllowedPattern refuses {g}")
        for b in bad:
            self.assertFalse(rx.fullmatch(b), f"AllowedPattern accepts {b!r}")

    def test_topic_url_used_only_by_the_subscription(self):
        users = [k for k, v in self.res.items() if references(v, "NtfyTopicUrl")]
        sid, _ = self.one("AWS::SNS::Subscription")
        self.assertEqual(users, [sid], "NtfyTopicUrl is referenced outside the subscription")
        sub_props = {k: v for k, v in self.res[sid].get("Properties", {}).items() if k != "Endpoint"}
        self.assertFalse(references(sub_props, "NtfyTopicUrl"), "NtfyTopicUrl is used outside the Endpoint")
        for k, v in (self.t.get("Conditions") or {}).items():
            self.assertFalse(references(v, "NtfyTopicUrl"), f"condition {k} uses NtfyTopicUrl")

    def test_no_output_exposes_the_topic(self):
        outputs = self.t.get("Outputs") or {}
        sid, _ = self.one("AWS::SNS::Subscription")
        for k, v in outputs.items():
            self.assertFalse(references(v, "NtfyTopicUrl"), f"output {k} exposes NtfyTopicUrl")
            self.assertFalse(references(v, sid), f"output {k} exposes the subscription")
            self.assertNotIn("ntfy.sh", yaml.safe_dump(v, default_flow_style=True), f"output {k} names ntfy.sh")
        # No literal topic anywhere but the pattern.
        text = TEMPLATE.read_text()
        for m in re.finditer(r"ntfy\.sh/([A-Za-z0-9_-]{8,})", text):
            self.fail(f"the template holds a literal ntfy.sh topic {m.group(0)}")

    # --- SNS ---------------------------------------------------------------

    def test_topic_policy_only_cloudwatch_in_this_account(self):
        tid, _ = self.one("AWS::SNS::Topic")
        pid, pol = self.one("AWS::SNS::TopicPolicy")
        props = pol.get("Properties", {})
        self.assertTrue(references(props.get("Topics"), tid), "the topic policy is not on the heartbeat topic")
        statements = as_list((props.get("PolicyDocument") or {}).get("Statement"))
        allows = [s for s in statements if s.get("Effect") == "Allow"]
        self.assertTrue(allows, "the topic policy allows nothing")
        for s in allows:
            self.assertNotIn("NotPrincipal", s)
            principal = s.get("Principal")
            self.assertIsInstance(principal, dict, f"principal {principal!r} is not a service principal")
            self.assertEqual(set(principal), {"Service"}, f"principal {principal}")
            self.assertEqual(as_list(principal["Service"]), ["cloudwatch.amazonaws.com"])
            self.assertEqual([a.lower() for a in as_list(s.get("Action"))], ["sns:publish"])
            cond = s.get("Condition") or {}
            keys = {k for op in cond.values() if isinstance(op, dict) for k in op}
            self.assertIn("aws:SourceAccount", keys, "the topic policy has no aws:SourceAccount condition")
            for op in cond.values():
                if isinstance(op, dict) and "aws:SourceAccount" in op:
                    self.assertEqual(op["aws:SourceAccount"], {"Ref": "AWS::AccountId"})

    def test_subscription(self):
        tid, _ = self.one("AWS::SNS::Topic")
        sid, sub = self.one("AWS::SNS::Subscription")
        props = sub.get("Properties", {})
        self.assertEqual(props.get("Protocol"), "https")
        self.assertTrue(truthy(props.get("RawMessageDelivery")), "RawMessageDelivery is not true")
        self.assertTrue(references(props.get("TopicArn"), tid))
        self.assertTrue(references(props.get("Endpoint"), "NtfyTopicUrl"), "the endpoint is not the ntfy topic URL")
        self.assertIn("tpl=yes", yaml.safe_dump(props.get("Endpoint")), "the endpoint lacks ntfy's inline template")

    # --- the alarm -------------------------------------------------------------

    def test_alarm(self):
        tid, _ = self.one("AWS::SNS::Topic")
        aid, alarm = self.one("AWS::CloudWatch::Alarm")
        p = alarm.get("Properties", {})
        self.assertEqual(p.get("Namespace"), "Backbar/Heartbeat")
        self.assertEqual(p.get("MetricName"), "Heartbeat")
        dims = as_list(p.get("Dimensions"))
        self.assertEqual([d.get("Name") for d in dims], ["Server"])
        self.assertEqual(p.get("Statistic"), "SampleCount")
        self.assertNotIn("ExtendedStatistic", p)
        self.assertEqual(int(p.get("Period")), 300)
        # EvaluationPeriods may be a Ref to a parameter whose default is 3.
        def resolved(v):
            if isinstance(v, dict) and "Ref" in v:
                return self.t["Parameters"][v["Ref"]]["Default"]
            return v
        self.assertEqual(int(resolved(p.get("EvaluationPeriods"))), 3)
        if "DatapointsToAlarm" in p:
            self.assertEqual(int(resolved(p["DatapointsToAlarm"])), 3)
        self.assertEqual(p.get("ComparisonOperator"), "LessThanThreshold")
        self.assertEqual(float(p.get("Threshold")), 1.0)
        self.assertEqual(p.get("TreatMissingData"), "breaching")
        for k in ("AlarmActions", "OKActions"):
            acts = as_list(p.get(k))
            self.assertEqual(len(acts), 1, f"{k} = {acts}")
            self.assertTrue(references(acts[0], tid), f"{k} does not go to the heartbeat topic")
        self.assertNotEqual(str(p.get("ActionsEnabled", True)).lower(), "false", "the alarm's actions are disabled")


if __name__ == "__main__":
    unittest.main()
