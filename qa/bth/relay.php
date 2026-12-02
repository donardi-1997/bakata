<?php
// Transport only: fixed loopback Apache endpoint in the verified clone.
$peer = @stream_socket_client('tcp://127.0.0.1:80', $errno, $error, 3);
if ($peer === false) {
    exit(1);
}
stream_set_timeout($peer, 15);
stream_set_blocking(STDIN, false);
function bth_write_all($target, string $data): void {
    while ($data !== '') {
        $written = fwrite($target, $data);
        if ($written === false || $written === 0) {
            throw new RuntimeException('relay write failed');
        }
        $data = substr($data, $written);
    }
    fflush($target);
}
$input = true;
try {
    while (!feof($peer)) {
        $read = $input ? [STDIN, $peer] : [$peer];
        $write = null;
        $except = null;
        $ready = stream_select($read, $write, $except, 15);
        if ($ready === false || $ready === 0) {
            break;
        }
        foreach ($read as $source) {
            $bytes = fread($source, 16384);
            if ($bytes === false) {
                throw new RuntimeException('relay read failed');
            }
            if ($source === STDIN) {
                if ($bytes !== '') {
                    bth_write_all($peer, $bytes);
                }
                if (feof(STDIN)) {
                    $input = false;
                    stream_socket_shutdown($peer, STREAM_SHUT_WR);
                }
            } else {
                if ($bytes !== '') {
                    bth_write_all(STDOUT, $bytes);
                }
                if (feof($peer)) {
                    break 2;
                }
            }
        }
    }
} finally {
    fclose($peer);
}
