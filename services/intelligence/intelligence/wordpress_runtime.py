"""Verifiable WordPress runtime discovery without container aliases."""
from pathlib import Path

WORDPRESS_PLUGIN_MOUNT = "/var/www/html/wp-content/plugins/bakata-core"


def select_wordpress_container(mounts_by_container, release_root):
    """Exactly one running container mounts the admitted runtime read-only.

    No container name or alias is trusted: the unique read-only bind of the
    admitted release's bakata-core plugin identifies the WordPress runtime.
    """
    root = Path(release_root)
    if not root.is_absolute() or not isinstance(mounts_by_container, dict):
        raise ValueError("Exact admitted release root required")
    matches = []
    for ident, mounts in mounts_by_container.items():
        if not isinstance(ident, str) or not ident or not isinstance(mounts, list):
            raise ValueError("Invalid container inventory")
        for mount in mounts:
            if (isinstance(mount, dict) and mount.get("Type") == "bind"
                    and mount.get("Destination") == WORDPRESS_PLUGIN_MOUNT
                    and mount.get("RW") is False
                    and isinstance(mount.get("Source"), str)
                    and Path(mount["Source"]).is_relative_to(root)):
                matches.append(ident)
                break
    if len(matches) != 1:
        raise ValueError("Exactly one WordPress container mounting the admitted runtime required")
    return matches[0]
