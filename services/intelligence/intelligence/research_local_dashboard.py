"""Standalone, private HTML dashboard for synthetic local history.

No HTTP server, external assets, network requests, commercial writes or live
supplier access. Filters operate on the exported page; SQL filters/pagination
are explicit CLI arguments. One consistent read snapshot per document.
"""
import argparse
import base64
import hashlib
from html import escape
import os
from pathlib import Path
import time
from datetime import datetime,timezone

from .research_local_receipts import LocalReceipts
from .research_local_report import read_snapshot,overview,products,timeline
from .research_receipts import timestamp
from .research_local_quality import quality

MAX_EXPORT=4*1024*1024
TIMELINE_LIMIT=10
LABELS={"new":"Nuevo","changed":"Modificado","unchanged":"Sin cambios",
        "reappeared":"Reaparición","not-observed":"No observado"}
FIELDS={"base_price":"Precio base reportado","suggested_price":"Precio sugerido",
        "simple_stock":"Stock simple","title":"Nombre","sku":"SKU","type":"Tipo",
        "warehouse":"Bodega","categories":"Categorías"}
CSS="""
:root{color-scheme:light;font-family:system-ui,sans-serif;color:#1f3a37;background:#f5f4ef}
*{box-sizing:border-box}body{margin:0}main{max-width:1280px;margin:auto;padding:24px}
header{border-bottom:1px solid #d5ddd5;padding-bottom:16px}h1{margin:0;font-size:1.8rem}
h2{font-size:1.15rem;margin:0 0 14px}p{line-height:1.5;margin:8px 0}
small,.muted{color:#50645e}.warning{background:#fff4db;border-left:4px solid #946200;padding:12px;margin:16px 0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:12px;margin:20px 0}
.kpi,section{background:white;border:1px solid #d5ddd5;border-radius:12px;padding:18px}
.kpi strong{display:block;font-size:1.65rem;font-variant-numeric:tabular-nums;margin-top:8px}
section{margin:16px 0}.toolbar{display:flex;gap:12px;flex-wrap:wrap;align-items:end;margin-bottom:12px}
label{display:grid;gap:4px;font-size:.85rem}input,select{font:inherit;border:1px solid #81928a;border-radius:6px;padding:8px;background:white;color:inherit}
input:focus,select:focus,summary:focus{outline:2px solid #356b59;outline-offset:2px}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:.86rem}
th,td{text-align:left;padding:10px 8px;border-bottom:1px solid #e1e6df;vertical-align:top}
th{background:#eff3ee;white-space:nowrap}td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
td.name{min-width:170px;max-width:280px;overflow-wrap:anywhere}summary{cursor:pointer;color:#245e4c;font-weight:600}
details{min-width:160px}details p{font-size:.83rem;overflow-wrap:anywhere}
.event{border-left:2px solid #8ca49a;padding-left:8px;margin:10px 0}
.pill{display:inline-block;border:1px solid #a8bcb3;border-radius:15px;padding:3px 8px;font-size:.78rem}
.stale{color:#865500}.bar{width:100%;height:12px}progress{accent-color:#356b59;width:100%;height:14px}
footer{font-size:.8rem;color:#50645e;padding:16px 0}a{color:inherit}
@media(max-width:600px){main{padding:12px}section{padding:12px}h1{font-size:1.5rem}}
"""
JS="""
'use strict';
const query=document.getElementById('query');
const presence=document.getElementById('presence');
const rows=Array.from(document.querySelectorAll('tr[data-product]'));
function filter(){
  const q=query.value.trim().toLocaleLowerCase('es');
  let visible=0;
  for(const row of rows){
    const text=row.querySelector('.searchable').textContent.toLocaleLowerCase('es');
    const ok=(!q||text.includes(q))&&(presence.value==='all'||row.dataset.presence===presence.value);
    row.hidden=!ok;
    if(ok)visible++;
  }
  document.getElementById('visible').textContent=String(visible)+' de '+String(rows.length)+' filas exportadas';
}
query.addEventListener('input',filter);
presence.addEventListener('change',filter);
filter();
"""


def e(value):
    return escape(str(value),quote=True)


def dt(value):
    return datetime.fromtimestamp(value,timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def fmt(value):
    if value is None: return "No reportado"
    if isinstance(value,list): return ", ".join(str(x) for x in value) or "Sin categorías"
    return str(value)


def hash_source(value):
    return base64.b64encode(hashlib.sha256(value.encode()).digest()).decode()


def cell(value,cls=""):
    return '<td class="'+e(cls)+'">'+e(value)+'</td>'


def metric(label,value):
    return '<div class="kpi"><small>'+e(label)+'</small><strong>'+e(f"{value:,}".replace(",","."))+'</strong></div>'


def product_row(item,events):
    row=item["last_observation"]
    ident=item["id"]
    status=item["presence"]
    display_status="Observado" if status=="observed" else "No observado"
    freshness="≤24 h" if item["fresh_observation"] else ">24 h"
    details=[]
    for event in events["items"]:
        detail=event["detail"]
        fields=detail.get("changed_fields",[])
        before=detail.get("before") or {}
        after=detail.get("after") or {}
        text="".join('<p>'+e(FIELDS.get(k,k))+': '+e(fmt(before.get(k)))+' → '+e(fmt(after.get(k)))+'</p>' for k in fields)
        if not text: text='<p class="muted">Sin diferencias de campos registradas.</p>'
        details.append('<div class="event"><strong>'+e(LABELS[event["kind"]])+'</strong><p class="muted">'+e(dt(event["captured_at"]))+' · '+e(event["census"])+'</p>'+text+'</div>')
    more='<p class="muted">Existen más eventos; consulte timeline por CLI.</p>' if events["next_offset"] is not None else ''
    details_html='<details><summary>Historial ('+str(len(details))+')</summary><p class="muted">Eventos retenidos; puede faltar detalle compactado.</p>'+("".join(details) or "<p>Sin eventos retenidos.</p>")+more+'</details>'
    return ('<tr data-product="1" data-presence="'+e(status)+'">'
        '<td class="name searchable"><strong>'+e(row.get("title",""))+'</strong><br><small>ID '+e(ident)+' · SKU '+e(row.get("sku",""))+'</small></td>'
        +cell(fmt(row.get("categories")))+cell(fmt(row.get("base_price")),"num")
        +cell(fmt(row.get("suggested_price")),"num")+cell(fmt(row.get("simple_stock")),"num")
        +'<td><span class="pill">'+e(display_status)+'</span><br><small class="'+("muted" if item["fresh_observation"] else "stale")+'">'+e(freshness)+'</small></td>'
        +cell(dt(item["last_at"]))+'<td>'+details_html+'</td></tr>')


def render(db,*,now,query="",presence="all",limit=25,offset=0):
    timestamp(now)
    report=overview(db,now=now)
    diagnostics=quality(db,now=now,summary=report)
    page=products(db,now=now,query=query,presence=presence,limit=limit,offset=offset)
    p=report["products"]
    h=report["history"]
    latest=report["latest_round"]
    kpis="".join(metric(label,value) for label,value in (
        ("IDs conocidos",p["known_ids"]),("Última presencia observada",p["last_presence_observed"]),
        ("Última presencia no observada",p["last_presence_not_observed"]),
        ("Observaciones >24 h",p["observation_older_than_24h"]),
        ("Stock positivo reciente",p["recent_observed_positive_stock"]),
        ("Stock cero reciente",p["recent_observed_zero_stock"]),
        ("Stock desconocido reciente",p["recent_observed_unknown_stock"]),
        ("Eventos retenidos",h["retained_events"])))
    rows=[]
    for item in page["items"]:
        events=timeline(db,item["id"],now=now,limit=TIMELINE_LIMIT)
        rows.append(product_row(item,events))
    body="".join(rows) or '<tr><td colspan="8">No hay productos en esta página.</td></tr>'
    quality_labels={"missing_sku":"SKU vacío","missing_warehouse":"Bodega vacía","missing_categories":"Sin categorías",
        "missing_base_price":"Precio base no reportado","missing_suggested_price":"Precio sugerido no reportado",
        "zero_base_price":"Precio base cero","zero_suggested_price":"Precio sugerido cero",
        "suggested_below_base":"Sugerido inferior al base","unknown_stock":"Stock no reportado",
        "unresolved_type":"Tipo no resuelto","stale_observation":"Observación >24 h",
        "last_presence_not_observed":"Última presencia no observada","duplicate_sku_exact":"SKU exacto repetido"}
    quality_rows="".join("<tr>"+cell(quality_labels[r["rule"]])+cell(r["count"],"num")
        +cell("—" if r["percent"] is None else f'{r["percent"]:.2f}%',"num")
        +cell(", ".join(r["example_ids"]) or "—")+"</tr>" for r in diagnostics["rules"])
    round_rows=[]
    for r in reversed(report["rounds"]):
        s=r["summary"]
        round_rows.append("<tr>"+cell(dt(r["last_at"]))+cell(r["census"])+cell("Página terminal observada" if s["absence_assessed"] else "Límite de páginas")
            +"".join(cell(s[k],"num") for k in ("observed","new","changed","reappeared","not_observed","price_changes","stock_changes"))
            +cell(r["retained_events"],"num")+cell(r["unretained_unchanged"],"num")+"</tr>")
    round_html="".join(round_rows) or '<tr><td colspan="12">No hay rondas importadas.</td></tr>'
    csp="default-src 'none'; script-src 'sha256-"+hash_source(JS)+"'; style-src 'sha256-"+hash_source(CSS)+"'; base-uri 'none'; form-action 'none'; object-src 'none'; connect-src 'none'"
    capacity=h["capacity_bytes"]
    used=h["database_bytes"]
    page_note=f"Filtro SQL: {query or 'todos'} · presencia: {presence} · desplazamiento: {offset} · límite: {limit}."
    next_note=f" Siguiente página: exportar con --offset {page['next_offset']}." if page["next_offset"] is not None else " Última página de esta consulta."
    latest_note=("Última ronda: "+latest["census"]+" · "+dt(latest["last_at"])) if latest else "Sin rondas importadas."
    doc=('<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="'+e(csp)+'"><meta name="referrer" content="no-referrer">'
        '<title>Bakatá Intelligence · Laboratorio</title><style>'+CSS+'</style></head><body><main>'
        '<header><small>BAKATÁ / INTELIGENCIA COMERCIAL</small><h1>Explorador del catálogo</h1><p class="muted">Instantánea local · '+e(dt(now))+'</p></header>'
        '<p class="warning"><strong>Laboratorio sintético · solo lectura.</strong> Cobertura del proveedor no verificada. Stock y precios son observaciones, no disponibilidad actual ni costos confirmados. Una ausencia no equivale a una baja.</p>'
        '<div class="kpis">'+kpis+'</div>'
        '<section><h2>Historial y almacenamiento</h2><p>'+e(latest_note)+'</p><p>'+e(f"{used/1048576:.2f} / {capacity/1048576:.0f} MiB")+' · '+e(f"{100*used/capacity:.1f}%")+'</p>'
        '<progress aria-label="Capacidad histórica utilizada" value="'+str(used)+'" max="'+str(capacity)+'"></progress>'
        '<p class="muted">Rondas: '+str(h["rounds"])+' · Observaciones sin cambios no retenidas: '+str(h["unretained_unchanged"])+'. La causa de faltantes requiere verificar el manifiesto por separado.</p></section>'
        '<section><h2>Calidad de datos</h2><p>'+e(str(diagnostics["products_with_flags"])+" de "+str(diagnostics["products_scanned"])+" IDs conocidos con al menos una señal.")+'</p>'
        '<p class="muted">Señales superpuestas sobre la última observación de todos los IDs. No son una puntuación de confiabilidad ni confirman rentabilidad.</p>'
        '<div class="scroll"><table><thead><tr><th scope="col">Señal</th><th scope="col">IDs</th><th scope="col">Porcentaje</th><th scope="col">Ejemplos (ID)</th></tr></thead><tbody>'+quality_rows+'</tbody></table></div></section>'
        '<section><h2>Productos</h2><p class="muted">'+e(page_note+next_note)+'</p>'
        '<div class="toolbar"><label>Buscar en esta página<input id="query" type="search" maxlength="120" autocomplete="off" placeholder="Nombre, ID o SKU"></label>'
        '<label>Presencia<select id="presence"><option value="all">Todas</option><option value="observed">Observado</option><option value="not-observed">No observado</option></select></label>'
        '<p id="visible" role="status" aria-live="polite">'+str(len(rows))+' filas exportadas</p></div>'
        '<noscript><p>Los filtros de página requieren JavaScript; el contenido sigue disponible.</p></noscript>'
        '<div class="scroll"><table><thead><tr>'+''.join('<th scope="col">'+e(k)+'</th>' for k in ("Producto","Categorías","Precio base","Precio sugerido","Stock","Presencia / antigüedad","Última observación","Historial"))+'</tr></thead><tbody>'+body+'</tbody></table></div></section>'
        '<section><h2>Rondas de observación</h2><p class="muted">Los conteos originales se conservan después de compactar; precio y stock pueden cambiar en el mismo producto.</p>'
        '<div class="scroll"><table><thead><tr>'+''.join('<th scope="col">'+e(k)+'</th>' for k in ("Fecha","Censo","Finalización","Observados","Nuevos","Modificados","Reapariciones","No observados","Cambios precio","Cambios stock","Retenidos","Sin cambios no retenidos"))+'</tr></thead><tbody>'+round_html+'</tbody></table></div></section>'
        '<footer>Informe local privado. No se conecta a WordPress, Dropi ni AWS. No tiene acciones de escritura.</footer>'
        '</main><script>'+JS+'</script></body></html>')
    raw=doc.encode("utf-8")
    if len(raw)>MAX_EXPORT:
        raise ValueError("HTML exceeds bounded export")
    return raw


def export(path,output,*,now,query="",presence="all",limit=25,offset=0):
    target=LocalReceipts._path(Path(output))
    if target.suffix.lower()!=".html" or target.exists():
        raise ValueError("New private HTML output required")
    with read_snapshot(path) as db:
        raw=render(db,now=now,query=query,presence=presence,limit=limit,offset=offset)
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    dirfd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
    try: os.fsync(dirfd)
    finally: os.close(dirfd)
    return {"bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest(),"provider_queries":0}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True,type=Path)
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--query",default="")
    p.add_argument("--presence",choices=("all","observed","not-observed"),default="all")
    p.add_argument("--limit",type=int,default=25)
    p.add_argument("--offset",type=int,default=0)
    a=p.parse_args()
    print(export(a.db,a.output,now=int(time.time()),query=a.query,presence=a.presence,limit=a.limit,offset=a.offset))


if __name__=="__main__": main()
