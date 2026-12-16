from copy import deepcopy
import json
from datetime import datetime,timedelta,timezone
import unittest
from unittest.mock import Mock

from intelligence import research_reader_stop_watchdog as w

NOW=datetime(2026,12,7,20,0,tzinfo=timezone.utc)
AT=NOW+timedelta(minutes=3)
RUN="reader-"+"a"*16
ROLE=f"arn:aws:iam::{w.ACCOUNT}:role/ReaderStopCandidate"
BINDING={"schema":"bakata-reader-identity-trust-v1","generation":2,
         "account":w.ACCOUNT,"region":w.REGION,
         "role_arn":f"arn:aws:iam::{w.ACCOUNT}:role/BakataIntelligenceDropiCatalogReader",
         "anchor_arn":f"arn:aws:rolesanywhere:{w.REGION}:{w.ACCOUNT}:trust-anchor/11111111-1111-4111-8111-111111111111",
         "profile_arn":f"arn:aws:rolesanywhere:{w.REGION}:{w.ACCOUNT}:profile/22222222-2222-4222-8222-222222222222",
         "ca_sha256":"a"*64,"expected_crl_number":1}


class WatchdogTests(unittest.TestCase):
    def plan(self):
        return w.requests(RUN,AT,ROLE,now=NOW,binding=BINDING)

    def test_exact_disable_only(self):
        plan=self.plan()
        self.assertEqual(len(plan),2)
        self.assertTrue(all(x["State"]=="ENABLED" and x["FlexibleTimeWindow"]=={"Mode":"OFF"} for x in plan))
        self.assertEqual([x["Target"]["Arn"].split(":")[-1] for x in plan],["disableProfile","disableTrustAnchor"])
        self.assertEqual([json.loads(x["Target"]["Input"]) for x in plan],
                         [{"ProfileId":"22222222-2222-4222-8222-222222222222"},
                          {"TrustAnchorId":"11111111-1111-4111-8111-111111111111"}])
        self.assertTrue(all(w.verify_schedule(x,x) for x in plan))

    def test_binding_mandatory_and_retired_denied(self):
        with self.assertRaises(TypeError):
            w.requests(RUN,AT,ROLE,now=NOW)
        retired=dict(BINDING,profile_arn="arn:aws:rolesanywhere:us-east-1:765761474007:profile/e4832a27-3259-44e5-a53d-92bd746fa470")
        with self.assertRaises(ValueError):
            w.requests(RUN,AT,ROLE,now=NOW,binding=retired)

    def test_invalid_window_and_scope(self):
        for at in (NOW,NOW+timedelta(seconds=90),NOW+timedelta(minutes=11),AT.replace(second=1),AT.replace(tzinfo=None)):
            with self.assertRaises(ValueError):w.requests(RUN,at,ROLE,now=NOW,binding=BINDING)
        for role in ("bad",ROLE.replace(w.ACCOUNT,"000000000000")):
            with self.assertRaises(ValueError):w.requests(RUN,AT,role,now=NOW,binding=BINDING)

    def test_detects_drift(self):
        expected=self.plan()[0]
        for key,value in (("State","DISABLED"),("ScheduleExpression","rate(1 minute)")):
            actual=deepcopy(expected);actual[key]=value
            with self.assertRaises(ValueError):w.verify_schedule(actual,expected)
        actual=deepcopy(expected);actual["Target"]["Arn"]="arn:aws:scheduler:::aws-sdk:rolesanywhere:enableProfile"
        with self.assertRaises(ValueError):w.verify_schedule(actual,expected)

    def test_arm_and_readback(self):
        plan=self.plan();client=Mock()
        client.create_schedule.side_effect=[{"ScheduleArn":f"arn:aws:scheduler:{w.REGION}:{w.ACCOUNT}:schedule/{w.GROUP}/{x['Name']}"} for x in plan]
        client.get_schedule.side_effect=plan
        self.assertEqual(w.arm(client,RUN,AT,ROLE,now=NOW,binding=BINDING)["targets"],2)
        self.assertEqual(client.create_schedule.call_count,2)
        self.assertEqual(client.get_schedule.call_count,2)

    def test_partial_failure_no_delete_or_retry(self):
        plan=self.plan();client=Mock()
        client.create_schedule.side_effect=[{"ScheduleArn":f"arn:aws:scheduler:{w.REGION}:{w.ACCOUNT}:schedule/{w.GROUP}/{plan[0]['Name']}"},RuntimeError("failure")]
        with self.assertRaises(RuntimeError):w.arm(client,RUN,AT,ROLE,now=NOW,binding=BINDING)
        self.assertEqual(client.create_schedule.call_count,2)
        client.get_schedule.assert_not_called()
        client.delete_schedule.assert_not_called()


if __name__=="__main__":
    unittest.main()
