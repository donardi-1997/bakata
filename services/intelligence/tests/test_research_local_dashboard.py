from contextlib import closing
from pathlib import Path
import hashlib
import json
import stat
import tempfile
import unittest
from html.parser import HTMLParser

from intelligence.research_local_dashboard import export,render,CSS,JS,hash_source
from intelligence.research_local_report import read_snapshot
from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_retention import file_hash
from test_research_local_census import raw,NOW


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags=[]
    def handle_starttag(self,tag,attrs):
        self.tags.append((tag,dict(attrs)))


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"history.sqlite"
        self.out=self.root/"report.html"
        self.h=LocalHistory.initialize(self.path)
        self.addCleanup(self.h.close)

    def round(self,n,count,*,title="Synthetic product",price="7000",stock=5):
        at=NOW+n*10
        name=f"fixture-dashboard-{n}"
        with closing(LocalReceipts.initialize(self.root/(name+".sqlite"))) as r:
            c=LocalCensus(r,name)
            c.initialize(max_page=1)
            p=c.start_window(last=1,until=at+600,now=at,operator="ci",source_ref="fixture-dashboard")
            a=c.reserve(1,now=at)["attempt"]
            data=json.loads(raw(p,1,at,count=count))
            for row in data["rows"]:
                row.update(title=title,base_price=price,simple_stock=stock)
            c.persist(1,a,json.dumps(data).encode(),now=at)
            c.close_window(now=at)
            self.h.import_census(c,now=at)

    def test_private_export_read_only_and_history(self):
        self.round(1,3)
        self.round(2,2,price="8000",stock=0)
        before=file_hash(self.path)
        result=export(self.path,self.out,now=NOW+20)
        html=self.out.read_text()
        self.assertIn("Explorador del catálogo",html)
        self.assertIn("7000 → 8000",html)
        self.assertIn("No observado",html)
        self.assertIn("Cobertura del proveedor no verificada",html)
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode),0o600)
        self.assertEqual(result["sha256"],file_hash(self.out))
        self.assertEqual(file_hash(self.path),before)
        self.assertNotIn(str(self.root),html)
        with self.assertRaises(ValueError): export(self.path,self.out,now=NOW+20)

    def test_escape_and_no_external_resources(self):
        payload='<img src=x onerror=alert(1)><script>alert(2)</script>'
        self.round(1,1,title=payload)
        export(self.path,self.out,now=NOW+10)
        html=self.out.read_text()
        tags=Tags()
        tags.feed(html)
        self.assertIn("&lt;img",html)
        self.assertNotIn(payload,html)
        self.assertEqual([tag for tag,_ in tags.tags].count("script"),1)
        self.assertEqual([tag for tag,_ in tags.tags].count("style"),1)
        self.assertFalse(any("src" in a or "href" in a or any(k.startswith("on") for k in a) for _,a in tags.tags))
        csp=next(a["content"] for tag,a in tags.tags if tag=="meta" and a.get("http-equiv")=="Content-Security-Policy")
        self.assertIn("connect-src 'none'",csp)
        self.assertIn("sha256-"+hash_source(JS),csp)
        self.assertIn("sha256-"+hash_source(CSS),csp)

    def test_sql_pagination_and_filter(self):
        self.round(1,3)
        self.round(2,2)
        with read_snapshot(self.path) as db:
            html=render(db,now=NOW+20,limit=1).decode()
            self.assertIn("--offset 1",html)
            self.assertEqual(html.count('data-product="1"'),1)
            html=render(db,now=NOW+20,presence="not-observed").decode()
            self.assertEqual(html.count('data-product="1"'),1)
            self.assertIn("ID 3",html)
            self.assertNotIn("ID 1 ·",html)

    def test_empty_and_unsafe_output(self):
        with read_snapshot(self.path) as db:
            self.assertIn("No hay productos",render(db,now=NOW).decode())
        link=self.root/"linked.html"
        link.symlink_to(self.path)
        with self.assertRaises(ValueError): export(self.path,link,now=NOW)
        with self.assertRaises(ValueError): export(self.path,self.root/"bad.txt",now=NOW)
        self.assertFalse(self.out.exists())

    def test_bounded_export(self):
        self.round(1,2)
        from unittest.mock import patch
        with patch("intelligence.research_local_dashboard.MAX_EXPORT",100):
            with self.assertRaises(ValueError): export(self.path,self.out,now=NOW+10)
        self.assertFalse(self.out.exists())

if __name__=="__main__": unittest.main()
