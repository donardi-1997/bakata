"""Formal A-12 context, native attribution and export provenance."""
from dataclasses import replace
import json
import subprocess
import unittest

# Adds the Host Agent directory to sys.path for the offline test runner.
import test_bci_host_agent_bucket_guards  # noqa: F401

import host_agent_a12 as a12
import host_agent_ssm_meter as meter


ACCOUNT = "765761474007"
OTHER = "123456789012"
REGION = "us-east-1"
START = "2026-12-17T12:00:00.000001Z"
END = "2026-12-17T12:01:00Z"
ROLE = "AROA1234567890ABCDEFG"
USER = "AIDA1234567890ABCDEFG"
KEY = "ASIA0123456789ABCDEF"
AGENT = f"arn:aws:iam::{ACCOUNT}:role/bakata/Agent"
NODE = "mi-0123456789abcdef0"
EXCLUDED = "mi-0fedcba9876543210"
QUERY = a12.Query(ACCOUNT, REGION, START, END, 5)
SCOPE = a12.Scope.parse(json.dumps({
    "schema": "bakata-a12-scope-v1", "sandbox_node": NODE, "agent_roles": [AGENT],
    "excluded_nodes": {EXCLUDED: "approved-ticket/other-node"}}).encode(), QUERY)
CALLER = {"Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/Auditor/review-session",
          "Account": ACCOUNT, "UserId": ROLE + ":review-session"}


def _bytes(value):
    return json.dumps(value).encode("utf-8")


def _rc(raw, code=0):
    return subprocess.CompletedProcess([], code, raw, b"")


def role_identity(**updates):
    role_arn = f"arn:aws:iam::{OTHER}:role/path/Operator"
    return dict({
        "type": "AssumedRole", "accountId": OTHER, "principalId": ROLE + ":native-session",
        "arn": f"arn:aws:sts::{OTHER}:assumed-role/Operator/native-session", "roleArn": role_arn,
        "role": "Operator", "roleName": "Operator", "roleId": ROLE, "sessionName": "native-session",
        "accessKeyId": KEY, "sessionContext": {"sessionIssuer": {
            "type": "Role", "principalId": ROLE, "arn": role_arn,
            "accountId": OTHER, "userName": "Operator"},
            "attributes": {"mfaAuthenticated": "false", "creationDate": START}}}, **updates)


def event(*, source=a12.SOURCES[0], event_id="event-1", actor=None,
          time=START, node=EXCLUDED, outer=None, inside=None):
    identity = {"type": "IAMUser", "accountId": OTHER, "userName": "user"} if actor is None else actor
    inner = dict(eventID=event_id, eventTime=time, eventSource=source, eventName="SendCommand",
                 awsRegion=REGION, userIdentity=identity, recipientAccountId=ACCOUNT)
    row = dict(EventId=event_id, EventTime=time, EventSource=source, EventName="SendCommand",
               ReadOnly="false")
    if node is not None:
        row["Resources"] = [{"ResourceType": "AWS::SSM::ManagedInstance", "ResourceName": node}]
        inner["resources"] = [{"ARN": f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/{node}",
                               "type": "AWS::SSM::ManagedInstance", "accountId": ACCOUNT}]
    inner.update(inside or {})
    return dict(row, CloudTrailEvent=json.dumps(inner), **(outer or {}))


class Transport:
    def __init__(self, pages=None, caller=None):
        self.pages = pages or {}
        self.caller = _rc(_bytes(CALLER)) if caller is None else caller
        self.calls = []

    def get_caller_identity(self, query):
        self.calls.append(("identity", query))
        return self.caller

    def fetch(self, query, source, token):
        self.calls.append((source, token, query))
        return self.pages.get((source, token), _rc(b'{"Events":[]}'))


class CollectorTests(unittest.TestCase):
    def compare(self, transport):
        collector = a12.Collector(transport, QUERY, SCOPE)
        return collector.compare(collector.collect(), collector.collect())

    def test_verified_transport_context_two_sources_and_exact_next_token(self):
        one, two = a12.SOURCES
        token = "AbC+%/=x"
        transport = Transport({
            (one, None): _rc(_bytes({"Events": [event()], "NextToken": token})),
            (one, token): _rc(_bytes({"Events": [event(event_id="event-2", time=END)]})),
            (two, None): _rc(_bytes({"Events": [event(source=two, event_id="event-3")]})),
        })
        result = self.compare(transport)
        self.assertEqual(result["verdict"], "PASS", result)
        self.assertEqual(result["context"]["caller"]["arn"], CALLER["Arn"])
        self.assertEqual(transport.calls, [
            ("identity", QUERY), (one, None, QUERY), (one, token, QUERY), (two, None, QUERY)] * 2)
        for export in result["exports"]:
            for source, total in ((one, 2), (two, 1)):
                record = export["sources"][source]
                self.assertRegex(record["fingerprint"].encode(), a12.SHA_LINE)
                self.assertEqual(record["counts"], dict(total=total, excluded=total,
                                                       attributable=0, unresolved=0))
                self.assertTrue(record["terminated"])

    def test_missing_or_discordant_transport_identity_zero_pages(self):
        cases = (_rc(b""), _rc(b"{}", 1), True, _rc(_bytes(dict(CALLER, Account=OTHER))),
                 _rc(_bytes(dict(CALLER, UserId=ROLE + ":wrong-session"))),
                 _rc(_bytes(dict(CALLER, Arn=CALLER["Arn"].replace("arn:aws:", "arn:aws-cn:")))),
                 _rc(b'{"UserId":"a","UserId":"b"}'), _rc(_bytes(CALLER) + _bytes(CALLER)))
        for caller in cases:
            with self.subTest(caller=caller):
                transport = Transport(caller=caller)
                with self.assertRaises(meter.MeterError):
                    a12.Collector(transport, QUERY, SCOPE).collect()
                self.assertEqual(transport.calls, [("identity", QUERY)])
        no_identity = Transport()
        no_identity.get_caller_identity = None
        with self.assertRaises(meter.MeterError):
            a12.Collector(no_identity, QUERY, SCOPE).collect()
        self.assertEqual(no_identity.calls, [])
        with self.assertRaises(TypeError):
            a12.Collector(Transport(), QUERY, SCOPE, caller=CALLER)

    def test_no_hash_or_source_relabeling_can_replace_collector_provenance(self):
        collector = a12.Collector(Transport(), QUERY, SCOPE)
        first, second = collector.collect(), collector.collect()
        self.assertEqual(collector.compare(first, second)["verdict"], "PASS")
        one, two = second.sources
        # The attacker can rebuild a consistent chain and fingerprint,
        # but that chain was never sealed at the transport boundary.
        fabricated = a12._Pages(second.context, one.name)
        fabricated.add(b'{ "Events" : [] }')
        line, counts = fabricated.summary()
        forged = replace(one, pages=tuple(fabricated.items), fingerprint=line, counts=counts)
        other_query = replace(second.context.query, page_size=10)
        other_caller = replace(second.context.caller, user_id=ROLE + ":other-session")
        cases = [
            replace(second, sources=(forged, two)),
            replace(second, sources=(two, one)),
            replace(second, sources=(replace(two, name=one.name), replace(one, name=two.name))),
            replace(second, context=None),
            replace(second, context=replace(second.context, query=other_query)),
            replace(second, context=replace(second.context, caller=other_caller)),
            replace(second, ordinal=1), second.sources,
            meter.collect_cloudtrail_events(lambda *_: '{"Events":[]}'),
        ]
        for candidate in cases:
            with self.subTest(candidate_type=type(candidate)):
                self.assertEqual(collector.compare(first, candidate)["verdict"], "FAIL")
                self.assertEqual(collector.compare(candidate, second)["verdict"], "FAIL")
        parallel = a12.Collector(Transport(), QUERY, SCOPE)
        parallel.collect()
        self.assertEqual(collector.compare(first, parallel.collect())["verdict"], "FAIL")

    def test_stability_is_not_zero_and_exclusions_must_explain_each_row(self):
        for row, category in (
                (event(node=NODE), "attributable"),
                (event(actor={"type": "AssumedRole", "accountId": ACCOUNT,
                              "principalId": ROLE + ":session",
                              "arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/Agent/session"}),
                 "attributable"),
                (event(node=None), "unresolved"),
                (event(node="mi-other"), "unresolved")):
            with self.subTest(category=category):
                result = self.compare(Transport({
                    (a12.SOURCES[0], None): _rc(_bytes({"Events": [row]}))}))
                self.assertEqual((result["stable"], result["verdict"]), (True, "FAIL"))
                self.assertEqual(result["exports"][1]["sources"][a12.SOURCES[0]]["counts"][category], 1)
        transport = Transport()
        collector = a12.Collector(transport, QUERY, SCOPE)
        first = collector.collect()
        transport.pages[(a12.SOURCES[1], None)] = _rc(_bytes({
            "Events": [event(source=a12.SOURCES[1])]}))
        changed = collector.compare(first, collector.collect())
        self.assertEqual((changed["stable"], changed["verdict"]), (False, "FAIL"))

    def test_direct_status_strict_pages_cycles_and_duplicate_event_ids(self):
        one, two = a12.SOURCES
        valid = _rc(_bytes({"Events": [event()]}))
        negative = (
            {(one, None): _rc(valid.stdout, 29)},
            {(one, None): _rc(valid.stdout, True)},
            {(one, None): valid.stdout},
            {(one, None): _rc(b'{"Events":[]}\n{"Events":[]}')},
            {(one, None): _rc(b'{"Events":[],"Events":[]}')},
            {(one, None): _rc(b'{"Events":[],"NextToken":NaN}')},
            {(one, None): _rc(b'{"Events":[],"Other":1e999}')},
            {(one, None): _rc(b'{"Events":[],"NextToken":null}')},
            {(one, None): _rc(_bytes({"Events": [], "NextToken": "line\nnext"}))},
            {(one, None): _rc(_bytes({"Events": [], "NextToken": "a\u202e"}))},
            {(one, None): _rc(b'{"Events":[],"NextToken":"x"}'),
             (one, "x"): _rc(b'{"Events":[],"NextToken":"x"}')},
            {(one, None): _rc(_bytes({"Events": [event(), event()]}))},
            {(one, None): valid,
             (two, None): _rc(_bytes({"Events": [event(source=two)]}))},
            {(one, None): _rc(_bytes({"Events": [event(source=two)]}))},
            {(one, None): _rc(_bytes({"Events": [event(event_id=str(i)) for i in range(6)]}))},
        )
        for i, pages in enumerate(negative):
            with self.subTest(case=i), self.assertRaises(meter.MeterError):
                a12.Collector(Transport(pages), QUERY, SCOPE).collect()

    def test_real_cli_adapter_argv_single_json_no_pagination_or_shell(self):
        calls = []
        from types import SimpleNamespace

        def runner(argv, **kwargs):
            calls.append((argv, kwargs))
            operation = argv[2]
            if operation == "get-caller-identity":
                return _rc(_bytes(CALLER))
            query = json.loads(argv[argv.index("--cli-input-json") + 1])
            if "NextToken" not in query:
                return _rc(b'{"Events":[],"NextToken":"abc+=/%"}')
            self.assertEqual(query["NextToken"], "abc+=/%")
            self.assertEqual(query["MaxResults"], QUERY.page_size)
            return _rc(b'{"Events":[]}')

        adapter = a12.CliTransport(
            "aws-fixture", "home-fixture",
            SimpleNamespace(access_key="offline", secret_key="fixture", token="session"),
            runner=runner)
        self.assertEqual(self.compare(adapter)["verdict"], "PASS")
        self.assertEqual(len(calls), 10)
        for argv, kwargs in calls:
            self.assertNotIn("shell", kwargs)
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertNotIn("session", argv)
            self.assertEqual("--no-paginate" in argv, argv[2] == "lookup-events")


class NativeAttributionTests(unittest.TestCase):
    def validate(self, row):
        return meter.parse_cloudtrail_page(_bytes({"Events": [row]}), source=a12.SOURCES[0],
                                           region=REGION, window=(meter.exact_stamp(START),
                                                                 meter.exact_stamp(END)))

    def test_native_positive_by_type_and_variant(self):
        web = role_identity(type="WebIdentityUser", issuer="https://issuer.example.org/id",
                            subjectFromWebIdentityToken="system:serviceaccount:ns:sa",
                            provider="https://issuer.example.org/id")
        web["sessionContext"]["webIdFederationData"] = {
            "federatedProvider": web["issuer"], "attributes": {
                "sub": web["subjectFromWebIdentityToken"], "issuer": web["issuer"], "aud": "sts"}}
        web["providerArn"] = f"arn:aws:iam::{OTHER}:oidc-provider/issuer.example.org/id"
        cases = (
            (dict(type="Root", accountId=OTHER, principalId=OTHER), "root"),
            (dict(type="Root", accountId=OTHER, arn=f"arn:aws:iam::{OTHER}:root"), None),
            (dict(type="IAMUser", principalId=USER), None),
            (dict(type="IAMUser", arn=f"arn:aws:iam::{OTHER}:user/team/device"), "device"),
            (dict(type="IAMUser", accountId=OTHER, userName="native"), "native"),
            (role_identity(), "native-session"),
            (web, "native-session"),
            (dict(type="FederatedUser", accountId=OTHER, principalId=f"{OTHER}:name",
                  arn=f"arn:aws:sts::{OTHER}:federated-user/name"), "name"),
            (dict(type="FederatedUser", accountId=OTHER, principalId=f"{OTHER}:name"), None),
            (dict(type="AWSAccount", accountId=OTHER), OTHER),
            (dict(type="AWSAccount", arn=f"arn:aws:iam::{OTHER}:root"), OTHER),
            (dict(type="AWSService", accountId=OTHER, principalId=OTHER,
                  arn=f"arn:aws:iam::{OTHER}:root", invokedBy="ssm.amazonaws.com"), "ssm.amazonaws.com"),
        )
        for actor, username in cases:
            with self.subTest(actor=actor["type"]):
                outer = {} if username is None else {"Username": username}
                if "accessKeyId" in actor:
                    outer["AccessKeyId"] = actor["accessKeyId"]
                self.assertEqual(len(self.validate(event(actor=actor, outer=outer))[0]), 1)

    def test_identity_conflicts_even_beside_an_independently_sufficient_minimum(self):
        for missing in ("principalId", "accountId", "arn"):
            actor = role_identity()
            del actor[missing]
            with self.subTest(missing=missing), self.assertRaises(meter.MeterError):
                self.validate(event(actor=actor))
        for field, value in (
                ("accountId", ACCOUNT), ("arn", f"arn:aws-cn:sts::{OTHER}:assumed-role/Operator/native-session"),
                ("arn", f"arn:aws:sts::{OTHER}:assumed-role/Operator/other-session"),
                ("roleName", "other"), ("sessionName", "other-session"), ("roleId", "AROA00000000000000000"),
                ("roleArn", f"arn:aws:iam::{OTHER}:role/otherpath/Operator"),
                ("provider", "https://issuer.example"), ("userName", "Operator"),
                ("issuer", "https://issuer.example"), ("subjectFromWebIdentityToken", "wrong"),
                ("principalId", ROLE), ("accessKeyId", 123)):
            with self.subTest(field=field), self.assertRaises(meter.MeterError):
                self.validate(event(actor=role_identity(**{field: value})))
        for field, value in (("principalId", "AROA99999999999999999"), ("accountId", ACCOUNT),
                             ("userName", "different"), ("arn", f"arn:aws:iam::{OTHER}:role/Operator")):
            actor = role_identity()
            actor["sessionContext"]["sessionIssuer"][field] = value
            with self.subTest(issuer=field), self.assertRaises(meter.MeterError):
                self.validate(event(actor=actor))
        web = role_identity(type="WebIdentityUser", issuer="https://id.example.com/prod",
                            subjectFromWebIdentityToken="native")
        for issuer, sub in (("https://id.example.com/dev", "native"),
                            (web["issuer"], "moved"), ("https://user@id.example.com", "native")):
            web["sessionContext"]["webIdFederationData"] = {
                "federatedProvider": issuer, "attributes": {"sub": sub}}
            with self.assertRaises(meter.MeterError):
                self.validate(event(actor=web))
        for provider in (f"arn:aws-cn:iam::{OTHER}:oidc-provider/id.example.com/prod",
                         f"arn:aws:iam::{ACCOUNT}:oidc-provider/id.example.com/prod",
                         f"arn:aws:iam::{OTHER}:oidc-provider/id.example.com/dev",
                         web["issuer"]):
            actor = role_identity(type="WebIdentityUser", issuer=web["issuer"],
                                  subjectFromWebIdentityToken="native", providerArn=provider)
            with self.assertRaises(meter.MeterError):
                self.validate(event(actor=actor))
        for actor in (
                dict(type="Root", accountId=OTHER, principalId=ACCOUNT, arn=f"arn:aws:iam::{OTHER}:root"),
                dict(type="IAMUser", principalId=USER, sessionName="foreign"),
                dict(type="FederatedUser", accountId=OTHER, principalId=f"{OTHER}:actor",
                     arn=f"arn:aws:sts::{OTHER}:federated-user/other"),
                dict(type="AWSAccount", accountId=ACCOUNT, arn=f"arn:aws:iam::{OTHER}:root"),
                dict(type="AWSService", accountId=OTHER, principalId=ACCOUNT,
                     arn=f"arn:aws:iam::{OTHER}:root")):
            with self.assertRaises(meter.MeterError):
                self.validate(event(actor=actor))

    def test_native_ids_timestamps_and_resource_schema(self):
        self.validate(event(time=END))
        self.validate(event(time=START, inside={"eventTime": "2026-12-17T13:00:00.000001+01:00"}))
        no_id = event()
        inner = json.loads(no_id["CloudTrailEvent"])
        del inner["eventID"]
        no_id["CloudTrailEvent"] = json.dumps(dict(inner, eventId="event-1"))
        negatives = (
            no_id, event(inside={"eventId": "foreign"}), event(inside={"eventID": 1}),
            event(inside={"awsRegion": "us-west-2"}), event(inside={"eventName": "Other"}),
            event(outer={"AwsRegion": REGION}), event(outer={"ReadOnly": False}),
            event(actor=role_identity(), outer={"AccessKeyId": "ASIAFFFFFFFFFFFFFFFF"}),
            event(actor=role_identity(), outer={"Username": "Operator"}),
            event(inside={"resources": [{"type": "valid", "ResourceName": EXCLUDED}]}),
            event(inside={"resources": [{"ARN": 1, "type": "valid"}]}),
            event(inside={"resources": [{"accountId": OTHER}]}),
            event(time="2026-12-17T12:00:00Z"), event(time="2026-12-17T12:01:00.000001Z"),
            event(time="2026-12-17T12:00:00.0000019Z"), event(time="2026-12-17T12:00:00"),
            event(time="2026-12-17T12:00:00+00:60"), event(time="9999-12-31T23:59:59-14:00"),
            dict(event(), CloudTrailEvent='{"eventID":"event-1","eventID":"event-1"}'),
            dict(event(), CloudTrailEvent='{"eventID":Infinity}'))
        for index, row in enumerate(negatives):
            with self.subTest(index=index), self.assertRaises(meter.MeterError):
                self.validate(row)
