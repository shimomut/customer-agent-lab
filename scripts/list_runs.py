"""Print one line per local run: run id, charter, outcome, elapsed time."""

import json
import sys
from pathlib import Path


def main(runs_dir: str) -> int:
    manifests = sorted(Path(runs_dir).glob("*/manifest.json"))
    if not manifests:
        print("no runs yet")
        return 0
    for path in manifests:
        m = json.loads(path.read_text())
        report_path = path.parent / "report.json"
        judged = "-"
        if report_path.exists():
            r = json.loads(report_path.read_text())
            judged = f"judge:{r['goal_achieved']} findings:{len(r['findings'])}"
        print(
            f"{m['run_id']}  {m['charter']['id']:<24} {m['outcome']['status']:<16} "
            f"{m.get('elapsed_seconds', '-')}s  {judged}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "runs"))
