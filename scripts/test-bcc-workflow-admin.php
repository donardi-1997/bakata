<?php
declare(strict_types=1);
// The "Automatizaciones" section without a WordPress runtime: list, recipes, editor payload, text outline and permissions.
$d=__DIR__.'/../wp-content/plugins/bakata-core/';
foreach(['esc_html','esc_attr','esc_textarea'] as $f){ eval("function $f(\$s){return htmlspecialchars((string)\$s,ENT_QUOTES);}"); }
function esc_url($s){return (string)$s;} function admin_url($p=''){return '/wp-admin/'.$p;}
function wp_nonce_field($a,$n='_wpnonce',$r=true,$e=true){return '<input type="hidden" name="'.$n.'" value="NONCE-'.$a.'"/>';}
function wp_create_nonce($a){return 'NONCE-'.$a;} function wp_json_encode($v,$f=0){return json_encode($v,$f);}
function sanitize_key($k){return strtolower(preg_replace('/[^a-z0-9_\-]/i','',(string)$k));} function wp_unslash($v){return $v;}
function selected($a,$b,$e=true){return $a==$b?' selected':'';} function get_option($k,$v=false){return $v;}
function get_users($a=[]){return [(object)['ID'=>7,'display_name'=>'Adrián </script><b>']];}
foreach(glob($d.'src/Intelligence/Admin*.php') as $x)require_once $x;
preg_match_all('#src/WhatsApp/([A-Za-z]+)\.php#',file_get_contents($d.'bakata-core.php'),$ff);foreach($ff[1] as $x)require_once $d."src/WhatsApp/$x.php";
use Bakata\Core\WhatsApp\{Config,FixedClock,Migrator,PdoDb,Store,WorkflowAdmin,WorkflowCatalog,WorkflowGraph,WorkflowStore};
function wa(bool $c,string $l){if(!$c){fwrite(STDERR,"BCC workflow admin: $l\n");exit(1);}}
$db=PdoDb::memory();$clock=new FixedClock(1700000000);$cfg=new Config([],static fn($n)=>$n==='HASH_KEY'?'k':null);(new Migrator($db))->migrate();$store=new Store($db,$clock,$cfg);$workflows=new WorkflowStore($store);
$view=static function(string $which='')use($store,$cfg):string{$_GET=$which===''?[]:['automatizacion'=>$which];return WorkflowAdmin::view($store,$cfg);};
$recipes=[];foreach(WorkflowCatalog::recipes() as $recipe)$recipes[$recipe['id']]=$recipe;

// With nothing yet, the section offers every recipe and a blank start, each as a form with its nonce.
$html=$view();wa(str_contains($html,'Todavía no tienes automatizaciones')&&substr_count($html,'name="recipe"')===count($recipes)+1&&substr_count($html,'NONCE-bcc_workflow')===count($recipes)+1,'recipes and a blank start are offered');
wa(str_contains($html,'envío real está apagado'),'it says that messages do not reach customers while sending is off');
wa($view('nueva')!==$html&&str_contains($view('nueva'),'Crear automatización'),'recipes stay available later');

// Each saved automation shows its state, what starts it and its actions; names are escaped.
$ready=$workflows->save(null,'Horario <img src=x>',$recipes['horario']['graph'],'t');$draft=$workflows->save(null,'Sin terminar',[],'t');wa($workflows->setActive($ready,true,'t')===[],'a complete automation is activated');
$html=$view();wa(!str_contains($html,'<img')&&str_contains($html,'Horario')&&str_contains($html,'Activa')&&str_contains($html,'Incompleta')&&str_contains($html,'Llega un mensaje con: horario'),'state and trigger of each automation');
wa(substr_count($html,'value="pause"')===1&&substr_count($html,'value="activate"')===1&&substr_count($html,'value="duplicate"')===2&&substr_count($html,'value="delete"')===2&&str_contains($html,'data-wa-confirm'),'only the actions that apply, and deleting asks first');
wa(str_contains($html,'Nunca se ha ejecutado'),'it does not claim runs that never happened');

// The editor carries what it needs as inert JSON, plus a text version that needs no JavaScript.
$html=$view((string)$ready);preg_match('#<script type="application/json" data-wf-data>(.*?)</script>#s',$html,$m);$data=json_decode($m[1]??'',true);
wa(is_array($data)&&$data['id']===$ready&&$data['graph']===$workflows->find($ready)['graph']&&$data['nonce']==='NONCE-bcc_workflow'&&array_keys($data['types'])===array_keys(WorkflowCatalog::types()),'editor payload');
wa($data['users'][0]['name']==='Adrián </script><b>'&&!str_contains($m[1],'<')&&substr_count($html,'</script>')===1,'a hostile name cannot close the script block');
wa(str_contains($html,'<ol class="bk-wf-text">')&&str_contains($html,'Responde: «Hola {{primer_nombre}}')&&str_contains($html,'<noscript>'),'readable without JavaScript');
wa(!WorkflowAdmin::editing()===false,'the page knows the editor is open');$view('nueva');wa(!WorkflowAdmin::editing(),'and that the recipe list is not the editor');
wa(str_contains($view('999'),'bk-wf-list'),'an unknown automation falls back to the list');

// Turning on or saving needs the version the operator is looking at: nobody activates a drawing that someone else just changed.
$ask=static fn(string $operation,int $id,int $revision,array $graph=[]):array=>WorkflowAdmin::answer($store,['operation'=>$operation,'workflow_id'=>(string)$id,'revision'=>(string)$revision,'graph'=>(string)json_encode($graph),'name'=>'Reclamos','sample'=>''],'t');
$shared=$workflows->save(null,'Reclamos',$recipes['reclamo']['graph'],'t');$seen=$workflows->find($shared)['revision'];
[$code,$body]=$ask('save',$shared,$seen,$recipes['horario']['graph']);wa($code===200&&$body['revision']===$seen+1&&$body['status']==='inactive','the first person saves another reply');
[$code,$body]=$ask('activate',$shared,$seen);wa($code===409&&str_contains($body['message'],'Otra persona')&&$workflows->find($shared)['status']==='inactive','the second person, still on the old drawing, cannot turn it on');
[$code]=$ask('save',$shared,$seen,$recipes['reclamo']['graph']);wa($code===409&&$workflows->find($shared)['graph']===$recipes['horario']['graph'],'nor overwrite what was saved');
[$code,$body]=$ask('activate',$shared,$seen+1);wa($code===200&&$body['status']==='active','with the current drawing it is turned on');
[$code,$body]=$ask('pause',$shared,$seen);wa($code===200&&$body['status']==='inactive','stopping never waits for a reload');
wa($ask('save',$shared,$seen+1)[0]===200&&$ask('runs',99999,1)[0]===410&&$ask('otra',$shared,1)[0]===400,'other answers keep their codes');

// Two saves that read the same version at the same time: only the first one is written, whatever each had checked before.
$version=$workflows->find($shared)['revision'];$workflows->save($shared,'Primera',$recipes['horario']['graph'],'t',0,$version);$lost='';
try{$workflows->save($shared,'Segunda',$recipes['reclamo']['graph'],'t',0,$version);}catch(\DomainException $e){$lost=$e->getMessage();}
wa($lost==='conflict'&&$workflows->find($shared)['name']==='Primera'&&$workflows->find($shared)['revision']===$version+1,'a simultaneous save is refused, not lost in silence');

// The version is required by the write itself, not only by an earlier look: turning on a changed drawing fails too.
$stale=$workflows->find($shared)['revision']-1;$lost='';try{$workflows->setActive($shared,true,'t',$stale);}catch(\DomainException $e){$lost=$e->getMessage();}
wa($lost==='conflict'&&$workflows->find($shared)['status']==='inactive','turning on requires the revision when it is written');
wa($workflows->setActive($shared,true,'t',$stale+1)===[]&&$workflows->setActive($shared,false,'t')===[],'with the current one it works, and stopping needs none');
$mine=$workflows->write($shared,'Primera',$recipes['horario']['graph'],'t',$stale+1);wa($mine['revision']===$stale+2&&$mine['graph']===$recipes['horario']['graph'],'a save answers with what it wrote');

// Saving what someone else has just deleted says so; it never comes back as a new one.
$gone=$workflows->save(null,'Efímera',$recipes['horario']['graph'],'t');$workflows->delete($gone,'t');$total=count($workflows->all());$lost='';
try{$workflows->save($gone,'Efímera',$recipes['horario']['graph'],'t',0,1);}catch(\DomainException $e){$lost=$e->getMessage();}
wa($lost==='gone'&&count($workflows->all())===$total&&$ask('save',$gone,1,$recipes['horario']['graph'])[0]===410&&$ask('activate',$gone,1)[0]===410,'a deleted automation stays deleted');

// The list sends the version it shows, so its button cannot turn on something else either.
wa(preg_match('/name="operation" value="activate"\/><input type="hidden" name="workflow_id" value="'.$shared.'"\/><input type="hidden" name="revision" value="'.$mine['revision'].'"/',$view())===1,'the list button carries the revision on screen');

// A past run is read with the drawing of today, so it says when that drawing has changed since.
$client=$store->contact('CO.run',null,'Laura');$chat=$store->conversation((int)$client['id']);$workflows->start($workflows->find($shared),'e1',(int)$client['id'],(int)$chat['id']);
$run=static fn():array=>$ask('runs',$shared,0)[1]['runs'][0];wa($run()['who']==='Laura'&&$run()['edited']===false,'a run of the current drawing');
$workflows->save($shared,'Primera',$recipes['reclamo']['graph'],'t');wa($run()['edited']===true,'a run older than the last change says so');

// Branches are indented under their condition, in reading order.
$outline=WorkflowAdmin::outline($recipes['seguimiento']['graph']);
wa(substr_count($outline,'<li')===5&&str_contains($outline,'<strong>Sí:</strong> Responde')&&str_contains($outline,'<strong>No:</strong> Agrega la etiqueta')&&substr_count($outline,'is-depth-1')===2,'the outline names both branches');
wa(!str_contains(WorkflowAdmin::outline(['nodes'=>[['id'=>'n1','type'=>'trigger.tag','x'=>0,'y'=>0,'config'=>['tag'=>'x']],['id'=>'n2','type'=>'action.reply','x'=>0,'y'=>0,'config'=>['text'=>'<script>x</script>']]],'edges'=>[['from'=>'n1','out'=>'main','to'=>'n2']]]),'<script>'),'the outline escapes what people wrote');

// Every icon used by the catalog exists in the page sprite, and every step type has a summary in the editor script.
$sprite=\Bakata\Core\WhatsApp\AdminViews::sprite();$script=(string)file_get_contents($d.'assets/whatsapp-workflows.js');
foreach(WorkflowCatalog::types() as $type=>$definition){wa(str_contains($sprite,'id="wa-i-'.$definition['icon'].'"'),"icon of $type");wa(str_contains($script,"'$type': ("),"summary of $type in the editor");}
preg_match_all("/icon\('([a-z]+)'\)/",$script,$used);foreach(array_unique($used[1]) as $name)wa(str_contains($sprite,'id="wa-i-'.$name.'"'),"editor icon $name");
wa(preg_match('/innerHTML = (?!answer\.outline|state\.badge|state\.outline)/',$script)===0,'the editor never writes HTML built from data');
echo "BCC workflow admin checks passed.\n";
