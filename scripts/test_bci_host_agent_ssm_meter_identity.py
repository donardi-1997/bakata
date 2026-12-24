"""Meter attribution of real CloudTrail identity members: ``onBehalfOf`` and ``inScopeOf``.

The L4 run of 2026-12-19 (``c09cabdd``) aborted the collector on its first
LookupEvents page: every event of an IAM Identity Center (SSO) operator session
carries ``userIdentity.onBehalfOf`` and the node's ``OpenControlChannel`` carries
``userIdentity.inScopeOf``, and the closed identity field set refused both. These
tests pin the real shapes (identifiers replaced by synthetic ones of the same
format; no secret, no real account/user/instance id) and the closed validation
that now admits them -- never an open ``**extra`` pass-through.
"""
import copy
import datetime
import json
import unittest

# Adds the Host Agent directory to sys.path for the offline test runner.
import test_bci_host_agent_bucket_guards  # noqa: F401

import host_agent_ssm_meter as meter

ACCOUNT = "111122223333"
REGION = "us-east-1"
SSO_ROLE = "AWSReservedSSO_Operator_0123456789abcdef"
SSO_ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/aws-reserved/sso.amazonaws.com/us-east-2/{SSO_ROLE}"
NODE = "mi-0123456789abcdef0"
NODE_ARN = f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/{NODE}"
USER_ID = "01234567-89ab-4cde-8f01-23456789abcd"
STORE_ARN = f"arn:aws:identitystore::{ACCOUNT}:identitystore/d-0123456789"
INSTANCE_ARN = "arn:aws:sso:::instance/ssoins-0123456789abcdef"


def sso_identity():
    """IAM Identity Center operator session (shape of a real ``LookupEvents`` row)."""
    return {
        "type": "AssumedRole", "principalId": "AROAEXAMPLEOPERATOR12:operator",
        "arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/{SSO_ROLE}/operator",
        "accountId": ACCOUNT, "accessKeyId": "ASIAEXAMPLE012345678",
        "sessionContext": {
            "sessionIssuer": {"type": "Role", "principalId": "AROAEXAMPLEOPERATOR12",
                              "arn": SSO_ROLE_ARN, "accountId": ACCOUNT, "userName": SSO_ROLE},
            "attributes": {"creationDate": "2026-12-18T20:32:04Z", "mfaAuthenticated": "false"}},
        "onBehalfOf": {"userId": USER_ID, "identityStoreArn": STORE_ARN,
                       "identityCenterInstanceArn": INSTANCE_ARN},
    }


def node_identity():
    """Hybrid managed node session (shape of a real ``OpenControlChannel`` record)."""
    return {
        "type": "AssumedRole", "principalId": f"AROAEXAMPLENODE000012:{NODE}",
        "arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/bakata-sbx-c8-ssm/{NODE}",
        "accountId": ACCOUNT, "accessKeyId": "ASIAEXAMPLE876543210",
        "sessionContext": {
            "sessionIssuer": {"type": "Role", "principalId": "AROAEXAMPLENODE000012",
                              "arn": f"arn:aws:iam::{ACCOUNT}:role/bakata-sbx-c8-ssm",
                              "accountId": ACCOUNT, "userName": "bakata-sbx-c8-ssm"},
            "attributes": {"creationDate": "2026-12-19T03:02:56Z", "mfaAuthenticated": "false"}},
        "inScopeOf": {"issuerType": "AWS::SSM::ManagedInstance", "credentialsIssuedTo": NODE_ARN},
    }


def native_row(identity, *, name, source, event_id, when="2026-12-19T03:41:11Z", read_only=True,
               username="operator", resource=None):
    """A native LookupEvents row: outer ``EventTime`` carries a local offset, as the service does."""
    resource = resource or ("AWS::CloudTrail::Trail", "example-trail",
                            f"arn:aws:cloudtrail:{REGION}:{ACCOUNT}:trail/example-trail")
    inner = {
        "eventVersion": "1.11", "userIdentity": identity, "eventTime": when,
        "eventSource": source, "eventName": name, "awsRegion": REGION,
        "sourceIPAddress": "203.0.113.10", "userAgent": "example-agent/1.0",
        "requestParameters": None, "responseElements": None,
        "requestID": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", "eventID": event_id,
        "readOnly": read_only,
        "resources": [{"accountId": ACCOUNT, "type": resource[0], "ARN": resource[2]}],
        "eventType": "AwsApiCall", "managementEvent": True,
        "recipientAccountId": ACCOUNT, "eventCategory": "Management"}
    local = meter.exact_stamp(when).astimezone(datetime.timezone(datetime.timedelta(hours=-5)))
    row = {"EventId": event_id, "EventName": name, "ReadOnly": "true" if read_only else "false",
           "EventTime": local.isoformat(), "EventSource": source, "Username": username,
           "Resources": [{"ResourceType": resource[0], "ResourceName": resource[1]}],
           "CloudTrailEvent": json.dumps(inner)}
    if "accessKeyId" in identity:
        row["AccessKeyId"] = identity["accessKeyId"]
    return row


def sso_row(identity=None, event_id="11111111-1111-4111-8111-111111111111"):
    return native_row(identity or sso_identity(), name="GetTrailStatus",
                      source="cloudtrail.amazonaws.com", event_id=event_id)


def channel_row(identity=None, event_id="22222222-2222-4222-8222-222222222222"):
    return native_row(identity or node_identity(), name="OpenControlChannel",
                      source="ssm.amazonaws.com", event_id=event_id, read_only=False,
                      username=NODE, resource=(
                          "AWS::SSMMessages::ControlChannel", NODE,
                          f"arn:aws:ssmmessages:{REGION}:{ACCOUNT}:control-channel/{NODE}"))


def page(*rows):
    return json.dumps({"Events": list(rows)})


def parse(row, source="cloudtrail.amazonaws.com"):
    return meter.parse_cloudtrail_page(page(row), source=source, region=REGION)


def reason(row, source="cloudtrail.amazonaws.com"):
    with unittest.TestCase().assertRaises(meter.MeterError) as caught:
        parse(row, source)
    return str(caught.exception)


def mutated(base, path, value):
    """``base`` with the member at ``path`` replaced (``...`` deletes it)."""
    identity = copy.deepcopy(base)
    target = identity
    for key in path[:-1]:
        target = target[key]
    if value is ...:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return identity


class RealIdentityShapesTests(unittest.TestCase):
    def test_identity_center_session_is_attributable_and_the_page_parses(self):
        events, token = parse(sso_row())
        self.assertEqual((len(events), token), (1, None))
        self.assertTrue(meter._event_attributable(sso_row(), region=REGION))
        self.assertIsNone(meter._identity_extension_reason(sso_identity()))

    def test_open_control_channel_with_in_scope_of_is_attributable(self):
        events, _token = parse(channel_row(), source="ssm.amazonaws.com")
        self.assertEqual(events[0]["EventName"], "OpenControlChannel")
        self.assertIsNone(meter._identity_extension_reason(node_identity()))

    def test_a_mixed_page_with_both_shapes_and_plain_roles_parses_whole(self):
        plain = native_row(
            {k: v for k, v in sso_identity().items() if k != "onBehalfOf"},
            name="LookupEvents", source="cloudtrail.amazonaws.com",
            event_id="33333333-3333-4333-8333-333333333333")
        events, _token = meter.parse_cloudtrail_page(
            page(sso_row(), plain), source="cloudtrail.amazonaws.com", region=REGION)
        self.assertEqual(len(events), 2)

    def test_identities_without_the_members_are_unchanged(self):
        plain = {k: v for k, v in sso_identity().items() if k != "onBehalfOf"}
        self.assertTrue(meter._event_attributable(
            native_row(plain, name="GetTrail", source="cloudtrail.amazonaws.com",
                       event_id="44444444-4444-4444-8444-444444444444"), region=REGION))


class OnBehalfOfNegativeTests(unittest.TestCase):
    def check(self, expected, path, value, base=None):
        identity = mutated(base or sso_identity(), path, value)
        with self.subTest(path=path, value=value):
            self.assertEqual(reason(sso_row(identity)), expected)

    def test_wrong_shape_of_the_member(self):
        for value in (None, "x", [], {}, {"userId": USER_ID},
                      {"userId": USER_ID, "identityStoreArn": STORE_ARN}):
            self.check("invalid-identity-on-behalf-of-shape", ["onBehalfOf"], value)

    def test_additional_unknown_members_inside_it(self):
        self.check("invalid-identity-on-behalf-of-shape", ["onBehalfOf", "extra"], "x")
        self.check("invalid-identity-on-behalf-of-shape", ["onBehalfOf", "userId"], ...)

    def test_user_id_must_be_an_identity_center_uuid(self):
        for value in ("operator", "", 7, None, USER_ID.upper(), USER_ID + "0",
                      USER_ID.replace("-", ""), " " + USER_ID):
            self.check("invalid-identity-on-behalf-of-user-id", ["onBehalfOf", "userId"], value)
        # The older prefixed form is native too.
        identity = mutated(sso_identity(), ["onBehalfOf", "userId"], "0123456789-" + USER_ID)
        self.assertTrue(meter._event_attributable(sso_row(identity), region=REGION))

    def test_identity_store_arn_shape(self):
        for value in (f"arn:aws:identitystore::{ACCOUNT}:identitystore/x",
                      f"arn:aws:identitystore:{REGION}:{ACCOUNT}:identitystore/d-0123456789",
                      f"arn:aws:identitystore::{ACCOUNT}:identitystore/d-0123456789/extra",
                      f"arn:aws:iam::{ACCOUNT}:role/x", "d-0123456789", 3, None, ""):
            self.check("invalid-identity-on-behalf-of-identity-store-arn",
                       ["onBehalfOf", "identityStoreArn"], value)

    def test_instance_arn_shape(self):
        for value in ("arn:aws:sso:::instance/x", f"arn:aws:sso::{ACCOUNT}:instance/ssoins-0123456789abcdef",
                      "arn:aws:sso:::instance/ssoins-0123456789abcdeg",
                      "arn:aws:sso:::permissionSet/ssoins-0123456789abcdef/ps-1", STORE_ARN, 3, None):
            self.check("invalid-identity-on-behalf-of-instance-arn",
                       ["onBehalfOf", "identityCenterInstanceArn"], value)

    def test_partition_must_agree_with_the_session(self):
        self.check("invalid-identity-on-behalf-of-partition",
                   ["onBehalfOf", "identityStoreArn"],
                   f"arn:aws-cn:identitystore::{ACCOUNT}:identitystore/d-0123456789")

    def test_only_assumed_role_sessions_carry_it(self):
        user = {"type": "IAMUser", "principalId": "AIDAEXAMPLEUSER00012", "accountId": ACCOUNT,
                "arn": f"arn:aws:iam::{ACCOUNT}:user/operator", "userName": "operator",
                "onBehalfOf": sso_identity()["onBehalfOf"]}
        row = native_row(user, name="GetTrail", source="cloudtrail.amazonaws.com",
                         event_id="55555555-5555-4555-8555-555555555555")
        self.assertEqual(reason(row), "invalid-identity-on-behalf-of-type")

    def test_the_rest_of_the_identity_is_still_validated_beside_a_valid_member(self):
        # A valid onBehalfOf never launders an invented principal or a discordant ARN.
        for path, value in ((["principalId"], "AROAEXAMPLEOPERATOR12:other"),
                            (["accountId"], "999999999999"),
                            (["arn"], f"arn:aws:sts::{ACCOUNT}:assumed-role/Other/operator")):
            identity = mutated(sso_identity(), path, value)
            with self.subTest(path=path):
                self.assertEqual(reason(sso_row(identity)), "invalid-page-event-attribution")


class InScopeOfNegativeTests(unittest.TestCase):
    def check(self, expected, path, value):
        identity = mutated(node_identity(), path, value)
        with self.subTest(path=path, value=value):
            self.assertEqual(reason(channel_row(identity), "ssm.amazonaws.com"), expected)

    def test_wrong_shape_and_unknown_members(self):
        for value in (None, "x", [], {}, {"issuerType": "AWS::SSM::ManagedInstance"}):
            self.check("invalid-identity-in-scope-of-shape", ["inScopeOf"], value)
        self.check("invalid-identity-in-scope-of-shape", ["inScopeOf", "extra"], "x")
        self.check("invalid-identity-in-scope-of-shape", ["inScopeOf", "issuerType"], ...)

    def test_issuer_type_is_a_closed_set(self):
        for value in ("AWS::EC2::Instance", "", None, 1, ["AWS::SSM::ManagedInstance"]):
            self.check("invalid-identity-in-scope-of-issuer-type", ["inScopeOf", "issuerType"], value)

    def test_credentials_issued_to_must_be_a_managed_instance_arn(self):
        for value in (NODE, f"arn:aws:ssm:{REGION}:{ACCOUNT}:instance/{NODE}",
                      f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/i-0123456789abcdef0",
                      f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/{NODE}/x",
                      f"arn:aws:ssm::{ACCOUNT}:managed-instance/{NODE}", 5, None, ""):
            self.check("invalid-identity-in-scope-of-credentials-issued-to",
                       ["inScopeOf", "credentialsIssuedTo"], value)

    def test_the_node_must_be_the_session_in_its_own_account_and_partition(self):
        self.check("invalid-identity-in-scope-of-session-mismatch",
                   ["inScopeOf", "credentialsIssuedTo"],
                   f"arn:aws:ssm:{REGION}:{ACCOUNT}:managed-instance/mi-0aaaaaaaaaaaaaaaa")
        self.check("invalid-identity-in-scope-of-session-mismatch",
                   ["inScopeOf", "credentialsIssuedTo"],
                   f"arn:aws:ssm:{REGION}:999999999999:managed-instance/{NODE}")
        self.check("invalid-identity-in-scope-of-session-mismatch",
                   ["inScopeOf", "credentialsIssuedTo"],
                   f"arn:aws-cn:ssm:{REGION}:{ACCOUNT}:managed-instance/{NODE}")

    def test_only_assumed_role_sessions_carry_it(self):
        user = {"type": "IAMUser", "principalId": "AIDAEXAMPLEUSER00012", "accountId": ACCOUNT,
                "arn": f"arn:aws:iam::{ACCOUNT}:user/operator", "userName": "operator",
                "inScopeOf": node_identity()["inScopeOf"]}
        row = native_row(user, name="OpenControlChannel", source="ssm.amazonaws.com",
                         event_id="66666666-6666-4666-8666-666666666666")
        self.assertEqual(reason(row, "ssm.amazonaws.com"), "invalid-identity-in-scope-of-type")


class UnknownMembersAndReasonsTests(unittest.TestCase):
    def test_unknown_additional_identity_members_are_refused_with_a_precise_reason(self):
        for name in ("onBehalfOF", "inscopeof", "credentials", "extra", "sourceIdentity",
                     "invokedByX", "impersonator"):
            identity = dict(sso_identity(), **{name: {"a": "b"}})
            with self.subTest(name=name):
                self.assertEqual(reason(sso_row(identity)), "invalid-identity-unknown-field")
        # Beside a valid extension too.
        identity = dict(node_identity(), extra="x")
        self.assertEqual(reason(channel_row(identity), "ssm.amazonaws.com"),
                         "invalid-identity-unknown-field")

    def test_reasons_are_constant_and_never_echo_event_values(self):
        marker = "SECRET-MARKER-9f3c"
        for identity in (
                mutated(sso_identity(), ["onBehalfOf", "userId"], marker),
                mutated(sso_identity(), ["onBehalfOf", "identityStoreArn"], marker),
                mutated(sso_identity(), ["onBehalfOf", marker], "x"),
                dict(sso_identity(), **{marker: marker})):
            with self.subTest(identity=sorted(identity)):
                self.assertNotIn(marker, reason(sso_row(identity)))

    def test_other_attribution_failures_keep_the_generic_reason(self):
        row = sso_row()
        row["EventId"] = "99999999-9999-4999-8999-999999999999"   # discordant with the inner eventID
        self.assertEqual(reason(row), "invalid-page-event-attribution")
        row = sso_row()
        row["CloudTrailEvent"] = "not json"
        self.assertEqual(reason(row), "invalid-page-event-attribution")

    def test_the_extension_check_is_total_over_hostile_identities(self):
        for value in (None, [], "x", 1, {"type": "AssumedRole", 3: "x"}):
            self.assertIsNotNone(meter._identity_extension_reason(value))
        self.assertIsNone(meter._identity_extension_reason({"type": "AssumedRole"}))


if __name__ == "__main__":
    unittest.main()
