"""Run scripted HOM and Agent tool paths on synthetic data. No model calls."""
import argparse
import json
from pathlib import Path
import tempfile

from tests.integration.houdini_runner import IsolatedProcessRunner


def compare(hython):
    root = Path(__file__).resolve().parents[1]
    runner = IsolatedProcessRunner(Path(tempfile.gettempdir()) / 'ha-task-comparison', timeout=120)
    run = runner.run(hython, [str(root / 'tests/integration/houdini_scenarios.py'),
                             'paired_tasks', '--result', 'result.json'], repository_root=root)
    payload = next((line.partition(' ')[2] for line in run.stdout.splitlines()
                    if line.startswith('HA_MEASUREMENTS ')), None)
    if not payload or run.status != 'passed':
        raise RuntimeError(f'Check {run.artifact_dir} for comparison failures')
    return json.loads(payload)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hython', required=True, type=Path)
    print(json.dumps(compare(parser.parse_args().hython), indent=2))
