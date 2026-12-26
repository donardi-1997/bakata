#!/usr/bin/env python3
"""Operator side of a production deploy, run on the owner's Windows PC. See ../SKILL.md.

check    read-only: public site, CI of the commit, last deploy, local runner
package  official artifact, compared with git, host script rehearsed, bundle for the owner
launch   turn the local runner on, deploy or revert, verify, turn it off again
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
RUNNER = Path(r"C:\actions-runner")
GIT_BASH = Path(r"C:\Program Files\Git\usr\bin")
SITE = "https://bakata.store"
SSH = r'-i "$HOME\.ssh\LightsailDefaultKey-us-east-1.pem"'
TARGET = "ubuntu@98.86.5.107"
IMAGE = "python:3.12-slim"
CODE = ("wp-content/themes/bakata", "wp-content/plugins/bakata-core", "wp-content/plugins/bakata-agent-dashboard")
TOOLS = ("bakata_candidate_runtime_layer", "bakata_prod_backup", "bakata_prod_release_executor",
         "bakata_release_mounts", "bpr_qa_artifact", "bpr_qa_rehearsal")
PATHS = ("/", "/shop/", "/wp-login.php", "/wp-json/", "/wp-content/uploads/", "/wp-cron.php", "/xmlrpc.php")


def stop(text):
    sys.exit("STOP: " + text)


def run(*argv, **options):
    result = subprocess.run(argv, cwd=ROOT, capture_output=True, **options)
    if result.returncode:
        stop("%s failed: %s" % (" ".join(map(str, argv[:4])), result.stderr.decode("utf-8", "replace")[-600:]))
    return result.stdout


def gh(*argv):
    return json.loads(run("gh", *argv) or b"null")


def fetch(path):
    try:
        with urllib.request.urlopen(SITE + path, timeout=25) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as error:
        return error.code, b""
    except OSError:
        return 0, b""


def site():
    return {path: fetch(path)[0] for path in PATHS}


def broken(codes):
    """Routes WordPress or nginx cannot serve. 503 is how nginx keeps the store closed, not a failure."""
    return ["%s=%s" % (path, code) for path, code in codes.items()
            if code in (0, 500, 502, 504) or (path == "/wp-login.php" and code != 200)]


def commit(name):
    run("git", "fetch", "-q", "origin", "main")
    sha = run("git", "rev-parse", "--verify", (name or "origin/main") + "^{commit}").decode().strip()
    if subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/main"], cwd=ROOT).returncode:
        stop(sha + " is not on main")
    rows = gh("run", "list", "--commit", sha, "--workflow", "ci.yml", "--json", "status,conclusion,headSha")
    if not any(r["headSha"] == sha and r["status"] == "completed" and r["conclusion"] == "success" for r in rows):
        stop("no green ci.yml run for exactly " + sha)
    return sha


def record(run_id):
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(["gh", "run", "download", str(run_id), "--pattern", "deploy-record-*", "--dir", folder],
                       cwd=ROOT, capture_output=True)
        found = list(Path(folder).rglob("deploy-record.json"))
        return json.loads(found[0].read_text(encoding="utf-8")) if found else {}


def deployed():
    """Release name of the newest verified production deploy or revert."""
    for row in gh("run", "list", "--workflow", "deploy-release-ssh.yml", "--limit", "30", "--json", "databaseId,conclusion"):
        data = record(row["databaseId"]) if row["conclusion"] == "success" else {}
        if data.get("environment") == "production" and data.get("outcome") == "succeeded":
            return data["executor"]["release"].rsplit("/", 1)[1]
    stop("no verified production deploy record; ask the owner for `readlink /srv/bakata/current`")


def dispatched(workflow, title, *fields):
    """Dispatch a workflow and return the id of exactly that run, never a guess from its time."""
    def titled():
        rows = subprocess.run(["gh", "run", "list", "--workflow", workflow, "--limit", "50", "--json",
                               "databaseId,displayTitle,event"], cwd=ROOT, capture_output=True)
        return None if rows.returncode else {str(r["databaseId"]) for r in json.loads(rows.stdout)
                                             if r["displayTitle"] == title and r["event"] == "workflow_dispatch"}
    earlier = titled()
    answer = run("gh", "workflow", "run", workflow, "--ref", "main", *[x for f in fields for x in ("-f", f)])
    found = re.search(rb"/actions/runs/([0-9]+)", answer)
    if found:
        return found.group(1).decode()
    # Older gh prints no address. Accept a run only if it is the single new one with this exact title.
    for _ in range(20 if earlier is not None else 0):
        fresh = (titled() or set()) - earlier
        if len(fresh) == 1:
            return fresh.pop()
        if fresh:
            break
        time.sleep(3)
    stop(workflow + " was dispatched but its run is not certain; find it before dispatching again")


def finished(run_id, minutes):
    """Conclusion of the run, or "unfinished". A failed query is not an answer: ask again."""
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        answer = subprocess.run(["gh", "run", "view", str(run_id), "--json", "status,conclusion"],
                                cwd=ROOT, capture_output=True)
        row = json.loads(answer.stdout) if answer.returncode == 0 else {}
        if row.get("status") == "completed":
            return row["conclusion"]
        time.sleep(8)
    return "unfinished"


def listeners():
    names = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace").stdout
    return re.findall(r'"(Runner\.(?:Listener|Worker)\.exe)"', names)


def runner_environment():
    """Git's bash before WSL's: with WSL's, the first deploy step fails (2026-12-25)."""
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(GIT_BASH), str(Path(sys.executable).parent), env["PATH"]])
    if Path(shutil.which("bash", path=env["PATH"]) or "").parent != GIT_BASH:
        stop("bash does not resolve to Git's")
    return env


def check(args):
    sha, current, codes = commit(args.sha), deployed(), site()
    print("commit    %s, CI green\nrunning   %s\nsite      %s" % (sha, current, codes))
    print("runner    %s" % (listeners() or "off"))
    print("changes since the running release:")
    print(run("git", "diff", "--stat=100", current[:40], sha, "--", *CODE).decode("utf-8")[-1500:] or "  none")
    if broken(codes):
        stop("fix this first: " + ", ".join(broken(codes)))


def package(args):
    sha, previous = commit(args.sha), args.previous or deployed()
    if previous[:40] == sha:
        stop("that commit is already running")
    build = dispatched("bpr-release-artifact.yml", "BPR release artifact " + sha, "source_commit=" + sha)
    if finished(build, 15) != "success":
        stop("artifact run %s failed" % build)
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        run("gh", "run", "download", str(build), "--dir", str(folder / "in"))
        data = next((folder / "in").rglob("bakata-release.zip")).read_bytes()
        origin = next((folder / "in").rglob("provenance.json")).read_text(encoding="utf-8")
        digest = hashlib.sha256(data).hexdigest()
        if digest not in origin or sha not in origin:
            stop("provenance does not name this artifact and commit")
        tree = dict(reversed(row.split("\t")) for row in run("git", "ls-tree", "-r", sha, "--", *CODE).decode().splitlines())
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            blobs = {n: archive.read(n) for n in archive.namelist() if n.startswith("wp-content/")}
        if set(blobs) != set(tree) or any(
                hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest() != tree[n].split()[2] for n, b in blobs.items()):
            stop("the artifact differs from git")
        print("artifact  %s, %d files identical to git" % (digest, len(blobs)))
        text = lambda path: run("git", "show", sha + ":" + path).replace(b"\r\n", b"\n")
        files = {"tools/%s.py" % t: text("scripts/%s.py" % t) for t in TOOLS}
        for name in ("__init__", "composite_runtime"):  # The verifier of a release imports this package.
            files["tools/intelligence/%s.py" % name] = text("services/intelligence/intelligence/%s.py" % name)
        files["host_prepare.py"] = (HERE / "host_prepare.py").read_bytes().replace(b"\r\n", b"\n")
        files["bakata-release.zip"] = data
        files["release.json"] = json.dumps({"commit": sha, "bpr_sha256": digest, "previous": previous,
                                            "policy": args.policy, "evidence": args.evidence}, indent=1).encode()
        for name, body in files.items():
            (folder / "pkg" / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / "pkg" / name).write_bytes(body)
        # The rehearsal verifies with the code of this commit, and has only what the bundle carries: the host has no more.
        verifier = io.BytesIO(run("git", "archive", sha, "infra/ops-control/release_executor.py"))
        with tarfile.open(fileobj=verifier) as archive:
            archive.extractall(folder / "src")
        mounts = {folder / "pkg": "/pkg", HERE / "rehearse.py": "/rehearse.py",
                  folder / "src/infra/ops-control/release_executor.py": "/release_executor.py"}
        lab = subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "--hostname", "ip-172-26-7-217",
             "-e", "PYTHONDONTWRITEBYTECODE=1", *[x for a, b in mounts.items() for x in ("-v", "%s:%s:ro" % (a, b))],
             IMAGE, "python", "/rehearse.py"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        passed = len(re.findall(r"^ok  ", lab.stdout, re.M))
        if lab.returncode or "fallos: 0" not in lab.stdout:
            stop("rehearsal failed\n" + (lab.stdout + lab.stderr)[-1500:])
        print("rehearsal %d checks passed" % passed)
        name = "bakata-" + sha[:8]
        args.out.mkdir(parents=True, exist_ok=True)
        bundle = args.out / (name + ".tgz")
        with tarfile.open(bundle, "w:gz") as archive:
            for member, body in sorted(files.items()):
                info = tarfile.TarInfo(member)
                info.size, info.mode, info.mtime = len(body), 0o644, int(time.time())
                archive.addfile(info, io.BytesIO(body))
    pin = hashlib.sha256(bundle.read_bytes()).hexdigest()
    # No double quotes in the remote part: Windows PowerShell 5.1 drops them.
    # The checked copy is the extracted one, already out of reach of other users.
    remote = ("sudo install -d -m 700 /root/{0} && sudo install -m 600 /tmp/{0}.tgz /root/{0}/{0}.tgz && "
              "sudo sha256sum /root/{0}/{0}.tgz | grep -q ^{1} && sudo tar -xzf /root/{0}/{0}.tgz -C /root/{0} && sudo python3 /root/{0}/host_prepare.py || echo NO-COMPLETADO").format(name, pin)
    print("\nLine for the owner (PowerShell):\n\nscp %s \"%s\" %s:/tmp/; if ($?) { ssh -t %s %s '%s' }"
          % (SSH, bundle, TARGET, SSH, TARGET, remote))


def launch(args):
    sha = commit(args.sha)
    before = site()
    if broken(before) and args.operation == "deploy":
        stop("fix this first: " + ", ".join(broken(before)))
    rows = gh("run", "list", "--workflow", "deploy-release-ssh.yml", "--limit", "20", "--json", "databaseId,status")
    if any(r["status"] != "completed" for r in rows):
        stop("another deploy run is waiting or running; our runner would take it")
    if listeners():
        stop("a runner is already on and it is not ours; find out who started it")
    if args.operation == "deploy":
        if not re.fullmatch(r"[0-9a-f]{64}", args.digest or ""):
            stop("--digest is the 64-hex DIGEST the owner pasted")
        target, fields = sha, ["release_digest=" + args.digest]
    else:
        target = commit(args.base) if args.base else stop("--base is the release to go back to")
        fields = ["base_sha=" + target]
    env, build, log = runner_environment(), None, Path(tempfile.gettempdir()) / "bakata-runner.log"
    with open(log, "wb") as output:
        runner = subprocess.Popen(["cmd.exe", "/c", str(RUNNER / "run.cmd")], cwd=RUNNER, env=env, stdout=output,
                                  stderr=output, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    asked, result = False, None
    try:
        for _ in range(100):
            if b"Listening for Jobs" in log.read_bytes():
                break
            time.sleep(3)
        else:
            stop("the runner did not connect: " + log.read_text(errors="replace")[-400:])
        print("runner    on, with Git's bash")
        if args.dry_run:
            return print("dry run   nothing dispatched")
        asked = True
        build = dispatched("deploy-release-ssh.yml", "SSH %s production %s" % (args.operation, sha), "operation=" + args.operation, "environment=production",
                           "sha=" + sha, "confirm=production", *fields)
        print("run       https://github.com/donardi-1997/bakata/actions/runs/%s" % build, flush=True)
        result = finished(build, 50)
    finally:
        if asked and result in (None, "unfinished"):
            print("runner    LEFT ON (PID %s): run %s may still be deploying. Turn it off only after seeing it finished"
                  % (runner.pid, build or "UNKNOWN, look for it in GitHub Actions"), flush=True)
        else:
            subprocess.run(["taskkill", "/PID", str(runner.pid), "/T", "/F"], capture_output=True)
            time.sleep(2)
            print("runner    %s" % (listeners() or "off"))
    data = record(build)
    row, after = data.get("executor") or {}, site()
    for _ in range(5):
        if after == before and not broken(after):
            break
        time.sleep(10)
        after = site()
    print("result    %s, state %s, verified %s, release %s" % (
        result, row.get("state"), row.get("verified"), str(row.get("release")).rsplit("/", 1)[-1]))
    print("site      %s" % ("same as before" if after == before else "%s -> %s" % (before, after)))
    if (result != "success" or data.get("outcome") != "succeeded" or row.get("sha") != target
            or row.get("verified") is not True):
        stop("not deployed; read the run before anything else, never repeat it blindly")
    assets = [n for n in run("git", "ls-tree", "-r", "--name-only", target, "--", *CODE[:2]).decode().splitlines()
              if "/assets/" in n and n.endswith((".css", ".js"))]
    wrong = [n for n in assets if fetch("/" + n)[1] != run("git", "show", target + ":" + n)]
    print("served    %d css/js files, %d different from git %s" % (len(assets), len(wrong), wrong[:3]))
    opened = [path for path in PATHS if before[path] == 503 and after[path] < 400]
    if broken(after) or wrong or opened:
        stop("deployed, but the site does not look right: %s" % ", ".join(
            broken(after) + ["now open to the public: " + path for path in opened] + wrong[:3]))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("check")
    one.add_argument("sha", nargs="?", help="commit on main (default: its tip)")
    two = commands.add_parser("package")
    two.add_argument("sha")
    two.add_argument("--policy", required=True, choices=["no-data-change", "backward-compatible"])
    two.add_argument("--evidence", required=True, help="one line: why that policy is true")
    two.add_argument("--previous", help="<sha>-<digest> now running (default: from the last deploy record)")
    two.add_argument("--out", type=Path, default=Path.home() / "Documents" / "bakata-deploy")
    three = commands.add_parser("launch")
    three.add_argument("sha", help="deploy: release to install; revert: release being rolled back")
    three.add_argument("--digest")
    three.add_argument("--operation", choices=["deploy", "revert"], default="deploy")
    three.add_argument("--base", help="revert only: commit to go back to")
    three.add_argument("--dry-run", action="store_true", help="runner on and off, nothing dispatched")
    args = parser.parse_args()
    {"check": check, "package": package, "launch": launch}[args.command](args)


if __name__ == "__main__":
    main()
