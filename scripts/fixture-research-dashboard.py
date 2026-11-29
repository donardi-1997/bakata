"""Create only a disposable dashboard fixture for browser QA."""
from contextlib import closing
from pathlib import Path
import json
import sys

from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_dashboard import export
from test_research_local_census import raw,NOW

root=Path(sys.argv[1])
if not root.is_absolute() or any(root.iterdir()):
    raise ValueError("Fresh private QA directory required")
with closing(LocalHistory.initialize(root/"history.sqlite")) as h:
    for n,count in ((1,3),(2,2)):
        at=NOW+n*10
        name=f"fixture-browser-{n}"
        with closing(LocalReceipts.initialize(root/(name+".sqlite"))) as r:
            c=LocalCensus(r,name)
            c.initialize(max_page=1)
            p=c.start_window(last=1,until=at+600,now=at,operator="ci",source_ref="fixture-browser")
            a=c.reserve(1,now=at)["attempt"]
            data=json.loads(raw(p,1,at,count=count))
            for row in data["rows"]:
                ident=row["external_id"]
                row.update(title={"1":"Organizador","2":"<img src=x onerror=alert(1)>","3":"Botella"}[ident],
                           sku="SKU-"+ident,categories=["Hogar"])
                if n==2 and ident=="1": row.update(base_price="8000",simple_stock=0)
            c.persist(1,a,json.dumps(data).encode(),now=at)
            c.close_window(now=at)
            h.import_census(c,now=at)
export(root/"history.sqlite",root/"panel.html",now=NOW+20)
