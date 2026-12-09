"""Offline negative and fault-injection tests; no network or real data."""
import unittest

import candidate_remote_backup_fixture as f


def fixture_files():
    files = {"database.sql.gz": b"synthetic-sql-fixture", "wordpress.tar.gz": b"synthetic-wp-fixture"}
    files["receipt.json"] = f.canonical({"schema": "fixture-backup-v1", "synthetic": True,
                                         "files": {n: f.digest(files[n]) for n in f.FILES[:2]}})
    files["restore-drill-receipt.json"] = f.canonical(
        {"schema": "fixture-restore-v1", "status": "synthetic-local-restore",
         "backup_receipt_sha256": f.digest(files["receipt.json"]), "network": "none"})
    return files


def grant_all(store, pin):
    store.authorize_versions((key, item[0]) for key, item in store.objects.items())
    assert (f.PREFIX + f.FINAL, pin["receipt_version"]) in store.restorable


class FixtureProtocolTests(unittest.TestCase):
    def setUp(self):
        self.store = f.FixtureStore()
        self.files = fixture_files()

    def test_roundtrip_versions_and_separate_identities(self):
        pin = f.publish(self.store, f.PUBLISHER, f.BUCKET, self.files)
        self.assertEqual([x[1] for x in self.store.attempts], [f.PREFIX + n for n in (*f.FILES, f.FINAL)])
        with self.assertRaises(PermissionError):
            f.verify_download(self.store, f.RESTORER, f.BUCKET, pin)
        grant_all(self.store, pin)
        with self.assertRaises(ValueError):
            f.verify_download(self.store, f.PUBLISHER, f.BUCKET, pin)
        result = f.verify_download(self.store, f.RESTORER, f.BUCKET, pin)
        self.assertEqual(result["status"], "synthetic-versioned-bytes-verified")
        self.assertFalse(result["database_restore_verified"])
        self.assertFalse(result["remote_application_backup_verified"])

    def test_wrong_bucket_role_and_unscoped_version_denied(self):
        with self.assertRaises(PermissionError):
            f.publish(self.store, f.PUBLISHER, "real-bucket", self.files)
        with self.assertRaises(PermissionError):
            f.publish(self.store, f.RESTORER, f.BUCKET, self.files)
        with self.assertRaises(PermissionError):
            self.store.get_version(f.PUBLISHER, f.BUCKET, f.PREFIX + f.FINAL, "fixture-version-1")
        with self.assertRaises(ValueError):
            self.store.authorize_versions([("outside-prefix", "fixture-version-1")])
        self.assertEqual(self.store.objects, {})

    def test_conditional_encryption_and_checksum_are_required(self):
        data = b"fixture"
        base = dict(identity=f.PUBLISHER, bucket=f.BUCKET, key=f.PREFIX + f.FILES[0], body=data,
                    if_none_match="*", encryption="AES256", sha256=f.checksum(data))
        for override in ({"if_none_match": ""}, {"encryption": ""}, {"sha256": ""},
                         {"bucket": "other"}, {"key": "other"}):
            args = dict(base, **override)
            with self.assertRaises(PermissionError):
                self.store.put(**args)
        self.store.put(**base)
        with self.assertRaises(FileExistsError):
            self.store.put(**base)

    def test_missing_restore_and_mismatched_backup_fail_before_put(self):
        for change in ("missing", "mismatch", "duplicate"):
            files = dict(self.files)
            if change == "missing":
                del files["restore-drill-receipt.json"]
            elif change == "mismatch":
                files["database.sql.gz"] = b"different"
            else:
                files["receipt.json"] = b'{"schema":1,"schema":2}'
            with self.assertRaises(ValueError):
                f.publish(self.store, f.PUBLISHER, f.BUCKET, files)
        self.assertEqual(self.store.attempts, [])

    def test_timeout_and_checksum_mismatch_never_write_final_or_retry(self):
        for fault in ("timeout", "checksum"):
            store = f.FixtureStore()
            if fault == "timeout":
                store.fail_after_put = f.PREFIX + f.FILES[1]
            else:
                store.bad_checksum_for = f.PREFIX + f.FILES[1]
            with self.assertRaises((TimeoutError, ValueError)):
                f.publish(store, f.PUBLISHER, f.BUCKET, self.files)
            self.assertEqual([name for _, name in store.attempts], [f.PREFIX + n for n in f.FILES[:2]])
            self.assertNotIn(f.PREFIX + f.FINAL, store.objects)

    def test_wrong_pin_tamper_and_missing_object_fail_closed(self):
        pin = f.publish(self.store, f.PUBLISHER, f.BUCKET, self.files)
        grant_all(self.store, pin)
        with self.assertRaises(ValueError):
            f.verify_download(self.store, f.RESTORER, f.BUCKET, dict(pin, receipt_sha256="0" * 64))
        key = f.PREFIX + f.FILES[0]
        version, data = self.store.objects[key]
        self.store.objects[key] = (version, data + b"-tampered")
        with self.assertRaises(ValueError):
            f.verify_download(self.store, f.RESTORER, f.BUCKET, pin)
        del self.store.objects[key]
        with self.assertRaises(KeyError):
            f.verify_download(self.store, f.RESTORER, f.BUCKET, pin)

    def test_rejects_arbitrary_transport(self):
        with self.assertRaises(TypeError):
            f.publish(object(), f.PUBLISHER, f.BUCKET, self.files)


if __name__ == "__main__":
    unittest.main()
