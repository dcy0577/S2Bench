"""Regression checks for the public subset and the paper's aggregation conventions."""
import csv
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evaluation"))
sys.path.insert(0, str(ROOT))

import engineering
from engineering import evaluate, load_protocol
from examples.make_room import write_submission
from modeling.stage import stage
from scan2bim_eval.scene import load_scene


class PublicRelease(unittest.TestCase):
    def test_frozen_protocols(self):
        with (ROOT / "benchmark/scenes.csv").open(encoding="utf-8", newline="") as stream:
            scenes = list(csv.DictReader(stream))
        self.assertEqual(len({r["scene"] for r in scenes}), 128)
        self.assertEqual(sum(int(r["core22"]) for r in scenes), 22)
        paper_rules = {f"T{i:02}" for i in range(1, 10)}
        rules = set()
        for row in scenes:
            with self.subTest(scene=row["scene"]):
                digest, selected = load_protocol(row["scene"])
                self.assertEqual(digest, row["contract_sha256"])
                self.assertTrue(set(selected) <= paper_rules)
                rules.update(selected)
        self.assertEqual(rules, paper_rules)

    def test_t09_detects_a_blocked_window(self):
        # A solid host wall fills the entire window in the scene's coordinate frame.
        with TemporaryDirectory() as folder:
            submission = Path(folder)
            write_submission(submission, [
                ("host", (1, 2, 1), (5, 2.2, 4)),
                ("window", (2, 2.07, 2), (3, 2.12, 3)),
            ], classes={"host": "wall", "window": "window"})
            result = evaluate("s3dis/area_3", submission)
        clearance = result["rules"]["T09"]
        self.assertEqual(clearance["FAIL"], 1)
        self.assertEqual(clearance["q"], 0.0)
        self.assertEqual(clearance["flag"], "measured")

    def test_failure_reasons(self):
        # The output names each cause of a failed verdict: the delivery, the required coverage and the rules.
        with TemporaryDirectory() as folder:
            submission = Path(folder)
            write_submission(submission, [
                ("host", (1, 2, 1), (5, 2.2, 4)),
                ("window", (2, 2.07, 2), (3, 2.12, 3)),
            ], classes={"host": "wall", "window": "window"})
            blocked = evaluate("s3dis/area_3", submission)
            manifest = json.loads((submission / "submission.json").read_text(encoding="utf-8"))
            manifest["components"][1]["id"] = "host"
            (submission / "submission.json").write_text(json.dumps(manifest), encoding="utf-8")
            duplicate = evaluate("s3dis/area_3", submission)
        self.assertEqual((blocked["state"], blocked["input_conformance"], blocked["coverage_conformance"]),
                         ("FAIL", "PASS", "FAIL"))
        self.assertIn("rule T09: 1 of 1 units failed", blocked["reasons"])
        self.assertIn("coverage: required role 'floor' is missing from the task region", blocked["reasons"])
        self.assertEqual(duplicate["input_conformance"], "FAIL")
        self.assertTrue(any(r.startswith("input:") and "duplicate component id" in r for r in duplicate["reasons"]))

    def test_unknown_scene_is_a_usage_error(self):
        for scene, hint in [("data/benchmark/s3dis/area_3", "Use 's3dis/area_3'"), ("s3dis/area3", "'s3dis/area_3'")]:
            with self.subTest(scene=scene):
                stream = io.StringIO()
                with patch.object(sys, "argv", ["engineering.py", "--scene", scene, "--submission", "missing"]), \
                     redirect_stderr(stream):
                    self.assertEqual(engineering.main(), 2)
                self.assertIn(hint, stream.getvalue())
                self.assertNotIn("Traceback", stream.getvalue())

    def test_main_table_aggregation(self):
        output = subprocess.check_output([sys.executable, str(ROOT / "results/main_table.py")], text=True)
        rows = {r["method"]: r for r in csv.DictReader(output.splitlines())}
        self.assertEqual(len(rows), 7)
        overall = ("all_R5", "all_mIoU", "all_surface_F1", "all_ECR")
        self.assertEqual([rows["Sol"][k] for k in overall], ["95.6", "63.2", "71.9", "27.3"])
        self.assertEqual(rows["TerraTeam"]["bridge_R5"], "88.6")
        self.assertEqual(rows["Cloud2BIM"]["interior_mIoU"], "32.7")
        self.assertEqual(rows["Cloud2BIM"]["all_mIoU"], "")

    def test_paper_cloud_and_agent_inputs(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            demo = base / "demo"
            subprocess.run([sys.executable, str(ROOT / "examples/make_room.py"), str(demo)],
                           check=True, stdout=subprocess.DEVNULL)
            scene = demo / "scene"
            (scene / "gt/eval_cloud.laz").write_bytes(b"alternative evaluation cloud")
            self.assertEqual(Path(load_scene(scene, mode="paper").config["cloud_file"]), Path("input/cloud.laz"))
            for harness, manual in [("codex", "AGENTS.md"), ("pi", "AGENTS.md"), ("claude", "CLAUDE.md")]:
                with self.subTest(harness=harness):
                    workspace = base / harness
                    stage(scene, workspace, team=True, harness=harness)
                    self.assertEqual({p.name for p in (workspace / "input").iterdir()}, {"classes.json", "cloud.laz"})
                    self.assertFalse((workspace / "gt").exists())
                    self.assertTrue((workspace / manual).is_file())
                    for instruction in ("TASK.md", "COORDINATOR.md", "instructions/common.md"):
                        self.assertIn(manual, (workspace / instruction).read_text(encoding="utf-8"))

    def test_invalid_and_resource_limited_scores(self):
        scene = "s3dis/area_3"
        _, selected = load_protocol(scene)
        with TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "submission.json").write_text("[]", encoding="utf-8")
            invalid = evaluate(scene, path)
            write_submission(path, [("wall", (0, 0, 0), (1, 1, 1))])
            with patch.object(engineering, "MAX_TRIANGLES", 1):
                oversized = evaluate(scene, path)
            stream = io.StringIO()
            with patch.object(sys, "argv", ["engineering.py", "--scene", scene, "--submission", str(path)]), \
                 patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("worker", 3600)), redirect_stdout(stream):
                self.assertEqual(engineering.main(), 0)
            timeout = json.loads(stream.getvalue())
        for result, state in [(invalid, "INVALID_SUBMISSION"), (oversized, "EXECUTION_LIMIT"), (timeout, "EXECUTION_LIMIT")]:
            self.assertEqual(result["state"], state)
            self.assertFalse(result["engineering_pass"])
            self.assertEqual(len(result["reasons"]), 1)
            self.assertEqual(set(result["rules"]), set(selected))
            for row in result["rules"].values():
                self.assertEqual(row["q"], 0.0)
                self.assertTrue(all(row[key] is None for key in ("PASS", "FAIL", "BLOCKED", "UNRESOLVED")))


if __name__ == "__main__":
    unittest.main()
