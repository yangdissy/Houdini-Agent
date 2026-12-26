"""Benchmark a trusted local Git commit without checkout, provider or Houdini."""
import argparse
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
from time import perf_counter_ns

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def git(*args, **kwargs):
    return subprocess.check_output(["git", *args], cwd=ROOT, **kwargs)


def export(rev, root):
    # Read committed paths only. Never import from a working tree or local profile.
    sha = git("rev-parse", "--verify", "--end-of-options", rev + "^{commit}").decode().strip()
    names, objects = [], []
    for row in git("ls-tree", "-rz", sha).split(b"\0"):
        if not row:
            continue
        attr, name = row.decode().split("\t", 1)
        mode, kind, oid = attr.split()
        if not (name.endswith((".py", ".ps1")) or name in {
                "config/security_policy.json", "config/memory_quality_policy.json",
                "houdini_agent/utils/mcp/node_inputs.json", "VERSION"}
                or name.startswith("houdini_agent/") and name.endswith((".md", ".txt", ".qss"))):
            continue
        path = Path(name)
        if (kind != "blob" or mode not in {"100644", "100755"} or path.anchor
                or set(name.lower().split("/")) & {"..", "users", "uesr", "cache", "feedback"}
                or "\\" in name or ":" in name):
            raise ValueError("Unexpected source path or file type")
        names.append(name)
        objects.append(oid)
    data = io.BytesIO(git("cat-file", "--batch", input="".join(s + "\n" for s in objects).encode()))
    for name, oid in zip(names, objects):
        actual, kind, length = data.readline().decode().split()
        if actual != oid or kind != "blob":
            raise ValueError("Git object mismatch")
        dest = root / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        with dest.open("xb") as stream:
            stream.write(data.read(int(length)))
        if data.read(1) != b"\n":
            raise ValueError("Invalid Git object boundary")
    return sha, names


def distribution(samples):
    values = sorted(samples)
    return dict(n=len(values), p50=values[math.ceil(len(values) * .50) - 1],
                p95=values[math.ceil(len(values) * .95) - 1], samples=samples)


def measure_ms(job):
    start = perf_counter_ns()
    job()
    return round((perf_counter_ns() - start) / 1e6, 5)


def offline(event, args):
    if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.startfile"}:
        raise PermissionError("Offline benchmark")


def child(rounds):
    cases, holdout = json.load(sys.stdin)
    sys.path.insert(0, str(Path.cwd()))
    sys.addaudithook(offline)
    with redirect_stdout(io.StringIO()):
        start = perf_counter_ns()
        import workload
        imported = perf_counter_ns()
        first = cases["flows"][0]
        workload.flow(first)
        finished = perf_counter_ns()
        result = dict(import_ms=(imported - start) / 1e6, first_ms=(finished - imported) / 1e6,
                      import_and_first_ms=(finished - start) / 1e6)
        if rounds:
            jobs, check = workload.workloads(first)
            samples = {name: [] for name in jobs}
            for job in jobs.values():
                job()
            for _ in range(rounds):
                for name, job in jobs.items():
                    samples[name].append(measure_ms(job))
            result.update(warm_ms={k: distribution(v) for k, v in samples.items()},
                          check=check, public=workload.score(cases))
            if holdout:
                result["holdout"] = workload.score(holdout)
    print(json.dumps(result))


def run(args):
    from metrics import measure
    cases = (HERE / "cases.json").read_bytes()
    holdout = args.holdout.read_bytes() if args.holdout else b""
    payload = json.dumps([json.loads(cases), json.loads(holdout) if holdout else None]).encode()
    with tempfile.TemporaryDirectory(prefix="ha-eval-") as directory:
        root = Path(directory) / "src"
        sha, names = export(args.rev, root)
        report = dict(revision=sha, python=platform.python_version(), platform=sys.platform,
                      cases_sha256=sha256(cases).hexdigest(), size=measure(root, names))
        if holdout:
            report["holdout_sha256"] = sha256(holdout).hexdigest()
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE")
               if key in os.environ}
        env.update(dict.fromkeys(("TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"),
                                 directory))
        env.update(PYTHONHASHSEED="0", PYTHONUTF8="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
        cold = {}
        for i in range(args.cold):
            cmd = [sys.executable, "-B", "-s", str(HERE / "run.py"), "--child",
                   str(args.rounds if i == args.cold - 1 else 0)]
            result = json.loads(subprocess.check_output(cmd, cwd=root, env=env, input=payload, timeout=180))
            for key in ("import_ms", "first_ms", "import_and_first_ms"):
                cold.setdefault(key, []).append(result.pop(key))
            report.update(result)
        report["cold_ms"] = {k: distribution(v) for k, v in cold.items()}
    return report


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(int(sys.argv[2]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("rev", nargs="?", default="HEAD")
        parser.add_argument("--rounds", type=int, default=30)
        parser.add_argument("--cold", type=int, default=20)
        parser.add_argument("--holdout", type=Path)
        parser.add_argument("--output", type=Path, required=True)
        options = parser.parse_args()
        if min(options.rounds, options.cold) < 1:
            parser.error("Sample counts must be positive")
        report = run(options)
        with options.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")
