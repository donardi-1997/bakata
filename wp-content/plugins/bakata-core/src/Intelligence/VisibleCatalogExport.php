<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/** Explicit private operator download, never an external catalog fetch. */
final class VisibleCatalogExport
{
    public const ACTION='bakata_visible_catalog_export';
    public const LIMIT=10000;
    public const RAW_LIMIT=8388608;
    public const MAX_BYTES=25165824;
    private const FIELDS=['external_id','sku','title','display_price','suggested_price','display_stock','category','warehouse','store'];

    public static function encode(iterable $rows,int $now): string
    {
        if ($now<946684800||$now>=4102444800) throw new \InvalidArgumentException('Time');
        $body='{"schema":"bakata-visible-catalog-export-v1","exported_at":'.$now.',"rows":[';
        $seen=[];$count=0;$bytes=0;
        foreach ($rows as $row) {
            if (++$count>self::LIMIT||!is_array($row)||!is_string($row['identity']??null)||!preg_match('/\A[a-f0-9]{64}\z/D',$row['identity'])
                ||isset($seen[$row['identity']])||!is_string($row['digest']??null)||!preg_match('/\A[a-f0-9]{64}\z/D',$row['digest'])
                ||!is_string($row['payload']??null)||strlen($row['payload'])>16384
                ||!hash_equals($row['digest'],hash('sha256',$row['payload']))||!is_string($row['observed_at']??null))
                throw new \InvalidArgumentException('Observation');
            $bytes+=strlen($row['payload']);if ($bytes>self::RAW_LIMIT) throw new \InvalidArgumentException('Size');
            $at=\DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:s.v\Z',$row['observed_at'],new \DateTimeZone('UTC'));
            if (!$at||$at->format('Y-m-d\TH:i:s.v\Z')!==$row['observed_at']||$at->getTimestamp()>$now+300) throw new \InvalidArgumentException('Timestamp');
            $v=json_decode($row['payload'],true,12,JSON_THROW_ON_ERROR);
            $keys=is_array($v)?array_keys($v):[];sort($keys);
            $expected=self::FIELDS;sort($expected);
            $v2=array_merge($expected,['supplier_store_id']);sort($v2);
            if ($keys!==$expected&&$keys!==$v2) throw new \InvalidArgumentException('Fields');
            foreach (['external_id','sku','title','category','warehouse','store'] as $k) {
                if (!is_string($v[$k])||strlen($v[$k])>2048||preg_match('/[\x00-\x1f\x7f]/u',$v[$k])!==0||preg_match('/\A.{0,512}\z/usD',$v[$k])!==1) throw new \InvalidArgumentException('Text');
            }
            if (!preg_match('/\A[1-9][0-9]{0,29}\z/D',$v['external_id'])||trim($v['store'])===''||trim($v['title'])===''
                ||!hash_equals($row['identity'],hash('sha256',json_encode([$v['store'],$v['external_id']],JSON_THROW_ON_ERROR)))) throw new \InvalidArgumentException('Identity');
            if (isset($v['supplier_store_id'])&&(!is_string($v['supplier_store_id'])||!preg_match('/\A[1-9][0-9]{0,9}\z/D',$v['supplier_store_id']))) throw new \InvalidArgumentException('Supplier store');
            if (array_key_exists('supplier_store_id',$v)&&$v['supplier_store_id']===null) throw new \InvalidArgumentException('Supplier store');
            foreach (['display_price'=>10000000000,'suggested_price'=>10000000000,'display_stock'=>10000000] as $k=>$cap)
                if ($v[$k]!==null&&(!is_int($v[$k])||$v[$k]<0||$v[$k]>$cap)) throw new \InvalidArgumentException('Number');
            $seen[$row['identity']]=true;
            $body.=($count===1?'':',').json_encode(['identity'=>$row['identity'],'observed_at'=>$row['observed_at'],'digest'=>$row['digest'],'payload'=>$row['payload']],JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES);
            if (strlen($body)>self::MAX_BYTES-160) throw new \InvalidArgumentException('Size');
        }
        return $body.'],"coverage_verified":false,"commercial_authorized":false,"dispatch_authorized":false}';
    }

    public static function form(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) return;
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'" class="bk-card">';
        echo '<input type="hidden" name="action" value="'.esc_attr(self::ACTION).'">';
        wp_nonce_field(self::ACTION);
        echo '<p>Descarga privada de las últimas observaciones (hasta 10.000 productos y 8 MiB de payload). Contiene datos comerciales; conservar localmente, no publicar ni enviar a terceros sin autorización. No certifica cobertura ni actualiza Dropi.</p>';
        submit_button('Exportar catálogo local para Intelligence','secondary','submit',false);
        echo '</form>';
    }
}
