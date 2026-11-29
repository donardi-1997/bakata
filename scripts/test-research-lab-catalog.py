import importlib.util
import json
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]
# Import pure page generator without executing Docker entrypoint.
import sys
sys.path.insert(0,str(ROOT/"services/intelligence"))
sys.path.insert(0,str(ROOT/"scripts"))
from research_lab_catalog_proxy import page_response

class FixtureCatalog(unittest.TestCase):
    def test_exact_two_pages(self):
        for page,n,first in ((1,10,1000),(2,3,1010)):
            result=json.loads(page_response(page))
            self.assertTrue(result["isSuccess"])
            self.assertEqual([x["id"] for x in result["objects"]],list(range(first,first+n)))
        for page in (0,3,True,"1"):
            with self.assertRaises(ValueError): page_response(page)

    def test_global_window_ids(self):
        for window,page,n,first in (("1-2",1,10,1000),("1-2",2,10,1010),("3-3",3,3,1020)):
            rows=json.loads(page_response(page,window))["objects"]
            self.assertEqual([r["id"] for r in rows],list(range(first,first+n)))
        for window,page in (("1-2",3),("3-3",2),("1-3",1),("live",1)):
            with self.assertRaises(ValueError): page_response(page,window)

if __name__=="__main__": unittest.main()
