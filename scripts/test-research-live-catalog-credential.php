<?php
declare(strict_types=1);
require __DIR__.'/../infra/research-worker/live-catalog-credential.php';
define('DB_NAME','research');define('DB_HOST','127.0.0.1:3306');define('ARRAY_A','ARRAY_A');
function ck($v){if(!$v)throw new RuntimeException('Credential delivery test failed');}
function blocked(callable $f){try{$f();}catch(RuntimeException $e){return;}throw new RuntimeException('Expected rejection');}
$ref=str_repeat('a',64);$prov=str_repeat('c',64);$token='fixture-token-canary';
$raw=json_encode(['schema'=>'bakata-dropify-live-page-credential-v2','store_id'=>'7','binding_ref'=>$ref,'provenance_ref'=>$prov,'token'=>$token],JSON_UNESCAPED_SLASHES);
ck(bakata_live_credential_frame($raw,'7',$prov)===$token);
// Provenance is checked against the ledger; the secret binding is a
// separate commitment and is never compared with the provenance hash.
ck(bakata_live_credential_frame(str_replace($ref,str_repeat('b',64),$raw),'7',$prov)===$token);
foreach ([$raw.' ',str_replace('"store_id":"7"','"store_id":"8"',$raw),str_replace($prov,str_repeat('d',64),$raw),str_replace($ref,'short',$raw),str_replace('"schema":"bakata-dropify-live-page-credential-v2"','"schema":"bakata-dropify-live-page-credential-v1"',$raw),str_replace($token,'bad token',$raw),str_replace('"token":','"token":"duplicate","token":',$raw),str_repeat('a',4097)] as $bad) blocked(fn()=>bakata_live_credential_frame($bad,'7',$prov));
blocked(fn()=>bakata_live_credential_frame($raw,'7',str_repeat('d',64)));
class TestDb {
    public $prefix='wp_';public $last_error='';public $rows=[];public $writes=0;public $suppressed=false;
    function suppress_errors($v){$old=$this->suppressed;$this->suppressed=$v;return $old;}
    function get_results($sql,$format){ck($this->suppressed && $sql==='SELECT id,token FROM wp_dropi_tokens LIMIT 2');return $this->rows;}
    function insert($table,$row,$format){ck($this->suppressed && $table==='wp_dropi_tokens' && $row['create_prod_empr']===0);$this->writes++;$this->rows=[['id'=>$row['id'],'token'=>$row['token']]];return 1;}
}
$db=new TestDb();
blocked(fn()=>bakata_live_credential_provision($db,'7',$token,2));ck($db->writes===0 && !$db->suppressed);
bakata_live_credential_provision($db,'7',$token,1);ck($db->writes===1 && !$db->suppressed);
bakata_live_credential_provision($db,'7',$token,2);ck($db->writes===1);
blocked(fn()=>bakata_live_credential_provision($db,'7','other-token',3));
blocked(fn()=>bakata_live_credential_provision($db,'8',$token,3));ck($db->writes===1);
$db->prefix='commercial_';blocked(fn()=>bakata_live_credential_provision($db,'7',$token,1));
$db=new TestDb();
blocked(fn()=>bakata_live_credential_provision($db,'7',$token,5,4,13));
ck($db->writes===0);
bakata_live_credential_provision($db,'7',$token,4,4,13);
bakata_live_credential_provision($db,'7',$token,13,4,13);
ck($db->writes===1);
foreach ([[3,4,13],[14,4,13],[4,4,14],[2001,1992,2001]] as [$page,$first,$last]) {
    blocked(fn()=>bakata_live_credential_provision($db,'7',$token,$page,$first,$last));
}
echo "Private credential frame and isolated DB binding PASS (synthetic only).\n";
