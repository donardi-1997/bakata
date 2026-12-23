<?php
declare(strict_types=1);
// Renders the admin screens with minimal WordPress function stubs (no WordPress runtime needed).
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
foreach(['esc_html','esc_attr'] as $f){ eval("function $f(\$s){return htmlspecialchars((string)\$s,ENT_QUOTES);}"); }
function esc_url($s){return (string)$s;} function admin_url($p=''){return '/wp-admin/'.$p;}
function wp_nonce_field($a,$n='_wpnonce',$r=true,$e=true){return '<input type="hidden" name="'.$n.'" value="NONCE-'.$a.'"/>';}
function sanitize_key($k){return strtolower(preg_replace('/[^a-z0-9_\-]/i','',(string)$k));}
function selected($a,$b,$e=true){return $a==$b?' selected':'';}
function get_users($a=[]){return [];}
$m=glob($d.'src/Intelligence/*Chart*.php');foreach($m as $x)require_once $x;
if(!class_exists('Bakata\Core\Intelligence\AdminCharts')){ eval('namespace Bakata\Core\Intelligence; final class AdminCharts{public static function badge($l,$t){return "[$l]";}}'); }
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{Admin,Config,FixedClock,Migrator,PdoDb,Store};
function ok(bool $c,string $l){if(!$c){fwrite(STDERR,"BCC admin UI: $l\n");exit(1);}}
$db=PdoDb::memory();$clock=new FixedClock(1700000000);$cfg=new Config([],static fn($n)=>$n==='HASH_KEY'?'k':null);(new Migrator($db))->migrate();$store=new Store($db,$clock,$cfg);
$c=$store->contact('CO.smoke',null);$conv=$store->conversation((int)$c['id']);
$call=function(string $name,...$args){$r=new ReflectionMethod(Admin::class,$name);return $r->invoke(null,...$args);};
// reply form only in human mode, with nonce and action
ok($call('replyForm',['mode'=>'ai'],1)==='','no reply form outside human mode');
$form=$call('replyForm',['mode'=>'human'],7);
ok(str_contains($form,'NONCE-bcc_reply')&&str_contains($form,'bakata_bcc_reply')&&str_contains($form,'name="conversation_id" value="7"')&&str_contains($form,'maxlength="1000"'),'reply form fields');
// full detail renders in both modes without notices/warnings
$store->addMessage($conv,'in','text','<script>alert(1)</script>','customer','w1',null,null,'received');
foreach(['ai','human'] as $mode){$store->setMode((int)$conv['id'],$mode,null,'t');ob_start();$call('renderDetail',$store,(int)$conv['id']);$html=ob_get_clean();
  ok(str_contains($html,'&lt;script&gt;')&&!str_contains($html,'<script>'),"message body escaped ($mode)");
  ok(($mode==='human')===str_contains($html,'bakata_bcc_reply'),"reply form presence matches mode ($mode)");
  ok(str_contains($html,$mode==='human'?'Podés responder como operador':'pasá la conversación a modo humano'),"hint text ($mode)");}
// ambiguous panel: empty, then with rows; never shows payload
ob_start();$call('renderAmbiguous',$store);$html=ob_get_clean();ok(str_contains($html,'No hay envíos ambiguos'),'empty ambiguous panel');
$o=$store->enqueue('amb:smoke',(int)$c['id'],'utility','template',['secret'=>'PAYLOAD-SECRET'],'t');$db->exec('UPDATE '.$db->table('outbox').' SET status=? WHERE id=?',['ambiguous',(int)$o['id']]);
ob_start();$call('renderAmbiguous',$store);$html=ob_get_clean();
ok(substr_count($html,'bakata_bcc_resolve')===3&&substr_count($html,'NONCE-bcc_resolve')===3&&!str_contains($html,'PAYLOAD-SECRET'),'3 resolve forms with nonce, no payload');
// The reply form carries a one-time submission token, different on every render.
$a=$call('replyForm',['mode'=>'human'],7);$b=$call('replyForm',['mode'=>'human'],7);
preg_match('/name="submission_id" value="([a-f0-9]{32})"/',$a,$ma);preg_match('/name="submission_id" value="([a-f0-9]{32})"/',$b,$mb);
ok(isset($ma[1],$mb[1])&&$ma[1]!==$mb[1],'reply form has a fresh 32-hex submission token per render');
$_GET['bcc_notice']='sync_kill_switch';ob_start();$call('notice',['sync_kill_switch']);$a=ob_get_clean();ok(str_contains($a,'notice-error')&&str_contains($a,'interruptor'),'kill-switch sync notice');
// notices: only fixed codes render, unknown/hostile codes never echo
$_GET['bcc_notice']='reply_sent';ob_start();$call('notice',['reply_sent']);$a=ob_get_clean();ok(str_contains($a,'notice-success'),'known notice');
$_GET['bcc_notice']='<img src=x>';ob_start();$call('notice',['reply_sent']);$a=ob_get_clean();ok($a==='','hostile code renders nothing');
$_GET['bcc_notice']='sync_failed';ob_start();$call('notice',['reply_sent']);$a=ob_get_clean();ok($a==='','code outside the accepted set renders nothing');
echo "BCC admin UI checks passed.\n";
