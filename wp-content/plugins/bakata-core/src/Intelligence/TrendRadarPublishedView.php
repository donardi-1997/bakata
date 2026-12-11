<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;
require_once __DIR__.'/PrivatePublicationReader.php';

/** Advisory, minimized local projection; no external request or commercial decision. */
final class TrendRadarPublishedView
{
    public const PATH='/run/bakata-trend-radar-view/trend-radar.json';
    public const MAX_BYTES=65536;
    public const MAX_AGE=86400;
    private const STATES=['needs-evidence','priority-for-research','review-local-competition'];
    private const COUNTRIES=['US','ES','MX','BR','GB','DE','CL'];

    public static function enabled(): bool {return getenv('BAKATA_TREND_RADAR_VIEW')==='1';}
    private static function shape(array $v,array $keys): bool {
        return count($v)===count($keys)&&!array_diff_key($v,array_fill_keys($keys,true));
    }
    private static function hex(mixed $v): bool {return is_string($v)&&preg_match('/\A[a-f0-9]{64}\z/D',$v)===1;}
    private static function date(mixed $v): bool {
        if (!is_string($v)) return false;
        $d=\DateTimeImmutable::createFromFormat('!Y-m-d',$v,new \DateTimeZone('UTC'));
        return $d!==false&&$d->format('Y-m-d')===$v&&$v>='2000-01-01'&&$v<='2099-12-31';
    }
    private static function stamp(mixed $v): bool {
        if (!is_string($v)) return false;
        $d=\DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:s.v\Z',$v,new \DateTimeZone('UTC'));
        return $d!==false&&$d->format('Y-m-d\TH:i:s.v\Z')===$v;
    }
    private static function countValue(mixed $v,int $cap,bool $nullable=false): bool {
        return ($nullable&&$v===null)||(is_int($v)&&$v>=0&&$v<=$cap);
    }
    public static function decode(string $raw,int $now): array {
        if ($raw===''||strlen($raw)>self::MAX_BYTES) throw new \InvalidArgumentException('Size');
        $v=json_decode($raw,true,12,JSON_THROW_ON_ERROR);
        if (!is_array($v)||!self::shape($v,['schema','as_of','selected','entries','coverage_verified','evidence_authenticated','commercial_authorized','dispatch_authorized'])||$v['schema']!=='bakata-trend-radar-view-v1') throw new \InvalidArgumentException('Schema');
        foreach (['coverage_verified','evidence_authenticated','commercial_authorized','dispatch_authorized'] as $flag)
            if ($v[$flag]!==false) throw new \InvalidArgumentException('Scope');
        if (!is_int($v['as_of'])||$v['as_of']<946684800||$v['as_of']>$now||$now-$v['as_of']>self::MAX_AGE) throw new \OutOfRangeException('Publication date');
        foreach (['selected','entries'] as $k) if (!is_array($v[$k])||!array_is_list($v[$k])||count($v[$k])>50) throw new \InvalidArgumentException('Selection');
        $ids=[];foreach ($v['selected'] as $id) {
            if (!self::hex($id)||isset($ids[$id])) throw new \InvalidArgumentException('Identity');
            $ids[$id]=true;
        }
        $seen=[];$today=gmdate('Y-m-d',$v['as_of']);
        foreach ($v['entries'] as $e) {
            if (!is_array($e)||!self::shape($e,['identity','observed_at','digest','packet_sha256','review_date','state','foreign_markets','foreign_groups','local_ads','local_sellers'])
                ||!self::hex($e['identity'])||!isset($ids[$e['identity']])||isset($seen[$e['identity']])
                ||!self::hex($e['digest'])||!self::hex($e['packet_sha256'])||!self::stamp($e['observed_at'])
                ||!self::date($e['review_date'])||$e['review_date']>$today||substr($e['observed_at'],0,10)>$e['review_date']
                ||!in_array($e['state'],self::STATES,true)||!self::countValue($e['foreign_groups'],700)
                ||!self::countValue($e['local_ads'],100,true)||!self::countValue($e['local_sellers'],100,true)
                ||!is_array($e['foreign_markets'])||!array_is_list($e['foreign_markets'])||count($e['foreign_markets'])>7) throw new \InvalidArgumentException('Entry');
            $countries=[];foreach ($e['foreign_markets'] as $country) {
                if (!in_array($country,self::COUNTRIES,true)||isset($countries[$country])) throw new \InvalidArgumentException('Country');
                $countries[$country]=true;
            }
            if (($e['foreign_groups']===0)!==(!$countries)) throw new \InvalidArgumentException('Persistence');
            $high=($e['local_ads']!==null&&$e['local_ads']>3)||($e['local_sellers']!==null&&$e['local_sellers']>5);
            $priority=!$high&&count($countries)>=2&&$e['foreign_groups']>=2&&$e['local_ads']!==null&&$e['local_sellers']!==null;
            $expected=$high?'review-local-competition':($priority?'priority-for-research':'needs-evidence');
            if ($expected!==$e['state']) throw new \InvalidArgumentException('State');
            $seen[$e['identity']]=true;
        }
        return $v;
    }
    public static function read(?int $now=null): array {
        if (!self::enabled()) return ['status'=>'disabled','data'=>null];
        return PrivatePublicationReader::read(self::PATH,$now??time(),self::MAX_BYTES,self::MAX_AGE,
            static fn(string $raw,int $at):array=>self::decode($raw,$at),null,true);
    }
    /** Join only by exact identity, observation date and digest. */
    public static function join(array $shortlist,array $publication,int $now): array {
        if (count($shortlist)>50) throw new \InvalidArgumentException('Scope');
        $status=$publication['status'];
        $data=$status==='fresh'?$publication['data']:null;
        $selected=$data===null?[]:array_fill_keys($data['selected'],true);
        $by=[];foreach ($data['entries']??[] as $e) $by[$e['identity']]=$e;
        $out=[];$counts=[];
        foreach ($shortlist as $v) {
            $id=$v['identity'];$entry=$by[$id]??null;
            if (isset($out[$id])) throw new \InvalidArgumentException('Duplicate shortlist');
            if ($status!=='fresh') $state=$status;
            elseif (!isset($selected[$id])) $state='not-selected';
            elseif ($entry===null) $state='not-reviewed';
            elseif ($entry['observed_at']!==$v['observed_at']||!hash_equals($entry['digest'],$v['digest'])) $state='observation-changed';
            elseif (gmdate('Y-m-d',$now)!==gmdate('Y-m-d',$data['as_of'])||$entry['review_date']<gmdate('Y-m-d',$now-7*86400)) $state='stale';
            else $state=$entry['state'];
            $out[$id]=['state'=>$state,'entry'=>in_array($state,self::STATES,true)?$entry:null];
            $counts[$state]=($counts[$state]??0)+1;
        }
        return ['counts'=>$counts,'rows'=>$out];
    }
    public static function labels(): array {
        return ['disabled'=>'Vista deshabilitada','missing'=>'Sin publicación local','invalid'=>'Publicación inválida','stale'=>'Evidencia o publicación caduca','not-selected'=>'Fuera de esta revisión','not-reviewed'=>'Sin revisión archivada','observation-changed'=>'Observación de Dropi cambió','needs-evidence'=>'Falta evidencia','priority-for-research'=>'Prioridad de investigación','review-local-competition'=>'Revisar competencia local'];
    }
    public static function cell(array $v): string {
        $label=self::labels()[$v['state']]??'Estado no disponible';
        $html=AdminCharts::badge($label,$v['state']==='priority-for-research'?'success':'muted');
        $e=$v['entry'];
        if ($e!==null) {
            $html.='<br>'.esc_html('Mercados: '.implode(', ',$e['foreign_markets']).' · grupos persistentes: '.$e['foreign_groups']);
            $html.='<br>'.esc_html('CO: anunciantes '.($e['local_ads']??'sin dato').' · vendedores '.($e['local_sellers']??'sin dato'));
            $html.='<br>'.esc_html('Revisión UTC: '.$e['review_date']);
        }
        return $html;
    }
}
