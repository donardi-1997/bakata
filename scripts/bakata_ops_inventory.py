"""Canonical environment view derived from the reviewed target registry.

Read-only: no AWS calls here. ``ENVIRONMENTS`` keeps the five-field shape
consumed by the portal and the local dashboard:

    (key, label, desired physical name, accepted aliases, public URL)

A not-provisioned environment has no aliases and no URL; consumers must show
that state explicitly instead of matching an empty string.
"""
from bakata_ops_targets import DESTINATIONS, ENVIRONMENT_ORDER, REGION, UNPROVISIONED

_LABELS = {"production": "Producción", "qa": "Pruebas"}
_DESIRED = {"production": DESTINATIONS["production"].lightsail_name, "qa": "bakata-qa"}


def _environment(key):
    destination = DESTINATIONS.get(key)
    label = _LABELS[key]
    if destination is None:
        return (key, label, _DESIRED[key], (), None)
    return (key, label, destination.lightsail_name, (destination.lightsail_name,),
            destination.public_url)


ENVIRONMENTS = tuple(_environment(key) for key in ENVIRONMENT_ORDER)
STATIC_NAMES = {
    key: (DESTINATIONS[key].static_ip_names if key in DESTINATIONS else ())
    for key in ENVIRONMENT_ORDER
}
DESIRED_TAG = {key: DESTINATIONS[key].expected_tag if key in DESTINATIONS else None
               for key in ENVIRONMENT_ORDER}
LEGACY_DEPENDENCIES = (
    "BakataGitHubDeployDevRole", "Bakata-DeployDev",
    "bakata-dev-backups / prefijo dev", "scripts/backup-dev.sh y consumidores del lock",
    "monitorización y automatizaciones del managed node",
)


def environment_state(key):
    """Explicit provisioning state; a missing host is never 'unknown only'."""
    if key in UNPROVISIONED:
        return {"state": "not-provisioned", "reason": UNPROVISIONED[key]}
    if key in DESTINATIONS:
        return {"state": "provisioned", "reason": None}
    return {"state": "unknown", "reason": "unsupported-environment"}


def network_summary(instances, addresses):
    """Do not emit IP values. A new name alone is not evidence of a cutover."""
    result = {}
    for key, _, _, aliases, _ in ENVIRONMENTS:
        if not aliases:
            result[key] = {"actual": None, "desired": None, "state": "not-provisioned"}
            continue
        instance = instances.get(key, {})
        actual = instance.get("actual")
        names = STATIC_NAMES[key]
        candidates = [row for row in addresses if row.get("name") in names]
        attached = [row for row in addresses if actual and row.get("attachedTo") == actual and row.get("isAttached") is True]
        if (actual and len(candidates) == 1 and len(attached) == 1
                and candidates[0] == attached[0] and instance.get("static") is True):
            result[key] = {"actual": candidates[0]["name"], "desired": names[0], "state": "verified"}
        else:
            result[key] = {"actual": None, "desired": names[0], "state": "ambiguous"}
    return result


def migration_assessment(data):
    """Diagnostic only: never a deployment or cutover authorization."""
    sources = data.get("sources", {})
    instances = data.get("instances", {})
    network = data.get("network", {})
    checks = []
    def add(label, state, detail):
        checks.append({"label": label, "state": state, "detail": detail})
    expected = len(DESTINATIONS)
    if sources.get("aws"):
        count = data.get("instance_count")
        identities = all(instances.get(key, {}).get("actual") for key in DESTINATIONS)
        add("Instancias aprovisionadas en la región",
            "verified" if count == expected and identities else "blocked",
            f"{count} instancias observadas; se esperan {expected} identidades inequívocas.")
    else:
        add("Instancias aprovisionadas en la región", "unknown", "Inventario AWS no disponible.")
    for key, label, desired, aliases, _ in ENVIRONMENTS:
        if not aliases:
            state = environment_state(key)
            add(f"{label}: aprovisionamiento", "not-provisioned", state["reason"])
            continue
        current = instances.get(key, {})
        actual = current.get("actual")
        add(f"{label}: nombre físico", "verified" if actual == desired else "pending" if actual else "unknown",
            f"{actual or 'Sin verificar'} → {desired}")
        tag = current.get("tag")
        add(f"{label}: Environment", "verified" if actual and tag == DESIRED_TAG[key] else "pending" if actual else "unknown",
            f"{tag or 'Sin etiqueta verificada'} → {DESIRED_TAG[key]}")
        ip = network.get(key, {})
        verified = ip.get("state") == "verified"
        state = "verified" if verified and ip.get("actual") == STATIC_NAMES[key][0] else "pending" if verified else "unknown"
        add(f"{label}: IP estática", state, f"{ip.get('actual') or 'Asociación no verificada'} → {STATIC_NAMES[key][0]}; preservar la dirección pública.")
    # These require independently verified evidence; never infer from names, counts or snapshot availability.
    add("Restauración independiente", "pending", "Comprobar backup coherente, restauración aislada e identidad SSM única.")
    add("Dependencias y permisos", "pending", "Revisar IAM, documento SSM, backups, alarmas y automatizaciones históricas.")
    add("Ventana y conciliación", "pending", "Aprobación del corte, bloqueo de escrituras, sincronización final, smoke y rollback.")
    add("Retirada del recurso anterior", "pending", "Solo tras conciliación y aceptación del reemplazo.")
    return {"status": "plan-only", "checks": checks}
