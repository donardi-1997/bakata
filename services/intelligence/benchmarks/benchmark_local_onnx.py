"""Real model, synthetic distinct catalog titles. Run one size per isolated process."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import resource
import time

from intelligence.local_onnx_e5 import LocalOnnxE5
from intelligence.international_semantic_match import SemanticIndex

PRODUCTS=["Bomba eléctrica de vacío portátil","Cepillo eléctrico para limpieza","Botella térmica de acero 500 ml",
          "Botella térmica de acero 1 litro","Organizador de zapatos","Bolsa de almacenamiento al vacío",
          "Lámpara LED recargable","Cepillo para dientes"]
NOUNS=["Organizador","Soporte","Estuche","Funda","Caja","Bandeja","Gancho","Bolsa","Canasta","Dispensador",
       "Lámpara","Alfombrilla","Cepillo","Toalla","Cubierta","Separador","Malla","Cojín","Recipiente","Filtro"]
USES=["cocina","baño","oficina","jardín","viaje","bicicleta","escritorio","armario","mascotas","lavandería"]
MATERIALS=["plástico","silicona","metal","madera","tela"]
COLORS=["negro","blanco","azul","verde","gris","rojo","beige","amarillo","morado","rosa"]

def rows(n,now,change=0):
    at=datetime.fromtimestamp(now,timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    for i in range(1,n+1):
        if i<=len(PRODUCTS):
            title=PRODUCTS[i-1]
        else:
            j=i-9
            title=f"{NOUNS[j%20]} para {USES[(j//20)%10]} de {MATERIALS[(j//200)%5]} color {COLORS[(j//1000)%10]}"
        if i>8 and i<=8+change: title+=" modelo actualizado"
        v={"external_id":str(i),"title":title,"store":"bakata.store","sku":"","category":"",
           "warehouse":"","display_price":35000,"suggested_price":70000,"display_stock":20}
        payload=json.dumps(v,ensure_ascii=False,separators=(",",":"))
        ident=json.dumps([v["store"],v["external_id"]],separators=(",",":"))
        yield {"identity":hashlib.sha256(ident.encode()).hexdigest(),"payload":payload,
               "digest":hashlib.sha256(payload.encode()).hexdigest(),"observed_at":at}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model-dir",required=True)
    p.add_argument("--rows",type=int,choices=[100,1000,10000],required=True)
    p.add_argument("--cache-db")
    p.add_argument("--vectorized",action="store_true")
    p.add_argument("--change",type=int,choices=[0,100],default=0)
    args=p.parse_args()
    now=int(time.time())
    start=time.perf_counter()
    enc=LocalOnnxE5(args.model_dir)
    load=time.perf_counter()-start
    start=time.perf_counter()
    hits=misses=None
    if args.cache_db:
        from intelligence.semantic_vector_cache import CachedPassages
        with CachedPassages(args.cache_db,enc) as cache:
            index=SemanticIndex(rows(args.rows,now,args.change),cache,now=now,vectorized=args.vectorized)
            hits,misses=cache.hits,cache.misses
    else:
        index=SemanticIndex(rows(args.rows,now,args.change),enc,now=now,vectorized=args.vectorized)
    elapsed=time.perf_counter()-start
    queries=[("portable electric vacuum pump",1),("electric cleaning brush",2),
             ("isolierte Edelstahlflasche 500 ml",3),("bomba elétrica a vácuo portátil",1)]
    ranks=[];blocked=True
    start=time.perf_counter()
    for i,(title,expected) in enumerate(queries):
        result=index.retrieve({"query_ref":f"q{i}","title":title,"aliases":[]},now=int(time.time()),min_cosine=0.75)
        ids=[int(c["external_id"]) for c in result["candidates"]]
        ranks.append(ids.index(expected)+1 if expected in ids else None)
        if expected==3:
            blocked=4 not in ids
        assert not result["equivalence_confirmed"]
    latency=time.perf_counter()-start
    print(json.dumps({"rows":args.rows,"synthetic_catalog":True,"real_model":True,
          "load_seconds":round(load,3),"index_seconds":round(elapsed,3),
          "products_per_second":round(args.rows/elapsed,2),"four_search_seconds":round(latency,3),
          "ranks":ranks,"variant_conflict_blocked":blocked,"cache_hits":hits,"cache_misses":misses,"vectorized":args.vectorized,"changed_titles":args.change,
          "peak_rss_mib":round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1),
          "model_ref":enc.model_ref,"snapshot_sha256":index.snapshot_sha256}),flush=True)
    if not blocked: raise RuntimeError("Variant conflict")
if __name__=="__main__": main()
