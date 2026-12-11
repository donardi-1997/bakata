"""Generate a private standalone blind-review page. No server or remote assets."""
import argparse
import base64
import hashlib
import html
import json

from .catalog_export_input import read
from .semantic_relevance_review import PACKET_MAX, validated_pool

SCRIPT = r"""
"use strict";
const data=JSON.parse(document.getElementById("review-data").textContent);
const pairs=data.pairs;
const labels=new Map();
const $=id=>document.getElementById(id);
const key=p=>p.query_ref+":"+p.identity;
const allowed=new Set(["relevant","irrelevant","uncertain"]);
const validKeys=new Set(pairs.map(key));
let i=0,dirty=false;
function render(){
  const p=pairs[i];
  $("progress").textContent=labels.size+" / "+pairs.length+" revisados";
  $("position").textContent=p?(i+1)+" / "+pairs.length:"Sin candidatos";
  $("query").textContent=p?p.query:"";
  $("language").textContent=p?p.language:"";
  $("hints").textContent=p?p.hints.join(" · "):"";
  $("candidate").textContent=p?p.title:"";
  $("metadata").textContent=p?"Tienda: "+p.store+" | ID: "+p.external_id+" | UTC: "+p.observed_at:"";
  $("selection").textContent=p?(labels.get(key(p))||"Sin revisar"):"";
  $("prev").disabled=i<=0;
  $("next").disabled=i>=pairs.length-1;
  $("pending").disabled=labels.size===pairs.length;
  for(const b of document.querySelectorAll("[data-label]")){
    b.disabled=!p;
    b.setAttribute("aria-pressed",String(!!p&&labels.get(key(p))===b.dataset.label));
  }
}
function nextPending(){
  for(let n=1;n<=pairs.length;n++){
    const j=(i+n)%pairs.length;
    if(!labels.has(key(pairs[j]))){i=j;render();return;}
  }
  render();
}
for(const b of document.querySelectorAll("[data-label]")){
  b.addEventListener("click",()=>{
    if(!pairs[i]||!allowed.has(b.dataset.label))return;
    labels.set(key(pairs[i]),b.dataset.label);dirty=true;render();
  });
}
$("prev").onclick=()=>{if(i>0)i--;render();};
$("next").onclick=()=>{if(i<pairs.length-1)i++;render();};
$("pending").onclick=nextPending;
$("save").onclick=()=>{
  const out={schema:"bakata-semantic-judgments-v1",packet_sha256:data.packet_sha256,
    judgments:pairs.filter(p=>labels.has(key(p))).map(p=>({
      query_ref:p.query_ref,identity:p.identity,label:labels.get(key(p))
    }))};
  const url=URL.createObjectURL(new Blob([JSON.stringify(out,null,2)+"\n"],{type:"application/json"}));
  const a=document.createElement("a");
  a.href=url;a.download="judgments-"+data.packet_sha256.slice(0,12)+".json";a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
  $("status").textContent="Descarga solicitada. Comprueba que el archivo se guardó.";
};
$("resume").onchange=async()=>{
  try{
    const file=$("resume").files[0];if(!file)return;
    if(file.size>16777216)throw Error("Archivo demasiado grande");
    const x=JSON.parse(await file.text());
    if(!x||Object.keys(x).sort().join(",")!=="judgments,packet_sha256,schema"||
      x.schema!=="bakata-semantic-judgments-v1"||x.packet_sha256!==data.packet_sha256||
      !Array.isArray(x.judgments)||x.judgments.length>pairs.length)throw Error("Archivo incompatible");
    const fresh=new Map();
    for(const j of x.judgments){
      if(!j||Object.keys(j).sort().join(",")!=="identity,label,query_ref"||
        typeof j.identity!=="string"||typeof j.query_ref!=="string"||
        !validKeys.has(key(j))||!allowed.has(j.label)||fresh.has(key(j)))throw Error("Etiqueta inválida");
      fresh.set(key(j),j.label);
    }
    if(dirty&&!confirm("¿Reemplazar las etiquetas actuales por las del archivo?"))return;
    labels.clear();for(const [k,v] of fresh)labels.set(k,v);
    dirty=false;render();$("status").textContent="Etiquetas importadas.";
  }catch(e){$("status").textContent="Importación rechazada. Las etiquetas actuales se conservaron.";}
  finally{$("resume").value="";}
};
window.addEventListener("beforeunload",e=>{if(dirty){e.preventDefault();e.returnValue="";}});
render();
"""

STYLE = """
:root{color-scheme:light dark;font-family:system-ui,sans-serif}body{max-width:760px;margin:2rem auto;padding:0 1rem;line-height:1.5}section{border:1px solid #8886;border-radius:12px;padding:1rem;margin:1rem 0}h1,h2,p{margin:.4rem 0}h1{font-size:1.7rem}h2{font-size:1.1rem}button,input{font:inherit}button{padding:.65rem .9rem;border:1px solid #888;border-radius:8px;cursor:pointer;margin:.25rem}button[aria-pressed=true]{outline:3px solid #23836b}button:disabled{opacity:.45;cursor:default}.sub{font-size:.9rem;opacity:.8}#candidate,#query{font-size:1.3rem;overflow-wrap:anywhere}#metadata,#hints{overflow-wrap:anywhere}
"""


def blind_data(raw):
    packet, cases = validated_pool(raw)
    pairs = []
    for qref, (case, _) in cases.items():
        for item in sorted(case["pool"], key=lambda p: p["identity"]):
            for name in ("title", "store", "external_id", "observed_at"):
                if not isinstance(item[name], str) or len(item[name]) > 2048:
                    raise ValueError("Invalid candidate display field")
            pairs.append(dict(query_ref=qref, query=case["query"]["title"],
                              language=case["language"],
                              hints=[a["title"] for a in case["query"]["aliases"]],
                              identity=item["identity"], title=item["title"],
                              store=item["store"], external_id=item["external_id"],
                              observed_at=item["observed_at"]))
    return dict(packet_sha256=hashlib.sha256(raw).hexdigest(), pairs=pairs)


def render(raw):
    payload = json.dumps(blind_data(raw), ensure_ascii=True, separators=(",", ":"))
    # Prevent raw-text element termination, even for adversarial catalog titles.
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode("ascii")
    csp = html.escape("default-src 'none'; script-src 'sha256-"+digest+
        "'; style-src 'unsafe-inline'; connect-src 'none'; base-uri 'none'; form-action 'none'; object-src 'none'", quote=True)
    return """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="%s">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bakatá · Revisión ciega</title><style>%s</style></head><body>
<h1>Revisión semántica privada</h1>
<p class="sub">No muestra posiciones ni puntuaciones. No confirma equivalencia ni autoriza acciones comerciales. Guarda periódicamente tus etiquetas.</p>
<p id="progress" aria-live="polite"></p><p id="position"></p>
<section><h2>Consulta</h2><p id="query"></p><p id="language" class="sub"></p><p id="hints" class="sub"></p></section>
<section><h2>Candidato</h2><p id="candidate"></p><p id="metadata" class="sub"></p></section>
<p>Etiqueta: <strong id="selection"></strong></p>
<button data-label="relevant">Pertinente</button><button data-label="irrelevant">Descartado</button><button data-label="uncertain">Incierto</button>
<p class="sub">Pertinente = merece revisión de equivalencia. Incierto = falta evidencia. No juzgado no equivale a descartado.</p>
<button id="prev">Anterior</button><button id="next">Siguiente</button><button id="pending">Próximo sin revisar</button>
<section><h2>Guardar o reanudar</h2><button id="save">Descargar etiquetas JSON</button><p><label for="resume">Importar etiquetas del mismo paquete</label></p><input id="resume" type="file" accept=".json,application/json"><p id="status" role="status"></p></section>
<script id="review-data" type="application/json">%s</script><script>%s</script></body></html>""" % (csp, STYLE, payload, SCRIPT)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--packet", required=True)
    p.add_argument("--output", required=True)
    args = p.parse_args()
    try:
        import os
        page = render(read(args.packet, PACKET_MAX))
        # Exclusive output: never overwrite a previously generated review page.
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(page)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError, OSError):
        p.exit(1, "Private review page refused; inspect local inputs.\n")


if __name__ == "__main__":
    main()
