"""Step 5: check a run's answer against the answer key (data/planted/truth.json, written by 2_plant.py).

Prints which of the five decisions the answer links, the time, the tool calls and Hermes's model cost (from the
run's state.db), and the right answer, to read the status against.

Usage: 5_check.py <run folder, such as runs/my-run/cloud-20261224101500>"""
import json
import sqlite3
import sys
from pathlib import Path

run = Path(sys.argv[1])
here = Path(__file__).resolve().parent
truth = json.loads((here / "data" / "planted" / "truth.json").read_text())
answer = (run / "answer.txt").read_text()

steps = ["approval", "withdrawal", "pilot", "pause", "stale_forward"]
linked = 0
for step in steps:
    mid = truth[step]
    link = truth["permalinks"][mid]
    found = link in answer
    linked += found
    print(f"{step:14} {mid}  {'linked' if found else 'not linked'}")
print(f"\ndecisions linked: {linked} of {len(steps)}")

db = sqlite3.connect(f"file:{run / 'state.db'}?mode=ro", uri=True)
calls = db.execute("select count(*) from messages where role = 'tool'").fetchone()[0]
cost = db.execute("select sum(estimated_cost_usd) from sessions").fetchone()[0]
print(f"time: {(run / 'seconds.txt').read_text().strip()} s")
print(f"tool calls: {calls}")
print(f"Hermes's model cost: ${cost or 0:.2f} (estimated from tokens)")
print(f"\nthe right answer: {truth['expected']}")
