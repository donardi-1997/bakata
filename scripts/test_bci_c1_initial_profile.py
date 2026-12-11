import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

import bakata_c1_initial_activation as a
from bakata_c1_initial_profile import InitialRuntime
import bakata_prod_runtime_adapter as base
import bakata_prod_upstream as up
from test_bci_c1_initial_activation import initial
from test_bci_c1_swap_journal import ident
from test_bci_runtime_adapter import container,SECRET


def profile(row,release,*,candidate=False,running=True):
    value=container(up.WP,release=release)
    value["Id"]=row["candidate_id"] if candidate else row["original_id"]
    value["State"]={"Running":running}
    value["NetworkSettings"]["Networks"][up.NETWORK]["Aliases"]=[up.WP,value["Id"][:12],*row["legacy_aliases"]]
    value["NetworkSettings"]["Networks"][up.NETWORK].update(
        NetworkID=row["base_network_id"],IPAddress=row["base_ip"] if running else "",
        IPAMConfig={"IPv4Address":row["base_ip"]} if candidate else None)
    if candidate:
        value["Config"]["Labels"]["bakata.c1.transaction"]=row["transaction"]
        value["Mounts"].append({"Destination":up.C1_CLIENT_TARGET,"Type":"bind",
                                "Source":up.C1_CLIENT_SOURCE,"RW":False})
        value["NetworkSettings"]["Networks"][up.C1_APP]={
            "NetworkID":row["app_network_id"],"IPAddress":"172.30.246.3" if running else "",
            "IPAMConfig":{"IPv4Address":"172.30.246.3"}}
    return value


class InitialProfileTests(unittest.TestCase):
    def setUp(self):
        self.row=a.advance(initial(),"candidate-recorded",ident(9))
        self.runtime=InitialRuntime(self.row)
        self.release=self.runtime.releases/self.row["release"]

    def test_legacy_dynamic_and_candidate_static(self):
        for candidate in (False,True):
            self.runtime._validate(profile(self.row,self.release,candidate=candidate),self.release)

    def test_legacy_cannot_acquire_commercial_network_or_mount(self):
        for change in (lambda v:v["NetworkSettings"]["Networks"].update({up.C1_APP:{}}),
                       lambda v:v["Mounts"].append({"Destination":up.C1_CLIENT_TARGET})):
            value=profile(self.row,self.release)
            change(value)
            with self.assertRaises(base.RuntimeAdapterError):
                self.runtime._validate(value,self.release)

    def test_candidate_drift_refused(self):
        for change in (lambda v:v.update(Id=ident(99)),
                       lambda v:v["Mounts"][-1].update(RW=True),
                       lambda v:v["Config"]["Labels"].update({"bakata.c1.transaction":ident(99)}),
                       lambda v:v["NetworkSettings"]["Networks"][up.NETWORK].update(IPAMConfig=None),
                       lambda v:v["NetworkSettings"]["Networks"][up.C1_APP].update(IPAddress="172.30.246.4")):
            value=profile(self.row,self.release,candidate=True)
            change(value)
            with self.assertRaises(base.RuntimeAdapterError):
                self.runtime._validate(value,self.release)

    def test_stopped_endpoint_can_be_deferred_but_not_live(self):
        v=profile(self.row,self.release,candidate=True,running=False)
        v["NetworkSettings"]["Networks"][up.C1_APP]["NetworkID"]=""
        self.runtime._validate(v,self.release)
        v["State"]["Running"]=True
        with self.assertRaises(base.RuntimeAdapterError):
            self.runtime._validate(v,self.release)

    @unittest.skipUnless(hasattr(os,"memfd_create"),"Linux anonymous env")
    def test_create_stopped_preserves_environment_and_adds_pinned_mount(self):
        row=initial()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            r=InitialRuntime(row,releases=root)
            release=root/row["release"]
            for relative in base.CODE_MOUNTS:
                (release/relative).mkdir(parents=True)
            value=profile(row,release)
            def process(args,**kwargs):
                self.assertEqual(args[1:3],["create","--pull=never"])
                self.assertNotIn(SECRET," ".join(args))
                fd=kwargs["pass_fds"][0]
                self.assertIn(SECRET,(Path("/proc/self/fd")/str(fd)).read_text())
                self.assertIn(row["base_ip"],args)
                self.assertIn("bakata.c1.transaction="+row["transaction"],args)
                self.assertIn("type=bind,source="+up.C1_CLIENT_SOURCE+",target="+up.C1_CLIENT_TARGET+",readonly",args)
                return Mock(returncode=0,stdout=(ident(9)+"\n").encode())
            with patch("subprocess.run",side_effect=process):
                self.assertEqual(r.create_candidate(value),ident(9))
            self.assertIsNone(r._env_fd)

    def test_no_release_apply(self):
        with self.assertRaisesRegex(base.RuntimeAdapterError,"no-release-apply"):
            self.runtime.apply(self.release)


if __name__=="__main__":
    unittest.main()
