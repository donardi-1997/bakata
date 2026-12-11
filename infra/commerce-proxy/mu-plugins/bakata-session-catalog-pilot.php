<?php
/**
 * Plugin Name: Bakatá — captura de catálogo (piloto de 3 páginas)
 * Description: Authenticated operator-driven catalog observations, no cron.
 */
declare(strict_types=1);
defined('ABSPATH') || exit;

final class BakataSessionCatalogPilot {
    private const OPTION='bakata_session_catalog_pilot_v1';
    private const ACTION='bakata_session_catalog_pilot';
    private const STORE='2';
    private const PAGE_SIZE=10;
    private const INITIAL_PAGES=3;
    private const PAGES=10;
    private const EXTENDED_PAGES=100;
    private const FULL_PAGES=1000;
    private const COOLDOWN=10;

    public static function allowed(): bool {
        return is_user_logged_in() && current_user_can('manage_options') && current_user_can('manage_woocommerce');
    }
    private static function text($v,int $max=512): string {
        if (!is_string($v) && !is_int($v)) return '';
        $s=trim(preg_replace('/\s+/u',' ',(string)$v)??'');
        if (strlen($s)>2048 || preg_match('/[\x00-\x1f\x7f]/u',$s)!==0 || preg_match('/\A.{0,'. $max .'}\z/usD',$s)!==1) return '';
        return $s;
    }
    private static function number($v): ?float {
        if (!is_int($v) && !is_float($v) && !(is_string($v)&&preg_match('/\A[0-9]{1,12}(?:\.[0-9]{1,4})?\z/D',$v))) return null;
        $n=(float)$v;
        return is_finite($n)&&$n>=0&&$n<=10000000000?$n:null;
    }
    private static function amount($v): string {
        $n=self::number($v);
        return $n===null?'':(string)(int)round($n);
    }
    private static function qty($v): ?int {
        $n=self::number($v);
        return $n!==null&&floor($n)===$n&&$n<=10000000?(int)$n:null;
    }
    private static function simpleStock(object $p): string {
        if (($p->type??null)!=='SIMPLE') return ''; // Do not equate variable stock with sellable quantity.
        $ws=$p->warehouse_product??null;
        if ($ws===null) { $q=self::qty($p->stock??null);return $q===null?'':(string)$q; }
        if (!is_array($ws)||!array_is_list($ws)||!$ws||count($ws)>1000) return '';
        $sum=0;$seen=[];
        foreach ($ws as $w) {
            if (!is_object($w)||($q=self::qty($w->stock??null))===null||$q>10000000-$sum) return '';
            if (isset($w->warehouse_id)) {
                $id=self::text($w->warehouse_id,30);
                if (!preg_match('/\A[1-9][0-9]{0,29}\z/D',$id)||isset($seen[$id])) return '';
                $seen[$id]=true;
            }
            $sum+=$q;
        }
        return (string)$sum;
    }
    private static function displayPrice(object $p): string {
        $base=self::number($p->sale_price??null);
        $plan=$p->user->plan??null;
        if ($base===null||!is_object($plan)) return '';
        $increment=self::number($plan->dropi_percent_product_supplier??null);
        $fixed=$plan->dropi_product_supplier_increment_fixed??null;
        if ($increment===null||!is_bool($fixed)) return '';
        return self::amount($base+($fixed?$increment:$base*$increment/100));
    }
    public static function project(array $items,?string $last): array {
        if (!array_is_list($items)||count($items)>self::PAGE_SIZE) throw new RuntimeException('Shape');
        $rows=[];$ids=[];
        foreach ($items as $p) {
            if (!is_object($p)||!is_object($p->store??null)||(string)($p->store->id??'')!==self::STORE) throw new RuntimeException('Store');
            $id=self::text($p->id??null,12);$title=self::text($p->name??null);$store=self::text($p->store->store??null);
            if (!preg_match('/\A[1-9][0-9]{0,11}\z/D',$id)||$title===''||$store!=='bakata.store'
                ||($last!==null&&(int)$id<=(int)$last)) throw new RuntimeException('Order');
            $cats=[];
            if (is_array($p->categories??null)) foreach (array_slice($p->categories,0,20) as $c) {
                if (is_object($c)&&($name=self::text($c->name??null,100))!=='') $cats[$name]=$name;
            }
            $rows[]=['external_id'=>$id,'sku'=>self::text($p->sku??null),'title'=>$title,
                'display_price'=>self::displayPrice($p),'suggested_price'=>self::amount($p->suggested_price??null),
                'display_stock'=>self::simpleStock($p),'category'=>self::text(implode(', ',array_values($cats))),
                'warehouse'=>self::text($p->user->name??null),'store'=>$store];
            $ids[]=$id;$last=$id;
        }
        return ['rows'=>$rows,'ids'=>$ids,'last'=>$last];
    }
    private static function saveState(array $s): void {
        if (!update_option(self::OPTION,$s,false) && get_option(self::OPTION,null)!==$s) throw new RuntimeException('Checkpoint');
        if (get_option(self::OPTION,null)!==$s) throw new RuntimeException('Checkpoint');
    }
    private static function state(): ?array {
        $s=get_option(self::OPTION,null);
        if ($s===null) return null;
        if (!is_array($s)||($s['version']??null)!==1||!is_int($s['owner']??null)||$s['owner']!==get_current_user_id()
            ||!is_int($s['pages']??null)||$s['pages']<0||$s['pages']>self::FULL_PAGES
            ||!is_array($s['ids']??null)||!array_is_list($s['ids'])||count($s['ids'])>10000
            ||!is_int($s['at']??null)||!in_array($s['state']??null,['ready','reserved','done'],true)) throw new RuntimeException('Checkpoint invalid');
        $target=$s['target_pages']??self::INITIAL_PAGES;
        if (!in_array($target,[self::INITIAL_PAGES,self::PAGES,self::EXTENDED_PAGES,self::FULL_PAGES],true)||$s['pages']>$target||count($s['ids'])>$s['pages']*self::PAGE_SIZE) throw new RuntimeException('Checkpoint target');
        $prior=0;
        foreach ($s['ids'] as $id) {
            if (!is_string($id)||!preg_match('/\A[1-9][0-9]{0,11}\z/D',$id)||(int)$id<=$prior) throw new RuntimeException('Checkpoint order');
            $prior=(int)$id;
        }
        if ($s['state']!=='done'&&($s['pages']>=$target||count($s['ids'])!==$s['pages']*self::PAGE_SIZE)) throw new RuntimeException('Checkpoint count');
        return $s;
    }
    // Server-side deployment configuration only; never supplied by browser.
    // Set only after provider authorizes this scope and cadence.
    private static function extendedAuthorized(): bool {
        return defined('BAKATA_DROPI_CATALOG_1000_AUTHORIZED') && BAKATA_DROPI_CATALOG_1000_AUTHORIZED===true;
    }
    // Separate approval: the 1000-product trial must finish without provider issues.
    private static function fullAuthorized(): bool {
        return self::extendedAuthorized() && defined('BAKATA_DROPI_CATALOG_10000_AUTHORIZED')
            && BAKATA_DROPI_CATALOG_10000_AUTHORIZED===true;
    }
    private static function nextTarget(?array $s): ?int {
        if ($s===null||$s['state']!=='done') return null;
        $target=$s['target_pages']??self::INITIAL_PAGES;
        if ($s['pages']!==$target||count($s['ids'])!==$target*self::PAGE_SIZE) return null;
        if ($target===self::INITIAL_PAGES) return self::PAGES;
        if ($target===self::PAGES&&self::extendedAuthorized()) return self::EXTENDED_PAGES;
        if ($target===self::EXTENDED_PAGES&&self::fullAuthorized()) return self::FULL_PAGES;
        return null;
    }
    private static function publicState(?array $s): array {
        return ['state'=>$s['state']??'new','pages'=>$s['pages']??0,'unique'=>count($s['ids']??[]),
            'target_pages'=>$s['target_pages']??self::INITIAL_PAGES,'can_extend'=>self::nextTarget($s)!==null,'next_target'=>self::nextTarget($s),'last_ids'=>array_slice($s['ids']??[],-10),'authorization_required'=>(($s['target_pages']??0)===self::PAGES&&($s['pages']??0)===self::PAGES&&!self::extendedAuthorized())||(($s['target_pages']??0)===self::EXTENDED_PAGES&&($s['pages']??0)===self::EXTENDED_PAGES&&!self::fullAuthorized()),'wait'=>max(0,self::COOLDOWN-(time()-($s['at']??0)))];
    }
    public static function ajax(): void {
        if (!self::allowed()||($_SERVER['REQUEST_METHOD']??'')!=='POST'||!check_ajax_referer(self::ACTION,'nonce',false)) wp_send_json_error(['message'=>'Acceso denegado.'],403);
        $op=$_POST['op']??null;
        if (!in_array($op,['status','step','extend'],true)) wp_send_json_error(['message'=>'Operación inválida.'],400);
        global $wpdb;
        $lock='bk_session_catalog_'.substr(hash('sha256',DB_NAME.':'.$wpdb->prefix),0,40);
        if ((string)$wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s,0)',$lock))!=='1') wp_send_json_error(['message'=>'Captura ocupada.'],409);
        $error=false;$out=[];
        try {
            $s=self::state();
            if ($op==='status') { $out=self::publicState($s); }
            elseif ($op==='extend') {
                $next=self::nextTarget($s);
                if ($next===null) throw new RuntimeException('Not eligible for extension');
                $s['target_pages']=$next;$s['state']='ready';self::saveState($s);
                $out=self::publicState($s);
            }
            else {
                if ($s===null) {
                    $s=['version'=>1,'owner'=>get_current_user_id(),'pages'=>0,'ids'=>[],'at'=>0,'state'=>'ready'];
                    if (!add_option(self::OPTION,$s,'','no')) throw new RuntimeException('Initialize');
                }
                if (($s['target_pages']??0)===self::EXTENDED_PAGES&&!self::extendedAuthorized()) throw new RuntimeException('Provider authorization required');
                if (($s['target_pages']??0)===self::FULL_PAGES&&!self::fullAuthorized()) throw new RuntimeException('Provider authorization required');
                if ($s['state']!=='ready'||time()<$s['at']+self::COOLDOWN) throw new RuntimeException('Not ready');
                if (!class_exists('JPIODFW_ProductsModel')||!class_exists('Bakata\Core\Intelligence\VisibleCatalogPanel')) throw new RuntimeException('Unavailable');
                // Reserve before remote I/O; an uncertain failure is never retried.
                $s['state']='reserved';$s['at']=time();self::saveState($s);
                $r=JPIODFW_ProductsModel::GetInstance()->getProducts(self::PAGE_SIZE,$s['pages']*self::PAGE_SIZE,'','id','asc',null,null,null,null,null,self::STORE,[]);
                if (!is_array($r)||($r['isSuccess']??null)!==true||!is_array($r['objects']??null)) throw new RuntimeException('Provider');
                $last=$s['ids']?end($s['ids']):null;
                $page=self::project($r['objects'],$last);
                if ((string)$wpdb->get_var($wpdb->prepare('SELECT IS_USED_LOCK(%s)=CONNECTION_ID()',$lock))!=='1'||self::state()!==$s) throw new RuntimeException('Lost checkpoint');
                if ($page['rows']) {
                    $payload=wp_json_encode(['schema'=>'bakata-dropify-visible-v1','captured_at'=>gmdate('Y-m-d\TH:i:s').'.000Z','rows'=>$page['rows']],JSON_UNESCAPED_UNICODE);
                    $c='Bakata\Core\Intelligence\VisibleCatalogPanel';
                    $decoded=$c::decode($payload,time());
                    $saved=$c::persist($decoded,get_current_user_id());
                    if (($saved['inserted']??0)+($saved['replayed']??0)!==count($page['rows'])) throw new RuntimeException('Persistence');
                }
                $s['ids']=array_merge($s['ids'],$page['ids']);++$s['pages'];$s['at']=time();
                $s['state']=$s['pages']>=($s['target_pages']??self::INITIAL_PAGES)||count($page['rows'])<self::PAGE_SIZE?'done':'ready';
                self::saveState($s);$out=self::publicState($s);
            }
        } catch (Throwable $e) { $error=true; }
        finally { $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)',$lock)); }
        if ($error) wp_send_json_error(['message'=>'Captura detenida. Consulta el estado; no reintentar automáticamente.'],409);
        wp_send_json_success($out);
    }
    public static function footer(): void {
        if (!self::allowed()||($_GET['page']??null)!=='dropi-products') return;
        $config=wp_json_encode(['url'=>admin_url('admin-ajax.php'),'nonce'=>wp_create_nonce(self::ACTION),'action'=>self::ACTION],JSON_HEX_TAG|JSON_HEX_AMP|JSON_HEX_APOS|JSON_HEX_QUOT);
        echo '<script>window.bakataSessionCatalogPilot='.$config.';</script>';
        ?>
<script>
(() => {
  'use strict';
  const cfg=window.bakataSessionCatalogPilot;
  const root=document.querySelector('.wrap');
  if(!cfg||!root||document.getElementById('bk-session-catalog-pilot'))return;
  const url=new URL(cfg.url,location.href);if(url.origin!==location.origin)return;
  const div=document.createElement('div');div.id='bk-session-catalog-pilot';div.style.margin='12px 0';
  const start=document.createElement('button');start.type='button';start.className='button button-primary';start.textContent='Actualizar catálogo Dropi';
  const pause=document.createElement('button');pause.type='button';pause.className='button';pause.textContent='Pausar';pause.disabled=true;pause.style.marginLeft='8px';
  const status=document.createElement('p');status.setAttribute('role','status');status.textContent='Captura por etapas, desde tu sesión. No importa productos en WooCommerce.';
  div.append(start,pause,status);const header=root.querySelector('h1');if(header)header.after(div);else root.prepend(div);
  let running=false,stop=false;
  const call=async op=>{
    const response=await fetch(url.href,{method:'POST',credentials:'same-origin',redirect:'error',body:new URLSearchParams({action:cfg.action,nonce:cfg.nonce,op})});
    const result=await response.json();if(!response.ok||result.success!==true)throw Error('Consulta o guardado no confirmado.');
    return result.data;
  };
  const render=s=>{status.textContent='Estado: '+({new:'sin iniciar',ready:'listo',reserved:'intento pendiente de revisión',done:'finalizado'}[s.state]||'desconocido')+' · '+s.pages+'/'+s.target_pages+' páginas · '+s.unique+' productos únicos. Últimos IDs: '+s.last_ids.join(', ')+(s.authorization_required?' · Ampliación pendiente de autorización del proveedor.':'');};
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const label=s=>{start.textContent=s.can_extend?'Continuar hasta '+(s.next_target*10)+' productos':s.state==='done'||s.state==='reserved'?'Consultar estado del piloto':'Iniciar / continuar captura';};
  start.disabled=true;
  call('status').then(s=>{render(s);label(s);}).catch(()=>{status.textContent='No se pudo consultar el estado. Recarga la página.';}).finally(()=>{start.disabled=false;});
  start.onclick=async()=>{
    if(running)return;running=true;stop=false;start.disabled=true;pause.disabled=false;
    try{
      let s=await call('status');render(s);
      if(s.can_extend&&!stop){s=await call('extend');render(s);}
      while(!stop&&(s.state==='new'||s.state==='ready')){
        if(s.wait)await wait(s.wait*1000+250);
        if(stop)break;
        s=await call('step');render(s);
      }
      if(stop)status.textContent+=' Pausada por el operador.';
      label(s);
    }catch(e){status.textContent='Captura detenida. '+e.message+' No se reintenta automáticamente.';}
    finally{running=false;start.disabled=false;pause.disabled=true;}
  };
  pause.onclick=()=>{stop=true;pause.disabled=true;status.textContent+=' Pausa solicitada; termina la petición en curso.';};
})();
</script>
        <?php
    }
}
add_action('wp_ajax_bakata_session_catalog_pilot',[BakataSessionCatalogPilot::class,'ajax']);
add_action('admin_footer',[BakataSessionCatalogPilot::class,'footer']);
