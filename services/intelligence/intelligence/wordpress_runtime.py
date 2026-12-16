"""Verifiable WordPress runtime discovery without container aliases."""
from pathlib import Path

WORDPRESS_PLUGIN_MOUNT = "/var/www/html/wp-content/plugins/bakata-core"


def select_wordpress_container(mounts_by_container, release_root, expected_id=None):
    """Exactly one running container mounts the admitted runtime read-only.

    No container name or alias is trusted: the unique read-only bind of the
    admitted release's bakata-core plugin identifies the WordPress runtime.
    The bind source must be exactly the admitted release's plugin directory
    (mirroring ``bakata_prod_upstream.resolve()``), so a themes-only bind, an
    unrelated sub-bind, the releases root itself, a traversal spelling, or a
    volume where the RO bind belongs never match. When ``expected_id`` is
    given (the container ID bound in the verified boot receipt), the unique
    match must be that exact container.
    """
    root = Path(release_root)
    if not root.is_absolute() or not isinstance(mounts_by_container, dict):
        raise ValueError("Exact admitted release root required")
    if expected_id is not None and (not isinstance(expected_id, str) or not expected_id):
        raise ValueError("Exact expected WordPress container required")
    expected_source = root / "wp-content/plugins/bakata-core"
    matches = []
    for ident, mounts in mounts_by_container.items():
        if not isinstance(ident, str) or not ident or not isinstance(mounts, list):
            raise ValueError("Invalid container inventory")
        for mount in mounts:
            if (isinstance(mount, dict) and mount.get("Type") == "bind"
                    and mount.get("Destination") == WORDPRESS_PLUGIN_MOUNT
                    and mount.get("RW") is False
                    and isinstance(mount.get("Source"), str)
                    and Path(mount["Source"]) == expected_source):
                matches.append(ident)
                break
    if len(matches) != 1:
        raise ValueError("Exactly one WordPress container mounting the admitted runtime required")
    if expected_id is not None and matches[0] != expected_id:
        raise ValueError("WordPress container differs from the admitted receipt")
    return matches[0]
