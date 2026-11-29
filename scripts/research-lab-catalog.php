<?php
// Local disposable fixture only. No provider DNS, token or arbitrary destination.
function bakata_local_fixture_catalog($page) {
    $window=getenv('BAKATA_RESEARCH_WINDOW')?:'';
    $pages=$window==='3-3'?[3]:[1,2];
    if (!in_array($window,['','1-2','3-3'],true)) {
        throw new RuntimeException('Invalid local window.');
    }
    if (PHP_SAPI !== 'cli' || !defined('WP_CLI') || WP_CLI !== true
        || getenv('BAKATA_RESEARCH_FIXTURE') !== '1'
        || getenv('BAKATA_RESEARCH_PERSIST') !== '1'
        || getenv('BAKATA_RESEARCH_LOCAL_MTLS') !== '1'
        || !in_array($page,$pages,true)
        || (int)getenv('BAKATA_RESEARCH_UNTIL') <= time()) {
        throw new RuntimeException('Local fixture scope denied.');
    }
    $dir='/run/bakata-lab-pki';
    $name=trim(file_get_contents($dir.'/peer.txt'));
    if (!preg_match('/\Aproxy\.fixture-[a-z0-9-]{1,40}\.invalid\z/D',$name)) {
        throw new RuntimeException('Invalid local proxy identity.');
    }
    $ctx=stream_context_create(['ssl'=>[
        'verify_peer'=>true,'verify_peer_name'=>true,'allow_self_signed'=>false,
        'peer_name'=>$name,'SNI_enabled'=>true,'cafile'=>$dir.'/ca.pem',
        'local_cert'=>$dir.'/leaf.pem','local_pk'=>$dir.'/leaf.key',
        'crypto_method'=>STREAM_CRYPTO_METHOD_TLSv1_2_CLIENT|STREAM_CRYPTO_METHOD_TLSv1_3_CLIENT,
    ]]);
    $sock=@stream_socket_client('tls://172.30.254.2:8443',$errno,$errstr,3,STREAM_CLIENT_CONNECT,$ctx);
    if (!is_resource($sock)) throw new RuntimeException('Local mTLS denied.');
    try {
        stream_set_timeout($sock,3);
        $header="CONNECT api.dropi.co:443 HTTP/1.1\r\nHost: api.dropi.co:443\r\n\r\n";
        if (fwrite($sock,$header)!==strlen($header)) throw new RuntimeException('Local CONNECT write failed.');
        $expected="HTTP/1.1 200 Connection Established\r\n\r\n";
        $reply='';
        while (strlen($reply)<strlen($expected)) {
            $part=fread($sock,strlen($expected)-strlen($reply));
            if ($part===false || $part==='') throw new RuntimeException('Local CONNECT incomplete.');
            $reply.=$part;
        }
        if ($reply!==$expected) throw new RuntimeException('Local CONNECT denied.');
        $request="bakata-fixture-page-$page\n";
        if (fwrite($sock,$request)!==strlen($request)) throw new RuntimeException('Local page write failed.');
        $line=fgets($sock,65537);
        if (!is_string($line) || strlen($line)>65536 || !str_ends_with($line,"\n")
            || stream_get_meta_data($sock)['timed_out'] || (int)getenv('BAKATA_RESEARCH_UNTIL')<=time()) {
            throw new RuntimeException('Local page incomplete.');
        }
        $decoded=json_decode($line,true,16,JSON_THROW_ON_ERROR);
        if (!is_array($decoded) || array_keys($decoded)!==['isSuccess','objects']
            || $decoded['isSuccess']!==true || !is_array($decoded['objects'])
            || count($decoded['objects'])!==($page===1 || ($window==='1-2' && $page===2)?10:3)) throw new RuntimeException('Local page invalid.');
        foreach ($decoded['objects'] as $i=>$item) {
            if (($item['id']??null)!==1000+($page-1)*10+$i) throw new RuntimeException('Local page identity invalid.');
        }
        return rtrim($line,"\n");
    } finally { fclose($sock); }
}
