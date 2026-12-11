import copy
import json
import unittest
from unittest.mock import Mock, patch

import bakata_c1_writer_containment as w
from test_bci_c1_swap_journal import record, ident
from test_bci_c1_initial_activation import initial


class ExternalWriterTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(id=ident(90),name="/synthetic-restore",image="sha256:"+ident(91),
                        running=False,restart="no",network_mode="none",networks={"none":{}},
                        mounts=[dict(Type="volume",Name="fixture-restore",Driver="local",
                                     Source="/var/lib/docker/volumes/fixture-restore/_data",
                                     Destination="/var/lib/mysql",RW=True)],
                        privileged=False,pid="",ipc="private",cap_add=None,
                        devices=[],device_requests=None)

    def test_isolated_stopped_restore_can_be_reviewed(self):
        profile=w.external_profile(self.row)
        self.assertEqual(profile["id"],self.row["id"])
        self.assertEqual(profile["volumes"][0]["name"],"fixture-restore")

    def test_running_restart_network_and_host_access_refused(self):
        for changes in (dict(running=True),dict(restart="always"),dict(network_mode="host"),
                        dict(networks={"none":{},w.up.NETWORK:{}}),dict(privileged=True),
                        dict(pid="host"),dict(ipc="host"),dict(cap_add=["SYS_ADMIN"]),
                        dict(devices=["device"]),dict(device_requests=["device"])):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                w.external_profile(dict(self.row,**changes))

    def test_protected_volumes_and_bind_mount_refused(self):
        for change in (dict(Type="bind",Source="/run/docker.sock"),
                       dict(Name="bakata-recovery-wp-data-v3-20261208"),
                       dict(Name="bakata-recovery-db-data-v3-20261208"),
                       dict(Driver="remote"),dict(Source="/srv/bakata/current")):
            row=copy.deepcopy(self.row)
            row["mounts"][0].update(change)
            with self.subTest(change=change),self.assertRaises(ValueError):
                w.external_profile(row)

    def test_foreign_volume_options_refused(self):
        identity=self.row["id"]
        data={"name":"fixture-restore","driver":"local","options":{"device":"/"},
              "mountpoint":"/var/lib/docker/volumes/fixture-restore/_data"}
        with patch.object(w.host,"command",side_effect=[identity.encode(),
                          json.dumps(self.row).encode(),json.dumps(data).encode()]):
            with self.assertRaisesRegex(ValueError,"volume-driver-denied"):
                w.collect_external(set())

    def test_inventory_change_refused(self):
        identity=self.row["id"]
        row=dict(self.row,mounts=[])
        with patch.object(w.host,"command",side_effect=[identity.encode(),
                json.dumps(row).encode(),(identity+"\n"+ident(99)).encode()]):
            with self.assertRaisesRegex(ValueError,"inventory-changed"):
                w.collect_external(set())

    def test_transaction_scope_only_excludes_validated_ids(self):
        row=record()
        backend=Mock()
        old=row["old_policy"]["wordpress_id"]
        gateway=row["old_policy"]["gateway_id"]
        backend.inventory.return_value=dict(slots=dict(canonical=old,previous=None,next=None),
                 database_id=row["database_id"],gateway_id=gateway)
        ids,releases=w.transaction_scope(row,backend)
        self.assertEqual(ids,{old,gateway,row["database_id"]})
        self.assertEqual(releases,sorted([row["old_release"],row["new_release"]]))
        backend.inventory.return_value["slots"]["next"]=ident(98)
        with self.assertRaisesRegex(ValueError,"scope-drift"):
            w.transaction_scope(row,backend)

    def test_initial_scope_supports_stopped_database_inventory(self):
        row=initial()
        backend=Mock()
        backend.inventory.return_value=dict(slots=dict(canonical=None,previous=row["original_id"],next=None),
            database_id=row["database_id"],gateway_id=row["gateway_id"])
        ids,releases=w.transaction_scope(row,backend)
        backend.inventory.assert_called_once_with(row,allow_stopped_db=True)
        self.assertEqual(ids,{row["original_id"],row["database_id"],row["gateway_id"]})
        self.assertEqual(releases,[row["release"]])


class TimerDefinitionTests(unittest.TestCase):
    def fake_command(self, *args):
        operation=args[1]
        if operation=="list-unit-files":
            return b"fixture.timer enabled enabled\nfixture@.timer disabled enabled\n"
        if operation=="list-units":
            return b"fixture@one.timer loaded active waiting Fixture\n"
        if operation=="cat":
            return ("definition:"+args[-1]).encode()
        if operation=="show":
            return args[-1].replace(".timer",".service").encode()
        raise AssertionError(args)

    def test_definitions_include_loaded_template_instances_and_targets(self):
        with patch.object(w.host,"command",side_effect=self.fake_command) as cmd:
            result=w.timer_definitions()
        self.assertEqual(result["fixture@.timer"]["targets"],{})
        self.assertIn("fixture@one.service",result["fixture@one.timer"]["targets"])
        self.assertIn("fixture.service",result["fixture.timer"]["targets"])
        self.assertFalse(any(c.args[1]=="show" and c.args[-1]=="fixture@.timer" for c in cmd.call_args_list))

    def test_timer_definition_change_changes_evidence(self):
        with patch.object(w.host,"command",side_effect=self.fake_command):
            before=w.timer_definitions()
        def changed(*args):
            raw=self.fake_command(*args)
            return raw+b" changed" if args[1]=="cat" and args[-1]=="fixture.service" else raw
        with patch.object(w.host,"command",side_effect=changed):
            self.assertNotEqual(before,w.timer_definitions())

    def test_unknown_trigger_rejected(self):
        def changed(*args):
            return b"fixture.socket" if args[1]=="show" else self.fake_command(*args)
        with patch.object(w.host,"command",side_effect=changed):
            with self.assertRaisesRegex(ValueError,"target-unverified"):
                w.timer_definitions()


if __name__=="__main__":
    unittest.main()
