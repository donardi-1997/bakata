"""Offline E5-compatible hybrid retrieval over an explicitly supplied catalog.

No model download, network transport, equivalence approval or production integration.
The index is reusable within a process and has a fixed observation snapshot.
"""
import argparse
from array import array
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys

from .demand_trends import fields, unique_object
from .international_product_match import MAX_ROWS, MAX_BYTES, MAX_RESULTS, observation, prepare, search
from .market_matching import measures, tokens
from .references import ref

DIM=384
BATCH=32
MAX_QUERIES=50
MAX_AGE=86400


def time_checked(now):
    if type(now) is not int or not 946684800<=now<4102444800:
        raise ValueError("Time")


def unit_vector(values):
    if len(values)!=DIM:
        raise ValueError("Embedding dimensions")
    v=array("f")
    for x in values:
        # Model output is converted to Python floats by the adapter.
        if type(x) not in (float,int) or not math.isfinite(x) or abs(x)>1e6:
            raise ValueError("Invalid embedding")
        v.append(x)
    norm=math.sqrt(math.fsum(x*x for x in v))
    if not math.isfinite(norm) or norm<1e-12:
        raise ValueError("Empty embedding")
    return array("f",(x/norm for x in v))


class LocalE5:
    """Optional dependency, an operator-reviewed local safetensors model only."""
    def __init__(self,path,model_ref):
        self.model_ref=ref(model_ref)
        directory=Path(path)
        if not directory.is_absolute() or not directory.is_dir():
            raise ValueError("Existing local model directory required")
        # Must run in an isolated offline environment with reviewed model artifacts.
        os.environ["HF_HUB_OFFLINE"]="1"
        os.environ["TRANSFORMERS_OFFLINE"]="1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"]="1"
        import torch
        from sentence_transformers import SentenceTransformer
        torch.set_num_threads(2)
        self.model=SentenceTransformer(str(directory),device="cpu",local_files_only=True,
            trust_remote_code=False,model_kwargs={"use_safetensors":True})
        if self.model.get_sentence_embedding_dimension()!=DIM:
            raise ValueError("Expected 384-dimensional reviewed E5 model")
        self.model.max_seq_length=256

    def encode(self,texts):
        return self.model.encode(texts,batch_size=BATCH,show_progress_bar=False,
            normalize_embeddings=True,convert_to_numpy=True).tolist()


class SemanticIndex:
    def __init__(self,rows,encoder,*,now,vectorized=False):
        time_checked(now)
        self.model_ref=ref(encoder.model_ref)
        self._encoder=encoder
        self.built_at=now
        self._docs=[]
        self._vectors=[]
        seen=set()
        scanned=0
        for row in rows:
            scanned+=1
            if scanned>MAX_ROWS:
                raise ValueError("Catalog scope")
            v,observed=observation(row)
            identity=row["identity"]
            if identity in seen:
                raise ValueError("Duplicate observation")
            seen.add(identity)
            if 0<=now-observed.timestamp()<=MAX_AGE:
                self._docs.append((dict(row),v,observed.timestamp(),measures(v["title"])))
        self._docs.sort(key=lambda d:d[0]["identity"])
        self.scanned=scanned
        self._token_sets=[set(tokens(d[1]["title"])) for d in self._docs] if vectorized else None
        self._matrix=None
        self.snapshot_sha256=hashlib.sha256(json.dumps(
            [[d[0]["identity"],d[0]["observed_at"],d[0]["digest"]] for d in self._docs],
            separators=(",",":")).encode()).hexdigest()
        if vectorized:
            import numpy as np
            # One persistent vector representation. Populate the final float32
            # matrix directly, retaining only the encoder's bounded batch.
            self._matrix=np.empty((len(self._docs),DIM),dtype=np.float32)
        for i in range(0,len(self._docs),BATCH):
            batch=self._docs[i:i+BATCH]
            encoded=self._encoder.encode(["passage: "+d[1]["title"] for d in batch])
            if len(encoded)!=len(batch):
                raise ValueError("Embedding count")
            if self._matrix is None:
                self._vectors.extend(unit_vector(v) for v in encoded)
            else:
                for offset,values in enumerate(encoded):
                    self._matrix[i+offset]=np.frombuffer(unit_vector(values),dtype=np.float32)

    def retrieve(self,query,*,now,min_cosine,limit=MAX_RESULTS):
        time_checked(now)
        if (now<self.built_at or type(limit) is not int or not 1<=limit<=MAX_RESULTS
                or type(min_cosine) not in (float,int) or not math.isfinite(min_cosine)
                or not 0<=min_cosine<=1 or self._encoder.model_ref!=self.model_ref):
            raise ValueError("Search policy")
        original,hints=prepare(query)
        raw_measures=measures(original)
        live=[];conflicts=0
        for i,(row,v,at,cm) in enumerate(self._docs):
            if not 0<=now-at<=MAX_AGE:
                continue
            common=raw_measures.keys()&cm.keys()
            if ("invalid_count" in raw_measures or "invalid_count" in cm
                    or any(raw_measures[k]!=cm[k] for k in common)):
                conflicts+=1
                continue
            live.append(i)
        # Existing lexical matcher still applies its own alias and variant controls.
        lex_live=live
        if self._token_sets is not None:
            wanted=[tokens(hint) for _,hint in hints]
            def possible(i):
                offered=self._token_sets[i]
                # Necessary coverage condition of market_matching.match; full
                # matcher still decides. No GTIN/brand supplied to this path.
                for words in wanted:
                    if words:
                        covered=sum(1 for t in words if t in offered or
                                    (len(t)>4 and any(o.startswith(t[:5]) for o in offered)))
                        if covered/len(words)>=(1.0 if len(words)<=4 else .8):
                            return True
                return False
            lex_live=[i for i in live if possible(i)]
        lex=search(query,(self._docs[i][0] for i in lex_live),now=now,limit=MAX_RESULTS)
        lexical={x["identity"]:(rank,x["similarity"]) for rank,x in enumerate(lex["candidates"],1)}
        semantic={}
        if live:
            encoded=self._encoder.encode(["query: "+original])
            if len(encoded)!=1:
                raise ValueError("Query embedding count")
            q=unit_vector(encoded[0])
            ranked=[]
            scores=None
            if self._matrix is not None:
                import numpy as np
                scores=self._matrix @ np.frombuffer(q,dtype=np.float32)
            for i in live:
                value=float(scores[i]) if scores is not None else math.fsum(a*b for a,b in zip(q,self._vectors[i]))
                cosine=max(-1.0,min(1.0,value))
                if cosine>=min_cosine:
                    ranked.append((cosine,self._docs[i][0]["identity"]))
            ranked.sort(key=lambda pair:(-pair[0],pair[1]))
            semantic={identity:(rank,round(score,6)) for rank,(score,identity) in enumerate(ranked[:MAX_RESULTS],1)}
        ids=set(lexical)|set(semantic)
        by_id={self._docs[i][0]["identity"]:self._docs[i] for i in live if self._docs[i][0]["identity"] in ids}
        result=[]
        for identity in ids:
            row,v,_,cm=by_id[identity]
            l=lexical.get(identity);s=semantic.get(identity)
            # Reciprocal rank fusion avoids mixing uncalibrated cosine and lexical scores.
            score=(1/(60+l[0]) if l else 0)+(1/(60+s[0]) if s else 0)
            result.append({"identity":identity,"observed_at":row["observed_at"],"digest":row["digest"],
                "external_id":v["external_id"],"title":v["title"],"store":v["store"],
                "stock":v["display_stock"],"display_price":v["display_price"],
                "cosine":s[1] if s else None,"lexical_similarity":l[1] if l else None,
                "rank_score":score,"missing_measure_dimensions":sorted(raw_measures.keys()^cm.keys()),
                "variant_review_required":True,"state":"review-candidate","equivalence_confirmed":False})
        result.sort(key=lambda x:(-x["rank_score"],x["identity"]))
        return {"schema":"bakata-international-semantic-match-v1","query_ref":query["query_ref"],
            "model_ref":self.model_ref,"snapshot_sha256":self.snapshot_sha256,"built_at":self.built_at,
            "scanned":self.scanned,"indexed":len(self._docs),"searchable":len(live),
            "variant_conflicts":conflicts,"min_cosine":min_cosine,"candidates":result[:limit],
            "candidate_union":len(result),"truncated":len(result)>limit or lex["truncated"] or (bool(live) and len(ranked)>MAX_RESULTS),
            "catalog_coverage_verified":False,"model_artifact_authenticated":False,
            "similarity_calibrated":False,"equivalence_confirmed":False,
            "external_model_calls":0,"commercial_authorized":False,"dispatch_authorized":False}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--backend",choices=["torch","onnx"],default="torch")
    p.add_argument("--model-dir",required=True)
    p.add_argument("--cache-db",help="Private ONNX passage cache")
    p.add_argument("--vectorized",action="store_true")
    p.add_argument("--model-ref",required=True,help="Operator reference to reviewed artifact/revision")
    p.add_argument("--min-cosine",required=True,type=float,help="Explicit provisional threshold")
    args=p.parse_args()
    try:
        raw=sys.stdin.buffer.read(MAX_BYTES+1)
        if not 0<len(raw)<=MAX_BYTES:
            raise ValueError("Input size")
        data=json.loads(raw,object_pairs_hook=unique_object)
        fields(data,("queries","rows"))
        if (not isinstance(data["queries"],list) or not 1<=len(data["queries"])<=MAX_QUERIES
                or not isinstance(data["rows"],list) or len(data["rows"])>MAX_ROWS
                or not math.isfinite(args.min_cosine) or not 0<=args.min_cosine<=1):
            raise ValueError("Scope")
        for q in data["queries"]:
            prepare(q)
        if len({q["query_ref"] for q in data["queries"]})!=len(data["queries"]):
            raise ValueError("Duplicate query")
        now=int(datetime.now(timezone.utc).timestamp())
        if args.backend=="onnx":
            from .local_onnx_e5 import LocalOnnxE5, MODEL_REF
            if args.model_ref!=MODEL_REF:
                raise ValueError("Model reference mismatch")
            encoder=LocalOnnxE5(args.model_dir)
        else:
            encoder=LocalE5(args.model_dir,args.model_ref)
        if args.cache_db:
            if args.backend!="onnx":
                raise ValueError("Cache requires pinned ONNX backend")
            from .semantic_vector_cache import CachedPassages
            with CachedPassages(args.cache_db,encoder) as cached:
                index=SemanticIndex(data["rows"],cached,now=now,vectorized=args.vectorized)
        else:
            index=SemanticIndex(data["rows"],encoder,now=now,vectorized=args.vectorized)
        result=[index.retrieve(q,now=int(datetime.now(timezone.utc).timestamp()),min_cosine=args.min_cosine)
                for q in data["queries"]]
        print(json.dumps(result,ensure_ascii=False,sort_keys=True,allow_nan=False))
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError,OSError,ImportError,RuntimeError):
        p.exit(1,"Semantic match: revisar datos, entorno offline y modelo local aprobado.\n")


if __name__=="__main__":
    main()
