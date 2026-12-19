"""Formal A-12 context, native attribution and export provenance."""
from dataclasses import replace
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import unittest
import zlib

# Adds the Host Agent directory to sys.path for the offline test runner.
import test_bci_host_agent_bucket_guards  # noqa: F401
import test_bci_host_agent_ssm_meter_identity as sso_fixtures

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
          time=START, node=EXCLUDED, outer=None, inside=None,
          name="SendCommand", readonly="false"):
    identity = {"type": "IAMUser", "accountId": OTHER, "userName": "user"} if actor is None else actor
    inner = dict(eventID=event_id, eventTime=time, eventSource=source, eventName=name,
                 awsRegion=REGION, userIdentity=identity, recipientAccountId=ACCOUNT)
    row = dict(EventId=event_id, EventTime=time, EventSource=source, EventName=name,
               ReadOnly=readonly)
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
        # Stable and zero-or-excluded, but no proof of audit coverage: never PASS.
        self.assertEqual((result["verdict"], result["reason"], result["stable"]),
                         ("FAIL", "audit-coverage-unproven", True), result)
        self.assertEqual(result["context"]["caller"]["arn"], CALLER["Arn"])
        self.assertEqual(transport.calls, [
            ("identity", QUERY), (one, None, QUERY), (one, token, QUERY), (two, None, QUERY)] * 2)
        for export in result["exports"]:
            for source, total in ((one, 2), (two, 1)):
                record = export["sources"][source]
                self.assertRegex(record["fingerprint"].encode(), a12.SHA_LINE)
                self.assertEqual(record["counts"], dict(total=total, excluded=total,
                                                       attributable=0, unresolved=0, exempt=0))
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
        self.assertEqual(collector.compare(first, second)["reason"], "audit-coverage-unproven")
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
                for result in (collector.compare(first, candidate),
                               collector.compare(candidate, second)):
                    self.assertEqual((result["verdict"], result["reason"]),
                                     ("FAIL", "unverified-export-provenance"))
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
        self.assertEqual(self.compare(adapter)["reason"], "audit-coverage-unproven")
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


# ---------------------------------------------------------------------------
# Audit coverage, agent-stopped evidence and PROD isolation (offline only).
# Nothing here calls AWS: every transport, trail object and policy decision is
# a local fixture or an offline policy simulation.
# ---------------------------------------------------------------------------
PROD_NODE = "mi-00a0a0f9c8820db5c"
SSM_ROLE_NAME = "bakata-sbx-c8-ssm"
SSM_ROLE = f"arn:aws:iam::{ACCOUNT}:role/{SSM_ROLE_NAME}"
PROD_ROLE = f"arn:aws:iam::{ACCOUNT}:role/BakataProdSSMRole"
T_OPEN, T_MASK, T_CLOSE = "2026-12-17T11:30:00Z", "2026-12-17T12:00:00Z", "2026-12-17T12:20:00Z"
T_STOP = "2026-12-17T11:59:00Z"
T_RESTORE, T_COUNT = "2026-12-17T12:30:00Z", "2026-12-17T12:50:00Z"
QL = a12.Query(ACCOUNT, REGION, T_MASK, T_CLOSE, 50)
SCOPE_I = a12.Scope.parse(json.dumps({
    "schema": "bakata-a12-scope-v1", "sandbox_node": NODE, "agent_roles": [AGENT, SSM_ROLE],
    "excluded_nodes": {PROD_NODE: "approved-ticket/prod-node-background-heartbeat"},
    "excluded_roles": [PROD_ROLE]}).encode(), QL)
INSTRUMENT_DOC = {
    "schema": "bakata-a12-instrument-v1", "trail_name": "bakata-sbx-c8-ssm-trail",
    "trail_bucket": "bakata-sbx-c8-ssm-trail", "trail_prefix": "",
    "t_open": T_OPEN, "t_stop": T_STOP, "t_restore": T_RESTORE, "t_count": T_COUNT}
INSTRUMENT = a12.Instrument.parse(json.dumps(INSTRUMENT_DOC).encode(), QL)
NODE_ARN = f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/{NODE}"
TRAIL_ARN = f"arn:aws:cloudtrail:{REGION}:{ACCOUNT}:trail/bakata-sbx-c8-ssm-trail"


def _stamp(base, seconds):
    return (meter.exact_stamp(base) + __import__("datetime").timedelta(seconds=seconds)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")


def agent_actor(role=SSM_ROLE_NAME, session=NODE, account=ACCOUNT):
    role_arn = f"arn:aws:iam::{account}:role/{role}"
    return {"type": "AssumedRole", "accountId": account, "principalId": ROLE + ":" + session,
            "arn": f"arn:aws:sts::{account}:assumed-role/{role}/{session}",
            "accessKeyId": KEY, "sessionContext": {"sessionIssuer": {
                "type": "Role", "principalId": ROLE, "arn": role_arn, "accountId": account,
                "userName": role}, "attributes": {"mfaAuthenticated": "false",
                                                 "creationDate": T_OPEN}}}


def heartbeat(time, event_id, *, role=SSM_ROLE_NAME, session=NODE, instance=None,
              account=ACCOUNT):
    actor = agent_actor(role, session, account)
    inner = dict(eventVersion="1.08", eventID=event_id, eventTime=time,
                 eventSource=a12.SOURCES[0], eventName="UpdateInstanceInformation",
                 awsRegion=REGION, userIdentity=actor, recipientAccountId=ACCOUNT,
                 readOnly=False, eventType="AwsApiCall", managementEvent=True,
                 eventCategory="Management",
                 requestParameters={"instanceId": instance or session,
                                    "agentStatus": "Active"})
    return dict(EventId=event_id, EventTime=time, EventSource=a12.SOURCES[0],
                EventName="UpdateInstanceInformation", ReadOnly="false", AccessKeyId=KEY,
                Username=session, CloudTrailEvent=json.dumps(inner))


def data_record(name, time, event_id, *, role=SSM_ROLE_NAME, session=NODE,
                source=a12.SOURCES[0], category="Data"):
    kind = ("AWS::SSM::ManagedNode" if name == "RequestManagedInstanceRoleToken"
            else "AWS::SSMMessages::ControlChannel")
    arn = (NODE_ARN if kind.endswith("ManagedNode")
           else f"arn:aws:ssmmessages:{REGION}:{ACCOUNT}:control-channel/{event_id}")
    return {"eventVersion": "1.08", "userIdentity": agent_actor(role, session),
            "eventTime": time, "eventSource": source, "eventName": name, "awsRegion": REGION,
            "eventID": event_id, "readOnly": name.startswith("Request"),
            "resources": [{"accountId": ACCOUNT, "type": kind, "ARN": arn}],
            "eventType": "AwsApiCall", "managementEvent": False,
            "recipientAccountId": ACCOUNT, "eventCategory": category}


def trail_gz(records):
    return gzip.compress(json.dumps({"Records": records}).encode("utf-8"))


def trail_key(stamp, suffix="a1b2c3d4", day=None):
    day = day or "2026/12/17"
    return (f"AWSLogs/{ACCOUNT}/CloudTrail/{REGION}/{day}/"
            f"{ACCOUNT}_CloudTrail_{REGION}_{stamp}_{suffix}.json.gz")


def selectors(**changes):
    sandbox_sessions = f"arn:aws:sts::{ACCOUNT}:assumed-role/{SSM_ROLE_NAME}/"
    channel = [{"Field": "eventCategory", "Equals": ["Data"]},
               {"Field": "resources.type", "Equals": ["AWS::SSMMessages::ControlChannel"]},
               {"Field": "userIdentity.arn", "StartsWith": [sandbox_sessions]}]
    node = [{"Field": "eventCategory", "Equals": ["Data"]},
            {"Field": "resources.type", "Equals": ["AWS::SSM::ManagedNode"]},
            {"Field": "resources.ARN", "StartsWith": [NODE_ARN]}]
    chosen = changes.get("rows") or [
        {"Name": "channels", "FieldSelectors": channel},
        {"Name": "node", "FieldSelectors": node}]
    return {"TrailARN": TRAIL_ARN, "AdvancedEventSelectors": chosen}


def healthy_state(**changes):
    counter = iter(range(10000))

    def raw():
        # One distinct digest per kept raw output (host and service, per sample).
        return hashlib.sha256(f"raw-output-{next(counter)}".encode()).hexdigest()

    def host(active, enabled, procs, conns, log, beats):
        return {"unit_active": active, "unit_enabled": enabled, "processes": procs,
                "ssm_connections": conns, "last_log": log, "local_heartbeats": beats,
                "raw_sha256": raw()}

    def service(status, last):
        return {"ping_status": status, "last_ping": last, "raw_sha256": raw()}

    # Sampling starts at M-1 (T_OPEN) and keeps running through the stop.
    rows = [
        {"at": "2026-12-17T11:31:00Z", "host": host("active", "enabled", 3, 2, "2026-12-17T11:30:40Z", 9),
         "service": service("Online", "2026-12-17T11:30:45Z")},
        {"at": "2026-12-17T11:40:00Z", "host": host("active", "enabled", 3, 2, "2026-12-17T11:39:40Z", 10),
         "service": service("Online", "2026-12-17T11:39:45Z")},
        {"at": "2026-12-17T11:55:00Z", "host": host("active", "enabled", 3, 2, "2026-12-17T11:54:40Z", 11),
         "service": service("Online", "2026-12-17T11:54:45Z")},
        {"at": "2026-12-17T11:58:00Z", "host": host("active", "enabled", 3, 2, "2026-12-17T11:57:40Z", 12),
         "service": service("Online", "2026-12-17T11:57:45Z")},
        # Stop transition [T_STOP, T_MASK): the unit is going down; no state required.
        {"at": "2026-12-17T11:59:30Z", "host": host("deactivating", "enabled", 1, 0, "2026-12-17T11:59:25Z", 13),
         "service": service("Online", "2026-12-17T11:59:20Z")}]
    for step in range(0, 1201, 60):
        at = _stamp(T_MASK, step)
        rows.append({"at": at, "host": host("inactive", "masked", 0, 0, "2026-12-17T11:59:58Z", 13),
                     "service": service("ConnectionLost" if step > 900 else "Online",
                                        "2026-12-17T11:59:50Z")})
    rows += [
        {"at": "2026-12-17T12:31:00Z", "host": host("active", "enabled", 3, 2, "2026-12-17T12:30:50Z", 13),
         "service": service("Online", "2026-12-17T12:30:55Z")},
        {"at": "2026-12-17T12:35:00Z", "host": host("active", "enabled", 3, 2, "2026-12-17T12:34:50Z", 15),
         "service": service("Online", "2026-12-17T12:34:55Z")}]
    rows = changes.get("rows", rows)
    return {"schema": "bakata-a12-agent-state-v1", "node": changes.get("node", NODE),
            "samples": rows}


def state(doc=None):
    return a12.AgentState.parse(json.dumps(doc or healthy_state()).encode(), SCOPE_I)


class FullTransport:
    """Offline CloudTrail/S3/SSM fixture; every knob is a negative scenario."""
    def __init__(self, *, pre_beats=2, post_beats=1, window_events=(), data_pre=True,
                 data_post=True, trail=None, selector_doc=None, status=None, objects=None,
                 mgmt_pages=None, trail_events=(), service_read=None):
        self.calls = []
        self.trail = trail or {"Trail": {
            "Name": INSTRUMENT.trail_name, "S3BucketName": INSTRUMENT.trail_bucket,
            "HomeRegion": REGION, "TrailARN": TRAIL_ARN, "IsMultiRegionTrail": False,
            "IsOrganizationTrail": False}}
        self.selector_doc = selector_doc or selectors()
        self.status = status or {"IsLogging": True,
                                 "StartLoggingTime": "2026-12-17T11:00:00.123456+00:00",
                                 "LatestDeliveryTime": "2026-12-17T12:52:00+00:00"}
        self.trail_events = list(trail_events)
        self.service_read = service_read or {"InstanceInformationList": [{
            "InstanceId": NODE, "ResourceType": "ManagedInstance", "PingStatus": "Online",
            "IamRole": SSM_ROLE_NAME, "LastPingDateTime": "2026-12-17T12:37:00.500000+00:00"}]}
        beats = {"pre": [heartbeat(_stamp(T_OPEN, 600 + 300 * i), f"hb-pre-{i}")
                         for i in range(pre_beats)],
                 "post": [heartbeat(_stamp(T_RESTORE, 60 + 300 * i), f"hb-post-{i}")
                          for i in range(post_beats)]}
        self.beats = beats
        self.window_events = list(window_events)
        self.mgmt_pages = mgmt_pages or {}
        pre = []
        if data_pre:
            # The first restart (M-1) happens right after T_OPEN (11:30:00).
            pre = [data_record("CreateControlChannel", "2026-12-17T11:31:00Z", "dp-1"),
                   data_record("RequestManagedInstanceRoleToken", "2026-12-17T11:41:05Z", "dp-2")]
        post = []
        if data_post:
            post = [data_record("OpenControlChannel", "2026-12-17T12:31:00Z", "dq-1"),
                    data_record("RequestManagedInstanceRoleToken", "2026-12-17T12:31:05Z", "dq-2")]
        self.objects = objects if objects is not None else {
            trail_key("20261217T1145Z"): trail_gz(pre),
            trail_key("20261217T1235Z", "e5f6a7b8"): trail_gz(post)}
        self.window_objects = {}

    def get_caller_identity(self, query):
        return _rc(_bytes(CALLER))

    def fetch(self, query, source, token):
        rows = [row for row in self.mgmt_pages.get(source, [])]
        return _rc(_bytes({"Events": rows}))

    def fetch_named(self, query, name, token):
        group = "pre" if query.start == T_OPEN else "post"
        return _rc(_bytes({"Events": self.beats[group]}))

    def fetch_trail_events(self, query, token):
        self.calls.append(("trail-events", query.start, query.end))
        # Like lookup-events: only the events inside the queried window.
        lo, hi = meter.exact_stamp(query.start), meter.exact_stamp(query.end)
        return _rc(_bytes({"Events": [row for row in self.trail_events
                                      if lo <= meter.exact_stamp(row["EventTime"]) <= hi]}))

    def describe_node(self, query, node):
        self.calls.append(("describe-node", node))
        return _rc(_bytes(self.service_read))

    def get_trail(self, query, name):
        return _rc(_bytes(self.trail))

    def get_event_selectors(self, query, name):
        return _rc(_bytes(self.selector_doc))

    def get_trail_status(self, query, name):
        return _rc(_bytes(self.status))

    def list_trail_objects(self, query, bucket, prefix, token):
        self.calls.append(("list", bucket, prefix))
        contents = [{"Key": key, "Size": len(raw)} for key, raw in sorted(self.objects.items())
                    if key.startswith(prefix)]
        doc = {"IsTruncated": False, "KeyCount": len(contents)}
        if contents:
            doc["Contents"] = contents
        return _rc(_bytes(doc))

    def get_trail_object(self, query, bucket, key):
        self.calls.append(("get", bucket, key))
        return _rc(self.objects[key])


def collector(transport, *, instrument=INSTRUMENT, agent_state=None, query=QL):
    return a12.Collector(transport, query, SCOPE_I, instrument,
                         agent_state if agent_state is not None else state())


def verdict(transport, **kwargs):
    col = collector(transport, **kwargs)
    proof = col.prove_instrument()
    try:
        first, second = col.collect(), col.collect()
    except meter.MeterError:
        # Malformed evidence aborts the export: fail closed, never a verdict.
        return col, proof, {"verdict": "FAIL", "reason": "export-aborted"}
    return col, proof, col.compare(first, second, proof)


class AuditCoverageTests(unittest.TestCase):
    def test_pass_needs_coverage_and_agent_stopped_with_controls_before_and_after(self):
        col, proof, result = verdict(FullTransport())
        self.assertEqual((proof.verdict, proof.reason),
                         ("PASS", "audit-coverage-and-agent-stopped-demonstrated"), proof.report)
        self.assertEqual(result["verdict"], "PASS", result)
        self.assertEqual(result["coverage"]["heartbeats"], {"pre": 2, "post": 1})
        for label in ("pre", "post"):
            self.assertEqual(result["coverage"]["data_events"][label],
                             {"control-channel": 1, "role-token": 1})
        self.assertEqual(result["coverage"]["agent_state"]["window"], 21)
        self.assertIn("data_events", result["exports"][1])

    def test_agent_active_without_visible_events_is_fail_not_vacuous_pass(self):
        # Zero in the window, stable, nothing excluded: an unproven zero.
        for knobs, reason in (
                (dict(pre_beats=0), "instrument-blind-heartbeats-pre"),
                (dict(pre_beats=1), "instrument-blind-heartbeats-pre"),
                (dict(post_beats=0), "instrument-blind-heartbeats-post"),
                (dict(data_pre=False), "instrument-blind-data-events-pre"),
                (dict(data_post=False), "instrument-blind-data-events-post"),
                (dict(objects={}), "instrument-blind-data-events-pre")):
            with self.subTest(reason=reason, knobs=sorted(knobs)):
                _col, proof, result = verdict(FullTransport(**knobs))
                self.assertEqual((proof.verdict, proof.reason), ("FAIL", reason))
                self.assertEqual((result["verdict"], result["reason"]),
                                 ("FAIL", "audit-coverage-unproven"))
                self.assertTrue(result["stable"])

    def test_trail_without_coverage_fails_closed(self):
        channel = selectors()["AdvancedEventSelectors"][0]
        node = selectors()["AdvancedEventSelectors"][1]

        def with_field(row, field, rule):
            changed = json.loads(json.dumps(row))
            changed["FieldSelectors"].append(dict(Field=field, **rule))
            return changed

        trail = FullTransport().trail
        cases = {
            "data-event-coverage-missing": [
                dict(selector_doc={"TrailARN": TRAIL_ARN, "AdvancedEventSelectors": [channel]}),
                dict(selector_doc={"TrailARN": TRAIL_ARN, "AdvancedEventSelectors": [node]}),
                dict(selector_doc={"TrailARN": TRAIL_ARN, "AdvancedEventSelectors": [
                    {"Name": "mgmt", "FieldSelectors": [
                        {"Field": "eventCategory", "Equals": ["Management"]}]}]}),
                dict(selector_doc={"TrailARN": TRAIL_ARN, "EventSelectors": [{}]}),
                dict(selector_doc={"TrailARN": TRAIL_ARN, "AdvancedEventSelectors": []})],
            "selector-filters-control-channel-arn": [dict(selector_doc=selectors(rows=[
                with_field(channel, "resources.ARN", {"StartsWith": [
                    f"arn:aws:ssmmessages:{REGION}:{ACCOUNT}:control-channel/"]}), node]))],
            "selector-excludes-required-events": [dict(selector_doc=selectors(rows=[
                channel, with_field(node, "eventName", {"Equals": ["Other"]})]))],
            "selector-excludes-sandbox-identity": [dict(selector_doc=selectors(rows=[
                with_field(channel, "userIdentity.arn", {"StartsWith": [
                    f"arn:aws:sts::{ACCOUNT}:assumed-role/Other/"]}), node]))],
            "selector-excludes-sandbox-node": [dict(selector_doc=selectors(rows=[
                channel, with_field(node, "resources.ARN", {"StartsWith": [
                    f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/{PROD_NODE}"]})]))],
            "selector-field-unsupported": [dict(selector_doc=selectors(rows=[
                with_field(channel, "readOnly", {"Equals": ["true"]}), node]))],
            "trail-not-logging": [
                dict(status={"IsLogging": False, "StartLoggingTime": "2026-12-17T11:00:00Z"}),
                dict(status={"IsLogging": True, "StartLoggingTime": "2026-12-17T11:00:00Z",
                             "LatestDeliveryError": "AccessDenied"})],
            "trail-started-late": [dict(status={
                "IsLogging": True, "StartLoggingTime": "2026-12-17T11:45:00Z"})],
            "trail-mismatch": [
                dict(trail={"Trail": dict(trail["Trail"], S3BucketName="bakata-sbx-other")}),
                dict(trail={"Trail": dict(trail["Trail"], S3KeyPrefix="foreign")}),
                dict(trail={"Trail": dict(trail["Trail"], IsOrganizationTrail=True)}),
                dict(trail={"Trail": dict(trail["Trail"], HomeRegion="us-west-2")})]}
        for reason, scenarios in cases.items():
            for index, knobs in enumerate(scenarios):
                with self.subTest(reason=reason, index=index):
                    _col, proof, result = verdict(FullTransport(**knobs))
                    self.assertEqual((proof.verdict, proof.reason), ("FAIL", reason))
                    self.assertEqual(result["verdict"], "FAIL")
                    self.assertEqual(result["reason"], "audit-coverage-unproven")

    def test_collector_without_instrument_or_proof_never_passes(self):
        transport = FullTransport()
        col = a12.Collector(transport, QL, SCOPE_I)
        self.assertEqual(col.prove_instrument().reason, "instrument-not-configured")
        first, second = col.collect(), col.collect()
        for proof in (None, col.prove_instrument()):
            self.assertEqual(col.compare(first, second, proof)["reason"],
                             "audit-coverage-unproven")
        col2 = collector(FullTransport())
        proof = col2.prove_instrument()
        a, b = col2.collect(), col2.collect()
        self.assertEqual(col2.compare(a, b, proof)["verdict"], "PASS")
        forged = a12.Proof("PASS", proof.reason, proof.report, "0" * 64)
        tampered = a12.Proof("PASS", proof.reason, dict(proof.report, extra=1), proof.seal)
        other = collector(FullTransport()).prove_instrument()
        for candidate in (None, forged, tampered, other, "PASS", {"verdict": "PASS"}):
            with self.subTest(candidate=type(candidate)):
                self.assertEqual(col2.compare(a, b, candidate)["verdict"], "FAIL")

    def test_events_in_the_window_fail_even_with_demonstrated_coverage(self):
        transport = FullTransport()
        transport.objects[trail_key("20261217T1210Z", "c9d0e1f2")] = trail_gz([
            data_record("OpenControlChannel", "2026-12-17T12:10:00Z", "dw-1")])
        _col, proof, result = verdict(transport)
        self.assertEqual(proof.verdict, "PASS")
        self.assertEqual((result["verdict"], result["stable"]), ("FAIL", True))
        counts = result["exports"][1]["data_events"]["counts"]
        self.assertEqual((counts["attributable"], counts["total"]), (1, 1))
        # An ssm management event in the window fails too.
        transport = FullTransport(mgmt_pages={a12.SOURCES[0]: [
            heartbeat("2026-12-17T12:10:00Z", "hb-in-window")]})
        self.assertEqual(verdict(transport)[2]["verdict"], "FAIL")

    def test_prod_events_are_excluded_with_reason_or_unresolved_never_ignored(self):
        prod_beat = heartbeat("2026-12-17T12:05:00Z", "prod-hb", role="BakataProdSSMRole",
                              session=PROD_NODE)
        _col, proof, result = verdict(FullTransport(
            mgmt_pages={a12.SOURCES[0]: [prod_beat]}))
        self.assertEqual(result["verdict"], "PASS", result)
        counts = result["exports"][1]["sources"][a12.SOURCES[0]]["counts"]
        self.assertEqual((counts["excluded"], counts["unresolved"]), (1, 0))
        classification = result["exports"][1]["sources"][a12.SOURCES[0]]["classifications"][0]
        self.assertEqual(classification[1:], ("excluded", ((PROD_NODE,
                         "approved-ticket/prod-node-background-heartbeat"),)))
        # Anything else naming PROD is unresolved -> FAIL (STOP), never excluded.
        other_node_beat = heartbeat("2026-12-17T12:05:00Z", "other-hb",
                                    role="BakataProdSSMRole", session="mi-0aaaaaaaaaaaaaaaa")
        mismatch = heartbeat("2026-12-17T12:05:00Z", "spoof-hb", role="Human",
                             session=PROD_NODE, instance=NODE.replace("0123", "0999"))
        send = event(source=a12.SOURCES[0], event_id="prod-send", time="2026-12-17T12:05:00Z",
                     node=PROD_NODE, actor=agent_actor("Human", "alice"))
        for name, row in (("other-node", other_node_beat), ("session-vs-instance", mismatch)):
            with self.subTest(name=name):
                result = verdict(FullTransport(mgmt_pages={a12.SOURCES[0]: [row]}))[2]
                source = result["exports"][1]["sources"][a12.SOURCES[0]]
                self.assertEqual(result["verdict"], "FAIL")
                self.assertGreaterEqual(
                    source["counts"]["unresolved"] + source["counts"]["excluded"], 1)
                self.assertEqual(source["counts"]["excluded"], 0, source)
        # A reasoned exclusion covers only the PROD node's own background
        # traffic; any other activity naming it (S-1) fails the measurement.
        result = verdict(FullTransport(mgmt_pages={a12.SOURCES[0]: [send]}))[2]
        self.assertEqual((result["verdict"], result["reason"]),
                         ("FAIL", "prod-node-activity-in-window"))
        self.assertEqual(result["exports"][1]["sources"][a12.SOURCES[0]]["counts"]["excluded"], 1)

    def test_trail_objects_are_strict_and_tamper_evident(self):
        def run(raw_objects):
            return verdict(FullTransport(objects=raw_objects))

        good = FullTransport().objects
        pre_key = trail_key("20261217T1145Z")
        bomb = gzip.compress(b"\0" * (a12.MAX_INFLATED_BYTES + 1), 1)
        record = data_record("OpenControlChannel", "2026-12-17T11:42:00Z", "dp-1")
        bad = {
            "not-gzip": dict(good, **{pre_key: b"plain"}),
            "inflation-bomb": dict(good, **{pre_key: bomb}),
            "other-category": dict(good, **{pre_key: trail_gz([
                data_record("OpenControlChannel", "2026-12-17T11:42:00Z", "x-1", category="Management")])}),
            "foreign-source": dict(good, **{pre_key: trail_gz([
                data_record("OpenControlChannel", "2026-12-17T11:42:00Z", "x-2",
                            source="s3.amazonaws.com")])}),
            "conflicting-duplicate": dict(good, **{pre_key: trail_gz([
                data_record("OpenControlChannel", "2026-12-17T11:42:00Z", "dup-1"),
                dict(data_record("OpenControlChannel", "2026-12-17T11:42:00Z", "dup-1"),
                     eventName="CreateControlChannel")])}),
            "extra-document-key": dict(good, **{pre_key: gzip.compress(
                json.dumps({"Records": [], "Other": 1}).encode())}),
            "duplicate-json-key": dict(good, **{pre_key: gzip.compress(
                b'{"Records":[],"Records":[]}')}),
            "unexpected-key-shape": dict(good, **{f"AWSLogs/{ACCOUNT}/CloudTrail/{REGION}/2026/12/17/x.gz": b"x"}),
        }
        for name, objects in bad.items():
            with self.subTest(name=name):
                _col, proof, result = run(objects)
                self.assertEqual(proof.verdict, "FAIL", proof.reason)
                self.assertNotEqual(result["verdict"], "PASS")
        # An identical redelivery is one event, not a conflict.
        redelivered = dict(good, **{pre_key: trail_gz([
            data_record("CreateControlChannel", "2026-12-17T11:31:00Z", "dp-1"),
            data_record("CreateControlChannel", "2026-12-17T11:31:00Z", "dp-1"),
            data_record("RequestManagedInstanceRoleToken", "2026-12-17T11:41:05Z", "dp-2")])})
        self.assertEqual(run(redelivered)[2]["verdict"], "PASS")
        # Collected evidence cannot be swapped after collection.
        col = collector(FullTransport())
        proof = col.prove_instrument()
        first, second = col.collect(), col.collect()
        forged_pages = (a12.Page(trail_gz([]), second.data.pages[0].chain_sha256),
                        *second.data.pages[1:]) if second.data.pages else ()
        forged = replace_export(second, a12.DataSource(
            forged_pages, second.data.keys, True, second.data.fingerprint,
            second.data.counts, second.data.seal)) if forged_pages else second
        self.assertEqual(col.compare(first, forged, proof)["reason"],
                         "unverified-export-provenance")
        no_data = replace_export(second, None)
        self.assertEqual(col.compare(first, no_data, proof)["reason"],
                         "unverified-export-provenance")

    def test_agent_stopped_requires_independent_evidence_for_the_whole_window(self):
        def mutate(index_filter, **host_or_service):
            doc = healthy_state()
            for row in doc["samples"]:
                if index_filter(row):
                    for key, value in host_or_service.items():
                        target = "service" if key in ("ping_status", "last_ping") else "host"
                        row[target][key] = value
            return doc

        def in_window(row):
            return T_MASK <= row["at"] <= T_CLOSE

        def late(row):
            return row["at"] >= "2026-12-17T12:16:30Z" and row["at"] <= T_CLOSE

        def at(stamp):
            return lambda row: row["at"] == stamp

        gap = healthy_state()
        gap["samples"] = [row for row in gap["samples"]
                          if not "2026-12-17T12:05:00Z" <= row["at"] <= "2026-12-17T12:07:00Z"]
        no_post = healthy_state()
        no_post["samples"] = [row for row in no_post["samples"] if row["at"] <= T_CLOSE]
        no_pre = healthy_state()
        no_pre["samples"] = [row for row in no_pre["samples"]
                             if row["at"] == "2026-12-17T11:31:00Z" or row["at"] >= T_MASK]
        late_start = healthy_state()
        late_start["samples"] = [row for row in late_start["samples"]
                                 if row["at"] != "2026-12-17T11:31:00Z"]
        gap_before_stop = healthy_state()
        gap_before_stop["samples"] = [row for row in gap_before_stop["samples"]
                                      if row["at"] != "2026-12-17T11:58:00Z"]
        regressed = healthy_state()
        regressed["samples"] = [dict(row) for row in regressed["samples"]]
        for row in regressed["samples"]:
            if row["at"] == "2026-12-17T11:55:00Z":
                row["host"] = dict(row["host"], local_heartbeats=8)
        cases = {
            "agent-running-in-window": [
                mutate(at("2026-12-17T12:08:00Z"), unit_active="active"),
                mutate(at("2026-12-17T12:08:00Z"), unit_enabled="enabled"),
                mutate(at("2026-12-17T12:08:00Z"), processes=1),
                mutate(at("2026-12-17T12:08:00Z"), ssm_connections=1)],
            "agent-local-activity-in-window": [
                mutate(at("2026-12-17T12:08:00Z"), last_log="2026-12-17T12:07:59Z"),
                mutate(at("2026-12-17T12:08:00Z"), local_heartbeats=14)],
            "agent-service-heartbeat-in-window": [
                mutate(at("2026-12-17T12:08:00Z"), last_ping="2026-12-17T12:07:30Z")],
            "agent-service-still-online": [mutate(late, ping_status="Online")],
            "agent-state-gap-in-window": [gap],
            "agent-state-controls-missing": [no_post, no_pre],
            "agent-state-late-start": [late_start],
            "agent-state-gap-before-stop": [gap_before_stop],
            "agent-local-counter-regressed": [regressed],
            "agent-not-running-pre": [mutate(at("2026-12-17T11:55:00Z"), processes=0)],
            "agent-control-without-heartbeats-pre": [
                mutate(lambda row: row["at"] < T_STOP, last_ping="2026-12-17T11:39:45Z"),
                mutate(lambda row: row["at"] < T_STOP, last_ping="2026-12-17T11:20:00Z")],
            "agent-not-running-post": [mutate(at("2026-12-17T12:35:00Z"), ssm_connections=0)],
            "agent-control-without-heartbeats-post": [
                mutate(at("2026-12-17T12:35:00Z"), last_ping="2026-12-17T12:10:00Z")],
        }
        # The window with the agent stopped and CloudTrail silent is still not a
        # PASS if the independent state evidence is contradictory or incomplete.
        for reason, docs in cases.items():
            for index, doc in enumerate(docs):
                with self.subTest(reason=reason, index=index):
                    try:
                        evidence = state(doc)
                    except meter.MeterError:
                        self.fail("fixture should parse: " + reason)
                    _col, proof, result = verdict(FullTransport(), agent_state=evidence)
                    self.assertEqual((proof.verdict, proof.reason), ("FAIL", reason))
                    self.assertEqual(result["verdict"], "FAIL")
        missing = a12.Collector(FullTransport(), QL, SCOPE_I, INSTRUMENT)
        self.assertEqual(missing.prove_instrument().reason, "agent-state-evidence-missing")
        # Structure: bad shapes never become evidence.
        for doc in (dict(healthy_state(), schema="x"), healthy_state(node=PROD_NODE),
                    dict(healthy_state(), extra=1), healthy_state(rows=[])):
            with self.subTest(doc=doc.get("schema")), self.assertRaises(meter.MeterError):
                state(doc)

    def test_window_of_900_seconds_or_less_is_never_enough(self):
        short = a12.Query(ACCOUNT, REGION, T_MASK, "2026-12-17T12:15:00Z", 50)
        scope = a12.Scope.parse(json.dumps({
            "schema": "bakata-a12-scope-v1", "sandbox_node": NODE,
            "agent_roles": [AGENT, SSM_ROLE], "excluded_nodes": {}}).encode(), short)
        instrument = a12.Instrument.parse(json.dumps({
            "schema": "bakata-a12-instrument-v1", "trail_name": "bakata-sbx-c8-ssm-trail",
            "trail_bucket": "bakata-sbx-c8-ssm-trail", "trail_prefix": "",
            "t_open": T_OPEN, "t_stop": T_STOP, "t_restore": T_RESTORE,
            "t_count": T_COUNT}).encode(), short)
        evidence = a12.AgentState.parse(json.dumps(healthy_state()).encode(), scope)
        col = a12.Collector(FullTransport(), short, scope, instrument, evidence)
        proof = col.prove_instrument()
        self.assertEqual((proof.verdict, proof.reason), ("FAIL", "window-not-longer-than-900s"))

    def test_instrument_marks_and_trail_bucket_are_bound_to_the_sandbox(self):
        base = dict(INSTRUMENT_DOC)
        for name, change in (
                ("prod-bucket", {"trail_bucket": "bakata-control-storage-packagebucket-e2v3ayi3y7c3"}),
                ("open-after-mask", {"t_open": "2026-12-17T12:00:00.5Z"}),
                ("stop-before-open", {"t_stop": "2026-12-17T11:29:00Z"}),
                ("stop-after-mask", {"t_stop": "2026-12-17T12:00:01Z"}),
                ("stop-too-long-before-mask", {"t_stop": "2026-12-17T11:54:59Z"}),
                ("restore-before-close", {"t_restore": "2026-12-17T12:10:00Z"}),
                ("count-before-restore", {"t_count": "2026-12-17T12:20:00Z"}),
                ("bad-prefix", {"trail_prefix": "../x"}), ("bad-name", {"trail_name": "a b"}),
                ("extra", {"x": 1})):
            with self.subTest(name=name), self.assertRaises(meter.MeterError):
                a12.Instrument.parse(json.dumps(dict(base, **change)).encode(), QL)

    def test_cli_adapter_for_coverage_is_read_only_json_and_uses_s3_endpoint(self):
        from types import SimpleNamespace
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            if argv[2] == "get-object":
                Path(argv[-1]).write_bytes(b"object-bytes")
            return _rc(b'{"ok":1}')

        adapter = a12.CliTransport("aws-fixture", __import__("tempfile").mkdtemp(),
                                   SimpleNamespace(access_key="k", secret_key="s", token=None),
                                   runner=runner)
        adapter.get_trail(QL, "t-name")
        adapter.get_event_selectors(QL, "t-name")
        adapter.get_trail_status(QL, "t-name")
        adapter.fetch_named(QL, "UpdateInstanceInformation", "tok")
        adapter.fetch_trail_events(QL, None)
        adapter.describe_node(QL, NODE)
        adapter.list_trail_objects(QL, "bakata-sbx-b", "AWSLogs/", "ct")
        got = adapter.get_trail_object(QL, "bakata-sbx-b", "AWSLogs/k.json.gz")
        self.assertEqual(got.stdout, b"object-bytes")
        verbs = [(argv[1], argv[2]) for argv in calls]
        self.assertEqual(verbs, [
            ("cloudtrail", "get-trail"), ("cloudtrail", "get-event-selectors"),
            ("cloudtrail", "get-trail-status"), ("cloudtrail", "lookup-events"),
            ("cloudtrail", "lookup-events"), ("ssm", "describe-instance-information"),
            ("s3api", "list-objects-v2"), ("s3api", "get-object")])
        for argv in calls:
            self.assertTrue(argv[2].startswith(("get-", "list-", "lookup-", "describe-")))
            self.assertNotRegex(argv[2], r"^(put|create|delete|start|stop|update|attach)")
            self.assertIn("https://s3." if argv[1] == "s3api" else f"https://{argv[1]}.",
                          argv[argv.index("--endpoint-url") + 1])
        named = json.loads(calls[3][calls[3].index("--cli-input-json") + 1])
        self.assertEqual(named["LookupAttributes"], [
            {"AttributeKey": "EventName", "AttributeValue": "UpdateInstanceInformation"}])
        with self.assertRaises(meter.MeterError):
            QL.named_parameters("SendCommand", None)
        trail = json.loads(calls[4][calls[4].index("--cli-input-json") + 1])
        self.assertEqual(trail["LookupAttributes"], [
            {"AttributeKey": "EventSource", "AttributeValue": "cloudtrail.amazonaws.com"}])


def replace_export(export, data):
    return replace(export, data=data)


class ReviewFixTests(unittest.TestCase):
    """Second independent review of 63f72969 (NO-GO): one reproduction per finding."""

    @staticmethod
    def proof(transport, **kwargs):
        return collector(transport, **kwargs).prove_instrument()

    # --- P1-1: CloudTrail latency race --------------------------------------
    def test_delivery_older_than_t_count_or_absent_is_not_a_pass(self):
        base = FullTransport().status
        cases = (
            ("stale", dict(base, LatestDeliveryTime="2026-12-17T12:46:00+00:00"),
             "trail-delivery-stale"),
            ("one-microsecond-short", dict(base, LatestDeliveryTime="2026-12-17T12:49:59.999999+00:00"),
             "trail-delivery-stale"),
            ("absent", {k: v for k, v in base.items() if k != "LatestDeliveryTime"},
             "trail-delivery-unproven"),
            ("null", dict(base, LatestDeliveryTime=None), "trail-delivery-unproven"))
        for name, status, reason in cases:
            with self.subTest(name=name):
                _col, proof, result = verdict(FullTransport(status=status))
                self.assertEqual((proof.verdict, proof.reason), ("FAIL", reason))
                self.assertEqual((result["verdict"], result["reason"]),
                                 ("FAIL", "audit-coverage-unproven"))
        # Delivered exactly at T_COUNT is enough.
        exact = self.proof(FullTransport(status=dict(base, LatestDeliveryTime=T_COUNT)))
        self.assertEqual(exact.verdict, "PASS", exact.reason)

    def test_t_count_must_trail_t_close_by_900_seconds(self):
        def parse(**marks):
            return a12.Instrument.parse(json.dumps(dict(INSTRUMENT_DOC, **marks)).encode(), QL)

        # Two minutes after T_CLOSE (as in the reviewer's reproduction).
        with self.assertRaises(meter.MeterError) as caught:
            parse(t_restore="2026-12-17T12:21:00Z", t_count="2026-12-17T12:22:00Z")
        self.assertEqual(str(caught.exception), "count-before-delivery-margin")
        with self.assertRaises(meter.MeterError) as caught:
            parse(t_count="2026-12-17T12:34:59.999999Z", t_restore="2026-12-17T12:30:00Z")
        self.assertEqual(str(caught.exception), "count-before-delivery-margin")
        self.assertEqual(parse(t_count="2026-12-17T12:35:00Z").t_count, "2026-12-17T12:35:00Z")

    # --- P2-2: sampling starts at M-1; stop transition ----------------------
    def test_sampling_from_m1_through_the_stop_transition_is_valid(self):
        proof = self.proof(FullTransport())
        self.assertEqual(proof.verdict, "PASS", proof.reason)
        report = proof.report["agent_state"]
        self.assertEqual((report["pre"], report["transition"], report["window"]), (4, 1, 21))
        # The transition ends at T_MASK: a sample from T_MASK on is the window.
        doc = healthy_state()
        for row in doc["samples"]:
            if row["at"] == T_MASK:
                row["host"]["unit_active"] = "deactivating"
        self.assertEqual(self.proof(FullTransport(), agent_state=state(doc)).reason,
                         "agent-running-in-window")

    # --- P2-3: evidence is not self-declared only ---------------------------
    def test_raw_output_hashes_are_required_valid_and_unique(self):
        def with_host(change):
            doc = healthy_state()
            doc["samples"][0]["host"] = change(dict(doc["samples"][0]["host"]))
            return doc

        def dropped(host):
            del host["raw_sha256"]
            return host

        digest = healthy_state()["samples"][1]["service"]["raw_sha256"]
        cases = (
            ("missing", with_host(dropped), "invalid-agent-state-sample"),
            ("not-hex", with_host(lambda h: dict(h, raw_sha256="x" * 64)),
             "invalid-agent-state-raw-hash"),
            ("short", with_host(lambda h: dict(h, raw_sha256="ab" * 31)),
             "invalid-agent-state-raw-hash"),
            ("uppercase", with_host(lambda h: dict(h, raw_sha256="AB" * 32)),
             "invalid-agent-state-raw-hash"),
            ("repeated", with_host(lambda h: dict(h, raw_sha256=digest)),
             "agent-state-raw-hash-repeated"))
        for name, doc, reason in cases:
            with self.subTest(name=name), self.assertRaises(meter.MeterError) as caught:
                state(doc)
            self.assertEqual(str(caught.exception), reason)

    def test_own_service_side_read_must_agree_with_the_evidence(self):
        def read(**changes):
            row = {"InstanceId": NODE, "ResourceType": "ManagedInstance", "PingStatus": "Online",
                   "IamRole": SSM_ROLE_NAME, "LastPingDateTime": "2026-12-17T12:37:00+00:00"}
            row.update(changes)
            return {"InstanceInformationList": [row]}

        cases = (
            ("offline-after-restore", read(PingStatus="ConnectionLost"),
             "agent-service-read-contradicts-evidence"),
            ("no-ping-since-restore", read(LastPingDateTime="2026-12-17T12:25:00+00:00"),
             "agent-service-read-contradicts-evidence"),
            ("older-than-claimed", read(LastPingDateTime="2026-12-17T12:34:00+00:00"),
             "agent-service-read-contradicts-evidence"),
            ("other-node", read(InstanceId=PROD_NODE), "service-read-mismatch"),
            ("not-managed-instance", read(ResourceType="EC2Instance"), "service-read-mismatch"),
            ("unknown-ping-status", read(PingStatus="Maybe"), "service-read-mismatch"),
            ("absent", {"InstanceInformationList": []}, "service-read-mismatch"),
            ("two-rows", {"InstanceInformationList": read()["InstanceInformationList"] * 2},
             "service-read-mismatch"))
        for name, document, reason in cases:
            with self.subTest(name=name):
                _col, proof, result = verdict(FullTransport(service_read=document))
                self.assertEqual((proof.verdict, proof.reason), ("FAIL", reason))
                self.assertEqual(result["verdict"], "FAIL")
        with self.assertRaises(meter.MeterError) as caught:
            state().validate(QL, INSTRUMENT)
        self.assertEqual(str(caught.exception), "agent-service-read-missing")
        # The independent read is part of the sealed proof report.
        passed = self.proof(FullTransport())
        self.assertEqual(passed.report["agent_state"]["service_read_last_ping"],
                         "2026-12-17T12:37:00.500000Z")

    # --- P2-4: coverage held for the whole [T_OPEN, T_COUNT] ----------------
    def test_trail_mutated_inside_open_to_count_fails_despite_a_healthy_final_read(self):
        for name in ("StopLogging", "StartLogging", "UpdateTrail", "PutEventSelectors",
                     "DeleteTrail"):
            with self.subTest(name=name):
                row = event(source="cloudtrail.amazonaws.com", name=name, node=None,
                            event_id="ct-" + name, time="2026-12-17T12:10:00Z",
                            actor=role_identity())
                transport = FullTransport(trail_events=[row])
                _col, proof, result = verdict(transport)
                self.assertEqual((proof.verdict, proof.reason),
                                 ("FAIL", "trail-changed-in-window"))
                self.assertEqual(result["reason"], "audit-coverage-unproven")
                self.assertIn(("trail-events", T_OPEN, T_COUNT), transport.calls)
        read_only = event(source="cloudtrail.amazonaws.com", name="GetTrailStatus", node=None,
                          readonly="true", event_id="ct-read", time="2026-12-17T12:10:00Z",
                          actor=role_identity())
        proof = self.proof(FullTransport(trail_events=[read_only]))
        self.assertEqual((proof.verdict, proof.report["trail_changes"]), ("PASS", {
            "events": 1, "mutations": 0}))

    # --- P3-6: exclusion tied to the expected PROD role ---------------------
    def test_exclusion_needs_the_expected_prod_role_and_session(self):
        for name, knobs in (
                ("human-role-with-prod-session-name", dict(role="Human", session=PROD_NODE)),
                ("same-role-name-in-another-account",
                 dict(role="BakataProdSSMRole", session=PROD_NODE, account=OTHER))):
            with self.subTest(name=name):
                beat = heartbeat("2026-12-17T12:05:00Z", "spoof-" + name, **knobs)
                result = verdict(FullTransport(mgmt_pages={a12.SOURCES[0]: [beat]}))[2]
                counts = result["exports"][1]["sources"][a12.SOURCES[0]]["counts"]
                self.assertEqual((result["verdict"], counts["excluded"], counts["unresolved"]),
                                 ("FAIL", 0, 1))
        # Without any excluded role the heartbeat link never excludes.
        bare = a12.Scope.parse(json.dumps({
            "schema": "bakata-a12-scope-v1", "sandbox_node": NODE, "agent_roles": [AGENT],
            "excluded_nodes": {PROD_NODE: "approved-ticket/x"}}).encode(), QL)
        beat = heartbeat("2026-12-17T12:05:00Z", "bare", role="BakataProdSSMRole",
                         session=PROD_NODE)
        self.assertEqual(bare.classify(beat, json.loads(beat["CloudTrailEvent"]))[0],
                         "unresolved")
        self.assertEqual(SCOPE_I.classify(beat, json.loads(beat["CloudTrailEvent"]))[0],
                         "excluded")

    def test_excluded_roles_are_validated(self):
        def parse(roles, agents=(AGENT,)):
            return a12.Scope.parse(json.dumps({
                "schema": "bakata-a12-scope-v1", "sandbox_node": NODE, "agent_roles": list(agents),
                "excluded_nodes": {}, "excluded_roles": roles}).encode(), QL)

        self.assertEqual(parse([PROD_ROLE]).excluded_roles, (PROD_ROLE,))
        for name, roles, agents in (
                ("overlaps-agent-roles", [AGENT], (AGENT,)),
                ("duplicate", [PROD_ROLE, PROD_ROLE], (AGENT,)),
                ("other-account", [f"arn:aws:iam::{OTHER}:role/BakataProdSSMRole"], (AGENT,)),
                ("not-a-role", [f"arn:aws:iam::{ACCOUNT}:user/BakataProd"], (AGENT,)),
                ("not-a-list", PROD_ROLE, (AGENT,)), ("not-an-arn", ["BakataProdSSMRole"], (AGENT,))):
            with self.subTest(name=name), self.assertRaises(meter.MeterError):
                parse(roles, agents)


# ---------------------------------------------------------------------------
# fix/a12-scope-exemptions: own read-only calls, role-token events with
# ``userIdentity.type = Unknown``, first-restart control and selector settling.
# Real shapes come from the 2026-12-19 L4 calibration (sanitised, offline).
# ---------------------------------------------------------------------------
OWN = a12.Caller(ACCOUNT, CALLER["Arn"], CALLER["UserId"])


def describe_read(time, event_id, *, role="Auditor", session="review-session", account=ACCOUNT,
                  node=NODE, read_only=True, name="DescribeInstanceInformation", params=None):
    actor = agent_actor(role, session, account)
    if params is None:
        params = ({"instanceInformationFilterList": [{"key": "InstanceIds", "valueSet": [node]}]}
                  if node else {})
    inner = dict(eventVersion="1.08", eventID=event_id, eventTime=time, eventSource=a12.SOURCES[0],
                 eventName=name, awsRegion=REGION, userIdentity=actor,
                 recipientAccountId=ACCOUNT, readOnly=read_only, eventType="AwsApiCall",
                 managementEvent=True, eventCategory="Management", requestParameters=params)
    return dict(EventId=event_id, EventTime=time, EventSource=a12.SOURCES[0], EventName=name,
                ReadOnly="true" if read_only else "false", AccessKeyId=KEY, Username=session,
                CloudTrailEvent=json.dumps(inner))


def unknown_token(time, event_id, **changes):
    record = {"eventVersion": "1.11", "userIdentity": {"accountId": ACCOUNT, "type": "Unknown"},
              "eventTime": time, "eventSource": a12.SOURCES[0],
              "eventName": "RequestManagedInstanceRoleToken", "awsRegion": REGION,
              "eventID": event_id, "readOnly": True,
              "requestParameters": {"fingerprint": "9b155b8d-f2bb-45bc-b670-2ecfd481ca62"},
              "resources": [{"ARN": NODE_ARN, "accountId": ACCOUNT, "type": "AWS::SSM::ManagedNode"}],
              "eventType": "AwsApiCall", "managementEvent": False,
              "recipientAccountId": ACCOUNT, "eventCategory": "Data"}
    record.update(changes)
    return record


def classify(row, caller=OWN, scope=SCOPE_I):
    return scope.classify(row, json.loads(row["CloudTrailEvent"]), caller)


class OwnReadExemptionTests(unittest.TestCase):
    """The collector's own read-only calls are not activity of the node (item 1)."""

    def test_own_read_does_not_break_a12_6_and_is_reported_as_exempt(self):
        rows = [describe_read("2026-12-17T12:05:00Z", "own-1"),
                describe_read("2026-12-17T12:06:00Z", "own-2", node=None)]
        _col, proof, result = verdict(FullTransport(mgmt_pages={a12.SOURCES[0]: rows}))
        self.assertEqual(proof.verdict, "PASS", proof.reason)
        self.assertEqual((result["verdict"], result["stable"]), ("PASS", True), result)
        source = result["exports"][1]["sources"][a12.SOURCES[0]]
        self.assertEqual(source["counts"], dict(total=2, exempt=2, attributable=0,
                                                unresolved=0, excluded=0))
        # Never silent: each exempt event is listed with its reason.
        self.assertEqual([c[1:] for c in source["classifications"]],
                         [("exempt", (("collector-read", "DescribeInstanceInformation"),))] * 2)

    def test_reads_of_other_identities_are_still_classified(self):
        for name, row, category in (
                ("other-role-names-sandbox", describe_read(
                    "2026-12-17T12:05:00Z", "x-1", role="Other", session="alice"), "attributable"),
                ("other-role-unfiltered", describe_read(
                    "2026-12-17T12:05:00Z", "x-2", role="Other", session="alice", node=None),
                 "unresolved"),
                ("same-role-other-account", describe_read(
                    "2026-12-17T12:05:00Z", "x-3", account=OTHER), "attributable")):
            with self.subTest(name=name):
                result = verdict(FullTransport(mgmt_pages={a12.SOURCES[0]: [row]}))[2]
                counts = result["exports"][1]["sources"][a12.SOURCES[0]]["counts"]
                self.assertEqual((result["verdict"], counts[category], counts["exempt"]),
                                 ("FAIL", 1, 0))

    def test_exemption_is_closed_read_only_and_bound_to_the_exact_identity(self):
        when = "2026-12-17T12:05:00Z"
        exempt = ("exempt", (("collector-read", "DescribeInstanceInformation"),))
        self.assertEqual(classify(describe_read(when, "e-1")), exempt)
        self.assertEqual(classify(describe_read(when, "e-2", node=None)), exempt)
        # No caller (legacy callers/tests): never exempt.
        row = describe_read(when, "e-3")
        self.assertEqual(SCOPE_I.classify(row, json.loads(row["CloudTrailEvent"]))[0], "attributable")
        # Not read-only, or not in the closed list: classified as before.
        self.assertEqual(classify(describe_read(when, "e-4", read_only=False))[0], "attributable")
        self.assertEqual(classify(describe_read(when, "e-5", name="GetServiceSetting",
                                                node=None))[0], "unresolved")
        self.assertEqual(classify(describe_read(when, "e-6", name="SendCommand"))[0], "attributable")
        # Reads naming a PROD/other node stay classified (S-1 is not a "read").
        self.assertEqual(classify(describe_read(when, "e-7", node=PROD_NODE))[0], "unresolved")
        two = describe_read(when, "e-8", params={"instanceInformationFilterList": [
            {"key": "InstanceIds", "valueSet": [NODE, PROD_NODE]}]})
        # Naming the sandbox and PROD together is not exempt (it is attributable: names the sandbox).
        self.assertEqual(classify(two)[0], "attributable")
        # Same ARN but another principal id, or a different session: not the collector.
        forged = describe_read(when, "e-9")
        inner = json.loads(forged["CloudTrailEvent"])
        inner["userIdentity"]["principalId"] = "AROAFFFFFFFFFFFFFFFFF:review-session"
        self.assertEqual(SCOPE_I.classify(forged, inner, OWN)[0], "attributable")
        self.assertEqual(classify(describe_read(when, "e-10", session="other-session"))[0],
                         "attributable")
        # The PROD agent role is never "the collector".
        prod = a12.Caller(ACCOUNT, f"arn:aws:sts::{ACCOUNT}:assumed-role/BakataProdSSMRole/review",
                          ROLE + ":review")
        self.assertEqual(classify(describe_read(when, "e-11", role="BakataProdSSMRole",
                                                session="review", node=None), caller=prod)[0],
                         "unresolved")
        # The sandbox agent role keeps being attributable, whatever the caller.
        agent_read = describe_read(when, "e-12", role=SSM_ROLE_NAME, session=NODE)
        caller_agent = a12.Caller(ACCOUNT, json.loads(agent_read["CloudTrailEvent"])[
            "userIdentity"]["arn"], ROLE + ":" + NODE)
        self.assertEqual(classify(agent_read, caller=caller_agent)[0], "attributable")

    def test_own_reads_between_two_exports_do_not_make_them_unstable(self):
        rows = [describe_read("2026-12-17T12:05:00Z", "own-1")]
        transport = FullTransport(mgmt_pages={a12.SOURCES[0]: rows})
        col = collector(transport)
        proof = col.prove_instrument()
        first, second = col.collect(), col.collect()
        self.assertEqual(col.compare(first, second, proof)["verdict"], "PASS")


class UnknownIdentityTests(unittest.TestCase):
    """``RequestManagedInstanceRoleToken`` carries ``userIdentity.type = Unknown`` (item 2)."""

    def objects(self, pre_token=None, post_token=None):
        return {
            trail_key("20261217T1145Z"): trail_gz([
                data_record("CreateControlChannel", "2026-12-17T11:31:00Z", "dp-1"),
                pre_token or unknown_token("2026-12-17T11:41:05Z", "dp-2")]),
            trail_key("20261217T1235Z", "e5f6a7b8"): trail_gz([
                data_record("OpenControlChannel", "2026-12-17T12:31:00Z", "dq-1"),
                post_token or unknown_token("2026-12-17T12:31:05Z", "dq-2")])}

    def test_unknown_token_is_attributed_by_the_sandbox_node_arn(self):
        _col, proof, result = verdict(FullTransport(objects=self.objects()))
        self.assertEqual(proof.verdict, "PASS", proof.reason)
        self.assertEqual(result["verdict"], "PASS", result)
        for label in ("pre", "post"):
            self.assertEqual(proof.report["data_events"][label],
                             {"control-channel": 1, "role-token": 1})
        row = unknown_token("2026-12-17T12:05:00Z", "u-1")
        self.assertEqual(SCOPE_I.classify({"Resources": []}, row, OWN), ("attributable", ()))

    def test_unknown_token_inside_the_window_is_a_failure_not_noise(self):
        transport = FullTransport()
        transport.objects[trail_key("20261217T1210Z", "c9d0e1f2")] = trail_gz([
            unknown_token("2026-12-17T12:10:00Z", "dw-1")])
        _col, proof, result = verdict(transport)
        self.assertEqual(proof.verdict, "PASS")
        counts = result["exports"][1]["data_events"]["counts"]
        self.assertEqual((result["verdict"], counts["attributable"]), ("FAIL", 1))

    def test_other_nodes_are_excluded_or_unresolved_never_attributed(self):
        prod = unknown_token("2026-12-17T12:05:00Z", "u-2", resources=[{
            "ARN": PROD_NODE_ARN_FOR_TESTS, "accountId": ACCOUNT, "type": "AWS::SSM::ManagedNode"}])
        self.assertEqual(SCOPE_I.classify({"Resources": []}, prod, OWN),
                         ("excluded", ((PROD_NODE, "approved-ticket/prod-node-background-heartbeat"),)))
        other = unknown_token("2026-12-17T12:05:00Z", "u-3", resources=[{
            "ARN": f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/mi-0aaaaaaaaaaaaaaaa",
            "accountId": ACCOUNT, "type": "AWS::SSM::ManagedNode"}])
        self.assertEqual(SCOPE_I.classify({"Resources": []}, other, OWN), ("unresolved", ()))
        # An excluded-node token event in the window is S-1, not background noise.
        transport = FullTransport()
        transport.objects[trail_key("20261217T1210Z", "c9d0e1f2")] = trail_gz([
            dict(prod, eventTime="2026-12-17T12:10:00Z")])
        result = verdict(transport)[2]
        self.assertEqual((result["verdict"], result["reason"]),
                         ("FAIL", "prod-node-activity-in-window"))

    def test_unattributable_unknown_events_fail_with_a_precise_reason(self):
        node_resource = {"ARN": NODE_ARN, "accountId": ACCOUNT, "type": "AWS::SSM::ManagedNode"}
        cases = (
            ("unexpected-event", dict(eventName="OpenControlChannel"),
             "unknown-identity-unexpected-event"),
            ("unexpected-source", dict(eventSource="ssmmessages.amazonaws.com"),
             "unknown-identity-unexpected-event"),
            ("extra-identity-field", dict(userIdentity={
                "accountId": ACCOUNT, "type": "Unknown", "arn": f"arn:aws:iam::{ACCOUNT}:root"}),
             "unknown-identity-unexpected-fields"),
            ("account-mismatch", dict(userIdentity={"accountId": OTHER, "type": "Unknown"}),
             "unknown-identity-account-mismatch"),
            ("no-resources", dict(resources=[]), "unknown-identity-no-node-evidence"),
            ("no-resources-key", None, "unknown-identity-no-node-evidence"),
            ("two-nodes", dict(resources=[node_resource, dict(node_resource, ARN=PROD_NODE_ARN_FOR_TESTS)]),
             "unknown-identity-no-node-evidence"),
            ("wrong-resource-type", dict(resources=[dict(node_resource, type="AWS::SSMMessages::ControlChannel")]),
             "unknown-identity-no-node-evidence"),
            ("other-region", dict(resources=[dict(node_resource, ARN=NODE_ARN.replace(REGION, "us-west-2"))]),
             "unknown-identity-no-node-evidence"),
            ("not-a-node-arn", dict(resources=[dict(node_resource, ARN=f"arn:aws:ssm:{REGION}:{ACCOUNT}:document/x")]),
             "unknown-identity-no-node-evidence"))
        for name, changes, reason in cases:
            row = unknown_token("2026-12-17T12:05:00Z", "bad-" + name, **(changes or {}))
            if changes is None:
                del row["resources"]
            with self.subTest(name=name):
                with self.assertRaises(meter.MeterError) as caught:
                    SCOPE_I.classify({"Resources": []}, row, OWN)
                self.assertEqual(str(caught.exception), reason)
                # In the trail the same record aborts the proof with that reason (never skipped).
                bad = self.objects(pre_token=dict(row, eventTime="2026-12-17T11:41:05Z"))
                _col, proof, result = verdict(FullTransport(objects=bad))
                self.assertEqual((proof.verdict, proof.reason), ("FAIL", reason))
                self.assertNotEqual(result["verdict"], "PASS")

    def test_node_registered_with_another_role_cannot_be_attributed(self):
        for knobs in ({"IamRole": "OtherRole"}, {"IamRole": None}, {}):
            row = {"InstanceId": NODE, "ResourceType": "ManagedInstance", "PingStatus": "Online",
                   "LastPingDateTime": "2026-12-17T12:37:00.500000+00:00", **knobs}
            if knobs == {}:
                pass
            with self.subTest(knobs=knobs):
                _col, proof, _result = verdict(FullTransport(
                    service_read={"InstanceInformationList": [row]}))
                self.assertEqual((proof.verdict, proof.reason),
                                 ("FAIL", "service-read-role-mismatch"))

    def test_channel_events_arrive_with_the_ssm_event_source(self):
        # Observed in the real trail: control-channel data events carry
        # eventSource=ssm.amazonaws.com (the resource type is ssmmessages).
        self.assertIn("ssm.amazonaws.com", a12.DATA_SOURCES)
        self.assertIn("ssmmessages.amazonaws.com", a12.DATA_SOURCES)
        channel = data_record("OpenControlChannel", "2026-12-17T12:31:00Z", "dq-1")
        channel["userIdentity"]["inScopeOf"] = {
            "credentialsIssuedTo": NODE_ARN, "issuerType": "AWS::SSM::ManagedInstance"}
        self.assertEqual(channel["eventSource"], "ssm.amazonaws.com")
        self.assertEqual(SCOPE_I.classify({"Resources": []}, channel, OWN)[0], "attributable")
        both = FullTransport().objects
        both[trail_key("20261217T1235Z", "e5f6a7b8")] = trail_gz([
            channel, data_record("OpenControlChannel", "2026-12-17T12:32:00Z", "dq-3",
                                 source="ssmmessages.amazonaws.com"),
            data_record("RequestManagedInstanceRoleToken", "2026-12-17T12:31:05Z", "dq-2")])
        self.assertEqual(verdict(FullTransport(objects=both))[1].verdict, "PASS")


PROD_NODE_ARN_FOR_TESTS = f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/{PROD_NODE}"


class SelectorSettlingAndFirstRestartTests(unittest.TestCase):
    """Positive control: settled selectors and data events of the FIRST restart (item 3)."""

    def proof(self, **knobs):
        return collector(FullTransport(**knobs)).prove_instrument()

    def test_first_restart_must_show_channel_events_right_after_t_open(self):
        def pre(channel_time):
            return {trail_key("20261217T1145Z"): trail_gz([
                data_record("CreateControlChannel", channel_time, "dp-1"),
                data_record("RequestManagedInstanceRoleToken", "2026-12-17T11:41:05Z", "dp-2")]),
                trail_key("20261217T1235Z", "e5f6a7b8"): trail_gz([
                    data_record("OpenControlChannel", "2026-12-17T12:31:00Z", "dq-1"),
                    data_record("RequestManagedInstanceRoleToken", "2026-12-17T12:31:05Z", "dq-2")])}

        ok = self.proof(objects=pre("2026-12-17T11:35:00Z"))
        self.assertEqual(ok.verdict, "PASS", ok.reason)
        self.assertEqual(ok.report["data_events"]["first_restart"], {"control-channel": 1})
        # A channel event only later in the pre window (the first restart left no trace, a
        # later one did): both families are present in the window, yet the instrument is blind.
        late = self.proof(objects=pre("2026-12-17T11:35:01Z"))
        self.assertEqual((late.verdict, late.reason), ("FAIL", "instrument-blind-first-restart"))
        self.assertEqual(late.report["data_events"]["pre"], {"control-channel": 1, "role-token": 1})

    def test_selectors_must_have_settled_before_t_open(self):
        base = FullTransport().status
        for name, start, verdict_, reason in (
                ("exactly-600s", "2026-12-17T11:20:00+00:00", "PASS", None),
                ("599s", "2026-12-17T11:20:01+00:00", "FAIL", "selectors-not-settled-before-t-open"),
                ("one-minute", "2026-12-17T11:29:00+00:00", "FAIL", "selectors-not-settled-before-t-open"),
                ("after-t-open", "2026-12-17T11:45:00+00:00", "FAIL", "trail-started-late")):
            with self.subTest(name=name):
                proof = self.proof(status=dict(base, StartLoggingTime=start))
                self.assertEqual((proof.verdict, proof.reason if reason else None),
                                 (verdict_, reason))

    def test_a_selector_change_inside_the_settling_period_is_not_settled(self):
        change = event(source="cloudtrail.amazonaws.com", name="PutEventSelectors", node=None,
                       event_id="ct-put", time="2026-12-17T11:25:00Z", actor=role_identity())
        proof = self.proof(trail_events=[change])
        self.assertEqual((proof.verdict, proof.reason),
                         ("FAIL", "selectors-not-settled-before-t-open"))
        # Outside the period (before it) or read-only: fine.
        old = dict(change, EventTime="2026-12-17T11:19:59Z")
        inner = json.loads(old["CloudTrailEvent"])
        inner["eventTime"] = "2026-12-17T11:19:59Z"
        old["CloudTrailEvent"] = json.dumps(inner)
        self.assertEqual(self.proof(trail_events=[old]).verdict, "PASS")
        read = event(source="cloudtrail.amazonaws.com", name="GetEventSelectors", node=None,
                     readonly="true", event_id="ct-get", time="2026-12-17T11:25:00Z",
                     actor=role_identity())
        self.assertEqual(self.proof(trail_events=[read]).verdict, "PASS")


class _Clock:
    def __init__(self, now):
        self.now, self.slept = meter.exact_stamp(now), []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += __import__("datetime").timedelta(seconds=seconds)


class AwaitSelectorActivationTests(unittest.TestCase):
    def transport(self, start, events=(), logging=True):
        outer = self

        class T:
            def __init__(self):
                self.trail_events = list(events)

            def get_trail_status(self, query, name):
                return _rc(_bytes({"IsLogging": logging, "StartLoggingTime": start}))

            def fetch_trail_events(self, query, token):
                lo, hi = meter.exact_stamp(query.start), meter.exact_stamp(query.end)
                return _rc(_bytes({"Events": [
                    row for row in self.trail_events if lo <= meter.exact_stamp(row["EventTime"]) <= hi]}))
        return T()

    def run_wait(self, start, now="2026-12-17T13:00:00Z", **kwargs):
        clock = _Clock(now)
        transport = kwargs.pop("transport", None) or self.transport(start, kwargs.pop("events", ()))
        result = a12.await_selector_activation(
            transport, QUERY, "bakata-sbx-c8-ssm-trail", clock=clock, sleep=clock.sleep, **kwargs)
        return result, clock

    def test_already_settled_returns_without_waiting(self):
        result, clock = self.run_wait("2026-12-17T12:40:00Z")
        self.assertEqual(clock.slept, [])
        self.assertEqual(result["selectors_active_since"], "2026-12-17T12:50:00.000000Z")

    def test_waits_with_bounded_exponential_backoff_until_active(self):
        result, clock = self.run_wait("2026-12-17T12:55:00Z")      # active at 13:05:00
        # 300 s to wait: 15, 30, 60, 120 (doubling, capped), then only what is left.
        self.assertEqual(clock.slept, [15, 30, 60, 120, 75.0])
        self.assertGreaterEqual(clock.now, meter.exact_stamp("2026-12-17T13:05:00Z"))
        self.assertEqual(result["selectors_active_since"], "2026-12-17T13:05:00.000000Z")
        self.assertLessEqual(max(clock.slept), 120)

    def test_a_change_while_waiting_restarts_the_count_and_the_wait_is_bounded(self):
        change = event(source="cloudtrail.amazonaws.com", name="PutEventSelectors", node=None,
                       event_id="ct-put", time="2026-12-17T12:59:00Z", actor=role_identity())
        # Active at 13:09:00 > the 300 s budget: fails at once, never sleeps blindly.
        clock = _Clock("2026-12-17T13:00:00Z")
        with self.assertRaises(meter.MeterError) as caught:
            a12.await_selector_activation(
                self.transport("2026-12-17T12:00:00Z", [change]), QUERY, "bakata-sbx-c8-ssm-trail",
                timeout_s=300, clock=clock, sleep=clock.sleep)
        self.assertEqual((str(caught.exception), clock.slept), ("selector-activation-timeout", []))
        # With enough budget it waits for the change plus the full period.
        result, clock = self.run_wait("2026-12-17T12:00:00Z", events=[change], timeout_s=900)
        self.assertEqual(result["selectors_active_since"], "2026-12-17T13:09:00.000000Z")
        self.assertGreaterEqual(clock.now, meter.exact_stamp("2026-12-17T13:09:00Z"))

    def test_not_logging_or_bad_parameters_fail_closed(self):
        clock = _Clock("2026-12-17T13:00:00Z")
        with self.assertRaises(meter.MeterError) as caught:
            a12.await_selector_activation(
                self.transport("2026-12-17T12:00:00Z", logging=False), QUERY, "t-name",
                clock=clock, sleep=clock.sleep)
        self.assertEqual(str(caught.exception), "trail-not-logging")
        for kwargs in ({"timeout_s": 0}, {"base_s": 0}, {"base_s": 200, "max_s": 100}):
            with self.assertRaises(meter.MeterError):
                a12.await_selector_activation(
                    self.transport("2026-12-17T12:00:00Z"), QUERY, "t-name",
                    clock=clock, sleep=clock.sleep, **kwargs)

    def test_main_reports_the_precise_reason_and_keeps_the_documented_cli(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = a12.main(["--account", "x", "--region", REGION, "--t-mask", T_MASK,
                             "--t-close", T_CLOSE, "--scope", "s", "--instrument", "i",
                             "--agent-state", "a"])
        self.assertEqual((code, json.loads(out.getvalue())), (
            1, {"reason": "invalid-query", "verdict": "FAIL"}))
        with self.assertRaises(SystemExit):
            a12.main(["await-selectors", "--help"])


class DossierSyncTests(unittest.TestCase):
    def test_dossier_documents_the_corrections(self):
        text = (Path(__file__).resolve().parents[1] / "docs/l4-test-ssm-dossier.md"
                ).read_text(encoding="utf-8")
        for token in ("ActivationId", "172.26.6.183", "ssm.amazonaws.com",
                      "exempt", "userIdentity.type", "Unknown", "SELECTOR_ACTIVATION_S",
                      "instrument-blind-first-restart", "await-selectors",
                      "onBehalfOf", "inScopeOf", "invalid-identity-on-behalf-of",
                      "invalid-identity-in-scope-of", "invalid-identity-unknown-field"):
            with self.subTest(token=token):
                self.assertIn(token, text)


# ---------------------------------------------------------------------------
# fix/a12-meter-identity: the operator is an IAM Identity Center (SSO) session.
# Its events carry ``userIdentity.onBehalfOf``; the node's channel events carry
# ``userIdentity.inScopeOf``. Real shapes (identifiers synthetic) live in
# test_bci_host_agent_ssm_meter_identity.
# ---------------------------------------------------------------------------
SSO_ROLE_NAME = "AWSReservedSSO_Operator_0123456789abcdef"
SSO_SESSION = "operator"
SSO_CALLER = {"Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/{SSO_ROLE_NAME}/{SSO_SESSION}",
              "Account": ACCOUNT, "UserId": ROLE + ":" + SSO_SESSION}


def sso_read(time, event_id, *, session=SSO_SESSION, on_behalf_of=True, node=NODE, **kwargs):
    """``describe_read`` by an Identity Center session (``onBehalfOf`` as CloudTrail records it)."""
    row = describe_read(time, event_id, role=SSO_ROLE_NAME, session=session, node=node, **kwargs)
    inner = json.loads(row["CloudTrailEvent"])
    if on_behalf_of is True:
        on_behalf_of = {"userId": "01234567-89ab-4cde-8f01-23456789abcd",
                        "identityStoreArn": f"arn:aws:identitystore::{ACCOUNT}:identitystore/d-0123456789",
                        "identityCenterInstanceArn": "arn:aws:sso:::instance/ssoins-0123456789abcdef"}
    if on_behalf_of is not False:
        inner["userIdentity"]["onBehalfOf"] = on_behalf_of
    return dict(row, CloudTrailEvent=json.dumps(inner))


class SsoTransport(FullTransport):
    def get_caller_identity(self, query):
        return _rc(_bytes(SSO_CALLER))


class OperatorSessionIdentityTests(unittest.TestCase):
    SSO_OWN = a12.Caller(ACCOUNT, SSO_CALLER["Arn"], SSO_CALLER["UserId"])

    def test_own_identity_center_reads_are_read_and_exempt_not_discarded(self):
        rows = [sso_read("2026-12-17T12:05:00Z", "sso-1"),
                sso_read("2026-12-17T12:06:00Z", "sso-2", node=None)]
        _col, proof, result = verdict(SsoTransport(mgmt_pages={a12.SOURCES[0]: rows}))
        self.assertEqual(proof.verdict, "PASS", proof.reason)
        self.assertEqual((result["verdict"], result["stable"]), ("PASS", True), result)
        source = result["exports"][1]["sources"][a12.SOURCES[0]]
        self.assertEqual(source["counts"], dict(total=2, exempt=2, attributable=0,
                                                unresolved=0, excluded=0))

    def test_other_identity_center_sessions_are_still_classified(self):
        for name, row, category in (
                ("other-user-names-sandbox", sso_read("2026-12-17T12:05:00Z", "o-1",
                                                      session="intruder"), "attributable"),
                ("other-user-unfiltered", sso_read("2026-12-17T12:05:00Z", "o-2",
                                                   session="intruder", node=None), "unresolved"),
                ("same-role-other-account", sso_read("2026-12-17T12:05:00Z", "o-3",
                                                     account=OTHER), "attributable"),
                ("own-session-not-read-only", sso_read("2026-12-17T12:05:00Z", "o-4",
                                                       read_only=False), "attributable"),
                ("own-session-mutation", sso_read("2026-12-17T12:05:00Z", "o-5",
                                                  name="SendCommand"), "attributable")):
            with self.subTest(name=name):
                result = verdict(SsoTransport(mgmt_pages={a12.SOURCES[0]: [row]}))[2]
                counts = result["exports"][1]["sources"][a12.SOURCES[0]]["counts"]
                self.assertEqual((result["verdict"], counts[category], counts["exempt"]),
                                 ("FAIL", 1, 0))
        # The exemption stays bound to the verified caller: the same row under another caller.
        row = sso_read("2026-12-17T12:05:00Z", "o-6")
        other = a12.Caller(ACCOUNT, f"arn:aws:sts::{ACCOUNT}:assumed-role/{SSO_ROLE_NAME}/someone",
                           ROLE + ":someone")
        self.assertEqual(classify(row, caller=other)[0], "attributable")
        self.assertEqual(classify(row, caller=self.SSO_OWN)[0], "exempt")

    def test_a_malformed_identity_member_aborts_with_its_reason_never_exempts(self):
        bad = {"userId": "operator", "identityStoreArn": "x", "identityCenterInstanceArn": "y"}
        for name, row, reason in (
                ("invalid-on-behalf-of", sso_read("2026-12-17T12:05:00Z", "b-1", on_behalf_of=bad),
                 "invalid-identity-on-behalf-of-user-id"),
                ("not-an-object", sso_read("2026-12-17T12:05:00Z", "b-2", on_behalf_of="x"),
                 "invalid-identity-on-behalf-of-shape")):
            with self.subTest(name=name):
                col = collector(SsoTransport(mgmt_pages={a12.SOURCES[0]: [row]}))
                with self.assertRaises(meter.MeterError) as caught:
                    col.collect()
                self.assertEqual(str(caught.exception), reason)
        # An unknown member is refused too, with its own reason.
        row = sso_read("2026-12-17T12:05:00Z", "b-3")
        inner = json.loads(row["CloudTrailEvent"])
        inner["userIdentity"]["unexpected"] = "x"
        row = dict(row, CloudTrailEvent=json.dumps(inner))
        with self.assertRaises(meter.MeterError) as caught:
            collector(SsoTransport(mgmt_pages={a12.SOURCES[0]: [row]})).collect()
        self.assertEqual(str(caught.exception), "invalid-identity-unknown-field")

    def test_await_selectors_reads_the_operators_own_sso_events_without_discarding_the_page(self):
        def operator_event(name, event_id, when, *, read_only=True, **changes):
            identity = sso_fixtures.sso_identity()
            if "on_behalf_of" in changes:
                identity["onBehalfOf"] = changes.pop("on_behalf_of")
            return sso_fixtures.native_row(
                identity, name=name, source="cloudtrail.amazonaws.com", event_id=event_id,
                when=when, read_only=read_only)
        reads = [operator_event("GetTrailStatus", f"aaaaaaaa-0000-4000-8000-00000000000{i}",
                                f"2026-12-17T12:5{i}:00Z") for i in range(5)]
        change = operator_event("PutEventSelectors", "bbbbbbbb-0000-4000-8000-000000000000",
                                "2026-12-17T12:59:00Z", read_only=False)
        waiter = AwaitSelectorActivationTests()
        # Only reads by the SSO operator: the page is kept, nothing to wait for.
        clock = _Clock("2026-12-17T13:00:00Z")
        result = a12.await_selector_activation(
            waiter.transport("2026-12-17T12:00:00Z", reads), QUERY, "bakata-sbx-c8-ssm-trail",
            clock=clock, sleep=clock.sleep)
        self.assertEqual((clock.slept, result["selectors_active_since"]),
                         ([], "2026-12-17T12:10:00.000000Z"))
        # A real mutation by the same SSO operator inside the lookback still restarts the count.
        clock = _Clock("2026-12-17T13:00:00Z")
        result = a12.await_selector_activation(
            waiter.transport("2026-12-17T12:00:00Z", reads + [change]), QUERY,
            "bakata-sbx-c8-ssm-trail", clock=clock, sleep=clock.sleep, timeout_s=900)
        self.assertEqual(result["selectors_active_since"], "2026-12-17T13:09:00.000000Z")
        # A malformed member aborts the wait with its precise reason.
        broken = operator_event("GetTrail", "cccccccc-0000-4000-8000-000000000000",
                                "2026-12-17T12:58:00Z", on_behalf_of={"userId": "x"})
        clock = _Clock("2026-12-17T13:00:00Z")
        with self.assertRaises(meter.MeterError) as caught:
            a12.await_selector_activation(
                waiter.transport("2026-12-17T12:00:00Z", [broken]), QUERY,
                "bakata-sbx-c8-ssm-trail", clock=clock, sleep=clock.sleep)
        self.assertEqual(str(caught.exception), "invalid-identity-on-behalf-of-shape")
    def test_trail_records_with_in_scope_of_keep_attributing_to_the_sandbox(self):
        def with_scope(record):
            record["userIdentity"]["inScopeOf"] = {"issuerType": "AWS::SSM::ManagedInstance",
                                                   "credentialsIssuedTo": NODE_ARN}
            return record
        objects = {
            trail_key("20261217T1145Z"): trail_gz([
                with_scope(data_record("CreateControlChannel", "2026-12-17T11:31:00Z", "dp-1")),
                with_scope(data_record("OpenControlChannel", "2026-12-17T11:32:00Z", "dp-3")),
                data_record("RequestManagedInstanceRoleToken", "2026-12-17T11:41:05Z", "dp-2")]),
            trail_key("20261217T1235Z", "e5f6a7b8"): trail_gz([
                with_scope(data_record("OpenControlChannel", "2026-12-17T12:31:00Z", "dq-1")),
                data_record("RequestManagedInstanceRoleToken", "2026-12-17T12:31:05Z", "dq-2")])}
        _col, proof, result = verdict(FullTransport(objects=objects))
        self.assertEqual(proof.verdict, "PASS", proof.reason)
        self.assertEqual(result["verdict"], "PASS", result)


# ---------------------------------------------------------------------------
# IAM isolation by OFFLINE policy simulation. The owner's rule: PROD is never
# exercised, only simulated (simulate-principal-policy) or read. These tests
# evaluate the policy proposed in the dossier locally; no AWS call exists here.
# ---------------------------------------------------------------------------
DOSSIER = Path(__file__).resolve().parents[1] / "docs/l4-test-ssm-dossier.md"
PROD_BUCKET = "arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3"
PROD_NODE_ARN = f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/{PROD_NODE}"


def dossier_policy(marker):
    text = DOSSIER.read_text(encoding="utf-8")
    match = re.search(r"<!-- " + marker + r" -->\s*```json\n(.*?)\n```", text, re.S)
    assert match, marker
    return json.loads(match.group(1).replace("<SANDBOX_NODE_ID>", NODE))


def _wild(pattern, value):
    return re.fullmatch(re.escape(pattern).replace(r"\*", ".*").replace(r"\?", "."), value) is not None


def _match(statement, action, resource, context):
    actions = statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
    resources = statement["Resource"] if isinstance(statement["Resource"], list) else [statement["Resource"]]
    if not any(_wild(a, action) for a in actions) or not any(_wild(r, resource) for r in resources):
        return False
    for operator, pairs in statement.get("Condition", {}).items():
        assert operator == "StringEquals", operator
        for key, value in pairs.items():
            if context.get(key) != value:
                return False
    return True


def simulate(policy, action, resource, context=None):
    """Explicit deny > allow > implicit deny, over one identity policy."""
    context = context or {}
    matched = [(s["Effect"]) for s in policy["Statement"] if _match(s, action, resource, context)]
    if "Deny" in matched:
        return "explicitDeny"
    return "allowed" if "Allow" in matched else "implicitDeny"


class RoleIsolationTests(unittest.TestCase):
    def setUp(self):
        self.pre = dossier_policy("l4-role-policy-pre-registration")
        self.post = dossier_policy("l4-role-policy-post-registration")
        self.trust = dossier_policy("l4-role-trust")

    def test_sandbox_identity_can_only_act_on_its_own_tagged_node(self):
        sandbox = {"aws:ResourceTag/bakata:env": "sandbox"}
        tagged_prod = {"aws:ResourceTag/bakata:env": "prod"}
        # Pre-registration (node id unknown): scoped by resource tag.
        self.assertEqual(simulate(self.pre, "ssm:UpdateInstanceInformation",
                                  f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/mi-0123456789abcdef0",
                                  sandbox), "allowed")
        for label, resource, context in (
                ("prod-node-no-tag", PROD_NODE_ARN, {}),
                ("prod-node-prod-tag", PROD_NODE_ARN, tagged_prod),
                ("prod-node-forged-tag-is-still-denied-by-id", PROD_NODE_ARN, sandbox)):
            with self.subTest(policy="pre", case=label):
                result = simulate(self.pre, "ssm:UpdateInstanceInformation", resource, context)
                if label.endswith("by-id"):
                    # A tag alone could be forged: the Deny names the PROD node.
                    self.assertEqual(result, "explicitDeny")
                else:
                    self.assertIn(result, ("implicitDeny", "explicitDeny"))
        # Post-registration: exact node ARN, no tag dependence at all.
        self.assertEqual(simulate(self.post, "ssm:UpdateInstanceInformation", NODE_ARN), "allowed")
        for resource in (PROD_NODE_ARN, f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/mi-0fedcba9876543210",
                         f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/*"):
            with self.subTest(policy="post", resource=resource):
                self.assertNotEqual(simulate(
                    self.post, "ssm:UpdateInstanceInformation", resource, sandbox), "allowed")

    def test_no_path_to_prod_resources_by_simulation(self):
        for name, policy in (("pre", self.pre), ("post", self.post)):
            for action, resource in (
                    ("sts:AssumeRole", PROD_ROLE),
                    ("sts:AssumeRole", f"arn:aws:iam::{ACCOUNT}:role/BakataHostAgentExecutor"),
                    ("iam:PassRole", PROD_ROLE), ("iam:GetRole", PROD_ROLE),
                    ("s3:GetObject", PROD_BUCKET + "/observability/releases/ledger.jsonl"),
                    ("s3:PutObject", PROD_BUCKET + "/x"), ("s3:ListBucket", PROD_BUCKET),
                    ("ssm:SendCommand", PROD_NODE_ARN), ("ssm:StartSession", PROD_NODE_ARN),
                    ("ssm:GetParameter", f"arn:aws:ssm:{REGION}:{ACCOUNT}:parameter/prod/x"),
                    ("ssm:CreateActivation", "*"), ("ssm:DeregisterManagedInstance", PROD_NODE_ARN),
                    ("kms:Decrypt", f"arn:aws:kms:{REGION}:{ACCOUNT}:key/k"),
                    ("secretsmanager:GetSecretValue", "*"), ("lightsail:GetInstance", "*"),
                    ("ec2:DescribeInstances", "*"), ("cloudtrail:LookupEvents", "*")):
                with self.subTest(policy=name, action=action, resource=resource):
                    self.assertNotEqual(simulate(policy, action, resource), "allowed")

    def test_trust_is_account_and_service_bound_and_names_no_prod_principal(self):
        statement, = self.trust["Statement"]
        self.assertEqual(statement["Principal"], {"Service": "ssm.amazonaws.com"})
        self.assertEqual(statement["Condition"]["StringEquals"]["aws:SourceAccount"], ACCOUNT)
        blob = json.dumps(self.trust)
        for forbidden in ("BakataProdSSMRole", PROD_NODE, "AWS\"", "Federated"):
            self.assertNotIn(forbidden, blob)
        for policy in (self.pre, self.post):
            self.assertNotIn("BakataProdSSMRole", json.dumps(policy).replace("explicit-deny", ""))
            allowed = [s for s in policy["Statement"] if s["Effect"] == "Allow"]
            self.assertTrue(allowed)
            for statement in allowed:
                resources = (statement["Resource"] if isinstance(statement["Resource"], list)
                             else [statement["Resource"]])
                actions = (statement["Action"] if isinstance(statement["Action"], list)
                           else [statement["Action"]])
                if any(a.startswith("ssm:") for a in actions):
                    # Node-level SSM actions are never granted on a wildcard of all nodes
                    # without a tag condition, nor on "*".
                    self.assertNotIn("*", resources, statement)
                    for resource in resources:
                        if resource.endswith("managed-instance/*"):
                            self.assertEqual(statement["Condition"], {"StringEquals": {
                                "aws:ResourceTag/bakata:env": "sandbox"}}, statement)
                        else:
                            self.assertIn(resource.rsplit("/", 1)[-1], (NODE, "mi-0123456789abcdef0"),
                                          statement)

    def test_dossier_prescribes_simulation_and_reads_only_against_prod(self):
        text = DOSSIER.read_text(encoding="utf-8")
        self.assertIn("simulate-principal-policy", text)
        for forbidden in ("aws ssm send-command", "aws sts assume-role --role-arn arn:aws:iam::765761474007:role/BakataProdSSMRole",
                          "aws s3 cp", "put-object", "start-session"):
            self.assertNotIn(forbidden, text)
        self.assertIn("EXCLUSIVAMENTE", text)
