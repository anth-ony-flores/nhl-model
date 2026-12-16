"""Grade every game day in the last N days that has a board but finished games not yet in the log.
Safe to rerun (track() skips logged games). Usage: python track_recent.py 7
Runs late or skipped by the scheduler no longer leave gaps: each run catches up."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import track

ROOT = Path(__file__).resolve().parent.parent
MST = timezone(timedelta(hours=-7))
n = int(sys.argv[1]) if len(sys.argv) > 1 else 7
today = datetime.now(MST).date()
for k in range(n, 0, -1):
    d = (today - timedelta(days=k)).isoformat()
    if (ROOT / "out" / f"board_{d}.json").exists():
        try:
            track.track(d)
        except Exception as e:
            print(f"{d}: tracking failed: {e}")
