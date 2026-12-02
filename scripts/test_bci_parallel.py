from collections import Counter
import unittest

from bci_parallel import SOURCE, TARGET, source_blocks, partition, render, name, PREP, BOOTSTRAP


class ParallelTest(unittest.TestCase):
    def setUp(self):
        self.source = SOURCE.read_text(encoding="utf-8")
        self.blocks = source_blocks(self.source)
        self.lanes = partition(self.blocks)

    def test_exact_generation(self):
        self.assertEqual(render(self.source), TARGET.read_text(encoding="utf-8"))

    def test_preserve_every_original_step(self):
        counts = Counter(name(b) for lane in self.lanes.values() for b in lane)
        for block in self.blocks:
            with self.subTest(step=name(block)):
                self.assertGreaterEqual(counts[name(block)], 1)
                expected = block.replace("name: homepage-qa-", "name: bci-shadow-homepage-qa-") if name(block) == "Upload browser QA evidence" else block
                self.assertIn(expected, [b for lane in self.lanes.values() for b in lane])
        self.assertEqual(set(counts), {name(b) for b in self.blocks})

    def test_only_reviewed_duplicates(self):
        counts = Counter(name(b) for lane in self.lanes.values() for b in lane)
        self.assertEqual({n for n, c in counts.items() if c > 1},
                         {name(self.blocks[0]), name(self.blocks[1]), PREP, BOOTSTRAP,
                          "Diagnostic logs", "Clean up"})

    def test_runtime_fixture_chain(self):
        runtime = [name(b) for b in self.lanes["store-runtime"]]
        for first, second in [
            ("Intelligence jobs — persistent offline scheduler smoke", "Intelligence draft bridge — isolated WooCommerce approval and import"),
            ("Intelligence catalog review — archived page export and PHP validation", "Browser QA — administrator intelligence preview"),
            ("Intelligence profitability — synthetic dossier contract", "Browser QA — administrator intelligence preview"),
            ("Verify empty and populated homepage catalog", "Browser QA — populated catalog and cart"),
            (BOOTSTRAP, "Browser QA — Colombian checkout before submission"),
        ]:
            self.assertLess(runtime.index(first), runtime.index(second))
        self.assertNotIn("Backup consistency and isolated restore drill", runtime)

    def test_drift_detected(self):
        changed = self.source.replace("php /src/scripts/test-supplier-foundation.php", "php /src/scripts/changed.php", 1)
        self.assertNotEqual(render(changed), render(self.source))

    def test_missing_anchor_rejected(self):
        with self.assertRaises(ValueError):
            render(self.source.replace("Validate PHP syntax", "Renamed anchor", 1))

    def test_no_deploy(self):
        generated = render(self.source)
        self.assertNotIn("deploy_dev:", generated)
        self.assertNotIn("id-token: write", generated)
        self.assertNotIn("aws ssm send-command", generated)


if __name__ == "__main__":
    unittest.main()
