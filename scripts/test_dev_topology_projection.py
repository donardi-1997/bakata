import unittest

import dev_topology_projection as projection


def job(name, seconds, tests, overhead_name="Prepare isolated store"):
    steps = [{"name": overhead_name, "seconds": seconds - sum(tests.values())}]
    steps += [{"name": "Browser QA - " + label, "seconds": value}
              for label, value in tests.items()]
    return {"name": name, "conclusion": "success", "seconds": seconds, "steps": steps}


RUN = {
    "id": 100,
    "sha": "a" * 40,
    "conclusion": "success",
    "jobs": [
        job("browser_commerce", 168, {"cart": 22, "checkout": 23, "funnel sale": 41}),
        job("browser_product_account", 148, {"shop": 12, "product": 14, "account isolation": 21}),
        job("browser_admin", 100, {}),
        {"name": "serial_x", "conclusion": "skipped", "seconds": 999, "steps": []},
        {"name": "checks", "conclusion": "success", "seconds": 9, "steps": []},
    ],
}


class SplitJobTest(unittest.TestCase):
    def test_partitions_tests_and_repeats_overhead(self):
        commerce = RUN["jobs"][0]
        rows = projection.split_job(commerce, {
            "commerce": lambda step: "funnel" not in step["name"],
            "funnel": lambda step: "funnel" in step["name"],
        })
        by_name = {row["name"]: row for row in rows}
        # overhead = 168 - 86 = 82
        self.assertEqual(by_name["commerce"]["overhead"], 82.0)
        self.assertEqual(by_name["commerce"]["seconds"], 127.0)
        self.assertEqual(by_name["funnel"]["seconds"], 123.0)
        self.assertEqual(len(by_name["funnel"]["tests"]), 1)

    def test_rejects_a_job_without_browser_steps(self):
        with self.assertRaises(ValueError):
            projection.split_job(RUN["jobs"][2], {"x": lambda step: True})


class ProjectTest(unittest.TestCase):
    def test_option_a_is_the_measured_baseline(self):
        row = projection.project(RUN, "A")
        self.assertEqual(row["critical_seconds"], 168.0)
        self.assertEqual(row["delta_critical"], 0.0)
        self.assertEqual(row["lane_count"], 4)  # skipped job excluded

    def test_option_b_splits_commerce(self):
        row = projection.project(RUN, "B")
        self.assertEqual(row["critical_seconds"], 148.0)
        self.assertEqual(row["delta_critical"], -20.0)
        self.assertEqual(row["delta_total"], 82.0)

    def test_option_c_also_splits_product_account(self):
        row = projection.project(RUN, "C")
        # product overhead = 148 - 47 = 101 -> shop/product 127, account 122
        self.assertEqual(row["critical_seconds"], 127.0)
        self.assertEqual(row["delta_critical"], -41.0)
        self.assertEqual(len(row["changes"]), 2)

    def test_invalid_option_and_payload(self):
        with self.assertRaises(ValueError):
            projection.project(RUN, "D")
        with self.assertRaises(ValueError):
            projection.project({"jobs": []}, "A")
        with self.assertRaises(ValueError):
            projection.project({}, "A")

    def test_missing_split_lane_is_reported(self):
        run = {"jobs": [{"name": "checks", "seconds": 1, "steps": []}]}
        with self.assertRaises(ValueError):
            projection.project(run, "B")


class RenderTest(unittest.TestCase):
    def test_render_lists_every_option(self):
        rows = [projection.project(RUN, option) for option in projection.OPTIONS]
        text = projection.render(RUN, rows)
        self.assertIn("run 100", text)
        for option in projection.OPTIONS:
            self.assertIn(option, text)
        self.assertIn("-20.0s", text)


class LoadRunTest(unittest.TestCase):
    def test_loads_a_saved_ci_audit_payload(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "audit.json"
            path.write_text(json.dumps({"current": RUN}), encoding="utf-8")
            loaded = projection.load_run(input_path=path)
        self.assertEqual(loaded["id"], 100)

    def test_requires_an_input(self):
        with self.assertRaises(ValueError):
            projection.load_run()


if __name__ == "__main__":
    unittest.main()
