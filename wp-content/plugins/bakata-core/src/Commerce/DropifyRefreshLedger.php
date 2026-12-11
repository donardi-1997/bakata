<?php
declare(strict_types=1);
namespace Bakata\Core\Commerce;

require_once __DIR__.'/DropifyRefreshPlan.php';

/**
 * Inactive pilot ledger. Private local directory, one stable flock, durable
 * reservation before transport. No provider access, credentials or scheduler.
 */
final class DropifyRefreshLedger
{
    private const PILOT=[21=>[2,99],26=>[2,314656]];
    private string $file;
    private string $lock;

    public function __construct(private string $dir)
    {
        if (realpath($dir)!==$dir || !is_dir($dir) || is_link($dir)
            || (fileperms($dir)&0777)!==0700) {
            throw new \RuntimeException('Ledger requires an existing private directory');
        }
        $this->file=$dir.'/attempts.json';
        $this->lock=$dir.'/attempts.lock';
    }

    private function locked(callable $fn)
    {
        if (is_link($this->lock)) { throw new \RuntimeException('Invalid lock'); }
        $h=fopen($this->lock,'c+b');
        if (!$h) { throw new \RuntimeException('Lock unavailable'); }
        try {
            if (!chmod($this->lock,0600) || !flock($h,LOCK_EX|LOCK_NB)) {
                throw new \RuntimeException('Ledger busy or inaccessible');
            }
            $st=fstat($h);
            if (!$st || ($st['mode']&0170000)!==0100000 || $st['nlink']!==1
                || ($st['mode']&0777)!==0600 || $st['uid']!==fileowner($this->dir)) {
                throw new \RuntimeException('Invalid lock identity');
            }
            return $fn();
        } finally { flock($h,LOCK_UN);fclose($h); }
    }

    private function identity(array $r): bool
    {
        $id=$r['product_id']??null;
        return is_int($id) && isset(self::PILOT[$id])
            && self::PILOT[$id]===[$r['store_id']??null,$r['source_id']??null];
    }

    private function read(int $now): array
    {
        clearstatcache(true,$this->file);
        $st=@lstat($this->file);
        if (!$st || is_link($this->file) || ($st['mode']&0170000)!==0100000
            || ($st['mode']&0777)!==0600 || $st['nlink']!==1
            || $st['uid']!==fileowner($this->dir) || $st['size']>2097152) {
            throw new \RuntimeException('Missing or unsafe ledger');
        }
        $data=json_decode((string)file_get_contents($this->file),true,32,JSON_THROW_ON_ERROR);
        if (!is_array($data) || ($data['version']??null)!==1
            || !is_int($data['last_at']??null) || $data['last_at']<86400 || $now<$data['last_at']
            || !is_array($data['attempts']??null) || !array_is_list($data['attempts'])
            || count($data['attempts'])>10000) { throw new \RuntimeException('Invalid ledger'); }
        $seen=[];
        foreach ($data['attempts'] as $r) {
            if (!is_array($r) || !$this->identity($r) || !is_string($r['attempt_id']??null)
                || !preg_match('/\A[a-f0-9]{32}\z/D',$r['attempt_id']) || isset($seen[$r['attempt_id']])
                || !is_int($r['at']??null) || $r['at']<86400 || $r['at']>$data['last_at']
                || !in_array($r['state']??null,['reserved','succeeded','failed','uncertain'],true)) {
                throw new \RuntimeException('Invalid ledger row');
            }
            $seen[$r['attempt_id']]=true;
        }
        return $data;
    }

    private function write(array $data): void
    {
        $tmp=$this->dir.'/.attempts-'.bin2hex(random_bytes(16));
        $h=fopen($tmp,'xb');
        if (!$h) { throw new \RuntimeException('Cannot stage ledger'); }
        try {
            if (!chmod($tmp,0600)) { throw new \RuntimeException('Cannot protect ledger'); }
            $bytes=json_encode($data,JSON_THROW_ON_ERROR)."\n";
            if (fwrite($h,$bytes)!==strlen($bytes) || !fflush($h) || !fsync($h)) {
                throw new \RuntimeException('Cannot persist ledger');
            }
            fclose($h);$h=null;
            if (!rename($tmp,$this->file)) { throw new \RuntimeException('Cannot commit ledger'); }
            $directory=fopen($this->dir,'r');
            if (!$directory) { throw new \RuntimeException('Cannot open ledger directory'); }
            try {
                if (!fsync($directory)) { throw new \RuntimeException('Cannot sync ledger directory'); }
            } finally { fclose($directory); }
        } finally {
            if (is_resource($h)) { fclose($h); }
            if (is_file($tmp)) { unlink($tmp); }
        }
    }

    /** Explicit first-time initialization; never automatically reset a ledger. */
    public function initialize(int $now): void
    {
        $this->locked(function() use($now): void {
            if ($now<86400 || file_exists($this->file) || is_link($this->file)) {
                throw new \RuntimeException('Ledger already exists or invalid time');
            }
            $this->write(['version'=>1,'last_at'=>$now,'attempts'=>[]]);
        });
    }

    /** Only returns attempts once their reservation is committed to disk. */
    public function reserve(int $now,array $candidates): array
    {
        return $this->locked(function() use($now,$candidates): array {
            $data=$this->read($now);
            foreach ($candidates as $r) {
                if (!is_array($r) || !$this->identity($r)) { throw new \RuntimeException('Outside pilot scope'); }
            }
            $plan=DropifyRefreshPlan::select($now,$candidates,$data['attempts']);
            if ($plan['decision']!=='due') { return ['decision'=>$plan['decision'],'attempts'=>[]]; }
            $reserved=[];
            foreach ($plan['products'] as $r) {
                $reserved[]=$r+['attempt_id'=>bin2hex(random_bytes(16)),'at'=>$now,'state'=>'reserved'];
            }
            // Terminal rows older than the rolling window no longer affect cadence.
            $data['attempts']=array_values(array_filter($data['attempts'],static fn($r)=>
                $r['at']>$now-86400 || in_array($r['state'],['reserved','uncertain'],true)));
            $data['attempts']=array_merge($data['attempts'],$reserved);
            $data['last_at']=$now;
            $this->write($data);
            return ['decision'=>'due','attempts'=>$reserved];
        });
    }

    public function finish(int $now,string $attemptId,string $state): void
    {
        if (!in_array($state,['succeeded','failed','uncertain'],true)) {
            throw new \InvalidArgumentException('Invalid terminal state');
        }
        $this->locked(function() use($now,$attemptId,$state): void {
            $data=$this->read($now);
            foreach ($data['attempts'] as &$r) {
                if ($r['attempt_id']!==$attemptId) { continue; }
                if ($r['state']!=='reserved') { throw new \RuntimeException('Attempt already finalized'); }
                $r['state']=$state;
                unset($r);
                $data['last_at']=$now;
                $this->write($data);
                return;
            }
            unset($r);
            throw new \RuntimeException('Unknown attempt');
        });
    }
}
