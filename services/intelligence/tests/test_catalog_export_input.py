import json
import unittest
from intelligence.catalog_export_input import combine
from test_international_product_match import row,query,NOW


class ExportTests(unittest.TestCase):
    def test_combine(self):
        x=row(1,"Bomba de vacío eléctrica portátil")
        e={"schema":"bakata-visible-catalog-export-v1","exported_at":NOW,"rows":[x],
           "coverage_verified":False,"commercial_authorized":False,"dispatch_authorized":False}
        def run(v,q=None):
            return json.loads(combine(json.dumps(v).encode(),json.dumps([query()] if q is None else q).encode(),now=NOW))
        self.assertEqual(run(e)["rows"],[x])
        self.assertEqual(run(e)["queries"],[query()])
        for bad in ({**e,"rows":[x,x]},{**e,"commercial_authorized":True},{**e,"exported_at":NOW-86401},
                    {**e,"rows":[{**x,"digest":"0"*64}]}):
            with self.assertRaises(ValueError): run(bad)
        with self.assertRaises(ValueError): run(e,[query(),query()])
