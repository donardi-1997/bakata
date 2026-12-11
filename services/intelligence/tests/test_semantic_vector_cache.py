import tempfile
import unittest
from pathlib import Path
from intelligence.semantic_vector_cache import CachedPassages
from intelligence.international_semantic_match import SemanticIndex
from test_international_semantic_match import FakeEncoder
from test_international_product_match import row,query,NOW


class Encoder(FakeEncoder):
    cache_namespace="fixture-v1"


class CacheTests(unittest.TestCase):
    def test_reuse_change_and_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"vectors.sqlite"
            e=Encoder()
            first=[row(1,"Bomba de vacío eléctrica portátil"),row(2,"Organizador zapatos")]
            with CachedPassages(p,e) as c:
                i=SemanticIndex(first,c,now=NOW)
                self.assertEqual((c.hits,c.misses),(0,2))
            expected=i.retrieve(query(),now=NOW,min_cosine=.8)
            with CachedPassages(p,e) as c:
                i=SemanticIndex(first,c,now=NOW)
                self.assertEqual((c.hits,c.misses),(2,0))
            self.assertEqual(i.retrieve(query(),now=NOW,min_cosine=.8),expected)
            updated=[first[0],row(2,"Organizador de cocina")]
            with self.assertRaises(RuntimeError):
                with CachedPassages(p,e) as c:
                    SemanticIndex(updated,c,now=NOW)
                    self.assertEqual((c.hits,c.misses),(1,1))
                    raise RuntimeError("rollback")
            with CachedPassages(p,e) as c:
                SemanticIndex(updated,c,now=NOW)
                self.assertEqual((c.hits,c.misses),(1,1))
            with CachedPassages(p,e) as c:
                SemanticIndex(first,c,now=NOW)
                self.assertEqual((c.hits,c.misses),(1,1))
            e.cache_namespace="fixture-v2"
            with self.assertRaises(ValueError):
                with CachedPassages(p,e): pass

    def test_first_build_rollback_reopens_empty_cache(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"vectors.sqlite";e=Encoder()
            with self.assertRaises(RuntimeError):
                with CachedPassages(p,e) as c:
                    c.encode(["passage: vacío"])
                    raise RuntimeError("rollback")
            with CachedPassages(p,e) as c:
                c.encode(["passage: vacío"])
                self.assertEqual((c.hits,c.misses),(0,1))

    def test_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"vectors.sqlite";e=Encoder()
            with CachedPassages(p,e) as c:
                c.encode(["passage: vacío"])
            with self.assertRaises(ValueError):
                with CachedPassages(p,e) as c:
                    c.db.execute("UPDATE vectors SET digest='bad'")
                    c.encode(["passage: vacío"])

    def test_full_catalog_cache_scale(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"vectors.sqlite"
            e=Encoder()
            original=[f"passage: producto {i}" for i in range(10000)]
            changed=[t+" modificado" if i<100 else t for i,t in enumerate(original)]
            for texts,expected in ((original,(0,10000)),(original,(10000,0)),(changed,(9900,100))):
                with CachedPassages(p,e) as c:
                    for start in range(0,len(texts),32):
                        batch=texts[start:start+32]
                        self.assertEqual(len(c.encode(batch)),len(batch))
                    self.assertEqual((c.hits,c.misses),expected)
                with sqlite3.connect(p) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0],10000)
                self.assertLessEqual(p.stat().st_size,64*1024*1024)
            self.assertEqual(sum(map(len,e.calls)),10100)

    def test_vectorized_parity(self):
        try: import numpy
        except ImportError: self.skipTest("Optional numpy")
        rows=[row(1,"Bomba de vacío eléctrica portátil"),row(2,"Mini aspiradora para bolsas"),row(3,"Organizador zapatos")]
        a=SemanticIndex(rows,Encoder(),now=NOW)
        b=SemanticIndex(rows,Encoder(),now=NOW,vectorized=True)
        self.assertEqual(a.retrieve(query(),now=NOW,min_cosine=.8),b.retrieve(query(),now=NOW,min_cosine=.8))

    def test_vectorized_single_storage_across_batches_and_empty(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("Optional numpy")
        from intelligence.international_semantic_match import DIM
        rows=[row(i,"Bomba de vacío eléctrica portátil" if i%3 else "Organizador zapatos")
              for i in range(1,66)]
        scalar=SemanticIndex(rows,Encoder(),now=NOW)
        enc=Encoder()
        matrix=SemanticIndex(rows,enc,now=NOW,vectorized=True)
        self.assertEqual([len(call) for call in enc.calls],[32,32,1])
        self.assertEqual(matrix._vectors,[])
        self.assertEqual(matrix._matrix.shape,(65,DIM))
        self.assertEqual(matrix._matrix.dtype,np.dtype("float32"))
        self.assertEqual(matrix._matrix.nbytes,65*DIM*4)
        np.testing.assert_array_equal(matrix._matrix,np.array(scalar._vectors,dtype=np.float32))
        self.assertEqual(matrix.retrieve(query(),now=NOW,min_cosine=.8),
                         scalar.retrieve(query(),now=NOW,min_cosine=.8))
        empty=SemanticIndex([],Encoder(),now=NOW,vectorized=True)
        self.assertEqual(empty._matrix.shape,(0,DIM))
        self.assertEqual(empty._vectors,[])
        self.assertEqual(empty.retrieve(query(),now=NOW,min_cosine=.8)["candidates"],[])

    def test_vectorized_invalid_later_batch_rolls_back_cache(self):
        try:
            import numpy
        except ImportError:
            self.skipTest("Optional numpy")
        class BrokenEncoder(Encoder):
            def encode(self,texts):
                values=super().encode(texts)
                if len(self.calls)==2:
                    values[-1][0]=float("nan")
                return values
        rows=[row(i,f"Producto sintético {i}") for i in range(1,66)]
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"vectors.sqlite"
            with self.assertRaises(ValueError):
                with CachedPassages(path,BrokenEncoder()) as cache:
                    SemanticIndex(rows,cache,now=NOW,vectorized=True)
            with CachedPassages(path,Encoder()) as cache:
                idx=SemanticIndex(rows,cache,now=NOW,vectorized=True)
                self.assertEqual((cache.hits,cache.misses),(0,65))
                self.assertEqual(idx._vectors,[])
