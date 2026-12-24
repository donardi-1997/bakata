<?php
declare(strict_types=1);
// The store sends without message caps of its own. What remains is Meta's 24 h window, consent, opt-out,
// the legal advertising hours and one advertising message per customer and day (Ley 2300 de 2023, arts. 3 and 5).
$GLOBALS['nl_options']=[];
function get_option(string $name,mixed $default=false):mixed{return $GLOBALS['nl_options'][$name]??$default;}
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',(string)file_get_contents($d.'bakata-core.php'),$files);
foreach($files[1] as $file)require_once $d."src/WhatsApp/$file.php";
use Bakata\Core\WhatsApp\{BudgetGuard,CircuitBreaker,Config,Dispatcher,FixedClock,Migrator,Operator,PdoDb,Policy,Sender,SendResult,Store};
function nl(bool $ok,string $label):void{if(!$ok){fwrite(STDERR,"BCC no limits: $label\n");exit(1);}}
final class CountingSender implements Sender{public int $sent=0;public function send(array $job,array $contact):SendResult{$this->sent++;return new SendResult('wamid.nl.'.$this->sent,null,null);}}

// Defaults: no daily cap, no blocking amount, the legal minimum between advertising messages.
$defaults=new Config();
nl($defaults->get('daily_message_cap')===0,'no daily cap by default');
nl($defaults->get('monthly_budget_minor')===0,'no monthly amount by default');
nl($defaults->get('marketing_per_contact_days')===1,'advertising spacing is the legal minimum');
nl(Config::sanitize(['daily_message_cap'=>-5])['daily_message_cap']===0,'a negative cap means no cap');
nl(Config::sanitize(['marketing_per_contact_days'=>0])['marketing_per_contact_days']===1,'the legal spacing cannot be removed');

// Older settings forms always stored the former defaults: those exact values were never an operator choice.
$GLOBALS['nl_options'][Config::OPTION]=['daily_message_cap'=>200,'marketing_per_contact_days'=>7,'tone'=>'friendly'];
$stored=Config::fromWordPress();
nl($stored->get('daily_message_cap')===0&&$stored->get('marketing_per_contact_days')===1,'the stored former defaults are ignored');
nl($stored->get('tone')==='friendly','other stored settings are kept');
$GLOBALS['nl_options'][Config::OPTION]=['daily_message_cap'=>50,'marketing_per_contact_days'=>3];
$chosen=Config::fromWordPress();
nl($chosen->get('daily_message_cap')===50&&$chosen->get('marketing_per_contact_days')===3,'a deliberate value is respected');
$GLOBALS['nl_options'][Config::OPTION]=['marketing_per_contact_days'=>7,'settings_version'=>Config::SETTINGS_VERSION];
nl(Config::fromWordPress()->get('marketing_per_contact_days')===7,'seven days chosen in the current form are respected');

// Far more messages than the former cap leave in one day, with the amount left empty and priced messages.
$db=PdoDb::memory();(new Migrator($db))->migrate();
$clock=new FixedClock(strtotime('2026-12-01 15:00:00 UTC'));
$config=new Config(['price_service_minor'=>100],static fn(string $n):?string=>$n==='HASH_KEY'?'nl-key':null);
$store=new Store($db,$clock,$config);$sender=new CountingSender();
$contact=$store->contact('CO.nolimit',null);$conversation=$store->conversation((int)$contact['id']);
$store->addMessage($conversation,'in','text','hola','customer','wamid.nl.in');
for($i=0;$i<230;$i++)$store->enqueue("nl:$i",(int)$contact['id'],'service','text',['type'=>'text','text'=>['body'=>"m$i"]],'human',null,(int)$conversation['id']);
$run=(new Dispatcher($store,new Policy($store,$config,$clock),$config,$clock,$sender,new CircuitBreaker($store,$config,$clock),new BudgetGuard($store,$config)))->run(300);
nl($run['sent']===230&&$sender->sent===230&&$run['deferred']===0&&$run['blocked']===0,'230 messages leave without a cap: '.json_encode($run));
nl($store->counter('budget:month')===23000,'the spending is still counted');

// An amount is optional, and it still stops the sending when the operator sets one.
$limited=new BudgetGuard($store,new Config(['monthly_budget_minor'=>23050],static fn(string $n):?string=>null));
nl($limited->allowed('service',50)===true&&$limited->allowed('service',51)===false,'a chosen amount is respected');

// Replies reach Meta's own maximum length.
nl(Operator::MAX_TEXT===4096,'a reply may use the 4,096 characters Meta accepts');
$db->update('conversations',['mode'=>'human'],['id'=>(int)$conversation['id']]);
$row=Operator::reply($store,(int)$conversation['id'],str_repeat('a',4096),'wp:1');
nl($row['created']===true,'a 4,096 character reply is accepted');
echo "BCC no-limits checks passed.\n";
