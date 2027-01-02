<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

require_once __DIR__.'/AdminNavigation.php';

/**
 * Server-side, dependency-free SVG charts for Bakatá Intelligence admin pages.
 *
 * No JavaScript, no external requests. Every chart is an SVG with role="img",
 * a <title>/<desc> pair and a visually hidden data table, so screen readers and
 * forced-colors modes get the same facts. All text is escaped here.
 */
final class AdminCharts
{
    public const TONES=['primary','accent','success','warning','error','muted'];
    private static int $seq=0;

    private static function e(string $v): string { return htmlspecialchars($v,ENT_QUOTES|ENT_SUBSTITUTE,'UTF-8'); }
    private static function id(string $prefix): string { self::$seq++; return 'bk-'.$prefix.'-'.self::$seq; }
    private static function tone(string $tone): string { return in_array($tone,self::TONES,true)?$tone:'primary'; }
    private static function num(float $v): string { return rtrim(rtrim(number_format($v,1,'.',''),'0'),'.'); }

    /** Compact Colombian money label from minor units: $45,9 mil, $1,2 M. */
    public static function money(int $minor): string
    {
        $cop=$minor/100;
        if ($cop>=1000000) { return '$'.str_replace('.',',',self::num($cop/1000000)).' M'; }
        if ($cop>=1000) { return '$'.str_replace('.',',',self::num($cop/1000)).' mil'; }
        return '$'.number_format($cop,0,',','.');
    }

    private static function table(string $caption,array $head,array $rows): string
    {
        $h='<table class="screen-reader-text"><caption>'.self::e($caption).'</caption><thead><tr>';
        foreach ($head as $c) { $h.='<th scope="col">'.self::e($c).'</th>'; }
        $h.='</tr></thead><tbody>';
        foreach ($rows as $r) {
            $h.='<tr>';
            foreach ($r as $i=>$c) { $h.=$i===0?'<th scope="row">'.self::e((string)$c).'</th>':'<td>'.self::e((string)$c).'</td>'; }
            $h.='</tr>';
        }
        return $h.'</tbody></table>';
    }

    private static function open(string $id,int $w,int $h,string $title,string $desc): string
    {
        return '<svg class="bk-chart__svg" viewBox="0 0 '.$w.' '.$h.'" role="img" aria-labelledby="'.$id.'-t '.$id.'-d" '
            .'preserveAspectRatio="xMinYMin meet" focusable="false"><title id="'.$id.'-t">'.self::e($title).'</title>'
            .'<desc id="'.$id.'-d">'.self::e($desc).'</desc>';
    }

    /** Horizontal bars. $items: list of ['label'=>string,'value'=>int,'tone'=>string,'display'=>?string]. */
    public static function bars(string $title,array $items,string $desc=''): string
    {
        $items=array_values(array_filter($items,static fn($i)=>is_array($i) && is_int($i['value']??null) && $i['value']>=0));
        $id=self::id('bars');
        if ($items===[]) { return '<figure class="bk-chart bk-chart--empty"><figcaption>'.self::e($title).'</figcaption><p>Sin datos.</p></figure>'; }
        // Semantic HTML list: crisp at any width, readable by screen readers without a fallback table.
        $max=max(1,max(array_column($items,'value')));
        $h='<figure class="bk-chart bk-chart--bars" aria-labelledby="'.$id.'"><figcaption id="'.$id.'">'.self::e($title).'</figcaption>'
            .($desc!==''?'<p class="bk-muted">'.self::e($desc).'</p>':'').'<ul class="bk-bars">';
        foreach ($items as $i) {
            $pct=$i['value']===0?0:max(1.5,round(100*$i['value']/$max,1));
            $h.='<li class="bk-bars__row"><span class="bk-bars__label">'.self::e((string)$i['label']).'</span>'
                .'<span class="bk-bars__track" aria-hidden="true"><span class="bk-bars__fill bk-tone-'.self::tone((string)($i['tone']??'primary')).'" style="width:'.$pct.'%"></span></span>'
                .'<strong class="bk-bars__value">'.self::e($i['display']??(string)$i['value']).'</strong></li>';
        }
        return $h.'</ul></figure>';
    }

    /** Price ranges: list of ['label'=>string,'min'=>int,'median'=>int,'max'=>int] in minor units. */
    public static function ranges(string $title,array $items,string $desc=''): string
    {
        $items=array_values(array_filter($items,static fn($i)=>is_int($i['min']??null) && is_int($i['median']??null)
            && is_int($i['max']??null) && $i['min']>0 && $i['min']<=$i['median'] && $i['median']<=$i['max']));
        $id=self::id('ranges');
        if ($items===[]) { return '<figure class="bk-chart bk-chart--empty"><figcaption>'.self::e($title).'</figcaption><p>Sin precios de mercado.</p></figure>'; }
        $lo=min(array_column($items,'min')); $hi=max(array_column($items,'max'));
        $span=max(1,$hi-$lo); $label=260; $width=1000; $plot=$width-$label-40; $row=32; $axis=28;
        $height=count($items)*$row+$axis+10;
        $x=static fn(int $v):int=>$label+(int)round($plot*($v-$lo)/$span);
        $svg=self::open($id,$width,$height,$title,$desc!==''?$desc:'Rango de precios observados por candidato: mínimo, mediana y máximo.');
        for ($t=0;$t<=4;$t++) {
            $v=$lo+(int)round($span*$t/4); $tx=$x($v);
            $svg.='<line class="bk-chart__grid" x1="'.$tx.'" y1="0" x2="'.$tx.'" y2="'.($height-$axis).'"/>'
                .'<text class="bk-chart__axis" x="'.$tx.'" y="'.($height-8).'" text-anchor="middle">'.self::e(self::money($v)).'</text>';
        }
        foreach ($items as $n=>$i) {
            $y=$n*$row+16;
            $svg.='<text class="bk-chart__label" x="'.($label-8).'" y="'.($y+4).'" text-anchor="end">'.self::e(mb_strimwidth((string)$i['label'],0,30,'…','UTF-8')).'</text>'
                .'<line class="bk-chart__range" x1="'.$x($i['min']).'" y1="'.$y.'" x2="'.max($x($i['max']),$x($i['min'])+2).'" y2="'.$y.'"/>'
                .'<circle class="bk-chart__end" cx="'.$x($i['min']).'" cy="'.$y.'" r="4"/><circle class="bk-chart__end" cx="'.$x($i['max']).'" cy="'.$y.'" r="4"/>'
                .'<circle class="bk-chart__median" cx="'.$x($i['median']).'" cy="'.$y.'" r="7"/>';
        }
        $svg.='</svg>';
        $rows=array_map(static fn($i)=>[(string)$i['label'],self::money($i['min']),self::money($i['median']),self::money($i['max'])],$items);
        return '<figure class="bk-chart bk-chart--ranges"><figcaption>'.self::e($title).'</figcaption>'.$svg
            .'<p class="bk-chart__legend"><span class="bk-key bk-key--median"></span>Mediana <span class="bk-key bk-key--range"></span>Mínimo – máximo</p>'
            .self::table($title,['Candidato','Mínimo','Mediana','Máximo'],$rows).'</figure>';
    }

    /** Donut with HTML legend. $segments: list of ['label','value'=>int,'tone']. */
    public static function donut(string $title,array $segments,string $center=''): string
    {
        $segments=array_values(array_filter($segments,static fn($s)=>is_int($s['value']??null) && $s['value']>0));
        $total=array_sum(array_column($segments,'value'));
        $id=self::id('donut');
        if ($total===0) { return '<figure class="bk-chart bk-chart--empty"><figcaption>'.self::e($title).'</figcaption><p>Sin datos.</p></figure>'; }
        $r=60; $c=2*M_PI*$r; $offset=0.0;
        $svg=self::open($id,180,180,$title,$title.': '.implode(', ',array_map(static fn($s)=>$s['label'].' '.$s['value'],$segments)));
        $svg.='<circle class="bk-chart__track-ring" cx="90" cy="90" r="'.$r.'" fill="none" stroke-width="26"/>';
        foreach ($segments as $s) {
            $len=$c*$s['value']/$total;
            $svg.='<circle class="bk-chart__ring bk-tone-'.self::tone((string)($s['tone']??'primary')).'" cx="90" cy="90" r="'.$r.'" fill="none" stroke-width="26" '
                .'stroke-dasharray="'.round($len,2).' '.round($c-$len,2).'" stroke-dashoffset="'.round(-$offset,2).'" transform="rotate(-90 90 90)"/>';
            $offset+=$len;
        }
        $svg.='<text class="bk-chart__center" x="90" y="88" text-anchor="middle">'.self::e($center!==''?$center:(string)$total).'</text>'
            .'<text class="bk-chart__center-sub" x="90" y="108" text-anchor="middle">total</text></svg>';
        $legend='<ul class="bk-legend">';
        foreach ($segments as $s) {
            $legend.='<li><span class="bk-key bk-tone-'.self::tone((string)($s['tone']??'primary')).'"></span>'.self::e((string)$s['label'])
                .' <strong>'.self::e((string)$s['value']).'</strong> <span class="bk-muted">('.self::e(self::num(100*$s['value']/$total)).'%)</span></li>';
        }
        $legend.='</ul>';
        return '<figure class="bk-chart bk-chart--donut"><figcaption>'.self::e($title).'</figcaption><div class="bk-donut">'.$svg.$legend.'</div></figure>';
    }

    /** Pipeline diagram. $steps: list of ['label','detail','state'=>'ok'|'pending'|'blocked']. */
    public static function flow(string $title,array $steps): string
    {
        // Ordered HTML list: wraps onto several rows and keeps text legible at any width.
        $id=self::id('flow');
        $icons=['ok'=>'✓','pending'=>'…','blocked'=>'✕'];
        $labels=['ok'=>'operativo','pending'=>'pendiente','blocked'=>'bloqueado'];
        $h='<figure class="bk-chart bk-chart--flow" aria-labelledby="'.$id.'"><figcaption id="'.$id.'">'.self::e($title).'</figcaption><ol class="bk-flow">';
        $steps=array_values($steps);
        foreach ($steps as $k=>$s) {
            $state=in_array($s['state']??'',['ok','pending','blocked'],true)?$s['state']:'pending';
            $h.='<li class="bk-flow__step bk-flow--'.$state.'"><span class="bk-flow__head"><strong class="bk-flow__label">'.self::e((string)$s['label']).'</strong>'
                .'<span class="bk-flow__icon" aria-hidden="true">'.$icons[$state].'</span></span>'
                .'<span class="bk-flow__detail">'.self::e((string)($s['detail']??'')).'</span>'
                .'<span class="screen-reader-text">Estado: '.$labels[$state].'</span></li>';
            if ($k<count($steps)-1) { $h.='<li class="bk-flow__arrow" aria-hidden="true">→</li>'; }
        }
        return $h.'</ol></figure>';
    }

    /** KPI cards. $cards: list of ['label','value','hint','tone']. */
    public static function kpis(array $cards): string
    {
        $h='<div class="bk-kpis">';
        foreach ($cards as $c) {
            $h.='<div class="bk-kpi bk-tone-'.self::tone((string)($c['tone']??'primary')).'"><span class="bk-kpi__label">'.self::e((string)$c['label']).'</span>'
                .'<strong class="bk-kpi__value">'.self::e((string)$c['value']).'</strong>'
                .(isset($c['hint'])&&$c['hint']!==''?'<span class="bk-kpi__hint">'.self::e((string)$c['hint']).'</span>':'').'</div>';
        }
        return $h.'</div>';
    }

    /** Read-only filter shortcuts. URLs are generated by the calling admin panel. */
    public static function queueLinks(string $label,array $cards): string
    {
        $h='<nav class="bk-queue-links" aria-label="'.self::e($label).'">';
        foreach ($cards as $c) {
            $h.='<a class="bk-queue-link bk-tone-'.self::tone($c['tone']??'primary').'" href="'.self::e($c['url']).'">'
                .'<span class="bk-queue-link__label">'.self::e($c['label']).'</span>'
                .'<strong class="bk-queue-link__value">'.self::e((string)$c['value']).'</strong>'
                .'<span class="bk-queue-link__hint">'.self::e($c['hint']??'Ver resultados').'</span></a>';
        }
        return $h.'</nav>';
    }

    public static function badge(string $text,string $tone='muted'): string
    {
        return '<span class="bk-badge bk-tone-'.self::tone($tone).'">'.self::e($text).'</span>';
    }

    /** Empty state card shared by Intelligence panels. */
    public static function emptyState(string $title,string $text=''): string
    {
        $h='<div class="bk-empty-state" role="status"><h3>'.self::e($title).'</h3>';
        if ($text!=='') { $h.='<p>'.self::e($text).'</p>'; }
        return $h.'</div>';
    }

    /** WordPress notice. Tones: success|warning|error|info; unknown falls back to info. */
    public static function notice(string $tone,string $text): string
    {
        $tone=in_array($tone,['success','warning','error','info'],true)?$tone:'info';
        $role=$tone==='error'?'alert':'status';
        return '<div class="notice notice-'.$tone.'" role="'.$role.'"><p>'.self::e($text).'</p></div>';
    }

    /** Compact module switcher followed by tabs for the active module only. */
    public static function navigation(string $current, callable $url, ?callable $can=null): string
    {
        $group=AdminNavigation::group($current);
        $groups=AdminNavigation::groups($can);
        if ($group===null || !isset($groups[$group][$current])) return '';
        $html='<nav class="bk-workspace-nav" aria-label="Módulos de Intelligence"><div class="bk-workspace-nav__group"><ul class="bk-workspace-nav__links">';
        foreach (AdminNavigation::modules($can) as $label=>$slug) {
            $active=$label===$group;
            $single=count($groups[$label])===1;
            $html.='<li><a class="bk-workspace-nav__link'.($active?' bk-module-active':'').'" href="'.self::e($url($slug)).'"'
                .($active&&$single?' aria-current="page"':'').'>'.self::e($label).'</a></li>';
        }
        $html.='</ul></div></nav>';
        if (count($groups[$group])===1) return $html;
        $html.='<nav class="bk-workspace-nav bk-workspace-tabs" aria-label="'.self::e('Secciones de '.$group).'"><div class="bk-workspace-nav__group"><ul class="bk-workspace-nav__links">';
        foreach ($groups[$group] as $slug=>$name) {
            $html.='<li><a class="bk-workspace-nav__link" href="'.self::e($url($slug)).'"'
                .($slug===$current?' aria-current="page"':'').'>'.self::e($name).'</a></li>';
        }
        return $html.'</ul></div></nav>';
    }

    /**
     * Page header band, module navigation and section tabs shared by all Intelligence pages. The first
     * two can be folded away (intelligence-admin.js); the tabs row then carries a copy of the status.
     * $sections replaces the module's own tabs for a page that brings its own. Print it directly inside .wrap.
     */
    public static function header(string $title,string $lead,string $status='',string $sections=''): string
    {
        $page=$_GET['page']??'';
        $nav=is_string($page) && function_exists('admin_url')
            ? self::navigation($page,static fn(string $slug):string=>admin_url('admin.php?page='.$slug),
                function_exists('current_user_can')?static fn(string $cap):bool=>current_user_can($cap):null) : '';
        $tabsAt=strpos($nav,'<nav class="bk-workspace-nav bk-workspace-tabs"');
        if ($tabsAt!==false) { if ($sections==='') $sections=substr($nav,$tabsAt); $nav=substr($nav,0,$tabsAt); }
        $controls='bk-menu-header'.($nav!==''?' bk-menu-modules':'');
        $nav=str_replace('<nav class="bk-workspace-nav"','<nav id="bk-menu-modules" class="bk-workspace-nav"',$nav);
        // Runs before the page is painted, so nothing flashes or jumps. Undone if the menu script never starts.
        return "<script>(()=>{const a=document.currentScript.parentElement;a.classList.add('has-bk-menu');"
            ."try{if(localStorage.getItem('bkwa:menu-collapsed')==='1')a.classList.add('is-menu-collapsed')}catch{}"
            ."document.addEventListener('DOMContentLoaded',()=>{if(!a.dataset.bkMenuReady)a.classList.remove('has-bk-menu','is-menu-collapsed')})})();</script>"
            .'<header id="bk-menu-header" class="bk-intel__header"><div><p class="bk-intel__eyebrow">Bakatá Intelligence</p><h1>'.self::e($title).'</h1>'
            .'<p class="bk-intel__lead">'.self::e($lead).'</p></div>'.($status!==''?'<div class="bk-intel__status">'.$status.'</div>':'').'</header>'
            // WordPress moves admin notices after this marker instead of into the first <h1>.
            .'<hr class="wp-header-end">'.$nav
            .'<div class="bk-menu-bar">'.$sections
            .($status!==''?'<div class="bk-menu-bar__status">'.$status.'</div>':'')
            .'<button type="button" class="bk-menu-toggle" data-bk-menu aria-expanded="true" aria-controls="'.$controls.'">'
            .'<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false"><path d="M5 12l5-5 5 5"/></svg>'
            .'<span class="bk-menu-toggle__hide">Ocultar menú</span><span class="bk-menu-toggle__show">Mostrar menú</span></button></div>';
    }
}
