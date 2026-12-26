"""Run the synthetic SOP benchmark sequentially with explicit local hythons."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = Path(__file__).with_name("host_particle_flow.py").resolve()
sys.path.insert(0, str(ROOT))
from houdini_agent.utils.isolated_runner import IsolatedProcessRunner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hython", nargs="+", type=Path)
    parser.add_argument("--strict", action="store_true", help="Fail on a successful but stale manual cook")
    args = parser.parse_args()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    output = Path(tempfile.mkdtemp(prefix="ha-host-")).resolve()
    print("Evidence:", output, flush=True)
    runner = IsolatedProcessRunner(output / "scratch", timeout=150)
    failed = False
    for index, executable in enumerate(args.hython, 1):
        executable = executable.resolve(strict=True)
        case = output / str(index)
        case.mkdir()
        start = time.perf_counter()
        run = runner.run(
            executable, [str(SCENARIO), str(case)], repository_root=ROOT,
            extra_env={
                "PYTHONNOUSERSITE": "1", "HOUDINI_MAXTHREADS": "2",
                "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
                "HOUDINI_PATH": "$HFS/houdini", "HOUDINI_PACKAGE_SKIP": "1",
                "HOUDINI_OTLSCAN_PATH": "$HFS/houdini/otls",
            },
        )
        elapsed = time.perf_counter() - start
        report = case / "report.json"
        if run.status != "passed" or not report.is_file():
            failed = True
            print(index, executable, run.status, run.artifact_dir, run.stderr[-1200:], flush=True)
            continue
        result = json.loads(report.read_text(encoding="utf-8"))
        result.update(process_seconds=round(elapsed, 3), executable=str(executable), revision=revision)
        probe = result["manual_cook"]
        if probe["success"] and (probe["dirty"] or probe["points"] != 8):
            print("WARNING: stale manual cook", probe)
            failed |= args.strict
        report.write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
        timing = result["edit_ms"]
        print(index, result["houdini"], "edit p50/p95 ms", round(timing["p50"], 3),
              round(timing["p95"], 3), result["flow"], flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
