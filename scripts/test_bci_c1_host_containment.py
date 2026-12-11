import unittest
from unittest.mock import patch
import bakata_c1_host_containment as h


class HostContainmentTests(unittest.TestCase):
    def setUp(self):
        self.e = dict(h.nginx_evidence(b"location / {\n proxy_pass http://127.0.0.1:8080;\n}\n"),
                      cron_sha256={"/etc/crontab":"a"*64},timers={"test.timer":"enabled"},
                      units_sha256={"unit":"b"*64})
        self.p={"schema":h.SCHEMA,"host":h.up.HOST,"review":"fixture only","expected":self.e}

    def test_exact_reviewed_evidence(self):
        h.require_match(self.p,self.e)

    def test_missing_review_refused(self):
        with self.assertRaisesRegex(ValueError,"policy-invalid"):
            h.require_match(dict(self.p,review=""),self.e)

    def test_changed_route_cron_timer_and_unit_refused(self):
        for key,value in (("nginx_sha256","0"*64),("cron_sha256",{}),
                          ("timers",{}),("units_sha256",{})):
            with self.subTest(key=key),self.assertRaisesRegex(ValueError,"evidence-drift"):
                h.require_match(self.p,dict(self.e,**{key:value}))

    def test_other_proxy_refused(self):
        with self.assertRaisesRegex(ValueError,"route-drift"):
            h.nginx_evidence(b"proxy_pass http://172.20.0.2:80;\n")

    def test_alternative_protocol_refused(self):
        for directive in (b"fastcgi_pass",b"uwsgi_pass",b"scgi_pass",b"grpc_pass",b"stream {"):
            with self.subTest(directive=directive),self.assertRaisesRegex(ValueError,"route-drift"):
                h.nginx_evidence(b"proxy_pass http://127.0.0.1:8080;\n"+directive+b" test;\n")

    def test_no_policy_no_collection(self):
        with patch.object(h,"read_private",side_effect=FileNotFoundError), \
             patch.object(h,"collect") as collect:
            with self.assertRaises(FileNotFoundError):
                h.verify_host()
            collect.assert_not_called()


if __name__=="__main__":
    unittest.main()
