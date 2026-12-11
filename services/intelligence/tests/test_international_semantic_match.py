import math
import unittest
from intelligence.international_semantic_match import SemanticIndex, LocalE5, DIM, unit_vector
from test_international_product_match import row, query, NOW


class FakeEncoder:
    model_ref="synthetic-test-v1"
    def __init__(self):
        self.calls=[]
    def encode(self,texts):
        self.calls.append(list(texts))
        result=[]
        for t in texts:
            # Deliberately fake vectors: no inference quality claim.
            if "vacuum" in t or "vacío" in t or "aspiradora" in t:
                result.append([1.0,0.0]+[0.0]*(DIM-2))
            else:
                result.append([0.0,1.0]+[0.0]*(DIM-2))
        return result


class SemanticTests(unittest.TestCase):
    def test_hybrid_retrieval_and_reuse(self):
        enc=FakeEncoder()
        index=SemanticIndex([row(1,"Bomba de vacío eléctrica portátil"),row(2,"Mini aspiradora para bolsas"),row(3,"Organizador zapatos")],enc,now=NOW)
        first=index.retrieve(query(),now=NOW,min_cosine=.8)
        self.assertEqual([x["external_id"] for x in first["candidates"]],["1","2"])
        self.assertIsNone(first["candidates"][1]["lexical_similarity"])
        self.assertEqual(first["candidates"][1]["cosine"],1.0)
        self.assertFalse(first["equivalence_confirmed"])
        self.assertFalse(first["similarity_calibrated"])
        self.assertEqual(len(enc.calls),2)
        second=index.retrieve(query(),now=NOW,min_cosine=.8)
        self.assertEqual(first,second)
        self.assertEqual(len(enc.calls),3)
        self.assertEqual(enc.calls[-1],["query: Portable electric vacuum pump"])

    def test_variant_conflict_and_freshness(self):
        q=query("Portable electric vacuum pump 500 ml")
        q["aliases"][0]["title"]="Bomba de vacío eléctrica portátil 1 L"
        enc=FakeEncoder()
        index=SemanticIndex([row(1,"Bomba de vacío eléctrica portátil 1 L"),row(2,"Mini aspiradora para bolsas"),
            row(3,"Bomba de vacío eléctrica portátil","2026-12-09T15:00:00.000Z")],enc,now=NOW)
        r=index.retrieve(q,now=NOW,min_cosine=.8)
        self.assertEqual(r["variant_conflicts"],1)
        self.assertEqual(r["indexed"],2)
        self.assertEqual(r["candidates"][0]["external_id"],"2")
        self.assertEqual(r["candidates"][0]["missing_measure_dimensions"],["volume"])
        self.assertEqual(index.retrieve(q,now=NOW+86400,min_cosine=.8)["candidates"],[])
        with self.assertRaises(ValueError): index.retrieve(q,now=NOW-1,min_cosine=.8)

    def test_validation(self):
        enc=FakeEncoder()
        x=row(1,"Bomba de vacío")
        with self.assertRaises(ValueError): SemanticIndex([x,x],enc,now=NOW)
        with self.assertRaises(ValueError): SemanticIndex([{**x,"digest":"0"*64}],enc,now=NOW)
        for v in ([0]*DIM,[1], [float("nan")]+[0]*(DIM-1),[True]+[0]*(DIM-1)):
            with self.assertRaises(ValueError): unit_vector(v)
        with self.assertRaises(ValueError): LocalE5("not-a-model","test")
        index=SemanticIndex([x],enc,now=NOW)
        with self.assertRaises(ValueError): index.retrieve(query(),now=NOW,min_cosine=float("nan"))
        enc.model_ref="changed"
        with self.assertRaises(ValueError): index.retrieve(query(),now=NOW,min_cosine=.8)

    def test_scale_and_determinism(self):
        enc=FakeEncoder()
        index=SemanticIndex((row(i,"Mini aspiradora para bolsas" if i<=25 else "Organizador zapatos") for i in range(1,10001)),enc,now=NOW)
        r=index.retrieve(query(),now=NOW,min_cosine=.8)
        self.assertEqual((r["indexed"],len(r["candidates"])),(10000,20))
        self.assertTrue(r["truncated"])
        self.assertEqual(len(enc.calls),math.ceil(10000/32)+1)
        self.assertEqual(len(index._vectors)*DIM*index._vectors[0].itemsize,15360000)
        self.assertEqual(r,index.retrieve(query(),now=NOW,min_cosine=.8))
