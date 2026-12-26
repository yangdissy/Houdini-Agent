"""Compare reports, refusing different fixtures and flagging quality regressions."""
import argparse
import json
from pathlib import Path


def compare(before, after):
    for key in ("python", "platform", "cases_sha256", "holdout_sha256"):
        if before.get(key) != after.get(key):
            raise ValueError("Incompatible reports: " + key)
    if before["check"]["numpy"] != after["check"]["numpy"]:
        raise ValueError("Incompatible NumPy versions")
    print(before["revision"], "->", after["revision"])
    for group in ("project", "runtime", "package", "core"):
        a, b = before["size"][group], after["size"][group]
        print(group, *(f"{k} {a[k]} -> {b[k]}" for k in ("sloc", "statements", "duplicate_sloc")))
    for group in ("cold_ms", "warm_ms"):
        for name, a in before[group].items():
            b = after[group][name]
            if a["n"] != b["n"]:
                raise ValueError("Different sample counts: " + name)
            print(group, name, *(f"{p} {a[p]:.3f} -> {b[p]:.3f} ms" for p in ("p50", "p95")))
    regressions = []
    for key, value in before["check"].items():
        if value != after["check"].get(key):
            print("Review changed workload result:", key, value, "->", after["check"].get(key))
    for group in ("public", "holdout"):
        if group not in before:
            continue
        a, b = before[group], after[group]
        if set(b["missed_flows"]) - set(a["missed_flows"]):
            regressions.append(group + ": new failed flow")
        for section in ("replay", "skills"):
            for key in sorted(set(a[section]) | set(b[section])):
                x, y = a[section].get(key, 0), b[section].get(key, 0)
                print(group, section, key, x, "->", y)
                if key in {"negative", "positive", "tasks", "turns", "repairs", "negative_probes"} and x != y:
                    raise ValueError("Different denominator: " + key)
                if key in {"top1", "top3", "initial_hits", "reachable", "repaired", "task_hits", "turn_hits"} and y < x:
                    regressions.append(group + ": " + key)
                if key in {"wrong_dispatch", "forbidden_exposed", "invalid_payloads", "false_shortlist"} and y > x:
                    regressions.append(group + ": " + key)
    return regressions


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    issues = compare(json.loads(args.before.read_bytes()), json.loads(args.after.read_bytes()))
    if issues:
        raise SystemExit("Regression: " + ", ".join(issues))
