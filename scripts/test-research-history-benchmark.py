"""Small deterministic check of the benchmark workload, independent of AWS."""
import unittest
from research_history_benchmark import benchmark,expected,fixture

class BenchmarkTests(unittest.TestCase):
    def test_small_workload(self):
        report=benchmark(140)
        self.assertEqual(report["unique_product_ids"],147)
        self.assertEqual(report["events"],434)
        self.assertEqual(len(report["rounds"]),3)
        self.assertFalse(report["capture_verified"])

    def test_expected_counts_and_identity(self):
        for size in (1,19,20,70,141,10000):
            result=expected(size)
            for number in (1,2,3):
                state,digest,first,last,rows=fixture(size,number)
                self.assertEqual(len(rows),size)
                self.assertEqual(len({row[0]["external_id"] for row in rows}),size)
                self.assertEqual(sum(result[number-1][k] for k in ("new","changed","unchanged","reappeared")),size)
        for size in (0,100001,True):
            with self.assertRaises(ValueError): fixture(size,1)

if __name__=="__main__": unittest.main()
