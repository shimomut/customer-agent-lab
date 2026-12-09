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
        print(
            f"{m['run_id']}  {m['charter']['id']:<24} {m['outcome']['status']:<16} "
            f"{m.get('elapsed_seconds', '-')}s"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "runs"))
