<?php
declare(strict_types=1);
// Permission to send offers by WhatsApp: asked at the checkout, in the registration form and in the account.
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
foreach(['esc_html','esc_attr'] as $f){ eval("function $f(\$s){return htmlspecialchars((string)\$s,ENT_QUOTES);}"); }
function esc_url($s){return (string)$s;} function wp_unslash($v){return $v;} function sanitize_text_field($s){return trim(strip_tags((string)$s));}
$GLOBALS['wp']=['options'=>[],'policy'=>'https://tienda.test/privacidad','meta'=>[],'fields'=>[],'user'=>0];if(($argv[1]??'')!=='no-key')define('BAKATA_BCC_HASH_KEY','k');
function get_option($k,$v=false){return $GLOBALS['wp']['options'][$k]??$v;} function get_privacy_policy_url(){return $GLOBALS['wp']['policy'];} function get_current_user_id(){return $GLOBALS['wp']['user'];}
function get_bloginfo($k){return 'Bakatá';} function update_user_meta($u,$k,$v){$GLOBALS['wp']['meta'][$u][$k]=$v;return true;} function get_user_meta($u,$k,$s=false){return $GLOBALS['wp']['meta'][$u][$k]??'';}
function woocommerce_register_additional_checkout_field($f){$GLOBALS['wp']['fields'][]=$f;}
final class WP_Error { public array $errors=[]; public function add($c,$m){$this->errors[$c]=$m;} }
/** The few order methods the box needs. */
final class FakeOrder { public function __construct(public array $meta,public string $phone,public int $user=0,public int $id=1042,public string $shipping=''){}
    public function get_meta($k){return $this->meta[$k]??'';} public function update_meta_data($k,$v){$this->meta[$k]=$v;} public function get_billing_phone(){return $this->phone;} public function get_shipping_phone(){return $this->shipping;} public function get_billing_first_name(){return 'Laura';} public function get_billing_last_name(){return 'Méndez';} public function get_customer_id(){return $this->user;} public function get_id(){return $this->id;} }
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{Config,FixedClock,Migrator,OptIn,PdoDb,Policy,Store};
function oi(bool $c,string $l):void{if(!$c){fwrite(STDERR,"BCC opt-in: $l\n");exit(1);}}
if(($argv[1]??'')==='no-key')exit(OptIn::missing());
$env=static function():array{$db=PdoDb::memory();$clock=new FixedClock(1766600000);$config=new Config([],static fn(string $n):?string=>$n==='HASH_KEY'?'k':null);(new Migrator($db))->migrate();$store=new Store($db,$clock,$config);return [$store,new Policy($store,$config,$clock),$db,$clock];};
$rows=static fn($db,string $t):array=>$db->all('SELECT * FROM '.$db->table($t).' ORDER BY id');

// A marked box with a valid number: one contact, one permission, and the proof of what was accepted.
[$store,$policy,$db]=$env();$order=new FakeOrder([OptIn::META=>'1'],'300 111 2233');
oi(OptIn::fromOrder($order,$store,$policy)==='granted','permission from an order');$contact=$store->contactByPhone('573001112233');
oi($contact!==null&&$contact['name']==='Laura Méndez'&&$policy->hasConsent((int)$contact['id'],'marketing'),'the number is stored with its permission');
$consent=$rows($db,'consents')[0];$proof=Store::decode((string)$consent['evidence']);oi($consent['source']==='checkout'&&$proof['order_id']===1042&&$proof['text']===OptIn::text()&&str_contains($proof['text'],'BAJA'),'with its origin and the exact text accepted');
oi(!str_contains(json_encode($rows($db,'contacts'),JSON_THROW_ON_ERROR),'3001112233')&&!str_contains(json_encode($rows($db,'audit'),JSON_THROW_ON_ERROR),'3001112233'),'and the number is never stored in the clear');
oi(OptIn::fromOrder($order,$store,$policy)==='granted'&&count($rows($db,'consents'))===1&&count($rows($db,'contacts'))===1,'buying again does not repeat it');

// Without the box nothing is stored, and a box marked without a usable number is not a permission.
[$store,$policy,$db]=$env();
oi(OptIn::fromOrder(new FakeOrder([],'3001112233'),$store,$policy)==='unchanged'&&OptIn::fromOrder(new FakeOrder([OptIn::META=>'0'],'3001112233'),$store,$policy)==='unchanged'&&$rows($db,'contacts')===[],'no box, no contact');
foreach(['','123','no tengo','601 234 5678','+57 601 234 5678','33001112233'] as $phone)oi(OptIn::fromOrder(new FakeOrder([OptIn::META=>'1'],$phone),$store,$policy)==='no_phone',"not a number that works: $phone");oi($rows($db,'contacts')===[],'and nothing is stored');
foreach(['+57 300 111 2233','573001112233','300-111-2233'] as $phone)OptIn::fromOrder(new FakeOrder([OptIn::META=>'1'],$phone),$store,$policy);oi(count($rows($db,'contacts'))===1,'the same number typed in different ways is one person');
oi(OptIn::fromOrder(new FakeOrder([OptIn::META=>'1'],'',0,7,'+34 600 111 222'),$store,$policy)==='granted'&&$store->contactByPhone('34600111222')!==null,'the delivery phone serves when there is no billing one, and other countries with their prefix');

// Whoever asked by WhatsApp to stop is not signed up again from here: anybody can type a number.
[$store,$policy,$db]=$env();$c=$store->contact(null,'573001112233','Lau 🌸');$id=(int)$c['id'];$policy->handleInbound($id,'BAJA');
oi(OptIn::fromOrder(new FakeOrder([OptIn::META=>'1'],'3001112233'),$store,$policy)==='silenced'&&!$policy->hasConsent($id,'marketing')&&$policy->isSuppressed($store->contactById($id),'marketing'),'BAJA wins over a form');
$policy->handleInbound($id,'suscribir');oi($policy->hasConsent($id,'marketing')&&!$policy->isSuppressed($store->contactById($id),'marketing'),'only the person can come back, by writing');
OptIn::fromOrder(new FakeOrder([OptIn::META=>'1'],'3001112233'),$store,$policy);oi($store->contactById($id)['name']==='Lau 🌸','and keeps the name used in WhatsApp');

// Registration: the box is never marked beforehand, explains itself, and needs a number only when it is marked.
$form=static function(string $which):string{ob_start();OptIn::$which();return (string)ob_get_clean();};$marked=static fn(string $html):bool=>preg_match('/<input[^>]*type="checkbox"[^>]*\schecked/',$html)===1;
$html=$form('registerForm');oi(str_contains($html,'type="checkbox"')&&!$marked($html)&&str_contains($html,'https://tienda.test/privacidad')&&str_contains($html,'type="tel"')&&substr_count($html,'<label')===2&&str_contains($html,OptIn::text()),'an unmarked box with its text, the policy and the number');
$try=static function(array $post):array{$_POST=$post;$e=OptIn::phoneErrors(new WP_Error());$_POST=[];return $e->errors;};
oi($try([])===[]&&$try(['bakata_whatsapp_offers'=>'1'])===[]&&$try(['bakata_phone'=>''])===[]&&$try(['bakata_phone'=>'3001112233'])===[]&&$try(['bakata_phone'=>'300 111 2233','bakata_whatsapp_offers'=>'1'])===[],'valid registrations, also those that come from another form');
oi(isset($try(['bakata_phone'=>'','bakata_whatsapp_offers'=>'1'])['bakata_phone'],$try(['bakata_phone'=>'12','bakata_whatsapp_offers'=>'1'])['bakata_phone'],$try(['bakata_phone'=>'12'])['bakata_phone']),'a number that does not work is pointed out');
// A phone already saved in the account, such as a landline, never gets in the way of other changes.
$GLOBALS['wp']['user']=40;update_user_meta(40,'billing_phone',' 601 234 5678 ');oi($try(['bakata_phone'=>'601 234 5678'])===[]&&isset($try(['bakata_phone'=>'601 234 5678','bakata_whatsapp_offers'=>'1'])['bakata_phone'],$try(['bakata_phone'=>'601 234 567'])['bakata_phone']),'it only has to be a mobile to receive offers, or when it changes');$GLOBALS['wp']['user']=0;
$_POST=['bakata_phone'=>'12"><b>','bakata_whatsapp_offers'=>'1'];$html=$form('registerForm');$_POST=[];oi($marked($html)&&str_contains($html,'value="12')&&!str_contains($html,'<b>'),'after an error both come back as they were typed, escaped');
[$store,$policy,$db]=$env();$send=static function(int $user,string $source,array $post) use($store,$policy):string{$_POST=$post;$r=OptIn::fromForm($user,$source,$store,$policy);$_POST=[];return $r;};
oi($send(12,'registration',['bakata_phone'=>'300 111 2233','bakata_whatsapp_offers'=>'1'])==='granted'&&get_user_meta(12,'billing_phone',true)==='3001112233'&&$rows($db,'consents')[0]['source']==='registration'&&Store::decode((string)$rows($db,'consents')[0]['evidence'])['user_id']===12,'registration stores both');
oi($send(13,'registration',['bakata_phone'=>'300 222 3344'])==='unchanged'&&get_user_meta(13,'billing_phone',true)==='3002223344'&&count($rows($db,'contacts'))===1,'without the box the number only serves the account');
oi($send(14,'registration',[])==='unchanged'&&$send(14,'registration',['bakata_phone'=>''])==='no_phone'&&get_user_meta(14,'billing_phone',true)==='','an account created elsewhere, or without a number, changes nothing');

// The account lists and stops only what it gave itself. Its box is never marked beforehand either: a new number is a new question.
$last=static fn(int $user):array=>array_column(OptIn::given($user,$store,$policy),'phone_last4');$id=(int)$store->contactByPhone('573001112233')['id'];
oi($last(12)===['2233']&&$last(13)===[],'it does not tell a stranger whether a number receives offers');
oi($send(12,'account',['bakata_phone'=>'300 999 8877'])==='unchanged'&&$store->contactByPhone('573009998877')===null&&$last(12)===['2233'],'changing the number does not give permission for the new one, and the old one can still be stopped');
oi($send(12,'account',['bakata_phone'=>'3009998877','bakata_whatsapp_offers'=>'1'])==='granted'&&$last(12)===['2233','8877'],'only marking the box does');
$old=(string)$id;$new=(string)$store->contactByPhone('573009998877')['id'];
oi($send(13,'account',['bakata_phone'=>'3001112233','bakata_whatsapp_stop'=>[$old]])==='unchanged'&&$policy->hasConsent($id,'marketing'),'a stranger cannot stop it');
oi($send(12,'account',['bakata_phone'=>'','bakata_whatsapp_stop'=>[$old,'999','x']])==='withdrawn'&&$last(12)===['8877']&&!$policy->hasConsent($id,'marketing')&&end($rows($db,'consents'))['source']==='account','the one who gave it stops one number and keeps the other, even without typing any');
oi($send(12,'account',['bakata_phone'=>'3001112233','bakata_whatsapp_offers'=>'1','bakata_whatsapp_stop'=>[$new]])==='granted'&&$last(12)===['2233'],'or moves the permission from one to the other');$send(12,'account',['bakata_phone'=>'','bakata_whatsapp_stop'=>[$old]]);
oi($send(12,'account',['bakata_phone'=>'3001112233','bakata_whatsapp_offers'=>'1'])==='granted'&&$send(12,'account',['bakata_phone'=>'3001112233','bakata_whatsapp_offers'=>'1','bakata_whatsapp_stop'=>[$old]])==='withdrawn'&&!$policy->hasConsent($id,'marketing'),'given again, and stopping wins over a contradiction');
oi($send(13,'account',['bakata_phone'=>'3001112233','bakata_whatsapp_offers'=>'1'])==='granted'&&$send(12,'account',['bakata_phone'=>'3001112233','bakata_whatsapp_offers'=>'1'])==='granted'&&$send(13,'account',['bakata_phone'=>'','bakata_whatsapp_stop'=>[$old]])==='withdrawn'&&$last(12)===[],'two accounts with one number: either can stop it');
$send(12,'account',['bakata_phone'=>'3001112233','bakata_whatsapp_offers'=>'1']);$GLOBALS['wp']['user']=12;$account=static function() use($store,$policy):string{ob_start();OptIn::accountForm($store,$policy);return (string)ob_get_clean();};
$html=$account();oi(!$marked($html)&&str_contains($html,'terminado en 2233')&&str_contains($html,'name="bakata_whatsapp_stop[]"')&&!str_contains($html,'name="bakata_whatsapp_offers"'),'the account says what it receives and offers to stop it, unmarked');
update_user_meta(12,'billing_phone','3009998877');$html=$account();oi(!$marked($html)&&str_contains($html,'name="bakata_whatsapp_offers"')&&str_contains($html,'name="bakata_whatsapp_stop[]"'),'with another number on screen it asks for that one, unmarked');
$GLOBALS['wp']['options'][Config::OPTION]=['ask_permission'=>false];$html=$account();oi(!str_contains($html,'name="bakata_whatsapp_offers"')&&str_contains($html,'name="bakata_whatsapp_stop[]"')&&$send(12,'account',['bakata_phone'=>'3009998877','bakata_whatsapp_offers'=>'1'])==='unchanged'&&$send(12,'account',['bakata_phone'=>'','bakata_whatsapp_stop'=>[$old]])==='withdrawn'&&$account()==='','not asking any more takes no new permission and never takes away the way out');unset($GLOBALS['wp']['options'][Config::OPTION]);
$send(12,'account',['bakata_phone'=>'3001112233','bakata_whatsapp_offers'=>'1']);$policy->handleInbound($id,'baja');oi($last(12)===[],'BAJA by WhatsApp shows in the account');$GLOBALS['wp']['user']=0;
oi($store->contactById($id)['wp_user_id']===null,'and a typed number never links the person with an account: the export of personal data trusts that link');

// The question appears only with a published privacy policy and while the store wants to ask.
OptIn::checkoutField();$field=$GLOBALS['wp']['fields'][0]??[];oi(($field['id']??'')===OptIn::FIELD&&$field['type']==='checkbox'&&$field['location']==='order'&&empty($field['required'])&&$field['label']===OptIn::text(),'the checkout block gets the box');
$quiet=static function() use($form,$account):bool{$n=count($GLOBALS['wp']['fields']);OptIn::checkoutField();return $form('registerForm')===''&&$account()===''&&count($GLOBALS['wp']['fields'])===$n;};
oi(OptIn::missing()===''&&!$quiet(),'asking');$GLOBALS['wp']['policy']='';oi(OptIn::missing()==='policy'&&$quiet(),'no published policy, no question');$GLOBALS['wp']['policy']='https://tienda.test/privacidad';
$GLOBALS['wp']['options'][Config::OPTION]=['ask_permission'=>false];oi(OptIn::missing()==='off'&&$quiet(),'nor when the store turned it off');$n=count($rows($db,'consents'));oi(OptIn::fromOrder(new FakeOrder([OptIn::META=>'1'],'3005556677'),$store,$policy)==='unchanged'&&count($rows($db,'consents'))===$n,'and an order that was in progress adds nothing');
oi(shell_exec(escapeshellarg(PHP_BINARY).' '.escapeshellarg(__FILE__).' no-key')==='key','nor without a key of its own to seal the numbers');
oi((new Config())->get('ask_permission')===true&&Config::sanitize(['ask_permission'=>'']+Config::DEFAULTS)['ask_permission']===false,'on by default, and it can be turned off');
$who=new Config(['seller_name'=>'Vendedora de Prueba','seller_nit'=>'900.123.456-7','seller_contact'=>'pqr@example.test']);
if(!str_contains(OptIn::policy($who),'Responsable del tratamiento de tus datos: Vendedora de Prueba, NIT 900.123.456-7. Para ejercer tus derechos escribe a: pqr@example.test.')||str_contains(OptIn::policy(new Config([])),'Responsable')||!str_starts_with(OptIn::policy($who),'Si marcas la casilla'))fwrite(STDERR,"BCC optin: the privacy paragraph names who is responsible only when it is written\n")&&exit(1);
echo "BCC opt-in checks passed.\n";
