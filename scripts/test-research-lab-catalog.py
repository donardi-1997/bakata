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

if __name__=="__main__": unittest.main()
