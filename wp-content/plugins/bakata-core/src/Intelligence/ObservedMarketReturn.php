<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Fixture-only verifier. No hooks, database writes, network or production importer. */
final class ObservedMarketReturn
{
    private const DOMAIN="bakata-fixture-market-return-v1\0";
    private const HOSTS=['pepeganga'=>'www.pepeganga.com','easy'=>'www.easy.com.co',
        'flamingo'=>'www.flamingo.com.co','josvim'=>'josvim.com'];
    private const BINDING=['identity','request_id','observed_at','observation_digest','requested_at'];
    private static function shape(mixed $v,array $keys): void {
        if (!is_array($v)||count($v)!==count($keys)||array_diff($keys,array_keys($v)))
            throw new \InvalidArgumentException('Shape');
    }
    private static function hex(mixed $v): void {
        if (!is_string($v)||!preg_match('/\A[a-f0-9]{64}\z/D',$v)) throw new \InvalidArgumentException('Digest');
    }
    private static function text(mixed $v,int $cap): void {
        if (!is_string($v)||trim($v)===''||strlen($v)>$cap||preg_match('/[\x00-\x1f\x7f]/u',$v)!==0)
            throw new \InvalidArgumentException('Text');
    }
    private static function reference(mixed $ref,string $host): void {
        self::shape($ref,['external_id','title','url','price_minor','currency','available','equivalence']);
        self::text($ref['external_id'],256);self::text($ref['title'],1200);self::text($ref['url'],2048);
        $url=parse_url($ref['url']);
        if (!is_array($url)||($url['scheme']??'')!=='https'||($url['host']??'')!==$host||empty($url['path'])
            ||isset($url['user'])||isset($url['pass'])||isset($url['port'])||isset($url['query'])||isset($url['fragment'])
            ||preg_match('/\s/u',$ref['url'])!==0||$ref['equivalence']!=='unreviewed')
            throw new \InvalidArgumentException('Reference');
        if (($ref['price_minor']!==null&&(!is_int($ref['price_minor'])||$ref['price_minor']<1||$ref['price_minor']>1000000000000000))
            ||!in_array($ref['currency'],[null,'COP'],true)||($ref['available']!==null&&!is_bool($ref['available'])))
            throw new \InvalidArgumentException('Amounts');
    }
    public static function fixtureOperator(): void {
        if (!defined('WP_CLI')||!WP_CLI||getenv('BAKATA_CI_FIXTURES')!=='1'
            ||!in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)
            ||get_current_user_id()<1||!current_user_can(AdminPanel::CAPABILITY))
            throw new \InvalidArgumentException('Fixture operator only');
    }
    public static function verify(string $raw,string $key,int $now): array {
        self::fixtureOperator();
        if (strlen($key)!==32||strlen($raw)>262144||$now<1||$now>=4102444800)
            throw new \InvalidArgumentException('Envelope');
        $env=json_decode($raw,true,12,JSON_THROW_ON_ERROR);
        self::shape($env,['payload','mac']);self::hex($env['mac']);
        if (!is_string($env['payload'])||strlen($env['payload'])>131072
            ||!hash_equals(hash_hmac('sha256',self::DOMAIN.$env['payload'],$key),$env['mac']))
            throw new \InvalidArgumentException('Authentication');
        $v=json_decode($env['payload'],true,16,JSON_THROW_ON_ERROR);
        self::shape($v,['schema','batch_id','binding','closed_at','issued_at','slots','fixture_only',
            'transport_verified','coverage_verified','commercial_authorized','dispatch_authorized','spend_authorized','persistence_authorized']);
        if ($v['schema']!=='bakata-fixture-market-return-v1'||$v['fixture_only']!==true)
            throw new \InvalidArgumentException('Fixture scope');
        foreach (['transport_verified','coverage_verified','commercial_authorized','dispatch_authorized','spend_authorized','persistence_authorized'] as $flag)
            if ($v[$flag]!==false) throw new \InvalidArgumentException('Authority');
        self::hex($v['batch_id']);self::shape($v['binding'],self::BINDING);
        $b=$v['binding'];
        foreach (['identity','request_id','observation_digest'] as $field) self::hex($b[$field]);
        if (!is_string($b['observed_at'])||!preg_match('/\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\z/D',$b['observed_at'])
            ||!is_int($b['requested_at'])||!is_int($v['closed_at'])||!is_int($v['issued_at'])
            ||$b['requested_at']>$v['closed_at']||$v['closed_at']>$v['issued_at']||$v['issued_at']>$now||$now-$v['issued_at']>60)
            throw new \InvalidArgumentException('Time');
        $snapshot=ObservedResearchRequest::snapshot($b['identity'],$now);
        if ($snapshot===null) throw new \InvalidArgumentException('Current request');
        foreach (self::BINDING as $field)
            if ($snapshot[$field]!==$b[$field]) throw new \InvalidArgumentException('Observation binding');
        if (!is_array($v['slots'])||!array_is_list($v['slots'])||count($v['slots'])<1||count($v['slots'])>3)
            throw new \InvalidArgumentException('Slots');
        $seen=[];$stopped=false;
        foreach ($v['slots'] as $slot) {
            self::shape($slot,['source','state','journal_receipt_sha256','response_sha256','returned','references']);
            $source=$slot['source'];$state=$slot['state'];
            if (!is_string($source)||!isset(self::HOSTS[$source])||isset($seen[$source])
                ||!in_array($state,['ok','blocked','http_error','unparseable','unconfirmed','not-attempted'],true)
                ||($stopped&&$state!=='not-attempted'))
                throw new \InvalidArgumentException('Slot order or source');
            $seen[$source]=true;
            if ($state!=='ok') $stopped=true;
            if (!is_array($slot['references'])||!array_is_list($slot['references'])) throw new \InvalidArgumentException('References');
            if ($state==='not-attempted') {
                if ($slot['journal_receipt_sha256']!==null) throw new \InvalidArgumentException('Unstarted');
            } else self::hex($slot['journal_receipt_sha256']);
            if (in_array($state,['unconfirmed','not-attempted'],true)) {
                if ($slot['response_sha256']!==null||$slot['returned']!==null||$slot['references']!==[])
                    throw new \InvalidArgumentException('Unconfirmed');
                continue;
            }
            if ($slot['response_sha256']!==null) self::hex($slot['response_sha256']);
            if (!is_int($slot['returned'])||$slot['returned']<0||$slot['returned']>10
                ||count($slot['references'])>$slot['returned']) throw new \InvalidArgumentException('Count');
            if ($state==='ok') self::hex($slot['response_sha256']);
            elseif ($slot['returned']!==0||$slot['references']!==[]) throw new \InvalidArgumentException('Error references');
            $ids=[];
            foreach ($slot['references'] as $ref) {
                self::reference($ref,self::HOSTS[$source]);
                if (isset($ids[$ref['external_id']])) throw new \InvalidArgumentException('Duplicate');
                $ids[$ref['external_id']]=true;
            }
        }
        // Read-only verification; no acceptance ledger or replay claim.
        return ['schema'=>'bakata-fixture-market-return-verification-v1','payload_sha256'=>hash('sha256',$env['payload']),
            'batch_id'=>$v['batch_id'],'closed_at'=>$v['closed_at'],'binding'=>$b,'slots'=>$v['slots'],
            'fixture_only'=>true,'persistence_authorized'=>false,
            'commercial_authorized'=>false,'dispatch_authorized'=>false,'spend_authorized'=>false];
    }
}
