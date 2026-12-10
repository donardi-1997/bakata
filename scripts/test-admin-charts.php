<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/AdminCharts.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCenterPublishedView.php';
use Bakata\Core\Intelligence\AdminCharts as C;

function check(bool $ok,string $label): void { if (!$ok) { throw new RuntimeException('Admin charts assertion failed: '.$label); } }
function xml(string $html): DOMDocument {
    $doc=new DOMDocument();
    check(@$doc->loadXML('<root>'.$html.'</root>')!==false,'well-formed markup');
    return $doc;
}

$evil='<script>alert(1)</script> & "x"';

// Bars: HTML list, escaped labels, proportional widths, empty and negative input handled.
$bars=C::bars($evil,[['label'=>$evil,'value'=>10,'tone'=>'success'],['label'=>'B','value'=>5,'tone'=>'nope'],['label'=>'neg','value'=>-1]]);
check(!str_contains($bars,'<script>') && str_contains($bars,'&lt;script&gt;'),'bars escape');
check(str_contains($bars,'width:100%') && str_contains($bars,'width:50%'),'bar proportions');
check(str_contains($bars,'bk-tone-primary') && !str_contains($bars,'bk-tone-nope'),'unknown tone falls back');
check(substr_count($bars,'bk-bars__row')===2,'negative values dropped');
xml($bars);
check(str_contains(C::bars('t',[]),'Sin datos'),'empty bars');

// Ranges: accessible SVG with title/desc and fallback table; invalid ranges dropped.
$ranges=C::ranges('Precios',[['label'=>$evil,'min'=>2000000,'median'=>4500000,'max'=>9000000],['label'=>'bad','min'=>5,'median'=>1,'max'=>9]]);
check(str_contains($ranges,'role="img"') && str_contains($ranges,'<title id=') && str_contains($ranges,'<desc id='),'svg a11y');
check(substr_count($ranges,'bk-chart__median')===1,'invalid range dropped');
check(str_contains($ranges,'class="screen-reader-text"') && str_contains($ranges,'$45 mil'),'fallback table with money');
check(!str_contains($ranges,'<script>'),'ranges escape');
xml($ranges);

// Donut: segments sum, percentages, zero total.
$donut=C::donut('Estado',[['label'=>'A','value'=>3,'tone'=>'success'],['label'=>'B','value'=>1,'tone'=>'error'],['label'=>'Z','value'=>0]]);
check(substr_count($donut,'bk-chart__ring ')===2 && str_contains($donut,'(75%)') && str_contains($donut,'(25%)'),'donut segments');
xml($donut);
check(str_contains(C::donut('t',[['label'=>'x','value'=>0]]),'Sin datos'),'empty donut');

// Flow: states, arrows between steps, unknown state treated as pending.
$flow=C::flow('Flujo',[['label'=>'A','detail'=>$evil,'state'=>'ok'],['label'=>'B','detail'=>'d','state'=>'weird'],['label'=>'C','detail'=>'d','state'=>'blocked']]);
check(substr_count($flow,'bk-flow__arrow')===2 && str_contains($flow,'bk-flow--ok') && str_contains($flow,'bk-flow--pending') && str_contains($flow,'bk-flow--blocked'),'flow states');
check(!str_contains($flow,'<script>'),'flow escape');
xml($flow);

// KPIs, badges, header and money helper.
$k=C::kpis([['label'=>$evil,'value'=>'40','hint'=>'h','tone'=>'success']]);
check(str_contains($k,'bk-kpi bk-tone-success') && !str_contains($k,'<script>'),'kpis');
check(C::badge($evil,'error')==='<span class="bk-badge bk-tone-error">&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;x&quot;</span>','badge');
check(str_contains(C::header('T',$evil),'<h1>T</h1>') && !str_contains(C::header('T',$evil),'<script>'),'header');
check(C::money(4590000)==='$45,9 mil' && C::money(120000000)==='$1,2 M' && C::money(90000)==='$900','money');

// The registry is the shared source for header, home and stylesheet membership.
// Pin the supported page set independently, so accidental route loss fails CI.
$registry=\Bakata\Core\Intelligence\AdminNavigation::class;
$expected=['bakata-intelligence','bakata-visible-catalog','bakata-catalog-capture','bakata-funnel','bakata-market',
    'bakata-alert-dashboard','bakata-catalog-review','bakata-commercial-center','bakata-operational-center',
    'bakata-marketing-center','bakata-marketing-portfolio','bakata-analytics','bakata-dropi-connection'];
check($registry::pages()===$expected,'registry preserves all routes and order');
$groupPages=[];
foreach ($registry::groups() as $links) foreach ($links as $slug=>$label) {
    check(!isset($groupPages[$slug]) && $label!=='','unique named navigation destination');
    $groupPages[$slug]=$label;
}
check(array_keys($groupPages)===$expected,'header groups match registry');
$homePages=[];
$workspaces=$registry::workspaces();
check(array_keys($workspaces)===['Catálogo','Embudo','Mercado','Rentabilidad','Experimentos','Rendimiento'],'six home workspaces');
foreach ($workspaces as $routes) foreach ($routes as $slug=>$route) {
    check(!isset($homePages[$slug]) && $registry::contains($slug),'unique home destination in registry');
    check($route['title']!=='' && $route['description']!=='' && is_bool($route['direct']),'home metadata complete');
    $homePages[$slug]=$route;
}
check(array_keys($homePages)===array_slice($expected,1,-1),'home excludes only summary and configuration');
check($homePages['bakata-market']['reader']===\Bakata\Core\Intelligence\MarketPublishedView::class,'market reader preserved');
check($homePages['bakata-catalog-review']['reader']===\Bakata\Core\Intelligence\CatalogReviewPublishedView::class,'catalog reader preserved');
check($homePages['bakata-alert-dashboard']['reader']===\Bakata\Core\Intelligence\AlertDashboardPublishedView::class,'alert reader preserved');
check($homePages['bakata-operational-center']['reader']===\Bakata\Core\Intelligence\OperationalPublishedView::class,'operational reader preserved');
check($homePages['bakata-marketing-center']['reader']===\Bakata\Core\Intelligence\MarketingPublishedView::class,'marketing reader preserved');
check($homePages['bakata-funnel']['reader']===\Bakata\Core\Intelligence\FunnelPublishedView::class,'funnel reader preserved');
check($homePages['bakata-marketing-portfolio']['reader']===\Bakata\Core\Intelligence\MarketingPortfolioView::class,'portfolio reader preserved');
check($homePages['bakata-commercial-center']['reader']===\Bakata\Core\Intelligence\CommercialCenterPublishedView::class,'commercial center reader preserved');
$center=\Bakata\Core\Intelligence\CommercialCenterPublishedView::class;
$clock=1796830000;
check($center::project(['as_of'=>gmdate('Y-m-d',$clock)],$clock)['status']==='fresh','commercial center fresh');
check($center::project(null,$clock)['status']==='missing','commercial center missing');
check($center::project(['as_of'=>'2026-01-01'],$clock)['status']==='stale','commercial center stale');
check($center::project(['as_of'=>'2026-13-01'],$clock)['status']==='invalid','commercial center invalid');
check($center::project(['as_of'=>gmdate('Y-m-d',$clock+86400)],$clock)['status']==='invalid','commercial center future');
foreach ($expected as $slug) {
    check($registry::contains($slug),'stylesheet membership');
    $doc=xml(C::navigation($slug,static fn(string $s):string=>'/wp-admin/admin.php?page='.$s));
    $xpath=new DOMXPath($doc);
    $active=$xpath->query('//a[@aria-current="page"]');
    check($active->length===1 && $active->item(0)->getAttribute('href')==='/wp-admin/admin.php?page='.$slug,'exact active destination');
}
foreach (['','unknown','bakata-bcc-inbox','bakata-intelligence-extra','BAKATA-INTELLIGENCE'] as $slug)
    check(!$registry::contains($slug) && C::navigation($slug,static fn(string $s):string=>$s)==='','unknown route excluded');

// Navigation uses fixed slugs, one current page and escaped URL attributes.
$nav=C::navigation('bakata-funnel',static fn(string $slug):string=>'/wp-admin/admin.php?page='.$slug.'&x="test"');
check(substr_count($nav,'aria-current="page"')===1,'one active workspace link');
check(substr_count($nav,'<a ')===13,'all registered workspace pages');
check(str_contains($nav,'Mercado y rentabilidad') && str_contains($nav,'Experimentos') && str_contains($nav,'Configuración'),'commercial navigation groups');
check(substr_count($nav,'page=bakata-dropi-connection')===1,'configuration link preserved');
check(str_contains($nav,'page=bakata-funnel&amp;x=&quot;test&quot;'),'navigation URL escaping');
check(C::navigation('unknown',static fn(string $slug):string=>$slug)==='','unknown page has no navigation');
xml($nav);

// Review queues are links, not action buttons; hostile attributes and text are escaped.
$queues=C::queueLinks('Colas',[['label'=>$evil,'value'=>0,'url'=>'/wp-admin/admin.php?page=x&k="test"','tone'=>'bad']]);
check(str_contains($queues,'bk-tone-primary') && str_contains($queues,'&lt;script&gt;'),'queue text and tone');
check(str_contains($queues,'&amp;k=&quot;test&quot;') && !str_contains($queues,'<script>'),'queue URL escape');
check(str_contains($queues,'>0</strong>') && !str_contains($queues,'<form'),'queue zero and read-only links');
xml($queues);

// Unique ids across charts on one page.
preg_match_all('/id="(bk-[a-z]+-\d+)-t"/',$ranges.$flow.$donut,$m);
check(count($m[1])===count(array_unique($m[1])),'unique chart ids');
echo "Admin charts checks passed.\n";
