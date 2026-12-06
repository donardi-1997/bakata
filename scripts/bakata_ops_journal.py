"""Sanitized read-only observation of the historical production release journal."""
import re

# Fixed snippet: no caller-controlled path, mutation, or raw log output.
# O_NOFOLLOW + dir_fd binds last-success to the inspected root-only directory.
PRODUCTION_PROBE = r"""
python3 - <<'PY'
import os
import re
import stat

journal = "unavailable"
last = "unknown"
fd = None
try:
    fd = os.open("/var/lib/bakata-production-release", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if info.st_uid == 0 and not (info.st_mode & 0o077):
        try:
            os.stat("in-progress", dir_fd=fd, follow_symlinks=False)
            journal = "reconciliation-required"
        except FileNotFoundError:
            journal = "no-active-marker"
        try:
            file_fd = os.open("last-success", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                info = os.fstat(file_fd)
                if stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not (info.st_mode & 0o077) and info.st_size == 41:
                    raw = os.read(file_fd, 42)
                    if re.fullmatch(rb"[0-9a-f]{40}\n", raw):
                        last = raw[:40].decode("ascii")
            finally:
                os.close(file_fd)
        except OSError:
            pass
except OSError:
    pass
finally:
    if fd is not None:
        os.close(fd)
print("RELEASE_JOURNAL", journal)
print("LAST_SUCCESS", last)
PY
"""

JOURNAL_STATES = {"unavailable", "no-active-marker", "reconciliation-required", "not-configured"}
SHA = re.compile(r"[0-9a-f]{40}")

def parse_fields(fields, production):
    journal = fields.get("RELEASE_JOURNAL", "unavailable")
    last = fields.get("LAST_SUCCESS", "unknown")
    if journal not in JOURNAL_STATES or not isinstance(last,str) or (last != "unknown" and not SHA.fullmatch(last)):
        return None
    if not production and (journal not in {"unavailable","not-configured"} or last != "unknown"):
        return None
    if journal in {"unavailable","not-configured"} and last != "unknown":
        return None
    return {"journal": journal, "last_success": None if last == "unknown" else last}

def assess(observation, fresh):
    if not fresh or not observation:
        return "unknown", "Sin observación vigente"
    journal = observation.get("journal", "unavailable")
    if journal == "reconciliation-required":
        return "blocked", "Marcador activo: requiere conciliación; no reintentar"
    if journal != "no-active-marker":
        return "unknown", "Registro operativo no disponible"
    last = observation.get("last_success")
    if not last:
        return "unknown", "Sin marcador activo; último éxito no verificable"
    if last != observation.get("sha") or observation.get("dirty") != 0:
        return "blocked", "Checkout y registro no coinciden o hay cambios rastreados"
    return "match", "Último éxito registrado coincide con checkout limpio"
