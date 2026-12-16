"""Clean-host boot preflight policy; pure decisions, no systemd or Docker access."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if os.name == "posix":
    import sys
    sys.path.insert(0, str(ROOT / "services/intelligence"))
    import research_boot_production_preflight as p
    import bakata_prod_upstream as upstream

WP_NAME = "bakata-recovery-wp-v3-20261208"
DB_NAME = "bakata-recovery-db-v3-20261208"
RELEASE = Path("/srv/bakata/releases") / ("a" * 40 + "-" + "b" * 64)
# Docker network IDs are canonical 64-char lowercase hex.
PRIMARY_ID = "1" * 64
COMMERCE_ID = "2" * 64


WP_ID = "w" * 64
DB_ID = "d" * 64
WP_IP = "172.19.0.3"
DB_IP = "172.19.0.2"


def primary_networks():
    return {upstream.NETWORK: {"NetworkID": PRIMARY_ID, "IPAddress": WP_IP}}


def db_networks():
    return {upstream.NETWORK: {"NetworkID": PRIMARY_ID, "IPAddress": DB_IP}}


def commerce_networks():
    networks = primary_networks()
    networks[upstream.COMMERCE.network] = {
        "NetworkID": COMMERCE_ID, "IPAddress": upstream.COMMERCE.address}
    return networks


def primary_network_object(wp_id=WP_ID, db_id=DB_ID, wp_ip=WP_IP, db_ip=DB_IP,
                           obj_id=PRIMARY_ID, wp_name=WP_NAME, db_name=DB_NAME):
    return {"Name": upstream.NETWORK, "Id": obj_id, "Internal": True,
            "Driver": "bridge",
            "IPAM": {"Config": [{"Subnet": str(upstream.SUBNET)}]},
            "Containers": {
                wp_id: {"Name": wp_name, "IPv4Address": wp_ip + "/16"},
                db_id: {"Name": db_name, "IPv4Address": db_ip + "/16"}}}


def commerce_network_object(wp_id=WP_ID, wp_name=WP_NAME, obj_id=COMMERCE_ID):
    return {"Name": upstream.COMMERCE.network, "Id": obj_id, "Internal": True,
            "Driver": "bridge",
            "IPAM": {"Config": [{"Subnet": str(upstream.COMMERCE.subnet)}]},
            "Containers": {
                wp_id: {"Name": wp_name,
                        "IPv4Address": upstream.COMMERCE.address + "/28"}}}


def network_objects(**kwargs):
    return {upstream.NETWORK: primary_network_object(**kwargs)}


def network_objects_with_commerce(**kwargs):
    objects = network_objects(**kwargs)
    objects[upstream.COMMERCE.network] = commerce_network_object(
        wp_id=kwargs.get("wp_id", WP_ID), wp_name=kwargs.get("wp_name", WP_NAME))
    return objects


def pki_mount(**changes):
    mount = {"Destination": upstream.COMMERCE.mount_target, "Type": "bind",
             "Source": upstream.COMMERCE.mount_source, "RW": False}
    mount.update(changes)
    return mount


def select_commerce(rows, networks=None, admitted=RELEASE):
    # Test wrapper (name resolved at call time in each test method below is
    # this helper, not the module function): composite rows require the
    # inspected network objects and the admitted release by default.
    return p.select_commerce(rows, networks=networks or network_objects(),
                             admitted_release=admitted)


def unit(name, load="not-found", **extra):
    return {name: {"load": load, **extra}}


def clean_units(egress=None):
    rows = {name: {"load": "not-found"} for name in p.UNITS}
    if egress is not None:
        rows["bakata-live-egress-stop.service"] = egress
    return rows


def wp_row(**changes):
    row = {
        "Name": "/" + WP_NAME, "Id": WP_ID,
        "State": {"Running": True, "StartedAt": "t-wp"},
        "Config": {"Labels": {"bakata.purpose": p.PURPOSE}},
        "HostConfig": {"PortBindings": {}, "NetworkMode": upstream.NETWORK},
        "Mounts": [
            {"Destination": "/var/www/html", "Type": "volume", "Name": "vol", "RW": True},
            {"Destination": "/var/www/html/wp-content/themes/bakata", "Type": "bind",
             "Source": str(RELEASE / "wp-content/themes/bakata"), "RW": False},
            {"Destination": "/var/www/html/wp-content/plugins/bakata-core", "Type": "bind",
             "Source": str(RELEASE / "wp-content/plugins/bakata-core"), "RW": False},
        ],
        "NetworkSettings": {"Networks": primary_networks()},
    }
    row.update(changes)
    return row


def wp_commerce_row(**changes):
    """WP on primary+C1 exactly: C1 endpoint plus the exact PKI mount."""
    row = wp_row(**changes)
    if "NetworkSettings" not in changes:
        row["NetworkSettings"] = {"Networks": commerce_networks()}
    if "Mounts" not in changes:
        row["Mounts"] = [*row["Mounts"], pki_mount()]
    return row


def db_row(**changes):
    row = {
        "Name": "/" + DB_NAME, "Id": DB_ID,
        "State": {"Running": True, "StartedAt": "t-db"},
        # The real database carries the same purpose label as the consumer.
        "Config": {"Labels": {"bakata.purpose": p.PURPOSE}},
        "HostConfig": {"PortBindings": {}, "NetworkMode": upstream.NETWORK},
        "Mounts": [{"Destination": "/var/lib/mysql", "Type": "volume",
                    "Name": "dbvol", "RW": True}],
        "NetworkSettings": {"Networks": db_networks()},
    }
    row.update(changes)
    return row


def legacy_rows():
    return [{
        "Name": "/" + name, "Id": digit * 64,
        "State": {"Running": True, "Health": {"Status": "healthy"}, "StartedAt": "t"},
        "Config": {"Labels": {}}, "HostConfig": {"PortBindings": {}}, "Mounts": [],
        "NetworkSettings": {"Networks": {"net": {}}},
    } for digit, name in zip("12", p.COMMERCIAL)]


@unittest.skipUnless(os.name == "posix", "boot preflight imports POSIX-only modules")
class BootUnitPolicyTests(unittest.TestCase):
    def test_clean_host_with_inert_census_egress_stop_is_accepted(self):
        rows = clean_units({"load": "loaded", "active": "inactive",
                            "enabled": "static", "sha256": "a" * 64})
        self.assertEqual(p.classify_units(rows)["bakata-live-egress-stop.service"],
                         {"load": "loaded", "active": "inactive",
                          "enabled": "static", "sha256": "a" * 64})

    def test_all_absent_is_accepted(self):
        self.assertEqual(set(p.classify_units(clean_units())), set(p.UNITS))

    def test_active_or_enabled_egress_stop_is_rejected(self):
        for change in ({"active": "active"}, {"enabled": "enabled"}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    p.classify_units(clean_units({"load": "loaded", "active": "inactive",
                                                  "enabled": "disabled",
                                                  "sha256": "a" * 64, **change}))

    def test_egress_stop_needs_custody_digest(self):
        with self.assertRaisesRegex(ValueError, "digest"):
            p.classify_units(clean_units({"load": "loaded", "active": "inactive",
                                          "enabled": "static"}))

    def test_any_other_boot_unit_is_rejected(self):
        rows = clean_units()
        rows["bakata-guarded-boot-stop.service"] = {"load": "loaded"}
        with self.assertRaisesRegex(ValueError, "Unexpected existing boot unit"):
            p.classify_units(rows)

    def test_inventory_must_be_exact(self):
        with self.assertRaisesRegex(ValueError, "inventory"):
            p.classify_units({})


@unittest.skipUnless(os.name == "posix", "boot preflight imports POSIX-only modules")
class CommerceDiscoveryTests(unittest.TestCase):
    def test_composite_runtime_is_discovered_by_mount_and_volume(self):
        result = select_commerce([wp_row(), db_row()])
        self.assertEqual(result["mode"], "composite")
        self.assertEqual(result["release"], RELEASE.name)
        self.assertEqual(result["release_root"], str(RELEASE))
        self.assertEqual(result["network_id"], PRIMARY_ID)
        self.assertIsNone(result["commerce_network_id"])
        self.assertEqual(result["endpoints"], {upstream.NETWORK: {"wp": WP_IP, "db": DB_IP}})
        self.assertEqual(result["wp"]["id"], "w" * 64)
        self.assertEqual(result["db"]["id"], "d" * 64)

    def test_composite_runtime_without_purpose_label_is_accepted(self):
        # D1: the deployed cutover composite carries no bakata.purpose label.
        # Selection is by structural mounts only; absent or foreign labels
        # on either container must not reject an otherwise exact runtime.
        for labels in ({}, {"bakata.purpose": "foreign"}, None):
            with self.subTest(labels=labels):
                result = select_commerce([
                    wp_row(Config={"Labels": labels}),
                    db_row(Config={"Labels": labels}),
                ])
                self.assertEqual(result["mode"], "composite")
                self.assertEqual(result["release"], RELEASE.name)
                self.assertEqual(result["wp"]["id"], "w" * 64)
                self.assertEqual(result["db"]["id"], "d" * 64)

    def test_legacy_pair_remains_supported(self):
        result = p.select_commerce(legacy_rows())
        self.assertEqual(result["mode"], "legacy")
        self.assertEqual(set(result["containers"]), set(p.COMMERCIAL))

    def test_partial_or_mixed_legacy_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Partial legacy"):
            select_commerce([legacy_rows()[0], wp_row(), db_row()])

    def test_unpublished_ports_and_writable_code_are_rejected(self):
        for row, reason in (
                (wp_row(HostConfig={"PortBindings": {"80/tcp": [{}]}}), "publishes ports"),
                (wp_row(Mounts=[{"Destination": "/var/www/html", "Type": "volume",
                                 "Name": "vol", "RW": True}] +
                        [{"Destination": "/var/www/html/x", "Type": "bind",
                          "Source": str(RELEASE / "x"), "RW": True}]), "code mount")):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(ValueError, reason):
                    select_commerce([row, db_row()])

    def test_port_publication_shapes_are_rejected(self):
        # PublishAllPorts and a populated NetworkSettings.Ports publish
        # even when PortBindings is empty (SubQ probe shapes).
        published = {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"}]}
        cases = (
            ("wp PublishAllPorts", wp_row(HostConfig={
                "PortBindings": {}, "PublishAllPorts": True,
                "NetworkMode": upstream.NETWORK}), db_row()),
            ("db PublishAllPorts", wp_row(), db_row(HostConfig={
                "PortBindings": {}, "PublishAllPorts": True,
                "NetworkMode": upstream.NETWORK})),
            ("wp NetworkSettings.Ports", wp_row(NetworkSettings={
                "Networks": primary_networks(), "Ports": published}), db_row()),
            ("db NetworkSettings.Ports", wp_row(), db_row(NetworkSettings={
                "Networks": db_networks(), "Ports": published})),
        )
        for name, wp, db in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "publishes ports"):
                    select_commerce([wp, db])

    def test_unexpected_network_mode_is_rejected(self):
        # Cited contract: bakata_prod_upstream.resolve() pins
        # .HostConfig.NetworkMode to the primary network name, and the
        # runtime adapter's _validate() does the same. host/none/default
        # are therefore unexpected for the composite runtime.
        for mode in ("host", "none", "default", "bridge", "container:other"):
            with self.subTest(mode=mode, role="wp"):
                with self.assertRaisesRegex(ValueError, "network mode"):
                    select_commerce([wp_row(HostConfig={
                        "PortBindings": {}, "NetworkMode": mode}), db_row()])
            with self.subTest(mode=mode, role="db"):
                with self.assertRaisesRegex(ValueError, "network mode"):
                    select_commerce([wp_row(), db_row(HostConfig={
                        "PortBindings": {}, "NetworkMode": mode})])

    def test_noncanonical_network_ids_are_rejected(self):
        # Empty/missing IDs must not reconcile by equality alone: the
        # SubQ probe passed with Id="" and empty binding NetworkIDs.
        cases = (
            ("primary empty object and bindings",
             [wp_row(NetworkSettings={"Networks": {
                 upstream.NETWORK: {"NetworkID": "", "IPAddress": WP_IP}}}),
              db_row(NetworkSettings={"Networks": {
                 upstream.NETWORK: {"NetworkID": "", "IPAddress": DB_IP}}})],
             network_objects(obj_id="")),
            ("primary wp binding without NetworkID",
             [wp_row(NetworkSettings={"Networks": {
                 upstream.NETWORK: {"IPAddress": WP_IP}}}), db_row()],
             network_objects()),
            ("primary db binding without NetworkID",
             [wp_row(), db_row(NetworkSettings={"Networks": {
                 upstream.NETWORK: {"IPAddress": DB_IP}}})],
             network_objects()),
        )
        for name, rows, objects in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "network"):
                    select_commerce(rows, networks=objects)
        # C1 equivalent, through require_commerce_endpoint.
        empty_c1 = wp_commerce_row(NetworkSettings={"Networks": {
            **primary_networks(),
            upstream.COMMERCE.network: {"NetworkID": "",
                                        "IPAddress": upstream.COMMERCE.address}}})
        missing_c1 = wp_commerce_row(NetworkSettings={"Networks": {
            **primary_networks(),
            upstream.COMMERCE.network: {"IPAddress": upstream.COMMERCE.address}}})
        for name, wp, objects in (
                ("commerce empty object and binding", empty_c1,
                 network_objects_with_commerce()),
                ("commerce binding without NetworkID", missing_c1,
                 network_objects_with_commerce())):
            with self.subTest(name=name):
                if name.startswith("commerce empty"):
                    objects[upstream.COMMERCE.network] = \
                        commerce_network_object(obj_id="")
                with self.assertRaisesRegex(ValueError, "network"):
                    select_commerce([wp, db_row()], networks=objects)

    def test_ambiguous_endpoint_aliases_are_rejected(self):
        def aliased_wp(aliases):
            return wp_row(NetworkSettings={"Networks": {
                upstream.NETWORK: {"NetworkID": PRIMARY_ID,
                                   "IPAddress": WP_IP, "Aliases": aliases}}})

        def aliased_db(aliases):
            return db_row(NetworkSettings={"Networks": {
                upstream.NETWORK: {"NetworkID": PRIMARY_ID,
                                   "IPAddress": DB_IP, "Aliases": aliases}}})

        cases = (
            ("wp alias is db name", [aliased_wp([DB_NAME]), db_row()]),
            ("wp alias is db short id", [aliased_wp([DB_ID[:12]]), db_row()]),
            ("wp alias is db long id", [aliased_wp([DB_ID]), db_row()]),
            ("wp alias is db name uppercase",
             [aliased_wp([DB_NAME.upper()]), db_row()]),
            ("db alias is wp name", [wp_row(), aliased_db([WP_NAME])]),
            ("db alias is wp short id", [wp_row(), aliased_db([WP_ID[:12]])]),
            ("db alias is wp long id", [wp_row(), aliased_db([WP_ID])]),
            ("shared custom alias", [aliased_wp(["shared"]),
                                     aliased_db(["shared"])]),
            ("wp endpoint duplicate alias",
             [aliased_wp([WP_NAME, WP_NAME]), db_row()]),
        )
        for name, rows in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "network"):
                    select_commerce(rows)
        # The same collision on WP's C1 endpoint is ambiguous too.
        bad_c1 = wp_commerce_row(NetworkSettings={"Networks": {
            **primary_networks(),
            upstream.COMMERCE.network: {
                "NetworkID": COMMERCE_ID,
                "IPAddress": upstream.COMMERCE.address,
                "Aliases": [DB_NAME]}}})
        with self.assertRaisesRegex(ValueError, "network"):
            select_commerce([bad_c1, db_row()],
                            networks=network_objects_with_commerce())

    def test_realistic_inspect_aliases_and_host_config_pass(self):
        # docker inspect shape: automatic aliases are the container's own
        # name and short ID; HostConfig carries PublishAllPorts=False and
        # the primary network mode. These must keep passing.
        def realistic(row, aliases_by_network):
            networks = {}
            for network, (network_id, ip, aliases) in aliases_by_network.items():
                networks[network] = {
                    "IPAMConfig": None, "Links": None,
                    "Aliases": aliases,
                    "NetworkID": network_id, "EndpointID": "e" * 64,
                    "IPAddress": ip}
            return {**row,
                    "HostConfig": {"PortBindings": {}, "PublishAllPorts": False,
                                   "NetworkMode": upstream.NETWORK},
                    "NetworkSettings": {"Networks": networks, "Ports": {}}}

        wp = realistic(wp_row(), {upstream.NETWORK: (
            PRIMARY_ID, WP_IP, [WP_NAME, WP_ID[:12]])})
        db = realistic(db_row(), {upstream.NETWORK: (
            PRIMARY_ID, DB_IP, [DB_NAME, DB_ID[:12]])})
        result = select_commerce([wp, db])
        self.assertEqual(result["mode"], "composite")
        self.assertEqual(result["network_id"], PRIMARY_ID)
        own_aliases = [WP_NAME, WP_ID[:12]]
        wp_c1 = realistic(wp_commerce_row(), {
            upstream.NETWORK: (PRIMARY_ID, WP_IP, own_aliases),
            upstream.COMMERCE.network: (
                COMMERCE_ID, upstream.COMMERCE.address, own_aliases)})
        with_c1 = select_commerce(
            [wp_c1, realistic(db_row(), {upstream.NETWORK: (
                PRIMARY_ID, DB_IP, [DB_NAME, DB_ID[:12]])})],
            networks=network_objects_with_commerce())
        self.assertEqual(with_c1["mode"], "composite")
        self.assertEqual(with_c1["commerce_network_id"], COMMERCE_ID)

    def test_release_outside_custody_and_mixed_releases_are_rejected(self):
        outside = wp_row(Mounts=[{"Destination": "/var/www/html", "Type": "volume",
                                  "Name": "vol", "RW": True},
                                 {"Destination": "/var/www/html/x", "Type": "bind",
                                  "Source": "/tmp/x", "RW": False}])
        with self.assertRaisesRegex(ValueError, "code mount"):
            select_commerce([outside, db_row()])
        other = "/srv/bakata/releases/" + "c" * 40 + "-" + "d" * 64
        mixed = wp_row(Mounts=wp_row()["Mounts"] + [
            {"Destination": "/var/www/html/y", "Type": "bind",
             "Source": other + "/y", "RW": False}])
        with self.assertRaisesRegex(ValueError, "code mount"):
            select_commerce([mixed, db_row()])

    def test_missing_or_ambiguous_database_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "database"):
            select_commerce([wp_row()])
        with self.assertRaisesRegex(ValueError, "database"):
            select_commerce([wp_row(), db_row(), db_row(Id="e" * 64)])

    def test_ambiguous_wordpress_and_network_mismatch_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "WordPress"):
            select_commerce([wp_row(), wp_row(Id="e" * 64), db_row()])
        with self.assertRaisesRegex(ValueError, "network"):
            select_commerce([wp_row(), db_row(NetworkSettings={"Networks": {"other": {}}})])

    def test_composite_profile_with_and_without_commerce_network(self):
        # Real Control 4 GB profile (Gen3): DB only on the shared primary,
        # WP on the primary alone or there plus the exact C1 endpoint, with
        # the inspected network objects and the PKI mount to match.
        without = select_commerce([wp_row(), db_row()])
        self.assertEqual(without["mode"], "composite")
        with_c1 = select_commerce([
            wp_commerce_row(),
            db_row(),
        ], networks=network_objects_with_commerce())
        self.assertEqual(with_c1["mode"], "composite")
        self.assertEqual(with_c1["commerce_network_id"], COMMERCE_ID)
        self.assertEqual(with_c1["endpoints"][upstream.COMMERCE.network],
                         {"wp": upstream.COMMERCE.address})
        with_c1_no_label = select_commerce([
            wp_commerce_row(Config={"Labels": {}}),
            db_row(Config={"Labels": {}}),
        ], networks=network_objects_with_commerce())
        self.assertEqual(with_c1_no_label["mode"], "composite")

    def test_same_container_cannot_fill_both_roles(self):
        combined = wp_row(Mounts=wp_row()["Mounts"] + [
            {"Destination": "/var/lib/mysql", "Type": "volume",
             "Name": "dbvol", "RW": True}])
        with self.assertRaisesRegex(ValueError, "same container"):
            select_commerce([combined])

    def test_release_root_bind_is_rejected_without_index_error(self):
        mounts = [dict(m) for m in wp_row()["Mounts"]]
        mounts[-1] = {**mounts[-1], "Source": str(p.RELEASES)}
        root_bind = wp_row(Mounts=mounts)
        with self.assertRaisesRegex(ValueError, "outside custody"):
            select_commerce([root_bind, db_row()])

    def test_network_profile_rejections(self):
        commerce_obj = commerce_network_object()
        cases = (
            # DB on an additional network (here the C1 one) is not DB-only-primary.
            ("db extra network", wp_row(), db_row(NetworkSettings={"Networks": commerce_networks()}),
             network_objects_with_commerce()),
            # Equal network-name keys but different NetworkIDs are not shared.
            ("primary NetworkID mismatch", wp_row(), db_row(NetworkSettings={"Networks": {
                upstream.NETWORK: {"NetworkID": "other-id", "IPAddress": "172.19.0.4"}}}),
             network_objects()),
            # WP on an arbitrary third network is not primary-or-primary+C1.
            ("wp arbitrary network", wp_row(NetworkSettings={"Networks": {
                **primary_networks(), "other": {"NetworkID": "other-id"}}}), db_row(),
             network_objects()),
            # C1 endpoint with anything but the exact commerce address.
            ("wp commerce wrong address", wp_commerce_row(NetworkSettings={"Networks": {
                **primary_networks(),
                upstream.COMMERCE.network: {"NetworkID": COMMERCE_ID, "IPAddress": "172.19.0.9"}}}),
             db_row(), network_objects_with_commerce()),
            # No shared primary at all.
            ("wp without primary", wp_row(NetworkSettings={"Networks": {
                upstream.COMMERCE.network: {"NetworkID": COMMERCE_ID,
                                            "IPAddress": upstream.COMMERCE.address}}}), db_row(),
             network_objects_with_commerce()),
            # C1 object inspected but WP does not reference C1.
            ("commerce object without attachment", wp_row(), db_row(),
             network_objects_with_commerce()),
            # WP references C1 but its inspected object is missing.
            ("commerce attachment without object", wp_commerce_row(), db_row(),
             network_objects()),
        )
        for name, wp, db, objects in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "network"):
                    select_commerce([wp, db], networks=objects)
        self.assertEqual(commerce_obj["Name"], upstream.COMMERCE.network)

    def test_network_object_rejections(self):
        def mutated(**changes):
            obj = primary_network_object()
            for key, value in changes.items():
                if key == "member":
                    obj["Containers"][value] = {"Name": "foreign", "IPv4Address": "172.19.0.9/16"}
                elif key == "drop_member":
                    obj["Containers"].pop(value)
                elif key == "endpoint_ip":
                    obj["Containers"][WP_ID]["IPv4Address"] = value
                elif key == "endpoint_name":
                    obj["Containers"][WP_ID]["Name"] = value
                else:
                    obj[key] = value
            return obj

        cases = (
            ("primary not internal", mutated(Internal=False)),
            ("primary wrong driver", mutated(Driver="host")),
            ("primary wrong name", mutated(Name="other")),
            ("primary wrong subnet", mutated(IPAM={"Config": [{"Subnet": "172.21.0.0/16"}]})),
            ("primary extra member", mutated(member="f" * 64)),
            ("primary missing member", mutated(drop_member=DB_ID)),
            ("endpoint ip mismatch", mutated(endpoint_ip="172.19.0.9/16")),
            ("endpoint name mismatch", mutated(endpoint_name="foreign")),
            # Same network name, different canonical ID than both bindings.
            ("primary id differs from bindings", mutated(Id="other-network-id")),
        )
        for name, obj in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "network"):
                    select_commerce([wp_row(), db_row()],
                                    networks={upstream.NETWORK: obj})
        # Endpoint address outside the primary subnet (object and binding agree).
        outside_wp = wp_row(NetworkSettings={"Networks": {
            upstream.NETWORK: {"NetworkID": PRIMARY_ID, "IPAddress": "192.0.2.3"}}})
        with self.assertRaisesRegex(ValueError, "network"):
            select_commerce([outside_wp, db_row()],
                            networks=network_objects(wp_ip="192.0.2.3"))
        # WP and DB sharing one primary address.
        same_ip_db = db_row(NetworkSettings={"Networks": {
            upstream.NETWORK: {"NetworkID": PRIMARY_ID, "IPAddress": WP_IP}}})
        with self.assertRaisesRegex(ValueError, "network"):
            select_commerce([wp_row(), same_ip_db],
                            networks=network_objects(db_ip=WP_IP))

    def test_commerce_network_object_rejections(self):
        def mutated(**changes):
            obj = commerce_network_object()
            for key, value in changes.items():
                if key == "member":
                    obj["Containers"][value] = {"Name": DB_NAME, "IPv4Address": "172.30.246.4/28"}
                elif key == "drop_member":
                    obj["Containers"].pop(value)
                else:
                    obj[key] = value
            return obj

        cases = (
            ("commerce not internal", mutated(Internal=False)),
            ("commerce wrong driver", mutated(Driver="host")),
            ("commerce wrong subnet", mutated(IPAM={"Config": [{"Subnet": "172.30.247.0/28"}]})),
            ("commerce extra member db", mutated(member=DB_ID)),
            ("commerce missing wp member", mutated(drop_member=WP_ID)),
            ("commerce id differs from binding", mutated(Id="other-id")),
        )
        for name, obj in cases:
            with self.subTest(name=name):
                objects = network_objects_with_commerce()
                objects[upstream.COMMERCE.network] = obj
                with self.assertRaisesRegex(ValueError, "network"):
                    select_commerce([wp_commerce_row(), db_row()], networks=objects)

    def test_exact_code_mount_rejections(self):
        def with_core(**changes):
            mounts = [dict(m) for m in wp_row()["Mounts"]]
            mounts[-1].update(changes)
            return wp_row(Mounts=mounts)

        # Sonda de la preparación: themes-only y subbind ajeno ya no pasan.
        themes_only = wp_row(Mounts=wp_row()["Mounts"][:2])
        unrelated = with_core(Destination="/var/www/html/wp-content/plugins/other",
                              Source=str(RELEASE / "wp-content/plugins/other"))
        cases = (
            ("themes-only bind", themes_only),
            ("unrelated subbind", unrelated),
            ("core from other release", with_core(
                Source="/srv/bakata/releases/" + "c" * 40 + "-" + "d" * 64 +
                       "/wp-content/plugins/bakata-core")),
            ("core from outside releases", with_core(Source="/tmp/bakata-core")),
            ("core traversal spelling", with_core(
                Source=str(RELEASE / "wp-content/plugins/../plugins/bakata-core"))),
            ("core mount is volume", with_core(Type="volume")),
            ("core mount writable", with_core(RW=True)),
            ("core mount missing", wp_row(Mounts=wp_row()["Mounts"][:2] +
             [{"Destination": "/var/www/html/wp-content", "Type": "bind",
               "Source": str(RELEASE / "wp-content"), "RW": False}])),
        )
        for name, row in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "code mount"):
                    select_commerce([row, db_row()])
        # Optional mercadopago mount is accepted only from the same release.
        accepted = wp_row(Mounts=wp_row()["Mounts"] + [
            {"Destination": "/var/www/html/wp-content/plugins/woocommerce-mercadopago",
             "Type": "bind",
             "Source": str(RELEASE / "wp-content/plugins/woocommerce-mercadopago"),
             "RW": False}])
        self.assertEqual(select_commerce([accepted, db_row()])["mode"], "composite")
        foreign_optional = wp_row(Mounts=wp_row()["Mounts"] + [
            {"Destination": "/var/www/html/wp-content/plugins/woocommerce-mercadopago",
             "Type": "bind", "Source": "/tmp/woocommerce-mercadopago", "RW": False}])
        with self.assertRaisesRegex(ValueError, "code mount"):
            select_commerce([foreign_optional, db_row()])

    def test_commerce_pki_mount_coupling(self):
        cases = (
            ("pki mount missing on C1", wp_row(
                NetworkSettings={"Networks": commerce_networks()})),
            ("pki mount writable", wp_commerce_row(
                Mounts=[*wp_row()["Mounts"], pki_mount(RW=True)])),
            ("pki mount wrong source", wp_commerce_row(
                Mounts=[*wp_row()["Mounts"], pki_mount(Source="/etc/other")])),
            ("pki mount is volume", wp_commerce_row(
                Mounts=[*wp_row()["Mounts"], pki_mount(Type="volume")])),
            ("pki mount without C1", wp_row(Mounts=[*wp_row()["Mounts"], pki_mount()])),
        )
        for name, row in cases:
            with self.subTest(name=name):
                objects = network_objects_with_commerce() \
                    if row is not cases[-1][1] else network_objects()
                with self.assertRaisesRegex(ValueError, "code mount"):
                    select_commerce([row, db_row()], networks=objects)

    def test_database_data_mount_must_be_unique_volume(self):
        bind_db = db_row(Mounts=[{"Destination": "/var/lib/mysql", "Type": "bind",
                                  "Source": "/tmp/mysql", "RW": True}])
        with self.assertRaisesRegex(ValueError, "database data volume"):
            select_commerce([wp_row(), bind_db])

    def test_composite_requires_networks_and_admitted_release(self):
        with self.assertRaisesRegex(ValueError, "network objects"):
            p.select_commerce([wp_row(), db_row()], admitted_release=RELEASE)
        with self.assertRaisesRegex(ValueError, "outer|outside custody|Admitted"):
            p.select_commerce([wp_row(), db_row()], networks=network_objects())
        with self.assertRaisesRegex(ValueError, "Admitted"):
            select_commerce([wp_row(), db_row()], admitted=p.RELEASES)
        other = Path("/srv/bakata/releases") / ("c" * 40 + "-" + "d" * 64)
        with self.assertRaisesRegex(ValueError, "code mount"):
            select_commerce([wp_row(), db_row()], admitted=other)


@unittest.skipUnless(os.name == "posix", "boot preflight imports POSIX-only modules")
class CommercePlumbingTests(unittest.TestCase):
    def fake_command(self, rows, objects):
        calls = []

        def command(*args):
            calls.append(args)
            if args[-2:] == ("ls", "-q") or "container" in args and "ls" in args:
                return "\n".join(row["Id"] for row in rows)
            if "network" in args and "inspect" in args:
                return json.dumps([objects[args[-1]]])
            if "container" in args and "inspect" in args:
                row = next(r for r in rows if r["Id"] == args[-1])
                return json.dumps([row])
            raise AssertionError(args)
        return command, calls

    def test_commerce_inspects_candidate_networks_and_pointer(self):
        rows = [wp_commerce_row(), db_row()]
        objects = network_objects_with_commerce()
        command, calls = self.fake_command(rows, objects)
        with patch.object(p, "command", side_effect=command), \
                patch.object(p.upstream, "resolve_release", return_value=RELEASE):
            result = p.commerce(admitted_release=RELEASE)
        self.assertEqual(result["mode"], "composite")
        self.assertEqual(result["commerce_network_id"], COMMERCE_ID)
        inspected = [c[-1] for c in calls if "network" in c and "inspect" in c]
        self.assertEqual(inspected, sorted([upstream.NETWORK, upstream.COMMERCE.network]))

    def test_commerce_derives_release_from_verified_admission(self):
        rows = [wp_row(), db_row()]
        command, calls = self.fake_command(rows, network_objects())
        admission = {"composite_runtime": {
            "manifest": str(RELEASE / "runtime-manifest.json")}}
        with patch.object(p, "command", side_effect=command), \
                patch.object(p.upstream, "resolve_release", return_value=RELEASE), \
                patch("intelligence.reader_admission.verify", return_value=admission) as verify:
            result = p.commerce()
        verify.assert_called_once_with()
        self.assertEqual(result["release_root"], str(RELEASE))
        inspected = [c[-1] for c in calls if "network" in c and "inspect" in c]
        self.assertEqual(inspected, [upstream.NETWORK])

    def test_commerce_rejects_pointer_admission_divergence(self):
        rows = [wp_row(), db_row()]
        command, _ = self.fake_command(rows, network_objects())
        other = Path("/srv/bakata/releases") / ("c" * 40 + "-" + "d" * 64)
        with patch.object(p, "command", side_effect=command), \
                patch.object(p.upstream, "resolve_release", return_value=other):
            with self.assertRaisesRegex(ValueError, "current pointer"):
                p.commerce(admitted_release=RELEASE)

    def test_commerce_legacy_precedence_skips_admission_and_networks(self):
        rows = legacy_rows()
        command, calls = self.fake_command(rows, {})
        with patch.object(p, "command", side_effect=command), \
                patch.object(p.upstream, "resolve_release") as pointer, \
                patch("intelligence.reader_admission.verify") as verify:
            result = p.commerce()
        self.assertEqual(result["mode"], "legacy")
        pointer.assert_not_called()
        verify.assert_not_called()
        self.assertFalse(any("network" in c for c in calls))

    def test_release_from_admission_requires_exact_manifest(self):
        admission = {"composite_runtime": {
            "manifest": str(RELEASE / "runtime-manifest.json")}}
        self.assertEqual(p.release_from_admission(admission), RELEASE)
        for bad in ({}, {"composite_runtime": {}},
                    {"composite_runtime": {"manifest": "/tmp/runtime-manifest.json"}},
                    {"composite_runtime": {"manifest": str(RELEASE / "other.json")}},
                    {"composite_runtime": {"manifest": str(
                        Path("/srv/bakata/releases/not-a-release/runtime-manifest.json"))}}):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "outside custody"):
                    p.release_from_admission(bad)


@unittest.skipUnless(os.name == "posix", "boot preflight imports POSIX-only modules")
class HistoricalTablesTests(unittest.TestCase):
    def test_stop_tables_block_first_install_inventory(self):
        # EmergencyStop creates bk_stop_* tables; the bk- prefix alone does
        # not exclude that orphan residue from a first-install inventory.
        for listing in ("table inet bk_stop_abc123\n", "table inet bk-legacy\n"):
            with self.subTest(listing=listing.strip()):
                with patch.object(p, "command", return_value=listing):
                    with self.assertRaisesRegex(ValueError, "Historical stop tables remain"):
                        p.historical_tables()

    def test_clean_inventory_returns_other_tables(self):
        listing = "table inet docker0\ntable ip filter\n"
        with patch.object(p, "command", return_value=listing):
            self.assertEqual(p.historical_tables(), ["docker0"])


@unittest.skipUnless(os.name == "posix", "boot preflight imports POSIX-only modules")
class ResearchStateTests(unittest.TestCase):
    def run_state(self, guarded, staged, audit=None):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            for name, present in (("guarded-rehearsal", guarded), ("live-pilot", staged)):
                if present:
                    (base / name).mkdir()
            stop = base / "audit/stop"
            if audit:
                stop.mkdir(parents=True)
            with patch.object(p, "BASE", base), \
                    patch.object(p, "HISTORICAL_STOPS", ((stop, "x", "run", "bridge"),)):
                return p.research_state()

    def test_exact_pair_reconciles(self):
        self.assertEqual(self.run_state(True, True), "reconcile")

    def test_clean_first_install(self):
        self.assertEqual(self.run_state(False, False), "first-install")

    def test_partial_pair_is_ambiguous(self):
        for guarded, staged in ((True, False), (False, True)):
            with self.subTest(guarded=guarded):
                with self.assertRaisesRegex(ValueError, "Ambiguous"):
                    self.run_state(guarded, staged)

    def test_orphan_historical_stop_blocks_first_install(self):
        with self.assertRaisesRegex(ValueError, "Historical stop intent"):
            self.run_state(False, False, audit=True)


if __name__ == "__main__":
    unittest.main()
