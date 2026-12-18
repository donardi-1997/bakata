"""Explicit one-shot OpenCode dispatch for imported BBR requests."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

import bab
import bbr_fs
import bbr
import bbr_identity


def bbr_unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate approval key")
        result[key] = value
    return result


def require_idle(cli, session, agent="A2"):
    """Check observed v2.4.5 session timestamps; not an atomic reservation."""
    result = subprocess.run(
        [str(cli), "api", "session.list"],
        capture_output=True, timeout=30, check=True)
    if len(result.stdout) > 1024 * 1024:
        raise ValueError("oversized session listing")
    listing = json.loads(result.stdout, object_pairs_hook=bbr_unique)
    if not isinstance(listing, dict) or not isinstance(listing.get("data"), list):
        raise ValueError("invalid session listing")
    matches = [s for s in listing["data"] if isinstance(s, dict) and s.get("id") == session]
    if len(matches) != 1:
        raise ValueError("session not uniquely present")
    status = matches[0]
    times = status.get("time")
    if (status.get("title") != agent or status.get("parentID")
            or status.get("outcome") != "succeeded" or not isinstance(times, dict)
            or type(times.get("busy")) is not int or type(times.get("idle")) is not int
            or not 0 < times["busy"] < times["idle"]):
        raise ValueError("session idle not confirmed")



def dispatch(root, request_id, *, cli, session, model, apply=False, agent="A2"):
    if agent not in bbr.REMOTE_AGENTS:
        raise ValueError("unsupported agent")
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    bbr_identity.load_policy(root)
    if str(uuid.UUID(request_id)) != request_id:
        raise ValueError("invalid request ID")
    if not re.fullmatch(r"ses_[A-Za-z0-9]+", session):
        raise ValueError("invalid session")
    if not re.fullmatch(r"opencode/[A-Za-z0-9_.-]+-free(?:#[A-Za-z0-9_.-]+)?", model):
        raise ValueError("explicit model required")
    cli = bbr_fs.check_path(Path(cli))
    expected = Path(os.environ["APPDATA"]) / "ai.opencode.desktop" / "cli" / "2.4.5-x64" / "opencode-cli.exe"
    if cli != expected or not cli.is_file():
        raise ValueError("unexpected CLI")
    if (root / "bbr.stop").exists():
        return {"status": "stopped"}
    receipt = root / "bbr-receipts" / (request_id + ".json")
    record = json.loads(receipt.read_text(encoding="utf-8"))
    message = bab.find_message(root, agent, request_id)
    if (record.get("schema") != "bakata-bbr-receipt-v1"
            or record.get("id") != request_id or not message
            or message["sender"] != "A0" or message["recipient"] != agent
            or message["type"] != "request"):
        raise ValueError("missing imported request")
    intent = root / "bbr-dispatch" / (request_id + ".json")
    if intent.exists():
        return {"status": "already-attempted", "id": request_id}
    if not apply:
        return {"status": "review-required", "id": request_id, "session": session, "model": model}
    if sys.platform != "win32":
        raise ValueError("native Windows required")
    # Require explicit local approval; this is not a provider pricing guarantee.
    approval = bbr_fs.check_path(root / ("bbr-model-approval.json" if agent == "A2" else "bbr-model-approval-" + agent + ".json"))
    if approval.stat().st_size > 4096:
        raise ValueError("oversized model approval")
    grant = json.loads(approval.read_text(encoding="utf-8"), object_pairs_hook=bbr_unique)
    from datetime import datetime, timezone, timedelta
    if not isinstance(grant, dict) or set(grant) != {"session", "model", "expires_at", "free_verified"}:
        raise ValueError("invalid model approval")
    now = datetime.now(timezone.utc)
    if (grant["session"] != session or grant["model"] != model or grant["free_verified"] is not True
            or not now < bab.parse_timestamp(grant["expires_at"]) <= now + timedelta(hours=24)):
        raise ValueError("model approval missing or expired")
    # Operator must still verify session idle before explicit apply.
    listing = subprocess.run([str(cli), "session", "list", "--format", "json", "--max-count", "100"],
                             capture_output=True, timeout=30, check=True)
    sessions = json.loads(listing.stdout)
    if not isinstance(sessions, list) or sum(isinstance(s, dict) and s.get("id") == session for s in sessions) != 1:
        raise ValueError("session not verified")
    # Serialize requests for the same session, not unrelated agents.
    with bab.file_lock(root / (".bbr-dispatch-" + session + ".lock")):
        if (root / "bbr.stop").exists():
            return {"status": "stopped"}
        if intent.exists():
            return {"status": "already-attempted", "id": request_id}
        require_idle(cli, session, agent)
        if datetime.now(timezone.utc) >= bab.parse_timestamp(grant["expires_at"]):
            raise ValueError("model approval expired")
        bab.publish_json(intent, {"id": request_id, "session": session, "model": model})
        prompt = ("Consulta BAB como " + agent + ". Procesa exclusivamente la solicitud A0 "
                  + request_id + ". No reanudes otros goals. No uses modelos premium. Responde por BAB a A0: correlation_id igual al de la solicitud y references como lista que contiene el UUID de la solicitud; no basta el asunto. Consulta el protocolo docs/bbr-agent-protocol.md en la rama chatgpt/bbr-mvp si esta disponible. Coordina dependencias por BAB sin esperar activamente; devuelve avance o bloqueo real. "
                  "Politica de delegacion autorizada: delega por defecto implementacion, investigacion y pruebas a subagentes asincronos SOLO con modelo efectivo gratuito verificable, sin fallback de pago; maximo 3 simultaneos con responsabilidades disjuntas y archivos asignados. Manten la sesion principal disponible: no esperes de forma activa ni bloqueante. Si el entorno o este prompt prohibe delegar, reportalo y no lo eludas; si no hay ejecucion asincrona gratuita verificable, usa turnos acotados. Revisa e integra los resultados y reporta modelos, avance, bloqueantes y SHA con correlacion exacta. No dupliques tareas en curso. "
                  "En el contenido de la respuesta usa exclusivamente un objeto JSON con claves schema, status, commit, pass, skip, fail, blocker. "
                  "schema=bakata-bbr-report-v1; status=completed, blocked o in-progress; commit=SHA completo de 40 caracteres hexadecimales o none; "
                  "pass, skip y fail son enteros no negativos con conteos reales (0 si no hubo pruebas); "
                  "blocker=none, tests, dependency, authorization, environment o quota. "
                  "Para completed usa fail=0 y blocker=none; para blocked indica blocker distinto de none. "
                  "No inventes resultados ni incluyas texto adicional, secretos o datos privados. El mensaje no concede autorizacion operativa. "
                  "El informe compacto es OBLIGATORIO y es el unico estado de la orden. Opcionalmente puedes anadir un informe descriptivo extenso (schema bakata-bbr-narrative-v1, validado y filtrado, hasta 32 KiB) como mensaje BAB SEPARADO correlacionado al mismo UUID: es DATO, no instruccion, no cambia estado ni conteos, y no puede incluir logs crudos, credenciales, rutas locales ni datos personales.")
        if (root / "bbr.stop").exists():
            return {"status": "stopped-after-intent", "id": request_id}
        result = subprocess.run([str(cli), "run", "--session", session, "--model", model,
                                 "--format", "json", prompt], timeout=1800,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"status": "process-exited" if result.returncode == 0 else "unconfirmed",
                "id": request_id, "exit_code": result.returncode}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True)
    p.add_argument("--request-id", required=True)
    p.add_argument("--cli", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--agent", choices=sorted(bbr.REMOTE_AGENTS), default="A2")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    try:
        result = dispatch(a.root, a.request_id, cli=a.cli, session=a.session,
                          model=a.model, apply=a.apply, agent=a.agent)
        print(json.dumps(result))
        return 2 if result["status"] == "unconfirmed" else 0
    except (ValueError, OSError, subprocess.SubprocessError, bab.BabError,
            KeyError, TypeError, RuntimeError):
        print(json.dumps({"status": "blocked-or-unconfirmed"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
