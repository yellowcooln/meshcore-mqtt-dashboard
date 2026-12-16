"""The benchmark must verify observed delivery and storage, not just publish speed."""
import json
from pathlib import Path
import subprocess
import sys


def test_benchmark_small_offline():
  root = Path(__file__).resolve().parents[1]
  result = subprocess.run([sys.executable, str(root / "tools/benchmark.py"), "--packets", "60"],
                          capture_output=True, text=True, timeout=35)
  assert result.returncode == 0, result.stderr
  data = json.loads(result.stdout.splitlines()[-1])
  assert data["persisted"] == {"packets": 60, "traffic_events": 60}
  assert data["events"] == {"dashboard": 60, "traffic": 60, "neighbors": 0}
  assert data["unexpected"] == 0
  assert data["journal_checks"] == "ok"
