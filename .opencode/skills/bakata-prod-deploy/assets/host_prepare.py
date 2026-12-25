#!/usr/bin/env python3
"""Prepare the release described in release.json on bakata-prod-4gb: build, backup, pin policy. Does NOT activate it.

Stops at the first mismatch. Order: read-only checks, build in a private folder, move only the
final tree into releases, verified backup (WordPress stops for some seconds), policy last.
Output is in Spanish because the owner runs it and pastes it back.
"""
import datetime as dt
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

R = Path(os.environ.get("BK_TEST_ROOT", "/"))
HERE = Path(__file__).resolve().parent
DATA = json.loads((HERE / "release.json").read_text(encoding="utf-8"))
COMMIT, BPR, PREVIOUS = DATA["commit"], DATA["bpr_sha256"], DATA["previous"]
SRV, ETC, VAR = R / "srv/bakata", R / "etc/bakata", R / "var/lib/bakata/production"
RELEASES, POLICY = SRV / "releases", ETC / "migration-policy.json"
KEEP = R / "root" / ("bakata-rollback-" + COMMIT[:8])
sys.path.insert(0, str(HERE / "tools"))


def need(ok, text):
    if not ok:
        sys.exit("\nDETENIDO. No se cumple: " + text + "\nLa tienda sigue en el release anterior.")
    print("  ok  " + text, flush=True)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def wordpress_answers(wait=0):
    """Through the local entry proxy, the same path the public site uses."""
    if "BK_TEST_ROOT" in os.environ:
        return not (R / "wordpress-down").exists()
    deadline = time.monotonic() + wait
    while True:
        try:
            link = http.client.HTTPConnection("127.0.0.1", 8080, timeout=15)
            link.request("GET", "/wp-login.php", headers={"Host": "bakata.store", "X-Forwarded-Proto": "https"})
            if link.getresponse().status < 500:
                return True
        except (OSError, http.client.HTTPException):
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(3)


def write_private(path, data):
    temp = path.with_name(path.name + ".nuevo")
    temp.unlink(missing_ok=True)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def main():
    os.umask(0o022)
    print("1. Comprobaciones (solo lectura)")
    need(DATA["policy"] in ("no-data-change", "backward-compatible") and len(COMMIT) == 40 and len(BPR) == 64, "datos del release completos: " + COMMIT[:8])
    need(os.geteuid() == 0, "se ejecuta como root")
    need(sha(HERE / "bakata-release.zip") == BPR, "el paquete es exactamente el verificado")
    need(wordpress_answers(), "WordPress responde antes de empezar")
    current = Path(os.readlink(SRV / "current")).name
    need(current == PREVIOUS, "produccion corre el release esperado (" + PREVIOUS[:8] + ")")
    journal = json.loads((VAR / "release-journal.json").read_text())
    need(journal.get("state") == "succeeded" and Path(journal.get("target", "")).name == PREVIOUS,
         "el ultimo despliegue termino bien")
    need(not (VAR / "installation-in-progress").exists(), "no hay una instalacion en curso")
    policy = json.loads(POLICY.read_text())
    digest = policy.get("release_digest")
    previous_digest = PREVIOUS.split("-")[1]
    manifest = json.loads((RELEASES / PREVIOUS / "runtime-manifest.json").read_text())
    aux_sha = manifest["auxiliary_manifest_sha256"]
    aux = [p.parent for p in (SRV / "auxiliary").glob("*/auxiliary-manifest.json") if sha(p) == aux_sha]
    need(len(aux) == 1, "las fuentes auxiliares son las del release actual")
    need(shutil.disk_usage(SRV).free > 2 * 1024 ** 3, "hay espacio en disco")

    print("2. Construir el release (no afecta la tienda)")
    import bakata_candidate_runtime_layer as layer
    import bakata_prod_release_executor as executor
    import bakata_release_mounts as mounts
    work = SRV / ("bakata-release-stage-" + COMMIT[:8])
    work.mkdir(mode=0o700, exist_ok=True)
    existing = [p.name for p in RELEASES.glob(COMMIT + "-*")]
    mounts.stage(work, HERE / "bakata-release.zip", BPR, COMMIT)
    if existing:  # rerun after a later failure: rebuild beside it and compare
        need(len(existing) == 1, "hay un solo release para este commit")
    result = layer.build(source_commit=COMMIT, bpr_artifact=HERE / "bakata-release.zip", bpr_sha256=BPR,
                         auxiliary_dir=aux[0], auxiliary_sha256=aux_sha, release_root=work,
                         staging_tools=HERE / "tools")
    need(result.get("status") == "prepared", "release armado y verificado " + str(result.get("error_class", "")))
    identity = result["runtime_sha256"]
    final = RELEASES / (COMMIT + "-" + identity)
    if existing:
        need(existing[0] == final.name and sha(final / "runtime-manifest.json") == identity,
             "el release ya preparado es identico")
    else:
        os.rename(work / final.name, final)
        layer.sync(RELEASES)
    need([p.name for p in RELEASES.glob(COMMIT + "-*")] == [final.name], "un unico release para este commit")
    need(len(json.loads((final / "runtime-manifest.json").read_text())["files"]) == result["file_count"],
         "manifiesto completo: " + str(result["file_count"]) + " archivos")

    try:
        whole = executor.verify_release(final) is not None
    except (OSError, ValueError):
        whole = False
    need(whole, "cada archivo del release coincide con su manifiesto")

    print("3. Guardar la politica para volver atras")
    KEEP.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved = KEEP / "migration-policy.json"
    if digest == previous_digest:
        write_private(saved, POLICY.read_bytes())
    need(saved.exists() and json.loads(saved.read_text())["release_digest"] == previous_digest,
         "politica del release actual guardada en " + str(saved))

    print("4. Respaldo verificado (WordPress se detiene unos segundos)")
    root = R / "var/backups/bakata-prod-candidate"
    earlier = {p.name for p in root.glob("backup-*")}
    if os.environ.get("BK_TEST_BACKUP"):
        run = subprocess.run(os.environ["BK_TEST_BACKUP"], shell=True)
    else:
        run = subprocess.run([sys.executable, str(HERE / "tools/bakata_prod_backup.py")])
    if run.returncode and not wordpress_answers(wait=90):
        sys.exit("\nATENCION: fallo el respaldo y WordPress NO responde. Avisar ya: hay que levantarlo.")
    need(run.returncode == 0, "respaldo terminado")
    fresh = sorted(p.name for p in root.glob("backup-*") if p.is_dir() and p.name not in earlier)
    need(len(fresh) == 1, "este paso creo un respaldo")
    latest = fresh[0]
    age = dt.datetime.now(dt.timezone.utc) - dt.datetime.strptime(latest, "backup-%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
    need(dt.timedelta(minutes=-1) < age < dt.timedelta(minutes=30), "respaldo nuevo: " + latest)

    need(wordpress_answers(wait=90), "WordPress volvio a responder despues del respaldo")

    print("5. Fijar la politica del release nuevo")
    write_private(POLICY, (json.dumps({
        "schema": "bakata-migration-policy-v1", "release_digest": identity, "policy": DATA["policy"],
        "evidence": DATA["evidence"] + "; BPR artifact " + BPR + "; fresh backup " + latest}, sort_keys=True) + "\n").encode())
    need(json.loads(POLICY.read_text())["release_digest"] == identity, "politica fijada")
    print("\nLISTO PARA DESPLEGAR\nSHA    " + COMMIT + "\nDIGEST " + identity + "\nLa tienda sigue en el release anterior.")


if __name__ == "__main__":
    main()
