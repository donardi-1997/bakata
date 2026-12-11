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
