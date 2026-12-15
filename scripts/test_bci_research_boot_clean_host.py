"""Clean-host boot preflight policy; pure decisions, no systemd or Docker access."""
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
PRIMARY_ID = "primary-network-id"
COMMERCE_ID = "commerce-network-id"


def primary_networks():
    return {upstream.NETWORK: {"NetworkID": PRIMARY_ID, "IPAddress": "172.19.0.3"}}


def commerce_networks():
    networks = primary_networks()
    networks[upstream.COMMERCE.network] = {
        "NetworkID": COMMERCE_ID, "IPAddress": upstream.COMMERCE.address}
    return networks


def unit(name, load="not-found", **extra):
    return {name: {"load": load, **extra}}


def clean_units(egress=None):
    rows = {name: {"load": "not-found"} for name in p.UNITS}
    if egress is not None:
        rows["bakata-live-egress-stop.service"] = egress
    return rows


def wp_row(**changes):
    row = {
        "Name": "/" + WP_NAME, "Id": "w" * 64,
        "State": {"Running": True, "StartedAt": "t-wp"},
        "Config": {"Labels": {"bakata.purpose": p.PURPOSE}},
        "HostConfig": {"PortBindings": {}},
        "Mounts": [
            {"Destination": "/var/www/html", "Type": "volume", "Name": "vol", "RW": True},
            {"Destination": "/var/www/html/wp-content/themes/bakata", "Type": "bind",
             "Source": str(RELEASE / "wp-content/themes/bakata"), "RW": False},
        ],
        "NetworkSettings": {"Networks": primary_networks()},
    }
    row.update(changes)
    return row


def db_row(**changes):
    row = {
        "Name": "/" + DB_NAME, "Id": "d" * 64,
        "State": {"Running": True, "StartedAt": "t-db"},
        # The real database carries the same purpose label as the consumer.
        "Config": {"Labels": {"bakata.purpose": p.PURPOSE}},
        "HostConfig": {"PortBindings": {}},
        "Mounts": [{"Destination": "/var/lib/mysql", "Type": "volume",
                    "Name": "dbvol", "RW": True}],
        "NetworkSettings": {"Networks": primary_networks()},
    }
    row.update(changes)
    return row


def legacy_rows():
    return [{
        "Name": "/" + name, "Id": name[0] * 64,
        "State": {"Running": True, "Health": {"Status": "healthy"}, "StartedAt": "t"},
        "Config": {"Labels": {}}, "HostConfig": {"PortBindings": {}}, "Mounts": [],
        "NetworkSettings": {"Networks": {"net": {}}},
    } for name in p.COMMERCIAL]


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
        result = p.select_commerce([wp_row(), db_row()])
        self.assertEqual(result["mode"], "composite")
        self.assertEqual(result["release"], RELEASE.name)
        self.assertEqual(result["wp"]["id"], "w" * 64)
        self.assertEqual(result["db"]["id"], "d" * 64)

    def test_composite_runtime_without_purpose_label_is_accepted(self):
        # D1: the deployed cutover composite carries no bakata.purpose label.
        # Selection is by structural mounts only; absent or foreign labels
        # on either container must not reject an otherwise exact runtime.
        for labels in ({}, {"bakata.purpose": "foreign"}, None):
            with self.subTest(labels=labels):
                result = p.select_commerce([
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
            p.select_commerce([legacy_rows()[0], wp_row(), db_row()])

    def test_unpublished_ports_and_writable_code_are_rejected(self):
        for row, reason in (
                (wp_row(HostConfig={"PortBindings": {"80/tcp": [{}]}}), "publishes ports"),
                (wp_row(Mounts=[{"Destination": "/var/www/html", "Type": "volume",
                                 "Name": "vol", "RW": True}] +
                        [{"Destination": "/var/www/html/x", "Type": "bind",
                          "Source": str(RELEASE / "x"), "RW": True}]), "code mount")):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(ValueError, reason):
                    p.select_commerce([row, db_row()])

    def test_release_outside_custody_and_mixed_releases_are_rejected(self):
        outside = wp_row(Mounts=[{"Destination": "/var/www/html", "Type": "volume",
                                  "Name": "vol", "RW": True},
                                 {"Destination": "/var/www/html/x", "Type": "bind",
                                  "Source": "/tmp/x", "RW": False}])
        with self.assertRaisesRegex(ValueError, "outside custody"):
            p.select_commerce([outside, db_row()])
        other = "/srv/bakata/releases/" + "c" * 40 + "-" + "d" * 64
        mixed = wp_row(Mounts=wp_row()["Mounts"] + [
            {"Destination": "/var/www/html/y", "Type": "bind",
             "Source": other + "/y", "RW": False}])
        with self.assertRaisesRegex(ValueError, "mixes releases"):
            p.select_commerce([mixed, db_row()])

    def test_missing_or_ambiguous_database_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "database"):
            p.select_commerce([wp_row()])
        with self.assertRaisesRegex(ValueError, "database"):
            p.select_commerce([wp_row(), db_row(), db_row(Id="e" * 64)])

    def test_ambiguous_wordpress_and_network_mismatch_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "WordPress"):
            p.select_commerce([wp_row(), wp_row(Id="e" * 64), db_row()])
        with self.assertRaisesRegex(ValueError, "network"):
            p.select_commerce([wp_row(), db_row(NetworkSettings={"Networks": {"other": {}}})])

    def test_composite_profile_with_and_without_commerce_network(self):
        # Real Control 4 GB profile (Gen3): DB only on the shared primary,
        # WP on the primary alone or there plus the exact C1 endpoint.
        without = p.select_commerce([wp_row(), db_row()])
        self.assertEqual(without["mode"], "composite")
        with_c1 = p.select_commerce([
            wp_row(NetworkSettings={"Networks": commerce_networks()}),
            db_row(),
        ])
        self.assertEqual(with_c1["mode"], "composite")
        with_c1_no_label = p.select_commerce([
            wp_row(Config={"Labels": {}}, NetworkSettings={"Networks": commerce_networks()}),
            db_row(Config={"Labels": {}}),
        ])
        self.assertEqual(with_c1_no_label["mode"], "composite")

    def test_same_container_cannot_fill_both_roles(self):
        combined = wp_row(Mounts=wp_row()["Mounts"] + [
            {"Destination": "/var/lib/mysql", "Type": "volume",
             "Name": "dbvol", "RW": True}])
        with self.assertRaisesRegex(ValueError, "same container"):
            p.select_commerce([combined])

    def test_release_root_bind_is_rejected_without_index_error(self):
        root_bind = wp_row(Mounts=[
            {"Destination": "/var/www/html", "Type": "volume", "Name": "vol", "RW": True},
            {"Destination": "/var/www/html/x", "Type": "bind",
             "Source": str(p.RELEASES), "RW": False}])
        with self.assertRaisesRegex(ValueError, "outside custody"):
            p.select_commerce([root_bind, db_row()])

    def test_network_profile_rejections(self):
        cases = (
            # DB on an additional network (here the C1 one) is not DB-only-primary.
            ("db extra network", wp_row(), db_row(NetworkSettings={"Networks": commerce_networks()})),
            # Equal network-name keys but different NetworkIDs are not shared.
            ("primary NetworkID mismatch", wp_row(), db_row(NetworkSettings={"Networks": {
                upstream.NETWORK: {"NetworkID": "other-id", "IPAddress": "172.19.0.4"}}})),
            # WP on an arbitrary third network is not primary-or-primary+C1.
            ("wp arbitrary network", wp_row(NetworkSettings={"Networks": {
                **primary_networks(), "other": {"NetworkID": "other-id"}}}), db_row()),
            # C1 endpoint with anything but the exact commerce address.
            ("wp commerce wrong address", wp_row(NetworkSettings={"Networks": {
                **primary_networks(),
                upstream.COMMERCE.network: {"NetworkID": COMMERCE_ID, "IPAddress": "172.19.0.9"}}}), db_row()),
            # No shared primary at all.
            ("wp without primary", wp_row(NetworkSettings={"Networks": {
                upstream.COMMERCE.network: {"NetworkID": COMMERCE_ID,
                                            "IPAddress": upstream.COMMERCE.address}}}), db_row()),
        )
        for name, wp, db in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "network"):
                    p.select_commerce([wp, db])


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
