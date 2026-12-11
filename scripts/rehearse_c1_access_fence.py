"""Real systemd socket/proxy fence on disposable hosted runner only."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0,str(Path(sys.argv[1])/"scripts"))
from bakata_c1_access_fence import AccessFence, UNITS, SOCKET
from bakata_c1_swap_journal import Journal

def run(*args):
    return subprocess.run(args,check=True,capture_output=True,timeout=100).stdout

def main():
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert not run("/usr/bin/ss","-H","-ltn","sport = :8080")
    root=Path(sys.argv[1])
    with tempfile.TemporaryDirectory(prefix="c1-fence-",dir="/var/lib") as temp:
        fence=AccessFence(Journal(Path(temp)/"transaction.json"))
        tx="a"*64
        paths=[]
        try:
            for unit in UNITS:
                dest=Path("/run/systemd/system")/unit
                assert not dest.exists() and not dest.is_symlink()
                assert run("systemctl","show","-p","LoadState","--value",unit).strip()==b"not-found"
                source=(root/"infra/nginx/systemd"/unit).read_text()
                source=source.replace("/var/lib/bakata-c1-swap/access-fence",str(fence.path))
                # Fixture only: substitute the production endpoint resolver
                # and its Docker/runtime dependencies with a local endpoint.
                source="\n".join(line for line in source.splitlines() if not line.startswith(("BindsTo=","After=")))+"\n"
                if unit.endswith("-prepare.service"):
                    source=source.replace("ExecStart=/usr/bin/python3 /usr/local/lib/bakata/bakata_prod_upstream.py","ExecStart=/bin/sh -c 'echo BAKATA_UPSTREAM=127.0.0.1:18081 > /run/bakata-wordpress-upstream/endpoint.env'")
                if unit==SOCKET:
                    source=source.replace("[Unit]","[Unit]\nRequires=bakata-wordpress-upstream-prepare.service\nAfter=bakata-wordpress-upstream-prepare.service")
                dest.write_text(source)
                paths.append(dest)
            run("systemctl","daemon-reload")
            run("systemctl","start",SOCKET)
            with socket.create_connection(("127.0.0.1",8080),timeout=3):
                pass
            fence.close(tx)
            fence.verify_closed(tx)
            for unit in UNITS:
                subprocess.run(["systemctl","start",unit],capture_output=True,timeout=30)
            fence.verify_closed(tx)
            try:
                socket.create_connection(("127.0.0.1",8080),timeout=2).close()
            except OSError:
                pass
            else:
                raise AssertionError("closed listener reachable")
            print("C1_FENCE real_systemd_restart_refused PASS",flush=True)
            fence.reopen(tx,validate_terminal=lambda: fence.verify_closed(tx))
            with socket.create_connection(("127.0.0.1",8080),timeout=3):
                pass
            print("C1_FENCE real_systemd_reopen PASS",flush=True)
        finally:
            if paths:
                subprocess.run(["systemctl","stop",*[x.name for x in paths]],capture_output=True,timeout=100)
                for path in paths:
                    path.unlink()
                run("systemctl","daemon-reload")

if __name__=="__main__":
    main()
