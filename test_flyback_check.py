"""Synthetic fixtures only. The distances and angles here are not design rules."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from flyback_check import GATES, main, sha


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def row(s):
    return dict(key=[s, "pulse", "B", "B"], gap_mm=2.0, run_mm=0.0,
                overlap_mm2=0.0, nearest_xy=[0, 0, 2, 0], evidence="map.txt")


class TestReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        for f in ("map.txt", "old.txt", "new.txt", "split.txt"):
            (self.d / f).write_text("synthetic " + f, encoding="utf-8")
        src = {s: dict(pins=[s + ".1", s + ".2"], layers=["B"], trace="map.txt",
                       role=s, channel="OC") for s in ("FB_GO", "FB_RETURN", "LED_A", "LED_K")}
        src["FB_RETURN"].update(join="STAR.1", split="split.txt")
        rule = dict(min_gap_mm=1, max_run_mm=1, max_overlap_mm2=0, basis="synthetic test")
        self.p = dict(rev="b", mode="EDIT", opto=True, channels=["OC"], near_mm=3, angle_deg=0,
                      sensitive=src, aggressors=dict(pulse=dict(pins=["S.1"], role="SW",
                      layers=["B"], trace="map.txt")),
                      limits={s: {"pulse": {"same": rule}} for s in src})
        self.b = dict(rev="a", artwork="old.txt", near_mm=3, angle_deg=0, rows=[row(s) for s in src])
        self.r = dict(rev="b", artwork="new.txt", baseline="base.json", rows=[row(s) for s in src],
                      gates={g: dict(status="PASS", reason="synthetic", evidence="map.txt") for g in GATES})
        self.write()

    def write(self):
        dump(self.d / "plan.json", self.p)
        dump(self.d / "base.json", self.b)
        self.r["plan_sha256"] = sha(self.d / "plan.json")
        self.r["sha256"] = {f: sha(self.d / f) for f in
                            ("map.txt", "old.txt", "new.txt", "base.json", "split.txt")}
        dump(self.d / "report.json", self.r)

    def run_case(self, code, save=True):
        if save:
            self.write()
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            rc = main(["check", self.d / "plan.json", self.d / "report.json"])
        self.assertEqual(rc, code, stream.getvalue())
        return json.loads(stream.getvalue())

    def test_complete(self):
        self.run_case(0)

    def test_only_switch_edge_moved(self):
        self.r["rows"][1].update(gap_mm=0.5, nearest_xy=[0, 0, .5, 0])
        data = self.run_case(1)
        self.assertIn("FB_RETURN", data["fail"][0])

    def test_parallel_without_overlap(self):
        self.r["rows"][0].update(run_mm=2, run_gap_mm=2, run_xy=[0, 0, 0, 2])
        self.run_case(1)

    def test_regression_inside_limit(self):
        self.r["rows"][1].update(gap_mm=1.5, nearest_xy=[0, 0, 1.5, 0])
        change, = self.run_case(2)["changes"]
        self.r["reviews"] = [dict(change, cause="test edge change", decision="test review",
                                  verify="test scope", evidence="map.txt")]
        self.run_case(0)
        self.r["rows"][1].update(gap_mm=1.4, nearest_xy=[0, 0, 1.4, 0])
        self.run_case(2)

    def test_missing_return(self):
        del self.p["sensitive"]["FB_RETURN"]
        del self.r["rows"][1]
        self.assertIn("FB_RETURN", self.run_case(2)["hold"][0])

    def test_no_ground_split(self):
        del self.p["sensitive"]["FB_RETURN"]["split"]
        self.run_case(2)

    def test_second_channel(self):
        self.p["channels"].append("OC2")
        self.run_case(2)

    def test_empty(self):
        self.r["rows"] = []
        self.run_case(2)

    def test_missing_layer(self):
        self.p["aggressors"]["pulse"]["layers"].append("T")
        self.assertEqual(self.run_case(2)["expected"], 8)

    def test_duplicate(self):
        self.r["rows"][-1] = self.r["rows"][0]
        self.run_case(3)

    def test_stale_file(self):
        (self.d / "new.txt").write_text("new photoplot", encoding="utf-8")
        self.run_case(3, False)

    def test_hold_not_pass(self):
        self.r["gates"]["03"]["status"] = "HOLD"
        self.run_case(2)

    def test_nan(self):
        self.r["rows"][0]["gap_mm"] = float("nan")
        self.run_case(3)

    def test_missing_limit(self):
        del self.p["limits"]["FB_GO"]
        self.run_case(2)

    def test_gate_set(self):
        del self.r["gates"]["09"]
        self.run_case(3)

    def test_mismatched_plan(self):
        (self.d / "plan.json").write_bytes((self.d / "plan.json").read_bytes() + b" ")
        self.run_case(3, False)

    def test_new(self):
        self.p["mode"] = "NEW"
        del self.r["baseline"]
        self.run_case(0)

    def test_cross(self):
        self.p["mode"] = "NEW"
        self.p["aggressors"]["pulse"]["layers"] = ["T"]
        for r in self.r["rows"]:
            r["key"][3] = "T"
            self.p["limits"][r["key"][0]]["pulse"]["cross"] = dict(
                min_gap_mm=0, max_run_mm=1, max_overlap_mm2=.05, basis="synthetic test")
        self.r["rows"][0].update(gap_mm=0, nearest_xy=[0, 0, 0, 0],
                                 overlap_mm2=.06, overlap_xy=[0, 0])
        self.run_case(1)


if __name__ == "__main__":
    unittest.main()
