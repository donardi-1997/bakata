import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from intelligence.international_ad_history import History
from intelligence.international_ad_view import project
from test_international_ad_history import packet, raw


NOW=int(datetime(2026,12,11,18,tzinfo=timezone.utc).timestamp())


class ViewTests(unittest.TestCase):
    def test_projection_and_scope(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"history.sqlite"
            History.initialize(path)
            h=History(path)
            try:
                h.append(raw(packet()),today="2026-12-11")
                with self.assertRaises(ValueError): project(h,["a"*64],now=NOW)
            finally:
                h.close()
            h=History(path,readonly=True)
            try:
                v=project(h,["c"*64,"a"*64],now=NOW)
                self.assertEqual(len(v["entries"]),1)
                self.assertEqual(v["entries"][0]["state"],"priority-for-research")
                self.assertEqual(v["entries"][0]["digest"],"b"*64)
                self.assertEqual(v["entries"][0]["foreign_groups"],2)
                self.assertNotIn("ads",v["entries"][0])
                self.assertFalse(v["commercial_authorized"])
                self.assertFalse(v["dispatch_authorized"])
                for ids in (["bad"],["a"*64]*2,["a"*64]*51):
                    with self.assertRaises(ValueError): project(h,ids,now=NOW)
                self.assertEqual(project(h,["a"*64],now=NOW+8*86400)["entries"][0]["state"],"needs-evidence")
                with self.assertRaises(ValueError): project(h,["a"*64],now=NOW-86400)
            finally:
                h.close()
