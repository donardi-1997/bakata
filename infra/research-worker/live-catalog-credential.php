<?php
declare(strict_types=1);
// Private frame from the trusted coordinator, not a public endpoint.
// Two distinct commitments: provenance_ref is the ledger's PRISTINE/sweep
// digest, binding_ref is the exact secret commitment verified host-side.
// Neither hash stands in for the other.
function bakata_live_credential_frame(string $raw, string $store, string $provenance): string {
    if (strlen($raw)>4096 || !preg_match('/\A[0-9a-f]{64}\z/D',$provenance)
        || !preg_match('/\A[1-9][0-9]{0,9}\z/D',$store)) {
        throw new RuntimeException('Invalid credential frame.');
    }
    $data=json_decode($raw,true,8);
    if (!is_array($data) || array_keys($data)!==['schema','store_id','binding_ref','provenance_ref','token']
        || json_encode($data,JSON_UNESCAPED_SLASHES)!==$raw
        || $data['schema']!=='bakata-dropify-live-page-credential-v2'
        || $data['store_id']!==$store
        || !is_string($data['provenance_ref']) || !hash_equals($provenance,$data['provenance_ref'])
        || !is_string($data['binding_ref']) || !preg_match('/\A[0-9a-f]{64}\z/D',$data['binding_ref'])
        || !is_string($data['token']) || !preg_match('/\A[!-~]{1,1000}\z/D',$data['token'])) {
        throw new RuntimeException('Invalid credential frame.');
    }
    return $data['token'];
}

function bakata_live_credential_provision($wpdb,string $store,string $token,int $page,int $first=1,int $last=3): void {
    // This guard is additional to the isolated-image and ledger checks.
    if (!defined('DB_NAME') || DB_NAME!=='research'
        || !defined('DB_HOST') || DB_HOST!=='127.0.0.1:3306'
        || $wpdb->prefix!=='wp_' || $first<1 || $last>2000 || $last-$first>=10
        || $page<$first || $page>$last
        || !preg_match('/\A[1-9][0-9]{0,9}\z/D',$store)
        || !preg_match('/\A[!-~]{1,1000}\z/D',$token)) {
        throw new RuntimeException('Research credential target denied.');
    }
    $old=$wpdb->suppress_errors(true);
    try {
        $rows=$wpdb->get_results("SELECT id,token FROM wp_dropi_tokens LIMIT 2",ARRAY_A);
        if (!is_array($rows) || $wpdb->last_error!=='') throw new RuntimeException('Credential read failed.');
        if (count($rows)===0) {
            if ($page!==$first || $wpdb->insert('wp_dropi_tokens',[
                'id'=>$store,'store'=>'Research','token'=>$token,
                'create_prod_empr'=>0,'sync'=>'MANUALMENTE'
            ],['%s','%s','%s','%d','%s'])!==1) throw new RuntimeException('Credential provision failed.');
            $rows=$wpdb->get_results("SELECT id,token FROM wp_dropi_tokens LIMIT 2",ARRAY_A);
        }
        if (!is_array($rows) || $wpdb->last_error!=='' || count($rows)!==1
            || (string)$rows[0]['id']!==$store || !is_string($rows[0]['token'])
            || !hash_equals($token,$rows[0]['token'])) {
            throw new RuntimeException('Credential identity changed; stop.');
        }
    } finally {
        // No output of SQL/last_error/rows. DB is disposable; server-side
        // general/slow/audit/binlog settings must be reviewed by launcher.
        $wpdb->suppress_errors($old);
    }
}
