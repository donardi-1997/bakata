<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** The private folder could not be prepared or written. */
final class MediaStorageException extends \RuntimeException {}

/**
 * Private copy of the files the team sends (stored at once, see `keep`) and of the files customers send. Meta keeps them for 7 days, so the media command takes a copy on receipt.
 *
 * The message worker leaves every download to the independent media pass (`MediaLibrary::run`), which has its own lease.
 *
 * The folder lives in wp-content (the only path that survives releases), outside uploads/: it refuses web requests
 * and the names are random. A file leaves it only through the authenticated endpoint of the panel.
 * The state of each file is one row of `media_files`: pending, stored, too_large, no_space, unavailable, or revoked
 * (deleted in the app: treated as gone, waiting for purgeRevoked).
 */
final class MediaLibrary
{
    public const DIRECTORY = 'bakata-private-media';
    public const TYPES = ['image', 'audio', 'video', 'document', 'sticker'];
    public const MAX_FILE = 16 * 1024 * 1024;
    public const QUOTA = 1024 * 1024 * 1024;
    public const FREE_FLOOR = 3 * 1024 * 1024 * 1024;
    /** A stored file is never kept or shown longer than this, however long messages are kept. */
    public const MAX_AGE = 180 * 86400;
    /** How long Meta keeps a received file. */
    private const DEADLINE = 7 * 86400;
    /** Wait after each failed attempt. They add up to less than 7 days, and a day offline uses about half. */
    private const RETRY = [300, 1800, 7200, 21600, 43200, 86400, 86400, 172800, 172800];
    private const MAX_ATTEMPTS = 10;
    /** The media pass has its own lease, so it never waits for, or blocks, the message worker. */
    public const LEASE_KEY = 'media:lease';
    public const LEASE_SECONDS = 150;
    public const BUDGET_SECONDS = 60;
    /** The slowest file: a 20 s lookup and a 30 s download through the commerce proxy. */
    public const MEDIA_SECONDS = 50;
    /** The shortest wait between two attempts at the same file. */
    private const MIN_RETRY = 60;
    /** A file or half download nobody owns is removed once it is clearly not in progress. */
    private const ORPHAN_AGE = 3600;

    /** Only these are shown or played inside the chat; documents and stickers are always downloads. */
    private const INLINE = [
        'image' => ['image/jpeg' => 'jpg', 'image/png' => 'png', 'image/webp' => 'webp'],
        'audio' => ['audio/ogg' => 'ogg', 'audio/mpeg' => 'mp3', 'audio/mp4' => 'm4a', 'audio/aac' => 'aac', 'audio/amr' => 'amr'],
        'video' => ['video/mp4' => 'mp4', 'video/3gpp' => '3gp'],
    ];
    /** Other types that keep their name when downloaded; the rest leave as anonymous bytes. */
    private const DOWNLOADS = ['application/pdf' => 'pdf', 'text/plain' => 'txt', 'application/msword' => 'doc', 'application/vnd.ms-excel' => 'xls',
        'application/vnd.ms-powerpoint' => 'ppt', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' => 'docx',
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' => 'xlsx',
        'application/vnd.openxmlformats-officedocument.presentationml.presentation' => 'pptx'];

    /** @param ?\Closure $freeSpace bytes free on the disk of the folder; only replaced by tests */
    public function __construct(private Store $store, private ?string $root, private ?\Closure $freeSpace = null,
                                private int $quota = self::QUOTA) {}

    public static function fromWordPress(Store $store): self
    {
        return new self($store, defined('WP_CONTENT_DIR') ? rtrim((string) constant('WP_CONTENT_DIR'), '/\\') . '/' . self::DIRECTORY : null);
    }

    private function t(string $name): string { return $this->store->db->table($name); }

    /** Gives up on files that Meta no longer has or that used every attempt. */
    public function expire(): void
    {
        $now = $this->store->clock->now();
        $this->store->db->exec('UPDATE ' . $this->t('media_files') . ' SET status=?, updated_at=? WHERE status=? AND (created_at<? OR (attempts>=? AND next_attempt_at<=?))',
            ['unavailable', $now, 'pending', $now - self::DEADLINE, self::MAX_ATTEMPTS, $now]);
    }

    /**
     * One bounded pass over the due files, run by the media command and never by the message worker. Nothing is sent
     * and no other queue is touched. A file starts only while the pass still has room for its slowest case (the first
     * one always does). Without a source (no access token) no attempt is spent.
     *
     * @return array<string,mixed>
     */
    public function run(?MediaSource $source, int $limit = 20): array
    {
        try {
            if ($this->store->config->killSwitch()) { return ['skipped' => 'kill_switch']; }
            $lease = $this->store->acquireLease(self::LEASE_KEY, self::LEASE_SECONDS);
        } catch (\Throwable $e) {
            return ['skipped' => 'error', 'errors' => [get_class($e)]];
        }
        if ($lease === null) { return ['skipped' => 'lease']; }
        $result = ['media' => null, 'errors' => []];
        try {
            $start = $this->store->clock->now();
            $this->expire();
            $this->purgeRevoked();
            if ($source !== null) {
                for ($i = 0; $i < $limit; $i++) {
                    if ($i > 0 && $this->store->clock->now() > $start + self::BUDGET_SECONDS - self::MEDIA_SECONDS) { break; }
                    if (!$this->store->renewLease(self::LEASE_KEY, $lease, self::LEASE_SECONDS)) { $result['skipped_after'] = 'lease_lost'; break; }
                    $outcome = $this->fetch($source);
                    if ($outcome === null) { break; }
                    $result['media'][$outcome] = ($result['media'][$outcome] ?? 0) + 1;
                }
            }
        } catch (\Throwable $e) {
            $result['errors'][] = 'media:' . get_class($e);
        } finally {
            try { $this->store->releaseLease(self::LEASE_KEY, $lease); }
            catch (\Throwable $e) { $result['errors'][] = 'release:' . get_class($e); } // the lease expires on its own
        }
        return $result;
    }

    /**
     * Copies the next due file.
     *
     * @param int $waiting only a file that has been due for more than these seconds
     * @return ?string what happened, or null when there was nothing to do
     */
    public function fetch(MediaSource $source, int $waiting = 0): ?string
    {
        if ($this->root === null) { return null; }
        $db = $this->store->db;
        $now = $this->store->clock->now();
        $row = $db->one('SELECT f.id,f.file,f.mime,f.status,f.attempts,f.created_at,m.media FROM ' . $this->t('media_files') . ' f JOIN ' . $this->t('messages') . ' m ON m.id=f.message_id'
            . ' WHERE f.status IN (?,?) AND f.attempts<? AND f.next_attempt_at<=? AND f.created_at>=? ORDER BY f.next_attempt_at,f.id LIMIT 1',
            ['pending', 'no_space', self::MAX_ATTEMPTS, $now - ($waiting > 0 ? $waiting + 1 : 0), $now - self::DEADLINE]);
        if ($row === null) { return null; }
        $id = (int) $row['id'];
        // Every later write is fenced by this: a file deleted meanwhile stays deleted.
        $was = (string) $row['status'];
        $attempt = (int) $row['attempts'] + 1;
        // Counted before the network call: a process that dies here does not try the same file for ever.
        $db->update('media_files', ['attempts' => $attempt, 'next_attempt_at' => $this->nextAttempt($now, $attempt, (int) $row['created_at']), 'updated_at' => $now], ['id' => $id]);
        try {
            $facts = $source->media((string) (Store::decode((string) $row['media'])['id'] ?? ''));
            $declared = (int) ($facts['file_size'] ?? 0);
            if ($declared > self::MAX_FILE) { return $this->settle($id, $was, 'too_large'); }
            $this->prepare();
            if (!$this->room(max(0, $declared))) { return $this->settle($id, $was, 'no_space'); }
            $bytes = $source->download($facts);
            $size = strlen($bytes);
            if ($size > self::MAX_FILE) { return $this->settle($id, $was, 'too_large'); }
            if (!$this->room($size)) { return $this->settle($id, $was, 'no_space'); }
            $sha = $this->write((string) $row['file'], $bytes, strtolower((string) ($facts['sha256'] ?? '')));
            $mime = (string) ($facts['mime_type'] ?? '');
            $kept = $db->update('media_files', ['status' => 'stored', 'size' => $size, 'sha256' => $sha,
                'mime' => mb_substr($mime !== '' ? $mime : (string) $row['mime'], 0, 100), 'updated_at' => $now], ['id' => $id, 'status' => $was]);
            // The chat was erased, or the message deleted, while the file was travelling.
            if ($kept === 0) { $this->remove([(string) $row['file']]); return null; }
            return 'stored';
        } catch (MediaTooLargeException) {
            return $this->settle($id, $was, 'too_large'); // Meta had not declared the size
        } catch (\Throwable $e) {
            error_log('Bakata WhatsApp media: ' . get_class($e)); // never the address, the token or the content
            $this->settle($id, $was, $attempt >= self::MAX_ATTEMPTS ? 'unavailable' : 'pending');
            return 'retry';
        }
    }

    /**
     * Stores a file the team is about to send, under a new random name and within the same limits as received ones.
     * It has no row until `record`: the caller removes it if nothing records it (the sweep does after ORPHAN_AGE).
     *
     * @return array{file:string,sha256:string}|null null when the store is full or the disk is too
     * @throws MediaStorageException
     */
    public function keep(string $bytes): ?array
    {
        try { $this->prepare(); }
        catch (\RuntimeException $e) { throw new MediaStorageException($e->getMessage(), 0, $e); }
        if (!$this->room(strlen($bytes))) { return null; }
        $file = bin2hex(random_bytes(16));
        try { return ['file' => $file, 'sha256' => $this->write($file, $bytes, '')]; }
        catch (\RuntimeException $e) { throw new MediaStorageException($e->getMessage(), 0, $e); }
    }

    /** The row of a file kept for an outgoing message. It is born stored, so the media pass never asks Meta for it. */
    public function record(int $messageId, int $contactId, string $file, string $mime, int $size, string $sha256): void
    {
        $now = $this->store->clock->now();
        $this->store->db->insert('media_files', ['message_id' => $messageId, 'contact_id' => $contactId, 'file' => $file, 'mime' => $mime,
            'size' => $size, 'sha256' => $sha256, 'status' => 'stored', 'next_attempt_at' => $now, 'created_at' => $now, 'updated_at' => $now]);
    }

    /** The bytes of a private file, or null when it is not there. */
    public function read(string $file): ?string
    {
        if (!$this->has($file)) { return null; }
        $bytes = file_get_contents((string) $this->path($file));
        return $bytes === false ? null : $bytes;
    }

    /**
     * When to try again. On time it is the usual wait. After a late pass the wait is cut so the attempts still to come
     * fit before the end of the schedule (created_at plus every wait), at least MIN_RETRY apart: a long outage does not
     * use up the attempts, and a recovery near the end is never a burst.
     */
    private function nextAttempt(int $now, int $attempt, int $createdAt): int
    {
        if ($attempt >= self::MAX_ATTEMPTS) { return $now; }
        $due = $now + self::RETRY[$attempt - 1];
        $latest = $createdAt + array_sum(self::RETRY) - (self::MAX_ATTEMPTS - $attempt - 1) * self::MIN_RETRY;
        return max($now + self::MIN_RETRY, min($due, $latest));
    }

    private function settle(int $id, string $was, string $status): string
    {
        $this->store->db->update('media_files', ['status' => $status, 'updated_at' => $this->store->clock->now()], ['id' => $id, 'status' => $was]);
        return $status;
    }

    private function room(int $size): bool
    {
        $used = $this->used();
        // A restored backup has the rows but not the files: only then are the missing ones given up, once.
        if ($used + $size > $this->quota && $this->reconcile() > 0) { $used = $this->used(); }
        $free = $this->freeSpace !== null ? (float) ($this->freeSpace)() : (float) disk_free_space((string) $this->root);
        return $used + $size <= $this->quota && $free - $size >= self::FREE_FLOOR;
    }

    private function used(): int
    {
        return (int) ($this->store->db->one('SELECT SUM(size) n FROM ' . $this->t('media_files') . ' WHERE status=?', ['stored'])['n'] ?? 0);
    }

    /** Marks unavailable the stored rows whose private file is really absent; links, present files and the message stay. */
    private function reconcile(): int
    {
        $gone = 0;
        foreach ($this->store->db->all('SELECT id,file FROM ' . $this->t('media_files') . ' WHERE status=?', ['stored']) as $row) {
            $path = $this->path((string) $row['file']);
            if ($path === null || is_link($path) || file_exists($path)) { continue; }
            $gone += $this->store->db->update('media_files', ['status' => 'unavailable', 'updated_at' => $this->store->clock->now()], ['id' => (int) $row['id'], 'status' => 'stored']);
        }
        return $gone;
    }

    private function prepare(): void
    {
        $root = $this->root() ?? throw new \RuntimeException('The private media folder is a link.');
        if (!is_dir($root) && !mkdir($root, 0700, true) && !is_dir($root)) {
            throw new \RuntimeException('The private media folder could not be created.');
        }
        @chmod($root, 0700);
        $guard = $root . '/.htaccess';
        if (is_link($guard)) {
            throw new \RuntimeException('The private media folder could not be protected.');
        }
        if (!is_file($guard)) {
            if (file_put_contents($guard, "Require all denied\n") === false) {
                throw new \RuntimeException('The private media folder could not be protected.');
            }
            @chmod($guard, 0600);
        }
    }

    /** Written aside, checked and then renamed: a file with its final name is always whole. */
    private function write(string $file, string $bytes, string $expected): string
    {
        $path = $this->path($file) ?? throw new \RuntimeException('Invalid private file name.');
        $part = $path . '.part';
        if (is_link($part)) { throw new \RuntimeException('The private file name is a link.'); }
        if (is_file($part)) { @unlink($part); } // left by a pass that died
        $mask = umask(0077);
        try {
            // 'x' creates the file or fails: it never writes into something that is already there.
            $handle = fopen($part, 'xb');
            $written = $handle === false ? false : fwrite($handle, $bytes);
            if ($handle !== false) { fclose($handle); }
            if ($written !== strlen($bytes)) { throw new \RuntimeException('The file could not be written.'); }
            @chmod($part, 0600);
            $sha = (string) hash_file('sha256', $part);
            if ($expected !== '' && !hash_equals($expected, $sha)) { throw new \RuntimeException('The file does not match its checksum.'); }
            if (!rename($part, $path)) { throw new \RuntimeException('The file could not be kept.'); }
            return $sha;
        } finally {
            umask($mask);
            if (!is_link($part) && is_file($part)) { @unlink($part); }
        }
    }

    /** The folder, unless it is unknown or has been replaced by a link: then nothing is read, written or removed. */
    private function root(): ?string
    {
        if ($this->root === null) { return null; }
        clearstatcache();
        return is_link(rtrim($this->root, '/\\')) ? null : $this->root;
    }

    private function path(string $file): ?string
    {
        $root = $this->root();
        return $root !== null && preg_match('/\A[a-f0-9]{32}\z/', $file) === 1 ? $root . '/' . $file : null;
    }

    /** True while the private copy is really there (a restored backup has the row but not the file). */
    public function has(string $file): bool
    {
        $path = $this->path($file);
        return $path !== null && !is_link($path) && is_file($path);
    }

    /** True when the chat can no longer show the file: it is too old, or the folder is known and the copy is not in it. */
    public function gone(string $file, int $receivedAt): bool
    {
        return $receivedAt < $this->oldest() || ($this->root !== null && !$this->has($file));
    }

    private function oldest(): int { return $this->store->clock->now() - self::MAX_AGE; }

    /**
     * The fixed content type a file is served with, whatever the sender claimed, and whether it may be shown in place.
     *
     * @return array{mime:string,extension:string,inline:bool}
     */
    public static function presentation(string $type, string $mime): array
    {
        $mime = strtolower(trim(explode(';', $mime, 2)[0]));
        if (isset(self::INLINE[$type][$mime])) {
            return ['mime' => $mime, 'extension' => self::INLINE[$type][$mime], 'inline' => true];
        }
        $known = self::DOWNLOADS;
        foreach (self::INLINE as $types) { $known += $types; }
        return isset($known[$mime]) ? ['mime' => $mime, 'extension' => $known[$mime], 'inline' => false]
            : ['mime' => 'application/octet-stream', 'extension' => 'bin', 'inline' => false];
    }

    /**
     * What the endpoint answers for one message, by its local id, from the local copy only. A single byte range is
     * honoured so audio and video can be played and moved through.
     *
     * @return array{status:int,headers:array<string,string>,path:string,offset:int,length:int}|null
     */
    public function response(int $messageId, string $range = ''): ?array
    {
        $row = $this->store->db->one('SELECT f.file,f.mime,f.status,m.type FROM ' . $this->t('media_files') . ' f JOIN ' . $this->t('messages')
            . ' m ON m.id=f.message_id WHERE f.message_id=? AND m.created_at>=?', [$messageId, $this->oldest()]);
        if ($row === null || $row['status'] !== 'stored' || !$this->has((string) $row['file'])) { return null; }
        $path = (string) $this->path((string) $row['file']);
        $size = (int) filesize($path);
        $as = self::presentation((string) $row['type'], (string) $row['mime']);
        $status = 200;
        $offset = 0;
        $length = $size;
        $extra = [];
        if (preg_match('/\Abytes=(\d{0,12})-(\d{0,12})\z/', $range, $m) === 1 && $m[1] . $m[2] !== ''
            && !($m[1] !== '' && $m[2] !== '' && (int) $m[2] < (int) $m[1])) {
            $first = $m[1] === '' ? max(0, $size - (int) $m[2]) : (int) $m[1];
            $last = $m[1] === '' || $m[2] === '' ? $size - 1 : min($size - 1, (int) $m[2]);
            $status = $first < $size ? 206 : 416;
            $offset = $status === 206 ? $first : 0;
            $length = $status === 206 ? $last - $first + 1 : 0;
            $extra = ['Content-Range' => 'bytes ' . ($status === 206 ? $first . '-' . $last : '*') . '/' . $size];
        }
        return ['status' => $status, 'headers' => [
            'Content-Type' => $as['mime'],
            'Content-Length' => (string) $length,
            'Content-Disposition' => ($as['inline'] ? 'inline' : 'attachment') . '; filename="bakata-archivo-' . $messageId . '.' . $as['extension'] . '"',
            'X-Content-Type-Options' => 'nosniff',
            'Cache-Control' => 'private, no-store',
            'Content-Security-Policy' => 'sandbox',
            'Accept-Ranges' => 'bytes',
        ] + $extra, 'path' => $path, 'offset' => $offset, 'length' => $length];
    }

    /** @return array<string,mixed>|null the row of the file of one message */
    public function get(int $messageId): ?array
    {
        return $this->store->db->one('SELECT * FROM ' . $this->t('media_files') . ' WHERE message_id=?', [$messageId]);
    }

    /** @param list<string> $files */
    public function remove(array $files): void
    {
        foreach ($files as $file) {
            $path = $this->path($file);
            if ($path === null) { continue; }
            foreach ([$path, $path . '.part'] as $one) {
                if (!is_link($one) && is_file($one) && !@unlink($one)) { error_log('Bakata WhatsApp media: a private file could not be removed'); }
            }
        }
    }

    /**
     * Removes the files of deleted messages: the file first, its row only once the file is really gone, so whatever is
     * interrupted or fails is tried again. Call it outside any transaction.
     */
    public function purgeRevoked(): void
    {
        foreach ($this->store->db->all('SELECT id,file FROM ' . $this->t('media_files') . ' WHERE status=?', ['revoked']) as $row) {
            $path = $this->path((string) $row['file']);
            if ($path === null) { continue; }
            $this->remove([(string) $row['file']]);
            clearstatcache();
            if (file_exists($path) || file_exists($path . '.part')) { continue; }
            $this->store->db->exec('DELETE FROM ' . $this->t('media_files') . ' WHERE id=?', [(int) $row['id']]);
        }
    }

    /** Forgets files whose message is gone or older than MAX_AGE, then removes anything in the folder that no row owns. */
    public function sweep(): void
    {
        $table = $this->t('media_files');
        $gone = $this->store->db->transaction(function () use ($table): array {
            $rows = $this->store->db->all('SELECT id,file FROM ' . $table . ' WHERE message_id NOT IN (SELECT id FROM '
                . $this->t('messages') . ' WHERE created_at>=?)', [$this->oldest()]);
            foreach ($rows as $row) { $this->store->db->exec('DELETE FROM ' . $table . ' WHERE id=?', [(int) $row['id']]); }
            return array_map('strval', array_column($rows, 'file'));
        });
        $this->remove($gone);
        $this->purgeRevoked();
        $root = $this->root();
        if ($root === null || !is_dir($root)) { return; }
        foreach (scandir($root) ?: [] as $name) {
            $path = $root . '/' . $name;
            if ($name === '.htaccess' || is_link($path) || !is_file($path) || (int) filemtime($path) > time() - self::ORPHAN_AGE) { continue; }
            if (str_ends_with($name, '.part') || $this->store->db->one('SELECT id FROM ' . $table . ' WHERE file=?', [$name]) === null) { @unlink($path); }
        }
    }
}
