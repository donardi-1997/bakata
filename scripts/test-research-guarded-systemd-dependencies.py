"""Exercise candidate unit dependencies on a disposable GitHub-hosted VM.

Copies only the Unit and Install dependency metadata into unique mock units.
No actual Docker, firewall, production unit or reader invocation is involved.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

SOURCE=Path(__file__).resolve().parents[1]/"infra/research-worker/systemd"
RUNTIME=Path("/run/systemd/system")


def ctl(*args,check=True):
    return subprocess.run(["/usr/bin/systemctl",*args],check=check,
                          timeout=30,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)


def exercise(fail):
    prefix="bakata-ci-guarded-"+uuid.uuid4().hex
    names={role:prefix+"-"+role+".service" for role in ("stop","docker","recovery","rehearsal")}
    originals={"bakata-guarded-boot-stop.service":names["stop"],
               "docker.service":names["docker"],
               "bakata-guarded-boot-recovery.service":names["recovery"],
               "bakata-guarded-rehearsal.service":names["rehearsal"]}
    files=[]
    requires=RUNTIME/(names["docker"]+".requires")
    link=requires/names["stop"]
    with tempfile.TemporaryDirectory(prefix="bakata-ci-guarded-") as temp:
        marker=Path(temp)/"order"
        try:
            for role,original in (("stop","bakata-guarded-boot-stop.service"),
                                  ("recovery","bakata-guarded-boot-recovery.service"),
                                  ("rehearsal","bakata-guarded-rehearsal.service"),
                                  ("docker",None)):
                if original:
                    raw=(SOURCE/original).read_text()
                    unit=raw.split("[Unit]",1)[1].split("[Service]",1)[0]
                    # Remove only runtime-path conditions: mock has no pilot state.
                    unit="\n".join(line for line in unit.splitlines()
                                   if not line.startswith("ConditionPath"))
                    for old,new in originals.items():
                        unit=unit.replace(old,new)
                    if role=="stop":
                        install=raw.split("[Install]",1)[1]
                        if "RequiredBy=docker.service" not in install.splitlines():
                            raise AssertionError("Missing hard Docker dependency")
                else:
                    unit="Description=Isolated mock Docker service"
                cmd="/usr/bin/false" if fail and role=="stop" else f"/bin/sh -c 'echo {role} >> {marker}'"
                text="[Unit]\n"+unit+"\n[Service]\nType=oneshot\nExecStart="+cmd+"\n"
                if role=="docker":
                    text+="RemainAfterExit=yes\n"
                dest=RUNTIME/names[role]
                with dest.open("x") as f:
                    files.append(dest)
                    f.write(text)
            # Model the exact RequiredBy install edge without enabling real units.
            requires.mkdir()
            link.symlink_to(RUNTIME/names["stop"])
            ctl("daemon-reload")
            result=ctl("start",names["rehearsal"],check=False)
            order=marker.read_text().splitlines() if marker.exists() else []
            if fail:
                if result.returncode==0 or order:
                    raise AssertionError(f"Failure did not block admission: {result.returncode}, {order}")
                # Independently prove the Docker edge, not just the rehearsal edge.
                direct=ctl("start",names["docker"],check=False)
                if direct.returncode==0 or marker.exists():
                    raise AssertionError("Required stop did not block mock Docker")
                print("GUARDED_DEPENDENCY_FAILURE_BLOCKS_MOCK_DOCKER_AND_REHEARSAL",flush=True)
            else:
                if result.returncode!=0 or order!=["stop","docker","recovery","rehearsal"]:
                    raise AssertionError(f"Unexpected order: {order}; {result.stdout}")
                print("GUARDED_DEPENDENCY_ORDER_PASS",flush=True)
        finally:
            ctl("stop",*names.values(),check=False)
            ctl("reset-failed",*names.values(),check=False)
            if link.is_symlink():
                link.unlink()
            if requires.is_dir():
                requires.rmdir()
            for dest in files:
                dest.unlink()
            ctl("daemon-reload")


def exercise_socket(failed):
    """Real AF_UNIX socket activation, mock daemon and both mock guards."""
    import socket
    import time
    prefix="bk-ci-"+uuid.uuid4().hex[:12]
    daemon=prefix+".service"
    trigger=prefix+".socket"
    guards={kind:prefix+"-"+kind+".service" for kind in ("guarded","live")}
    sources={"guarded":"bakata-guarded-boot-stop.service",
             "live":"bakata-live-egress-stop.service"}
    files=[]
    requires=RUNTIME/(daemon+".requires")
    with tempfile.TemporaryDirectory(prefix="bk-socket-") as temp:
        address=str(Path(temp)/"docker.sock")
        marker=Path(temp)/"order"
        def write(name,text):
            dest=RUNTIME/name
            with dest.open("x") as f:
                files.append(dest)
                f.write(text)
        try:
            requires.mkdir()
            for kind,name in guards.items():
                raw=(SOURCE/sources[kind]).read_text()
                unit=raw.split("[Unit]",1)[1].split("[Service]",1)[0]
                assert "RequiredBy=docker.service" in raw.split("[Install]",1)[1].splitlines()
                assert all(x in unit for x in ("nftables.service","ufw.service","firewalld.service"))
                unit="\n".join(x for x in unit.splitlines() if not x.startswith("ConditionPath"))
                unit=unit.replace("docker.service",daemon)
                # Use real installed systemd ordering only for the mock units;
                # never start or depend on the real research recovery units.
                unit=unit.replace(" bakata-guarded-boot-recovery.service","").replace(" bakata-live-pilot-recovery.service","")
                cmd="/usr/bin/false" if failed==kind else f"/bin/sh -c 'echo {kind} >> {marker}'"
                write(name,"[Unit]\n"+unit+"\n[Service]\nType=oneshot\nExecStart="+cmd+"\n")
                (requires/name).symlink_to(RUNTIME/name)
            write(trigger,"[Socket]\nListenStream="+address+"\nService="+daemon+"\n")
            write(daemon,"[Unit]\nRequires="+trigger+"\nAfter="+trigger+"\n[Service]\nType=oneshot\nRemainAfterExit=yes\nExecStart=/bin/sh -c 'echo daemon >> "+str(marker)+"'\n")
            ctl("daemon-reload")
            ctl("start",trigger)
            assert not marker.exists(), "Socket listen started a daemon"
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
                conn.settimeout(2)
                conn.connect(address)
                deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    rows=marker.read_text().splitlines() if marker.exists() else []
                    if failed:
                        if ctl("is-failed",guards[failed],check=False).returncode==0:
                            # Wait for the activation transaction to settle.
                            result=ctl("start",daemon,check=False)
                            assert result.returncode!=0
                            rows=marker.read_text().splitlines() if marker.exists() else []
                            assert "daemon" not in rows
                            print("SOCKET_ADMISSION_BLOCKED_"+failed.upper(),flush=True)
                            break
                    elif "daemon" in rows:
                        assert rows[-1]=="daemon" and sorted(rows[:-1])==["guarded","live"]
                        print("SOCKET_ADMISSION_BOTH_GUARDS_PASS",flush=True)
                        break
                    time.sleep(.1)
                else:
                    raise AssertionError("Socket activation did not settle")
        finally:
            ctl("stop",trigger,daemon,*guards.values(),check=False)
            ctl("reset-failed",trigger,daemon,*guards.values(),check=False)
            for name in guards.values():
                link=requires/name
                if link.is_symlink():link.unlink()
            if requires.is_dir():requires.rmdir()
            for dest in files:dest.unlink()
            ctl("daemon-reload")


if __name__=="__main__":
    if (os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true"
            or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted"
            or not RUNTIME.is_dir()):
        raise SystemExit("Disposable GitHub-hosted systemd runner required")
    exercise(True)
    exercise(False)
    exercise_socket('guarded')
    exercise_socket('live')
    exercise_socket(None)
