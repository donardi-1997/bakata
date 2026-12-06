#!/usr/bin/env python3
"""Versioned Docker adapter for disposable QA fixtures, not live deployment."""
from __future__ import annotations

import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import subprocess
import time

from bpr_qa_switch import Runtime, SCOPE, SHA, SwitchError, exercise

LABEL = "bakata.cd.rehearsal"
IMAGE = "sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5"
DB_IMAGE = "sha256:ae27b880423b6a4499b65b37c6864cea7aa5a3dd94ced9ae938f09e5b12839f7"
PATHS = ("themes/bakata", "plugins/bakata-core", "plugins/bakata-agent-dashboard",
         "plugins/woocommerce", "mu-plugins")
CONFIG = ("define('WP_ENVIRONMENT_TYPE','staging'); "
          "define('DISABLE_WP_CRON',true); define('DISALLOW_FILE_MODS',true); "
          "define('DISALLOW_FILE_EDIT',true); define('WP_AUTO_UPDATE_CORE',false);")
GUARD = ('if (wp_get_environment_type()!=="staging" || '
         '!function_exists("bqi_qa_mp_sandbox_enabled") || bqi_qa_mp_sandbox_enabled() || '
         '(string)get_option("blog_public")!=="0" || '
         '!class_exists("\\Bakata\\Core\\Payments\\PreferenceRecovery") || '
         '!class_exists("WooCommerce") || get_stylesheet()!=="bakata") exit(2); '
         'echo "guard-ok";')


def require(condition, reason):
    if not condition:
        raise SwitchError(reason)


def tree_digest(root):
    root = Path(root)
    require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir(),
            "invalid-runtime-tree")
    h = hashlib.sha256()
    count = total = 0
    for p in sorted(root.rglob("*")):
        require(not p.is_symlink(), "runtime-tree-symlink")
        if p.is_dir():
            continue
        require(p.is_file(), "runtime-tree-nonregular")
        count += 1
        total += p.stat().st_size
        require(count <= 30000 and total <= 400 * 1024 * 1024, "runtime-tree-limit")
        name = p.relative_to(root).as_posix().encode()
        with p.open("rb") as f:
            file_hash = hashlib.sha256()
            for block in iter(lambda: f.read(1024 * 1024), b""):
                file_hash.update(block)
            digest = file_hash.digest()
        h.update(len(name).to_bytes(4, "big") + name + digest)
    require(count > 0, "empty-runtime-tree")
    return h.hexdigest()


def bind_source_matches(observed: str, expected: Path, *, windows_host=None) -> bool:
    """Compare inspect paths across Docker Desktop's Windows bind translation."""
    expected_text = str(expected)
    if observed == expected_text:
        return True
    if windows_host is None:
        windows_host = os.name == "nt"
    if not windows_host:
        return False
    drive, tail = ntpath.splitdrive(expected_text)
    if len(drive) != 2 or drive[1] != ":" or not tail.startswith(("\\", "/")):
        return False
    desktop_source = (
        "/run/desktop/mnt/host/"
        + drive[0].lower()
        + tail.replace("\\", "/")
    )
    return observed == desktop_source


class DockerDisposableAdapter:
    def __init__(self, scope, work, previous, candidate, *, runner=None):
        require(isinstance(scope, str) and SCOPE.fullmatch(scope), "invalid-scope")
        self.scope = scope
        self.wp, self.db = scope + "-wp", scope + "-db"
        self.net, self.wv, self.dv = scope + "-net", scope + "-wpdata", scope + "-dbdata"
        self.work = Path(work)
        require(self.work.is_absolute() and self.work.resolve(strict=True) == self.work
                and self.work.is_dir()
                and self.work.name.startswith(".cd-release-rehearsal-")
                and self.work.parent == Path("/opt/bakata-qa")
                and self.work.stat().st_uid == 0
                and self.work.stat().st_mode & 0o077 == 0, "invalid-private-workspace")
        require(previous != candidate and all(SHA.fullmatch(x) for x in (previous, candidate)),
                "invalid-release-identities")
        self.roots = {previous: self.work / "runtime", candidate: self.work / "runtime-next"}
        self.markers = {previous: "previous", candidate: "candidate"}
        self.runner = runner or self._run
        self.env = None
        self.anchor = None

    @staticmethod
    def _run(args, timeout=35):
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            raise SwitchError("docker-command-unavailable") from None
        require(p.returncode == 0, "docker-command-failed")
        return p.stdout.strip()

    def _inspect(self, kind, name):
        cmd = (["docker", "inspect", "--type", "container", name] if kind == "container"
               else ["docker", kind, "inspect", name])
        rows = json.loads(self.runner(cmd))
        require(isinstance(rows, list) and len(rows) == 1, "invalid-inspect")
        data = rows[0]
        labels = data["Config"]["Labels"] if kind == "container" else data["Labels"]
        require(isinstance(labels, dict) and labels.get(LABEL) == self.scope,
                "foreign-disposable-resource")
        return data

    def verify_release(self, digest):
        require(digest in self.roots and tree_digest(self.roots[digest]) == digest,
                "runtime-tree-digest-mismatch")
        require(all((self.roots[digest] / path).is_dir() for path in PATHS),
                "runtime-tree-incomplete")

    def _persistent(self):
        d = self._inspect("container", self.db)
        n = self._inspect("network", self.net)
        wv = self._inspect("volume", self.wv)
        dv = self._inspect("volume", self.dv)
        require(d["State"]["Running"] is True and d["Image"] == DB_IMAGE,
                "disposable-db-invalid")
        require(n["Internal"] is True and n["Driver"] == "bridge",
                "disposable-network-invalid")
        require(set(d["NetworkSettings"]["Networks"]) == {self.net}
                and not d["HostConfig"].get("PortBindings"), "disposable-db-network-invalid")
        mounts = d["Mounts"]
        require(len(mounts) == 1 and mounts[0]["Destination"] == "/var/lib/mysql"
                and mounts[0]["Type"] == "volume" and mounts[0]["Name"] == self.dv
                and mounts[0]["RW"] is True, "disposable-db-mount-invalid")
        require(wv["Name"] == self.wv and dv["Name"] == self.dv
                and wv["Driver"] == dv["Driver"] == "local"
                and not wv.get("Options") and not dv.get("Options")
                and wv["Mountpoint"] != dv["Mountpoint"], "disposable-volume-invalid")
        ids = (d["Id"], n["Id"], wv["Mountpoint"], dv["Mountpoint"])
        if self.anchor is None:
            self.anchor = ids
        require(ids == self.anchor, "persistent-resource-drift")
        return d

    def _environment(self, p):
        values = dict(row.split("=", 1) for row in p["Config"]["Env"] if "=" in row)
        expected = {"WORDPRESS_DB_HOST": "db:3306", "WORDPRESS_DB_NAME": "drill",
                    "WORDPRESS_DB_USER": "drill", "BQI_QA_MP_SANDBOX_APPROVED": "0",
                    "WORDPRESS_CONFIG_EXTRA": CONFIG}
        require(all(values.get(k) == v for k, v in expected.items()),
                "disposable-env-invalid")
        pw = values.get("WORDPRESS_DB_PASSWORD", "")
        require(re.fullmatch(r"[0-9a-f]{48}", pw) is not None, "synthetic-password-invalid")
        require(not any(re.search(r"(?i)^(AWS_|MP_|MERCADO|DROPI|DROPIFY)", k)
                        for k in values), "provider-env-present")
        result = {**expected, "WORDPRESS_DB_PASSWORD": pw}
        if self.env is None:
            self.env = result
        require(self.env == result, "disposable-env-drift")

    def _php(self, code):
        return self.runner(["docker", "exec", "--user", "33:33", self.wp, "php", "-r",
                            'require "/var/www/html/wp-load.php"; ' + code], timeout=20)

    def observe(self):
        d = self._persistent()
        p = self._inspect("container", self.wp)
        require(p["State"]["Running"] is True and p["Image"] == IMAGE,
                "disposable-wp-invalid")
        require(set(p["NetworkSettings"]["Networks"]) == {self.net}
                and not p["HostConfig"].get("PortBindings"), "disposable-wp-network-invalid")
        self._environment(p)
        mounts = p["Mounts"]
        m = {x["Destination"]: x for x in mounts}
        require(len(m) == len(mounts) and set(m) == {"/var/www/html"} |
                {"/var/www/html/wp-content/" + x for x in PATHS}, "disposable-wp-mount-set")
        require(m["/var/www/html"]["Type"] == "volume"
                and m["/var/www/html"]["Name"] == self.wv
                and m["/var/www/html"]["RW"] is True, "disposable-wp-volume-invalid")
        selected = []
        for digest, root in self.roots.items():
            if all(bind_source_matches(
                       m["/var/www/html/wp-content/" + x]["Source"], root / x
                   )
                   and m["/var/www/html/wp-content/" + x]["Type"] == "bind"
                   and m["/var/www/html/wp-content/" + x]["RW"] is False for x in PATHS):
                selected.append(digest)
        require(len(selected) == 1, "disposable-release-mount-mismatch")
        digest = selected[0]
        self.verify_release(digest)
        marker = self.runner(["docker", "exec", "--user", "33:33", self.wp, "cat",
                              "/var/www/html/wp-content/themes/bakata/cd-switch-fixture.txt"])
        require(marker == self.markers[digest], "disposable-marker-mismatch")
        for _ in range(15):
            try:
                if self._php(GUARD) == "guard-ok":
                    break
            except SwitchError:
                pass
            time.sleep(1)
        else:
            raise SwitchError("disposable-guard-failed")
        return Runtime(self.scope, p["Id"], d["Id"], self.wv, self.dv, self.net,
                       IMAGE.removeprefix("sha256:"), digest, 0, True, True, False)

    def verify_synthetic_state(self):
        marker = json.dumps(self.scope)
        code = ('if (get_option("bakata_cd_switch_fixture")!==' + marker
                + ' || file_get_contents(WP_CONTENT_DIR . "/uploads/bakata-cd-switch-fixture.txt")!=='
                + marker + ') exit(2); echo "state-ok";')
        require(self._php(code) == "state-ok", "synthetic-state-lost")

    def recreate_wordpress(self, digest):
        self.verify_release(digest)
        self._persistent()
        require(self.env is not None, "initial-runtime-not-observed")
        ids = self.runner(["docker", "ps", "-aq", "--no-trunc", "--filter", "name=^/" + self.wp + "$"])
        if ids:
            p = self._inspect("container", self.wp)
            require(p["Id"] == ids and p["Image"] == IMAGE,
                    "foreign-wordpress-container")
            self.runner(["docker", "rm", "-f", p["Id"]])
        args = ["docker", "run", "-d", "--name", self.wp, "--network-alias", "wordpress",
                "--pull", "never", "--network", self.net, "--label", LABEL+"="+self.scope,
                "--security-opt", "no-new-privileges:true", "--pids-limit", "128",
                "--cpus", ".5", "--memory", "320m", "--memory-swap", "320m"]
        for k, v in self.env.items():
            args += ["-e", k+"="+v]
        args += ["--mount", "type=volume,src="+self.wv+",dst=/var/www/html"]
        for x in PATHS:
            args += ["--mount", "type=bind,src="+str(self.roots[digest]/x)
                     +",dst=/var/www/html/wp-content/"+x+",readonly"]
        self.runner(args+[IMAGE], timeout=40)
        self._inspect("container", self.wp)


def rehearse(scope, work, previous, candidate):
    """Caller provisions fixtures and holds the lifecycle lock."""
    adapter = DockerDisposableAdapter(scope, work, previous, candidate)
    return exercise(adapter, scope=scope, previous=previous, candidate=candidate)
