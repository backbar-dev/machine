#!/usr/bin/env python3
"""cloudformation/heartbeat.yaml holds to the heartbeat's contract.

The checks read the template with a YAML loader that accepts CloudFormation's
short tags (!Ref, !Sub, !Join ...), then check the parameters, the IAM
user's single permission, the topic policy, the subscription and the alarm.
The subscription's endpoint is decoded, and its three ntfy templates are
rendered here against a CloudWatch alarm, a recovery and an SNS confirmation
request, with a small renderer that understands only the forms the templates
use. ntfy.sh itself rendered the same templates the same way on 7 December
2026 (the upgrade note records the experiment).

Run: python3 cloudformation/tests/test_heartbeat_template.py
"""

import os
import re
import unittest
import urllib.parse

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "heartbeat.yaml")


class Tag:
    def __init__(self, name, value):
        self.name, self.value = name, value

    def __repr__(self):
        return f"!{self.name} {self.value!r}"


class CfnLoader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return Tag(suffix, value)


CfnLoader.add_multi_constructor("!", _tag)


def load():
    with open(TEMPLATE, encoding="utf-8") as fh:
        return yaml.load(fh, Loader=CfnLoader)


def resolve(value, params):
    """Resolve !Sub, !Join and !Ref on parameters into a string."""
    if isinstance(value, str):
        return value
    if isinstance(value, Tag) and value.name == "Sub":
        return re.sub(r"\$\{([A-Za-z0-9:]+)\}", lambda m: str(params[m.group(1)]), value.value)
    if isinstance(value, Tag) and value.name == "Join":
        sep, parts = value.value
        return sep.join(resolve(p, params) for p in parts)
    if isinstance(value, Tag) and value.name == "Ref":
        return str(params[value.value])
    raise AssertionError(f"cannot resolve {value!r}")


def render(tpl, data):
    """Render {{if .X}}, {{else if eq .X "v"}}, {{else}}, {{end}} and {{.X}}."""
    tokens = re.split(r"(\{\{.*?\}\})", tpl)
    out, stack = [], []  # stack of [taken_already, emitting_now]

    def emitting():
        return all(frame[1] for frame in stack)

    def test(expr):
        m = re.fullmatch(r'eq \.(\w+) "([^"]*)"', expr)
        if m:
            if m.group(1) not in data:
                raise KeyError(m.group(1))  # ntfy would fail on eq with a missing key
            return data[m.group(1)] == m.group(2)
        m = re.fullmatch(r"\.(\w+)", expr)
        if m:
            return bool(data.get(m.group(1)))
        raise AssertionError(f"unsupported condition {expr}")

    for tok in tokens:
        if not (tok.startswith("{{") and tok.endswith("}}")):
            if emitting():
                out.append(tok)
            continue
        action = tok[2:-2].strip()
        if action.startswith("if "):
            outer = emitting()
            ok = outer and test(action[3:])
            stack.append([ok, ok])
        elif action.startswith("else if "):
            frame = stack[-1]
            outer = all(f[1] for f in stack[:-1])
            if frame[0] or not outer:
                frame[1] = False
            else:
                frame[1] = test(action[8:])
                frame[0] = frame[1]
        elif action == "else":
            frame = stack[-1]
            frame[1] = not frame[0] and all(f[1] for f in stack[:-1])
            frame[0] = True
        elif action == "end":
            stack.pop()
        elif re.fullmatch(r"\.\w+", action):
            if emitting():
                out.append(str(data.get(action[1:], "<no value>")))
        else:
            raise AssertionError(f"unsupported action {action}")
    assert not stack, "unbalanced template"
    return "".join(out)


ALARM = {
    "AlarmName": "backbar-heartbeat-club-prod", "AWSAccountId": "123456789012",
    "NewStateValue": "ALARM", "OldStateValue": "OK",
    "NewStateReason": "Threshold Crossed: no datapoints were received for 3 periods.",
    "StateChangeTime": "2026-12-07T09:30:00.000+0000", "Region": "Asia Pacific (Sydney)",
    "Trigger": {"MetricName": "Heartbeat", "Namespace": "Backbar/Heartbeat",
                "Dimensions": [{"value": "club-prod", "name": "Server"}]},
}
RECOVERY = dict(ALARM, NewStateValue="OK", OldStateValue="ALARM", NewStateReason="Threshold Crossed: 1 datapoint.")
CONFIRM = {
    "Type": "SubscriptionConfirmation", "MessageId": "165545c9", "Token": "2336412f37fb687f5d51e6e2",
    "TopicArn": "arn:aws:sns:ap-southeast-2:123456789012:backbar-heartbeat-club-prod",
    "Message": "You have chosen to subscribe to the topic.",
    "SubscribeURL": "https://sns.ap-southeast-2.amazonaws.com/?Action=ConfirmSubscription&Token=2336412f37fb687f5d51e6e2",
    "Timestamp": "2026-12-07T09:00:00.000Z",
}
PARAMS = {"ServerName": "club-prod", "NtfyTopicUrl": "https://ntfy.sh/" + "a" * 32, "MissedPeriods": 3,
          "AWS::AccountId": "123456789012"}


class Parameters(unittest.TestCase):
    def setUp(self):
        self.p = load()["Parameters"]

    def test_server_name(self):
        pat = re.compile(self.p["ServerName"]["AllowedPattern"])
        self.assertEqual(self.p["ServerName"]["AllowedPattern"], "^[a-z0-9][a-z0-9-]{0,62}$")
        for good in ("club-prod", "a", "x" * 63):
            self.assertTrue(pat.fullmatch(good), good)
        for bad in ("-club", "Club", "club_prod", "x" * 64, ""):
            self.assertFalse(pat.fullmatch(bad), bad)

    def test_topic_url_is_no_echo_and_strict(self):
        url = self.p["NtfyTopicUrl"]
        self.assertIs(url["NoEcho"], True)
        self.assertEqual(url["AllowedPattern"], r"^https://ntfy\.sh/[A-Za-z0-9_-]{24,64}$")
        pat = re.compile(url["AllowedPattern"])
        self.assertTrue(pat.fullmatch("https://ntfy.sh/" + "Ab_-" * 6))
        for bad in ("https://ntfy.sh/short", "http://ntfy.sh/" + "a" * 32, "https://ntfyxsh/" + "a" * 32,
                    "https://ntfy.sh/" + "a" * 65, "https://ntfy.sh/" + "a" * 31 + "?x=1"):
            self.assertFalse(pat.fullmatch(bad), bad)

    def test_missed_periods(self):
        m = self.p["MissedPeriods"]
        self.assertEqual((m["Type"], m["Default"], m["MinValue"], m["MaxValue"]), ("Number", 3, 2, 12))


class Resources(unittest.TestCase):
    def setUp(self):
        self.doc = load()
        self.r = self.doc["Resources"]

    def of_type(self, kind):
        found = [v for v in self.r.values() if v["Type"] == kind]
        self.assertEqual(len(found), 1, kind)
        return found[0]["Properties"]

    def test_no_access_key_in_the_template(self):
        self.assertNotIn("AWS::IAM::AccessKey", [v["Type"] for v in self.r.values()])

    def test_user_can_only_put_the_heartbeat_metric(self):
        user = self.of_type("AWS::IAM::User")
        self.assertEqual(resolve(user["UserName"], PARAMS), "backbar-heartbeat-club-prod")
        self.assertNotIn("ManagedPolicyArns", user)
        self.assertEqual(len(user["Policies"]), 1)
        statements = user["Policies"][0]["PolicyDocument"]["Statement"]
        self.assertEqual(len(statements), 1)
        s = statements[0]
        self.assertEqual(s["Effect"], "Allow")
        self.assertEqual(s["Action"], "cloudwatch:PutMetricData")
        self.assertEqual(s["Resource"], "*")
        self.assertEqual(s["Condition"], {"StringEquals": {"cloudwatch:namespace": "Backbar/Heartbeat"}})

    def test_only_cloudwatch_in_this_account_publishes(self):
        policy = self.of_type("AWS::SNS::TopicPolicy")
        statements = policy["PolicyDocument"]["Statement"]
        self.assertEqual(len(statements), 1)
        s = statements[0]
        self.assertEqual(s["Principal"], {"Service": "cloudwatch.amazonaws.com"})
        self.assertEqual(s["Action"], "sns:Publish")
        cond = s["Condition"]["StringEquals"]["aws:SourceAccount"]
        self.assertTrue(isinstance(cond, Tag) and cond.name == "Ref" and cond.value == "AWS::AccountId")

    def test_alarm(self):
        a = self.of_type("AWS::CloudWatch::Alarm")
        self.assertEqual((a["Namespace"], a["MetricName"], a["Statistic"], a["Period"]),
                         ("Backbar/Heartbeat", "Heartbeat", "SampleCount", 300))
        self.assertEqual(len(a["Dimensions"]), 1)
        self.assertEqual(a["Dimensions"][0]["Name"], "Server")
        self.assertEqual(resolve(a["Dimensions"][0]["Value"], PARAMS), "club-prod")
        for key in ("EvaluationPeriods", "DatapointsToAlarm"):
            self.assertEqual(resolve(a[key], PARAMS), "3", key)
        self.assertEqual((a["Threshold"], a["ComparisonOperator"], a["TreatMissingData"]),
                         (1, "LessThanThreshold", "breaching"))
        for key in ("AlarmActions", "OKActions"):
            self.assertEqual(len(a[key]), 1)
            self.assertTrue(isinstance(a[key][0], Tag) and a[key][0].name == "Ref")
            self.assertEqual(self.r[a[key][0].value]["Type"], "AWS::SNS::Topic")

    def test_outputs_never_name_the_url(self):
        out = self.doc["Outputs"]
        self.assertEqual(set(out), {"TopicArn", "AlarmName", "HeartbeatUserName"})
        self.assertNotIn("NtfyTopicUrl", repr(out))
        self.assertNotIn("HeartbeatSubscription", repr(out))


class Subscription(unittest.TestCase):
    def setUp(self):
        sub = [v for v in load()["Resources"].values() if v["Type"] == "AWS::SNS::Subscription"]
        self.assertEqual(len(sub), 1)
        self.sub = sub[0]["Properties"]
        url = resolve(self.sub["Endpoint"], PARAMS)
        self.base, _, query = url.partition("?")
        self.q = dict(urllib.parse.parse_qsl(query, keep_blank_values=True, strict_parsing=True))

    def test_raw_https_to_the_topic(self):
        self.assertEqual(self.sub["Protocol"], "https")
        self.assertIs(self.sub["RawMessageDelivery"], True)
        self.assertEqual(self.base, PARAMS["NtfyTopicUrl"])
        self.assertEqual(set(self.q), {"tpl", "t", "m", "p"})
        self.assertEqual(self.q["tpl"], "yes")

    def test_templates_test_token_first(self):
        for key in ("t", "m", "p"):
            self.assertRegex(self.q[key], r'^\{\{if \.Token\}\}.*\{\{else if eq \.NewStateValue "OK"\}\}.*'
                                          r'\{\{else\}\}.*\{\{end\}\}$', key)

    def test_alarm(self):
        title, msg, prio = (render(self.q[k], ALARM) for k in ("t", "m", "p"))
        self.assertEqual(title, "club-prod has stopped sending its heartbeat")
        self.assertIn("no heartbeat from club-prod in the last 3 periods of five minutes", msg)
        self.assertIn(ALARM["NewStateReason"], msg)
        self.assertEqual(prio, "urgent")

    def test_recovery(self):
        title, msg, prio = (render(self.q[k], RECOVERY) for k in ("t", "m", "p"))
        self.assertEqual(title, "club-prod is sending its heartbeat again")
        self.assertIn("received a heartbeat from club-prod again", msg)
        self.assertEqual(prio, "default")

    def test_confirmation_carries_the_token_and_link(self):
        title, msg, prio = (render(self.q[k], CONFIRM) for k in ("t", "m", "p"))
        self.assertIn("confirm", title)
        self.assertIn("Token: " + CONFIRM["Token"], msg)
        self.assertIn(CONFIRM["SubscribeURL"], msg)
        self.assertEqual(prio, "low")

    def test_server_and_periods_come_from_parameters(self):
        params = dict(PARAMS, ServerName="other-box", MissedPeriods=6)
        q = dict(urllib.parse.parse_qsl(resolve(self.sub["Endpoint"], params).partition("?")[2]))
        self.assertEqual(render(q["t"], ALARM), "other-box has stopped sending its heartbeat")
        self.assertIn("in the last 6 periods", render(q["m"], ALARM))

    def test_renderer_refuses_eq_on_a_missing_key(self):
        with self.assertRaises(KeyError):
            render('{{if eq .NewStateValue "OK"}}x{{end}}', CONFIRM)


if __name__ == "__main__":
    unittest.main()
