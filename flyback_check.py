"""ACDC/2 evidence checker. Standard library, Python >= 3.9. See 隔离反激设计指南.md §0."""
import hashlib
import itertools
import json
import math
import sys
from pathlib import Path

GATES = tuple(f"{i:02}" for i in range(1, 18))
METRICS = ("gap_mm", "run_mm", "overlap_mm2")
MODES = {"NEW", "EDIT"}


def unique(items):
    out = {}
    for k, v in items:
        if k in out:
            raise ValueError(f"duplicate key {k}")
        out[k] = v
    return out


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique,
                      parse_constant=lambda v: (_ for _ in ()).throw(ValueError(v)))


def sha(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check(plan_path, report_path):
    """Check coverage and recorded decisions. Never infer copper from a net name."""
    p, r = read(plan_path), read(report_path)
    root = report_path.resolve().parent
    fail, wait = [], []
    files = {}

    def need(ok, msg):
        if not ok:
            raise ValueError(msg)

    def text(v):
        return isinstance(v, str) and v.strip().upper() not in {
            "", "-", "?", "TBD", "TODO", "NA", "N/A", "NONE", "UNKNOWN", "待核", "待填", "未核"}

    def number(v):
        return type(v) in (int, float) and math.isfinite(v)

    def values(a, n):
        return isinstance(a, list) and len(a) == n and all(map(number, a))

    def proof(name):
        if not text(name):
            return False
        if name not in files:
            path = (root / name).resolve()
            need(not Path(name).is_absolute() and root in path.parents, "invalid evidence path")
            files[name] = (path.is_file() and path.stat().st_size > 0 and
                           name in r["sha256"] and sha(path) == r["sha256"][name])
        return files[name]

    def nonempty_set(a, field):
        need(isinstance(a, list) and a and all(text(x) for x in a) and len(a) == len(set(a)), field)
        return set(a)

    def index(rows, tag):
        need(isinstance(rows, list), tag)
        out = {}
        for row in rows:
            k = row["key"]
            need(isinstance(k, list) and len(k) == 4 and all(map(text, k)), tag + " key")
            k = tuple(k)
            need(k not in out, "duplicate row " + str(k))
            x = [row[m] for m in METRICS]
            need(values(x, 3) and min(x) >= 0, "invalid metric " + str(k))
            need(values(row["nearest_xy"], 4), "nearest_xy " + str(k))
            u, v, a, b = row["nearest_xy"]
            need(abs(math.hypot(a-u, b-v) - x[0]) <= 0.0002, "nearest point mismatch " + str(k))
            need(not (x[2] > 0 and x[0] > 0), "overlap with positive gap " + str(k))
            if x[1] > 0:
                segment = row["run_xy"]
                need(values(segment, 4) and number(row["run_gap_mm"]) and
                     x[0] <= row["run_gap_mm"] + 1e-6 <= p["near_mm"] + 1.1e-6,
                     "parallel " + str(k))
                u, v, a, b = segment
                need(abs(math.hypot(a-u, b-v) - x[1]) <= 0.0002, "length mismatch " + str(k))
            if x[2] > 0:
                need(values(row["overlap_xy"], 2), "overlap_xy " + str(k))
            if not proof(row.get("evidence")):
                wait.append(f"{tag} missing evidence {k}")
            out[k] = x
        return out

    need(p["mode"] in MODES and text(p["rev"]) and r["rev"] == p["rev"], "revision / mode")
    need(sha(plan_path) == r["plan_sha256"], "plan hash mismatch")
    need(number(p["near_mm"]) and p["near_mm"] > 0 and number(p["angle_deg"]) and
         0 <= p["angle_deg"] < 90, "parallel window")
    need(isinstance(r["sha256"], dict), "expected evidence hashes")
    for name in r["sha256"]:
        need(proof(name), "missing or changed evidence " + name)
    need(proof(r["artwork"]), "missing or changed final artwork")
    need(set(r["gates"]) == set(GATES), "expected gates 01..17 exactly once")
    for g in GATES:
        item = r["gates"][g]
        state = item["status"]
        need(state in {"PASS", "FAIL", "HOLD", "NA"}, g + " status")
        if state == "FAIL":
            fail.append(g + " explicit failure")
        if state == "HOLD" or not text(item.get("reason")) or not proof(item.get("evidence")):
            wait.append(g + " unresolved or no evidence")

    src, dst = p["sensitive"], p["aggressors"]
    need(isinstance(src, dict) and isinstance(dst, dict) and isinstance(p["opto"], bool), "scope")
    for name, item in itertools.chain(src.items(), dst.items()):
        need(text(name) and text(item["role"]), "object role")
        nonempty_set(item["layers"], name + " layers")
        nonempty_set(item["pins"], name + " pins")
        if not proof(item.get("trace")):
            wait.append(name + " missing path map")
    if not p["opto"] and any(v["role"] in ("FB_GO", "FB_RETURN", "LED_A", "LED_K") for v in src.values()):
        wait.append("inconsistent optocoupler flag")
    if p["opto"]:
        channels = nonempty_set(p["channels"], "optocoupler channels")
        for name, v in src.items():
            if v["role"] in ("FB_GO", "FB_RETURN", "LED_A", "LED_K"):
                need(v.get("channel") in channels, name + " unknown optocoupler")
    for channel in (sorted(channels) if p["opto"] else ()):
        for role in ("FB_GO", "FB_RETURN", "LED_A", "LED_K"):
            paths = [v for v in src.values() if v["role"] == role and v.get("channel") == channel]
            if not paths:
                wait.append(f"missing optocoupler path {channel} {role}")
            for branch in paths:
                if len(branch["pins"]) < 2:
                    wait.append("incomplete path " + role)
                if role == "FB_RETURN" and not (text(branch.get("join")) and
                                                proof(branch.get("split"))):
                    wait.append("return path needs physical split or plane map")
    if not src or not dst:
        if p["opto"] or r["gates"]["09"]["status"] != "NA" or not text(p.get("no_pairs_reason")):
            wait.append("empty coupling matrix")
    elif r["gates"]["09"]["status"] == "NA":
        wait.append("09 has applicable pairs")

    expected = {(s, a, x, y) for s in src for a in dst
                for x in src[s]["layers"] for y in dst[a]["layers"]}
    rows = index(r["rows"], "current")
    for key in sorted(set(rows) ^ expected):
        wait.append(("unexpected " if key in rows else "missing ") + str(key))
    for k, (gap, run, area) in rows.items():
        s, a, x, y = k
        if x == y and (gap == 0 or area > 0):
            fail.append(f"same-layer contact {k}")
        tag = "same" if x == y else "cross"
        rule = p["limits"].get(s, {}).get(a, {}).get(tag)
        if not rule or not text(rule.get("basis")):
            wait.append(f"missing limit {k}")
            continue
        limits = [rule["min_gap_mm"], rule["max_run_mm"], rule["max_overlap_mm2"]]
        need(values(limits, 3) and min(limits) >= 0 and (tag == "cross" or
             (limits[0] > 0 and limits[2] == 0)), "limits " + str(k))
        if gap < limits[0] or run > limits[1] or area > limits[2]:
            fail.append(f"limit exceeded {k}")

    changed = []
    if p["mode"] == "EDIT":
        need(proof(r["baseline"]), "baseline file or hash")
        base = read(root / r["baseline"])
        need(text(base["rev"]) and base["rev"] != p["rev"] and proof(base["artwork"]), "baseline revision / artwork")
        need(base["near_mm"] == p["near_mm"] and base["angle_deg"] == p["angle_deg"], "remeasure baseline")
        old = index(base["rows"], "baseline")
        if not old and expected:
            wait.append("empty baseline")
        decisions = {}
        for d in r.get("reviews", []):
            k = tuple(d["key"])
            need(k not in decisions, "duplicate review")
            decisions[k] = d
        for k in sorted(set(rows) | set(old)):
            a, b = old.get(k), rows.get(k)
            if a and b and b[0] >= a[0] and b[1] <= a[1] and b[2] <= a[2]:
                continue
            changed.append({"key": k, "old": a, "now": b})
            d = decisions.get(k, {})
            if (not all(text(d.get(x)) for x in ("cause", "decision", "verify")) or
                    not proof(d.get("evidence")) or d.get("old") != a or d.get("now") != b):
                wait.append(f"unreviewed change {k}")
    return dict(status="FAIL" if fail else "HOLD" if wait else "RECORDED", rev=p["rev"],
                expected=len(expected), observed=len(rows), fail=fail, hold=wait, changes=changed)


def main(argv):
    try:
        if len(argv) != 3:
            raise ValueError("usage: python3 flyback_check.py plan.json report.json")
        result = check(Path(argv[1]), Path(argv[2]))
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, OSError, AttributeError, RuntimeError) as exc:
        result = {"status": "INVALID", "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return {"RECORDED": 0, "FAIL": 1, "HOLD": 2, "INVALID": 3}[result["status"]]


if __name__ == "__main__":
    sys.exit(main(sys.argv))
