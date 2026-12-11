"""Native backend recovery boundaries; real Docker proof is separate."""
import unittest
from unittest.mock import Mock, patch

from bakata_c1_native_backend import NativeBackend
import bakata_c1_swap_journal as j
from test_bci_c1_swap_journal import record, ident, outer_receipt
from test_bci_c1_swap_executor import Backend


class NativeBackendTests(unittest.TestCase):
    def setUp(self):
        self.record = record()
        self.backend = NativeBackend()
        fixture = Backend(self.record)
        self.backend.inventory = Mock(side_effect=fixture.inventory)
        self.backend.one = Mock(return_value={"Id":ident(2),"State":{"Running":False}})
        self.backend.database = Mock(return_value={"Id":self.record["database_id"],"State":{"Running":False}})
        self.backend.identity = Mock()
        self.backend.identity.checked.return_value = {
            "Id":ident(2), "State":{"Running":False},
            "NetworkSettings":{"Networks":{j.up.NETWORK:{},j.up.C1_APP:{}}}}
        self.backend.run = Mock(return_value=b"")
        self.backend.start = Mock()

    def test_database_only_recovery(self):
        self.backend.prepare_recovery(self.record,self.record["database_id"],None)
        self.backend.run.assert_any_call("start",self.record["database_id"])
        self.backend.start.assert_not_called()

    def test_selected_original_after_database(self):
        self.backend.prepare_recovery(self.record,self.record["database_id"],ident(2))
        self.backend.run.assert_any_call("start",self.record["database_id"])
        self.backend.start.assert_called_once_with(ident(2),self.record)

    def test_refuse_wrong_database_and_selection_without_mutation(self):
        for database, selected in ((ident(99),None),(self.record["database_id"],ident(99))):
            with self.assertRaises(ValueError):
                self.backend.prepare_recovery(self.record,database,selected)
        self.backend.run.assert_not_called()
        self.backend.start.assert_not_called()

    def test_refuse_running_original_without_mutation(self):
        self.backend.one.return_value["State"]["Running"] = True
        with self.assertRaisesRegex(ValueError,"wordpress-not-stopped"):
            self.backend.prepare_recovery(self.record,self.record["database_id"],None)
        self.backend.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
