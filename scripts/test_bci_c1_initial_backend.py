"""Exact operation boundaries; native Docker rehearsal is a separate gate."""
import unittest
from unittest.mock import Mock,patch
import bakata_c1_initial_activation as a
from bakata_c1_initial_backend import InitialBackend,PREVIOUS
import bakata_prod_upstream as up
from test_bci_c1_initial_activation import initial
from test_bci_c1_swap_journal import ident


class InitialBackendTests(unittest.TestCase):
    def setUp(self):
        self.row=a.advance(initial(),"candidate-recorded",ident(9))
        self.old=self.row["original_id"]
        self.new=self.row["candidate_id"]
        self.b=InitialBackend()
        self.b.run=Mock()
        self.b.checked=Mock()
        self.info={"Name":"/"+up.WP,"State":{"Running":False},"NetworkSettings":{"Networks":{}}}
        self.b.checked.return_value=self.info

    def test_restore_dynamic_aliases_without_forcing_static(self):
        with patch.object(up,"read_commerce_policy",return_value=None):
            self.b.restore_original(self.old,self.row)
        self.b.run.assert_called_once_with("network","connect","--alias","db",
                                          self.row["base_network_id"],self.old)

    def test_restore_static_exact_endpoint(self):
        row=dict(self.row,legacy_static=True)
        with patch.object(up,"read_commerce_policy",return_value=None):
            self.b.restore_original(self.old,row)
        self.b.run.assert_called_once_with("network","connect","--ip",row["base_ip"],"--alias","db",
                                          row["base_network_id"],self.old)

    def test_no_retire_before_commit(self):
        self.info["Name"]="/"+PREVIOUS
        with self.assertRaisesRegex(ValueError,"retire-refused"):
            self.b.retire_original(self.old,self.row)
        self.b.run.assert_not_called()

    def test_no_remove_running_or_with_policy(self):
        with patch.object(up,"read_commerce_policy",return_value=a.expected_policy(self.row)):
            with self.assertRaisesRegex(ValueError,"remove-candidate-refused"):
                self.b.remove_candidate(self.new,self.row)
        self.info["State"]["Running"]=True
        with patch.object(up,"read_commerce_policy",return_value=None):
            with self.assertRaisesRegex(ValueError,"remove-candidate-refused"):
                self.b.remove_candidate(self.new,self.row)
        self.b.run.assert_not_called()

    def test_cold_unknown_candidate_refuses_before_start(self):
        self.b.inventory=Mock(return_value=dict(
            {k:self.row[k] for k in ("database_id","gateway_id","gateway_image",
                                    "base_network_id","app_network_id","outbound_network_id")},
            slots={"canonical":ident(99),"previous":self.old,"next":None},
            policy=None,pointer_release=self.row["release"]))
        with self.assertRaisesRegex(ValueError,"unknown-container"):
            self.b.prepare_cold_recovery(self.row,archived=False)
        self.b.run.assert_not_called()

    def test_cold_rollback_starts_only_pinned_database(self):
        data=dict({k:self.row[k] for k in ("database_id","gateway_id","gateway_image",
                  "base_network_id","app_network_id","outbound_network_id")},
                  slots={"canonical":None,"previous":self.old,"next":self.new},
                  policy=None,pointer_release=self.row["release"])
        self.b.inventory=Mock(return_value=data)
        self.b.one=Mock()
        self.b.database=Mock(side_effect=[{"State":{"Running":False}},
                                          {"State":{"Running":True}}])
        with patch("bakata_c1_initial_backend.verify_release"), patch.object(
                __import__("bakata_prod_boot"),"retry",side_effect=lambda fn:fn()):
            self.b.prepare_cold_recovery(self.row,archived=False)
        self.assertEqual(self.b.run.call_args_list[0].args,("start",self.row["database_id"]))
        self.assertEqual(self.b.run.call_count,2)
        self.assertEqual(self.b.run.call_args_list[1].args[:2],("exec",self.row["database_id"]))

    def test_foreign_inventory_refuses_before_inspect(self):
        self.b.checked=InitialBackend.checked.__get__(self.b)
        self.b.inventory=Mock(return_value=dict(
            {k:self.row[k] for k in ("database_id","gateway_id","gateway_image","base_network_id",
                                    "app_network_id","outbound_network_id")},
            slots={"canonical":ident(99),"previous":self.old,"next":None},
            policy=None,pointer_release=self.row["release"]))
        self.b.one=Mock()
        with self.assertRaisesRegex(ValueError,"unknown-container"):
            self.b.checked(self.old,self.row,"original")
        self.b.one.assert_not_called()


if __name__=="__main__":
    unittest.main()
