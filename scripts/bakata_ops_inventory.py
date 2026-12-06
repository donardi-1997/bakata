"""Canonical desired names and read-only migration assessment for Bakatá."""
REGION = "us-east-1"
ENVIRONMENTS = (
    ("production", "Producción", "bakata-prod-2gb", ("bakata-dev-2gb", "bakata-prod-2gb"), "https://bakata.store"),
    ("qa", "Pruebas", "bakata-qa-2gb", ("bakata-qa-2gb",), "https://qa.bakata.store"),
)
STATIC_NAMES = {"production": ("bakata-prod-ip", "bakata-dev-ip"), "qa": ("bakata-qa-ip",)}
DESIRED_TAG = {"production": "production", "qa": "qa"}
LEGACY_DEPENDENCIES = ("BakataGitHubDeployDevRole", "Bakata-DeployDev", "bakata-dev-backups / prefijo dev",
                       "scripts/backup-dev.sh y consumidores del lock", "monitorización y automatizaciones del managed node")

def network_summary(instances, addresses):
    """Do not emit IP values. A new name alone is not evidence of a cutover."""
    result = {}
    for key, _, _, _, _ in ENVIRONMENTS:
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
    if sources.get("aws"):
        count = data.get("instance_count")
        identities = all(instances.get(key, {}).get("actual") for key, *_ in ENVIRONMENTS)
        add("Dos instancias en la región", "verified" if count == 2 and identities else "blocked",
            f"{count} instancias observadas; se requieren dos identidades inequívocas.")
    else:
        add("Dos instancias en la región", "unknown", "Inventario AWS no disponible.")
    for key, label, desired, _, _ in ENVIRONMENTS:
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
